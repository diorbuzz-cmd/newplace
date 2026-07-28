from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .approval import approval_sha256
from .model import NewsDraft
from .store_research import (
    canonical_public_place_url,
    extract_public_place_id,
    validate_public_place_url,
)


class InvalidTransitionError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class PublishPackage:
    draft_id: str
    draft: NewsDraft
    approval_sha256: str


class Repository:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS drafts (
                    draft_id TEXT PRIMARY KEY,
                    store_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    image_paths_json TEXT NOT NULL,
                    publish_at TEXT,
                    state TEXT NOT NULL,
                    approval_sha256 TEXT,
                    external_id TEXT,
                    error_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS draft_generations (
                    generation_id TEXT PRIMARY KEY,
                    request_json TEXT NOT NULL,
                    candidates_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    selected_candidate_id TEXT,
                    draft_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(draft_id) REFERENCES drafts(draft_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS owner_facts (
                    public_place_id TEXT NOT NULL,
                    revision INTEGER NOT NULL CHECK (revision > 0),
                    canonical_url TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    description TEXT NOT NULL,
                    address TEXT NOT NULL,
                    offerings_json TEXT NOT NULL,
                    identity_keywords_json TEXT NOT NULL,
                    tone TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (public_place_id, revision)
                )
                """
            )

    def save_owner_facts(self, value: dict[str, object]) -> int:
        facts = _validated_owner_facts(value)
        offerings_json = json.dumps(
            facts["offerings"], ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        keywords_json = json.dumps(
            facts["identity_keywords"], ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        comparable = (
            facts["canonical_url"],
            facts["display_name"],
            facts["category"],
            facts["description"],
            facts["address"],
            offerings_json,
            keywords_json,
            facts["tone"],
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            latest = connection.execute(
                """
                SELECT * FROM owner_facts
                WHERE public_place_id=?
                ORDER BY revision DESC
                LIMIT 1
                """,
                (facts["public_place_id"],),
            ).fetchone()
            if latest is not None:
                stored = (
                    latest["canonical_url"],
                    latest["display_name"],
                    latest["category"],
                    latest["description"],
                    latest["address"],
                    latest["offerings_json"],
                    latest["identity_keywords_json"],
                    latest["tone"],
                )
                if stored == comparable:
                    return int(latest["revision"])
                revision = int(latest["revision"]) + 1
            else:
                revision = 1
            connection.execute(
                """
                INSERT INTO owner_facts (
                    public_place_id, revision, canonical_url, display_name,
                    category, description, address, offerings_json,
                    identity_keywords_json, tone, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    facts["public_place_id"],
                    revision,
                    *comparable,
                    _utc_now(),
                ),
            )
        return revision

    def get_latest_owner_facts(self, public_place_id: str) -> dict[str, object] | None:
        public_place_id = _owner_text("public_place_id", public_place_id, 30)
        if not public_place_id.isdigit():
            raise ValueError("public_place_id must be numeric")
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM owner_facts
                WHERE public_place_id=?
                ORDER BY revision DESC
                LIMIT 1
                """,
                (public_place_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "public_place_id": row["public_place_id"],
            "revision": row["revision"],
            "canonical_url": row["canonical_url"],
            "display_name": row["display_name"],
            "category": row["category"],
            "description": row["description"],
            "address": row["address"],
            "offerings": json.loads(row["offerings_json"]),
            "identity_keywords": json.loads(row["identity_keywords_json"]),
            "tone": row["tone"],
            "created_at": row["created_at"],
        }

    def create_draft(self, draft: NewsDraft) -> str:
        draft_id = str(uuid.uuid4())
        now = _utc_now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO drafts (
                    draft_id, store_id, title, body, image_paths_json,
                    publish_at, state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'DRAFT', ?, ?)
                """,
                (
                    draft_id,
                    draft.store_id,
                    draft.title,
                    draft.body,
                    json.dumps(list(draft.image_paths), ensure_ascii=False, separators=(",", ":")),
                    draft.publish_at,
                    now,
                    now,
                ),
            )
        return draft_id

    def create_generation(
        self,
        request: dict[str, object],
        candidates: list[dict[str, str]],
    ) -> str:
        generation_id = str(uuid.uuid4())
        now = _utc_now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO draft_generations (
                    generation_id, request_json, candidates_json, state,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 'GENERATED', ?, ?)
                """,
                (
                    generation_id,
                    json.dumps(request, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                    json.dumps(candidates, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                    now,
                    now,
                ),
            )
        return generation_id

    def select_generation_candidate(self, generation_id: str, candidate_id: str) -> str:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            generation = connection.execute(
                "SELECT * FROM draft_generations WHERE generation_id=?",
                (generation_id,),
            ).fetchone()
            if generation is None:
                raise KeyError(generation_id)
            if generation["state"] != "GENERATED":
                raise InvalidTransitionError(f"expected GENERATED, found {generation['state']}")
            request = json.loads(generation["request_json"])
            candidates = json.loads(generation["candidates_json"])
            selected = next((candidate for candidate in candidates if candidate["candidate_id"] == candidate_id), None)
            if selected is None:
                raise KeyError(candidate_id)
            draft = NewsDraft.from_dict(
                {
                    "store_id": request["store_id"],
                    "title": selected["title"],
                    "body": selected["body"],
                    "image_paths": [],
                    "publish_at": request["publish_at"],
                }
            )
            draft_id = str(uuid.uuid4())
            now = _utc_now()
            connection.execute(
                """
                INSERT INTO drafts (
                    draft_id, store_id, title, body, image_paths_json,
                    publish_at, state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, '[]', ?, 'DRAFT', ?, ?)
                """,
                (draft_id, draft.store_id, draft.title, draft.body, draft.publish_at, now, now),
            )
            connection.execute(
                """
                UPDATE draft_generations
                SET state='SELECTED', selected_candidate_id=?, draft_id=?, updated_at=?
                WHERE generation_id=?
                """,
                (candidate_id, draft_id, now, generation_id),
            )
        return draft_id

    def approve(self, draft_id: str) -> str:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._row(connection, draft_id)
            self._require_state(row, "DRAFT")
            digest = approval_sha256(_draft_from_row(row))
            connection.execute(
                "UPDATE drafts SET state='APPROVED', approval_sha256=?, updated_at=? WHERE draft_id=?",
                (digest, _utc_now(), draft_id),
            )
        return digest

    def begin_publish(self, draft_id: str) -> PublishPackage:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._row(connection, draft_id)
            self._require_state(row, "APPROVED")
            draft = _draft_from_row(row)
            digest = approval_sha256(draft)
            if digest != row["approval_sha256"]:
                raise ValueError("approval hash mismatch")
            duplicate = connection.execute(
                """SELECT draft_id FROM drafts
                   WHERE approval_sha256=? AND draft_id<>?
                     AND state IN ('PUBLISHING','POSTED','VERIFIED','UNKNOWN','MISMATCH')
                   LIMIT 1""",
                (digest, draft_id),
            ).fetchone()
            if duplicate is not None:
                raise InvalidTransitionError("approval hash already has a publication or uncertain attempt")
            connection.execute(
                "UPDATE drafts SET state='PUBLISHING', updated_at=? WHERE draft_id=?",
                (_utc_now(), draft_id),
            )
        return PublishPackage(draft_id, draft, digest)

    def record_posted(self, draft_id: str, external_id: str) -> None:
        if not external_id:
            raise ValueError("external_id must not be empty")
        self._transition(draft_id, "PUBLISHING", "POSTED", external_id=external_id)

    def record_reconciled_posted(self, draft_id: str, external_id: str) -> None:
        if not external_id:
            raise ValueError("external_id must not be empty")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._row(connection, draft_id)
            if row["state"] not in {"PUBLISHING", "UNKNOWN"}:
                raise InvalidTransitionError(f"expected reconcilable attempt, found {row['state']}")
            connection.execute(
                "UPDATE drafts SET state='POSTED', external_id=?, error_code=NULL, updated_at=? WHERE draft_id=?",
                (external_id, _utc_now(), draft_id),
            )

    def record_verified(self, draft_id: str) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._row(connection, draft_id)
            if row["state"] not in {"PUBLISHING", "POSTED", "UNKNOWN"}:
                raise InvalidTransitionError(f"expected verifiable attempt, found {row['state']}")
            if not row["external_id"]:
                raise InvalidTransitionError("external_id is required before VERIFIED")
            connection.execute(
                "UPDATE drafts SET state='VERIFIED', error_code=NULL, updated_at=? WHERE draft_id=?",
                (_utc_now(), draft_id),
            )

    def record_failure(self, draft_id: str, state: str, error_code: str) -> None:
        allowed = {
            "FAILED": {"PUBLISHING"},
            "UNKNOWN": {"PUBLISHING", "POSTED", "UNKNOWN"},
            "MISMATCH": {"PUBLISHING", "POSTED", "UNKNOWN"},
        }
        if state not in allowed:
            raise ValueError("failure state must be FAILED, UNKNOWN, or MISMATCH")
        if not error_code:
            raise ValueError("error_code must not be empty")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._row(connection, draft_id)
            if row["state"] not in allowed[state]:
                expected = ", ".join(sorted(allowed[state]))
                raise InvalidTransitionError(f"expected one of {expected}, found {row['state']}")
            connection.execute(
                "UPDATE drafts SET state=?, error_code=?, updated_at=? WHERE draft_id=?",
                (state, error_code, _utc_now(), draft_id),
            )

    def get(self, draft_id: str) -> dict[str, object]:
        with self._connect() as connection:
            row = self._row(connection, draft_id)
        return {
            "draft_id": row["draft_id"],
            "store_id": row["store_id"],
            "title": row["title"],
            "body": row["body"],
            "image_paths": json.loads(row["image_paths_json"]),
            "publish_at": row["publish_at"],
            "state": row["state"],
            "approval_sha256": row["approval_sha256"],
            "external_id": row["external_id"],
            "error_code": row["error_code"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def package_for_reconcile(self, draft_id: str) -> PublishPackage:
        with self._connect() as connection:
            row = self._row(connection, draft_id)
            if row["state"] not in {"PUBLISHING", "POSTED", "UNKNOWN"}:
                raise InvalidTransitionError(f"expected reconcilable state, found {row['state']}")
            draft = _draft_from_row(row)
            digest = approval_sha256(draft)
            if digest != row["approval_sha256"]:
                raise ValueError("approval hash mismatch")
        return PublishPackage(draft_id, draft, digest)

    def _transition_from(self, draft_id: str, expected: set[str], target: str) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._row(connection, draft_id)
            if row["state"] not in expected:
                raise InvalidTransitionError(f"expected one of {', '.join(sorted(expected))}, found {row['state']}")
            connection.execute(
                "UPDATE drafts SET state=?, error_code=NULL, updated_at=? WHERE draft_id=?",
                (target, _utc_now(), draft_id),
            )

    def _transition(
        self,
        draft_id: str,
        expected: str,
        target: str,
        *,
        external_id: str | None = None,
        error_code: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._row(connection, draft_id)
            self._require_state(row, expected)
            connection.execute(
                """
                UPDATE drafts
                SET state=?, external_id=COALESCE(?, external_id),
                    error_code=?, updated_at=?
                WHERE draft_id=?
                """,
                (target, external_id, error_code, _utc_now(), draft_id),
            )

    @staticmethod
    def _row(connection: sqlite3.Connection, draft_id: str) -> sqlite3.Row:
        row = connection.execute("SELECT * FROM drafts WHERE draft_id=?", (draft_id,)).fetchone()
        if row is None:
            raise KeyError(draft_id)
        return row

    @staticmethod
    def _require_state(row: sqlite3.Row, expected: str) -> None:
        if row["state"] != expected:
            raise InvalidTransitionError(f"expected {expected}, found {row['state']}")


def _draft_from_row(row: sqlite3.Row) -> NewsDraft:
    return NewsDraft.from_dict(
        {
            "store_id": row["store_id"],
            "title": row["title"],
            "body": row["body"],
            "image_paths": json.loads(row["image_paths_json"]),
            "publish_at": row["publish_at"],
        }
    )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _validated_owner_facts(value: dict[str, object]) -> dict[str, object]:
    keys = {
        "public_place_id",
        "canonical_url",
        "display_name",
        "category",
        "description",
        "address",
        "offerings",
        "identity_keywords",
        "tone",
    }
    if type(value) is not dict or set(value) != keys:
        raise ValueError("owner facts have invalid keys")
    public_place_id = _owner_text("public_place_id", value["public_place_id"], 30)
    if not public_place_id.isdigit():
        raise ValueError("public_place_id must be numeric")
    canonical_url = _owner_text("canonical_url", value["canonical_url"], 2048)
    validate_public_place_url(canonical_url)
    if canonical_url != canonical_public_place_url(canonical_url):
        raise ValueError("canonical_url must not contain query or fragment")
    if extract_public_place_id(canonical_url) != public_place_id:
        raise ValueError("canonical URL Place ID does not match public_place_id")
    return {
        "public_place_id": public_place_id,
        "canonical_url": canonical_url,
        "display_name": _owner_text("display_name", value["display_name"], 100),
        "category": _owner_text("category", value["category"], 100),
        "description": _owner_text("description", value["description"], 500, allow_empty=True),
        "address": _owner_text("address", value["address"], 300, allow_empty=True),
        "offerings": _owner_list("offerings", value["offerings"], 20, 100),
        "identity_keywords": _owner_list("identity_keywords", value["identity_keywords"], 5, 50),
        "tone": _owner_text("tone", value["tone"], 100),
    }


def _owner_text(name: str, value: object, max_chars: int, *, allow_empty: bool = False) -> str:
    if type(value) is not str or value != value.strip() or len(value) > max_chars:
        raise ValueError(f"{name} is invalid")
    if not allow_empty and not value:
        raise ValueError(f"{name} is required")
    return value


def _owner_list(name: str, value: object, max_items: int, max_chars: int) -> list[str]:
    if type(value) is not list or len(value) > max_items:
        raise ValueError(f"{name} is invalid")
    items = [_owner_text(name, item, max_chars) for item in value]
    if len(set(items)) != len(items):
        raise ValueError(f"{name} contains duplicates")
    return items
