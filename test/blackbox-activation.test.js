/**
 * 扩展激活 + Blackbox 命令注册的 Node 级集成测试（mock VS Code API）。
 * 真实 VS Code 进程测试见 test/extension.test.js；本测试无需 GUI，可在 CI/无显示环境运行。
 * 运行：node --test test/blackbox-activation.test.js
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');
const fs = require('node:fs');
const path = require('node:path');

const EXT_ROOT = path.resolve(__dirname, '..');
const registered = new Map();
const outputLines = [];
const diagnosticSets = [];
const watchersCreated = [];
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
  createTestItem(id, label) { return { id, label, children: itemsCollection }; },
  createTestRun(request) {
    lastRunRequest = request;
    return {
      enqueued() {}, started() {}, skipped() {}, passed() {}, failed() {},
      errored() {}, end() {},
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
    createFileSystemWatcher: (glob) => {
      const watcher = {
        glob,
        disposed: false,
        onDidChange: () => ({ dispose() {} }),
        onDidCreate: () => ({ dispose() {} }),
        onDidDelete: () => ({ dispose() {} }),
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
    createWebviewPanel: () => ({ webview: {}, reveal() {}, dispose() {} }),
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
    executeCommand: async () => undefined,
    getCommands: async () => [...registered.keys()],
  },
  tests: { createTestController: () => testController },
  languages: {
    registerCodeLensProvider: () => ({ dispose() {} }),
    createDiagnosticCollection: (name) => {
      diagnosticCollections.push(name);
      return {
        name,
        clear() {},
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

const originalLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === 'vscode') return vscodeMock;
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
  return { api, calls };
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

test('CodeAction 灯泡为一个 Reelcase 诊断提供四个 QuickFix 动作', async () => {
  await activateWithBridge();
  assert.ok(codeActionsProvider, '未注册 CodeAction Provider');
  const actions = codeActionsProvider.provideCodeActions({}, {}, {
    diagnostics: [
      { source: 'Reelcase', code: 'case_alpha', message: '失败', range: {} },
      { source: 'other-extension', code: 'ignored', message: '忽略', range: {} },
    ],
  });
  assert.equal(actions.length, 4);
  assert.deepEqual(actions.map((a) => a.command.command), [
    'blackbox.blessCase', 'blackbox.healStub', 'blackbox.editCase', 'blackbox.triageFailures',
  ]);
  assert.deepEqual(actions.slice(0, 3).map((a) => a.command.arguments[0]), [
    { name: 'case_alpha' }, { name: 'case_alpha' }, { name: 'case_alpha' },
  ]);
  assert.equal(actions[3].command.arguments[0], undefined);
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

test('package.json：版本 0.13.1、命令激活事件与 running 守卫声明齐全', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(EXT_ROOT, 'package.json'), 'utf8'));
  assert.equal(pkg.version, '0.13.1');
  for (const cmd of [
    'blackbox.generateWorkbench', 'blackbox.resyncCases', 'blackbox.healStub',
    'blackbox.driftAnalyze', 'blackbox.triageFailures', 'blackbox.blessCase',
    'blackbox.editCase', 'blackbox.showSnapshotDiff', 'blackbox.recordFromRecordings',
  ]) {
    const def = pkg.contributes.commands.find((c) => c.command === cmd);
    assert.ok(def, `缺少命令定义 ${cmd}`);
    assert.equal(def.enablement, '!blackbox.running', `${cmd} 缺少 enablement`);
  }
  for (const cmd of [
    'blackbox.runEntryByIndex', 'blackbox.openSource',
    'blackbox.recordFromRecordings', 'blackbox.generateCaseForSymbol',
  ]) {
    assert(pkg.activationEvents.includes(`onCommand:${cmd}`), `缺少 onCommand:${cmd}`);
  }
});
