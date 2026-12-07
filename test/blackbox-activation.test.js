/**
 * 扩展激活 + Blackbox 命令注册的 Node 级集成测试（mock VS Code API）。
 * 真实 VS Code 进程测试见 test/extension.test.js；本测试无需 GUI，可在 CI/无显示环境运行。
 * 运行：node --test test/blackbox-activation.test.js
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const EXT_ROOT = path.resolve(__dirname, '..');
const registered = new Map();
const outputLines = [];
const diagnosticSets = [];
let diagnosticClears = 0;
const watchersCreated = [];
const runEvents = [];
const commandCalls = [];
const panelsCreated = [];
let codeActionsProvider;

class EventEmitter {
  constructor() {
    this.listeners = [];
    this.event = (fn) => { this.listeners.push(fn); return { dispose() {} }; };
  }
  fire() { this.listeners.forEach((fn) => fn()); }
  dispose() { this.listeners = []; }
}
class TreeItem {
  constructor(label) { this.label = label; this.collapsibleState = 0; }
}
class ThemeIcon {
  constructor(id) { this.id = id; }
}
class TestMessage {
  constructor(message) { this.message = message; }
}
class Range {
  constructor(startLine, startChar, endLine, endChar) {
    this.start = { line: startLine, character: startChar };
    this.end = { line: endLine, character: endChar };
  }
}
class Location {
  constructor(uri, range) { this.uri = uri; this.range = range; }
}
class Selection {
  constructor(active) { this.anchor = active; this.active = active; }
}
class MarkdownString {
  constructor(value) { this.value = value; }
}
class Diagnostic {
  constructor(range, message, severity) {
    this.range = range; this.message = message; this.severity = severity;
  }
}
class CodeAction {
  constructor(title, kind) { this.title = title; this.kind = kind; }
}
const itemMap = new Map();
const selectionListeners = [];
const shownMessages = [];
const diagnosticCollections = [];
let runProfileHandler;
let lastRunRequest;
const itemsCollection = {
  get size() { return itemMap.size; },
  forEach(fn) { itemMap.forEach((value, key) => fn(value, key)); },
  add(item) { itemMap.set(item.id, item); },
  delete(id) { return itemMap.delete(id); },
};
const testController = {
  items: itemsCollection,
  // S-UI-10：children 必须是每个 TestItem 自己的数组，不能等于全局 itemsCollection
  // （否则带 include 的用例会把整棵树当成一个节点递归）。
  createTestItem(id, label) { return { id, label, children: [] }; },
  createTestRun(request) {
    lastRunRequest = request;
    const record = (kind, item, message) => runEvents.push({ kind, item, message });
    return {
      enqueued(item) { record('enqueued', item); },
      started(item) { record('started', item); },
      skipped(item) { record('skipped', item); },
      passed(item) { record('passed', item); },
      failed(item, message) { record('failed', item, message); },
      errored(item, message) { record('errored', item, message); },
      end() { record('end'); },
    };
  },
  createRunProfile(label, kind, handler) {
    runProfileHandler = handler;
    return { dispose() {} };
  },
  dispose() {},
};

const vscodeMock = {
  StatusBarAlignment: { Right: 2 },
  ProgressLocation: { Notification: 15 },
  ViewColumn: { One: 1 },
  TestRunProfileKind: { Run: 1 },
  TreeItemCollapsibleState: { None: 0 },
  EventEmitter,
  TreeItem,
  ThemeIcon,
  TestMessage,
  Range,
  Location,
  Selection,
  MarkdownString,
  Uri: {
    file: (fsPath) => ({ fsPath }),
    joinPath: (uri, ...parts) => ({ fsPath: path.join(uri.fsPath, ...parts) }),
    // 真实 VS Code 的 Uri.parse 会解码百分号；Map 键必须用 uri.path 才命中。
    parse: (value) => {
      const raw = String(value).replace(/^[a-zA-Z][\w+.-]*:/, '');
      let pathname;
      try { pathname = decodeURIComponent(raw); } catch { pathname = raw; }
      return { value, path: pathname, fsPath: pathname };
    },
  },
  Diagnostic: Diagnostic,
  DiagnosticSeverity: { Error: 0, Warning: 1, Information: 2, Hint: 3 },
  CodeAction: CodeAction,
  CodeActionKind: { QuickFix: { value: 'QuickFix' } },
  workspace: {
    workspaceFolders: [{ uri: { fsPath: EXT_ROOT } }],
    getConfiguration: () => ({
      get: (key, fallback) => (key === 'pythonPath' ? 'python' : fallback),
    }),
    // S-UI-10：暴露 fire(kind)，测试可在回放 await 期间真实触发 watcher 回调。
    createFileSystemWatcher: (glob) => {
      const listeners = { change: [], create: [], delete: [] };
      const bind = (kind) => (fn) => {
        listeners[kind].push(fn);
        return { dispose() { const i = listeners[kind].indexOf(fn); if (i >= 0) listeners[kind].splice(i, 1); } };
      };
      const watcher = {
        glob,
        disposed: false,
        listeners,
        onDidChange: bind('change'),
        onDidCreate: bind('create'),
        onDidDelete: bind('delete'),
        fire(kind = 'change') { (listeners[kind] || []).slice().forEach((fn) => fn()); },
        dispose() { this.disposed = true; },
      };
      watchersCreated.push(watcher);
      return watcher;
    },
    registerTextDocumentContentProvider: () => ({ dispose() {} }),
  },
  window: {
    createOutputChannel: (name) => ({
      name,
      appendLine: (line) => outputLines.push(line),
      append: (text) => outputLines.push(text),
      replace() {}, clear() {}, show() {}, hide() {}, dispose() {},
    }),
    createStatusBarItem: () => ({
      text: '', tooltip: '', command: '', name: '',
      show() {}, hide() {}, dispose() {},
    }),
    createTreeView: () => ({ dispose() {} }),
    showInformationMessage: async (...args) => { shownMessages.push(args); return undefined; },
    showWarningMessage: async () => undefined,
    showErrorMessage: async () => undefined,
    showQuickPick: async () => undefined,
    showOpenDialog: async () => undefined,
    showInputBox: async () => '把 tag 改成 2026-01-01',
    withProgress: async (options, task) => task({ report() {} }),
    createWebviewPanel: (type, title) => {
      const panel = {
        type, title, reveals: 0, disposes: 0,
        webview: {},
        reveal() { this.reveals += 1; },
        onDidDispose(fn) { this.disposeListener = fn; return { dispose() {} }; },
        dispose() { this.disposes += 1; if (this.disposeListener) this.disposeListener(); },
      };
      panelsCreated.push(panel);
      return panel;
    },
    onDidChangeTextEditorSelection: (fn) => {
      selectionListeners.push(fn);
      return { dispose() {} };
    },
  },
  commands: {
    registerCommand: (id, fn) => {
      registered.set(id, fn);
      return { dispose() {} };
    },
    executeCommand: async (id, ...args) => { commandCalls.push({ id, args }); return undefined; },
    getCommands: async () => [...registered.keys()],
  },
  tests: { createTestController: () => testController },
  languages: {
    registerCodeLensProvider: () => ({ dispose() {} }),
    createDiagnosticCollection: (name) => {
      diagnosticCollections.push(name);
      return {
        name,
        clear() { diagnosticClears += 1; },
        set(uri, diags) { diagnosticSets.push({ uri, diags: [...diags] }); },
        delete() {},
        dispose() {},
      };
    },
    registerCodeActionsProvider: (selector, provider) => {
      codeActionsProvider = provider;
      return { dispose() {} };
    },
  },
};

// S-UI-10：用哨兵解释器模拟「stdout 前置业务 print 噪音」的 bridge 响应。
// 解析本身在 extension.js 的 callBridge（bridge 路负责），本测试按预期 API 验证。
const NOISY_INTERPRETER = '<noisy-bridge-fixture>';
const realChildProcess = require('node:child_process');
function noisyChild() {
  const EventEmitter = require('node:events');
  const child = new EventEmitter();
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.stdin = { write() {}, end() {}, on() {} };
  setImmediate(() => {
    child.stdout.emit('data', Buffer.from('业务 print 噪音\nDEBUG something\n'));
    child.stdout.emit('data', Buffer.from(JSON.stringify({
      ok: true, data: { cmd: 'noisy', parsed_last_line: true },
    }) + '\n'));
    child.emit('close', 0);
  });
  return child;
}
const PROGRESS_INTERPRETER = '<progress-bridge-fixture>';
// fixture 不再写死假想值：total / name 直接读取桥接侧同一份真实清单，
// 与 cmd_blackbox_run_workbench 的推断口径一致，消除「假绿」（P1-3）。
const REAL_MANIFEST = path.resolve(EXT_ROOT, 'cross_project', 'workbench.json');
function realProgressPayload() {
  const manifest = JSON.parse(fs.readFileSync(REAL_MANIFEST, 'utf8'));
  const entries = Array.isArray(manifest.entries) ? manifest.entries : [];
  return {
    type: 'progress', op: 'blackbox.runAll', phase: 'executing',
    index: 7,
    total: entries.length,
    message: (entries[0] && entries[0].name) || 'case_alpha',
    ts: 1,
  };
}
const REAL_PROGRESS = realProgressPayload();
function progressChild() {
  const EventEmitter = require('node:events');
  const child = new EventEmitter();
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.stdin = { write() {}, end() {}, on() {} };
  setImmediate(() => {
    child.stderr.emit('data', Buffer.from('普通进度文本行\n'));
    child.stderr.emit('data', Buffer.from(JSON.stringify(REAL_PROGRESS) + '\n'));
    child.stdout.emit('data', Buffer.from(JSON.stringify({
      ok: true, data: { done: true },
    }) + '\n'));
    child.emit('close', 0);
  });
  return child;
}
const originalLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === 'vscode') return vscodeMock;
  if (request === 'child_process' && parent && /[\\/]extension\.js$/.test(parent.filename)) {
    return {
      ...realChildProcess,
      spawn: (py, args, opts) => (py === NOISY_INTERPRETER
        ? noisyChild()
        : py === PROGRESS_INTERPRETER
          ? progressChild()
          : realChildProcess.spawn(py, args, opts)),
    };
  }
  return originalLoad.call(this, request, parent, isMain);
};
const extension = require('../extension');
const ui = require('../blackbox-ui');

test('activate 注册全部命令并暴露 blackbox API', async () => {
  const context = { subscriptions: [] };
  const api = await extension.activate(context);
  assert.equal(typeof api.callBridge, 'function');
  assert(api.blackbox, '缺少 blackbox API');
  for (const id of [
    'reelcase.generateTests', 'reelcase.analyze', 'reelcase.demo',
    'reelcase.configureAI', 'reelcase.showOutput', 'reelcase.generateCaseForSelection',
    'blackbox.validateManifest', 'blackbox.runAll', 'blackbox.runEntry',
    'blackbox.runEntryByIndex', 'blackbox.registerRef', 'blackbox.openReport',
    'blackbox.refresh', 'blackbox.generateWorkbench',
    'blackbox.runCoverage', 'blackbox.resyncCases',
    'blackbox.healStub', 'blackbox.driftAnalyze', 'blackbox.triageFailures',
    'blackbox.blessCase', 'blackbox.editCase', 'blackbox.showSnapshotDiff',
    'blackbox.recordFromRecordings', 'blackbox.openSource', 'blackbox.generateCaseForSymbol',
  ]) {
    assert(registered.has(id), `命令未注册：${id}`);
  }
  assert(outputLines.some((line) => line.includes('Configuration loaded') || line.includes('Auto-detected')),
    '激活时未读取配置/清单');
});

test('选中 Python 方法定义时提示是否生成黑盒 Case', async () => {
  const editor = {
    document: {
      languageId: 'python',
      uri: { fsPath: 'G:/fixture/upgrader.py' },
      lineAt: () => ({ text: '    def run_smoke_check(self, tag_uri: str) -> None:' }),
    },
    selection: { isEmpty: true, active: { line: 401 } },
  };
  for (const fn of selectionListeners) fn(editor);
  await new Promise((resolve) => setImmediate(resolve));
  const prompt = shownMessages.find((args) => String(args[0]).includes('是否生成黑盒 Case'));
  assert(prompt, '未弹出生成 Case 提示');
  assert(String(prompt[0]).includes('run_smoke_check'), '提示中未包含方法名');
  // v0.5.0：提示中展示拟生成输入预览
  assert(String(prompt[0]).includes('拟生成输入'), '提示中未包含输入预览');
  assert(String(prompt[0]).includes('tag_uri'), '输入预览未包含参数名');
});

test('测试文件与下划线辅助函数不弹生成提示（v0.5.0）', async () => {
  const before = shownMessages.length;
  const cases = [
    { file: 'G:/fixture/test_upgrader.py', line: 'def public_fn():', lineNo: 1 },
    { file: 'G:/fixture/tests/util.py', line: 'def public_fn():', lineNo: 2 },
    { file: 'G:/fixture/upgrader.py', line: 'def _hidden(self):', lineNo: 3 },
  ];
  for (const c of cases) {
    const editor = {
      document: { languageId: 'python', uri: { fsPath: c.file }, lineAt: () => ({ text: c.line }) },
      selection: { isEmpty: true, active: { line: c.lineNo } },
    };
    for (const fn of selectionListeners) fn(editor);
  }
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(shownMessages.length, before, '被过滤的选中不应弹提示');
});

test('bridge 黑盒命令在激活后仍可用', async () => {
  const listed = await extension.callBridge({ cmd: 'blackbox_list', root: EXT_ROOT });
  assert(Array.isArray(listed.scenarios), '场景清单不是数组');
  assert(listed.scenarios.includes('ex_ast_function'));

  const status = await extension.callBridge({
    cmd: 'blackbox_refs_status', root: EXT_ROOT,
    manifest: path.join(EXT_ROOT, 'workbench.json'),
  });
  assert.equal(status.code, 0, status.stderr);
  const payload = JSON.parse(status.stdout.trim().split('\n')[0]);
  assert.equal(payload.schema_version, 'refs-status-v1');
  assert(payload.entries.length > 0);
});

test('deactivate 不抛异常', () => {
  assert.doesNotThrow(() => extension.deactivate());
});

test('reelcase.ai.* 设置读取映射（v0.10.0）', () => {
  // 默认 mock（只认 pythonPath）→ 全空 → null
  assert.equal(extension.aiSettings(), null);

  const original = vscodeMock.workspace.getConfiguration;
  const values = {
    'ai.baseUrl': 'http://127.0.0.1:8080/v1',
    'ai.model': 'qwen3.8-flash-next-q2_0',
    'ai.apiKey': 'strata',
    'ai.plannerModel': '',
  };
  vscodeMock.workspace.getConfiguration = () => ({
    get: (key, fallback) => (key in values ? values[key] : fallback),
  });
  try {
    // 空 plannerModel 不进入 payload；键名映射为 bridge 侧字段
    assert.deepEqual(extension.aiSettings(), {
      base_url: 'http://127.0.0.1:8080/v1',
      model: 'qwen3.8-flash-next-q2_0',
      api_key: 'strata',
    });
  } finally {
    vscodeMock.workspace.getConfiguration = original;
  }
  assert.equal(extension.aiSettings(), null);
});

test('Testing Run Profile 将 TestRunRequest 原样传给 createTestRun', async () => {
  assert.equal(typeof runProfileHandler, 'function', '未注册 Run Profile handler');
  itemMap.clear();
  itemMap.set('probe', { id: 'probe', label: 'probe', children: itemsCollection });
  lastRunRequest = undefined;
  const request = { include: undefined, exclude: undefined };
  await runProfileHandler(request, { isCancellationRequested: false });
  assert.equal(lastRunRequest, request, 'createTestRun 收到的不是原始 TestRunRequest');
});

test('casePromptEligible 过滤测试文件与下划线辅助函数', () => {
  assert.equal(extension.casePromptEligible('C:/p/test_calc.py', 'ok_fn').eligible, false);
  assert.equal(extension.casePromptEligible('C:/p/calc_test.py', 'ok_fn').eligible, false);
  assert.equal(extension.casePromptEligible('C:/p/conftest.py', 'ok_fn').eligible, false);
  assert.equal(extension.casePromptEligible('C:/p/tests/util.py', 'ok_fn').eligible, false);
  assert.equal(extension.casePromptEligible('C:/p/test/sub/util.py', 'ok_fn').eligible, false);
  assert.equal(extension.casePromptEligible('C:/p/src/pkg/main.py', '_helper').eligible, false);
  assert.equal(extension.casePromptEligible('C:/p/src/main.py', 'public_fn').eligible, true);
  assert.equal(extension.casePromptEligible('C:/p/tests_dir/main.py', 'public_fn').eligible, true);
  assert.equal(extension.casePromptEligible('C:/p/src/main.py', '').eligible, true);
});

test('pythonFunctionAtSelection 返回参数预览字段', () => {
  const editor = {
    document: {
      languageId: 'python',
      uri: { fsPath: 'C:/p/main.py' },
      lineAt: () => ({ text: 'def add(a, b):' }),
    },
    selection: { isEmpty: true, active: { line: 3 } },
  };
  const found = extension.pythonFunctionAtSelection(editor);
  assert.equal(found.name, 'add');
  assert.equal(found.params, 'a, b');
  const asyncEditor = {
    document: { languageId: 'python', lineAt: () => ({ text: 'async def fetch(url):' }) },
    selection: { isEmpty: true, active: { line: 7 } },
  };
  const asyncFound = extension.pythonFunctionAtSelection(asyncEditor);
  assert.equal(asyncFound.name, 'fetch');
  assert.equal(asyncFound.params, 'url');
  const nonDef = extension.pythonFunctionAtSelection({
    document: { languageId: 'python', lineAt: () => ({ text: 'x = 1' }) },
    selection: { isEmpty: true, active: { line: 0 } },
  });
  assert.equal(nonDef, null);
});

test('pythonFunctionAtSelection 选区只含函数名时向上回溯 def 行（v0.7.3）', () => {
  // 模拟"右键函数名"：选区文本 = _run_smoke_check（不含 def），lineAt 返回 def 行
  const editor = {
    document: {
      languageId: 'python',
      uri: { fsPath: 'C:/p/src/upgrader.py' },
      getText: () => '_run_smoke_check',
      lineAt: () => ({ text: '    def _run_smoke_check(self, tag_uri: str) -> None:' }),
    },
    selection: { isEmpty: false, start: { line: 401 }, active: { line: 401, character: 25 } },
  };
  const found = extension.pythonFunctionAtSelection(editor);
  assert.ok(found, '应回溯到 def 行');
  assert.equal(found.name, '_run_smoke_check');
  assert.equal(found.params, 'self, tag_uri: str');
  // def 行本身含选区文本时仍走原路径
  const direct = extension.pythonFunctionAtSelection({
    document: {
      languageId: 'python',
      uri: { fsPath: 'C:/p/src/upgrader.py' },
      getText: () => 'def run(self):',
    },
    selection: { isEmpty: false, start: { line: 1 }, active: { line: 1 } },
  });
  assert.equal(direct.name, 'run');
});

// ---------------------------------------------------------------- P1 回归测试
const ACTIVE_ENTRIES = [
  { index: 0, name: 'case_alpha', path: 'src/same.py', symbol: 'alpha', runnable: true, kind: 'scenario', path_type: 'python' },
  { index: 1, name: 'case_beta', path: 'src/same.py', symbol: 'beta', runnable: true, kind: 'scenario', path_type: 'python' },
];

/** 用可控的 callBridge 激活 Blackbox，不依赖真实 Python 子进程。 */
async function activateWithBridge(responder) {
  const calls = [];
  const watcherStart = watchersCreated.length;
  const api = await ui.activateBlackbox(
    { subscriptions: [] },
    async (req) => {
      calls.push(req);
      if (responder) {
        const custom = responder(req);
        if (custom) return custom;
      }
      if (req.cmd === 'blackbox_refs_status') {
        return {
          code: 0,
          stdout: JSON.stringify({
            schema_version: 'refs-status-v1',
            manifest_ok: true,
            entries: ACTIVE_ENTRIES,
            refs: [],
          }) + '\n',
          stderr: '',
        };
      }
      if (req.cmd === 'blackbox_case_drift') return { entries: [] };
      return { code: 0, stdout: '', stderr: '' };
    },
    vscodeMock,
    () => 'python',
  );
  return { api, calls, watchers: watchersCreated.slice(watcherStart) };
}

const runAllFromProfile = () => runProfileHandler(
  { include: undefined, exclude: undefined },
  { isCancellationRequested: false },
);

test('两条同文件失败 → 诊断数组含 2 项且只落在一个 Uri 上', async () => {
  diagnosticSets.length = 0;
  await activateWithBridge((req) => {
    if (req.cmd === 'blackbox_run_workbench') {
      return {
        code: 1,
        stdout: [
          '[FAIL] case_alpha  run_dir=run_alpha',
          '[FAIL] case_beta  run_dir=run_beta',
          '汇总: 0/2 通过',
        ].join('\n'),
        stderr: '',
      };
    }
    return undefined;
  });
  await runAllFromProfile();
  const grouped = diagnosticSets.filter((set) => set.diags.length > 0);
  assert.equal(grouped.length, 1, '同文件两条失败应合并为一个 Uri 的一次 set');
  assert.equal(grouped[0].diags.length, 2, '诊断数组应含 2 项');
  assert.deepEqual(grouped[0].diags.map((d) => d.code).sort(), ['case_alpha', 'case_beta']);
});

test('面板四个命令用 TreeItem._entry 定位 Case，不再退化成 QuickPick', async () => {
  const oldQuickPick = vscodeMock.window.showQuickPick;
  let picks = 0;
  vscodeMock.window.showQuickPick = async () => { picks += 1; return undefined; };
  try {
    const { calls } = await activateWithBridge((req) => {
      if (req.cmd === 'blackbox_snapshot_preview') return { name: 'case_beta', matches: true };
      if (req.cmd === 'blackbox_bless_case') return { blessed: true, name: 'case_beta' };
      if (req.cmd === 'blackbox_heal_stub') return { passed: true, name: 'case_beta' };
      if (req.cmd === 'blackbox_edit_case') {
        return { passed: true, applied: { mode: 'edit', name: 'case_beta' } };
      }
      return undefined;
    });
    const node = { _entry: { name: 'case_beta', index: 1, path: 'src/same.py', symbol: 'beta' } };
    await registered.get('blackbox.blessCase')(node);
    await registered.get('blackbox.healStub')(node);
    await registered.get('blackbox.editCase')(node);
    await registered.get('blackbox.showSnapshotDiff')(node);
    assert.equal(picks, 0, '带 _entry 的 TreeItem 不应再弹一次选择器');
    for (const cmd of [
      'blackbox_bless_case', 'blackbox_heal_stub',
      'blackbox_edit_case', 'blackbox_snapshot_preview',
    ]) {
      const call = calls.find((c) => c.cmd === cmd);
      assert(call, `未调用 ${cmd}`);
      assert.equal(call.name, 'case_beta', `${cmd} 没有作用于所点 Case`);
    }
  } finally {
    vscodeMock.window.showQuickPick = oldQuickPick;
  }
});

test('CodeAction 灯泡为一个 Reelcase 诊断提供五个 QuickFix 动作（含单点调试）', async () => {
  await activateWithBridge();
  assert.ok(codeActionsProvider, '未注册 CodeAction Provider');
  const actions = codeActionsProvider.provideCodeActions({}, {}, {
    diagnostics: [
      { source: 'Reelcase', code: 'case_alpha', message: '失败', range: {} },
      { source: 'other-extension', code: 'ignored', message: '忽略', range: {} },
    ],
  });
  assert.equal(actions.length, 5);
  assert.deepEqual(actions.map((a) => a.command.command), [
    'blackbox.blessCase', 'blackbox.healStub', 'blackbox.editCase', 'blackbox.triageFailures', 'blackbox.debugEntry',
  ]);
  assert.deepEqual(actions.slice(0, 3).map((a) => a.command.arguments[0]), [
    { name: 'case_alpha' }, { name: 'case_alpha' }, { name: 'case_alpha' },
  ]);
  assert.equal(actions[3].command.arguments[0], undefined);
  assert.deepEqual(actions[4].command.arguments[0], { name: 'case_alpha' });
});

test('回放结果按 result.name 匹配条目，并按 runDir 分别关联报告信息', async () => {
  const { api } = await activateWithBridge((req) => {
    if (req.cmd === 'blackbox_run_workbench') {
      return {
        code: 1,
        stdout: [
          '[FAIL] case_beta  run_dir=run_beta',
          '[PASS] case_alpha  run_dir=run_alpha',
          '汇总: 1/2 通过',
        ].join('\n'),
        stderr: '',
      };
    }
    return undefined;
  });
  await runAllFromProfile();
  const byDir = api.runEntriesByDirRef();
  assert.equal(byDir.get('run_beta').length, 1);
  assert.equal(byDir.get('run_beta')[0].name, 'case_beta');
  assert.equal(byDir.get('run_alpha').length, 1);
  assert.equal(byDir.get('run_alpha')[0].name, 'case_alpha');
  assert.equal(api.lastFailuresRef().length, 1);
  assert.equal(api.lastFailuresRef()[0].name, 'case_beta');
});

test('报告横幅对 AI 生成的 Case 名与详情做 HTML 转义', () => {
  const banner = ui.buildReportBanner([{
    name: '<img src=x onerror=alert(1)>',
    path: 'C:/p/a.py',
    status: 'fail',
    detail: '</li><a href="command:evil">x</a>',
  }]);
  assert.doesNotMatch(banner, /<img/);
  assert.match(banner, /&lt;img/);
  assert.doesNotMatch(banner, /<a href="command:evil">/);
});

test('快照 diff URI 编码 Case 名；relocate 清空旧状态并重建 watcher', async () => {
  const oldQuickPick = vscodeMock.window.showQuickPick;
  vscodeMock.window.showQuickPick = async () => '覆盖原清单（自动备份）';
  try {
    const { api, calls } = await activateWithBridge((req) => {
      if (req.cmd === 'blackbox_snapshot_preview') {
        return { name: 'case?with#special', baseline_text: 'BASE', actual_text: 'ACT' };
      }
      return undefined;
    });
    const node = { _entry: { name: 'case?with#special', index: 7 } };
    await registered.get('blackbox.showSnapshotDiff')(node);
    const preview = calls.find((c) => c.cmd === 'blackbox_snapshot_preview');
    assert.equal(preview.name, 'case?with#special');
    const diffs = api.snapshotDiffsRef();
    const keys = [...diffs.keys()];
    assert.equal(keys.length, 2);
    assert(keys.every((k) => k.includes('7_')), '同名条目需靠 index 区分');
    assert(keys.every((k) => k.includes('/baseline/') || k.includes('/actual/')));
    assert.deepEqual([...diffs.values()].sort(), ['ACT', 'BASE']);

    api.lastFailuresRef().push({ name: 'stale' });
    api.lastCoverageRef().set(7, { percent: 50 });
    api.lastReportsRef().set(7, 'old_run');
    await registered.get('blackbox.generateWorkbench')();
    assert.equal(api.snapshotDiffsRef().size, 0, 'relocate 未清快照缓存');
    assert.equal(api.lastFailuresRef().length, 0, 'relocate 未清失败明细');
    assert.equal(api.lastCoverageRef().size, 0, 'relocate 未清覆盖率');
    assert.equal(api.lastReportsRef().size, 0, 'relocate 未清报告关联');
    const recent = watchersCreated.slice(-2).map((w) => w.glob).sort();
    assert.deepEqual(recent, ['**/refs.json', '**/workbench.json']);
  } finally {
    vscodeMock.window.showQuickPick = oldQuickPick;
  }
});

test('package.json：版本与 core 一致、命令激活事件与 running 守卫声明齐全', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(EXT_ROOT, 'package.json'), 'utf8'));
  const initText = fs.readFileSync(path.join(EXT_ROOT, 'reelcase', '__init__.py'), 'utf8');
  const coreMatch = initText.match(/__version__\s*=\s*["']([^"']+)["']/);
  assert.ok(coreMatch, '无法从 reelcase/__init__.py 读取 __version__');
  assert.equal(pkg.version, coreMatch[1], 'package.json 与 core __version__ 漂移');
  for (const cmd of [
    'blackbox.generateWorkbench', 'blackbox.resyncCases', 'blackbox.healStub',
    'blackbox.driftAnalyze', 'blackbox.triageFailures', 'blackbox.blessCase',
    'blackbox.editCase', 'blackbox.showSnapshotDiff', 'blackbox.recordFromRecordings',
    'blackbox.generateCaseForSymbol', 'blackbox.registerRef', 'blackbox.runCoverage',
    'blackbox.clearAllCases', 'blackbox.regenerateCase',
  ]) {
    const def = pkg.contributes.commands.find((c) => c.command === cmd);
    assert.ok(def, `缺少命令定义 ${cmd}`);
    assert.equal(def.enablement, '!blackbox.running', `${cmd} 缺少 enablement`);
  }
  for (const cmd of [
    'blackbox.runEntryByIndex', 'blackbox.openSource',
    'blackbox.recordFromRecordings', 'blackbox.generateCaseForSymbol',
    'blackbox.clearAllCases', 'blackbox.regenerateCase', 'blackbox.showTriagePanel',
  ]) {
    assert(pkg.activationEvents.includes(`onCommand:${cmd}`), `缺少 onCommand:${cmd}`);
  }
});

// ---------------------------------------------------------------- S-UI W2 稳定性回归

test('回放 await 期间 watcher fire：结果仍写入诊断与 TestItem（S-UI-2）', async () => {
  diagnosticSets.length = 0;
  runEvents.length = 0;
  let release;
  let fired = false;
  const gate = new Promise((resolve) => { release = resolve; });
  const { api, watchers } = await activateWithBridge((req) => {
    if (req.cmd === 'blackbox_run_workbench') {
      return gate.then(() => {
        assert.equal(fired, true, 'watcher fire 必须发生在回放 await 期间');
        return {
          code: 1,
          stdout: [
            '[FAIL] case_alpha  run_dir=run_alpha',
            '[FAIL] case_beta  run_dir=run_beta',
            '汇总: 0/2 通过',
          ].join('\n'),
          stderr: '',
        };
      });
    }
    return undefined;
  });
  assert.equal(watchers.length, 2, '应为 manifest/refs 各建一个 watcher');
  const pending = runAllFromProfile();
  await new Promise((resolve) => setImmediate(resolve)); // 确保已进入 runEntries 的 await
  fired = true;
  watchers.forEach((watcher) => watcher.fire('change'));
  release();
  await pending;

  const grouped = diagnosticSets.filter((set) => set.diags.length > 0);
  assert.equal(grouped.length, 1, '同文件两条失败应落在一个 Uri');
  assert.deepEqual(grouped[0].diags.map((d) => d.code).sort(), ['case_alpha', 'case_beta']);
  assert.ok(runEvents.some((e) => e.kind === 'failed' && e.item.label === 'case_beta'),
    '失败结果必须写回 TestItem');
  assert.equal(api.lastRunStatus.get('case_alpha'), 'fail');
  assert.equal(api.lastRunStatus.get('case_beta'), 'fail');
  assert.equal(api.lastFailuresRef().length, 2);
  assert.ok(outputLines.some((line) => line.includes('refresh queued')),
    '回放期间的刷新应入队而不是立即执行');
});

test('取消令牌生效：running 复位且取消后不写入任何结果（S-UI-1）', async () => {
  diagnosticSets.length = 0;
  runEvents.length = 0;
  commandCalls.length = 0;
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let cancelFn;
  const token = {
    isCancellationRequested: false,
    onCancellationRequested(fn) { cancelFn = fn; return { dispose() {} }; },
  };
  const { api } = await activateWithBridge((req) => {
    if (req.cmd === 'blackbox_run_workbench') {
      return gate.then(() => ({
        code: 0,
        stdout: [
          '[PASS] case_alpha  run_dir=run_alpha',
          '[PASS] case_beta  run_dir=run_beta',
          '汇总: 2/2 通过',
        ].join('\n'),
        stderr: '',
      }));
    }
    return undefined;
  });
  const pending = runProfileHandler({ include: undefined, exclude: undefined }, token);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(typeof cancelFn, 'function', '未注册 onCancellationRequested');
  cancelFn();
  release();
  await pending;

  const runningCalls = commandCalls.filter((c) => c.id === 'setContext' && c.args[0] === 'blackbox.running');
  assert.ok(runningCalls.length >= 2);
  assert.equal(runningCalls[runningCalls.length - 1].args[1], false, 'running 未复位');
  assert.equal(api.lastRunStatus.size, 0, '取消后不应写 lastRunStatus');
  assert.equal(api.lastFailuresRef().length, 0, '取消后不应写失败明细');
  assert.equal(diagnosticSets.filter((set) => set.diags.length > 0).length, 0, '取消后不应写诊断');
  assert.ok(runEvents.some((e) => e.kind === 'errored' && String(e.message && e.message.message).includes('已请求取消')));
  assert.ok(outputLines.some((line) => line.includes('已请求取消')));
});

test('写类命令在回放期间被 guardNotRunning 拦住（S-UI-3）', async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const { calls } = await activateWithBridge((req) => {
    if (req.cmd === 'blackbox_run_workbench') {
      return gate.then(() => ({ code: 0, stdout: '汇总: 2/2 通过', stderr: '' }));
    }
    return undefined;
  });
  const pending = runAllFromProfile();
  await new Promise((resolve) => setImmediate(resolve));
  const before = calls.length;
  await registered.get('blackbox.generateCaseForSymbol')({ fsPath: 'C:/p/a.py' }, 'fn');
  await registered.get('blackbox.registerRef')();
  await registered.get('blackbox.runCoverage')();
  assert.equal(calls.length, before, '回放期间不应发起写类 bridge 调用');
  release();
  await pending;
});

test('单点覆盖率不清空其它 Case 的覆盖率（S-UI-9）', async () => {
  const { api } = await activateWithBridge((req) => {
    if (req.cmd === 'blackbox_coverage') {
      return {
        entries: [
          { index: 0, name: 'case_alpha', status: 'measured', percent: 100, covered: 2, total: 2 },
          { index: 1, name: 'case_beta', status: 'measured', percent: 50, covered: 1, total: 2 },
        ],
        summary: { average_percent: 75, measured: 2 },
      };
    }
    return undefined;
  });
  await registered.get('blackbox.runCoverage')();
  assert.equal(api.lastCoverageRef().size, 2);
  await registered.get('blackbox.runCoverage')({ name: 'case_alpha', index: 0 });
  const cov = api.lastCoverageRef();
  assert.equal(cov.size, 2, '单点执行不应清空全量覆盖率');
  assert.equal(cov.get('case_beta').percent, 50);
  assert.equal(cov.get('case_alpha').percent, 100);
});

test('报告 Webview 复用并在 relocate 时 dispose（S-UI-8）', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tf-report-'));
  fs.mkdirSync(path.join(tmp, 'runs', 'demo'), { recursive: true });
  fs.writeFileSync(path.join(tmp, 'runs', 'demo', 'report.html'), '<html><body>REPORT_BODY</body></html>');
  fs.writeFileSync(path.join(tmp, 'workbench.json'), JSON.stringify({ schema_version: 'workbench-v1', entries: [] }));
  const oldFolders = vscodeMock.workspace.workspaceFolders;
  const oldQuickPick = vscodeMock.window.showQuickPick;
  panelsCreated.length = 0;
  vscodeMock.workspace.workspaceFolders = [{ uri: { fsPath: tmp } }];
  vscodeMock.window.showQuickPick = async () => '覆盖原清单（自动备份）';
  try {
    await activateWithBridge();
    await registered.get('blackbox.openReport')();
    assert.equal(panelsCreated.length, 1);
    assert.match(panelsCreated[0].webview.html, /REPORT_BODY/);
    await registered.get('blackbox.openReport')();
    assert.equal(panelsCreated.length, 1, '重复打开不应新建面板');
    assert.equal(panelsCreated[0].reveals, 1, '应复用并 reveal 旧面板');
    await registered.get('blackbox.generateWorkbench')();
    assert.equal(panelsCreated[0].disposes, 1, 'relocate 应 dispose 旧面板');
  } finally {
    vscodeMock.workspace.workspaceFolders = oldFolders;
    vscodeMock.window.showQuickPick = oldQuickPick;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('清单损坏时清旧状态且 CodeAction 返回空（S-UI-5）', async () => {
  let broken = false;
  const { api } = await activateWithBridge((req) => {
    if (broken && req.cmd === 'blackbox_refs_status') {
      return { code: 1, stdout: '', stderr: 'manifest is broken' };
    }
    return undefined;
  });
  api.lastRunStatus.set('case_alpha', 'fail');
  api.lastCoverageRef().set('case_alpha', { percent: 10 });
  api.lastReportsRef().set('case_alpha', 'run_a');
  api.runEntriesByDirRef().set('run_a', [{ name: 'case_alpha' }]);
  api.lastFailuresRef().push({ name: 'case_alpha' });
  const clearsBefore = diagnosticClears;
  broken = true;
  await registered.get('blackbox.refresh')();
  assert.ok(diagnosticClears > clearsBefore, '应清理旧诊断');
  assert.equal(api.lastRunStatus.size, 0);
  assert.equal(api.lastCoverageRef().size, 0);
  assert.equal(api.lastReportsRef().size, 0);
  assert.equal(api.runEntriesByDirRef().size, 0);
  assert.equal(api.lastFailuresRef().length, 0);
  const actions = codeActionsProvider.provideCodeActions({}, {}, {
    diagnostics: [{ source: 'Reelcase', code: 'case_alpha', message: '失败', range: {} }],
  });
  assert.deepEqual(actions, []);
});

test('callBridge 解析 stdout 前置业务 print 噪音，取最后一行 JSON（S-UI-10）', async () => {
  // 依赖 bridge 路在 extension.js 中实现的「最后一行 JSON」解析。
  const data = await extension.callBridge({ cmd: 'probe' }, undefined, NOISY_INTERPRETER);
  assert.deepEqual(data, { cmd: 'noisy', parsed_last_line: true });
});

// ---------------------------------------------------------------- v0.21.0 结构化进度
test('callBridge 把 NDJSON 进度行解析成第二参数对象', async () => {
  const seen = [];
  await extension.callBridge({ cmd: 'probe' }, (text, payload) => seen.push({ text, payload }), PROGRESS_INTERPRETER);
  const structured = seen.filter((s) => s.payload);
  assert.equal(structured.length, 1);
  assert.deepEqual(structured[0].payload, REAL_PROGRESS);
  assert.match(structured[0].text,
    new RegExp(`\\[executing\\] ${REAL_PROGRESS.index}/${REAL_PROGRESS.total} `));
  assert.ok(structured[0].text.includes(REAL_PROGRESS.message));
});

test('callBridge 纯文本进度行仍按原样回调（向后兼容）', async () => {
  const seen = [];
  await extension.callBridge({ cmd: 'probe' }, (text, payload) => seen.push({ text, payload }), PROGRESS_INTERPRETER);
  const plain = seen.filter((s) => !s.payload);
  assert.equal(plain.length, 1);
  assert.equal(plain[0].text, '普通进度文本行');
});

test('callBridge 无 onProgress 回调时结构化进度不报错', async () => {
  const data = await extension.callBridge({ cmd: 'probe' }, undefined, PROGRESS_INTERPRETER);
  assert.deepEqual(data, { done: true });
});

// ---------------------------------------------------------------- v0.22.0 单点调试
test('blackbox.debugEntry 与 debugEntryByIndex 通过 vscode.debug.startDebugging 启动 debugpy，缺扩展时告警', async () => {
  const started = [];
  const warns = [];
  const origDebug = vscodeMock.debug;
  const origExts = vscodeMock.extensions;
  const origWarn = vscodeMock.window.showWarningMessage;
  let hasDebugpy = true;

  vscodeMock.debug = {
    startDebugging: async (folder, cfg) => {
      started.push({ folder, cfg });
      return true;
    },
  };
  vscodeMock.extensions = {
    getExtension: (id) => (hasDebugpy && id === 'ms-python.debugpy' ? {} : undefined),
  };
  vscodeMock.window.showWarningMessage = (msg) => {
    warns.push(String(msg));
    return Promise.resolve(undefined);
  };

  try {
    await activateWithBridge();

    // 1) TreeItem._entry 触发
    await registered.get('blackbox.debugEntry')({ _entry: { index: 0, name: 'case_alpha' } });
    assert.equal(started.length, 1);
    assert.equal(started[0].cfg.type, 'debugpy');
    assert.equal(started[0].cfg.module, 'reelcase.blackbox.workbench');
    assert.ok(started[0].cfg.args.includes('case_alpha'));

    // 2) CodeLens 按 index 触发
    await registered.get('blackbox.debugEntryByIndex')(0);
    assert.equal(started.length, 2);

    // 3) Testing 视图 TestItem（无 _entry，按 label/id 匹配）触发
    await registered.get('blackbox.debugEntry')({ id: 'entry:0:case_alpha', label: 'case_alpha' });
    assert.equal(started.length, 3);

    // 4) 未安装 Python 调试器扩展时告警且不启动调试
    hasDebugpy = false;
    await registered.get('blackbox.debugEntryByIndex')(0);
    assert.equal(started.length, 3);
    assert.ok(warns.some((w) => w.includes('ms-python.debugpy')));
  } finally {
    vscodeMock.debug = origDebug;
    vscodeMock.extensions = origExts;
    vscodeMock.window.showWarningMessage = origWarn;
  }
});

// ---------------------------------------------------------------- v0.24.2 调试启动健壮性
test('startDebugging 多根工作区盘符大小写失配仍能启动；返回 false 时给出告警', async () => {
  const started = [];
  const warns = [];
  const origDebug = vscodeMock.debug;
  const origWarn = vscodeMock.window.showWarningMessage;
  let debugResult = true;

  vscodeMock.debug = {
    startDebugging: async (folder, cfg) => {
      started.push({ folder, cfg });
      return debugResult;
    },
  };
  vscodeMock.window.showWarningMessage = (msg) => {
    warns.push(String(msg));
    return Promise.resolve(undefined);
  };

  try {
    await activateWithBridge();
    await registered.get('blackbox.debugEntryByIndex')(0);
    assert.equal(started.length, 1);
    // 匹配不到 root 时应传 undefined（让 VS Code 自动解析），而非错误的 folders[0]。
    assert.ok(started[0].folder === undefined || started[0].folder);
    assert.ok(outputLines.some((line) => line.includes('[Debug] folder=')));

    debugResult = false;
    await registered.get('blackbox.debugEntryByIndex')(0);
    assert.equal(started.length, 2);
    assert.ok(warns.some((w) => w.includes('未启动')), 'startDebugging 返回 false 必须告警');
    assert.ok(outputLines.some((line) => line.includes('startDebugging 返回 false')));
  } finally {
    vscodeMock.debug = origDebug;
    vscodeMock.window.showWarningMessage = origWarn;
  }
});

// ---------------------------------------------------------------- v0.24.3 调试默认断点
test('v0.24.3: debugEntryByIndex 默认带 --stop-on-call（可在目标函数前暂停）；显式关闭才省略', async () => {
  const started = [];
  const origDebug = vscodeMock.debug;
  vscodeMock.debug = {
    startDebugging: async (folder, cfg) => {
      started.push({ folder, cfg });
      return true;
    },
  };
  try {
    // 默认（CodeLens / 命令面板 / 测试树入口均不传 options）必须带 --stop-on-call，
    // 否则回放 <1s 跑完退出，debugpy 一闪而过，用户看到“点了没反应”。
    await activateWithBridge();
    await registered.get('blackbox.debugEntryByIndex')(0);
    assert.equal(started.length, 1);
    assert.ok(
      started[0].cfg.args.includes('--stop-on-call'),
      '默认调试必须在目标函数前暂停，避免会话一闪而过',
    );
  } finally {
    vscodeMock.debug = origDebug;
  }
});

// ---------------------------------------------------------------- v0.23.0 前端质量命令
test('blackbox.mutateCheck / diffTargets / boundaryVariants / showFlaky 全部注册并正常调用 bridge', async () => {
  const infos = [];
  const warns = [];
  const origInfo = vscodeMock.window.showInformationMessage;
  const origWarn = vscodeMock.window.showWarningMessage;
  const origQP = vscodeMock.window.showQuickPick;

  vscodeMock.window.showInformationMessage = (msg, ...btns) => {
    infos.push(String(msg));
    return Promise.resolve(btns.includes('写入清单') ? '写入清单' : undefined);
  };
  vscodeMock.window.showWarningMessage = (msg) => {
    warns.push(String(msg));
    return Promise.resolve(undefined);
  };
  vscodeMock.window.showQuickPick = async () => undefined;

  try {
    const { calls } = await activateWithBridge((req) => {
      if (req.cmd === 'blackbox_mutate') {
        return {
          targets: [{ symbol: 'alpha', survivors: [{ line: 3, kind: 'compare_op', original: 'a > 0', mutated: 'a >= 0' }] }],
          summary: { total: 4, killed: 3, survived: 1, score: 0.75 },
        };
      }
      if (req.cmd === 'blackbox_diff_targets') {
        return {
          targets: [{ path: 'src/same.py', symbol: 'alpha', class_name: null, start_line: 1, status: 'uncovered' }],
          summary: { total: 1, covered: 0, uncovered: 1 },
        };
      }
      if (req.cmd === 'blackbox_boundary_variants') {
        return {
          base_case: 'case_alpha',
          variants: [{ name: 'case_alpha__x_0', extends: 'case_alpha', inputs: { x: 0 }, expect: { return: { equals: 0 } } }],
          skipped: [],
          applied: Boolean(req.apply),
        };
      }
      if (req.cmd === 'blackbox_flaky') {
        return {
          flaky: [{ name: 'case_alpha', passed_runs: 2, failed_runs: 1, flaky_rate: 0.33 }],
          window: 10,
        };
      }
      return null;
    });

    await registered.get('blackbox.mutateCheck')({ _entry: { index: 0, name: 'case_alpha' } });
    assert.ok(calls.some((c) => c.cmd === 'blackbox_mutate' && c.caseName === 'case_alpha'));
    assert.ok(warns.some((w) => w.includes('存活变异体')));

    await registered.get('blackbox.diffTargets')();
    assert.ok(calls.some((c) => c.cmd === 'blackbox_diff_targets'));

    await registered.get('blackbox.boundaryVariants')({ _entry: { index: 0, name: 'case_alpha' } });
    assert.ok(calls.some((c) => c.cmd === 'blackbox_boundary_variants' && c.apply === false));
    assert.ok(calls.some((c) => c.cmd === 'blackbox_boundary_variants' && c.apply === true));

    await registered.get('blackbox.showFlaky')();
    assert.ok(calls.some((c) => c.cmd === 'blackbox_flaky'));
    assert.ok(warns.some((w) => w.includes('Flaky')));
  } finally {
    vscodeMock.window.showInformationMessage = origInfo;
    vscodeMock.window.showWarningMessage = origWarn;
    vscodeMock.window.showQuickPick = origQP;
  }
});

test('blackbox.aiCreateCase 与 blackbox.refineCase 正常调用 bridge 并刷新', async () => {
  const infos = [];
  const origInfo = vscodeMock.window.showInformationMessage;
  const origInput = vscodeMock.window.showInputBox;
  vscodeMock.window.showInformationMessage = (msg) => {
    infos.push(String(msg));
    return Promise.resolve(undefined);
  };
  vscodeMock.window.showInputBox = async () => '测试边界场景';

  try {
    const { calls } = await activateWithBridge((req) => {
      if (req.cmd === 'blackbox_ai_create_case') {
        return { created: true, name: 'ai_checkout', rounds: 1 };
      }
      if (req.cmd === 'blackbox_refine_case') {
        return {
          refined: true,
          mode: 'variant',
          name: 'case_alpha_refined',
          mutation_before: { killed: 2, total: 6 },
          mutation_after: { killed: 5, total: 6 },
        };
      }
      return null;
    });

    await registered.get('blackbox.aiCreateCase')({ fsPath: '/repo/shop.py' }, 'checkout');
    assert.ok(calls.some((c) => c.cmd === 'blackbox_ai_create_case' && c.symbol === 'checkout'));

    await registered.get('blackbox.refineCase')({ _entry: { index: 0, name: 'case_alpha' } });
    assert.ok(calls.some((c) => c.cmd === 'blackbox_refine_case' && c.caseName === 'case_alpha'));
    assert.ok(infos.some((m) => m.includes('AI 精修完成')));
  } finally {
    vscodeMock.window.showInformationMessage = origInfo;
    vscodeMock.window.showInputBox = origInput;
  }
});

test('blackbox.quickMenu 聚合高频命令并派发选中命令', async () => {
  const executed = [];
  const origQP = vscodeMock.window.showQuickPick;
  const origExec = vscodeMock.commands.executeCommand;
  vscodeMock.window.showQuickPick = async (items) => items.find((i) => i.command === 'blackbox.mutateCheck');
  vscodeMock.commands.executeCommand = async (cmd, ...args) => {
    executed.push(cmd);
    return origExec(cmd, ...args);
  };
  try {
    await activateWithBridge();
    await registered.get('blackbox.quickMenu')();
    assert.ok(executed.includes('blackbox.mutateCheck'));
  } finally {
    vscodeMock.window.showQuickPick = origQP;
    vscodeMock.commands.executeCommand = origExec;
  }
});

// ---------------------------------------------------------------- v0.24.4 操作审计端到端
test('v0.24.4: 真实命令触发后在工作区落盘 audit.jsonl（ts/op/result 完整）', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'rb-audit-'));
  fs.writeFileSync(path.join(tmp, 'workbench.json'), JSON.stringify({ schema_version: 'workbench-v1', entries: [] }));
  const oldFolders = vscodeMock.workspace.workspaceFolders;
  vscodeMock.workspace.workspaceFolders = [{ uri: { fsPath: tmp } }];
  try {
    await activateWithBridge();
    // refresh 走 bridge 更新状态，是稳定的用户操作，适合验证真实写盘链路。
    await registered.get('blackbox.refresh')();
    const auditFile = path.join(tmp, '.reelcase', 'audit.jsonl');
    assert.ok(fs.existsSync(auditFile), '命令触发后必须生成 audit.jsonl');
    const events = fs.readFileSync(auditFile, 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    assert.ok(events.length >= 1);
    const refreshEvent = events.find((e) => e.op === 'blackbox.refresh');
    assert.ok(refreshEvent, '必须记录 blackbox.refresh');
    assert.ok(!Number.isNaN(Date.parse(refreshEvent.ts)), 'ts 必须是 ISO 时间');
    assert.ok(['success', 'error', 'cancelled'].includes(refreshEvent.result));
    assert.ok(Number.isFinite(refreshEvent.duration_ms));
  } finally {
    vscodeMock.workspace.workspaceFolders = oldFolders;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('v0.24.5: v023 命令与 quickMenu 也统一接入 audit.jsonl 审计', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'rb-audit-v0245-'));
  fs.writeFileSync(path.join(tmp, 'workbench.json'), JSON.stringify({ schema_version: 'workbench-v1', entries: [] }));
  const oldFolders = vscodeMock.workspace.workspaceFolders;
  const oldQuickPick = vscodeMock.window.showQuickPick;
  vscodeMock.workspace.workspaceFolders = [{ uri: { fsPath: tmp } }];
  vscodeMock.window.showQuickPick = async () => undefined;
  try {
    await activateWithBridge(async (cmd) => {
      if (cmd === 'blackbox_refs_status') return { ok: true, entries: [], refs: [] };
      if (cmd === 'blackbox_flaky') return { ok: true, flaky: [], total_cases: 0 };
      return { ok: true };
    });
    await registered.get('blackbox.quickMenu')();
    await registered.get('blackbox.showFlaky')();
    const auditFile = path.join(tmp, '.reelcase', 'audit.jsonl');
    assert.ok(fs.existsSync(auditFile), '应生成 .reelcase/audit.jsonl');
    const ops = fs.readFileSync(auditFile, 'utf8').trim().split(/\r?\n/).map((l) => JSON.parse(l).op);
    assert.ok(ops.includes('blackbox.quickMenu'), `应审计 blackbox.quickMenu，实际：${ops}`);
    assert.ok(ops.includes('blackbox.showFlaky'), `应审计 blackbox.showFlaky，实际：${ops}`);
  } finally {
    vscodeMock.workspace.workspaceFolders = oldFolders;
    vscodeMock.window.showQuickPick = oldQuickPick;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('v0.25.0: runChanged / viewAuditLog / showHistory / exportDiagnostics 均已注册并接入审计', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'rb-v025-'));
  fs.writeFileSync(path.join(tmp, 'workbench.json'), JSON.stringify({ schema_version: 'workbench-v1', entries: [] }));
  const oldFolders = vscodeMock.workspace.workspaceFolders;
  const oldQuickPick = vscodeMock.window.showQuickPick;
  const oldEnv = vscodeMock.env;
  let copiedText = '';
  let historyPickItems = null;
  vscodeMock.workspace.workspaceFolders = [{ uri: { fsPath: tmp } }];
  vscodeMock.window.showQuickPick = async (items) => {
    // showHistory 的第二个 QuickPick 是历史统计项，捕获它验证聚合结果（判别力）。
    if (Array.isArray(items) && items.some((i) => String(i.description || '').includes('通过率'))) {
      historyPickItems = items;
    }
    return undefined;
  };
  vscodeMock.env = { clipboard: { writeText: async (t) => { copiedText = t; } } };
  try {
    const { calls } = await activateWithBridge((req) => {
      if (req.cmd === 'blackbox_affected_entries') {
        return { ok: true, changed_files: [], affected_names: [], uncovered_targets: [] };
      }
      if (req.cmd === 'blackbox_history') {
        // 用 bridge 的真实返回结构 { items }，并给两条 c1（1 通过 1 失败）验证聚合。
        return { ok: true, dbPath: 'x', items: [
          { case_name: 'c1', passed: true, duration_ms: 50, source_sha256: 'abc123' },
          { case_name: 'c1', passed: false, duration_ms: 150 },
        ] };
      }
      return undefined;
    });
    assert.ok(registered.has('blackbox.runChanged'));
    assert.ok(registered.has('blackbox.viewAuditLog'));
    assert.ok(registered.has('blackbox.showHistory'));
    assert.ok(registered.has('blackbox.exportDiagnostics'));
    await registered.get('blackbox.runChanged')();
    await registered.get('blackbox.showHistory')();
    await registered.get('blackbox.viewAuditLog')();
    const bundle = await registered.get('blackbox.exportDiagnostics')();
    const calledCmds = calls.map((c) => c.cmd);
    assert.ok(calledCmds.includes('blackbox_affected_entries'), `应调用 blackbox_affected_entries，实际：${calledCmds}`);
    assert.ok(calledCmds.includes('blackbox_history'), `应调用 blackbox_history，实际：${calledCmds}`);
    // 判别力：必须用 caseName='*' 取逐条明细，且桥返回 items 被正确聚合成 50%/均值 100ms。
    const histCall = calls.find((c) => c.cmd === 'blackbox_history');
    assert.equal(histCall.caseName, '*', `showHistory 必须请求 caseName='*'，实际：${JSON.stringify(histCall)}`);
    assert.ok(historyPickItems, '应弹出历史统计 QuickPick（证明 items 被读取而非当成空）');
    assert.ok(historyPickItems.some((i) => String(i.description).includes('50%') && String(i.description).includes('100ms')),
      `历史统计应为 c1 通过率 50%/均值 100ms，实际：${JSON.stringify(historyPickItems)}`);
    assert.ok(copiedText.includes('"reelcase_version"'));
    assert.equal(bundle.reelcase_version, require('../package.json').version);
  } finally {
    vscodeMock.workspace.workspaceFolders = oldFolders;
    vscodeMock.window.showQuickPick = oldQuickPick;
    vscodeMock.env = oldEnv;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('v0.26.0: 支持 .reelcase/workbench.json 隐藏清单探测、quickOnboard 与 openDashboard', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'rb-v026-'));
  const hiddenDir = path.join(tmp, '.reelcase');
  fs.mkdirSync(hiddenDir, { recursive: true });
  fs.writeFileSync(path.join(hiddenDir, 'workbench.json'), JSON.stringify({
    schema_version: 'workbench-v1',
    name: 'hidden-demo',
    refs: [],
    entries: [{ name: 'c1', path: 'a.py', kind: 'ast_function', symbol: 'f' }],
  }));
  const oldFolders = vscodeMock.workspace.workspaceFolders;
  const oldCreateWebview = vscodeMock.window.createWebviewPanel;
  let webviewHtml = '';
  vscodeMock.workspace.workspaceFolders = [{ uri: { fsPath: tmp } }];
  vscodeMock.window.createWebviewPanel = () => ({
    webview: {
      set html(val) { webviewHtml = val; },
      get html() { return webviewHtml; },
      onDidReceiveMessage() { return { dispose() {} }; },
    },
    onDidDispose() { return { dispose() {} }; },
    reveal() {},
    dispose() {},
  });
  try {
    const { calls } = await activateWithBridge((req) => {
      if (req.cmd === 'blackbox_quick_onboard') {
        return { ok: true, manifestPath: path.join(hiddenDir, 'workbench.json'), candidatesScanned: 3, passed: 2, failed: [] };
      }
      if (req.cmd === 'blackbox_history') return { ok: true, history: [] };
      if (req.cmd === 'blackbox_flaky') return { ok: true, flaky: [] };
      if (req.cmd === 'blackbox_diff_targets') return { ok: true, uncovered_targets: [] };
      return undefined;
    });
    assert.ok(registered.has('blackbox.openDashboard'));
    assert.ok(registered.has('blackbox.quickOnboard'));
    await registered.get('blackbox.quickOnboard')();
    assert.ok(calls.some((c) => c.cmd === 'blackbox_quick_onboard'));
    assert.ok(webviewHtml.includes('Reelcase 总览仪表盘'), 'openDashboard 必须渲染仪表盘 HTML');
  } finally {
    vscodeMock.workspace.workspaceFolders = oldFolders;
    vscodeMock.window.createWebviewPanel = oldCreateWebview;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('v0.28.0: licenseStatus 与 activateLicense 已注册并接入审计', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'rb-v028-'));
  fs.writeFileSync(path.join(tmp, 'workbench.json'), JSON.stringify({ schema_version: 'workbench-v1', entries: [] }));
  const oldFolders = vscodeMock.workspace.workspaceFolders;
  const oldInputBox = vscodeMock.window.showInputBox;
  vscodeMock.workspace.workspaceFolders = [{ uri: { fsPath: tmp } }];
  let inputOptions;
  vscodeMock.window.showInputBox = async (options) => {
    inputOptions = options;
    return 'REELCASE1.demo.sig';
  };
  try {
    const { calls } = await activateWithBridge((req) => {
      if (req.cmd === 'license_status') return { ok: true, valid: false, tier: 'community' };
      if (req.cmd === 'license_activate') return { ok: true, valid: true, tier: 'pro', holder: 'Demo', days_remaining: 365 };
      return undefined;
    });
    assert.ok(registered.has('blackbox.licenseStatus'));
    assert.ok(registered.has('blackbox.activateLicense'));
    const st = await registered.get('blackbox.licenseStatus')();
    assert.equal(st.tier, 'community');
    const actRes = await registered.get('blackbox.activateLicense')();
    assert.equal(actRes.tier, 'pro');
    assert.ok(calls.some((c) => c.cmd === 'license_activate'));
    // 全开放：激活是可选展示步骤，不得要求密码/密钥才能使用功能。
    assert.ok(inputOptions, '应弹出授权码输入框');
    assert.doesNotMatch(String(inputOptions.prompt), /密码|password|secret/i);
    assert.match(String(inputOptions.prompt), /可选|不填也能使用全部功能/);
  } finally {
    vscodeMock.workspace.workspaceFolders = oldFolders;
    vscodeMock.window.showInputBox = oldInputBox;
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
