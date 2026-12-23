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

// Ranked horizontal bars, every value labelled. rows: [{name, cents}], largest first.
function rankedBars(rows, limit = 7) {
  const shown = rows.length > limit + 1 ? rows.slice(0, limit) : rows;
  const rest = rows.slice(shown.length);
  const all = rest.length ? [...shown, { name: `${rest.length} others`, cents: rest.reduce((n, r) => n + r.cents, 0) }] : shown;
  const max = Math.max(...all.map((r) => r.cents));
  const box = el("div", { className: "bars" });
  for (const r of all) {
    // 70% leaves room for the amount beside the longest bar.
    box.append(el("span", { textContent: r.name }), el("div", { className: "bar" }, [
      el("div", { className: "fill", style: `width:${(70 * r.cents) / max}%` }), el("span", { className: "amount", textContent: money(r.cents) })]));
  }
  return rest.length ? el("div", {}, [box, dataTable(["Category", "Spent"], rows.map((r) => [r.name, money(r.cents)]))]) : box;
}

function meter(fraction, { over = false, label = "" } = {}) {
  const pct = Math.round(100 * Math.max(0, Math.min(1, fraction)));
  const node = el("div", { className: over ? "meter over" : "meter" }, [el("div", { style: `width:${pct}%` })]);
  node.setAttribute("role", "img");
  node.setAttribute("aria-label", label || `${pct}%`);
  return node;
}
