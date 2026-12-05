# Changelog

All notable changes to Reelcase are documented in this file.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning follows [SemVer](https://semver.org/).

## [Unreleased]

### Planned
- v0.3.0 remainder: GitHub Actions CI, Marketplace/Open VSX publishing, selection-hint UX.
- v0.4.0: real-call recording (capture a live function invocation into a case), golden master assertions, noise masking (timestamps/UUIDs).
- v0.5.0 (candidate): pytest plugin, PyPI package, old-vs-new diff replay.

## [0.3.0] - 2026-12-05

### Added
- Testing integration: failed cases attach `TestMessage.location` pointing at the case's `def` line; clicking a failed test jumps straight to the source.
- CodeLens over Python functions covered by the manifest: one-click single-case replay plus last result marker (play/check/x).
- Status bar item (`$(beaker) Reelcase runnable/total · last summary`) with markdown tooltip; click runs the whole manifest.
- Report Webview injects a banner: green "N/N passed" or red list of failed entries with `command:blackbox.openSource` links that reveal and select the source line.
- New command `blackbox.openSource`.

### Fixed
- Activation test mock extended for the new VS Code APIs (Range/Location/Selection/MarkdownString/CodeLens registration/status bar).

## [0.2.0] - 2026-12-05

### Added
- Self-healing AI generation closed loop: after drafting cases, each entry is replayed in-process; failures are fed back to the AI with the real error for up to `healRounds` rounds (default 2); unfixable cases are dropped so the written manifest only contains replay-verified entries. Response carries a per-case heal summary.
- `NameError` failures auto-enable `include_refs` without consuming an AI round.
- Single-case draft generation (`blackbox_generate_case`) statically detects module-level symbol references and auto-enables `include_refs`.

### Fixed
- `workbench.ROOT`/`REFS_FILE`/`DEFAULT_MANIFEST` snapshot bindings now rebind to the live paths root per request, avoiding stale paths when the active root changes within one process.

## [0.1.0] - 2026-12-05

### Added
- Black-box replay engine: workbench manifest ("playlist"), SHA-256 registered source refs, isolated subprocess execution, HTML report.
- AI generation: case from a selected method; project-wide workbench generation with AST pre-filter; local/remote LLM presets (offline Strata supported).
- VS Code extension: Testing view, entries/refs trees, Output channel, editor-context menus, selection hint.
- One-command verification script `scripts/test.sh`; GLB project manifest template (`workbench.glb-project.template.json`).
