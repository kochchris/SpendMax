let month = currentMonthParam();
const onlyUncat = document.getElementById("onlyUncat");
onlyUncat.checked = new URLSearchParams(location.search).get("uncategorized") === "1";
let categories = [];
let names = {};  // includes archived categories

function syncUrl() {
  setMonthParam(month);
  const url = new URL(location.href);
  if (onlyUncat.checked) url.searchParams.set("uncategorized", "1"); else url.searchParams.delete("uncategorized");
  history.replaceState(null, "", url);
}

async function load() {
  syncUrl();
  document.getElementById("switcher").replaceChildren(monthSwitcher(month, (m) => { month = m; load(); }));
  try {
    const [cats, txns] = await Promise.all([
      api("/api/categories"),
      api(`/api/transactions/${month}?uncategorized=${onlyUncat.checked}`),
    ]);
    names = Object.fromEntries(cats.categories.map((c) => [c.id, c.name]));
    const open = cats.categories.filter((c) => !c.archived);
    categories = [...open.filter((c) => c.kind === "income"), ...open.filter((c) => c.kind !== "income")];
    render(txns.transactions);
  } catch (e) { toast(e.message, true); }
}

function categorySelect(t) {
  const sel = el("select");
  sel.append(el("option", { value: "auto", textContent: t.category_manual ? "Auto (use rules)" : `Auto: ${names[t.category_id] || "uncategorized"}` }));
  let group;
  let parent = sel;
  for (const c of categories) {
    const g = c.kind === "expense" ? (c.group_name || "Ungrouped") : c.kind === "income" ? "Income" : c.kind === "payment" ? "Card payments" : "Not counted";
    if (g !== group) { group = g; parent = el("optgroup", { label: g }); sel.append(parent); }
    parent.append(el("option", { value: String(c.id), textContent: c.name }));
  }
  if (t.category_manual && !categories.some((c) => c.id === t.category_id)) {
    sel.append(el("option", { value: String(t.category_id), textContent: `${names[t.category_id] || "?"} (archived)` }));
  }
  sel.value = t.category_manual ? String(t.category_id) : "auto";
  sel.onchange = async () => {
    const category_id = sel.value === "auto" ? null : Number(sel.value);
    try { await api(`/api/transactions/${t.id}/category`, { method: "PUT", body: { category_id } }); load(); }
    catch (e) { toast(e.message, true); }
  };
  return sel;
}

function render(txns) {
  const body = document.getElementById("rows");
  body.replaceChildren();
  if (!txns.length) {
    body.append(el("tr", {}, [el("td", { colSpan: 6, className: "muted", textContent: onlyUncat.checked ? "Nothing uncategorized this month." : "No transactions this month." })]));
    return;
  }
  for (const t of txns) {
    const desc = el("td", {}, [el("div", { textContent: t.merchant_name || t.name })]);
    if (t.merchant_name && t.merchant_name !== t.name) desc.append(el("div", { className: "sub", textContent: t.name }));
    if (t.pending) desc.firstChild.append(" ", el("span", { className: "tag", textContent: "pending" }));
    const catCell = el("td", {}, [categorySelect(t)]);
    if (t.category_manual) catCell.append(" ", el("span", { className: "tag", textContent: "manual" }));
    body.append(el("tr", {}, [
      el("td", { className: "nowrap muted", textContent: shortDate(t.date), title: t.date }),
      desc,
      el("td", { className: "muted", textContent: t.account_name }),
      el("td", { className: "sub", textContent: plaidLabel(t.plaid_category) }),
      catCell,
      el("td", { className: `num ${t.amount_cents < 0 ? "pos" : ""}`, textContent: money(-t.amount_cents, { sign: true }) }),
    ]));
  }
}

onlyUncat.addEventListener("change", load);
document.getElementById("sync").addEventListener("click", async (e) => { await syncNow(e.target); load(); });
document.addEventListener("DOMContentLoaded", load);
