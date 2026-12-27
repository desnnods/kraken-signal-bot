"""Regression guard for the agreed single-package physical layout."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DEPARTMENTS = {"intelligence", "strategies", "execution", "learning", "legacy"}


class RepositoryLayoutTests(unittest.TestCase):
    def test_no_root_python_or_technical_docs(self):
        self.assertEqual(list(ROOT.glob("*.py")), [])
        self.assertEqual({p.name for p in ROOT.glob("*.md")}, {"README.md"})
        self.assertTrue(DEPARTMENTS.issubset({p.name for p in (ROOT / "atlas").iterdir()
                                             if p.is_dir()}))
        self.assertTrue((ROOT / "docs" / "ATLAS_ARCHITECTURE.md").is_file())

    def test_canonical_code_does_not_depend_on_archived_entry_points(self):
        aliases = {p.stem for p in (ROOT / "atlas" / "legacy").glob("*.py")
                   if p.stem != "__init__"}
        for path in (ROOT / "atlas").rglob("*.py"):
            if path.parent.name == "legacy":
                continue
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], aliases, str(path))
                        self.assertFalse(alias.name.startswith("atlas.legacy."), str(path))
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    self.assertNotIn((node.module or "").split(".")[0], aliases, str(path))
                    self.assertFalse((node.module or "").startswith("atlas.legacy."), str(path))
