from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

_EXACT_KEYS = frozenset(("store_id", "title", "body", "image_paths", "publish_at"))

@dataclass(frozen=True, slots=True)
class NewsDraft:
    store_id: str
    title: str
    body: str
    image_paths: tuple[str, ...]
    publish_at: str | None

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "NewsDraft":
        if type(value) is not dict or set(value) != _EXACT_KEYS:
            raise ValueError(f"draft must have exact keys: {tuple(sorted(_EXACT_KEYS))}")
        store_id = _require_string("store_id", value["store_id"])
        if not store_id.strip(): raise ValueError("store_id must not be blank")
        title = _require_string("title", value["title"])
        if not 5 <= len(title) <= 40: raise ValueError("title length must be 5..40")
        body = _require_string("body", value["body"])
        if not 10 <= len(body) <= 1000: raise ValueError("body length must be 10..1000")
        raw_paths = value["image_paths"]
        if type(raw_paths) is not list: raise ValueError("image_paths must be an array")
        if raw_paths: raise ValueError("MVP does not support image attachments; image_paths must be empty")
        publish_at = value["publish_at"]
        if publish_at is not None:
            publish_at = _require_string("publish_at", publish_at)
            try: datetime.strptime(publish_at, "%Y-%m-%dT%H:%M:%SZ")
            except ValueError as exc: raise ValueError("publish_at must be UTC YYYY-MM-DDTHH:MM:SSZ or null") from exc
        return cls(store_id, title, body, (), publish_at)

    def to_dict(self) -> dict[str, object]:
        return {"store_id":self.store_id,"title":self.title,"body":self.body,"image_paths":[],"publish_at":self.publish_at}

def _require_string(name: str, value: Any) -> str:
    if type(value) is not str: raise ValueError(f"{name} must be a string")
    return value
