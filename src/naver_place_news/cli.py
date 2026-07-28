from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .draft_generation import DraftGenerationRequest, DraftGenerationService, TemplateCandidateGenerator
from .model import NewsDraft
from .publisher import BrowserPublisher, DryRunPublisher, PolicyNotVerifiedError, _is_reparse, _read_regular_no_follow
from .repository import InvalidTransitionError, Repository
from .service import PublishingService

class UnsafePathError(ValueError): pass
class ArgumentError(ValueError): pass
_MAX_INPUT_BYTES=1024*1024

class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message): raise ArgumentError("invalid command arguments")

def _parser() -> argparse.ArgumentParser:
    parser=JsonArgumentParser(prog="naver-place-news")
    commands=parser.add_subparsers(dest="command",required=True,parser_class=JsonArgumentParser)
    init=commands.add_parser("init"); init.add_argument("--db",required=True)
    create=commands.add_parser("create"); create.add_argument("--db",required=True); create.add_argument("--input",required=True)
    generate=commands.add_parser("draft-generate"); generate.add_argument("--db",required=True); generate.add_argument("--input",required=True)
    select=commands.add_parser("draft-select"); select.add_argument("--db",required=True); select.add_argument("--generation-id",required=True); select.add_argument("--candidate-id",required=True)
    approve=commands.add_parser("approve"); approve.add_argument("--db",required=True); approve.add_argument("--draft-id",required=True)
    for name in ("publish","reconcile"):
        command=commands.add_parser(name); command.add_argument("--db",required=True); command.add_argument("--draft-id",required=True); command.add_argument("--backend",choices=("dry-run","browser"),required=True)
    show=commands.add_parser("show"); show.add_argument("--db",required=True); show.add_argument("--draft-id",required=True)
    return parser

def _safe_path(root: Path,raw: str,*,must_exist: bool=False) -> Path:
    path=Path(raw)
    if path.is_absolute() or "\\" in raw or any(part in ("",".","..") for part in raw.split("/")):
        raise UnsafePathError("unsafe project path")
    candidate=root.joinpath(*raw.split("/")); current=root
    for part in raw.split("/")[:-1]:
        current=current/part
        if current.exists() and (current.is_symlink() or _is_reparse(current.lstat())): raise UnsafePathError("unsafe project path")
    resolved=candidate.resolve(strict=must_exist)
    if (not resolved.is_relative_to(root) or
        (candidate.exists() and (candidate.is_symlink() or _is_reparse(candidate.lstat())))):
        raise UnsafePathError("unsafe project path")
    return resolved

_SENSITIVE_WORDS={"env","cookie","cookies","credential","credentials","token","tokens","secret","secrets","authorization","auth"}
_SENSITIVE_SUFFIXES={".env",".key",".pem",".p12",".pfx",".crt",".cer",".der",".ppk",".jks",".keystore",".p7b",".p7c",".p8"}
def _reject_sensitive_name(raw: str) -> None:
    for part in raw.split("/"):
        lowered=part.casefold()
        words={word for word in re.split(r"[^a-z0-9]+",lowered) if word}
        if lowered==".env" or Path(lowered).suffix in _SENSITIVE_SUFFIXES or words & _SENSITIVE_WORDS:
            raise UnsafePathError("sensitive input filenames are forbidden")

def _safe_input_path(root: Path,raw: str) -> Path:
    _reject_sensitive_name(raw)
    if Path(raw).suffix.casefold() != ".json": raise UnsafePathError("input must be a JSON file")
    return _safe_path(root,raw,must_exist=True)

def _safe_db_path(root: Path,raw: str) -> Path:
    _reject_sensitive_name(raw)
    if Path(raw).suffix.casefold() != ".sqlite3": raise UnsafePathError("database must use .sqlite3")
    return _safe_path(root,raw)

def _emit(value: dict[str,object]) -> None: print(json.dumps(value,ensure_ascii=False,separators=(",",":")))
def _publisher(name: str,root: Path): return DryRunPublisher(root) if name=="dry-run" else BrowserPublisher()

def run(argv: list[str]|None=None) -> int:
    args=_parser().parse_args(argv); root=Path.cwd().resolve(strict=True)
    if not (root/"AGENTS.md").is_file() or not (root/"pyproject.toml").is_file(): raise UnsafePathError("not approved project root")
    repository=Repository(_safe_db_path(root,args.db)); service=PublishingService(repository); generation_service=DraftGenerationService(repository,TemplateCandidateGenerator())
    if args.command=="init": repository.initialize(); result={"ok":True,"db":args.db}
    elif args.command=="create":
        value=json.loads(_read_regular_no_follow(_safe_input_path(root,args.input),max_bytes=_MAX_INPUT_BYTES).decode("utf-8")); draft_id=service.create(NewsDraft.from_dict(value)); result={"ok":True,"draft_id":draft_id,"state":"DRAFT"}
    elif args.command=="draft-generate":
        value=json.loads(_read_regular_no_follow(_safe_input_path(root,args.input),max_bytes=_MAX_INPUT_BYTES).decode("utf-8")); result={"ok":True}|generation_service.generate(DraftGenerationRequest.from_dict(value))
    elif args.command=="draft-select": result={"ok":True}|generation_service.select(args.generation_id,args.candidate_id)
    elif args.command=="approve":
        digest=service.approve(args.draft_id); result={"ok":True,"draft_id":args.draft_id,"state":"APPROVED","approval_sha256":digest}
    elif args.command=="publish": result=service.publish_and_verify(args.draft_id,_publisher(args.backend,root))
    elif args.command=="reconcile": result=service.reconcile(args.draft_id,_publisher(args.backend,root))
    else: result=repository.get(args.draft_id)
    _emit(result)
    if args.command in {"publish","reconcile"}: return 0 if result.get("state")=="VERIFIED" else 2
    return 0

def main() -> int:
    try: return run()
    except ArgumentError:
        _emit({"ok":False,"error":"ARGUMENT_ERROR","message":"invalid command arguments"})
    except UnsafePathError:
        _emit({"ok":False,"error":"UNSAFE_PATH","message":"path rejected by safety policy"})
    except PolicyNotVerifiedError:
        _emit({"ok":False,"error":"POLICY_NOT_VERIFIED","message":"publisher capability is not policy verified"})
    except InvalidTransitionError:
        _emit({"ok":False,"error":"INVALID_TRANSITION","message":"state transition rejected"})
    except (json.JSONDecodeError,UnicodeDecodeError,ValueError,KeyError,TypeError):
        _emit({"ok":False,"error":"INVALID_INPUT","message":"input validation failed"})
    except Exception as exc:
        _emit({"ok":False,"error":"INTERNAL_ERROR","message":type(exc).__name__})
    return 2

if __name__=="__main__": sys.exit(main())
