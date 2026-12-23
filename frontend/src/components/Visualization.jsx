import {
    Chart as ChartJS,
    CategoryScale,
    LinearScale,
    BarElement,
    ArcElement,
    PointElement,
    LineElement,
    Tooltip,
    Legend
} from "chart.js";

import {
    Bar,
    Pie,
    Line
} from "react-chartjs-2";


ChartJS.register(
    CategoryScale,
    LinearScale,
    BarElement,
    ArcElement,
    PointElement,
    LineElement,
    Tooltip,
    Legend
);


function Visualization({ visualization }) {

    if (!visualization) {
        return null;
    }


    if (!visualization.success) {
        return (
            <section className="card">

                <h2>
                    Visualization
                </h2>

                <p className="error">
                    Unable to generate visualization.
                </p>

            </section>
        );
    }


    if (!visualization.visualizable) {
        return (
            <section className="card">

                <h2>
                    Visualization
                </h2>

                <p>
                    {visualization.message}
                </p>

            </section>
        );
    }


    /*
     * Single-value result
     *
     * Example:
     * SELECT AVG(age) AS average_age
     * FROM dataset;
     */
    if (
        visualization.chart_type ===
        "single_value"
    ) {

        const label =
            visualization.labels?.[0] ||
            "Value";

        const value =
            visualization.datasets?.[0]?.data?.[0];

        return (
            <section className="card">

                <h2>
                    Result Summary
                </h2>

                <div className="stat-card">

                    <span className="stat-label">
                        {label}
                    </span>

                    <strong className="stat-value">
                        {value}
                    </strong>

                </div>

            </section>
        );
    }


    const chartData = {
        labels:
            visualization.labels || [],

        datasets:
            visualization.datasets || []
    };


    const chartOptions = {
        responsive: true,

        maintainAspectRatio: false,

        plugins: {
            legend: {
                display:
                    visualization.chart_type ===
                    "pie"
            }
        }
    };


    return (
        <section className="card">

            <h2>
                Visualization
            </h2>

            <div className="chart-container">

                {visualization.chart_type ===
                    "pie" && (

                    <Pie
                        data={chartData}
                        options={chartOptions}
                    />

                )}


                {visualization.chart_type ===
                    "bar" && (

                    <Bar
                        data={chartData}
                        options={chartOptions}
                    />

                )}


                {visualization.chart_type ===
                    "line" && (

                    <Line
                        data={chartData}
                        options={chartOptions}
                    />

                )}

            </div>

        </section>
    );
}


export default Visualization;