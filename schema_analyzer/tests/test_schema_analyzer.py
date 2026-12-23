import sqlite3

from intelligence.schema_analyzer import SchemaAnalyzer


def build_db(path):
    conn = sqlite3.connect(path)
    conn.executescript('''
        CREATE TABLE hospital ("NAME " TEXT, AGE INTEGER, CITY TEXT);
        CREATE TABLE hospital_data_1 ("NAME " TEXT, "H.NAME" TEXT, "WARD NO" INTEGER);
        INSERT INTO hospital VALUES
          ('KIRAN', 18, 'VISAKHAPATNAM'),
          ('RAHUL', 20, 'SRIKAKULAM'),
          ('KEERTHI', 10, 'SRIKAKULAM');
        INSERT INTO hospital_data_1 VALUES
          ('KIRAN', 'UJWAL', 12),
          ('RAHUL', 'APOLLO', 13),
          ('KEERTHI', 'INDUS', 18);
    ''')
    conn.commit()
    conn.close()


def test_schema_profile_preserves_exact_names_and_stats(tmp_path):
    db = tmp_path / "test.db"
    build_db(db)
    analyzer = SchemaAnalyzer(str(db))
    profile = analyzer.analyze()
    analyzer.close()

    assert profile["tables"]["hospital"]["row_count"] == 3
    cols = {c["name"]: c for c in profile["tables"]["hospital"]["columns"]}
    assert "NAME " in cols
    assert cols["AGE"]["semantic_type"] == "integer"
    assert cols["CITY"]["null_count"] == 0
    assert cols["NAME "]["uniqueness_ratio"] == 1.0


def test_inferred_relationships_remain_distinct_from_declared(tmp_path):
    db = tmp_path / "test.db"
    build_db(db)
    prior_schema = {"_relationships": [{
        "left_table": "hospital", "left_column": "NAME ",
        "right_table": "hospital_data_1", "right_column": "NAME ",
        "confidence": "high", "cardinality": "one-to-one"
    }]}
    analyzer = SchemaAnalyzer(str(db))
    profile = analyzer.analyze(prior_schema)
    analyzer.close()

    assert profile["relationships"]["declared"] == []
    candidate = profile["relationships"]["inferred_candidates"][0]
    assert candidate["source"] == "inferred_candidate"
    assert candidate["is_declared_foreign_key"] is False
