# Reelcase

[![CI](https://github.com/176516424/Reelcase/actions/workflows/ci.yml/badge.svg)](https://github.com/176516424/Reelcase/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**AI-configurable unit test generator + black-box replay workbench for VS Code — zero npm dependencies.**

[中文版 README](README.zh-CN.md) · [CHANGELOG](CHANGELOG.md)

---


## What's New in v0.22 – v0.28.0

- **Single-case breakpoint debugging (`workbench debug` / `blackbox.debugEntry`)**: zero-write, no timeout, main-thread execution; reuses the VS Code-installed `ms-python.debugpy` / `ms-python.python` to hit breakpoints (top-level functions, class methods, `async def`, and `extends` variants). Debug entries pass `--stop-on-call` by default so the session pauses at the target function instead of flashing by (v0.24.3); multi-root workspace paths are normalized by drive-letter case, and `startDebugging` failures produce an explicit alert (v0.24.2).
- **Zero-dependency in-memory AST mutation testing (`workbench mutate` / `blackbox.mutateCheck`)**: stdlib-only mutation validates assertion discriminating power; surviving mutants are marked as ghost text at end-of-line, with a hover action to trigger **AI refinement (`blackbox.refineCase`)**.
- **Git Diff incremental targeting and offline boundary variants (`workbench diff-targets` / `workbench boundary`)**: focus on PR-changed functions to find coverage gaps; derive, run, and write `extends` boundary variants from type annotations with no AI required.
- **Local SQLite replay history and flaky monitoring (`workbench run --repeat N` / `workbench history` / `workbench flaky`)**: zero third-party dependencies, automatic detection of flaky cases under the same source SHA, plus semantic exit codes via `workbench run --classify`.
- **Manual AI case creation and zero-AI first-run enhancements (`blackbox.aiCreateCase`)**: describe a business scenario and let AI create and verify a Case; static inference of `self.lock/retries/cfg` attributes and default parameters makes ordinary class methods pass on the first run without AI.
- **Native VS Code integration**: JSON Schema completion/validation for `workbench.json` / `refs.json`, failure `TestMessage.diff` Peek comparison, native `TestCoverage` line-level green/red coverage, Explorer badges for Flaky / surviving-mutant / drift, `viewsWelcome` empty-state guidance, `walkthroughs` onboarding, and the `blackbox.quickMenu` quick-action hub.
- **Zero-friction onboarding (v0.26.0)**: `blackbox.quickOnboard` scans public Python functions without an AI key, generates sample inputs, verifies replay, and writes the manifest to `.reelcase/workbench.json` so the project root stays clean; auto-discovery also accepts an existing hidden manifest.
- **Native Webview dashboard (v0.26.0)**: `blackbox.openDashboard` shows 5 health KPIs, an inline SVG replay trend, Git Diff coverage gaps with one-click case generation, and recent redacted audit events — zero npm dependencies.
- **Business framework presets (v0.26.0)**: stdlib-only semantic stubs and input coercion for FastAPI `Request`/`Depends`, Pydantic `BaseModel`/`dataclass`, SQLAlchemy/Django chainable queries, and Redis, lifting first-run green rate for complex services.
- **Offline licensing & Open-Core tiers (v0.28.0)**: stdlib-only HMAC-SHA256 `REELCASE1.*` tokens, `python -m reelcase.licensing issue / verify`, `REELCASE_LICENSE_KEY` / `~/.reelcase/license.json`, `blackbox.licenseStatus` / `blackbox.activateLicense`, and a live Dashboard tier badge. **v0.28.0 is fully open: no password, no signing key, and no license activation is required — all features work in the Community tier.** License state is display-only; `check_entitlement()` never blocks a feature.
- **Per-action audit log (v0.24.4)**: every command writes a structured JSON line to `<workspace>/.reelcase/audit.jsonl` (ISO timestamp, op, redacted parameter summary, duration, result) and mirrors it to the `Blackbox Workbench` output channel. Use it to reconstruct "clicked but nothing happened" reports from real timelines, with no manual instrumentation.


Reelcase brings two things into VS Code:

1. **Agentic unit test generation loop** — right-click a `.py` file and Reelcase runs a full closed loop: AST static analysis → AI planning → test generation → static validation → **real pytest execution on your machine** → failure triage → self-healing retry. The generated tests are written next to your source and opened for review. It never weakens assertions to go green; suspected source bugs are reported as such.

2. **Generic black-box replay workbench** — describe test scenarios as JSON entries in a `workbench.json` manifest, then validate, replay them one-by-one or all at once, register SHA-256 fingerprints for out-of-framework source files, and read offline HTML reports. A testing tree is registered with the VS Code Testing API so results appear next to your normal tests.

Both features speak to any **OpenAI-compatible endpoint you configure** — a cloud provider (DeepSeek, Qwen, Kimi, OpenAI…), a local gateway, or a fully local engine such as Ollama or a local inference server. Your code and API keys never leave the endpoint you chose.

## Why not just use a hosted AI test generator?

Reelcase started as a clean-room reimplementation of the workflow popularized by KeelTest, with the cloud dependency removed:

| | Hosted original | Reelcase |
|---|---|---|
| AI backend | Hard-coded vendor endpoint, account + credits required | **Any OpenAI-compatible endpoint, your keys** |
| Source | Compiled JS, closed | Fully readable: JS extension + Python core |
| Dependencies | Network + account + credits | **Zero npm dependencies**, Python core is stdlib-only |
| Source code privacy | Full source POSTed to vendor cloud | You choose the endpoint (local model / intranet gateway / public cloud) |

## Install

Download `reelcase-<version>.vsix` for your release from [GitHub Releases](https://github.com/176516424/Reelcase/releases) (latest maintenance release: v0.24.4 — see [CHANGELOG.md](CHANGELOG.md)), then:

```bash
code --install-extension reelcase-<version>.vsix
```

Requirements: VS Code ≥ 1.85, Python 3.8+ on PATH (or configured via `reelcase.pythonPath`), `pytest` installed in that interpreter.

## Usage

**1. Configure AI** — Command Palette → `Reelcase: Configure AI Backend`
- Pick a preset (DeepSeek / Qwen / Kimi / OpenAI / Ollama / custom), fill Base URL, API key and model. Planner / generator / triage models can be set separately.
- "Test connection" verifies the endpoint.
- Keys are stored locally in `~/.reelcase/config.json` with `0600` permissions and masked in the UI.
- Thinking-mode models: the built-in **Strata local-engine preset** sends `chat_template_kwargs.enable_thinking=false` so reasoning tokens don't swallow the response body.

**2. Generate unit tests** — right-click a `.py` file → `Reelcase: Generate Unit Tests`. Full logs in the `Reelcase` output channel.

**3. Generate a black-box Case for the selected method** — put the cursor on a Python method definition and Reelcase offers to append an `ast_function` entry to `workbench.json`, registering out-of-framework sources by SHA-256. Available as a prompt on selection and via right-click. Cases generated this way are drafts: methods with `self`/`cls` may need `deps` or an `import_call` entry, and realistic inputs, before they replay clean.

**4. Let AI generate Cases for a whole project** — Command Palette → `Blackbox: Generate Workbench with AI (current project)`. Reelcase scans the first workspace folder, statically filters out unsuitable candidates (nested functions, complex annotations, functions relying on non-literal module globals), then asks your configured AI to pick functions that replay safely and writes a project-local `workbench.json`. The active root switches to the project immediately and the Testing tree refreshes. The previous manifest is backed up automatically; a missing `framework_config.json` is restored from the bundled copy. Add `"preview": true` to the bridge command to list candidates without calling the AI.

**5. Record real calls instead of guessing inputs** — capture a live function invocation and turn it into a verified case:

```python
from reelcase.blackbox.recorder import record_once
record_once("src/main.py", "_env_int", args=("TEST_PORT",), kwargs={"default": 8443})
```

or decorate the function (`@record()`) while you run a real flow. Then Command Palette → `Blackbox: Convert Recordings to Cases (current project)`: entries get SHA-256 ref registration, static `include_refs` detection, and replay verification before anything is written — recorded inputs are real data, so no AI repair happens. Expectations follow the recording: exception → `raises`, scalar → `return.equals`, complex object → `snapshot` (golden master).

**6. Golden master snapshots & noise masking** — `expect.snapshot: true` stores a baseline under `snapshots/<case>.snapshot.json` on first run and diffs later runs (unified diff on mismatch; `{"refresh": true}` rebuilds). Scrubbers replace volatile values before comparing: manifest/entry level `"scrubbers": ["timestamps", "uuids"]` presets or custom `{"pattern": "...", "replacement": "[X]"}` regexes.

**7. Old-vs-new diff replay** — run the same manifest against two code versions and report behavior changes (playback-style characterization): CLI `python -m reelcase.blackbox.workbench diff <manifest> <old_root> <new_root>`, or bridge command `blackbox_replay_diff`. Each case is classified CHANGED (scrubbed return value or exception type differs, with unified diff), UNCHANGED, or FAILED; nonzero exit when anything changed. SHA-256 drift is explicitly tolerated — this is how you protect a refactor.

**8. pytest integration** — expose manifest cases as pytest items. In the project's `conftest.py`: `pytest_plugins = ["reelcase.pytest_plugin"]`, then `pytest --reelcase-manifest=workbench.json`. Each case becomes `reelcase::<name>`; failures report per-check details. Entry expectations decide pass/fail (no expectations = replay-only smoke).

**9. Smarter selection hints** — selecting a method only prompts for generation in real source files: test files (`test_*.py`, `*_test.py`, `conftest.py`, `tests/` directories) and `_*` helper functions never trigger the hint, and the prompt previews the proposed inputs from the signature.

**10. One-click generate CodeLens** — public functions not yet covered by the manifest show a persistent `$(add) Reelcase: 生成 Case <name>` CodeLens above the `def` (replay lenses cover the already-registered ones). One click runs the full closed loop: AI draft → static `include_refs` → self-healing replay verification → manifest update. Test files are excluded.

**11. Replay coverage closed loop (v0.7.0)** — `Blackbox: Run Replay Coverage` runs the manifest under stdlib `sys.settrace` (zero third-party deps) and reports per-case line coverage of the target function; the replay CodeLens shows `· N%` with covered/total in the tooltip. `scenario`/`subprocess` backends are honestly skipped (they run outside the in-process tracer).

**12. Case diffing (v0.7.0)** — every case registers the target's `source_sha256` at creation. Drift is classified per entry (ok / drifted / no-baseline / missing), the Testing tree annotates drifted cases with `⚠ source changed`, and `Blackbox: Resync Drifted Cases` re-registers baselines with an automatic manifest backup — the manifest always tells you which cases were created against which source.

**13. Tolerant recording (v0.7.0)** — when the target module's top-level third-party imports are missing (flask etc.), `record_once(..., tolerant=True)` stubs them with PEP 562 stub modules so the real call is still recorded; the stub list flows into the manifest entry (`stub_imports`) and replay preinstalls the same stubs, so recording and replay behave identically. Stubs are explicit stand-ins, never disguised as real dependencies.

**Generation is self-healing (v0.2.0)** — after the AI drafts cases, Reelcase replays each one in-process; failures are fed back to the AI together with the real error (exception, failed assertions, stderr tail) for up to `healRounds` rounds (default 2, pass `"healRounds": N` in the bridge command; `0` verifies only). `NameError` failures auto-enable `include_refs` without an AI call. Cases still failing after the last round are dropped, so the written manifest only contains replay-verified entries; the bridge response carries a per-case `heal` summary. The single-case draft from `Blackbox: Generate Case for Selected Method` also auto-enables `include_refs` when the function references module-level symbols.

**14. Black-box workbench commands**

| Command | Behavior |
|---|---|
| `Blackbox: Generate Workbench with AI` | AI-scans project source and generates a project-local `workbench.json` (v0.10.0 AI settings can serve as fallback) |
| `Blackbox: Validate Manifest` | Validate the manifest only |
| `Blackbox: Run All` / `Run This Entry` | Replay entries; output goes to the `Blackbox Workbench` channel |
| `Blackbox: Generate Case for Symbol` | One-click CodeLens handler: draft → `include_refs` → self-healing replay → manifest write |
| `Blackbox: Convert Recordings to Cases (current project)` | Turn recorded real calls into replay-verified cases |
| `Blackbox: Run Replay Coverage` | Per-case line coverage of the target function (`sys.settrace`, v0.7.0) |
| `Blackbox: Resync Drifted Cases` | Re-register drifted `source_sha256` baselines (auto backup, v0.7.0) |
| `Blackbox: AI Heal Case Stub (Mock 自愈)` | Feed real failure + source + current stub back to AI and rewrite `deps.self.factory` (v0.11.0) |
| `Blackbox: AI Analyze Drifted Cases (漂移智能分析)` | AI verdict behavior-changed / same / uncertain plus a suggested action (v0.11.0) |
| `Blackbox: AI Triage Failed Cases (失败一键分诊)` | AI root-cause category (env/input/stub/assertion/code-bug/timeout/other) + actionable advice (v0.11.0) |
| `Blackbox: Re-bless Current Output (采纳实际输出)` | Adopt actual replay output as the new expectation; refuses exception / timeout / logs-only failures (v0.12.0) |
| `Blackbox: AI Edit Case in Natural Language (自然语言改 Case)` | Plain-language edit or `extends` variant, replay-verified before write (v0.12.0) |
| `Blackbox: Show Snapshot Diff (快照基线对比)` | Read-only replay, then baseline vs scrubbed actual in a native `vscode.diff` (v0.13.0) |
| `Blackbox: Register Reference` | Register an out-of-framework source file by SHA-256 (no copy, no modification) |
| `Blackbox: Open Report` | Render `runs/<dir>/report.html` read-only in a Webview |
| `Blackbox: Open Source at Line` | Reveal and select the case's `def` line (internal command) |
| `Blackbox: Refresh` | Reload manifest and reference fingerprints |

Alongside the palette commands, v0.13.0 registers Problems-panel diagnostics (failed assertions as red squiggles with F8 navigation) and lightbulb Quick Fixes on a failure line: Re-bless / AI heal stub / AI edit case / AI triage all. These are editor affordances rather than palette commands.

For a real external project, start from `workbench.glb-project.template.json` (the GLB-project example template). Replace every placeholder path with a path that exists in your project, then re-register the selected external source files so the project's `refs.json` contains their current SHA-256 fingerprints. Cases using `examples/upgrader_exec_fakes.py` also require `REELCASE_UPGRADER_PATH` to point to that same `upgrader.py` before VS Code is started. A copied template is only a starting point: stale or placeholder references will correctly fail validation/replay.

CLI equivalents (run from the extension root):

```bash
python -m reelcase.blackbox.cli --list
python -m reelcase.blackbox.cli --scenario ex_ast_function
python -m reelcase.blackbox.workbench validate
python -m reelcase.blackbox.workbench run
python -m reelcase.blackbox.verify_compat        # migration self-check
```

## CI-ready replay (v0.18.0)

For a consumer project, pass `--root` so the manifest, `refs.json`, source files, config and relative report paths resolve against that project rather than the Reelcase checkout. `run` keeps human-readable text as its default; `--format json` emits the stable `workbench-run-v1` contract, and `--format junit` emits a JUnit XML `<testsuite>` with one `<testcase>` per entry. `--output` atomically writes either structured format. Exit status is `0` only when every entry passes; failed checks and per-entry execution errors return `1`.

Use `--no-snapshot-write` in CI: missing snapshot baselines and explicit `refresh` entries fail without creating or replacing baselines. The run does not require an AI key; install your own project dependencies before replay if its target code needs them. A copyable workflow is in [`examples/ci/reelcase-replay.yml`](examples/ci/reelcase-replay.yml); pin the Reelcase checkout to a release tag when one is available.

```bash
PYTHONPATH=/path/to/Reelcase python -m reelcase.blackbox.workbench validate workbench.json --root "$GITHUB_WORKSPACE"
PYTHONPATH=/path/to/Reelcase python -m reelcase.blackbox.workbench run workbench.json \
  --root "$GITHUB_WORKSPACE" --format junit --output test-results/reelcase.xml \
  --no-snapshot-write
```

JSON top-level fields are `schema_version`, `manifest`, `snapshot_writes_enabled`, `summary` (`total`, `passed`, `failed`), `duration_seconds` and `results`. Each result includes `name`, `status`, `passed`, `duration_seconds`, `run_dir`, `checks`, `ref_check`, `exception` and `error`.

**Stability note (v0.14.0):** read-only replays (including snapshot preview/diff) never modify the golden-master baseline — only an explicit refresh does; on timeout the isolated context is torn down before results are emitted, and cancelling a Testing run marks the items errored, suppresses late results and resets `blackbox.running` (the bridge subprocess kill is coordinated on the bridge side).
## Replay executor semantics (important)

- `ast_function` — reads a single source file only; safe for pure functions.
- `import_call` — executes module top-level code; can have side effects.
- `subprocess` — not constrained by the parent network guard; if network is explicitly forbidden it defaults to FAIL.
- The `http` field replays recorded VCR cassettes — it never hits real routes.
- Optional pytest/VCR adapter layers require `BLACKBOX_PYDEPS=<dir>`.

## Settings

| Setting | Default | Description |
|---|---|---|
| `reelcase.pythonPath` | *(empty — auto-detect)* | Python interpreter path; empty probes `python` → `py` → `python3` on Windows and `python3` → `python` elsewhere (v0.7.1) |
| `reelcase.rounds` | `3` | Self-healing retry rounds |
| `reelcase.ai.baseUrl` | *(empty)* | OpenAI-compatible Base URL including `/v1` (v0.10.0) |
| `reelcase.ai.model` | *(empty)* | Main model name, e.g. `deepseek-chat` / `qwen-plus` / `gpt-4o-mini` (v0.10.0) |
| `reelcase.ai.plannerModel` | *(empty)* | Planner model for AI workbench generation; falls back to the main model (v0.10.0) |
| `reelcase.ai.apiKey` | *(empty)* | API key sent as Bearer; local endpoints may leave it blank; stored only in local VS Code user settings (v0.10.0) |

Fill in `reelcase.ai.baseUrl` + `reelcase.ai.model` to use AI features straight from the settings page. A config-panel profile always wins; the `reelcase.ai.*` settings are only a fallback when no profile is active.

## Project layout

```
├── package.json          # VS Code extension manifest
├── extension.js          # activation, commands, webview, status bar
├── blackbox-ui.js        # black-box workbench UI (trees, Testing API, reports)
├── bridge.py             # Node ↔ Python JSON protocol bridge
├── reelcase/             # Python core (stdlib only)
│   ├── aiconfig.py       # configurable AI backends
│   ├── analyzer.py       # AST static analysis
│   ├── validator.py      # 5 static validation classes (anti-cheating included)
│   ├── engine.py         # 6-stage loop + triage + self-healing
│   └── blackbox/         # generic black-box replay core
├── framework_config.json / workbench.json / refs.json
├── templates/ examples/ examples_external/ cassettes/ schemas/
├── media/                # webview panel + activity bar icon
├── test/                 # node unit tests, python regression tests, mock AI server
└── build_vsix.py         # zero-dependency VSIX packer
```

## Testing

```bash
bash scripts/test.sh
```

This one-command script runs Python unittest, Node tests, compatibility verification, default and external-template workbench validation, the portable default workbench replay, and a VSIX build. It then runs real VS Code integration against the just-built VSIX (extracted into an isolated extension directory) when a direct VS Code binary and display (`DISPLAY`, `xvfb-run`, or `Xvfb`) are available. Integration uses a disposable workspace, `HOME`, VS Code profile, result directory, and bundled localhost-only mock AI server; it never calls an external AI service or writes configuration to your real home. It launches the direct Electron executable, not the `code` CLI wrapper. Set `VS_CODE_BIN=/path/to/direct/electron-binary` to select/override it. Missing VS Code/display is clearly reported as a skip; set `REQUIRE_VSCODE_INTEGRATION=1` to make that fatal, or `SKIP_VSCODE_INTEGRATION=1` to skip explicitly. The script validates the integration JSON and fails if any check failed, even if the VS Code test host exits successfully. No npm packages are required.

## License

[MIT](LICENSE)

## Benchmarks & Showcase

- **Reproducible Offline Benchmarks**: run `PYTHONPATH=. python3 benchmarks/run_bench.py` — **83.3% zero-AI first-pass rate** across FastAPI/ORM (`100.0%`), CLI parser, and async worker suites; mutation kill rises from 45.6% to 51.0% after boundary variants. Replay latency is machine-dependent; see [`benchmarks/REPORT.md`](benchmarks/REPORT.md) for the committed measurement snapshot.
- **Product Landing Page & Demo Script**: [`docs/index.html`](docs/index.html) (GitHub Pages ready) and [`docs/demo-script.md`](docs/demo-script.md).

## Roadmap

See [ROADMAP.md](ROADMAP.md) for the release plan, [CHANGELOG.md](CHANGELOG.md) for per-version changes, and [CONTRIBUTING.md](CONTRIBUTING.md) before opening a PR.
