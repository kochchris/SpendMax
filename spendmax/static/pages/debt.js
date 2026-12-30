// Shows what you owe. This page only reads: nothing here saves or syncs.

const percent = (x10) => `${Math.floor(x10 / 10)}.${x10 % 10}%`;
const rate = (x100) => `${x100 / 100}%`;
const days = (n) => n === 0 ? "today" : n === 1 ? "1 day" : `${n} days`;
const sub = (text, className = "sub") => el("div", { className, textContent: text });

function section(title, children) {
  return el("section", { className: "card" }, [el("h2", { textContent: title }), ...children]);
}

function hero(d) {
  const { total, utilization: u } = d;
  const lines = [`${money(total.cards_cents)} on cards + ${money(total.loans_cents)} in loans`];
  if (u.x10 !== null) lines.push(`${percent(u.x10)} of ${money(u.limit_cents)} in card limits used`);
  return el("section", { className: "card hero" }, [
    el("div", { className: "label", textContent: "Total debt" }),
    el("div", { className: "value", textContent: total.cents === null ? "—" : money(total.cents) }),
    ...(total.cents === null ? [] : lines.map((t) => el("div", { className: "muted", textContent: t }))),
    ...(total.missing.length ? [sub(`Not included, no balance yet: ${total.missing.join(", ")}`, "sub amber")] : []),
    ...(u.missing.some((n) => !total.missing.includes(n))
      ? [sub(`Not in the percentage, no limit: ${u.missing.filter((n) => !total.missing.includes(n)).join(", ")}`)] : [])]);
}

function tile(label, value, notes) {
  return el("div", { className: "stat" }, [el("div", { className: "label", textContent: label }),
    el("div", { className: "value", textContent: value }), ...notes.map((t) => el("div", { className: "note", textContent: t }))]);
}

function tiles(d) {
  const { interest, buffer: b, decision } = d;
  const short = b.cents === null ? null : b.target_cents - b.cents;
  return el("div", { className: "stats" }, [
    tile("Estimated interest a month", interest.cents || !interest.unknown.length ? money(interest.cents) : "—", [
      "Balance × APR ÷ 12. 0% offers count as zero.",
      ...(interest.unknown.length ? [`At least this much: APR unknown for ${interest.unknown.join(", ")}`] : [])]),
    tile("Buffer", b.cents === null ? "—" : money(b.cents), [
      b.cents === null ? "No balance yet, or no buffer account chosen" : short > 0 ? `${money(short)} to go of ${money(b.target_cents)}` : `Target of ${money(b.target_cents)} met`]),
    tile("Refinance decision", decision.days_left < 0 ? "Date passed" : decision.days_left ? days(decision.days_left) : "Today", [longDate(decision.date)]),
  ]);
}

function source(d) {
  const when = d.as_of ? `as of ${shortDate(d.as_of)}` : "no balance yet";
  const text = `${d.manual ? "manual, " : d.kind === "loan" ? "loan, " : ""}${when}`;
  return sub(d.stale ? `${text} · over 14 days old` : text, d.stale || !d.as_of ? "sub amber" : "sub");
}

function aprCell(d) {
  if (d.promo_end_date) return [el("div", { textContent: "0%" }), sub(`until ${shortDate(d.promo_end_date)}`)];
  return d.rate_x100 === null ? [sub("APR unknown", "sub amber")] : [rate(d.rate_x100)];
}

function debtTable(d) {
  const head = [["Card or loan", ""], ["Balance", "num"], ["APR", "num"], ["Interest/mo", "num"], ["Used", "num wide-only"]];
  const row = (x) => el("tr", {}, [
    el("td", {}, [el("div", { textContent: x.name }), source(x)]),
    el("td", { className: "num", textContent: x.balance_cents === null ? "—" : money(x.balance_cents) }),
    el("td", { className: "num" }, aprCell(x)),
    el("td", { className: "num", textContent: x.interest_cents === null ? "—" : money(x.interest_cents) }),
    el("td", { className: "num wide-only", textContent: x.utilization_x10 === null ? "—" : percent(x.utilization_x10) })]);
  return el("section", { className: "panel" }, [
    el("table", { className: "debts" }, [el("thead", {}, [el("tr", {}, head.map(([textContent, className]) => el("th", { textContent, className })))]),
      el("tbody", {}, d.debts.map(row))]),
    ...(d.paid_off.length ? [el("p", { className: "sub", style: "margin:.7rem 1rem", textContent: `Nothing owed: ${d.paid_off.join(", ")}` })] : [])]);
}

// Each card's bar, with a line at every threshold and what it takes to get under it.
function thresholds(d) {
  const cards = d.debts.filter((x) => x.utilization_x10 !== null).sort((a, b) => b.utilization_x10 - a.utilization_x10);
  if (!cards.length) return [];
  const marks = cards[0].to_get_under.map((t) => t.percent);
  return [section("Getting under each line", [
    ...cards.map((x) => {
      const bar = meter(x.utilization_x10 / 1000, { over: x.utilization_x10 >= 10 * Math.max(...marks), label: `${x.name}: ${percent(x.utilization_x10)} used` });
      bar.classList.add("tall", "marked");
      bar.append(...marks.map((p) => el("i", { style: `left:${p}%` })));
      const left = x.to_get_under.filter((t) => t.cents > 0);
      return el("div", { className: "threshold" }, [
        el("div", { className: "row" }, [el("strong", { className: "grow", textContent: x.name }), el("span", { textContent: `${percent(x.utilization_x10)} of ${money(x.limit_cents)}` })]),
        bar, sub(left.length ? `To get under: ${left.map((t) => `${t.percent}% ${money(t.cents)}`).join(" · ")}` : `Under ${Math.min(...marks)}%`)]);
    }),
    el("p", { className: "sub", style: "margin-bottom:0", textContent: `Lines are at ${marks.toReversed().map((p) => `${p}%`).join(", ")}.` })])];
}

function queue(d) {
  return section("Payoff order", [
    el("ol", { className: "steps" }, d.queue.map((s) => el("li", {}, [
      el("div", { className: "row" }, [el("strong", { className: "grow", textContent: s.label }),
        el("span", { className: s.done ? "pos" : "", textContent: s.done ? "✓ Done" : s.cents === null ? "—" : money(s.cents) })]),
      ...(s.parts.length === 1 && s.parts[0].name === "Buffer" && s.cents !== null ? [] : s.parts.map((p) =>
        sub(p.cents === null ? `${p.name}: unknown` : p.cents ? `${p.name}: ${money(p.cents)}` : `${p.name}: done`))),
      ...(s.note ? [sub(s.note, "sub amber")] : [])]))),
    el("p", { className: "sub", style: "margin-bottom:0", textContent: "Your order, for reference. Change it on your Mac, in the Overview's Settings." })]);
}

function timeline(d) {
  const events = [
    ...d.promos.map((p) => ({ date: p.date, days: p.days_left, title: `${p.name}: 0% ends`,
      note: `${p.balance_cents === null ? "Balance unknown" : `${money(p.balance_cents)} left to pay`}, then ${p.apr_after_x100 === null ? "APR unknown" : rate(p.apr_after_x100)}` })),
    { date: d.decision.date, days: d.decision.days_left, title: "Refinance decision", note: "", decision: true },
  ].filter((e) => e.days >= 0).sort((a, b) => a.date.localeCompare(b.date) || (a.decision ? -1 : 1));
  return section("0% offers ending", [
    ...(d.promos.length ? [] : [el("p", { className: "muted", textContent: "No 0% offers are running on a card with a balance." })]),
    el("ol", { className: "timeline" }, events.map((e) => el("li", { className: e.decision ? "decision" : "" }, [
      el("div", { className: "row" }, [el("strong", { className: "grow", textContent: e.title }), el("span", { textContent: e.days ? `${days(e.days)} left` : "today" })]),
      sub([longDate(e.date), e.note].filter(Boolean).join(" · "))])))]);
}

async function load() {
  try {
    const d = await api("/api/debt");
    document.getElementById("content").replaceChildren(hero(d), tiles(d),
      ...(d.debts.length ? [debtTable(d)] : [el("p", { className: "muted", textContent: "No card or loan has a balance." })]),
      el("div", { className: "grid" }, [el("div", {}, [queue(d), timeline(d)]), el("div", {}, thresholds(d))]));
  } catch (e) { toast(e.message, true); }
  loadHistory();
}

document.addEventListener("DOMContentLoaded", load);
