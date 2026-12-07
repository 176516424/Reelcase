/**
 * 操作审计日志（v0.24.4+）。
 *
 * 目标：把「用户在 VS Code 里的每一步操作」记录成可时序复盘的结构化事件，
 * 解决旧版只有零散 appendLine、无时间戳、无结果配对，导致「点了没反应」类
 * 问题只能靠手工插桩才能定位的痛点。
 *
 * 设计约束：
 *  - 每条事件一行 JSON（jsonl），字段稳定：ts/op/params/duration_ms/result/detail。
 *  - 落盘用同步 append（fs.appendFileSync）：审计丢失比慢几毫秒更糟；单条 <2KB。
 *  - 复用 config.redactOutput 做脱敏，避免把 token/密钥写进工作区文件。
 *  - 任何内部异常都被吞掉（审计不能让业务命令崩），仅在输出通道留一行 [AUDIT][WARN]。
 *  - 工作区无 root / 不可写时自动降级为「仅输出通道」，不阻塞任何操作。
 */
const fs = require('fs');
const path = require('path');
const { redactOutput } = require('./config');

const AUDIT_DIR = '.reelcase';
const AUDIT_FILE = 'audit.jsonl';
const MAX_PARAMS_CHARS = 1200;
const MAX_DETAIL_CHARS = 600;
const DEFAULT_MAX_BYTES = 2 * 1024 * 1024;
const DEFAULT_MAX_FILES = 3;

function nowIso() {
  return new Date().toISOString();
}

function safeStringify(value) {
  if (value === undefined) return undefined;
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function truncate(text, limit) {
  if (typeof text !== 'string') return text;
  return text.length > limit ? `${text.slice(0, limit)}…(truncated)` : text;
}

/**
 * 从命令参数中提取可审计的摘要，避免把 VS Code Uri / 大对象整块写盘。
 * 只取原始类型的浅层字段，统一脱敏。
 */
function summarizeParams(args, redact) {
  const clean = (v) => {
    if (v === null || v === undefined) return v;
    const t = typeof v;
    if (t === 'string' || t === 'number' || t === 'boolean') {
      return redact(String(v));
    }
    if (Array.isArray(v)) {
      return v.slice(0, 20).map(clean);
    }
    if (typeof v === 'object') {
      // Uri 的 fsPath 常为原型 getter（不在 Object.keys 中），需先于通用浅拷贝处理。
      if (typeof v.fsPath === 'string') return redact(v.fsPath);
      const out = {};
      for (const key of Object.keys(v).slice(0, 20)) {
        const val = v[key];
        if (val === null || ['string', 'number', 'boolean'].includes(typeof val)) {
          out[key] = clean(val);
        } else if (key === 'uri' && val && typeof val.fsPath === 'string') {
          out[key] = redact(val.fsPath);
        } else if (key === '_entry' && val && typeof val === 'object') {
          out[key] = { name: redact(String(val.name || '')), index: val.index };
        }
      }
      if (!Object.keys(out).length && typeof v.label === 'string') {
        return { label: redact(v.label) };
      }
      return out;
    }
    return redact(safeStringify(v) || String(v));
  };

  try {
    const parts = (args || []).map(clean);
    let text = JSON.stringify(parts);
    if (text && text.length > MAX_PARAMS_CHARS) {
      text = `${text.slice(0, MAX_PARAMS_CHARS)}…(truncated)`;
    }
    return text;
  } catch {
    return '"<unserializable params>"';
  }
}

function rotateAuditIfNeeded(filePath, { maxBytes = DEFAULT_MAX_BYTES, maxFiles = DEFAULT_MAX_FILES, fileSystem = fs } = {}) {
  if (!maxBytes || maxBytes <= 0 || !maxFiles || maxFiles < 1) return;
  if (typeof fileSystem.statSync !== 'function' || typeof fileSystem.renameSync !== 'function') return;
  let size = 0;
  try {
    size = fileSystem.statSync(filePath).size || 0;
  } catch {
    return;
  }
  if (size < maxBytes) return;
  for (let i = maxFiles - 1; i >= 1; i -= 1) {
    const src = `${filePath}.${i}`;
    const dst = `${filePath}.${i + 1}`;
    try {
      if (typeof fileSystem.existsSync !== 'function' || fileSystem.existsSync(src)) {
        fileSystem.renameSync(src, dst);
      }
    } catch {
      // ignore missing/busy rotation slots
    }
  }
  try {
    fileSystem.renameSync(filePath, `${filePath}.1`);
  } catch {
    // ignore rotation failure so append still proceeds
  }
}

function readAuditEvents(root, { limit = 50, filter = 'all', fileSystem = fs } = {}) {
  if (typeof root !== 'string' || !root) return [];
  const filePath = path.join(root, AUDIT_DIR, AUDIT_FILE);
  let raw = '';
  try {
    raw = fileSystem.readFileSync(filePath, 'utf8');
  } catch {
    return [];
  }
  const parsed = [];
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    try {
      const ev = JSON.parse(trimmed);
      if (filter === 'error' && ev.result !== 'error') continue;
      if (filter === 'cancelled' && ev.result !== 'cancelled') continue;
      if (filter === 'slow' && !(Number(ev.duration_ms) >= 1000)) continue;
      parsed.push(ev);
    } catch {
      // skip corrupted line
    }
  }
  parsed.reverse();
  return parsed.slice(0, Math.max(1, Number(limit) || 50));
}

function createAuditLogger({
  getRoot,
  output,
  redact = redactOutput,
  now = nowIso,
  fileSystem = fs,
  maxBytes = DEFAULT_MAX_BYTES,
  maxFiles = DEFAULT_MAX_FILES,
}) {
  const enabled = () => {
    const root = typeof getRoot === 'function' ? getRoot() : getRoot;
    return typeof root === 'string' && root.length > 0;
  };

  const log = (event) => {
    const line = JSON.stringify(event);
    const root = typeof getRoot === 'function' ? getRoot() : getRoot;
    if (typeof root === 'string' && root.length > 0) {
      try {
        const dir = path.join(root, AUDIT_DIR);
        const filePath = path.join(dir, AUDIT_FILE);
        fileSystem.mkdirSync(dir, { recursive: true });
        rotateAuditIfNeeded(filePath, { maxBytes, maxFiles, fileSystem });
        fileSystem.appendFileSync(filePath, `${line}\n`, 'utf8');
      } catch (error) {
        if (output && typeof output.appendLine === 'function') {
          output.appendLine(`[AUDIT][WARN] 审计落盘失败：${redact(String(error && error.message || error))}`);
        }
      }
    }
    if (output && typeof output.appendLine === 'function') {
      const result = event.result ? `[${event.result}]` : '';
      output.appendLine(`[AUDIT] ${event.ts} ${event.op} ${result} ${event.duration_ms}ms ${event.detail || ''}`);
    }
  };

  /**
   * 包装一个命令 handler，记录开始/结束/耗时/结果与异常。
   * result 取值：success | error | cancelled | skipped。
   */
  const wrap = (op, handler) => {
    return async function auditedHandler(...args) {
      const start = Date.now();
      const ts = now();
      const params = summarizeParams(args, redact);
      let result = 'success';
      let detail = '';
      try {
        const value = await handler.apply(this, args);
        // VS Code 的 QuickPick / InputBox 被用户取消时返回 undefined。
        // 不把它一律当成功：显式标记以便复盘「用户点了但没继续」。
        if (value === undefined && /quickPick|inputBox|showMessage/i.test(op)) {
          result = 'cancelled';
        }
        if (value && typeof value === 'object' && value.cancelled === true) {
          result = 'cancelled';
        }
        return value;
      } catch (error) {
        result = 'error';
        detail = truncate(redact(String(error && error.message || error)), MAX_DETAIL_CHARS);
        throw error;
      } finally {
        const duration_ms = Date.now() - start;
        try {
          log({
            ts,
            op,
            params,
            duration_ms,
            result,
            detail: truncate(detail, MAX_DETAIL_CHARS),
          });
        } catch {
          // 双重保险：审计的任何异常都不能影响业务命令。
        }
      }
    };
  };

  /** 供命令内部主动补充一条审计事件（如回放汇总）。 */
  const record = (op, fields = {}) => {
    try {
      log({
        ts: now(),
        op,
        params: summarizeParams([fields.params], redact),
        duration_ms: Number.isFinite(fields.duration_ms) ? fields.duration_ms : 0,
        result: fields.result || 'info',
        detail: truncate(redact(safeStringify(fields.detail) || ''), MAX_DETAIL_CHARS),
      });
    } catch {
      // 审计异常不影响业务。
    }
  };

  return { wrap, record, enabled, AUDIT_DIR, AUDIT_FILE };
}

module.exports = {
  createAuditLogger,
  summarizeParams,
  readAuditEvents,
  rotateAuditIfNeeded,
  AUDIT_DIR,
  AUDIT_FILE,
  DEFAULT_MAX_BYTES,
  DEFAULT_MAX_FILES,
};
