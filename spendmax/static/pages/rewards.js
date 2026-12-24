let month = currentMonthParam();

async function rankCards(e) {
  e?.preventDefault();
  const cat = plaidCode(document.getElementById("bCat").value);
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
        ...(i === 0 && !r.accruing_interest ? [" ", el("span", { className: "tag", textContent: "best" })] : []),
        r.accruing_interest ? sub(`Interest outweighs rewards (${r.interest_reason})`, "neg") : sub(r.interest_reason),
        ...(r.to_confirm ? [sub(`Confirm: ${r.to_confirm}`)] : [])]),
      el("td", { textContent: `${r.math.length > 1 ? `(${math(r)})` : math(r)} × ${r.cents_per_point_x100 / 100}¢` }),
      el("td", { className: "num", textContent: `${(r.return_bps / 100).toFixed(2)}%` }),
      el("td", { className: "num", textContent: money(r.value_cents) }),
    ])));
  } catch (err) { toast(err.message, true); }
}

const panel = (children) => el("div", { className: "panel" }, [el("table", {}, children)]);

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

    const cardRows = r.cards.map((c) => el("tr", {}, [el("td", { textContent: c.card_name }),
      el("td", { className: "num", textContent: money(c.spend_cents) }), el("td", { className: "num", textContent: money(c.earned_cents) })]));
    box.append(panel([
      el("thead", {}, [el("tr", {}, [el("th", { textContent: "Card" }), el("th", { className: "num", textContent: "Spend" }), el("th", { className: "num", textContent: "Earned" })])]),
      el("tbody", {}, cardRows),
    ]));

    box.append(el("h2", { textContent: "Biggest missed rewards" }));
    if (!r.top_missed.length) { box.append(el("p", { className: "muted", textContent: "Nothing missed this month. Every purchase went on the best card." })); return; }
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
    ]));
  } catch (e) { toast(e.message, true); }
}

async function loadCategories() {
  const { plaid_categories } = await api("/api/rules");
  document.getElementById("plaidCats").replaceChildren(...plaidOptions(plaid_categories));
}

document.getElementById("bestForm").addEventListener("submit", rankCards);
document.addEventListener("DOMContentLoaded", () => { loadReport(); loadCategories().catch(() => {}); });
