// Shared helpers for SpendMax pages. Build DOM with textContent only:
// merchant and institution names come from outside and must never be HTML.

const NAV = [
  ["/", "Budget"], ["/transactions", "Transactions"], ["/categories", "Categories"],
  ["/cards", "Cards"], ["/rewards", "Rewards"], ["/link", "Accounts"],
];

function renderNav() {
  const nav = document.createElement("nav");
  const inner = el("div", { className: "inner" }, [el("span", { className: "brand", textContent: "SpendMax" })]);
  for (const [href, label] of NAV) {
    inner.append(el("a", { href, textContent: label, className: location.pathname === href ? "active" : "" }));
  }
  inner.append(el("span", { className: "spacer" }));
  const badge = el("span", { className: "tag" });
  inner.append(badge);
  api("/api/status").then(({ plaid_env }) => {
    badge.textContent = plaid_env === "production" ? "LIVE" : "SANDBOX";
    badge.className = plaid_env === "production" ? "tag live" : "tag";
  }).catch(() => {});
  nav.append(inner);
  document.body.prepend(nav);
  document.body.append(el("div", { id: "toast" }));
}

function el(tag, props = {}, children = []) {
  const node = Object.assign(document.createElement(tag), props);
  for (const c of children) node.append(c);
  return node;
}

async function api(path, { method = "GET", body } = {}) {
  const opts = { method };
  if (body !== undefined) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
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

// Integer cents -> "12.34" for an input field.
function moneyInput(cents) {
  if (!cents) return "";
  return `${cents < 0 ? "-" : ""}${Math.floor(Math.abs(cents) / 100)}.${String(Math.abs(cents) % 100).padStart(2, "0")}`;
}

function signClass(cents) {
  return cents < 0 ? "neg" : cents > 0 ? "pos" : "muted";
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
  return el("div", { className: "row" }, [
    el("button", { textContent: "‹", title: "Previous month", onclick: () => onChange(shiftMonth(month, -1)) }),
    label,
    el("button", { textContent: "›", title: "Next month", onclick: () => onChange(shiftMonth(month, 1)) }),
  ]);
}

async function syncNow(button) {
  button.disabled = true;
  const old = button.textContent;
  button.textContent = "Syncing…";
  try {
    const { results } = await api("/api/sync", { method: "POST" });
    const failed = results.filter((r) => r.error);
    const added = results.reduce((n, r) => n + r.added, 0);
    if (failed.length) toast(`Sync failed for ${failed.map((r) => `${r.institution_name}: ${r.error}`).join(", ")}`, true);
    else toast(results.length ? `Synced: ${added} new transactions` : "No linked accounts yet");
    return results;
  } catch (e) {
    toast(`Sync failed: ${e.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = old;
  }
}

document.addEventListener("DOMContentLoaded", renderNav);
