import { UI_LANG } from './language.js';
import { finiteNumber, num } from './elements.js';
import { dashboard } from './state.js';
function flowRiskState(score) {
    score = finiteNumber(score);
    if (score === null)
        return 'UNAVAILABLE';
    return score < 25 ? 'LOW' : score < 50 ? 'MEDIUM' : score < 75 ? 'HIGH' : 'EXTREME';
}
function flowStateClass(state) {
    return `flow-state-${String(state || '')
        .toLowerCase()
        .replace(/\s+/g, '-')}`;
}
function flowUsd(value) {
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
function flowPctLabel(value) {
    return finiteNumber(value) === null ? '—' : `${num(value, 0)}%`;
}
function flowGamma(exposure) {
    const risk = exposure?.dealer_gamma_risk || {};
    return {
        score: risk.amplification_risk_score ?? null,
        state: String(risk.sign || 'unavailable').toUpperCase(),
        direction: risk.sign === 'short' ? 'AMPLIFYING' : risk.sign === 'long' ? 'DAMPENING' : 'UNAVAILABLE',
        percentile: risk.historical_percentile ?? null,
        risk,
    };
}
function crossRegimeState(mechanical, macro) {
    if (!Number.isFinite(mechanical) || !Number.isFinite(macro))
        return 'UNAVAILABLE';
    const thresholds = dashboard.macroLiquidity?.cross_regime_thresholds;
    const flowHigh = mechanical >= (thresholds?.mechanical_high ?? 50);
    const macroHigh = macro >= (thresholds?.macro_high ?? 50);
    return flowHigh && macroHigh
        ? 'CASCADE RISK'
        : flowHigh
            ? 'FLOW FRAGILE'
            : macroHigh
                ? 'MACRO STRESS'
                : 'NORMAL';
}
export { crossRegimeState, flowGamma, flowPctLabel, flowRiskState, flowStateClass, flowUsd };
