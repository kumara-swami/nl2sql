function SQLDisplay({ sql }) {

    if (!sql) {
        return null;
    }

    return (
        <section className="card">

            <h2>Generated SQL</h2>

            <pre className="sql-block">
                {sql}
            </pre>

        </section>
    );
}

export default SQLDisplay;