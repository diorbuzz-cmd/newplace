import hashlib
import unittest

from naver_place_news.approval import APPROVAL_POLICY_VERSION, approval_bytes, approval_sha256
from naver_place_news.model import NewsDraft


class ApprovalTests(unittest.TestCase):
    def draft(self):
        return NewsDraft.from_dict({"store_id": "매장-1", "title": "여름 신메뉴 안내", "body": "시원한 여름 신메뉴를 준비했습니다.", "image_paths": [], "publish_at": None})

    def test_canonical_bytes_include_policy_and_are_stable(self):
        expected = (f'{{"version":1,"policy_version":"{APPROVAL_POLICY_VERSION}","store_id":"매장-1","title":"여름 신메뉴 안내",'
                    '"body":"시원한 여름 신메뉴를 준비했습니다.","image_paths":[],"publish_at":null}').encode()
        self.assertEqual(approval_bytes(self.draft()), expected)

    def test_sha256_matches_and_field_change_changes_hash(self):
        original = self.draft()
        expected = hashlib.sha256(approval_bytes(original)).hexdigest()
        self.assertEqual(approval_sha256(original), expected)
        changed = NewsDraft.from_dict(original.to_dict() | {"body": original.body + "!"})
        self.assertNotEqual(expected, approval_sha256(changed))


if __name__ == "__main__": unittest.main()
