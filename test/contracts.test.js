// L0 静态契约测试（Node 侧）：只用 node:assert / node:test / node:fs。
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, 'package.json'), 'utf8'));

const commands = pkg.contributes.commands;
const commandIds = commands.map((c) => c.command);

// 1. 命令清单无重复 id
test('commands have no duplicate ids', () => {
  const seen = new Set();
  for (const id of commandIds) {
    assert.equal(typeof id, 'string');
    assert.ok(id.length > 0, 'command id must be non-empty');
    assert.ok(!seen.has(id), `duplicate command id: ${id}`);
    seen.add(id);
  }
  assert.equal(seen.size, commandIds.length);
});

// 2. 每个 command 有非空 title
test('every command has a non-empty title', () => {
  for (const cmd of commands) {
    assert.equal(typeof cmd.title, 'string', `title missing for ${cmd.command}`);
    assert.ok(cmd.title.trim().length > 0, `empty title for ${cmd.command}`);
  }
});

// 3. configuration.properties 的 key 以 reelcase. 开头且 type 合法
test('configuration property keys are prefixed and types are valid', () => {
  const allowedTypes = new Set(['string', 'number', 'integer', 'boolean', 'array', 'object', 'null']);
  const props = pkg.contributes.configuration.properties;
  const keys = Object.keys(props);
  assert.ok(keys.length > 0, 'no configuration properties declared');
  for (const key of keys) {
    assert.ok(key.startsWith('reelcase.'), `bad configuration key: ${key}`);
    const type = props[key].type;
    const valid = Array.isArray(type)
      ? type.length > 0 && type.every((t) => allowedTypes.has(t))
      : allowedTypes.has(type);
    assert.ok(valid, `bad type for ${key}: ${JSON.stringify(type)}`);
  }
});

// 4. engines.vscode 满足 ^1.85.0 语义（caret 范围，major=1 且 minor>=85）
test('engines.vscode satisfies ^1.85.0', () => {
  const range = pkg.engines && pkg.engines.vscode;
  assert.equal(typeof range, 'string', 'engines.vscode missing');
  const match = /^\^(\d+)\.(\d+)\.(\d+)$/.exec(range);
  assert.ok(match, `engines.vscode is not a caret range: ${range}`);
  const major = Number(match[1]);
  const minor = Number(match[2]);
  assert.ok(
    major > 1 || (major === 1 && minor >= 85),
    `engines.vscode ${range} does not satisfy ^1.85.0`
  );
});

// 5. activationEvents 无重复项
test('activationEvents have no duplicates', () => {
  const events = pkg.activationEvents;
  assert.ok(Array.isArray(events) && events.length > 0);
  const seen = new Set();
  for (const event of events) {
    assert.ok(!seen.has(event), `duplicate activationEvent: ${event}`);
    seen.add(event);
  }
  assert.equal(seen.size, events.length);
});

// 6. menus 中 when 字符串非空且括号配对（简单计数）
test('menu when clauses are non-empty with balanced parentheses', () => {
  const menus = pkg.contributes.menus;
  let checked = 0;
  for (const [group, items] of Object.entries(menus)) {
    for (const item of items) {
      if (!Object.prototype.hasOwnProperty.call(item, 'when')) continue;
      const when = item.when;
      assert.equal(typeof when, 'string', `non-string when in ${group}`);
      assert.ok(when.trim().length > 0, `empty when in ${group}: ${JSON.stringify(item)}`);
      let depth = 0;
      for (const ch of when) {
        if (ch === '(') depth += 1;
        else if (ch === ')') depth -= 1;
        assert.ok(depth >= 0, `unbalanced ')' in when: ${when}`);
      }
      assert.equal(depth, 0, `unbalanced parentheses in when: ${when}`);
      checked += 1;
    }
  }
  assert.ok(checked > 0, 'no when clauses found (test would be vacuous)');
});
