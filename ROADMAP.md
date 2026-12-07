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

| # | Item / 条目 | Detail / 说明 | Status |
|---|---|---|---|
| 1 | In-editor report / 报告面板 | Open the replay HTML report in a VS Code Webview panel; failed entries link back to source lines (`blackbox.openSource`). / 回放 HTML 报告在 VS Code Webview 内打开，失败条目跳回源码行。 | ✅ Shipped (banner + command links) |
| 2 | CI / 持续集成 | GitHub Actions running Python + Node tests and manifest validation on ubuntu/windows; status badge in README. / GitHub Actions 跑 Python/Node 测试与清单校验（ubuntu/windows），README 加状态徽章。 | ✅ Shipped (in v0.4.0) |
| 3 | Marketplace / 应用市场 | ~~Publish to VS Code Marketplace and Open VSX~~ — won't do: distribution stays manual VSIX + GitHub releases, no store publishing. / 不做线上市场发布：分发方式保持手工 VSIX + GitHub Release，不上架应用商店。 | ❌ Won't do（决策 2026-12-05） |
| 4 | Selection UX / 选中提示优化 | Skip hints for test files and `_*` helpers; show the proposed inputs in the prompt. / 测试文件与 `_*` 辅助函数不再弹提示；提示中直接展示拟生成的输入。 | ✅ Shipped (in v0.5.0) |
| 5 | Editor-wide UX / 编辑器级体验 | Failed-test → source jump via `TestMessage.location`; per-function CodeLens (`▶ 回放` + last result); status bar item with one-click full replay. / 失败 Case 点击跳源码行；函数上方 CodeLens 一键单跑 + 上次结果标记；状态栏一键全量回放。 | ✅ Shipped |

## v0.4.0 — Theme: record-first & golden master / 主题：真实录制与金母版断言

Informed by a comparison with peer projects (VCR.py / pytest-recording, ApprovalTests,
Optibus/playback, Keploy, pytest-replay): Reelcase's differentiator is AI generation +
editor UX, but peers are record-first and offer richer assertions. v0.4.0 closes the two
biggest gaps. 对比同类开源项目（VCR.py/pytest-recording、ApprovalTests、playback、Keploy、
pytest-replay）后的结论：Reelcase 的差异化在 AI 生成与编辑器体验，但竞品普遍
record-first 且断言更丰富。v0.4.0 补齐两个最大差距。

**Status: shipped (real-call recording, golden master snapshots, noise scrubbers, CI).**
**状态：已发布（真实调用录制、金母版快照断言、噪声掩码、CI）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Real-call recording / 真实调用录制 | Capture a real function invocation (arguments, return value, logs) and turn it into a manifest case — lightweight decorator/manual-marker approach first, no eBPF-level machinery. Inputs stop being AI-guesses and become real data. / 捕获一次真实函数调用（参数/返回值/日志）一键转为 Case。先做装饰器/手动标记的轻量方案，不做 eBPF 级重方案；输入从"AI 猜"变成"真实数据"。 |
| 2 | Golden master assertions / 金母版断言 | Snapshot the whole return value (complex objects, long strings) as a baseline file; later runs diff against it. / 返回值整体快照为基线文件，后续运行做差异对比，覆盖复杂对象与长字符串。 |
| 3 | Noise masking / 噪声掩码 | Scrubbers for timestamps/UUIDs/random ids so replay diffs don't fail on irrelevant changes. / 时间戳/UUID/随机 id 的清洗器，回放 diff 不因无关字段漂移而失败。 |

## v0.5.0 — Theme: ecosystem / 主题：生态集成

**Status: shipped (old-vs-new diff replay, pytest plugin; PyPI won't do).**
**状态：已发布（新旧代码对比回放、pytest 插件；PyPI 不做）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | pytest plugin / pytest 插件 ✅ Shipped | Expose manifest cases as pytest items（`pytest_plugins = ["reelcase.pytest_plugin"]` + `--reelcase-manifest`），现有测试套件可混用，每条 Case 是 `reelcase::<name>`。 |
| 2 | ~~PyPI package / PyPI 发布~~ | ~~`pip install reelcase`~~ — won't do: no online package store publishing; CLI usage stays git-clone / VSIX-bundled. / 不做 PyPI 等线上包发布；CLI 用法保持 git clone / 随 VSIX 内置。（决策 2026-12-05） | ❌ Won't do |
| 3 | Old-vs-new diff replay / 新旧代码对比回放 ✅ Shipped | 同一份清单分别跑新旧两版代码，报告行为差异（workbench `diff` 子命令 / `blackbox_replay_diff`；changed/unchanged/failed 汇总，SHA 漂移放行）。 |

## v0.6.0 — Theme: editor closed loop / 主题：编辑器闭环

**Status: shipped (one-click generate CodeLens).**
**状态：已发布（一键生成 CodeLens）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Generate CodeLens / 一键生成透镜 ✅ Shipped | Uncovered public functions show `$(add) 生成 Case` above the def; one click runs draft → include_refs → self-healing replay → manifest write. / 未覆盖公开函数 def 上方常驻一键生成；点击即走草稿→include_refs→自愈回放→写盘闭环。测试文件与 `_*` 函数排除。 |

## v0.7.0 — Theme: Python-only depth / 主题：专做 Python 的纵深

Informed by a benchmark against peer VS Code plugins (Qodo Gen, GitHub Copilot,
TestPilot AI, Diffblue, Meticulous): peers deliver draft tests only; Reelcase's edge
is the verified closed loop. Going Python-only means going deeper, not wider: the
three items below each lean on an ecosystem strength competitors cannot match.
对标同类 VS Code 插件（Qodo Gen、GitHub Copilot、TestPilot AI、Diffblue、Meticulous）
的结论：竞品只交付"草稿测试"，Reelcase 的优势在闭环验证。专做 Python 意味着不做
宽度做深度——以下三项都踩在竞品跨 20 种语言够不着的生态纵深处。

**Status: shipped (coverage loop, Case diffing, tolerant recording).**
**状态：已发布（覆盖率闭环、Case diffing、容错录制）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Coverage closed loop / 覆盖率闭环 ✅ Shipped | Replay runs under stdlib `sys.settrace` (zero third-party deps); per-case line coverage of the target function, shown on the replay CodeLens (`· N%`). scenario/subprocess backends honestly skipped. / 回放在标准库 `sys.settrace` 下执行（零第三方依赖），逐 Case 统计目标函数行覆盖并显示在回放透镜上；场景/子进程后端诚实跳过。 |
| 2 | Case diffing / 源码变更联动 ✅ Shipped | Every new case registers `source_sha256`; `blackbox_case_drift` classifies ok/drifted/no-baseline/missing, the UI marks drifted cases (`⚠ source changed`), and `Resync Drifted Cases` re-registers baselines with a manifest backup. / 新建 Case 一律登记 `source_sha256`；漂移检测分类 ok/drifted/no-baseline/missing，Testing 树与透镜标注漂移，`Resync Drifted Cases` 一键重登记（自动备份清单）。 |
| 3 | Tolerant recording / 录制去侵入 ✅ Shipped | Missing top-level third-party imports (flask etc.) are stubbed with PEP 562 stub modules so a real call can still be recorded; the stub list flows into the manifest (`stub_imports`) and replay preinstalls the same stubs. / 顶层第三方 import 缺失时用 PEP 562 桩模块顶住完成录制；桩名单随录制进入清单（`stub_imports`），回放侧预装同一批桩，录制与回放行为一致。 |

### Fixed
- `blackbox_record_case` bridge command was never registered in `HANDLERS` (v0.4.0);
  the "Convert Recordings to Cases" editor command failed with "unknown command".
  / 修复 v0.4.0 起bridge 未注册 `blackbox_record_case` 导致「Convert Recordings to Cases」
  报未知命令的问题。

## v0.8.0 — Theme: class-method support / 主题：类方法支持

**Status: shipped.**
**状态：已发布。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Class-body extraction / 类体方法抽取 ✅ | `ast_function` falls back to `ClassDef` bodies; receiver (`self`/`cls`) auto-bound from deps substitutes. / `ast_function` 支持从类体抽取方法；接收者按首参名从 deps 替身自动绑定。 |
| 2 | Self stub auto-generation / self 替身自动生成 ✅ | Instance-method drafts get a factory stub skeleton in `blackbox_stubs/` (allow-listed by convention) declaring `deps.self`; Happy-Path replays green out of the box. / 实例方法草稿自动生成 factory 替身骨架并声明 `deps.self`，Happy-Path 开箱回放即绿。 |
| 3 | Auto stub_imports / 缺失 import 自动登记 ✅ | Unresolvable top-level imports (flask, sibling modules) detected statically and registered on drafts; replay preinstalls PEP 562 stubs. / 目标模块缺失的顶层 import 静态检出并登记到草稿，回放预装桩模块。 |
| 4 | Dynamic assignment injection / 动态赋值注入 ✅ | `_inject_top_level` executes simple module-level assignments (`app = Flask(__name__)`) after imports with per-statement warnings. / `_inject_top_level` 支持简单模块级动态赋值（imports 之后按序执行，逐条告警）。 |

Validated on the real GLB project: 12/14 cases green including five class methods;
remaining two require real time-arithmetic semantics in the stub (by design).
真实 GLB 项目验证：12/14 通过（含五个类方法）；其余两条需在替身中补真实时间
算术语义（设计如此）。

## v0.9.0 — Theme: data-driven mocking / 主题：数据驱动替身

**Status: shipped (upsert policy, declarative self stubs, `extends` variants).**
**状态：已发布（生成 upsert、声明式 self 替身、extends 变体）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Generate upsert / 生成 upsert（去重策略）✅ | Generating for an already-covered `(path, symbol)` no longer appends `_2/_3/...`; the editor asks overwrite / variant / cancel (default `error`). / 目标已有 Case 时不再静默追加 `_2/_3/...`，改为询问覆盖 / 变体 / 取消（默认 `error`）。 |
| 2 | Declarative self stubs / 声明式 self 替身 ✅ | `deps.self.args` as pure JSON: `attrs` (dotted paths → literals, `threading.Lock/RLock` special values), `returns` (method → JSON value), `raise` (method → builtin exception); undeclared access falls back to the nested happy-path stub. / 用纯 JSON 声明替身属性 / 返回值 / 异常，未声明的访问回退到嵌套 happy-path 替身。 |
| 3 | Entry inheritance / 条目继承 ✅ | `extends` variants declare only differences; dict fields deep-merge (variant wins), other fields inherited, `name` never inherited; chained variants supported, missing base/cycles fail validation; resolved entries are consumed by run / pytest / diff. / 变体只写差异字段，字典深合并、其余继承、name 不继承；支持链式，缺基类 / 环校验报错。 |

## v0.10.0 — Shipped ✅ (2026-12-05)

AI quick-start settings in the plugin configuration page: `reelcase.ai.baseUrl/model/apiKey/plannerModel` as an out-of-the-box channel; config-panel profiles still win, settings only as fallback (bridge `_require_ai_profile`).

插件设置页 AI 快速通道：`reelcase.ai.*` 四项填好即用；配置面板配置档优先，设置仅兜底。

## v0.11.0 — Shipped ✅ (2026-12-05)

**Status: shipped (mock-layer self-healing, AI drift analysis, AI failure triage).**
**状态：已发布（桩自愈、漂移智能分析、失败一键分诊）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Stub healing / 桩自愈 ✅ | On stub-semantics failures the real error + target source + current stub are fed back to the AI to rewrite `deps.self.factory` stub file (backup + replay each round). Three-layer self-healing complete: case / assertion / mock. / 回放报桩语义错误时把真实报错+目标源码+当前桩回喂 AI 重写替身文件（备份+逐轮重放）；三层自愈闭环（Case/断言/Mock）补齐。 |
| 2 | AI drift analysis / 漂移智能分析 ✅ | For drifted cases the AI verdicts behavior-changed/same/uncertain with a suggested action (regenerate/resync/re-record/review). / 对 drifted Case，AI 判定行为是否真变更并给建议动作。 |
| 3 | AI failure triage / 失败一键分诊 ✅ | Failed replay results are categorized (env/input/stub/assertion/code-bug/timeout/other) with actionable suggestions. / 回放失败项 AI 归类根因并给可执行建议；Run All 结束通知一键触发。 |

## v0.12.0 — Shipped ✅ (2026-12-05)

**Status: shipped (Re-bless, natural-language case editing).**
**状态：已发布（Re-bless 采纳实际输出、自然语言改 Case）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Re-bless / 采纳实际输出 ✅ | `blackbox_bless_case` adopts the current replay output as the new expectation (return equals rewritten to the actual value; snapshot baselines rebuilt via temporary refresh). Refuses on exception/timeout/logs-only failures; backup + verification replay before write. / 一键把实际输出写为新期望（return equals / 快照基线）；异常/超时/仅 logs 失败时拒绝；写盘前备份并复跑验证。 |
| 2 | NL case editing / 自然语言改 Case ✅ | `blackbox_edit_case`: plain-language instruction → AI returns an edited entry (restricted key merge) or an `extends` variant; candidate manifest is validated and replayed **before** being written, so a broken AI edit never touches the disk; failed-round error text is fed back for up to 3 rounds. / 中文指令 → AI 原地修改（限 inputs/expect/deps 等键）或生成 extends 变体；回放通过才落盘，失败自动回喂重试。 |

Together with v0.11.0 triage the maintenance path is now closed: failure → AI triage (why) → fix code (self-heal) or bless (stale assertion) or NL-edit (adjust inputs / add variants).

## v0.13.0 — Shipped ✅ (2026-12-05)

**Status: shipped (Problems diagnostics, lightbulb quick fixes, native snapshot diff).**
**状态：已发布（Problems 诊断、灯泡 Quick Fix、原生快照 diff）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Problems diagnostics / 诊断面板 ✅ | Failed assertions registered as standard error diagnostics on the source line (red squiggle + Problems list + F8); reset from the latest replay each run. / 失败断言注册为标准诊断（红波浪线 + Problems 汇总 + F8 跳转），每次回放后重设。 |
| 2 | Lightbulb quick fixes / 灯泡 Quick Fix ✅ | CodeActionProvider offers Re-bless / AI heal stub / AI edit / AI triage directly on a failure line, carrying the entry name. / 诊断行灯泡一键触发 v0.11/v0.12 的修复命令，直接携带 Case 名。 |
| 3 | Native snapshot diff / 原生快照对比 ✅ | `blackbox_snapshot_preview` returns baseline & scrubbed actual text read-only; UI opens a native `vscode.diff` via virtual documents. / 只读回放提取基线与实际文本，原生左右分栏 diff 打开。 |

## v0.14.0 — Shipped ✅ (2026-12-05)

**Status: shipped (stability wave W2 — runtime isolation, atomic writes, AI timeouts, UI async/state).**
**状态：已发布（稳定性专项 W2 —— 运行时隔离、原子写盘、AI 超时、前端异步与状态）。**

| # | Item / 条目 | Detail / 说明 |
|---|---|---|
| 1 | Runtime hardening / 运行时加固 ✅ | Replay timeouts no longer pollute bridge stdout or outlive their isolation context; target `SystemExit`/`KeyboardInterrupt` and Windows grandchild pipe handles are contained; factory/top-level exec are time-bounded. / 回放超时不再污染 JSON 协议或穿透隔离上下文；捕获 SystemExit/KeyboardInterrupt；Windows 孙进程句柄不再拖死超时；factory 与顶层执行纳入超时。 |
| 2 | Atomic data writes / 数据原子写盘 ✅ | Preview replays never create baselines; `config.json` writes atomically with verifiable load; manifests/refs/snapshots/cassettes use tmp+fsync+replace with locking; recordings and bless commits are crash-consistent. / 预览不建基线；配置原子写盘；清单/引用/快照/cassette 原子替换+锁；录制与 bless 提交崩溃一致。 |
| 3 | AI deadline & key safety / AI 超时与密钥安全 ✅ | `chat()` has an overall deadline + cancel channel; generated sources are verified before write; Windows config ACL protects keys. / chat 全局超时与取消；生成源码验证后落盘；Windows 显式 ACL 保护密钥。 |
| 4 | VS Code UI async/state / 前端异步与状态 ✅ | Cancellation resets `running` and suppresses late results; watcher refreshes during replay are queued and results use a local entry snapshot; write commands guarded; stable name-based state keys; stale state cleared on broken manifest; CodeLens single-pass, report panel reuse, focused coverage. / 取消复位并丢弃迟到结果；回放期间 watcher 入队+局部快照；写命令守卫；稳定 name 状态键；坏清单清旧状态；CodeLens 单次扫描、报告面板复用、单点覆盖率不清全量。 |
| 5 | Stability test infra / 稳定性测试基建 ✅ | Watcher mock fires during an in-flight replay; cancellation case asserts no late writes; independent TestItem children; noisy `callBridge` stdout parsing. / watcher 在回放 await 期间触发；取消用例断言无迟到写入；独立 children；噪音 stdout 解析。 |

## v0.15.0 – v0.21.1 — Shipped ✅ (2026-12-05 ~ 2026-12-06)

- **v0.15.0**: Clear All Cases with modal confirmation, atomic backup & `_FileGuard` conflict protection.
- **v0.16.0**: Custom-type `make_*` stub factory auto-matching (`$dep`), exception location frame table, on-demand AI report triage.
- **v0.17.0 – v0.17.7**: One-click regenerate Case from real traceback, Testing view context menu actions, vacuous `null` expect rejection, overwrite backup + replay validation, full UI state reset on clear.
- **v0.18.0**: Field-level return comparison (`ignore_fields`, `unordered`, `semantic_json`) + CI-ready replay (`workbench-run-v1` JSON / JUnit XML / `--root` / `--no-snapshot-write`).
- **v0.19.0**: Structured CI failure attribution (`environment` / `tool` / `case_diff`) with semantic exit codes.
- **v0.20.0**: Cross-profile AI fallback (`fallback_profiles`) and per-run / per-session token budget gates (`BudgetExceededError`).
- **v0.21.0 – v0.21.1**: Structured NDJSON progress stream (`emit_progress`) and full four-way review P0/P1 hardening.

## v0.22.0 — Shipped ✅ (2026-12-06)

**Theme: Architecture Consolidation & Replay Observability / 架构收敛与回放可观测性**

| # | Item / 条目 | Detail / 说明 | Status |
|---|---|---|---|
| 1 | Modularization / 模块化重构 | Split monolithic `bridge.py` into `reelcase/bridge/` subpackage and `blackbox-ui.js` into `ui/` modules with 100% backward-compatible facades and VSIX packaging. | ✅ Shipped |
| 2 | Replay history & flaky detection / 回放历史与 Flaky 检测 | Zero-dep stdlib `sqlite3` history (`reelcase/blackbox/history.py`), `workbench run --repeat N / --no-history`, `workbench history / flaky`, and `blackbox_history / blackbox_flaky` bridge commands. | ✅ Shipped |
| 3 | Core CI attribution / CI 归因核心沉淀 | Promoted `reelcase/blackbox/classify.py` into the core package and added `workbench run --classify` with semantic exit codes (`0/2/3/4`). | ✅ Shipped |
| 4 | Frontend progress & usage / 前端进度与用量闭环 | Enabled `REELCASE_STRUCTURED_PROGRESS=1` by default in `extension.js` and added `ui/progress.js` for incremental progress reporting and AI usage/fallback formatting. | ✅ Shipped |
| 5 | Single-case debugging / 单点调试 | `workbench debug --case <name>` (zero-write, no-timeout, loopback-safe) + VS Code `TestRunProfileKind.Debug`, `blackbox.debugEntry` & `$(debug-alt)` CodeLens via `ms-python.debugpy`. | ✅ Shipped |

## v0.23.0 — Shipped ✅ (2026-12-06)

**Theme: Assertion Quality & Diff-Driven Loop / 断言判别力与增量闭环**

| # | Item / 条目 | Detail / 说明 | Status |
|---|---|---|---|
| 1 | In-memory AST mutation check / 内存 AST 变异自检 | Zero-dep stdlib AST mutator (`reelcase/blackbox/mutate.py`) + `workbench mutate` + `blackbox_mutate` to verify assertions kill real bugs without touching disk. | ✅ Shipped |
| 2 | Git diff target discovery / Git Diff 增量定位 | `reelcase/blackbox/diff_targets.py` + `workbench diff-targets` + `blackbox_diff_targets` mapping PR/git diff lines to uncovered Python functions & class methods. | ✅ Shipped |
| 3 | Async function support / 异步函数完整支持 | Full `async def` & awaitable support in `executors.py` (including class methods & debug mode) and `recorder.py` (`capture_call` & `@record`). | ✅ Shipped |
| 4 | AST boundary variant generator / 边界输入变体生成 | Offline deterministic boundary `extends` variants (`reelcase/blackbox/boundary.py`) + `workbench boundary [--apply]` + `blackbox_boundary_variants`. | ✅ Shipped |

## v0.24.0 — Shipped ✅ (2026-12-07)

**Theme: Native VS Code UX / 原生编辑器体验深度融合**

| # | Item / 条目 | Detail / 说明 | Status |
|---|---|---|---|
| 1 | JSON Schema IntelliSense / 清单智能补全 | `contributes.jsonValidation` wired to `schemas/workbench.schema.json` & `refs.schema.json`. | ✅ Shipped |
| 2 | Empty-state welcome / 侧边栏空状态引导 | `contributes.viewsWelcome` native action buttons when `!blackbox.hasManifest`. | ✅ Shipped |
| 3 | Native Peek Diff / 失败期望对比浮窗 | `vscode.TestMessage.diff` for expected vs. actual assertion failures. | ✅ Shipped |
| 4 | Inline mutant overlay / 存活变异体行内提示 | `TextEditorDecorationType` ghost text + trusted Hover card with one-click AI Refine / Boundary links. | ✅ Shipped |
| 5 | Native line coverage / 原生行级覆盖率 | `TestRunProfileKind.Coverage` + `FileCoverage` / `StatementCoverage` gutter highlighting. | ✅ Shipped |
| 6 | Quick Actions Hub / 快捷动作中枢 | `blackbox.quickMenu` QuickPick aggregating replay, debug, diff-targets, mutate, flaky, and AI commands. | ✅ Shipped |

## v0.24.1 – v0.24.5 — Shipped ✅ (2026-12-07)

**Theme: Schema Parity, Debug Reliability, Full-Command Audit & Packaging Hardening / Schema 对齐、调试加固、全量审计与打包完善**

| # | Item / 条目 | Detail / 说明 | Status |
|---|---|---|---|
| 1 | JSON Schema parity & badge lifecycle (v0.24.1) | Synced `schemas/workbench.schema.json` (`scrubbers`, structured `expect.return`, `expect.raises`) with `WorkbenchSchemaParityTest`; wired `fileBadges.setDrifted()` & session reset cleanup. | ✅ Shipped |
| 2 | Debugpy reliability (v0.24.2 – v0.24.3) | Normalized workspace folder matching across Windows drive case, surfaced `startDebugging` failures, and defaulted `debug` to `--stop-on-call`. | ✅ Shipped |
| 3 | Per-action audit log (v0.24.4 – v0.24.5) | Structured redacted `.reelcase/audit.jsonl` across all 31 `blackbox.*` commands (including `v023-commands` & `quickMenu`) with prototype-getter `Uri.fsPath` support. | ✅ Shipped |
| 4 | CI, VSIX & docs sync (v0.24.5) | Wired `test/audit.test.js` & `test/contracts.test.js` into CI/`scripts/test.sh`, bundled `README.zh-CN.md` in VSIX, and synced `CONTRIBUTING.md`/`ROADMAP.md`. | ✅ Shipped |

## v0.25.0 — Shipped ✅ (2026-12-07)

**Theme: Incremental Diff Replay, Parameterized Manifests & IDE Observability / 增量回放、参数化清单与可观测性产品化**

| # | Item / 条目 | Detail / 说明 | Status |
|---|---|---|---|
| 1 | Incremental diff replay & PR summary / 增量回放与 PR 摘要 | `workbench run --changed-since <ref> --pr-summary <md>`, `blackbox_affected_entries`, and `blackbox.runChanged`. | ✅ Shipped |
| 2 | Shared `presets` & `matrix` / 共享预设与参数化矩阵 | Top-level `presets` + entry `preset`/`matrix` expanding into `<name>[<id|index>]` with full JSON Schema parity. | ✅ Shipped |
| 3 | Audit rotation & IDE observability / 审计轮转与可观测命令 | 2 MB × 3 rotation in `ui/audit.js`, full `reelcase.*` audit coverage, `blackbox.viewAuditLog`, `blackbox.showHistory`, and `blackbox.exportDiagnostics`. | ✅ Shipped |
| 4 | Debug Quick Fix / 失败行一键进调试 | Added `blackbox.debugEntry` Quick Fix directly on Reelcase failure diagnostics. | ✅ Shipped |

## v0.26.0 — Shipped ✅ (2026-12-07)

**Theme: Zero-Friction Onboarding, Webview Dashboard & Business Framework Presets / 零门槛体检、可视化总览与主流业务框架支持**

| # | Item / 条目 | Detail / 说明 | Status |
|---|---|---|---|
| 1 | 30s Quick Onboard & `.reelcase/` discovery | Zero-AI `blackbox.quickOnboard` + `.reelcase/workbench.json` auto-discovery keeping project roots clean. | ✅ Shipped |
| 2 | Zero-dep Webview Dashboard | `ui/dashboard.js` + `media/dashboard.html` (`blackbox.openDashboard`) showing KPIs, SVG replay trend, Git Diff gaps, and audit events. | ✅ Shipped |
| 3 | Framework semantic presets | `reelcase/blackbox/framework_presets.py` for Pydantic `BaseModel`, SQLAlchemy `ChainableQueryStub`, FastAPI `Request`/`Depends`, and `RedisStub`. | ✅ Shipped |

## v0.27.0 — Shipped ✅ (2026-12-07)

**Theme: Reproducible Benchmarks & Buyer-Ready Showcase / 可复现基准实测与商业展示基建**

| # | Item / 条目 | Detail / 说明 | Status |
|---|---|---|---|
| 1 | Reproducible benchmark suite / 可复现基准 | `benchmarks/run_bench.py` + 3 representative suites (`benchmarks/REPORT.md`, `83.3%` zero-AI first-pass rate, 45.6% → 51.0% mutation kill). | ✅ Shipped |
| 2 | Landing page & demo script / 落地页与演示脚本 | Static GitHub Pages `docs/index.html` + 60s recording storyboard `docs/demo-script.md`. | ✅ Shipped |
| 3 | Local model field extraction fix | Fixed `case_gen.py` local `BaseModel`/`dataclass` field extraction (`src` variable). | ✅ Shipped |

## v0.28.0 — Shipped ✅ (2026-12-07)

**Theme: Offline Licensing & Commercial Readiness / 离线授权基建与商业化闭环**

| # | Item / 条目 | Detail / 说明 | Status |
|---|---|---|---|
| 1 | Offline license engine / 离线授权引擎 | Zero-dep `reelcase/licensing.py` (`REELCASE1.*` HMAC-SHA256 `issue`/`verify`, `~/.reelcase/license.json`, `REELCASE_LICENSE_KEY`). **Fully open in v0.28.0: display-only, no password/key/activation required, `check_entitlement()` never blocks.** | ✅ Shipped |
| 2 | IDE license UX / 编辑器内激活与徽章 | `ui/license.js`, `blackbox.licenseStatus` / `blackbox.activateLicense`, Dashboard tier badge and QuickHub entry. | ✅ Shipped |
| 3 | Malformed key hardening / 畸形授权码加固 | Non-ASCII tokens and corrupted `seats` fields no longer raise; regression tests added. | ✅ Shipped |

## Backlog (unscheduled) / 远期待定

- Non-Python targets: JS/TS equivalent of `ast_function` entries. / 非 Python 目标语言的 `ast_function` 等价物。
- Configurable isolation backends beyond subprocess/net-guard. / 除子进程与 net_guard 外的更多隔离后端。
- Property-based boundary input generation (hypothesis-style) on top of AST boundary variants & AI inference. / 在 AST 边界变体与 AI 推断之上叠加 hypothesis 式属性化输入生成。
- ~~Assertion discriminative-power check (`mutmut`)~~ — superseded & shipped in v0.23.0 via zero-dep in-memory AST mutation (`reelcase/blackbox/mutate.py` + `blackbox.refineCase`). / 断言判别力自检已于 v0.23.0 通过零依赖内存 AST 变异实现。

## Known limitations / 已知限制

- Windows GUI verification of VSIX installation is manual; `scripts/test.sh` VS Code
  integration requires a direct Electron binary and a display (auto-skipped otherwise,
  `REQUIRE_VSCODE_INTEGRATION=1` makes it fatal). / VSIX 安装的 Windows GUI 验证仍是手工；
  test.sh 的 VS Code 集成测试需要直接 Electron 程序与显示环境，缺失时自动跳过。
- Local LLM presets (e.g. Strata) depend on the engine's context window; large files are
  pre-filtered by AST before being sent. / 本地 LLM 受上下文窗口限制，大文件先经 AST 预筛。
