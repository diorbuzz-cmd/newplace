import json
import os
import tempfile
import unittest
from pathlib import Path

from naver_place_news.model import NewsDraft
from naver_place_news.publisher import BrowserPublisher, DryRunPublisher, PolicyNotVerifiedError
from naver_place_news.repository import PublishPackage


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir="."); self.root=Path(self.temp.name).resolve()
        draft=NewsDraft.from_dict({"store_id":"store-1","title":"여름 신메뉴 안내","body":"시원한 여름 신메뉴를 준비했습니다.","image_paths":[],"publish_at":None})
        self.package=PublishPackage("draft-1",draft,"a"*64)
    def tearDown(self): self.temp.cleanup()

    def test_dry_run_atomic_exact_and_readable(self):
        p=DryRunPublisher(self.root); receipt=p.publish(self.package)
        self.assertEqual(list(receipt.artifact_path.parent.glob("*.tmp")),[])
        value=json.loads(receipt.artifact_path.read_text(encoding="utf-8")); self.assertNotIn("draft_id",value)
        observation=p.read_back(receipt)
        self.assertEqual((observation.image_paths,observation.publish_at),((),None))
        self.assertEqual(observation.approval_sha256,self.package.approval_sha256)
        self.assertEqual(observation.external_id,receipt.external_id)

    def test_same_hash_is_idempotent_and_locatable(self):
        p=DryRunPublisher(self.root); first=p.publish(self.package); second=p.publish(self.package)
        self.assertEqual(first,second); self.assertEqual(p.locate(self.package.approval_sha256),first)
        self.assertEqual(len(list(first.artifact_path.parent.glob("*.json"))),1)

    def test_rejects_symlink_output_and_artifact(self):
        outside=self.root/"outside"; outside.mkdir(); var=self.root/"var"; var.mkdir(); link=var/"dry-run-publications"
        try: os.symlink(outside,link,target_is_directory=True)
        except OSError: self.skipTest("symlink creation unavailable")
        with self.assertRaisesRegex(ValueError,"symlink|reparse"): DryRunPublisher(self.root).publish(self.package)

    def test_read_back_rejects_symlink_artifact(self):
        p=DryRunPublisher(self.root); receipt=p.publish(self.package); target=self.root/"copy.json"
        target.write_bytes(receipt.artifact_path.read_bytes()); receipt.artifact_path.unlink()
        try: os.symlink(target,receipt.artifact_path)
        except OSError: self.skipTest("symlink creation unavailable")
        with self.assertRaisesRegex(ValueError,"symlink|reparse"): p.read_back(receipt)

    def test_browser_preflight_is_policy_locked(self):
        p=BrowserPublisher()
        with self.assertRaisesRegex(PolicyNotVerifiedError,"POLICY_NOT_VERIFIED"): p.preflight()
        self.assertEqual(p.external_call_count,0)


if __name__ == "__main__": unittest.main()
