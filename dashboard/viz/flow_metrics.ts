import { UI_LANG } from './language.js';
import { finiteNumber, num } from './elements.js';
import { dashboard } from './state.js';
import type { GammaRisk, Numeric, OptionExposure } from './payloads.js';

export type RiskState = 'UNAVAILABLE' | 'LOW' | 'MEDIUM' | 'HIGH' | 'EXTREME';

function flowRiskState(score: Numeric | string | undefined): RiskState {
  score = finiteNumber(score);
  if (score === null) return 'UNAVAILABLE';
  return score < 25 ? 'LOW' : score < 50 ? 'MEDIUM' : score < 75 ? 'HIGH' : 'EXTREME';
}

function flowStateClass(state: string | undefined): string {
  return `flow-state-${String(state || '')
    .toLowerCase()
    .replace(/\s+/g, '-')}`;
}

function flowUsd(value: unknown): string {
  const amount = finiteNumber(value);
  return amount === null
    ? '—'
    : new Intl.NumberFormat(UI_LANG === 'en' ? 'en-US' : 'zh-Hant', {
        style: 'currency',
        currency: 'USD',
        notation: 'compact',
        maximumFractionDigits: 1,
      }).format(amount);
}

function flowPctLabel(value: unknown): string {
  return finiteNumber(value) === null ? '—' : `${num(value, 0)}%`;
}

function flowGamma(exposure: OptionExposure | null | undefined) {
  const risk: GammaRisk = exposure?.dealer_gamma_risk || {};
  return {
    score: risk.amplification_risk_score ?? null,
    state: String(risk.sign || 'unavailable').toUpperCase(),
    direction: risk.sign === 'short' ? 'AMPLIFYING' : risk.sign === 'long' ? 'DAMPENING' : 'UNAVAILABLE',
    percentile: risk.historical_percentile ?? null,
    risk,
  };
}

function crossRegimeState(mechanical: Numeric, macro: Numeric): string {
  if (!Number.isFinite(mechanical) || !Number.isFinite(macro)) return 'UNAVAILABLE';
  const thresholds = dashboard.macroLiquidity?.cross_regime_thresholds;
  const flowHigh = mechanical! >= (thresholds?.mechanical_high ?? 50);
  const macroHigh = macro! >= (thresholds?.macro_high ?? 50);
  return flowHigh && macroHigh
    ? 'CASCADE RISK'
    : flowHigh
      ? 'FLOW FRAGILE'
      : macroHigh
        ? 'MACRO STRESS'
        : 'NORMAL';
}

export type GammaState = ReturnType<typeof flowGamma>;
export { crossRegimeState, flowGamma, flowPctLabel, flowRiskState, flowStateClass, flowUsd };
