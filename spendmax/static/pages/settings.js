// Targets, which accounts count, and the debt plan. Nothing here saves until you press Save.
const month = thisMonth();
const content = document.getElementById("content");

function section(title, children, className = "") {
  return el("section", { className: `card ${className}` }, [el("h2", { textContent: title }), ...children]);
}

const dollars = (label, cents, props = {}) => {
  const input = el("input", { className: "money", inputMode: "decimal", value: moneyInput(cents), ...props });
  input.setAttribute("aria-label", `${label} in dollars`);
  return input;
};
const line = (label, ...inputs) => el("label", { className: "row field-row" }, [el("span", { className: "grow", textContent: label }), ...inputs]);

function targetsForm(o) {
  const fields = { buffer_target_cents: dollars("Buffer target", o.buffer.target_cents), delivery_target_cents: dollars("Weekly delivery target", o.delivery.target_cents) };
  const names = { buffer_target_cents: "Buffer target", delivery_target_cents: "Weekly delivery target" };
  return saveForm(fields, Object.entries(fields).map(([key, input]) => line(names[key], "$", input)), async (changed) => {
    for (const [key, amount] of Object.entries(changed)) await api(`/api/targets/${key}`, { method: "PUT", body: { amount } });
    return `Saved: ${Object.entries(changed).map(([key, amount]) => `${names[key].toLowerCase()} is $${amount.replace("$", "")}`).join(", ")}`;
  }, { label: "Save targets" });
}

function choicesForm(c, vault) {
  const label = (a) => `${a.name} (${a.institution_name || "bank"})`;
  const pick = (rows, chosen, text) => {
    const sel = el("select", {}, [el("option", { value: "", textContent: "Not chosen" }), ...rows.map((r) => el("option", { value: String(r.id), textContent: text(r) }))]);
    sel.value = String(rows.find(chosen)?.id ?? "");
    return sel;
  };
  const boxes = Object.fromEntries(c.accounts.map((a) => [`cash${a.id}`, el("input", { type: "checkbox", value: String(a.id), checked: a.counts_as_cash })]));
  const buffer = pick(c.accounts, (a) => a.is_buffer, label);
  const taxVault = pick(c.accounts, (a) => a.id === vault?.id, label);
  const delivery = pick(c.income_categories, (r) => r.is_delivery, (r) => r.name);
  const id = (sel) => sel.value ? Number(sel.value) : null;
  return saveForm({ ...boxes, buffer, taxVault, delivery }, [
    el("p", { textContent: "Accounts that count as cash" }),
    ...c.accounts.map((a) => el("label", { className: "row check-row" }, [boxes[`cash${a.id}`], label(a)])),
    line("Buffer account", buffer), line("Tax vault", taxVault), line("Delivery income category", delivery),
  ], async () => {
    await api("/api/overview-choices", { method: "PUT", body: { cash_account_ids: Object.values(boxes).filter((b) => b.checked).map((b) => Number(b.value)),
      buffer_account_id: id(buffer), delivery_category_id: id(delivery), tax_vault_account_id: id(taxVault) } });
    return "Saved";
  });
}

function planForm(plan) {
  const decision_date = el("input", { type: "date", value: plan.decision_date });
  const payoff_queue = el("textarea", { value: plan.payoff_queue, rows: 5, maxLength: 1000 });
  return saveForm({ decision_date, payoff_queue }, [line("Refinance decision date", decision_date),
    el("label", { className: "stacked" }, ["Payoff order, one step per line", payoff_queue]),
    el("p", { className: "sub", textContent: "Use: buffer · under 89%: Card A, Card B · a card's name, to pay it off · highest APR" })],
  async () => {
    await api("/api/debt-plan", { method: "PUT", body: { decision_date: decision_date.value, payoff_queue: payoff_queue.value } });
    return "Saved";
  });
}

function loansForm(loans) {
  const fields = Object.fromEntries(loans.map((l) => [l.id, el("input", { className: "money", inputMode: "decimal", placeholder: "unknown",
    value: l.apr_x100 === null ? "" : String(l.apr_x100 / 100) })]));
  return saveForm(fields, loans.map((l) => line(`${l.name} APR`, fields[l.id], "%")), async (changed) => {
    for (const [id, apr] of Object.entries(changed)) await api(`/api/loans/${id}/apr`, { method: "PUT", body: { apr } });
    return "Saved";
  });
}

async function load() {
  try {
    const o = await api(`/api/overview/${month}`);
    content.replaceChildren(el("div", { className: "grid" }, [
      el("div", {}, [section("Targets", [targetsForm(o)]),
        section("What counts as cash, buffer, tax vault and delivery income", [choicesForm(o.choices, o.taxes.vault)], "mac-only")]),
      el("div", { className: "mac-only" }, [...(o.loans.length ? [section("Loan rates", [loansForm(o.loans)])] : []),
        section("Debt plan", [planForm(o.debt_plan)])])]));
  } catch (e) { toast(e.message, true); }
}

document.addEventListener("DOMContentLoaded", load);
