/**
 * Blackbox Workbench UI 纯 Node 单测（不需要 VS Code 进程）。
 * 运行：node --test test/blackbox-ui.test.js
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');
const ui = require('../blackbox-ui');

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'tf-blackbox-ui-'));
}

test('.blackboxrc 缺失时使用默认值且不告警', () => {
  const root = tempDir();
  const loaded = ui.loadConfig(root);
  assert.deepEqual(loaded.config, ui.DEFAULT_CONFIG);
  assert.deepEqual(loaded.warnings, []);
});

test('.blackboxrc 合法字段被合并，BOM 被容忍', () => {
  const root = tempDir();
  fs.writeFileSync(path.join(root, '.blackboxrc'), '\uFEFF{"manifest":"scene-manifest.json","python":"python"}');
  const loaded = ui.loadConfig(root);
  assert.equal(loaded.config.manifest, 'scene-manifest.json');
  assert.equal(loaded.config.python, 'python');
  assert.equal(loaded.config.refs, 'refs.json');
});

test('.blackboxrc 任一字段非法时整份回退', () => {
  const root = tempDir();
  fs.writeFileSync(path.join(root, '.blackboxrc'), '{"manifest":"../workbench.json"}');
  const loaded = ui.loadConfig(root);
  assert.equal(loaded.config.manifest, 'workbench.json');
  assert.equal(loaded.warnings.length, 1);
});

test('路径穿越与 shell 元字符被拒绝', () => {
  assert.equal(ui.isValidBasename('../a.json'), false);
  assert.equal(ui.isValidBasename('a/b.json'), false);
  assert.equal(ui.isValidPythonCommand('python && calc'), false);
  assert.equal(ui.isValidPythonCommand('D:/venv/Scripts/python.exe'), true);
});

test('输出脱敏按 framework_config.json 替换敏感片段', () => {
  const root = tempDir();
  fs.writeFileSync(path.join(root, 'framework_config.json'), JSON.stringify({
    redact_patterns: ['gs://', 'AKIA'],
    redaction_placeholder: '<MASKED>',
  }));
  ui.configureRedaction(root);
  assert.equal(ui.redactOutput('a gs://bucket AKIAKEY'), 'a <MASKED>bucket <MASKED>KEY');
});

test('run stdout 契约解析：PASS/FAIL/check/ref_check/汇总', () => {
  const stdout = [
    '[PASS] smoke_ast  run_dir=/tmp/runs/20260101_a',
    '    [PASS] return: 实际 5',
    '    ref_check: id=x mismatch=False override=False',
    '[FAIL] direct_symbol: 未登记',
    '    [FAIL] isolation: 子进程未隔离',
    '汇总: 1/2 通过',
  ].join('\n');
  const parsed = ui.parseRunOutput(stdout);
  assert.equal(parsed.results.length, 2);
  assert.equal(parsed.results[0].status, 'pass');
  assert.equal(parsed.results[0].runDir, '/tmp/runs/20260101_a');
  assert.equal(parsed.results[0].checks[0].name, 'return');
  assert.match(parsed.results[0].refCheck, /id=x/);
  assert.equal(parsed.results[1].name, 'direct_symbol');
  assert.equal(parsed.results[1].reason, '未登记');
  assert.deepEqual(parsed.summary, { passed: 1, total: 2 });
});

test('报告目录解析拒绝路径穿越', () => {
  const root = tempDir();
  assert.equal(ui.resolveRunDir(root, '20260101_a'), path.join(root, 'runs', '20260101_a'));
  assert.throws(() => ui.resolveRunDir(root, '../outside'));
});

test('.blackboxrc.python 显式设置即使等于默认值也必须保留', () => {
  const root = tempDir();
  fs.writeFileSync(path.join(root, '.blackboxrc'), '{"python":"python"}');
  const loaded = ui.loadConfig(root);
  assert.equal(loaded.config.python, 'python');
  assert.equal(loaded.explicit.python, true);
  assert.equal(ui.loadConfig(tempDir()).explicit.python, false);
});

test('findSymbolLine 定位 def/async def 行号，正则元字符安全', () => {
  const source = [
    'import re',
    '',
    'class Holder:',
    '    def method(self):',
    '        pass',
    '',
    'def plain(name):',
    '    return name',
    '',
    'async def fetch(url):',
    '    return url',
  ].join('\n');
  assert.equal(ui.findSymbolLine(source, 'plain'), 7);
  assert.equal(ui.findSymbolLine(source, 'fetch'), 10);
  assert.equal(ui.findSymbolLine(source, 'method'), 4); // 允许任意缩进的 def（类方法也可被覆盖）
  assert.equal(ui.findSymbolLine(source, 'missing'), undefined);
  assert.equal(ui.findSymbolLine(source, 'plain('), undefined);
  assert.equal(ui.findSymbolLine('', 'x'), undefined);
  assert.equal(ui.findSymbolLine(undefined, 'x'), undefined);
});

test('buildReportBanner：失败条目带 command 跳源码链接，全过时为绿色横幅', () => {
  const banner = ui.buildReportBanner([
    { name: 'ok_case', path: 'C:/p/a.py', symbol: 'fn_ok', status: 'pass' },
    { name: 'bad_case', path: 'C:/p/b.py', symbol: 'fn_bad', status: 'fail', detail: 'return: 实际 1 != 期望 2', line: 12 },
  ]);
  assert.match(banner, /1\/2 通过/);
  assert.match(banner, /command:blackbox\.openSource\?/);
  assert.ok(banner.includes('C:/p/b.py'));
  assert.match(banner, /12/);
  assert.match(banner, /fn_bad/);
  const allPass = ui.buildReportBanner([{ name: 'ok', path: 'C:/p/a.py', symbol: 'a', status: 'pass' }]);
  assert.match(allPass, /1\/1 通过/);
  assert.doesNotMatch(allPass, /command:/);
});

test('injectReportBanner 插入 body 开标签后；无 body 原样返回', () => {
  const html = '<html><body class="x"><h1>report</h1></body></html>';
  const out = ui.injectReportBanner(html, '<div>BANNER</div>');
  assert.match(out, /^<html><body class="x"><div>BANNER<\/div><h1>/);
  assert.equal(ui.injectReportBanner('<html>no-body</html>', '<div>B</div>'), '<html>no-body</html>');
});

test('listDefs 列出全部 def（含缩进/async），isTestLikeFile 识别测试文件', () => {
  const source = [
    'import os',
    'def top(a, b):',
    '    return a + b',
    '',
    'class K:',
    '    def method(self):',
    '        pass',
    '',
    'async def fetch(url):',
    '    return url',
  ].join('\n');
  const defs = ui.listDefs(source);
  assert.deepEqual(defs.map((d) => d.name), ['top', 'method', 'fetch']);
  assert.deepEqual(defs.map((d) => d.line), [2, 6, 9]);
  assert.equal(defs[0].params, 'a, b');
  assert.equal(defs[2].params, 'url');
  assert.deepEqual(ui.listDefs(''), []);
  assert.deepEqual(ui.listDefs(undefined), []);

  assert.equal(ui.isTestLikeFile('C:/p/test_calc.py'), true);
  assert.equal(ui.isTestLikeFile('C:/p/calc_test.py'), true);
  assert.equal(ui.isTestLikeFile('C:/p/conftest.py'), true);
  assert.equal(ui.isTestLikeFile('C:/p/tests/util.py'), true);
  assert.equal(ui.isTestLikeFile('C:/p/src/main.py'), false);
  assert.equal(ui.isTestLikeFile('C:/p/tests_dir/main.py'), false);
});

test('uncoveredDefs 剔除下划线与已覆盖符号', () => {
  const source = [
    'def covered_one(x):',
    '    return x',
    'def _helper(y):',
    '    return y',
    'def fresh(z):',
    '    return z',
  ].join('\n');
  assert.deepEqual(
    ui.uncoveredDefs(source, new Set(['covered_one'])).map((d) => d.name),
    ['fresh'],
  );
  assert.deepEqual(
    ui.uncoveredDefs(source, []).map((d) => d.name),
    ['covered_one', 'fresh'],
  );
});

test('buildCodeLenses：已覆盖显示回放，未覆盖公开函数显示生成，_ 函数与测试文件不显示', () => {
  const src = [
    'def covered_fn(x):',
    '    return x',
    'def fresh_fn(y):',
    '    return y',
    'def _hidden(z):',
    '    return z',
  ].join('\n');
  const mockVscode = { Range: function Range(a, b, c, d) { this.startLine = a; this.startChar = b; this.endLine = c; this.endChar = d; } };
  const makeDoc = (fsPath) => ({
    languageId: 'python',
    uri: { fsPath },
    getText: () => src,
  });
  const deps = {
    vscode: mockVscode,
    root: 'C:/proj',
    lastRunStatus: new Map([['case_covered', 'pass']]),
    lastStatus: {
      manifest_ok: true,
      entries: [
        { runnable: true, path: 'src/main.py', symbol: 'covered_fn', name: 'case_covered', index: 7 },
        { runnable: true, path: 'src/other.py', symbol: 'elsewhere_fn', name: 'case_other', index: 8 },
      ],
    },
  };
  const lenses = ui.buildCodeLenses(makeDoc('C:/proj/src/main.py'), deps);
  const titles = lenses.map((l) => l.command.title);
  assert.ok(titles.some((t) => t.includes('replay case_covered') && t.includes('$(check)')), titles.join('|'));
  assert.ok(titles.some((t) => t.includes('生成 Case fresh_fn') && t.includes('$(add)')), titles.join('|'));
  assert.ok(!titles.some((t) => t.includes('_hidden')), titles.join('|'));
  assert.ok(!titles.some((t) => t.includes('elsewhere_fn')), titles.join('|'));
  const genLens = lenses.find((l) => l.command.command === 'blackbox.generateCaseForSymbol');
  assert.equal(genLens.command.arguments[0].fsPath, 'C:/proj/src/main.py');
  assert.equal(genLens.command.arguments[1], 'fresh_fn');

  // 测试文件：不提供生成透镜
  const testLenses = ui.buildCodeLenses(makeDoc('C:/proj/tests/test_main.py'), deps);
  assert.ok(!testLenses.some((l) => l.command.title.includes('生成 Case')));
  // 非法清单：无任何透镜
  assert.deepEqual(
    ui.buildCodeLenses(makeDoc('C:/proj/src/main.py'), { ...deps, lastStatus: { manifest_ok: false, entries: [] } }),
    [],
  );
});

test('buildCodeLenses：回放透镜带覆盖率标签与漂移标记（v0.7.0）', () => {
  const src = 'def covered_fn(x):\n    return x\n';
  const mockVscode = { Range: function Range(a, b, c, d) { this.startLine = a; this.startChar = b; this.endLine = c; this.endChar = d; } };
  const makeDoc = () => ({
    languageId: 'python',
    uri: { fsPath: 'C:/proj/src/main.py' },
    getText: () => src,
  });
  const base = {
    vscode: mockVscode,
    root: 'C:/proj',
    lastRunStatus: new Map(),
    lastStatus: {
      manifest_ok: true,
      entries: [
        { runnable: true, path: 'src/main.py', symbol: 'covered_fn', name: 'case_cov', index: 7 },
      ],
    },
  };
  // 覆盖率标签
  const withCov = ui.buildCodeLenses(makeDoc(), {
    ...base,
    lastCoverage: new Map([['case_cov', { percent: 100, covered: 2, total: 2 }]]),
  });
  const covLens = withCov.find((l) => l.command.command === 'blackbox.runEntryByIndex');
  assert.match(covLens.command.title, /· 100%/);
  assert.match(covLens.command.tooltip, /line coverage 100% \(2\/2\)/);
  // 漂移：未跑过时用 $(warning) 标记，tooltip 说明
  const withDrift = ui.buildCodeLenses(makeDoc(), {
    ...base,
    lastDrift: new Map([['case_cov', 'drifted']]),
  });
  const driftLens = withDrift.find((l) => l.command.command === 'blackbox.runEntryByIndex');
  assert.match(driftLens.command.title, /\$\(warning\)/);
  assert.match(driftLens.command.tooltip, /source changed/);
  // 两者叠加
  const both = ui.buildCodeLenses(makeDoc(), {
    ...base,
    lastCoverage: new Map([['case_cov', { percent: 75, covered: 3, total: 4 }]]),
    lastDrift: new Map([['case_cov', 'drifted']]),
  });
  const bothLens = both.find((l) => l.command.command === 'blackbox.runEntryByIndex');
  assert.match(bothLens.command.title, /· 75%/);
  assert.match(bothLens.command.tooltip, /source changed/);
  // deps 缺省（旧调用方）不受影响
  const plain = ui.buildCodeLenses(makeDoc(), base);
  const plainLens = plain.find((l) => l.command.command === 'blackbox.runEntryByIndex');
  assert.match(plainLens.command.title, /\$\(play\) Reelcase: replay case_cov$/);
});

test('entryStateKey 用 Case 名做稳定键，index 重排后仍指向同一 Case', () => {
  assert.equal(ui.entryStateKey({ name: 'case_beta', index: 0 }), 'case_beta');
  assert.equal(ui.entryStateKey({ name: 'case_beta', index: 1 }), 'case_beta');
  assert.equal(ui.entryStateKey({ index: 3 }), 'entry_3');
  assert.equal(ui.entryStateKey(undefined), 'entry_0');
});

test('buildCodeLenses 全文只取一次；状态键按 Case 名而非 index 读取（S-UI-4/7）', () => {
  const src = 'def covered_fn(x):\n    return x\n';
  let getTextCalls = 0;
  const mockVscode = { Range: function Range(a, b, c, d) { this.startLine = a; this.startChar = b; this.endLine = c; this.endChar = d; } };
  const doc = {
    languageId: 'python',
    uri: { fsPath: 'C:/proj/src/main.py' },
    getText: () => { getTextCalls += 1; return src; },
  };
  // 大量条目 + 一次状态查询：旧实现每条 Case 都会再取一次全文并 split。
  const entries = Array.from({ length: 50 }, (_, i) => ({
    runnable: true, path: 'src/main.py', symbol: 'covered_fn', name: `case_${i}`, index: i,
  }));
  const lenses = ui.buildCodeLenses(doc, {
    vscode: mockVscode,
    root: 'C:/proj',
    lastStatus: { manifest_ok: true, entries },
    lastRunStatus: new Map([['case_7', 'fail'], [7, 'pass']]),
    lastCoverage: new Map([['case_7', { percent: 80, covered: 4, total: 5 }]]),
    lastDrift: new Map([['case_7', 'drifted']]),
  });
  assert.equal(getTextCalls, 1, 'provideCodeLenses 只能调用一次 document.getText()');
  const lens7 = lenses.find((l) => l.command.title.includes('case_7'));
  assert.ok(lens7, 'case_7 透镜缺失');
  assert.match(lens7.command.title, /\$\(x\)/);
  assert.match(lens7.command.title, /· 80%/);
  assert.match(lens7.command.tooltip, /source changed/);
  // 旧 index 键不应被误读为 case_7 的状态
  const lens6 = lenses.find((l) => l.command.title.includes('case_6'));
  assert.match(lens6.command.title, /\$\(play\)/);
});

test('v0.22.0: createProgressTracker 将 NDJSON 转为增量百分比，formatAiUsageSummary 格式化用量与降级', () => {
  const { createProgressTracker, formatAiUsageSummary } = require('../ui/progress');
  const reports = [];
  const lines = [];
  const tracker = createProgressTracker(
    { report: (item) => reports.push(item) },
    { appendLine: (line) => lines.push(line) },
  );
  tracker('[executing] 1/4 case_a', { type: 'progress', phase: 'executing', index: 1, total: 4, message: 'case_a' });
  tracker('[executing] 2/4 case_b', { type: 'progress', phase: 'executing', index: 2, total: 4, message: 'case_b' });
  tracker('plain fallback line', null);

  assert.equal(lines.length, 3);
  assert.deepEqual(reports[0], { message: '1/4 · case_a', increment: 25 });
  assert.deepEqual(reports[1], { message: '2/4 · case_b', increment: 25 });
  assert.deepEqual(reports[2], { message: 'plain fallback line' });

  const summary = formatAiUsageSummary({
    usage_summary: { total_tokens: 1200, calls: 3, estimated: true },
    fallback_profile: 'backup',
  });
  assert.match(summary, /1200 tokens/);
  assert.match(summary, /3 次调用/);
  assert.match(summary, /含估算/);
  assert.match(summary, /backup/);
});

test('v0.22.0: buildDebugConfig 构造 debugpy 启动配置，resolvePythonDebugType 探测扩展', () => {
  const { buildDebugConfig, resolvePythonDebugType } = require('../ui/debug');
  const cfg = buildDebugConfig({
    entryName: 'calc_case',
    manifestPath: '/repo/workbench.json',
    root: '/repo',
    extRoot: '/ext',
    pythonCommand: 'python3',
    debugType: 'debugpy',
    stopOnCall: true,
    existingPythonPath: '',
  });
  assert.equal(cfg.type, 'debugpy');
  assert.equal(cfg.request, 'launch');
  assert.equal(cfg.module, 'reelcase.blackbox.workbench');
  assert.deepEqual(cfg.args, ['debug', '/repo/workbench.json', '--case', 'calc_case', '--root', '/repo', '--stop-on-call']);
  assert.equal(cfg.justMyCode, false);
  assert.equal(cfg.subProcess, true);
  assert.equal(cfg.env.PYTHONPATH, '/ext');

  assert.deepEqual(
    resolvePythonDebugType({ extensions: { getExtension: (id) => (id === 'ms-python.debugpy' ? {} : undefined) } }),
    { type: 'debugpy', installed: true },
  );
  assert.deepEqual(
    resolvePythonDebugType({ extensions: { getExtension: (id) => (id === 'ms-python.python' ? {} : undefined) } }),
    { type: 'python', installed: true },
  );
  assert.deepEqual(
    resolvePythonDebugType({ extensions: { getExtension: () => undefined } }),
    { type: 'debugpy', installed: false },
  );
});

test('v0.22.0 边界: buildDebugConfig 保留已有 PYTHONPATH，createProgressTracker 防负增量与除零，CodeLens 含调试入口', () => {
  const path = require('path');
  const { buildDebugConfig } = require('../ui/debug');
  const { createProgressTracker, formatAiUsageSummary } = require('../ui/progress');

  const cfg = buildDebugConfig({
    entryName: 'c1',
    manifestPath: '/repo/workbench.json',
    root: '/repo',
    extRoot: '/ext',
    pythonCommand: 'python3',
    allowShaMismatch: true,
    existingPythonPath: '/custom/lib',
  });
  assert.equal(cfg.env.PYTHONPATH, `/ext${path.delimiter}/custom/lib`);
  assert.ok(cfg.args.includes('--allow-sha256-mismatch'));

  // Out-of-order / total=0 / empty lines
  const reports = [];
  const tracker = createProgressTracker({ report: (x) => reports.push(x) }, null);
  tracker('zero total', { type: 'progress', phase: 'executing', index: 1, total: 0, message: 'x' });
  tracker('step 2/4', { type: 'progress', phase: 'executing', index: 2, total: 4, message: 'b' });
  tracker('out-of-order 1/4', { type: 'progress', phase: 'executing', index: 1, total: 4, message: 'a' });
  assert.equal(reports[0].increment, undefined);
  assert.equal(reports[1].increment, 50);
  assert.equal(reports[2].increment, undefined); // never negative

  assert.equal(formatAiUsageSummary(null), '');
  assert.equal(formatAiUsageSummary({ usage_summary: { total_tokens: 0 } }), '');
  assert.match(formatAiUsageSummary({ fallback_used: 'local-backup' }), /local-backup/);

  // CodeLens includes debug lens for covered function
  const mockVscode = { Range: class { constructor(a, b, c, d) { this.a = a; this.b = b; this.c = c; this.d = d; } } };
  const doc = { languageId: 'python', uri: { scheme: 'file', fsPath: '/repo/app.py' }, getText: () => 'def foo():\n    return 1\n' };
  const lenses = ui.buildCodeLenses(doc, {
    root: '/repo',
    lastStatus: { manifest_ok: true, entries: [{ index: 0, name: 'foo_case', kind: 'ast_function', path: 'app.py', symbol: 'foo', runnable: true }] },
    lastRunStatus: new Map(),
    vscode: mockVscode,
  });
  assert.ok(lenses.some((l) => l.command.command === 'blackbox.runEntryByIndex'));
  assert.ok(lenses.some((l) => l.command.command === 'blackbox.debugEntryByIndex'));
});

test('v0.24.0: TestMessage.diff 解析、存活变异体装饰/Hover、StatementCoverage 与 package.json 原生声明', () => {
  const fs = require('fs');
  const path = require('path');
  const ux = require('../ui/ux-enhancements');

  // 1) parseExpectedActual & TestMessage.diff
  assert.deepEqual(ux.parseExpectedActual("期望 'ok:5'，实际 'ok:4'"), { expected: "'ok:5'", actual: "'ok:4'" });
  assert.deepEqual(ux.parseExpectedActual('expected 10, actual 20'), { expected: '10', actual: '20' });
  const diffCalls = [];
  const fakeVscode = {
    TestMessage: Object.assign(
      class { constructor(m) { this.message = m; } },
      { diff: (m, e, a) => { diffCalls.push({ m, e, a }); return { m, e, a, isDiff: true }; } },
    ),
    Range: class { constructor(a, b, c, d) { this.a = a; this.b = b; this.c = c; this.d = d; } },
    Position: class { constructor(l, c) { this.line = l; this.character = c; } },
    StatementCoverage: class { constructor(exec, pos) { this.executed = exec; this.location = pos; } },
    MarkdownString: class { constructor(v) { this.value = v; this.isTrusted = false; } },
    Hover: class { constructor(c) { this.contents = c; } },
    window: {
      createTextEditorDecorationType: (opts) => ({ opts, dispose() {} }),
      visibleTextEditors: [],
      onDidChangeActiveTextEditor: () => ({ dispose() {} }),
    },
    languages: {
      registerHoverProvider: (_sel, prov) => { fakeVscode._hover = prov; return { dispose() {} }; },
    },
  };
  const msg = ux.buildTestFailureMessage(fakeVscode, "期望 'ok:5'，实际 'ok:4'");
  assert.equal(msg.isDiff, true);
  assert.equal(diffCalls.length, 1);

  // 2) Mutant overlay decorations + hover card
  const decCalls = [];
  fakeVscode.window.visibleTextEditors = [{
    document: { uri: { fsPath: '/repo/pricing.py' } },
    setDecorations: (_type, ranges) => decCalls.push(ranges),
  }];
  const overlay = ux.createMutantOverlay({
    vscode: fakeVscode,
    context: { subscriptions: [] },
    normalizePath: (v) => String(v).replace(/\\/g, '/').toLowerCase(),
  });
  overlay.updateFromMutateResult({
    targets: [{
      path: '/repo/pricing.py',
      symbol: 'price',
      cases: ['price_pos'],
      survivors: [{ id: 'M1', line: 3, kind: 'compare_op', original: 'qty > 0', mutated: 'qty >= 0' }],
    }],
  });
  assert.equal(overlay.countForFile('/repo/pricing.py'), 1);
  assert.equal(decCalls.length, 1);
  assert.match(decCalls[0][0].renderOptions.after.contentText, /存活变异/);
  const hover = fakeVscode._hover.provideHover({ uri: { fsPath: '/repo/pricing.py' } }, { line: 2 });
  assert.ok(hover && hover.contents.isTrusted);
  assert.match(hover.contents.value, /blackbox\.refineCase/);

  // 3) StatementCoverage conversion
  const covDetails = ux.buildDetailedLineCoverage(fakeVscode, { covered_lines: [2, 3], missed_lines: [4] });
  assert.equal(covDetails.length, 3);
  assert.equal(covDetails[0].executed, 1);
  assert.equal(covDetails[2].executed, 0);

  // 4) package.json declares jsonValidation & viewsWelcome
  const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'package.json'), 'utf8'));
  assert.ok(Array.isArray(pkg.contributes.jsonValidation) && pkg.contributes.jsonValidation.length >= 2);
  assert.ok(Array.isArray(pkg.contributes.viewsWelcome) && pkg.contributes.viewsWelcome.length >= 1);
});

test('v0.24.0: createFileBadgeProvider 按 Flaky > 存活变异 > 漂移优先级标注文件角标，walkthroughs 声明齐全', () => {
  const fs = require('fs');
  const path = require('path');
  const { createFileBadgeProvider } = require('../ui/ux-enhancements');

  let registeredProvider = null;
  const fakeVscode = {
    EventEmitter: class { constructor() { this.event = () => ({ dispose() {} }); } fire() {} dispose() {} },
    ThemeColor: class { constructor(id) { this.id = id; } },
    window: {
      registerFileDecorationProvider: (prov) => { registeredProvider = prov; return { dispose() {} }; },
    },
  };
  const badges = createFileBadgeProvider({
    vscode: fakeVscode,
    context: { subscriptions: [] },
    normalizePath: (v) => String(v).replace(/\\/g, '/').toLowerCase(),
  });
  badges.setDrifted(['/repo/a.py']);
  assert.equal(badges.getBadge('/repo/a.py').badge, '⚠');
  badges.setMutants({ targets: [{ path: '/repo/a.py', survivors: [{ id: 'M1' }] }] });
  assert.equal(badges.getBadge('/repo/a.py').badge, '⚡');
  badges.setFlaky(['/repo/a.py']);
  assert.equal(badges.getBadge('/repo/a.py').badge, 'F');
  const dec = registeredProvider.provideFileDecoration({ fsPath: '/repo/a.py' });
  assert.equal(dec.badge, 'F');
  assert.match(dec.tooltip, /Flaky/);

  const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'package.json'), 'utf8'));
  assert.ok(Array.isArray(pkg.contributes.walkthroughs) && pkg.contributes.walkthroughs[0].steps.length === 4);
});
