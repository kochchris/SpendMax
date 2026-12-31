let month = currentMonthParam();
let loadId = 0;  // only the newest load may draw
let cards = [];
let shown = false;
const open = { bills: false, taxes: false, taxPayments: false };  // which editors stay open when the page redraws
const content = document.getElementById("content");

async function load() {
  const id = ++loadId;
  setMonthParam(month);
  content.classList.add("busy");
  try {
    // The charts are extras: if one doesn't load, the rest of the page still shows.
    const extra = (path) => api(path).catch(() => null);
    const [o, cats, items, c, forecast, history, before] = await Promise.all([api(`/api/overview/${month}`), api("/api/categories"), api("/api/items"), api("/api/cards"),
      extra("/api/forecast"), extra("/api/history?days=90"), extra(`/api/overview/${shiftMonth(month, -1)}`)]);
    if (id !== loadId) return;
    cards = c.cards;
    document.getElementById("setup").replaceChildren(...setupNotices(cats.categories, items.items, load), ...syncProblemNotices(items.items));
    render(o, { forecast, history, before });
    if (!shown && location.hash === "#bills") document.getElementById("bills").scrollIntoView();  // it wasn't there when the page opened
    shown = true;
  } catch (e) { if (id === loadId) toast(e.message, true); }
  finally { if (id === loadId) content.classList.remove("busy"); }
}

// Save something, then redraw. On an error the page keeps what you typed.
async function save(path, method, body) {
  try { await api(path, { method, body }); await load(); }
  catch (e) { toast(e.message, true); }
}

function card(title, children, extra = []) {
  return el("section", { className: "card" }, [
    el("div", { className: "toolbar" }, [el("h2", { textContent: title }), el("span", { className: "grow" }), ...extra]),
    ...children,
  ]);
}

const sub = (textContent, className = "sub") => el("div", { className, textContent });
const empty = (text) => el("p", { className: "muted", textContent: text });

function editor(key, title, children) {
  const box = el("details", { open: open[key] }, [el("summary", { textContent: title }), ...children]);
  box.addEventListener("toggle", () => { open[key] = box.open; });
  return box;
}

function render(o, { forecast, history, before }) {
  content.replaceChildren(
    el("div", { className: "lead" }, [heroCard(o), forecastCard(forecast)]),  // first, so it's there on a phone without scrolling
    ...(o.uncategorized.count ? [uncategorizedNotice(o.uncategorized, month)] : []),
    el("div", { className: "stats" }, [cashTile(o.cash), bufferTile(o.buffer), deliveryTile(o.delivery), debtTile(history)]),
    el("div", { className: "grid" }, [
      el("div", {}, [dueCard(o)]),
      el("div", {}, [card("Spending by category",
        [o.categories.length ? spendingChart(o.categories, before?.categories, [shortMonth(month), shortMonth(shiftMonth(month, -1))]) : empty("No categorized spending this month."),
          el("p", { style: "margin-bottom:0" }, [el("a", { href: `/spending?month=${month}`, textContent: "Compare with last month →" })])],
        [monthSwitcher(month, (m) => { month = m; load(); })]),
      taxCard(o.taxes)]),
    ]),
  );
}

// --- am I okay for the next two weeks? ---

function heroCard(o) {
  const cents = o.safe_to_spend_cents;
  const { days, must_pay_cents, balances_cents, past_due_cents, past_due } = o.due;
  let why = `${money(o.cash.cents ?? 0)} cash − ${money(must_pay_cents)} in must-pay bills${o.due.bills.some((b) => b.payment) ? " not yet paid" : ""}`;
  if (cents === null) why = o.cash.accounts.length ? "Sync to get your cash balance" : "Choose which accounts count as cash under Settings";
  else if (!o.bills.length) why = "This is all your cash: no bills are listed yet";
  const label = el("div", { className: "label", textContent: `Safe to spend for the next ${days} days` });
  if (cents === null || !o.bills.length) {
    return el("section", { className: "card hero" }, [el("div", {}, [label,
      cents === null ? el("div", { className: "value", textContent: "—" }) : figure(cents, "safe", `value ${cents > 0 ? "pos" : ""}`),
      el("div", { className: "muted", textContent: why })])]);
  }
  const line = (name, amount, className = "") => el("div", { className }, [el("dt", { textContent: name }), el("dd", { textContent: money(amount) })]);
  const cash = o.cash.cents;
  return el("section", { className: "card hero" }, [
    el("div", {}, [label, figure(cents, "safe", `value ${cents > 0 ? "pos" : cents < 0 ? "neg" : ""}`),
      ...(cash > 0 ? [meter(Math.max(cents, 0) / cash, { label: `${money(Math.max(cents, 0))} of ${money(cash)} cash is safe to spend` })] : [])]),
    el("div", {}, [el("dl", { className: "sums" }, [line("Cash", cash),
      line(`Must-pay bills${o.due.bills.some((b) => b.payment) ? " not yet paid" : ""}`, -must_pay_cents),
      ...(past_due_cents ? [line(`Past due, not marked paid: ${[...new Set(past_due.map((b) => b.name))].join(", ")}`, -past_due_cents, "neg")] : []),
      line("Safe to spend", cents, "result")]),
      ...(balances_cents ? [sub(`Not subtracted: ${money(balances_cents)} in card balances`)] : [])])]);
}

// --- cash, buffer, delivery ---

function tile(label, cents, children) {
  return el("div", { className: "stat" }, [
    el("div", { className: "label", textContent: label }),
    cents === null ? el("div", { className: "value", textContent: "—" }) : figure(cents, label, `value ${cents < 0 ? "neg" : ""}`),
    ...children]);
}

const note = (text) => el("div", { className: "note", textContent: text });

function balanceNote(b) {
  if (!b.accounts.length) return "Choose accounts under Settings";
  if (b.cents === null) return `${b.accounts.join(" + ")}: sync to get the balance`;
  return `${b.accounts.join(" + ")} · as of ${shortDate(b.as_of)}`;
}

// A bar with its percentage, then "$120.00 to go of $500.00" or "Target met".
function progress({ cents, target_cents: target, percent }, label) {
  if (cents === null) return [];
  const short = target - cents;
  const text = short > 0 ? `${money(short)} to go of ${money(target)}` : short < 0 ? `Target met, ${money(-short)} over` : "Target met";
  const bar = meter(percent / 100, { label: `${label}: ${money(cents)} of ${money(target)}` });
  bar.classList.add("tall");
  return [el("div", { className: "progress" }, [bar, el("strong", { textContent: `${percent}%` })]), note(text)];
}

function cashTile(c) {
  return tile("Current cash", c.cents, [note(balanceNote(c))]);
}

function bufferTile(b) {
  return tile("Buffer", b.cents, [...progress(b, "Buffer"), note(balanceNote(b))]);
}

function deliveryTile(d) {
  const days = d.days_left === 1 ? "last day" : `${d.days_left} days left`;
  return tile("Delivery income this week", d.cents, [...progress(d, "Delivery income"),
    note(d.cents === null ? "Choose the delivery category under Settings" : `${shortDate(d.start)} – ${shortDate(d.end)} · ${days}, counting today`)]);
}

// --- cash ahead, and total debt ---

function forecastCard(f) {
  const link = el("a", { href: "/forecast", textContent: "Details →" });
  if (!f?.points.length) return card(f ? `Cash, next ${f.days} days` : "Cash forecast", [empty(f ? "Sync to get your cash balance." : "The forecast didn't load.")], [link]);
  const income = f.income_cents ? `${money(f.income_cents)} expected income` : "no income included";
  return card(`Cash, next ${f.days} days`, [forecastChart(f.points, f.low),
    sub(`Estimate: ${money(f.bills_cents)} in bills, ${income}. Everyday spending isn't in it.`)], [link]);
}

function debtTile(h) {
  const t = h?.trend;
  if (!t) return tile("Total debt", null, [note(h ? "No balances saved yet" : "The debt history didn't load")]);
  const change = t.change_cents, first = t.points[0].balance_cents;
  const text = t.points.length < 2 ? `First reading ${shortDate(t.since)}`
    : change ? `${change < 0 ? "↓ Down" : "↑ Up"} ${money(Math.abs(change))} since ${shortDate(t.since)}` : `No change since ${shortDate(t.since)}`;
  const box = tile("Total debt", t.balance_cents, [sparkline(t.points, `Total debt went from ${money(first)} to ${money(t.balance_cents)}`),
    el("div", { className: `note ${change < 0 ? "pos" : change > 0 ? "neg" : ""}`, textContent: text })]);
  box.classList.add("debt");
  return box;
}

// --- bills ---

const PAYMENT_TYPES = { minimum: "Minimum", statement: "Statement balance", adjusted: "Adjusted balance", fixed: "Fixed" };

// What must be paid, apart from balances paid to avoid interest.
function dueSplit(d) {
  const line = (label, cents) => el("div", { className: "row", style: "justify-content:space-between" }, [
    el("span", { textContent: label }), el("strong", { textContent: money(cents) })]);
  return el("div", { className: "totals" }, [
    line("Minimums and fixed due", d.must_pay_cents), line("Statement and adjusted balances", d.balances_cents),
    ...(d.balances_cents ? [el("div", { className: "sub", textContent: "Paying these avoids interest. Each card still has its own minimum due, which isn't in the first line." })] : [])]);
}

// Where an automatic amount came from, or why the typed one is used instead.
function amountSource(b) {
  if (!b.auto) return [];
  const why = { not_linked: "the card isn't linked to a bank", missing: "no balance from the bank yet",
    stale: b.auto.as_of && `the bank balance is old (${shortDate(b.auto.as_of)})`, nothing_owed: "the bank shows nothing owed" }[b.auto.problem];
  return [el("div", { className: why ? "sub amber" : "sub",
    textContent: why ? `Using the amount you typed: ${why}` : `Current balance ${money(b.amount_cents)} · as of ${shortDate(b.auto.as_of)}` })];
}

const setPaid = (b, transaction_id = null) => save(`/api/bills/${b.id}/paid/${b.due}`, "PUT", { transaction_id });
const small = (textContent, onclick) => el("button", { type: "button", className: "small", textContent, onclick });

// Paid and how, or what might be the payment. A maybe never counts as paid.
function paymentLines(b) {
  if (b.payment) {
    const { status, source, paid_date, amount_cents } = b.payment;
    const text = status === "confirm" ? `Paid, confirm amount: ${money(amount_cents)} on ${shortDate(paid_date)} · ${money(Math.max(0, b.amount_cents - amount_cents))} left`
      : source === "matched" ? `Paid ${shortDate(paid_date)} · ${money(amount_cents)}` : `Marked paid ${shortDate(paid_date)}`;
    return [el("div", { className: status === "confirm" ? "sub amber" : "sub pos", textContent: text }),
      ...(status === "confirm" ? [el("div", { className: "row actions" }, [small("Amount is right", () => setPaid(b, b.payment.transaction_id))])] : [])];
  }
  const why = (p) => p.reversed ? ", but it was returned" : p.pending ? ", still pending" : "";
  return [...b.possible.map((p) => el("div", { className: "row actions" }, [
    el("span", { className: "sub amber", textContent: `Possible payment: ${money(p.amount_cents)} on ${shortDate(p.date)}${why(p)}` }),
    small("This paid it", () => setPaid(b, p.transaction_id))]))];
}

function dueRow(b, today) {
  const paid = b.payment?.status === "paid";
  const name = el(paid ? "s" : "span", { textContent: b.name });
  const [month, dom] = shortDate(b.due).split(" ");
  const action = b.payment ? small("Not paid", () => save(`/api/bills/${b.id}/paid/${b.due}`, "DELETE")) : small("Mark paid", () => setPaid(b));
  action.setAttribute("aria-label", `${action.textContent}: ${b.name}`);
  return el("tr", {}, [
    el("td", { className: "date" }, b.due === today ? [el("b", { textContent: "Today" })] : [el("span", { textContent: `${month} ` }), el("b", { textContent: dom })]),
    el("td", { className: "what" }, [el("div", {}, [name, " ", el("span", { className: "tag", textContent: PAYMENT_TYPES[b.payment_type] })]),
      ...(b.card_name ? [el("div", { className: "sub", textContent: `Card: ${b.card_name}` })] : []), ...(paid ? [] : amountSource(b)), ...paymentLines(b)]),
    el("td", { className: "num" }, [el(paid ? "s" : "span", { textContent: money(b.amount_cents) })]),
    el("td", { className: "do" }, [action])]);
}

function dueCard(o) {
  const { bills, past_due, past_due_cents, total_cents, days } = o.due;
  const group = (title, rows, cents) => rows.length ? [
    el("div", { className: "row group-title" }, [el("strong", { className: "grow", textContent: title }), ...(cents === null ? [] : [el("span", { textContent: money(cents) })])]),
    el("table", { className: "compact due" }, [el("tbody", {}, rows.map((b) => dueRow(b, o.today)))])] : [];
  const unpaid = bills.filter((b) => !b.payment);
  const sum = (rows) => rows.reduce((n, b) => n + b.amount_cents, 0);
  const section = card(`Due in the next ${days} days`, [
    ...(past_due.length ? [el("div", { className: "notice" }, [
      ...group("Past due, not marked paid", past_due, past_due_cents),
      el("div", { className: "sub", textContent: "Subtracted from safe to spend until you mark it paid." })])] : []),
    ...group("You pay", unpaid.filter((b) => !b.autopay), sum(unpaid.filter((b) => !b.autopay))),
    ...group("Autopay will pull", unpaid.filter((b) => b.autopay), sum(unpaid.filter((b) => b.autopay))),
    ...group("Paid, confirm amount", bills.filter((b) => b.payment?.status === "confirm"), null),
    ...group("Paid", bills.filter((b) => b.payment?.status === "paid"), null),
    ...(bills.length ? [total_cents ? dueSplit(o.due) : empty("Everything due is marked paid.")] : [empty(o.bills.length ? `Nothing due in the next ${days} days.` : "No bills listed yet. Add your bills and card minimums below.")]),
    editor("bills", `Edit bills (${o.bills.length})`, [
      el("p", { className: "muted", textContent: "Monthly bills and card payments. Day 31 means the last day of the month. Bills for a linked card are marked paid when one clear payment shows up on that card; mark the rest yourself. A statement balance on a linked card can use the card's current balance, which includes purchases since the statement; the amount you type is the fallback." }),
      ...o.bills.map(billForm), billForm(null)]),
  ], total_cents ? [el("strong", { textContent: money(total_cents) })] : []);
  section.id = "bills";  // the sidebar links here
  return section;
}

// One bill's fields; null gives the blank "add" row.
function billForm(bill) {
  const field = (label, props) => { const i = el("input", props); i.setAttribute("aria-label", label); return i; };
  const name = field("Bill name", { value: bill?.name || "", placeholder: "e.g. Phone", required: true, maxLength: 60, style: "width:9rem" });
  const amount = field("Amount in dollars", { value: bill ? moneyInput(bill.manual_cents) : "", placeholder: "0.00", required: true, className: "money", style: "width:5.5rem", inputMode: "decimal" });
  const day = field("Day of the month it's due", { type: "number", min: 1, max: 31, value: bill?.due_day ?? "", placeholder: "Day", required: true, style: "width:4.5rem" });
  const cardSelect = el("select", { style: "width:9rem" }, [el("option", { value: "", textContent: "Not a card" }),
    ...cards.map((c) => el("option", { value: String(c.id), textContent: c.name }))]);
  cardSelect.setAttribute("aria-label", "Card this bill is for");
  cardSelect.value = bill?.card_id ? String(bill.card_id) : "";
  const type = el("select", {}, Object.entries(PAYMENT_TYPES).map(([value, textContent]) => el("option", { value, textContent })));
  type.setAttribute("aria-label", "Payment type");
  type.value = bill?.payment_type || "fixed";
  const source = el("select", {}, [el("option", { value: "manual", textContent: "Use my amount" }), el("option", { value: "current", textContent: "Use current balance" })]);
  source.setAttribute("aria-label", "Where the amount comes from");
  source.value = bill?.amount_source || "manual";
  // Only a statement balance on a linked card can follow the card's balance.
  const showSource = () => {
    const can = type.value === "statement" && cards.some((c) => String(c.id) === cardSelect.value && c.account_id !== null);
    source.hidden = !can;
    if (!can) source.value = "manual";
  };
  type.onchange = cardSelect.onchange = showSource;
  showSource();
  const form = el("form", { className: "row", style: "margin-bottom:.5rem" }, [name, amount, day, type, cardSelect, source,
    el("button", { textContent: bill ? "Save" : "Add", className: bill ? "" : "primary" })]);
  if (bill) {
    const autopay = el("input", { type: "checkbox", checked: bill.autopay });
    autopay.onchange = () => save(`/api/bills/${bill.id}/autopay`, "PUT", { autopay: autopay.checked });
    form.append(el("label", { className: "row mac-only" }, [autopay, "Autopay"]));
  }
  if (bill) form.append(el("button", { type: "button", className: "danger", textContent: "Remove",
    onclick: () => { if (confirm(`Remove ${bill.name}?`)) save(`/api/bills/${bill.id}`, "DELETE"); } }));
  form.onsubmit = (e) => {
    e.preventDefault();
    save(bill ? `/api/bills/${bill.id}` : "/api/bills", bill ? "PUT" : "POST",
      { name: name.value, amount: amount.value, due_day: Number(day.value), card_id: cardSelect.value ? Number(cardSelect.value) : null, payment_type: type.value, amount_source: source.value });
  };
  return form;
}

// --- tax set-aside ---

// What the year's number leaves out. Never presented as the whole picture.
function coverageNote(y, category) {
  const c = y.coverage;
  if (!c.first_deposit) return `${y.year}: no deposits are filed as ${category} yet.`;
  const parts = [`${y.year} counts deposits filed as ${category}, the first on ${shortDate(c.first_deposit)}.`];
  if (c.history_from) parts.push(`Some bank history only starts ${shortDate(c.history_from)}.`);
  if (c.unfiled_deposits) parts.push(`${c.unfiled_deposits} bank deposit${c.unfiled_deposits === 1 ? " has" : "s have"} no category, so some delivery pay may be missing.`);
  return (c.partial ? "Partial year. " : "") + parts.join(" ");
}

const taxLine = (label, value) => el("div", { className: "row", style: "justify-content:space-between" }, [el("span", { textContent: label }), el("strong", { textContent: value })]);

// One tax year on its own: owed, already paid, what the vault covers, what's left to move.
function taxYear(y, t) {
  return el("div", { className: "tax-year" }, [
    el("div", { className: "row" }, [el("strong", { className: "grow", textContent: `Tax year ${y.year}` }),
      el("strong", { textContent: y.move_cents === null ? "—" : y.move_cents ? `Move ${money(y.move_cents)}` : "Covered" })]),
    taxLine(`${t.percent}% of ${money(y.income_cents)} delivery income`, money(y.owed_cents)),
    ...(y.paid_cents ? [taxLine("Tax already paid", money(-y.paid_cents))] : []),
    ...(y.vault_cents === null ? [] : [taxLine("Covered by the vault", money(-y.vault_cents))]),
    sub(coverageNote(y, t.category), y.coverage.partial ? "sub amber" : "sub")]);
}

function taxPaymentsEditor(t) {
  const now = new Date(), year = now.getFullYear();
  const field = (label, props) => { const i = el("input", props); i.setAttribute("aria-label", label); return i; };
  const date = field("Date paid", { type: "date", required: true, value: `${year}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}` });
  const amount = field("Amount in dollars", { className: "money", style: "width:6rem", inputMode: "decimal", placeholder: "0.00", required: true });
  const note = field("Note", { placeholder: "Note (optional)", maxLength: 100, style: "width:11rem" });
  const forYear = el("select", {}, [year, year - 1].map((y) => el("option", { value: String(y), textContent: `for ${y}` })));
  forYear.setAttribute("aria-label", "Tax year it's for");
  forYear.value = String(now.getMonth() < 4 ? year - 1 : year);  // January to April payments are usually last year's
  const form = el("form", { className: "row mac-only" }, [date, "$", amount, forYear, note, el("button", { className: "primary", textContent: "Add" })]);
  form.onsubmit = (e) => {
    e.preventDefault();
    save("/api/tax-payments", "POST", { tax_year: Number(forYear.value), date: date.value, amount: amount.value, note: note.value });
  };
  return editor("taxPayments", `Tax already paid (${t.payments.length})`, [
    el("p", { className: "muted", textContent: "Record each payment, such as a quarterly estimate. It comes off that tax year, so paying from the vault doesn't ask for the money again." }),
    ...t.payments.map((p) => el("div", { className: "row", style: "margin-bottom:.5rem" }, [
      el("span", { className: "grow", textContent: `${shortDate(p.date)}, ${p.date.slice(0, 4)} · ${money(p.amount_cents)} for ${p.tax_year}${p.note ? ` · ${p.note}` : ""}` }),
      el("button", { type: "button", className: "danger mac-only", textContent: "Remove",
        onclick: () => { if (confirm("Remove this tax payment?")) save(`/api/tax-payments/${p.id}`, "DELETE"); } })])),
    form]);
}

function taxCard(t) {
  if (!t.category) return card("Tax set-aside", [empty("Choose the delivery category under Settings.")]);
  const known = t.move_cents !== null;
  const why = !t.vault ? "Choose the tax vault under Settings to compare." : "Sync to get the vault's balance.";
  return card("Tax set-aside", [
    el("div", { className: "stat-line" }, [el("div", { className: "value", textContent: !known ? "—" : t.move_cents ? `Move ${money(t.move_cents)}` : "Nothing to move" }),
      sub(known ? `${t.vault.name} holds ${money(t.vault.balance_cents)}, as of ${shortDate(t.vault.balance_date)}` : why)]),
    ...t.years.map((y) => taxYear(y, t)),
    ...(t.years.length > 1 ? [sub(`The vault covers ${t.years[0].year} first, since that tax is due first. ${t.years[0].year} stays here through April 15.`)] : []),
    sub(`${t.percent}% is before gas and other deductions. It's a savings target, not a tax bill.`),
    taxPaymentsEditor(t),
    ...(t.years.some((y) => y.weeks.length) ? [editor("taxes", "By week", t.years.toReversed().filter((y) => y.weeks.length).map((y) => el("table", {}, [
      el("thead", {}, [el("tr", {}, [[`Week of (${y.year})`, ""], ["Delivery", "num"], [`${t.percent}%`, "num"]].map(([textContent, className]) => el("th", { textContent, className })))]),
      el("tbody", {}, y.weeks.map((w) => el("tr", {}, [el("td", { textContent: shortDate(w.start) }),
        el("td", { className: "num", textContent: money(w.income_cents) }), el("td", { className: "num", textContent: money(w.owed_cents) })])))])))] : []),
  ]);
}

document.getElementById("sync").addEventListener("click", async (e) => { await syncNow(e.target); load(); });
document.addEventListener("DOMContentLoaded", load);
