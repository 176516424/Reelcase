/** 编辑器 UX：Python 符号定位、CodeLens 构建与 HTML 报告/分诊横幅渲染。 */
const path = require('path');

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
    lenses.push({
      range: new vscode.Range(line - 1, 0, line - 1, 0),
      command: {
        title: `$(debug-alt) 调试`,
        command: 'blackbox.debugEntryByIndex',
        arguments: [entry.index],
        tooltip: `单点调试黑盒 Case ${entry.name}（零写盘、禁超时、支持断点）`,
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


module.exports = {
  findSymbolLine,
  DEF_LINE_RE,
  normalizePath,
  listDefs,
  entryStateKey,
  isTestLikeFile,
  uncoveredDefs,
  buildCodeLenses,
  escapeHtml,
  buildReportBanner,
  injectReportBanner,
  buildAiAnalysisBanner,
  buildTriagePanelHtml,
};
