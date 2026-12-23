import { useMemo, useState } from "react";
import { IconRefresh, IconZoomIn, IconZoomOut } from "./Icons";
import Button from "./ui/Button";

const CARD_WIDTH = 240;
const HEADER_HEIGHT = 36;
const ROW_HEIGHT = 24;
const MAX_VISIBLE_COLS = 10;
const GAP_X = 96;
const GAP_Y = 56;
const PADDING = 40;

const EDGE_STYLES = {
    declared: { stroke: "#059669", dash: undefined, width: 2.2 },
    confirmed: { stroke: "#2563eb", dash: undefined, width: 2.2 },
    suggested: { stroke: "#d97706", dash: "6 4", width: 2 },
    stale: { stroke: "#dc2626", dash: "4 4", width: 2 },
    rejected: { stroke: "#94a3b8", dash: "2 4", width: 1.5 },
};

export default function SchemaDiagram({ schema = {}, relationships = [], selectedTable = null, onSelectTable }) {
    const [zoom, setZoom] = useState(1);

    const tableNames = useMemo(
        () => Object.keys(schema || {}).filter((k) => !k.startsWith("_")).sort(),
        [schema]
    );

    const layout = useMemo(() => {
        const colsPerRow = tableNames.length <= 2 ? tableNames.length || 1 : tableNames.length <= 6 ? 3 : 4;
        const nodes = {};
        const rowHeights = [];

        tableNames.forEach((name, idx) => {
            const row = Math.floor(idx / colsPerRow);
            const colCount = Math.min((schema[name]?.columns || []).length, MAX_VISIBLE_COLS);
            const extraRow = (schema[name]?.columns || []).length > MAX_VISIBLE_COLS ? 1 : 0;
            const h = HEADER_HEIGHT + (Math.max(colCount, 1) + extraRow) * ROW_HEIGHT + 10;
            rowHeights[row] = Math.max(rowHeights[row] || 0, h);
        });

        let curY = PADDING;
        const rowY = [];
        for (let r = 0; r < rowHeights.length; r++) {
            rowY[r] = curY;
            curY += rowHeights[r] + GAP_Y;
        }

        tableNames.forEach((name, idx) => {
            const r = Math.floor(idx / colsPerRow);
            const c = idx % colsPerRow;
            const tbl = schema[name] || {};
            const cols = tbl.columns || [];
            const visibleCols = cols.slice(0, MAX_VISIBLE_COLS);
            const extraCount = Math.max(0, cols.length - MAX_VISIBLE_COLS);
            const h = HEADER_HEIGHT + (Math.max(visibleCols.length, 1) + (extraCount ? 1 : 0)) * ROW_HEIGHT + 10;
            nodes[name] = {
                name,
                x: PADDING + c * (CARD_WIDTH + GAP_X),
                y: rowY[r],
                w: CARD_WIDTH,
                h,
                rowCount: tbl.row_count,
                visibleCols,
                extraCount,
                pkSet: new Set(tbl.primary_keys || []),
            };
        });

        const totalWidth = Math.max(
            520,
            PADDING * 2 + colsPerRow * CARD_WIDTH + Math.max(0, colsPerRow - 1) * GAP_X
        );
        const totalHeight = Math.max(300, curY - GAP_Y + PADDING);

        return { nodes, totalWidth, totalHeight };
    }, [tableNames, schema]);

    const edges = useMemo(() => {
        return (relationships || [])
            .map((rel, idx) => {
                const srcName = rel.source_table || rel.left_table;
                const tgtName = rel.target_table || rel.right_table;
                const src = layout.nodes[srcName];
                const tgt = layout.nodes[tgtName];
                if (!src || !tgt) return null;

                const status = String(rel.status || (rel.verified ? "confirmed" : "suggested")).toLowerCase();
                const style = EDGE_STYLES[status] || EDGE_STYLES.suggested;

                const srcColName = rel.source_column || rel.left_column;
                const tgtColName = rel.target_column || rel.right_column;
                const srcIdx = Math.max(0, src.visibleCols.findIndex((c) => c.name === srcColName));
                const tgtIdx = Math.max(0, tgt.visibleCols.findIndex((c) => c.name === tgtColName));

                const sy = src.y + HEADER_HEIGHT + srcIdx * ROW_HEIGHT + ROW_HEIGHT / 2;
                const ty = tgt.y + HEADER_HEIGHT + tgtIdx * ROW_HEIGHT + ROW_HEIGHT / 2;

                let sx;
                let tx;
                let path;
                if (srcName === tgtName) {
                    sx = src.x + src.w;
                    tx = src.x + src.w;
                    const loopX = sx + 38;
                    path = `M ${sx} ${sy} C ${loopX} ${sy}, ${loopX} ${ty + 26}, ${tx} ${ty + 26}`;
                } else if (src.x <= tgt.x) {
                    sx = src.x + src.w;
                    tx = tgt.x;
                    const cx = Math.max(40, Math.abs(tx - sx) * 0.45);
                    path = `M ${sx} ${sy} C ${sx + cx} ${sy}, ${tx - cx} ${ty}, ${tx} ${ty}`;
                } else {
                    sx = src.x;
                    tx = tgt.x + tgt.w;
                    const cx = Math.max(40, Math.abs(tx - sx) * 0.45);
                    path = `M ${sx} ${sy} C ${sx - cx} ${sy}, ${tx + cx} ${ty}, ${tx} ${ty}`;
                }

                return {
                    id: rel.relationship_id || `edge-${idx}`,
                    status,
                    style,
                    path,
                    sx,
                    sy,
                    tx,
                    ty,
                    label: `${srcName}.${srcColName} ↔ ${tgtName}.${tgtColName} (${status})`,
                };
            })
            .filter(Boolean);
    }, [relationships, layout]);

    if (!tableNames.length) return null;

    return (
        <div className="stack-3">
            <div className="diagram-toolbar">
                <div className="diagram-legend" aria-label="Relationship line legend">
                    <span className="legend-item">
                        <span className="legend-line" style={{ borderColor: "#059669" }} />
                        Declared FK
                    </span>
                    <span className="legend-item">
                        <span className="legend-line" style={{ borderColor: "#2563eb" }} />
                        Confirmed
                    </span>
                    <span className="legend-item">
                        <span className="legend-line" style={{ borderColor: "#d97706", borderTopStyle: "dashed" }} />
                        Suggested
                    </span>
                    <span className="legend-item">
                        <span className="legend-line" style={{ borderColor: "#dc2626", borderTopStyle: "dashed" }} />
                        Stale
                    </span>
                    <span className="legend-item">
                        <span className="legend-line" style={{ borderColor: "#94a3b8", borderTopStyle: "dotted" }} />
                        Rejected
                    </span>
                </div>

                <div className="flex-row">
                    <Button size="sm" variant="secondary" onClick={() => setZoom((z) => Math.max(0.5, +(z - 0.15).toFixed(2)))} aria-label="Zoom out diagram">
                        <IconZoomOut size={14} />
                    </Button>
                    <span className="text-xs font-medium" style={{ minWidth: 42, textAlign: "center" }}>
                        {Math.round(zoom * 100)}%
                    </span>
                    <Button size="sm" variant="secondary" onClick={() => setZoom((z) => Math.min(1.8, +(z + 0.15).toFixed(2)))} aria-label="Zoom in diagram">
                        <IconZoomIn size={14} />
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setZoom(1)}>
                        <IconRefresh size={13} />
                        Reset
                    </Button>
                </div>
            </div>

            <div className="diagram-viewport" role="region" aria-label="Interactive entity relationship schema diagram">
                <svg
                    width={layout.totalWidth * zoom}
                    height={layout.totalHeight * zoom}
                    viewBox={`0 0 ${layout.totalWidth} ${layout.totalHeight}`}
                    style={{ display: "block" }}
                >
                    {/* Relationship Edges */}
                    {edges.map((edge) => (
                        <g key={edge.id}>
                            <title>{edge.label}</title>
                            <path
                                d={edge.path}
                                fill="none"
                                stroke={edge.style.stroke}
                                strokeWidth={edge.style.width}
                                strokeDasharray={edge.style.dash}
                                opacity={edge.status === "rejected" ? 0.55 : 0.9}
                            />
                            <circle cx={edge.sx} cy={edge.sy} r={3.5} fill={edge.style.stroke} />
                            <circle cx={edge.tx} cy={edge.ty} r={3.5} fill={edge.style.stroke} />
                        </g>
                    ))}

                    {/* Table Nodes */}
                    {tableNames.map((name) => {
                        const node = layout.nodes[name];
                        const isSelected = selectedTable === name;
                        return (
                            <g
                                key={name}
                                transform={`translate(${node.x}, ${node.y})`}
                                onClick={() => onSelectTable?.(name)}
                                style={{ cursor: onSelectTable ? "pointer" : "default" }}
                                role="button"
                                tabIndex={0}
                                aria-label={`Table ${name}, ${node.visibleCols.length + node.extraCount} columns`}
                                onKeyDown={(e) => {
                                    if (e.key === "Enter" || e.key === " ") {
                                        e.preventDefault();
                                        onSelectTable?.(name);
                                    }
                                }}
                            >
                                <rect
                                    width={node.w}
                                    height={node.h}
                                    rx={8}
                                    fill="#ffffff"
                                    stroke={isSelected ? "#2563eb" : "#cbd5e1"}
                                    strokeWidth={isSelected ? 2.2 : 1.2}
                                />
                                <rect
                                    width={node.w}
                                    height={HEADER_HEIGHT}
                                    rx={8}
                                    fill={isSelected ? "#312e81" : "#1e293b"}
                                />
                                <rect
                                    y={HEADER_HEIGHT - 8}
                                    width={node.w}
                                    height={8}
                                    fill={isSelected ? "#312e81" : "#1e293b"}
                                />
                                <text
                                    x={12}
                                    y={22}
                                    fill="#ffffff"
                                    fontSize={12}
                                    fontWeight="600"
                                    fontFamily="var(--font-sans)"
                                >
                                    {name.length > 22 ? `${name.slice(0, 21)}…` : name}
                                </text>
                                {typeof node.rowCount === "number" && (
                                    <text
                                        x={node.w - 10}
                                        y={22}
                                        fill="#cbd5e1"
                                        fontSize={10}
                                        textAnchor="end"
                                        fontFamily="var(--font-mono)"
                                    >
                                        {node.rowCount.toLocaleString()}r
                                    </text>
                                )}

                                {node.visibleCols.map((col, idx) => {
                                    const y = HEADER_HEIGHT + idx * ROW_HEIGHT + 16;
                                    const isPk = node.pkSet.has(col.name) || col.primary_key;
                                    const isFk = col.foreign_key;
                                    return (
                                        <g key={col.name}>
                                            <text
                                                x={10}
                                                y={y}
                                                fontSize={11}
                                                fontFamily="var(--font-mono)"
                                                fill="#0f172a"
                                            >
                                                {isPk ? "PK " : isFk ? "FK " : ""}
                                                {col.name.length > 18 ? `${col.name.slice(0, 17)}…` : col.name}
                                            </text>
                                            <text
                                                x={node.w - 10}
                                                y={y}
                                                fontSize={9.5}
                                                textAnchor="end"
                                                fontFamily="var(--font-mono)"
                                                fill="#64748b"
                                            >
                                                {String(col.inferred_type || col.type || "").slice(0, 9)}
                                            </text>
                                        </g>
                                    );
                                })}
                                {node.extraCount > 0 && (
                                    <text
                                        x={10}
                                        y={HEADER_HEIGHT + node.visibleCols.length * ROW_HEIGHT + 16}
                                        fontSize={10.5}
                                        fontStyle="italic"
                                        fill="#64748b"
                                    >
                                        +{node.extraCount} more column(s)
                                    </text>
                                )}
                            </g>
                        );
                    })}
                </svg>
            </div>
        </div>
    );
}
