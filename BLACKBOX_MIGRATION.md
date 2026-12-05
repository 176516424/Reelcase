# 通用黑盒回放功能迁移说明

来源：`G:\code\Zero Touch\09_通用黑盒回放框架`
目标：`G:\code\Zero Touch\reelcase-vscode`

## 一、迁移清单

| 来源 | 目标 | 适配点 |
|---|---|---|
| `blackbox.py` | `reelcase/blackbox/cli.py` | 平铺 import 改包内相对 import；CLI 入口改为 `python -m reelcase.blackbox.cli` |
| `harness.py`、`scene_loader.py`、`executors.py`、`deps.py`、`assertions.py`、`log_capture.py`、`net_guard.py`、`report_builder.py`、`snapshot_gen.py`、`quickrun.py`、`workbench.py`、`vcr_backend.py` | `reelcase/blackbox/` 同名模块 | `ROOT` 统一由 `paths.py` 提供；bridge 每次请求先按工作区根 `set_root()`，原路径契约不变 |
| `maintain.py` | `reelcase/blackbox/maintain.py` | 核心清单改为新文件布局；自检入口改为 `-m reelcase.blackbox.verify_compat` |
| `verify_framework.py` | `reelcase/blackbox/verify_compat.py` | 原脚本硬编码平铺目录与 26 项文件清单，改为 11 项迁移行为自检（场景/三后端/替身/守卫/脱敏/报告/工作台/quickrun） |
| `conftest.py`、`run_pytest.py`、`test_scenarios.py`、`pytest_quick.py`、`test_quick_entry.py` | `reelcase/blackbox/adapters/` | 可选层，仅在显式设置 `BLACKBOX_PYDEPS` 时启用 |
| `framework_config.json`、`workbench.json`、`refs.json`、`templates/`、`examples/`、`examples_external/`、`cassettes/` | 扩展根目录同名文件 | 原样迁移，保留场景与指纹数据 |
| `vscode-extension/src/*.ts`（命令、两棵树、Testing API、报告 Webview、`.blackboxrc`、脱敏输出） | `blackbox-ui.js` + `package.json` 贡献点 + `schemas/` + `media/blackbox.svg` | TypeScript 改为纯 JS（保持零 npm 依赖）；Python 子进程入口从直接 spawn `workbench.py` 改为 `bridge.py` 的 `blackbox_*` JSON 命令 |

## 二、入口与交互

- Node 侧仍通过 `bridge.py` 单一 JSON 协议：`ping / config_* / analyze / generate / demo` 之外新增
  `blackbox_list / blackbox_run / blackbox_validate / blackbox_refs_status / blackbox_register_ref /
  blackbox_run_workbench / blackbox_snapshot`。
- `workbench.py` 的 stdout 仍是唯一进度契约：`[PASS]/[FAIL] name  run_dir=...`、缩进检查行、`ref_check:`、`汇总: x/y 通过`。
  UI 只解析，不改写、不生成新报告格式。
- 命令 ID 保持原插件口径：`blackbox.validateManifest / runAll / runEntry / runEntryByIndex /
  registerRef / openReport / refresh`；Testing controller id 仍为 `blackboxWorkbench`。
- 引用四态（`ok / mismatch / missing / unregistered`）、单次覆盖 QuickPick、
  `options.allow_sha256_mismatch` 语义、报告只读 Webview 均保持不变。

## 三、行为边界（未改动）

1. 核心引擎零第三方依赖；pytest/VCR 仅可选层。
2. `ast_function` 只抽单文件（`include_refs` 仅同文件闭包）；跨文件依赖需 fakes 且命中 `factory_allowlist`。
3. `network.mode=block` 只 patch 进程内 `socket.connect`；子进程后端不受父进程隔离，显式禁网默认 FAIL。
4. `http` 字段是 cassette 录放机制，非打真实 Flask 路由。
5. 所有产物经 `Redactor` 脱敏；输出通道侧另有 `redactOutput` 单一出口。
6. `.blackboxrc` 只读，单文件名白名单，非法整份回退并告警。

## 四、有意适配（与来源的差异）

| 项 | 来源 | 迁移后 | 原因 |
|---|---|---|---|
| Python 核心目录 | 框架根平铺 | `reelcase/blackbox/` 包 | 融入 reelcase-vscode 现有 Python 结构 |
| 根路径 | `Path(__file__).parent` | `paths.ROOT`，bridge 按工作区根设定 | 核心不再与清单同目录 |
| UI 语言/构建 | TypeScript + `tsc` + npm | 纯 JS，`main: ./extension.js`，无构建步骤 | 目标扩展零 npm 依赖 |
| 解释器 | `.blackboxrc.python`（默认 `python`） | `.blackboxrc.python` 优先，否则 `reelcase.pythonPath`（默认 `python3`） | 与 Reelcase 共用 bridge 启动方式 |
| 自检 | `verify_framework.py`（26 项，依赖平铺布局） | `verify_compat.py`（11 项迁移行为） | 原脚本按平铺文件名与目录硬编码，无法直接复用 |
| 打包 | `npx @vscode/vsce package` | `python build_vsix.py` 零依赖 VSIX | 目标现有打包方式 |

未迁移到核心的部分：原 `ui/`（Web 界面）与 `verify_framework.py` 的平铺布局自检；前者为早期参考实现，后者由 `verify_compat.py` + `test/test_blackbox_core.py` 覆盖迁移后的等价行为。

## 五、验证

```bash
cd G:/code/Zero Touch/reelcase-vscode
python -m reelcase.blackbox.verify_compat      # 11/11
python -m unittest test.test_blackbox_core      # 核心回归
node --test test/blackbox-ui.test.js            # UI 纯 Node 单测
node --test test/blackbox-activation.test.js    # mock VS Code 激活测试
python build_vsix.py                            # 打包并核对文件清单
```

## 六、多 CodeBuddy Review 与修复记录（2026-12-05）

三个独立 reviewer（扩展层 / Python 层 / 打包与文档层）并行只读审查，共报 9 项缺陷（P0 0 / P1 4 / P2 5），逐条复核后全部修复：

| 级别 | 缺陷 | 修复位置与方式 |
|---|---|---|
| P1 | Testing Run Profile 调用 `execute` 参数整体错位，Testing 视图运行不执行条目 | `blackbox-ui.js`：改为 `execute(items, request, token)` 三参调用 |
| P1 | `.blackboxrc.python` 显式设为默认值 `python` 时被误判为未配置 | `loadConfig` 返回 `explicit.python`，`effectivePython()` 依据"是否显式"而非"是否等于默认值" |
| P1 | `python -m reelcase.blackbox.cli --verify` 调用未定义的 `verify_framework.main()` | `cli.py` 改为 `verify_compat.main()` |
| P1 | 工作区根缺 `framework_config.json` 时所有黑盒入口在 `try` 外崩溃 | `harness.load_config` 与 `deps.DepRegistry` 统一走 `paths.config_path()` 随包回退 |
| P2 | 多根工作区下解释器固定读第一个 folder，与 `findRoot()` 选中的框架根不一致 | 解释器解析集中到 `activateBlackbox`，`extension.js` 只透传 `pythonPath` 兜底 |
| P2 | `--all` 全部场景被跳过时 `all([])` 为真，CI 误判成功 | `cli.py` 改为 `return 0 if results and all(results) else 1` |
| P2 | 扩展集成测试结果文件硬编码 `/tmp`，Windows 写入失败且静默通过 | 改用 `os.tmpdir()`，写入失败置 `process.exitCode = 1` |
| P2 | `build_vsix.py` 硬编码版本 0.1.0，包名与 manifest 不随 `package.json` 变化 | 从 `package.json` 读取 name/version 生成输出名与 `extension.vsixmanifest` |
| P2 | README 引用不存在的截图和 POSIX `/tmp` 证据路径 | 改为"截图未随源码归档"与 `%TEMP%` 说明 |

新增回归覆盖：UI 单测 8/8（含显式解释器标志）、激活测试 4/4（含 Run Profile 参数传递）、Python 测试 4/4（含 `--verify`、配置回退、全跳过失败）。

## 七、安装后真实 GUI 复验（2026-12-05）

在用户本机 VS Code 1.120.0 中安装 VSIX 后，以 `glb-blackbox.code-workspace` 打开 GLB 项目 + 09 框架双根工作区，发现并修复 1 项仅在真实 GUI 暴露的缺陷：

| 级别 | 缺陷 | 修复 |
|---|---|---|
| P1 | `refreshTesting()` 把清单中的相对路径字符串直接传给 `createTestItem` 的 Uri 参数，抛 `UriError: Scheme contains illegal characters`（`examples/sample_target.py`，len 25、index 8 为 `/`），导致两棵树为空 | `blackbox-ui.js`：相对路径先按 `root` 解析成绝对路径，再统一 `vscode.Uri.file(...)` |

同时确认两项环境前置条件（非插件缺陷，已写入 README）：

- Windows 默认无 `python3`，需在用户设置指定 `reelcase.pythonPath` 或在 `.blackboxrc` 中设置 `python`。
- 旧扩展 `zerotouch-local.blackbox-workbench` 与新插件的命令 / 视图 / `blackboxWorkbench` 控制器 ID 完全冲突，旧扩展会激活失败；应卸载旧版。

复验结果：面板输出 `Workbench loaded: 11 entries, 2 refs`、`Auto-detected: 11 entrie(s), 11 runnable`；bridge 全量回放 `汇总: 11/11 通过`；Node 单测 12/12 通过；VSIX 已重建（85 文件）并同步到本机安装目录。

## 八、AI 按项目生成工作台 Case（2026-12-05）

新增 `blackbox_generate_workbench` 桥接命令与 `Blackbox: Generate Workbench with AI (当前项目)` 扩展命令，解决"每个项目都要手工维护 workbench.json / 误用外部框架清单"的问题：

| 环节 | 实现 |
|---|---|
| 候选筛选 | 扫描第一个工作区文件夹的 `.py`（跳过虚拟环境/构建/缓存目录）；只保留顶层函数、JSON 可表达的参数注解、且只引用内置名 / 字面量常量 / import / 同文件顶层定义 |
| AI 规划 | 用 active profile（本机为 Strata `qwen3.8-flash-next-q2_0`）从候选中挑选无副作用函数，产出 `ast_function` 草稿；Strata 透传 `chat_template_kwargs.enable_thinking=false` |
| 护栏 | 必填参数补样例值；keyword-only 参数不进 `input_order`；`include_refs: true` 带上同文件闭包；`return.type` 仅在源码返回注解与 AI 一致时保留；旧清单自动备份；缺 `framework_config.json` 时从插件内置副本补齐 |
| 即时切换 | `blackbox-ui.js` 的活动根改为可变状态，生成后直接切到项目根并重跑 precheck / refresh，无需重载窗口 |

GLB 项目实测：扫描 11 个 Python 文件 → 筛出 13 个安全候选（剔除 101 个嵌套 / 4 个复杂注解 / 12 个依赖非字面量全局量）→ AI 生成 6 个 Case → 全量回放 `汇总: 6/6 通过`。生成物为项目根 `workbench.json`，不再引用 09 框架目录。

新增测试：`test_ai_generates_project_workbench`（Python，模拟 AI 校验生成与校验链路）；扩展命令注册清单同步更新。Python 5/5、Node 激活 5/5、UI 8/8 通过。
