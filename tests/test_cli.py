import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT=Path.cwd().resolve(); SRC=str(PROJECT_ROOT/"src")

class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir="."); self.work=Path(self.temp.name).resolve(); self.db=self.work/"state.sqlite3"; self.input_path=self.work/"news.json"
        self.input_path.write_text(json.dumps({"store_id":"store-1","title":"여름 신메뉴 안내","body":"시원한 여름 신메뉴를 준비했습니다.","image_paths":[],"publish_at":None},ensure_ascii=False),encoding="utf-8")
    def tearDown(self): self.temp.cleanup()
    def run_cli(self,*args,expected=0):
        env=os.environ.copy(); env["PYTHONPATH"]=SRC
        r=subprocess.run([sys.executable,"-m","naver_place_news.cli",*map(str,args)],cwd=PROJECT_ROOT,env=env,text=True,encoding="utf-8",capture_output=True)
        self.assertEqual(r.returncode,expected,r.stderr+r.stdout); self.assertEqual(r.stderr,""); lines=r.stdout.splitlines(); self.assertEqual(len(lines),1,r.stdout); return json.loads(lines[0])
    def create_and_approve(self):
        db=self.db.relative_to(PROJECT_ROOT).as_posix(); inp=self.input_path.relative_to(PROJECT_ROOT).as_posix()
        self.run_cli("init","--db",db); created=self.run_cli("create","--db",db,"--input",inp); self.run_cli("approve","--db",db,"--draft-id",created["draft_id"]); return created["draft_id"]

    def test_full_dry_run_flow_has_exact_artifact_and_verified(self):
        draft_id=self.create_and_approve(); before=set((PROJECT_ROOT/"var"/"dry-run-publications").glob("*.json"))
        result=self.run_cli("publish","--db",self.db.relative_to(PROJECT_ROOT).as_posix(),"--draft-id",draft_id,"--backend","dry-run")
        self.assertEqual(result["state"],"VERIFIED"); artifact=PROJECT_ROOT/"var"/"dry-run-publications"/f"v3-{result['approval_sha256']}.json"
        after=set((PROJECT_ROOT/"var"/"dry-run-publications").glob("*.json"))
        self.assertEqual(after,before|{artifact})
        payload=json.loads(artifact.read_text(encoding="utf-8")); self.assertEqual(payload["approval_sha256"],result["approval_sha256"]); self.assertNotIn("draft_id",payload)

    def test_browser_locked_and_approved_preserved(self):
        draft_id=self.create_and_approve(); error=self.run_cli("publish","--db",self.db.relative_to(PROJECT_ROOT).as_posix(),"--draft-id",draft_id,"--backend","browser",expected=2)
        self.assertEqual(error["error"],"POLICY_NOT_VERIFIED"); shown=self.run_cli("show","--db",self.db.relative_to(PROJECT_ROOT).as_posix(),"--draft-id",draft_id); self.assertEqual(shown["state"],"APPROVED")

    def test_argparse_error_is_single_stdout_json(self):
        self.assertEqual(self.run_cli("publish",expected=2)["error"],"ARGUMENT_ERROR")

    def test_invalid_json_escape_and_sensitive_names_are_safe(self):
        self.run_cli("init","--db",self.db.relative_to(PROJECT_ROOT).as_posix()); self.input_path.write_text("{broken",encoding="utf-8")
        self.assertEqual(self.run_cli("create","--db",self.db.relative_to(PROJECT_ROOT).as_posix(),"--input",self.input_path.relative_to(PROJECT_ROOT).as_posix(),expected=2)["error"],"INVALID_INPUT")
        self.assertEqual(self.run_cli("init","--db","../outside.sqlite3",expected=2)["error"],"UNSAFE_PATH")
        for name in (".env","cookie.json","my-token.json","credentials.txt","client_secret.json","client.crt","client.cer","client.der","client.ppk"):
            path=self.work/name; path.write_text("TOP-SECRET-VALUE",encoding="utf-8")
            error=self.run_cli("create","--db",self.db.relative_to(PROJECT_ROOT).as_posix(),"--input",path.relative_to(PROJECT_ROOT).as_posix(),expected=2)
            self.assertEqual(error["error"],"UNSAFE_PATH"); self.assertNotIn("TOP-SECRET-VALUE",json.dumps(error))
        for name in (".env","token.json","client.pfx"):
            path=self.work/name; path.write_text("TOP-SECRET-VALUE",encoding="utf-8")
            error=self.run_cli("init","--db",path.relative_to(PROJECT_ROOT).as_posix(),expected=2)
            self.assertEqual(error["error"],"UNSAFE_PATH"); self.assertEqual(path.read_text(encoding="utf-8"),"TOP-SECRET-VALUE")

    def test_publish_terminal_failure_states_return_nonzero_json(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        from naver_place_news.cli import run
        from naver_place_news.model import NewsDraft
        from naver_place_news.publisher import PreSideEffectError, PublicationObservation, PublishReceipt
        from naver_place_news.repository import Repository
        db_arg=self.db.relative_to(PROJECT_ROOT).as_posix(); repo=Repository(self.db); repo.initialize()
        base={"store_id":"store-1","title":"상태 종료 테스트","body":"충분히 긴 상태 종료 테스트 본문입니다.","image_paths":[],"publish_at":None}
        class Fault:
            def __init__(self,mode): self.mode=mode; self.package=None
            def preflight(self): pass
            def publish(self,package):
                self.package=package
                if self.mode=="UNKNOWN": raise RuntimeError("SECRET-MUST-NOT-LEAK")
                if self.mode=="FAILED": raise PreSideEffectError("SECRET-MUST-NOT-LEAK")
                return PublishReceipt("x",PROJECT_ROOT/"unused")
            def read_back(self,receipt):
                return PublicationObservation(self.package.draft.store_id,self.package.draft.title,
                    self.package.draft.body+" 불일치",(),self.package.draft.publish_at,self.package.approval_sha256,receipt.external_id)
        for index,state in enumerate(("UNKNOWN","FAILED","MISMATCH")):
            draft=NewsDraft.from_dict(base | {"title":base["title"]+str(index)})
            draft_id=repo.create_draft(draft); repo.approve(draft_id); out=StringIO()
            with patch("naver_place_news.cli._publisher",return_value=Fault(state)),redirect_stdout(out):
                code=run(["publish","--db",db_arg,"--draft-id",draft_id,"--backend","dry-run"])
            payload=json.loads(out.getvalue()); self.assertEqual(code,2); self.assertEqual(payload["state"],state)
            self.assertNotIn("SECRET-MUST-NOT-LEAK",out.getvalue())

    def test_unknown_is_nonzero_and_reconcile_recovers_without_publish(self):
        draft_id=self.create_and_approve()
        from naver_place_news.repository import Repository
        from naver_place_news.publisher import DryRunPublisher
        repo=Repository(self.db); package=repo.begin_publish(draft_id); DryRunPublisher(PROJECT_ROOT).publish(package); repo.record_failure(draft_id,"UNKNOWN","PUBLISH_OUTCOME_UNKNOWN")
        result=self.run_cli("reconcile","--db",self.db.relative_to(PROJECT_ROOT).as_posix(),"--draft-id",draft_id,"--backend","dry-run")
        self.assertEqual(result["state"],"VERIFIED")


if __name__ == "__main__": unittest.main()
