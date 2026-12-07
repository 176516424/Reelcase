/**
 * 操作审计日志判别力测试（v0.24.4）。
 * 运行：node --test test/audit.test.js
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { createAuditLogger, summarizeParams } = require('../ui/audit');

function makeFs() {
  return {
    dirs: [],
    files: {},
    mkdirSync(p) { this.dirs.push(p); },
    appendFileSync(p, data) { this.files[p] = (this.files[p] || '') + data; },
  };
}

function auditPath(root) {
  return path.join(root, '.reelcase', 'audit.jsonl');
}

test('v0.24.4: 每次命令记录 ts/op/params/duration_ms/result，并同步到输出通道', async () => {
  const fs = makeFs();
  const lines = [];
  const root = 'C:/proj';
  const audit = createAuditLogger({
    getRoot: () => root,
    output: { appendLine: (s) => lines.push(s) },
    now: () => '2026-12-07T01:23:45.678Z',
    fileSystem: fs,
  });
  const wrapped = audit.wrap('blackbox.debugEntry', async (node) => ({ name: node.name }));
  const value = await wrapped({ name: 'auto_execute_upgrade', _entry: { index: 0, name: 'x' } });
  assert.deepEqual(value, { name: 'auto_execute_upgrade' });

  const raw = fs.files[auditPath(root)];
  assert.ok(raw, '必须落盘 audit.jsonl');
  const event = JSON.parse(raw.trim().split('\n')[0]);
  assert.equal(event.ts, '2026-12-07T01:23:45.678Z');
  assert.equal(event.op, 'blackbox.debugEntry');
  assert.equal(event.result, 'success');
  assert.ok(Number.isFinite(event.duration_ms));
  assert.ok(event.params && event.params.length > 0, '必须记录参数摘要');
  assert.ok(lines.some((l) => l.includes('[AUDIT]') && l.includes('blackbox.debugEntry')));
});

test('v0.24.4: 命令抛异常时记录 result=error + 脱敏后的错误摘要，并原样抛出', async () => {
  const fs = makeFs();
  const root = 'C:/proj';
  const audit = createAuditLogger({
    getRoot: () => root,
    fileSystem: fs,
    now: () => 'T',
    redact: (s) => String(s).replace(/SECRET/g, '<redacted>'),
  });
  const wrapped = audit.wrap('blackbox.runAll', async () => {
    throw new Error('token=SECRET123');
  });
  await assert.rejects(wrapped(), /token=SECRET123/);
  const event = JSON.parse(fs.files[auditPath(root)].trim());
  assert.equal(event.result, 'error');
  assert.ok(event.detail.includes('<redacted>'), '错误摘要必须脱敏');
  assert.ok(!event.detail.includes('SECRET'), '不得残留原文密钥');
});

test('v0.24.4: QuickPick/InputBox 返回 undefined 记为 cancelled，普通命令返回 undefined 仍记 success', async () => {
  const fs = makeFs();
  const root = 'C:/proj';
  const audit = createAuditLogger({ getRoot: () => root, fileSystem: fs, now: () => 'T' });
  await audit.wrap('blackbox.showQuickPick', async () => undefined)();
  await audit.wrap('blackbox.runAll', async () => undefined)();
  const events = fs.files[auditPath(root)].trim().split('\n').map((l) => JSON.parse(l));
  assert.equal(events[0].result, 'cancelled');
  assert.equal(events[1].result, 'success');
});

test('v0.24.4: 多条审计 append 不互相覆盖', async () => {
  const fs = makeFs();
  const root = 'C:/proj';
  const audit = createAuditLogger({ getRoot: () => root, fileSystem: fs, now: () => 'T' });
  for (let i = 0; i < 5; i += 1) {
    await audit.wrap(`op${i}`, async () => i)();
  }
  const events = fs.files[auditPath(root)].trim().split('\n').map((l) => JSON.parse(l));
  assert.equal(events.length, 5);
  assert.deepEqual(events.map((e) => e.op), ['op0', 'op1', 'op2', 'op3', 'op4']);
});

test('v0.24.4: 无工作区 / 落盘失败时降级到输出通道，不抛异常、不阻塞业务', async () => {
  const lines = [];
  const noRoot = createAuditLogger({ getRoot: () => '', output: { appendLine: (s) => lines.push(s) }, now: () => 'T' });
  const value = await noRoot.wrap('blackbox.runAll', async () => 'ok')();
  assert.equal(value, 'ok');
  assert.ok(lines.some((l) => l.includes('blackbox.runAll')));

  const brokenFs = { mkdirSync() {}, appendFileSync() { throw new Error('EACCES'); } };
  const warn = [];
  const degraded = createAuditLogger({
    getRoot: () => 'C:/proj',
    fileSystem: brokenFs,
    output: { appendLine: (s) => warn.push(s) },
    now: () => 'T',
  });
  const v2 = await degraded.wrap('blackbox.runAll', async () => 42)();
  assert.equal(v2, 42);
  assert.ok(warn.some((l) => l.includes('[AUDIT][WARN]')));
});

test('v0.24.4: summarizeParams 对 Uri / TreeItem / 大对象只取浅层字段并脱敏', () => {
  const redact = (s) => String(s).replace(/TOKEN/g, '<redacted>');
  const out = summarizeParams([
    { fsPath: 'C:/proj/TOKEN.py' },
    { label: 'TOKEN case', _entry: { index: 3, name: 'TOKEN_name' } },
    { big: 'x'.repeat(5000) },
  ], redact);
  assert.ok(!out.includes('TOKEN'), '参数摘要不得残留敏感词');
  assert.ok(out.includes('<redacted>'));
  assert.ok(out.length <= 1300, '大对象必须截断');
});

test('v0.24.5: summarizeParams 正确提取原型 getter 形式的 Uri.fsPath 并脱敏', () => {
  class FakeUri {
    constructor(p) { this._p = p; }
    get fsPath() { return this._p; }
  }
  const redact = (s) => String(s).replace(/SECRET/g, '<redacted>');
  const out = summarizeParams([new FakeUri('C:/proj/SECRET_mod.py')], redact);
  assert.ok(out.includes('C:/proj/<redacted>_mod.py'), `应提取原型 getter fsPath，实际：${out}`);
  assert.ok(!out.includes('SECRET'));
});

test('v0.25.0: audit.jsonl 超过 maxBytes 自动轮转，且 readAuditEvents 支持按 error/slow 筛选', async () => {
  const { readAuditEvents, AUDIT_DIR, AUDIT_FILE } = require('../ui/audit');
  const fs = require('fs');
  const os = require('os');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'rb-audit-rot-'));
  try {
    const audit = createAuditLogger({ getRoot: () => tmp, maxBytes: 180, maxFiles: 2, now: () => '2026-12-07T12:00:00Z' });
    await audit.wrap('blackbox.op1', async () => 'ok')();
    await audit.wrap('blackbox.op2', async () => 'ok')();
    await assert.rejects(() => audit.wrap('blackbox.failOp', async () => { throw new Error('boom'); })(), /boom/);
    const rotated = path.join(tmp, AUDIT_DIR, `${AUDIT_FILE}.1`);
    assert.ok(fs.existsSync(rotated), '超出 maxBytes 后应生成 audit.jsonl.1 轮转文件');

    audit.record('blackbox.slowOp', { duration_ms: 1500, result: 'success', detail: 'slow' });
    const allEvents = readAuditEvents(tmp, { limit: 10, filter: 'all' });
    assert.ok(allEvents.length >= 1);
    const slowEvents = readAuditEvents(tmp, { limit: 10, filter: 'slow' });
    assert.ok(slowEvents.some((e) => e.op === 'blackbox.slowOp'));
    const errEvents = readAuditEvents(tmp, { limit: 10, filter: 'error' });
    assert.ok(errEvents.every((e) => e.result === 'error'));
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
