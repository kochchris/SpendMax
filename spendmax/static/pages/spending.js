let month = currentMonthParam();
let loadId = 0;  // only the newest load may draw

async function load() {
  const id = ++loadId;
  setMonthParam(month);
  document.getElementById("switcher").replaceChildren(monthSwitcher(month, (m) => { month = m; load(); }));
  try {
    const [r, cats, items] = await Promise.all([api(`/api/spending/${month}`), api("/api/categories"), api("/api/items")]);
    if (id !== loadId) return;
    document.getElementById("setup").replaceChildren(...setupNotices(cats.categories, items.items, load), ...syncProblemNotices(items.items));
    render(r);
  } catch (e) { if (id === loadId) toast(e.message, true); }
}

function render(r) {
  const now = r.cash_flow.at(-1);
  const stat = (label, cents, note, cls = "") => el("div", { className: "stat" }, [
    el("div", { className: "label", textContent: label }), el("div", { className: `value ${cls}`, textContent: money(cents) }),
    el("div", { className: "note", textContent: note })]);
  document.getElementById("content").replaceChildren(
    ...(r.uncategorized.count ? [uncategorizedNotice(r.uncategorized, month)] : []),
    el("div", { className: "stats" }, [
      stat("Income", now.income, "without transfers"),
      stat("Spending", now.spending, "after refunds, without transfers"),
      stat("Left over", now.income - now.spending, "income minus spending", now.income < now.spending ? "neg" : ""),
    ]),
    el("section", { className: "card" }, [el("h2", { textContent: "Income and spending" }), cashFlowChart(r.cash_flow)]),
    el("div", { className: "panel" }, [categoryTable(r.categories)]),
  );
}

function categoryTable(rows) {
  const head = ["Category", "This month", "Last month", "Change"];
  const body = el("tbody");
  const groups = Map.groupBy(rows, (c) => c.group_name || "Ungrouped");
  for (const name of [...groups.keys()].sort()) {
    body.append(el("tr", { className: "group" }, [el("td", { colSpan: 4, textContent: name })]));
    for (const c of groups.get(name)) body.append(el("tr", {}, [
      el("td", { textContent: c.name }), el("td", { className: "num", textContent: money(c.cents) }),
      el("td", { className: "num muted", textContent: money(c.last_cents) }),
      el("td", { className: "num muted", textContent: money(c.cents - c.last_cents, { sign: true }) })]));
  }
  if (!rows.length) body.append(el("tr", {}, [el("td", { colSpan: 4, className: "muted", textContent: "No categorized spending this month or last." })]));
  return el("table", {}, [el("thead", {}, [el("tr", {}, head.map((h, i) => el("th", { className: i ? "num" : "", textContent: h })))]), body]);
}

document.getElementById("sync").addEventListener("click", async (e) => { await syncNow(e.target); load(); });
document.addEventListener("DOMContentLoaded", load);
