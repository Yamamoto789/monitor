// Compact layout produced by jsonChain: two five-field legs, then bid/ask timestamps.
type QuotePair = Array<number | null | undefined>;
type StrikeGroups = Map<string, Map<number, QuotePair>>;
// Only the named events are read. The overlay validates provider fields before use.
interface IndexEvents {
  Trade?: Record<string, { eventSymbol?: unknown; time?: unknown; dayId?: unknown;
    price?: unknown; extendedTradingHours?: unknown } | undefined>;
  Summary?: Record<string, { eventSymbol?: unknown; dayId?: unknown; prevDayId?: unknown;
    prevDayClosePrice?: unknown } | undefined>;
}
interface PricingInput {
  groups: StrikeGroups;
  time: number;
  count: number;
  priced: number;
  licensed?: boolean;
  indices?: IndexEvents;
}
interface PricingBatch {
  readonly capacity: number;
  readonly active: boolean;
  // One row per strike, [K, C midpoint, C OI, P midpoint, P OI]. The returned
  // nine fields per side are valid until the next synchronous batch.
  run(rows: Float64Array, forward: number, years: number, discount: number): Float64Array | undefined;
}
interface LegQuote {
  iv: number;
  gamma: number;
  amounts: number[];
}
type PriceLeg = (mid: number, forward: number, strike: number, years: number,
  discount: number, sign: 1 | -1, oi: number) => LegQuote | null;
type StrikeLegs = Array<{ iv: number; gamma: number; gex: number } | null>;
interface ExpiryRisk {
  f: number;
  net: number;
  used: number;
  strikes: Map<number, StrikeLegs>;
  rate: number;
  smile: Array<number | null>;
}
interface Shock { shock: number; call: number; put: number }
interface IntradayInputs {
  anchor: string;
  session: string;
  fundingDay: string;
  sales: number[];
  volatility: number[];
  windows: number[][];
  k: number;
  floor: number;
  weights: number[];
  funding: number;
  weak: number;
}
interface DailyBaseline extends ObservationSeries {
  study?: Study;
  intraday?: IntradayInputs;
}
interface LocalBaseline { date: string; score: number; forced: number; weight: number; missing?: string[] }

interface OptionRecord {
  option: string;
  bid?: number | null;
  ask?: number | null;
  bid_time?: number | null;
  ask_time?: number | null;
  open_interest?: number | null;
  iv?: number | null;
  gamma?: number | null;
  quoted_at?: string;
}
interface ChainSnapshot {
  timestamp: string;
  data: { symbol: string; options: OptionRecord[] };
  coverage?: { requested: number; received: number; priced: number; valid: number };
  source?: string;
  directoryDate?: string;
  indices?: IndexEvents;
  local_baseline?: LocalBaseline;
  verified?: boolean;
}
interface Chain extends PricingInput {
  c1Count?: number;
  inventory?: boolean;
  theta?: boolean;
  intraday?: boolean;
  origin?: string;
  verified?: boolean;
  dx?: boolean;
  zeroBid?: number;
  old?: number;
  directoryDate?: string;
  local?: LocalBaseline;
}
type RiskSummary = ReturnType<typeof SpxRisk.analyze>['summary'] & { local?: LocalBaseline | null };
type PricedChain = { chain: Chain; result: { series: Map<string, ExpiryRisk>; summary: RiskSummary } };
type Source = (signal: AbortSignal) => Blob | Promise<Blob | PricedChain>;
type WorkerReply = { progress: [number, number] } | { error: 'C1' | 'DX' } | PricedChain;
