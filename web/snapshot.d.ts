type DatedRow = [date: string, ...values: number[]];
interface ObservationSeries {
  rows: DatedRow[];
  fallback?: boolean;
}
interface Correlations { n: number; lossCorr: number | null; volCorr: number | null }
interface Outcomes { n: number; ret: number | null; drawdown: number | null; vol: number | null }
interface ValidationPeriod {
  days: number;
  base: Correlations;
  trial: Correlations;
  volDelta95?: number[];
}
interface Study {
  start: string;
  end: string;
  observations: number;
  cboeCloses?: string[];
  horizons: {
    days: number;
    total: Outcomes & Correlations;
    nonoverlap: Correlations;
    bands: Outcomes[];
  }[];
  calibration?: {
    candidate: number;
    folds: { start: string; end: string; trainedThrough: string; train: number; weights: number[] }[];
    holdout: ValidationPeriod[];
    rolling: ValidationPeriod[];
  };
}
interface MarketSnapshot {
  version: number;
  checked: string;
  completedSession: string;
  seven?: DailyBaseline;
  pressure?: ObservationSeries;
  liquidity?: ObservationSeries;
  rates?: ObservationSeries & { curves?: unknown };
  positions?: ObservationSeries;
  combined?: ObservationSeries;
}
type SeriesName = 'seven' | 'pressure' | 'liquidity' | 'rates' | 'positions' | 'combined';
type DateLabel = (name: SeriesName) => string;
