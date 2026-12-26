"""A.T.L.A.S. shared public Kraken data client.

Within one Actions job, reuse fresh pair metadata and identical completed-candle
requests across departments. No private endpoints or cached executable quotes.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.kraken.com/0/public/"
CACHE_VERSION = 1

def cache_directory():
    if os.getenv("ATLAS_MARKET_CACHE_DISABLE") == "1":
        return None
    explicit = os.getenv("ATLAS_MARKET_CACHE_DIR")
    if explicit:
        return Path(explicit)
    if os.getenv("GITHUB_ACTIONS", "").lower() == "true":
        root = os.getenv("RUNNER_TEMP")
        parts = [os.getenv(k, "") for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB")]
        if root and all(re.fullmatch(r"[a-zA-Z0-9_-]+", p) for p in parts):
            return Path(root) / ("atlas-public-market-" + "-".join(parts))
    return None

def cache_policy(endpoint, params):
    # The all-market ticker feeds discovery and equity marks; it is deliberately not
    # reused. Every price quote
    # (including pair-specific top of book) stays a fresh API request.
    if endpoint == "AssetPairs" and not params:
        return (600, None)
    if endpoint == "OHLC" and set(params) == {"pair", "interval"}:
        try:
            interval = int(params["interval"]) * 60
        except (ValueError, TypeError):
            return None
        if interval > 0:
            return (300, interval)
    return None

def _fetch(endpoint, params):
    url = API + endpoint
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "ATLAS-Public-Research/1.0"})
    with urllib.request.urlopen(req, timeout=25) as response:
        payload = json.loads(response.read().decode("utf-8"))
    errors = payload.get("error") or []
    if errors:
        raise RuntimeError("; ".join(errors))
    return payload["result"]

def _current_forming_bar(result, interval, observed):
    # Kraken includes a forming candle even when 'since' is used. Cache only
    # if the response actually belongs to the current interval; downstream
    # callers still remove that final candle.
    try:
        keys = [k for k in result if k != "last"]
        if len(keys) != 1:
            return False
        return int(result[keys[0]][-1][0]) == int(observed // interval) * interval
    except (IndexError, ValueError, TypeError, KeyError):
        return False

def _valid_cached(record, policy, now):
    if not isinstance(record, dict) or record.get("version") != CACHE_VERSION:
        return False
    observed = record.get("observed")
    result = record.get("result")
    if not isinstance(observed, (int, float)) or not math.isfinite(observed) or not isinstance(result, dict) or not result:
        return False
    ttl, interval = policy
    if not 0 <= now - observed <= ttl:
        return False
    if interval is not None:
        return (int(now // interval) == int(observed // interval)
                and _current_forming_bar(result, interval, now))
    return True

def _write_cache(path, record):
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            tmp = Path(handle.name)
            json.dump(record, handle, separators=(",", ":"), allow_nan=False)
        tmp.replace(path)
    except (OSError, ValueError):
        pass  # Cache failure must not discard successfully fetched data.
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

def public_market(endpoint, params=None):
    if endpoint not in {"AssetPairs", "Ticker", "OHLC"}:
        raise ValueError("Only supported public Kraken market endpoints are allowed")
    params = dict(params or {})
    policy = cache_policy(endpoint, params)
    directory = cache_directory() if policy else None
    if directory is None:
        return _fetch(endpoint, params)
    key = hashlib.sha256(json.dumps([CACHE_VERSION, endpoint, sorted((k, str(v)) for k, v in params.items())],
                                    separators=(",", ":")).encode()).hexdigest()
    path = directory / (key + ".json")
    now = time.time()
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if _valid_cached(record, policy, now):
            return record["result"]
    except (OSError, ValueError, TypeError):
        pass
    start = time.time()
    result = _fetch(endpoint, params)
    finished = time.time()
    _, interval = policy
    record = {"version": CACHE_VERSION, "observed": start, "result": result}
    if _valid_cached(record, policy, finished) and (interval is None or
            int(start // interval) == int(finished // interval)):
        _write_cache(path, record)
    return result

def closed_candles(result, count, *, skip_bad_rows=False):
    """Preserve each caller's old malformed-data policy; omit the open candle."""
    key = next((k for k in result if k != "last"), None)
    if not key:
        return []
    candles = []
    for row in result[key][:-1][-count:]:
        try:
            candles.append({"time": int(row[0]), "open": float(row[1]),
                            "high": float(row[2]), "low": float(row[3]),
                            "close": float(row[4]), "volume": float(row[6])})
        except (TypeError, ValueError, IndexError):
            if not skip_bad_rows:
                raise
    return candles
