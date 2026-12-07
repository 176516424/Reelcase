# Changelog

All notable changes to Reelcase are documented in this file.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning follows [SemVer](https://semver.org/).

## [0.28.0] - 2026-12-07

### Added
- [零依赖离线授权与 Open-Core 分层] 新增 `reelcase/licensing.py`（纯标准库 HMAC-SHA256 离线签名校验 `REELCASE1.*`，支持 `python -m reelcase.licensing issue / verify`、`REELCASE_LICENSE_KEY` 环境变量与 `~/.reelcase/license.json` 原子持久化）。
- [IDE 授权状态与激活闭环] 新增 `ui/license.js`、bridge 命令 `license_status` / `license_activate` / `license_deactivate`、VS Code 命令 `blackbox.licenseStatus` / `blackbox.activateLicense`，Dashboard 顶栏展示授权徽章与一键激活入口，QuickHub 增加授权入口。

### Fixed
- [畸形授权码崩溃] 非 ASCII 字符的授权码在 `payload_b64.encode("ascii")` 处抛 `UnicodeEncodeError`，与「永不抛异常」承诺相反，会让 IDE 授权状态查询直接失败；已把编码纳入签名校验的异常兜底，并修复签名有效但 `seats` 损坏时的 `ValueError`，补判别力测试。
- [全开放定位] v0.28.0 授权模块仅作状态展示：不需要密码/密钥、不要求激活，`check_entitlement()` 的 `allowed` 恒为 True，`entitled` 只供徽章显示；`REELCASE_ENFORCE_LICENSE` 与 `enforce` 参数保留兼容但不再产生门禁。README 中英与 IDE 提示语已改为全开放口径。

## [0.27.0] - 2026-12-07

### Added
- [可复现离线基准套件] 新增 `benchmarks/run_bench.py` 与三类业务目标套件（FastAPI+Pydantic+SQLAlchemy、CLI 解析器、异步缓存 Worker），实测输出 `benchmarks/REPORT.md` 与 `benchmarks/summary.json`（综合零 AI 首跑通过率 **83.3%**、FastAPI/ORM 套件 **100.0%**、边界变体后变异击杀率 **45.6% → 51.0%**；回放耗时随机器波动，以 REPORT.md 快照为准）。
- [产品落地页与 60 秒演示分镜] 新增静态 GitHub Pages 落地页 `docs/index.html`（含竞品对比、实测数据与 Open-Core 分层）及 `docs/demo-script.md` 60 秒实机录制分镜脚本。

### Fixed
- [Pydantic/Dataclass 模型入参修复] 修复 `reelcase/bridge/case_gen.py` 中 `extract_class_fields_from_source` 读取源码变量名误用导致同文件模型入参未被自动填充的问题（使 FastAPI + Dataclass 服务零 AI 首跑率从 80% 提升至 100%）。
- [基准边界变体静默失效] patch 中 `benchmarks/run_bench.py` 把 `case_name` 当位置参数传给 keyword-only 的 `generate_boundary_variants`，且对布尔 `applied` 做 `len()`；异常被 `except` 吞掉，导致三个套件边界变体恒为 0、变异击杀率毫无提升。已改为 `case_name=` 关键字调用并按 `variants` 计数；实测变体 19 个、击杀率 45.6% → 51.0%，并补判别力测试（断言变体数 > 0 且击杀率提升）。
- [展示数据一致性] 落地页 Open-Core 分层原把已随 MIT 开源的仪表盘/变异自检/增量 PR 门禁/审计导出列为 Pro 规划，已更正为全部归入 Community；硬编码的机器相关回放耗时改为指向 REPORT.md 实测快照，演示脚本断点行号更正为第 46 行。

## [0.26.0] - 2026-12-07

### Added
- [零门槛冷启动与隐藏配置] 支持 `.reelcase/workbench.json` 自动探测与默认写入（避免污染项目根目录）；新增 `blackbox_quick_onboard` / `blackbox.quickOnboard`（「⚡ 30 秒体检当前项目」），无需 AI Key 即可扫描公开函数、自动补齐示例入参并回放验证生成首批用例。
- [可视化总览仪表盘] 新增零 npm 依赖原生 Webview 面板 `ui/dashboard.js` + `media/dashboard.html`（命令 `blackbox.openDashboard`），一屏展示 5 项健康度 KPI、纯 SVG 回放趋势图、Git Diff 变更覆盖缺口（带一键生成按钮）与近期操作审计记录。
- [主流 Python 业务框架开箱支持] 新增 `reelcase/blackbox/framework_presets.py`，内置 FastAPI（`Request` / `Depends` 剥离）、Pydantic `BaseModel` / `dataclass` 自动实例化或 `SimpleNamespace` 回退、SQLAlchemy/ORM `ChainableQueryStub` 链式查询替身与 `RedisStub`；接入 `executors._call_function` 与 `case_gen.sample_value`，大幅提升复杂 Service 首跑绿率。

### Fixed
- [仪表盘历史数据链路] `ui/dashboard.js` 原读取 `res.history`/`res.records`，但 bridge 的 `blackbox_history` 只返回 `res.items`；且不传 `caseName` 时返回的是 runs 批次汇总，导致趋势图与通过率永远为空。已改为请求 `caseName:'*'` 并读取 `res.items`，补 Node 判别力测试（断言通过率 50%、明细条数 2）。
- [漂移 KPI 恒零] 仪表盘原从 `lastStatus.entries[].drift` 取漂移数，但 `refs_status` 并不返回该字段；已改为读取 `lastDrift` Map，按 `drifted`/`no-baseline` 计数，与 `resyncCases` 口径一致。
- [生成按钮属性转义] Git Diff 缺口表的一键生成按钮把路径直接拼进单引号 `onclick` 属性，路径含 `'` 时会截断属性；已对 payload 做 `&#39;` 转义并补判别力测试。
- [无注解入参过度转换回归] `framework_presets.coerce_single_input` 把 `inspect.Parameter.empty`（本身是类）当成自定义模型，导致无注解的 `data`/`value`/`exception` 等 dict 入参被转成 `SimpleNamespace`，跨项目矩阵 6 个 Case 回归（28/34）。已仅在「模型适配」分支排除空注解，保留按参数名的 `db`/`request`/`redis` 桩适配；补无注解 dict 判别力测试，矩阵恢复 34/34。

## [0.25.0] - 2026-12-07

### Added
- [Git Diff 增量回放与 PR 质量摘要] `workbench run` 新增 `--changed-since <git-ref>`（只跑受变更影响的已有 Case）与 `--pr-summary <md>`（原子写出可直接贴入 GitHub PR Comment 的 Markdown 摘要）；新增 bridge 命令 `blackbox_affected_entries` 与 VS Code 命令 `blackbox.runChanged`。
- [共享预设 `presets` 与参数化矩阵 `matrix`] `workbench.json` 顶层新增 `presets` 复用共享 `deps`/`env`/`scrubbers`/`timeout`，条目支持 `preset` 继承与 `matrix` 参数化数组（自动展开为 `<name>[<id|index>]` 虚拟子项，兼容回放、调试、pytest 与 Testing 视图）；同步更新 `schemas/workbench.schema.json`。
- [审计日志轮转与 IDE 可观测入口] `ui/audit.js` 新增按体积自动轮转（默认 2 MB × 3 份）与 `readAuditEvents` 筛选器；`extension.js` 全部 6 个 `reelcase.*` 命令同步接入审计；新增 `blackbox.viewAuditLog`（按 error/cancelled/slow 筛选）、`blackbox.showHistory`（单 Case 通过率与均值耗时）及 `blackbox.exportDiagnostics`（一键复制脱敏诊断包到剪贴板），全部聚合进 `blackbox.quickMenu`。
- [失败行一键进调试] `ui/diagnostics.js` 灯泡 Quick Fix 新增第 5 项「单点调试此失败 Case」，直接从红波浪线拉起 `blackbox.debugEntry`。

### Fixed
- [showHistory 数据链路修复] patch 中 `blackbox.showHistory` 读取 `res.history`/`res.records`，但 bridge 实际返回 `res.items`；且不带 caseName 时 `query_history` 返回 runs 批次汇总（无 case_name），导致该命令永远显示「暂无历史」。已改为请求 `caseName: '*'` 并读取 `res.items`；`query_history` 新增向后兼容的 `"*"` 通配（跨 Case 最近逐条明细，普通调用语义不变）；原假绿测试改为用真实返回结构并断言聚合结果（50% 通过率 / 100ms 均值），另加 Python 判别力测试。

## [0.24.5] - 2026-12-07

### Fixed
- [全量命令审计覆盖] `ui/activate.js` 将审计包装器透传至 `registerV023Commands` 与 `registerQuickHub`，补齐 `blackbox.mutateCheck`、`diffTargets`、`boundaryVariants`、`aiCreateCase`、`refineCase`、`showFlaky` 及 `blackbox.quickMenu` 共 7 个高频命令的 `.reelcase/audit.jsonl` 记录（现已覆盖全部 31 个 `blackbox.*` 命令）。
- [审计 Uri 提取修复] 修复 `ui/audit.js` 中 `summarizeParams` 因通用 `typeof v === 'object'` 分支前置导致 `vscode.Uri` 原型 getter `fsPath` 无法被提取的死代码问题。
- [CI 与打包补齐] `.github/workflows/ci.yml` 与 `scripts/test.sh` 的 Node 测试纳入 `test/audit.test.js` 和 `test/contracts.test.js`；`build_vsix.py` 打包新增 `README.zh-CN.md`，确保扩展包内中英文 README 跳转完整。
- [文档同步] 更新 `CONTRIBUTING.md`、`ROADMAP.md`、`README.md` 与 `README.zh-CN.md` 至 `v0.24.5`。

## [0.24.4] - 2026-12-07

### Added
- [操作审计日志] 新增 `ui/audit.js`：把用户在 VS Code 的每一步命令操作记录为结构化 JSONL，落盘到工作区 `.reelcase/audit.jsonl`（已在 .gitignore），并同步到 `Blackbox Workbench` 输出通道。每条含 `ts`（ISO 8601）、`op`、`params`（脱敏摘要）、`duration_ms`、`result`（success/error/cancelled）、`detail`。24 个 `blackbox.*` 命令全部经统一包装器接入；切工作区后自动写到新项目。
- 审计具备故障隔离：参数摘要截断、复用 `redactOutput` 脱敏；无工作区或落盘失败时降级为仅输出通道并打 `[AUDIT][WARN]`，任何审计异常都不影响业务命令。
- 新增 `test/audit.test.js` 6 项判别力测试 + activation 端到端测试（真实命令触发后校验 `audit.jsonl` 字段完整）。

## [0.24.3] - 2026-12-07

### Fixed
- [单点调试一闪而过] v0.24.2 虽修复了 `startDebugging` 静默失败，但所有调试入口（CodeLens / 命令面板 / 测试树）调用 `startDebugForEntry` 时均未传 `stopOnCall`，`buildDebugConfig` 默认不生成 `--stop-on-call`；`workbench debug` 会在 <1s 内跑完整个回放并退出，debugpy 会话随之结束，用户表现为「点了调试没反应」。改为默认启用 `stopOnCall`（显式传 `false` 才关闭），确保 `breakpoint()` 在调用目标函数前暂停；新增判别力测试断言默认 launch args 含 `--stop-on-call`。
- 实测：`workbench debug --stop-on-call` 在无调试器时因 `breakpoint()` 进入 pdb 返回 1，设 `PYTHONBREAKPOINT=0`（模拟 debugpy 接管）返回 0，证明断点被真实触发。

## [0.24.2] - 2026-12-07

### Fixed
- [单点调试静默失败] `ui/activate.js` 的 `startDebugForEntry` 在多根工作区下用严格 `===` 匹配 `folder`，Windows 盘符大小写失配后硬塞 `folders[0]`，会让 `vscode.debug.startDebugging` 静默返回 false（日志只有「启动单点调试」、debugpy 无会话）。改为大小写/斜杠归一化匹配、失配时传 `undefined` 交给 VS Code 自动解析；检查 `startDebugging` 返回值并 try/catch，失败时明确告警；输出完整 launch config 便于定位。

## [0.24.1] - 2026-12-07

### Fixed
- [JSON Schema 同步] 补齐 `schemas/workbench.schema.json` 中缺失的 `scrubbers`、`expect.return`（含 `ignore_fields` / `unordered` / `comparator` 与 `null` 清除继承）及 `expect.raises` 定义，消除 `jsonValidation` 接入后的假红线误报。
- [角标与装饰器生命周期] 在 `ui/activate.js` 的漂移刷新回调中接入 `fileBadges.setDrifted()` 使 `⚠` 漂移角标生效，并在清空 Case / 切根 / 清单损坏路径调用 `mutantOverlay.clear()` 与 `fileBadges.clear()` 消除状态残留。
- [快捷中枢入口与文档] 状态栏 tooltip 新增 `[打开快捷动作中枢](command:blackbox.quickMenu)` 直达链接，并补齐 `README.md` 中 v0.22–v0.24 核心能力说明。

## [0.24.0] - 2026-12-07

### Added
- [资源管理器角标与新手引导] 新增 `createFileBadgeProvider`（`FileDecorationProvider` 按 `Flaky(F) > 存活变异(⚡) > 源码漂移(⚠)` 优先级标注文件角标）及 `package.json` 原生 `walkthroughs` 4 步入门引导卡。
- [原生 JSON Schema 补全与校验] `package.json` 接入 `contributes.jsonValidation`，编辑 `workbench.json` / `refs.json` 自动获得字段补全、枚举提示、悬停文档与实时校验。
- [侧边栏空状态引导] `package.json` 新增 `contributes.viewsWelcome`，无清单时直接提供「AI 扫描项目生成」「检查 Git 变更覆盖」「配置 AI 后端」原生按钮。
- [原生失败 Peek Diff] 新增 `ui/ux-enhancements.js` 的 `buildTestFailureMessage()`，解析期望/实际值并构造 `vscode.TestMessage.diff`，在 Testing 视图与源码行内直接展开左右 Diff 浮窗。
- [存活变异体行内装饰 + Hover 一键精修] `createMutantOverlay` 在存活变异体对应源码行尾显示 `⚡ 存活变异` 幽灵提示，鼠标悬停可一键触发「AI 精修击杀此变异体」或「生成边界变体」。
- [原生行级测试覆盖率] 在 `TestController` 注册 `vscode.TestRunProfileKind.Coverage`，将 `blackbox_coverage` 行覆盖结果对接原生 `FileCoverage` / `StatementCoverage` 实现行级绿/红高亮。
- [快捷动作中枢] 新增 `blackbox.quickMenu`（`Blackbox: Quick Actions Menu`）聚合高频回放、调试、Git Diff、变异自检、Flaky、AI 创建与精修入口。

## [0.23.0] - 2026-12-06

### Added
- [手动 AI 创建与 AI 精修] 新增 `blackbox_ai_create_case`（VS Code 命令 `blackbox.aiCreateCase`）：按用户业务场景描述直接由 AI 构造 Case 并回放验证落盘；新增 `blackbox_refine_case`（VS Code 命令 `blackbox.refineCase`）：先跑内存 AST 变异自检定位存活变异体，再由 AI 收紧断言或补 `extends` 变体，**双门禁验收**（回放全绿且击杀更多变异体）后才写盘。
- [零 AI 首跑通过率增强] `import_stubs._Stub` 补齐 `with`/`async with`/下标/迭代/`len` 协议；`case_gen` 优先采用函数字面量默认值与语义初值（如 `int` 默认 `1` 避免除零）；新增 `_infer_self_stub_attrs` 静态推导类方法 `self.lock` / `self.retries` / `self.cfg` 等声明式 `deps.self.args.attrs`，复杂类方法无需 AI 即可首跑即绿。
- [AI 自愈上下文增强] `reelcase/bridge/healing.py` 的 `_wb_failure_text` 注入真实 `traceback` 报错帧与源码行（`>>> file:line`）；自动提取入参引用的同文件/同目录 `dataclass`/`ClassDef` 定义写入修复 Prompt；识别 `_SelfStub`/`_Stub`/`NetworkBlockedError` 报错时自动注入声明式 `deps.self.args` 与 `deps` 替身修复指引。
- [内存 AST 变异自检] 新增 `reelcase/blackbox/mutate.py`（纯标准库 `ast`，零第三方依赖、零磁盘写入）：在内存中对目标函数做比较符/逻辑符/算术符/布尔常量/返回值置空/数值常量单点变异并复跑对应 Case，输出变异击杀率与存活变异体明细；新增 CLI `workbench mutate` 与 bridge 命令 `blackbox_mutate`。
- [Git Diff 增量目标定位] 新增 `reelcase/blackbox/diff_targets.py`：解析 `git diff --unified=0 <base>` 变更行号并映射到顶层函数与类方法，结合 `workbench.json` 标出 `uncovered / covered` 缺口；新增 CLI `workbench diff-targets` 与 bridge 命令 `blackbox_diff_targets`。
- [异步函数录制与回放] 完善 `executors.py`（任意 awaitable / 异步类方法自动 `asyncio.run`）与 `recorder.py`（`capture_call` 与 `@record` 装饰器原生支持 `async def` 协程录制）。
- [AST 边界变体生成器] 新增 `reelcase/blackbox/boundary.py`：离线按参数类型注解（`int/float/str/bool/list/dict/Optional/Union`）确定性推导边界输入，实跑捕获真实返回值或异常并去重，生成可一键写盘的 `extends` 变体；新增 CLI `workbench boundary [--apply]` 与 bridge 命令 `blackbox_boundary_variants`。

## [0.22.0] - 2026-12-06

### Added
- [单点调试] 新增 `workbench debug [manifest] --case <name> [--stop-on-call]`（零写盘、禁超时、主线程执行、放行本地回环供 `debugpy` 通信，外部外连仍由 `net_guard` 阻断）；VS Code 侧新增 `TestRunProfileKind.Debug`、`blackbox.debugEntry` / `blackbox.debugEntryByIndex` 命令与 `$(debug-alt) 调试` CodeLens，通过 `ui/debug.js` 复用已安装的 `ms-python.debugpy` / `ms-python.python` 扩展直接命中真实源码断点。
- [本地回放历史与 Flaky 检测] 新增 `reelcase/blackbox/history.py`（纯标准库 `sqlite3`，零第三方依赖）：自动记录每次回放批次与逐条结果（耗时、状态、源码 SHA-256、报错摘要）；`workbench run` 新增 `--repeat N` 与 `--no-history`；新增 `workbench history` / `workbench flaky` 子命令及 bridge 命令 `blackbox_history` / `blackbox_flaky`，在相同源码指纹下自动识别时过时挂的 Flaky Case。
- [CI 归因核心沉淀] 将 `cross_project/classify.py` 提升为正式核心模块 `reelcase/blackbox/classify.py`（保留 `cross_project/classify.py` 兼容导出），并在 `workbench run` 新增 `--classify` 参数，直接输出 `reelcase-ci-summary-v1` 归因与语义退出码（0 全绿 / 2 case_diff / 3 environment / 4 tool）。
- [结构化进度与 AI 用量前端闭环] `extension.js` 默认启用 `REELCASE_STRUCTURED_PROGRESS=1`，新增 `ui/progress.js` 将 NDJSON 进度转为 VS Code 增量百分比进度条并统一格式化 AI token 消耗与跨档降级提示。

### Changed
- [模块化架构重构] 将巨型 `bridge.py`（3,324 行）按职责拆分为 `reelcase/bridge/` 子包（`io_utils` / `protocol` / `ai_helpers` / `config_cmds` / `blackbox_ops` / `stub_factory` / `healing` / `recorder_bridge` / `case_gen` / `ai_maintenance` / `_facade`），将 `blackbox-ui.js`（2,260 行）拆分为 `ui/` 子模块（`config` / `run-contract` / `editor-ux` / `progress` / `activate`）；原根入口与全部导出契约 100% 保持兼容，同步更新 `build_vsix.py` 打包清单并清理 `cross_project/negative_31912atj.json` 空文件。
- [文档同步] 补齐 `ROADMAP.md` 中 v0.15.0–v0.22.0 演进记录，并合并本文件中重复的 `[0.18.0]` 段落标题。

## [0.18.0] - 2026-12-06

### Added
- [字段级比对] `expect.return` 新增三项比对规则：`ignore_fields`（点号路径，支持 `*` 通配，从期望与实际同时剔除）、`unordered`（指定路径的 list 按稳定 canonical 键排序后比对，保留重复元素）、`comparator: semantic_json`（tuple/list 视为同一 JSON 数组、严格区分数字与布尔、dict 键序无关；字符串仍大小写敏感）。失败详情展示被忽略字段与归一化前后差异，避免规则被误认为静默放松。默认 `exact` 行为与旧版完全一致。/ Field-level comparison rules for return assertions with negative-control tests.
- [跨项目引用修复] 把 `cross_project/` 中已失效的 `09_通用黑盒回放框架` 引用重定向到 `reelcase-vscode/reelcase/blackbox/`，并重算 SHA256；恢复 34/34 矩阵。/ Redirected stale cross-project refs to the in-repo framework and refreshed SHA-256.

## [0.19.0] - 2026-12-06

### Added
- [CI 失败归因] 新增 `cross_project/classify.py`：把失败归入 environment / tool / case_diff 三类，按优先级短路并给出证据与可执行 hint；`reelcase-ci-summary-v1` 结构化摘要 + 语义退出码（0 全绿 / 2 案例差异 / 3 环境 / 4 工具）。CI 新增 `ci_verify.py` 步骤，据此分别处理环境重试与工具报警。/ Structured CI failure attribution with semantic exit codes.

## [0.20.0] - 2026-12-06

### Added
- [AI 跨档降级] `AIConfig.fallback_profiles` + `chat_with_fallback()`：active profile 失败后按序切到备用档，每个 profile 内仍保留分层模型 404 回退；`AIUsage` 从响应 usage 提取 token（缺失时粗估并标记），engine 汇总 `usage_summary()`。/
 Cross-profile AI fallback with token accounting.
- [预算闸门] `AIProfile.max_tokens_per_run` / `max_tokens_per_session`，超限放弃写盘并给出可行动信息。/
 Token budget gates.
- [测试债] 版本测试改为读 `reelcase/__init__.py` 动态比对，不再钉死 0.17.7；已验证版本漂移会被捕获。/
 Version test now reads core version dynamically.

## [0.21.0] - 2026-12-06

### Added
- [结构化进度] bridge 新增 `emit_progress()`（环境变量 `REELCASE_STRUCTURED_PROGRESS=1` 开启，默认关闭完全兼容），批量回放时把 `[PASS]/[FAIL]` 行转成 NDJSON 进度事件（op/phase/index/total/message）；`extension.js` 解析 NDJSON 并以第二参数回调，纯文本行原样兼容；`blackbox-ui.js` 展示 `7/34` 进度。/ Structured NDJSON progress with backward-compatible text fallback.

## [0.21.1] - 2026-12-06

### Fixed（四路全量 Review 的 P0/P1）
- [字段级比对 P0] `unordered` 遇异构 list 不再抛 TypeError：canonical key 改为统一 JSON 全序字符串；大整数不再丢精度/溢出；NaN 自等；数组下标 ignore 真删除；按需重建消除 tuple→list 泄漏；规则类型校验、详情截断。+16 项回归测试。
- [CI 归因 P0] 归因步骤成为唯一 workbench 入口并接入 GITHUB_OUTPUT/artifact 消费者，真实失败不再被跳过；三分类匹配真实断言格式、多行 traceback、ManifestError 中文报；counts 自洽、证据脱敏；+7 项真实格式测试。
- [AI 预算 P0] 新增 `BudgetExceededError` 不跨档降级，失败档真实 token 必记账；会话预算预估算、并发锁、超限不写盘、粗估不硬拒、配置字段类型校验；9 探针自验全通过 +6 类判别测试。
- [结构化进度 P1] `total` 从 manifest entries 推断（不再 N/0）；顶层行正则匹配避免缩进行误计；_ProgressWriter 补齐 TextIO 接口；+7 项 Python 测试并修正 Node fixture 假绿。
- [跨项目引用] 清除 worktree 临时绝对路径，统一为仓库永久路径并重算指纹。

## [Unreleased]

### Merged
- 合并 origin/main 的 CI-ready replay（v0.18.0：workbench-run-v1 JSON / JUnit XML / --root 外部工作区 / --no-snapshot-write 只读回放 / subprocess timeout bytes 归一化）到本功能线，版本统一为 0.21.1。双方测试全绿（257 py + 50 node + 11 compat）。



### Planned
- (open) JS/TS ast_function equivalents.

## [0.18.0-ci] - 2026-12-06 (CI-ready replay merged into v0.21.1)

### Added
- [CI-ready replay] `workbench run` supports stable `workbench-run-v1` JSON and JUnit XML output, optional atomic `--output`, per-entry failure/error results, and reliable nonzero exit status. Default text output is unchanged.
- [外部工作区] `validate` and `run` accept `--root`; relative manifests, refs, target files, project config and report paths now resolve from the consumer project's root. Added a copyable GitHub Actions workflow under `examples/ci/`.
- [快照安全] `run --no-snapshot-write` rejects missing snapshot baselines and explicit refresh without creating or replacing files; the JSON contract records whether snapshot writes were enabled. AI credentials are not needed for replay.

### Fixed
- [超时输出类型] Python 的 `TimeoutExpired.stdout/stderr` 在 `Popen(text=True)` 下仍可能是 bytes；现显式按 UTF-8（非法字节替换）归一化后再组装报告，避免超时路径出现 bytes/str 拼接异常。 / Normalize `TimeoutExpired` byte streams before assembling replay reports, preserving partial output and preventing bytes/string concatenation failures.

### Tests
- 新增真实外部工作区 pass/fail JSON 回放、JUnit XML 文件与异常计数、中文名称/路径、snapshot 禁写及 root 状态恢复测试；由 Ubuntu/Windows × Python 3.10/3.12 CI 矩阵验收。
- 解码单测直接覆盖 `TimeoutExpired` 的非法 UTF-8 bytes、已有文本和空输出；进程组超时集成测试不再依赖子进程必须在极短时限内启动并写出内容。

## [0.17.7] - 2026-12-06

### Fixed
- [清空后无残留] 「一键清空所有 Case」成功后（以及清单本就为空时）同步清空会话内历史状态并调用 `testing.clearTestResults`：原生 Testing 测试结果历史、Problems 诊断、CodeLens、运行状态/报告/覆盖率缓存不再显示已删除的 Case；`refreshAll` 成功路径也会按现存 entries 裁剪陈旧缓存。 / Clearing cases now also wipes the VS Code test-results history, diagnostics and per-entry session caches so deleted cases no longer linger in the Testing view or Problems panel.

## [0.17.6] - 2026-12-06

### Fixed
- [生成即通过] 「生成 Case / 新建变体」不再交付注定失败的草稿：写盘前先真实回放验证；`stub_imports` 声明的全局模块自动配套 `make_*_fns` 工厂（优先复用清单里其它 Case 已验证的 factory）；同 path+symbol 已有 Case 时整份继承其已验证 deps；占位断言 `expect.return.equals=null` 在函数真实跑通后 bless 为实际返回值；仍有失败且已配置 AI 时自动原位修复（≤2 轮，prompt 附带已验证 deps 参考）。UI 生成结果明确展示回放结论。 / Case generation now validates before writing: auto-pairs global stub factories, inherits proven deps from a sibling case of the same symbol, blesses placeholder expectations with the actual return, and runs an AI in-place repair loop when replay still fails.

## [0.17.5] - 2026-12-06

### Fixed
- [破坏性覆盖] 「生成 Case → 覆盖原条目」此前直接把**未回放验证的草稿**写进清单，且不留备份：占位输入 `fixture-value`、`expect.return.equals=null` 会替换原有具体断言，`stub_imports:["state"]` 所需 `deps.state_fns → make_state_fns` 也会丢失，回放时在 `with acquire_local_lock(self.lock):` 抛 `TypeError: '_Stub' object does not support the context manager protocol`。现在覆盖前自动备份（`.bak-generate-case-*`）、继承原 Case 的 deps/断言/非占位输入，并先回放验证；验证不通过则整体放弃，原清单不变。按钮文案改为「覆盖原条目（备份+回放验证）」。 / Overwriting an existing entry no longer replaces a working case with an unverified draft: it now preserves critical deps/expectations, backs up the manifest, and rejects the overwrite if replay fails.

## [0.17.4] - 2026-12-05

### Fixed
- [安全] AI 重生成时不得把 `expect.return.equals` 从具体值改成 null——该写法会让异常回放（return_value=null）误判 PASS、把坏 Case 落盘。现硬校验拒绝并提示 AI 重来；重生成指令新增"全局桩必须配套 make_*fns factory"与"保留业务断言语义"两条规则。 / Reject vacuous null expect changes that mask exceptions.

## [0.17.3] - 2026-12-05

### Fixed
- [根因] 「按报错重新生成 Case」点了没变化：`cmd_blackbox_edit_case` 只校验 `instruction` 却从未注入 AI prompt，导致"自定义类型必须 `$dep` 引用 `make_*` factory"等规则 AI 收不到，3 轮回放全失败后自动回滚、清单保持原样。现在指令与 stub 工厂清单（`blackbox_stubs/*.py` 的 `make_*`）一并注入 prompt。 / Fixed regeneration silently reverting: the edit instruction was validated but never sent to the AI; it is now injected along with the available stub factory list.

## [0.17.2] - 2026-12-05

### Fixed
- [入口] 「AI 分诊」与「按报错重新生成 Case」补进 Testing 视图测试项的右键菜单（`controllerId == blackboxWorkbench`）；此前只挂在 Blackbox Workbench 的 Test Entries 上，日常在 Testing 视图操作的用户根本看不到。 / Added triage and regeneration actions to the Testing view context menu.

## [0.17.1] - 2026-12-05

### Fixed
- [分诊可见性] AI 分诊结果不再只写输出面板 + 一句「详见输出面板」的 toast：执行后直接弹出专用结果面板，逐条展示根因分类、原因、可执行建议，并内置「按报错重新生成此 Case」入口；toast 改为直接给出摘要。报告顶部 AI 分析横幅新增「查看完整分析」链接，复用缓存结果、不重复消耗 token。 / AI triage results now open a dedicated panel with per-case cause, suggestion and one-click regeneration instead of being buried in the output channel.

## [0.17.0] - 2026-12-05

### Added
- [一键修复] 新增「按报错重新生成 Case」：右键 Case 或点击报告 AI 分析横幅里的「重新生成此 Case」，后端自动汇总该 Case 的真实异常、traceback 报错行与失败断言，让 AI 重写 `inputs / input_order / deps / expect`（全层），再复用 `editCase` 的备份 → 回放验证 → 失败回滚链路；清单与替身桩均受文件守卫保护。 / One-click AI regeneration of a failed case from its real traceback, with backup, replay verification and automatic rollback.

## [0.16.0] - 2026-12-05

### Fixed
- [生成器] 自定义类型参数（如 `release: ReleaseSpec`）不再被填成 `"fixture-value"` 字符串：生成 Case 时扫描 `blackbox_stubs/*.py` 的 `make_*` factory，按注解/参数名匹配后自动写 `deps.<param>` 声明并把 `inputs.<param>` 改为 `{"$dep":"<param>"}` 引用，草稿首跑即可拿到真实对象（修复 `AttributeError: 'str' object has no attribute ...`）。 / Case generation now recognizes custom-typed params by matching existing stub factories and wires them via `$dep` instead of literal strings.

### Added
- [报告] 异常明细新增"异常位置（报错行 · 调用栈）"表：逐帧显示 `文件:行号 · 函数` 与源码内容，最后一帧标记 `>>>` 即抛错位置；行号对应源文件真实行号，可直接跳转。 / Report now shows an exception location table with per-frame file:line, function and source line.
- [报告] 打开报告时按需 AI 分析失败 Case：复用现有 `blackbox_triage_failures`，把根因分类与可执行建议注入报告横幅；结果按 runDir 缓存避免重复消耗 token，AI 不可用/分析失败时静默降级不影响报告展示。 / On-demand AI analysis of failed cases when opening a report, cached per run, with graceful degradation.

## [0.15.0] - 2026-12-05

### Added
- [Clear All Cases] 一键清空所有 Case：命令面板 `Blackbox: Clear All Cases` 与 Test Entries 视图工具栏的垃圾桶按钮，二次确认（modal）后清空 `workbench.json` 的 `entries` 数组。 / One-click clear of all cases from the command palette and the Test Entries view title, with a modal confirmation before wiping the manifest `entries` array.
- 清空前整份备份原清单到同目录（`.bak-clear-<stamp>`），走原子写 + mtime/size 文件守卫防并发覆盖；并发冲突时保留外部修改、只清孤儿备份。 / Full manifest backup before wipe (`.bak-clear-<stamp>`), atomic write plus mtime/size guard against lost updates; external edits are preserved on conflict.
- `refs` / `options` / 场景文件 / 快照基线 / `runs/` 运行记录一律保留，可用备份文件完整回滚。 / refs, options, scenario files, snapshot baselines and run records are left untouched; full rollback via the backup file.
- 新 bridge 命令 `blackbox_clear_all_cases` + 3 条回归测试（清空+备份+字段保留、空清单幂等、并发写拒绝）。 / New bridge command plus 3 regression tests.

## [0.14.0] - 2026-12-05

Stability wave W2: every P0 and P1 finding from the cross-area stability review
(runtime / data / AI / VS Code UI) is addressed; the VS Code UI side also closes
P2 items S-UI-5/7/8/9/10. Version aligned to 0.14.0 in `package.json`.
稳定性专项 W2：跨领域稳定性审查的 P0×2 + P1×16 全部落实，前端另含 P2 的 S-UI-5/7/8/9/10。

### Fixed (P0 ×2)
- [S-Data-1] Preview/verification replays no longer create snapshot baselines silently: only an explicit refresh writes the golden master. / 预览/验证类回放不再静默新建快照基线，只有显式 refresh 才写金母版。
- [S-Data-2] `config.json` is written atomically (tmp + fsync + replace) and load errors are no longer swallowed, so a crash cannot lose keys or let an empty config overwrite the profile. / 配置写盘改为原子替换且加载错误不再吞掉，避免崩溃丢密钥或被空配置覆盖。

### Fixed (P1 ×16)
- Data [S-Data-3..6]: atomic tmp+fsync+replace for manifests/refs/snapshots/redacted cassettes; recordings survive a failed case write; bless commits return + snapshot consistently; read-modify-write is locked and version-checked. / 清单/引用/快照/脱敏 cassette 原子写盘；录制写盘确认前不删原录制；bless 跨文件一致提交；读-改-写加锁与版本校验。
- Runtime [S-Run-1..5]: replay timeouts no longer leak daemon output into bridge stdout or keep executing with the real network; `SystemExit`/`KeyboardInterrupt` from target top-level code return a JSON error instead of killing bridge; Windows subprocess timeouts are not held open by grandchild pipe handles; factory expansion and top-level exec are bounded by the same timeout. / 超时守护不再污染 JSON 协议/绕过隔离；SystemExit/KeyboardInterrupt 被捕获；Windows 孙进程句柄不再拖死超时；factory/顶层执行纳入超时。
- AI [S-AI-1..3]: `chat()` has an overall deadline plus a cancel channel; generated test sources are write-verified and backed up before landing; Windows config files get an explicit ACL so API keys are not world-readable. / chat 全局超时+取消通道；生成测试先验证后落盘并备份；Windows 显式 ACL 保护密钥。
- VS Code UI [S-UI-1..4]: cancellation tokens now set a cancelled flag, mark TestItems errored and always reset `blackbox.running` (bridge kill tracked separately); watcher refreshes during a replay are queued and results use a local `runnable → entry` snapshot; generate-register-coverage commands share the `!blackbox.running` guard; last-status/report/coverage/drift maps key by stable Case name instead of mutable `entry.index`. / 取消令牌生效且 running 必复位；回放期间 watcher 入队+结果用局部快照；三个写命令补守卫；状态键改用 Case 名。

### Fixed (P2, VS Code UI)
- [S-UI-5] Broken-manifest refresh clears stale diagnostics/failures/status/coverage/reports and the CodeAction provider returns no actions without a valid manifest. / 清单损坏时清旧状态，灯泡不再作用于已失效 Case。
- [S-UI-7] CodeLens reads `document.getText()` once and reuses a prebuilt `symbol → line` index. / CodeLens 全文只读一次并复用符号行索引。
- [S-UI-8] Report webview is a reused/subscribed singleton and is disposed on relocate. / 报告面板复用并订阅，切根时 dispose。
- [S-UI-9] Focused coverage updates only that Case's key, preserving the rest. / 单点覆盖率不清空其它 Case。
- [S-UI-10] Test watcher mock exposes `fire(kind)`; new cases cover fire-during-await, cancellation, independent TestItem children and noisy `callBridge` stdout parsing. / 测试基建补 watcher fire、取消、独立 children 与噪音 JSON 解析用例。

### Tests
- Node: `node --test test/blackbox-activation.test.js test/blackbox-ui.test.js` — 41/41 green (7 new stability cases).

## [0.13.1] - 2026-12-05

Maintenance wave: every P0/P1 finding from the full review is addressed across bridge, Python core, VS Code UI, and tests/docs/CI. Version aligned to 0.13.1 in `package.json`, `reelcase.__version__` and the docs.

### Fixed (P0)
- Snapshot-only Re-bless no longer overwrites the baseline before verification: the old baseline is backed up and verification runs against a temporary baseline, so a failed/dirty adoption rolls back instead of corrupting the golden master. / 快照 Re-bless 不再在验证前覆盖基线：先备份、临时目录验证，失败可回滚，避免脏数据写进金母版。
- VCR recording no longer unlinks the existing cassette up front: it writes to `*.tmp` and atomically replaces the original only after a successful, non-empty recording. / VCR 录制不再先删旧 cassette：改为 `*.tmp` + 原子替换，失败保留原文件。

### Fixed (P1)
- bridge: config-panel `key` normalized to `api_key`; bless pre-checks JSON-serializability before writing; variant `extends` validated; explicit `healRounds=0` honored; recording conversion keeps recordings when cases are dropped/skipped; manifest paths resolved consistently; AI prompts wrap untrusted source/stderr/case data in explicit boundaries. / bridge 配置键归一、bless 写盘前 JSON 预检、变体 extends 校验、显式 0 轮生效、录制转换不误删、清单路径一致、AI 提示词边界。
- Python core: `sys.settrace` restored after coverage; class-method coverage; path containment for external refs; explicit-empty `extends` fields; scenario scrubbers; top-level assignment allowlist; timeout isolation; diff replay leaves no `runs/` artifacts; live `paths.ROOT` instead of module snapshots; pytest plugin keeps immutable root/refs snapshots; maintain/aiconfig/engine/cli/validator hardening. / 核心模块追踪恢复、类方法覆盖、路径越界检查、extends 显式清空、scenario 清洗器、赋值白名单、超时隔离、diff 不写盘、实时 ROOT、pytest 快照状态及若干健壮性修复。
- VS Code UI: tree-node command routing via `_entry`; per-path diagnostics without collisions; diagnostics cleared on every run branch; encoded unique snapshot-diff URIs; `!blackbox.running` guards on manifest-writing commands; pythonPath probing plus stdin error handling; missing activation events added. / 面板命令节点路由、诊断按键去重与全分支清理、diff URI 编码、写操作守卫、pythonPath 探测与 stdin 错误处理、补齐 activation events。
- Tests / docs / CI: VSIX integration resolves the artifact from `package.json` instead of a stale hardcoded version; CI installs pytest before unittest and hard-fails on skips or a count below the 59-case baseline; the ping assertion compares against `package.json.version`; README / ROADMAP / CHANGELOG timelines, command and settings tables synced; the mock AI server returns schema-valid JSON for v0.11–v0.13 AI commands. / 测试/文档/CI：VSIX 版本从 package.json 解析、CI 先装 pytest 且禁止 skip/用例数不足、ping 版本对比 package.json、文档与命令/设置表同步、mock AI 覆盖 v0.11–v0.13 命令。

### Tests
- Python 59/59 with pytest installed; CI asserts 0 skipped and >= 59 cases.

## [0.13.0] - 2026-12-05

Theme: native VS Code experience — replay failures become first-class editor citizens instead of output-panel text.

### Added
- Problems-panel diagnostics (`DiagnosticCollection 'Reelcase'`): every failed assertion in a replay is registered as a standard error diagnostic on the target source line (red squiggle, Problems list aggregation, F8 navigation). Cleared before each run and re-set from the results, so diagnostics always reflect the last replay. / 回放失败断言注册为标准诊断：红波浪线、Problems 面板汇总、F8 跳转；每次回放前清空重设，始终反映最近一次结果。
- Lightbulb Quick Fixes (`CodeActionProvider`): cursor on a failure line offers one-click actions — Re-bless / AI heal stub / AI edit case / AI triage all — reusing the v0.11/v0.12 commands; the actions carry the entry name directly (no picker round-trip). / 诊断行灯泡一键动作，直接携带 Case 名，不再弹选择器。
- Native snapshot diff (`blackbox_snapshot_preview` + `Blackbox: Show Snapshot Diff`): replays a case read-only, extracts the scrubbed actual output text and the baseline text, and opens them side-by-side in a `vscode.diff` editor via a virtual document provider (`reelcase-snapshot:` scheme). Guarded: no snapshot assertion → actionable error; replay exception or identical output → early message, no diff opened. / 快照基线 vs 实际输出原生左右分栏对比（只读、不改基线）；无快照断言/回放异常/输出一致时直接说明。

### Tests
- Python 59/59 (2 new: snapshot preview baseline-vs-actual read-only, snapshot-expect requirement + HANDLERS), Node 25/25 (vscode mock extended with Diagnostic/CodeAction/content-provider stubs).

## [0.12.0] - 2026-12-05

Theme: case-maintenance closed loop — after AI triage tells you *why* a case failed, the AI can now also fix the case itself.

### Added
- Re-bless (`blackbox_bless_case` / `Blackbox: Re-bless Current Output (采纳实际输出)`): adopts the current replay output as the new expectation (ApprovalTests style). Stale `expect.return.equals` is rewritten to the actual return value; mismatched snapshot baselines are rebuilt via a temporary refresh flag that is removed after verification. Refuses to bless when the replay raised an exception, timed out, or only log assertions failed (with the reason). The manifest is backed up (`.bak-bless-<stamp>`) and a verification replay runs before anything is written. Tree inline icon on runnable entries, or palette with a case picker. / 一键采纳实际输出：断言过期场景把实际返回值写为新期望、重建快照基线；异常/超时/仅 logs 失败时拒绝并说明；写盘前备份并复跑验证。
- Natural-language case editing (`blackbox_edit_case` / `Blackbox: AI Edit Case in Natural Language`): describe the change in plain language ("把 clock 返回改成 2026-01-01", "加一个超时变体", "给 inputs 加 None 边界"); the AI returns either a full edited entry (`mode: edit`, merged back restricted to inputs/expect/deps/include_refs/stub_imports/scrubbers/timeout) or an `extends` variant (`mode: variant`, appended). The candidate manifest is validated and **replayed before it is written** — a broken AI edit never touches the disk; failure text from a failed round is fed back to the AI for up to 3 rounds (default 2). / 自然语言改 Case：中文指令 → AI 原地修改或生成 extends 变体；回放验证通过才落盘，失败原因自动回喂重试。
- Both commands consume the v0.10.0 AI settings fallback (config-panel profile wins).

### Tests
- Python 57/57 (8 new: bless adopt/no-op/exception/snapshot-baseline, edit edit-mode/variant/no-write-on-failure, HANDLERS regression), Node 26/26 (command registration), compat 11/11, portable workbench 2/2.

## [0.11.0] - 2026-12-05

Theme: deep AI integration — the AI now closes the loop on mocks, source drift, and failed replays, not just generation.

### Added
- Mock-layer self-healing (`blackbox_heal_stub` / `Blackbox: AI Heal Case Stub`): when a case fails with stub-semantics errors (TypeError/AttributeError…), the real failure text plus the target source and the current stub are fed back to the AI, which rewrites the full stub file (`deps.self.factory`); the original is backed up (`.bak-<stamp>`) and the case is replayed each round until green or the round budget (default 2, max 5) runs out. Completes the three-layer self-healing loop: case inputs → assertions → mocks. Available from the Testing tree inline icon, or palette with a case picker.
- AI drift analysis (`blackbox_drift_analyze` / `Blackbox: AI Analyze Drifted Cases`): for each `drifted` case the AI reads the current source together with the recorded inputs/expectations and returns a verdict (`behavior-changed` / `behavior-same` / `uncertain`), a reason, and a suggested action (`regenerate` / `resync` / `re-record` / `review`). Offers one-click hand-off to Resync.
- AI failure triage (`blackbox_triage_failures` / `Blackbox: AI Triage Failed Cases`): after a replay run, failed cases (name/path/symbol/detail) are sent to the AI and returned with a category (`env` / `input` / `stub` / `assertion` / `code-bug` / `timeout` / `other`), a cause, and an actionable suggestion, plus one overall summary. Run All now offers "AI 分诊失败项" directly in the completion notification.
- All three commands honor the v0.10.0 AI settings fallback (config-panel profile wins, `reelcase.ai.*` settings as fallback).

## [0.10.0] - 2026-12-05

Theme: AI settings discoverability — the plugin settings page now offers an AI quick-start channel, next to the existing config panel.

### Added
- VS Code settings `reelcase.ai.baseUrl` / `reelcase.ai.model` / `reelcase.ai.apiKey` / `reelcase.ai.plannerModel`: filling in baseUrl + model makes AI features work out of the box from the settings page, without ever opening the config panel. The extension injects them into every bridge call as `ai_settings`.
- Settings fallback resolution in the bridge (`_require_ai_profile`): a config-panel profile always wins; the VS Code settings profile (`vscode-settings`, ephemeral, never written to `~/.reelcase/config.json`) is used only when no active profile exists. Applies to both AI consumers: unit-test generation (`generate`) and Generate Workbench with AI (`blackbox_generate_workbench`).
- "No AI backend" errors now name both configuration paths (config panel command and settings keys) instead of only the panel.

## [0.9.0] - 2026-12-05

Theme: data-driven mocking — edit mock data as JSON, stop duplicate cases from piling up, and express scenario matrices as tiny extends variants.

### Added
- Generate upsert (duplicate policy): generating a case for a target that already has an entry no longer silently appends `_2/_3/...` names. The bridge classifies by `(path, symbol)` and the editor asks: overwrite the existing draft (name kept, stable CodeLens identity), create a variant (auto `_N` name), or cancel. Default policy is `error` (report without writing); `variant` and `overwrite` are explicit.
- Declarative self stubs (`deps.self.args` as pure JSON): generated stub skeletons now understand three optional channels — `attrs` (dotted paths → literals, with `threading.Lock`/`threading.RLock` special values), `returns` (method name → JSON value, deep-copied per call), and `raise` (method name → builtin exception type/message). Undeclared access falls back to the nested happy-path stub. Editing mock data usually no longer requires touching Python.
- Entry inheritance (`extends`, v0.9.0): a variant entry declares only differences (`{"name": "reconciling_case", "extends": "base_case", "deps": {"self": {"args": {"reconciling": true}}}}`). Dict fields deep-merge on top of the base (variant keys win); other fields are inherited as-is; `name` is never inherited. Chained inheritance (variant of variant) is supported; missing base or cycles fail validation with clear errors. `run`, the pytest plugin and diff replay all consume resolved entries; the Testing tree annotates variants with `↳ <base>`. Validation keeps the raw `extends` declarations intact when callers rewrite the manifest.

### Changed
- Warning text for instance methods no longer suggests the `import_call` backend (it cannot reach class bodies).

## [0.8.0] - 2026-12-05

Theme: class-method support — the ast_function backend now covers methods, not just module-level functions.

### Added
- Class-body method extraction: `ast_function` falls back to searching `ClassDef` bodies when the symbol is not a top-level function (one nesting level). Methods execute as plain functions; the receiver (`self`/`cls`) is auto-bound from a deps substitute when the first parameter name matches one.
- Self stub auto-generation: "Generate Case" on an instance method now writes a factory-stub skeleton to `<workspace>/blackbox_stubs/self_<case>.py` (nested attribute chains, calls return `status=200` responses) and declares `deps.self = {kind: factory, ...}` on the entry — the Happy-Path replay passes out of the box; users refine semantics via the TODOs inside the stub. `blackbox_stubs/` is allow-listed in `factory_allowed` without touching framework_config.json.
- Auto `stub_imports` on drafts: top-level imports of the target module that the interpreter cannot resolve (flask, sibling modules) are detected statically and registered on the entry, so replay preinstalls PEP 562 stub modules (same mechanism as tolerant recording, symmetric both ways).
- Dynamic module-level assignment injection: `_inject_top_level` now also executes simple single-name assignments (`app = Flask(__name__)`) after imports, per-statement with honest warnings — previously these were skipped, leaving globals like `app` undefined in the isolated namespace.

### Fixed
- `deps.DepRegistry` used an import-time snapshot of the framework root for factory module resolution; `harness` now passes the current run root explicitly, so relative factory paths (`blackbox_stubs/...`) resolve against the workspace being replayed.
- Misleading warning on instance-method drafts ("改用 import_call 后端" — import_call cannot reach class methods); replaced with the self-stub guidance.

### Validated
- Real-project E2E (GLB certificate renewal): 12/14 cases green including five class methods; the two remaining failures are time-arithmetic semantics (`self.clock() + deadline`) that require real values in the stub — by design, documented in the stub TODOs.

## [0.7.3] - 2026-12-05

### Fixed
- "Generate Case for Selection" failed with "请先把光标或选区放到一个 Python 方法定义上" when the selection was just the function name (no `def` keyword in the selected text). The resolver now falls back to scanning upward (up to 50 lines) from the selection start for the nearest `def` line, so right-clicking a method name — or clicking anywhere inside a method body — resolves to the enclosing function.

## [0.7.2] - 2026-12-05

### Fixed
- Bridge progress logs (and any final JSON containing Chinese) rendered as mojibake on Chinese-locale Windows: the bridge child process inherited no UTF-8 settings, so Python wrote stdout/stderr in the ANSI code page (cp936) while Node decoded as UTF-8 — every CJK character in engine progress lines (`① 静态分析：…`) became a replacement glyph while ASCII digits survived. The spawn env now pins `PYTHONUTF8=1` + `PYTHONIOENCODING=utf-8` (same class of fix as the CI cp1252 issue).

## [0.7.1] - 2026-12-05

### Fixed
- Windows first-run breakage: the default interpreter `reelcase.pythonPath` was `python3`, which does not exist on Windows (`spawn python3 ENOENT`), so AI workbench generation / Run All / every bridge call failed immediately. Now an empty setting triggers a real probe (`python -c "print(1)"`) over a platform-aware candidate list (Windows: python → py → python3; others: python3 → python); an explicitly configured path still wins.

## [0.7.0] - 2026-12-05

Theme: Python-only depth — coverage closed loop, Case diffing, tolerant recording.

### Added
- Coverage closed loop: bridge command `blackbox_coverage` + VS Code command `Blackbox: Run Replay Coverage`. Replay runs under `sys.settrace` (stdlib, zero third-party deps; the timeout daemon thread is covered via `threading.settrace`) and reports per-case line coverage of the target function (executable lines from AST, docstrings excluded); `scenario`/`subprocess` backends are honestly skipped. The replay CodeLens shows `· N%` and the tooltip carries covered/total lines.
- Case diffing: bridge command `blackbox_case_drift` (+ `resync: true`) compares each case's registered source baseline (`source_sha256`, falling back to registered refs) against the current file, classifying entries ok / drifted / no-baseline / missing; VS Code command `Blackbox: Resync Drifted Cases` re-registers drifted baselines with an automatic manifest backup. The Testing tree and the entries tree annotate drifted cases with `⚠ source changed`; the replay lens switches to `$(warning)` until replayed or resynced.
- Tolerant recording (`recorder.record_once(..., tolerant=True)`): when the target module's top-level third-party imports are missing (flask etc.), missing modules are stubbed via PEP 562 stub modules so the real call can still be recorded; the stub list travels with the recording (`stubbed_imports`) into the manifest entry (`stub_imports`) and the replay executors preinstall the same stubs, keeping recording and replay behavior identical. Stubs are explicitly declared stand-ins, never disguised as real dependencies.
- All newly created cases (generate-case, AI workbench generation, recording conversion) now register `source_sha256` for drift detection.

### Fixed
- `blackbox_record_case` was defined but never registered in the bridge `HANDLERS` map, so the "Convert Recordings to Cases" editor command failed with "unknown command" (regression test added).

## [0.6.0] - 2026-12-05

### Added
- One-click generate CodeLens: public functions not yet covered by the manifest show a persistent `$(add) Reelcase: 生成 Case <name>` lens above the `def` (replay lenses cover already-registered functions); one click runs the AI draft → static `include_refs` → self-healing replay verification → manifest update loop. Test files (`test_*`, `*_test.py`, `conftest.py`, `tests/` dirs) are excluded; new command `blackbox.generateCaseForSymbol`.
- New testable helpers in the UI module: `listDefs`, `isTestLikeFile`, `uncoveredDefs`, `buildCodeLenses`.

## [0.5.0] - 2026-12-05

### Added
- Old-vs-new diff replay: `python -m reelcase.blackbox.workbench diff <manifest> <old_root> <new_root>` (CLI) and `blackbox_replay_diff` (bridge) run the same manifest against two code roots; each case is classified CHANGED / UNCHANGED / FAILED comparing scrubbed return values and exception types (unified diff on change); SHA-256 drift tolerated by design; nonzero exit when behavior changed (playback-style refactor protection).
- pytest integration plugin `reelcase.pytest_plugin`: enable via `pytest_plugins = ["reelcase.pytest_plugin"]` or `-p reelcase.pytest_plugin`, collect with `--reelcase-manifest=<path>`; each manifest case becomes a `reelcase::<name>` pytest item with per-check failure details; entry expectations decide pass/fail.
- Selection-hint UX (v0.3.0 remainder): test files (`test_*.py`, `*_test.py`, `conftest.py`, `tests/` directories) and `_*` helper functions no longer trigger the generate-case hint; the prompt previews the proposed inputs from the function signature.

### Changed
- `package.json` version aligned to the changelog (0.1.0 → 0.5.0).
- CI installs pytest and runs the plugin test suite alongside unittest/Node/compat steps.

### Won't do (decision 2026-12-05)
- PyPI / online package publishing: won't do — CLI usage stays git-clone / bundled with the VSIX. / 不做 PyPI 等线上包发布；CLI 用法保持 git clone / 随 VSIX 内置。

## [0.4.0] - 2026-12-05

### Added
- Real-call recording (record-first): `reelcase.blackbox.recorder` captures a live function invocation — `record_once(module, symbol, args, kwargs)` or the `@record()` decorator (records the actual call, never re-invokes); JSON-safe serialization with honest degradation (`$repr` markers, base64 `$bytes` round-trip restored by the executor).
- Bridge command `blackbox_record_case` + VS Code command `Blackbox: Convert Recordings to Cases`: recordings (JSONL) are converted to manifest cases with SHA-256 ref registration, static `include_refs` detection, replay verification before write (no AI repair — recorded inputs are real data), manifest backup, and consumed-recordings bookkeeping (converted lines removed, unconvertible kept).
- Expectation policy from recordings: exception → `raises`; scalar → `return.equals`; complex object → `snapshot` (golden master).
- Golden master snapshot assertions: `expect.snapshot: true` stores a scrubbed baseline under `snapshots/<case>.snapshot.json` on first run (explicit "please review" note), diffs subsequent runs with unified diff in the failure detail; `{"refresh": true}` rebuilds the baseline.
- Noise masking scrubbers: manifest/entry/scenario `scrubbers` accept presets `timestamps`/`uuids` or custom `{pattern, replacement}` regexes; applied before snapshot compare (keys untouched, original values unchanged).
- Schema: `expect.snapshot`, `scrubbers` (scene + manifest validators accept and shape-check the new fields).
- GitHub Actions CI (from v0.3.0 scope): ubuntu+windows × Python 3.10/3.12 matrix running Python unittest, Node tests, compat verify, manifest validation, default replay, VSIX build; CI badge in README.

### Fixed
- `recorder.load_function` now temporarily adds the module's parent dir to `sys.path` so same-directory local imports resolve (mirrors the import_call backend).

## [0.3.0] - 2026-12-05

### Added
- Testing integration: failed cases attach `TestMessage.location` pointing at the case's `def` line; clicking a failed test jumps straight to the source.
- CodeLens over Python functions covered by the manifest: one-click single-case replay plus last result marker (play/check/x).
- Status bar item (`$(beaker) Reelcase runnable/total · last summary`) with markdown tooltip; click runs the whole manifest.
- Report Webview injects a banner: green "N/N passed" or red list of failed entries with `command:blackbox.openSource` links that reveal and select the source line.
- New command `blackbox.openSource`.

### Fixed
- Activation test mock extended for the new VS Code APIs (Range/Location/Selection/MarkdownString/CodeLens registration/status bar).

### Won't do (decision 2026-12-05)
- Online store publishing: VS Code Marketplace / Open VSX — won't do; distribution stays manual VSIX + GitHub Releases. / 不做线上应用市场发布：分发保持手工 VSIX + GitHub Release。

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
