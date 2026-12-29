'use strict';

// Only the anonymous feed enters this worker. Cache is scoped to one foreground connection.
importScripts('./greeks.js?v=worker1', './delayed.js?v=worker1', './options.js?v=worker1');
const cache = {};
self.onmessage = async ({ data }) => {
  try {
    const progress = (done, total) => self.postMessage({ progress: [done, total] });
    self.postMessage(await calculateChain(new AbortController().signal, progress, cache, data.rates));
  } catch (error) {
    self.postMessage({ error: error.message === 'C1' ? 'C1' : 'DX' });
  }
};
