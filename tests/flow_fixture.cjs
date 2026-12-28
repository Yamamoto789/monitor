// Synthetic model output shared by the controller and browser tests.
module.exports = {
  cta: { sell_pressure_score: 98 },
  liquidity: { score: 20 },
  leverage_layers: { forced_flow: { score: 0 } },
  current_mechanical_state: { score: 51.81818, state: 'HIGH' },
  scenarios: [
    { scenario_pct: 0, conditional_pre_dealer_risk: 13.4 },
    { scenario_pct: -2, conditional_pre_dealer_risk: 72.4 },
  ],
  momentum_rotation: { securities: { NVDA: { symbol: 'NVDA', lifecycle: 'Mature' } } },
};
