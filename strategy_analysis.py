"""Grounded analysis of completed strategy BUY signals using Massive daily bars."""
import datetime as dt
import html
import json
import math
import re
import threading
from urllib.parse import quote

import exchange_calendars as xc
import prices
import strategies as sm
import research_copilot as ai

_LOCK = threading.Lock()
_ACTIVE = set()


def load_run(st, rid):
    if not sm.RESULT_RE.fullmatch(rid):
        raise ValueError('Invalid strategy run.')
    folder = st.results_dir / rid
    if folder.is_symlink() or not sm.regular_file(folder / 'meta.json', folder):
        raise ValueError('Strategy run not found.')
    meta = json.loads(sm.read_text(folder / 'meta.json', folder))
    if meta.get('status') != 'ok':
        raise ValueError('Analysis is available for completed successful runs.')
    return folder, meta


def selections(folder, meta):
    import server
    fields, rows = sm.read_csv(folder / 'signals.csv', folder)
    selected = {}
    for row in rows:
        if 'Status' in fields and (row.get('Status') or '').strip().upper() not in server.BUY_STATUSES:
            continue
        symbol = (row.get('Ticker') or '').strip().upper()
        if not re.fullmatch(r'[A-Z0-9.\-]{1,16}', symbol):
            continue
        day = ((row.get('Signal_Dates') or '').split(';')[-1].strip() or row.get('As_Of') or row.get('AsOf') or meta.get('asof') or '')[:10]
        dt.date.fromisoformat(day)
        if symbol not in selected or day > selected[symbol]:
            selected[symbol] = day
    if len(selected) > 500:
        raise ValueError('Analyze at most 500 BUY stocks per run.')
    return selected


def sessions(day, window):
    end = dt.date.fromisoformat(day)
    start = end - dt.timedelta(days=window * 3 + 30)
    cal = xc.get_calendar('XNYS', start=str(start), end=str(end))
    days = [str(d.date()) for d in cal.sessions_in_range(str(start), str(end))]
    if not days or days[-1] != day:
        raise ValueError('The signal date is not an exchange trading session.')
    return days[-window-1:]


def calculate(symbol, day, days, bars):
    row = dict(symbol=symbol, date=day, sessions=len(days)-1, volume=None, average=None, relative_volume=None)
    def number(bar, key):
        value = bar.get(key)
        return value if isinstance(value, (int,float)) and math.isfinite(value) and value >= 0 else None
    volumes = [number(bars.get(d, {}), 'v') for d in days[:-1]]
    current = bars.get(day, {})
    row['volume'] = number(current, 'v')
    row['close'] = number(current, 'c')
    row['available_sessions'] = sum(v is not None for v in volumes)
    if row['volume'] is None or any(v is None for v in volumes) or not volumes:
        row['note'] = 'Incomplete daily volume history; excluded from ranking.'
        return row
    row['average'] = sum(volumes) / len(volumes)
    if row['average'] == 0:
        row['note'] = 'Zero average volume; relative volume is undefined.'
        return row
    row['relative_volume'] = row['volume'] / row['average']
    row['above_average_percent'] = (row['relative_volume'] - 1) * 100
    closes = [number(bars.get(d,{}), 'c') for d in days[:-1]]
    if all(v is not None for v in closes):
        row['average_close'] = sum(closes) / len(closes)
        if closes[0] and row['close'] is not None:
            row['period_price_change_percent'] = (row['close']/closes[0]-1)*100
    row['note'] = 'Above average' if row['relative_volume'] > 1 else 'At or below average'
    return row


def evidence(st, folder, meta, window):
    picks = selections(folder, meta)
    grids = {day:sessions(day,window) for day in set(picks.values())}
    if any(day > prices.last_completed_session(dt.datetime.now(dt.timezone.utc)).isoformat() for day in grids):
        raise ValueError('Daily volume is not final for this signal date yet. Retry after the market data is available.')
    days = sorted({d for grid in grids.values() for d in grid})
    if len(days) > 180:
        raise ValueError('This run spans too many signal dates. Analyze a run with a narrower date range.')
    store = st.prices
    missing = []
    for day in days:
        if day in store.trading_days():
            continue
        if st.client is None:
            missing.append(day)
            continue
        try:
            rows = st.client.grouped_daily(day)
            if rows:
                with store._lock:
                    store._write_day(day, rows)
                    index = store._index(); index[day] = len(rows); store._save_index(index)
            else:
                missing.append(day)
        except prices.PriceError:
            missing.append(day)
    history = store.bars_by_symbol(picks, days)
    rows = [calculate(s,d,grids[d],history.get(prices.to_massive_symbol(s),{})) for s,d in picks.items()]
    rows.sort(key=lambda r: (-(r['relative_volume'] if r['relative_volume'] is not None else -1), r['symbol']))
    facts = {'E1': {'statement': f"Completed strategy {meta.get('strategy')} BUY list. Daily Massive OHLCV from cache, fetching missing sessions from Massive. Comparison excludes each stock's signal day. Latest signal per ticker. Window {window} preceding exchange sessions. Missing observations are not treated as zero. Prices are historical, not live.", 'missing_days':missing},
             'E2': {'statement':'Computed metrics for all BUY stocks, sorted by relative volume.', 'rows':rows},
             'E3': {'statement':'Daily bars used for the metrics, keyed by Massive symbol and date. No data after a symbol signal date.',
                    'bars': {s:{d:history.get(s,{}).get(d) for d in grids[day]} for sym,day in picks.items() for s in [prices.to_massive_symbol(sym)]}}}
    return facts


def state_path(folder):
    return folder / 'ai_analysis.json'


def read_state(folder):
    path = state_path(folder)
    if not sm.regular_file(path, folder):
        return {}
    return json.loads(sm.read_text(path,folder,4_000_000))


def submit(st, rid, window, question):
    folder, meta = load_run(st,rid)
    if window not in range(5,61) or len(question)>1200:
        raise ValueError('Use 5–60 previous trading sessions and a question up to 1,200 characters.')
    with _LOCK:
        if _ACTIVE:
            raise ValueError('An analysis is already running. Please wait for it to finish.')
        _ACTIVE.add(rid)
    def work():
        result = dict(status='running',window=window,question=question)
        try:
            sm._atomic_json(state_path(folder),result)
            facts = evidence(st,folder,meta,window)
            result.update(facts=facts,status='complete')
            if question:
                try:
                    model, answer = ai.ask(facts,'Analyze strategy BUY stocks',question, strategy=True)
                    result.update(model=model,answer=answer)
                except ValueError as err:
                    result['error'] = str(err)
        except Exception:
            result.update(status='error',error='Could not analyze this run. Check its signal dates and market-data availability, then retry.')
        finally:
            try:
                sm._atomic_json(state_path(folder),result)
            finally:
                with _LOCK:
                    _ACTIVE.discard(rid)
    threading.Thread(target=work,daemon=True).start()


def page(handler, rid, message=''):
    import server
    try:
        folder, meta = load_run(handler.app.strategies,rid)
        state = read_state(folder)
    except (ValueError,OSError):
        return handler._text(404,'Completed strategy run not found.')
    with _LOCK:
        running = rid in _ACTIVE
    if state.get('status') == 'running' and not running:
        message = 'Analysis was interrupted by a server restart. Please run it again.'
    e=html.escape
    rows=state.get('facts',{}).get('E2',{}).get('rows',[])
    def fmt(v):
        return '—' if v is None else f'{v:,.2f}'
    def table(items):
        return '<table><thead><tr><th>Stock</th><th>Signal date</th><th>Volume</th><th>Prior average</th><th>Relative volume</th><th>Data status</th></tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{e(str(v))}</td>' for v in (r['symbol'],r['date'],fmt(r['volume']),fmt(r['average']),fmt(r['relative_volume']),r['note']))+'</tr>' for r in items)+'</tbody></table>'
    heading = f'{sum(r.get("relative_volume") is not None and r["relative_volume"] > 1 for r in rows)} of {len(rows)} BUY stocks above average' if 'facts' in state else 'Run analysis to view volume comparisons'
    matched=[r for r in rows if r.get('relative_volume') is not None and r['relative_volume']>1]
    body=f'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Analyze with AI</title>{server._THEME_INIT}{'<meta http-equiv="refresh" content="5">' if running else ''}<style>{server._CSS} main{{max-width:1200px;margin:auto;padding:24px}}td,th{{padding:10px;text-align:left}}.scroll{{overflow:auto}}textarea{{width:100%;min-height:110px;box-sizing:border-box;padding:12px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:8px}}label{{display:block;margin:14px 0 8px}}form{{padding:20px;border:1px solid var(--border);border-radius:12px}}pre{{white-space:pre-wrap;font-family:inherit;line-height:1.6}}</style></head><body><main>
    <div style="display:flex;justify-content:space-between;gap:16px"><a href="/strategies/results/{quote(rid)}/">← Back to strategy results</a>{server.theme_control()}</div><h1>Analyze with AI</h1><p>{e(meta.get('strategy',''))}</p>
    <p>Compare each BUY stock's signal-day volume with the previous trading sessions. The signal day is excluded. Relative volume above 1 means above average.</p>
    <form method="post" action="/strategies/analyze"><input type="hidden" name="rid" value="{e(rid)}"><label>Previous trading sessions <input type="number" name="window" min="5" max="60" value="{state.get('window',30)}" required></label>
    <label>Your question (optional)<textarea name="question" maxlength="1200" placeholder="Which BUY stocks have relative volume above 1.5 and closed above their average closing price?">{e(state.get('question',''))}</textarea></label>
    <p>Try “Show stocks with twice their average volume” or “Compare price changes for the highest-volume stocks.” Change the window for 10-, 20-, or 60-session comparisons. Answers use historical daily prices and volume available for this run. News, fundamentals, and live quotes are not included.</p>
    <p>Submitting a question sends the BUY symbols, historical bars, calculated metrics and your question to OpenAI.</p><button {'disabled' if running else ''}>Analyze BUY stocks</button></form>
    <p role="status">{e('Loading cached data and checking Massive…' if running else message or state.get('error',''))}</p>
    <h2>{heading}</h2><div class="scroll">{table(matched)}</div>
    <details><summary>All BUY stocks and missing data</summary><div class="scroll">{table(rows)}</div></details>
    <h2>AI answer</h2><pre>{e(state.get('answer','Enter a question to request an explanation.'))}</pre>
    <p>{e(state.get('facts',{}).get('E1',{}).get('statement',''))}</p></main></body></html>'''
    return handler._html(200,body)
