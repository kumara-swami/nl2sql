from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402


class AggregationResolutionTests(unittest.TestCase):
    def setUp(self):
        self.student_schema = {
            "dataset": {
                "columns": [
                    {"name": "student_id", "type": "INTEGER"},
                    {"name": "name", "type": "TEXT"},
                    {"name": "age", "type": "INTEGER"},
                    {"name": "department", "type": "TEXT"},
                    {"name": "marks", "type": "INTEGER"},
                ]
            }
        }
        self.hr_schema = {
            "employees": {
                "columns": [
                    {"name": "employee_id", "type": "INTEGER"},
                    {"name": "designation", "type": "TEXT"},
                    {"name": "salary", "type": "REAL"},
                    {"name": "quantity", "type": "INTEGER"},
                    {"name": "age", "type": "INTEGER"},
                ]
            }
        }

    def test_1_average_marks_filtered_by_department(self):
        q = "What is the average marks of students in the CSE department?"
        hints = [{"type": "categorical_value", "table": "dataset", "column": "department", "operator": "=", "value": "CSE"}]
        resolved = main._resolve_aggregation_column(q, self.student_schema, semantic_hints=hints)
        self.assertEqual(resolved, "marks")
        res = main._validate_aggregation_intent(
            "SELECT AVG(dataset.marks) AS average_marks FROM dataset WHERE dataset.department = 'CSE';",
            q,
            self.student_schema,
            semantic_hints=hints,
        )
        self.assertTrue(res["valid"], res)

    def test_2_maximum_salary_filtered_by_designation(self):
        q = "What is the maximum salary for Manager designation?"
        hints = [{"type": "categorical_value", "table": "employees", "column": "designation", "operator": "=", "value": "Manager"}]
        resolved = main._resolve_aggregation_column(q, self.hr_schema, semantic_hints=hints)
        self.assertEqual(resolved, "salary")
        res = main._validate_aggregation_intent(
            "SELECT MAX(salary) FROM employees WHERE designation = 'Manager';",
            q,
            self.hr_schema,
            semantic_hints=hints,
        )
        self.assertTrue(res["valid"], res)

    def test_3_minimum_age(self):
        q = "What is the minimum age of students?"
        self.assertEqual(main._resolve_aggregation_column(q, self.student_schema), "age")
        res = main._validate_aggregation_intent("SELECT MIN(age) FROM dataset;", q, self.student_schema)
        self.assertTrue(res["valid"], res)

    def test_4_total_quantity(self):
        q = "What is the total quantity?"
        self.assertEqual(main._resolve_aggregation_column(q, self.hr_schema), "quantity")
        res = main._validate_aggregation_intent("SELECT SUM(quantity) FROM employees;", q, self.hr_schema)
        self.assertTrue(res["valid"], res)

    def test_5_count_aggregation(self):
        q = "How many students are in CSE department?"
        res = main._validate_aggregation_intent(
            "SELECT COUNT(*) FROM dataset WHERE department = 'CSE';",
            q,
            self.student_schema,
        )
        self.assertTrue(res["valid"], res)

    def test_6_multiple_numeric_columns_in_same_table(self):
        q = "What is the average marks where age > 20?"
        hints = [{"type": "numeric_condition", "table": "dataset", "column": "age", "operator": ">", "value": 20}]
        resolved = main._resolve_aggregation_column(q, self.student_schema, semantic_hints=hints)
        self.assertEqual(resolved, "marks")
        res = main._validate_aggregation_intent(
            "SELECT AVG(marks) FROM dataset WHERE age > 20;",
            q,
            self.student_schema,
            semantic_hints=hints,
        )
        self.assertTrue(res["valid"], res)

    def test_7_numeric_and_categorical_columns_different_name_lengths(self):
        # "designation" (11 chars) > "age" (3 chars); numeric "age" must win for AVG/MIN/MAX.
        q = "What is the average age by designation?"
        self.assertEqual(main._resolve_aggregation_column(q, self.hr_schema), "age")

    def test_8_ambiguous_aggregation_target_preserved(self):
        q_tied = "What is the average of age and marks?"
        self.assertIsNone(main._resolve_aggregation_column(q_tied, self.student_schema))
        res_tied = main._validate_aggregation_intent("SELECT AVG(age) FROM dataset;", q_tied, self.student_schema)
        self.assertFalse(res_tied["valid"])

        q_unspec = "What is the average?"
        self.assertIsNone(main._resolve_aggregation_column(q_unspec, self.student_schema))
        res_unspec = main._validate_aggregation_intent("SELECT AVG(marks) FROM dataset;", q_unspec, self.student_schema)
        self.assertFalse(res_unspec["valid"])

    def test_9_invalid_aggregation_column_rejected(self):
        q = "What is the average department?"
        res = main._validate_aggregation_intent(
            "SELECT AVG(department) FROM dataset;",
            q,
            self.student_schema,
        )
        self.assertFalse(res["valid"])

        q_marks = "What is the average marks?"
        res_wrong = main._validate_aggregation_intent(
            "SELECT AVG(age) FROM dataset;",
            q_marks,
            self.student_schema,
        )
        self.assertFalse(res_wrong["valid"])


class ProjectionDuringSortingTests(unittest.TestCase):
    def setUp(self):
        self.student_schema = {
            "dataset": {
                "columns": [
                    {"name": "student_id", "type": "INTEGER"},
                    {"name": "name", "type": "TEXT"},
                    {"name": "age", "type": "INTEGER"},
                    {"name": "department", "type": "TEXT"},
                    {"name": "marks", "type": "INTEGER"},
                ]
            }
        }

    def test_1_list_students_in_descending_order_of_marks(self):
        q = "List the students in descending order of marks."
        proj = main._get_requested_projection(q, self.student_schema)
        self.assertEqual(proj, [])
        self.assertTrue(
            main._validate_requested_projection(
                "SELECT student_id, name, age, department, marks FROM dataset ORDER BY marks DESC;",
                proj,
            )["valid"]
        )

    def test_2_show_student_names_sorted_by_age(self):
        q = "Show student names sorted by age."
        proj = main._get_requested_projection(q, self.student_schema)
        self.assertEqual(proj, ["name"])
        self.assertTrue(
            main._validate_requested_projection(
                "SELECT name FROM dataset ORDER BY age ASC;",
                proj,
            )["valid"]
        )
        self.assertFalse(
            main._validate_requested_projection(
                "SELECT age FROM dataset ORDER BY age ASC;",
                proj,
            )["valid"]
        )

    def test_3_show_marks_in_ascending_order(self):
        q = "Show marks in ascending order."
        proj = main._get_requested_projection(q, self.student_schema)
        self.assertEqual(proj, ["marks"])

        q2 = "Show the marks of students in descending order."
        self.assertEqual(main._get_requested_projection(q2, self.student_schema), ["marks"])

    def test_4_show_student_names_and_departments(self):
        q = "Show student names and departments."
        proj = main._get_requested_projection(q, self.student_schema)
        self.assertEqual(proj, ["name", "department"])

    def test_5_show_all_students_ordered_by_marks(self):
        q = "Show all students ordered by marks."
        proj = main._get_requested_projection(q, self.student_schema)
        self.assertEqual(proj, [])

    def test_6_group_results_by_department(self):
        q = "Group results by department."
        proj = main._get_requested_projection(q, self.student_schema)
        self.assertEqual(proj, [])

    def test_7_aggregate_query_with_order_by(self):
        q = "Show average marks by department ordered by average marks descending."
        proj = main._get_requested_projection(q, self.student_schema)
        self.assertEqual(proj, [])

    def test_8_query_with_both_where_and_order_by(self):
        q_explicit = "Show name and marks where department = 'CSE' order by marks desc."
        self.assertEqual(main._get_requested_projection(q_explicit, self.student_schema), ["name", "marks"])

        q_records = "List students from CSE ordered by marks descending."
        self.assertEqual(main._get_requested_projection(q_records, self.student_schema), [])


if __name__ == "__main__":
    unittest.main()
