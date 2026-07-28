from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from .repository import PublishPackage

class PolicyNotVerifiedError(RuntimeError): pass
class PreSideEffectError(RuntimeError): pass

@dataclass(frozen=True, slots=True)
class PublishReceipt:
    external_id: str
    artifact_path: Path

@dataclass(frozen=True, slots=True)
class PublicationObservation:
    store_id: str
    title: str
    body: str
    image_paths: tuple[str, ...]
    publish_at: str | None
    approval_sha256: str
    external_id: str

class Publisher(Protocol):
    def preflight(self) -> None: ...
    def publish(self, package: PublishPackage) -> PublishReceipt: ...
    def locate(self, approval_sha256: str) -> PublishReceipt | None: ...
    def read_back(self, receipt: PublishReceipt) -> PublicationObservation: ...

_ARTIFACT_KEYS=frozenset(("version","external_id","store_id","title","body","image_paths","publish_at","approval_sha256"))
_REPARSE_POINT=0x400

def _is_reparse(info: os.stat_result) -> bool:
    return bool(getattr(info,"st_file_attributes",0) & _REPARSE_POINT)

def _read_regular_no_follow(path: Path, *, max_bytes: int | None = None) -> bytes:
    before=path.lstat()
    if stat.S_ISLNK(before.st_mode) or _is_reparse(before): raise ValueError("artifact symlink or reparse point is forbidden")
    flags=os.O_RDONLY | getattr(os,"O_BINARY",0) | getattr(os,"O_NOFOLLOW",0)
    fd=os.open(path,flags)
    try:
        after=os.fstat(fd)
        if not stat.S_ISREG(after.st_mode) or _is_reparse(after): raise ValueError("artifact must be a regular non-reparse file")
        if (before.st_dev,before.st_ino)!=(after.st_dev,after.st_ino): raise ValueError("artifact changed while opening")
        if max_bytes is not None and after.st_size > max_bytes: raise ValueError("input file exceeds the size limit")
        with os.fdopen(fd,"rb",closefd=True) as handle:
            fd=-1
            content=handle.read() if max_bytes is None else handle.read(max_bytes+1)
            if max_bytes is not None and len(content) > max_bytes: raise ValueError("input file exceeds the size limit")
            return content
    finally:
        if fd >= 0: os.close(fd)

class DryRunPublisher:
    def __init__(self, project_root: Path):
        raw=Path(project_root)
        if raw.is_symlink() or _is_reparse(raw.lstat()): raise ValueError("project root must not be a symlink or reparse point")
        self.project_root=raw.resolve(strict=True)
    def preflight(self) -> None: self._output_dir()
    def _path(self,digest: str) -> Path: return self._output_dir()/f"v3-{digest}.json"
    def publish(self, package: PublishPackage) -> PublishReceipt:
        output=self._output_dir(); path=self._path(package.approval_sha256)
        value={"version":1,"external_id":f"dry:{package.approval_sha256}","store_id":package.draft.store_id,
               "title":package.draft.title,"body":package.draft.body,"image_paths":[],"publish_at":package.draft.publish_at,
               "approval_sha256":package.approval_sha256}
        content=(json.dumps(value,ensure_ascii=False,separators=(",",":"))+"\n").encode()
        if path.exists():
            if _read_regular_no_follow(path)!=content: raise ValueError("existing dry-run artifact does not match approved package")
            return PublishReceipt(value["external_id"],path)
        fd,name=tempfile.mkstemp(prefix=f".{package.approval_sha256}.",suffix=".tmp",dir=output); temp=Path(name)
        try:
            with os.fdopen(fd,"wb") as handle: handle.write(content); handle.flush(); os.fsync(handle.fileno())
            if temp.is_symlink() or _is_reparse(temp.lstat()) or temp.parent.resolve(strict=True)!=output: raise ValueError("temporary publication path escaped")
            os.replace(temp,path)
        finally:
            if temp.exists(): temp.unlink()
        _read_regular_no_follow(path)
        return PublishReceipt(value["external_id"],path)
    def locate(self, approval_sha256: str) -> PublishReceipt | None:
        path=self._path(approval_sha256)
        if not path.exists(): return None
        _read_regular_no_follow(path)
        return PublishReceipt(f"dry:{approval_sha256}",path)
    def read_back(self, receipt: PublishReceipt) -> PublicationObservation:
        output=self._output_dir(); path=receipt.artifact_path
        if path.parent.resolve(strict=True)!=output: raise ValueError("publication artifact is outside output directory")
        value=json.loads(_read_regular_no_follow(path).decode("utf-8"))
        if type(value) is not dict or set(value)!=_ARTIFACT_KEYS: raise ValueError("publication artifact has invalid exact field set")
        if type(value["image_paths"]) is not list: raise ValueError("publication artifact image_paths must be an array")
        return PublicationObservation(value["store_id"],value["title"],value["body"],tuple(value["image_paths"]),value["publish_at"],value["approval_sha256"],value["external_id"])
    def _output_dir(self) -> Path:
        var=self.project_root/"var"
        if var.exists() and (var.is_symlink() or _is_reparse(var.lstat())): raise ValueError("var directory symlink or reparse point is forbidden")
        var.mkdir(exist_ok=True); output=var/"dry-run-publications"
        if output.exists() and (output.is_symlink() or _is_reparse(output.lstat())): raise ValueError("output directory symlink or reparse point is forbidden")
        output.mkdir(exist_ok=True); resolved=output.resolve(strict=True)
        if not resolved.is_relative_to(self.project_root): raise ValueError("output directory escaped project root")
        return resolved

class BrowserPublisher:
    def __init__(self): self.external_call_count=0
    def preflight(self) -> None: raise PolicyNotVerifiedError("POLICY_NOT_VERIFIED")
    def publish(self, package: PublishPackage) -> PublishReceipt: raise PolicyNotVerifiedError("POLICY_NOT_VERIFIED")
    def locate(self, approval_sha256: str) -> PublishReceipt | None: raise PolicyNotVerifiedError("POLICY_NOT_VERIFIED")
    def read_back(self, receipt: PublishReceipt) -> PublicationObservation: raise PolicyNotVerifiedError("POLICY_NOT_VERIFIED")
