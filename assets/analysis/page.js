(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const data = JSON.parse($("analysis-data").textContent);
  const form = document.querySelector("form");
  const prompt = form.elements.question;
  const sessions = form.elements.window;
  const submitted = prompt.defaultValue;
  function syncNotice() {
    $("changed").hidden = !data.complete ||
      (prompt.value.trim() === submitted.trim() && Number(sessions.value) === data.window);
  }
  prompt.addEventListener("input", syncNotice);
  sessions.addEventListener("change", syncNotice);
  const presets = {
    double: "Which BUY stocks traded above 2× their prior average volume? Rank them by relative volume.",
    price: "Compare price changes over the selected window for the five BUY stocks with the highest signal-day volume.",
    missing: "Which BUY stocks lack enough data to calculate relative volume? Explain what is missing."
  };
  function element(tag, text, kind) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (kind) el.className = kind;
    return el;
  }
  function button(text, action, kind = "link") {
    const control = element("button", text, kind);
    control.type = "button";
    control.onclick = action;
    return control;
  }
  let timer;
  function notify(text) {
    $("toast").textContent = text;
    clearTimeout(timer);
    timer = setTimeout(() => $("toast").textContent = "", 3500);
  }
  document.querySelectorAll("svg").forEach(icon => {
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("aria-hidden", "true");
  });
  for (let n = 5; n <= 60; ++n) {
    sessions.add(new Option("Previous " + n + " sessions", n, n === data.window, n === data.window));
  }
  $("resize").onclick = () => {
    const open = prompt.classList.toggle("expanded");
    $("resize").setAttribute("aria-expanded", String(open));
    $("resize").setAttribute("aria-label", open ? "Collapse prompt" : "Expand prompt");
    $("resize").querySelector("use").setAttribute("href", open ? "#shrink" : "#expand");
    prompt.focus();
  };
  prompt.onkeydown = event => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      form.requestSubmit();
    }
  };
  form.onsubmit = () => {
    form.querySelector(".primary").disabled = true;
    $("notice").textContent = "Starting analysis…";
  };
  window.addEventListener("pageshow", () => form.querySelector(".primary").disabled = data.running);
  function useQuestion(text, n) {
    $("contents").closest("dialog").close();
    prompt.value = text;
    if (n) sessions.value = n;
    syncNotice();
    prompt.focus();
  }
  document.querySelectorAll("[data-prompt]").forEach(el => {
    el.onclick = () => useQuestion(presets[el.dataset.prompt]);
  });

  // Saved prompts belong to this browser. The answer history belongs to the run.
  const modal = document.querySelector("dialog");
  const contents = $("contents");
  $("dismiss").onclick = () => modal.close();
  function show(title) {
    $("modalTitle").textContent = title;
    contents.replaceChildren();
    if (!modal.open) modal.showModal();
  }
  $("privacy").onclick = () => {
    show("Data & privacy");
    [
      "Submitting a question sends it to OpenAI with BUY symbols, historical daily bars and calculated metrics. Leave the prompt blank for calculations only.",
      "Massive supplies historical daily prices and volume. This analysis excludes live quotes, news and fundamentals.",
      "Relative volume divides signal-day volume by the prior session average, excluding the signal day. Only the latest BUY signal per symbol is used. Incomplete histories and zero averages are excluded from ranking.",
      "Recent questions and answers are kept with this run. Saved prompts are stored in this browser."
    ].forEach(line => contents.append(element("p", line)));
  };
  const storageKey = "signaldesk.analysis.prompts.v1";
  function savedPrompts() {
    show("Saved prompts");
    let list;
    try {
      list = JSON.parse(localStorage.getItem(storageKey) || "[]");
      if (!Array.isArray(list)) throw new Error();
    } catch {
      contents.append(element("p", "Saved prompts are unavailable in this browser."));
      return;
    }
    function update(items) {
      try {
        localStorage.setItem(storageKey, JSON.stringify(items));
        savedPrompts();
      } catch {
        contents.prepend(element("p", "Could not save changes. Check browser storage."));
      }
    }
    const text = prompt.value.trim();
    const current = {question:text, window:Number(sessions.value)};
    const save = button("Save current prompt", () => update([current, ...list]), "outline");
    const exists = list.some(item => item.question === text && item.window === current.window);
    save.disabled = !text || exists;
    if (exists) save.textContent = "Current prompt saved";
    contents.append(save);
    if (!text) contents.append(element("p", "Enter a question to save it with your session window."));
    list.forEach((item, i) => {
      const row = entry(item);
      row.append(button("Remove", () => update(list.filter((_, j) => j !== i))));
    });
  }
  function entry(item) {
    const row = element("div", null, "entry");
    row.append(element("strong", item.question || "Volume comparison"));
    const stamp = item.created ? " · " + new Date(item.created).toLocaleString() : "";
    row.append(element("small", item.window + " sessions" + stamp));
    if (item.answer) row.append(element("p", item.answer));
    if (!data.running) row.append(button("Use prompt", () => useQuestion(item.question || "", item.window)));
    contents.append(row);
    return row;
  }
  $("saved").onclick = savedPrompts;
  $("history").onclick = () => {
    show("History for this run");
    if (!data.history.length) contents.append(element("p", "No completed analyses yet."));
    data.history.forEach(entry);
  };

  $("intro").hidden = data.running || data.complete;
  if (!data.complete) return;
  $("output").hidden = false;
  const rows = data.rows;
  const ranked = rows.filter(r => r.relative_volume != null);
  const missing = rows.filter(r => r.relative_volume == null);
  const above = ranked.filter(r => r.relative_volume > 1);
  const number = value => value == null ? "—" : value.toLocaleString("en-US", {
    minimumFractionDigits:2, maximumFractionDigits:2
  });
  const date = iso => new Date(iso + "T00:00:00Z").toLocaleDateString("en-US", {
    month:"short", day:"numeric", year:"numeric", timeZone:"UTC"
  });
  const answer = $("answer");
  if (data.answer) {
    // Responses are plain text. Emphasize volume multiples without parsing HTML.
    data.answer.split(/(\b\d+(?:[.,]\d+)*[×x](?!\w))/i).forEach((part, i) => {
      answer.append(i % 2 ? element("b", part, "positive") : part);
    });
    answer.classList.add("short");
    function measure() {
      if (answer.classList.contains("short")) $("more").hidden = answer.scrollHeight <= answer.clientHeight + 1;
    }
    $("more").onclick = () => {
      $("more").textContent = answer.classList.toggle("short") ? "Read full answer" : "Show less";
    };
    window.addEventListener("resize", measure);
    measure();
  } else {
    $("summaryLabel").textContent = "Volume summary";
    if (!rows.length) answer.append("No BUY signals were found in this run.");
    else {
      answer.append(element("strong", above.length + " of " + rows.length),
        " BUY stocks traded above their " + data.window + "-session average.");
      if (ranked.length) answer.append(" ", element("strong", ranked[0].symbol), " led at ",
        element("b", number(ranked[0].relative_volume) + "×", "positive"), ".");
    }
  }
  $("copyAnswer").onclick = async () => {
    try {
      await navigator.clipboard.writeText(answer.textContent);
      notify("Summary copied");
    } catch {
      answer.classList.remove("short");
      $("more").hidden = true;
      window.getSelection().selectAllChildren(answer);
      notify("Summary selected. Press Ctrl+C or ⌘C to copy.");
    }
  };

  const price = rows.filter(row => row.volume != null).sort((a,b) => b.volume - a.volume).slice(0,5);
  const bySymbol = new Map(rows.map(row => [row.symbol, row]));
  const selected = data.symbols.map(symbol => bySymbol.get(symbol)).filter(Boolean);
  const groups = {
    selected: [selected, "AI selection (" + selected.length + ")"],
    top: [ranked.slice(0,5), "Top " + Math.min(5, ranked.length) + " by relative volume"],
    double: [ranked.filter(r => r.relative_volume > 2), "Volume above 2×"],
    price: [price, "Highest volume · price changes"],
    missing: [missing, "Missing or undefined relative volume"],
    all: [rows, "All BUY stocks (" + rows.length + ")"]
  };
  const preset = Object.keys(presets).find(key => presets[key] === submitted);
  const initial = preset || (data.view === "selected" || data.view === "all" ? data.view :
    ranked.length ? "top" : "all");
  let group, visible, sort, direction, chart = false;
  function select(next) {
    group = next;
    visible = [...groups[next][0]];
    sort = next === "selected" ? null : next === "price" ? "volume" : "relative_volume";
    direction = -1;
    render();
  }
  $("gaps").textContent = "Review missing or undefined volume (" + missing.length + ")";
  $("gaps").onclick = () => select("missing");
  $("toggle").onclick = () => select(group === "all" ? initial : "all");
  $("showTable").onclick = () => { chart = false; render(); };
  $("showChart").onclick = () => { chart = true; render(); };
  const labels = {symbol:"Stock", date:"Signal date", volume:"Volume", average:"Prior average",
    close:"Close", average_close:"Avg. close", period_price_change_percent:"Price change", relative_volume:"Relative volume"};
  function changeSort(key) {
    direction = key === sort ? -direction : (key === "symbol" ? 1 : -1);
    sort = key;
    visible.sort((a,b) => {
      const x = a[key], y = b[key];
      if (x == null || y == null) return Number(x == null) - Number(y == null);
      return direction * (typeof x === "number" ? x - y : x.localeCompare(y));
    });
    render();
    document.querySelector('th[aria-sort] button').focus();
  }
  function metric(row, max) {
    const value = row.relative_volume;
    const box = element("div", null, value > 1 ? "metric positive" : "metric");
    const track = element("span", null, "track");
    const bar = element("i");
    bar.style.width = (max ? 100 * value / max : 0) + "%";
    track.append(bar);
    box.append(track, element("b", value == null ? "—" : number(value) + "×"));
    return box;
  }
  function render() {
    const keys = data.prices || initial === "price" ? Object.keys(labels) :
      ["symbol", "date", "volume", "average", "relative_volume"];
    const max = Math.max(0, ...visible.map(row => row.relative_volume || 0));
    $("heading").textContent = groups[group][1];
    $("showTable").setAttribute("aria-pressed", String(!chart));
    $("showChart").setAttribute("aria-pressed", String(chart));
    $("chart").hidden = !chart || !visible.length;
    $("chart").replaceChildren(element("strong", "Relative volume vs. prior average"));
    document.querySelector(".scroll").hidden = chart || !visible.length;
    $("empty").hidden = !!visible.length;
    $("empty").textContent = group === "missing" ? "All BUY stocks have relative volume data." : "No matching BUY stocks.";
    $("export").disabled = !visible.length;
    $("note").textContent = "Prior " + data.window + "-session average excludes the signal day.";
    $("toggle").hidden = (initial === "all" && group === "all") || !rows.length;
    $("gaps").hidden = !missing.length || group === "missing";
    $("toggle").textContent = group === "all" ? "Back to results" : "View all " + rows.length + " stocks";
    const header = element("tr");
    document.querySelector("thead").replaceChildren(header);
    for (const key of keys) {
      const th = element("th", null, key === "relative_volume" ? "relative" : "");
      th.scope = "col";
      if (key === sort) th.setAttribute("aria-sort", direction > 0 ? "ascending" : "descending");
      const mark = sort !== key ? "" : direction > 0 ? " ↑" : " ↓";
      th.append(button(labels[key] + mark, () => changeSort(key), ""));
      header.append(th);
    }
    const body = document.querySelector("tbody");
    body.replaceChildren();
    for (const row of visible) {
      const symbol = element("strong", row.symbol);
      if (chart) {
        const line = element("div", null, "plot");
        line.append(symbol, metric(row, max));
        $("chart").append(line);
        if (row.relative_volume == null) $("chart").append(element("small", row.note));
        continue;
      }
      const tr = element("tr");
      const stock = element("td");
      stock.append(symbol);
      if (row.relative_volume == null) stock.append(element("small", row.note));
      tr.append(stock, element("td", date(row.date)));
      for (const key of keys.slice(2,-1)) {
        const cell = element("td", number(row[key]) + (key === "period_price_change_percent" && row[key] != null ? "%" : ""));
        cell.dataset.label = labels[key];
        tr.append(cell);
      }
      const relative = element("td", null, "relative");
      relative.append(metric(row, max));
      tr.append(relative);
      body.append(tr);
    }
  }
  $("export").onclick = () => {
    const columns = {...labels, sessions:"Sessions", note:"Data status"};
    const escape = value => {
      const str = String(value ?? "");
      const safe = typeof value === "string" && /^\s*[=+\-@]/.test(str) ? "'" + str : str;
      return '"' + safe.replaceAll('"', '""') + '"';
    };
    const lines = [Object.values(columns).join(","), ...visible.map(row =>
      Object.keys(columns).map(key => escape(row[key])).join(","))];
    const url = URL.createObjectURL(new Blob([lines.join("\r\n")], {type:"text/csv;charset=utf-8"}));
    const link = element("a");
    link.href = url;
    link.download = form.elements.rid.value + "-" + data.window + "-sessions-" + group + ".csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  select(initial);
})();
