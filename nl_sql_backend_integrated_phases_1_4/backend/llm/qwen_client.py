import re
import time

import requests


class QwenClient:

    def __init__(
        self,
        model_name: str = "qwen2.5:1.5b",
        base_url: str = "http://localhost:11434"
    ):
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")
        self.generate_url = (
            f"{self.base_url}/api/generate"
        )

        self.timeout = 180

        print(
            f"QwenClient initialized using Ollama: "
            f"{self.model_name}"
        )

    # --------------------------------------------------
    # CHECK OLLAMA CONNECTION
    # --------------------------------------------------

    def load_model(self):

        """
        Ollama manages model loading internally.
        This method checks whether Ollama is reachable.
        """

        try:
            response = requests.get(
                f"{self.base_url}/api/tags",
                timeout=10
            )

            response.raise_for_status()

            available_models = response.json().get(
                "models", []
            )

            model_names = [
                model.get("name", "")
                for model in available_models
            ]

            model_available = any(
                name == self.model_name
                or name.startswith(
                    self.model_name + ":"
                )
                for name in model_names
            )

            if not model_available:
                raise RuntimeError(
                    f"Model '{self.model_name}' was not "
                    f"found in Ollama. Run:\n"
                    f"ollama pull {self.model_name}"
                )

            print(
                "Ollama connection successful."
            )

            print(
                f"Model available: {self.model_name}"
            )

        except requests.RequestException as error:

            raise RuntimeError(
                "Could not connect to Ollama. "
                "Make sure Ollama is installed and running. "
                "Check http://localhost:11434"
            ) from error

    # --------------------------------------------------
    # GENERATE SQL
    # --------------------------------------------------

    def generate_sql(
        self,
        prompt: str,
        max_new_tokens: int = 96
    ):

        if not prompt or not prompt.strip():

            raise ValueError(
                "Prompt cannot be empty."
            )

        start_time = time.perf_counter()

        system_prompt = """
You are an expert Text-to-SQL system.

Convert the user's natural-language question into
a valid SQLite SQL query.

Rules:
1. Use only the tables and columns provided in the schema.
2. Use the current dataset's actual column names.
3. Preserve relevant conditions from conversation context.
4. Do not invent columns, tables, or data values.
5. Generate read-only SQL queries only.
6. Return only the SQL query.
7. Do not include markdown or explanations.
"""

        request_payload = {
            "model": self.model_name,
            "system": system_prompt,
            "prompt": prompt,
            "stream": False,
            "keep_alive": "10m",
            "options": {
                "temperature": 0,
                "num_predict": max_new_tokens
            }
        }

        try:

            response = requests.post(
                self.generate_url,
                json=request_payload,
                timeout=self.timeout
            )

            response.raise_for_status()

            response_data = response.json()

            generated_text = response_data.get(
                "response", ""
            )

            sql = self.clean_sql(
                generated_text
            )

            total_time = (
                time.perf_counter() - start_time
            )

            print(
                f"[PERFORMANCE] Ollama SQL generation: "
                f"{total_time:.2f} seconds"
            )

            if response_data.get(
                "eval_count"
            ) is not None:

                print(
                    "[PERFORMANCE] Generated tokens: "
                    f"{response_data['eval_count']}"
                )

            if response_data.get(
                "prompt_eval_count"
            ) is not None:

                print(
                    "[PERFORMANCE] Input tokens: "
                    f"{response_data['prompt_eval_count']}"
                )

            if not sql:

                raise RuntimeError(
                    "Qwen did not generate a valid SQL query."
                )

            return sql

        except requests.Timeout as error:

            raise RuntimeError(
                "Ollama request timed out. "
                "Check whether the model is still generating "
                "and try again."
            ) from error

        except requests.RequestException as error:

            raise RuntimeError(
                "Failed to generate SQL through Ollama. "
                f"Details: {error}"
            ) from error

    # --------------------------------------------------
    # CLEAN SQL OUTPUT
    # --------------------------------------------------

    def clean_sql(
        self,
        sql: str
    ):

        if not sql:
            return ""

        sql = sql.strip()

        # Remove SQL markdown fences.
        sql = re.sub(
            r"```sql\s*",
            "",
            sql,
            flags=re.IGNORECASE
        )

        sql = re.sub(
            r"```\s*",
            "",
            sql
        )

        sql = sql.strip()

        # Remove introductory text before the SQL query.
        sql_match = re.search(
            r"\b(SELECT|WITH)\b",
            sql,
            flags=re.IGNORECASE
        )

        if sql_match:

            sql = sql[
                sql_match.start():
            ]

        sql = sql.strip()

        # Keep only the first SQL statement.
        if ";" in sql:

            sql = (
                sql.split(";", 1)[0]
                + ";"
            )

        return sql.strip()