from __future__ import annotations

import hashlib
import json
from .model import NewsDraft

APPROVAL_POLICY_VERSION = "simplified-news-mvp/2026-07-22"

def approval_bytes(draft: NewsDraft) -> bytes:
    value={"version":1,"policy_version":APPROVAL_POLICY_VERSION,"store_id":draft.store_id,"title":draft.title,
           "body":draft.body,"image_paths":list(draft.image_paths),"publish_at":draft.publish_at}
    return json.dumps(value,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf-8")

def approval_sha256(draft: NewsDraft) -> str:
    return hashlib.sha256(approval_bytes(draft)).hexdigest()
