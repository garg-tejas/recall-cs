import pytest

from src.rag.reranker import blend_scores


def test_both_signals_contribute_on_the_same_scale() -> None:
    # Retrieval prefers A slightly, the cross-encoder strongly prefers B.
    a, b = blend_scores([0.032, 0.030], [-8.0, 6.0], alpha=0.5)
    assert b > a


def test_alpha_extremes_follow_one_signal() -> None:
    retrieval_only = blend_scores([0.03, 0.01], [-5.0, 5.0], alpha=0.0)
    semantic_only = blend_scores([0.03, 0.01], [-5.0, 5.0], alpha=1.0)
    assert retrieval_only[0] > retrieval_only[1]
    assert semantic_only[1] > semantic_only[0]


def test_equal_retrieval_scores_and_extreme_logits_are_safe() -> None:
    scores = blend_scores([0.02, 0.02], [1e9, -1e9], alpha=0.5)
    assert scores[0] == pytest.approx(1.0) and scores[1] == pytest.approx(0.5)
