from __future__ import annotations

from src.skills.session_service import QuizSessionService


def test_normalize_scope_values_lowercases_and_drops_blanks():
    values = QuizSessionService._normalize_scope_values(
        [" os ", "", "OS:Deadlock", "  ", "dbms:indexes"]
    )

    assert values == ["os", "os:deadlock", "dbms:indexes"]
