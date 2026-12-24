const KIND_LABEL = { expense: "Expense", income: "Income", excluded: "Not counted", payment: "Card payment" };
let categories = [];

async function patch(id, body) {
  try { await api(`/api/categories/${id}`, { method: "PATCH", body }); toast("Saved"); }
  catch (e) { toast(e.message, true); }
  load();
}

function editable(value, onSave, placeholder = "") {
  const input = el("input", { value: value || "", placeholder, maxLength: 60, className: "quiet" });
  input.addEventListener("change", () => onSave(input.value));
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") input.blur(); });
  return input;
}

// After linking a card that already had an unlinked bucket, fold the two together.
function mergeSelect(c) {
  const linked = categories.filter((o) => o.card_account_id);
  const sel = el("select", {}, [el("option", { value: "", textContent: "Now linked? Merge into…" }),
    ...linked.map((o) => el("option", { value: String(o.id), textContent: o.name }))]);
  sel.onchange = async () => {
    const into = linked.find((o) => String(o.id) === sel.value);
    if (into && confirm(`Merge ${c.name} into ${into.name}? This can't be undone.`)) {
      try { await api(`/api/categories/${c.id}/merge`, { method: "POST", body: { into_id: into.id } }); toast("Merged"); }
      catch (e) { toast(e.message, true); }
    }
    load();
  };
  return sel;
}

function renderCategories() {
  const body = document.getElementById("cats");
  body.replaceChildren();
  if (!categories.length) {
    body.append(el("tr", {}, [el("td", { colSpan: 4, className: "muted", textContent: "No categories yet. Add one above, or create the defaults from the Overview." })]));
  }
  for (const c of categories) {
    const kind = el("select", { disabled: c.archived || Boolean(c.card_account_id) });
    for (const k of Object.keys(KIND_LABEL)) kind.append(el("option", { value: k, textContent: KIND_LABEL[k] }));
    kind.value = c.kind;
    kind.onchange = () => patch(c.id, { kind: kind.value });
    const archive = el("button", { textContent: c.archived ? "Restore" : "Archive" });
    archive.onclick = () => patch(c.id, { archived: !c.archived });
    const actions = c.card_account_id ? [el("span", { className: "muted", textContent: "linked card" })] : [archive];
    if (c.kind === "payment" && !c.card_account_id) actions.push(" ", mergeSelect(c));
    body.append(el("tr", { className: c.archived ? "muted" : "" }, [
      el("td", {}, [editable(c.name, (v) => patch(c.id, { name: v }))]),
      el("td", {}, [editable(c.group_name, (v) => patch(c.id, { group_name: v }), "Ungrouped")]),
      el("td", {}, [kind]),
      el("td", {}, actions),
    ]));
  }
  const groups = [...new Set(categories.map((c) => c.group_name).filter(Boolean))];
  document.getElementById("groups").replaceChildren(...groups.map((g) => el("option", { value: g })));
  document.getElementById("ruleCat").replaceChildren(
    ...categories.filter((c) => !c.archived).map((c) => el("option", { value: String(c.id), textContent: c.name })));
}

function renderRules(rules, plaidCats) {
  const body = document.getElementById("rules");
  body.replaceChildren();
  if (!rules.length) body.append(el("tr", {}, [el("td", { colSpan: 3, className: "muted", textContent: "No rules yet." })]));
  for (const r of rules) {
    const del = el("button", { textContent: "Delete" });
    del.onclick = async () => {
      try { await api(`/api/rules/${encodeURIComponent(r.plaid_category)}`, { method: "DELETE" }); toast("Rule deleted"); }
      catch (e) { toast(e.message, true); }
      load();
    };
    body.append(el("tr", {}, [el("td", {}, [el("span", { textContent: plaidLabel(r.plaid_category), title: r.plaid_category })]), el("td", { textContent: r.category_name }), el("td", {}, [del])]));
  }
  document.getElementById("plaidCats").replaceChildren(...plaidOptions(plaidCats));
}

async function load() {
  try {
    const [cats, rules] = await Promise.all([api("/api/categories"), api("/api/rules")]);
    categories = cats.categories;
    renderCategories();
    renderRules(rules.rules, rules.plaid_categories);
  } catch (e) { toast(e.message, true); }
}

document.getElementById("newCat").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/categories", { method: "POST", body: {
      name: document.getElementById("newName").value,
      group_name: document.getElementById("newGroup").value || null,
      kind: document.getElementById("newKind").value,
    }});
    e.target.reset(); toast("Category added"); load();
  } catch (err) { toast(err.message, true); }
});

document.getElementById("newRule").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/rules", { method: "PUT", body: {
      plaid_category: plaidCode(document.getElementById("ruleKey").value),
      category_id: Number(document.getElementById("ruleCat").value),
    }});
    document.getElementById("ruleKey").value = ""; toast("Rule saved"); load();
  } catch (err) { toast(err.message, true); }
});

document.addEventListener("DOMContentLoaded", load);
