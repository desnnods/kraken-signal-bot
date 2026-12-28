"""Lossless bounded-blob storage for the live research ledger.

The legacy JSON file remains the entry point. Large snapshots use a JSON
manifest and immutable, independently compressed chunks beside it. All chunks
are written before publishing the manifest; obsolete chunks are removed only
afterward. No historical records are pruned.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

FORMAT = "atlas-research-chunks-v1"
CHUNK_BYTES = 8 * 1024 * 1024
INLINE_BYTES = 16 * 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")


def chunk_dir(path):
    path = Path(path)
    return path.with_name(path.name + ".chunks")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def write_json_state(path, state):
    """Preserve the existing sorted, indented JSON checkpoint format."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(path)


def read_json_state(path, *, research_path, root_error):
    """Read an ordinary state or fail closed for an existing research ledger."""
    if not path.exists():
        return {}
    if path == research_path:
        return read_research(path)
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {"_read_error": root_error}
    except (OSError, json.JSONDecodeError) as exc:
        return {"_read_error": f"{type(exc).__name__}: {exc}"}


def read_research(path):
    """Read inline legacy JSON or verify and reconstruct the full snapshot."""
    path = Path(path)
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("Research state must be a JSON object")
    if "_atlas_storage" not in value:
        return value
    if value["_atlas_storage"] != FORMAT:
        raise ValueError("Unknown research storage format")
    entries = value.get("chunks")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Invalid research chunk manifest")
    payload = bytearray()
    for entry in entries:
        digest, size = entry["sha256"], entry["bytes"]
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ValueError("Invalid research chunk digest")
        if not isinstance(size, int) or not 0 < size <= CHUNK_BYTES:
            raise ValueError("Invalid research chunk size")
        part = gzip.decompress((chunk_dir(path) / (digest + ".gz")).read_bytes())
        if len(part) != size or _digest(part) != digest:
            raise ValueError("Research chunk failed integrity check")
        payload.extend(part)
    if len(payload) != value["bytes"] or _digest(payload) != value["sha256"]:
        raise ValueError("Research snapshot failed integrity check")
    restored = json.loads(payload)
    if not isinstance(restored, dict):
        raise ValueError("Research state must be a JSON object")
    return restored


def write_research(path, snapshot):
    """Write all JSON values losslessly, including unknown fields and duplicates."""
    path = Path(path)
    payload = json.dumps(snapshot, separators=(",", ":"), sort_keys=True).encode("utf-8")
    directory = chunk_dir(path)
    keep = set()
    if len(payload) <= INLINE_BYTES:
        _atomic_write(path, payload)
    else:
        directory.mkdir(exist_ok=True)
        entries = []
        for offset in range(0, len(payload), CHUNK_BYTES):
            part = payload[offset:offset + CHUNK_BYTES]
            digest = _digest(part)
            name = digest + ".gz"
            target = directory / name
            # Reuse an existing chunk only if it is identical and intact.
            if not target.exists() or gzip.decompress(target.read_bytes()) != part:
                _atomic_write(target, gzip.compress(part, compresslevel=3, mtime=0))
            keep.add(name)
            entries.append({"sha256": digest, "bytes": len(part)})
        manifest = {"_atlas_storage": FORMAT, "bytes": len(payload),
                    "sha256": _digest(payload), "chunks": entries}
        _atomic_write(path, json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"))
    # Old Git commits retain their complete manifests and chunks. At the
    # current revision remove only unreferenced files owned by this format.
    if directory.exists():
        for item in directory.glob("*.gz"):
            if _DIGEST.fullmatch(item.stem) and item.name not in keep:
                item.unlink()
    return len(payload)


def verify_research(path):
    """Verify every referenced chunk and the complete uncompressed snapshot."""
    data = read_research(path)
    if not isinstance(data.get("signals"), list) or not isinstance(data.get("candle_board"), dict):
        raise ValueError("Missing signal or candle-board ledger")
    print(f"Verified research snapshot: {len(data['signals']):,} signals; "
          f"{len(data['candle_board']):,} candle-board snapshots.")
    return data


if __name__ == "__main__":
    import sys
    verify_research(Path(sys.argv[1]))
