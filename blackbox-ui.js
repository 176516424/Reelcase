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

// --------------------------------------------------------------- run contract
const HEAD_LINE = /^\[(PASS|FAIL)\]\s+(.+)$/;
const RUN_DIR = /\s{2,}run_dir=(.+)$/;
const CHECK_LINE = /^\s{2,}\[(PASS|FAIL)\]\s+([^:]+):\s*(.*)$/;
const REF_CHECK = /^\s{2,}ref_check:\s*(.*)$/;
const SUMMARY = /^汇总:\s*(\d+)\/(\d+)\s*通过/;

/** 解析 workbench.py run 的 stdout 契约（唯一进度契约，不做二次加工）。 */
function parseRunOutput(stdout) {
  const results = [];
  let current;
  let summary;
  for (const line of String(stdout).split(/\r?\n/)) {
    const head = HEAD_LINE.exec(line);
    if (head) {
      let rest = head[2].trim();
      let runDir;
      const dirMatch = RUN_DIR.exec(rest);
      if (dirMatch) {
        runDir = dirMatch[1].trim();
        rest = rest.slice(0, dirMatch.index).trim();
      }
      let reason;
      if (head[1] === 'FAIL') {
        const separator = rest.indexOf(': ');
        if (separator >= 0) {
          reason = rest.slice(separator + 2).trim();
          rest = rest.slice(0, separator).trim();
        }
      }
      current = {
        index: results.length,
        name: rest,
        status: head[1] === 'PASS' ? 'pass' : 'fail',
        runDir,
        reason,
        checks: [],
      };
      results.push(current);
      continue;
    }
    const check = CHECK_LINE.exec(line);
    if (check && current) {
      current.checks.push({
        status: check[1] === 'PASS' ? 'pass' : 'fail',
        name: check[2].trim(),
        detail: check[3].trim(),
      });
      continue;
    }
    const refCheck = REF_CHECK.exec(line);
    if (refCheck && current) {
      current.refCheck = refCheck[1].trim();
      continue;
    }
    const sum = SUMMARY.exec(line);
    if (sum) summary = { passed: Number(sum[1]), total: Number(sum[2]) };
  }
  return { results, summary };
}

function resolveRunDir(root, runDir, reportsDir = DEFAULT_CONFIG.reportsDir) {
  const base = path.resolve(root, reportsDir);
  const target = path.resolve(base, runDir);
  if (!path.isAbsolute(runDir)) {
    const relative = path.relative(base, target);
    if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) {
      throw new Error(`Illegal run directory: ${runDir}`);
    }
  }
  return target;
}

function listRunDirs(root, reportsDir = DEFAULT_CONFIG.reportsDir) {
  const base = path.resolve(root, reportsDir);
  let names;
  try {
    names = fs.readdirSync(base);
  } catch {
    return [];
  }
  const runs = [];
  for (const name of names) {
    const html = path.join(base, name, 'report.html');
    try {
      const stat = fs.statSync(html);
      if (stat.isFile()) runs.push({ name, mtime: stat.mtimeMs });
    } catch {
      // 无 report.html 的目录不是可打开报告。
    }
  }
  return runs.sort((a, b) => b.mtime - a.mtime);
}

function latestRunDir(root, reportsDir = DEFAULT_CONFIG.reportsDir) {
  const runs = listRunDirs(root, reportsDir);
  return runs.length ? runs[0].name : undefined;
}

// ------------------------------------------------------------------ editor UX
/** 在 Python 源码里找 def/async def 的行号（1-based）；找不到返回 undefined。 */
function findSymbolLine(sourceText, symbol) {
  if (typeof sourceText !== 'string' || typeof symbol !== 'string' || !symbol) return undefined;
  const escaped = symbol.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp(`^\\s*(?:async\\s+)?def\\s+${escaped}\\s*\\(`);
  const lines = sourceText.split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    if (re.test(lines[i])) return i + 1;
  }
  return undefined;
}

const DEF_LINE_RE = /^[ \t]*(?:async[ \t]+)?def[ \t]+([A-Za-z_]\w*)[ \t]*\(([^)]*)/;

/** 路径归一化（Windows 大小写不敏感），供 CodeLens 匹配文档与清单条目。 */
function normalizePath(value) {
  const resolved = path.resolve(value);
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}

/** 列出源码中全部 def 定义：[{name, params, line}]（含任意缩进，行号从 1 起）。 */
function listDefs(sourceText) {
  const defs = [];
  if (typeof sourceText !== 'string') return defs;
  sourceText.split(/\r?\n/).forEach((text, idx) => {
    const match = DEF_LINE_RE.exec(text);
    if (match) defs.push({ name: match[1], params: (match[2] || '').trim(), line: idx + 1 });
  });
  return defs;
}

/** 稳定状态键：Case 名优先（S-UI-4），无名字时回退到 index。 */
function entryStateKey(entry) {
  if (entry && typeof entry.name === 'string' && entry.name) return entry.name;
  return `entry_${entry && typeof entry.index === 'number' ? entry.index : 0}`;
}

/** 测试文件（test_*.py / *_test.py / conftest.py / tests 目录）不提供"生成"CodeLens。 */
function isTestLikeFile(filePath) {
  const base = path.basename(filePath || '');
  if (/^(test_.*|.*_test|conftest)\.py$/.test(base)) return true;
  return /(?:^|[\\/])tests?[\\/]/.test(filePath || '');
}

/** 未被清单覆盖的公开函数（下划线辅助函数与已覆盖符号剔除）。 */
function uncoveredDefs(sourceText, coveredNames) {
  const covered = coveredNames instanceof Set ? coveredNames : new Set(coveredNames || []);
  return listDefs(sourceText).filter((def) => !def.name.startsWith('_') && !covered.has(def.name));
}

/**
 * 构建 CodeLens（纯函数，供测试）：已覆盖函数 → 回放透镜（带上次结果标记、
 * 覆盖率与漂移标记）；未覆盖公开函数 → 生成透镜（测试文件除外）。
 * deps: { vscode, root, lastStatus, lastRunStatus, lastCoverage?, lastDrift? }
 *   lastCoverage: Map<entryStateKey, {percent, covered, total}>（回放覆盖率，v0.7.0）
 *   lastDrift:    Map<entryStateKey, status>（'ok'|'drifted'|'no-baseline'|'missing'，v0.7.0）
 */
function buildCodeLenses(document, deps) {
  const { vscode, root, lastStatus, lastRunStatus, lastCoverage, lastDrift } = deps;
  if (document.languageId !== 'python' || !root || !lastStatus || !lastStatus.manifest_ok) return [];
  const covMap = lastCoverage instanceof Map ? lastCoverage : new Map();
  const driftMap = lastDrift instanceof Map ? lastDrift : new Map();
  const docPath = normalizePath(document.uri.fsPath);
  // S-UI-7：全文只取一次，def -> line 索引预建后复用，避免每条 Case 重复 split。
  const sourceText = typeof document.getText === 'function' ? document.getText() : '';
  const defs = listDefs(sourceText);
  const lineBySymbol = new Map();
  for (const def of defs) {
    if (!lineBySymbol.has(def.name)) lineBySymbol.set(def.name, def.line);
  }
  const lenses = [];
  const covered = new Set();
  for (const entry of lastStatus.entries || []) {
    if (!entry.runnable || !entry.path || !entry.symbol) continue;
    const entryAbs = path.isAbsolute(entry.path) ? entry.path : path.join(root, entry.path);
    if (normalizePath(entryAbs) !== docPath) continue;
    const line = typeof entry.symbol === 'string' ? lineBySymbol.get(entry.symbol) : undefined;
    if (!line) continue;
    covered.add(entry.symbol);
    const key = entryStateKey(entry);
    const status = lastRunStatus.get(key);
    const drift = driftMap.get(key);
    const mark = status === 'pass' ? '$(check)'
      : status === 'fail' ? '$(x)'
        : drift === 'drifted' ? '$(warning)' : '$(play)';
    const label = status === 'pass' ? 'passed' : status === 'fail' ? 'failed' : 'not run yet';
    const cov = covMap.get(key);
    const covLabel = cov && typeof cov.percent === 'number' ? ` · ${cov.percent}%` : '';
    let tooltip = `Replay this blackbox case (last: ${label})`;
    if (drift === 'drifted') tooltip += ' · source changed since the case was registered (resync via "Resync Drifted Cases")';
    if (cov && typeof cov.percent === 'number') tooltip += ` · line coverage ${cov.percent}% (${cov.covered}/${cov.total})`;
    lenses.push({
      range: new vscode.Range(line - 1, 0, line - 1, 0),
      command: {
        title: `${mark} Reelcase: replay ${entry.name}${covLabel}`,
        command: 'blackbox.runEntryByIndex',
        arguments: [entry.index],
        tooltip,
      },
    });
  }
  // v0.6：未被清单覆盖的公开函数提供一键生成 CodeLens（测试文件除外）。
  if (!isTestLikeFile(document.uri.fsPath)) {
    for (const def of defs) {
      if (def.name.startsWith('_') || covered.has(def.name)) continue;
      lenses.push({
        range: new vscode.Range(def.line - 1, 0, def.line - 1, 0),
        command: {
          title: `$(add) Reelcase: 生成 Case ${def.name}`,
          command: 'blackbox.generateCaseForSymbol',
          arguments: [document.uri, def.name],
          tooltip: 'AI 生成黑盒 Case 草稿 → 静态补 include_refs → 请回放验证',
        },
      });
    }
  }
  return lenses;
}

/** 报告横幅里的清单文本可能来自 AI 生成内容：插入 HTML 前统一转义。 */
function escapeHtml(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * 报告 Webview 顶部横幅：列出失败条目并带 command: 跳源码链接。
 * entries: [{name, path, symbol, status, detail}]（path 为绝对路径）。
 */
function buildReportBanner(entries) {
  const failed = (entries || []).filter((e) => e && e.status === 'fail');
  const total = (entries || []).length;
  const head = `<b>Reelcase</b> · 本轮 ${total - failed.length}/${total} 通过`;
  if (!failed.length) {
    return `<div style="padding:6px 14px;background:#e6f4ea;border-bottom:1px solid #ccc;font-family:sans-serif;">${head} ✅</div>`;
  }
  const items = failed.map((e) => {
    const name = escapeHtml(e.name);
    const label = e.symbol
      ? `${name} ← ${escapeHtml(e.path)}::${escapeHtml(e.symbol)}`
      : name;
    let link = `<b>${label}</b>`;
    if (e.path) {
      const args = encodeURIComponent(JSON.stringify([e.path, e.line || 1]));
      link = `<a href="command:blackbox.openSource?${args}">${label}</a>`;
    }
    const detail = e.detail ? ` · ${escapeHtml(e.detail)}` : '';
    return `<li style="margin:2px 0;">${link}${detail}</li>`;
  }).join('');
  return `<div style="padding:6px 14px;background:#fdecea;border-bottom:1px solid #ccc;font-family:sans-serif;">`
    + `${head} · 点击失败条目跳转源码：<ul style="margin:4px 0 0 16px;padding:0;">${items}</ul></div>`;
}

/** 把横幅插进报告 HTML（紧跟 <body> 开标签之后）；无 body 标签则原样返回。 */
function injectReportBanner(html, banner) {
  const match = /<body[^>]*>/i.exec(html);
  if (!match) return html;
  return html.slice(0, match.index + match[0].length) + banner + html.slice(match.index + match[0].length);
}

// v0.16.0：把 AI 分诊结果渲染成报告横幅（放在 Reelcase 运行横幅之后）。
function buildAiAnalysisBanner(result, runDir) {
  if (!result) return '';
  const summary = escapeHtml(result.summary || '');
  const items = (result.per_case || []).map((c) => {
    const cat = escapeHtml(c.category || 'other');
    const cause = escapeHtml(c.cause || '');
    const action = escapeHtml(c.suggested_action || '');
    // v0.17.0：报告里的「重新生成」按钮，command URI 与现有 openSource 同一范式。
    const args = encodeURIComponent(JSON.stringify([{
      name: c.name || '', runDir: runDir || '',
    }]));
    const regen = `<a href="command:blackbox.regenerateCase?${args}" `
      + `title="按本次报错让 AI 重新生成该 Case" `
      + `style="margin-left:8px;white-space:nowrap;">重新生成此 Case</a>`;
    return `<li style="margin:4px 0;"><b>[${cat}]</b> ${escapeHtml(c.name || '')}`
      + (cause ? ` · ${cause}` : '')
      + (action ? `<div style="color:#555;">建议：${action}</div>` : '')
      + regen
      + '</li>';
  }).join('');
  const viewArgs = encodeURIComponent(JSON.stringify([runDir || '']));
  const viewLink = runDir
    ? `<a href="command:blackbox.showTriagePanel?${viewArgs}" `
      + `style="margin-left:10px;white-space:nowrap;">查看完整分析</a>`
    : '';
  return `<div style="padding:8px 14px;background:#f3f0ff;border-bottom:1px solid #ccc;`
    + `font-family:sans-serif;font-size:0.9rem;">`
    + `<b>AI 分析</b> · ${summary}${viewLink}`
    + (items ? `<ul style="margin:6px 0 2px;padding-left:20px;">${items}</ul>` : '')
    + '</div>';
}

/** v0.17.1：AI 分诊结果的专用面板 HTML——根因/建议直给，并带一键重生成入口。 */
function buildTriagePanelHtml(result, runDir) {
  const summary = escapeHtml((result && result.summary) || '');
  const items = (((result && result.per_case) || []).map((c) => {
    const name = escapeHtml(c.name || '');
    const cat = escapeHtml(c.category || 'other');
    const cause = escapeHtml(c.cause || '');
    const action = escapeHtml(c.suggested_action || '');
    const args = encodeURIComponent(JSON.stringify([{
      name: c.name || '', runDir: runDir || '',
    }]));
    return '<div class="case">'
      + '<div class="head"><b>' + name + '</b> <span class="cat">[' + cat + ']</span>'
      + '<a class="regen" href="command:blackbox.regenerateCase?' + args + '">按报错重新生成此 Case</a>'
      + '</div>'
      + '<div class="row"><span class="k">根因</span><span>' + (cause || '—') + '</span></div>'
      + '<div class="row"><span class="k">建议</span><span>' + (action || '—') + '</span></div>'
      + '</div>';
  })).join('') || '<p class="empty">没有失败项。</p>';
  return '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
    + '<title>AI 分诊结果</title><style>'
    + 'body{font-family:var(--vscode-font-family,sans-serif);font-size:var(--vscode-font-size,13px);'
    + 'color:var(--vscode-foreground,#333);background:var(--vscode-editor-background,#fff);'
    + 'padding:12px 18px;line-height:1.6}'
    + 'h1{font-size:1.2rem;margin:0 0 10px}'
    + '.summary{background:var(--vscode-textBlockQuote-background,#f3f0ff);'
    + 'border-left:3px solid #8878d8;padding:8px 12px;margin-bottom:14px}'
    + '.case{border:1px solid var(--vscode-panel-border,#ddd);border-radius:4px;padding:10px 12px;margin:8px 0}'
    + '.head{margin-bottom:6px}.cat{color:#8878d8;font-size:0.85rem}'
    + '.regen{float:right;text-decoration:none;color:var(--vscode-textLink-foreground,#0a5) }'
    + '.row{display:flex;gap:8px;margin:2px 0}.k{flex:0 0 36px;color:#888}'
    + '.empty{color:#888}'
    + '</style></head><body><h1>AI 分诊结果</h1>'
    + '<div class="summary">' + summary + '</div>' + items + '</body></html>';
}

// ------------------------------------------------------------------- activation
let vscode;

function errorText(error) {
  return error instanceof Error ? error.message : String(error);
}

function findRoot() {
  const folders = vscode.workspace.workspaceFolders || [];
  if (!folders.length) return undefined;
  for (const folder of folders) {
    const base = folder.uri.fsPath;
    const loaded = loadConfig(base);
    if (fs.existsSync(path.join(base, loaded.config.manifest))
      || fs.existsSync(path.join(base, DEFAULT_CONFIG.manifest))) {
      return { root: base, loaded };
    }
  }
  const fallbackRoot = folders[0].uri.fsPath;
  return { root: fallbackRoot, loaded: loadConfig(fallbackRoot) };
}

function createOutputChannel(name) {
  const base = vscode.window.createOutputChannel(name);
  const buffer = [];
  const wrap = {
    name: base.name,
    append(value) {
      const safe = redactOutput(value);
      for (const line of safe.split(/\r?\n/)) buffer.push(line);
      if (buffer.length > 500) buffer.splice(0, buffer.length - 500);
      base.append(safe);
    },
    appendLine(value) { this.append(String(value) + '\n'); },
    replace(value) {
      buffer.length = 0;
      this.append(value);
      base.replace(redactOutput(value));
    },
    clear() { buffer.length = 0; base.clear(); },
    show(...args) { return base.show(...args); },
    hide() { return base.hide(); },
    dispose() { buffer.length = 0; base.dispose(); },
    snapshot() { return [...buffer]; },
  };
  return wrap;
}

function precheckWorkbench(root, config, pythonCommand) {
  const { spawnSync } = require('child_process');
  const issues = [];
  let result;
  try {
    result = spawnSync(pythonCommand, ['--version'], {
      encoding: 'utf8', timeout: 5000, windowsHide: true,
    });
  } catch (error) {
    result = { error };
  }
  if (result.error || result.status !== 0) {
    issues.push(`"${pythonCommand}" not usable. Add Python 3 to PATH or set reelcase.pythonPath / .blackboxrc python.`);
  }
  const bundledWorkbench = path.join(__dirname, 'reelcase', 'blackbox', 'workbench.py');
  if (!fs.existsSync(path.join(root, config.workbenchScript)) && !fs.existsSync(bundledWorkbench)) {
    issues.push(`Cannot find ${config.workbenchScript}: the workspace folder should be the framework root (current: ${redactOutput(root)}).`);
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(path.join(root, config.frameworkConfig), 'utf8'));
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      throw new Error('root must be a JSON object');
    }
  } catch {
    issues.push(`${config.frameworkConfig} is missing or unparseable: check that the file is valid JSON and retry.`);
  }
  return { ok: issues.length === 0, issues };
}

/** 写临时清单（系统临时目录，跑完即删；不改动 workbench.json）。 */
function writeTempManifest(manifestPath, entries, manifestName) {
  const raw = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  const rawEntries = Array.isArray(raw.entries) ? raw.entries : [];
  const wanted = new Set(entries.map((entry) => entry.index));
  const selected = rawEntries.filter((_entry, index) => wanted.has(index));
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'blackbox-workbench-'));
  const tempPath = path.join(tempDir, manifestName);
  fs.writeFileSync(tempPath, JSON.stringify({ ...raw, entries: selected }, null, 2), 'utf8');
  return tempPath;
}

/**
 * 激活 Blackbox Workbench。callBridge 来自 extension.js，保持 Reelcase 的单一 Python 子进程入口。
 */
async function activateBlackbox(context, callBridge, vscodeApi, pythonCommand) {
  vscode = vscodeApi;
  let located = findRoot();
  let root = located && located.root;
  let config = located ? located.loaded.config : { ...DEFAULT_CONFIG };
  let warnings = located ? located.loaded.warnings : [];
  let configSource = located ? located.loaded.source : undefined;
  // 解释器与框架根必须来自同一份 .blackboxrc；显式值即使等于默认值也要生效。
  const effectivePython = () =>
    (located && located.loaded.explicit.python ? config.python : pythonCommand());

  configureRedaction(root, config);
  const output = createOutputChannel('Blackbox Workbench');
  context.subscriptions.push(output);
  if (configSource) output.appendLine(`Configuration loaded: ${configSource}`);
  for (const warning of warnings) output.appendLine(`[WARN] ${warning}`);

  let manifestPath = root ? path.join(root, config.manifest) : '';
  let running = false;
  let lastStatus;
  const lastReports = new Map();
  const entryData = new Map();
  // S-UI-4：状态键统一用 entryStateKey(entry)（Case 名优先），index 会被清单重排改变。
  const lastRunStatus = new Map();   // entryStateKey -> 'pass' | 'fail'（本轮会话内）
  const runEntriesByDir = new Map(); // runDir -> [{name,path,symbol,status,detail,line}]
  const lastCoverage = new Map();    // entryStateKey -> {percent, covered, total}（v0.7.0 覆盖率）
  const lastDrift = new Map();       // entryStateKey -> 'ok'|'drifted'|'no-baseline'|'missing'（v0.7.0 Case diffing）
  const lastFailures = [];           // 最近一次回放的失败明细（name/path/symbol/status/detail），供 AI 分诊（v0.11.0）
  let lastSummary;
  let currentReportPanel;            // S-UI-8：报告 Webview 单例，复用 + relocate 时 dispose
  const aiAnalysisCache = new Map(); // v0.16.0：runDir -> AI 分析结果（避免重复调用消耗 token）
  let currentTriagePanel;            // v0.17.1：分诊结果面板单例
  const codeLensEmitter = new vscode.EventEmitter();

  /** entry -> 绝对路径 + symbol 行号；供跳转/CodeLens 共用。 */
  const entrySource = (entry, text) => {
    if (!entry || !entry.path || !entry.symbol) return undefined;
    const abs = path.isAbsolute(entry.path) ? entry.path : path.join(root || '', entry.path);
    const source = text !== undefined ? text : (() => {
      try { return fs.readFileSync(abs, 'utf8'); } catch { return undefined; }
    })();
    const line = source !== undefined ? findSymbolLine(source, entry.symbol) : undefined;
    return { abs, line };
  };

  const setRunning = async (value) => {
    running = value;
    await vscode.commands.executeCommand('setContext', 'blackbox.running', value);
  };
  void setRunning(false);
  void vscode.commands.executeCommand(
    'setContext', 'blackbox.hasManifest', Boolean(root && fs.existsSync(manifestPath)),
  );

  const applyPrecheck = () => {
    if (!root) return;
    const precheck = precheckWorkbench(root, config, effectivePython());
    if (!precheck.ok) {
      const message = precheck.issues.join('\n');
      output.appendLine(`[ERROR] Workbench precheck failed: ${message}`);
      void vscode.window.showErrorMessage(message);
    }
  };
  applyPrecheck();

  /** AI 在项目根生成清单后，把活动根切到该项目，无需用户重载窗口。 */
  const relocate = (targetRoot) => {
    located = { root: targetRoot, loaded: loadConfig(targetRoot) };
    root = targetRoot;
    config = located.loaded.config;
    warnings = located.loaded.warnings;
    configSource = located.loaded.source;
    manifestPath = path.join(root, config.manifest);
    configureRedaction(root, config);
    // 切根后不能把上一项目的诊断/覆盖率/失败明细带进新项目。
    lastRunStatus.clear();
    runEntriesByDir.clear();
    lastSummary = undefined;
    clearDiagnostics();
    lastCoverage.clear();
    lastFailures.length = 0;
    lastReports.clear();
    snapshotDiffs.clear();
    // S-UI-8：切根后旧项目的报告面板不能继续复用。
    if (currentReportPanel) {
      currentReportPanel.dispose();
      currentReportPanel = undefined;
    }
    if (currentTriagePanel) {
      currentTriagePanel.dispose();
      currentTriagePanel = undefined;
    }
    aiAnalysisCache.clear(); // v0.16.0：AI 分析缓存按项目隔离
    rebuildWatchers();
    output.appendLine(`Active workbench root: ${root}`);
    applyPrecheck();
    codeLensEmitter.fire();
  };

  // -------------------------------------------------------- tree data providers
  function makeTreeProvider(kind) {
    const emitter = new vscode.EventEmitter();
    const provider = {
      records: [],
      error: undefined,
      onDidChangeTreeData: emitter.event,
      getTreeItem(element) { return element; },
      getChildren(element) {
        if (element) return [];
        if (this.error && this.records.length === 0) return [];
        const nodes = this.records.map((record) => {
          const item = new vscode.TreeItem(kind === 'refs' ? record.label : record.name);
          item.collapsibleState = vscode.TreeItemCollapsibleState.None;
          item.description = kind === 'refs' ? `${record.label} · ${record.id || ''}` : (record.description || '');
          item.iconPath = new vscode.ThemeIcon(kind === 'refs' ? record.icon : record.icon);
          item.contextValue = kind === 'refs' ? `blackboxRef.${record.status}` : `blackboxEntry.${record.runnable ? 'runnable' : 'blocked'}`;
          item.tooltip = kind === 'refs'
            ? `Path: ${record.path}\nRegistered SHA256: ${record.registered_sha256 || '-'}\nCurrent SHA256: ${record.current_sha256 || '-'}`
            : `Index: ${record.index}\nPath type: ${record.path_type}\n${record.reason || ''}`;
          if (kind === 'refs') item.resourceUri = vscode.Uri.file(record.path);
          if (kind === 'entries' && record.runnable) {
            item.command = {
              command: 'blackbox.runEntryByIndex',
              title: 'Run this entry',
              arguments: [record.index],
            };
          }
          if (kind === 'entries') {
            item._entry = record;
          } else {
            item._record = record;
          }
          return item;
        });
        if (this.error) {
          const messageItem = new vscode.TreeItem(this.error);
          messageItem.iconPath = new vscode.ThemeIcon('info');
          nodes.unshift(messageItem);
        }
        return nodes;
      },
      update(status) {
        if (!status.manifest_ok && !this.records.length) {
          this.error = 'Manifest validation failed; status may be incomplete';
        } else {
          this.error = undefined;
          if (kind === 'refs') {
            this.records = (status.refs || []).map((r) => ({
              ...r,
              label: { ok: '✅ In sync', mismatch: '⚠️ SHA256 mismatch', missing: '❌ File missing', unregistered: '➕ Not registered' }[r.status] || r.status,
              icon: { ok: 'check', mismatch: 'warning', missing: 'error', unregistered: 'add' }[r.status] || 'info',
            }));
          } else {
            this.records = (status.entries || []).map((e) => {
              const drift = lastDrift.get(entryStateKey(e));
              const driftNote = drift === 'drifted' ? ' · ⚠ source changed' : '';
              return {
                ...e,
                name: e.name || `entry_${e.index + 1}`,
                description: e.runnable
                  ? ((e.path_type === 'scenario' ? 'scenario' : (e.kind || '')) + driftNote)
                  : (e.reason || 'not runnable'),
                icon: e.runnable ? 'play-circle' : 'warning',
              };
            });
          }
        }
        emitter.fire();
      },
      setError(message) { this.records = []; this.error = message; emitter.fire(); },
      dispose() { emitter.dispose(); },
    };
    return provider;
  }

  const refsProvider = makeTreeProvider('refs');
  const entriesProvider = makeTreeProvider('entries');
  context.subscriptions.push(refsProvider, entriesProvider);
  context.subscriptions.push(
    vscode.window.createTreeView('blackboxRefs', { treeDataProvider: refsProvider }),
    vscode.window.createTreeView('blackboxEntries', { treeDataProvider: entriesProvider }),
  );

  // --------------------------------------------------------------- Testing API
  const controller = vscode.tests.createTestController('blackboxWorkbench', 'Blackbox Workbench');
  context.subscriptions.push(controller);
  controller.createRunProfile(
    'Run Manifest',
    vscode.TestRunProfileKind.Run,
    async (request, token) => {
      if (!requireRoot()) return;
      const requested = [];
      if (request.include) {
        const visit = (item) => {
          if (request.exclude && request.exclude.includes(item)) return;
          if (item.children.size > 0) item.children.forEach(visit);
          else requested.push(item);
        };
        request.include.forEach(visit);
      }
      await execute(requested.length ? requested : undefined, request, token);
    },
    true,
  );

  function refreshTesting(status) {
    const oldIds = [];
    controller.items.forEach((item) => oldIds.push(item.id));
    oldIds.forEach((id) => controller.items.delete(id));
    entryData.clear();
    for (const entry of (status && status.entries) || []) {
      const id = `entry_${entry.index}`;
      const rawPath = entry.path
        ? (path.isAbsolute(entry.path) ? entry.path : path.join(root || '', entry.path))
        : (entry.scenario ? path.join(root || '', entry.scenario) : undefined);
      const item = controller.createTestItem(
        id, entry.name || id,
        rawPath ? vscode.Uri.file(rawPath) : undefined,
      );
      item.description = [entry.kind || 'scenario', entry.path_type].filter(Boolean).join(' · ')
        + (entry.extends ? ` · ↳ ${entry.extends}` : '');
      if (lastDrift.get(entryStateKey(entry)) === 'drifted') {
        item.description += ' · ⚠ source changed';
      }
      entryData.set(item, entry);
      controller.items.add(item);
    }
  }

  const requireRoot = () => {
    if (!root) {
      void vscode.window.showWarningMessage(`No workspace folder found; cannot locate ${config.manifest}.`);
    }
    return root;
  };

  // v0.21.0：结构化进度（NDJSON 第二参数）显示 index/total；纯文本行忽略，
  // 因为调用方已在结果里逐行 append stdout/stderr，避免重复输出。
  const bbProgress = (_text, payload) => {
    if (!payload || payload.type !== 'progress') return;
    const part = payload.index != null && payload.total != null
      ? ` ${payload.index}/${payload.total}` : '';
    output.appendLine(`[${payload.phase || 'progress'}]${part} ${payload.message || ''}`);
  };
  const bbCall = (cmd, extra = {}) => callBridge({ cmd, root, ...extra }, bbProgress, effectivePython());

  /**
   * 统一节点解析：面板 TreeItem / Testing TestItem / CodeAction {name} 载荷 → 清单条目。
   * 优先级：TreeItem._entry > entryData(TestItem) > {name} 按名索引 > {index} 按序索引。
   * 返回 undefined 时由调用方回退到 QuickPick（真正的「用户未选中」场景）。
   */
  const resolveEntryNode = (node) => {
    if (!node || typeof node !== 'object') return undefined;
    if (node._entry) return node._entry;
    if (entryData.has(node)) return entryData.get(node);
    const entries = (lastStatus && lastStatus.entries) || [];
    if (typeof node.name === 'string' && node.name) {
      const byName = entries.find((e) => e.name === node.name);
      if (byName) return byName;
      for (const entry of entryData.values()) {
        if (entry.name === node.name) return entry;
      }
      // 灯泡载荷只带 name：清单尚未刷新时仍按名字调用，保持原有行为。
      return { name: node.name };
    }
    if (typeof node.index === 'number') {
      const byIndex = entries.find((e) => e.index === node.index);
      if (byIndex) return byIndex;
    }
    return undefined;
  };

  /** 把解析出的条目映射回 Testing 树的 TestItem（execute 只接受 TestItem）。 */
  const itemForEntry = (entry) => {
    if (!entry) return undefined;
    const items = [];
    controller.items.forEach((item) => items.push(item));
    return items.find((item) => {
      const candidate = entryData.get(item);
      return candidate && candidate.index === entry.index;
    });
  };

  /** 清单/引用文件 watcher：relocate 换根后按新 config 重建。 */
  let watchers = [];
  let pendingRefresh = false;
  const rebuildWatchers = () => {
    for (const watcher of watchers) watcher.dispose();
    watchers = [];
    for (const fileName of [config.manifest, config.refs]) {
      const watcher = vscode.workspace.createFileSystemWatcher(`**/${fileName}`);
      // S-UI-2：回放期间刷新会重建 entryData，先把请求入队，回放结束后统一刷新一次。
      const refresh = () => {
        if (running) {
          pendingRefresh = true;
          output.appendLine('Manifest changed during replay; refresh queued until the run finishes.');
          return;
        }
        void refreshAll();
      };
      watchers.push(watcher);
      context.subscriptions.push(
        watcher,
        watcher.onDidChange(refresh),
        watcher.onDidCreate(refresh),
        watcher.onDidDelete(refresh),
      );
    }
  };

  /** 写清单类命令与回放互斥：回放中禁止并发改写 workbench.json。 */
  const guardNotRunning = () => {
    if (running) {
      void vscode.window.showWarningMessage('A run is already in progress; please wait for it to finish.');
      return false;
    }
    return true;
  };

  /** CodeLens/命令入口：为指定文件的函数生成黑盒 Case（生成闭环：草稿→include_refs→自愈→写盘）。 */
  const generateCaseForSymbol = async (uriArg, symbol) => {
    if (!guardNotRunning()) return;
    const target = uriArg && uriArg.fsPath ? uriArg.fsPath : uriArg;
    if (!target || !symbol) {
      void vscode.window.showWarningMessage('Reelcase：请从 CodeLens 或命令面板触发生成。');
      return;
    }
    if (!requireRoot()) return;
    output.show(true);
    output.appendLine(`AI 为 ${path.basename(target)}::${symbol} 生成黑盒 Case 草稿`);
    try {
      const result = await bbCall('blackbox_generate_case', {
        manifest: manifestPath,
        path: target,
        symbol,
        // v0.17.6：草稿写盘前先回放验证；失败时允许后端调 AI 原位修复（≤2 轮）。
        ai_repair: true,
      });
      output.appendLine(`已生成 Case「${result.name}」→ ${result.manifest}`);
      if (result.replay) {
        output.appendLine(result.replay.passed
          ? '✅ 写盘前回放验证通过'
          : `⚠ 写盘前回放验证未通过：${String(result.replay.error || '').slice(0, 300)}`);
      }
      if (result.ai_repair && result.ai_repair.attempts) {
        for (const attempt of result.ai_repair.attempts) {
          output.appendLine(`  [AI 修复 round ${attempt.round}] ${String(attempt.error || 'ok').slice(0, 300)}`);
        }
      }
      if (result.warning) output.appendLine(`⚠ ${result.warning}`);
      if (result.entry && result.entry.include_refs) {
        output.appendLine('静态检测到模块级符号引用，已自动补 include_refs');
      }
      await refreshAll();
      const replayOk = !result.replay || result.replay.passed;
      const choice = await vscode.window.showInformationMessage(
        replayOk
          ? `Reelcase：Case「${result.name}」已写入，写盘前回放验证通过。`
          : `Reelcase：Case「${result.name}」草稿已写入，但回放未通过——可右键「AI Regenerate Case from Failure」修复。`,
        '打开 workbench.json',
      );
      if (choice === '打开 workbench.json' && vscode.workspace.openTextDocument) {
        const doc = await vscode.workspace.openTextDocument(result.manifest);
        await vscode.window.showTextDocument(doc);
      }
    } catch (error) {
      const message = errorText(error);
      output.appendLine(`[ERROR] ${message}`);
      output.show(true);
      void vscode.window.showErrorMessage(`生成 Case 失败：${message}`);
    }
  };

  // ------------------------------------------------------------ status bar
  const statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 90);
  statusBar.name = 'Reelcase';
  statusBar.command = 'blackbox.runAll';
  context.subscriptions.push(statusBar);
  const updateStatusBar = () => {
    const entries = (lastStatus && lastStatus.entries) || [];
    const runnable = entries.filter((entry) => entry.runnable).length;
    if (!root || !entries.length) {
      statusBar.text = '$(beaker) Reelcase';
      statusBar.tooltip = manifestPath || 'No workbench manifest found';
      statusBar.show();
      return;
    }
    const last = lastSummary ? ` · ${lastSummary.passed}/${lastSummary.total}` : '';
    statusBar.text = `$(beaker) Reelcase ${runnable}/${entries.length}${last}`;
    statusBar.tooltip = new vscode.MarkdownString(
      `**Reelcase Workbench**\n\nManifest: \`${manifestPath}\`\n\n`
      + `${runnable}/${entries.length} entries runnable`
      + (lastSummary ? ` · last run: ${lastSummary.passed}/${lastSummary.total} passed` : ' · not run yet')
      + '\n\nClick to run all entries.',
    );
    statusBar.show();
  };

  // -------------------------------------------------------------- code lens
  const codeLensProvider = {
    onDidChangeCodeLenses: codeLensEmitter.event,
    provideCodeLenses(document) {
      return buildCodeLenses(document, {
        vscode, root, lastStatus, lastRunStatus, lastCoverage, lastDrift,
      });
    },
  };
  context.subscriptions.push(
    vscode.languages.registerCodeLensProvider({ language: 'python' }, codeLensProvider),
    codeLensEmitter,
  );

  // --------------------------------------------- diagnostics + quick fixes (v0.13.0)
  // 回放失败断言注册为标准诊断：红波浪线 + Problems 面板汇总 + F8 跳转；
  // 光标放诊断行时灯泡给一键动作（Re-bless / AI 修桩 / AI 编辑 / AI 分诊）。
  const diagCollection = vscode.languages.createDiagnosticCollection('Reelcase');
  context.subscriptions.push(diagCollection);

  const clearDiagnostics = () => {
    diagCollection.clear();
  };

  /**
   * 失败明细按规范化路径归组（同一源文件多条失败必须落在同一个 Uri 上）。
   * 返回 Map<normalizedPath, {uri, diags}>，每个路径只构造一次 Uri。
   */
  const groupDiagnosticsByPath = (runEntryInfo) => {
    const byPath = new Map();
    for (const info of runEntryInfo || []) {
      if (!info.path || info.status === 'pass') continue;
      const line = info.line || 1;
      const diag = new vscode.Diagnostic(
        new vscode.Range(line - 1, 0, line - 1, 200),
        `Case「${info.name}」回放失败：${info.detail || info.status}`,
        vscode.DiagnosticSeverity.Error,
      );
      diag.source = 'Reelcase';
      diag.code = info.name;
      const key = normalizePath(info.path);
      let bucket = byPath.get(key);
      if (!bucket) {
        bucket = { uri: vscode.Uri.file(info.path), diags: [] };
        byPath.set(key, bucket);
      }
      bucket.diags.push(diag);
    }
    return byPath;
  };

  const setDiagnosticsFromRun = (runEntryInfo) => {
    clearDiagnostics();
    const byPath = groupDiagnosticsByPath(runEntryInfo);
    for (const { uri, diags } of byPath.values()) diagCollection.set(uri, diags);
  };

  context.subscriptions.push(
    vscode.languages.registerCodeActionsProvider(
      { language: 'python' },
      {
        provideCodeActions(document, range, codeActionContext) {
          // S-UI-5：清单坏掉时不再对已失效的 Case 给出灯泡动作。
          if (!lastStatus) return [];
          const actions = [];
          for (const diag of codeActionContext.diagnostics || []) {
            if (diag.source !== 'Reelcase' || !diag.code) continue;
            const name = String(diag.code);
            const mk = (title, command, arg) => {
              const action = new vscode.CodeAction(title, vscode.CodeActionKind.QuickFix);
              action.command = { command, title, arguments: [arg] };
              return action;
            };
            actions.push(mk(`Reelcase: 采纳实际输出 (Re-bless)「${name}」`, 'blackbox.blessCase', { name }));
            actions.push(mk(`Reelcase: AI 修桩「${name}」`, 'blackbox.healStub', { name }));
            actions.push(mk(`Reelcase: AI 编辑 Case「${name}」`, 'blackbox.editCase', { name }));
            actions.push(mk('Reelcase: AI 分诊全部失败项', 'blackbox.triageFailures', undefined));
          }
          return actions;
        },
      },
      { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] },
    ),
  );

  // ---------------------------------------------------- snapshot diff (v0.13.0)
  // 快照基线 vs 实际输出用 vscode.diff 原生左右分栏打开；两侧内容走虚拟文档。
  const snapshotDiffs = new Map(); // virtual path -> text
  const snapshotProvider = vscode.workspace.registerTextDocumentContentProvider(
    'reelcase-snapshot',
    { provideTextDocumentContent: (uri) => snapshotDiffs.get(uri.path) || '' },
  );
  context.subscriptions.push(snapshotProvider);

  const refreshAll = async () => {
    void vscode.commands.executeCommand(
      'setContext', 'blackbox.hasManifest', Boolean(root && fs.existsSync(manifestPath)),
    );
    if (!root) {
      refsProvider.setError('No workspace folder found');
      entriesProvider.setError('No workspace folder found');
      refreshTesting({ manifest_ok: false, entries: [] });
      updateStatusBar();
      return;
    }
    try {
      const result = await bbCall('blackbox_refs_status', { manifest: manifestPath });
      if (result.code !== 0 || !result.stdout.trim()) {
        throw new Error(result.stderr.trim() || `refs-status exit code ${result.code}`);
      }
      const status = JSON.parse(result.stdout.trim().split(/\r?\n/)[0]);
      lastStatus = status;
      // Case diffing（v0.7.0）：源码 SHA 漂移只读检测（不改清单，重登记走 resyncCases）。
      lastDrift.clear();
      try {
        const drift = await bbCall('blackbox_case_drift', { manifest: manifestPath });
        for (const item of drift.entries || []) lastDrift.set(entryStateKey(item), item.status);
      } catch (driftError) {
        output.appendLine(`[WARN] drift check failed: ${errorText(driftError)}`);
      }
      // v0.17.7：按现存 entries 裁剪陈旧缓存——Case 被清空/删除后，
      // 运行状态、报告入口、覆盖率、失败明细不能继续指向已删除的 Case，
      // 否则 Testing 结果与 Problems 会显示"已不存在"的 Case。
      const validKeys = new Set((status.entries || []).map(entryStateKey));
      const pruneStale = (map) => {
        for (const key of [...map.keys()]) if (!validKeys.has(key)) map.delete(key);
      };
      pruneStale(lastRunStatus);
      pruneStale(lastReports);
      pruneStale(lastCoverage);
      if (lastFailures.length) {
        const validNames = new Set((status.entries || []).map((e) => e.name));
        const kept = lastFailures.filter((f) => validNames.has(f.name));
        lastFailures.length = 0;
        lastFailures.push(...kept);
      }
      if (validKeys.size === 0) clearDiagnostics();
      refsProvider.update(status);
      entriesProvider.update(status);
      refreshTesting(status);
      updateStatusBar();
      codeLensEmitter.fire();
      output.appendLine(`Workbench loaded: ${(status.entries || []).length} entries, ${(status.refs || []).length} refs from ${manifestPath}`);
      if (!status.manifest_ok) {
        output.appendLine('Manifest validation failed; test tree and reference status may be incomplete.');
      }
    } catch (error) {
      lastStatus = undefined;
      // S-UI-5：清单坏掉时同步清掉旧诊断/失败明细/状态键，避免灯泡与分诊作用在已删 Case 上。
      clearDiagnostics();
      lastFailures.length = 0;
      lastRunStatus.clear();
      lastCoverage.clear();
      lastReports.clear();
      runEntriesByDir.clear();
      const message = errorText(error);
      refsProvider.setError(message);
      entriesProvider.setError(message);
      refreshTesting({ manifest_ok: false, entries: [] });
      updateStatusBar();
      output.appendLine(`[ERROR] ${message}`);
    }
  };

  const confirmOverride = async () => {
    const hasMismatch = (lastStatus && lastStatus.refs || []).some((r) => r.status === 'mismatch');
    if (!hasMismatch) return false;
    let manifestOptions;
    try {
      manifestOptions = JSON.parse(fs.readFileSync(manifestPath, 'utf8')).options;
    } catch {
      manifestOptions = undefined;
    }
    if (manifestOptions && manifestOptions.allow_sha256_mismatch === true) {
      output.appendLine('Manifest options.allow_sha256_mismatch=true (persistent override); no extra flag for this run.');
      return false;
    }
    const picked = await vscode.window.showQuickPick([
      { label: 'No override (default)', description: 'Mismatched references make entries fail; run without the flag', value: false },
      { label: 'Allow this run only', description: 'Add --allow-sha256-mismatch for this run only; nothing written to the manifest', value: true },
    ], { placeHolder: 'Reference SHA256 mismatch detected. Allow override for this run only?' });
    return picked ? picked.value === true : false;
  };

  // v0.17.1：分诊结果不再只塞输出面板——弹出专用面板，根因/建议/修复入口一屏可见。
  const showTriagePanel = (result, runDir) => {
    if (!result) return;
    if (!currentTriagePanel) {
      currentTriagePanel = vscode.window.createWebviewPanel(
        'blackboxTriage', 'AI 分诊结果', vscode.ViewColumn.Two,
        { enableScripts: false, enableCommandUris: true, localResourceRoots: [] },
      );
      context.subscriptions.push(currentTriagePanel);
      if (typeof currentTriagePanel.onDidDispose === 'function') {
        currentTriagePanel.onDidDispose(() => { currentTriagePanel = undefined; });
      }
    } else {
      currentTriagePanel.reveal(vscode.ViewColumn.Two);
    }
    currentTriagePanel.webview.html = buildTriagePanelHtml(result, runDir || '');
  };

  const openReport = async (runDir) => {
    const target = resolveRunDir(root, runDir, config.reportsDir);
    const htmlPath = path.join(target, 'report.html');
    if (!fs.existsSync(htmlPath)) {
      void vscode.window.showWarningMessage(`Report not found: ${htmlPath}`);
      return false;
    }
    let html = fs.readFileSync(htmlPath, 'utf8');
    const runEntries = runEntriesByDir.get(runDir);
    if (runEntries && runEntries.length) {
      html = injectReportBanner(html, buildReportBanner(runEntries));
    }
    // v0.16.0：打开报告时按需 AI 分析（失败 Case 才分析），结果按 runDir 缓存。
    // 分析失败/无 AI 配置时静默跳过，绝不阻塞报告展示。
    try {
      const reportJsonPath = path.join(target, 'report.json');
      let failures = [];
      if (fs.existsSync(reportJsonPath)) {
        const rep = JSON.parse(fs.readFileSync(reportJsonPath, 'utf8'));
        const failedChecks = ((rep.checks || []).filter((c) => c && !c.passed)
          .map((c) => c.detail).filter(Boolean)).join('；');
        const exc = rep.exception || {};
        const detail = [
          failedChecks,
          exc.type ? `${exc.type}: ${exc.message || ''}` : '',
          ((exc.traceback || []).slice(-1)[0] || {}).source || '',
        ].filter(Boolean).join(' | ');
        if (detail) {
          failures = [{
            name: (rep.scenario && rep.scenario.name) || runDir,
            path: (rep.scenario && rep.scenario.target && rep.scenario.target.path) || '',
            symbol: rep.scenario && rep.scenario.target && rep.scenario.target.symbol,
            detail: detail.slice(0, 1200),
          }];
        }
      }
      if (failures.length && !aiAnalysisCache.has(runDir)) {
        output.appendLine(`Report AI 分析（${failures.length} 条失败）…`);
        const ai = await bbCall('blackbox_triage_failures', {
          manifest: manifestPath, failures,
        });
        aiAnalysisCache.set(runDir, ai);
        output.appendLine(`AI 分析完成：${ai.summary || ''}`);
      }
      const cached = aiAnalysisCache.get(runDir);
      if (cached) html = injectReportBanner(html, buildAiAnalysisBanner(cached, target));
    } catch (error) {
      // AI 分析是增强项：失败只在输出面板记一行，不影响报告本身。
      output.appendLine(`[WARN] Report AI 分析跳过：${errorText(error)}`);
    }
    // S-UI-8：复用同一个报告面板（reveal + 换 html），不再每次新建标签页。
    if (!currentReportPanel) {
      currentReportPanel = vscode.window.createWebviewPanel(
        'blackboxReport', `Report · ${runDir}`, vscode.ViewColumn.One,
        { enableScripts: false, enableCommandUris: true, localResourceRoots: [] },
      );
      context.subscriptions.push(currentReportPanel);
      if (typeof currentReportPanel.onDidDispose === 'function') {
        currentReportPanel.onDidDispose(() => { currentReportPanel = undefined; });
      }
    } else {
      currentReportPanel.reveal(vscode.ViewColumn.One);
      if ('title' in currentReportPanel) currentReportPanel.title = `Report · ${runDir}`;
    }
    currentReportPanel.webview.html = html;
    return true;
  };

  const showRunOutcome = async (outcome) => {
    const summary = outcome.summary
      ? `${outcome.summary.passed}/${outcome.summary.total} passed`
      : `exit code ${outcome.code}`;
    const runDir = [...outcome.results].reverse().map((r) => r.runDir).find(Boolean);
    const actions = runDir ? ['Open Report'] : [];
    const message = outcome.code === 0
      ? `Run completed: ${summary}`
      : `Run finished: ${summary} (exit code ${outcome.code})`;
    const picked = outcome.code === 0
      ? await vscode.window.showInformationMessage(message, ...actions)
      : await vscode.window.showErrorMessage(message, ...actions);
    if (picked === 'Open Report' && runDir) await openReport(runDir);
  };

  const runEntries = async (items, request, token) => {
    let tempManifest;
    let manifest = manifestPath;
    try {
      if (items) {
        tempManifest = writeTempManifest(manifestPath, items.map((item) => entryData.get(item)).filter(Boolean), config.manifest);
        manifest = tempManifest;
      }
      const allowOverride = await confirmOverride();
      const args = ['run', manifest];
      if (allowOverride) args.push('--allow-sha256-mismatch');
      output.appendLine(`$ ${effectivePython()} -m reelcase.blackbox.workbench ${args.join(' ')}`);
      const result = await bbCall('blackbox_run_workbench', {
        manifest,
        allowOverride,
      });
      for (const line of String(result.stdout || '').split(/\r?\n/)) {
        if (line) output.appendLine(line);
      }
      for (const line of String(result.stderr || '').split(/\r?\n/)) {
        if (line) output.appendLine(`[stderr] ${line}`);
      }
      const parsed = parseRunOutput(result.stdout || '');
      return { code: result.code, stdout: result.stdout || '', stderr: result.stderr || '', ...parsed };
    } finally {
      if (tempManifest) fs.rmSync(path.dirname(tempManifest), { recursive: true, force: true });
    }
  };

  const execute = async (items, request, token) => {
    if (running) {
      void vscode.window.showWarningMessage('A run is already in progress; please wait for it to finish.');
      return;
    }
    // 所有分支（含 noRunnable / catch）统一先清旧诊断与旧失败明细，避免分诊拿到上一轮数据。
    clearDiagnostics();
    lastFailures.length = 0;
    const allItems = [];
    controller.items.forEach((item) => allItems.push(item));
    const targets = items || allItems;
    if (!targets.length) {
      void vscode.window.showWarningMessage(`No entries in the manifest. Add entries to ${config.manifest} first.`);
      return;
    }
    await setRunning(true);
    let run;
    let outcome;
    let failure;
    let noRunnable = false;
    let cancelled = false;
    let cancellationReported = false;
    let cancelSubscription;
    const CANCEL_MESSAGE = '已请求取消，等待 bridge 命令结束（需 bridge 路配合 kill 子进程）';
    // S-UI-1：取消时置标志、给 TestItem 报错并清理 running；子进程 kill 需 bridge 路配合。
    const reportCancellation = () => {
      if (cancellationReported || !run) return;
      cancellationReported = true;
      targets.forEach((item) => run.errored(item, new vscode.TestMessage(CANCEL_MESSAGE)));
    };
    const requestCancel = () => {
      if (cancelled) return;
      cancelled = true;
      output.appendLine(CANCEL_MESSAGE);
      reportCancellation();
    };
    if (token && token.isCancellationRequested) requestCancel();
    else if (token && typeof token.onCancellationRequested === 'function') {
      cancelSubscription = token.onCancellationRequested(requestCancel);
    }
    try {
      run = controller.createTestRun(request || new vscode.TestRunRequest(targets));
      if (cancelled) {
        reportCancellation();
        return;
      }
      // S-UI-2：runnable 与其 entry 做局部强引用快照，watcher 重建 entryData 也不丢本轮结果。
      const runSnapshot = [];
      for (const item of targets) {
        run.enqueued(item);
        const entry = entryData.get(item);
        if (entry && entry.runnable) runSnapshot.push({ item, entry });
        else {
          run.skipped(item);
          output.appendLine(`[SKIP] ${item.label}: ${entry ? entry.reason : 'entry not runnable'}`);
        }
      }
      const runnable = runSnapshot.map((record) => record.item);
      const wholeManifest = runnable.length === allItems.length && targets.length === allItems.length;
      if (!runnable.length) {
        noRunnable = true;
        output.appendLine('No runnable entries (unregistered / SHA256 mismatch / missing file).');
      } else {
        runnable.forEach((item) => run.started(item));
        outcome = await runEntries(wholeManifest ? undefined : runnable, request, token);
        if (cancelled) output.appendLine('回放已取消：本轮结果不会写入状态、诊断或报告。');
        else {
          const runEntryInfo = [];
          const infoByResult = new Map(); // 每条 result 单独关联 info，报告横幅只列本 run 的条目
          const matched = new Set();
          outcome.results.forEach((result, index) => {
            // bridge 输出顺序不保证与清单一致：优先按 result.name 匹配，缺名时回退下标。
            let item = typeof result.name === 'string' && result.name
              ? runnable.find((candidate, i) => !matched.has(i)
                && (runSnapshot[i] && runSnapshot[i].entry.name) === result.name)
              : undefined;
            let matchedIndex = item ? runnable.indexOf(item) : -1;
            if (!item && index < runnable.length && !matched.has(index)) {
              item = runnable[index];
              matchedIndex = index;
            }
            if (!item) return;
            matched.add(matchedIndex);
            // 用局部快照而非全局 entryData：回放期间 watcher 刷新也不会丢结果。
            const snapshot = runSnapshot[matchedIndex];
            const entry = snapshot ? snapshot.entry : entryData.get(item);
            if (!entry) return;
            if (result.runDir) lastReports.set(entryStateKey(entry), result.runDir);
            const info = { name: result.name || entry.name || `entry_${entry.index + 1}`, path: undefined, symbol: entry.symbol, status: result.status, detail: undefined };
            if (entry.path) {
              const src = entrySource(entry);
              info.path = src ? src.abs : undefined;
              info.line = src ? src.line : undefined;
            }
            const failedCheck = (result.checks || []).find((check) => check.status === 'fail');
            info.detail = failedCheck ? `${failedCheck.name}: ${failedCheck.detail}` : result.reason;
            runEntryInfo.push(info);
            infoByResult.set(result, info);
            lastRunStatus.set(entryStateKey(entry), result.status);
            if (result.status === 'pass') {
              run.passed(item);
              return;
            }
            const failed = result.checks.find((check) => check.status === 'fail');
            const detail = failed ? `${failed.name}: ${failed.detail}` : (result.reason || `exit code ${outcome.code}`);
            const message = new vscode.TestMessage(detail);
            // 失败原因挂上源码位置：Testing 树点击失败项直接跳到 def 行。
            const src = entrySource(entry);
            if (src && src.line && item.uri) {
              message.location = new vscode.Location(
                item.uri, new vscode.Range(src.line - 1, 0, src.line - 1, 0),
              );
            }
            run.failed(item, message);
          });
          // v0.11.0：记录失败明细，供「AI 分诊失败 Case」命令使用
          for (const info of runEntryInfo) {
            if (info.status && info.status !== 'pass') lastFailures.push(info);
          }
          // v0.13.0：失败断言注册为 Problems 诊断（红波浪线 + 面板汇总 + 灯泡 Quick Fix）
          setDiagnosticsFromRun(runEntryInfo);
          const infosByDir = new Map();
          for (const result of outcome.results) {
            if (!result.runDir) continue;
            const info = infoByResult.get(result);
            if (!info) continue;
            if (!infosByDir.has(result.runDir)) infosByDir.set(result.runDir, []);
            infosByDir.get(result.runDir).push(info);
          }
          for (const [dir, infos] of infosByDir) runEntriesByDir.set(dir, infos);
          if (outcome.summary) lastSummary = outcome.summary;
          if (outcome.results.length < runnable.length) {
            const missing = `Workbench output is missing ${runnable.length - outcome.results.length} entry result(s)`;
            output.appendLine(`[ERROR] ${missing}`);
            runnable.slice(outcome.results.length).forEach((item) => run.errored(item, new vscode.TestMessage(missing)));
          }
          codeLensEmitter.fire();
          await refreshAll();
          if (lastFailures.length) {
            void vscode.window.showInformationMessage(
              `本次回放 ${lastFailures.length} 个 Case 失败。`,
              'AI 分诊失败项', '忽略',
            ).then((picked) => {
              if (picked === 'AI 分诊失败项') {
                void vscode.commands.executeCommand('blackbox.triageFailures');
              }
            });
          }
        }
      }
    } catch (error) {
      if (!cancelled) {
        failure = errorText(error);
        output.appendLine(`[ERROR] ${failure}`);
        if (run) targets.forEach((item) => run.errored(item, new vscode.TestMessage(failure)));
        output.show(true);
        await refreshAll();
      }
    } finally {
      if (cancelSubscription && typeof cancelSubscription.dispose === 'function') cancelSubscription.dispose();
      if (run) run.end();
      // S-UI-1：无论成功/失败/取消，running 都在 finally 无条件复位。
      await setRunning(false);
      // S-UI-2：回放期间入队的 watcher 刷新，结束后统一补一次。
      if (pendingRefresh) {
        pendingRefresh = false;
        await refreshAll();
      }
    }
    if (cancelled) {
      void vscode.window.showWarningMessage('回放已取消；bridge 命令可能仍在运行，需 bridge 路配合 kill 子进程。');
    } else if (outcome) await showRunOutcome(outcome);
    else if (noRunnable) void vscode.window.showWarningMessage('No runnable entries; resolve the reference status first.');
    else if (failure) void vscode.window.showErrorMessage(`Run failed: ${failure}`);
  };

  // ------------------------------------------------------------------- commands
  context.subscriptions.push(
    vscode.commands.registerCommand('blackbox.validateManifest', async () => {
      const base = requireRoot();
      if (!base) return;
      try {
        const result = await bbCall('blackbox_validate', { manifest: manifestPath });
        if (result.stdout.trim()) output.appendLine(result.stdout.trimEnd());
        if (result.stderr.trim()) output.appendLine(result.stderr.trimEnd());
        if (result.code === 0) {
          void vscode.window.showInformationMessage(result.stdout.trim() || 'Manifest validation passed');
        } else {
          output.show(true);
          void vscode.window.showErrorMessage(`Manifest validation failed (exit code ${result.code})`);
        }
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(message);
      }
      await refreshAll();
    }),

    vscode.commands.registerCommand('blackbox.runAll', async () => {
      const base = requireRoot();
      if (base) await execute();
    }),

    vscode.commands.registerCommand('blackbox.generateCaseForSymbol', async (uriArg, symbol) => {
      await generateCaseForSymbol(uriArg, symbol);
    }),

    vscode.commands.registerCommand('blackbox.runEntry', async (node) => {
      const base = requireRoot();
      if (!base) return;
      const resolved = resolveEntryNode(node);
      if (resolved) {
        const target = itemForEntry(resolved);
        if (target) {
          await execute([target]);
          return;
        }
      }
      const entries = (lastStatus && lastStatus.entries) || [];
      if (!entries.length) {
        void vscode.window.showWarningMessage('The manifest has no entries.');
        return;
      }
      const picked = await vscode.window.showQuickPick(entries.map((entry) => ({
        label: entry.name || `entry_${entry.index + 1}`,
        description: [entry.path_type === 'scenario' ? 'scenario' : (entry.kind || 'path'), entry.path_type, entry.runnable ? 'runnable' : (entry.reason || 'not runnable')].join(' · '),
        entry,
      })), { placeHolder: 'Select an entry to run' });
      if (!picked) return;
      const target = itemForEntry(picked.entry);
      if (!target) {
        void vscode.window.showWarningMessage('Test tree has not refreshed yet; refresh and try again.');
        return;
      }
      await execute([target]);
    }),

    vscode.commands.registerCommand('blackbox.runEntryByIndex', async (index) => {
      const base = requireRoot();
      if (!base || typeof index !== 'number') return;
      const allItems = [];
      controller.items.forEach((item) => allItems.push(item));
      const target = allItems.find((item) => entryData.get(item).index === index);
      if (!target) {
        void vscode.window.showWarningMessage('Test tree has not refreshed yet; click Refresh in the Blackbox panel and retry.');
        return;
      }
      await execute([target]);
    }),

    vscode.commands.registerCommand('blackbox.registerRef', async (node) => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      let target = node && node._record && node._record.status === 'unregistered' ? node._record.path : undefined;
      if (!target) {
        const picked = await vscode.window.showOpenDialog({
          canSelectFiles: true,
          canSelectMany: false,
          openLabel: 'Register Reference',
          title: 'Select out-of-framework source to register (fingerprint only; nothing is copied or modified)',
        });
        target = picked && picked[0] && picked[0].fsPath;
      }
      if (!target) return;
      try {
        const result = await bbCall('blackbox_register_ref', { path: target });
        if (result.stdout.trim()) output.appendLine(result.stdout.trimEnd());
        if (result.stderr.trim()) output.appendLine(result.stderr.trimEnd());
        if (result.code === 0) {
          void vscode.window.showInformationMessage(result.stdout.trim() || 'Reference registered');
        } else {
          output.show(true);
          void vscode.window.showErrorMessage(`Register reference failed (exit code ${result.code})`);
        }
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(message);
      }
      await refreshAll();
    }),

    vscode.commands.registerCommand('blackbox.openReport', async (node) => {
      const base = requireRoot();
      if (!base) return;
      const entry = resolveEntryNode(node);
      const nodeRunDir = entry ? lastReports.get(entryStateKey(entry)) : undefined;
      const runDir = nodeRunDir || latestRunDir(root, config.reportsDir);
      if (!runDir) {
        void vscode.window.showWarningMessage(`No openable report under ${config.reportsDir}/ yet.`);
        return;
      }
      await openReport(runDir);
    }),

    vscode.commands.registerCommand('blackbox.generateWorkbench', async () => {
      if (!guardNotRunning()) return;
      const folders = vscode.workspace.workspaceFolders || [];
      if (!folders.length) {
        void vscode.window.showWarningMessage('请先打开一个项目文件夹，再让 AI 生成黑盒 Case。');
        return;
      }
      const target = folders[0].uri.fsPath;
      const targetManifest = path.join(target, 'workbench.json');
      if (fs.existsSync(targetManifest)) {
        const picked = await vscode.window.showQuickPick(
          ['覆盖原清单（自动备份）', '取消'],
          { placeHolder: `${targetManifest} 已存在，是否让 AI 重新生成？` },
        );
        if (picked !== '覆盖原清单（自动备份）') return;
      } else {
        const picked = await vscode.window.showInformationMessage(
          `当前项目 ${path.basename(target)} 没有 workbench.json。是否让已配置的 AI 扫描源码并生成 Case 清单？`,
          '生成 Case', '取消',
        );
        if (picked !== '生成 Case') return;
      }

      output.show(true);
      output.appendLine(`$ AI generate workbench → ${targetManifest}`);
      try {
        const result = await vscode.window.withProgress({
          location: vscode.ProgressLocation.Notification,
          title: 'Blackbox: AI 正在生成 Case',
          cancellable: false,
        }, async (progress) => {
          progress.report({ message: '扫描项目 Python 源码…' });
          return bbCall('blackbox_generate_workbench', { root: target, manifest: targetManifest });
        });
        output.appendLine(`AI 生成完成：${(result.entries || []).length} 个 Case（模型 ${result.model || '?'}）`);
        const heal = result.heal || {};
        if (result.verified) {
          output.appendLine(`自愈闭环：全部 Case 已回放验证（AI 修复 ${heal.rounds_used || 0} 轮）`);
          for (const item of heal.per_case || []) {
            const flag = item.passed ? 'PASS' : 'DROPPED';
            const rounds = item.rounds ? `（第 ${item.rounds} 轮修复后通过）` : '';
            output.appendLine(`  [${flag}] ${item.name} ← ${item.file}::${item.symbol}${rounds}${item.note ? ` · ${item.note}` : ''}`);
            if (!item.passed && item.error) output.appendLine(`        原因: ${item.error}`);
          }
          for (const name of heal.auto_included_refs || []) {
            output.appendLine(`  [AUTO] ${name} 因 NameError 自动补 include_refs`);
          }
        }
        for (const name of result.entries || []) output.appendLine(`  - ${name}`);
        if (result.backup) output.appendLine(`原清单已备份：${result.backup}`);
        if (result.framework_config_copied) output.appendLine('已自动补齐 framework_config.json');
        for (const warning of result.warnings || []) output.appendLine(`[WARN] ${warning}`);
        relocate(target);
        await refreshAll();
        void vscode.window.showInformationMessage(
          `已生成 ${(result.entries || []).length} 个黑盒 Case，Testing 树已刷新。`,
          '查看 Testing 视图',
        ).then((picked) => {
          if (picked === '查看 Testing 视图') void vscode.commands.executeCommand('workbench.view.testing.focus');
        });
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`AI 生成工作台失败：${message}`);
      }
    }),

    vscode.commands.registerCommand('blackbox.runCoverage', async (node) => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      const focused = resolveEntryNode(node);
      output.show(true);
      output.appendLine(`Measuring replay line coverage (per entry): ${manifestPath}`);
      try {
        const result = await bbCall('blackbox_coverage', { manifest: manifestPath });
        // S-UI-9：单点执行只更新 focused 的键，保留其余 Case 的覆盖率（键已改为稳定 name）。
        const focusedKey = focused ? entryStateKey(focused) : undefined;
        if (!focused) lastCoverage.clear();
        else lastCoverage.delete(focusedKey);
        for (const item of (result.entries || []).filter((e) => !focused || entryStateKey(e) === focusedKey)) {
          const key = entryStateKey(item);
          if (item.status === 'measured') {
            lastCoverage.set(key, item);
            const missing = item.missing_lines && item.missing_lines.length
              ? ` · missing: ${item.missing_lines.join(', ')}`
              : '';
            output.appendLine(`  [COV] ${item.name} · ${item.percent}% (${item.covered}/${item.total} lines)${missing}`);
          } else {
            output.appendLine(`  [SKIP] ${item.name} · ${item.reason || item.status}`);
          }
        }
        const avg = result.summary ? result.summary.average_percent : null;
        const measured = result.summary ? result.summary.measured : 0;
        output.appendLine(`覆盖率汇总：平均 ${avg == null ? '-' : `${avg}%`}（${measured} 条可统计）`);
        codeLensEmitter.fire();
        void vscode.window.showInformationMessage(
          avg == null
            ? '覆盖率统计完成：没有可统计的条目（仅 ast_function/import_call 后端支持进程内统计）。'
            : `回放覆盖率统计完成：平均 ${avg}%（${measured} 条）。CodeLens 已更新。`,
        );
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`覆盖率统计失败：${message}`);
      }
    }),

    vscode.commands.registerCommand('blackbox.resyncCases', async () => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      const drifted = [...lastDrift.values()].filter((s) => s === 'drifted' || s === 'no-baseline').length;
      const picked = await vscode.window.showQuickPick(
        [
          { label: '重登记漂移 Case（自动备份清单）', description: '把漂移/无基线条目的 source_sha256 更新为当前源码 SHA；重登记不判对错，变更合理性由回放结果判断', value: true },
          { label: '取消', value: false },
        ],
        { placeHolder: `Case diffing：${drifted} 条漂移/无基线。确认重登记源码基线？` },
      );
      if (!picked || !picked.value) return;
      output.show(true);
      try {
        const result = await bbCall('blackbox_case_drift', { manifest: manifestPath, resync: true });
        for (const name of result.updated || []) output.appendLine(`  [RESYNC] ${name} 基线已重登记为当前源码 SHA`);
        if (result.backup) output.appendLine(`原清单已备份：${result.backup}`);
        await refreshAll();
        const count = (result.updated || []).length;
        void vscode.window.showInformationMessage(
          count ? `已重登记 ${count} 条 Case 的源码基线，Testing 树已刷新。` : '没有需要重登记的漂移条目。',
        );
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`重登记失败：${message}`);
      }
    }),

    // v0.11.0：Mock 层自愈——把回放真实报错回喂 AI 重写 self 替身桩后重放。
    vscode.commands.registerCommand('blackbox.healStub', async (node) => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      let entry = resolveEntryNode(node);
      if (!entry) {
        const entries = (lastStatus && lastStatus.entries) || [];
        if (!entries.length) {
          void vscode.window.showWarningMessage('The manifest has no entries.');
          return;
        }
        const picked = await vscode.window.showQuickPick(
          entries.map((e) => ({
            label: e.name || `entry_${e.index + 1}`,
            description: [e.kind, e.path].filter(Boolean).join(' · '),
            entry: e,
          })),
          { placeHolder: '选择要自愈替身桩的 Case（deps.self.factory）' },
        );
        if (!picked) return;
        entry = picked.entry;
      }
      output.show(true);
      output.appendLine(`AI Mock 自愈 → ${entry.name}`);
      try {
        const result = await bbCall('blackbox_heal_stub', { manifest: manifestPath, name: entry.name });
        for (const attempt of result.attempts || []) {
          output.appendLine(`  [round ${attempt.round}] ${String(attempt.error || '').slice(0, 300)}`);
        }
        if (result.passed) {
          output.appendLine(`✅ 桩自愈通过（${result.rounds_used} 轮）；原桩备份：${result.backup || '(未改动)'}`);
          await refreshAll();
          const choice = await vscode.window.showInformationMessage(
            `Reelcase：Case「${result.name}」的替身桩已由 AI 修复并通过回放。`,
            '打开桩文件',
          );
          if (choice === '打开桩文件' && vscode.workspace.openTextDocument) {
            const doc = await vscode.workspace.openTextDocument(result.stub_path);
            await vscode.window.showTextDocument(doc);
          }
        } else {
          output.appendLine(`❌ 桩自愈未通过：${result.final_error || ''}`);
          void vscode.window.showWarningMessage(
            `Reelcase：桩自愈 ${result.rounds_used} 轮后仍未通过，详见输出面板。`,
          );
        }
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`桩自愈失败：${message}`);
      }
    }),

    // v0.11.0：漂移智能分析——AI 判断源码变更是否影响回放行为并给建议动作。
    vscode.commands.registerCommand('blackbox.driftAnalyze', async () => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      output.show(true);
      output.appendLine('AI 漂移分析中…');
      try {
        const result = await bbCall('blackbox_drift_analyze', { manifest: manifestPath });
        output.appendLine(`【漂移分析】${result.summary}`);
        for (const item of result.analyses || []) {
          output.appendLine(`  [${item.verdict || '?'}] ${item.name}：${item.reason || ''}`);
          output.appendLine(`      建议动作：${item.action || 'review'}（resync 重登记 / regenerate 重生成 / re-record 重录 / review 人工看）`);
        }
        void vscode.window.showInformationMessage(
          `AI 漂移分析完成：${(result.analyses || []).length} 条 drifted，详见输出面板。`,
          'Resync 全部重登记',
        ).then((picked) => {
          if (picked === 'Resync 全部重登记') {
            void vscode.commands.executeCommand('blackbox.resyncCases');
          }
        });
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`漂移分析失败：${message}`);
      }
    }),

    // v0.11.0：失败一键分诊——最近一次回放的失败明细交 AI 归类根因并给建议。
    vscode.commands.registerCommand('blackbox.triageFailures', async () => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      if (!lastFailures.length) {
        void vscode.window.showInformationMessage('最近一次回放没有失败项（或还没跑过）。');
        return;
      }
      output.show(true);
      output.appendLine(`AI 分诊 ${lastFailures.length} 个失败 Case…`);
      try {
        const result = await bbCall('blackbox_triage_failures', {
          manifest: manifestPath,
          failures: lastFailures,
        });
        output.appendLine(`【总体结论】${result.summary}`);
        for (const item of result.per_case || []) {
          output.appendLine(`  [${item.category || 'other'}] ${item.name}：${item.cause || ''}`);
          output.appendLine(`      建议：${item.suggested_action || ''}`);
        }
        // v0.17.1：结果直接弹面板 + toast 给摘要，不再让用户去输出面板翻。
        showTriagePanel(result, '');
        const first = (result.per_case || [])[0];
        const digest = (first && first.cause)
          ? String(first.cause)
          : String(result.summary || '');
        void vscode.window.showInformationMessage(
          digest ? `AI 分诊：${digest.slice(0, 120)}`
                 : `AI 分诊完成（${(result.per_case || []).length} 条），详见结果面板。`,
        );
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`AI 分诊失败：${message}`);
      }
    }),

    // v0.12.0：Re-bless——把本次回放的实际输出采纳为新期望（断言过期场景）。
    vscode.commands.registerCommand('blackbox.blessCase', async (node) => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      let entry = resolveEntryNode(node);
      if (!entry) {
        const entries = (lastStatus && lastStatus.entries) || [];
        if (!entries.length) {
          void vscode.window.showWarningMessage('The manifest has no entries.');
          return;
        }
        const picked = await vscode.window.showQuickPick(
          entries.map((e) => ({
            label: e.name || `entry_${e.index + 1}`,
            description: [lastRunStatus.get(entryStateKey(e)), e.kind].filter(Boolean).join(' · '),
            entry: e,
          })),
          { placeHolder: '选择要采纳实际输出的 Case（回放异常/超时时不可采纳）' },
        );
        if (!picked) return;
        entry = picked.entry;
      }
      output.show(true);
      output.appendLine(`Re-bless → ${entry.name}（把本次实际输出写为期望）`);
      try {
        const result = await bbCall('blackbox_bless_case', { manifest: manifestPath, name: entry.name });
        for (const change of result.changes || []) output.appendLine(`  [BLESS] ${change}`);
        if (result.snapshot_baseline) output.appendLine('  快照基线文件已重建（建议人工核对一眼）。');
        if (result.blessed) {
          if (result.backup) output.appendLine(`原清单已备份：${result.backup}`);
          await refreshAll();
          void vscode.window.showInformationMessage(
            `Reelcase：Case「${result.name}」的实际输出已采纳为新期望并复跑通过。`);
        } else {
          output.appendLine(`未采纳：${result.reason || ''}`);
          void vscode.window.showWarningMessage(`Reelcase：未采纳——${result.reason || '原因见输出面板'}`);
        }
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`Re-bless 失败：${message}`);
      }
    }),

    // v0.12.0：自然语言改 Case——中文指令 → AI 修改入口或生成 extends 变体，
    // 写盘（自动备份）后回放验证，失败自动回滚。
    vscode.commands.registerCommand('blackbox.editCase', async (node) => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      let entry = resolveEntryNode(node);
      if (!entry) {
        const entries = (lastStatus && lastStatus.entries) || [];
        if (!entries.length) {
          void vscode.window.showWarningMessage('The manifest has no entries.');
          return;
        }
        const picked = await vscode.window.showQuickPick(
          entries.map((e) => ({
            label: e.name || `entry_${e.index + 1}`,
            description: [e.kind, e.path].filter(Boolean).join(' · '),
            entry: e,
          })),
          { placeHolder: '选择要用自然语言修改的 Case' },
        );
        if (!picked) return;
        entry = picked.entry;
      }
      const instruction = await vscode.window.showInputBox({
        prompt: `用自然语言描述怎么改 Case「${entry.name}」（如：把 clock 返回改成 2026-01-01；加一个超时变体；给 inputs 加 None 边界）`,
        placeHolder: '例如：加一个 candidate_revision 为空字符串的变体',
      });
      if (!instruction) return;
      output.show(true);
      output.appendLine(`AI 编辑 Case → ${entry.name}：${instruction}`);
      try {
        const result = await bbCall('blackbox_edit_case', {
          manifest: manifestPath, name: entry.name, instruction,
        });
        for (const attempt of result.attempts || []) {
          output.appendLine(`  [round ${attempt.round}]${attempt.mode ? ` (${attempt.mode})` : ''} ${String(attempt.error || 'ok').slice(0, 300)}`);
        }
        if (result.passed) {
          if (result.backup) output.appendLine(`原清单已备份：${result.backup}`);
          output.appendLine(`✅ 已应用（${result.applied.mode}）：${result.applied.name}`);
          await refreshAll();
          const choice = await vscode.window.showInformationMessage(
            `Reelcase：Case 已更新并通过回放（${result.applied.mode === 'variant' ? `新增变体 ${result.applied.name}` : '原地修改'}）。`,
            '打开清单',
          );
          if (choice === '打开清单' && vscode.workspace.openTextDocument) {
            const doc = await vscode.workspace.openTextDocument(manifestPath);
            await vscode.window.showTextDocument(doc);
          }
        } else if (result.reverted) {
          output.appendLine(`❌ 修改后回放不通过，已自动回滚：${result.final_error || ''}`);
          void vscode.window.showWarningMessage(
            `Reelcase：AI 修改 ${result.rounds_used} 轮后回放仍不通过，已回滚到修改前（清单未变），详见输出面板。`);
        } else {
          output.appendLine(`❌ 未应用：${result.final_error || ''}`);
          void vscode.window.showWarningMessage(`Reelcase：未能应用修改——${result.final_error || '详见输出面板'}`);
        }
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`AI 编辑 Case 失败：${message}`);
      }
    }),

    // v0.17.0：按真实报错让 AI 重新生成 Case（右键 / Report 横幅均可触发）。
    // 复用 editCase 的备份→回放验证→回滚链路，报错上下文由后端自动构造。
    vscode.commands.registerCommand('blackbox.regenerateCase', async (arg) => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      // command: URI 传来的是 {name, runDir}；树右键传来的是 TreeItem。
      const fromBanner = arg && typeof arg === 'object'
        && !arg.entry && typeof arg.name === 'string';
      let entry = fromBanner ? null : resolveEntryNode(arg);
      const runDir = fromBanner ? (arg.runDir || '') : '';
      if (!entry) {
        const entries = (lastStatus && lastStatus.entries) || [];
        if (!entries.length) {
          void vscode.window.showWarningMessage('The manifest has no entries.');
          return;
        }
        const picked = await vscode.window.showQuickPick(
          entries.map((e) => ({
            label: e.name || `entry_${e.index + 1}`,
            description: [e.kind, e.path].filter(Boolean).join(' · '),
            entry: e,
          })),
          { placeHolder: fromBanner
              ? `Report 中找不到 Case「${arg.name}」，请选择对应 Case`
              : '选择要按报错重新生成的 Case' },
        );
        if (!picked) return;
        entry = picked.entry;
      }
      // 右键路径：从本会话最近一次失败明细中找；Report 路径：让后端读完整报告（含 traceback）。
      let failure = (lastFailures || []).find((f) => f && f.name === entry.name);
      if (!failure) {
        for (const infos of runEntriesByDir.values()) {
          const hit = (infos || []).find((i) => i && i.name === entry.name && i.status === 'fail');
          if (hit) { failure = hit; break; }
        }
      }
      const errorContext = failure ? String(failure.detail || '') : '';
      if (!runDir && !errorContext) {
        void vscode.window.showWarningMessage(
          `没有找到 Case「${entry.name}」的失败记录，请先回放该 Case 再试。`);
        return;
      }
      output.show(true);
      output.appendLine(`AI 按报错重新生成 Case → ${entry.name}`
        + (runDir ? `（来源：${path.basename(runDir)}）` : `（${errorContext.slice(0, 160)}）`));
      try {
        const request = { manifest: manifestPath, name: entry.name };
        if (runDir) request.run_dir = runDir;
        else request.error_context = errorContext;
        const result = await bbCall('blackbox_regenerate_case', request);
        for (const attempt of result.attempts || []) {
          output.appendLine(`  [round ${attempt.round}]${attempt.mode ? ` (${attempt.mode})` : ''} ${String(attempt.error || 'ok').slice(0, 300)}`);
        }
        if (result.passed) {
          if (result.backup) output.appendLine(`原清单已备份：${result.backup}`);
          output.appendLine(`✅ 重新生成通过（${result.applied.mode}）：${result.applied.name}`);
          if (currentReportPanel) currentReportPanel.dispose();
          await refreshAll();
          void vscode.window.showInformationMessage(
            `Reelcase：Case「${result.applied.name}」已按报错重新生成并通过回放。`);
        } else if (result.reverted) {
          output.appendLine(`❌ 重新生成后回放仍不通过，已回滚：${result.final_error || ''}`);
          void vscode.window.showWarningMessage(
            `Reelcase：AI 重新生成 ${result.rounds_used} 轮后仍不通过，已回滚到修改前（清单未变），详见输出面板。`);
        } else {
          output.appendLine(`❌ 未应用：${result.final_error || ''}`);
          void vscode.window.showWarningMessage(`Reelcase：未能重新生成——${result.final_error || '详见输出面板'}`);
        }
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`AI 重新生成失败：${message}`);
      }
    }),

    // v0.17.1：报告横幅「查看完整分析」——复用已缓存的分诊结果，不重复调 AI。
    vscode.commands.registerCommand('blackbox.showTriagePanel', async (runDirArg) => {
      const runDir = typeof runDirArg === 'string' ? runDirArg : '';
      const result = runDir ? aiAnalysisCache.get(runDir) : undefined;
      if (!result) {
        void vscode.window.showInformationMessage('请先打开该次运行的 Report 生成 AI 分析。');
        return;
      }
      showTriagePanel(result, runDir);
    }),

    // v0.13.0：快照基线 vs 实际输出——原生 vscode.diff 左右分栏对比。
    vscode.commands.registerCommand('blackbox.showSnapshotDiff', async (node) => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      let entry = resolveEntryNode(node);
      if (!entry) {
        const entries = (lastStatus && lastStatus.entries) || [];
        if (!entries.length) {
          void vscode.window.showWarningMessage('The manifest has no entries.');
          return;
        }
        const picked = await vscode.window.showQuickPick(
          entries.map((e) => ({
            label: e.name || `entry_${e.index + 1}`,
            description: [e.kind, e.path].filter(Boolean).join(' · '),
            entry: e,
          })),
          { placeHolder: '选择要对比快照的 Case（需要 expect.snapshot 断言）' },
        );
        if (!picked) return;
        entry = picked.entry;
      }
      output.show(true);
      output.appendLine(`快照对比 → ${entry.name}`);
      try {
        const result = await bbCall('blackbox_snapshot_preview', { manifest: manifestPath, name: entry.name });
        if (result.exception) {
          void vscode.window.showWarningMessage(
            `Reelcase：Case「${result.name}」回放异常（${result.exception}），没有实际输出可对比。`);
          return;
        }
        if (result.matches) {
          void vscode.window.showInformationMessage(
            `Reelcase：Case「${result.name}」实际输出与快照基线一致，无需对比。`);
          return;
        }
        const stamp = result.baseline_text ? '基线' : '基线（缺失）';
        // 名称含 ?/# 时必须编码；index 前缀保证同名条目不互相覆盖。
        const key = `${typeof entry.index === 'number' ? `${entry.index}_` : ''}${encodeURIComponent(entry.name)}`;
        const baselineUri = vscode.Uri.parse(`reelcase-snapshot:/baseline/${key}.snapshot.json`);
        const actualUri = vscode.Uri.parse(`reelcase-snapshot:/actual/${key}.snapshot.json`);
        // 先构造 Uri 再用 uri.path 作 Map 键：Uri.parse 会解码百分号，
        // 只有这样才能保证 provider 的 get(uri.path) 一定命中。
        snapshotDiffs.delete(baselineUri.path);
        snapshotDiffs.delete(actualUri.path);
        snapshotDiffs.set(baselineUri.path, result.baseline_text || '(基线缺失，首跑尚未建立)');
        snapshotDiffs.set(actualUri.path, result.actual_text || '(无实际输出)');
        await vscode.commands.executeCommand(
          'vscode.diff',
          baselineUri,
          actualUri,
          `${stamp} ← 实际输出 · ${entry.name}`,
          { preview: true },
        );
        output.appendLine(`  已在 diff 编辑器打开：${result.baseline_path}`);
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`快照对比失败：${message}`);
      }
    }),

    vscode.commands.registerCommand('blackbox.recordFromRecordings', async () => {
      if (!guardNotRunning()) return;
      if (!root) {
        void vscode.window.showWarningMessage('No workspace folder found; cannot convert recordings.');
        return;
      }
      output.show(true);
      output.appendLine(`Converting recordings to cases (root: ${root}) ...`);
      try {
        const result = await bbCall('blackbox_record_case', { consume: false });
        for (const name of result.added || []) output.appendLine(`  [PASS] ${name}`);
        for (const item of result.dropped || []) {
          output.appendLine(`  [DROP] ${item.name}`);
          if (item.error) output.appendLine(`        原因: ${item.error}`);
        }
        for (const item of result.skipped || []) {
          output.appendLine(`  [SKIP] ${item.symbol}: ${item.reason}`);
        }
        if (result.backup) output.appendLine(`原清单已备份：${result.backup}`);
        for (const warning of result.warnings || []) output.appendLine(`[WARN] ${warning}`);
        await refreshAll();
        const added = (result.added || []).length;
        const dropped = (result.dropped || []).length;
        const skipped = (result.skipped || []).length;
        if (added > 0 && dropped === 0 && skipped === 0) {
          void vscode.window.showInformationMessage(`录制转换完成：新增 ${added} 个 Case，全部回放通过。`);
        } else {
          void vscode.window.showWarningMessage(
            `录制转换完成：新增 ${added}，回放失败 ${dropped}，不可回放跳过 ${skipped}；详情见输出面板。`,
          );
        }
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] ${message}`);
        void vscode.window.showErrorMessage(`录制转换失败：${message}`);
      }
    }),

    vscode.commands.registerCommand('blackbox.refresh', async () => {
      await refreshAll();
    }),

    // v0.15.0：一键清空所有 Case——只清清单 entries，清空前整份备份（可逆）。
    // 必须二次确认（modal），并显式告知不会删除场景/快照/运行记录。
    vscode.commands.registerCommand('blackbox.clearAllCases', async () => {
      if (!guardNotRunning()) return;
      const base = requireRoot();
      if (!base) return;
      /** 清掉会话内全部历史状态与 VS Code 测试结果面板（v0.17.7）。
       *  Case 清空后若不清这些，Testing 结果历史/Problems 诊断/CodeLens
       *  仍显示已删除的 Case，看起来就像"清空了还有 Case"。 */
      const wipeRunHistory = async () => {
        clearDiagnostics();
        lastFailures.length = 0;
        lastRunStatus.clear();
        lastCoverage.clear();
        lastReports.clear();
        await refreshAll();
        // 原生 Testing 面板的"上次运行结果"历史：不主动清就一直残留旧 Case。
        try { void vscode.commands.executeCommand('testing.clearTestResults'); } catch { /* 旧版本无此命令时忽略 */ }
      };
      const entries = (lastStatus && lastStatus.entries) || [];
      if (!entries.length) {
        // 清单里已没有 Case：顺手清掉历史结果，避免"点了清空还看到 Case"的误导。
        await wipeRunHistory();
        void vscode.window.showInformationMessage('Reelcase：当前清单没有 Case；历史测试结果已一并清空。');
        return;
      }
      const confirmed = await vscode.window.showWarningMessage(
        `确定清空全部 ${entries.length} 个 Case 吗？\n\n`
        + `只会清空 ${config.manifest} 的 entries 数组；原清单会自动备份，`
        + `场景文件、快照基线与运行记录均保留，可用备份完整回滚。`,
        { modal: true },
        '确认清空',
      );
      if (confirmed !== '确认清空') return;
      output.show(true);
      output.appendLine(`清空所有 Case（共 ${entries.length} 个）…`);
      try {
        const result = await bbCall('blackbox_clear_all_cases', { manifest: manifestPath });
        if (result.already_empty) {
          await wipeRunHistory();
          void vscode.window.showInformationMessage('Reelcase：清单已是空的；历史测试结果已一并清空。');
          return;
        }
        output.appendLine(`已清空 ${result.cleared} 个 Case。`);
        if (result.backup) output.appendLine(`原清单备份：${result.backup}`);
        await wipeRunHistory();
        void vscode.window.showInformationMessage(
          `Reelcase：已清空 ${result.cleared} 个 Case；原清单已备份，可随时回滚。`);
      } catch (error) {
        const message = errorText(error);
        output.appendLine(`[ERROR] 清空失败：${message}`);
        output.show(true);
        void vscode.window.showErrorMessage(`清空 Case 失败：${message}`);
      }
    }),

    vscode.commands.registerCommand('blackbox.openSource', async (fsPath, line) => {
      if (typeof fsPath !== 'string' || !fs.existsSync(fsPath)) {
        void vscode.window.showWarningMessage(`Source not found: ${fsPath}`);
        return;
      }
      const document = await vscode.workspace.openTextDocument(vscode.Uri.file(fsPath));
      const editor = await vscode.window.showTextDocument(document, { preview: true });
      const lineIndex = Math.max(0, (typeof line === 'number' ? line : 1) - 1);
      const range = document.lineAt(Math.min(lineIndex, document.lineCount - 1)).range;
      editor.revealRange(range, vscode.TextEditorRevealType.InCenter);
      editor.selection = new vscode.Selection(range.start, range.end);
    }),
  );

  rebuildWatchers();

  await refreshAll();
  const detected = lastStatus;
  if (detected && detected.manifest_ok && detected.entries.length > 0) {
    const runnable = detected.entries.filter((entry) => entry.runnable).length;
    output.appendLine(`Auto-detected: ${detected.entries.length} entrie(s), ${runnable} runnable; listed in the Blackbox panel.`);
    const message = runnable === detected.entries.length
      ? `Blackbox Workbench ready: all ${detected.entries.length} entries are runnable and listed in the Blackbox panel.`
      : `Blackbox Workbench ready: ${detected.entries.length} entries, ${runnable} runnable (see the Blackbox panel for the rest).`;
    void vscode.window.showInformationMessage(message, 'View Entries', 'Open Testing View').then((picked) => {
      if (picked === 'View Entries') void vscode.commands.executeCommand('workbench.view.extension.blackbox');
      else if (picked === 'Open Testing View') void vscode.commands.executeCommand('workbench.view.testing.focus');
    });
  }

  return {
    entryCount: () => controller.items.size,
    outputLines: () => output.snapshot(),
    parseRunOutput,
    redactOutput,
    loadConfig,
    resolveRunDir,
    lastRunStatus,
    lastSummaryRef: () => lastSummary,
    runEntriesByDirRef: () => runEntriesByDir,
    lastCoverageRef: () => lastCoverage,
    lastDriftRef: () => lastDrift,
    lastFailuresRef: () => lastFailures,
    lastReportsRef: () => lastReports,
    snapshotDiffsRef: () => snapshotDiffs,
  };
}

module.exports = {
  DEFAULT_CONFIG,
  loadConfig,
  isValidBasename,
  isValidPythonCommand,
  configureRedaction,
  redactOutput,
  parseRunOutput,
  resolveRunDir,
  listRunDirs,
  findRoot,
  findSymbolLine,
  entryStateKey,
  listDefs,
  isTestLikeFile,
  uncoveredDefs,
  buildCodeLenses,
  buildReportBanner,
  injectReportBanner,
  activateBlackbox,
};
