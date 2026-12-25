let month = currentMonthParam();
const byId = (id) => document.getElementById(id);
const previewBox = byId("preview");

// Any change makes an open preview out of date, so remove it (and its Apply button).
function clearPreview() { previewBox.replaceChildren(); }

function drawSwitcher() {
  setMonthParam(month);
  byId("switcher").replaceChildren(monthSwitcher(month, (m) => { month = m; clearPreview(); drawSwitcher(); }));
}

async function run(action) {
  try { await action(); } catch (e) { toast(e.message, true); }
}

function target(r) {
  if (r.lookup_only) return `Card lookup only: ${plaidLabel(r.reward_category)}`;
  return r.action === "review" ? "Needs review" : r.action === "payment" ? "Card payment" : r.category_name;
}

function when(r) {
  const direction = { any: "", in: "money in", out: "money out" }[r.direction];
  const scope = { any: "", cash: "bank accounts", card: "cards" }[r.scope];
  return [direction, scope].filter(Boolean).join(", ") || "always";
}

async function load() {
  const [{ rules, enabled }, { categories }] = await Promise.all([api("/api/merchant-rules"), api("/api/categories")]);
  const drafts = rules.filter((r) => !r.active).length;
  byId("draftCount").textContent = drafts ? `${drafts} draft rule${drafts > 1 ? "s" : ""} not applied yet`
    : enabled ? "All rules are applied" : "No rules yet";
  const select = byId("rTarget");
  const chosen = select.value;
  select.replaceChildren(el("option", { value: "review", textContent: "Needs review" }), el("option", { value: "payment", textContent: "Card payment (find the card)" }),
    ...categories.filter((c) => !c.archived).map((c) => el("option", { value: String(c.id), textContent: c.name })));
  if (chosen) select.value = chosen;
  byId("rules").replaceChildren(...(rules.length ? rules.map((r) => el("tr", {}, [
    el("td", { textContent: r.match_on === "bank" ? `Bank's category: ${plaidLabel(r.pattern)}` : r.pattern }),
    el("td", { className: "muted", textContent: r.lookup_only ? "" : when(r) }),
    el("td", {}, [el("div", { textContent: target(r) }),
      ...(r.reward_category && !r.lookup_only ? [el("div", { className: "sub", textContent: `Card lookup: ${plaidLabel(r.reward_category)}` })] : [])]),
    el("td", {}, [el("span", { className: "tag", textContent: r.lookup_only ? "lookup" : r.active ? "active" : "draft" })]),
    el("td", { className: "num" }, [el("button", { textContent: "Delete", onclick: () => run(async () => {
      if (r.active && !confirm(`Delete the rule for ${r.pattern}? ${r.lookup_only ? "The card lookup will ask again." : "Its transactions are re-filed right away."}`)) return;
      await api(`/api/merchant-rules/${r.id}`, { method: "DELETE" });
      clearPreview(); await load();
    }) })]),
  ])) : [el("tr", {}, [el("td", { colSpan: 5, className: "muted", textContent: "No merchant rules yet. Add one above or import a file." })])]));
}

function transactionTable(rows, columns) {
  return el("div", { className: "panel" }, [el("table", {}, [
    el("thead", {}, [el("tr", {}, ["Date", "Description", "Account", ...columns.map((c) => c[0]), "Amount"].map((h) =>
      el("th", { className: h === "Amount" ? "num" : "", textContent: h })))]),
    el("tbody", {}, rows.map((t) => el("tr", {}, [
      el("td", { className: "nowrap muted", textContent: shortDate(t.date) }),
      el("td", {}, [el("div", { textContent: t.merchant_name || t.name }), ...(t.merchant_name ? [el("div", { className: "sub", textContent: t.name })] : [])]),
      el("td", { className: "muted", textContent: t.account_name }),
      ...columns.map(([, value]) => el("td", {}, value(t))),
      el("td", { className: `num ${t.amount_cents < 0 ? "pos" : ""}`, textContent: money(-t.amount_cents, { sign: true }) }),
    ]))),
  ])]);
}

function renderPreview(p) {
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const apply = el("button", { className: "primary", textContent: "Apply rules" });
  apply.onclick = () => run(async () => {
    apply.disabled = true;
    try {
      const { changed } = await api("/api/merchant-rules/apply", { method: "POST" });
      clearPreview(); toast(`Applied. ${plural(changed, "transaction")} re-filed`); await load();
    } finally { apply.disabled = false; }
  });
  previewBox.replaceChildren(
    el("div", { className: "notice" }, [el("div", { className: "row" }, [
      el("span", { style: "flex:1", textContent: `Preview only, nothing has changed. In ${monthLabel(p.month)}: ${plural(p.changes.length, "change")}, ${p.review.length} left for review, `
        + `${p.kept_manual} picked by hand and kept. Applying also changes ${plural(p.other_months, "transaction")} in other months.` }),
      el("button", { textContent: "Close", onclick: clearPreview }), apply])]),
    el("div", { className: "stats" }, [["Income now", p.income.before], ["Income after", p.income.after]].map(([label, cents]) =>
      el("div", { className: "stat" }, [el("div", { className: "label", textContent: label }), el("div", { className: `value ${cents < 0 ? "neg" : ""}`, textContent: money(cents) })]))),
    el("h2", { textContent: `Changes (${p.changes.length})` }),
    ...(p.changes.length ? [
      el("p", { className: "muted", textContent: p.by_category.map((c) => `${c.name || "Needs review"} ${c.count}`).join(" · ") }),
      transactionTable(p.changes, [
        ["Now", (t) => [el("span", { className: "muted", textContent: t.from || "Uncategorized" })]],
        ["After", (t) => [el("div", { textContent: t.to || "Needs review" }), el("div", { className: "sub", textContent: t.reason })]]])]
      : [el("p", { className: "muted", textContent: "No changes this month." })]),
    el("h2", { textContent: `Left for you to review (${p.review.length})` }),
    ...(p.review.length ? [transactionTable(p.review, [["Why", (t) => [el("span", { className: "muted", textContent: t.reason })]]])]
      : [el("p", { className: "muted", textContent: "Nothing to review." })]),
  );
}

byId("newRule").addEventListener("submit", (e) => { e.preventDefault(); run(async () => {
  const to = byId("rTarget").value;
  const action = ["review", "payment"].includes(to) ? to : "category";
  await api("/api/merchant-rules", { method: "POST", body: { pattern: byId("rPattern").value, direction: byId("rDirection").value,
    scope: byId("rScope").value, action, category_id: action === "category" ? Number(to) : null } });
  byId("rPattern").value = ""; clearPreview(); toast("Draft added"); await load();
}); });

byId("importBtn").addEventListener("click", () => byId("file").click());
byId("file").addEventListener("change", (e) => run(async () => {
  const [file] = e.target.files;
  if (!file) return;
  const csv = await file.text();
  e.target.value = "";
  const r = await api("/api/merchant-rules/import", { method: "POST", body: { csv } });
  clearPreview(); toast(`Imported ${r.rules} draft rules, ${r.created.length} new categories, ${r.renamed.length} renamed`); await load();
}));
byId("previewBtn").addEventListener("click", (e) => run(async () => {
  e.target.disabled = true;
  try { renderPreview(await api(`/api/merchant-rules/preview/${month}`, { method: "POST" })); } finally { e.target.disabled = false; }
}));
document.addEventListener("DOMContentLoaded", () => { drawSwitcher(); run(load); });
