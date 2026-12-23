from __future__ import annotations

import re
import time
from typing import Any

import requests
import sqlglot


class OllamaConnectionError(RuntimeError):
    """Raised when the local Ollama service cannot be reached."""


class OllamaModelNotFoundError(RuntimeError):
    """Raised when the configured model is not available in Ollama."""


class OllamaTimeoutError(RuntimeError):
    """Raised when an Ollama request exceeds the configured timeout."""


class OllamaInferenceError(RuntimeError):
    """Raised when Ollama returns an error or unusable model output."""


class QwenClient:

    _SQL_START_KEYWORDS = (
        "SELECT",
        "WITH",
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "CREATE",
        "PRAGMA",
        "ATTACH",
        "DETACH",
        "REPLACE",
        "VACUUM",
        "REINDEX",
        "EXPLAIN",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
    )

    def __init__(
        self,
        model_name: str = "qwen2.5:1.5b",
        base_url: str = "http://localhost:11434",
        timeout: float | tuple[float, float] = 120,
        num_ctx: int = 4096,
        keep_alive: str = "15m",
    ):
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")
        self.generate_url = f"{self.base_url}/api/generate"
        self.timeout = timeout
        self.num_ctx = max(512, int(num_ctx))
        self.keep_alive = keep_alive
        self.last_stats: dict[str, Any] = {}

        print(f"QwenClient initialized: {self.model_name}")

    # --------------------------------------------------
    # CHECK OLLAMA
    # --------------------------------------------------

    def check_status(self, timeout: float = 3.0) -> dict[str, Any]:
        """Non-blocking Ollama and model availability check for health endpoints."""
        try:
            response = requests.get(
                f"{self.base_url}/api/tags",
                timeout=timeout,
            )
            response.raise_for_status()
            models = response.json().get("models", [])
            available = any(
                model.get("name") == self.model_name
                for model in models
                if isinstance(model, dict)
            )
            return {
                "connected": True,
                "model_available": available,
                "model": self.model_name,
                "error": None if available else f"Model not found: {self.model_name}",
            }
        except requests.RequestException as error:
            return {
                "connected": False,
                "model_available": False,
                "model": self.model_name,
                "error": str(error),
            }

    def load_model(self) -> None:
        try:
            response = requests.get(
                f"{self.base_url}/api/tags",
                timeout=10,
            )
            response.raise_for_status()
            models = response.json().get("models", [])

            available = any(
                model.get("name") == self.model_name
                for model in models
                if isinstance(model, dict)
            )

            if not available:
                raise OllamaModelNotFoundError(
                    f"Model not found: {self.model_name}. "
                    f"Run: ollama pull {self.model_name}"
                )

            print("Ollama connection successful.")

        except OllamaModelNotFoundError:
            raise
        except requests.RequestException as error:
            raise OllamaConnectionError(
                "Cannot connect to Ollama service."
            ) from error

    # --------------------------------------------------
    # GENERATE SQL
    # --------------------------------------------------

    def generate_sql(
        self,
        prompt: str,
        max_new_tokens: int = 256,
    ) -> str:
        if not prompt or not prompt.strip():
            raise ValueError("Prompt cannot be empty.")

        start_time = time.perf_counter()

        request_payload = {
            "model": self.model_name,
            "prompt": prompt,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0,
                "num_predict": max_new_tokens,
                "num_ctx": self.num_ctx,
            },
        }

        request_timeout = (
            self.timeout
            if isinstance(self.timeout, tuple)
            else (10, self.timeout)
        )

        print(
            f"[OLLAMA] Starting generation. "
            f"Prompt characters: {len(prompt)}"
        )

        try:
            response = requests.post(
                self.generate_url,
                json=request_payload,
                timeout=request_timeout,
            )

            if response.status_code >= 400:
                error_detail = self._extract_ollama_error(response)
                if response.status_code == 404 or "not found" in error_detail.lower():
                    raise OllamaModelNotFoundError(
                        f"Configured model '{self.model_name}' is unavailable in Ollama: {error_detail}"
                    )
                raise OllamaInferenceError(
                    f"Ollama returned HTTP {response.status_code}: {error_detail}"
                )

            try:
                data = response.json()
            except ValueError as error:
                raise OllamaInferenceError(
                    "Ollama returned malformed JSON."
                ) from error

            if not isinstance(data, dict):
                raise OllamaInferenceError("Ollama returned an unexpected response payload.")

            if data.get("error"):
                err_msg = str(data["error"])
                if "not found" in err_msg.lower():
                    raise OllamaModelNotFoundError(err_msg)
                raise OllamaInferenceError(f"Ollama inference error: {err_msg}")

            generated_text = data.get("response", "")
            if not isinstance(generated_text, str):
                raise OllamaInferenceError("Ollama response field must be text.")

            elapsed = time.perf_counter() - start_time

            self.last_stats = {
                "model": self.model_name,
                "prompt_chars": len(prompt),
                "prompt_eval_count": data.get("prompt_eval_count"),
                "eval_count": data.get("eval_count"),
                "load_duration_s": round(data.get("load_duration", 0) / 1e9, 3),
                "prompt_eval_duration_s": round(data.get("prompt_eval_duration", 0) / 1e9, 3),
                "eval_duration_s": round(data.get("eval_duration", 0) / 1e9, 3),
                "total_duration_s": round(data.get("total_duration", 0) / 1e9, 3),
                "elapsed_s": round(elapsed, 3),
                "done": data.get("done"),
                "done_reason": data.get("done_reason"),
            }

            print(
                f"[PERFORMANCE] Generation: {elapsed:.2f}s | "
                f"Input tokens: {data.get('prompt_eval_count', 'N/A')} | "
                f"Output tokens: {data.get('eval_count', 'N/A')} | "
                f"Load: {self.last_stats['load_duration_s']:.2f}s"
            )

            sql = self.clean_sql(generated_text)
            if not sql:
                raise OllamaInferenceError(
                    "Qwen returned an empty SQL response."
                )

            return sql

        except (
            OllamaConnectionError,
            OllamaModelNotFoundError,
            OllamaTimeoutError,
            OllamaInferenceError,
        ):
            raise

        except requests.Timeout as error:
            elapsed = time.perf_counter() - start_time
            self.last_stats = {
                "model": self.model_name,
                "prompt_chars": len(prompt),
                "elapsed_s": round(elapsed, 3),
                "error": "timeout",
            }
            print(f"[OLLAMA TIMEOUT] After {elapsed:.2f}s")
            raise OllamaTimeoutError(
                f"Ollama generation timed out after {elapsed:.1f}s. "
                "Try simplifying the question or reducing schema scope."
            ) from error

        except requests.ConnectionError as error:
            self.last_stats = {
                "model": self.model_name,
                "prompt_chars": len(prompt),
                "error": "connection_error",
            }
            raise OllamaConnectionError(
                "Cannot connect to local Ollama service. Ensure Ollama is running."
            ) from error

        except requests.RequestException as error:
            raise OllamaInferenceError(
                f"Ollama request failed: {error}"
            ) from error

    @staticmethod
    def _extract_ollama_error(response: requests.Response) -> str:
        try:
            payload = response.json()
            if isinstance(payload, dict) and payload.get("error"):
                return str(payload["error"])
        except ValueError:
            pass
        text = (response.text or "").strip()
        return text[:200] if text else response.reason or "Unknown Ollama error"

    # --------------------------------------------------
    # CLEAN SQL
    # --------------------------------------------------

    def clean_sql(self, sql: str) -> str:
        if not sql or not isinstance(sql, str):
            return ""

        sql = sql.strip()
        if not sql:
            return ""

        # Strip markdown fences while preserving inner content.
        sql = re.sub(
            r"```(?:sql)?\s*|```",
            "",
            sql,
            flags=re.IGNORECASE,
        ).strip()

        if not sql:
            return ""

        # Preserve clarification markers before scanning for SELECT/WITH so
        # explanatory words like "SELECT" in a clarification reply do not
        # accidentally strip NEEDS_CLARIFICATION.
        if re.search(r"\bNEEDS_CLARIFICATION\b", sql, flags=re.IGNORECASE):
            return "NEEDS_CLARIFICATION"

        match = re.search(
            r"\b(SELECT|WITH)\b",
            sql,
            flags=re.IGNORECASE,
        )

        if match:
            sql = sql[match.start():].strip()

        if ";" in sql:
            first_part, remainder = sql.split(";", 1)
            remainder_stripped = remainder.strip()

            if not remainder_stripped:
                return first_part.strip() + ";"

            # If multiple SQL statements are present, preserve all of them so
            # SQLValidationGate / SQLValidator rejects the multi-statement output.
            if self._contains_additional_sql_statement(sql, remainder_stripped):
                return sql.strip()

            # Trailing text is non-SQL commentary after a single statement.
            return first_part.strip() + ";"

        return sql.strip()

    def _contains_additional_sql_statement(
        self,
        full_sql: str,
        remainder: str,
    ) -> bool:
        try:
            statements = [
                stmt
                for stmt in sqlglot.parse(full_sql, read="sqlite")
                if stmt is not None
            ]
            if len(statements) > 1:
                return True
        except Exception:
            pass

        keyword_pattern = (
            r"^(?:"
            + "|".join(self._SQL_START_KEYWORDS)
            + r")\b"
        )
        return bool(
            re.match(keyword_pattern, remainder, flags=re.IGNORECASE)
        )
