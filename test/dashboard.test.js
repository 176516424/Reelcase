const test = require('node:test');
const assert = require('node:assert/strict');
const { buildDashboardHtml, renderSparklineSvg, createDashboardController } = require('../ui/dashboard');

test('v0.26.0: renderSparklineSvg 对空历史给出引导，有记录时输出 SVG 柱状图', () => {
  const empty = renderSparklineSvg([]);
  assert.ok(empty.includes('暂无历史回放记录'));

  const svg = renderSparklineSvg([
    { case_name: 'c1', passed: true, duration_seconds: 0.05 },
    { case_name: 'c2<script>', passed: false, duration_seconds: 0.12 },
  ]);
  assert.ok(svg.startsWith('<svg '));
  assert.ok(svg.includes('#3fb950'));
  assert.ok(svg.includes('#f85149'));
  assert.ok(!svg.includes('<script>'), 'title 必须经过 HTML 转义');
});

test('v0.26.0: buildDashboardHtml 渲染 KPI、变更缺口与脱敏审计表', () => {
  const html = buildDashboardHtml({
    subtitle: '工作区: /tmp/demo',
    kpi: {
      totalCases: 12,
      passRate: 92,
      survivingMutants: 1,
      flakyCount: 0,
      driftedCount: 2,
    },
    history: [{ case_name: 'c1', passed: true, duration_ms: 35 }],
    uncoveredTargets: [{ path: 'src/api.py', start_line: 14, symbol: 'create_order', class_name: 'OrderSvc' }],
    auditEvents: [{ op: 'blackbox.runAll', result: 'success', duration_ms: 120 }],
  });
  assert.ok(html.includes('Reelcase 总览仪表盘'));
  assert.ok(html.includes('92%'));
  assert.ok(html.includes('OrderSvc.create_order'));
  assert.ok(html.includes('blackbox.runAll'));
  assert.ok(html.includes('30秒体检当前项目'));
});

test('v0.26.0: 生成按钮对含单引号的路径做属性转义，防止 HTML 属性截断', () => {
  const html = buildDashboardHtml({
    kpi: {}, history: [],
    uncoveredTargets: [{ path: "src/o'Brien.py", start_line: 3, symbol: 'f' }],
    auditEvents: [],
  });
  assert.ok(html.includes('&#39;'), 'payload 中的单引号必须转义');
  assert.ok(!html.includes("send(\"generateCase\", {\"file\":\"src/o'Brien.py\""), '不得保留可截断属性的原始单引号');
});

test('v0.26.0: collectData 必须按 caseName:* 读取 bridge 的 items，且用真实漂移状态计数', async () => {
  const calls = [];
  let html = '';
  const vscode = {
    ViewColumn: { One: 1 },
    window: {
      createWebviewPanel: () => ({
        webview: {
          set html(val) { html = val; },
          onDidReceiveMessage() { return { dispose() {} }; },
        },
        onDidDispose() { return { dispose() {} }; },
        reveal() {},
        dispose() {},
      }),
    },
  };
  const controller = createDashboardController({
    vscode,
    getRoot: () => '/tmp/demo',
    getManifestPath: () => '/tmp/demo/workbench.json',
    bbCall: async (cmd, args) => {
      calls.push({ cmd, args });
      if (cmd === 'blackbox_history') {
        return { ok: true, items: [
          { case_name: 'c1', passed: true, duration_ms: 20 },
          { case_name: 'c2', passed: false, duration_ms: 80 },
        ] };
      }
      if (cmd === 'blackbox_flaky') return { ok: true, flaky: [] };
      if (cmd === 'blackbox_diff_targets') return { ok: true, uncovered_targets: [] };
      return {};
    },
    getLastStatus: () => ({ entries: [{ name: 'c1' }, { name: 'c2' }] }),
    getDriftStatus: () => new Map([['c1', 'drifted'], ['c2', 'no-baseline']]),
    readAuditEvents: () => [],
    output: { appendLine() {} },
  });
  await controller.open();
  const histCall = calls.find((c) => c.cmd === 'blackbox_history');
  assert.ok(histCall, '必须调用 blackbox_history');
  assert.equal(histCall.args.caseName, '*', '必须请求跨 Case 逐条明细');
  assert.ok(html.includes('2 条记录'), `历史明细必须进入仪表盘，实际 HTML: ${html.slice(0, 400)}`);
  assert.ok(html.includes('50%'), '通过率应由逐条明细计算得出');
  assert.ok(html.includes('2'), '漂移计数应来自 lastDrift');
  controller.dispose();
});

test('v0.28.0: formatLicenseBadge 与 Dashboard 授权徽章渲染', () => {
  const { formatLicenseBadge } = require('../ui/license');
  assert.equal(formatLicenseBadge({ valid: false }).isPro, false);
  const team = formatLicenseBadge({ valid: true, tier: 'team', holder: 'Acme', seats: 8, days_remaining: 300 });
  assert.equal(team.isPro, true);
  assert.ok(team.label.includes('TEAM'));
  assert.ok(team.label.includes('8 席位'));

  const html = buildDashboardHtml({
    license: { valid: true, tier: 'pro', holder: 'Alice', days_remaining: 100 },
    kpi: { totalCases: 1 },
  });
  assert.ok(html.includes('PRO · Alice'));
  assert.ok(html.includes('激活授权'));
});
