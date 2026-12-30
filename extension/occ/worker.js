"use strict";
// A single, fixed public batch report. Never accept a URL, headers or credentials from the page.
const report = 'https://marketdata.theocc.com/series-search?symbolType=U&symbol=SPX';
let pending;
async function download() {
    const response = await fetch(report, {
        cache: 'no-store',
        credentials: 'omit',
        redirect: 'error',
        referrerPolicy: 'no-referrer',
        signal: AbortSignal.timeout(20000),
    });
    if (!response.ok || Number(response.headers.get('content-length')) > 12000000)
        throw Error();
    const text = await response.text();
    if (!text.startsWith('Series Search Results for SPX') || text.length > 12000000)
        throw Error();
    return { text, received: Date.now() };
}
chrome.runtime.onMessage.addListener((request, sender, reply) => {
    if (request !== 'OCC-SPX' || sender.id !== chrome.runtime.id || sender.frameId !== 0 || !sender.url)
        return;
    const url = new URL(sender.url);
    if (url.origin !== 'https://yamamoto789.github.io' || url.pathname !== '/monitor/')
        return;
    pending ??= download().finally(() => {
        pending = null;
    });
    pending.then(reply, () => reply(null));
    return true;
});
