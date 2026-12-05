# Reelcase Roadmap / 路线图

Reelcase replays real functions as black-box cases: a manifest (workbench.json) is the
"playlist", each entry records inputs/expectations plus SHA-256 registered source refs,
and the runner executes entries in isolated subprocesses and renders an HTML report.

Reelcase 把真实函数回放为黑盒用例：workbench.json 是"播放列表"，每条记录输入/断言与
SHA-256 登记引用，运行器在隔离子进程中逐条执行并产出 HTML 报告。

## v0.1.0 — Released ✅

- Black-box replay engine (workbench manifest, refs, assertions, HTML report)
- AI generation: case from selected method, project-wide workbench generation
  (AST pre-filter + local/remote LLM presets, e.g. offline Strata)
- VS Code integration: Testing view, Output channel, editor-context menus
- One-command verification: `scripts/test.sh`

## v0.2.0 — Theme: AI generation closed loop / 主题：AI 生成闭环

The v0.1.0 AI generation produces a *draft*: humans must fill `include_refs`,
provide realistic inputs, and re-run until green. v0.2.0 closes that loop so the
draft generation ends with a verified, green manifest.

v0.1.0 的 AI 生成只产出"草稿"：需要人工补 `include_refs`、编造真实输入、反复回
放才能全绿。v0.2.0 把这一圈闭环自动化，生成结束时交付的就是已验证通过的清单。

**Status: implemented (self-healing loop + auto include_refs shipped).**
**状态：已实现（生成自愈 + include_refs 自动补全已发布）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Self-healing generation / 生成自愈 | After generation, auto-replay the draft; failed cases are fed back to the AI with the actual error, asserting type and inputs for N rounds (reuse the CLI `--rounds` mechanism). Target: zero manual fixes on clean functions. / 生成后自动回放草稿，失败 Case 连同真实报错回喂 AI 修复 N 轮（复用 CLI `--rounds`）。目标：干净函数零人工修补。 |
| 2 | Smarter input inference / 输入智能推断 | Current draft inputs are naive (`str` → fixed fixture string). Let the AI read the function body and propose boundary inputs (None/empty/oversized/Unicode), recorded per entry. / 目前草稿输入很粗糙；改为 AI 读函数体给出边界输入并逐条记录。 |
| 3 | Automatic `include_refs` / 引用自动补全 | When a case fails with `NameError` on module-level symbols, auto-detect and set `include_refs: true` instead of requiring a manual edit. / 因模块级符号 `NameError` 失败时自动判定并补 `include_refs: true`。 |
| 4 | Generation report / 生成报告 | One summary line per generated case: source symbol, filter reason if skipped, rounds used, final PASS/FAIL. / 每个生成 Case 一行汇总：来源符号、跳过原因、自愈轮数、最终结果。 |

## v0.3.0 — Theme: experience & ecosystem / 主题：体验与生态

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | In-editor report / 报告面板 | Open the replay HTML report in a VS Code Webview panel instead of an external browser; link failing entries back to source lines. / 回放 HTML 报告在 VS Code Webview 内打开，失败条目可跳回源码行。 |
| 2 | CI / 持续集成 | GitHub Actions running Python + Node tests and manifest validation on ubuntu/windows; status badge in README. / GitHub Actions 跑 Python/Node 测试与清单校验（ubuntu/windows），README 加状态徽章。 |
| 3 | Marketplace / 应用市场 | Publish to VS Code Marketplace and Open VSX (currently manual VSIX). / 发布到 VS Code Marketplace 与 Open VSX（目前手工 VSIX）。 |
| 4 | Selection UX / 选中提示优化 | Skip hints for test files and `_*` helpers; show the proposed inputs in the prompt. / 测试文件与 `_*` 辅助函数不再弹提示；提示中直接展示拟生成的输入。 |

## Backlog (unscheduled) / 远期待定

- Non-Python targets: JS/TS equivalent of `ast_function` entries. / 非 Python 目标语言的 `ast_function` 等价物。
- Case diffing: re-register refs after source edits and highlight which cases break. / 源码变更后重登记引用，并标出受影响的 Case。
- Configurable isolation backends beyond subprocess/net-guard. / 除子进程与 net_guard 外的更多隔离后端。

## Known limitations / 已知限制

- Windows GUI verification of VSIX installation is manual; `scripts/test.sh` VS Code
  integration requires a direct Electron binary and a display (auto-skipped otherwise,
  `REQUIRE_VSCODE_INTEGRATION=1` makes it fatal). / VSIX 安装的 Windows GUI 验证仍是手工；
  test.sh 的 VS Code 集成测试需要直接 Electron 程序与显示环境，缺失时自动跳过。
- Local LLM presets (e.g. Strata) depend on the engine's context window; large files are
  pre-filtered by AST before being sent. / 本地 LLM 受上下文窗口限制，大文件先经 AST 预筛。
