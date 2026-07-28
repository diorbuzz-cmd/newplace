import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path.cwd().resolve()
SRC = str(PROJECT_ROOT / "src")


class DraftGenerationCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=".")
        self.work = Path(self.temp.name).resolve()
        self.db = self.work / "state.sqlite3"
        self.input_path = self.work / "materials.json"
        self.input_path.write_text(
            json.dumps(
                {
                    "store_id": "store-1",
                    "source_materials": [
                        {
                            "source_id": "user-material-1",
                            "text": "여름 신메뉴는 7월 1일부터 판매합니다. 재료 소진 시 조기 종료될 수 있습니다.",
                        }
                    ],
                    "facts": [
                        {
                            "fact_id": "fact-1",
                            "text": "여름 신메뉴는 7월 1일부터 판매합니다.",
                            "source_ids": ["user-material-1"],
                        },
                        {
                            "fact_id": "fact-2",
                            "text": "재료 소진 시 조기 종료될 수 있습니다.",
                            "source_ids": ["user-material-1"],
                        },
                    ],
                    "forbidden_terms": ["무조건"],
                    "publish_at": None,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args, expected=0):
        env = os.environ.copy()
        env["PYTHONPATH"] = SRC
        result = subprocess.run(
            [sys.executable, "-m", "naver_place_news.cli", *map(str, args)],
            cwd=PROJECT_ROOT,
            env=env,
            text=True,
            encoding="utf-8",
            capture_output=True,
        )
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        self.assertEqual(result.stderr, "")
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, result.stdout)
        return json.loads(lines[0])

    def test_generate_then_select_creates_draft(self):
        db = self.db.relative_to(PROJECT_ROOT).as_posix()
        input_path = self.input_path.relative_to(PROJECT_ROOT).as_posix()
        self.run_cli("init", "--db", db)
        generated = self.run_cli("draft-generate", "--db", db, "--input", input_path)
        self.assertEqual(len(generated["candidates"]), 3)
        selected = self.run_cli(
            "draft-select",
            "--db",
            db,
            "--generation-id",
            generated["generation_id"],
            "--candidate-id",
            "candidate-1",
        )
        shown = self.run_cli("show", "--db", db, "--draft-id", selected["draft_id"])
        self.assertEqual(shown["state"], "DRAFT")
        self.assertEqual(shown["title"], generated["candidates"][0]["title"])

    def test_oversized_input_file_is_rejected(self):
        db = self.db.relative_to(PROJECT_ROOT).as_posix()
        input_path = self.input_path.relative_to(PROJECT_ROOT).as_posix()
        self.run_cli("init", "--db", db)
        self.input_path.write_text(
            json.dumps(
                {
                    "store_id": "store-1",
                    "source_materials": [
                        {"source_id": "source-1", "text": "확인된 사실입니다." + "가" * (1024 * 1024)}
                    ],
                    "facts": [
                        {"fact_id": "fact-1", "text": "확인된 사실입니다.", "source_ids": ["source-1"]}
                    ],
                    "forbidden_terms": [],
                    "publish_at": None,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        result = self.run_cli("draft-generate", "--db", db, "--input", input_path, expected=2)
        self.assertEqual(result["error"], "INVALID_INPUT")


if __name__ == "__main__":
    unittest.main()
