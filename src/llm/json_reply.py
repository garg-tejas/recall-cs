"""Read the JSON object out of a model reply."""

from __future__ import annotations

import json
import re
from typing import Any, Optional

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def extract_json_object(raw: str) -> Optional[dict[str, Any]]:
    """The object in a bare, fenced or prose-wrapped reply; None if there is none."""
    text = (raw or "").strip()
    candidates = [text]
    fenced = _JSON_FENCE_RE.search(text)
    if fenced:
        candidates.insert(0, fenced.group(1))
    if not text.startswith("{"):
        generic = re.search(r"\{.*\}", text, re.DOTALL)
        if generic:
            candidates.append(generic.group(0))

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None
