// Sentiment Signals (signals.html).
// Next-session direction calls from FinBERT news sentiment + price features, the evidence behind
// them, and the live track record. Data: /api/signals/* (server/signals_logic.py), which reads
// data/sentiment.db and ml/artifacts/report.json produced by the ml/ pipeline.
(() => {
    'use strict';

    const COLORS = {
        ink: '#101425', muted: '#5b6178', grid: '#eceef6', axis: '#d5d9ea',
        pos: '#2a78d6', neg: '#e34948', line: '#0b1a4d', price: '#898781',
        strategy: '#2a78d6', priceOnly: '#eb6834', hold: '#52514e'
    };
    const SECTOR_ORDER = ['Retail', 'Technology', 'Consumer Discretionary', 'Consumer Staples', 'Energy', 'Financials'];
    const SECTOR_FILTERS = [['All', 'All'], ['Retail', 'Retail'], ['Tech', 'Technology'], ['Other', 'Other']];
    const SORTS = [['Sector', 'sector'], ['P(up)', 'p_up'], ['Sentiment', 'sentiment']];
    const RANGES = [['Last 12 months', 'recent'], ['2022–2023 (training data)', 'history']];
    const VARIANTS = [['All moves', 'all_moves'], ['Ignore moves < 0.2%', 'ignore_small_moves']];
    const IMPORTANCE = [['Logistic coefficients', 'lr'], ['Gradient boosting SHAP', 'shap']];
    const MODEL_LABELS = {
        always_up: 'Always up', same_as_today: 'Same as today', logistic_regression: 'Logistic regression',
        random_forest: 'Random forest', gradient_boosting: 'Gradient boosting'
    };
    const FEATURE_LABELS = {
        ret_1d: "Today's return", ret_5d: '5-day return', vol_10d: '10-day volatility', vol_20d: '20-day volatility',
        volume_ratio_20d: 'Volume vs 20-day avg', spy_ret_1d: "SPY's return today", sent_mean: 'Sentiment today (mean)',
        sent_max: 'Most positive headline', sent_min: 'Most negative headline', log_n_headlines: 'Headline count (log)',
        share_neg: 'Share negative', has_news: 'Has news', sent_lag1: 'Sentiment 1 day ago', sent_lag2: 'Sentiment 2 days ago',
        sent_ma3: '3-day avg sentiment', sent_ma7: '7-day avg sentiment', sent_surprise: 'Surprise vs 7-day avg'
    };
    const ORIGIN_LABELS = { fnspid_nasdaq: 'FNSPID (Nasdaq.com)', nyt: 'New York Times', yfinance: 'Yahoo Finance', newsapi: 'NewsAPI' };
    const MINUS = '−';

    const state = { ticker: 'WMT', range: 'recent', sector: 'All', sort: 'sector', variant: 'all_moves', importance: 'lr' };
    let overview = null;
    let report = null;
    const charts = {};
    let tickerRequest = 0;

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    function esc(value) {
        return String(value ?? '').replace(/[&<>"']/g, ch => (
            { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
    }

    const fmt = {
        pct(v, digits = 1, signed = false) {
            if (v == null) return '–';
            const x = v * 100;
            const sign = x < 0 ? MINUS : (signed && x > 0 ? '+' : '');
            return sign + Math.abs(x).toFixed(digits) + '%';
        },
        num(v, digits = 2, signed = false) {
            if (v == null) return '–';
            const sign = v < 0 ? MINUS : (signed && v > 0 ? '+' : '');
            return sign + Math.abs(v).toFixed(digits);
        },
        ci(ci, digits = 3) {
            if (!ci) return '';
            return `${fmt.num(ci[0], digits)} to ${fmt.num(ci[1], digits)}`;
        },
        date(iso) {
            if (!iso) return '–';
            return new Date(iso.slice(0, 10) + 'T00:00:00Z').toLocaleDateString('en-US',
                { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
        },
        shortDate(iso) {
            if (!iso) return '–';
            return new Date(iso.slice(0, 10) + 'T00:00:00Z').toLocaleDateString('en-US',
                { month: 'short', day: 'numeric', timeZone: 'UTC' });
        },
        et(iso, precision) {
            if (!iso) return '–';
            if (precision === 'date') return `${fmt.date(iso)} (date only)`;
            const d = new Date(iso.replace(/([+-]\d\d)(\d\d)$/, '$1:$2'));
            return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
                timeZone: 'America/New_York' }) + ' ET';
        }
    };

    async function api(path) {
        let response;
        try {
            response = await fetch(`${API_BASE_URL}${path}`);
        } catch (e) {
            throw new Error(`Can't reach the API at ${API_BASE_URL}. Start it with: python server/app.py`);
        }
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.error || `Request failed (${response.status}).`);
        return body;
    }

    function errorBox(scope) {
        return `<div class="dash-error" id="error-${scope}" role="alert" hidden><i class="fas fa-circle-exclamation"></i><span></span></div>`;
    }

    function setError(scope, message) {
        const box = document.getElementById(`error-${scope}`);
        if (!box) return;
        box.hidden = !message;
        box.querySelector('span').textContent = message || '';
    }

    function segmented(id, options, active, label) {
        return `<div class="dash-seg" id="${id}" role="group" aria-label="${esc(label)}">${options.map(([text, value]) => `
            <button type="button" data-value="${esc(value)}" aria-pressed="${value === active}">${esc(text)}</button>`).join('')}
        </div>`;
    }

    function setSegmented(id, value) {
        document.querySelectorAll(`#${id} button`).forEach(b => b.setAttribute('aria-pressed', String(b.dataset.value === value)));
    }

    function tile(label, value, sub = '', tone = '') {
        return `<div class="dash-tile${tone ? ' dash-tile-' + tone : ''}">
            <span class="dash-tile-label">${label}</span>
            <span class="dash-tile-value">${value}</span>
            ${sub ? `<span class="dash-tile-sub">${sub}</span>` : ''}
        </div>`;
    }

    function insight(icon, label, html) {
        return `<div class="dash-insight"><i class="fas ${icon}"></i><div><span class="dash-insight-label">${label}</span><p>${html}</p></div></div>`;
    }

    function includesHalf(ci) { return ci && ci[0] <= 0.5 && ci[1] >= 0.5; }
    function includesZero(ci) { return ci && ci[0] <= 0 && ci[1] >= 0; }

    function sentimentBar(score) {
        if (score == null) return '';
        const width = Math.min(Math.abs(score), 1) * 50;
        const side = score >= 0 ? 'pos' : 'neg';
        return `<span class="sig-bar" aria-hidden="true"><span class="sig-bar-${side}" style="width:${width}%"></span></span>`;
    }

    function scoreChip(score, label) {
        const cls = label === 'positive' ? 'pos' : label === 'negative' ? 'neg' : 'neu';
        return `<span class="sig-score sig-score-${cls}" title="FinBERT: ${esc(label)}">${fmt.num(score, 2, true)}</span>`;
    }

    function callBadge(pred) {
        if (!pred) return '<span class="dash-muted">–</span>';
        const up = pred.pred_up === 1;
        return `<span class="sig-badge ${up ? 'sig-up' : 'sig-down'}"><i class="fas fa-arrow-${up ? 'up' : 'down'}"></i> ${up ? 'Up' : 'Down'}</span>`;
    }

    function checkMark(correct) {
        if (correct == null) return '<span class="dash-muted">pending</span>';
        return correct ? '<span class="sig-check-yes"><i class="fas fa-check"></i> right</span>'
            : '<span class="sig-check-no"><i class="fas fa-xmark"></i> wrong</span>';
    }

    // -----------------------------------------------------------------------
    // Charts
    // -----------------------------------------------------------------------

    function setupChartDefaults() {
        Chart.defaults.font.family = "'Inter', system-ui, -apple-system, 'Segoe UI', sans-serif";
        Chart.defaults.font.size = 12;
        Chart.defaults.color = COLORS.muted;
        Chart.defaults.animation.duration = 300;
    }

    function tooltipStyle() {
        return {
            backgroundColor: '#ffffff', titleColor: COLORS.ink, bodyColor: COLORS.ink, footerColor: COLORS.muted,
            borderColor: 'rgba(11, 26, 77, 0.14)', borderWidth: 1, padding: 12, cornerRadius: 10, boxPadding: 6,
            usePointStyle: true, titleFont: { weight: '600' }, bodyFont: { weight: '500' }
        };
    }

    function axis(extra = {}) {
        return { grid: { color: COLORS.grid, drawTicks: false }, border: { color: COLORS.axis },
            ticks: { padding: 8, color: COLORS.muted, ...(extra.ticks || {}) }, ...extra };
    }

    function monthTicks(labels) {
        return function (value, index) {
            const label = labels[index];
            if (!label || index === 0) return null;
            return labels[index - 1].slice(0, 7) === label.slice(0, 7) ? null
                : new Date(label + 'T00:00:00Z').toLocaleDateString('en-US', { month: 'short', year: '2-digit', timeZone: 'UTC' });
        };
    }

    function upsertChart(id, config) {
        const canvas = document.getElementById(id);
        if (!canvas) return;
        if (charts[id]) charts[id].destroy();
        charts[id] = new Chart(canvas.getContext('2d'), config);
    }

    // -----------------------------------------------------------------------
    // Page
    // -----------------------------------------------------------------------

    function renderPage() {
        return `
        <div class="dash-page">
            <header class="dash-hero">
                <div class="dash-hero-inner">
                    <div class="dash-hero-text">
                        <span class="dash-eyebrow"><i class="fas fa-newspaper"></i> Sentiment Signals</span>
                        <h1>Will it close higher next session?</h1>
                        <p>Each day after the close, headlines are scored with FinBERT and combined with price features to call
                           the next session's direction for 22 stocks. Every call is logged and checked the next day.
                           The evaluation below is the honest part: on held-out data, the calls are not better than a coin flip.</p>
                    </div>
                    <div class="dash-hero-meta" id="heroMeta">
                        <span class="dash-pill"><i class="fas fa-circle-notch fa-spin"></i> Loading signals</span>
                    </div>
                </div>
            </header>

            <div class="dash-shell">
                ${errorBox('page')}
                <div class="dash-insights" id="insights"></div>

                <div class="dash-card">
                    <div class="dash-card-head">
                        <div>
                            <h3 id="callsTitle">Next-session calls</h3>
                            <p id="callsDesc">Sentiment is the mean FinBERT score (positive − negative, −1 to +1) of the headlines that count for that session.</p>
                        </div>
                    </div>
                    <div class="sig-controls">
                        ${segmented('sectorSeg', SECTOR_FILTERS, state.sector, 'Filter by sector')}
                        <span class="dash-filter-label">Sort</span>
                        ${segmented('sortSeg', SORTS, state.sort, 'Sort calls')}
                    </div>
                    <div class="dash-table-scroll"><table class="dash-table sig-table" id="callsTable"></table></div>
                    <p class="sig-note" id="callsNote"></p>
                </div>

                <div class="dash-card" id="detailCard">
                    <div class="dash-card-head">
                        <div>
                            <h3 id="detailTitle">Ticker detail</h3>
                            <p>Daily sentiment (bars, days with news only), its 7-session average, and the closing price.</p>
                        </div>
                    </div>
                    ${errorBox('detail')}
                    <div class="sig-controls">
                        <div class="dash-controls"><label for="tickerSelect">Ticker</label><select id="tickerSelect"></select></div>
                        ${segmented('rangeSeg', RANGES, state.range, 'Date range')}
                    </div>
                    <div class="dash-chart dash-chart-tall"><canvas id="chart-sentiment" role="img" aria-label="Daily sentiment and price"></canvas></div>
                    <div class="dash-grid-2 sig-detail-grid">
                        <div>
                            <h4 class="sig-subhead">Latest headlines that counted</h4>
                            <ul class="sig-headlines" id="headlines"></ul>
                        </div>
                        <div>
                            <h4 class="sig-subhead">Prediction log</h4>
                            <div class="dash-table-scroll" id="predLog"></div>
                            <h4 class="sig-subhead">How this ticker's headlines were filtered</h4>
                            <div id="filterCounts"></div>
                        </div>
                    </div>
                </div>

                <div class="dash-card">
                    <div class="dash-card-head">
                        <div>
                            <h3>Does it work? Hold-out evaluation</h3>
                            <p id="evalDesc">Models trained on the development period, scored once on the last six months of history.</p>
                        </div>
                    </div>
                    ${errorBox('eval')}
                    <div class="dash-tiles" id="evalTiles"></div>
                    <h4 class="sig-subhead">Backtest on the hold-out: long when P(up) ≥ 50%, otherwise cash</h4>
                    <div class="dash-chart"><canvas id="chart-equity" role="img" aria-label="Hold-out backtest growth of $1"></canvas></div>
                    <p class="sig-note" id="equityNote"></p>
                    <div class="sig-controls sig-controls-spaced">
                        <h4 class="sig-subhead">Every model, both feature sets</h4>
                        ${segmented('variantSeg', VARIANTS, state.variant, 'Label variant')}
                    </div>
                    <div class="dash-table-scroll"><table class="dash-table dash-table-compact" id="modelTable"></table></div>
                </div>

                <div class="dash-grid-2">
                    <div class="dash-card">
                        <div class="dash-card-head">
                            <div>
                                <h3>What the models lean on</h3>
                                <p id="importanceDesc"></p>
                            </div>
                        </div>
                        ${segmented('importanceSeg', IMPORTANCE, state.importance, 'Explanation method')}
                        <div class="dash-chart dash-chart-tall"><canvas id="chart-importance" role="img" aria-label="Feature importance"></canvas></div>
                    </div>
                    <div class="dash-card">
                        <div class="dash-card-head">
                            <div>
                                <h3>Why sentiment doesn't help (yet)</h3>
                                <p>Rank correlation between a day's sentiment and returns, on days with news, 2022–2023.</p>
                            </div>
                        </div>
                        <div class="dash-tiles sig-ic-tiles" id="icTiles"></div>
                        <p class="sig-note" id="icNote"></p>
                    </div>
                </div>

                <div class="dash-card">
                    <div class="dash-card-head">
                        <div>
                            <h3>Method, leakage rules and data</h3>
                            <p>The rule behind every step: a feature must be known by the close of the day it describes.</p>
                        </div>
                    </div>
                    <div class="dash-grid-2">
                        <ul class="sig-rules">
                            <li><strong>4 PM rule.</strong> A headline counts for the first session whose close is after it: before 4:00 PM ET counts that day; after the close, weekends and holidays count for the next session. Early-close days use the real 1:00 PM close.</li>
                            <li><strong>Date-only timestamps.</strong> The historical source only gives a date, so those headlines are treated as arriving after that day's close.</li>
                            <li><strong>Label.</strong> Up if the next close (plus any dividend) is above today's. A second variant ignores moves smaller than 0.2%.</li>
                            <li><strong>Validation.</strong> Walk-forward folds by month on the development period, with the session before each fold purged. The last six months are a hold-out used once. Nothing is shuffled.</li>
                            <li><strong>Raw data is append-only.</strong> Database triggers reject edits to the raw news, raw prices and prediction log.</li>
                            <li><strong>Filtering.</strong> Kept headlines must name the company, and duplicates, templated junk and clickbait are dropped. Counts are on the right.</li>
                        </ul>
                        <div>
                            <div class="dash-tiles dash-tiles-2" id="filterTiles"></div>
                            <div class="dash-table-scroll"><table class="dash-table dash-table-compact" id="coverageTable"></table></div>
                        </div>
                    </div>
                    <p class="sig-note" id="sourcesNote"></p>
                </div>
            </div>
        </div>`;
    }

    // -----------------------------------------------------------------------
    // Calls table
    // -----------------------------------------------------------------------

    function heroMeta() {
        const pills = [];
        if (overview) {
            pills.push(`<span class="dash-pill"><i class="fas fa-calendar-day"></i> Prices through ${fmt.date(overview.features_date)}</span>`);
            if (overview.target) pills.push(`<span class="dash-pill"><i class="fas fa-bullseye"></i> Calls for ${fmt.date(overview.target)}</span>`);
            const tr = overview.track_record;
            pills.push(tr.checked
                ? `<span class="dash-pill"><i class="fas fa-list-check"></i> Live record: ${tr.correct}/${tr.checked} right (${fmt.pct(tr.hit_rate, 0)})</span>`
                : '<span class="dash-pill"><i class="fas fa-list-check"></i> Live record starts with the first checked call</span>');
        }
        if (report?.deployed) {
            pills.push(`<span class="dash-pill"><i class="fas fa-microchip"></i> ${esc(MODEL_LABELS[report.deployed.learner])}, price + sentiment</span>`);
        }
        document.getElementById('heroMeta').innerHTML = pills.join('');
    }

    function sortedRows() {
        let rows = overview.tickers.slice();
        if (state.sector === 'Retail' || state.sector === 'Technology') rows = rows.filter(r => r.sector === state.sector);
        if (state.sector === 'Other') rows = rows.filter(r => r.sector !== 'Retail' && r.sector !== 'Technology');
        const p = r => r.prediction ? r.prediction.p_up : -1;
        const s = r => r.features && r.features.has_news ? r.features.sent_mean : -2;
        if (state.sort === 'p_up') rows.sort((a, b) => p(b) - p(a));
        else if (state.sort === 'sentiment') rows.sort((a, b) => s(b) - s(a));
        else rows.sort((a, b) => SECTOR_ORDER.indexOf(a.sector) - SECTOR_ORDER.indexOf(b.sector));
        return rows;
    }

    function renderCalls() {
        const table = document.getElementById('callsTable');
        const head = `<thead><tr><th>Company</th><th class="sig-hide-sm">Sector</th><th class="num">Sentiment</th><th class="num sig-hide-sm">7-session avg</th>
            <th class="num sig-hide-sm">After close</th><th class="num">P(up)</th><th>Call</th><th>Previous call</th></tr></thead>`;
        const body = sortedRows().map(r => {
            const f = r.features || {};
            const sent = f.has_news
                ? `${sentimentBar(f.sent_mean)} <span class="sig-num">${fmt.num(f.sent_mean, 2, true)}</span><span class="dash-cell-sub">${f.n_headlines} headline${f.n_headlines === 1 ? '' : 's'}</span>`
                : '<span class="dash-muted">no news</span>';
            const last = r.last_checked
                ? `${checkMark(r.last_checked.correct)}<span class="dash-cell-sub">${fmt.shortDate(r.last_checked.target_date)}: ${fmt.pct(r.last_checked.actual_ret, 1, true)}</span>`
                : '<span class="dash-muted">–</span>';
            return `<tr class="sig-row${r.ticker === state.ticker ? ' is-selected' : ''}" data-ticker="${r.ticker}" tabindex="0"
                        aria-label="Show ${esc(r.name)} detail">
                <td><span class="dash-ticker">${r.ticker}</span><span class="dash-ticker-name">${esc(r.name)}</span></td>
                <td class="sig-hide-sm">${esc(r.sector)}</td>
                <td class="num sig-sent-cell">${sent}</td>
                <td class="num sig-hide-sm">${f.sent_ma7 != null ? fmt.num(f.sent_ma7, 2, true) : '–'}</td>
                <td class="num sig-hide-sm">${r.pending_headlines ? `${r.pending_headlines} <span class="dash-cell-sub">for next session</span>` : '–'}</td>
                <td class="num"><strong>${r.prediction ? fmt.pct(r.prediction.p_up, 1) : '–'}</strong></td>
                <td>${callBadge(r.prediction)}</td>
                <td>${last}</td>
            </tr>`;
        }).join('');
        table.innerHTML = head + `<tbody>${body}</tbody>`;
        const ov = overview;
        document.getElementById('callsTitle').textContent = ov.target
            ? `Calls for ${fmt.date(ov.target)} (from the ${fmt.date(ov.as_of)} close)` : 'Next-session calls';
        const run = ov.last_daily_run;
        document.getElementById('callsNote').innerHTML =
            `P(up) is the deployed model's probability that the next close is higher. "After close" counts headlines published since the
             ${fmt.date(ov.features_date)} close: they count for the next session, not this call.` +
            (run ? ` Last daily run: ${esc(run.finished_at.replace('T', ' ').replace('Z', ' UTC'))} (${esc(run.status)}).` : '');
    }

    // -----------------------------------------------------------------------
    // Ticker detail
    // -----------------------------------------------------------------------

    async function loadTicker() {
        const id = ++tickerRequest;
        setError('detail', '');
        const range = state.range === 'history' ? `?start=${report?.setup?.history?.[0] || '2022-01-01'}&end=${report?.setup?.history?.[1] || '2023-12-29'}` : '';
        try {
            const data = await api(`/api/signals/ticker/${state.ticker}${range}`);
            if (id !== tickerRequest) return;
            renderTicker(data);
        } catch (e) {
            if (id === tickerRequest) setError('detail', e.message);
        }
    }

    function renderTicker(d) {
        document.getElementById('detailTitle').textContent = `${d.name} (${d.ticker})`;
        const labels = d.series.map(s => s.date);
        upsertChart('chart-sentiment', {
            type: 'bar',
            data: {
                labels,
                datasets: [
                    { type: 'bar', label: 'Daily sentiment', data: d.series.map(s => s.has_news ? s.sent_mean : null),
                      backgroundColor: d.series.map(s => (s.sent_mean ?? 0) >= 0 ? COLORS.pos : COLORS.neg),
                      borderRadius: 2, barPercentage: 1, categoryPercentage: 0.9, yAxisID: 'y', order: 2 },
                    { type: 'line', label: '7-session average', data: d.series.map(s => s.sent_ma7), borderColor: COLORS.line,
                      borderWidth: 2, pointRadius: 0, pointHitRadius: 10, tension: 0, yAxisID: 'y', order: 1 },
                    { type: 'line', label: 'Close (right axis)', data: d.series.map(s => s.close), borderColor: COLORS.price,
                      borderWidth: 1.5, borderDash: [4, 3], pointRadius: 0, pointHitRadius: 10, tension: 0, yAxisID: 'y1', order: 0 }
                ]
            },
            options: {
                responsive: true, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
                scales: {
                    x: axis({ ticks: { autoSkip: false, maxRotation: 0, callback: monthTicks(labels) } }),
                    y: axis({ min: -1, max: 1, title: { display: true, text: 'Sentiment', color: COLORS.muted },
                              ticks: { callback: v => fmt.num(v, 1, true) } }),
                    y1: axis({ position: 'right', grid: { display: false }, title: { display: true, text: 'Close ($)', color: COLORS.muted } })
                },
                plugins: {
                    legend: { position: 'bottom', labels: { usePointStyle: true, boxWidth: 20, padding: 14, color: COLORS.ink } },
                    tooltip: { ...tooltipStyle(), callbacks: {
                        title: items => fmt.date(items[0].label),
                        label: item => item.dataset.yAxisID === 'y1' ? ` $${item.parsed.y.toFixed(2)}  Close`
                            : ` ${fmt.num(item.parsed.y, 2, true)}  ${item.dataset.label}`,
                        footer: items => { const s = d.series[items[0].dataIndex]; return s.has_news ? `${s.n_headlines} headline(s)` : 'No news'; }
                    } }
                }
            }
        });

        const list = document.getElementById('headlines');
        list.innerHTML = d.headlines.length ? d.headlines.map(h => `
            <li class="sig-headline">
                ${scoreChip(h.score, h.label)}
                <div>
                    ${h.url ? `<a href="${esc(h.url)}" target="_blank" rel="noopener noreferrer">${esc(h.headline)}</a>` : esc(h.headline)}
                    <div class="sig-meta">${esc(h.source || ORIGIN_LABELS[h.origin] || h.origin)} · ${fmt.et(h.published_et, h.time_precision)} · counts for ${fmt.shortDate(h.trading_day)}</div>
                </div>
            </li>`).join('') : '<li class="dash-muted">No kept headlines in this range.</li>';

        const preds = d.predictions;
        document.getElementById('predLog').innerHTML = preds.length ? `
            <table class="dash-table dash-table-compact">
                <thead><tr><th>Close of</th><th>Call for</th><th class="num">P(up)</th><th>Call</th><th class="num">Actual</th><th>Result</th></tr></thead>
                <tbody>${preds.map(p => `<tr><td>${fmt.shortDate(p.as_of_date)}</td><td>${fmt.shortDate(p.target_date)}</td>
                    <td class="num">${fmt.pct(p.p_up, 1)}</td><td>${callBadge(p)}</td>
                    <td class="num">${p.actual_ret != null ? fmt.pct(p.actual_ret, 2, true) : '–'}</td><td>${checkMark(p.correct)}</td></tr>`).join('')}</tbody>
            </table>` : '<p class="dash-muted">No calls logged yet.</p>';

        const fc = d.filter_counts;
        const order = [['kept', 'Kept'], ['not_about_company', 'Not about the company'], ['junk', 'Junk / templated'], ['clickbait', 'Clickbait'], ['duplicate', 'Duplicate']];
        const total = order.reduce((a, [k]) => a + (fc[k] || 0), 0) || 1;
        document.getElementById('filterCounts').innerHTML = `<table class="dash-table dash-table-compact"><tbody>${order.map(([k, label]) =>
            `<tr><td>${label}</td><td class="num">${(fc[k] || 0).toLocaleString('en-US')}</td><td class="num">${fmt.pct((fc[k] || 0) / total, 0)}</td></tr>`).join('')}</tbody></table>`;

        document.querySelectorAll('.sig-row').forEach(r => r.classList.toggle('is-selected', r.dataset.ticker === d.ticker));
    }

    // -----------------------------------------------------------------------
    // Evaluation
    // -----------------------------------------------------------------------

    function renderInsights() {
        const dep = report.deployed.learner;
        const ho = report.holdout.all_moves[`${dep}:price_sentiment`];
        const eff = report.sentiment_effect.all_moves[dep];
        const ic = report.information_coefficients;
        const aucText = includesHalf(ho.roc_auc_ci) ? 'which cannot be told apart from a coin flip (0.50)' : 'which is different from a coin flip';
        const effText = includesZero(eff.holdout_auc_delta_ci) ? 'within noise' : (eff.holdout_auc_delta > 0 ? 'a measurable gain' : 'a measurable loss');
        document.getElementById('insights').innerHTML = [
            insight('fa-scale-balanced', 'Hold-out skill', `The deployed ${MODEL_LABELS[dep].toLowerCase()} scores ROC AUC <strong>${fmt.num(ho.roc_auc, 3)}</strong> (95% CI ${fmt.ci(ho.roc_auc_ci)}), ${aucText}.`),
            insight('fa-newspaper', 'Price + sentiment vs. price only', `Adding sentiment changes hold-out AUC by <strong>${fmt.num(eff.holdout_auc_delta, 3, true)}</strong> (95% CI ${fmt.ci(eff.holdout_auc_delta_ci)}): ${effText}.`),
            insight('fa-clock-rotate-left', 'News reacts, it does not anticipate', `Sentiment tracks the <em>previous</em> day's return (ρ = ${fmt.num(ic.previous_day_return.spearman, 3)}) but not the next day's (ρ = ${fmt.num(ic.next_day_return.spearman, 3)}).`)
        ].join('');
    }

    function renderEval() {
        const dep = report.deployed.learner;
        const ho = report.holdout.all_moves[`${dep}:price_sentiment`];
        const eff = report.sentiment_effect.all_moves[dep];
        const bt = report.backtest[`${dep}:price_sentiment`];
        const bh = report.backtest.buy_and_hold;
        const s = report.setup;
        document.getElementById('evalDesc').textContent =
            `Development ${fmt.date(s.history[0])} – day before ${fmt.date(s.holdout_start)} (${s.walk_forward_folds.length} monthly walk-forward folds); ` +
            `hold-out ${fmt.date(s.holdout_start)} – ${fmt.date(s.history[1])}, ${s.holdout_rows.toLocaleString('en-US')} ticker-days, scored once. ` +
            `95% intervals resample whole trading days (${s.bootstrap_draws} draws).`;
        document.getElementById('evalTiles').innerHTML = [
            tile('Hold-out ROC AUC', fmt.num(ho.roc_auc, 3), `95% CI ${fmt.ci(ho.roc_auc_ci)}`, includesHalf(ho.roc_auc_ci) ? 'warn' : 'good'),
            tile('Balanced accuracy', fmt.pct(ho.balanced_accuracy, 1), `95% CI ${fmt.pct(ho.balanced_accuracy_ci[0], 1)} to ${fmt.pct(ho.balanced_accuracy_ci[1], 1)}`, includesHalf(ho.balanced_accuracy_ci) ? 'warn' : 'good'),
            tile('Sentiment effect on AUC', fmt.num(eff.holdout_auc_delta, 3, true), `95% CI ${fmt.ci(eff.holdout_auc_delta_ci)}`, includesZero(eff.holdout_auc_delta_ci) ? 'warn' : (eff.holdout_auc_delta > 0 ? 'good' : 'bad')),
            tile('Backtest return (6 months)', fmt.pct(bt.total_return, 1, true), `Equal-weight hold: ${fmt.pct(bh.total_return, 1, true)} · after ${s.transaction_cost_bps} bp costs`, bt.total_return >= bh.total_return ? 'good' : 'bad'),
            tile('Sharpe ratio', fmt.num(bt.sharpe, 2), `Hold: ${fmt.num(bh.sharpe, 2)} · invested ${fmt.pct(bt.avg_exposure, 0)} of the time`)
        ].join('');

        const eq = report.equity_curve;
        upsertChart('chart-equity', {
            type: 'line',
            data: {
                labels: eq.dates,
                datasets: [
                    { label: `${MODEL_LABELS[dep]}, price + sentiment`, data: eq.strategy, borderColor: COLORS.strategy, borderWidth: 2, pointRadius: 0, pointHitRadius: 10, tension: 0 },
                    { label: `${MODEL_LABELS[dep]}, price only`, data: eq.strategy_price_only, borderColor: COLORS.priceOnly, borderWidth: 2, pointRadius: 0, pointHitRadius: 10, tension: 0 },
                    { label: 'Equal-weight hold (all 22)', data: eq.buy_and_hold, borderColor: COLORS.hold, borderWidth: 2, borderDash: [5, 4], pointRadius: 0, pointHitRadius: 10, tension: 0 }
                ]
            },
            options: {
                responsive: true, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
                scales: {
                    x: axis({ ticks: { autoSkip: false, maxRotation: 0, callback: monthTicks(eq.dates) } }),
                    y: axis({ ticks: { callback: v => '$' + v.toFixed(2) } })
                },
                plugins: {
                    legend: { position: 'bottom', labels: { usePointStyle: true, pointStyle: 'line', boxWidth: 24, padding: 14, color: COLORS.ink } },
                    tooltip: { ...tooltipStyle(), callbacks: { title: items => fmt.date(items[0].label), label: item => ` $${item.parsed.y.toFixed(3)}  ${item.dataset.label}` } }
                }
            }
        });
        document.getElementById('equityNote').textContent =
            `Growth of $1 split equally across the tickers. A ticker is held from close to close when its P(up) is at least 50%. ` +
            `Each entry or exit costs ${s.transaction_cost_bps} bp. Close-to-close trading assumes orders fill at the closing price, which is optimistic.`;
        renderModelTable();
    }

    function renderModelTable() {
        const v = state.variant;
        const wf = report.walk_forward[v];
        const ho = report.holdout[v];
        const dep = `${report.deployed.learner}:price_sentiment`;
        // Flask sorts JSON keys, so put rows in reading order: baselines, then each learner price-only first.
        const order = ['always_up', 'same_as_today', 'logistic_regression', 'random_forest', 'gradient_boosting'];
        const keys = Object.keys(ho).sort((a, b) => {
            const [na, fa = ''] = a.split(':');
            const [nb, fb = ''] = b.split(':');
            return order.indexOf(na) - order.indexOf(nb) || (fa === 'price' ? -1 : fb === 'price' ? 1 : 0);
        });
        const rows = keys.map(k => {
            const [name, fs] = k.split(':');
            const w = wf[k].pooled;
            const h = ho[k];
            const bt = v === 'all_moves' ? report.backtest[k] : null;
            return `<tr${k === dep ? ' class="sig-deployed"' : ''}>
                <td>${esc(MODEL_LABELS[name])}${k === dep ? ' <span class="sig-tag">deployed</span>' : ''}</td>
                <td>${fs ? (fs === 'price' ? 'Price' : 'Price + sentiment') : '<span class="dash-muted">baseline</span>'}</td>
                <td class="num">${fmt.num(w.fold_auc_mean, 3)} <span class="dash-cell-sub">± ${fmt.num(w.fold_auc_std, 3)}</span></td>
                <td class="num">${fmt.num(h.roc_auc, 3)} <span class="dash-cell-sub">${fmt.ci(h.roc_auc_ci)}</span></td>
                <td class="num">${fmt.pct(h.balanced_accuracy, 1)}</td>
                <td class="num">${fmt.num(h.log_loss, 4)}</td>
                <td class="num">${bt ? fmt.pct(bt.total_return, 1, true) : '–'}</td>
                <td class="num">${bt && bt.sharpe != null ? fmt.num(bt.sharpe, 2) : '–'}</td>
                <td class="num">${bt && bt.avg_exposure != null ? fmt.pct(bt.avg_exposure, 0) : '–'}</td>
            </tr>`;
        }).join('');
        const bh = report.backtest.buy_and_hold;
        const bhRow = v === 'all_moves' ? `<tr class="sig-benchmark"><td>Equal-weight hold</td><td><span class="dash-muted">benchmark</span></td>
            <td class="num">–</td><td class="num">–</td><td class="num">–</td><td class="num">–</td>
            <td class="num">${fmt.pct(bh.total_return, 1, true)}</td><td class="num">${fmt.num(bh.sharpe, 2)}</td><td class="num">100%</td></tr>` : '';
        document.getElementById('modelTable').innerHTML = `
            <thead><tr><th>Model</th><th>Features</th><th class="num">Walk-forward AUC<span class="dash-cell-sub">mean ± sd of folds</span></th>
                <th class="num">Hold-out AUC<span class="dash-cell-sub">95% CI</span></th><th class="num">Balanced acc.</th><th class="num">Log loss</th>
                <th class="num">Backtest</th><th class="num">Sharpe</th><th class="num">Invested</th></tr></thead>
            <tbody>${rows}${bhRow}</tbody>`;
    }

    function renderImportance() {
        const lr = report.explain.logistic_regression_coefficients;
        const shap = report.explain.gradient_boosting_shap;
        const useShap = state.importance === 'shap' && shap.length && !shap[0].error;
        const items = (useShap ? shap.map(x => ({ f: x.feature, v: x.mean_abs_shap })) : lr.map(x => ({ f: x.feature, v: x.coef }))).slice(0, 12);
        document.getElementById('importanceDesc').textContent = useShap
            ? 'Mean |SHAP value| on the hold-out (gradient boosting, price + sentiment): how much each feature moves the log-odds on average.'
            : 'Standardised logistic-regression coefficients (price + sentiment). Positive pushes toward "up". All are small: the model is close to a constant.';
        upsertChart('chart-importance', {
            type: 'bar',
            data: {
                labels: items.map(x => FEATURE_LABELS[x.f] || x.f),
                datasets: [{ data: items.map(x => x.v), borderRadius: 3,
                    backgroundColor: items.map(x => useShap ? COLORS.pos : (x.v >= 0 ? COLORS.pos : COLORS.neg)) }]
            },
            options: {
                indexAxis: 'y', responsive: true, maintainAspectRatio: false,
                scales: { x: axis({ ticks: { callback: v => fmt.num(v, 2, !useShap) } }), y: axis({ grid: { display: false } }) },
                plugins: { legend: { display: false }, tooltip: { ...tooltipStyle(), callbacks: { label: item => ` ${fmt.num(item.parsed.x, 4, !useShap)}` } } }
            }
        });
    }

    function renderIC() {
        const ic = report.information_coefficients;
        const t = (label, key) => {
            const x = ic[key];
            const tone = includesZero(x.ci) ? 'warn' : 'good';
            return tile(label, `ρ = ${fmt.num(x.spearman, 3)}`, `95% CI ${fmt.ci(x.ci)}`, tone);
        };
        document.getElementById('icTiles').innerHTML = [
            t("vs. the previous day's return", 'previous_day_return'),
            t("vs. the same day's return", 'same_day_return'),
            t("vs. the next day's return (what we predict)", 'next_day_return')
        ].join('');
        document.getElementById('icNote').textContent =
            `Over ${ic.rows_with_news.toLocaleString('en-US')} ticker-days with news. The historical headlines only carry a date, so each one counts for ` +
            `the session after its date, by which time the move it describes is already in the price. Live sources and the NYT carry exact timestamps, so ` +
            `same-day news before 4 PM can be used going forward. That is the next test.`;
    }

    function renderMethod() {
        const cov = report.coverage;
        const fc = cov.filter_counts;
        const total = Object.values(fc).reduce((a, b) => a + b, 0) || 1;
        document.getElementById('filterTiles').innerHTML = [
            tile('Headlines kept', (fc.kept || 0).toLocaleString('en-US'), `${fmt.pct((fc.kept || 0) / total, 0)} of ${total.toLocaleString('en-US')} (headline, company) pairs, 2022–2023`),
            tile('Dropped', (total - (fc.kept || 0)).toLocaleString('en-US'),
                `Not about the company ${(fc.not_about_company || 0).toLocaleString('en-US')} · junk ${(fc.junk || 0).toLocaleString('en-US')} · clickbait ${(fc.clickbait || 0).toLocaleString('en-US')} · duplicates ${(fc.duplicate || 0).toLocaleString('en-US')}`)
        ].join('');
        document.getElementById('coverageTable').innerHTML = `
            <thead><tr><th>Ticker</th><th>Sector</th><th class="num">Sessions with news</th><th class="num">Headlines</th></tr></thead>
            <tbody>${cov.tickers.map(t => `<tr><td><span class="dash-ticker">${t.ticker}</span><span class="dash-ticker-name">${esc(t.name)}</span></td>
                <td>${esc(t.sector)}</td><td class="num">${fmt.pct(t.share_with_news, 0)} <span class="dash-cell-sub">${t.sessions_with_news} of ${t.sessions}</span></td>
                <td class="num">${t.headlines.toLocaleString('en-US')}</td></tr>`).join('')}</tbody>`;
        const sources = (overview?.sources || []).map(s => `${ORIGIN_LABELS[s.origin] || s.origin}: ${s.headlines.toLocaleString('en-US')} headlines`).join(' · ');
        const hasNyt = (overview?.sources || []).some(s => s.origin === 'nyt');
        document.getElementById('sourcesNote').innerHTML =
            `Sources: ${esc(sources)}. Historical news: FNSPID (Dong et al., 2024; CC BY-NC 4.0). Prices: Yahoo Finance via yfinance. ` +
            `Sentiment: FinBERT (ProsusAI/finbert).` + (hasNyt ? ' Data provided by The New York Times.' : '') +
            ' This is a research project, not investment advice.';
    }

    // -----------------------------------------------------------------------
    // Events and init
    // -----------------------------------------------------------------------

    function bindSeg(id, key, after) {
        document.getElementById(id).addEventListener('click', e => {
            const b = e.target.closest('button[data-value]');
            if (!b || state[key] === b.dataset.value) return;
            state[key] = b.dataset.value;
            setSegmented(id, state[key]);
            after();
        });
    }

    function selectTicker(ticker, scroll) {
        state.ticker = ticker;
        document.getElementById('tickerSelect').value = ticker;
        const url = new URL(window.location.href);
        url.searchParams.set('ticker', ticker);
        history.replaceState(null, '', url);
        loadTicker();
        if (scroll) document.getElementById('detailCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    function bindEvents() {
        bindSeg('sectorSeg', 'sector', renderCalls);
        bindSeg('sortSeg', 'sort', renderCalls);
        bindSeg('rangeSeg', 'range', loadTicker);
        bindSeg('variantSeg', 'variant', () => report && renderModelTable());
        bindSeg('importanceSeg', 'importance', () => report && renderImportance());
        const table = document.getElementById('callsTable');
        table.addEventListener('click', e => {
            const row = e.target.closest('tr[data-ticker]');
            if (row) selectTicker(row.dataset.ticker, true);
        });
        table.addEventListener('keydown', e => {
            const row = e.target.closest('tr[data-ticker]');
            if (row && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); selectTicker(row.dataset.ticker, true); }
        });
        document.getElementById('tickerSelect').addEventListener('change', e => selectTicker(e.target.value, false));
    }

    async function init() {
        mountLayout('signals.html');
        document.getElementById('app').innerHTML = renderPage();
        setupChartDefaults();
        const fromUrl = (new URL(window.location.href).searchParams.get('ticker') || '').toUpperCase();
        bindEvents();

        const [ov, rep] = await Promise.allSettled([api('/api/signals/overview'), api('/api/signals/report')]);
        if (ov.status === 'rejected') {
            setError('page', ov.reason.message);
            document.getElementById('heroMeta').innerHTML =
                `<span class="dash-pill dash-pill-error"><i class="fas fa-plug-circle-xmark"></i> ${esc(ov.reason.message)}</span>`;
            return;
        }
        overview = ov.value;
        if (rep.status === 'fulfilled') report = rep.value; else setError('eval', rep.reason.message);

        const tickers = overview.tickers.map(t => t.ticker);
        if (tickers.includes(fromUrl)) state.ticker = fromUrl;
        document.getElementById('tickerSelect').innerHTML = overview.tickers
            .map(t => `<option value="${t.ticker}"${t.ticker === state.ticker ? ' selected' : ''}>${t.ticker} · ${esc(t.name)}</option>`).join('');
        heroMeta();
        renderCalls();
        loadTicker();
        if (report) {
            renderInsights();
            renderEval();
            renderImportance();
            renderIC();
            renderMethod();
        }
    }

    init();
})();
