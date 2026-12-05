/**
 * 扩展激活 + Blackbox 命令注册的 Node 级集成测试（mock VS Code API）。
 * 真实 VS Code 进程测试见 test/extension.test.js；本测试无需 GUI，可在 CI/无显示环境运行。
 * 运行：node --test test/blackbox-activation.test.js
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');
const path = require('node:path');

const EXT_ROOT = path.resolve(__dirname, '..');
const registered = new Map();
const outputLines = [];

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
const itemMap = new Map();
const selectionListeners = [];
const shownMessages = [];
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
  },
  workspace: {
    workspaceFolders: [{ uri: { fsPath: EXT_ROOT } }],
    getConfiguration: () => ({
      get: (key, fallback) => (key === 'pythonPath' ? 'python' : fallback),
    }),
    createFileSystemWatcher: () => ({
      onDidChange: () => ({ dispose() {} }),
      onDidCreate: () => ({ dispose() {} }),
      onDidDelete: () => ({ dispose() {} }),
      dispose() {},
    }),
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
  },
};

const originalLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === 'vscode') return vscodeMock;
  return originalLoad.call(this, request, parent, isMain);
};
const extension = require('../extension');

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
      lineAt: () => ({ text: '    def _run_smoke_check(self, tag_uri: str) -> None:' }),
    },
    selection: { isEmpty: true, active: { line: 401 } },
  };
  for (const fn of selectionListeners) fn(editor);
  await new Promise((resolve) => setImmediate(resolve));
  const prompt = shownMessages.find((args) => String(args[0]).includes('是否生成黑盒 Case'));
  assert(prompt, '未弹出生成 Case 提示');
  assert(String(prompt[0]).includes('_run_smoke_check'), '提示中未包含方法名');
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

test('Testing Run Profile 将 TestRunRequest 原样传给 createTestRun', async () => {
  assert.equal(typeof runProfileHandler, 'function', '未注册 Run Profile handler');
  itemMap.clear();
  itemMap.set('probe', { id: 'probe', label: 'probe', children: itemsCollection });
  lastRunRequest = undefined;
  const request = { include: undefined, exclude: undefined };
  await runProfileHandler(request, { isCancellationRequested: false });
  assert.equal(lastRunRequest, request, 'createTestRun 收到的不是原始 TestRunRequest');
});
