"""Grounded analysis of completed strategy BUY signals using Massive daily bars."""
import csv
import datetime as dt
import html
import json
import math
import re
import threading
from pathlib import Path
from string import Template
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
    try:
        return json.loads(sm.read_text(path, folder, 16_000_000))
    except json.JSONDecodeError:
        # Allow retry if a previous result was truncated.
        return dict(status='error', error='Could not read the saved analysis. Run it again.')


def recent(state):
    """Keep the last ten completed exchanges, without duplicating market data."""
    entries = state.get('history', [])
    if state.get('status') == 'complete' or 'facts' in state:
        item = {key: state[key] for key in ('question', 'window', 'answer', 'created') if key in state}
        entries = [item, *entries]
    return entries[:10]


def answer_fields(response, rows):
    """The model can select symbols, but cannot supply or override table values."""
    try:
        reply = json.loads(response)
    except ValueError:
        # Support older text-only responses.
        return dict(answer=response)
    if not isinstance(reply, dict) or not isinstance(reply.get('answer'), str):
        raise ValueError('The AI answer was incomplete. Please retry.')
    known = {r['symbol'] for r in rows}
    requested = reply.get('symbols')
    if not isinstance(requested, list):
        raise ValueError('The AI table selection was incomplete. Please retry.')
    symbols = list(dict.fromkeys(s for s in requested if isinstance(s, str) and s in known))
    view = reply.get('view')
    if view not in ('top', 'selected', 'all') or (view == 'selected' and requested and not symbols):
        view = 'top'
    return dict(answer=reply['answer'], view=view, symbols=symbols[:50], prices=reply.get('prices') is True)


def submit(st, rid, window, question):
    folder, meta = load_run(st,rid)
    if window not in range(5,61) or len(question)>1200:
        raise ValueError('Use 5–60 previous trading sessions and a question up to 1,200 characters.')
    question = question.strip()
    with _LOCK:
        if _ACTIVE:
            raise ValueError('An analysis is already running. Please wait for it to finish.')
        history = recent(read_state(folder))
        _ACTIVE.add(rid)
    def work():
        result = dict(status='running', window=window, question=question,
                      created=sm.utc_now().isoformat(), history=history)
        try:
            sm._atomic_json(state_path(folder),result)
            facts = evidence(st,folder,meta,window)
            result.update(facts=facts,status='complete')
            if question:
                try:
                    model, answer = ai.ask(facts,'Analyze strategy BUY stocks',question, strategy=True)
                    result.update(model=model, **answer_fields(answer, facts['E2']['rows']))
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


ASSETS = Path(__file__).resolve().parent / 'assets' / 'analysis'


def page(handler, rid, message=''):
    import server
    try:
        folder, meta = load_run(handler.app.strategies, rid)
        with _LOCK:
            running = rid in _ACTIVE
            state = read_state(folder)
    except (ValueError, OSError):
        return handler._text(404, 'Completed strategy run not found.')

    if state.get('status') == 'running' and not running:
        message = 'Analysis was interrupted by a server restart. Please run it again.'
    facts = state.get('facts', {})
    rows = facts.get('E2', {}).get('rows', [])
    if facts:
        dates = [r['date'] for r in rows]
    else:
        try:
            dates = list(selections(folder, meta).values())
        except (ValueError, OSError, csv.Error) as err:
            message = message or str(err)
            dates = []
    day = max(dates, default=meta.get('asof') or '')
    try:
        label = dt.date.fromisoformat(day).strftime('%b %d, %Y').replace(' 0', ' ')
        if len(set(dates)) > 1:
            label = 'Through ' + label
    except (TypeError, ValueError):
        label = 'Date unavailable'

    # Only computed rows and plain text belong in the page. Keep E3 on the server.
    data = dict(rows=rows, complete=bool(facts) and not running,
                history=recent(state), window=state.get('window', 30),
                view=state.get('view'), symbols=state.get('symbols', []), prices=state.get('prices', False),
                answer=state.get('answer', ''), running=running)
    template = Template((ASSETS / 'page.html').read_text(encoding='utf-8'))
    body = template.substitute(
        theme=server._THEME_INIT,
        refresh='<meta http-equiv="refresh" content="5">' if running else '',
        icons=(ASSETS / 'icons.svg').read_text(encoding='utf-8'),
        style=(ASSETS / 'shared.css').read_text() + (ASSETS / 'page.css').read_text(encoding='utf-8'),
        script=(ASSETS / 'page.js').read_text(encoding='utf-8'),
        rid=quote(rid), strategy=html.escape(str(meta.get('strategy', ''))),
        count=f"{len(dates)} BUY signal{'s' if len(dates) != 1 else ''}",
        date=html.escape(label),
        question=html.escape(state.get('question', '')),
        disabled='disabled' if running else '',
        action='Analyzing…' if running else 'Analyze',
        status=html.escape('Checking historical data and preparing results…' if running
                           else message or state.get('error', '')),
        data=json.dumps(data).replace('<', r'\u003c'),
    )
    return handler._html(200, body)
