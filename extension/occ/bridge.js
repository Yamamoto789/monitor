"use strict";
if (location.pathname === '/monitor/' && self === top) {
    let cached, pending;
    document.addEventListener('monitor-occ-read', async () => {
        if (location.hash !== '#options' || document.hidden)
            return;
        let result;
        try {
            if (!cached || Date.now() - cached.received >= 20000) {
                pending ??= chrome.runtime.sendMessage('OCC-SPX').finally(() => {
                    pending = null;
                });
                cached = await pending;
            }
            result = cached;
        }
        catch {
            result = null;
        }
        if (location.hash === '#options')
            document.dispatchEvent(new CustomEvent('monitor-occ-report', { detail: result }));
    });
    document.addEventListener('monitor-occ-probe', () => {
        document.documentElement.dataset.monitorOcc = '1';
    });
}
