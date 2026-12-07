/**
 * 结构化进度追踪器与 AI 用量/降级摘要格式化工具（v0.22.0）。
 *
 * 将 callBridge 的 (human, payload) 回调转为 VS Code withProgress 的增量百分比，
 * 并统一格式化 AI token 消耗与跨档降级提示。
 */

function createProgressTracker(progress, output) {
  let lastPercent = 0;
  return function onProgress(human, payload) {
    if (output && typeof output.appendLine === 'function' && human) {
      output.appendLine(human);
    }
    if (!progress || typeof progress.report !== 'function') return;
    if (payload && typeof payload === 'object' && payload.type === 'progress') {
      const idx = Number(payload.index);
      const total = Number(payload.total);
      const msg = payload.message ? String(payload.message) : '';
      const hasFraction = Number.isFinite(idx) && Number.isFinite(total) && total > 0;
      const label = hasFraction
        ? `${idx}/${total}${msg ? ` · ${msg}` : ''}`
        : (msg || payload.phase || '执行中…');
      let increment;
      if (hasFraction) {
        const pct = Math.max(0, Math.min(100, Math.round((idx / total) * 100)));
        if (pct > lastPercent) {
          increment = pct - lastPercent;
          lastPercent = pct;
        }
      }
      progress.report(increment !== undefined ? { message: label, increment } : { message: label });
      return;
    }
    if (human) {
      progress.report({ message: String(human) });
    }
  };
}

function formatAiUsageSummary(result) {
  if (!result || typeof result !== 'object') return '';
  const usage = result.usage_summary || result.usage || null;
  const parts = [];
  if (usage && typeof usage === 'object') {
    const total = Number(usage.total_tokens ?? usage.total ?? 0);
    const calls = Number(usage.calls ?? 0);
    if (total > 0) {
      parts.push(`AI 用量 ${total} tokens${calls > 0 ? ` / ${calls} 次调用` : ''}`);
    }
    if (usage.estimated) parts.push('含估算');
  }
  if (result.fallback_profile || result.fallback_used) {
    const fb = typeof result.fallback_profile === 'string'
      ? result.fallback_profile
      : String(result.fallback_used);
    parts.push(`已降级至 ${fb}`);
  }
  return parts.join(' · ');
}

module.exports = {
  createProgressTracker,
  formatAiUsageSummary,
};
