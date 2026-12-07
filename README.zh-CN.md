# Reelcase

[![CI](https://github.com/176516424/Reelcase/actions/workflows/ci.yml/badge.svg)](https://github.com/176516424/Reelcase/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**AI 可配置的单元测试生成器 + 黑盒回放工作台（VS Code 扩展）——零 npm 依赖。**

[English README](README.md) · [更新日志](CHANGELOG.md)

---


## 新版本核心能力（v0.22 – v0.28.0）

- **单点断点调试（`workbench debug` / `blackbox.debugEntry`）**：零写盘、禁超时、主线程执行，直接复用 VS Code 已安装的 `ms-python.debugpy` / `ms-python.python` 命中断点（支持顶层函数、类方法、`async def` 与 `extends` 变体）。调试入口默认带 `--stop-on-call`，会话会在目标函数前暂停，不再一闪而过（v0.24.3）；多根工作区路径按盘符大小写归一化匹配，`startDebugging` 失败会明确告警（v0.24.2）。
- **零依赖内存 AST 变异自检（`workbench mutate` / `blackbox.mutateCheck`）**：纯标准库内存变异验证断言判别力，存活变异体以行尾幽灵字标出并支持悬停一键触发 **AI 精修（`blackbox.refineCase`）**。
- **Git Diff 增量定位与离线边界变体（`workbench diff-targets` / `workbench boundary`）**：聚焦 PR 变更函数识别覆盖缺口；无需 AI 也能按类型注解自动推导、实跑验证并写入 `extends` 边界变体。
- **本地 SQLite 回放历史与 Flaky 监控（`workbench run --repeat N` / `workbench history` / `workbench flaky`）**：零第三方依赖记录回放历史，同源码 SHA 下自动检出偶发失败用例，配合 `workbench run --classify` 输出语义退出码。
- **手动 AI 创建与零 AI 首跑增强（`blackbox.aiCreateCase`）**：支持带业务场景描述直接由 AI 创建并验证 Case；静态推导 `self.lock/retries/cfg` 属性与默认参数让常规类方法零 AI 首跑即绿。
- **原生 VS Code 深度集成**：`workbench.json` / `refs.json` JSON Schema 自动补全与校验、失败 `TestMessage.diff` Peek 对比、原生 `TestCoverage` 行级绿/红覆盖率、资源管理器 `Flaky/存活变异/漂移` 文件角标、`viewsWelcome` 空状态引导、`walkthroughs` 入门卡与 `blackbox.quickMenu` 快捷中枢。
- **逐步操作审计日志（v0.24.4）**：每次命令操作记一行结构化 JSON 到工作区 `.reelcase/audit.jsonl`（含 ISO 时间戳、操作名、脱敏参数摘要、耗时、结果），并同步到 `Blackbox Workbench` 输出通道。用于按真实时序复盘「点了没反应」这类问题，无需手工插桩。
- **零门槛体检（v0.26.0）**：`blackbox.quickOnboard` 无需 AI Key 即可扫描公开 Python 函数、补齐示例入参并回放验证，清单默认写入 `.reelcase/workbench.json`，不污染项目根目录；同时自动发现已有的隐藏清单。
- **原生可视化总览（v0.26.0）**：`blackbox.openDashboard` 一屏展示 5 项健康度 KPI、纯 SVG 回放趋势、Git Diff 覆盖缺口（带一键生成按钮）与近期脱敏审计记录，零 npm 依赖。
- **主流业务框架兼容（v0.26.0）**：纯标准库语义桩与入参适配，覆盖 FastAPI `Request`/`Depends`、Pydantic `BaseModel`/`dataclass`、SQLAlchemy/Django 链式查询与 Redis，显著提升复杂 Service 首跑绿率。
- **离线授权与 Open-Core 分层（v0.28.0）**：纯标准库 HMAC-SHA256 `REELCASE1.*` 令牌，支持 `python -m reelcase.licensing issue / verify`、`REELCASE_LICENSE_KEY` / `~/.reelcase/license.json`、`blackbox.licenseStatus` / `blackbox.activateLicense` 与 Dashboard 实时授权徽章。**v0.28.0 全开放：不需要密码、不需要密钥、也不要求激活授权，Community 状态下所有功能均可使用。** 授权信息仅用于状态展示，`check_entitlement()` 不会拦截任何特性。


Reelcase 在 VS Code 里做两件事：

1. **Agentic 单元测试生成闭环**：右键 `.py` 文件，执行「AST 静态分析 → AI 规划 → 生成 → 静态校验 → 本机真实跑 pytest → 失败分诊 → 自愈重试」。生成成功写入源码旁的测试文件并自动打开；不弱化断言凑绿，疑似源码 Bug 会如实报告。

2. **通用黑盒回放工作台**：用 `workbench.json` 清单描述场景，逐条或全量回放，支持外部源码 SHA-256 引用登记与离线 HTML 报告；回放结果注册进 VS Code Testing 视图。

AI 后端完全自配：任何 OpenAI 兼容端点（DeepSeek / 通义 / Kimi / OpenAI）、本地网关或本地推理引擎（Ollama 等）均可。代码与密钥只发往你自己选定的端点。

## 安装

从 [GitHub Releases](https://github.com/176516424/Reelcase/releases) 下载对应版本的 `reelcase-<version>.vsix`（最新维护版 v0.24.4，见 [CHANGELOG.md](CHANGELOG.md)），然后：

```bash
code --install-extension reelcase-<version>.vsix
```

要求：VS Code ≥ 1.85，Python 3.10+（或用 `reelcase.pythonPath` 指定），解释器内已装 pytest。

## 快速上手

1. **配置 AI**：两种方式任选其一（v0.10.0 起）：
   - **插件设置页**（快速通道）：设置 → Reelcase → 填 `reelcase.ai.baseUrl` + `reelcase.ai.model`（+ 可选 `apiKey` / `plannerModel`），填好即用。
   - **配置面板**（多配置档）：命令面板 → `Reelcase: 配置 AI 后端`，选预设、填 Base URL / Key / 模型，点"测试连通"。密钥存本地 `~/.reelcase/config.json`（权限 0600，界面打码）。思考型模型建议用内置 **Strata 本地引擎预设**（自动带 `chat_template_kwargs.enable_thinking=false`）。
   - 两者同时配置时**面板配置档优先**，设置只在没有生效配置档时兜底。
2. **生成单元测试**：右键 `.py` 文件 → `Reelcase: 生成单元测试`。
3. **为选中方法生成黑盒 Case**：光标放到方法定义上会弹提示；或右键 → `Reelcase: 为选中方法生成黑盒 Case`。生成的是草稿：含 `self/cls` 的方法可能需补 `deps` 或改 `import_call`，并补真实输入。
4. **AI 全项目生成**：命令面板 → `Blackbox: Generate Workbench with AI (当前项目)`。扫描第一个工作区文件夹，静态剔除嵌套函数 / 复杂注解 / 依赖非字面量全局量的函数，由 AI 挑选可安全回放的函数，生成项目本地 `workbench.json` 并立即切换活动根。
5. **AI 深度联动（v0.11.0）**：三层自愈闭环的最后一块——
   - `Blackbox: AI Heal Case Stub (Mock 自愈)`：Case 因替身语义失败（TypeError/AttributeError）时，真实报错回喂 AI 重写 `blackbox_stubs/` 替身文件（自动备份），逐轮重放直到绿；Testing 树条目右键也有内联按钮。
   - `Blackbox: AI Analyze Drifted Cases (漂移智能分析)`：源码漂移后 AI 判定行为是否真变更（behavior-changed/same/uncertain）并建议 regenerate/resync/re-record。
   - `Blackbox: AI Triage Failed Cases (失败一键分诊)`：Run All 失败后一键把失败明细交 AI 归类根因（env/input/stub/assertion/code-bug/timeout）并给可执行建议。

6. **Case 维护闭环（v0.12.0）**：失败分诊之后，改 Case 本身不再手改 JSON——
   - `Blackbox: Re-bless Current Output (采纳实际输出)`：断言过期（行为对、期望旧）时一键把本次实际返回值写为 `expect.return.equals`、重建 snapshot 基线；回放异常/超时或仅 logs 断言失败时拒绝采纳并说明。写盘前自动备份（`.bak-bless-<时间戳>`）且先复跑验证。
   - `Blackbox: AI Edit Case in Natural Language (自然语言改 Case)`：对任意 Case 用中文下指令（"把 clock 返回改成 2026-01-01"、"加一个超时变体"、"给 inputs 加 None 边界"），AI 返回原地修改或 `extends` 变体；**回放验证通过才落盘**（先备份），AI 改坏时清单保持原样，多轮自动带失败原因重试（默认 2 轮上限 3）。

7. **VS Code 原生体验（v0.13.0）**：失败从"输出面板文字"升级为编辑器一等公民——
   - **Problems 诊断**：回放失败的断言注册为标准诊断（失败行红波浪线、Problems 面板跨文件汇总、F8 逐个跳转），每次回放后重设，始终反映最近一次结果。
   - **灯泡 Quick Fix**：光标放失败行，灯泡直接给「采纳实际输出 / AI 修桩 / AI 编辑 Case / AI 分诊全部失败项」，不用再翻命令面板。
   - **原生快照对比**：`Blackbox: Show Snapshot Diff (快照基线对比)`——只读回放一次，把快照基线与清洗后的实际输出用 `vscode.diff` 原生左右分栏打开；无快照断言/回放异常/输出一致时直接说明。

8. **真实调用录制**：不猜输入，直接录真实调用并转为已验证的 Case：

```python
from reelcase.blackbox.recorder import record_once
record_once("src/main.py", "_env_int", args=("TEST_PORT",), kwargs={"default": 8443})
```

或在函数上临时加 `@record()` 装饰器跑一次真实流程。然后命令面板 → `Blackbox: Convert Recordings to Cases (当前项目)`：自动登记 SHA256 引用、静态补 `include_refs`、写盘前逐条回放验证——录制输入是真实数据，不做 AI 修复。断言按录制结果自动选择：异常 → `raises`；标量 → `return.equals`；复杂对象 → `snapshot` 金母版。

9. **金母版快照与噪声掩码**：`expect.snapshot: true` 首跑在 `snapshots/<case>.snapshot.json` 建基线，后续运行整体 diff（不一致时输出 unified diff；`{"refresh": true}` 重建基线）。`scrubbers` 在比对前替换易变值：清单/条目级 `"scrubbers": ["timestamps", "uuids"]` 预设或自定义 `{"pattern": "...", "replacement": "[X]"}` 正则。

10. **新旧代码对比回放**：同一份清单分别对两个代码版本回放，报告行为差异（playback 式重构保护）：CLI `python -m reelcase.blackbox.workbench diff <清单> <旧根> <新根>`，或 bridge 命令 `blackbox_replay_diff`。每条 Case 判定 CHANGED（清洗后的返回值或异常类型不同，附 unified diff）/ UNCHANGED / FAILED；有任何差异即非零退出。SHA256 漂移显式放行——这正是重构保护的使用方式。

11. **pytest 集成**：清单 Case 直接变成 pytest 测试项。在项目 `conftest.py` 写 `pytest_plugins = ["reelcase.pytest_plugin"]`，然后 `pytest --reelcase-manifest=workbench.json`。每条 Case 是 `reelcase::<name>`，失败输出逐条断言明细；条目无 expect 时仅做冒烟回放。

12. **更聪明的选中提示**：只有真实源码文件里的公开函数才弹生成提示——测试文件（`test_*.py`、`*_test.py`、`conftest.py`、`tests/` 目录）与 `_*` 辅助函数不再打扰，提示里还会按函数签名展示拟生成的输入。

13. **一键生成 CodeLens**：未被清单覆盖的公开函数，`def` 行上方常驻 `$(add) Reelcase: 生成 Case <名>`（已覆盖函数则显示回放透镜）。点一下即走完整闭环：AI 草稿 → 静态补 `include_refs` → 自愈回放验证 → 写入清单。测试文件不显示。

14. **回放覆盖率闭环（v0.7.0）**：`Blackbox: Run Replay Coverage` 在标准库 `sys.settrace` 下回放清单（零第三方依赖），逐 Case 统计目标函数行覆盖，回放透镜显示 `· N%`、tooltip 带覆盖明细；场景/子进程后端诚实跳过（进程内 tracing 够不着）。

15. **Case diffing 源码变更联动（v0.7.0）**：每条 Case 创建时登记 `source_sha256`。漂移逐条分类（ok / drifted / no-baseline / missing），Testing 树对漂移 Case 标注 `⚠ source changed`，`Blackbox: Resync Drifted Cases` 一键重登记基线（自动备份清单）——清单永远说得出每条 Case 是对着哪个版本的源码生成的。

16. **容错录制（v0.7.0）**：目标模块顶层第三方 import 缺失（flask 等）时，`record_once(..., tolerant=True)` 用 PEP 562 桩模块顶住，真实调用照常录制；桩名单随录制写入清单条目（`stub_imports`），回放侧预装同一批桩，录制与回放行为一致。桩是显式声明的替身，绝不冒充真实依赖。

17. **生成自愈闭环（v0.2.0）**：AI 起草后逐条进程内回放，失败 Case 连同真实报错（异常、断言明细、stderr 尾部）回喂 AI 修复，最多 `healRounds` 轮（默认 2，bridge 命令传 `"healRounds": N`；`0` 表示只验证不修复）。`NameError` 失败自动补 `include_refs`，不消耗 AI 轮次。自愈结束仍失败的 Case 会被放弃，写盘清单只含回放通过的 Case，bridge 响应带逐 Case 的 `heal` 汇总。`Blackbox: 为选中方法生成黑盒 Case` 的单条草稿也会在函数引用模块级符号时自动补 `include_refs`。
18. **黑盒工作台**：打开含 `workbench.json` 的工作区即自动激活，左侧出现 Blackbox Workbench 面板。常用命令：`Blackbox: Run All`、`Blackbox: Validate Manifest`、`Blackbox: Run Replay Coverage`、`Blackbox: AI Triage Failed Cases (失败一键分诊)`、`Blackbox: AI Edit Case in Natural Language (自然语言改 Case)`、`Blackbox: Show Snapshot Diff (快照基线对比)`；完整命令与设置表见[英文版 README](README.md) 的 Commands / Settings 两节。

**稳定性说明（v0.14.0）：** 只读回放（含快照预览/对比）不改金母版基线，只有显式 refresh 才重建；超时会先拆掉隔离上下文再出结果；在 Testing 视图取消回放会把测试项标为错误、丢弃迟到结果并复位 `blackbox.running`（bridge 子进程 kill 由 bridge 侧配合）。

## 常用 CLI 子命令（v0.22 – v0.24）

```bash
python -m reelcase.blackbox.workbench validate workbench.json
python -m reelcase.blackbox.workbench run workbench.json --repeat 3 --classify
python -m reelcase.blackbox.workbench debug workbench.json --case <case_name>
python -m reelcase.blackbox.workbench mutate workbench.json --case <case_name>
python -m reelcase.blackbox.workbench diff-targets workbench.json --base HEAD~1
python -m reelcase.blackbox.workbench boundary workbench.json --case <case_name> --apply
python -m reelcase.blackbox.workbench history --limit 20
python -m reelcase.blackbox.workbench flaky
```

## CI 稳定回放与归因（v0.18 – v0.22）

CI 从 Reelcase 仓库加载 CLI 时，使用 `--root` 将 `workbench.json`、`refs.json`、目标源码、配置与相对报告路径锚定到**被测项目**。默认文本输出保持兼容；`--format json` 输出稳定的 `workbench-run-v1` JSON 契约，`--format junit` 输出每条入口对应一个 testcase 的 JUnit XML；`--output` 原子写入报告。全部入口通过才返回 0；断言失败或单条入口执行异常均返回 1。附加 `--classify` 可输出结构化归因与语义退出码（`0` 通过、`2` 环境错误、`3` 工具错误、`4` 用例差异）。

CI 推荐加 `--no-snapshot-write`：缺失的金母版或 manifest 中显式 `refresh` 都会失败并说明原因，但不会新建或覆盖 snapshot。回放无需 AI 密钥；如果目标代码依赖项目包，请在 workflow 中先安装项目自身依赖。可直接复制 [`examples/ci/reelcase-replay.yml`](examples/ci/reelcase-replay.yml)，正式使用时建议把 Reelcase checkout 固定到发布 tag。

```bash
PYTHONPATH=/path/to/Reelcase python -m reelcase.blackbox.workbench validate workbench.json --root "$GITHUB_WORKSPACE"
PYTHONPATH=/path/to/Reelcase python -m reelcase.blackbox.workbench run workbench.json \
  --root "$GITHUB_WORKSPACE" --format junit --output test-results/reelcase.xml \
  --no-snapshot-write
```

JSON 顶层字段：`schema_version`、`manifest`、`snapshot_writes_enabled`、`summary`（`total`、`passed`、`failed`）、`duration_seconds`、`results`。每个 result 固定包含 `name`、`status`、`passed`、`duration_seconds`、`run_dir`、`checks`、`ref_check`、`exception`、`error`。

## 回放执行语义

- `ast_function` 只读单文件，适合纯函数；`import_call` 有模块顶层副作用；`subprocess` 不受父进程网络守卫约束（显式禁网默认 FAIL）；`http` 是 VCR cassette 录放，不打真实路由。可选 pytest/VCR 适配层需 `BLACKBOX_PYDEPS=<dir>`。

## Windows 注意事项

1. `reelcase.pythonPath` 默认为空即自动探测（Windows 依次 `python` → `py` → `python3`，其它平台 `python3` → `python`），通常无需手写路径；探测失败时再指定完整路径，例如：
   `"reelcase.pythonPath": "C:\\...\\python.exe"`，或在 `.blackboxrc` 中设 `python`。
2. 请勿与旧扩展 `zerotouch-local.blackbox-workbench` 同时安装：两者的 `blackbox.*` 命令、视图与 Testing 控制器 ID 完全冲突。请卸载旧版后重载窗口。

## 测试

```bash
bash scripts/test.sh
```

该脚本一键运行 Python unittest、Node tests、compatibility verify、默认清单及外部模板校验、默认工作台回放和 VSIX 构建；检测到可用的 VS Code 直接 Electron 程序及显示环境（`DISPLAY`、`xvfb-run` 或 `Xvfb`）时，还会对刚构建的 VSIX（解压到隔离扩展目录）运行真实集成测试。集成测试使用临时工作区、`HOME`、VS Code profile 和结果目录，并启动仅监听 localhost 的本地 mock AI，不会访问外部 AI 服务，也不向真实 HOME 写配置。脚本使用 Electron 可执行文件而非 `code` CLI wrapper；可通过 `VS_CODE_BIN=/path/to/direct/electron-binary` 指定。缺少 VS Code/显示环境时会明确提示跳过；`REQUIRE_VSCODE_INTEGRATION=1` 可要求缺失时失败，`SKIP_VSCODE_INTEGRATION=1` 可显式跳过。集成结束后脚本会解析结果 JSON，任一 failed 都会令脚本失败。无需安装 npm 包。

真实外部项目可从 `workbench.glb-project.template.json`（GLB 项目用例模板）开始：先将所有占位路径替换为项目中确实存在的路径，再重新登记所选外部源码，使项目自己的 `refs.json` 写入当前 SHA-256 指纹。使用 `examples/upgrader_exec_fakes.py` 的用例还需在启动 VS Code 前设置 `REELCASE_UPGRADER_PATH` 指向同一个 `upgrader.py`。该模板仅供起步，未替换的占位路径或未更新的 refs 会导致校验/回放失败。

## 可复现基准与产品展示

- **零 AI 离线实测基准**：运行 `PYTHONPATH=. python3 benchmarks/run_bench.py` 可一键复现——FastAPI/Pydantic/SQLAlchemy 服务首跑 **100.0%**，综合零 AI 首跑通过率 **83.3%**，边界变体使变异击杀率由 45.6% 提升至 51.0%；回放耗时随机器波动，实测快照见 [`benchmarks/REPORT.md`](benchmarks/REPORT.md)。
- **产品落地页与 60 秒演示脚本**：[`docs/index.html`](docs/index.html)（可直接开启 GitHub Pages）与 [`docs/demo-script.md`](docs/demo-script.md)。

## 许可证

[MIT](LICENSE)

## 路线图

发布计划见 [ROADMAP.md](ROADMAP.md)，各版本变更见 [CHANGELOG.md](CHANGELOG.md)，提 PR 前请先读 [CONTRIBUTING.md](CONTRIBUTING.md)。
