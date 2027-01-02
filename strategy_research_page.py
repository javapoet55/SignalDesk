"""The Research tab: form, results, AI summary and downloads. The numbers come from strategy_research."""
import calendar
import datetime as dt
import os
import re
from html import escape
from urllib.parse import urlencode

import portal_workspace as studio
import strategy_research as sr
from strategy_research import pct, signed

PATH = "/strategies/research"
RUNS_SHOWN = 8
DEFAULTS = dict(strategy="", hold="10", target="10", stop="5")


def esc(value):
    return escape(str(value), quote=True)


def day_text(day, year=False):
    d = dt.date.fromisoformat(day)
    return f"{d:%b} {d.day}" + (f", {d.year}" if year else "")


def default_dates(today):
    """(from, to): yesterday, and the same day three months before it."""
    end = dt.date.fromisoformat(today) - dt.timedelta(days=1)
    year, month = (end.year, end.month - 3) if end.month > 3 else (end.year - 1, end.month + 9)
    start = dt.date(year, month, min(end.day, calendar.monthrange(year, month)[1]))
    return start.isoformat(), end.isoformat()


def tone(value):
    return "" if value is None else "sr-up" if value > 0 else "sr-down" if value < 0 else ""


def limit_text(value, sign, off):
    return off if value is None else f"{sign}{value:g}%"


def table(head, rows, left=1):
    """Plain table. The first `left` columns are text, the rest are numbers."""
    align = lambda i: " class='sr-l'" if i < left else ""
    return ("<div class='sr-scroll'><table><thead><tr>" + "".join(f"<th scope='col'{align(i)}>{esc(h)}</th>" for i, h in enumerate(head))
            + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def row(cells, left=1, cls=""):
    """Cells are ready-made HTML."""
    return (f"<tr{cls}><th scope='row' class='sr-l'>{cells[0]}</th>"
            + "".join(f"<td{' class=sr-l' if i < left else ''}>{c}</td>" for i, c in enumerate(cells[1:], 1)) + "</tr>")


# ---------------------------------------------------------------- results

def cards(record):
    s, o = record["settings"], record["results"]["overall"]
    if s["target"] is not None and s["stop"] is not None:
        need = f"About {100 * s['stop'] / (s['stop'] + s['target']):.0f}% needed to break even, if every trade hits a limit"
    else:
        need = "A win is any trade sold above its buy price"
    ratio = "—" if o["ratio"] is None else f"{o['ratio']:.2f} : 1"
    items = (("Win rate", pct(o["win"]), f"{o['won']:,} won, {o['lost']:,} lost<br>{need}"),
             ("Success ratio", ratio, "Winning trades for every losing trade"),
             ("Average return per trade", signed(o["avg"]), f"SPY over the same days: {signed(o['spy'])}"),
             ("Trades that beat SPY", pct(o["beat"]), "Shows if picks did more than follow the market"))
    return "<section class='sr-cards' aria-label='Results summary'>" + "".join(
        f"<div class='sr-card'><span>{name}</span><strong>{value}</strong><small>{note}</small></div>" for name, value, note in items) + "</section>"


def coverage(record, names):
    r, o = record["results"], record["results"]["overall"]
    plural = lambda n, word: f"{n:,} {word}{'' if n == 1 else 's'}"
    line = f"{plural(len(r['runs']), 'run')} · {plural(o['n'], 'finished trade')} · {o['recent']:,} too recent to count"
    notes = [f"{plural(n, 'run')} {sr.SKIPPED[key]}" for key, n in r["skipped"].items()]
    missing = r["unpriced"] + o["unpriced"]
    if missing:
        notes.append(f"{plural(missing, 'signal')} had a missing price, for example a halted or delisted stock")
    if r["conflicts"]:
        notes.append(f"{plural(r['conflicts'], 'signal')} from FinViz-priced runs did not match Massive's price for that day")
    if r["splits"]:
        notes.append(f"{plural(r['splits'], 'signal')} looked like a share split")
    if r["duplicates"]:
        notes.append(f"{plural(r['duplicates'], 'repeat signal')} on the same day counted once")
    if r["changed"]:
        notes.append("The code of " + ", ".join(names(n) for n in r["changed"]) + " changed during this range, so its runs mix versions")
    few = ""
    if not o["n"] and o["recent"]:
        hold, oldest = record["settings"]["hold"], min(t["signal_day"] for t in r["trades"] if t["status"] == "recent")
        few = (f"No trades have finished yet. The oldest BUY signal here is from {day_text(oldest)}, and its {hold}-day holding period ends at the close on "
               f"{day_text(sr.finish_day(oldest, hold), True)}. Research uses only runs you have already saved, so an earlier from date helps only if you have older runs.")
    elif o["n"] < sr.FEW_TRADES:
        few = f"Only {plural(o['n'], 'finished trade')}. That is too few to trust these results."
    few = few and f"<p class='sr-warn' role='status'>{few}</p>"
    return (f"<p class='sr-note'>{line}</p>" + few
            + (f"<details class='sr-left'><summary>What was left out, and why</summary><ul>{''.join(f'<li>{esc(n)}</li>' for n in notes)}</ul></details>" if notes else ""))


def period_chart(record):
    p = record["results"]["periods"]
    bars = []
    for item in p["items"]:
        win = item["win"]
        label = pct(win) if win is not None else "Too recent" if item["recent"] else "—"
        start = dt.date.fromisoformat(item["start"])
        name = f"{start:%b %Y}" if p["unit"] == "month" else day_text(item["start"])
        title = f"{name}: {label}, {item['n']} finished trades, average {signed(item['avg'])}"
        bars.append(f"<div class='sr-bar' title='{esc(title)}'><div class='sr-col'><b>{label}</b>"
                    + (f"<i class='{'sr-good' if win >= 50 else 'sr-poor'}' style='height:{win:.1f}%'></i>" if win else "")
                    + f"</div><span>{name}</span></div>")
    return (f"<section class='sr-panel sr-wide'><h2>Win rate by {p['unit']}</h2><p>Grouped by run date. The dashed line is 50%.</p>"
            f"<div class='sr-scroll'><div class='sr-chart' style='min-width:{len(bars) * 46}px'>{''.join(bars)}</div></div></section>")


def meter(label, value, note, good=True):
    return (f"<div class='sr-meter'><div><span>{label}</span><span><strong>{pct(value)}</strong> · {note}</span></div>"
            f"<div><i class='{'sr-good' if good else 'sr-poor'}' style='width:{value or 0:.1f}%'></i></div></div>")


def holds(record):
    chosen = record["settings"]["hold"]
    return ("<section class='sr-panel'><h2>How long should you hold?</h2><p>Same profit and loss limits. Longer holds have fewer finished trades.</p>"
            + "".join(meter(f"{h['hold']} day{'' if h['hold'] == 1 else 's'}{' (chosen)' if h['hold'] == chosen else ''}", h["win"],
                            f"avg {signed(h['avg'])} · {h['n']:,} trades") for h in record["results"]["holds"]) + "</section>")


def endings(record):
    s, o = record["settings"], record["results"]["overall"]
    items = [(f"Hit +{s['target']:g}% profit", "target", True)] if s["target"] is not None else []
    items += [("Time up, in profit", "up", True), ("Time up, at a loss", "down", False)]
    items += [(f"Hit −{s['stop']:g}% stop loss", "stop", False)] if s["stop"] is not None else []
    return ("<section class='sr-panel'><h2>Why trades were sold</h2><p>Green counts as a win. Orange counts as a loss.</p>"
            + "".join(meter(label, 100 * o["ends"][key] / o["n"] if o["n"] else None, f"{o['ends'][key]:,} trades", good) for label, key, good in items)
            + "</section>")


def grid(record):
    s, rows = record["settings"], []
    for g in record["results"]["grid"]:
        cells = [esc(limit_text(g["target"], "+", "No limit"))]
        for c in g["cells"]:
            mine = " sr-mine" if (g["target"], c["stop"]) == (s["target"], s["stop"]) else ""
            cells.append(f"<div class='sr-cell{mine}'><strong class='{tone(c['avg'])}'>{signed(c['avg'])}</strong><small>{pct(c['win'])} won</small></div>")
        rows.append(row(cells))
    head = ["Take profit"] + [limit_text(c["stop"], "−", "No") + " stop" for c in record["results"]["grid"][0]["cells"]]
    return ("<section class='sr-panel sr-wide'><h2>Compare profit and loss limits</h2><p>Average return per trade, with win rate underneath. "
            "Your current limits are outlined.</p>" + table(head, rows)
            + "<p>The best box may just be luck. Check that it also holds up in a different date range.</p></section>")


def strategies(record, names):
    rows = [row([esc(names(x["name"])), f"{x['runs']:,}", f"{x['n']:,}", f"<strong>{pct(x['win'])}</strong>",
                 "—" if x["ratio"] is None else f"{x['ratio']:.2f} : 1", signed(x["avg_win"]), signed(x["avg_loss"]),
                 f"<span class='{tone(x['avg'])}'>{signed(x['avg'])}</span>", pct(x["beat"])]) for x in record["results"]["strategies"]]
    return "<section class='sr-panel sr-full'><h2>Compare strategies</h2>" + table(
        ("Strategy", "Runs", "Finished trades", "Win rate", "Success ratio", "Avg win", "Avg loss", "Avg return", "Beat SPY"), rows) + "</section>"


def runs(record, names, query):
    items = record["results"]["runs"]
    chosen = next((r for r in items if r["id"] == query.get("run")), None) or next((r for r in items if r["n"]), items[0])
    last = (len(items) - 1) // RUNS_SHOWN
    page = query.get("p", "")
    page = min(int(page), last) if re.fullmatch(r"\d{1,4}", page) else items.index(chosen) // RUNS_SHOWN
    link = lambda **extra: esc(PATH + "?" + urlencode(dict(id=record["id"], **extra))) + "#runs"
    rows = []
    for r in items[page * RUNS_SHOWN:(page + 1) * RUNS_SHOWN]:
        on = r is chosen
        rows.append(row([f"<a href='{link(run=r['id'], p=page)}'{' aria-current=true' if on else ''}>{day_text(r['day'])}</a>", esc(names(r["strategy"])),
                         f"{r['buys']:,}", f"{r['won']:,}", f"{r['lost']:,}", f"{r['recent']:,}", f"<strong>{pct(r['win'])}</strong>", signed(r["avg"])],
                        left=2, cls=" class='sr-on'" if on else ""))
    turn = lambda label, to: f"<a href='{link(run=chosen['id'], p=to)}'>{label}</a>" if 0 <= to <= last else f"<span>{label}</span>"
    first = page * RUNS_SHOWN
    left = ("<section class='sr-panel sr-wide' id='runs'><h2>Runs in this range</h2>"
            + table(("Run date", "Strategy", "Buys", "Won", "Lost", "Too recent", "Win rate", "Avg return"), rows, left=2)
            + f"<footer><span>Showing {first + 1}–{min(first + RUNS_SHOWN, len(items))} of {len(items):,} runs</span>"
            f"<nav aria-label='Run pages'>{turn('Newer', page - 1)}{turn('Older', page + 1)}</nav></footer></section>")
    return left + trades(record, chosen, names)


def trades(record, chosen, names):
    mine = [t for t in record["results"]["trades"] if t["run"] == chosen["id"]]
    mine.sort(key=lambda t: (t["status"] != "closed", -t.get("ret", 0), t["symbol"]))
    rows = [row([esc(t["symbol"]), f"${t['entry']:,.2f}", f"${t['sell']:,.2f}", f"<span class='{tone(t['ret'])}'>{signed(t['ret'])}</span>",
                 f"<span title='Sold {day_text(t['exit_day'])}'>{sr.WHY[t['why']]}</span>"] if t["status"] == "closed"
                else [esc(t["symbol"]), f"${t['entry']:,.2f}", "—", "—", sr.STATUS[t["status"]]]) for t in mine]
    note = "Best to worst. Pick another run date to see its stocks."
    if chosen["repeats"]:
        note += f" {chosen['repeats']} more repeat an earlier run from the same day."
    return (f"<section class='sr-panel'><h2>{esc(names(chosen['strategy']))}, {day_text(chosen['day'])}</h2><p>{note}</p>"
            + (f"<div class='sr-tall'>{table(('Stock', 'Bought', 'Sold', 'Return', 'Why sold'), rows)}</div>" if rows else "<p>No signals from this run are counted.</p>") + "</section>")


def unmatched(numbers):
    return (f"<p class='sr-warn'>Check before relying on this: {esc(', '.join(numbers))} {'does' if len(numbers) == 1 else 'do'} not appear in the results on this page.</p>"
            if numbers else "")


def ai_panel(record, state, still=False):
    """`still` leaves the controls out, for the downloaded report."""
    summary, controls = record.get("summary"), ""
    key = esc(record["id"])
    writing = state == "ai"
    body = ""
    if summary:
        body = (f"<p class='sr-headline'>{esc(summary['headline'])}</p><div class='sr-parts'>"
                + "".join(f"<div><h3>{esc(x['title'])}</h3><p>{esc(x['text'])}</p></div>" for x in summary["sections"]) + "</div>" + unmatched(summary.get("unmatched")))
    body += "".join(f"<div class='sr-qa'><h3>{esc(q['question'])}</h3><p>{esc(q['answer'])}</p>{unmatched(q.get('unmatched'))}</div>" for q in record.get("questions", []))
    if still:
        return f"<section class='sr-panel sr-full'><h2>AI summary</h2>{body}</section>" if body else ""
    if writing:
        body += "<p role='status'>Writing… this page updates by itself.</p>"
    elif record.get("ai_error"):
        body += f"<p class='sr-warn' role='alert'>{esc(record['ai_error'])}</p>"
    ready = bool(os.environ.get("OPENAI_API_KEY"))
    off = "" if ready and record["results"]["overall"]["n"] and not writing else " disabled"
    button = (f"<form method='post' action='{PATH}/ai'><input type='hidden' name='id' value='{key}'>"
              f"<button class='{'' if summary else 'sr-go'}'{off}>{'Write again' if summary else 'Write AI summary'}</button></form>")
    if ready:
        controls = (f"<form class='sr-ask' method='post' action='{PATH}/ai'><input type='hidden' name='id' value='{key}'><label>Ask a question about these results"
                    f"<input name='question' maxlength='1200' required placeholder='Which weeks hurt the results most?'></label><button{off}>Ask</button></form>"
                    "<p>Writing or asking sends these results, including the best and worst stocks, to OpenAI.</p>")
    else:
        controls = "<p>OpenAI is not configured. Set OPENAI_API_KEY in Railway to use this.</p>"
    return ("<section class='sr-panel sr-full' id='ai'><header><div><h2>AI summary</h2><p>Explains the numbers on this page. It never calculates them.</p></div>"
            + button + "</header>" + body + controls + "</section>")


def footnote(record):
    engine = esc(record["results"]["engine"])
    return (f"<p class='sr-note'>Scored by VectorBT PRO{' ' + engine if engine else ''} on Massive daily prices, before trading fees. Buys at the signal day's close. "
            "If a stock touches both limits on the same day, it counts as a stop loss, because daily prices do not show which came first. "
            "A stock that opens past a limit sells at that opening price. Trades count only after the full holding period has passed, so early stop losses "
            "do not skew recent weeks. Past results do not predict future returns.</p>")


def results(record, names, query, state=None):
    return (cards(record) + coverage(record, names) + ai_panel(record, state)
            + "<div class='sr-grid'>" + period_chart(record) + holds(record) + endings(record) + grid(record) + strategies(record, names)
            + runs(record, names, query) + "</div>" + footnote(record))


# ---------------------------------------------------------------- page

def title(record, names):
    s = record["settings"]
    return f"{names(s['strategy']) if s['strategy'] else 'All strategies'}, {day_text(s['start'], s['start'][:4] != s['end'][:4])} to {day_text(s['end'], True)}"


def form(values, options, names, busy):
    choices = "<option value=''>All strategies</option>" + "".join(
        f"<option value='{esc(o)}'{' selected' if o == values.get('strategy') else ''}>{esc(names(o))}</option>" for o in options)
    field = lambda name, label, kind, extra="": f"<label>{label}<input name='{name}' type='{kind}' value='{esc(values.get(name, ''))}'{extra}></label>"
    try:
        span = (dt.date.fromisoformat(values["end"]) - dt.date.fromisoformat(values["start"])).days
    except ValueError:
        span = ""
    off = " disabled" if busy or not options else ""
    return (f"<form class='sr-form' method='post' action='{PATH}/run'><div><label>Strategy<select name='strategy'>{choices}</select></label>"
            + field("start", "Run date from", "date", " required") + field("end", "Run date to", "date", " required")
            + field("target", "Take profit at (%)", "text", " inputmode='decimal' placeholder='Off'")
            + field("stop", "Stop loss at (%)", "text", " inputmode='decimal' placeholder='Off'")
            + field("hold", "Otherwise sell after (trading days)", "number", f" min='1' max='{sr.MAX_HOLD}' required")
            + f"<button class='sr-go'{off}>{'Scoring…' if busy else 'Run research'}</button></div>"
            # No name: the dates are what is submitted. This only fills in the from date.
            f"<div class='sr-days'><label>Number of days before the to date (max {sr.MAX_DAYS})<input id='sr-days' type='number' min='0' max='{sr.MAX_DAYS}' value='{span}'></label></div></form>")


def page(host, query, fields=None, error="", status=200):
    import server

    app, st = host.app, host.app.strategies
    names, tz = server._pretty_name, app.settings.tz
    keys = sr.saved(st)
    key = query.get("id") or (keys[0] if keys and fields is None else "")
    record = sr.load(st, key) if key else None
    if query.get("id") and record is None:
        return host._text(404, "This research was not found. It may have been removed.")
    kind = query.get("download")
    if kind:
        if kind not in ("csv", "report") or not record or record.get("status") != "done":
            return host._text(400, "Choose a finished research to download.")
        csv_file = kind == "csv"
        name = sr.filename(record, names, "trades" if csv_file else "report", "csv" if csv_file else "html")
        return host._send(200, sr.export_csv(record, names) if csv_file else report(record, names),
                          "text/csv; charset=utf-8" if csv_file else "text/html; charset=utf-8", {"Content-Disposition": f'attachment; filename="{name}"'})

    every = sr.saved_runs(st)
    options = sorted({m["strategy"] for m in every}, key=lambda n: names(n).lower())
    start, end = default_dates(app.clock().astimezone(tz).date().isoformat())
    values = dict(DEFAULTS, start=start, end=end)
    if fields is not None:
        values.update(fields)
    elif record:
        values.update({k: "" if v is None else f"{v:g}" if isinstance(v, float) else v for k, v in record["settings"].items()})
        if not query.get("id"):
            # Opening the tab starts from fresh dates. The newest research still shows below, under its own dates.
            values.update(start=start, end=end)
    enabled = bool(os.environ.get("VBT_SERVICE_URL") and os.environ.get("VBT_SERVICE_TOKEN"))
    if not enabled:
        error = error or "VectorBT PRO is not configured on this service, so research cannot be scored."
    elif not options:
        error = error or "There are no finished strategy runs yet. Run a strategy first."

    state = sr.active(key) if record else None
    body = downloads = ""
    if record:
        if record["status"] == "running" and not state:
            record = sr.load(st, key) or record  # It may have finished between the two reads.
        if record["status"] == "running":
            body = ("<p class='sr-panel' role='status'>Scoring every BUY signal in this range. This usually takes under a minute, and the page updates by itself.</p>" if state
                    else "<p class='sr-warn' role='alert'>This research was interrupted by a restart. Press Run research to try again.</p>")
        elif record["status"] == "error":
            body = f"<p class='sr-warn' role='alert'>{esc(record['error'])}</p>"
        else:
            downloads = f"<div class='sr-downloads'><a href='{PATH}?id={key}&amp;download=report'>Download report</a><a href='{PATH}?id={key}&amp;download=csv'>Download trades CSV</a></div>"
            body = f"<p class='sr-note'><strong>{esc(title(record, names))}.</strong> {esc(sr.rule_text(record['settings']))}.</p>" + results(record, names, query, state)
    others = [r for r in (sr.load(st, k) for k in keys[:12]) if r and r.get("status") == "done"]
    past = ("<details class='sr-left'><summary>Earlier research</summary><ul>" + "".join(
        f"<li><a href='{PATH}?id={r['id']}'>{esc(title(r, names))}</a> · {esc(sr.rule_text(r['settings']))} · {pct(r['results']['overall']['win'])} won</li>" for r in others)
        + "</ul></details>") if others else ""
    return host._html(status, "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                      "<title>Strategy Research · Finviz Agent</title>" + server._THEME_INIT + f"<style>{server._CSS}</style></head><body><main>"
                      + server.render_tabs("strategies") + studio.subnav("research") + f"<style>{CSS}</style><div class='sr'>"
                      "<div class='sr-top'><div><h1>Strategy Research</h1><p>See how past BUY signals turned out, across every run in your date range.</p></div>" + downloads + "</div>"
                      + (f"<p class='sr-warn' role='alert'>{esc(error)}</p>" if error else "")
                      + form(values, options if enabled else [], names, state == "score") + past + body
                      + f"</div></main><script>const SR_BUSY={'true' if state else 'false'};{SCRIPT}</script></body></html>")


def report(record, names):
    """A standalone page that opens in any browser and prints cleanly."""
    still = dict(record)
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{esc(title(record, names))}</title><style>{REPORT_CSS}{CSS}</style></head><body><div class='sr'><h1>Strategy Research</h1>"
            f"<p><strong>{esc(title(record, names))}.</strong> {esc(sr.rule_text(record['settings']))}. Made {esc(record['created'][:10])}.</p>"
            + cards(still) + coverage(still, names).replace("<details", "<details open") + ai_panel(still, None, still=True) + "<div class='sr-grid'>"
            + period_chart(still) + holds(still) + endings(still) + grid(still) + strategies(still, names) + "</div>" + footnote(still) + "</div></body></html>").encode()


SCRIPT = """
const srForm=document.querySelector('.sr-form');
const srDays=document.getElementById('sr-days'),srStart=srForm.elements.start,srEnd=srForm.elements.end;
srDays.oninput=()=>{const n=srDays.valueAsNumber;if(Number.isInteger(n)&&srDays.checkValidity()&&srEnd.value)srStart.valueAsNumber=srEnd.valueAsNumber-n*864e5};
srStart.oninput=srEnd.oninput=()=>{if(srStart.value&&srEnd.value)srDays.value=Math.round((srEnd.valueAsNumber-srStart.valueAsNumber)/864e5)};
document.querySelectorAll('.sr form').forEach(f=>f.addEventListener('submit',()=>setTimeout(()=>f.querySelectorAll('button').forEach(b=>b.disabled=true))));
if(SR_BUSY)setTimeout(()=>location.reload(),3000);
"""

REPORT_CSS = """
body{--sbg:#fff;--surface:#fff;--stroke:#cfdddf;--stext:#142c33;--sub:#4a626a;--tint:#d9f2e8;--signal:#12664e;margin:0 auto;padding:28px;max-width:1120px;color:var(--stext);font:14px/1.45 system-ui,-apple-system,sans-serif}
*{box-sizing:border-box}table{border-collapse:collapse}.sr-panel,.sr-card{break-inside:avoid}
@media print{body{padding:0}*{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""

CSS = """
.sr{--good:#1f8f6c;--poor:#c4722f;--gain:#12664e;--loss:#9a4b12;display:grid;gap:14px;font-size:14px}
html[data-theme=dark] .sr{--good:#70e8ba;--poor:#e39a5b;--gain:#80e0c4;--loss:#f0b07a}
.sr>*{min-width:0;margin:0}.sr :is(h1,h2,h3,p,ul){margin:0}.sr h1{font-size:28px}.sr h2{font-size:17px}.sr h3{font-size:14px;color:var(--signal)}
.sr a{color:var(--signal)}.sr-note,.sr p{color:var(--sub)}.sr-note strong{color:var(--stext)}.sr-up{color:var(--gain)}.sr-down{color:var(--loss)}
.sr-top{display:flex;flex-wrap:wrap;gap:12px;align-items:end;justify-content:space-between}.sr-downloads{display:flex;flex-wrap:wrap;gap:8px}
.sr :is(button,.sr-downloads a,footer nav>*){display:inline-flex;align-items:center;justify-content:center;min-height:40px;padding:7px 14px;border:1px solid var(--stroke);border-radius:7px;background:var(--sbg);color:var(--stext);font:600 13px system-ui,sans-serif;text-decoration:none;cursor:pointer}
.sr button.sr-go{background:var(--signal);border-color:var(--signal);color:var(--surface)}.sr button:disabled{opacity:.5;cursor:default}
.sr-form,.sr-panel,.sr-card{background:var(--surface);border:1px solid var(--stroke);border-radius:12px;padding:16px 18px;min-width:0}
.sr-form{display:grid;gap:12px}.sr-form>div:first-child{display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:12px;align-items:end}.sr-days{max-width:280px}
.sr label{display:grid;gap:5px;font-size:12px;color:var(--sub);min-width:0}.sr label :is(input,select){height:40px;width:100%;min-width:0;padding:6px 10px;border:1px solid var(--stroke);border-radius:7px;background:var(--sbg);color:var(--stext);font:14px system-ui,sans-serif}
.sr :is(a,button,input,select,summary):focus-visible{outline:2px solid var(--signal);outline-offset:2px}
.sr .sr-warn{border:1px solid var(--poor);border-radius:8px;background:color-mix(in srgb,var(--poor) 12%,var(--surface));color:var(--stext);padding:10px 14px}
.sr-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}.sr-card :is(span,strong,small){display:block}.sr-card span{color:var(--sub);font-size:13px}.sr-card strong{font-size:34px;line-height:1.25}.sr-card small{color:var(--sub);font-size:12px}
.sr-card:first-child{background:var(--tint);border-color:var(--signal)}.sr-card:first-child strong{color:var(--signal)}.sr-card:first-child :is(span,small){color:var(--stext)}
.sr-left{font-size:13px;color:var(--sub)}.sr-left summary{color:var(--signal);cursor:pointer;margin:0}.sr-left ul{padding:6px 0 0 20px;display:grid;gap:4px}
.sr-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}.sr-grid>.sr-panel{display:flex;flex-direction:column;gap:12px}.sr-wide{grid-column:span 2}.sr-full{grid-column:1/-1}.sr-panel>h2+p{margin-top:-8px;font-size:12px}.sr-panel>p{font-size:12px}
.sr-chart{display:flex;gap:8px;position:relative;padding-top:18px}.sr-chart:before{content:'';position:absolute;left:0;right:0;top:98px;border-top:1px dashed var(--sub)}
.sr-bar{flex:1 1 0;min-width:0;text-align:center;font-size:11px;color:var(--sub)}.sr-col{height:160px;display:flex;flex-direction:column;justify-content:end;align-items:center;border-bottom:1px solid var(--sub)}
.sr-col b{position:relative;background:var(--surface);color:var(--stext);font-weight:500;padding:0 3px;margin-bottom:2px}.sr-col i{position:relative;width:100%;max-width:60px;border-radius:4px 4px 0 0;flex:none}.sr-bar>span{display:block;margin-top:5px}
.sr-good{background:var(--good)}.sr-poor{background:var(--poor)}
.sr-meter>div:first-child{display:flex;flex-wrap:wrap;justify-content:space-between;gap:2px 10px;margin-bottom:5px}.sr-meter>div:last-child{height:10px;border-radius:5px;background:var(--stroke);overflow:hidden}.sr-meter i{display:block;height:100%}
.sr-scroll{overflow-x:auto}.sr-tall{max-height:440px;overflow-y:auto}.sr table{width:100%;font-size:13px}.sr :is(th,td){padding:9px 8px;border-bottom:1px solid var(--stroke);text-align:right;white-space:nowrap;vertical-align:middle;font-variant-numeric:tabular-nums;text-transform:none;letter-spacing:0;color:var(--stext)}
.sr thead th{font-size:12px;color:var(--sub);font-weight:600}.sr :is(th,td).sr-l{text-align:left}.sr tbody tr:last-child :is(th,td){border-bottom:0}.sr .sr-on :is(th,td){background:var(--tint)}.sr-panel footer{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;color:var(--sub);font-size:12px}
.sr footer nav{display:flex;gap:8px}.sr footer nav span{opacity:.5;cursor:default}.sr-cell{display:inline-block;padding:3px 8px;border-radius:7px}.sr-cell small{display:block;color:var(--sub);font-size:12px}.sr-mine{outline:2px solid var(--stext)}
#ai,.sr-qa{display:grid;gap:12px}#ai header{display:flex;flex-wrap:wrap;gap:12px;justify-content:space-between;align-items:center}#ai p{font-size:12px}#ai form{margin:0}.sr .sr-headline{font-size:17px!important;line-height:1.5;color:var(--stext);max-width:900px}
.sr-parts{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:16px 24px}.sr-parts p,.sr-qa p{font-size:14px!important;line-height:1.5;color:var(--stext);white-space:pre-line}.sr-parts h3{margin-bottom:4px}.sr-qa{gap:4px;border-top:1px solid var(--stroke);padding-top:12px}.sr-ask{display:flex;flex-wrap:wrap;gap:10px;align-items:end}.sr-ask label{flex:1 1 280px}
@media(max-width:980px){.sr-grid{grid-template-columns:minmax(0,1fr)}.sr-grid>*{grid-column:1/-1}}
"""
