/**
 * 授权状态徽章与激活流辅助模块（v0.28.0）。
 */
function formatLicenseBadge(status) {
  if (!status || !status.valid) {
    if (status && status.reason === 'expired') {
      return {
        label: 'Community（授权已过期）',
        pillClass: 'warn',
        isPro: false,
      };
    }
    return {
      label: 'Community · 开源免费版',
      pillClass: '',
      isPro: false,
    };
  }
  const tier = String(status.tier || 'pro').toUpperCase();
  const seats = status.tier === 'team' ? ` · ${status.seats || 1} 席位` : '';
  const days = Number.isFinite(status.days_remaining) ? `（余 ${status.days_remaining} 天）` : '';
  return {
    label: `${tier} · ${status.holder || 'Licensed'}${seats}${days}`,
    pillClass: 'ok',
    isPro: true,
  };
}

module.exports = { formatLicenseBadge };
