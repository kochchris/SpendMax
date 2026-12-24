const syncButton = document.getElementById("sync");

function ago(iso) {
  if (!iso) return "never synced";
  const mins = Math.round((Date.now() - Date.parse(iso)) / 60000);
  if (mins < 1) return "synced just now";
  if (mins < 60) return `synced ${mins} min ago`;
  if (mins < 48 * 60) return `synced ${Math.round(mins / 60)} h ago`;
  return `synced ${Math.round(mins / 1440)} days ago`;
}

// Linking a bank twice would count (and bill) its transactions twice. A second
// login at the same bank is fine, so ask rather than refuse.
async function okToLink(name) {
  const key = (s) => (s || "").trim().toLowerCase();
  if (!key(name)) return true;
  const { items } = await api("/api/items");
  if (!items.some((i) => key(i.institution_name) === key(name))) return true;
  return confirm(`${name} is already linked. Linking the same accounts again counts their transactions twice, and Plaid may bill you twice.\n\n`
    + "Continue only if this is a different login. To fix a broken connection, cancel and use Reconnect.");
}

// Open Plaid Link with a token; onSuccess runs after a completed flow.
function openLink(link_token, onSuccess) {
  Plaid.create({
    token: link_token,
    onSuccess,
    onExit: (err) => { if (err) toast(`Link exited: ${err.error_code}`, true); },
  }).open();
}

async function linkNew() {
  try {
    const { link_token } = await api("/api/link-token", { method: "POST", body: {} });
    openLink(link_token, async (public_token, metadata) => {
      try {
        if (!(await okToLink(metadata?.institution?.name))) { toast("Not linked"); return; }
        const { item } = await api("/api/exchange", { method: "POST", body: { public_token } });
        toast(`Linked ${item.institution_name || "institution"}. Syncing…`);
        await syncNow(syncButton);
      } catch (e) { toast(`Linking problem: ${e.message}`, true); }
      await refreshItems();  // even after an error: the bank may have been saved
    });
  } catch (e) { toast(`Could not start Link: ${e.message}`, true); }
}

async function reconnect(item) {
  try {
    const { link_token } = await api(`/api/items/${item.id}/link-token`, { method: "POST", body: {} });
    openLink(link_token, async () => {
      toast("Reconnected. Syncing…");
      await syncNow(syncButton);
      await refreshItems();
    });
  } catch (e) { toast(`Could not start reconnect: ${e.message}`, true); }
}

async function removeItem(item) {
  const name = item.institution_name || "this institution";
  if (!confirm(`Unlink ${name}? Its accounts and transactions are deleted from SpendMax and access is revoked at Plaid.`)) return;
  try { await api(`/api/items/${item.id}`, { method: "DELETE" }); toast(`Unlinked ${name}`); }
  catch (e) { toast(e.message, true); }
  await refreshItems();
}

async function refreshItems() {
  const { items } = await api("/api/items");
  const box = document.getElementById("items");
  box.replaceChildren();
  if (!items.length) {
    box.append(el("div", { className: "notice", textContent: "No linked institutions yet. Click \u201cLink a bank account\u201d to connect one through Plaid." }));
  }
  for (const item of items) {
    const status = el("span", {
      className: item.last_sync_error ? "neg" : "muted",
      textContent: item.last_sync_error ? `last sync failed: ${item.last_sync_error}` : ago(item.last_synced_at),
    });
    const actions = [];
    if (item.last_sync_error) actions.push(el("button", { className: "primary mac-only", textContent: "Reconnect", onclick: () => reconnect(item) }));
    actions.push(el("button", { className: "danger mac-only", textContent: "Unlink", onclick: () => removeItem(item) }));
    box.append(el("div", { className: "card" }, [
      el("div", { className: "row" }, [
        el("strong", { style: "font-size:1.1rem", textContent: item.institution_name || "Unknown institution" }), status,
        el("span", { style: "flex:1" }), ...actions,
      ]),
      el("div", { className: "muted", textContent: item.accounts.join(" · ") || "No accounts" }),
    ]));
  }
}

document.getElementById("link").addEventListener("click", linkNew);
syncButton.addEventListener("click", async () => { await syncNow(syncButton); await refreshItems(); });
document.addEventListener("DOMContentLoaded", () => refreshItems().catch((e) => toast(e.message, true)));
