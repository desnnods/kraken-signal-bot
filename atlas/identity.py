"""Stable opportunity identity and per-account execution references."""
from atlas.contracts import canonical
from atlas.learning.adapters import epoch
import hashlib

VERSION="atlas-signal-id-v1"

def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()

def opportunity_id(strategy,pair,candle_time,direction):
    if (not all(isinstance(s,str) and s and ":" not in s for s in (strategy,pair))
            or type(candle_time) is not int or candle_time<0 or direction not in ("LONG","SHORT")):
        raise ValueError("Invalid signal identity")
    return f"{strategy}:{pair}:{candle_time}:{direction}"

def freeze(signal):
    sid=opportunity_id(signal.get("strategy"),signal.get("pair"),signal.get("signal_time"),signal.get("direction"))
    if sid!=signal.get("id") or not isinstance(signal.get("learning_context"),dict):
        raise ValueError("Signal identity/context mismatch")
    detected=epoch(signal.get("detected_utc"))
    if detected is None or detected<signal["signal_time"]+3600:
        raise ValueError("Unclosed signal candle")
    body={"version":VERSION,"signal_id":sid,"strategy":signal["strategy"],"pair":signal["pair"],
          "candle_time":signal["signal_time"],"direction":signal["direction"],
          "detected_epoch":detected,"context_sha256":digest(signal["learning_context"]),
          "features_sha256":digest(signal["features"])}
    return {**body,"sha256":digest(body)}

def verify(signal):
    stored=signal.get("identity")
    if not isinstance(stored,dict) or stored!=freeze(signal):
        raise ValueError("Missing or mutated signal identity")
    return stored["signal_id"]

def execution_id(account_id,signal_id,strategy_version):
    if not all(isinstance(x,str) and x for x in (account_id,signal_id,strategy_version)):
        raise ValueError("Execution identity requires scoped keys")
    return digest([VERSION,account_id,signal_id,strategy_version])
