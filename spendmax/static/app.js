// Shared helpers for SpendMax pages. Build DOM with textContent only:
// merchant and institution names come from outside and must never be HTML.

// [path, label, icon as 20x20 stroke paths]; a plain string starts a group
const NAV = [
  ["/", "Overview", "M3 9.5 10 3.5l7 6M5 8.5V16h10V8.5"],
  ["/forecast", "Forecast", "M3 6.5h4v4h4v3h3v-6h3M3 16.5h14"],
  ["/#bills", "Bills", "M5 2.5h10v15l-2.5-1.8L10 17.5l-2.5-1.8L5 17.5ZM7.5 7h5M7.5 10.5h5"],
  ["/spending", "Spending", "M10 3v7l5 5M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14Z"],
  ["/transactions", "Transactions", "M4 6h12M4 10h12M4 14h8"],
  ["/cards", "Cards", "M3 5.5h14v9H3ZM3 8.5h14M5.5 12h3"],
  ["/debt", "Debt", "M3.5 5.5 8 10l3-3 5.5 6.5M16.5 9.5v4h-4"],
  ["/rewards", "Rewards", "m10 3 2.1 4.4 4.9.6-3.6 3.3.9 4.8-4.3-2.4-4.3 2.4.9-4.8L3 8l4.9-.6Z"],
  "Setup",
  ["/categories", "Categories", "M3.5 3.5h6l7 7-6 6-7-7ZM6.8 6.8h.01"],
  ["/rules", "Rules", "M4 5h7M4 10h12M4 15h5M14 3v4M7 13v4"],
  ["/link", "Accounts", "M3 8 10 4l7 4ZM5 8v6M10 8v6M15 8v6M3 16h14"],
  ["/settings", "Settings", "M3 6.5h8M15 6.5h2M3 13.5h2M9 13.5h8M13 4.5v4M7 11.5v4"],
];

// On a phone these sit in the bottom bar; the rest are under More.
const TABS = ["/", "/transactions", "/spending", "/rewards"];
const MORE_ICON = "M5 10h.01M10 10h.01M15 10h.01";

function icon(path) {
  const ns = "http://www.w3.org/2000/svg";
  const root = document.createElementNS(ns, "svg");
  root.setAttribute("viewBox", "0 0 20 20");
  root.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(ns, "path");
  p.setAttribute("d", path);
  root.append(p);
  return root;
}

function renderNav() {
  const nav = el("nav", {}, [el("span", { className: "brand", textContent: "SpendMax" })]);
  for (const entry of NAV) {
    if (typeof entry === "string") { nav.append(el("span", { className: "heading", textContent: entry })); continue; }
    const [href, label, path] = entry;
    const link = el("a", { href, className: TABS.includes(href) ? "tab" : "extra" }, [icon(path), label]);
    nav.append(link);
  }
  const more = el("button", { type: "button", className: "more" }, [icon(MORE_ICON), "More"]);
  // Bills is a section of the Overview, so which link is current can change without a page load.
  const markCurrent = () => {
    const here = location.pathname + (location.pathname === "/" && location.hash === "#bills" ? "#bills" : "");
    for (const link of nav.querySelectorAll("a")) {
      const current = link.getAttribute("href") === here;
      link.classList.toggle("active", current);
      if (current) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
    }
    more.classList.toggle("active", !TABS.includes(here));
    nav.classList.remove("open");
    more.setAttribute("aria-expanded", "false");
  };
  markCurrent();
  addEventListener("hashchange", markCurrent);
  more.onclick = () => more.setAttribute("aria-expanded", String(nav.classList.toggle("open")));
  nav.append(more);
  const badge = el("span", { className: "tag" });
  nav.append(el("span", { className: "spacer" }), badge);
  api("/api/status").then(({ plaid_env, phone }) => {
    document.body.classList.toggle("on-phone", phone);
    badge.textContent = plaid_env === "production" ? "LIVE" : "SANDBOX";
    badge.className = plaid_env === "production" ? "tag live" : "tag";
  }).catch(() => {});
  document.body.prepend(nav);
  const toastBox = el("div", { id: "toast" });
  toastBox.setAttribute("role", "status");
  document.body.append(toastBox);
}

function el(tag, props = {}, children = []) {
  const node = Object.assign(document.createElement(tag), props);
  for (const c of children) node.append(c);
  return node;
}

async function api(path, { method = "GET", body } = {}) {
  const opts = { method };
  if (method === "GET") opts.signal = AbortSignal.timeout(20000);  // a sleeping Mac never answers
  if (body !== undefined) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts).catch(() => { throw new Error("Can't reach SpendMax. Is your Mac awake and online?"); });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail;
    throw new Error(data.error || detail || `HTTP ${res.status}`);
  }
  return data;
}

// Integer cents -> "$1,234.56" without float math.
function money(cents, { sign = false } = {}) {
  const neg = cents < 0;
  const abs = Math.abs(cents);
  const whole = Math.floor(abs / 100).toLocaleString("en-US");
  const frac = String(abs % 100).padStart(2, "0");
  return `${neg ? "-" : sign && cents > 0 ? "+" : ""}$${whole}.${frac}`;
}

// A dollar figure with quiet cents that counts up the first time it's shown.
const counted = new Set();
const calm = matchMedia("(prefers-reduced-motion: reduce)");

function figure(cents, key, className = "value") {
  const digits = el("span", { ariaHidden: "true" });
  const draw = (c) => { const text = money(c); digits.replaceChildren(text.slice(0, -3), el("small", { textContent: text.slice(-3) })); };
  draw(cents);  // the real number is there from the start, so nothing depends on the animation
  if (!calm.matches && !counted.has(key)) {
    const start = performance.now(), length = 750;
    const step = (now) => {
      const t = Math.min(1, Math.max(0, now - start) / length);
      draw(t < 1 ? Math.round(cents * (1 - (1 - t) ** 3)) : cents);
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  counted.add(key);
  // Screen readers get the final number once, never the counting.
  return el("div", { className: `${className} figure` }, [el("span", { className: "sr-only", textContent: money(cents) }), digits]);
}

// A form that saves only when you press its button. The line beside the button always
// says where things stand: not saved yet, saved, or what went wrong. send(changed) gets
// the fields that differ from what was last saved, and returns the text to confirm with.
function saveForm(fields, layout, send, { label = "Save" } = {}) {
  const value = (i) => i.type === "checkbox" ? i.checked : i.value;
  const read = () => Object.fromEntries(Object.entries(fields).map(([name, i]) => [name, value(i)]));
  let saved = read();
  const button = el("button", { className: "primary", textContent: label, disabled: true });
  const state = el("span", { className: "save-state" });
  state.setAttribute("role", "status");
  const say = (text, kind = "") => { state.textContent = text; state.className = `save-state ${kind}`; };
  const changed = () => { const now = read(); return Object.fromEntries(Object.entries(now).filter(([name, v]) => v !== saved[name])); };
  const form = el("form", { noValidate: true }, [...layout, el("div", { className: "row save-row" }, [button, state])]);
  const check = () => {
    const dirty = Object.keys(changed()).length > 0;
    button.disabled = !dirty;
    say(dirty ? "Not saved yet" : "", dirty ? "amber" : "");
  };
  form.addEventListener("input", check);
  form.addEventListener("change", check);
  form.onsubmit = async (e) => {
    e.preventDefault();
    const body = changed();
    if (button.disabled || !Object.keys(body).length) return;
    button.disabled = true;
    say("Saving…");
    try {
      const text = await send(body);
      saved = { ...saved, ...body };
      check();  // anything typed while it was saving still counts as unsaved
      if (button.disabled) say(`✓ ${text}`, "pos");
    } catch (err) { button.disabled = false; say(`Not saved: ${err.message}`, "neg"); }
  };
  return form;
}

// Integer cents -> "12.34" for an input field.
function moneyInput(cents) {
  if (!cents) return "";
  return `${cents < 0 ? "-" : ""}${Math.floor(Math.abs(cents) / 100)}.${String(Math.abs(cents) % 100).padStart(2, "0")}`;
}

// Plaid codes <-> readable names: FOOD_AND_DRINK_GROCERIES <-> "Food and drink: Groceries".
const PLAID_PRIMARY = ["BANK_FEES", "ENTERTAINMENT", "FOOD_AND_DRINK", "GENERAL_MERCHANDISE", "GENERAL_SERVICES",
  "GOVERNMENT_AND_NON_PROFIT", "HOME_IMPROVEMENT", "INCOME", "LOAN_PAYMENTS", "MEDICAL", "PERSONAL_CARE",
  "RENT_AND_UTILITIES", "TRANSFER_IN", "TRANSFER_OUT", "TRANSPORTATION", "TRAVEL"];

function plaidLabel(code) {
  if (!code) return "";
  const words = (c) => { const t = c.toLowerCase().replaceAll("_", " "); return (t.charAt(0).toUpperCase() + t.slice(1)).replace(/\b(tv|atm)\b/gi, (w) => w.toUpperCase()); };
  const primary = PLAID_PRIMARY.find((p) => code === p || code.startsWith(p + "_"));
  if (!primary || code === primary) return words(code);
  return `${words(primary)}: ${words(code.slice(primary.length + 1))}`;
}

// Accepts a readable name or a raw code.
function plaidCode(text) {
  return text.trim().toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}

function plaidOptions(codes) {
  return codes.map((c) => el("option", { value: plaidLabel(c) }));
}

function shortDate(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

let toastTimer;
function toast(text, isError = false) {
  const t = document.getElementById("toast");
  t.textContent = text;
  t.className = "show" + (isError ? " error" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.className = isError ? "error" : ""), isError ? 5000 : 2000);
}

function thisMonth() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function monthLabel(month) {
  const [y, m] = month.split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString("en-US", { month: "long", year: "numeric" });
}

// ?month=YYYY-MM in the URL, defaulting to the current month.
function currentMonthParam() {
  const m = new URLSearchParams(location.search).get("month");
  return /^\d{4}-(0[1-9]|1[0-2])$/.test(m || "") ? m : thisMonth();
}

function setMonthParam(month) {
  const url = new URL(location.href);
  url.searchParams.set("month", month);
  history.replaceState(null, "", url);
}

function shiftMonth(month, delta) {
  const [y, m] = month.split("-").map(Number);
  const total = y * 12 + (m - 1) + delta;
  return `${Math.floor(total / 12)}-${String((total % 12) + 1).padStart(2, "0")}`;
}

// Month switcher: ‹ December 2026 ›
function monthSwitcher(month, onChange) {
  const label = el("strong", { textContent: monthLabel(month) });
  return el("div", { className: "switcher" }, [
    el("button", { textContent: "‹", title: "Previous month", onclick: () => onChange(shiftMonth(month, -1)) }),
    label,
    el("button", { textContent: "›", title: "Next month", onclick: () => onChange(shiftMonth(month, 1)) }),
  ]);
}

// --- notices shared by the Overview and Spending pages ---

function setupNotices(categories, items, reload) {
  const out = [];
  if (!items.length) out.push(el("div", { className: "notice" }, [
    "Welcome! Start by linking a bank account. ", el("a", { href: "/link", textContent: "Go to Accounts →" })]));
  if (!categories.some((c) => c.kind !== "payment")) {
    const btn = el("button", { className: "primary", textContent: "Create default categories" });
    btn.onclick = async () => {
      try { await api("/api/categories/seed", { method: "POST" }); toast("Default categories created"); reload(); }
      catch (e) { toast(e.message, true); }
    };
    out.push(el("div", { className: "notice" }, [
      el("p", { textContent: "No categories yet. Start with a default set that sorts your transactions for you (you can edit everything), or build your own on the Categories page.", style: "margin-top:0" }), btn]));
  }
  return out;
}

function syncProblemNotices(items) {
  const broken = items.filter((i) => i.last_sync_error);
  if (!broken.length) return [];
  return [el("div", { className: "notice" }, [
    `Sync problem with ${broken.map((i) => i.institution_name || "an institution").join(", ")}. `,
    el("a", { href: "/link", textContent: "Fix on the Accounts page →" })])];
}

function uncategorizedNotice(u, month) {
  const n = u.count;
  const sides = [u.in_cents && `${money(u.in_cents)} in`, u.out_cents && `${money(u.out_cents)} out`].filter(Boolean).join(", ");
  return el("div", { className: "notice" }, [
    `${n} uncategorized transaction${n > 1 ? "s" : ""} (${sides}) in ${monthLabel(month)} ${n > 1 ? "aren't" : "isn't"} counted as income or spending yet. `,
    el("a", { href: `/transactions?month=${month}&uncategorized=1`, textContent: "Categorize →" })]);
}

function ago(iso) {
  const mins = Math.round((Date.now() - Date.parse(iso)) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  if (mins < 48 * 60) return `${Math.round(mins / 60)}h ago`;
  return `${Math.round(mins / 1440)} days ago`;
}

// "Synced 2h ago", amber once it's over 24 hours old, beside the Sync button on pages that have one.
async function showSyncStatus() {
  const box = document.getElementById("synced");
  if (!box) return;
  const { sync } = await api("/api/items");
  if (!sync) { box.textContent = ""; return; }
  const last = sync.last_synced_at ? `ynced ${ago(sync.last_synced_at)}` : "";
  const text = { failed: `Last sync failed${last && ` · s${last}`}`, never: "Not fully synced yet" }[sync.state] || `S${last}`;
  box.textContent = text;
  box.className = `sub ${{ failed: "neg", stale: "amber", never: "amber" }[sync.state] || ""}`;
}

async function syncNow(button) {
  button.disabled = true;
  const old = button.textContent;
  button.textContent = "Syncing…";
  try {
    const { results, balance_errors } = await api("/api/sync", { method: "POST" });
    const failed = results.filter((r) => r.error);
    const added = results.reduce((n, r) => n + r.added, 0);
    if (failed.length) toast(`Sync failed for ${failed.map((r) => `${r.institution_name}: ${r.error}`).join(", ")}`, true);
    else if (balance_errors.length) toast(`Balances not updated for ${balance_errors.map((e) => `${e.institution_name}: ${e.error}`).join(", ")}`, true);
    else toast(results.length ? `Synced: ${added} new transactions` : "No linked accounts yet");
    return results;
  } catch (e) {
    toast(`Sync failed: ${e.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = old;
    showSyncStatus().catch(() => {});
  }
}

document.addEventListener("DOMContentLoaded", () => {
  renderNav();
  const update = () => showSyncStatus().catch(() => {});  // the page's own loading reports errors
  update();
  setInterval(() => { if (!document.hidden) update(); }, 5 * 60000);  // so an open page doesn't keep saying "just now"
});
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

// The Home Screen app stays open in the background, so refresh it after a while away.
let hiddenAt = 0;
document.addEventListener("visibilitychange", () => {
  if (document.hidden) { hiddenAt = Date.now(); return; }
  const typing = document.activeElement?.matches("input, select, textarea");
  if (matchMedia("(display-mode: standalone)").matches && !typing && hiddenAt && Date.now() - hiddenAt > 5 * 60000) location.reload();
});
