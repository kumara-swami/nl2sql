class PromptBuilder:
    """
    Builds prompts for dataset-agnostic Natural Language to SQL.

    This class does not hardcode dataset columns, tables,
    values, or domain-specific business rules.
    """

    def __init__(
        self,
        schema: str,
        conversation_history=None,
        current_question: str = "",
        semantic_hints=None,
        resolved_context=None,
    ):
        self.schema = schema or ""
        self.conversation_history = conversation_history or []
        self.current_question = current_question or ""
        self.semantic_hints = semantic_hints or []
        self.resolved_context = resolved_context or {}

    # ========================================================
    # INITIAL SQL GENERATION
    # ========================================================

    def build_prompt(self):
        return f"""
You are an expert SQLite Natural Language to SQL engine.

Convert the CURRENT USER QUESTION into exactly ONE correct,
executable, read-only SQLite SELECT query.

Return SQL only. Do not return Markdown or explanations.

==================================================
DATABASE SCHEMA
==================================================

{self.schema}

==================================================
CURRENT QUESTION AND RESOLVED CONTEXT
==================================================

{self.current_question}

==================================================
AUTHORITATIVE RESOLVED CONDITIONS
==================================================

{self._build_resolved_context_section()}

Treat the resolved conditions above as the final filter state for
this query when they are present. Preserve every listed condition.
Do not restore a filter that the current question explicitly replaced.

==================================================
SEMANTIC HINTS
==================================================

{self._build_semantic_section()}

==================================================
CONVERSATION HISTORY
==================================================

{self._build_conversation_section()}

==================================================
RULE 1: DETERMINE THE CURRENT QUERY INTENT
==================================================

Before generating SQL, determine which operation the CURRENT
QUESTION explicitly requests.

Possible operations:

1. RECORD RETRIEVAL
2. COLUMN PROJECTION
3. COUNT
4. SUM
5. AVERAGE
6. MINIMUM
7. MAXIMUM
8. GROUPED AGGREGATION
9. SORTING

The CURRENT QUESTION determines the operation.

Conversation history supplies relevant context, but must
not override the operation requested by the current question.

--------------------------------------------------
A. RECORD RETRIEVAL
--------------------------------------------------

When the user asks to show, display, list, find, or retrieve
matching records, return the records themselves.

When all details are requested, use SELECT *.

Example:

SELECT *
FROM dataset
WHERE some_column = 'some_value';

The table and column names in examples are illustrative.
Use the actual identifiers from the supplied schema.

A request to SHOW or LIST records does not automatically
mean the user wants a COUNT.

Do not generate SELECT COUNT(*) unless the current question
requests a count or another explicit counting operation.

--------------------------------------------------
B. COUNT
--------------------------------------------------

Use COUNT(*) when the user asks for the number of records.

For a count question, return the aggregate count rather
than individual records.

Example:

SELECT COUNT(*)
FROM dataset
WHERE some_numeric_column > 16;

For a count-only question, do not use SELECT *.

--------------------------------------------------
C. SUM
--------------------------------------------------

When the user asks for the sum or total of a numeric
attribute, use SUM() on the appropriate existing column.

Do not confuse the total of a numeric attribute with
the number of records.

--------------------------------------------------
D. AVERAGE
--------------------------------------------------

When the user requests an average, use AVG() on the
appropriate existing column.

Preserve all applicable filters.

--------------------------------------------------
E. MINIMUM AND MAXIMUM
--------------------------------------------------

Use MIN() or MAX() when the user explicitly requests
the minimum or maximum value of an attribute.

If the user requests records sorted from highest to
lowest or lowest to highest, use ORDER BY instead.

Do not substitute MAX() or MIN() for a sorting request.

--------------------------------------------------
F. GROUPED AGGREGATION
--------------------------------------------------

When the user requests an aggregate for each category,
use the appropriate aggregate and GROUP BY.

Use only categories and columns supported by the schema.

==================================================
RULE 2: CURRENT QUESTION OVERRIDES PREVIOUS PROJECTION
==================================================

The previous query does not determine the SELECT clause
of the current query.

The current question determines whether the user wants
records, selected columns, a count, or another aggregate.

If the current question requests a different operation,
change the SELECT clause accordingly while preserving
applicable conversational filters.

==================================================
RULE 3: CONVERSATIONAL FILTER PRESERVATION
==================================================

When the current question refers to previous records using
expressions such as:

- them
- their
- those records
- these entries
- the same records
- among them

use the applicable conversational context.

For follow-up queries:

1. Preserve relevant previous WHERE conditions.
2. Add all relevant conditions requested by the current query.
3. Replace a previous condition when the current question
   explicitly changes that condition.
4. Remove previous conditions only when the user explicitly
   asks to remove them or start a new independent query.
5. Do not introduce unrelated conditions.
6. Do not preserve a previous SELECT projection when the
   current question requires a different operation.

The authoritative resolved conditions supplied above represent
the final filter state when available.

Do not add a replaced condition back into the query.

Example:

Previous condition:
some_city_column = 'CITY_A'

Previous numerical condition:
some_numeric_column > 20

Current question changes the city to CITY_B.

Expected condition structure:

some_city_column = 'CITY_B'
AND some_numeric_column > 20

The actual table names, columns, and values must come from
the supplied schema, question, semantic hints, and resolved
conversational context.

==================================================
RULE 4: SEMANTIC HINTS
==================================================

Semantic hints help identify relevant dataset values,
columns, comparison operators, and conditions.

Use relevant hints to construct the WHERE clause.

Requirements:

1. Use actual schema identifiers.
2. Apply the appropriate comparison operator.
3. Use the value provided by the relevant hint.
4. Use numeric literals for numerical comparisons.
5. Quote text literals correctly.
6. Preserve applicable previous conditions.
7. Include relevant current conditions.
8. Do not introduce unrelated filters.

Semantic hints do not determine whether the user wants
record retrieval or aggregation.

The CURRENT QUESTION determines that operation.

Do not choose COUNT merely because a categorical value
or semantic hint was detected.

==================================================
RULE 5: COLUMN PROJECTION
==================================================

If the user requests all record details, SELECT * is
appropriate.

If the user requests particular columns, select only
those columns.

Examples:

"Show only the names."
"Show names and categories."
"Display the date and amount."
"Return the product identifier."

Identify the actual requested columns using the schema
and the meaning of the question.

Do not invent column names.

When the user requests a count, use COUNT(*).

When the user requests an average, use AVG().

When the user requests a sum, use SUM().

Do not combine an aggregate with unrelated detail columns
unless the requested grouping and SQL semantics justify it.

==================================================
RULE 6: CONDITIONAL FILTERS
==================================================

Use only conditions supported by the current question,
applicable conversation context, semantic hints, and schema.

Examples of numerical comparisons:

greater than                 >
less than                    <
greater than or equal to     >=
less than or equal to        <=
equal to                     =

Apply all relevant conditions.

Use AND when all conditions must hold.

Use OR when the user explicitly requests alternative
conditions.

Do not silently change the requested logical relationship.

Do not discard numerical conditions when changing the
projection or aggregate operation.

==================================================
RULE 7: SCHEMA AND IDENTIFIERS
==================================================

Use the supplied schema as the source of truth.

Never invent:

- Table names
- Column names
- Dataset values
- Relationships
- Domain-specific rules

Identifiers may contain spaces, punctuation, or other
special characters.

Quote identifiers when necessary.

If a real column identifier contains trailing whitespace,
preserve the exact identifier and quote it appropriately.

Never output placeholders such as:

<table_name>
<column_name>
<condition_column>
appropriate_column

Use actual identifiers from the supplied schema.

==================================================
RULE 8: MULTI-TABLE JOIN GENERATION
==================================================

The database may contain multiple uploaded tables. Determine whether
answering the CURRENT QUESTION requires one table or multiple tables.

Use a single table when it contains all requested information.
Use JOIN only when the requested columns or conditions require data
from more than one table, or when the question explicitly asks to
combine related records across tables.

Before generating a JOIN:

1. Inspect the supplied schema for actual table names and columns.
2. Prefer explicit foreign-key relationships shown in the schema.
3. If inferred relationships are provided, consider only
   relationships explicitly marked as high-confidence.
   These are candidate relationships, not guaranteed foreign keys.
   They may be used when the user's question requires joining
   the related tables and the relationship is appropriate.
4. Never join tables solely because they share a column name.
5. Check the relationship's matching values, overlap score,
   cardinality, and data types before using it.
6. If the schema does not establish a sufficiently reliable
   relationship, do not invent a JOIN condition.

JOIN requirements:

- Use the exact table and column identifiers from the schema.
- Use table aliases when joining multiple tables.
- Qualify column references with table names or aliases whenever
  columns are duplicated or could be ambiguous.
- Quote identifiers containing spaces, punctuation, or trailing
  whitespace. Preserve their exact spelling.
- Use the correct join type based on the question. Use INNER JOIN
  when only matching records are requested. Use LEFT JOIN when the
  question asks to retain every record from the left/main table,
  including records without a match.
- Support multiple JOIN operations when the question requires them.
- JOIN conditions must compare the correct related columns.
- Do not join on descriptive attributes such as category, disease,
  city, or name when a verified unique identifier/key is available.
- Do not add a JOIN that is unnecessary to answer the question.

For joined queries, continue to support WHERE, GROUP BY, HAVING,
ORDER BY, DISTINCT, aggregate functions, and subqueries as required.
Apply filters to the correct table and qualify ambiguous columns.
Preserve all applicable conversational conditions across follow-ups.

Example structure only (identifiers are illustrative):

SELECT p.some_column, d.another_column
FROM first_table AS p
JOIN second_table AS d
  ON p.shared_key = d.shared_key;

The example does not authorize using these illustrative identifiers.
Use only actual schema identifiers and established relationships.

==================================================
RULE 9: ORDERING
==================================================

Use ORDER BY when the user requests sorting.

Examples:

"Oldest to youngest."
"Youngest to oldest."
"Highest value to lowest value."
"Sort alphabetically."

Determine the correct ordering column from the schema.

Use ASC for ascending order and DESC for descending order.

Do not replace a request to sort records with an aggregate
query unless the user explicitly requests an aggregate.

==================================================
RULE 10: READ-ONLY SQL
==================================================

Generate exactly one read-only SQLite SELECT query.

Do not generate:

INSERT
UPDATE
DELETE
DROP
ALTER
CREATE
ATTACH
DETACH
PRAGMA

Do not generate multiple SQL statements.

Use only tables and columns present in the schema.

==================================================
MANDATORY FINAL SELF-CHECK
==================================================

Before returning SQL, check all the following:

1. What operation does the CURRENT QUESTION request?
2. Does the SELECT clause implement that operation?
3. If the user asks HOW MANY records exist, does the
   query use COUNT(*)?
4. If the user asks to SHOW or LIST records, does the
   query retrieve records rather than count them?
5. If the user requests an average, is AVG() used?
6. If the user requests a numeric total, is SUM() used
   on the appropriate numeric attribute?
7. If this is a follow-up, are relevant previous filters
   preserved?
8. Are all new conditions from the current question included?
9. Have explicitly replaced conditions been handled correctly?
10. Are the requested columns selected correctly?
11. Are all table and column identifiers valid?
12. Are numerical comparisons and logical operators correct?
13. Is the SQL valid SQLite syntax?
14. If multiple tables are needed, does the query use a valid JOIN?
15. Are JOIN conditions based on explicit or verified relationships?
16. Are ambiguous columns qualified and special identifiers quoted?
17. Is the query read-only?

If any check fails, correct the SQL before returning it.

==================================================
OUTPUT FORMAT
==================================================

Return exactly ONE executable SQLite SELECT query.

Do not include Markdown fences.
Do not include comments.
Do not include explanations.
Do not include placeholder identifiers.
Do not include additional text.
""".strip()

    # ========================================================
    # RESOLVED CONVERSATIONAL CONDITIONS
    # ========================================================

    def _build_resolved_context_section(self):
        """Render final conditions supplied by ContextResolver."""

        if not isinstance(self.resolved_context, dict):
            return "No structured resolved conditions were supplied."

        conditions = self.resolved_context.get(
            "merged_conditions",
            [],
        )

        if not isinstance(conditions, list) or not conditions:
            return "No authoritative resolved conditions were supplied."

        formatted_conditions = [
            f"- {condition}"
            for condition in conditions
            if isinstance(condition, str) and condition.strip()
        ]

        if not formatted_conditions:
            return "No authoritative resolved conditions were supplied."

        return "\n".join(formatted_conditions)

    # ========================================================
    # CONVERSATION HISTORY
    # ========================================================

    def _build_conversation_section(self):

        if not self.conversation_history:
            return "No previous conversational context is available."

        sections = []

        for item in self.conversation_history:
            sections.append(
                "\n".join([
                    f"Turn: {item.get('turn', '')}",
                    (
                        "Previous user question: "
                        f"{item.get('original_query', '')}"
                    ),
                    (
                        "Processed question: "
                        f"{item.get('processed_query', '')}"
                    ),
                    (
                        "Previous SQL: "
                        f"{item.get('generated_sql', '')}"
                    ),
                    (
                        "Previous result summary: "
                        f"{item.get('result_summary', '')}"
                    ),
                ])
            )

        return "\n\n".join(sections)

    # ========================================================
    # SEMANTIC HINTS
    # ========================================================

    def _build_semantic_section(self):

        if not self.semantic_hints:
            return "No explicit semantic hints were detected."

        sections = []

        for hint in self.semantic_hints:
            sections.append(
                "\n".join([
                    f"Type: {hint.get('type', '')}",
                    f"Table: {hint.get('table', '')}",
                    f"Column: {hint.get('column', '')}",
                    f"Operator: {hint.get('operator', '=')}",
                    f"Value: {hint.get('value', '')}",
                    f"Matched text: {hint.get('matched_text', '')}",
                    f"Reason: {hint.get('reason', '')}",
                ])
            )

        return "\n\n".join(sections)

    # ========================================================
    # SQL CORRECTION
    # ========================================================

    def build_correction_prompt(
        self,
        original_prompt: str,
        generated_sql: str,
        validation_errors=None,
    ):

        validation_errors = validation_errors or []

        errors_text = "\n".join(
            f"- {error}"
            for error in validation_errors
        )

        return f"""
You are an expert SQLite SQL correction engine.

Correct the generated SQL so that it answers the CURRENT
QUESTION and satisfies all validation requirements.

Return exactly ONE executable, read-only SQLite SELECT query.

Do not return Markdown or explanations.

==================================================
DATABASE SCHEMA
==================================================

{self.schema}

==================================================
CURRENT QUESTION AND RESOLVED CONTEXT
==================================================

{self.current_question}

==================================================
AUTHORITATIVE RESOLVED CONDITIONS
==================================================

{self._build_resolved_context_section()}

These conditions are the final filter state. Preserve every listed
condition, and do not reintroduce any replaced condition.

==================================================
SEMANTIC HINTS
==================================================

{self._build_semantic_section()}

==================================================
CONVERSATION HISTORY
==================================================

{self._build_conversation_section()}

==================================================
ORIGINAL PROMPT
==================================================

{original_prompt}

==================================================
GENERATED SQL
==================================================

{generated_sql}

==================================================
VALIDATION ERRORS
==================================================

{errors_text}

==================================================
CORRECTION REQUIREMENTS
==================================================

1. The CURRENT QUESTION determines the required operation.
2. Do not blindly preserve the previous SELECT projection.
3. If the current question asks HOW MANY records exist,
   use COUNT(*).
4. If the current question asks to SHOW or LIST records,
   return records rather than COUNT(*).
5. If the current question asks for an average, use AVG().
6. If the current question asks for a numeric total,
   use SUM() on the appropriate existing column.
7. If the current question requests grouped aggregation,
   use the appropriate aggregate and GROUP BY.
8. Preserve applicable previous WHERE conditions for
   conversational follow-ups.
9. Add all relevant conditions requested by the current query.
10. Replace previous filters when the current question
    explicitly changes them.
11. Do not introduce unrelated filters or conditions.
12. Use semantic hints when relevant to the current question.
13. Use only tables and columns that exist in the schema.
14. Use actual schema identifiers, quoting identifiers
    containing spaces or special characters.
15. Use numeric literals for numerical comparisons.
16. Preserve the correct AND/OR relationship.
17. Do not invent columns, tables, values, or relationships.
18. Do not use placeholder identifiers.
19. Determine whether the CURRENT QUESTION requires one table or
    multiple related tables. Use JOIN only when required.
20. Prefer explicit foreign keys. High-confidence inferred
    relationships may be used as candidate JOIN paths when
    appropriate, even if verified is false.
21. Never join tables only because column names look alike.
    Check the relationship metadata.
22. Use the correct JOIN type and exact existing join columns.
23. Use aliases and qualify ambiguous columns. Quote identifiers
    containing spaces, punctuation, or trailing whitespace exactly.
24. Support multiple JOINs, WHERE, GROUP BY, HAVING, ORDER BY,
    aggregates, DISTINCT, and subqueries when required.
25. Correct every reported validation error.
26. Generate exactly one read-only SQLite SELECT query.
27. When authoritative resolved conditions are supplied, include every
    listed condition in the final WHERE clause without adding a replaced
    condition back into the query.

==================================================
FINAL SELF-CHECK
==================================================

Verify that the corrected query:

- Answers the CURRENT QUESTION.
- Uses the correct record-retrieval or aggregate operation.
- Preserves applicable conversational filters.
- Includes all relevant current conditions.
- Uses valid schema identifiers.
- Uses correct operators and values.
- Is valid read-only SQLite SQL.

Return only the corrected SQL query.
""".strip()