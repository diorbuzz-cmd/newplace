import unittest

from naver_place_news.model import NewsDraft


class NewsDraftTests(unittest.TestCase):
    def valid_value(self):
        return {"store_id": "store-1", "title": "여름 신메뉴 안내", "body": "시원한 여름 신메뉴를 준비했습니다.", "image_paths": [], "publish_at": "2026-07-23T01:00:00Z"}

    def test_accepts_exact_fields_in_any_order_and_round_trips(self):
        value = self.valid_value()
        self.assertEqual(NewsDraft.from_dict(dict(reversed(list(value.items())))).to_dict(), value)

    def test_rejects_unknown_or_missing_fields(self):
        for value in (self.valid_value() | {"extra": True}, {k: v for k, v in self.valid_value().items() if k != "body"}):
            with self.assertRaisesRegex(ValueError, "exact keys"):
                NewsDraft.from_dict(value)

    def test_enforces_title_and_body_lengths(self):
        for title in ("1234", "가" * 41):
            with self.assertRaisesRegex(ValueError, "title"):
                NewsDraft.from_dict(self.valid_value() | {"title": title})
        for body in ("가" * 9, "가" * 1001):
            with self.assertRaisesRegex(ValueError, "body"):
                NewsDraft.from_dict(self.valid_value() | {"body": body})

    def test_mvp_rejects_every_nonempty_image_paths_array(self):
        for path in ("assets/menu.png", "/tmp/a.png", "../a.png", "C:\\a.png"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "MVP.*image"):
                NewsDraft.from_dict(self.valid_value() | {"image_paths": [path]})

    def test_accepts_null_or_strict_utc_z_and_rejects_other_times(self):
        self.assertIsNone(NewsDraft.from_dict(self.valid_value() | {"publish_at": None}).publish_at)
        for timestamp in ("2026-07-23T01:00:00+00:00", "2026-02-30T01:00:00Z", "now"):
            with self.assertRaisesRegex(ValueError, "publish_at"):
                NewsDraft.from_dict(self.valid_value() | {"publish_at": timestamp})


if __name__ == "__main__": unittest.main()
