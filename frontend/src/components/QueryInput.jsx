import { useState } from "react";

function QueryInput({
    onQuery,
    loading,
    disabled,
    preferredLanguage = "",
    onLanguageChange = null
}) {

    const [query, setQuery] = useState("");

    const handleSubmit = async (event) => {

        event.preventDefault();

        if (!query.trim()) {
            return;
        }

        await onQuery(
            query.trim(),
            preferredLanguage || null
        );
    };

    return (
        <section className="card">

            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
                <h2>Ask a Question</h2>
                {onLanguageChange && (
                    <label style={{ display: "flex", alignItems: "center", gap: "0.4rem", fontSize: "0.9rem" }}>
                        <span>Response Language:</span>
                        <select
                            aria-label="Response Language"
                            value={preferredLanguage}
                            onChange={(e) => onLanguageChange(e.target.value)}
                            disabled={disabled || loading}
                        >
                            <option value="">Auto (Match Question)</option>
                            <option value="en">English</option>
                            <option value="te">తెలుగు (Telugu)</option>
                            <option value="mixed">Mixed (Telugu-English)</option>
                        </select>
                    </label>
                )}
            </div>

            <form onSubmit={handleSubmit}>

                <textarea
                    value={query}
                    onChange={(event) =>
                        setQuery(event.target.value)
                    }
                    placeholder="Ask in English, Telugu (తెలుగు), or mixed Telugu-English..."
                    disabled={disabled || loading}
                    rows={4}
                />

                <button
                    type="submit"
                    disabled={
                        disabled ||
                        loading ||
                        !query.trim()
                    }
                >
                    {loading
                        ? "Generating..."
                        : "Ask Question"}
                </button>

            </form>

            {disabled && (
                <p>
                    Upload a dataset before asking a question.
                </p>
            )}

        </section>
    );
}

export default QueryInput;