/**
 * v0.24.0 VS Code 原生 UX 增强模块（零第三方依赖）：
 *   1. buildTestFailureMessage — 解析期望/实际值构造原生 TestMessage.diff Peek 对比；
 *   2. createMutantOverlay — 存活变异体行尾幽灵字装饰器 + Hover 悬浮卡片一键触发 AI 精修；
 *   3. buildDetailedLineCoverage — 将 blackbox_coverage 转为原生 StatementCoverage 列表；
 *   4. registerQuickHub — 状态栏/命令面板快捷动作中枢。
 */
const path = require('path');
const os = require('os');
const { readAuditEvents, AUDIT_DIR, AUDIT_FILE } = require('./audit');

/**
 * 尝试从失败明细中解析「期望 vs 实际」文本，构造原生 vscode.TestMessage.diff；
 * 若当前环境不支持 TestMessage.diff 或未匹配到期望/实际对，则回退普通 TestMessage。
 */
function parseExpectedActual(detail) {
  const text = String(detail || '');
  // 匹配 assertions.py 常见中文格式：期望 'foo'，实际 'bar' / 期望 10 != 实际 5 / expected X, actual Y
  const cnMatch = text.match(/期望\s*[:：]?\s*(.+?)\s*[，,;；]\s*实际\s*[:：]?\s*(.+)$/);
  if (cnMatch) {
    return { expected: cnMatch[1].trim(), actual: cnMatch[2].trim() };
  }
  const enMatch = text.match(/expected\s*[:=]?\s*(.+?)\s*[,;]\s*actual\s*[:=]?\s*(.+)$/i);
  if (enMatch) {
    return { expected: enMatch[1].trim(), actual: enMatch[2].trim() };
  }
  return null;
}

function buildTestFailureMessage(vscode, detail) {
  const text = String(detail || '回放失败');
  const pair = parseExpectedActual(text);
  if (pair && vscode && vscode.TestMessage && typeof vscode.TestMessage.diff === 'function') {
    return vscode.TestMessage.diff(text, pair.expected, pair.actual);
  }
  return new vscode.TestMessage(text);
}

/**
 * 存活变异体行尾幽灵装饰 + Hover 悬浮一键精修。
 */
function createMutantOverlay({ vscode, context, normalizePath }) {
  const byFile = new Map(); // normalizedPath -> Array<{line, id, kind, original, mutated, symbol, caseName}>
  let decorationType = null;

  if (vscode.window && typeof vscode.window.createTextEditorDecorationType === 'function') {
    decorationType = vscode.window.createTextEditorDecorationType({
      isWholeLine: true,
      after: {
        color: '#d97706',
        margin: '0 0 0 24px',
        fontStyle: 'italic',
      },
    });
    context.subscriptions.push(decorationType);
  }

  const applyToEditor = (editor) => {
    if (!decorationType || !editor || !editor.document || !editor.document.uri) return;
    if (typeof editor.setDecorations !== 'function') return;
    const key = normalizePath(editor.document.uri.fsPath);
    const items = byFile.get(key) || [];
    // 按行合并（同一行多个存活变异体只显示首条 + 数量）
    const byLine = new Map();
    for (const item of items) {
      const ln = Math.max(1, Number(item.line) || 1);
      if (!byLine.has(ln)) byLine.set(ln, []);
      byLine.get(ln).push(item);
    }
    const ranges = [];
    for (const [ln, list] of byLine.entries()) {
      const first = list[0];
      const suffix = list.length > 1 ? ` (+${list.length - 1})` : '';
      ranges.push({
        range: new vscode.Range(ln - 1, 0, ln - 1, 0),
        renderOptions: {
          after: {
            contentText: `⚡ 存活变异: ${first.original} -> ${first.mutated}${suffix}`,
          },
        },
      });
    }
    editor.setDecorations(decorationType, ranges);
  };

  const applyAll = () => {
    const editors = (vscode.window && vscode.window.visibleTextEditors) || [];
    for (const ed of editors) applyToEditor(ed);
  };

  const updateFromMutateResult = (res) => {
    byFile.clear();
    for (const target of (res && res.targets) || []) {
      if (!target || !target.path || !Array.isArray(target.survivors)) continue;
      const key = normalizePath(target.path);
      const list = byFile.get(key) || [];
      const firstCase = Array.isArray(target.cases) && target.cases.length ? target.cases[0] : null;
      for (const sv of target.survivors) {
        list.push({
          ...sv,
          symbol: target.symbol,
          caseName: firstCase,
        });
      }
      if (list.length) byFile.set(key, list);
    }
    applyAll();
  };

  const clear = () => {
    byFile.clear();
    applyAll();
  };

  if (vscode.window && typeof vscode.window.onDidChangeActiveTextEditor === 'function') {
    context.subscriptions.push(
      vscode.window.onDidChangeActiveTextEditor((ed) => applyToEditor(ed)),
    );
  }

  if (vscode.languages && typeof vscode.languages.registerHoverProvider === 'function') {
    context.subscriptions.push(
      vscode.languages.registerHoverProvider(
        { language: 'python' },
        {
          provideHover(document, position) {
            const key = normalizePath(document.uri.fsPath);
            const items = (byFile.get(key) || []).filter((i) => (Number(i.line) || 1) - 1 === position.line);
            if (!items.length) return null;
            const lines = ['**⚡ Reelcase 存活变异体（断言未覆盖此变更）**', ''];
            for (const it of items) {
              lines.push(`- \`${it.id}\` (${it.kind}): \`${it.original}\` → \`${it.mutated}\``);
            }
            const caseName = items[0].caseName;
            if (caseName) {
              const arg = encodeURIComponent(JSON.stringify([{ name: caseName }]));
              lines.push('');
              lines.push(
                `[AI 精修击杀此变异体](command:blackbox.refineCase?${arg}) · `
                + `[生成边界变体](command:blackbox.boundaryVariants?${arg})`,
              );
            }
            if (typeof vscode.MarkdownString === 'function') {
              const md = new vscode.MarkdownString(lines.join('\n'));
              md.isTrusted = true;
              return new vscode.Hover(md);
            }
            return { contents: [lines.join('\n')] };
          },
        },
      ),
    );
  }

  return {
    updateFromMutateResult,
    clear,
    countForFile: (fsPath) => (byFile.get(normalizePath(fsPath)) || []).length,
  };
}

/**
 * 将 blackbox_coverage 单条目结果转为 VS Code 原生 StatementCoverage 数组。
 */
function buildDetailedLineCoverage(vscode, covEntry) {
  if (!covEntry || typeof vscode.StatementCoverage !== 'function') return [];
  const details = [];
  const covered = Array.isArray(covEntry.covered_lines) ? covEntry.covered_lines : [];
  const missed = Array.isArray(covEntry.missed_lines) ? covEntry.missed_lines : [];
  for (const ln of covered) {
    if (Number.isInteger(ln) && ln > 0) {
      details.push(new vscode.StatementCoverage(1, new vscode.Position(ln - 1, 0)));
    }
  }
  for (const ln of missed) {
    if (Number.isInteger(ln) && ln > 0) {
      details.push(new vscode.StatementCoverage(0, new vscode.Position(ln - 1, 0)));
    }
  }
  return details;
}

/**
 * 快捷动作中枢（QuickPick）：聚合最常用回放、调试、变异自检、Git Diff、Flaky 与 AI 入口。
 */
function registerQuickHub({
  vscode,
  context,
  registerCommand,
  getRoot,
  bbCall,
  output,
  getEntries,
  errorText,
}) {
  const reg = registerCommand || ((name, fn) => vscode.commands.registerCommand(name, fn));
  const resolveRoot = () => (typeof getRoot === 'function' ? getRoot() : '');
  const logLine = (s) => { if (output && typeof output.appendLine === 'function') output.appendLine(s); };
  const errMsg = (e) => (typeof errorText === 'function' ? errorText(e) : String(e && e.message || e));

  context.subscriptions.push(
    reg('blackbox.quickMenu', async () => {
      const items = [
        { label: '$(dashboard) 打开可视化总览面板', description: 'blackbox.openDashboard', command: 'blackbox.openDashboard' },
        { label: '$(zap) 30 秒体检当前项目（无需 AI）', description: 'blackbox.quickOnboard', command: 'blackbox.quickOnboard' },
        { label: '$(play) 全量回放清单', description: 'blackbox.runAll', command: 'blackbox.runAll' },
        { label: '$(git-pull-request) 增量回放变更相关 Case (Git Diff)', description: 'blackbox.runChanged', command: 'blackbox.runChanged' },
        { label: '$(debug-alt) 单点调试 Case', description: 'blackbox.debugEntry', command: 'blackbox.debugEntry' },
        { label: '$(git-compare) 检查 Git Diff 覆盖缺口', description: 'blackbox.diffTargets', command: 'blackbox.diffTargets' },
        { label: '$(beaker) 内存 AST 变异自检', description: 'blackbox.mutateCheck', command: 'blackbox.mutateCheck' },
        { label: '$(sparkle) AI 创建 Case（带场景描述）', description: 'blackbox.aiCreateCase', command: 'blackbox.aiCreateCase' },
        { label: '$(wand) AI 精修已有 Case', description: 'blackbox.refineCase', command: 'blackbox.refineCase' },
        { label: '$(list-tree) 生成离线边界变体', description: 'blackbox.boundaryVariants', command: 'blackbox.boundaryVariants' },
        { label: '$(warning) 检测 Flaky Case', description: 'blackbox.showFlaky', command: 'blackbox.showFlaky' },
        { label: '$(history) 查看回放历史趋势', description: 'blackbox.showHistory', command: 'blackbox.showHistory' },
        { label: '$(output) 查看操作审计日志 (audit.jsonl)', description: 'blackbox.viewAuditLog', command: 'blackbox.viewAuditLog' },
        { label: '$(clippy) 导出脱敏诊断包到剪贴板', description: 'blackbox.exportDiagnostics', command: 'blackbox.exportDiagnostics' },
        { label: '$(key) 查看 / 激活离线授权', description: 'blackbox.licenseStatus', command: 'blackbox.licenseStatus' },
        { label: '$(file-code) 打开最近 HTML 报告', description: 'blackbox.openReport', command: 'blackbox.openReport' },
      ];
      const pick = await vscode.window.showQuickPick(items, {
        placeHolder: 'Reelcase 快捷中枢 — 选择要执行的操作',
      });
      if (pick && pick.command) {
        await vscode.commands.executeCommand(pick.command);
      }
    }),

    reg('blackbox.viewAuditLog', async () => {
      const root = resolveRoot();
      if (!root) {
        void vscode.window.showInformationMessage('当前无活动工作区，审计记录仅输出在 Blackbox Workbench 通道。');
        return;
      }
      const filterPick = await vscode.window.showQuickPick(
        [
          { label: '全部最近 50 条', value: 'all' },
          { label: '仅失败 (result=error)', value: 'error' },
          { label: '仅已取消 (result=cancelled)', value: 'cancelled' },
          { label: '慢操作 (duration >= 1000ms)', value: 'slow' },
        ],
        { placeHolder: '选择要查看的审计日志筛选条件' },
      );
      if (!filterPick) return;
      const events = readAuditEvents(root, { limit: 50, filter: filterPick.value });
      if (!events.length) {
        void vscode.window.showInformationMessage(`未找到符合条件（${filterPick.label}）的审计记录。`);
        return;
      }
      const eventPick = await vscode.window.showQuickPick(
        events.map((ev) => ({
          label: `[${ev.result || 'info'}] ${ev.op}`,
          description: `${ev.duration_ms ?? 0}ms · ${ev.ts || ''}`,
          detail: ev.detail || ev.params || '',
          event: ev,
        })),
        { placeHolder: `共 ${events.length} 条审计记录（按时间倒序），选中查看完整脱敏明细` },
      );
      if (eventPick && eventPick.event) {
        logLine(`[AUDIT][VIEW] ${JSON.stringify(eventPick.event)}`);
        if (output && typeof output.show === 'function') output.show(true);
      }
    }),

    reg('blackbox.showHistory', async () => {
      const root = resolveRoot();
      if (!root || typeof bbCall !== 'function') {
        void vscode.window.showInformationMessage('当前无活动工作区或回放历史不可用。');
        return;
      }
      try {
        // bridge 的 cmd_blackbox_history 返回 { dbPath, items }；不带 caseName 时 items 是
        // runs 批次汇总（无 case_name），故显式传 caseName='*' 取跨 Case 的最近逐条明细。
        const res = await bbCall('blackbox_history', { root, limit: 30, caseName: '*' });
        const rows = Array.isArray(res.items) ? res.items
          : (Array.isArray(res.history) ? res.history : (Array.isArray(res.records) ? res.records : []));
        if (!rows.length) {
          void vscode.window.showInformationMessage('暂无本地回放历史记录，先运行一次回放即可积累数据。');
          return;
        }
        const byCase = new Map();
        for (const r of rows) {
          const name = r.case_name || r.name || 'unknown';
          if (!byCase.has(name)) byCase.set(name, { name, total: 0, passed: 0, durSum: 0, latest: r });
          const st = byCase.get(name);
          st.total += 1;
          if (r.passed) st.passed += 1;
          st.durSum += Number(r.duration_ms || (Number(r.duration_seconds || 0) * 1000)) || 0;
        }
        const items = Array.from(byCase.values()).map((st) => {
          const rate = Math.round((st.passed / st.total) * 100);
          const avgMs = Math.round(st.durSum / st.total);
          return {
            label: `${st.latest.passed ? '$(pass)' : '$(error)'} ${st.name}`,
            description: `通过率 ${rate}% (${st.passed}/${st.total}) · 均值 ${avgMs}ms`,
            detail: st.latest.source_sha256 ? `最近 SHA: ${String(st.latest.source_sha256).slice(0, 12)}` : '',
          };
        });
        logLine(`[History] 最近 ${rows.length} 条历史覆盖 ${items.length} 个 Case`);
        await vscode.window.showQuickPick(items, {
          placeHolder: `回放历史统计（最近 ${rows.length} 条记录）`,
        });
      } catch (err) {
        void vscode.window.showErrorMessage(`读取回放历史失败：${errMsg(err)}`);
      }
    }),

    reg('blackbox.exportDiagnostics', async () => {
      const root = resolveRoot();
      const events = root ? readAuditEvents(root, { limit: 20, filter: 'all' }) : [];
      const entriesCount = typeof getEntries === 'function' ? (getEntries() || []).length : 0;
      const pkgVersion = (() => {
        try { return require('../package.json').version; } catch { return 'unknown'; }
      })();
      const bundle = {
        reelcase_version: pkgVersion,
        vscode_version: (vscode.version || 'unknown'),
        platform: `${process.platform}-${process.arch}`,
        node_version: process.version,
        os_release: os.release(),
        manifest_entries: entriesCount,
        audit_file: root ? path.join(AUDIT_DIR, AUDIT_FILE) : null,
        recent_audit_events: events,
      };
      const text = JSON.stringify(bundle, null, 2);
      if (vscode.env && vscode.env.clipboard && typeof vscode.env.clipboard.writeText === 'function') {
        await vscode.env.clipboard.writeText(text);
        void vscode.window.showInformationMessage(`Reelcase 脱敏诊断包已复制到剪贴板（含最近 ${events.length} 条审计记录）。`);
      } else {
        logLine(`[Diagnostics]
${text}`);
      }
      return bundle;
    }),
  );
}


/**
 * 资源管理器与标签页文件角标（FileDecorationProvider）：
 * 按优先级标注 Flaky ('F') > 存活变异体 ('⚡') > 源码漂移 ('⚠')。
 */
function createFileBadgeProvider({ vscode, context, normalizePath }) {
  const badges = new Map(); // normalizedPath -> { badge, tooltip, colorId }
  const emitter = (vscode && typeof vscode.EventEmitter === 'function')
    ? new vscode.EventEmitter()
    : { event: () => ({ dispose() {} }), fire() {}, dispose() {} };

  if (vscode.window && typeof vscode.window.registerFileDecorationProvider === 'function') {
    const provider = {
      onDidChangeFileDecorations: emitter.event,
      provideFileDecoration(uri) {
        if (!uri || !uri.fsPath) return undefined;
        const info = badges.get(normalizePath(uri.fsPath));
        if (!info) return undefined;
        const dec = {
          badge: info.badge,
          tooltip: info.tooltip,
        };
        if (info.colorId && typeof vscode.ThemeColor === 'function') {
          dec.color = new vscode.ThemeColor(info.colorId);
        }
        return dec;
      },
    };
    context.subscriptions.push(
      vscode.window.registerFileDecorationProvider(provider),
      emitter,
    );
  }

  const state = {
    flaky: new Map(),    // normalizedPath -> count
    mutants: new Map(),  // normalizedPath -> count
    drifted: new Map(),  // normalizedPath -> count
  };

  const rebuild = () => {
    badges.clear();
    const allPaths = new Set([
      ...state.flaky.keys(),
      ...state.mutants.keys(),
      ...state.drifted.keys(),
    ]);
    for (const p of allPaths) {
      const f = state.flaky.get(p) || 0;
      const m = state.mutants.get(p) || 0;
      const d = state.drifted.get(p) || 0;
      const tips = [];
      if (f) tips.push(`${f} 个 Flaky Case`);
      if (m) tips.push(`${m} 个存活变异体`);
      if (d) tips.push(`${d} 个源码漂移 Case`);
      if (f > 0) {
        badges.set(p, { badge: 'F', tooltip: `Reelcase: ${tips.join(' · ')}`, colorId: 'charts.red' });
      } else if (m > 0) {
        badges.set(p, { badge: '⚡', tooltip: `Reelcase: ${tips.join(' · ')}`, colorId: 'charts.orange' });
      } else if (d > 0) {
        badges.set(p, { badge: '⚠', tooltip: `Reelcase: ${tips.join(' · ')}`, colorId: 'charts.yellow' });
      }
    }
    emitter.fire(undefined);
  };

  return {
    setMutants(res) {
      state.mutants.clear();
      for (const t of (res && res.targets) || []) {
        const count = Array.isArray(t && t.survivors) ? t.survivors.length : 0;
        if (t && t.path && count > 0) {
          const k = normalizePath(t.path);
          state.mutants.set(k, (state.mutants.get(k) || 0) + count);
        }
      }
      rebuild();
    },
    setFlaky(filePaths) {
      state.flaky.clear();
      for (const fp of filePaths || []) {
        const k = normalizePath(fp);
        state.flaky.set(k, (state.flaky.get(k) || 0) + 1);
      }
      rebuild();
    },
    setDrifted(filePaths) {
      state.drifted.clear();
      for (const fp of filePaths || []) {
        const k = normalizePath(fp);
        state.drifted.set(k, (state.drifted.get(k) || 0) + 1);
      }
      rebuild();
    },
    clear() {
      state.flaky.clear();
      state.mutants.clear();
      state.drifted.clear();
      rebuild();
    },
    getBadge(fsPath) {
      return badges.get(normalizePath(fsPath));
    },
  };
}

module.exports = {
  parseExpectedActual,
  buildTestFailureMessage,
  createMutantOverlay,
  buildDetailedLineCoverage,
  registerQuickHub,
  createFileBadgeProvider,
};
