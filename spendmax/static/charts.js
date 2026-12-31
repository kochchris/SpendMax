// Small charts drawn with plain DOM and SVG. Labels always go in as text.

function svg(tag, attrs = {}, children = []) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  node.append(...children);
  return node;
}

function shortMonth(month) {
  const [y, m] = month.split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString("en-US", { month: "short" });
}

// Round axis steps (1, 2 or 5 times a power of ten) that cover `max` in at most 4.
function axisTicks(max) {
  if (max <= 0) return [0, 1];
  const raw = max / 4;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].find((n) => n * power >= raw) * power;
  const count = Math.ceil(max / step);
  return Array.from({ length: count + 1 }, (_, i) => i * step);
}

function axisLabel(dollars, top) {
  if (top >= 10000) return `$${dollars / 1000}K`;
  return `$${dollars.toLocaleString("en-US")}`;
}

// Column with a rounded top and a square foot.
function columnPath(x, y, w, h) {
  const r = Math.min(4, h, w / 2);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

function dataTable(headers, rows) {
  return el("details", {}, [
    el("summary", { textContent: "Show as table" }),
    el("table", {}, [
      el("thead", {}, [el("tr", {}, headers.map((h, i) => el("th", { className: i ? "num" : "", textContent: h })))]),
      el("tbody", {}, rows.map((r) => el("tr", {}, r.map((v, i) => el("td", { className: i ? "num" : "", textContent: v }))))),
    ]),
  ]);
}

const FLOW_SERIES = [["income", "Income", "var(--series-1)"], ["spending", "Spending", "var(--series-2)"]];

// Income and spending side by side for each month. flow: [{month, income, spending}] in cents.
function cashFlowChart(flow) {
  const H = 200;
  // Height is reserved up front: drawing must not resize the box being observed.
  const plot = el("div", { className: "chart", style: `height:${H}px` });
  const tip = el("div", { className: "tip", hidden: true });
  const TOP = 8, BOTTOM = 24, LEFT = 52;

  function showTip(d, center, width) {
    tip.replaceChildren(el("div", { className: "muted", textContent: monthLabel(d.month) }),
      ...FLOW_SERIES.map(([key, name, color]) => el("div", {}, [
        el("i", { style: `background:${color}` }), el("b", { textContent: money(d[key]) }), el("span", { className: "muted", textContent: ` ${name}` })])));
    tip.hidden = false;
    tip.style.left = `${Math.max(0, Math.min(center - tip.offsetWidth / 2, width - tip.offsetWidth))}px`;
  }

  function draw() {
    const width = plot.clientWidth;
    if (!width) return;
    const ticks = axisTicks(Math.max(0, ...flow.flatMap((d) => [d.income, d.spending])) / 100);
    const top = ticks.at(-1);
    const y = (dollars) => TOP + (H - TOP - BOTTOM) * (1 - dollars / top);
    const root = svg("svg", { height: H, viewBox: `0 0 ${width} ${H}`, role: "group", "aria-label": "Income and spending by month" });
    for (const t of ticks) {
      root.append(svg("line", { x1: LEFT, x2: width, y1: y(t), y2: y(t), style: `stroke:var(${t ? "--grid" : "--axis"})` }),
        svg("text", { x: LEFT - 8, y: y(t) + 4, "text-anchor": "end" }, [axisLabel(t, top)]));
    }
    const band = (width - LEFT) / flow.length;
    const bar = Math.min(24, band * 0.28);
    flow.forEach((d, i) => {
      const center = LEFT + band * (i + 0.5);
      const hit = svg("rect", { class: "band", x: center - band / 2, y: 0, width: band, height: H - BOTTOM, rx: 6, tabindex: 0, role: "img",
        "aria-label": `${monthLabel(d.month)}: income ${money(d.income)}, spending ${money(d.spending)}` });
      for (const e of ["pointerenter", "focus"]) hit.addEventListener(e, () => showTip(d, center, width));
      for (const e of ["pointerleave", "blur"]) hit.addEventListener(e, () => { tip.hidden = true; });
      root.append(hit);
      FLOW_SERIES.forEach(([key, , color], s) => {
        const value = Math.max(0, d[key]) / 100;  // a month of net refunds has no bar; the table has the number
        if (value) root.append(svg("path", { d: columnPath(center + (s ? 1 : -1 - bar), y(value), bar, y(0) - y(value)), style: `fill:${color};pointer-events:none` }));
      });
      root.append(svg("text", { x: center, y: H - 6, "text-anchor": "middle" }, [shortMonth(d.month)]));
    });
    tip.hidden = true;
    plot.replaceChildren(root, tip);
  }

  let drawnWidth = 0;
  new ResizeObserver(() => requestAnimationFrame(() => {
    if (plot.clientWidth !== drawnWidth) { drawnWidth = plot.clientWidth; draw(); }
  })).observe(plot);
  return el("div", {}, [
    el("div", { className: "legend" }, FLOW_SERIES.map(([, name, color]) => el("span", {}, [el("i", { style: `background:${color}` }), name]))),
    plot,
    dataTable(["Month", "Income", "Spending"], flow.map((d) => [monthLabel(d.month), money(d.income), money(d.spending)])),
  ]);
}

// Balances over time, on one dollar axis. points: [{date, ...}], oldest first;
// series: [[key, name, color]], null where there's no value yet. Days are spaced
// by date, so a gap in the readings looks like a gap.
function balanceChart(points, series, label) {
  const H = 200, TOP = 8, BOTTOM = 24, LEFT = 52, RIGHT = 12;
  const plot = el("div", { className: "chart", style: `height:${H}px` });
  const tip = el("div", { className: "tip", hidden: true });
  const day = (iso) => Date.parse(iso) / 86400000;
  const first = day(points[0].date), last = points.at(-1), span = day(last.date) - first;
  const amount = (cents) => cents === null ? "none yet" : money(cents);
  const swatch = (color) => el("i", { style: `background:${color}` });

  function draw() {
    const width = plot.clientWidth;
    if (!width) return;
    const ticks = axisTicks(Math.max(0, ...points.flatMap((p) => series.map(([key]) => p[key] ?? 0))) / 100);
    const top = ticks.at(-1);
    const y = (cents) => TOP + (H - TOP - BOTTOM) * (1 - Math.max(0, cents) / 100 / top);
    const x = (p) => LEFT + RIGHT + (width - LEFT - 2 * RIGHT) * (span ? (day(p.date) - first) / span : 0.5);
    const dot = (p, key, color) => svg("circle", { cx: x(p), cy: y(p[key]), r: 4, style: `fill:${color};stroke:var(--surface);stroke-width:2;pointer-events:none` });
    const root = svg("svg", { height: H, viewBox: `0 0 ${width} ${H}`, role: "group", "aria-label": `${label} by day` });
    for (const t of ticks) {
      root.append(svg("line", { x1: LEFT, x2: width, y1: y(t * 100), y2: y(t * 100), style: `stroke:var(${t ? "--grid" : "--axis"})` }),
        svg("text", { x: LEFT - 8, y: y(t * 100) + 4, "text-anchor": "end" }, [axisLabel(t, top)]));
    }
    for (const [key, , color] of series) {
      const known = points.filter((p) => p[key] !== null);
      if (!known.length) continue;
      root.append(svg("polyline", { points: known.map((p) => `${x(p)},${y(p[key])}`).join(" "),
        style: `fill:none;stroke:${color};stroke-width:2;stroke-linejoin:round;stroke-linecap:round;pointer-events:none` }), dot(known.at(-1), key, color));
    }
    const markers = svg("g");
    points.forEach((p, i) => {  // each day answers for the space halfway to its neighbours
      const from = i ? (x(points[i - 1]) + x(p)) / 2 : LEFT;
      const to = i < points.length - 1 ? (x(p) + x(points[i + 1])) / 2 : width;
      const hit = svg("rect", { class: "band", x: from, y: 0, width: to - from, height: H - BOTTOM, tabindex: 0, role: "img",
        "aria-label": `${shortDate(p.date)}: ${series.map(([key, name]) => `${name} ${amount(p[key])}`).join(", ")}` });
      const show = () => {
        tip.replaceChildren(el("div", { className: "muted", textContent: shortDate(p.date) }), ...series.map(([key, name, color]) =>
          el("div", {}, [swatch(color), el("b", { textContent: amount(p[key]) }), el("span", { className: "muted", textContent: ` ${name}` })])));
        tip.hidden = false;
        tip.style.left = `${Math.max(0, Math.min(x(p) - tip.offsetWidth / 2, width - tip.offsetWidth))}px`;
        markers.replaceChildren(...series.filter(([key]) => p[key] !== null).map(([key, , color]) => dot(p, key, color)));
      };
      const hide = () => { tip.hidden = true; markers.replaceChildren(); };
      for (const e of ["pointerenter", "focus"]) hit.addEventListener(e, show);
      for (const e of ["pointerleave", "blur"]) hit.addEventListener(e, hide);
      root.append(hit);
    });
    root.append(markers);
    const ends = span ? [[points[0], "start"], [last, "end"]] : [[last, "middle"]];
    for (const [p, anchor] of ends) root.append(svg("text", { x: x(p), y: H - 6, "text-anchor": anchor }, [shortDate(p.date)]));
    tip.hidden = true;
    plot.replaceChildren(root, tip);
  }

  let drawnWidth = 0;
  new ResizeObserver(() => requestAnimationFrame(() => {
    if (plot.clientWidth !== drawnWidth) { drawnWidth = plot.clientWidth; draw(); }
  })).observe(plot);
  return el("div", {}, [
    ...(series.length > 1 ? [el("div", { className: "legend" }, series.map(([, name, color]) => el("span", {}, [swatch(color), name])))] : []),
    plot,
    dataTable(["Day", ...series.map(([, name]) => name)], points.toReversed().map((p) => [shortDate(p.date), ...series.map(([key]) => amount(p[key]))])),
  ]);
}

const TOTAL_SERIES = [["balance_cents", "Total", "var(--ink)"], ["cards_cents", "Cards", "var(--series-1)"], ["loans_cents", "Loans", "var(--series-2)"]];

// Round axis steps covering min..max, zero included.
function signedTicks(min, max) {
  const span = max - min || 1;
  const power = 10 ** Math.floor(Math.log10(span / 4));
  const step = [1, 2, 5, 10].find((n) => n * power >= span / 4) * power;
  const from = Math.floor(min / step), to = Math.ceil(max / step);
  return Array.from({ length: to - from + 1 }, (_, i) => (from + i) * step);
}

// Redraws when its width changes. draw(width) returns the SVG; the height is fixed up front.
function responsive(height, draw, extra = []) {
  const box = el("div", { className: "chart", style: `height:${height}px` });
  let drawn = 0;
  new ResizeObserver(() => requestAnimationFrame(() => {
    const width = box.clientWidth;
    if (width && width !== drawn) { drawn = width; box.replaceChildren(draw(width, box), ...extra); }
  })).observe(box);
  return box;
}

// One tab stop for the whole chart: hover, touch or the arrow keys pick a point.
function pickable(root, count, at, show) {
  let now = -1;
  const pick = (i) => { now = i; show(i); };
  const move = (e) => pick(Math.max(0, Math.min(count - 1, at(e.clientX - root.getBoundingClientRect().left, e.clientY - root.getBoundingClientRect().top))));
  root.setAttribute("tabindex", "0");
  root.addEventListener("pointermove", move);
  root.addEventListener("pointerdown", move);
  root.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") pick(-1); });
  root.addEventListener("focus", () => { if (now < 0 && root.matches(":focus-visible")) pick(0); });
  root.addEventListener("blur", () => pick(-1));
  root.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[e.key];
    if (step) { e.preventDefault(); pick(Math.max(0, Math.min(count - 1, now + step))); }
    if (e.key === "Escape") pick(-1);
  });
}

function placeTip(tip, x, width, lines) {
  tip.replaceChildren(...lines);
  tip.hidden = false;
  tip.style.left = `${Math.max(0, Math.min(x - tip.offsetWidth / 2, width - tip.offsetWidth))}px`;
}

const linePath = (at) => `M${at.map((p) => p.map((n) => n.toFixed(1)).join(",")).join("L")}`;

// --- the next 45 days, with the low point marked ---

function forecastChart(points, low) {
  const H = 232, TOP = 26, BOTTOM = 24, LEFT = 46, RIGHT = 10;
  const tip = el("div", { className: "tip", hidden: true, role: "status" });
  return responsive(H, (width) => {
    const cents = points.map((p) => p.balance_cents);
    const ticks = signedTicks(Math.min(0, ...cents) / 100, Math.max(0, ...cents) / 100);
    const min = ticks[0], max = ticks.at(-1), size = Math.max(Math.abs(min), max);
    const y = (c) => TOP + (H - TOP - BOTTOM) * (1 - (c / 100 - min) / (max - min));
    const x = (i) => LEFT + ((width - LEFT - RIGHT) * i) / (points.length - 1);
    const root = svg("svg", { height: H, viewBox: `0 0 ${width} ${H}`, role: "img",
      "aria-label": `Estimated cash for the next ${points.length - 1} days. Lowest: ${money(low.balance_cents)} on ${shortDate(low.date)}. Use the arrow keys to read each day.` });
    for (const t of ticks) root.append(svg("line", { x1: LEFT, x2: width - RIGHT, y1: y(t * 100), y2: y(t * 100), style: `stroke:var(${t ? "--grid" : "--axis"})` }),
      svg("text", { x: LEFT - 8, y: y(t * 100) + 4, "text-anchor": "end" }, [t < 0 ? `-${axisLabel(-t, size)}` : axisLabel(t, size)]));
    const at = cents.map((c, i) => [x(i), y(c)]);
    root.append(svg("path", { d: `${linePath(at)}V${y(0)}H${LEFT}Z`, class: "wash" }), svg("path", { d: linePath(at), class: "trend draw", pathLength: 1 }));
    for (let i = 0; i < points.length; i += width > 520 ? 7 : 14) {
      root.append(svg("text", { x: x(i), y: H - 6, "text-anchor": i ? "middle" : "start" }, [shortDate(points[i].date)]));
    }
    const l = points.findIndex((p) => p.date === low.date), cx = x(l), side = cx > width * .72 ? "end" : cx < width * .3 ? "start" : "middle";
    root.append(svg("circle", { cx, cy: y(low.balance_cents), r: 6, class: "low" }),
      svg("text", { x: cx, y: y(low.balance_cents) + (y(low.balance_cents) + 30 > H - BOTTOM ? -14 : 24), "text-anchor": side, class: "callout" }, [`Low ${money(low.balance_cents)} · ${shortDate(low.date)}`]));
    const cross = svg("g");
    root.append(cross);
    pickable(root, points.length, (px) => Math.round(((px - LEFT) / (width - LEFT - RIGHT)) * (points.length - 1)), (i) => {
      cross.replaceChildren();
      if (i < 0) { tip.hidden = true; return; }
      cross.append(svg("line", { x1: x(i), x2: x(i), y1: TOP, y2: H - BOTTOM, style: "stroke:var(--axis)" }), svg("circle", { cx: x(i), cy: y(cents[i]), r: 4.5, class: "dot" }));
      placeTip(tip, x(i), width, [el("div", { className: "muted", textContent: shortDate(points[i].date) }), el("b", { textContent: money(cents[i]) })]);
    });
    return root;
  }, [tip]);
}

// --- a small trend with no axes; the number beside it says the rest ---

function sparkline(points, label) {
  const H = 44, values = points.map((p) => p.balance_cents), min = Math.min(...values), span = Math.max(...values) - min || 1;
  const day = (p) => Date.parse(p.date) / 86400000, first = day(points[0]), days = day(points.at(-1)) - first || 1;
  return responsive(H, (width) => {
    const at = points.map((p) => [4 + ((width - 10) * (day(p) - first)) / days, 5 + (H - 10) * (1 - (p.balance_cents - min) / span)]);
    const [x, y] = at.at(-1);
    return svg("svg", { height: H, viewBox: `0 0 ${width} ${H}`, role: "img", "aria-label": label }, [
      ...(at.length > 1 ? [svg("path", { d: `${linePath(at)}V${H}H4Z`, class: "wash" }), svg("path", { d: linePath(at), class: "trend draw", pathLength: 1 })] : []),
      svg("circle", { cx: x, cy: y, r: 4, class: "dot" })]);
  });
}

// --- spending: this month's bars, last month's total as a tick on each ---

function spendingChart(rows, before, names) {
  const LIMIT = 8, shown = rows.length > LIMIT + 1 ? rows.slice(0, LIMIT) : rows, rest = rows.slice(shown.length);
  const old = before && new Map(before.map((c) => [c.name, c.cents]));
  const sum = (list) => list.reduce((n, r) => n + r, 0);
  const all = shown.map((r) => ({ ...r, was: old && (old.get(r.name) ?? 0) }));
  if (rest.length) all.push({ name: `${rest.length} others`, cents: sum(rest.map((r) => r.cents)), was: old && sum(rest.map((r) => old.get(r.name) ?? 0)) });
  const ROW = 32, TOP = 4, AXIS = 22, H = TOP + ROW * all.length + AXIS;
  const tip = el("div", { className: "tip", hidden: true, role: "status" });
  const plot = responsive(H, (width) => {
    const LEFT = 112, RIGHT = 70, base = TOP + ROW * all.length;
    const ticks = axisTicks(Math.max(...all.flatMap((r) => [r.cents, r.was ?? 0])) / 100), top = ticks.at(-1);
    const x = (cents) => LEFT + ((width - LEFT - RIGHT) * cents) / 100 / top;
    const root = svg("svg", { height: H, viewBox: `0 0 ${width} ${H}`, role: "img", "aria-label": `Spending by category, ${names[0]}. The biggest is ${all[0].name}, ${money(all[0].cents)}. Use the arrow keys to read each one, or show the table.` });
    const every = width < 420 && ticks.length > 3 ? 2 : 1;
    ticks.forEach((t, i) => {
      if (i % every) return;
      root.append(svg("line", { x1: x(t * 100), x2: x(t * 100), y1: TOP, y2: base, style: `stroke:var(${t ? "--grid" : "--axis"})` }),
        svg("text", { x: x(t * 100), y: H - 5, "text-anchor": "middle" }, [axisLabel(t, top)]));
    });
    const bands = all.map((r, i) => {
      const y = TOP + ROW * i, mid = y + ROW / 2, w = Math.max(2, x(r.cents) - LEFT), c = Math.min(4, w);
      const band = svg("rect", { class: "row-band", x: 0, y, width, height: ROW, rx: 8 });
      root.append(band, svg("text", { x: 4, y: mid + 4, class: "name" }, [r.name]),
        svg("path", { class: "col", d: `M${LEFT},${mid - 7}h${w - c}q${c},0 ${c},${c}v${14 - 2 * c}q0,${c} ${-c},${c}h${c - w}Z` }),
        svg("text", { x: width - 4, y: mid + 4, "text-anchor": "end", class: "amount" }, [money(r.cents)]));
      if (r.was) root.append(svg("line", { class: "was", x1: x(r.was), x2: x(r.was), y1: mid - 11, y2: mid + 11 }));
      return band;
    });
    pickable(root, all.length, (_, py) => Math.floor((py - TOP) / ROW), (i) => {
      bands.forEach((b, n) => b.classList.toggle("on", n === i));
      if (i < 0) { tip.hidden = true; return; }
      const r = all[i], diff = r.cents - (r.was ?? 0);
      placeTip(tip, width / 2, width, [el("div", { className: "muted", textContent: r.name }), el("div", {}, [el("b", { textContent: money(r.cents) }), ` ${names[0]}`]),
        ...(old ? [el("div", {}, [el("b", { textContent: money(r.was) }), ` ${names[1]}, whole month`]), el("div", { className: "muted", textContent: diff ? `${money(Math.abs(diff))} ${diff > 0 ? "more" : "less"}` : "The same" })] : [])]);
      tip.style.top = `${i < all.length / 2 ? TOP + ROW * (i + 1) + 4 : TOP + ROW * i - tip.offsetHeight - 4}px`;
    });
    return root;
  }, [tip]);
  return el("div", {}, [
    ...(old ? [el("div", { className: "legend" }, [el("span", {}, [el("i", { className: "key-bar" }), names[0]]), el("span", {}, [el("i", { className: "key-was" }), `${names[1]}, whole month`])])] : []),
    plot, dataTable(["Category", names[0], ...(old ? [names[1]] : [])], rows.map((r) => [r.name, money(r.cents), ...(old ? [money(old.get(r.name) ?? 0)] : [])]))]);
}

function meter(fraction, { over = false, label = "" } = {}) {
  const pct = Math.round(100 * Math.max(0, Math.min(1, fraction)));
  const node = el("div", { className: over ? "meter over" : "meter" }, [el("div", { style: `width:${pct}%` })]);
  node.setAttribute("role", "img");
  node.setAttribute("aria-label", label || `${pct}%`);
  return node;
}
