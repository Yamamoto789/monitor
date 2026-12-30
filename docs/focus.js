'use strict';
function quoteAge(ms) {
    if (typeof ms !== 'number' || !Number.isSafeInteger(ms) || ms <= 0 || ms > Date.now())
        return '時間無效';
    const seconds = Math.floor((Date.now() - ms) / 1000);
    return Math.floor(seconds / 60) + ' 分 ' + (seconds % 60) + ' 秒';
}
// A single delayed Call/Put pair. No events from this stream enter the chain or risk model.
const watchStrike = (() => {
    const starts = [];
    const endpoint = 'https://demo.dxfeed.com/webservice/rest/eventSource.json';
    const utc = (ms) => new Date(ms).toISOString().slice(11, 19);
    return function watch(signal, panel) {
        let key, symbols = [], stream = null, timer, latest = new Map(), message = '';
        function write(selector, text) {
            const node = panel.querySelector(selector);
            if (!node)
                throw Error('Missing ' + selector);
            node.textContent = text;
        }
        function paint() {
            if (document.hidden)
                return;
            if (!key)
                return;
            panel.hidden = false;
            write('small', message);
            symbols.forEach((name, i) => {
                const q = latest.get(name);
                const side = panel.querySelectorAll('span')[i];
                side.textContent =
                    (i ? 'Put' : 'Call') +
                        (q
                            ? '  ' +
                                q.bidPrice.toFixed(2) +
                                ' / ' +
                                q.askPrice.toFixed(2) +
                                ' · ' +
                                utc(Math.min(q.bidTime, q.askTime)) +
                                ' UTC · ' +
                                quoteAge(Math.min(q.bidTime, q.askTime)) +
                                '前'
                            : '  —');
            });
        }
        function close() {
            clearTimeout(timer);
            stream?.close();
            stream = null;
        }
        function open() {
            if (signal.aborted || document.hidden || !key || !window.EventSource)
                return;
            const now = Date.now();
            while (starts.length && now - starts[0] >= 60000)
                starts.shift();
            if (starts.length >= 8) {
                message = '切換頻繁，稍後自動連線';
                timer = setTimeout(open, starts[0] + 60100 - now);
                return;
            }
            starts.push(now);
            const url = new URL(endpoint);
            url.search = new URLSearchParams({ events: 'Quote', symbols: symbols.join(',') }).toString();
            const connection = new EventSource(url);
            stream = connection;
            function retry() {
                if (stream !== connection)
                    return;
                close();
                message = '串流暫停 · 30 秒後重試';
                paint();
                timer = setTimeout(open, 30000);
            }
            connection.onerror = retry;
            connection.onmessage = (event) => {
                if (stream !== connection)
                    return;
                try {
                    const payload = JSON.parse(event.data);
                    if (payload.status !== 'OK')
                        return retry();
                    for (const name of symbols) {
                        const q = payload.Quote?.[name], old = latest.get(name);
                        if (!DelayedTest.usable(name, q) || (old && (q.bidTime < old.bidTime || q.askTime < old.askTime)))
                            continue;
                        latest.set(name, q);
                        message = '延遲串流 · 買 / 賣 · 時間取較早一側';
                    }
                }
                catch {
                    retry();
                }
            };
        }
        function resume() {
            close();
            if (!document.hidden) {
                paint();
                open();
            }
        }
        const clock = setInterval(paint, 1000);
        document.addEventListener('visibilitychange', resume);
        signal.addEventListener('abort', () => {
            close();
            clearInterval(clock);
            document.removeEventListener('visibilitychange', resume);
            panel.hidden = true;
        }, { once: true });
        return function choose(expiry, strike) {
            const label = expiry + ' · ' + strike;
            if (key === label)
                return paint();
            close();
            key = label;
            const [date, root] = expiry.split(' ');
            symbols = ['C', 'P'].map((right) => '.' + root + date.replaceAll('-', '').slice(2) + right + strike);
            latest = new Map();
            message = window.EventSource ? '訂閱延遲買賣價…' : '瀏覽器不支援串流';
            write('b', label);
            paint();
            timer = setTimeout(open, 300);
        };
    };
})();
