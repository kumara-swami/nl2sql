class VisualizationEngine:

    def __init__(self, processed_result):
        self.processed_result = processed_result

    def generate(self):

        if not self.processed_result.get("success"):
            return {
                "success": False,
                "visualizable": False,
                "chart_type": None,
                "labels": [],
                "datasets": [],
                "message": "No valid result available for visualization."
            }

        result_type = self.processed_result.get(
            "result_type"
        )

        columns = self.processed_result.get(
            "columns",
            []
        )

        rows = self.processed_result.get(
            "rows",
            []
        )

        if result_type == "empty":
            return {
                "success": True,
                "visualizable": False,
                "chart_type": None,
                "labels": [],
                "datasets": [],
                "message": "No data available for visualization."
            }

        if result_type == "single_value":
            return self._single_value(
                columns,
                rows
            )

        if result_type == "two_column":
            return self._two_column(
                columns,
                rows
            )

        return {
            "success": True,
            "visualizable": False,
            "chart_type": None,
            "labels": [],
            "datasets": [],
            "message": (
                "The result is better represented "
                "as a table."
            )
        }

    def _single_value(
        self,
        columns,
        rows
    ):

        value = rows[0].get(
            columns[0]
        )

        return {
            "success": True,
            "visualizable": True,
            "chart_type": "single_value",
            "labels": [columns[0]],
            "datasets": [
                {
                    "label": columns[0],
                    "data": [value]
                }
            ],
            "message": (
                "The result contains a single value "
                "and can be displayed as a statistic."
            )
        }

    def _two_column(
        self,
        columns,
        rows
    ):

        label_column = columns[0]
        value_column = columns[1]

        labels = []
        values = []

        for row in rows:

            labels.append(
                str(row.get(label_column))
            )

            value = row.get(
                value_column
            )

            try:
                value = float(value)
            except (TypeError, ValueError):
                continue

            values.append(value)

        if not labels or not values:
            return {
                "success": True,
                "visualizable": False,
                "chart_type": None,
                "labels": [],
                "datasets": [],
                "message": (
                    "The result does not contain "
                    "suitable numeric data for visualization."
                )
            }

        chart_type = self._detect_chart_type(
            rows,
            value_column
        )

        return {
            "success": True,
            "visualizable": True,
            "chart_type": chart_type,
            "labels": labels,
            "datasets": [
                {
                    "label": value_column,
                    "data": values
                }
            ],
            "message": (
                "The result can be visualized "
                "using a chart."
            )
        }

    def _detect_chart_type(
        self,
        rows,
        value_column
    ):

        if len(rows) <= 8:
            return "pie"

        return "bar"