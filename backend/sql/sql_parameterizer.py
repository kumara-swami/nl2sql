from __future__ import annotations

from typing import Any

import sqlglot
from sqlglot import exp


_PREDICATE_PARENTS = (
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.Between,
    exp.In,
    exp.Like,
    exp.ILike,
    exp.Neg,
)


def _literal_to_python(node: exp.Literal, negate: bool = False) -> tuple[bool, Any]:
    raw = node.this
    if node.is_string:
        if negate:
            return False, None
        return True, str(raw)
    try:
        text_val = str(raw).strip()
        if "." in text_val or "e" in text_val.casefold():
            val: int | float = float(text_val)
        else:
            val = int(text_val)
        return True, (-val if negate else val)
    except (ValueError, TypeError):
        return False, None


def parameterize_sql_literals(sql: str) -> tuple[str, dict[str, Any]]:
    """
    Convert scalar predicate literals in validated single-statement SQLite
    SELECT/UNION ASTs into named SQLite bind parameters (:p_0, :p_1, ...).

    Only binds literal values inside WHERE and HAVING predicate expressions
    (comparisons, BETWEEN, IN, LIKE), leaving identifiers, aliases, ORDER/GROUP
    ordinals, LIMIT/OFFSET, and function format modifiers untouched.
    """
    if not isinstance(sql, str) or not sql.strip():
        return sql, {}

    try:
        stmts = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
        if len(stmts) != 1 or not isinstance(stmts[0], (exp.Select, exp.Union)):
            return sql, {}
        parsed = stmts[0]
    except Exception:
        return sql, {}

    params: dict[str, Any] = {}
    counter = 0

    def _replace_clause_literals(clause_root: exp.Expression) -> None:
        nonlocal counter

        # Handle negated numeric literals (exp.Neg wrapping exp.Literal) first
        for neg_node in list(clause_root.find_all(exp.Neg)):
            if isinstance(neg_node.this, exp.Literal) and not neg_node.this.is_string:
                if neg_node.find_ancestor(exp.Limit, exp.Offset, exp.Order, exp.Group) is not None:
                    continue
                if isinstance(neg_node.parent, _PREDICATE_PARENTS):
                    ok, val = _literal_to_python(neg_node.this, negate=True)
                    if ok:
                        pname = f"p_{counter}"
                        counter += 1
                        params[pname] = val
                        neg_node.replace(exp.Placeholder(this=pname))

        for lit_node in list(clause_root.find_all(exp.Literal)):
            if lit_node.find_ancestor(exp.Limit, exp.Offset, exp.Order, exp.Group, exp.DataType) is not None:
                continue
            if not isinstance(lit_node.parent, _PREDICATE_PARENTS):
                continue
            ok, val = _literal_to_python(lit_node, negate=False)
            if ok:
                pname = f"p_{counter}"
                counter += 1
                params[pname] = val
                lit_node.replace(exp.Placeholder(this=pname))

    for clause in list(parsed.find_all(exp.Where)) + list(parsed.find_all(exp.Having)):
        _replace_clause_literals(clause)

    if not params:
        return sql, {}
    return parsed.sql(dialect="sqlite"), params
