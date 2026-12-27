import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from atlas.strategies import discovery as live_research
from atlas import legacy_storage as storage
from atlas.learning import coordination as market_team
from atlas.learning import feedback as learning_loop


class ResearchStorageTests(unittest.TestCase):
    def test_legacy_to_chunks_preserves_every_field_and_all_readers(self):
        state = live_research.fresh_state()
        state["signals"] = [{"id": "duplicate", "markouts": {"24": {"net_return_pct": -1}}},
                            {"id": "duplicate", "extra": "é" * 300}]
        state["seen"] = {"duplicate": True, "orphan": False}
        state["candle_board"] = {"PAIR:1": {"readings": {"rsi": 55}}}
        state["other"] = {"legacy": ["keep", None, 1.25]}
        with tempfile.TemporaryDirectory() as temp, patch.object(storage, "INLINE_BYTES", 64), patch.object(storage, "CHUNK_BYTES", 128):
            path = Path(temp) / "live_research_state.json"
            path.write_text(json.dumps(state))
            self.assertEqual(storage.read_research(path), state)
            storage.write_research(path, state)
            self.assertEqual(storage.read_research(path), state)
            manifest = json.loads(path.read_text())
            self.assertGreater(len(manifest["chunks"]), 1)
            self.assertTrue(all(f.stat().st_size < 1024 for f in storage.chunk_dir(path).glob("*.gz")))
            with patch.object(live_research, "STATE_PATH", path), patch.object(market_team, "RESEARCH", path), patch.object(learning_loop, "RESEARCH", path):
                self.assertEqual(live_research.load_state()["signals"], state["signals"])
                self.assertEqual(market_team.read_json(path), state)
                self.assertEqual(learning_loop.read_json(path), state)
                live_research.save_state(live_research.load_state())
                restored = live_research.load_state()
                for key in ("signals", "seen", "candle_board", "other"):
                    self.assertEqual(restored[key], state[key])

    def test_interrupted_manifest_write_preserves_old_snapshot(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(storage, "INLINE_BYTES", 1), patch.object(storage, "CHUNK_BYTES", 128):
            path = Path(temp) / "state.json"
            old, new = {"data": "a" * 500}, {"data": "b" * 500}
            storage.write_research(path, old)
            real_write = storage._atomic_write
            def fail_manifest(target, data):
                if target == path:
                    raise OSError("interrupted")
                real_write(target, data)
            with patch.object(storage, "_atomic_write", side_effect=fail_manifest):
                with self.assertRaises(OSError):
                    storage.write_research(path, new)
            self.assertEqual(storage.read_research(path), old)
            storage.write_research(path, new)
            self.assertEqual(storage.read_research(path), new)
            needed = {x["sha256"] + ".gz" for x in json.loads(path.read_text())["chunks"]}
            self.assertEqual({x.name for x in storage.chunk_dir(path).glob("*.gz")}, needed)

    def test_missing_chunk_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(storage, "INLINE_BYTES", 1):
            path = Path(temp) / "state.json"
            storage.write_research(path, {"signals": [], "candle_board": {}})
            next(storage.chunk_dir(path).glob("*.gz")).unlink()
            with self.assertRaises(FileNotFoundError):
                storage.read_research(path)

    def test_real_github_limit_regression(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            # Larger than the rejected 106,315,634-byte snapshot.
            data = {"signals": [{"id": "preserve", "payload": "x" * 107_000_000}], "candle_board": {"a": {}}}
            self.assertGreater(storage.write_research(path, data), 106_315_634)
            self.assertLess(path.stat().st_size, 100 * 1024 * 1024)
            self.assertTrue(all(p.stat().st_size < 100 * 1024 * 1024 for p in storage.chunk_dir(path).glob("*.gz")))
            self.assertEqual(storage.read_research(path), data)
