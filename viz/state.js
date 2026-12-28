/** @typedef {Record<string, any>} Payload */
/**
 * @typedef {object} Dashboard
 * @property {Payload | null} options
 * @property {Payload | null} positioning
 * @property {Payload | null} leverageSeries
 * @property {Payload | null} usLeverageSeries
 * @property {Payload | null} singleStockLeverage
 * @property {Payload | null} leverageHealth
 * @property {string} singleStockSort
 * @property {string | null} singleStockSelected
 * @property {string} singleStockPeakWindow
 * @property {number} singleStockSigma
 * @property {Payload | null} mechanicalFlow
 * @property {Payload | null} macroLiquidity
 * @property {Payload | null} marketStructure
 * @property {Payload | null} krMarketStructure
 * @property {string} leverageRange
 * @property {string} leverageMicro
 * @property {string | null} leverageViewMarket
 * @property {string | null} momentumSelected
 * @property {Payload | null} momentumForwardSummaries
 */
/** @type {Dashboard} */
const dashboard = {
  options: null,
  positioning: null,
  leverageSeries: null,
  usLeverageSeries: null,
  singleStockLeverage: null,
  leverageHealth: null,
  singleStockSort: 'highest_remaining_overhang',
  singleStockSelected: null,
  singleStockPeakWindow: 'all',
  singleStockSigma: -1,
  mechanicalFlow: null,
  macroLiquidity: null,
  marketStructure: null,
  krMarketStructure: null,
  leverageRange: '10y',
  leverageMicro: 'composition',
  leverageViewMarket: null,
  momentumSelected: null,
  momentumForwardSummaries: null,
};

export { dashboard };
