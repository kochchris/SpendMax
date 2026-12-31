let accounts = [];
let rewardCategories = [];
let justSaved = null;  // the card to show "Saved" on after the list redraws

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
  // From a list, so a typo can't make a rule that never matches.
  const cat = el("select", {}, [el("option", { value: "", textContent: "Everything else" })]);
  cat.setAttribute("aria-label", "Reward category");
  for (const [group, codes] of Map.groupBy(rewardCategories, (c) => plaidLabel(c).split(": ")[0])) {
    cat.append(el("optgroup", { label: group }, codes.map((c) => el("option", { value: c, textContent: plaidLabel(c) }))));
  }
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
      match_category: cat.value || null, multiplier: mult.value, cap: cap.value || null,
      cap_period: period.value || null, start_date: start.value || null, end_date: end.value || null,
    }}, "Rule added").catch(() => {});
  };
  return form;
}

// APR, limit, promo, balance and interest, saved together by the button.
function detailsForm(card) {
  const text = (cents) => cents === null ? "" : `${cents < 0 ? "-" : ""}${Math.floor(Math.abs(cents) / 100)}.${String(Math.abs(cents) % 100).padStart(2, "0")}`;
  const input = (value, props = {}) => el("input", { className: "money", value, placeholder: "unknown", inputMode: "decimal", ...props });
  const interest = el("select", {}, [["auto", "Auto"], ["yes", "Yes"], ["no", "No"]].map(([value, textContent]) => el("option", { value, textContent })));
  interest.value = card.interest_override === null ? "auto" : card.interest_override ? "yes" : "no";
  const fields = {
    ...(card.account_id ? {} : { balance: input(text(card.balance_cents)) }),
    credit_limit: input(text(card.credit_limit_cents)), apr: input(text(card.apr_x100), { style: "width:5rem" }),
    promo_end_date: input(card.promo_end_date || "", { type: "date", className: "" }), interest,
    ...(card.promo_end_date || card.promo_excludes_purchases ? { promo_excludes_purchases: el("input", { type: "checkbox", checked: Boolean(card.promo_excludes_purchases) }) } : {}),
  };
  const label = (name, key) => el("label", {}, [name, " ", fields[key]]);
  return saveForm(fields, [el("div", { className: "row" }, [
    card.account_id ? el("span", { textContent: `Balance ${card.balance_cents === null ? "unknown" : `${money(card.balance_cents)} (checked ${shortDate(card.balance_date)})`}` }) : label("Balance $", "balance"),
    label("Limit $", "credit_limit"), label("APR %", "apr"), label("0% promo ends", "promo_end_date"),
    ...(fields.promo_excludes_purchases ? [el("label", { className: "row", title: "Tick this until you've checked the offer's terms: the card lookup then stops recommending it" }, [fields.promo_excludes_purchases, "Promo may not cover purchases"])] : []),
    label("Charging interest?", "interest"),
    el("span", { className: card.accruing_interest ? "neg" : "muted", textContent: card.interest_reason })])],
  // Only what changed: sending the balance again would mark it as checked today.
  async (changed) => {
    await api(`/api/cards/${card.id}`, { method: "PATCH", body: changed });
    justSaved = card.id;
    load();  // the interest line and history can change too
    return "Saved";
  }, { label: "Save details" });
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
  const details = detailsForm(card);
  if (justSaved === card.id) {
    const state = details.querySelector(".save-state");
    state.textContent = "✓ Saved";
    state.classList.add("pos");
    justSaved = null;
  }
  const meta = `${card.issuer ? card.issuer + " · " : ""}${card.cents_per_point_x100 / 100}¢ per point · annual fee ${money(card.annual_fee_cents)}`;
  return el("div", { className: "card" }, [
    el("div", { className: "row" }, [el("strong", { style: "font-size:1.1rem", textContent: card.name }), el("span", { className: "muted", textContent: meta }),
      el("span", { style: "flex:1" }), acct, del]),
    ...(card.to_confirm ? [confirmRow(card)] : []),
    details,
    rules,
    ruleForm(card),
  ]);
}

async function load() {
  loadHistory();
  try {
    const [{ cards, accounts: accts }, { plaid_categories }, { categories: known }] = await Promise.all([api("/api/cards"), api("/api/rules"), api("/api/lookup-options")]);
    accounts = accts;
    accountOptions(document.getElementById("cAccount"), null);
    rewardCategories = [...new Set([...plaid_categories, ...known.bonus, ...known.other])].sort();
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
