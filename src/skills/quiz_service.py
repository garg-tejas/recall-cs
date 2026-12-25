from __future__ import annotations

import datetime as dt
from typing import Callable, Iterable, List, Optional, Sequence

from src.db.models import Card, ReviewAttempt, ReviewState, Topic
from src.skills.scheduler import SM2Scheduler


def _topic_name(card: Card) -> Optional[str]:
    topic: Optional[Topic] = getattr(card, "topic", None)
    return getattr(topic, "name", None)


class QuizService:
    """
    In-memory selection logic for quiz cards.

    This service is intentionally DB-agnostic: it operates on collections
    of `Card` and `ReviewState` objects provided by the caller. API layers
    can fetch data from the database, call this service to choose cards,
    and then persist any changes.
    """

    def __init__(self) -> None:
        self.scheduler = SM2Scheduler()

    def get_next_cards(
        self,
        *,
        user_id: int,
        cards: Sequence[Card],
        review_states: Iterable[ReviewState],
        topics: Optional[Sequence[str]] = None,
        limit: int = 20,
        now: Optional[dt.datetime] = None,
        new_card_rank: Optional[Callable[[Card], int]] = None,
    ) -> List[Card]:
        """
        Select the next set of cards for a user.

        Strategy:
        - Prioritize cards with due `ReviewState` (due_at <= now).
        - Fill remaining slots with new cards (no ReviewState for this user),
          earliest `new_card_rank` first (then card id) so the learning path
          decides which new material is introduced.
        - Optionally filter by topic names (Topic.name).
        - Variants are alternate wordings of a canonical card, never candidates.
        """
        now = now or dt.datetime.now(dt.timezone.utc)

        topic_filter = set(topics) if topics else None

        # Filter cards by topic if requested.
        # Accept either Topic.name (e.g. "cn") or Card.topic_key (e.g. "cn:core").
        filtered_cards: List[Card] = []
        for card in cards:
            if getattr(card, "variant_of_card_id", None) is not None:
                continue
            if topic_filter is None:
                filtered_cards.append(card)
            else:
                name = _topic_name(card)
                topic_key = card.topic_key
                if name in topic_filter or (topic_key and topic_key in topic_filter):
                    filtered_cards.append(card)

        # Map of card_id -> ReviewState for this user.
        user_states = {rs.card_id: rs for rs in review_states if rs.user_id == user_id}

        # 1) Due cards: states with due_at <= now.
        due_cards: List[Card] = []
        due_entries = []
        for card in filtered_cards:
            state = user_states.get(card.id)
            if state and state.due_at is not None and state.due_at <= now:
                due_entries.append((state.due_at, card))

        for _, card in sorted(due_entries, key=lambda x: x[0]):
            due_cards.append(card)
            if len(due_cards) >= limit:
                return due_cards

        # 2) New cards: cards with no ReviewState for this user.
        unseen = [card for card in filtered_cards if card.id not in user_states]
        unseen.sort(key=lambda card: (new_card_rank(card) if new_card_rank else 0, card.id))

        return due_cards + unseen[: limit - len(due_cards)]

    def record_attempt(
        self,
        *,
        user_id: int,
        card: Card,
        review_state: Optional[ReviewState],
        quality: int,
        served_card_id: Optional[int] = None,
        response_time_ms: Optional[int] = None,
        now: Optional[dt.datetime] = None,
    ) -> tuple[ReviewState, ReviewAttempt]:
        """
        Record a quiz attempt and compute the next review state.

        This method is DB-agnostic: it creates or updates `ReviewState`
        and constructs a `ReviewAttempt`, but does not persist them.
        Callers are responsible for adding them to a session and committing.
        """
        now = now or dt.datetime.now(dt.timezone.utc)

        state = review_state
        if state is None:
            state = ReviewState(
                user_id=user_id,
                card_id=card.id,
                repetitions=0,
                interval_days=0,
                ease_factor=self.scheduler.config.initial_ease_factor,
                due_at=None,
                last_reviewed_at=None,
                lapses=0,
            )

        # Update spaced-repetition state using SM-2.
        updated_state = self.scheduler.compute_next(state, quality=quality, now=now)

        attempt = ReviewAttempt(
            user_id=user_id,
            card_id=card.id,
            served_card_id=served_card_id,
            attempted_at=now,
            quality=quality,
            response_time_ms=response_time_ms,
        )

        return updated_state, attempt

    def get_stats(
        self,
        *,
        user_id: int,
        cards: Sequence[Card],
        review_states: Iterable[ReviewState],
        now: Optional[dt.datetime] = None,
    ) -> List[dict]:
        """
        Compute per-topic quiz statistics for a user.

        Returns a list of dicts with keys:
            topic, total, learned, due_today, overdue
        """
        now = now or dt.datetime.now(dt.timezone.utc)
        today = now.date()

        card_by_id: dict[int, Card] = {}
        topic_for_card: dict[int, Optional[str]] = {}

        for card in cards:
            if getattr(card, "variant_of_card_id", None) is not None:
                continue
            name = _topic_name(card)
            card_by_id[card.id] = card
            topic_for_card[card.id] = name

        stats: dict[str, dict] = {}

        for card_id, card in card_by_id.items():
            topic_name = topic_for_card.get(card_id) or "unknown"
            if topic_name not in stats:
                stats[topic_name] = {
                    "topic": topic_name,
                    "total": 0,
                    "learned": 0,
                    "due_today": 0,
                    "overdue": 0,
                }
            stats[topic_name]["total"] += 1

        for rs in review_states:
            if rs.user_id != user_id:
                continue
            if rs.card_id not in card_by_id:
                continue

            topic_name = topic_for_card.get(rs.card_id) or "unknown"
            entry = stats[topic_name]

            if rs.repetitions > 0:
                entry["learned"] += 1

            if rs.due_at is None:
                continue

            due_date = rs.due_at.date()
            if due_date < today:
                entry["overdue"] += 1
            elif due_date == today:
                entry["due_today"] += 1

        return list(stats.values())
