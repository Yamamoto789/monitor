import type {
  KoreanLeverage,
  LeverageHealth,
  MacroLiquidity,
  MarketStructure,
  MechanicalFlow,
  MomentumOptions,
  OptionContext,
  Positioning,
  SingleStockLeverage,
  UsLeverage,
} from './payloads.js';

/** Latest response of each feed plus the current view selections. */
export interface Dashboard {
  options: OptionContext | null;
  positioning: Positioning | null;
  leverageSeries: KoreanLeverage | null;
  usLeverageSeries: UsLeverage | null;
  singleStockLeverage: SingleStockLeverage | null;
  leverageHealth: LeverageHealth | null;
  singleStockSort: string;
  singleStockSelected: string | null;
  singleStockPeakWindow: string;
  singleStockSigma: number;
  mechanicalFlow: MechanicalFlow | null;
  macroLiquidity: MacroLiquidity | null;
  marketStructure: MarketStructure | null;
  krMarketStructure: MarketStructure | null;
  leverageRange: string;
  leverageMicro: string;
  leverageViewMarket: string | null;
  momentumSelected: string | null;
  momentumForwardSummaries: MomentumOptions | null;
}

const dashboard: Dashboard = {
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
