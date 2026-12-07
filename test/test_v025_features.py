"""v0.25.0 增量回放、PR 摘要、presets 共享预设与 matrix 参数化矩阵回归测试。"""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from reelcase.blackbox import diff_targets, workbench
from reelcase.bridge import cmd_blackbox_affected_entries


class PresetsAndMatrixTest(unittest.TestCase):
    def test_presets_and_matrix_expand_and_replay_green(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "calc.py").write_text(
                "def add(a, b):\n    return a + b\n",
                encoding="utf-8",
            )
            manifest = {
                "schema_version": "workbench-v1",
                "name": "v025-matrix-demo",
                "refs": [],
                "presets": {
                    "py_calc": {
                        "kind": "ast_function",
                        "path": "calc.py",
                        "timeout": 5,
                        "scrubbers": ["timestamps"],
                    }
                },
                "entries": [
                    {
                        "name": "add_cases",
                        "preset": "py_calc",
                        "symbol": "add",
                        "matrix": [
                            {"id": "pos", "inputs": {"a": 1, "b": 2}, "expect": {"return": {"equals": 3}}},
                            {"id": "neg", "inputs": {"a": -5, "b": 2}, "expect": {"return": {"equals": -3}}},
                            {"inputs": {"a": 0, "b": 0}, "expect": {"return": {"equals": 0}}},
                        ],
                    }
                ],
            }
            normalized = workbench.validate_manifest(manifest)
            names = [e["name"] for e in normalized["entries"]]
            self.assertEqual(names, ["add_cases[pos]", "add_cases[neg]", "add_cases[2]"])
            for entry in normalized["entries"]:
                self.assertEqual(entry["path"], "calc.py")
                self.assertEqual(entry["timeout"], 5)
                self.assertNotIn("matrix", entry)
                self.assertNotIn("preset", entry)

            mpath = root / "workbench.json"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")
            pr_md = root / "pr_summary.md"
            rc = workbench.cmd_run(
                str(mpath),
                root=str(root),
                report_format="json",
                no_history=True,
                pr_summary=str(pr_md),
            )
            self.assertEqual(rc, 0)
            self.assertTrue(pr_md.exists())
            md_text = pr_md.read_text(encoding="utf-8")
            self.assertIn("✅ PASS", md_text)
            self.assertIn("add_cases[pos]", md_text)
            self.assertIn("**3/3** passed", md_text)

    def test_missing_preset_or_empty_matrix_rejected(self):
        base = {
            "schema_version": "workbench-v1",
            "name": "bad",
            "refs": [],
            "entries": [
                {"name": "x", "preset": "nonexistent", "path": "a.py", "kind": "ast_function", "symbol": "f"}
            ],
        }
        with self.assertRaises(workbench.ManifestError):
            workbench.validate_manifest(base)

        bad_matrix = {
            "schema_version": "workbench-v1",
            "name": "bad2",
            "refs": [],
            "entries": [
                {"name": "x", "path": "a.py", "kind": "ast_function", "symbol": "f", "matrix": []}
            ],
        }
        with self.assertRaises(workbench.ManifestError):
            workbench.validate_manifest(bad_matrix)

    def test_schema_includes_presets_and_matrix(self):
        schema = json.loads(pathlib.Path("schemas/workbench.schema.json").read_text(encoding="utf-8"))
        self.assertIn("presets", schema["properties"])
        entry_props = schema["definitions"]["entry"]["properties"]
        self.assertIn("preset", entry_props)
        self.assertIn("matrix", entry_props)


class IncrementalDiffReplayTest(unittest.TestCase):
    def test_select_affected_entries_and_pr_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "mod.py").write_text(
                "def alpha(x):\n    return x + 1\n\ndef beta(x):\n    return x * 2\n\ndef gamma(x):\n    return x - 1\n",
                encoding="utf-8",
            )
            manifest = {
                "schema_version": "workbench-v1",
                "name": "diff-demo",
                "refs": [],
                "entries": [
                    {"name": "case_alpha", "path": "mod.py", "kind": "ast_function", "symbol": "alpha"},
                    {"name": "case_beta", "path": "mod.py", "kind": "ast_function", "symbol": "beta"},
                ],
            }
            diff_text = (
                "diff --git a/mod.py b/mod.py\n"
                "--- a/mod.py\n"
                "+++ b/mod.py\n"
                "@@ -2,1 +2,1 @@\n"
                "+    return x + 1\n"
                "@@ -8,1 +8,1 @@\n"
                "+    return x - 1\n"
            )
            info = diff_targets.select_affected_entries(manifest, root, base="HEAD~1", diff_text=diff_text)
            self.assertEqual(info["changed_files"], ["mod.py"])
            self.assertEqual(info["affected_names"], ["case_alpha"])
            self.assertEqual([t["symbol"] for t in info["uncovered_targets"]], ["gamma"])

            md = diff_targets.format_pr_summary_markdown(
                {
                    "manifest": "diff-demo",
                    "duration_seconds": 0.12,
                    "summary": {"total": 1, "passed": 1, "failed": 0},
                    "results": [{"name": "case_alpha", "passed": True, "duration_seconds": 0.12}],
                },
                diff_info=info,
            )
            self.assertIn("--changed-since HEAD~1", md)
            self.assertIn("case_alpha", md)
            self.assertIn("gamma", md)

    def test_bridge_affected_entries_exported(self):
        import bridge
        self.assertIn("blackbox_affected_entries", bridge.HANDLERS)
        self.assertIs(bridge.HANDLERS["blackbox_affected_entries"], cmd_blackbox_affected_entries)


class HistoryWildcardTest(unittest.TestCase):
    def test_case_name_wildcard_returns_cross_case_details(self):
        """showHistory 依赖 caseName='*' 返回逐条明细；普通调用仍为批次汇总（向后兼容）。"""
        from reelcase.blackbox import history

        with tempfile.TemporaryDirectory() as tmp:
            db = pathlib.Path(tmp) / ".reelcase" / "history.sqlite3"
            conn = history._connect(db)
            try:
                now = history.datetime.now(history.timezone.utc).isoformat()
                cur = conn.execute(
                    "INSERT INTO runs(created_at, manifest_path, total, passed, failed, duration_ms) VALUES(?,?,?,?,?,?)",
                    (now, "w.json", 2, 1, 1, 100),
                )
                run_id = cur.lastrowid
                conn.executemany(
                    "INSERT INTO case_results(run_id, case_name, passed, duration_ms, created_at) VALUES(?,?,?,?,?)",
                    [
                        (run_id, "c1", 1, 50, now),
                        (run_id, "c1", 0, 150, now),
                        (run_id, "c2", 1, 20, now),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

            wildcard = history.query_history(db, case_name="*", limit=10)
            self.assertEqual(len(wildcard), 3)
            self.assertTrue(all("case_name" in r for r in wildcard))
            self.assertEqual(sorted(r["case_name"] for r in wildcard), ["c1", "c1", "c2"])
            self.assertTrue(any(r["duration_ms"] == 150 for r in wildcard))

            batches = history.query_history(db, limit=10)
            self.assertEqual(len(batches), 1)
            self.assertIn("total", batches[0])
            self.assertNotIn("case_name", batches[0])


if __name__ == "__main__":
    unittest.main()
