# Reelcase Reproducible Benchmark Report / 可复现基准实测报告

All numbers below are measured offline with zero AI API calls (`cmd_blackbox_quick_onboard` + `boundary` + `mutate` + `workbench run`) using Python stdlib only.

| Suite | Candidates | Zero-AI First Pass | Mutation Kill (Before → After Boundary) | Total Entries | Avg Replay / Case |
|---|---:|---:|---:|---:|---:|
| FastAPI + Pydantic + SQLAlchemy Service | 5 | **5/5 (100.0%)** | 45.0% → **55.0%** | 12 | 27.84 ms |
| CLI / Data Parser & Config Normalizer | 4 | **3/4 (75.0%)** | 25.0% → **31.2%** | 12 | 28.53 ms |
| Async Cache & Lock Worker | 3 | **2/3 (66.7%)** | 66.7% → **66.7%** | 7 | 30.76 ms |

## Aggregate Summary

- **Overall Zero-AI First-Pass Rate**: **83.3%** (10/12)
- **Average Mutation Kill Rate**: 45.6% → **51.0%**
- **Average Replay Latency**: **29.04 ms / case**

Reproduce locally:

```bash
PYTHONPATH=. python3 benchmarks/run_bench.py
```
