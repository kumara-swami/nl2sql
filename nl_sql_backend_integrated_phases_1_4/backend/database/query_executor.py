from sqlalchemy import create_engine, text


class QueryExecutor:

    def __init__(self, database_path: str):
        self.database_path = database_path

        self.database_url = (
            f"sqlite:///{self.database_path}"
        )

        self.engine = create_engine(
            self.database_url
        )


    def execute(self, sql: str):

        if not sql or not sql.strip():
            raise ValueError(
                "SQL query cannot be empty."
            )

        try:

            with self.engine.connect() as connection:

                result = connection.execute(
                    text(sql)
                )

                columns = list(
                    result.keys()
                )

                rows = result.fetchall()

                formatted_rows = [
                    dict(row._mapping)
                    for row in rows
                ]

                return {
                    "success": True,

                    "columns": columns,

                    "rows": formatted_rows,

                    "row_count": len(
                        formatted_rows
                    )
                }

        except Exception as error:

            return {
                "success": False,

                "columns": [],

                "rows": [],

                "row_count": 0,

                "error": str(error)
            }