/**
 * 原生 Webview 可视化总览仪表盘（v0.26.0）。
 * 零 npm 依赖：基于 media/dashboard.html 模板注入脱敏后的汇总数据与内联 SVG 趋势图。
 */
const fs = require('fs');
const path = require('path');
const { formatLicenseBadge } = require('./license');

function escapeHtml(text) {
  return String(text ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function renderSparklineSvg(historyRows) {
  const rows = Array.isArray(historyRows) ? historyRows.slice(0, 16).reverse() : [];
  if (!rows.length) {
    return '<div class="empty">暂无历史回放记录，点击「▶ 全量回放」即可开始积累趋势。</div>';
  }
  const barW = 16;
  const gap = 4;
  const height = 56;
  const width = rows.length * (barW + gap);
  const maxDur = Math.max(10, ...rows.map((r) => Number(r.duration_ms || (Number(r.duration_seconds || 0) * 1000)) || 1));
  const bars = rows.map((r, idx) => {
    const dur = Number(r.duration_ms || (Number(r.duration_seconds || 0) * 1000)) || 1;
    const h = Math.max(8, Math.round((dur / maxDur) * (height - 8)));
    const x = idx * (barW + gap);
    const y = height - h;
    const fill = r.passed ? '#3fb950' : '#f85149';
    const title = escapeHtml(`${r.case_name || r.name || 'case'}: ${r.passed ? 'PASS' : 'FAIL'} (${Math.round(dur)}ms)`);
    return `<rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="2" fill="${fill}"><title>${title}</title></rect>`;
  }).join('');
  return `<svg width="100%" height="${height}" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">${bars}</svg>`;
}

function buildDashboardHtml(data, templateText) {
  const tpl = templateText || fs.readFileSync(path.resolve(__dirname, '..', 'media', 'dashboard.html'), 'utf8');
  const kpi = data.kpi || {};
  const kpiCards = [
    { label: '用例总数', val: kpi.totalCases ?? 0, cls: '' },
    { label: '最近通过率', val: kpi.passRate != null ? `${kpi.passRate}%` : '-', cls: (kpi.passRate ?? 100) >= 80 ? 'ok' : 'warn' },
    { label: '存活变异体', val: kpi.survivingMutants ?? 0, cls: (kpi.survivingMutants || 0) > 0 ? 'warn' : 'ok' },
    { label: 'Flaky 风险', val: kpi.flakyCount ?? 0, cls: (kpi.flakyCount || 0) > 0 ? 'err' : 'ok' },
    { label: '源码漂移', val: kpi.driftedCount ?? 0, cls: (kpi.driftedCount || 0) > 0 ? 'warn' : 'ok' },
  ].map((c) => (
    `<div class="kpi"><div class="label">${escapeHtml(c.label)}</div><div class="val ${c.cls}">${escapeHtml(c.val)}</div></div>`
  )).join('');

  const history = Array.isArray(data.history) ? data.history : [];
  const gaps = Array.isArray(data.uncoveredTargets) ? data.uncoveredTargets : [];
  const auditEvents = Array.isArray(data.auditEvents) ? data.auditEvents : [];

  const diffHtml = gaps.length
    ? `<table><thead><tr><th>函数</th><th>位置</th><th></th></tr></thead><tbody>${gaps.slice(0, 8).map((g) => {
      const qual = g.class_name ? `${g.class_name}.${g.symbol}` : g.symbol;
      const payload = JSON.stringify({ file: g.path, symbol: g.symbol }).replace(/'/g, '&#39;');
      return `<tr><td><code>${escapeHtml(qual)}</code></td><td>${escapeHtml(g.path)}:${escapeHtml(g.start_line)}</td>`
        + `<td><button class="secondary" onclick='send("generateCase", ${payload})'>生成</button></td></tr>`;
    }).join('')}</tbody></table>`
    : '<div class="empty">当前分支无未覆盖的变更函数。</div>';

  const auditHtml = auditEvents.length
    ? `<table><thead><tr><th>操作</th><th>结果</th><th>耗时</th></tr></thead><tbody>${auditEvents.slice(0, 8).map((ev) => {
      const res = ev.result || 'info';
      const cls = res === 'error' ? 'err' : (res === 'cancelled' ? 'warn' : 'ok');
      return `<tr><td><code>${escapeHtml(ev.op)}</code></td><td><span class="pill ${cls}">${escapeHtml(res)}</span></td><td>${escapeHtml(ev.duration_ms ?? 0)}ms</td></tr>`;
    }).join('')}</tbody></table>`
    : '<div class="empty">暂无操作审计记录。</div>';

  const licBadge = formatLicenseBadge(data.license);
  const licHtml = `<span class="pill ${escapeHtml(licBadge.pillClass)}">${escapeHtml(licBadge.label)}</span>`;

  return tpl
    .replace('{{LICENSE_BADGE}}', licHtml)
    .replace('{{SUBTITLE}}', escapeHtml(data.subtitle || '工作区概览'))
    .replace('{{KPI_CARDS}}', kpiCards)
    .replace('{{HISTORY_META}}', escapeHtml(`${history.length} 条记录`))
    .replace('{{SPARKLINE_SVG}}', renderSparklineSvg(history))
    .replace('{{DIFF_META}}', escapeHtml(`${gaps.length} 个缺口`))
    .replace('{{DIFF_GAPS_HTML}}', diffHtml)
    .replace('{{AUDIT_META}}', escapeHtml(`${auditEvents.length} 条事件`))
    .replace('{{AUDIT_HTML}}', auditHtml);
}

function createDashboardController({
  vscode,
  getRoot,
  getManifestPath,
  bbCall,
  getLastStatus,
  getDriftStatus,
  readAuditEvents,
  output,
}) {
  let panel;

  const collectData = async () => {
    const root = typeof getRoot === 'function' ? getRoot() : '';
    const status = typeof getLastStatus === 'function' ? getLastStatus() : undefined;
    const entries = (status && Array.isArray(status.entries)) ? status.entries : [];
    let history = [];
    let flaky = [];
    let uncoveredTargets = [];
    let license = { valid: false, tier: 'community' };
    if (typeof bbCall === 'function') {
      try {
        license = await bbCall('license_status', {});
      } catch { /* ignore */ }
    }
    if (root && typeof bbCall === 'function') {
      try {
        // bridge 的 blackbox_history 只返回 items；不带 caseName 时是批次汇总，
        // 必须显式 caseName:'*' 才能拿到逐 Case 明细（v0.25.0 showHistory 同类坑）。
        const h = await bbCall('blackbox_history', { root, limit: 20, caseName: '*' });
        history = Array.isArray(h.items) ? h.items : [];
      } catch { /* ignore */ }
      try {
        const f = await bbCall('blackbox_flaky', { root, window: 10, min_runs: 2 });
        flaky = Array.isArray(f.flaky) ? f.flaky : [];
      } catch { /* ignore */ }
      try {
        const d = await bbCall('blackbox_diff_targets', { root, manifest: getManifestPath(), base: 'HEAD' });
        uncoveredTargets = Array.isArray(d.uncovered_targets) ? d.uncovered_targets : [];
      } catch { /* ignore */ }
    }
    const auditEvents = (root && typeof readAuditEvents === 'function')
      ? readAuditEvents(root, { limit: 12, filter: 'all' })
      : [];
    const passedHist = history.filter((r) => r.passed).length;
    const passRate = history.length ? Math.round((passedHist / history.length) * 100) : null;
    const driftMap = typeof getDriftStatus === 'function' ? (getDriftStatus() || new Map()) : new Map();
    const driftedCount = [...(driftMap.values ? driftMap.values() : [])]
      .filter((s) => s === 'drifted' || s === 'no-baseline').length;
    return {
      subtitle: root ? `工作区: ${root}` : '未打开工作区',
      kpi: {
        totalCases: entries.length,
        passRate,
        survivingMutants: 0,
        flakyCount: flaky.length,
        driftedCount,
      },
      license,
      history,
      uncoveredTargets,
      auditEvents,
    };
  };

  const refresh = async () => {
    if (!panel) return;
    const data = await collectData();
    panel.webview.html = buildDashboardHtml(data);
  };

  const open = async () => {
    if (!panel) {
      panel = vscode.window.createWebviewPanel(
        'reelcaseDashboard',
        'Reelcase Dashboard',
        vscode.ViewColumn.One,
        { enableScripts: true },
      );
      panel.onDidDispose(() => { panel = undefined; });
      panel.webview.onDidReceiveMessage(async (msg) => {
        const action = msg && msg.action;
        if (action === 'quickOnboard') await vscode.commands.executeCommand('blackbox.quickOnboard');
        else if (action === 'runAll') await vscode.commands.executeCommand('blackbox.runAll');
        else if (action === 'runChanged') await vscode.commands.executeCommand('blackbox.runChanged');
        else if (action === 'mutateCheck') await vscode.commands.executeCommand('blackbox.mutateCheck');
        else if (action === 'exportDiagnostics') await vscode.commands.executeCommand('blackbox.exportDiagnostics');
        else if (action === 'activateLicense') await vscode.commands.executeCommand('blackbox.activateLicense');
        else if (action === 'generateCase' && msg.payload) {
          const root = typeof getRoot === 'function' ? getRoot() : '';
          const uri = root && msg.payload.file ? vscode.Uri.file(path.join(root, msg.payload.file)) : undefined;
          await vscode.commands.executeCommand('blackbox.generateCaseForSymbol', uri, msg.payload.symbol);
        }
        await refresh();
      });
    } else {
      panel.reveal(vscode.ViewColumn.One);
    }
    await refresh();
    if (output && typeof output.appendLine === 'function') {
      output.appendLine('[Dashboard] 已打开可视化总览面板');
    }
  };

  return { open, refresh, dispose: () => { if (panel) panel.dispose(); } };
}

module.exports = {
  buildDashboardHtml,
  renderSparklineSvg,
  createDashboardController,
};
