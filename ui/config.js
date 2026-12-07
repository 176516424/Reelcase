/**
 * Blackbox Workbench（从 09_通用黑盒回放框架/vscode-extension 迁移）。
 *
 * 纯 Node 标准库，零 npm 依赖。与 Reelcase 一样通过 bridge.py 调 Python 核心：
 * 原插件直接 spawn workbench.py，这里把同样的参数映射为 blackbox_* JSON 命令，
 * 但 stdout 契约、命令 ID、引用四态与报告 Webview 行为保持不变。
 */
const fs = require('fs');
const os = require('os');
const path = require('path');

const DEFAULT_CONFIG = Object.freeze({
  manifest: 'workbench.json',
  refs: 'refs.json',
  python: 'python',
  workbenchScript: 'workbench.py',
  reportsDir: 'runs',
  frameworkConfig: 'framework_config.json',
});
const RUNTIME_CONFIG_FILE = '.blackboxrc';
const SHELL_METACHARS = /[&|;<>$]/;
const DRIVE_PREFIX = /^[a-zA-Z]:/;

function hasControlChars(value) {
  for (const char of value) {
    const code = char.codePointAt(0) || 0;
    if (code < 0x20 || code === 0x7f) return true;
  }
  return false;
}

function isValidBasename(value) {
  if (typeof value !== 'string' || value.length === 0) return false;
  if (value === '.' || value === '..' || value.includes('..')) return false;
  if (/[\\/]/.test(value)) return false;
  if (path.isAbsolute(value) || DRIVE_PREFIX.test(value)) return false;
  return !hasControlChars(value);
}

function isValidPythonCommand(value) {
  return typeof value === 'string'
    && value.trim().length > 0
    && !hasControlChars(value)
    && !SHELL_METACHARS.test(value);
}

/** 读取 <root>/.blackboxrc；任意非法整份回退，只给一条告警。 */
function loadConfig(root) {
  const fallback = (warnings) => ({ config: { ...DEFAULT_CONFIG }, warnings, explicit: { python: false } });
  if (!root) return fallback([]);
  const configPath = path.join(root, RUNTIME_CONFIG_FILE);
  let text;
  try {
    text = fs.readFileSync(configPath, 'utf8');
  } catch (error) {
    if (error && error.code === 'ENOENT') return fallback([]);
    return fallback([`Cannot read ${RUNTIME_CONFIG_FILE}; fell back to the default config.`]);
  }
  let parsed;
  try {
    parsed = JSON.parse(text.replace(/^\uFEFF/, ''));
  } catch {
    return fallback([`${RUNTIME_CONFIG_FILE} is not valid JSON; fell back to the default config.`]);
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    return fallback([`${RUNTIME_CONFIG_FILE} root must be a JSON object; fell back to the default config.`]);
  }
  const config = { ...DEFAULT_CONFIG };
  for (const field of ['manifest', 'refs', 'workbenchScript', 'reportsDir', 'frameworkConfig']) {
    if (parsed[field] === undefined) continue;
    if (!isValidBasename(parsed[field])) {
      return fallback([`${RUNTIME_CONFIG_FILE} field ${field} is invalid: only a single file name is allowed (no path separators, "..", or control characters); the whole file fell back to defaults.`]);
    }
    config[field] = parsed[field];
  }
  if (parsed.python !== undefined) {
    if (!isValidPythonCommand(parsed.python)) {
      return fallback([`${RUNTIME_CONFIG_FILE} field python is invalid: must be non-empty and contain no newlines, control characters, or shell metacharacters (& | ; < > $); the whole file fell back to defaults.`]);
    }
    config.python = parsed.python;
  }
  return { config, source: configPath, warnings: [], explicit: { python: parsed.python !== undefined } };
}

// ------------------------------------------------------------------ redaction
const GS_SCHEME = ['g', 's', ':', '/', '/'].join('');
const DEFAULT_REDACT_PATTERNS = [GS_SCHEME, 'private-key', '.pem', 'AKIA'];
const DEFAULT_REDACTION_PLACEHOLDER = '<REDACTED>';
let redactionRules = {
  patterns: DEFAULT_REDACT_PATTERNS,
  placeholder: DEFAULT_REDACTION_PLACEHOLDER,
};

function configureRedaction(root, config = DEFAULT_CONFIG) {
  redactionRules = {
    patterns: DEFAULT_REDACT_PATTERNS,
    placeholder: DEFAULT_REDACTION_PLACEHOLDER,
  };
  if (!root) return redactionRules;
  try {
    const parsed = JSON.parse(fs.readFileSync(path.join(root, config.frameworkConfig), 'utf8'));
    const patterns = Array.isArray(parsed.redact_patterns)
      ? parsed.redact_patterns.filter((p) => typeof p === 'string' && p.length > 0)
      : DEFAULT_REDACT_PATTERNS;
    const placeholder = typeof parsed.redaction_placeholder === 'string' && parsed.redaction_placeholder.length > 0
      ? parsed.redaction_placeholder
      : DEFAULT_REDACTION_PLACEHOLDER;
    redactionRules = {
      patterns: patterns.length ? patterns : DEFAULT_REDACT_PATTERNS,
      placeholder,
      source: path.join(root, config.frameworkConfig),
    };
  } catch {
    // 配置缺失/损坏时保持硬编码默认，脱敏能力不失效。
  }
  return redactionRules;
}

function redactOutput(text) {
  if (!text) return text;
  let result = text;
  for (const pattern of redactionRules.patterns) {
    if (pattern) result = result.split(pattern).join(redactionRules.placeholder);
  }
  return result;
}


module.exports = {
  DEFAULT_CONFIG,
  RUNTIME_CONFIG_FILE,
  SHELL_METACHARS,
  DRIVE_PREFIX,
  hasControlChars,
  isValidBasename,
  isValidPythonCommand,
  loadConfig,
  configureRedaction,
  redactOutput,
};
