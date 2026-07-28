import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from naver_place_news.model import NewsDraft
from naver_place_news.repository import InvalidTransitionError, Repository


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=".")
        self.repo = Repository(Path(self.temp.name) / "state.sqlite3")
        self.repo.initialize()
    def tearDown(self): self.temp.cleanup()
    def draft(self, suffix=""):
        return NewsDraft.from_dict({"store_id":"store-1","title":"여름 신메뉴 안내"+suffix,"body":"시원한 여름 신메뉴를 준비했습니다.","image_paths":[],"publish_at":None})
    def approved(self):
        draft_id = self.repo.create_draft(self.draft())
        return draft_id, self.repo.approve(draft_id)

    def owner_facts(self, **overrides):
        value = {
            "public_place_id": "2058545204",
            "canonical_url": "https://map.naver.com/p/entry/place/2058545204",
            "display_name": "회복되는공간 울산본점",
            "category": "체형교정",
            "description": "움직임과 회복을 돕는 공간입니다.",
            "address": "울산광역시 남구 예시로 1",
            "offerings": ["체형 상담", "움직임 수업"],
            "identity_keywords": ["회복", "움직임"],
            "tone": "차분하고 전문적으로",
        }
        return value | overrides

    def test_owner_facts_are_versioned_and_identical_save_is_idempotent(self):
        first = self.repo.save_owner_facts(self.owner_facts())
        duplicate = self.repo.save_owner_facts(self.owner_facts())
        second = self.repo.save_owner_facts(self.owner_facts(tone="따뜻하고 전문적으로"))

        self.assertEqual((first, duplicate, second), (1, 1, 2))
        latest = self.repo.get_latest_owner_facts("2058545204")
        self.assertIsNotNone(latest)
        self.assertEqual(latest["revision"], 2)
        self.assertEqual(latest["tone"], "따뜻하고 전문적으로")
        with self.repo._connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM owner_facts WHERE public_place_id=?",
                ("2058545204",),
            ).fetchone()[0]
        self.assertEqual(count, 2)

    def test_owner_facts_reject_place_id_url_mismatch(self):
        with self.assertRaisesRegex(ValueError, "Place ID"):
            self.repo.save_owner_facts(
                self.owner_facts(canonical_url="https://map.naver.com/p/entry/place/9999999999")
            )
        self.assertIsNone(self.repo.get_latest_owner_facts("2058545204"))

    def test_full_verified_transition_and_read_back(self):
        draft_id, digest = self.approved()
        self.assertEqual(self.repo.begin_publish(draft_id).approval_sha256, digest)
        self.repo.record_posted(draft_id, "dry-1")
        self.repo.record_verified(draft_id)
        self.assertEqual(self.repo.get(draft_id)["state"], "VERIFIED")

    def test_verified_requires_external_id(self):
        draft_id, _ = self.approved()
        self.repo.begin_publish(draft_id)
        with self.assertRaisesRegex(InvalidTransitionError, "external_id"):
            self.repo.record_verified(draft_id)
        self.assertEqual(self.repo.get(draft_id)["state"], "PUBLISHING")

    def test_invalid_transitions_and_tampering_are_rejected(self):
        draft_id = self.repo.create_draft(self.draft())
        with self.assertRaises(InvalidTransitionError): self.repo.begin_publish(draft_id)
        draft_id, _ = self.approved()
        with self.repo._connect() as connection:
            connection.execute("UPDATE drafts SET body=? WHERE draft_id=?", ("변조된 본문입니다. 승인 내용과 다릅니다.", draft_id))
        with self.assertRaisesRegex(ValueError, "approval hash mismatch"): self.repo.begin_publish(draft_id)
        self.assertEqual(self.repo.get(draft_id)["state"], "APPROVED")

    def test_same_hash_on_separate_draft_is_globally_blocked(self):
        first, digest = self.approved()
        second = self.repo.create_draft(self.draft())
        self.assertEqual(self.repo.approve(second), digest)
        self.repo.begin_publish(first)
        with self.assertRaisesRegex(InvalidTransitionError, "approval hash already"):
            self.repo.begin_publish(second)
        self.assertEqual(self.repo.get(second)["state"], "APPROVED")

    def test_all_uncertain_or_completed_states_block_same_hash(self):
        for state in ("PUBLISHING", "POSTED", "VERIFIED", "UNKNOWN", "MISMATCH"):
            with self.subTest(state=state):
                temp = tempfile.TemporaryDirectory(dir=".")
                try:
                    repo = Repository(Path(temp.name) / "db.sqlite3"); repo.initialize()
                    a = repo.create_draft(self.draft()); repo.approve(a); repo.begin_publish(a)
                    if state in ("POSTED", "VERIFIED", "MISMATCH"): repo.record_posted(a, "x")
                    if state == "VERIFIED": repo.record_verified(a)
                    elif state in ("UNKNOWN", "MISMATCH"): repo.record_failure(a, state, "E")
                    b = repo.create_draft(self.draft()); repo.approve(b)
                    with self.assertRaises(InvalidTransitionError): repo.begin_publish(b)
                finally: temp.cleanup()

    def test_transaction_rolls_back_and_connection_closes_on_error(self):
        draft_id, digest = self.approved(); connections = []; real = sqlite3.connect
        def tracked(*args, **kwargs):
            c = real(*args, **kwargs); connections.append(c); return c
        with patch("naver_place_news.repository.sqlite3.connect", side_effect=tracked):
            with self.assertRaisesRegex(ValueError, "forced"):
                with self.repo._connect() as connection:
                    connection.execute("UPDATE drafts SET approval_sha256='bad' WHERE draft_id=?", (draft_id,))
                    raise ValueError("forced")
        self.assertEqual(self.repo.get(draft_id)["approval_sha256"], digest)
        with self.assertRaises(sqlite3.ProgrammingError): connections[-1].execute("SELECT 1")


if __name__ == "__main__": unittest.main()
