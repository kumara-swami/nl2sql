import { useMemo, useState } from "react";
import { downloadCsv, formatCellValue } from "../utils/formatters";
import { IconChevronLeft, IconChevronRight, IconDownload, IconTable } from "./Icons";
import Badge from "./ui/Badge";
import Button from "./ui/Button";
import EmptyState from "./ui/EmptyState";
import ErrorBanner from "./ui/ErrorBanner";
import LoadingState from "./ui/LoadingState";

const PAGE_SIZE_OPTIONS = [10, 25, 50, 100];

export default function ResultTable({
    result,
    execution = null,
    loading = false,
    title = "Query Results",
    defaultPageSize = 25,
    showExport = true,
}) {
    const [page, setPage] = useState(0);
    const [pageSize, setPageSize] = useState(defaultPageSize);
    const [sortCol, setSortCol] = useState(null);
    const [sortDir, setSortDir] = useState("asc");

    const columns = useMemo(
        () => (Array.isArray(result?.columns) ? result.columns : []),
        [result]
    );
    const rawRows = useMemo(
        () => (Array.isArray(result?.rows) ? result.rows : []),
        [result]
    );

    const sortedRows = useMemo(() => {
        if (!sortCol) return rawRows;
        const copy = [...rawRows];
        copy.sort((a, b) => {
            const av = a?.[sortCol];
            const bv = b?.[sortCol];
            if (av === null || av === undefined) return 1;
            if (bv === null || bv === undefined) return -1;
            if (typeof av === "number" && typeof bv === "number") {
                return sortDir === "asc" ? av - bv : bv - av;
            }
            const cmp = String(av).localeCompare(String(bv), undefined, { numeric: true });
            return sortDir === "asc" ? cmp : -cmp;
        });
        return copy;
    }, [rawRows, sortCol, sortDir]);

    if (loading) {
        return <LoadingState label="Executing query and loading results…" />;
    }

    if (!result) return null;

    if (!result.success) {
        return (
            <ErrorBanner
                title="Query Results Unavailable"
                message={result.error || result.message || "Query execution did not succeed."}
            />
        );
    }

    const totalReturned = sortedRows.length;
    const reportedCount = typeof result.row_count === "number" ? result.row_count : totalReturned;
    const totalPages = Math.max(1, Math.ceil(totalReturned / pageSize));
    const safePage = Math.min(page, totalPages - 1);
    const startIdx = safePage * pageSize;
    const visibleRows = sortedRows.slice(startIdx, startIdx + pageSize);

    const isTruncated = Boolean(execution?.truncated || result?.metadata?.truncated);
    const rowLimit = execution?.row_limit || result?.metadata?.row_limit || null;
    const execTimeMs = execution?.execution_time_ms;

    const handleSort = (col) => {
        if (sortCol === col) {
            setSortDir((d) => (d === "asc" ? "desc" : "asc"));
        } else {
            setSortCol(col);
            setSortDir("asc");
        }
        setPage(0);
    };

    return (
        <div className="stack-3">
            <div className="flex-between flex-wrap">
                <div className="flex-row flex-wrap">
                    <span className="flex-row font-semibold text-sm">
                        <IconTable size={16} />
                        {title}
                    </span>
                    <Badge tone="neutral">{reportedCount.toLocaleString()} row{reportedCount === 1 ? "" : "s"}</Badge>
                    <Badge tone="neutral">{columns.length} col{columns.length === 1 ? "" : "s"}</Badge>
                    {execTimeMs !== undefined && execTimeMs !== null && (
                        <Badge tone="info">{Number(execTimeMs).toFixed(1)} ms</Badge>
                    )}
                    {isTruncated && (
                        <Badge tone="warning">
                            Truncated{rowLimit ? ` at ${rowLimit.toLocaleString()} rows` : ""}
                        </Badge>
                    )}
                </div>

                {showExport && columns.length > 0 && rawRows.length > 0 && (
                    <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => downloadCsv(columns, rawRows, "nl2sql-results.csv")}
                    >
                        <IconDownload size={14} />
                        Export CSV
                    </Button>
                )}
            </div>

            {rawRows.length === 0 ? (
                <div className="table-wrap">
                    <EmptyState
                        icon={<IconTable size={22} />}
                        title="No matching records"
                        description={
                            result.message || "The query executed successfully and returned zero rows."
                        }
                    />
                </div>
            ) : (
                <>
                    <div className="table-wrap table-scroll-y">
                        <table className="data-table">
                            <thead>
                                <tr>
                                    {columns.map((col) => {
                                        const isSorted = sortCol === col;
                                        return (
                                            <th key={col} scope="col">
                                                <button
                                                    type="button"
                                                    onClick={() => handleSort(col)}
                                                    style={{
                                                        background: "none",
                                                        border: "none",
                                                        padding: 0,
                                                        font: "inherit",
                                                        textTransform: "inherit",
                                                        letterSpacing: "inherit",
                                                        color: "inherit",
                                                        display: "inline-flex",
                                                        alignItems: "center",
                                                        gap: 4,
                                                    }}
                                                    title={`Sort by ${col}`}
                                                >
                                                    <span>{col}</span>
                                                    {isSorted && (
                                                        <span aria-hidden="true">
                                                            {sortDir === "asc" ? "▲" : "▼"}
                                                        </span>
                                                    )}
                                                </button>
                                            </th>
                                        );
                                    })}
                                </tr>
                            </thead>
                            <tbody>
                                {visibleRows.map((row, rIdx) => (
                                    <tr key={startIdx + rIdx}>
                                        {columns.map((col) => {
                                            const formatted = formatCellValue(row?.[col]);
                                            const isLong = !formatted.isNull && formatted.text.length > 64;
                                            return (
                                                <td
                                                    key={col}
                                                    className={`${formatted.isNumber ? "num" : ""} ${isLong ? "cell-long" : ""}`.trim()}
                                                    title={isLong ? formatted.text : undefined}
                                                >
                                                    {formatted.isNull ? (
                                                        <span className="cell-null">NULL</span>
                                                    ) : (
                                                        formatted.text
                                                    )}
                                                </td>
                                            );
                                        })}
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>

                    {totalReturned > Math.min(...PAGE_SIZE_OPTIONS) && (
                        <div className="table-pagination">
                            <span>
                                Showing <strong>{startIdx + 1}</strong>–
                                <strong>{Math.min(startIdx + pageSize, totalReturned)}</strong> of{" "}
                                <strong>{totalReturned.toLocaleString()}</strong> returned row(s)
                            </span>
                            <div className="flex-row">
                                <label className="flex-row" style={{ gap: 6 }}>
                                    <span>Rows/page</span>
                                    <select
                                        className="select"
                                        style={{ width: "auto", padding: "3px 8px", fontSize: "0.75rem" }}
                                        value={pageSize}
                                        onChange={(e) => {
                                            setPageSize(Number(e.target.value));
                                            setPage(0);
                                        }}
                                    >
                                        {PAGE_SIZE_OPTIONS.map((sz) => (
                                            <option key={sz} value={sz}>{sz}</option>
                                        ))}
                                    </select>
                                </label>
                                <Button
                                    size="sm"
                                    variant="secondary"
                                    onClick={() => setPage((p) => Math.max(0, p - 1))}
                                    disabled={safePage === 0}
                                    aria-label="Previous page"
                                >
                                    <IconChevronLeft size={14} />
                                </Button>
                                <span>
                                    Page {safePage + 1} / {totalPages}
                                </span>
                                <Button
                                    size="sm"
                                    variant="secondary"
                                    onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
                                    disabled={safePage >= totalPages - 1}
                                    aria-label="Next page"
                                >
                                    <IconChevronRight size={14} />
                                </Button>
                            </div>
                        </div>
                    )}
                </>
            )}
        </div>
    );
}
