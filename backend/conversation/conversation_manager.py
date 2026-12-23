import re


class ConversationManager:

    def __init__(self):
        self.history = []

    def add_query(
        self,
        original_query: str,
        processed_query: str,
        generated_sql: str = "",
        result_summary: str = ""
    ):
        conversation_item = {
            "turn": len(self.history) + 1,
            "original_query": original_query,
            "processed_query": processed_query,
            "generated_sql": generated_sql,
            "result_summary": result_summary
        }

        self.history.append(conversation_item)

    def get_history(self):
        return self.history

    def get_last_query(self):
        if not self.history:
            return None

        return self.history[-1]

    def get_recent_history(self, limit: int = 5):
        if limit <= 0:
            return []

        return self.history[-limit:]

    def clear_history(self):
        self.history.clear()

    def has_history(self):
        return len(self.history) > 0

    def is_follow_up_question(self, current_question: str):
        """
        Determine whether the current question refers to previous
        conversational results.

        Detection uses generic language patterns rather than
        dataset-specific columns, values, or domains.
        """

        if not self.history:
            return False

        if not current_question:
            return False

        question = current_question.strip().casefold()

        if not question:
            return False

        # Explicitly independent questions should not inherit
        # previous conversational conditions.
        independent_patterns = [
            r"^\s*start\s+over\b",
            r"^\s*from\s+the\s+beginning\b",
            r"^\s*ignore\s+(?:the\s+)?previous\s+"
            r"(?:query|question|filters?|results?)\b",
            r"^\s*forget\s+(?:the\s+)?previous\s+"
            r"(?:query|question|filters?|results?)\b",
            r"(?:మొదటి\s+నుండి|కొత్త\s+ప్రశ్న|modati\s+nundi|kotha\s+prasna)",
        ]

        for pattern in independent_patterns:
            if re.search(pattern, question):
                return False

        # References to previously discussed records or results.
        reference_patterns = [
            r"\bthem\b",
            r"\bthey\b",
            r"\btheir\b",
            r"\bthose\b",
            r"\bthese\b",
            r"\bit\b",
            r"\bits\b",
            r"\bthe same\b",
            r"\bprevious\b",
            r"\babove\b",
            r"\bthose records\b",
            r"\bthese records\b",
            r"\bthose results\b",
            r"\bthese results\b",
            r"\bthe previous records\b",
            r"\bthe previous results\b",
            r"\bthe same records\b",
            r"\bthe same results\b",
            r"\bthat group\b",
            r"\bthis group\b",
            r"వాళ్ళ",
            r"వాళ్ల",
            r"వీరిలో",
            r"వారిలో",
            r"వాటిని",
            r"బదులుగా",
            r"తీసివేయి",
            r"\b(?:vallalo|vaallalo|vallani|vaallani|veerilo|vatini|baduluga|teesiveyi)\b",

            # Replacement or correction language.
            r"\binstead\b",
            r"\brather\b"
        ]

        for pattern in reference_patterns:
            if re.search(pattern, question):
                return True

        # Follow-up requests that commonly refer to prior results.
        follow_up_patterns = [
            r"^how many of\b",
            r"^what about\b",
            r"^what is their\b",
            r"^what are their\b",
            r"^what was their\b",
            r"^what were their\b",
            r"^show their\b",
            r"^show only their\b",
            r"^display their\b",
            r"^display only their\b",
            r"^list their\b",
            r"^list only their\b",
            r"^show only\b",
            r"^display only\b",
            r"^list only\b",
            r"^show them\b",
            r"^display them\b",
            r"^list them\b",
            r"^count them\b",
            r"^calculate their\b",
            r"^which of them\b",
            r"^how many passed\b",
            r"^how many failed\b",
            r"^how many did not pass\b",
            r"^how many are\b",
            r"^how many were\b",
            r"^and how many\b",
            r"^and what\b",
            r"^also show\b",
            r"^also list\b",
            r"^sort them\b",
            r"^order them\b",
            r"^arrange them\b"
        ]

        for pattern in follow_up_patterns:
            if re.search(pattern, question):
                return True

        return False

    def get_relevant_context(self, current_question: str):
        """
        Return the latest query with generated SQL when the current
        question refers to previous conversational results.
        """

        if not self.history:
            return []

        if not self.is_follow_up_question(current_question):
            return []

        for item in reversed(self.history):
            generated_sql = item.get("generated_sql", "")

            if generated_sql:
                return [item]

        return []

    def get_last_successful_query(self):
        """
        Return the most recent history item containing generated SQL.
        """

        for item in reversed(self.history):
            generated_sql = item.get("generated_sql", "")

            if generated_sql:
                return item

        return None

    def get_context_info(self, current_question: str):
        """
        Return follow-up status and relevant conversation context
        for the query-processing pipeline.
        """

        follow_up = self.is_follow_up_question(
            current_question
        )

        relevant_context = self.get_relevant_context(
            current_question
        )

        return {
            "is_follow_up": follow_up,
            "relevant_context": relevant_context
        }