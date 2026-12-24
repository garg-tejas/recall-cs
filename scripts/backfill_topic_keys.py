"""
Move the cards of an existing database onto the learning-path topics.

Mastery and SWOT rows for topics that no longer have cards are deleted. Both are derived
from review history and are rebuilt when the user next starts a session.

Usage:
  uv run python -m scripts.backfill_topic_keys            # show what would change
  uv run python -m scripts.backfill_topic_keys --apply
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

import src.config  # noqa: F401  (loads .env)
from scripts.topic_assignment import topic_for_card
from src.db.models import Card, UserTopicMastery, UserTopicSWOT
from src.db.session import AsyncSessionLocal


async def remap_topics(session: AsyncSession) -> int:
    """Reassign every card and return how many changed. The caller commits."""
    cards = (await session.execute(select(Card).options(selectinload(Card.topic)))).scalars().all()
    by_id = {card.id: card for card in cards}
    changed = 0
    for card in cards:
        source = by_id.get(card.variant_of_card_id, card)  # a variant follows its original
        header = (source.provenance_json or {}).get("source_header")
        key = topic_for_card(source.topic.name, source.question, header)
        changed += card.topic_key != key
        card.topic_key = key
    await session.flush()
    in_use = select(Card.topic_key).where(Card.topic_key.is_not(None))
    for model in (UserTopicMastery, UserTopicSWOT):
        await session.execute(delete(model).where(model.topic_key.not_in(in_use)))
    return changed


async def run(apply: bool) -> None:
    async with AsyncSessionLocal() as session:
        changed = await remap_topics(session)
        if apply:
            await session.commit()
        print(f"{'Changed' if apply else 'Would change'} topic_key on {changed} cards.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Move cards onto the learning-path topics.")
    parser.add_argument("--apply", action="store_true", help="Write the changes")
    asyncio.run(run(parser.parse_args().apply))
