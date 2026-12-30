const content = document.getElementById("content");

const section = (title, children) => el("section", { className: "card" }, [el("h2", { textContent: title }), ...children]);
const sub = (text, className = "sub") => el("div", { className, textContent: text });

function hero(f) {
  if (!f.low) {
    return el("section", { className: "card hero" }, [el("div", { className: "label", textContent: `Lowest point in the next ${f.days} days` }),
      el("div", { className: "value", textContent: "—" }),
      el("div", { className: "muted", textContent: f.start.accounts.length ? "Sync to get your cash balance" : "Choose which accounts count as cash, in the Overview's Settings" })]);
  }
  const low = f.low.balance_cents;
  return el("section", { className: "card hero" }, [
    el("div", { className: "label", textContent: `Lowest point in the next ${f.days} days, estimated` }),
    el("div", { className: `value ${low < 0 ? "neg" : ""}`, textContent: money(low) }),
    el("div", { className: "muted", textContent: `on ${shortDate(f.low.date)}${low < 0 ? ". Cash wouldn't cover every bill listed" : ""}` }),
    sub(`${money(f.start.cents)} cash − ${money(f.bills_cents)} in bills + ${money(f.income_cents)} expected income through ${shortDate(f.end)}`)]);
}

function assumptions(f) {
  const { income: i } = f;
  const lines = [
    "This is an estimate, not a promise. Everyday spending isn't in it, so real cash will likely be lower.",
    ...(f.start.as_of ? [`Starts from ${f.start.accounts.join(" + ")}, as of ${shortDate(f.start.as_of)}.`] : []),
    "Every bill you list is paid in full on its due date, statement and adjusted balances too, and repeats next month at the same amount.",
    "If you list both a card's minimum and its statement, both are counted.",
    f.knows_paid ? "Bills already marked paid are left out. A bill past its due date isn't included." : "It can't tell which bills you've already paid, so one paid early is counted again.",
    i.delivery_weekly_cents || i.paycheck_cents ? "Income is what you typed below, counted from the day after it arrives. Delivery lands on Sundays, starting next week."
      : "No income is included, so this is the worst case for the bills you list.",
  ];
  return section("What this assumes", [el("ul", { style: "margin:0;padding-left:1.2rem" }, lines.map((t) => el("li", { textContent: t })))]);
}

function eventTable(f) {
  if (!f.events.length) return el("p", { className: "muted", textContent: f.has_bills ? `Nothing is due in the next ${f.days} days.` : "No bills listed yet. Add them on the Overview." });
  const after = new Map(f.points.map((p) => [p.date, p.balance_cents]));
  return el("table", { className: "compact" }, [
    el("thead", {}, [el("tr", {}, [["Day", ""], ["What", ""], ["Amount", "num"], ["Cash after bills", "num"]].map(([textContent, className]) => el("th", { textContent, className })))]),
    el("tbody", {}, f.events.map((e, n) => el("tr", {}, [
      el("td", { className: "nowrap muted", textContent: shortDate(e.date) }), el("td", { textContent: e.name }),
      el("td", { className: `num ${e.amount_cents > 0 ? "pos" : ""}`, textContent: money(e.amount_cents, { sign: true }) }),
      // once per day, on its last row
      el("td", { className: `num ${after.get(e.date) < 0 ? "neg" : ""}`, textContent: f.events[n + 1]?.date !== e.date && after.has(e.date) ? money(after.get(e.date)) : "" })])))]);
}

function incomeForm(i) {
  const amount = (cents) => el("input", { className: "money", inputMode: "decimal", placeholder: "0.00", value: moneyInput(cents) });
  const delivery = amount(i.delivery_weekly_cents), paycheck = amount(i.paycheck_cents);
  const date = el("input", { type: "date", value: i.paycheck_date || "" });
  const every = el("select", {}, [[14, "every 2 weeks"], [7, "every week"]].map(([value, textContent]) => el("option", { value: String(value), textContent })));
  every.value = String(i.paycheck_every_days);
  const row = (label, ...inputs) => el("label", { className: "row", style: "margin-bottom:.6rem" }, [el("span", { className: "grow", textContent: label }), ...inputs]);
  const form = el("form", {}, [row("Delivery, each week", "$", delivery), row("Paycheck", "$", paycheck), row("Next payday", date), row("How often", every),
    el("button", { className: "primary", textContent: "Save" })]);
  form.onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/forecast-income", { method: "PUT", body: { delivery_weekly: delivery.value, paycheck: paycheck.value,
        paycheck_date: date.value || null, paycheck_every_days: Number(every.value) } });
      toast("Saved");
      load();
    } catch (err) { toast(err.message, true); }
  };
  return el("div", { className: "mac-only" }, [section("Income you expect", [
    el("p", { className: "muted", textContent: "Leave these at $0 to see bills only. Use amounts you're sure of." }), form])]);
}

async function load() {
  try {
    const f = await api("/api/forecast");
    content.replaceChildren(hero(f),
      ...(f.points.length ? [section("Estimated cash by day", [runningBalanceChart(f.points, f.low)])] : []),
      el("div", { className: "grid" }, [el("div", {}, [section("What's coming", [eventTable(f)])]), el("div", {}, [assumptions(f), incomeForm(f.income)])]));
  } catch (e) { toast(e.message, true); }
}

document.addEventListener("DOMContentLoaded", load);
