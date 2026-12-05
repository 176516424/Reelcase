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
