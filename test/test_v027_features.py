"""v0.27.0 可复现基准套件、实测门禁阈值与展示材料回归测试。"""
from __future__ import annotations

import json
import pathlib
import shutil
import tempfile
import unittest

from benchmarks.run_bench import main as run_bench_main
from reelcase.bridge.blackbox_ops import cmd_blackbox_quick_onboard


class SameFileModelFieldExtractionTest(unittest.TestCase):
    def test_same_file_dataclass_fields_are_filled_into_generated_case(self):
        """回归：case_gen 原用未定义的 target 读源码，异常被吞后模型字段永远为空。"""
        root = pathlib.Path(__file__).resolve().parent.parent
        src = root / "benchmarks" / "targets" / "fastapi_service.py"
        with tempfile.TemporaryDirectory() as tmp:
            ws = pathlib.Path(tmp)
            shutil.copy2(src, ws / src.name)
            res = cmd_blackbox_quick_onboard({"root": str(ws), "maxCases": 10})
            manifest = json.loads(pathlib.Path(res["manifestPath"]).read_text(encoding="utf-8"))
            entry = next(e for e in manifest["entries"] if e.get("symbol") == "create_order_record")
            payload = (entry.get("inputs") or {}).get("payload") or {}
            self.assertEqual(set(payload), {"tenant", "amount", "currency"},
                             f"同文件 BaseModel/dataclass 字段必须自动填充，实际：{payload}")


class ReproducibleBenchmarkTest(unittest.TestCase):
    def test_benchmark_meets_zero_ai_first_pass_threshold(self):
        payload = run_bench_main(write_outputs=False)
        self.assertEqual(payload["schema_version"], "reelcase-bench-v1")
        summary = payload["summary"]
        self.assertGreaterEqual(summary["overall_first_pass_pct"], 75.0)
        self.assertGreater(summary["avg_kill_after_pct"], summary["avg_kill_before_pct"],
                           "边界变体必须真正提升变异击杀率，不能因调用异常被静默吞掉")
        suites = {s["id"]: s for s in payload["suites"]}
        self.assertGreaterEqual(suites["fastapi_service"]["zero_ai_first_pass_pct"], 80.0)
        self.assertGreater(suites["fastapi_service"]["boundary_variants_added"], 0,
                           "boundary.generate_boundary_variants 必须用 case_name= 关键字调用并真正写入变体")
        self.assertGreater(suites["fastapi_service"]["total_entries_after_boundary"],
                           suites["fastapi_service"]["zero_ai_passed"])

    def test_docs_and_committed_benchmark_artifacts_exist(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        self.assertTrue((root / "benchmarks" / "REPORT.md").is_file())
        summary = json.loads((root / "benchmarks" / "summary.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(summary["summary"]["overall_first_pass_pct"], 75.0)
        self.assertGreater(summary["summary"]["avg_kill_after_pct"], summary["summary"]["avg_kill_before_pct"],
                           "提交的基准快照必须反映边界变体生效后的击杀率")
        self.assertTrue((root / "docs" / "demo-script.md").is_file())
        landing = (root / "docs" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Reelcase", landing)
        self.assertIn("benchmarks/REPORT.md", landing)


if __name__ == "__main__":
    unittest.main()
