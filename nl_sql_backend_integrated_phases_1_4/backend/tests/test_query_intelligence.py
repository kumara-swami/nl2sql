from intelligence.intent_classifier import IntentClassifier
from intelligence.question_analyzer import QuestionAnalyzer
from intelligence.query_planner import QueryPlanner


def test_intent_classifier_handles_english_aggregation_and_filter():
    result = IntentClassifier().classify("How many patients are older than 16?")
    assert result["primary_intent"] == "count"
    assert "filter" in result["intents"]


def test_intent_classifier_detects_telugu_filter_and_language():
    result = IntentClassifier().classify("విశాఖపట్నం నుండి 16 సంవత్సరాల కంటే ఎక్కువ వయస్సు ఉన్న రోగులను చూపించు")
    assert "filter" in result["intents"]
    assert result["language_hints"]["telugu_script"] is True


def test_question_analyzer_preserves_physical_identifiers():
    schema = {
        "hospital": {"columns": [{"name": "NAME "}, {"name": "AGE"}, {"name": "CITY"}]},
        "hospital_data_1": {"columns": [{"name": "NAME "}, {"name": "H.NAME"}, {"name": "WARD NO"}]},
    }
    result = QuestionAnalyzer(schema).analyze("Show AGE and CITY from hospital")
    assert {x["column"] for x in result["mentioned_columns"]} >= {"AGE", "CITY"}
    assert result["mentioned_tables"] == ["hospital"]


def test_planner_does_not_invent_join_when_no_relationship_exists():
    schema = {"patients": {"columns": [{"name": "patient_id"}]}, "visits": {"columns": [{"name": "visit_id"}]}, "_relationships": []}
    analysis = QuestionAnalyzer(schema).analyze("Show patient_id and visit_id from patients and visits")
    plan = QueryPlanner(schema).build_plan(analysis)
    assert plan["join"]["must_not_invent_key"] is True
    assert plan["needs_clarification"] is True
    assert plan["join"]["relationship_candidates"] == []


def test_planner_carries_inferred_join_as_candidate_not_fact():
    relationship = {"left_table": "hospital", "left_column": "NAME ", "right_table": "hospital_data_1", "right_column": "NAME ", "confidence": "high"}
    schema = {
        "hospital": {"columns": [{"name": "NAME "}, {"name": "AGE"}]},
        "hospital_data_1": {"columns": [{"name": "NAME "}, {"name": "H.NAME"}, {"name": "WARD NO"}]},
        "_relationships": [relationship],
    }
    analysis = QuestionAnalyzer(schema).analyze("Show AGE and WARD NO from hospital and hospital_data_1")
    plan = QueryPlanner(schema).build_plan(analysis)
    assert plan["join"]["required_or_likely"] is True
    assert plan["join"]["relationship_candidates"][0]["left_column"] == "NAME "
    assert any("inferred" in warning.lower() for warning in plan["warnings"])
