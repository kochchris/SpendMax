// The balance history box, shared by the Cards and Debt pages. Needs charts.js.

let shownDebt = "";  // what the chart shows: "" = the total, or one card or loan

function renderHistory(h) {
  const box = document.getElementById("history");
  if (!h.starts) { box.replaceChildren(); return; }
  const debts = new Map([...h.cards.map((c) => [`card-${c.card_id}`, c]), ...h.loans.map((l) => [`loan-${l.account_id}`, l])]);
  const group = (label, prefix) => {
    const options = [...debts].filter(([key]) => key.startsWith(prefix)).map(([value, d]) => el("option", { value, textContent: d.name }));
    return options.length ? [el("optgroup", { label }, options)] : [];
  };
  const pick = el("select", { ariaLabel: "What to show" }, [
    el("option", { value: "", textContent: "Total debt" }), ...group("Cards", "card-"), ...group("Loans", "loan-")]);
  const chart = el("div");
  const draw = () => {
    shownDebt = pick.value;
    const one = debts.get(shownDebt);
    const points = one ? one.points : h.total;
    const series = one ? [["balance_cents", "Balance", "var(--series-1)"]] : TOTAL_SERIES;
    chart.replaceChildren(points.length ? balanceChart(points, series, one ? one.name : "Total debt")
      : el("p", { className: "muted", textContent: `No balances saved in the last ${h.days} days.` }));
  };
  pick.value = debts.has(shownDebt) ? shownDebt : "";
  pick.onchange = draw;
  draw();
  box.replaceChildren(el("div", { className: "card" }, [
    el("div", { className: "toolbar" }, [el("h2", { textContent: "Balance history" }), el("span", { className: "grow" }), pick]),
    chart, el("p", { className: "muted", style: "margin-bottom:0", textContent: historyCaption(h) }),
  ]));
}

// "The total is 10 cards + 1 loan. Not included: ..."
function historyCaption(h) {
  const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const last = h.total.at(-1);
  const parts = [`History starts ${longDate(h.starts)}.`];
  if (last) parts.push(`The total is ${count(last.cards, "card")} + ${count(last.loans, "loan")}.`);
  const { cards, loans } = h.not_counted;
  if (cards.length) parts.push(`Not included until a balance is entered or refreshed: ${cards.join(", ")}.`);
  if (loans.length) parts.push(`Not included until the next sync: ${loans.join(", ")}.`);
  return parts.join(" ");
}

function longDate(iso) { return `${shortDate(iso)}, ${iso.slice(0, 4)}`; }

async function loadHistory() {
  try { renderHistory(await api("/api/history?days=90")); }
  catch (e) { toast(e.message, true); }
}
