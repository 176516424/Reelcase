# Contributing to Reelcase / 贡献指南

Thanks for your interest in improving Reelcase! / 感谢你对 Reelcase 的关注！

## Project layout / 项目结构

```
reelcase/          Python core (stdlib only): unit-test engine + black-box replay core
  bridge/          Modular Node ↔ Python JSON protocol handlers (case_gen, healing, ai_maintenance, blackbox_ops, ...)
  blackbox/        Replay engine (harness, workbench, executors, assertions, history, classify, mutate, diff_targets, boundary, report, CLI)
bridge.py          Thin backward-compatible facade re-exporting reelcase/bridge/
extension.js       VS Code extension entry: activation, commands, webview, status bar
blackbox-ui.js     Thin backward-compatible facade re-exporting ui/
ui/                Modular VS Code UI (activate, audit, config, run-contract, editor-ux, progress, debug, diagnostics, v023-commands, ux-enhancements)
schemas/           JSON Schemas for workbench.json and refs.json (wired to jsonValidation)
test/              Python unittest (test_*.py) + Node --test suites + real VS Code integration
scripts/test.sh    One-command verification
workbench.json     Default (portable, repo-internal) manifest
```

## Development setup / 开发环境

Requirements: Python 3.10+, Node.js 18+, VS Code (for the integration suite).

```bash
# Python tests
PYTHONPATH=. python -m unittest discover -s test -p "test_*.py"

# Node tests
node --test test/audit.test.js test/dashboard.test.js test/blackbox-activation.test.js test/blackbox-ui.test.js test/contracts.test.js

# Everything: Python + Node + compat verify + manifest validation + replay + VSIX build
bash scripts/test.sh
```

The manifest must stay valid after any engine change:

```bash
PYTHONPATH=. python -m reelcase.blackbox.workbench validate workbench.json
```

## Ground rules / 硬性规则

1. **Every bug fix ships with a regression test.** Each bug fix must come with a regression test (Python or Node).
2. **Manifest compatibility first.** Schema changes go through `workbench.validate_manifest` and `verify_compat.py`; old manifests must keep replaying or require an explicit migration note in `CHANGELOG.md`. Manifest schema changes must pass validation and compatibility self-checks; breaking changes need migration notes.
3. **No secrets in manifests, refs or cassettes.** Never commit keys/tokens; the redaction layer exists to help, not to be bypassed. Do not commit keys/tokens; the redaction layer is not a reason to relax.
4. **Windows paths and encodings.** The engine is exercised daily on Windows; avoid hard-coded POSIX assumptions (use `pathlib`, explicit `encoding="utf-8"`).
5. AI prompts live in `reelcase/bridge/` (`case_gen.py`, `healing.py`, `ai_maintenance.py`); if you change one, keep the AST pre-filter and replay-before-write verification gates intact and note the expected effect on first-pass rate.

## Pull requests / 提交 PR

1. Fork & create a branch from `main` (`feat/...`, `fix/...`, `docs/...`).
2. Run the full test suite; include the output summary in the PR description.
3. Update `CHANGELOG.md` under **Unreleased** for user-visible changes.
4. Keep PRs focused; one logical change per PR.

## Issues / 问题反馈

- Bug reports: include VS Code version, OS, Python version, the relevant Output-channel log (`Reelcase` channel), and a minimal manifest/function to reproduce (no proprietary code).
- Feature requests: describe the workflow gap first (what you had to do by hand), then the proposed behavior.
