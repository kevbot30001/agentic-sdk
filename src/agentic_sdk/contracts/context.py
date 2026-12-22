"""What the platform adds to a run's input when the operation asks for it.

An operation that declares ``feedback`` or ``tracked`` among its input properties, with the
schemas below, receives them on every run. Nobody fills them in by hand.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from .common import AgentModel


class RatedItem(AgentModel):
    title: str = Field(min_length=1, max_length=500)
    text: str = Field(default="", max_length=4000)

    @property
    def words(self) -> str:
        """The text to compare other items with."""
        return self.text or self.title


class Feedback(AgentModel):
    """Items of this service the reader saved or liked, and the ones they turned down."""

    liked: list[RatedItem] = Field(default_factory=list, max_length=50)
    disliked: list[RatedItem] = Field(default_factory=list, max_length=50)


_RATED_ITEMS: dict[str, Any] = {
    "type": "array",
    "maxItems": 50,
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["title"],
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 500},
            "text": {"type": "string", "maxLength": 4000},
        },
    },
}

FEEDBACK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": "Supplied by the platform: items the reader liked or turned down.",
    "properties": {"liked": _RATED_ITEMS, "disliked": _RATED_ITEMS},
}

TRACKED_SCHEMA: dict[str, Any] = {
    "type": "array",
    "maxItems": 200,
    "description": "Supplied by the platform: items on the reader's tracker.",
    "items": {
        "type": "object",
        "additionalProperties": True,
        "required": ["item_id", "status"],
        "properties": {
            "item_id": {"type": "string", "maxLength": 200},
            "status": {"type": "string", "maxLength": 40},
            "status_since": {"type": ["string", "null"], "maxLength": 40},
            "deadline_at": {"type": ["string", "null"], "maxLength": 40},
        },
    },
}
