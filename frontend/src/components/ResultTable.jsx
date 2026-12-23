function ResultTable({ result }) {

    if (!result) {
        return null;
    }

    if (!result.success) {

        return (
            <section className="card">

                <h2>Results</h2>

                <p className="error">
                    {result.error ||
                        "Query execution failed."}
                </p>

            </section>
        );
    }

    if (!result.rows?.length) {

        return (
            <section className="card">

                <h2>Results</h2>

                <p>
                    No records were returned.
                </p>

            </section>
        );
    }

    return (
        <section className="card">

            <h2>Results</h2>

            <p>
                Rows returned:{" "}
                <strong>{result.row_count}</strong>
            </p>

            <div className="table-container">

                <table>

                    <thead>

                        <tr>
                            {result.columns.map(
                                (column) => (
                                    <th key={column}>
                                        {column}
                                    </th>
                                )
                            )}
                        </tr>

                    </thead>

                    <tbody>

                        {result.rows.map(
                            (row, rowIndex) => (

                                <tr key={rowIndex}>

                                    {result.columns.map(
                                        (column) => (

                                            <td
                                                key={column}
                                            >
                                                {String(
                                                    row[column] ?? ""
                                                )}
                                            </td>

                                        )
                                    )}

                                </tr>

                            )
                        )}

                    </tbody>

                </table>

            </div>

        </section>
    );
}

export default ResultTable;