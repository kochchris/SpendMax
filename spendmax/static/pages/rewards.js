let month = currentMonthParam();

// --- merchant -> category ---

const catBox = document.getElementById("bCat");
const merchantBox = document.getElementById("bMerchant");
let lookup = { name: "", match: null, ready: Promise.resolve() };
let filled = null;  // the category we picked for you, so a new merchant can replace it

// "Transportation: Gas" -> "Gas"
const shortLabel = (code) => plaidLabel(code).split(": ").pop();

// Picks a category, adding it first if the list doesn't have it.
function setCategory(code) {
  if (code && ![...catBox.options].some((o) => o.value === code)) catBox.append(el("option", { value: code, textContent: plaidLabel(code) }));
  catBox.value = code;
}

// Looks the merchant up once per name, and fills in the category if it's known.
function resolveMerchant() {
  const name = merchantBox.value.trim();
  if (name === lookup.name) return lookup.ready;
  const mine = lookup = { name, match: null };
  mine.ready = (async () => {
    try {
      const { match } = name ? await api(`/api/merchant-category?merchant=${encodeURIComponent(name)}`) : { match: null };
      if (mine !== lookup) return;  // you've typed another name since
      mine.match = match;
    } catch (err) {
      if (mine === lookup) lookup = { name: null, match: null, ready: Promise.resolve() };  // so trying again asks again
      throw err;
    }
    if (mine.match) setCategory(filled = mine.match.reward_category);
    else if (filled !== null && catBox.value === filled) { catBox.value = ""; filled = null; }  // it was the last merchant's
    showLookup();
  })();
  return mine.ready;
}

function showLookup() {
  const { name, match } = lookup;
  const code = catBox.value;
  const box = document.getElementById("lookup");
  box.replaceChildren();
  if (!name) return;
  if (match && code === match.reward_category) {
    box.append(el("strong", { textContent: `${name} codes as ${shortLabel(code)}` }));
    if (match.note) box.append(el("div", { className: "sub", textContent: match.note }));
    return;
  }
  box.append(el("span", { textContent: match ? `${name} is saved as ${shortLabel(match.reward_category)}. ` : `No category saved for ${name}. ` }));
  if (!code) { box.append("Pick one to rank your cards."); return; }
  box.append(el("button", { type: "button", className: "mac-only", textContent: `Save ${name} as ${shortLabel(code)}`, onclick: async (e) => {
    e.target.disabled = true;
    try {
      await api("/api/merchant-category", { method: "PUT", body: { merchant: name, category: code } });
      toast("Saved for next time");
      lookup = { name: null, match: null, ready: Promise.resolve() };
      await resolveMerchant();
    } catch (err) { toast(err.message, true); e.target.disabled = false; }
  } }));
}

async function rankCards(e) {
  e?.preventDefault();
  try { await resolveMerchant(); } catch (err) { toast(err.message, true); return; }
  showLookup();
  if (lookup.name && !catBox.value) {
    document.getElementById("bestTable").style.display = "none";
    catBox.focus();
    return;
  }
  const cat = catBox.value;
  const amount = document.getElementById("bAmount").value || "100";
  try {
    const { ranking } = await api(`/api/best-card?category=${encodeURIComponent(cat)}&amount=${encodeURIComponent(amount)}`);
    const body = document.getElementById("best");
    body.replaceChildren();
    document.getElementById("bestTable").style.display = ranking.length ? "" : "none";
    if (!ranking.length) toast("Add cards on the Cards page first", true);
    const math = (r) => r.math.map((p) => `${money(p.amount_cents)} × ${p.multiplier_x100 / 100}x`).join(" + ");
    const sub = (textContent, cls = "") => el("div", { className: `sub ${cls}`, textContent });
    ranking.forEach((r, i) => body.append(el("tr", {}, [
      el("td", {}, [el("span", { textContent: r.card_name }),
        ...(i === 0 && !r.avoid.length ? [" ", el("span", { className: "tag", textContent: "best" })] : []),
        r.accruing_interest ? sub(`Interest outweighs rewards (${r.interest_reason})`, "neg") : sub(r.interest_reason),
        ...(r.avoid.includes("promo") ? [sub("Its 0% offer may not cover purchases. Check the terms first", "neg")] : []),
        ...(r.avoid.includes("credit") ? [sub(`Not enough credit: ${money(Math.max(0, r.available_cents))} left`, "neg")]
          : r.available_cents === null ? [sub("Available credit unknown")] : []),
        ...(r.to_confirm ? [sub(`Confirm: ${r.to_confirm}`)] : [])]),
      el("td", { textContent: `${r.math.length > 1 ? `(${math(r)})` : math(r)} × ${r.cents_per_point_x100 / 100}¢` }),
      el("td", { className: "num", textContent: `${(r.return_bps / 100).toFixed(2)}%` }),
      el("td", { className: "num", textContent: money(r.value_cents) }),
    ])));
  } catch (err) { toast(err.message, true); }
}

const panel = (children, className = "") => el("div", { className: "panel" }, [el("table", { className }, children)]);

async function loadReport() {
  setMonthParam(month);
  document.getElementById("switcher").replaceChildren(monthSwitcher(month, (m) => { month = m; loadReport(); }));
  const box = document.getElementById("report");
  try {
    const r = await api(`/api/rewards/${month}`);
    box.replaceChildren();
    if (!r.has_cards) {
      box.append(el("div", { className: "notice" }, [el("span", { textContent: "No cards yet. " }), el("a", { href: "/cards", textContent: "Add your cards →" })]));
      return;
    }
    const stat = (label, cents, cls = "") => el("div", { className: "stat" }, [
      el("div", { className: "label", textContent: label }), el("div", { className: `value ${cls}`, textContent: money(cents) })]);
    box.append(el("div", { className: "stats" }, [
      stat("Spending", r.spend_cents), stat("Rewards earned", r.earned_cents, "pos"),
      stat("Best possible", r.optimal_cents), stat("Left on the table", r.missed_cents, r.missed_cents ? "neg" : "muted"),
    ]));

    if (r.avoided.length) box.append(el("div", { className: "notice" }, [
      el("div", { textContent: `Best possible leaves out ${r.avoided.map((a) => `${a.card_name}: ${a.reason}`).join("; ")}.` }),
      el("div", { className: "sub", textContent: `Counting every card, you'd have left ${money(r.missed_any_cents)} on the table. Don't chase it: interest on a carried balance costs more than rewards earn.` })]));

    const cardRows = r.cards.map((c) => el("tr", {}, [el("td", { textContent: c.card_name }),
      el("td", { className: "num", textContent: money(c.spend_cents) }), el("td", { className: "num", textContent: money(c.earned_cents) })]));
    box.append(panel([
      el("thead", {}, [el("tr", {}, [el("th", { textContent: "Card" }), el("th", { className: "num", textContent: "Spend" }), el("th", { className: "num", textContent: "Earned" })])]),
      el("tbody", {}, cardRows),
    ]));

    box.append(el("h2", { textContent: "Biggest missed rewards" }));
    if (!r.top_missed.length) { box.append(el("p", { className: "muted", textContent: "Nothing missed this month among the cards worth using." })); return; }
    const rows = r.top_missed.map((l) => el("tr", {}, [
      el("td", { className: "nowrap muted", textContent: shortDate(l.date), title: l.date }),
      el("td", {}, [el("div", { textContent: l.name }), el("div", { className: "sub", textContent: plaidLabel(l.plaid_category) })]),
      el("td", { className: "num", textContent: money(l.amount_cents) }),
      el("td", { textContent: `${l.paid_with}${l.paid_with_card ? "" : " (no rewards)"}` }),
      el("td", { textContent: l.best_card }),
      el("td", { className: "num neg", textContent: money(l.missed_cents) }),
    ]));
    box.append(panel([
      el("thead", {}, [el("tr", {}, ["Date", "Purchase", "Amount", "Paid with", "Better card", "Missed"].map((h, i) =>
        el("th", { className: i === 2 || i === 5 ? "num" : "", textContent: h })))]),
      el("tbody", {}, rows),
    ], "missed"));
  } catch (e) { toast(e.message, true); }
}

// Categories come from a list, so a typo can't quietly rank the wrong cards.
async function loadOptions() {
  const { categories, merchants } = await api("/api/lookup-options");
  const picked = catBox.value;  // you may have looked a merchant up already
  const group = (label, codes) => (codes.length ? [el("optgroup", { label },
    codes.map((c) => el("option", { value: c, textContent: plaidLabel(c) })))] : []);
  catBox.replaceChildren(el("option", { value: "", textContent: "Pick a category" }),
    ...group("Your cards' reward categories", categories.bonus), ...group("Everything else", categories.other));
  setCategory(picked);
  document.getElementById("merchants").replaceChildren(...merchants.map((m) => el("option", { value: m })));
}

document.getElementById("bestForm").addEventListener("submit", rankCards);
merchantBox.addEventListener("change", () => {
  document.getElementById("bestTable").style.display = "none";  // it ranked the last merchant
  resolveMerchant().catch(() => {});  // ranking reports the error
});
catBox.addEventListener("change", showLookup);
document.addEventListener("DOMContentLoaded", () => { loadReport(); loadOptions().catch((e) => toast(e.message, true)); });
