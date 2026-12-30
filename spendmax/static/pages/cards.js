let accounts = [];

function x(n) { return `${n / 100}x`; }
function accountOptions(select, selected) {
  select.replaceChildren(el("option", { value: "", textContent: "Not linked to an account" }));
  for (const a of accounts) {
    select.append(el("option", { value: String(a.id), textContent: `${a.institution_name || "?"}: ${a.name}${a.type === "credit" ? "" : ` (${a.type})`}` }));
  }
  select.value = selected ? String(selected) : "";
}

async function call(path, opts, okMsg) {
  try { const r = await api(path, opts); if (okMsg) toast(okMsg); return r; }
  catch (e) { toast(e.message, true); throw e; }
  finally { load(); }
}

function ruleText(r) {
  let t = `${x(r.multiplier_x100)} on ${plaidLabel(r.match_category) || "everything else"}`;
  if (r.cap_cents) t += `, up to ${money(r.cap_cents)} per ${r.cap_period}`;
  if (r.start_date || r.end_date) t += ` (${r.start_date || "…"} to ${r.end_date || "…"})`;
  return t;
}

function ruleForm(card) {
  const cat = el("input", { placeholder: "Category (empty = everything else)", size: 36 });
  cat.setAttribute("list", "plaidCats");
  const mult = el("input", { className: "money", style: "width:4rem", placeholder: "3", required: true, inputMode: "decimal" });
  const cap = el("input", { className: "money", placeholder: "cap $ (opt.)", inputMode: "decimal" });
  const period = el("select", {}, [el("option", { value: "", textContent: "no cap" }),
    ...["month", "quarter", "year"].map((p) => el("option", { value: p, textContent: `per ${p}` }))]);
  const start = el("input", { type: "date", title: "Start date (optional)" });
  const end = el("input", { type: "date", title: "End date (optional)" });
  const form = el("form", { className: "row" }, [cat, mult, el("span", { textContent: "x" }), cap, period,
    el("label", {}, ["From ", start]), el("label", {}, ["to ", end]),
    el("button", { textContent: "Add rule" })]);
  form.onsubmit = (e) => {
    e.preventDefault();
    call(`/api/cards/${card.id}/rules`, { method: "POST", body: {
      match_category: plaidCode(cat.value) || null, multiplier: mult.value, cap: cap.value || null,
      cap_period: period.value || null, start_date: start.value || null, end_date: end.value || null,
    }}, "Rule added").catch(() => {});
  };
  return form;
}

// APR, limit, promo, balance and interest. Each saves when you leave the field.
function detailsRow(card) {
  const save = (body) => call(`/api/cards/${card.id}`, { method: "PATCH", body }, "Saved").catch(() => {});
  const field = (label, key, value, props = {}) => {
    const input = el("input", { className: "money", value, placeholder: "unknown", inputMode: "decimal", ...props });
    input.onchange = () => save({ [key]: input.value });
    return el("label", {}, [label, " ", input]);
  };
  const text = (cents) => cents === null ? "" : `${cents < 0 ? "-" : ""}${Math.floor(Math.abs(cents) / 100)}.${String(Math.abs(cents) % 100).padStart(2, "0")}`;
  const interest = el("select", {}, [["auto", "Auto"], ["yes", "Yes"], ["no", "No"]].map(([value, textContent]) => el("option", { value, textContent })));
  interest.value = card.interest_override === null ? "auto" : card.interest_override ? "yes" : "no";
  interest.onchange = () => save({ interest: interest.value });
  const balance = card.account_id
    ? el("span", { textContent: `Balance ${card.balance_cents === null ? "unknown" : `${money(card.balance_cents)} (checked ${shortDate(card.balance_date)})`}` })
    : field("Balance $", "balance", text(card.balance_cents));
  return el("div", { className: "row" }, [balance,
    field("Limit $", "credit_limit", text(card.credit_limit_cents)),
    field("APR %", "apr", text(card.apr_x100), { style: "width:5rem" }),
    field("0% promo ends", "promo_end_date", card.promo_end_date || "", { type: "date", className: "" }),
    el("label", {}, ["Charging interest? ", interest]),
    el("span", { className: card.accruing_interest ? "neg" : "muted", textContent: card.interest_reason })]);
}

function confirmRow(card) {
  const done = el("button", { textContent: "Mark as confirmed", onclick: () =>
    call(`/api/cards/${card.id}`, { method: "PATCH", body: { confirmed: true } }, "Confirmed").catch(() => {}) });
  return el("div", { className: "notice" }, [el("strong", { textContent: "Confirm: " }), `${card.to_confirm} `, done]);
}

function renderCard(card) {
  const acct = el("select");
  accountOptions(acct, card.account_id);
  acct.onchange = () => call(`/api/cards/${card.id}`, { method: "PATCH",
    body: acct.value ? { account_id: Number(acct.value) } : { unlink_account: true } }, "Saved").catch(() => {});
  const del = el("button", { className: "danger", textContent: "Delete card" });
  del.onclick = () => { if (confirm(`Delete ${card.name}, its rules and its balance history?`)) call(`/api/cards/${card.id}`, { method: "DELETE" }, "Card deleted").catch(() => {}); };

  const rules = el("ul");
  if (!card.rules.length) rules.append(el("li", { className: "muted", textContent: "No rules: earns 1x on everything." }));
  for (const r of card.rules) {
    const rm = el("button", { textContent: "Remove", style: "margin-left:.5rem" });
    rm.onclick = () => call(`/api/reward-rules/${r.id}`, { method: "DELETE" }, "Rule removed").catch(() => {});
    rules.append(el("li", {}, [el("span", { textContent: ruleText(r) }), rm]));
  }
  const meta = `${card.issuer ? card.issuer + " · " : ""}${card.cents_per_point_x100 / 100}¢ per point · annual fee ${money(card.annual_fee_cents)}`;
  return el("div", { className: "card" }, [
    el("div", { className: "row" }, [el("strong", { style: "font-size:1.1rem", textContent: card.name }), el("span", { className: "muted", textContent: meta }),
      el("span", { style: "flex:1" }), acct, del]),
    ...(card.to_confirm ? [confirmRow(card)] : []),
    detailsRow(card),
    rules,
    ruleForm(card),
  ]);
}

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

async function load() {
  loadHistory();
  try {
    const [{ cards, accounts: accts }, { plaid_categories }] = await Promise.all([api("/api/cards"), api("/api/rules")]);
    accounts = accts;
    accountOptions(document.getElementById("cAccount"), null);
    document.getElementById("plaidCats").replaceChildren(...plaidOptions(plaid_categories));
    const box = document.getElementById("cards");
    box.replaceChildren(...cards.map(renderCard));
    if (!cards.length) box.append(el("p", { className: "muted", textContent: "No cards yet." }));
  } catch (e) { toast(e.message, true); }
}

document.getElementById("refresh").onclick = async (e) => {
  e.target.disabled = true;
  try {
    const r = await api("/api/cards/refresh-balances", { method: "POST" });
    if (r.errors.length) toast(`Couldn't refresh ${r.errors.map((x) => `${x.institution_name}: ${x.error}`).join(", ")}`, true);
    else toast(`${r.updated} card${r.updated === 1 ? "" : "s"} updated`);
  } catch (err) { toast(err.message, true); }
  e.target.disabled = false;
  load();
};

document.getElementById("newCard").addEventListener("submit", (e) => {
  e.preventDefault();
  const v = (id) => document.getElementById(id).value;
  call("/api/cards", { method: "POST", body: {
    name: v("cName"), issuer: v("cIssuer") || null, account_id: v("cAccount") ? Number(v("cAccount")) : null,
    annual_fee: v("cFee") || "0", cents_per_point: v("cCpp") || "1",
  }}, "Card added").then(() => e.target.reset()).catch(() => {});
});

document.addEventListener("DOMContentLoaded", load);
