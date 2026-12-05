# Reelcase

**AI-configurable unit test generator + black-box replay workbench for VS Code — zero npm dependencies.**

[中文说明（见下方）](#中文说明)

---

## English

Reelcase brings two things into VS Code:

1. **Agentic unit test generation loop** — right-click a `.py` file and Reelcase runs a full closed loop: AST static analysis → AI planning → test generation → static validation → **real pytest execution on your machine** → failure triage → self-healing retry. The generated tests are written next to your source and opened for review. It never weakens assertions to go green; suspected source bugs are reported as such.

2. **Generic black-box replay workbench** — describe test scenarios as JSON entries in a `workbench.json` manifest, then validate, replay them one-by-one or all at once, register SHA-256 fingerprints for out-of-framework source files, and read offline HTML reports. A testing tree is registered with the VS Code Testing API so results appear next to your normal tests.

Both features speak to any **OpenAI-compatible endpoint you configure** — a cloud provider (DeepSeek, Qwen, Kimi, OpenAI…), a local gateway, or a fully local engine such as Ollama or a local inference server. Your code and API keys never leave the endpoint you chose.

### Why not just use a hosted AI test generator?

Reelcase started as a clean-room reimplementation of the workflow popularized by KeelTest, with the cloud dependency removed:

| | Hosted original | Reelcase |
|---|---|---|
| AI backend | Hard-coded vendor endpoint, account + credits required | **Any OpenAI-compatible endpoint, your keys** |
| Source | Compiled JS, closed | Fully readable: JS extension + Python core |
| Dependencies | Network + account + credits | **Zero npm dependencies**, Python core is stdlib-only |
| Source code privacy | Full source POSTed to vendor cloud | You choose the endpoint (local model / intranet gateway / public cloud) |

### Install

```bash
code --install-extension reelcase-0.1.0.vsix
```

Requirements: VS Code ≥ 1.85, Python 3.8+ on PATH (or configured via `reelcase.pythonPath`), `pytest` installed in that interpreter.

### Usage

**1. Configure AI** — Command Palette → `Reelcase: Configure AI Backend`
- Pick a preset (DeepSeek / Qwen / Kimi / OpenAI / Ollama / custom), fill Base URL, API key and model. Planner / generator / triage models can be set separately.
- "Test connection" verifies the endpoint.
- Keys are stored locally in `~/.reelcase/config.json` with `0600` permissions and masked in the UI.
- Thinking-mode models: the built-in **Strata local-engine preset** sends `chat_template_kwargs.enable_thinking=false` so reasoning tokens don't swallow the response body.

**2. Generate unit tests** — right-click a `.py` file → `Reelcase: Generate Unit Tests`. Full logs in the `Reelcase` output channel.

**3. Generate a black-box Case for the selected method** — put the cursor on a Python method definition and Reelcase offers to append an `ast_function` entry to `workbench.json`, registering out-of-framework sources by SHA-256. Available as a prompt on selection and via right-click. Cases generated this way are drafts: methods with `self`/`cls` may need `deps` or an `import_call` entry, and realistic inputs, before they replay clean.

**4. Let AI generate Cases for a whole project** — Command Palette → `Blackbox: Generate Workbench with AI (current project)`. Reelcase scans the first workspace folder, statically filters out unsuitable candidates (nested functions, complex annotations, functions relying on non-literal module globals), then asks your configured AI to pick functions that replay safely and writes a project-local `workbench.json`. The active root switches to the project immediately and the Testing tree refreshes. The previous manifest is backed up automatically; a missing `framework_config.json` is restored from the bundled copy. Add `"preview": true` to the bridge command to list candidates without calling the AI.

**5. Black-box workbench commands**

| Command | Behavior |
|---|---|
| `Blackbox: Generate Workbench with AI` | AI-scans project source and generates a project-local `workbench.json` |
| `Blackbox: Validate Manifest` | Validate the manifest only |
| `Blackbox: Run All` / `Run This Entry` | Replay entries; output goes to the `Blackbox Workbench` channel |
| `Blackbox: Register Reference` | Register an out-of-framework source file by SHA-256 (no copy, no modification) |
| `Blackbox: Open Report` | Render `runs/<dir>/report.html` read-only in a Webview |
| `Blackbox: Refresh` | Reload manifest and reference fingerprints |

CLI equivalents (run from the extension root):

```bash
python -m reelcase.blackbox.cli --list
python -m reelcase.blackbox.cli --scenario ex_ast_function
python -m reelcase.blackbox.workbench validate
python -m reelcase.blackbox.workbench run
python -m reelcase.blackbox.verify_compat        # migration self-check
```

### Replay executor semantics (important)

- `ast_function` — reads a single source file only; safe for pure functions.
- `import_call` — executes module top-level code; can have side effects.
- `subprocess` — not constrained by the parent network guard; if network is explicitly forbidden it defaults to FAIL.
- The `http` field replays recorded VCR cassettes — it never hits real routes.
- Optional pytest/VCR adapter layers require `BLACKBOX_PYDEPS=<dir>`.

### Settings

| Setting | Default | Description |
|---|---|---|
| `reelcase.pythonPath` | `python3` | Python interpreter path |
| `reelcase.rounds` | `3` | Self-healing retry rounds |

### Project layout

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

### Testing

```bash
# Python regression (stdlib unittest)
PYTHONPATH=. python -m unittest discover -s test -p "test_*.py"

# Node unit tests
node --test test/blackbox-activation.test.js test/blackbox-ui.test.js

# Full integration (real VS Code process)
code --extensionDevelopmentPath=. --extensionTestsPath=test/extension.test.js
```

### License

[MIT](LICENSE)

---

## 中文说明

Reelcase 在 VS Code 里做两件事：

1. **Agentic 单元测试生成闭环**：右键 `.py` 文件，执行「AST 静态分析 → AI 规划 → 生成 → 静态校验 → 本机真实跑 pytest → 失败分诊 → 自愈重试」。生成成功写入源码旁的测试文件并自动打开；不弱化断言凑绿，疑似源码 Bug 会如实报告。

2. **通用黑盒回放工作台**：用 `workbench.json` 清单描述场景，逐条或全量回放，支持外部源码 SHA-256 引用登记与离线 HTML 报告；回放结果注册进 VS Code Testing 视图。

AI 后端完全自配：任何 OpenAI 兼容端点（DeepSeek / 通义 / Kimi / OpenAI）、本地网关或本地推理引擎（Ollama 等）均可。代码与密钥只发往你自己选定的端点。

### 安装

```bash
code --install-extension reelcase-0.1.0.vsix
```

要求：VS Code ≥ 1.85，Python 3.8+（或用 `reelcase.pythonPath` 指定），解释器内已装 pytest。

### 快速上手

1. **配置 AI**：命令面板 → `Reelcase: 配置 AI 后端`，选预设、填 Base URL / Key / 模型，点"测试连通"。密钥存本地 `~/.reelcase/config.json`（权限 0600，界面打码）。思考型模型建议用内置 **Strata 本地引擎预设**（自动带 `chat_template_kwargs.enable_thinking=false`）。
2. **生成单元测试**：右键 `.py` 文件 → `Reelcase: 生成单元测试`。
3. **为选中方法生成黑盒 Case**：光标放到方法定义上会弹提示；或右键 → `Reelcase: 为选中方法生成黑盒 Case`。生成的是草稿：含 `self/cls` 的方法可能需补 `deps` 或改 `import_call`，并补真实输入。
4. **AI 全项目生成**：命令面板 → `Blackbox: Generate Workbench with AI (当前项目)`。扫描第一个工作区文件夹，静态剔除嵌套函数 / 复杂注解 / 依赖非字面量全局量的函数，由 AI 挑选可安全回放的函数，生成项目本地 `workbench.json` 并立即切换活动根。
5. **黑盒工作台**：打开含 `workbench.json` 的工作区即自动激活，左侧出现 Blackbox Workbench 面板；命令见上方英文表格。

### 回放执行语义

- `ast_function` 只读单文件，适合纯函数；`import_call` 有模块顶层副作用；`subprocess` 不受父进程网络守卫约束（显式禁网默认 FAIL）；`http` 是 VCR cassette 录放，不打真实路由。可选 pytest/VCR 适配层需 `BLACKBOX_PYDEPS=<dir>`。

### Windows 注意事项

1. 默认解释器 `python3` 在 Windows 不存在，请在设置中指定完整路径，例如：
   `"reelcase.pythonPath": "C:\\...\\python.exe"`，或在 `.blackboxrc` 中设 `python`。
2. 请勿与旧扩展 `zerotouch-local.blackbox-workbench` 同时安装：两者的 `blackbox.*` 命令、视图与 Testing 控制器 ID 完全冲突。请卸载旧版后重载窗口。

### 测试

```bash
PYTHONPATH=. python -m unittest discover -s test -p "test_*.py"
node --test test/blackbox-activation.test.js test/blackbox-ui.test.js
code --extensionDevelopmentPath=. --extensionTestsPath=test/extension.test.js
```

### 许可证

[MIT](LICENSE)
