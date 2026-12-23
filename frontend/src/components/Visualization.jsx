import { useMemo, useState } from "react";
import {
    ArcElement,
    BarElement,
    CategoryScale,
    Chart as ChartJS,
    Legend,
    LinearScale,
    LineElement,
    PointElement,
    Title,
    Tooltip,
} from "chart.js";
import { Bar, Line, Pie } from "react-chartjs-2";
import { formatCellValue } from "../utils/formatters";
import { IconChart, IconTable } from "./Icons";
import Badge from "./ui/Badge";
import Button from "./ui/Button";

ChartJS.register(
    CategoryScale,
    LinearScale,
    BarElement,
    ArcElement,
    PointElement,
    LineElement,
    Title,
    Tooltip,
    Legend
);

const PALETTE = [
    "#3730a3",
    "#2563eb",
    "#059669",
    "#d97706",
    "#7c3aed",
    "#0891b2",
    "#dc2626",
    "#4f46e5",
    "#0d9488",
    "#ca8a04",
];

export default function Visualization({ visualization }) {
    const [showDataTable, setShowDataTable] = useState(false);

    const chartType = visualization?.chart_type;
    const labels = useMemo(
        () => (Array.isArray(visualization?.labels) ? visualization.labels : []),
        [visualization]
    );
    const rawDatasets = useMemo(
        () => (Array.isArray(visualization?.datasets) ? visualization.datasets : []),
        [visualization]
    );

    const chartData = useMemo(() => {
        const styledDatasets = rawDatasets.map((ds, idx) => {
            const baseColor = PALETTE[idx % PALETTE.length];
            if (chartType === "pie") {
                return {
                    ...ds,
                    backgroundColor: labels.map((_, i) => PALETTE[i % PALETTE.length]),
                    borderColor: "#ffffff",
                    borderWidth: 2,
                };
            }
            if (chartType === "line") {
                return {
                    ...ds,
                    borderColor: baseColor,
                    backgroundColor: "rgba(37, 99, 235, 0.12)",
                    pointBackgroundColor: baseColor,
                    pointRadius: 4,
                    tension: 0.25,
                    fill: true,
                };
            }
            return {
                ...ds,
                backgroundColor: baseColor,
                borderRadius: 6,
                maxBarThickness: 48,
            };
        });

        return { labels, datasets: styledDatasets };
    }, [labels, rawDatasets, chartType]);

    if (!visualization) return null;

    if (!visualization.success) {
        return (
            <div className="alert alert-warning" role="status">
                <IconChart size={18} />
                <div className="alert-body">
                    <div className="alert-title">Visualization unavailable</div>
                    <p>{visualization.message || "Unable to generate a chart from this result."}</p>
                </div>
            </div>
        );
    }

    if (!visualization.visualizable) {
        return (
            <div className="alert alert-info" role="status">
                <IconTable size={18} />
                <div className="alert-body">
                    <div className="alert-title">Best viewed as a table</div>
                    <p>{visualization.message || "This result shape is not suitable for a chart."}</p>
                </div>
            </div>
        );
    }

    if (chartType === "single_value") {
        const label = labels[0] || "Value";
        const rawVal = rawDatasets[0]?.data?.[0];
        const formatted = formatCellValue(rawVal);
        return (
            <div className="stat-highlight" role="region" aria-label={`Single value result for ${label}`}>
                <span className="stat-highlight-label">{label}</span>
                <strong className="stat-highlight-value">
                    {formatted.isNull ? <span className="cell-null" style={{ fontSize: "1.2rem" }}>NULL</span> : formatted.text}
                </strong>
                {visualization.message && (
                    <span className="text-xs text-muted">{visualization.message}</span>
                )}
            </div>
        );
    }

    const supportedChart = chartType === "bar" || chartType === "line" || chartType === "pie";
    if (!supportedChart || labels.length === 0 || rawDatasets.length === 0) {
        return (
            <div className="alert alert-info" role="status">
                <IconTable size={18} />
                <div className="alert-body">
                    <div className="alert-title">Chart not available</div>
                    <p>Returned visualization metadata did not include a supported chart series.</p>
                </div>
            </div>
        );
    }

    const primarySeriesLabel = rawDatasets[0]?.label || "Value";
    const options = {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
            legend: {
                display: true,
                position: chartType === "pie" ? "right" : "top",
                labels: {
                    color: "#334155",
                    font: { size: 12 },
                    boxWidth: 12,
                },
            },
            title: {
                display: true,
                text: `${primarySeriesLabel} (${chartType.toUpperCase()} Chart)`,
                color: "#0f172a",
                font: { size: 14, weight: "600" },
                padding: { bottom: 12 },
            },
            tooltip: {
                backgroundColor: "#0f172a",
                padding: 10,
                cornerRadius: 6,
            },
        },
        scales:
            chartType === "pie"
                ? undefined
                : {
                    x: {
                        ticks: { color: "#475569", maxRotation: 40, minRotation: 0 },
                        grid: { display: false },
                    },
                    y: {
                        beginAtZero: true,
                        ticks: { color: "#475569" },
                        grid: { color: "#e2e8f0" },
                    },
                },
    };

    return (
        <div className="stack-3">
            <div className="flex-between flex-wrap">
                <div className="flex-row">
                    <span className="flex-row font-semibold text-sm">
                        <IconChart size={16} />
                        Visualization
                    </span>
                    <Badge tone="primary">{chartType.toUpperCase()}</Badge>
                    <span className="text-xs text-muted">{labels.length} data point(s)</span>
                </div>
                <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => setShowDataTable((v) => !v)}
                >
                    {showDataTable ? <IconChart size={14} /> : <IconTable size={14} />}
                    {showDataTable ? "Show Chart" : "Table Fallback"}
                </Button>
            </div>

            {showDataTable ? (
                <div className="table-wrap table-scroll-y">
                    <table className="data-table">
                        <thead>
                            <tr>
                                <th scope="col">Label</th>
                                {rawDatasets.map((ds, i) => (
                                    <th key={i} scope="col" className="num">
                                        {ds.label || `Series ${i + 1}`}
                                    </th>
                                ))}
                            </tr>
                        </thead>
                        <tbody>
                            {labels.map((lbl, rIdx) => (
                                <tr key={rIdx}>
                                    <td>{lbl}</td>
                                    {rawDatasets.map((ds, cIdx) => {
                                        const fmt = formatCellValue(ds.data?.[rIdx]);
                                        return (
                                            <td key={cIdx} className="num">
                                                {fmt.isNull ? <span className="cell-null">NULL</span> : fmt.text}
                                            </td>
                                        );
                                    })}
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            ) : (
                <div className="card card-compact" style={{ background: "#ffffff" }}>
                    <div className="chart-box" role="img" aria-label={`${chartType} chart of ${primarySeriesLabel}`}>
                        {chartType === "bar" && <Bar data={chartData} options={options} />}
                        {chartType === "line" && <Line data={chartData} options={options} />}
                        {chartType === "pie" && <Pie data={chartData} options={options} />}
                    </div>
                </div>
            )}
        </div>
    );
}
