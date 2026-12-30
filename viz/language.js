import { htmlNodes, num } from './elements.js';
const LANG_STORAGE_KEY = 'options-intelligence-language';
const LANG_QUERY = new URLSearchParams(location.search).get('lang');
function storedLanguage() {
    try {
        const saved = localStorage.getItem(LANG_STORAGE_KEY);
        return ['en', 'zh-Hant'].includes(LANG_QUERY ?? '')
            ? LANG_QUERY
            : ['en', 'zh-Hant'].includes(saved ?? '')
                ? saved
                : 'zh-Hant';
    }
    catch (_error) {
        return LANG_QUERY === 'en' ? 'en' : 'zh-Hant';
    }
}
const UI_LANG = storedLanguage();
const EN_REPLACEMENTS = [
    [/^(\d+) 根 (.+) K · 約 (\d+) 個月$/, '$1 $2 candles · about $3 months'],
    [/^省略 (\d+) 個遠端微小 GEX$/, '$1 distant immaterial GEX strikes omitted'],
    [/^輸入波動率 × ([\d.]+)$/, 'Input volatility × $1'],
    [/^將波動率上調 ([\d.]+)%$/, 'Increase volatility by $1%'],
    [
        /^• Dealer gamma regime 為 short；模擬波動率倍率 ([\d.]+)。$/,
        '• Dealer Gamma regime is short; simulated volatility multiplier is $1.',
    ],
    [
        /^• 目前已有 (\d+) 個列示價位在本交易日高低區間內被觸及。$/,
        '• $1 listed levels have already been touched within today’s session range.',
    ],
    [/^(\d+(?:\.\d+)?) 天$/, '$1 days'],
    [/^(\d+(?:\.\d+)?) 小時$/, '$1 hours'],
    [/^(\d+) 分鐘$/, '$1 minutes'],
    [/^(\d+) 個時間步$/, '$1 time steps'],
    [/^(\d[\d,]*) 條路徑 × (\d+) 步$/, '$1 paths × $2 steps'],
    [/^(\d[\d,]*) 條模擬路徑/, '$1 simulated paths'],
    [/^完整 (.+) 明細（(\d+)）$/, 'Full $1 details ($2)'],
    [/^完整(.+)（(\d+)）$/, 'Full $1 ($2)'],
    [/^(\d+) 個履約價$/, '$1 strikes'],
    [/^(\d+) 個到期日$/, '$1 expiries'],
    [/^(\d+) 個警告/, '$1 warning(s)'],
    [/^警告（(\d+)）$/, 'Warnings ($1)'],
    [/^有效 IV ([\d,]+)$/, 'Valid IV $1'],
    [/^有效 IV ([\d,]+) \/ 合約 ([\d,]+)$/, 'Valid IV $1 / Contracts $2'],
    [/^過期門檻 (.+)$/, 'Stale threshold $1'],
    [/^距現價 ([+−-]?[\d.]+%)$/, 'vs spot $1'],
    [/^現價 (.+)$/, 'Spot $1'],
    [/^現在 (.+)$/, 'Now $1'],
    [/^履約價 (.+)$/, 'Strike $1'],
    [/^到期 (.+)$/, 'Expiry $1'],
    [/^淨貢獻 (.+)$/, 'Net contribution $1'],
    [/^最大刻度 (.+)$/, 'Max scale $1'],
    [/^左尾 (.+)$/, 'Left tail $1'],
    [/^右尾 (.+)$/, 'Right tail $1'],
    [/^近 (\d+) 日 (.+)$/, 'Nearest $1D $2'],
    [/^Put Skew ([+−-]?[\d.]+) 個百分點$/, 'Put skew $1 vol points'],
    [/^Call Skew ([+−-]?[\d.]+) 個百分點$/, 'Call skew $1 vol points'],
    [/^([+−-]?[\d.]+) 個百分點$/, '$1 vol points'],
    [/^窗口 (.+) 至 (.+)$/, 'Window $1 to $2'],
    [/^本機結束時間 (.+)$/, 'Local session end $1'],
    [/^資料覆蓋：(.+)$/, 'Data coverage: $1'],
    [/^延遲 (\d+) 秒；資料過期門檻 (\d+) 秒。$/, 'Delay $1 seconds; stale threshold $2 seconds.'],
    [/收盤後使用/g, 'after the close, use'],
    [
        /寫入 JSONL，再回到此處檢查覆蓋率與 Brier 分數。/g,
        'to write JSONL, then return here to review coverage and Brier score.',
    ],
    [/載入中…/g, 'Loading…'],
    [/正在取得/g, 'Loading '],
    [/正在讀取歷史觀測/g, 'Loading historical observations'],
    [/沒有品質警告/g, 'No data-quality warnings'],
    [/未支援的資料源/g, 'Unsupported data source'],
    [/尚未重啟/g, 'has not restarted yet'],
    [/已自動使用舊模型 key 相容/g, 'using legacy model key compatibility'],
    [/個履約價/g, ' strikes'],
    [/個到期日/g, ' expiries'],
    [/個價位/g, ' levels'],
    [/個訊號/g, ' signals'],
    [/份合約/g, ' contracts'],
    [/條模擬路徑/g, ' simulated paths'],
    [/個時間步/g, ' time steps'],
    [/天內到期/g, 'DTE window'],
    [/佔 Put OI/g, 'of Put OI'],
    [/佔 Call OI/g, 'of Call OI'],
    [/佔比/g, ' share'],
    [/淨貢獻/g, 'Net contribution'],
    [/主要分類/g, 'Primary category'],
    [/目前沒有/g, 'No current '],
    [/資料不可用/g, 'data unavailable'],
    [/待補資料/g, 'data pending'],
];
const EN_EXACT = {
    'Participant Matrix · 渠道狀態': 'Participant matrix · Channel status',
    狀態: 'Status',
    'As-of / 頻率': 'As-of / frequency',
    '方法／來源': 'Method / source',
    動態解讀: 'Market interpretation',
    '方法、證據與限制': 'Methods, evidence and limitations',
    當前市場指標明細: 'Current market indicators',
    已略過: 'Skipped',
    '待自有／授權資料': 'Requires user or licensed data',
    載入動能期權: 'Load momentum options',
    更新動能期權: 'Refresh momentum options',
    '載入動能期權中…': 'Loading momentum options…',
    中文: 'ZH',
    顯示主題: 'Display theme',
    介面語言: 'Interface language',
    自動: 'Auto',
    白天: 'Light',
    黑夜: 'Dark',
    跟隨使用者系統外觀: 'Follow system appearance',
    白天淺色模式: 'Light theme',
    黑夜深色模式: 'Dark theme',
    代碼: 'Symbol',
    資料源: 'Data source',
    總覽: 'Overview',
    日內概率: 'Intraday probabilities',
    資金流監控器: 'Mechanical Flow Monitor',
    宏觀流動性: 'Macro Liquidity',
    '正在載入全市場資金流監控器…': 'Loading the market-wide Mechanical Flow Monitor…',
    '正在載入宏觀流動性與融資壓力…': 'Loading Macro Liquidity & Funding Stress…',
    指標明細: 'Metric details',
    資料源覆蓋與缺口: 'Source coverage and gaps',
    模型邊界: 'Model boundaries',
    歷史分位: 'Historical percentile',
    觀測值: 'Observation',
    '參與者／渠道': 'Participant / channel',
    美國股票: 'US equities',
    韓國股票: 'Korean equities',
    日本股票: 'Japanese equities',
    全球股票: 'Global equities',
    加密資產: 'Crypto assets',
    外匯: 'FX',
    利率: 'Rates',
    正常: 'Normal',
    警戒: 'Warning',
    高位警報: 'Critical',
    部分可用: 'Partially available',
    去槓桿階段: 'Deleveraging stage',
    中位去槓桿進度: 'Median deleveraging progress',
    可用觀測: 'Available observations',
    資料源覆蓋: 'Source coverage',
    槓桿溫度計: 'Leverage thermometer',
    'R2 融資／存管金': 'R2 margin / deposits',
    '強平／未收': 'Liquidation / unsettled',
    五日強平均: '5-day liquidation mean',
    韓國專用: 'Korea only',
    運行狀態: 'Runtime status',
    存取方式: 'Access',
    '限制／替代': 'Limits / replacement',
    'GEX by strike': 'GEX by strike',
    'OI Wall': 'OI Wall',
    'IV 期限結構': 'IV term structure',
    關鍵價位: 'Key levels',
    資料品質: 'Data quality',
    資料時效: 'Data freshness',
    資料完整度: 'Data completeness',
    前收: 'Previous close',
    偏度: 'Skewness',
    類型: 'Type',
    價位: 'Level',
    現價: 'Spot',
    角色: 'Role',
    合約: 'Contracts',
    解讀: 'Interpretation',
    左尾: 'Left tail',
    右尾: 'Right tail',
    支撐: 'Support',
    壓力: 'Resistance',
    最高: 'High',
    強度: 'Strength',
    級別: 'Severity',
    分類: 'Category',
    方向: 'Direction',
    說明: 'Description',
    收高於: 'Close above',
    距現價: 'vs spot',
    到期日: 'Expiry',
    履約價: 'Strike',
    合約數: 'Contracts',
    不適用: 'N/A',
    高風險: 'High risk',
    中風險: 'Medium risk',
    '0DTE': '0DTE',
    最小: 'Min',
    最大: 'Max',
    模型驗證: 'Model validation',
    低於現價: 'Below spot',
    高於現價: 'Above spot',
    對沖交易: 'Hedging flow',
    '總 OI': 'Total OI',
    遠月溢價: 'Back-month premium',
    近月溢價: 'Front-month premium',
    訊號總數: 'Total signals',
    尾部風險: 'Tail risk',
    履約價區: 'Strike zone',
    最可能收盤: 'Most likely close',
    隱含波動率: 'Implied volatility',
    '近月 ATM IV': 'Front ATM IV',
    '遠月 ATM IV': 'Back ATM IV',
    完整度: 'Completeness',
    'GEX 集中': 'GEX concentration',
    移除最近到期後: 'After nearest expiry rolls off',
    'Gamma 情境': 'Gamma scenario',
    'Dealer Gamma 情境': 'Dealer Gamma scenario',
    天: 'days',
    小時: 'hours',
    分鐘: 'minutes',
    高: 'High',
    中: 'Medium',
    最大正: 'Largest positive',
    最大負: 'Largest negative',
    假設驅動: 'Assumption-driven',
    眾數: 'Mode',
    寬度: 'Width',
    '限制：': 'Limitations:',
    較目前: 'vs current',
    '所有有效 Call OI 視為 Dealer Long；所有有效 Put OI 視為 Dealer Short。': 'All valid Call OI is treated as Dealer Long; all valid Put OI as Dealer Short.',
    '若持倉假設成立且 Dealer 動態進行 Delta 對沖，標的上漲時可能賣出標的或期貨，下跌時可能買入。': 'If the position assumption holds and dealers dynamically delta-hedge, they may sell the underlying/futures as price rises and buy as it falls.',
    '當潛在避險敏感度相對市場流動性足夠大時，逆勢對沖才可能壓低實現波動，增加均值回歸與價格釘住機率。': 'Counter-trend hedging can suppress realized volatility and increase mean reversion or pinning only when potential hedge sensitivity is large relative to market liquidity.',
    '這是依選定 dealer position model 產生的條件式情境，不是已觀測的做市商庫存、實際對沖交易量或市場 regime 識別。': 'This is a conditional scenario from the selected dealer-position model, not observed dealer inventory, actual hedge volume or market-regime identification.',
    觸及: 'Touch',
    活躍度: 'Activity',
    集中: 'Concentration',
    次期限相對規模: 'Next-expiry relative size',
    候選期限遷移: 'Candidate expiry migration',
    候選承接: 'Candidate replacement',
    數值: 'Value',
    細節: 'Details',
    '50% 區間': '50% interval',
    '90% 區間': '90% interval',
    現價下方: 'Below spot',
    現價上方: 'Above spot',
    開: 'Open',
    低: 'Low',
    收: 'Close',
    漲跌: 'Change',
    成交量: 'Volume',
    價格: 'Price',
    更新: 'Updated',
    占全部: 'Share of total',
    位置: 'Position',
    名稱: 'Name',
    盤前: 'Pre-market',
    放大波動: 'Amplify volatility',
    '若持倉假設成立且 Dealer 動態進行 Delta 對沖，標的上漲時可能增加標的或期貨多頭避險，下跌時可能增加賣出避險。': 'If the position assumption holds and dealers dynamically delta-hedge, they may add long underlying or futures hedges as price rises and add selling hedges as price falls.',
    '當潛在避險敏感度相對市場流動性足夠大時，順勢對沖才可能放大突破、實現波動與尾部行情。': 'Only when potential hedge sensitivity is large relative to market liquidity can pro-trend hedging materially amplify breakouts, realized volatility and tail moves.',
};
const EN_TERMS = [
    ['數值', 'Value'],
    ['細節', 'Details'],
    ['強度', 'Strength'],
    ['占全部', 'Share of total'],
    ['眾數', 'Mode'],
    ['履約價區', 'Strike zone'],
    ['距現價', 'vs spot'],
    ['較目前', 'vs current'],
    ['示範資料（合成）', 'Synthetic demo data'],
    ['Dealer 部位', 'Dealer position'],
    ['已結算觀測', 'settled observations'],
    ['需要收盤後結算 forecast', 'Forecast must be settled after the close'],
    ['可先下載', 'Download '],
    ['Put OI（左）', 'Put OI (left)'],
    ['Call OI（右）', 'Call OI (right)'],
    ['0–7 DTE 活躍度', '0–7 DTE activity'],
    ['GEX 集中', 'GEX concentration'],
    ['異常訊號', 'Anomaly signals'],
    ['假設驅動', 'Assumption-driven'],
    ['以資料快照計算', 'calculated from data snapshot'],
    ['觸及', 'Touch'],
    ['活躍度', 'activity'],
    ['strike區', 'strike zone'],
    ['標的 1%', '1% underlying move'],
    ['距spot', 'vs spot'],
    ['上方 Call', 'overhead Call'],
    ['下行是否緩衝', 'whether downside is buffered'],
    ['若放量跌破則該牆可能', 'a high-volume break may cause the Wall to '],
    ['約為 Put Wall 的', 'is about '],
    ['倍', '×'],
    ['完整價位明細', 'Full level details'],
    ['完整期限 GEX 表', 'Full expiry GEX table'],
    ['完整 GEX 履約價明細', 'Full GEX-by-strike details'],
    ['完整近端 OI 履約價明細', 'Full near-expiry OI strike details'],
    ['完整 IV 期限明細', 'Full IV term details'],
    ['完整尾部風險明細', 'Full tail-risk details'],
    ['完整異常訊號', 'Full anomaly signals'],
    ['完整關鍵價位', 'Full key levels'],
    ['期限 GEX 表', 'expiry GEX table'],
    ['GEX 履約價明細', 'GEX-by-strike details'],
    ['近端 OI 履約價明細', 'near-expiry OI strike details'],
    ['IV 期限明細', 'IV term details'],
    ['尾部風險明細', 'tail-risk details'],
    ['價位明細', 'level details'],
    ['限制：', 'Limitations: '],
    ['Gamma 效應', 'Gamma effect'],
    ['壓波／放波', 'volatility suppression/amplification'],
    ['簿深', 'book depth'],
    ['20日 ADV', '20-day ADV'],
    ['最近到期', 'Nearest expiry'],
    ['持倉假設', 'Position assumption'],
    ['模型條件與限制', 'Model conditions and limits'],
    ['估計市場影響強度', 'Estimated market-impact strength'],
    ['全期限絕對 GEX', 'total absolute GEX'],
    ['該期限絕對 GEX', 'expiry absolute GEX'],
    ['該期限 Net GEX', 'expiry Net GEX'],
    ['各期限', 'all expiries'],
    ['期限', 'expiry'],
    ['主圖顯示', 'The main chart shows '],
    ['同價位事件已合併', 'events at the same level are merged'],
    ['價位相對現價的位置', 'levels relative to spot'],
    ['模型收盤／觸及概率', 'model close/touch probabilities'],
    ['模型推定', 'Model-implied '],
    ['合成示例', 'Synthetic example'],
    ['近月', 'front month'],
    ['遠月', 'back month'],
    ['深虛值', 'deep OTM'],
    ['價外', 'OTM'],
    ['履約價', 'strike'],
    ['現價', 'spot'],
    ['資料快照', 'data snapshot'],
    ['交易所', 'exchange'],
    ['交易中', 'Market open'],
    ['以資料快照計算', 'calculated from snapshot'],
    ['本地', 'local'],
    ['分析基準價', 'analysis reference price'],
    ['合成示範價', 'synthetic demo price'],
    ['風險分布', 'risk distribution'],
    ['風險級別', 'severity'],
    ['左右尾方向', 'tail direction'],
    ['到期日集中度', 'expiry concentration'],
    ['觸發因素', 'triggers'],
    ['左尾保護需求', 'left-tail protection demand'],
    ['下行保護', 'downside protection'],
    ['上行', 'upside'],
    ['下跌', 'downside'],
    ['上漲', 'upside'],
    ['保護', 'protection'],
    ['概率', 'probability'],
    ['分位數', 'quantiles'],
    ['四分位距', 'interquartile range'],
    ['模擬路徑', 'simulation paths'],
    ['分箱', 'bin'],
    ['平均', 'mean'],
    ['偏度', 'skewness'],
    ['寬度', 'width'],
    ['保證範圍', 'guaranteed range'],
    ['資料品質', 'Data quality'],
    ['資料完整性', 'Data integrity'],
    ['模型校準', 'model calibration'],
    ['警告', 'Warnings'],
    ['有效 IV', 'Valid IV'],
    ['合約', 'contracts'],
    ['過期門檻', 'stale threshold'],
    ['資料', 'data'],
    ['缺少', 'Missing '],
    ['尚無', 'No '],
    ['不可用', 'unavailable'],
    ['不適用', 'N/A'],
    ['待補', 'pending'],
    ['延遲', 'Delay'],
    ['秒', 'seconds'],
    ['主要 Put Wall', 'Primary Put Wall'],
    ['主要 Call Wall', 'Primary Call Wall'],
    ['主要牆', 'primary Walls'],
    ['兩面', 'two '],
    ['其中一面', 'one of them'],
    ['短線避險流量', 'short-term hedge flow'],
    ['柱長', 'bar length'],
    ['成交量', 'volume'],
    ['下一次', 'next '],
    ['大 OI 本身不是方向訊號', 'large OI alone is not directional'],
    ['存量比', 'inventory ratio'],
    ['清算後的前一交易日存量', 'prior-day cleared inventory'],
    ['盤中即時流量', 'intraday flow'],
    ['建倉、平倉或換手', 'opening, closing or turnover'],
    ['必然支撐／壓力', 'guaranteed support/resistance'],
    ['訊號', 'signals'],
    ['價位', 'levels'],
    ['張重複卡片', ' duplicate cards'],
    ['最高歸一化強度', 'highest normalized strength'],
    ['統計範圍', 'statistical scope'],
    ['持倉量指標', 'position-size metric'],
    ['標示', 'show '],
    ['方向性看多', 'directional bullishness'],
    ['不等於', 'does not equal'],
    ['相距', 'distance'],
    ['觀察', 'watch '],
    ['失效或遷移', 'fail or migrate'],
    ['結構更集中', 'structure is more concentrated'],
    ['代表', 'indicates '],
    ['只表示', 'only indicates '],
    ['當前結構', 'Current structure'],
    ['目前結構', 'Current structure'],
    ['目前', 'Current '],
    ['當前', 'Current '],
    ['圖中', 'In the chart, '],
    ['圖下', 'Below the chart, '],
    ['柱體', 'bars'],
    ['浮標', 'tooltip'],
    ['移入、聚焦或點按', 'hover, focus or tap'],
    ['精確數字', 'exact values'],
    ['最大正', 'largest positive'],
    ['最大負', 'largest negative'],
    ['現價最近', 'nearest to spot'],
    ['範圍', 'range'],
    ['全部資料正', 'positive rows '],
    ['負', 'negative '],
    ['保持真實價格比例', 'preserves real price spacing'],
    ['對稱 GEX 金額', 'symmetric GEX notional'],
    ['方向未標示', 'Direction unavailable'],
    ['中風險', 'Medium risk'],
    ['高風險', 'High risk'],
    ['到期日', 'Expiry'],
    ['分類', 'Category'],
    ['方向', 'Direction'],
    ['說明', 'Description'],
    ['級別', 'Severity'],
    ['類型', 'Type'],
    ['角色', 'Role'],
    ['強度', 'Strength'],
    ['收高於', 'Close above'],
    ['未來觸及', 'Future touch'],
    ['本日已觸及', 'Touched today'],
    ['本日尚未觸及', 'Not touched today'],
    ['較目前', 'vs current'],
    ['天', 'days'],
    ['小時', 'hours'],
    ['分鐘', 'minutes'],
];
function englishCompactUnits(text) {
    return text
        .replace(/([+−-]?\d+(?:\.\d+)?)億/g, (_match, value) => {
        const sign = value.startsWith('−')
            ? '−'
            : value.startsWith('-')
                ? '-'
                : value.startsWith('+')
                    ? '+'
                    : '';
        const amount = Number(value.replace(/[+−-]/g, '')) * 100;
        return `${sign}${num(amount, 1)}M`;
    })
        .replace(/([+−-]?\d+(?:\.\d+)?)萬/g, (_match, value) => {
        const sign = value.startsWith('−')
            ? '−'
            : value.startsWith('-')
                ? '-'
                : value.startsWith('+')
                    ? '+'
                    : '';
        const amount = Number(value.replace(/[+−-]/g, '')) * 10;
        return `${sign}${num(amount, 1)}K`;
    });
}
function translateEnglishText(raw) {
    if (UI_LANG !== 'en' || !/[\u3400-\u9fff]/.test(raw))
        return raw;
    const lead = raw.match(/^\s*/)?.[0] || '', trail = raw.match(/\s*$/)?.[0] || '', core = raw.trim();
    let translated = EN_EXACT[core] || core;
    for (const [pattern, replacement] of EN_REPLACEMENTS)
        translated = translated.replace(pattern, replacement);
    for (const [from, to] of EN_TERMS)
        translated = translated.replaceAll(from, to);
    translated = englishCompactUnits(translated);
    return lead + translated + trail;
}
function translateEnglishTree(root) {
    if (UI_LANG !== 'en' || !root)
        return;
    if (root.nodeType === 3) {
        const next = translateEnglishText(root.nodeValue);
        if (next !== root.nodeValue)
            root.nodeValue = next;
        return;
    }
    const elements = [
        ...(root.nodeType === 1 ? [root] : []),
        ...(root.querySelectorAll ? root.querySelectorAll('*') : []),
    ];
    for (const element of elements) {
        if (['SCRIPT', 'STYLE', 'PRE', 'CODE'].includes(element.tagName))
            continue;
        for (const node of element.childNodes)
            if (node.nodeType === 3) {
                const next = translateEnglishText(node.nodeValue);
                if (next !== node.nodeValue)
                    node.nodeValue = next;
            }
        for (const attribute of ['title', 'aria-label', 'aria-description', 'data-tooltip', 'placeholder'])
            if (element.hasAttribute?.(attribute)) {
                const value = element.getAttribute(attribute), next = translateEnglishText(value);
                if (next !== value)
                    element.setAttribute(attribute, next);
            }
    }
}
function initLanguage() {
    document.documentElement.lang = UI_LANG === 'en' ? 'en' : 'zh-Hant';
    document.title = UI_LANG === 'en' ? 'Funds & Macro Monitor' : '資金與宏觀監控';
    htmlNodes('[data-lang-choice]').forEach((button) => {
        button.setAttribute('aria-pressed', String(button.dataset.langChoice === UI_LANG));
        button.addEventListener('click', () => {
            const choice = button.dataset.langChoice;
            if (choice !== 'en' && choice !== 'zh-Hant')
                return;
            try {
                localStorage.setItem(LANG_STORAGE_KEY, choice);
            }
            catch (_error) { }
            const url = new URL(location.href);
            if (choice === 'en')
                url.searchParams.set('lang', 'en');
            else
                url.searchParams.delete('lang');
            location.href = url.toString();
        });
    });
    translateEnglishTree(document.body);
    if (UI_LANG === 'en') {
        const observerOptions = {
            subtree: true,
            childList: true,
            characterData: true,
            attributes: true,
            attributeFilter: ['title', 'aria-label', 'aria-description', 'data-tooltip', 'placeholder'],
        };
        const observer = new MutationObserver((records) => {
            observer.disconnect();
            for (const record of records) {
                if (record.type === 'characterData')
                    translateEnglishTree(record.target.parentElement);
                else if (record.type === 'attributes')
                    translateEnglishTree(record.target);
                else
                    for (const node of record.addedNodes)
                        translateEnglishTree(node);
            }
            observer.observe(document.body, observerOptions);
        });
        observer.observe(document.body, observerOptions);
    }
}
function flowCopy(zh, en) {
    return UI_LANG === 'en' ? en : zh;
}
export { UI_LANG, flowCopy, initLanguage };
