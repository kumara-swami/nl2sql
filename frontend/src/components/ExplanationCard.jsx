function ExplanationCard({ explanation }) {

    if (!explanation) {
        return null;
    }

    return (
        <section className="card">

            <h2>SQL Explanation</h2>

            {explanation.success ? (
                <p>
                    {explanation.explanation}
                </p>
            ) : (
                <p className="error">
                    {explanation.explanation}
                </p>
            )}

        </section>
    );
}

export default ExplanationCard;