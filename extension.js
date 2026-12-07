/**
 * Reelcase VS Code 扩展主入口。
 * 纯 Node 标准库，零 npm 依赖。通过 bridge.py 调用 Python 核心。
 */
const vscode = require('vscode');
const path = require('path');
const fs = require('fs');
const { spawn, spawnSync } = require('child_process');
const blackboxUI = require('./blackbox-ui');
const { createAuditLogger } = require('./ui/audit');

let outputChannel;
let statusBarItem;
let currentPanel = null;
const promptedCaseFunctions = new Set();
let casePromptDisabled = false;

const EXT_ROOT = __dirname;
const BRIDGE = path.join(EXT_ROOT, 'bridge.py');

function log(line) {
  const ts = new Date().toLocaleTimeString('zh-CN', { hour12: false });
  outputChannel.appendLine(`[${ts}] ${line}`);
}

/**
 * 解析 Python 解释器：显式配置优先；未配置时按平台探测候选命令，
 * 用 spawnSync 实际跑 `python -c "print(1)"` 验证可用（Windows 上
 * `python3` 通常不存在——v0.7.0 默认 python3 导致开箱 ENOENT，0.7.1 修复）。
 */
function pythonPath() {
  const configured = vscode.workspace.getConfiguration('reelcase').get('pythonPath', '');
  if (configured) {
    // 显式配置也必须能真正启动 Python，否则回退到候选列表，避免开箱 ENOENT。
    try {
      const probe = spawnSync(configured, ['-c', 'print(1)'], { timeout: 5000, encoding: 'utf8' });
      if (probe.status === 0) return configured;
    } catch (err) {
      // 探测失败（ENOENT 等）继续走候选列表
    }
  }
  const candidates = process.platform === 'win32' ? ['python', 'py', 'python3'] : ['python3', 'python'];
  for (const candidate of candidates) {
    try {
      const probe = spawnSync(candidate, ['-c', 'print(1)'], { timeout: 5000, encoding: 'utf8' });
      if (probe.status === 0) return candidate;
    } catch (err) {
      // 探测失败（ENOENT 等）继续试下一个候选
    }
  }
  return candidates[0];
}

/** Blackbox 解释器统一由 blackbox-ui.js 基于 findRoot() 选中的同一份 .blackboxrc 解析。 */

/**
 * 读取插件设置里的 AI 快速通道（v0.10.0）：reelcase.ai.baseUrl / model /
 * apiKey / plannerModel。全部为空返回 null——此时 bridge 使用「Reelcase:
 * 配置 AI 后端」面板维护的配置档（配置档优先，设置只是兜底）。
 */
function aiSettings() {
  try {
    const c = vscode.workspace.getConfiguration('reelcase');
    const out = {};
    const mapping = [
      ['ai.baseUrl', 'base_url'],
      ['ai.model', 'model'],
      ['ai.apiKey', 'api_key'],
      ['ai.plannerModel', 'planner_model'],
    ];
    for (const [key, field] of mapping) {
      const v = c.get(key, '');
      if (v) out[field] = String(v);
    }
    return Object.keys(out).length ? out : null;
  } catch (err) {
    return null; // mock 环境或设置读取失败时不影响原有链路
  }
}

/**
 * 从可能被业务 print 污染的 stdout 中解析 bridge 响应。
 * 从末尾向前找以 { 开头的可解析行，容忍 daemon 线程残留输出。
 */
function parseBridgeResponse(stdout) {
  const lines = String(stdout || '').split(/\r?\n/);
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i].trim();
    if (!line.startsWith('{')) continue;
    try {
      const parsed = JSON.parse(line);
      if (parsed && typeof parsed === 'object' && Object.prototype.hasOwnProperty.call(parsed, 'ok')) {
        return parsed;
      }
    } catch (_) {
      // 业务 print 噪音或半截行，继续向前找。
    }
  }
  return null;
}

/**
 * 调用 bridge.py。req 为命令对象；onProgress 接收 stderr 进度行。
 * 返回 Promise，resolve 为 data，reject 为 Error。
 */
function callBridge(req, onProgress, interpreter) {
  return new Promise((resolve, reject) => {
    // AI 设置兜底注入（v0.10.0）：所有消费 AI 的 bridge 命令统一在此带上
    // ai_settings；bridge 侧仅在无生效配置档时才使用（配置档优先）。
    const ai = aiSettings();
    if (ai && !req.ai_settings) req.ai_settings = ai;
    const py = interpreter || pythonPath();
    const child = spawn(py, [BRIDGE], {
      cwd: EXT_ROOT,
      // 强制 UTF-8 管道编码：Windows 中文系统 ACP=936，Python 默认用 GBK 写
      // stdout/stderr，Node 按 UTF-8 解码会把引擎进度日志（含中文）变乱码、
      // 含中文的最终 JSON 也可能解析失败（与 CI 修复同一类问题，v0.7.2）。
      env: {
        ...process.env,
        PYTHONDONTWRITEBYTECODE: '1',
        PYTHONUTF8: '1',
        PYTHONIOENCODING: 'utf-8',
        REELCASE_STRUCTURED_PROGRESS: process.env.REELCASE_STRUCTURED_PROGRESS || '1',
      },
    });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (chunk) => { stdout += chunk.toString(); });
    child.stderr.on('data', (chunk) => {
      const text = chunk.toString();
      stderr += text;
      if (onProgress) {
        text.split(/\r?\n/).filter((l) => l.trim()).forEach((l) => {
          // v0.21.0：结构化进度 NDJSON 走第二参数；非 JSON 行按原样传（向后兼容）。
          let payload = null;
          if (l.startsWith('{')) {
            try {
              const parsed = JSON.parse(l);
              if (parsed && parsed.type === 'progress') payload = parsed;
            } catch (_) { /* 非合法 JSON：当作普通文本行 */ }
          }
          const human = payload
            ? `[${payload.phase || 'progress'}] ${payload.index != null && payload.total != null
                ? `${payload.index}/${payload.total} ` : ''}${payload.message || ''}`
            : l;
          onProgress(human, payload);
        });
      }
    });
    child.on('error', (err) => reject(new Error(`启动 Python 失败（${py}）：${err.message}`)));
    // bridge 提前退出时 stdin 可能已销毁；write/end 会在其上触发 EPIPE /
    // ERR_STREAM_DESTROYED。不监听会导致扩展宿主抛出未捕获异常。
    child.stdin.on('error', () => {
      // 忽略：close 事件负责给出最终的成功/失败结果。
    });
    child.on('close', (code) => {
      const resp = parseBridgeResponse(stdout);
      if (!resp) {
        const detail = stdout.trim() ? stdout : (stderr || '(空输出)');
        return reject(new Error(`bridge 未返回合法 JSON 响应（exit ${code}）：${detail}`));
      }
      if (!resp.ok) return reject(new Error(resp.error || `bridge 返回失败（exit ${code}）`));
      resolve(resp.data);
    });
    child.stdin.write(JSON.stringify(req));
    child.stdin.end();
  });
}

/** 当前活动 Python 文件 */
function activePythonFile(uri) {
  if (uri && uri.fsPath && uri.fsPath.endsWith('.py')) return uri.fsPath;
  const editor = vscode.window.activeTextEditor;
  if (editor && editor.document.languageId === 'python') return editor.document.uri.fsPath;
  return null;
}

/** 取当前选区/光标所在的 Python 方法定义（支持类方法）。
 *
 * v0.7.3：选区文本不含 def（典型如只选中了函数名文字）时，从选区起始行
 * 向上回溯最多 50 行找最近的 def 行——右键函数名也能生成 Case。
 */
function pythonFunctionAtSelection(editor) {
  if (!editor || !editor.document || editor.document.languageId !== 'python') return null;
  const doc = editor.document;
  const selection = editor.selection;
  if (!selection) return null;
  const line = selection.isEmpty ? selection.active.line : selection.start.line;
  const text = selection.isEmpty ? doc.lineAt(line).text : doc.getText(selection);
  const match = /(?:^|\n)\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(([^)]*)/.exec(text);
  if (match) return { uri: doc.uri && doc.uri.fsPath, name: match[1], params: match[2].trim(), line };
  if (typeof doc.lineAt !== 'function') return null;
  for (let i = line; i >= 0 && line - i <= 50; i -= 1) {
    let lineText = '';
    try {
      lineText = doc.lineAt(i).text || '';
    } catch (err) {
      return null; // 行号越界（mock 或空文档）
    }
    const m = /^[ \t]*(?:async[ \t]+)?def[ \t]+([A-Za-z_]\w*)[ \t]*\(([^)]*)/.exec(lineText);
    if (m) return { uri: doc.uri && doc.uri.fsPath, name: m[1], params: m[2].trim(), line: i };
  }
  return null;
}

/**
 * 选中提示的适用性过滤（v0.5.0）：测试文件与下划线开头的辅助函数不弹提示。
 * 返回 { eligible, reason }；显式右键命令不走这个过滤。
 */
function casePromptEligible(filePath, symbol) {
  const base = path.basename(filePath || '');
  if (/^(test_.*|.*_test|conftest)\.py$/.test(base)) {
    return { eligible: false, reason: '测试文件不提示' };
  }
  if (/(?:^|[\\/])tests?[\\/]/.test(filePath || '')) {
    return { eligible: false, reason: '测试目录不提示' };
  }
  if (/^_/.test(symbol || '')) {
    return { eligible: false, reason: '下划线辅助函数不提示' };
  }
  return { eligible: true, reason: '' };
}

/** 把选中的方法生成为黑盒工作台 Case（草稿入口），并刷新 Testing 树。 */
async function generateCaseForFunction(file, symbol, duplicatePolicy) {
  if (!file || !symbol) {
    vscode.window.showWarningMessage('Reelcase：请把光标或选区放到一个 Python 方法定义上。');
    return;
  }
  if (!blackboxUI.findRoot) {
    vscode.window.showErrorMessage('Reelcase：当前安装的 Blackbox 模块不支持生成 Case，请更新插件。');
    return;
  }
  const located = blackboxUI.findRoot();
  if (!located || !located.root) {
    vscode.window.showWarningMessage('Reelcase：请先打开包含 workbench.json 的黑盒工作区。');
    return;
  }
  outputChannel.show(true);
  log(`🚀 为方法 ${path.basename(file)}::${symbol} 生成黑盒 Case 草稿`);
  try {
    const result = await callBridge({
      cmd: 'blackbox_generate_case',
      root: located.root,
      manifest: path.join(located.root, 'workbench.json'),
      path: file,
      symbol,
      duplicate_policy: duplicatePolicy || 'error',
      // v0.17.6：草稿写盘前先回放验证；失败时允许后端调 AI 原位修复（≤2 轮）。
      ai_repair: true,
    }, (lineText) => log(lineText));
    // v0.9.0：同目标判重命中 → 三选一（覆盖 / 变体 / 取消），不再静默堆积 _N 条目。
    if (result.duplicate) {
      const overwriteLabel = `覆盖原条目「${result.existing.name}」（备份+回放验证）`;
      const variantLabel = `新建变体「${result.suggested_variant}」`;
      const pick = await vscode.window.showQuickPick([overwriteLabel, variantLabel], {
        placeHolder: `同源码+同方法已有 Case「${result.existing.name}」，如何处理？`,
        ignoreFocusOut: true,
      });
      if (pick === overwriteLabel) {
        await generateCaseForFunction(file, symbol, 'overwrite');
      } else if (pick === variantLabel) {
        await generateCaseForFunction(file, symbol, 'variant');
      }
      return;
    }
    log(`📝 已生成 Case「${result.name}」→ ${result.manifest}${result.replaced ? '（覆盖原条目）' : ''}`);
    if (result.warning) log(`⚠ ${result.warning}`);
    await vscode.commands.executeCommand('blackbox.refresh');
    const choice = await vscode.window.showInformationMessage(
      `Reelcase：已生成黑盒 Case「${result.name}」并加入工作台。`,
      '打开 workbench.json'
    );
    if (choice === '打开 workbench.json' && vscode.workspace.openTextDocument) {
      const doc = await vscode.workspace.openTextDocument(result.manifest);
      await vscode.window.showTextDocument(doc);
    }
  } catch (e) {
    log(`❌ ${e.message}`);
    vscode.window.showErrorMessage(`Reelcase：生成 Case 失败：${e.message}`);
  }
}

/** 光标/选区落在方法定义上时，询问是否生成 Case（每个方法每次会话只提示一次）。 */
function handleCaseSelection(event) {
  if (casePromptDisabled) return;
  // VS Code 传的是 SelectionChangeEvent（含 textEditor），单测里可能直接传 editor。
  const editor = event && event.textEditor ? event.textEditor : event;
  const found = pythonFunctionAtSelection(editor);
  if (!found) return;
  const eligible = casePromptEligible(found.uri, found.name);
  if (!eligible.eligible) return;
  const key = `${found.uri}:${found.name}:${found.line}`;
  if (promptedCaseFunctions.has(key)) return;
  promptedCaseFunctions.add(key);
  const preview = found.params
    ? `拟生成输入（草稿，AI 将填充真实值）：(${found.params})`
    : '无参函数，将直接生成回放草稿';
  const answer = vscode.window.showInformationMessage(
    `检测到方法 ${found.name}，是否生成黑盒 Case？\n${preview}`,
    '生成 Case',
    '不再提示'
  );
  Promise.resolve(answer).then((choice) => {
    if (choice === '生成 Case') void generateCaseForFunction(found.uri, found.name);
    if (choice === '不再提示') casePromptDisabled = true;
  });
}

async function refreshStatusBar() {
  try {
    const cfg = await callBridge({ cmd: 'config_get' });
    const name = cfg.active || '未配置 AI';
    statusBarItem.text = `$(beaker) Reelcase: ${name}`;
    statusBarItem.tooltip = `当前 AI：${name}\n点击配置 Reelcase AI 后端`;
    statusBarItem.command = 'reelcase.configureAI';
  } catch (e) {
    statusBarItem.text = '$(beaker) Reelcase';
    statusBarItem.tooltip = e.message;
  }
}

async function generateTests(uri) {
  const file = activePythonFile(uri);
  if (!file) {
    vscode.window.showWarningMessage('Reelcase：请先打开一个 Python 文件，或在资源管理器中右键 .py 文件。');
    return;
  }
  outputChannel.show(true);
  log(`🚀 为 ${path.basename(file)} 生成测试`);
  const rounds = vscode.workspace.getConfiguration('reelcase').get('rounds', 3);
  const output = file.replace(/\.py$/, '') + '_reelcase_test.py';
  try {
    const result = await callBridge({
      cmd: 'generate', path: file, output, rounds,
    }, (line) => log(line));
    log(`完成：通过 ${result.passed || 0} / 失败 ${result.failed || 0} / 错误 ${result.errors || 0}`);
    if (result.source_bugs && result.source_bugs.length) {
      log(`⭐ 疑似源码 Bug ${result.source_bugs.length} 处（未修改源码）：`);
      result.source_bugs.forEach((b) => log(`   - ${b.test}: ${b.reason}`));
    }
    if (result.ok) {
      vscode.window.showInformationMessage(
        `Reelcase：生成成功，${result.passed} 个测试通过。`,
        '打开测试文件'
      ).then((choice) => {
        if (choice && result.output_path) {
          vscode.workspace.openTextDocument(result.output_path)
            .then((doc) => vscode.window.showTextDocument(doc));
        }
      });
    } else {
      vscode.window.showErrorMessage(`Reelcase：生成未通过（${result.error || 'pytest 失败'}），详见输出日志。`);
    }
  } catch (e) {
    log(`❌ ${e.message}`);
    vscode.window.showErrorMessage(`Reelcase：${e.message}`);
  }
}

async function analyze() {
  const file = activePythonFile();
  if (!file) {
    vscode.window.showWarningMessage('Reelcase：请先打开一个 Python 文件。');
    return;
  }
  outputChannel.show(true);
  try {
    const data = await callBridge({ cmd: 'analyze', path: file });
    log(`=== 静态分析：${path.basename(file)} ===`);
    log(`行数：${data.lines}  导入：${(data.module_imports || []).join(', ') || '无'}`);
    (data.functions || []).forEach((f) => {
      const params = (f.params || []).map((p) => `${p.name}${p.annotation ? ': ' + p.annotation : ''}`).join(', ');
      log(`  ƒ ${f.name}(${params}) -> ${f.returns || '?'}${f.raises && f.raises.length ? '  raises: ' + f.raises.join(', ') : ''}`);
    });
    vscode.window.showInformationMessage(`Reelcase：静态分析完成，发现 ${(data.functions || []).length} 个函数。`);
  } catch (e) {
    log(`❌ ${e.message}`);
    vscode.window.showErrorMessage(`Reelcase：${e.message}`);
  }
}

async function runDemo() {
  outputChannel.show(true);
  log('=== 运行演示（mock AI，不联网、不烧 token）===');
  try {
    const data = await callBridge({ cmd: 'demo' });
    data.log.split(/\r?\n/).filter((l) => l.trim()).forEach((l) => log(l));
    if (data.returncode === 0) {
      vscode.window.showInformationMessage('Reelcase：演示成功，analyze→plan→generate→validate→pytest 全链路打通。');
    } else {
      vscode.window.showErrorMessage('Reelcase：演示未通过，详见输出日志。');
    }
  } catch (e) {
    log(`❌ ${e.message}`);
    vscode.window.showErrorMessage(`Reelcase：${e.message}`);
  }
}

/** AI 配置 Webview 面板 */
function configureAI() {
  const column = vscode.window.activeTextEditor
    ? vscode.window.activeTextEditor.viewColumn
    : vscode.ViewColumn.One;
  if (currentPanel) {
    currentPanel.reveal(column);
    return;
  }
  const panel = vscode.window.createWebviewPanel(
    'reelcaseConfig',
    'Reelcase · AI 配置',
    column,
    { enableScripts: true, retainContextWhenHidden: true }
  );
  currentPanel = panel;
  const nonce = String(Date.now()) + Math.random().toString(36).slice(2);
  const htmlPath = path.join(EXT_ROOT, 'media', 'panel.html');
  let html = fs.readFileSync(htmlPath, 'utf8');
  html = html.replace(/__NONCE__/g, nonce)
    .replace(/__CSP_SOURCE__/g, panel.webview.cspSource);
  panel.webview.html = html;

  const post = (type, payload) => panel.webview.postMessage({ type, payload });

  panel.webview.onDidReceiveMessage(async (msg) => {
    try {
      switch (msg.type) {
        case 'ready': {
          const cfg = await callBridge({ cmd: 'config_get' });
          post('state', cfg);
          break;
        }
        case 'save': {
          await callBridge({ cmd: 'config_add', ...msg.payload });
          const cfg = await callBridge({ cmd: 'config_get' });
          post('state', cfg);
          post('toast', { text: `已保存配置档「${msg.payload.name}」` });
          refreshStatusBar();
          break;
        }
        case 'use': {
          await callBridge({ cmd: 'config_use', name: msg.payload.name });
          const cfg = await callBridge({ cmd: 'config_get' });
          post('state', cfg);
          post('toast', { text: `已切换当前 AI：${msg.payload.name}` });
          refreshStatusBar();
          break;
        }
        case 'remove': {
          await callBridge({ cmd: 'config_remove', name: msg.payload.name });
          const cfg = await callBridge({ cmd: 'config_get' });
          post('state', cfg);
          post('toast', { text: `已删除配置档「${msg.payload.name}」` });
          refreshStatusBar();
          break;
        }
        case 'test': {
          post('testResult', { name: msg.payload.name, text: '测试中…', ok: true });
          const res = await callBridge({ cmd: 'config_test', name: msg.payload.name });
          post('testResult', { name: msg.payload.name, text: res.message, ok: res.ok });
          break;
        }
        case 'openOutput':
          outputChannel.show(true);
          break;
      }
    } catch (e) {
      post('toast', { text: `错误：${e.message}`, error: true });
    }
  });

  panel.onDidDispose(() => { currentPanel = null; });
}

async function activate(context) {
  outputChannel = vscode.window.createOutputChannel('Reelcase');
  log('Reelcase 扩展已激活');
  statusBarItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  context.subscriptions.push(outputChannel, statusBarItem);

  const extAudit = createAuditLogger({
    getRoot: () => {
      const f = vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders[0];
      return f && f.uri ? f.uri.fsPath : '';
    },
    output: outputChannel,
  });
  const regExt = (name, fn) => vscode.commands.registerCommand(name, extAudit.wrap(name, fn));

  const commands = [
    regExt('reelcase.generateTests', (uri) => generateTests(uri)),
    regExt('reelcase.analyze', () => analyze()),
    regExt('reelcase.demo', () => runDemo()),
    regExt('reelcase.configureAI', () => configureAI()),
    regExt('reelcase.showOutput', () => outputChannel.show(true)),
    regExt('reelcase.generateCaseForSelection', async () => {
      const found = pythonFunctionAtSelection(vscode.window.activeTextEditor);
      if (!found) {
        vscode.window.showWarningMessage('Reelcase：请先把光标或选区放到一个 Python 方法定义上。');
        return;
      }
      await generateCaseForFunction(found.uri, found.name);
    }),
  ];
  commands.forEach((c) => context.subscriptions.push(c));

  // Blackbox Workbench：复用同一 bridge 与输出通道机制，命令 ID / 树视图保持原插件口径。
  const blackbox = await blackboxUI.activateBlackbox(
    context,
    (req, onProgress, interpreter) => callBridge(req, onProgress, interpreter),
    vscode,
    pythonPath,
  );

  // 选中 Python 方法定义时询问是否生成黑盒 Case（mock 环境可能没有该事件）
  const selectionSub = vscode.window.onDidChangeTextEditorSelection
    ? vscode.window.onDidChangeTextEditorSelection(handleCaseSelection)
    : { dispose() {} };
  context.subscriptions.push(selectionSub);

  refreshStatusBar();
  // 暴露给扩展测试：返回 API 对象
  return {
    callBridge,
    generateTests,
    generateCaseForFunction,
    analyze,
    runDemo,
    configureAI,
    blackbox,
  };
}

function deactivate() {}

module.exports = {
  activate,
  deactivate,
  callBridge,
  parseBridgeResponse,
  aiSettings,
  casePromptEligible,
  pythonFunctionAtSelection,
};
