// The extension uses only the messaging part of the Chrome API.

/** Raw OCC report and the time it was received. */
interface OccReport {
  text: string;
  received: number;
}

declare const chrome: {
  runtime: {
    id: string;
    sendMessage(message: 'OCC-SPX'): Promise<OccReport | null>;
    onMessage: {
      /** Returning true keeps the channel open for an asynchronous reply. */
      addListener(
        listener: (
          message: unknown,
          sender: { id?: string; frameId?: number; url?: string },
          reply: (response: OccReport | null) => void,
        ) => true | undefined,
      ): void;
    };
  };
};
