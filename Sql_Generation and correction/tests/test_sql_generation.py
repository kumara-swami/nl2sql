import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from sql.sql_generator import SQLGenerator
from sql.sql_corrector import SQLCorrector
from sql.sql_validation_gate import SQLValidationGate


class FakeLLM:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []
    def generate_sql(self, prompt, max_new_tokens=256):
        self.calls.append((prompt, max_new_tokens))
        return self.responses.pop(0)


SCHEMA = {"people": {"columns": [{"name": "Full Name"}, {"name": "Age"}]}}
PLAN = {"operation": "filter", "needs_clarification": False, "warnings": []}


def test_prompt_preserves_exact_identifiers_and_meaning_rules():
    prompt = SQLGenerator.build_prompt("show Full Name", PLAN, SCHEMA)
    assert '"Full Name"' in prompt
    assert "SELECT * unless" in prompt
    assert "read-only" in prompt


def test_generator_passes_structured_plan_and_token_budget():
    llm = FakeLLM(["SELECT \"Full Name\" FROM people"])
    result = SQLGenerator(llm, max_new_tokens=300).generate("show names", PLAN, SCHEMA)
    assert result.startswith("SELECT")
    assert llm.calls[0][1] == 300
    assert '"operation": "filter"' in llm.calls[0][0]


def test_generator_stops_when_plan_requires_clarification():
    llm = FakeLLM()
    with pytest.raises(ValueError, match="clarification"):
        SQLGenerator(llm).generate("show names", {**PLAN, "needs_clarification": True}, SCHEMA)
    assert not llm.calls


class FakeValidator:
    def __init__(self, sql, schema): self.sql = sql
    def validate(self): return {"valid": self.sql.startswith("SELECT"), "error": "bad syntax"}
    def is_read_only(self): return self.sql.startswith("SELECT")
    def validate_schema(self): return {"valid": "Unknown" not in self.sql, "error": "unknown column"}


def test_gate_rejects_non_select_and_schema_errors():
    gate = SQLValidationGate(SCHEMA, FakeValidator)
    assert not gate.validate("DELETE FROM people")["valid"]
    assert gate.validate("SELECT Age FROM people")["valid"]
    assert gate.validate("SELECT Unknown FROM people")["stage"] == "schema"


def test_corrector_only_accepts_repaired_query_after_gate():
    llm = FakeLLM(["SELECT Age FROM people"])
    corrector = SQLCorrector(llm, max_attempts=1, validator_factory=FakeValidator)
    result = corrector.correct("show ages", PLAN, SCHEMA, "SELECT Unknown FROM people")
    assert result["valid"]
    assert result["sql"] == "SELECT Age FROM people"
    assert result["attempts"] == 1


def test_corrector_does_not_retry_beyond_limit():
    llm = FakeLLM(["DELETE FROM people"])
    corrector = SQLCorrector(llm, max_attempts=1, validator_factory=FakeValidator)
    result = corrector.correct("show ages", PLAN, SCHEMA, "SELECT Unknown FROM people")
    assert not result["valid"]
    assert result["attempts"] == 1
