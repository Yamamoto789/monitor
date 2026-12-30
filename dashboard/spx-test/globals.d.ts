// Globals shared with docs/options.js, which this page loads before its own script.
declare const SpxRisk: { analyze(chain: unknown, rates: unknown): { summary: object } };
declare let riskBaseline: DailyBaseline | null | undefined;
declare let riskRates: unknown;
declare function paintRisk(): void;
declare function connectChain(source: (signal: AbortSignal) => Promise<Blob>): void;
