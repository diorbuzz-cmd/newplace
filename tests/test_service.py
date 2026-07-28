import tempfile
import unittest
from pathlib import Path

from naver_place_news.model import NewsDraft
from naver_place_news.publisher import BrowserPublisher, DryRunPublisher, PreSideEffectError, PublicationObservation, PublishReceipt
from naver_place_news.repository import InvalidTransitionError, Repository
from naver_place_news.service import PublishingService


class FakePublisher:
    def __init__(self, root, mode="ok"):
        self.root=Path(root); self.mode=mode; self.publish_calls=0; self.read_calls=0; self.package=None
    def preflight(self):
        if self.mode == "preflight-fail": raise RuntimeError("capability unavailable")
    def publish(self, package):
        self.publish_calls += 1; self.package = package
        if self.mode == "publish-fail": raise RuntimeError("secret=DO-NOT-LEAK")
        if self.mode == "explicit-pre-side-effect-fail": raise PreSideEffectError("no side effect")
        return PublishReceipt("external-1", self.root / "receipt.json")
    def locate(self, digest):
        if self.mode == "missing": return None
        return PublishReceipt("external-1", self.root / "receipt.json")
    def read_back(self, receipt):
        self.read_calls += 1
        if self.mode == "read-unknown": raise RuntimeError("unavailable")
        body = self.package.draft.body + (" changed" if self.mode == "mismatch" else "")
        external_id = "different-external" if self.mode == "external-mismatch" else receipt.external_id
        return PublicationObservation(self.package.draft.store_id, self.package.draft.title, body,
            self.package.draft.image_paths, self.package.draft.publish_at, self.package.approval_sha256, external_id)


class PublishingServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir="."); self.root=Path(self.temp.name)
        self.repo=Repository(self.root/"state.sqlite3"); self.repo.initialize(); self.service=PublishingService(self.repo)
        self.draft=NewsDraft.from_dict({"store_id":"store-1","title":"여름 신메뉴 안내","body":"시원한 여름 신메뉴를 준비했습니다.","image_paths":[],"publish_at":None})
    def tearDown(self): self.temp.cleanup()
    def approved_id(self, suffix=""):
        draft = self.draft if not suffix else NewsDraft.from_dict(self.draft.to_dict() | {"title": self.draft.title + suffix})
        i=self.service.create(draft); self.service.approve(i); return i

    def test_success_becomes_verified(self):
        p=FakePublisher(self.root); result=self.service.publish_and_verify(self.approved_id(),p)
        self.assertEqual(result["state"],"VERIFIED"); self.assertEqual((p.publish_calls,p.read_calls),(1,1))

    def test_publish_fault_defaults_unknown_and_explicit_pre_side_effect_is_failed(self):
        self.assertEqual(self.service.publish_and_verify(self.approved_id(),FakePublisher(self.root,"publish-fail"))["state"],"UNKNOWN")
        self.assertEqual(self.service.publish_and_verify(self.approved_id(" 2"),FakePublisher(self.root,"explicit-pre-side-effect-fail"))["state"],"FAILED")

    def test_read_fault_is_unknown_and_mismatch_is_mismatch(self):
        self.assertEqual(self.service.publish_and_verify(self.approved_id(),FakePublisher(self.root,"read-unknown"))["state"],"UNKNOWN")
        self.assertEqual(self.service.publish_and_verify(self.approved_id(" 2"),FakePublisher(self.root,"mismatch"))["state"],"MISMATCH")

    def test_preflight_policy_failure_preserves_approved(self):
        draft_id=self.approved_id(); publisher=BrowserPublisher()
        with self.assertRaisesRegex(RuntimeError,"POLICY_NOT_VERIFIED"): self.service.publish_and_verify(draft_id,publisher)
        self.assertEqual(self.repo.get(draft_id)["state"],"APPROVED"); self.assertEqual(publisher.external_call_count,0)

    def test_same_hash_other_draft_has_zero_publish_calls(self):
        first=self.approved_id(); second=self.approved_id(); self.service.publish_and_verify(first,FakePublisher(self.root))
        publisher=FakePublisher(self.root)
        with self.assertRaisesRegex(InvalidTransitionError,"approval hash already"):
            self.service.publish_and_verify(second,publisher)
        self.assertEqual(publisher.publish_calls,0)

    def test_reconcile_covers_publishing_posted_and_unknown_without_publish_call(self):
        class TrackingDryRun(DryRunPublisher):
            def __init__(self, root): super().__init__(root); self.publish_calls=0
            def publish(self, package): self.publish_calls+=1; return super().publish(package)
        for index,state in enumerate(("PUBLISHING","POSTED","UNKNOWN")):
            draft_id=self.approved_id(f" {index}"); package=self.repo.begin_publish(draft_id)
            publisher=TrackingDryRun(self.root); publisher.publish(package); publisher.publish_calls=0
            if state=="POSTED": self.repo.record_posted(draft_id,"dry:"+package.approval_sha256)
            elif state=="UNKNOWN": self.repo.record_failure(draft_id,"UNKNOWN","PUBLISH_OUTCOME_UNKNOWN")
            result=self.service.reconcile(draft_id,publisher)
            self.assertEqual(result["state"],"VERIFIED"); self.assertEqual(publisher.publish_calls,0)
            self.assertEqual(result["external_id"],"dry:"+package.approval_sha256)

    def test_self_reported_hash_cannot_hide_payload_mismatch(self):
        self.assertEqual(self.service.publish_and_verify(self.approved_id(),FakePublisher(self.root,"mismatch"))["state"],"MISMATCH")

    def test_external_id_mismatch_cannot_be_verified(self):
        result=self.service.publish_and_verify(self.approved_id(),FakePublisher(self.root,"external-mismatch"))
        self.assertEqual(result["state"],"MISMATCH")


if __name__ == "__main__": unittest.main()
