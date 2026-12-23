from __future__ import annotations

from typing import Any

import sqlglot
from sqlglot import exp


class SQLPlanConsistencyValidator:
    """
    AST-level semantic consistency validator comparing generated SQLite SQL
    against the structured QueryIR / QueryPlan (Task L).

    Checks projection, filter completeness, extra invented filters, AND/OR
    boolean precedence, aggregations, GROUP BY, HAVING, ORDER BY direction,
    LIMIT/Top-N fidelity, and workspace grounding without brittle string matching.
    """

    def __init__(
        self,
        sql: str,
        query_plan: dict[str, Any] | None,
        schema: dict[str, Any] | None = None,
        resolved_context: dict[str, Any] | None = None,
    ):
        self.sql = (sql or "").strip()
        self.plan = query_plan or {}
        self.schema = schema or {}
        self.resolved_context = resolved_context or {}
        self.ir = (
            self.plan.get("query_ir")
            if isinstance(self.plan.get("query_ir"), dict)
            else None
        )

    @staticmethod
    def _norm(val: Any) -> str:
        return str(val or "").strip().casefold()

    @staticmethod
    def _literal_val(node: exp.Expression | None) -> Any:
        if node is None:
            return None
        if isinstance(node, exp.Paren):
            return SQLPlanConsistencyValidator._literal_val(node.this)
        if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
            try:
                num = float(node.this.this)
                return -int(num) if num.is_integer() else -num
            except Exception:
                return None
        if isinstance(node, exp.Literal):
            if node.is_string:
                return str(node.this)
            try:
                num = float(node.this)
                return int(num) if num.is_integer() else num
            except Exception:
                return str(node.this)
        return None

    @staticmethod
    def _col_name(node: exp.Expression | None) -> str | None:
        if isinstance(node, exp.Paren):
            return SQLPlanConsistencyValidator._col_name(node.this)
        if isinstance(node, exp.Lower) or isinstance(node, exp.Upper):
            return SQLPlanConsistencyValidator._col_name(node.this)
        if isinstance(node, exp.Column):
            return node.name
        return None

    @staticmethod
    def _vals_equal(a: Any, b: Any) -> bool:
        if a is None or b is None:
            return False
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return float(a) == float(b)
        try:
            return float(str(a)) == float(str(b))
        except (ValueError, TypeError):
            return str(a).strip().casefold() == str(b).strip().casefold()

    @staticmethod
    def _canon_lit(val: Any) -> str:
        if isinstance(val, bool):
            return f"B:{int(val)}"
        if isinstance(val, (int, float)):
            f = float(val)
            return f"N:{int(f) if f.is_integer() else f}"
        s = str(val if val is not None else "").strip()
        return f"S:{s.casefold()}"

    def _resolve_sql_tables(self, parsed: exp.Select) -> tuple[dict[str, str], set[str]]:
        """Map SQL aliases/names to physical table names within a SELECT."""
        cte_names = {
            cte.alias_or_name for cte in parsed.find_all(exp.CTE) if getattr(cte, "alias_or_name", None)
        }
        alias_to_table: dict[str, str] = {}
        ref_tables: set[str] = set()
        for tbl in parsed.find_all(exp.Table):
            tname = tbl.name
            if not tname or tname in cte_names:
                continue
            ref_tables.add(tname)
            alias_to_table[self._norm(tname)] = tname
            if tbl.alias:
                alias_to_table[self._norm(tbl.alias)] = tname
        return alias_to_table, ref_tables

    def _canon_sql_col(
        self,
        node: exp.Expression | None,
        alias_to_table: dict[str, str],
        ref_tables: set[str],
    ) -> tuple[str, str] | None:
        while isinstance(node, (exp.Paren, exp.Lower, exp.Upper)):
            node = node.this
        if not isinstance(node, exp.Column) or not node.name:
            return None
        col_norm = self._norm(node.name)
        if node.table:
            real_t = alias_to_table.get(self._norm(node.table), node.table)
            return (self._norm(real_t), col_norm)
        if len(ref_tables) == 1:
            return (self._norm(next(iter(ref_tables))), col_norm)
        # Disambiguate unqualified multi-table columns if unique in referenced schema tables
        if self.schema and ref_tables:
            owners = []
            for t in ref_tables:
                tinfo = self.schema.get(t)
                if isinstance(tinfo, dict):
                    cols = {self._norm(c.get("name")) for c in (tinfo.get("columns") or []) if isinstance(c, dict)}
                    if col_norm in cols:
                        owners.append(t)
            if len(owners) == 1:
                return (self._norm(owners[0]), col_norm)
        return ("", col_norm)

    @classmethod
    def _make_canon_group(cls, op: str, items: list[tuple]) -> tuple:
        flat: list[tuple] = []
        for it in items:
            if it is None:
                continue
            if isinstance(it, tuple) and len(it) == 2 and it[0] == op:
                flat.extend(it[1])
            else:
                flat.append(it)
        if op == "OR":
            # Merge OR-of-equalities on the same (table, column) into canonical IN node
            eq_buckets: dict[tuple[str, str], list[str]] = {}
            others: list[tuple] = []
            for it in flat:
                if it[0] == "LEAF" and it[1] == "=":
                    eq_buckets.setdefault((it[2], it[3]), []).append(it[4])
                elif it[0] == "IN":
                    eq_buckets.setdefault((it[1], it[2]), []).extend(it[3])
                else:
                    others.append(it)
            for (t, c), vals in eq_buckets.items():
                uniq_vals = tuple(sorted(set(vals)))
                if len(uniq_vals) >= 2:
                    others.append(("IN", t, c, uniq_vals))
                else:
                    others.append(("LEAF", "=", t, c, uniq_vals[0]))
            flat = others
        unique_children = tuple(sorted(set(flat), key=repr))
        if len(unique_children) == 1:
            return unique_children[0]
        return (op, unique_children)

    def _canonicalize_ir_bool(
        self,
        node: dict[str, Any] | None,
        default_table: str = "",
    ) -> tuple | None:
        if not isinstance(node, dict):
            return None
        if "logical_operator" in node:
            op = str(node.get("logical_operator") or "AND").upper()
            children = [
                self._canonicalize_ir_bool(ch, default_table=default_table)
                for ch in (node.get("conditions") or [])
            ]
            children = [c for c in children if c is not None]
            if not children:
                return None
            if op == "NOT":
                return ("NOT", children[0])
            return self._make_canon_group(op, children)

        if node.get("subquery") is not None:
            return None

        col = self._norm(node.get("column"))
        if not col:
            return None
        tbl = self._norm(node.get("table") or default_table)
        op = str(node.get("operator") or "=").upper()
        if op == "<>":
            op = "!="
        if op == "BETWEEN":
            c1 = ("LEAF", ">=", tbl, col, self._canon_lit(node.get("value")))
            c2 = ("LEAF", "<=", tbl, col, self._canon_lit(node.get("value_end")))
            return self._make_canon_group("AND", [c1, c2])
        if op == "NOT BETWEEN":
            c1 = ("LEAF", "<", tbl, col, self._canon_lit(node.get("value")))
            c2 = ("LEAF", ">", tbl, col, self._canon_lit(node.get("value_end")))
            return self._make_canon_group("OR", [c1, c2])
        if op == "IN":
            vals = tuple(sorted({self._canon_lit(v) for v in (node.get("values") or [])}))
            return ("IN", tbl, col, vals) if len(vals) >= 2 else ("LEAF", "=", tbl, col, vals[0])
        if op == "NOT IN":
            vals = tuple(sorted({self._canon_lit(v) for v in (node.get("values") or [])}))
            inner = ("IN", tbl, col, vals) if len(vals) >= 2 else ("LEAF", "=", tbl, col, vals[0])
            return ("NOT", inner)
        if op in {"IS NULL", "IS NOT NULL"}:
            return ("NULL", op, tbl, col)
        return ("LEAF", op, tbl, col, self._canon_lit(node.get("value")))

    def _canonicalize_sql_bool(
        self,
        expr: exp.Expression | None,
        alias_to_table: dict[str, str],
        ref_tables: set[str],
        default_table: str = "",
        join_col_pairs: set[frozenset[tuple[str, str]]] | None = None,
    ) -> tuple[tuple | None, bool]:
        """Return (canonical_bool_tree, supported_without_fallback)."""
        flip_op = {">": "<", "<": ">", ">=": "<=", "<=": ">=", "=": "=", "!=": "!="}
        comp_cls_to_op = {
            exp.EQ: "=", exp.NEQ: "!=", exp.GT: ">", exp.LT: "<", exp.GTE: ">=", exp.LTE: "<=",
        }

        def _tbl_or_default(t: str) -> str:
            return t or (default_table if default_table else "")

        def _walk(node: exp.Expression | None) -> tuple[tuple | None, bool]:
            node = self._unwrap_where(node)
            if node is None:
                return None, True
            if isinstance(node, exp.And):
                l_tree, l_ok = _walk(node.this)
                r_tree, r_ok = _walk(node.expression)
                if not (l_ok and r_ok):
                    return None, False
                parts = [p for p in (l_tree, r_tree) if p is not None]
                if not parts:
                    return None, True
                return self._make_canon_group("AND", parts), True
            if isinstance(node, exp.Or):
                l_tree, l_ok = _walk(node.this)
                r_tree, r_ok = _walk(node.expression)
                if not (l_ok and r_ok):
                    return None, False
                parts = [p for p in (l_tree, r_tree) if p is not None]
                if not parts:
                    return None, True
                return self._make_canon_group("OR", parts), True
            if isinstance(node, exp.Not):
                inner = self._unwrap_where(node.this)
                if isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null):
                    kc = self._canon_sql_col(inner.this, alias_to_table, ref_tables)
                    return (("NULL", "IS NOT NULL", _tbl_or_default(kc[0]), kc[1]), True) if kc else (None, False)
                if isinstance(inner, exp.Between):
                    kc = self._canon_sql_col(inner.this, alias_to_table, ref_tables)
                    low = self._literal_val(inner.args.get("low"))
                    high = self._literal_val(inner.args.get("high"))
                    if not kc or low is None or high is None:
                        return None, False
                    t = _tbl_or_default(kc[0])
                    return self._make_canon_group("OR", [
                        ("LEAF", "<", t, kc[1], self._canon_lit(low)),
                        ("LEAF", ">", t, kc[1], self._canon_lit(high)),
                    ]), True
                inner_tree, ok = _walk(inner)
                if not ok or inner_tree is None:
                    return None, False
                return ("NOT", inner_tree), True
            if isinstance(node, exp.Between):
                kc = self._canon_sql_col(node.this, alias_to_table, ref_tables)
                low = self._literal_val(node.args.get("low"))
                high = self._literal_val(node.args.get("high"))
                if not kc or low is None or high is None:
                    return None, False
                t = _tbl_or_default(kc[0])
                return self._make_canon_group("AND", [
                    ("LEAF", ">=", t, kc[1], self._canon_lit(low)),
                    ("LEAF", "<=", t, kc[1], self._canon_lit(high)),
                ]), True
            if isinstance(node, exp.In):
                if node.args.get("query") is not None:
                    return None, False
                kc = self._canon_sql_col(node.this, alias_to_table, ref_tables)
                if not kc:
                    return None, False
                vals = []
                for e in (node.expressions or []):
                    lv = self._literal_val(e)
                    if lv is None:
                        return None, False
                    vals.append(self._canon_lit(lv))
                uniq = tuple(sorted(set(vals)))
                if not uniq:
                    return None, False
                t = _tbl_or_default(kc[0])
                return (("IN", t, kc[1], uniq) if len(uniq) >= 2 else ("LEAF", "=", t, kc[1], uniq[0])), True
            if isinstance(node, (exp.Like, exp.ILike)):
                kc = self._canon_sql_col(node.this, alias_to_table, ref_tables)
                lv = self._literal_val(node.expression)
                if not kc or lv is None:
                    return None, False
                return ("LEAF", "LIKE", _tbl_or_default(kc[0]), kc[1], self._canon_lit(lv)), True
            if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
                kc = self._canon_sql_col(node.this, alias_to_table, ref_tables)
                return (("NULL", "IS NULL", _tbl_or_default(kc[0]), kc[1]), True) if kc else (None, False)
            if isinstance(node, exp.Exists):
                return None, False
            for cls, op_str in comp_cls_to_op.items():
                if isinstance(node, cls):
                    lc = self._canon_sql_col(node.this, alias_to_table, ref_tables)
                    rv = self._literal_val(node.expression)
                    if lc and rv is not None:
                        return ("LEAF", op_str, _tbl_or_default(lc[0]), lc[1], self._canon_lit(rv)), True
                    rc = self._canon_sql_col(node.expression, alias_to_table, ref_tables)
                    lv = self._literal_val(node.this)
                    if rc and lv is not None:
                        return ("LEAF", flip_op.get(op_str, op_str), _tbl_or_default(rc[0]), rc[1], self._canon_lit(lv)), True
                    # Ignore approved implicit join predicates (e.g. a.id = b.id) in WHERE
                    if op_str == "=" and lc and rc and join_col_pairs and frozenset({lc, rc}) in join_col_pairs:
                        return None, True
                    return None, False
            return None, False

        return _walk(expr)

    def _collect_having_predicates(
        self,
        having_node: exp.Having,
        select_expressions: list[exp.Expression],
    ) -> list[dict[str, Any]]:
        """Extract normalized aggregate comparison descriptors from a HAVING clause."""
        agg_cls_map = {
            "COUNT": exp.Count, "SUM": exp.Sum, "AVG": exp.Avg, "MIN": exp.Min, "MAX": exp.Max,
        }
        flip_op = {">": "<", "<": ">", ">=": "<=", "<=": ">=", "=": "=", "!=": "!="}
        comp_cls_to_op = {
            exp.EQ: "=", exp.NEQ: "!=", exp.GT: ">", exp.LT: "<", exp.GTE: ">=", exp.LTE: "<=",
        }

        def _extract_agg(node: exp.Expression | None) -> tuple[str, str] | None:
            while isinstance(node, (exp.Paren, exp.Cast, exp.TryCast)):
                node = node.this
            if isinstance(node, exp.Coalesce):
                node = node.this
            if node is None:
                return None
            for fn_name, cls in agg_cls_map.items():
                if isinstance(node, cls):
                    is_dist = isinstance(node.this, exp.Distinct)
                    inner = node.this.expressions[0] if (is_dist and node.this.expressions) else node.this
                    if isinstance(inner, exp.Star):
                        return (fn_name, "*")
                    if isinstance(inner, exp.Column) and inner.name:
                        return (fn_name, self._norm(inner.name))
                    return (fn_name, "")
            return None

        alias_to_agg: dict[str, tuple[str, str]] = {}
        for se in select_expressions or []:
            if isinstance(se, exp.Alias) and se.alias:
                agg_ref = _extract_agg(se.this)
                if agg_ref is not None:
                    alias_to_agg[self._norm(se.alias)] = agg_ref

        def _agg_or_alias(node: exp.Expression | None) -> tuple[str, str] | None:
            res = _extract_agg(node)
            if res is not None:
                return res
            cname = self._col_name(node)
            if cname and self._norm(cname) in alias_to_agg:
                return alias_to_agg[self._norm(cname)]
            return None

        preds: list[dict[str, Any]] = []

        def _walk(node: exp.Expression | None) -> None:
            node = self._unwrap_where(node)
            if node is None:
                return
            if isinstance(node, (exp.And, exp.Or)):
                _walk(node.this)
                _walk(node.expression)
                return
            if isinstance(node, exp.Between):
                agg_ref = _agg_or_alias(node.this)
                low = self._literal_val(node.args.get("low"))
                high = self._literal_val(node.args.get("high"))
                if agg_ref and low is not None and high is not None:
                    preds.append({"fn": agg_ref[0], "col": agg_ref[1], "op": "BETWEEN", "low": low, "high": high})
                    preds.append({"fn": agg_ref[0], "col": agg_ref[1], "op": ">=", "val": low})
                    preds.append({"fn": agg_ref[0], "col": agg_ref[1], "op": "<=", "val": high})
                return
            for cls, op_str in comp_cls_to_op.items():
                if isinstance(node, cls):
                    agg_l = _agg_or_alias(node.this)
                    rv = self._literal_val(node.expression)
                    if agg_l and rv is not None:
                        preds.append({"fn": agg_l[0], "col": agg_l[1], "op": op_str, "val": rv})
                        return
                    agg_r = _agg_or_alias(node.expression)
                    lv = self._literal_val(node.this)
                    if agg_r and lv is not None:
                        preds.append({"fn": agg_r[0], "col": agg_r[1], "op": flip_op.get(op_str, op_str), "val": lv})
                        return

        _walk(having_node.this)
        return preds

    @staticmethod
    def _unwrap_where(node: exp.Expression | None) -> exp.Expression | None:
        while isinstance(node, exp.Paren):
            node = node.this
        return node

    def _collect_sql_predicates(self, root: exp.Expression) -> list[dict[str, Any]]:
        """Collect normalized predicate descriptors from a WHERE/HAVING boolean expression."""
        preds: list[dict[str, Any]] = []
        flip_op = {">": "<", "<": ">", ">=": "<=", "<=": ">=", "=": "=", "!=": "!="}
        comp_cls_to_op = {
            exp.EQ: "=",
            exp.NEQ: "!=",
            exp.GT: ">",
            exp.LT: "<",
            exp.GTE: ">=",
            exp.LTE: "<=",
        }

        def _walk(node: exp.Expression | None, negated: bool = False) -> None:
            node = self._unwrap_where(node)
            if node is None:
                return
            if isinstance(node, (exp.And, exp.Or)):
                _walk(node.this, negated)
                _walk(node.expression, negated)
                return
            if isinstance(node, exp.Not):
                inner = self._unwrap_where(node.this)
                if isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null):
                    cname = self._col_name(inner.this)
                    if cname:
                        preds.append({"op": "IS NULL" if negated else "IS NOT NULL", "col": cname})
                    return
                if isinstance(inner, exp.In):
                    cname = self._col_name(inner.this)
                    if inner.args.get("query") is not None:
                        preds.append({"op": "IN" if negated else "NOT IN", "col": cname or "", "subquery": True})
                    else:
                        vals = [self._literal_val(e) for e in (inner.expressions or [])]
                        if cname:
                            preds.append({"op": "IN" if negated else "NOT IN", "col": cname, "values": vals})
                    return
                if isinstance(inner, exp.Like):
                    cname = self._col_name(inner.this)
                    val = self._literal_val(inner.expression)
                    if cname:
                        preds.append({"op": "LIKE" if negated else "NOT LIKE", "col": cname, "val": val})
                    return
                if isinstance(inner, exp.Between):
                    cname = self._col_name(inner.this)
                    low = self._literal_val(inner.args.get("low"))
                    high = self._literal_val(inner.args.get("high"))
                    if cname:
                        preds.append({"op": "BETWEEN" if negated else "NOT BETWEEN", "col": cname, "low": low, "high": high})
                    return
                if isinstance(inner, exp.Exists):
                    preds.append({"op": "EXISTS" if negated else "NOT EXISTS", "col": ""})
                    return
                _walk(inner, not negated)
                return

            if isinstance(node, exp.Between):
                cname = self._col_name(node.this)
                low = self._literal_val(node.args.get("low"))
                high = self._literal_val(node.args.get("high"))
                if cname:
                    preds.append({"op": "NOT BETWEEN" if negated else "BETWEEN", "col": cname, "low": low, "high": high})
                return

            if isinstance(node, exp.In):
                cname = self._col_name(node.this)
                if node.args.get("query") is not None:
                    preds.append({"op": "NOT IN" if negated else "IN", "col": cname or "", "subquery": True})
                else:
                    vals = [self._literal_val(e) for e in (node.expressions or [])]
                    if cname:
                        preds.append({"op": "NOT IN" if negated else "IN", "col": cname, "values": vals})
                return

            if isinstance(node, (exp.Like, exp.ILike)):
                cname = self._col_name(node.this)
                val = self._literal_val(node.expression)
                if cname:
                    preds.append({"op": "NOT LIKE" if negated else "LIKE", "col": cname, "val": val})
                return

            if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
                cname = self._col_name(node.this)
                if cname:
                    preds.append({"op": "IS NOT NULL" if negated else "IS NULL", "col": cname})
                return

            if isinstance(node, exp.Exists):
                preds.append({"op": "NOT EXISTS" if negated else "EXISTS", "col": ""})
                return

            for cls, op_str in comp_cls_to_op.items():
                if isinstance(node, cls):
                    lc = self._col_name(node.this)
                    rv = self._literal_val(node.expression)
                    if lc and rv is not None:
                        eff = ("!=" if op_str == "=" else ("=" if op_str == "!=" else op_str)) if negated else op_str
                        preds.append({"op": eff, "col": lc, "val": rv})
                    else:
                        rc = self._col_name(node.expression)
                        lv = self._literal_val(node.this)
                        if rc and lv is not None:
                            eff = flip_op.get(op_str, op_str)
                            if negated:
                                eff = "!=" if eff == "=" else ("=" if eff == "!=" else eff)
                            preds.append({"op": eff, "col": rc, "val": lv})
                        elif lc and isinstance(node.expression, exp.Subquery):
                            preds.append({"op": op_str, "col": lc, "subquery": True})
                    return

        _walk(root)
        return preds

    @classmethod
    def _extract_or_equality_sets(
        cls,
        node: dict[str, Any] | None,
    ) -> dict[str, list[frozenset[str]]]:
        """Collect column value sets from OR groups of '=' leaves (e.g. city='A' OR city='B')."""
        result: dict[str, list[frozenset[str]]] = {}

        def _walk(n: dict[str, Any] | None) -> None:
            if not isinstance(n, dict) or "logical_operator" not in n:
                return
            op = str(n.get("logical_operator") or "").upper()
            children = n.get("conditions") or []
            if op == "OR":
                by_col: dict[str, list[str]] = {}
                for ch in children:
                    if (
                        isinstance(ch, dict)
                        and "logical_operator" not in ch
                        and str(ch.get("operator") or "=").upper() == "="
                        and ch.get("column")
                        and ch.get("value") is not None
                    ):
                        by_col.setdefault(cls._norm(ch["column"]), []).append(cls._norm(ch["value"]))
                for col_k, vals in by_col.items():
                    if len(vals) >= 2:
                        result.setdefault(col_k, []).append(frozenset(vals))
            for ch in children:
                _walk(ch)

        _walk(node)
        return result

    def _leaf_satisfied(
        self,
        leaf: dict[str, Any],
        preds: list[dict[str, Any]],
        or_equality_sets: dict[str, list[frozenset[str]]] | None = None,
    ) -> bool:
        col = self._norm(leaf.get("column"))
        op = str(leaf.get("operator") or "=").upper()

        if op in {"BETWEEN", "NOT BETWEEN"}:
            v1, v2 = leaf.get("value"), leaf.get("value_end")
            if any(
                p["op"] == op and self._norm(p.get("col")) == col
                and self._vals_equal(p.get("low"), v1) and self._vals_equal(p.get("high"), v2)
                for p in preds
            ):
                return True
            # Equivalent >= v1 AND <= v2 representation
            if op == "BETWEEN":
                has_low = any(p["op"] == ">=" and self._norm(p.get("col")) == col and self._vals_equal(p.get("val"), v1) for p in preds)
                has_high = any(p["op"] == "<=" and self._norm(p.get("col")) == col and self._vals_equal(p.get("val"), v2) for p in preds)
                return has_low and has_high
            return False

        if op in {"IN", "NOT IN"}:
            expected_vals = [str(v).strip().casefold() for v in (leaf.get("values") or [])]
            for p in preds:
                if p["op"] == op and self._norm(p.get("col")) == col:
                    actual_vals = [str(v).strip().casefold() for v in (p.get("values") or [])]
                    if set(expected_vals) == set(actual_vals):
                        return True
            # Equivalent OR of equalities for IN
            if op == "IN":
                eq_vals = {
                    str(p.get("val")).strip().casefold()
                    for p in preds
                    if p["op"] == "=" and self._norm(p.get("col")) == col
                }
                return set(expected_vals).issubset(eq_vals)
            return False

        if op in {"LIKE", "NOT LIKE"}:
            val = self._norm(leaf.get("value"))
            return any(
                p["op"] == op and self._norm(p.get("col")) == col and self._norm(p.get("val")) == val
                for p in preds
            )

        if op in {"IS NULL", "IS NOT NULL"}:
            return any(p["op"] == op and self._norm(p.get("col")) == col for p in preds)

        val = leaf.get("value")
        if any(
            p["op"] == op and self._norm(p.get("col")) == col and self._vals_equal(p.get("val"), val)
            for p in preds
        ):
            return True

        # Equivalent IN (...) satisfies OR-of-equalities '=' leaves on the same column
        if op == "=" and val is not None and or_equality_sets and col in or_equality_sets:
            norm_val = self._norm(val)
            allowed_sets = [s for s in or_equality_sets[col] if norm_val in s]
            for p in preds:
                if p["op"] == "IN" and self._norm(p.get("col")) == col:
                    actual_set = frozenset(self._norm(v) for v in (p.get("values") or []))
                    if any(actual_set == s for s in allowed_sets):
                        return True
        return False

    @staticmethod
    def _flatten_expected_leaves(node: dict[str, Any] | None) -> list[dict[str, Any]]:
        if not isinstance(node, dict):
            return []
        if "logical_operator" in node:
            out: list[dict[str, Any]] = []
            for ch in node.get("conditions") or []:
                out.extend(SQLPlanConsistencyValidator._flatten_expected_leaves(ch))
            return out
        return [node]

    @staticmethod
    def _has_mixed_and_or(node: dict[str, Any] | None) -> str | None:
        """If node mixes top-level AND/OR with nested opposite connective, return root op."""
        if not isinstance(node, dict) or "logical_operator" not in node:
            return None
        root_op = str(node["logical_operator"]).upper()
        children = node.get("conditions") or []
        has_nested_opp = any(
            isinstance(ch, dict)
            and "logical_operator" in ch
            and str(ch["logical_operator"]).upper() != root_op
            and str(ch["logical_operator"]).upper() in {"AND", "OR"}
            for ch in children
        )
        return root_op if (root_op in {"AND", "OR"} and has_nested_opp) else None

    @staticmethod
    def _sql_mixed_root_op(where_expr: exp.Expression | None) -> tuple[str | None, bool]:
        expr = SQLPlanConsistencyValidator._unwrap_where(where_expr)
        if expr is None:
            return None, False
        if isinstance(expr, exp.And):
            has_or = any(True for _ in expr.find_all(exp.Or))
            return "AND", has_or
        if isinstance(expr, exp.Or):
            has_and = any(True for _ in expr.find_all(exp.And))
            return "OR", has_and
        return None, False

    def validate(self) -> dict[str, Any]:
        if not self.sql:
            return {"valid": False, "error": "SQL query is empty.", "violations": ["SQL query is empty."]}
        if not self.ir:
            return {"valid": True, "error": None, "violations": []}

        try:
            stmts = [s for s in sqlglot.parse(self.sql, read="sqlite") if s is not None]
            if len(stmts) != 1:
                return {"valid": False, "error": "Expected one SQL statement.", "violations": ["Expected one SQL statement."]}
            parsed = stmts[0]
        except Exception as exc:
            return {"valid": False, "error": str(exc), "violations": [str(exc)]}

        if not isinstance(parsed, exp.Select):
            return {"valid": True, "error": None, "violations": []}

        violations: list[str] = []

        # 1. Explicit projection consistency (when explicitly requested via caller/plan)
        req_proj = self.plan.get("requested_projection") or []
        if req_proj:
            has_star = any(e.find(exp.Star) is not None for e in parsed.expressions if not isinstance(e, exp.Count))
            if has_star:
                violations.append("SQL uses SELECT * instead of the explicitly requested output columns.")
            else:
                sel_names = {
                    self._norm(e.this.name if isinstance(e, exp.Alias) and isinstance(e.this, exp.Column) else (e.name if isinstance(e, exp.Column) else e.alias_or_name))
                    for e in parsed.expressions
                }
                for rc in req_proj:
                    if self._norm(rc) not in sel_names:
                        violations.append(f"Requested projection column '{rc}' is missing from SELECT clause.")

        # 2. Filter completeness, extra filter guard & AND/OR precedence
        where_node = parsed.args.get("where")
        where_expr = where_node.this if isinstance(where_node, exp.Where) else None
        sql_preds = self._collect_sql_predicates(where_expr) if where_expr is not None else []
        cond_root = self.ir.get("conditions")
        expected_leaves = self._flatten_expected_leaves(cond_root)
        or_equality_sets = self._extract_or_equality_sets(cond_root)

        for leaf in expected_leaves:
            if not self._leaf_satisfied(leaf, sql_preds, or_equality_sets=or_equality_sets):
                violations.append(
                    f"Missing or mismatched filter condition: {leaf.get('column')} {leaf.get('operator')}."
                )

        # Extra invented WHERE literal filters check (allow approved joins and follow-up resolved conditions)
        if expected_leaves and sql_preds:
            exp_cols = {self._norm(lf.get("column")) for lf in expected_leaves}
            # Include columns preserved by ContextResolver across conversational follow-ups
            resolved_cols: set[str] = set()
            for cond_str in (self.resolved_context.get("merged_conditions") or []):
                if not isinstance(cond_str, str):
                    continue
                try:
                    c_expr = sqlglot.parse_one(f"SELECT 1 WHERE {cond_str}", read="sqlite")
                    for c_node in c_expr.find_all(exp.Column):
                        if c_node.name:
                            resolved_cols.add(self._norm(c_node.name))
                except Exception:
                    pass
            # Allow subquery correlation or approved join columns in WHERE if implicit
            join_cols = {
                self._norm(c)
                for p in (self.plan.get("join") or {}).get("join_predicates") or []
                for c in (list(p.get("source_columns") or []) + list(p.get("target_columns") or []))
            }
            for p in sql_preds:
                if p.get("subquery") or p["op"] in {"EXISTS", "NOT EXISTS"}:
                    continue
                p_col = self._norm(p.get("col"))
                if p_col and p_col not in exp_cols and p_col not in join_cols and p_col not in resolved_cols:
                    violations.append(
                        f"Generated SQL introduced an unrequested WHERE filter on '{p.get('col')}'."
                    )

        # Boolean AND/OR grouping & deep semantic equivalence
        alias_to_table, ref_tables = self._resolve_sql_tables(parsed)
        req_tables = (self.ir.get("tables") or {}).get("required_tables") or []
        default_tbl = self._norm(req_tables[0]) if len(req_tables) == 1 else (self._norm(next(iter(ref_tables))) if len(ref_tables) == 1 else "")
        join_col_pairs: set[frozenset[tuple[str, str]]] = set()
        for jp in (self.plan.get("join") or {}).get("join_predicates") or []:
            st = self._norm(jp.get("source_table"))
            tt = self._norm(jp.get("target_table"))
            for sc, tc in zip(jp.get("source_columns") or [], jp.get("target_columns") or []):
                join_col_pairs.add(frozenset({(st, self._norm(sc)), (tt, self._norm(tc))}))

        expected_root = self._has_mixed_and_or(cond_root)
        if expected_root:
            sql_root, has_opp = self._sql_mixed_root_op(where_expr)
            if has_opp and sql_root and sql_root != expected_root:
                violations.append(
                    f"Boolean AND/OR grouping mismatch: plan expects top-level {expected_root}, "
                    f"but SQL groups under top-level {sql_root}. "
                    "Add parentheses (...) around OR conditions when combining OR with AND."
                )
            elif expected_root == "AND" and not has_opp:
                # Plan had nested OR under AND (e.g. (city='A' OR city='B') AND spent > 5000);
                # verify SQL preserved OR or IN rather than turning OR into contradictory AND.
                has_or_or_in = (
                    where_expr is not None
                    and (any(True for _ in where_expr.find_all(exp.Or)) or any(True for _ in where_expr.find_all(exp.In)))
                )
                if not has_or_or_in:
                    violations.append(
                        "Boolean logic mismatch: plan expects an OR / IN group, but generated SQL used only AND."
                    )

        # Deep canonical Boolean tree equivalence check (handles arbitrary multi-level nested
        # AND/OR/NOT, equivalent IN sets, commutative operands, table aliases & BETWEEN/range)
        if (
            isinstance(cond_root, dict)
            and where_expr is not None
            and not violations
            and not (self.resolved_context.get("is_follow_up") and self.resolved_context.get("merged_conditions"))
        ):
            ir_canon = self._canonicalize_ir_bool(cond_root, default_table=default_tbl)
            sql_canon, sql_bool_supported = self._canonicalize_sql_bool(
                where_expr,
                alias_to_table=alias_to_table,
                ref_tables=ref_tables,
                default_table=default_tbl,
                join_col_pairs=join_col_pairs,
            )
            if ir_canon is not None and sql_bool_supported and sql_canon is not None and ir_canon != sql_canon:
                violations.append(
                    "Boolean logic structure mismatch: generated SQL WHERE expression does not match "
                    "the nested AND/OR/NOT grouping in the query plan."
                )

        # 3. Aggregation check (outer SELECT + CTEs)
        # Note: Case A HAVING-only queries keep agg_items=[] so SELECT does NOT require
        # projecting the HAVING aggregate unless explicitly requested by the user (Cases B/C).
        agg_items = (self.ir.get("aggregation") or {}).get("items") or []
        having_items_early = (self.ir.get("grouping") or {}).get("having") or []
        agg_cls_map = {
            "COUNT": exp.Count,
            "SUM": exp.Sum,
            "AVG": exp.Avg,
            "MIN": exp.Min,
            "MAX": exp.Max,
        }
        outer_aggs: list[tuple[str, str, bool]] = []
        for sel_expr in parsed.expressions:
            for node in sel_expr.walk():
                for fn_name, cls in agg_cls_map.items():
                    if isinstance(node, cls):
                        is_dist = isinstance(node.this, exp.Distinct)
                        inner = node.this.expressions[0] if (is_dist and node.this.expressions) else node.this
                        if isinstance(inner, exp.Star):
                            tcol = "*"
                        elif isinstance(inner, exp.Column):
                            tcol = inner.name
                        else:
                            tcol = ""
                        outer_aggs.append((fn_name, self._norm(tcol), is_dist))

        for agg in agg_items:
            fn = str(agg.get("function") or "").upper()
            tcol = self._norm(agg.get("column"))
            want_dist = bool(agg.get("distinct"))
            matched = any(
                afn == fn
                and (tcol == "*" or acol == tcol or (fn == "COUNT" and acol == "*"))
                and (not want_dist or adist)
                for afn, acol, adist in outer_aggs
            )
            # Also allow aggregate inside CTE if top-level query selects from CTE
            if not matched and list(parsed.find_all(exp.CTE)):
                cte_aggs = []
                for cte in parsed.find_all(exp.CTE):
                    for fn_name, cls in agg_cls_map.items():
                        for node in cte.find_all(cls):
                            cols = [self._norm(c.name) for c in node.find_all(exp.Column)]
                            cte_aggs.append((fn_name, cols[0] if cols else "*"))
                matched = any(afn == fn and (tcol == "*" or acol == tcol) for afn, acol in cte_aggs)
            if not matched:
                violations.append(
                    f"Expected aggregation {fn}({'DISTINCT ' if want_dist else ''}{agg.get('column')}) is missing or uses wrong target."
                )

        # If HAVING-only query optionally selects an aggregate, verify it matches a planned HAVING aggregate
        if not agg_items and having_items_early and outer_aggs:
            allowed_having_aggs = {
                (str(h.get("function") or "").upper(), self._norm(h.get("column")))
                for h in having_items_early
            }
            for afn, acol, _ in outer_aggs:
                if (afn, acol) not in allowed_having_aggs and not any(
                    hfn == afn and (hcol == "*" or (hfn == "COUNT" and acol == "*"))
                    for hfn, hcol in allowed_having_aggs
                ):
                    violations.append(
                        f"Generated SQL introduced an unrequested SELECT aggregate {afn}({acol})."
                    )

        # Catch spurious outer aggregates when plan has 0 aggregations, 0 HAVING, and no aggregate intent
        intents = set((self.ir.get("metadata") or {}).get("intents") or [])
        has_agg_intent = bool(intents.intersection({"count", "average", "sum", "minimum", "maximum", "having", "subquery"}))
        if not agg_items and not having_items_early and not has_agg_intent and outer_aggs:
            violations.append(
                "Generated SQL introduced an aggregation not requested by the query plan."
            )

        # 4. GROUP BY & HAVING checks (inspect outer SELECT or backing CTE)
        grp_sec = self.ir.get("grouping") or {}
        group_by = grp_sec.get("group_by") or []
        having = grp_sec.get("having") or []
        group_nodes = [parsed.args.get("group")] if isinstance(parsed.args.get("group"), exp.Group) else []
        if not group_nodes and list(parsed.find_all(exp.CTE)):
            group_nodes = [cte.this.args.get("group") for cte in parsed.find_all(exp.CTE) if isinstance(cte.this, exp.Select) and isinstance(cte.this.args.get("group"), exp.Group)]
        sql_group_cols = {
            self._norm(c.name)
            for gnode in group_nodes
            for c in gnode.find_all(exp.Column)
        }
        expected_gb_cols = {self._norm(g.get("column")) for g in group_by if g.get("column")}
        for g in group_by:
            gcol = self._norm(g.get("column"))
            if gcol and gcol not in sql_group_cols:
                violations.append(f"Expected GROUP BY column '{g.get('column')}' is missing.")
        if group_by and sql_group_cols:
            extra_gb = sql_group_cols - expected_gb_cols
            if extra_gb:
                violations.append(f"Unexpected GROUP BY column(s): {', '.join(sorted(extra_gb))}.")
        elif not group_by and not having and agg_items and sql_group_cols and not list(parsed.find_all(exp.Join)):
            violations.append("Generated SQL added GROUP BY when scalar aggregation was expected.")

        having_node = parsed.args.get("having")
        having_select_exprs = list(parsed.expressions)
        if not isinstance(having_node, exp.Having) and list(parsed.find_all(exp.CTE)):
            for cte in parsed.find_all(exp.CTE):
                if isinstance(cte.this, exp.Select) and isinstance(cte.this.args.get("having"), exp.Having):
                    having_node = cte.this.args.get("having")
                    having_select_exprs = list(cte.this.expressions)
                    break

        if having:
            if not isinstance(having_node, exp.Having):
                violations.append("Expected HAVING clause for aggregate filter is missing.")
            else:
                having_preds = self._collect_having_predicates(having_node, having_select_exprs)
                for h in having:
                    hfn = str(h.get("function") or "").upper()
                    hcol = self._norm(h.get("column"))
                    hop = str(h.get("operator") or "").upper()
                    if hop == "<>":
                        hop = "!="
                    hval = h.get("value")
                    hval_end = h.get("value_end")
                    if hop == "BETWEEN":
                        matched_h = any(
                            p["fn"] == hfn
                            and (hcol == "*" or p["col"] == hcol or (hfn == "COUNT" and p["col"] == "*"))
                            and p["op"] == "BETWEEN"
                            and self._vals_equal(p.get("low"), hval)
                            and self._vals_equal(p.get("high"), hval_end)
                            for p in having_preds
                        )
                    else:
                        matched_h = any(
                            p["fn"] == hfn
                            and (hcol == "*" or p["col"] == hcol or (hfn == "COUNT" and p["col"] == "*"))
                            and p["op"] == hop
                            and self._vals_equal(p.get("val"), hval)
                            for p in having_preds
                        )
                    if not matched_h:
                        violations.append(
                            f"HAVING condition mismatch: expected {hfn}({h.get('column')}) {hop} {hval}."
                        )

        # 5. ORDER BY & LIMIT checks
        ordering = self.ir.get("ordering") or []
        order_node = parsed.args.get("order")
        if ordering:
            if not isinstance(order_node, exp.Order) or not order_node.expressions:
                violations.append("Expected ORDER BY clause is missing.")
            else:
                first_ord = ordering[0]
                want_dir = str(first_ord.get("direction") or "ASC").upper()
                first_sql_ord = order_node.expressions[0]
                actual_dir = "DESC" if first_sql_ord.args.get("desc") else "ASC"
                if actual_dir != want_dir:
                    violations.append(
                        f"ORDER BY direction mismatch: expected {want_dir}, got {actual_dir}."
                    )

        limiting = self.ir.get("limiting")
        limit_node = parsed.args.get("limit")
        if isinstance(limiting, dict) and limiting.get("is_top_n") and limiting.get("limit") is not None:
            want_lim = int(limiting["limit"])
            actual_lim = self._literal_val(limit_node.expression) if isinstance(limit_node, exp.Limit) else None
            if actual_lim != want_lim:
                violations.append(
                    f"Top-N LIMIT mismatch: expected LIMIT {want_lim}, got {actual_lim}."
                )
        elif ordering and not limiting and isinstance(limit_node, exp.Limit):
            actual_lim = self._literal_val(limit_node.expression)
            if isinstance(actual_lim, int) and actual_lim < 100:
                violations.append(
                    f"SQL added unrequested LIMIT {actual_lim} to an ordinary sorting query."
                )

        # 6. Subquery expectations
        subqueries = self.ir.get("subqueries") or []
        has_nested_select = len(list(parsed.find_all(exp.Select))) > 1 or bool(list(parsed.find_all(exp.CTE)))
        for sq in subqueries:
            pat = sq.get("pattern")
            if pat == "aggregate_scalar" and not has_nested_select:
                violations.append("Expected aggregate comparison subquery is missing.")
            elif pat == "exists" and not has_nested_select and not list(parsed.find_all(exp.Join)):
                violations.append("Expected EXISTS / IN / JOIN existence filter is missing.")
            elif pat == "not_exists" and not has_nested_select and not list(parsed.find_all(exp.Join)):
                violations.append("Expected NOT EXISTS / exclusion subquery is missing.")

        violations = list(dict.fromkeys(violations))
        if violations:
            return {
                "valid": False,
                "error": " ".join(violations),
                "violations": violations,
            }
        return {"valid": True, "error": None, "violations": []}
