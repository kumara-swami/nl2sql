import sqlite3

from execution.query_executor import QueryExecutor
from verification.result_verifier import ResultVerifier
from verification.answer_generator import AnswerGenerator


def make_db(path):
    conn = sqlite3.connect(path)
    conn.executescript('''
        CREATE TABLE hospital ("NAME " TEXT, AGE INTEGER, CITY TEXT, DISEASE TEXT);
        CREATE TABLE hospital_data_1 ("NAME " TEXT, DISEASE TEXT, "H.NAME" TEXT, "WARD NO" INTEGER);
        INSERT INTO hospital VALUES
          ('KIRAN',18,'VISAKHAPATNAM','FEVER'), ('RAHUL',20,'SRIKAKULAM','COLD'),
          ('KEERTHI',10,'SRIKAKULAM','CUFF'), ('SRUTHI',15,'VISAKHAPATNAM','COLD'),
          ('RAKESH',12,'VIZIANAGARAM','TYPHOID'), ('RAMU',25,'GUNTUR','MALARIA'),
          ('SRIMUKHI',19,'GUNTUR','FEVER');
        INSERT INTO hospital_data_1 VALUES
          ('KIRAN','FEVER','UJWAL',12), ('RAHUL','COLD','APOLLO',13),
          ('KEERTHI','CUFF','INDUS',18), ('SRUTHI','COLD','MEDICOVER',17),
          ('RAKESH','TYPHOID','QUEENS NRI',22), ('RAMU','MALARIA','MY CURE',8),
          ('SRIMUKHI','FEVER','SEVENHILLS',19);
    ''')
    conn.commit(); conn.close()


def test_hospital_join_golden(tmp_path):
    db = tmp_path / 'hospital.db'; make_db(db)
    sql = '''SELECT h."NAME ", hd."H.NAME", hd."WARD NO"
             FROM hospital h JOIN hospital_data_1 hd ON h."NAME " = hd."NAME "
             WHERE h.AGE > 16 ORDER BY h."NAME "'''
    result = QueryExecutor(db).execute(sql)
    expected = {
        'columns': ['NAME ', 'H.NAME', 'WARD NO'],
        'rows': [
            {'NAME ': 'KIRAN', 'H.NAME': 'UJWAL', 'WARD NO': 12},
            {'NAME ': 'RAHUL', 'H.NAME': 'APOLLO', 'WARD NO': 13},
            {'NAME ': 'RAMU', 'H.NAME': 'MY CURE', 'WARD NO': 8},
            {'NAME ': 'SRIMUKHI', 'H.NAME': 'SEVENHILLS', 'WARD NO': 19},
        ]}
    assert result['success'] is True
    verification = ResultVerifier().verify(result, expected=expected)
    assert verification['verified'] is True
    answer = AnswerGenerator().generate('patients older than 16', result, verification)
    assert answer['success'] is True
    assert answer['row_count'] == 4


def test_telugu_city_filter_golden(tmp_path):
    db = tmp_path / 'hospital.db'; make_db(db)
    result = QueryExecutor(db).execute('SELECT "NAME ", AGE FROM hospital WHERE CITY = ?'.replace('?', "'VISAKHAPATNAM'"))
    expected = {'columns': ['NAME ', 'AGE'], 'rows': [
        {'NAME ': 'KIRAN', 'AGE': 18}, {'NAME ': 'SRUTHI', 'AGE': 15}]}
    assert ResultVerifier().verify(result, expected=expected)['verified'] is True


def test_write_statement_is_denied(tmp_path):
    db = tmp_path / 'hospital.db'; make_db(db)
    result = QueryExecutor(db).execute("DELETE FROM hospital")
    assert result['success'] is False
    check = sqlite3.connect(db).execute('SELECT COUNT(*) FROM hospital').fetchone()[0]
    assert check == 7


def test_multiple_statements_are_denied(tmp_path):
    db = tmp_path / 'hospital.db'; make_db(db)
    result = QueryExecutor(db).execute('SELECT * FROM hospital; DELETE FROM hospital')
    assert result['success'] is False


def test_row_limit_is_reported(tmp_path):
    db = tmp_path / 'hospital.db'; make_db(db)
    result = QueryExecutor(db, max_rows=3).execute('SELECT * FROM hospital')
    assert result['success'] is True
    assert result['row_count'] == 3
    assert result['truncated'] is True


def test_verifier_does_not_claim_semantic_proof_without_golden(tmp_path):
    db = tmp_path / 'hospital.db'; make_db(db)
    result = QueryExecutor(db).execute('SELECT * FROM hospital')
    verification = ResultVerifier().verify(result)
    assert verification['verified'] is True
    assert verification['status'] == 'integrity_checked_semantics_unproven'
