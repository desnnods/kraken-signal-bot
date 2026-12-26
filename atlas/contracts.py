"""Shared immutable message envelope for offline specialist handoffs."""
from dataclasses import dataclass
from typing import Any
import json
import hashlib

def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

@dataclass(frozen=True)
class Evidence:
    department: str
    source_commit: str
    snapshot_id: str
    status: str
    payload_json: bytes
    @classmethod
    def create(cls, department, source_commit, snapshot_id, status, payload):
        if status not in {"observed", "missing", "blocked", "replayed"}:
            raise ValueError("Invalid evidence status")
        return cls(department, source_commit, snapshot_id, status, canonical(payload))
    @property
    def payload(self):
        return json.loads(self.payload_json)
    @property
    def digest(self):
        return hashlib.sha256(self.payload_json).hexdigest()
