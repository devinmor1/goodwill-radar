/* Goodwill Radar PWA: vanilla JS, no build step. */
(() => {
"use strict";
const $app = document.getElementById("app");
const $tabbar = document.getElementById("tabbar");
const state = { group: "", q: "", sort: "", meta: null, settings: null, lastView: "resale" };

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const money = (v, d = 0) => v === null || v === undefined || isNaN(v) ? "—" : (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString("en-US", {minimumFractionDigits: d, maximumFractionDigits: d});
const pct = v => v === null || v === undefined ? "—" : Math.round(v * 100) + "%";
const toast = msg => { const t = document.createElement("div"); t.className = "toast"; t.textContent = msg; document.body.appendChild(t); setTimeout(() => t.remove(), 2600); };

async function api(path, opts = {}) {
  const o = { headers: {}, credentials: "same-origin", ...opts };
  if (o.body && typeof o.body !== "string") { o.body = JSON.stringify(o.body); o.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, o);
  if (r.status === 401) { renderLogin(); throw new Error("login required"); }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.detail) || ("HTTP " + r.status));
  return data;
}

function timeLeft(h) {
  if (h === null || h === undefined) return "";
  if (h <= 0) return "Ended";
  if (h < 1) return Math.max(1, Math.round(h * 60)) + "m";
  if (h < 24) { const mins = Math.round(h * 60), H = Math.floor(mins / 60), M = mins % 60; return H + "h" + (M ? " " + M + "m" : ""); }
  return Math.floor(h / 24) + "d " + Math.round(h % 24) + "h";
}

const ICON = {
  radar: `<svg class="logo" viewBox="0 0 32 32" fill="none"><circle cx="16" cy="16" r="14" stroke="#ffb547" stroke-width="2"/><circle cx="16" cy="16" r="8.5" stroke="#ffb547" stroke-opacity=".55" stroke-width="2"/><path d="M16 16 27 9" stroke="#ffb547" stroke-width="2.4" stroke-linecap="round"/><circle cx="21.5" cy="12.5" r="2.4" fill="#43d17a"/></svg>`,
  back: `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 18l-6-6 6-6"/></svg>`,
  refresh: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/></svg>`,
};
const MENU = [
  ["search", "Search the store", "Search all of ShopGoodwill, save searches, set them to repeat", "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM21 21l-4.3-4.3"],
  ["today", "Today's discoveries", "Everything relevant found in the last 24 hours", "M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1"],
  ["bulk", "Local bulk lots", "San Diego pickup lots and collections", "M3 7l9-4 9 4-9 4-9-4zM3 12l9 4 9-4M3 17l9 4 9-4"],
  ["saved", "Saved items", "Your saved and favorited auctions", "M6 3h12v18l-6-4-6 4z"],
  ["bids", "Bid manager", "Max bids, bid windows, spending limits", "M14 4l6 6M4 20l7-7M9 9l6 6M12 6l6 6-3 3-6-6z"],
  ["digest", "Daily digest", "Tonight's summary and past digests", "M4 5h16v14H4zM8 9h8M8 13h8M8 17h5"],
  ["history", "Auction history", "Relevant auctions that have closed", "M12 8v4l3 2M3.05 11a9 9 0 1 1 .5 4M3 4v5h5"],
  ["purchases", "Purchases & resales", "What you bought and what it sold for", "M3 3h2l2.4 12.4a2 2 0 0 0 2 1.6h7.7a2 2 0 0 0 2-1.5L21 8H6"],
  ["stats", "Performance & timing", "Realized profit, closing-time patterns", "M4 20V10M10 20V4M16 20v-7M22 20H2"],
  ["dismissed", "Dismissed", "Hidden items (restore anything)", "M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"],
  ["settings", "Settings", "Searches, thresholds, alerts, schedule", "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.6 1.6 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.6 1.6 0 0 0-1.8-.3 1.6 1.6 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.6 1.6 0 0 0-1-1.5 1.6 1.6 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.6 1.6 0 0 0 .3-1.8 1.6 1.6 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.6 1.6 0 0 0 1.5-1 1.6 1.6 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.6 1.6 0 0 0 1.8.3H9a1.6 1.6 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.6 1.6 0 0 0 1 1.5 1.6 1.6 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.6 1.6 0 0 0-.3 1.8V9a1.6 1.6 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.6 1.6 0 0 0-1.5 1z"],
  ["system", "System health", "Collection status, AI, budgets, backups", "M22 12h-4l-3 9L9 3l-3 9H2"],
];
const VIEWS = {
  resale: ["Resale flips", "Ranked by estimated net profit, confidence and time left"],
  personal: ["Wishlist", "Your interests, ranked by relevance, rarity and price"],
  local: ["San Diego pickup", "Every local pickup-only listing, evaluated"],
  ending: ["Ending soon", "Relevant auctions closing in the next 3 hours"],
  today: ["Today's discoveries", "Found in the last 24 hours"],
  bulk: ["Local bulk lots", "Lots and collections you can pick up in San Diego"],
  saved: ["Saved", "Saved and favorited auctions"],
  history: ["Auction history", "Relevant auctions that have closed"],
  purchases: ["Purchases & resales", "Track what you bought and sold"],
  dismissed: ["Dismissed", "Tap an item to restore it"],
};
const GROUP_LABELS = { "wu-tang": "Wu-Tang", "mac-miller": "Mac Miller", vinyl: "Vinyl", dj: "DJ gear", "ai-hardware": "AI hardware",
  "music-gear": "Music gear", cameras: "Cameras", sneakers: "Sneakers", sunglasses: "Sunglasses", golf: "Golf", bikes: "Bikes" };

// ---------------------------------------------------------------- router
window.addEventListener("hashchange", route);
async function route() {
  const h = location.hash.replace(/^#\/?/, "") || "resale";
  const [view, arg] = h.split("/");
  $tabbar.classList.remove("hidden");
  const tab = ["resale", "personal", "local", "ending"].includes(view) ? view : view === "item" ? state.lastView : "more";
  $tabbar.querySelectorAll("a").forEach(a => a.classList.toggle("on", a.dataset.tab === tab));
  window.scrollTo(0, 0);
  try {
    if (view === "item") return await renderItem(arg);
    if (view === "more") return renderMore();
    if (view === "bids") return await renderBids();
    if (view === "search") return await renderSearch(arg);
    if (view === "digest") return await renderDigest(arg);
    if (view === "stats") return await renderStats();
    if (view === "settings") return await renderSettings();
    if (view === "system") return await renderSystem();
    if (VIEWS[view]) { if (view !== state.lastView) { state.group = ""; state.q = ""; state.sort = ""; } state.lastView = view; return await renderFeed(view); }
    location.hash = "#/resale";
  } catch (e) { if (e.message !== "login required") $app.innerHTML = `<main><div class="empty"><h3>Something went wrong</h3>${esc(e.message)}</div></main>`; }
}

function header(title, sub, extra = "") {
  const m = state.meta || {};
  let pill = `<span class="pill"><span class="dot"></span>Off</span>`;
  if (m.paused) pill = `<span class="pill paused"><span class="dot"></span>Paused</span>`;
  else if (m.live) pill = `<span class="pill live"><span class="dot"></span>Live</span>`;
  else if (m.sample_mode) pill = `<span class="pill sample"><span class="dot"></span>Sample</span>`;
  return `<header class="top"><div class="brand">${ICON.radar}<h1><b class="gw">Goodwill </b><span>Radar</span></h1><div class="spacer"></div>
    <a href="#/system" style="text-decoration:none">${pill}</a>
    <button class="iconbtn" id="hdr-refresh" title="Refresh">${ICON.refresh}</button>
    <button class="btn sm primary" id="hdr-scan">Scan now</button></div>
    <div class="titlebar"><h2>${esc(title)}</h2></div>${sub ? `<div class="titlebar" style="margin-top:-6px"><span class="sub">${esc(sub)}</span></div>` : ""}${extra}</header>`;
}

function banners() {
  const m = state.meta || {};
  const out = [];
  if (m.paused) out.push(`<div class="banner hot"><b>Collection paused.</b> ${esc(m.pause_reason || "")} <a href="#/system">Review</a></div>`);
  if (!m.live && m.sample_mode) out.push(`<div class="banner warn"><b>You're looking at sample data.</b> These listings are made up to show how the app works. Turn on live collection in <a href="#/settings">Settings</a>.</div>`);
  else if (!m.live) out.push(`<div class="banner warn"><b>Live collection is off.</b> Turn it on in <a href="#/settings">Settings</a>.</div>`);
  if (m.live && !m.has_local_seller) out.push(`<div class="banner"><b>San Diego seller not set.</b> Paste your ShopGoodwill pickup-only search link in <a href="#/settings">Settings</a> so local listings get scanned.</div>`);
  if (m.last_success) {
    const age = (Date.now() - Date.parse(m.last_success)) / 36e5;
    if (m.live && age > 6) out.push(`<div class="banner"><b>Prices may be stale.</b> Last successful check ${Math.round(age)}h ago.</div>`);
  }
  return out.join("");
}

function setCounts() {
  const c = (state.meta && state.meta.counts) || {};
  for (const k of ["local", "ending"]) {
    const el = document.getElementById("c-" + k);
    if (!el) continue;
    el.textContent = c[k] || ""; el.classList.toggle("hidden", !c[k]);
  }
}

document.addEventListener("click", async e => {
  const t = e.target.closest("#hdr-refresh, #hdr-scan");
  if (!t) return;
  if (t.id === "hdr-refresh") { route(); return; }
  t.disabled = true;
  try {
    const r = await api("/api/system/scan-now", { method: "POST", body: { slot: "every_scan" } });
    const q = await api("/api/system").catch(() => null);
    const queued = q ? Object.values(q.queue || {}).reduce((a, b) => a + b, 0) : 0;
    const mins = q ? Math.round(queued * (state.settings?.request_spacing_seconds || 120) / 60) : 0;
    toast(r.enqueued.search + r.enqueued.local ? `Scan queued. ~${queued} searches, about ${mins} min. New finds appear as they come in.` : `Already scanning: ${queued} searches left (~${mins} min).`);
  } catch (err) { toast(err.message); }
  t.disabled = false;
});

// ---------------------------------------------------------------- feed
async function renderFeed(view) {
  const [title, sub] = VIEWS[view];
  const chips = view === "personal" ? `<div class="chips">${[["", "All"], ...Object.entries(GROUP_LABELS)].map(([g, l]) =>
      `<button class="chip ${state.group === g ? "on" : ""}" data-group="${g}">${esc(l)}</button>`).join("")}</div>` : "";
  const search = `<div class="searchbox"><input id="q" placeholder="Search titles" value="${esc(state.q)}" enterkeyhint="search">
    <select id="sort"><option value="">Best first</option><option value="profit">Net profit</option><option value="roi">ROI</option>
    <option value="ending">Ending soonest</option><option value="newest">Newest</option><option value="price">Lowest price</option></select></div>`;
  $app.innerHTML = header(title, sub, search + chips) + `<div id="banners"></div><main><div class="loading">Loading…</div></main>`;
  document.getElementById("sort").value = state.sort;
  const params = new URLSearchParams({ view, group: state.group, q: state.q, sort: state.sort });
  const data = await api("/api/feed?" + params);
  state.meta = data.meta; setCounts();
  $app.querySelector(".top").outerHTML = header(title, sub, search + chips);
  document.getElementById("sort").value = state.sort;
  document.getElementById("banners").innerHTML = banners();
  const main = $app.querySelector("main");
  main.innerHTML = data.items.length ? `<div class="feed">${data.items.map(i => cardHTML(i, view)).join("")}</div>` : emptyHTML(view);
  bindFeed(view);
}

function emptyHTML(view) {
  const m = state.meta || {};
  const tips = { local: m.has_local_seller ? "No San Diego pickup listings right now." : "Set the San Diego seller in Settings first.",
    ending: "Nothing relevant closes in the next 3 hours.", saved: "Tap Save on any listing to keep it here." };
  return `<div class="empty"><h3>Nothing here yet</h3>${esc(tips[view] || (m.live ? "New finds show up after the next scan." : "Live collection is off."))}</div>`;
}

function cardHTML(i, view) {
  const personalOnly = i.feeds.includes("personal") && !i.feeds.includes("resale");
  const soon = i.hours_left !== null && i.hours_left > 0 && i.hours_left <= 3;
  const net = i.net_profit;
  const netCls = net === null || net === undefined ? "dim" : net >= 0 ? "pos" : "neg";
  const maxBid = personalOnly ? i.personal_max_bid : i.max_bid;
  const comp = i.resale_value ? money(i.resale_value) : "—";
  const valLabel = { recent_sold: "Last sold", ai_estimate: "AI est.", asking: "Est. (asks)" }[i.value_basis] || "Resale";
  const m4 = personalOnly
    ? [["Bid", money(i.current_price, 2)], [valLabel, comp], ["Pay up to", maxBid !== null && maxBid !== undefined ? money(maxBid) : "—"], ["All-in", money(i.acquisition_cost)]]
    : [["Bid", money(i.current_price, 2)], [valLabel, comp], ["Max bid", maxBid !== null && maxBid !== undefined ? money(maxBid) : "—"], ["Net", net === null || net === undefined ? "—" : money(net)]];
  const img = i.image_url ? `background-image:url('${esc(i.image_url)}')` : "";
  return `<article class="card" data-id="${i.id}">
    <div class="row"><div class="thumb" style="${img}"><span class="cd ${soon ? "soon" : ""}">${esc(timeLeft(i.hours_left))}</span></div>
    <div class="body"><div class="t">${esc(i.title)}</div>
      ${i.identified ? `<div class="idp">AI: ${esc(i.identified)}${i.ai_confidence ? ` · ${pct(i.ai_confidence)}` : ""}</div>` : (i.visual_status === "not_visually_verified" ? `<div class="idp">Not visually verified</div>` : "")}
      <div class="badges">${i.badges.map(([t, c]) => `<span class="b ${c}">${esc(t)}</span>`).join("")}
        ${i.pickup_only ? "" : ""}${i.bid_status && ["approved", "simulated", "placed_manually"].includes(i.bid_status) ? `<span class="b local">Max ${money(i.bid_max)}</span>` : ""}
        ${i.saved ? `<span class="b">Saved</span>` : ""}</div>
    </div></div>
    <div class="metrics num">${m4.map(([k, v], ix) => `<div><div class="k">${k}</div><div class="v ${ix === 3 && !personalOnly ? netCls : ""}">${v}</div></div>`).join("")}</div>
    ${i.why ? `<div class="why" style="padding-top:9px">${esc(i.why)}</div>` : ""}
  </article>`;
}

function bindFeed(view) {
  $app.querySelectorAll(".card").forEach(c => c.onclick = () => location.hash = "#/item/" + c.dataset.id);
  $app.querySelectorAll(".chip").forEach(c => c.onclick = () => { state.group = c.dataset.group; renderFeed(view); });
  const q = document.getElementById("q");
  if (q) q.onkeydown = e => { if (e.key === "Enter") { state.q = q.value.trim(); renderFeed(view); } };
  const s = document.getElementById("sort");
  if (s) s.onchange = () => { state.sort = s.value; renderFeed(view); };
}

// ---------------------------------------------------------------- item detail
async function renderItem(id) {
  $app.innerHTML = `<main class="detail"><div class="loading">Loading…</div></main>`;
  const i = await api("/api/item/" + id);
  const e = i.economics || {}, v = i.valuation || {}, a = i.analysis || {};
  const personalOnly = i.feeds.includes("personal") && !i.feeds.includes("resale");
  const maxBid = personalOnly ? e.personal_max_bid : i.max_bid;
  const recent = i.resale_value ? money(i.resale_value) : "—";
  const recentLabel = { recent_sold: "Most recent sold", ai_estimate: "AI resale estimate", asking: "Est. resale (from asks)" }[i.value_basis] || "Resale value";
  const evidenceNote = v.evidence_type === "sold" ? `${v.n} verified sale${v.n === 1 ? "" : "s"}${v.window_days ? `, last ${v.window_days} days` : ""}`
    : v.evidence_type === "asking" ? `${v.n || ""} eBay asks, median ${money(v.median)}` : v.evidence_type === "ai_estimate" ? `range ${money(v.ai_low)} to ${money(v.ai_high)}` : "no comps yet";
  const comps = (v.comps || []).slice().sort((x, y) => (y.date || "").localeCompare(x.date || ""));
  $app.innerHTML = `<main class="detail">
    <button class="back" onclick="history.length>1?history.back():location.hash='#/resale'">${ICON.back} Back</button>
    <div class="hero" style="${i.image_url ? `background-image:url('${esc(i.image_url)}')` : ""}"></div>
    <div class="dtitle">${esc(i.title)}</div>
    <div class="dsub">${esc(i.cat_full || "")} · ${i.pickup_only ? "Pickup only" : "Ships"}${i.is_local ? " · San Diego" : ""} · closes ${esc(i.end_pacific || "?")} PT (${esc(timeLeft(i.hours_left))})${i.stale_price ? " · <b style='color:var(--warn)'>price may be stale</b>" : ""}</div>
    <div class="badges">${i.badges.map(([t, c]) => `<span class="b ${c}">${esc(t)}</span>`).join("")}</div>
    <div class="bigstats num">
      <div class="stat"><div class="k">Current bid</div><div class="v">${money(i.current_price, 2)}</div><div class="s">${i.num_bids} bid${i.num_bids === 1 ? "" : "s"} · next min ${money(i.minimum_bid, 2)}</div></div>
      <div class="stat"><div class="k">${recentLabel}</div><div class="v">${recent}</div><div class="s">${i.value_basis === "recent_sold" && v.most_recent_date ? esc(v.most_recent_date) + (v.n > 1 ? ` · ${v.n} sales, median ${money(v.median)}` : "") : esc(evidenceNote)}</div></div>
      <div class="stat ${!personalOnly && i.net_profit > 0 ? "hl" : ""}"><div class="k">${personalOnly ? "Typical price" : "Est. net profit"}</div>
        <div class="v ${personalOnly ? "" : (i.net_profit > 0 ? "pos" : i.net_profit < 0 ? "neg" : "")}">${personalOnly ? money(v.median) : money(i.net_profit)}</div>
        <div class="s">${personalOnly ? "median of sales" : `ROI ${pct(i.roi)} · resale ${money(i.resale_value)}`}</div></div>
      <div class="stat"><div class="k">${personalOnly ? "Pay up to" : "Max bid"}</div><div class="v">${maxBid !== null && maxBid !== undefined ? money(maxBid) : "—"}</div>
        <div class="s">${personalOnly ? `${Math.round((state.settings?.personal_discount_target || .3) * 100)}% under typical` : `keeps $${Math.round(state.settings?.min_profit || 100)}+ profit & ${Math.round((state.settings?.min_roi || .3) * 100)}% ROI`}</div></div>
    </div>
    <div class="actions">
      ${i.url ? `<a class="btn primary" href="${esc(i.url)}" target="_blank" rel="noopener">Open on ShopGoodwill</a>` : `<span class="btn" title="Sample items have no real listing">Sample item</span>`}
      ${v.sold_search_url || i.sold_search_url ? `<a class="btn" href="${esc(v.sold_search_url || i.sold_search_url)}" target="_blank" rel="noopener">eBay sold</a>` : ""}
      <button class="btn ${i.saved ? "on" : ""}" data-act="${i.saved ? "unsave" : "save"}">${i.saved ? "Saved" : "Save"}</button>
      <button class="btn ${i.favorite ? "on" : ""}" data-act="${i.favorite ? "unfavorite" : "favorite"}">${i.favorite ? "★ Favorite" : "☆ Favorite"}</button>
      ${i.dismissed ? `<button class="btn" data-act="undismiss">Restore</button>` : `<button class="btn danger" data-act="dismiss">Dismiss</button>`}
      <button class="btn" data-act="${i.archived ? "unarchive" : "archive"}">${i.archived ? "Unarchive" : "Archive"}</button>
    </div>

    <section class="panel"><h3>Bid</h3>
      <div class="note" style="margin-bottom:10px">${esc(i.bid_advice)}</div>
      <div class="form"><div class="row2">
        <label class="f">Your max bid<input class="inp num" id="bid-max" inputmode="decimal" value="${maxBid ? Math.max(maxBid, 0) : ""}"></label>
        <label class="f">Mode<select class="inp" id="bid-mode"><option value="assisted">Assisted (reminders)</option><option value="manual">Manual</option><option value="auto">Auto (simulation only)</option></select></label>
      </div><div class="note" id="bid-total"></div>
      <div class="actions" style="margin:0"><button class="btn good" id="bid-go">Set max bid</button>
      ${i.url ? `<button class="btn" id="bid-copy">Copy amount & open auction</button>` : ""}</div>
      ${(i.bids || []).length ? `<div class="note">Plans: ${i.bids.map(b => `${esc(b.status)} ${money(b.max_bid, 2)}`).join(" · ")}</div>` : ""}
      </div></section>

    <section class="panel"><h3>Why this showed up</h3>
      <div>${esc(i.why || "Matched your search profiles.")}</div>
      ${i.gpu ? `<div class="note" style="margin-top:8px">GPU check: ${esc(i.gpu.model || "unrecognized model")} · ${i.gpu.vram_gb ? i.gpu.vram_gb + "GB VRAM" : "VRAM unknown"} · ${i.gpu.meets_16gb ? "meets 16GB+" : "does NOT meet 16GB or unverified"}</div>` : ""}
    </section>

    <section class="panel"><h3>What the AI saw <span class="tag">${esc(a.model_used || "")}</span></h3>
      ${a.visual_status === "done" ? `
      <div class="kv"><div class="k">Identified</div><div>${esc(a.identified_product || "unknown")}${a.confidence ? ` <span class="note">(${pct(a.confidence)} confidence)</span>` : ""}</div>
      ${a.condition ? `<div class="k">Condition</div><div>${esc(a.condition)}${a.untested ? " · untested" : ""}</div>` : ""}
      ${a.observations ? `<div class="k">Notes</div><div>${esc(a.observations)}</div>` : ""}</div>
      ${(a.items_found || []).length ? `<h4 style="margin:12px 0 6px;font-size:13px;color:var(--muted)">Items spotted in the lot</h4><ul class="clean">${a.items_found.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
      ${(a.alternatives || []).length ? `<div class="note" style="margin-top:8px">Could also be: ${a.alternatives.map(esc).join("; ")}</div>` : ""}
      ${a.needs_more_photos ? `<div class="note" style="margin-top:8px;color:var(--warn)">Needs more photos to confirm. Check the full gallery on ShopGoodwill.</div>` : ""}`
      : `<div class="note">${a.visual_status === "not_visually_verified" ? "Not visually verified: the photo couldn't be analyzed." : a.visual_status === "skipped" ? "Skipped photo analysis (low text score)." : "Photo analysis pending."}</div>`}
      ${i.url ? `<div class="actions" style="margin:10px 0 0"><button class="btn sm" id="reanalyze">Re-run photo analysis</button><button class="btn sm" id="escalate">Ask stronger model</button></div>` : ""}
    </section>

    ${(a.risks || []).length ? `<section class="panel"><h3>Risks</h3><ul class="clean">${a.risks.map(r => `<li>${esc(r)}</li>`).join("")}</ul></section>` : ""}

    <section class="panel"><h3>Valuation <span class="tag">${esc((v.source || "none").toUpperCase())} · ${esc(v.confidence || "")}</span></h3>
      <div class="note" style="margin-bottom:10px">${esc(v.method_note || "Not valued yet.")}${v.query ? ` Search: “${esc(v.query)}”.` : ""}</div>
      ${v.ai_likely ? `<div class="stat" style="margin-bottom:12px"><div class="k">AI resale estimate <span class="b muted">not a sale</span></div>
        <div class="v num">${money(v.ai_likely)} <span class="note">(${money(v.ai_low)} to ${money(v.ai_high)})</span></div>
        <div class="s">${esc(v.ai_note || "")}</div></div>` : ""}
      ${v.n ? `<div class="kv num"><div class="k">Median</div><div>${money(v.median)}</div><div class="k">Average</div><div>${money(v.mean)}</div>
        <div class="k">Range</div><div>${money(v.low)} to ${money(v.high)}</div><div class="k">Value used</div><div><b>${money(i.resale_value)}</b> <span class="note">${esc({ recent_sold: "most recent sale", ai_estimate: "AI estimate", asking: "from asking prices" }[i.value_basis] || "")}</span></div>
        ${v.as_is_value ? `<div class="k">As-is (untested)</div><div>${money(v.as_is_value)}</div>` : ""}<div class="k">Liquidity</div><div>${esc(v.liquidity || "")}</div></div>` : ""}
      ${comps.length ? `<table class="comps num" style="margin-top:12px"><tr><th>Price</th><th>Date</th><th>Comparable</th></tr>${comps.slice(0, 15).map(c =>
        `<tr><td class="p">${money(c.price, 2)}${c.evidence === "asking" ? " <span class='b warn'>asking</span>" : ""}</td><td>${esc(c.date || "—")}</td>
        <td>${c.url ? `<a href="${esc(c.url)}" target="_blank" rel="noopener">${esc((c.title || "").slice(0, 70))}</a>` : esc((c.title || "").slice(0, 70))}
        <div class="note">${esc(c.source || "")}${c.condition ? " · " + esc(c.condition) : ""}${c.best_offer ? " · Best Offer" : ""}</div></td></tr>`).join("")}</table>` : ""}
      <details style="margin-top:12px"><summary class="note" style="cursor:pointer">Add a sold comp you found</summary>
        <div class="form" style="margin-top:10px"><div class="row2"><label class="f">Sold price<input class="inp" id="mc-price" inputmode="decimal"></label>
        <label class="f">Sold date<input class="inp" id="mc-date" type="date"></label></div>
        <label class="f">Link (optional)<input class="inp" id="mc-url" placeholder="https://www.ebay.com/itm/..."></label>
        <label class="f">Type<select class="inp" id="mc-type"><option value="sold">Sold (completed sale)</option><option value="asking">Asking price (not a sale)</option></select></label>
        <button class="btn good" id="mc-add">Add comp</button>
        ${(i.manual_comps || []).map(c => `<div class="note">${money(c.price, 2)} ${esc(c.sold_date || "")} ${esc(c.evidence_type)} <a href="#" data-delcomp="${c.id}">remove</a></div>`).join("")}</div></details>
      ${i.url ? `<div class="actions" style="margin:10px 0 0"><button class="btn sm" id="revalue">Refresh value</button>${v.sold_search_url ? `<a class="btn sm" href="${esc(v.sold_search_url)}" target="_blank" rel="noopener">See eBay sold prices</a>` : ""}</div>` : ""}
    </section>

    ${(e.lines || []).length ? `<section class="panel"><h3>Profit math <span class="tag">${esc(e.channel || "")}</span></h3>
      <table class="calc num">${e.lines.map(l => `<tr class="${l.total ? "total" : ""}"><td>${esc(l.label)}</td><td>${money(l.amount, 2)}</td></tr>`).join("")}</table>
      ${e.as_is_net_profit !== null && e.as_is_net_profit !== undefined ? `<div class="note" style="margin-top:8px">If it turns out not to work (sold as-is): net ${money(e.as_is_net_profit)}</div>` : ""}
      ${e.max_bid_for_high ? `<div class="note">Max bid to keep $${Math.round(state.settings?.high_profit || 200)} profit: ${money(e.max_bid_for_high)}</div>` : ""}
    </section>` : ""}

    <section class="panel"><h3>Notes & tracking</h3><div class="form">
      <textarea class="inp" id="notes" placeholder="Your notes">${esc(i.notes || "")}</textarea>
      <div class="actions" style="margin:0"><button class="btn sm" id="save-notes">Save notes</button></div>
      <div class="row2"><label class="f">Bought for (bid)<input class="inp" id="p-price" inputmode="decimal"></label><label class="f">Extra costs (tax, ship…)<input class="inp" id="p-costs" inputmode="decimal"></label></div>
      <button class="btn sm" id="mark-purchased">${i.purchased ? "Update purchase" : "Mark purchased"}</button>
      <div class="row2"><label class="f">Resold for<input class="inp" id="r-rev" inputmode="decimal"></label><label class="f">Selling costs<input class="inp" id="r-costs" inputmode="decimal"></label></div>
      <button class="btn sm" id="mark-resold">Mark resold</button>
    </div></section>
    <div class="note" style="margin:16px 0 30px">Item #${i.id} · first seen ${esc((i.first_seen || "").replace("T", " ").replace("Z", " UTC"))}${i.is_sample ? " · SAMPLE DATA, not a real listing" : ""}</div>
  </main>`;
  bindItem(i, maxBid);
}

function bindItem(i, maxBid) {
  const act = async (body) => { await api(`/api/item/${i.id}/action`, { method: "POST", body }); };
  $app.querySelectorAll("[data-act]").forEach(b => b.onclick = async () => { await act({ action: b.dataset.act }); toast("Done"); renderItem(i.id); });
  const mode = document.getElementById("bid-mode");
  if (mode && state.settings) mode.value = state.settings.default_bid_mode || "assisted";
  const go = document.getElementById("bid-go");
  if (go) go.onclick = async () => {
    try {
      const r = await api("/api/bids", { method: "POST", body: { listing_id: i.id, max_bid: document.getElementById("bid-max").value, mode: mode.value } });
      toast(r.status === "simulated" ? "Simulation set (no real bid)" : "Max bid set. You'll get reminders.");
      renderItem(i.id);
    } catch (e) { toast(e.message); }
  };
  const cp = document.getElementById("bid-copy");
  if (cp) cp.onclick = async () => { const v = document.getElementById("bid-max").value; try { await navigator.clipboard.writeText(v); toast("Copied $" + v); } catch (_) {} window.open(i.url, "_blank", "noopener"); };
  const bind = (id, fn) => { const el = document.getElementById(id); if (el) el.onclick = fn; };
  bind("save-notes", async () => { await act({ action: "note", value: document.getElementById("notes").value }); toast("Saved"); });
  bind("mark-purchased", async () => { await act({ action: "purchased", price: document.getElementById("p-price").value, costs: document.getElementById("p-costs").value }); toast("Marked purchased"); });
  bind("mark-resold", async () => { await act({ action: "resold", revenue: document.getElementById("r-rev").value, costs: document.getElementById("r-costs").value }); toast("Marked resold"); });
  bind("mc-add", async () => {
    try { await api(`/api/item/${i.id}/comp`, { method: "POST", body: { price: document.getElementById("mc-price").value, sold_date: document.getElementById("mc-date").value,
      url: document.getElementById("mc-url").value, evidence_type: document.getElementById("mc-type").value } }); toast("Comp added"); renderItem(i.id); } catch (e) { toast(e.message); } });
  $app.querySelectorAll("[data-delcomp]").forEach(a => a.onclick = async ev => { ev.preventDefault(); await api(`/api/item/${i.id}/comp/${a.dataset.delcomp}`, { method: "DELETE" }); renderItem(i.id); });
  bind("revalue", async () => { toast("Checking comps…"); try { const r = await api(`/api/item/${i.id}/revalue`, { method: "POST" }); toast(`Done (${r.soldcomps.used}/${r.soldcomps.cap} SoldComps lookups this month)`); renderItem(i.id); } catch (e) { toast(e.message); } });
  bind("reanalyze", async () => { toast("Analyzing photo…"); const r = await api(`/api/item/${i.id}/reanalyze`, { method: "POST", body: {} }); toast(r.ok ? "Updated" : r.error); renderItem(i.id); });
  bind("escalate", async () => { toast("Asking stronger model…"); const r = await api(`/api/item/${i.id}/reanalyze`, { method: "POST", body: { escalate: true } }); toast(r.ok ? "Updated" : r.error); renderItem(i.id); });
}

// ---------------------------------------------------------------- more menu
function renderMore() {
  $app.innerHTML = header("More", "") + `<div id="banners">${banners()}</div><main><section class="panel menu">${MENU.map(([k, t, s, d]) =>
    `<a href="#/${k}"><span class="ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg></span><span>${esc(t)}<small>${esc(s)}</small></span><span class="chev">›</span></a>`).join("")}
    </section><div class="actions"><button class="btn sm" id="logout">Log out</button></div></main>`;
  document.getElementById("logout").onclick = async () => { await api("/api/logout", { method: "POST" }); renderLogin(); };
}

// ---------------------------------------------------------------- store search + saved searches
const CAD_LABEL = { none: "Just once", daily: "Every day", twice_daily: "Twice a day", every_scan: "Every scan (4x a day)" };
async function renderSearch(sid) {
  const d = await api("/api/searches");
  const cur = sid ? d.searches.find(s => s.id === sid) : null;
  const box = `<div class="searchbox"><input id="sq" placeholder="Search all of ShopGoodwill" value="${esc(cur ? cur.text : "")}" enterkeyhint="search">
    <button class="btn sm primary" id="sgo">Search</button></div>`;
  const cadSel = (s) => `<select class="inp sm" style="width:auto;flex:0 0 auto;max-width:44%;padding:8px 10px" data-cad="${esc(s.id)}">${d.cadences.map(c => `<option value="${c}" ${s.cadence === c ? "selected" : ""}>${CAD_LABEL[c]}</option>`).join("")}</select>`;
  const list = d.searches.length ? `<section class="panel"><h3>Your searches</h3>${d.searches.slice().reverse().map(s => `
      <div class="bidrow" style="align-items:center;gap:8px"><a href="#/search/${esc(s.id)}" style="flex:1 1 0;min-width:0;font-weight:650;text-decoration:none;color:inherit;overflow:hidden;text-overflow:ellipsis">${esc(s.text)}
        <div class="note">${s.open_items} open item${s.open_items === 1 ? "" : "s"}</div></a>
        ${cadSel(s)}<button class="btn sm danger" data-del="${esc(s.id)}">✕</button></div>`).join("")}
      <div class="note" style="margin-top:8px">Repeating searches run with your scheduled scans. Each one is a single request, spaced out like the rest.</div></section>` : "";
  $app.innerHTML = header(cur ? cur.text : "Search the store", cur ? (CAD_LABEL[cur.cadence] || "") : "All of ShopGoodwill, not just San Diego", box) +
    `<div id="banners">${banners()}</div><main>${d.live ? "" : `<div class="note" style="margin:10px 0;color:var(--warn)">Live collection is off, so searches wait until you turn it on in Settings.</div>`}<div id="sres"></div>${list}</main>`;
  const go = async () => {
    const text = document.getElementById("sq").value.trim(); if (!text) return;
    try { const r = await api("/api/searches", { method: "POST", body: { text } });
      toast(r.queued ? "Searching. Results show up in a minute or two." : "Already searching for that.");
      location.hash = "#/search/" + r.search.id; } catch (e) { toast(e.message); } };
  document.getElementById("sgo").onclick = go;
  document.getElementById("sq").onkeydown = e => { if (e.key === "Enter") go(); };
  $app.querySelectorAll("[data-cad]").forEach(el => el.onchange = async () => { await api("/api/searches/" + encodeURIComponent(el.dataset.cad), { method: "PUT", body: { cadence: el.value } }); toast(el.value === "none" ? "Won't repeat" : "Saved: " + CAD_LABEL[el.value]); });
  $app.querySelectorAll("[data-del]").forEach(el => el.onclick = async () => { await api("/api/searches/" + encodeURIComponent(el.dataset.del), { method: "DELETE" }); toast("Removed"); location.hash = "#/search"; renderSearch(); });
  if (cur) {
    const res = await api("/api/feed?" + new URLSearchParams({ view: "search", profile: cur.id, limit: 120 }));
    const save = cur.cadence === "none" ? `<div class="actions"><button class="btn good sm" id="ssave">Save &amp; repeat every day</button></div>` : "";
    document.getElementById("sres").innerHTML = save + (res.items.length ? `<div class="feed">${res.items.map(i => cardHTML(i, "search")).join("")}</div>`
      : `<div class="empty"><h3>Searching…</h3>Results show up after the next request goes out. Pull to refresh in a minute.</div>`);
    const sv = document.getElementById("ssave");
    if (sv) sv.onclick = async () => { await api("/api/searches/" + encodeURIComponent(cur.id), { method: "PUT", body: { cadence: "daily" } }); toast("Saved: every day"); renderSearch(cur.id); };
    $app.querySelectorAll(".card").forEach(c => c.onclick = () => location.hash = "#/item/" + c.dataset.id);
  }
}

// ---------------------------------------------------------------- bids
async function renderBids() {
  const d = await api("/api/bids");
  const L = d.limits;
  const active = d.bids.filter(b => ["approved", "simulated", "placed_manually"].includes(b.status));
  const past = d.bids.filter(b => !["approved", "simulated", "placed_manually"].includes(b.status));
  const row = b => `<div class="bidrow"><a class="thumb" href="#/item/${b.listing_id}" style="${b.image_url ? `background-image:url('${esc(b.image_url)}')` : ""}"></a>
    <div style="flex:1;min-width:0"><div style="font-weight:650;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(b.title)}</div>
    <div class="note num">Max ${money(b.max_bid, 2)} · all-in ${money(b.max_total, 2)} · now ${money(b.current_price, 2)} · ${esc(timeLeft(b.hours_left))}${b.end_pacific ? " (" + esc(b.end_pacific) + ")" : ""}</div>
    <div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap"><span class="status ${esc(b.status)}">${esc(b.status.replace("_", " "))}</span>
    ${b.status === "approved" ? `<button class="btn sm" data-open="${esc(b.item_url)}" data-amt="${b.max_bid}">Copy & open</button><button class="btn sm" data-placed="${b.id}">I placed it</button>` : ""}
    ${["approved", "simulated", "placed_manually"].includes(b.status) ? `<button class="btn sm danger" data-cancel="${b.id}">Cancel</button>` : ""}</div></div></div>`;
  $app.innerHTML = header("Bid manager", "") + `<main>
    <section class="panel"><div class="kv num"><div class="k">Committed now</div><div><b>${money(d.committed, 2)}</b> of ${money(L.max_concurrent_committed)}</div>
      <div class="k">Spent today</div><div>${money(d.spent_today, 2)} of ${money(L.daily_spending_limit)}</div>
      <div class="k">Per-item cap</div><div>${money(L.per_item_max_total_default)} all-in</div>
      <div class="k">Default mode</div><div>${esc(L.default_bid_mode)}</div></div>
      <div class="note" style="margin-top:10px">${esc(d.auto_submission)}</div>
      <div class="switch" style="margin-top:6px"><div class="lbl">Emergency stop<small>Cancels every pending plan and blocks new ones</small></div><input type="checkbox" class="tg" id="estop" ${L.emergency_stop ? "checked" : ""}></div>
    </section>
    <section class="panel"><h3>Active</h3>${active.length ? active.map(row).join("") : `<div class="note">No active max bids. Set one from any listing.</div>`}</section>
    ${past.length ? `<section class="panel"><h3>Past</h3>${past.slice(0, 30).map(row).join("")}</section>` : ""}
    <section class="panel"><h3>Audit log</h3>${d.audit.length ? d.audit.map(a => `<div class="note mono">${esc(a.ts)} · ${esc(a.action)} · #${esc(a.listing_id ?? "")} ${esc(a.detail || "")}</div>`).join("") : `<div class="note">Empty</div>`}</section></main>`;
  $app.querySelectorAll("[data-cancel]").forEach(b => b.onclick = async () => { await api(`/api/bids/${b.dataset.cancel}/cancel`, { method: "POST" }); renderBids(); });
  $app.querySelectorAll("[data-placed]").forEach(b => b.onclick = async () => { await api(`/api/bids/${b.dataset.placed}/placed`, { method: "POST" }); renderBids(); });
  $app.querySelectorAll("[data-open]").forEach(b => b.onclick = async () => { try { await navigator.clipboard.writeText(b.dataset.amt); toast("Copied $" + b.dataset.amt); } catch (_) {} window.open(b.dataset.open, "_blank", "noopener"); });
  document.getElementById("estop").onchange = async e => { await api("/api/emergency-stop", { method: "POST", body: { on: e.target.checked } }); toast(e.target.checked ? "Emergency stop ON" : "Emergency stop off"); renderBids(); };
}

// ---------------------------------------------------------------- digest
async function renderDigest(day) {
  const d = await api("/api/digest" + (day ? "?day=" + encodeURIComponent(day) : ""));
  const sec = (title, items, show = it => it.net_profit != null ? `net ${money(it.net_profit)}` : "") => items && items.length ? `<div class="dsec"><h4>${esc(title)}</h4>${items.map(it =>
    `<a class="mini" href="#/item/${it.id}"><span class="thumb" style="${it.image_url ? `background-image:url('${esc(it.image_url)}')` : ""}"></span>
     <span style="min-width:0"><div class="tt">${esc(it.title)}${it.is_sample ? " <span class='b sample'>SAMPLE</span>" : ""}</div><div class="ss num">${money(it.price, 2)} · ${esc(it.end_pacific || "")} ${esc(show(it))}</div></span></a>`).join("")}</div>` : "";
  $app.innerHTML = header("Daily digest", d.day) + `<main>
    <div class="searchbox"><select id="dday" class="inp">${[d.day, ...d.days.filter(x => x !== d.day)].map(x => `<option>${esc(x)}</option>`).join("")}</select></div>
    <section class="panel">${sec("Best resale finds today", d.best_resale)}${sec("San Diego pickup", d.best_local)}${sec("New wishlist matches", d.new_personal, () => "")}
    ${sec("New Wu-Tang", d.new_wu_tang, () => "")}${sec("New Mac Miller", d.new_mac_miller, () => "")}${sec("Your saved auctions", d.saved, () => "")}
    ${sec("Closing in the next 36 hours", d.closing_soon)}${sec("Completed", d.completed, () => "")}${sec("Missed opportunities", d.missed)}${sec("Worth watching tomorrow", d.tomorrow)}
    ${[d.best_resale, d.best_local, d.new_personal, d.saved, d.closing_soon].every(x => !x || !x.length) ? `<div class="note">Nothing to report yet.</div>` : ""}</section></main>`;
  document.getElementById("dday").onchange = e => location.hash = "#/digest/" + e.target.value;
}

// ---------------------------------------------------------------- stats
async function renderStats() {
  const d = await api("/api/stats");
  const p = d.performance, c = d.closing, t = p.totals;
  const maxH = Math.max(1, ...Object.values(c.by_hour_pacific));
  const maxR = Math.max(1, ...Object.values(c.relevant_by_hour));
  const bars = (obj, max, cls) => `<div class="bars ${cls}">${Array.from({ length: 24 }, (_, h) => `<div title="${h}:00 · ${obj[h] || 0}" style="height:${((obj[h] || 0) / max) * 100}%"></div>`).join("")}</div>
    <div class="bars-x">${Array.from({ length: 24 }, (_, h) => `<span>${h % 3 === 0 ? (h % 12 || 12) + (h < 12 ? "a" : "p") : ""}</span>`).join("")}</div>`;
  $app.innerHTML = header("Performance & timing", "") + `<main>
    <div class="bigstats num"><div class="stat"><div class="k">Realized profit</div><div class="v ${t.realized_profit >= 0 ? "pos" : "neg"}">${money(t.realized_profit)}</div><div class="s">estimated ${money(t.estimated_profit)}</div></div>
    <div class="stat"><div class="k">Realized ROI</div><div class="v">${pct(p.realized_roi)}</div><div class="s">${t.resold} of ${t.purchased} resold</div></div>
    <div class="stat"><div class="k">Spent</div><div class="v">${money(t.spent)}</div><div class="s">revenue ${money(t.revenue)}</div></div>
    <div class="stat"><div class="k">Valuation error</div><div class="v">${p.valuation_error_avg == null ? "—" : money(p.valuation_error_avg)}</div><div class="s">actual minus estimate</div></div></div>
    <section class="panel"><h3>By category</h3>${p.by_category.length ? `<table class="comps num"><tr><th>Category</th><th>Bought</th><th>Realized</th><th>Days to sell</th></tr>${p.by_category.map(x => `<tr><td>${esc(x.category)}</td><td>${x.n}</td><td class="p">${money(x.realized)}</td><td>${x.avg_days_to_sell ?? "—"}</td></tr>`).join("")}</table>` : `<div class="note">Mark items purchased and resold to see what actually makes money.</div>`}
      ${p.local_note ? `<div class="note" style="margin-top:8px">${esc(p.local_note)}</div>` : ""}</section>
    <section class="panel"><h3>Suggestions</h3>${p.engagement.suggestions.length ? `<ul class="clean">${p.engagement.suggestions.map(s => `<li>${esc(s)}</li>`).join("")}</ul>` : `<div class="note">Suggestions appear once you've saved, dismissed and bought enough items.</div>`}</section>
    <section class="panel"><h3>When auctions close (Pacific)</h3><div class="note">${c.listings} listings seen in ${c.days} days</div>${bars(c.by_hour_pacific, maxH, "")}
      <h3 style="margin-top:16px">Relevant to you</h3>${bars(c.relevant_by_hour, maxR, "rel")}
      <div class="note" style="margin-top:10px">${c.recommendation ? `Suggested scan times: <b>${c.recommendation.scan_times_pacific.join(", ")}</b> (covers ${pct(c.recommendation.coverage)} of relevant closings). Apply it in Settings, or turn on auto-optimize.` : esc(c.note || "")}</div></section></main>`;
}

// ---------------------------------------------------------------- settings
const SETTING_GROUPS = [
  ["Collection", [["live_collection_enabled", "Live collection", "Search ShopGoodwill on the schedule below", "bool"],
    ["sample_mode", "Sample data", "Show labeled sample listings", "bool"],
    ["scan_times_pacific", "Scan times (Pacific)", "Comma separated, 24h", "list"],
    ["personal_scan_times_pacific", "Wishlist scan times", "Less frequent searches run at these times", "list"],
    ["digest_time_pacific", "Digest time", "", "text"],
    ["request_spacing_seconds", "Seconds between requests", "ShopGoodwill's robots.txt asks for 120", "num"],
    ["hourly_request_budget", "Hourly request budget", "", "num"], ["daily_request_budget", "Daily request budget", "", "num"],
    ["resale_horizon_hours", "Flip horizon (hours)", "Focus on flips ending within", "num"],
    ["auto_optimize_schedule", "Auto-optimize scan times", "Use observed closing times (after 7 days of data)", "bool"]]],
  ["Profit rules", [["min_profit", "Minimum profit ($)", "", "num"], ["high_profit", "High-priority profit ($)", "", "num"],
    ["min_roi", "Minimum ROI", "0.30 = 30%", "num"], ["personal_discount_target", "Wishlist discount target", "0.30 = 30% under typical", "num"],
    ["sales_tax_rate", "Sales tax rate", "", "num"], ["sgw_handling_fee", "ShopGoodwill handling ($)", "", "num"],
    ["default_inbound_shipping", "Default shipping estimate ($)", "", "num"], ["marketplace_fee_rate", "eBay fee rate", "", "num"],
    ["outbound_shipping_small", "Ship out: small ($)", "", "num"], ["outbound_shipping_medium", "Ship out: medium ($)", "", "num"],
    ["outbound_shipping_large", "Ship out: large ($)", "", "num"], ["pickup_transport_cost", "Pickup trip cost ($)", "", "num"],
    ["risk_allowance_untested", "Untested risk allowance", "fraction of resale value", "num"], ["bulk_unsold_fraction", "Bulk: share that won't sell", "", "num"],
    ["bulk_disposal_cost", "Bulk disposal cost ($)", "", "num"]]],
  ["Bidding & spending", [["default_bid_mode", "Default bid mode", "assisted | manual | auto", "text"], ["bid_window_minutes", "Bid window (minutes)", "", "num"],
    ["daily_spending_limit", "Daily spending limit ($)", "", "num"], ["max_concurrent_committed", "Max committed at once ($)", "", "num"],
    ["per_item_max_total_default", "Per-item max all-in ($)", "", "num"]]],
  ["Alerts", [["push_enabled", "Push notifications", "", "bool"], ["email_enabled", "Email alerts", "Needs SMTP settings on the server", "bool"],
    ["email_to", "Email to", "", "text"], ["notify_min_profit", "Alert at profit ($)", "", "num"], ["notify_wu_tang", "Wu-Tang alerts", "", "bool"],
    ["notify_mac_miller", "Mac Miller alerts", "", "bool"], ["quiet_hours_pacific", "Quiet hours", "start, end (urgent alerts still come through)", "list"]]],
  ["AI & valuation", [["vision_enabled", "Photo analysis", "", "bool"], ["ollama_url", "Ollama URL", "your 4080 over Tailscale", "text"],
    ["ollama_model", "Vision model", "", "text"], ["stage2_min_score", "Photo analysis threshold", "0-1", "num"],
    ["external_ai_enabled", "External AI fallback", "", "bool"], ["external_ai_model", "External model", "", "text"],
    ["external_ai_monthly_budget_usd", "External AI budget ($/mo)", "", "num"], ["ebay_browse_enabled", "eBay asking prices (free)", "", "bool"], ["asking_to_sold_factor", "Asking-to-sold factor", "0.70 = value at 70% of typical ask", "num"],
    ["ai_estimate_enabled", "AI resale estimate", "", "bool"], ["ai_estimate_model", "Estimate model (Ollama)", "", "text"],
    ["soldcomps_enabled", "SoldComps (eBay sold)", "", "bool"],
    ["soldcomps_monthly_request_cap", "SoldComps lookups / month", "free tier = 100", "num"], ["discogs_enabled", "Discogs (records)", "", "bool"],
    ["comp_cache_days", "Reuse comps for (days)", "", "num"]]],
];

async function renderSettings() {
  const d = await api("/api/settings");
  const s = d.settings; state.settings = s;
  const field = ([k, label, help, type]) => {
    const v = s[k];
    if (type === "bool") return `<div class="switch"><div class="lbl">${esc(label)}${help ? `<small>${esc(help)}</small>` : ""}</div><input type="checkbox" class="tg" data-k="${k}" data-t="bool" ${v ? "checked" : ""}></div>`;
    return `<label class="f" style="margin:8px 0">${esc(label)}${help ? ` <span style="font-weight:500">· ${esc(help)}</span>` : ""}<input class="inp num" data-k="${k}" data-t="${type}" value="${esc(Array.isArray(v) ? v.join(", ") : v)}"></label>`;
  };
  const sec = Object.entries(d.secrets_present).map(([k, v]) => `<div class="note">${v ? "✓" : "✗"} ${esc(k)}</div>`).join("");
  $app.innerHTML = header("Settings", "") + `<main>
    <section class="panel"><h3>Notifications on this device</h3>
      <div class="note" id="push-help"></div>
      <div class="actions" style="margin:8px 0 0"><button class="btn good" id="push-on">Enable push on this device</button><button class="btn" id="push-test">Send test</button></div></section>
    <section class="panel"><h3>San Diego pickup seller</h3>
      <div class="note">On ShopGoodwill, open Advanced Search, pick the San Diego seller, check <b>Pickup only</b>, search, then paste the address bar link here.</div>
      <div class="form" style="margin-top:10px"><input class="inp" id="seller-url" placeholder="https://shopgoodwill.com/categories/listing?..."><button class="btn good" id="seller-save">Save seller</button>
      <div class="note">Current: ${s.san_diego_seller_ids.length ? esc(s.san_diego_seller_ids.join(", ")) : "not set"}</div></div></section>
    <div class="grid2">${SETTING_GROUPS.map(([title, fields]) => `<section class="panel"><h3>${esc(title)}</h3>${fields.map(field).join("")}</section>`).join("")}</div>
    <div class="actions"><button class="btn primary" id="save-settings">Save settings</button></div>
    <section class="panel"><h3>Search profiles</h3><div class="note" id="prof-meta">Loading…</div>
      <textarea class="inp code" id="profiles" spellcheck="false"></textarea>
      <div class="actions" style="margin:8px 0 0"><button class="btn good" id="save-profiles">Save profiles</button><button class="btn" id="reset-profiles">Reset to defaults</button></div></section>
    <section class="panel"><h3>Server secrets</h3><div class="note" style="margin-bottom:6px">Set in the server's environment, never in the browser.</div>${sec}</section>
  </main>`;
  document.getElementById("save-settings").onclick = async () => {
    const body = {};
    $app.querySelectorAll("[data-k]").forEach(el => {
      const t = el.dataset.t, k = el.dataset.k;
      body[k] = t === "bool" ? el.checked : t === "num" ? Number(el.value) : t === "list" ? el.value.split(",").map(x => x.trim()).filter(Boolean) : el.value;
    });
    const r = await api("/api/settings", { method: "PUT", body });
    toast(r.ok ? "Settings saved" : "Saved with issues: " + Object.entries(r.errors).map(([k, v]) => k + " " + v).join("; "));
  };
  document.getElementById("seller-save").onclick = async () => {
    try { const r = await api("/api/settings/seller-url", { method: "POST", body: { url: document.getElementById("seller-url").value } }); toast("San Diego seller set: " + r.san_diego_seller_ids.join(", ")); renderSettings(); }
    catch (e) { toast(e.message); } };
  const p = await api("/api/profiles");
  document.getElementById("profiles").value = JSON.stringify(p.profiles, null, 2);
  document.getElementById("prof-meta").textContent = `${p.profiles.length} profiles · ${p.requests_per_full_pass} searches per full pass${p.is_default ? " · using defaults" : " · customized"}. Each search is one ShopGoodwill request.`;
  document.getElementById("save-profiles").onclick = async () => {
    let parsed; try { parsed = JSON.parse(document.getElementById("profiles").value); } catch (e) { return toast("That isn't valid JSON: " + e.message); }
    try { await api("/api/profiles", { method: "PUT", body: { profiles: parsed } }); toast("Profiles saved. Listings reclassified."); } catch (e) { toast(e.message); } };
  document.getElementById("reset-profiles").onclick = async () => { await api("/api/profiles", { method: "PUT", body: { reset: true } }); toast("Reset"); renderSettings(); };
  setupPushUI();
}

// ---------------------------------------------------------------- push
function isStandalone() { return window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true; }
function setupPushUI() {
  const help = document.getElementById("push-help");
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent);
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    help.innerHTML = ios && !isStandalone() ? "On iPhone: tap the Share button, then <b>Add to Home Screen</b>. Open Radar from the home screen icon and come back here to turn on notifications."
      : "This browser doesn't support push notifications.";
    document.getElementById("push-on").disabled = true;
  } else {
    help.textContent = Notification.permission === "granted" ? "Notifications are allowed on this device." : "Turn on alerts for flips, Wu-Tang / Mac Miller finds, and bid windows.";
  }
  document.getElementById("push-on").onclick = enablePush;
  document.getElementById("push-test").onclick = async () => { const r = await api("/api/push/test", { method: "POST" }); toast("Sent via: " + (r.channels || "nothing")); };
}
async function enablePush() {
  try {
    const perm = await Notification.requestPermission();
    if (perm !== "granted") return toast("Notifications were not allowed");
    const reg = await navigator.serviceWorker.ready;
    const { publicKey } = await api("/api/push/key");
    const key = Uint8Array.from(atob(publicKey.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((publicKey.length + 3) % 4)), c => c.charCodeAt(0));
    const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
    await api("/api/push/subscribe", { method: "POST", body: sub.toJSON() });
    toast("Push is on for this device");
  } catch (e) { toast("Couldn't enable push: " + e.message); }
}

// ---------------------------------------------------------------- system
async function renderSystem() {
  const d = await api("/api/system");
  const b = d.breaker, bud = d.budget, o = d.ollama;
  const paused = b.open_until && Date.parse(b.open_until) > Date.now();
  $app.innerHTML = header("System health", "v" + d.version) + `<main>
    <div class="bigstats num">
      <div class="stat"><div class="k">Collection</div><div class="v" style="font-size:17px">${d.can_request[0] ? "Ready" : paused ? "Paused" : "Idle"}</div><div class="s">${esc(d.can_request[1])}</div></div>
      <div class="stat"><div class="k">Requests</div><div class="v">${bud.last_hour}/${bud.hourly_budget}</div><div class="s">hour · ${bud.last_day}/${bud.daily_budget} day</div></div>
      <div class="stat"><div class="k">Photo AI</div><div class="v" style="font-size:17px">${o.disabled ? "Off" : o.reachable ? (o.model_installed ? "Ready" : "Model missing") : "Unreachable"}</div><div class="s">${esc(o.error || (o.models || []).slice(0, 3).join(", "))}</div></div>
      <div class="stat"><div class="k">SoldComps</div><div class="v">${d.soldcomps.used}/${d.soldcomps.cap}</div><div class="s">lookups ${esc(d.soldcomps.month)}</div></div></div>
    ${paused ? `<div class="banner hot" style="margin:0 0 12px"><b>Paused:</b> ${esc(b.reason)}<button class="btn sm" id="resume">Resume</button></div>` : ""}
    <div class="actions"><button class="btn" id="scan">Scan now</button><button class="btn" id="process">Re-score listings</button>
      <a class="btn" href="/api/backup">Download backup</a>${!o.disabled && o.reachable && !o.model_installed ? `<button class="btn good" id="pull-model">Download vision model</button>` : ""}<button class="btn" id="sample-toggle">${state.meta?.sample_mode ? "Hide sample data" : "Show sample data"}</button></div>
    <section class="panel"><div class="kv num"><div class="k">Worker heartbeat</div><div>${esc(d.worker_heartbeat || "never")}</div>
      <div class="k">Last success</div><div>${esc(b.last_success || "never")}</div><div class="k">Queue</div><div>${esc(JSON.stringify(d.queue))}</div>
      <div class="k">Listings</div><div>${d.listings.c} total · ${d.listings.o} open · ${d.listings.s || 0} sample</div>
      <div class="k">Push devices</div><div>${d.push_devices}</div><div class="k">Backups</div><div>${d.backups.length ? esc(d.backups.slice(-1)[0]) : "none yet"}</div></div></section>
    <section class="panel"><h3>Known limitations</h3><ul class="clean">${d.limitations.map(l => `<li>${esc(l)}</li>`).join("")}</ul></section>
    <section class="panel"><h3>Recent runs</h3>${d.runs.map(r => `<div class="note mono">${esc(r.started_at)} ${esc(r.kind)} · ${r.requests} req · +${r.new_items} new · ${esc(r.note || "")}</div>`).join("") || `<div class="note">None yet</div>`}</section>
    <section class="panel"><h3>Recent requests</h3>${d.requests.map(r => `<div class="note mono">${esc(r.ts)} ${r.status} ${r.ms}ms ${esc(r.note || "")}</div>`).join("") || `<div class="note">None yet</div>`}</section>
    <section class="panel"><h3>Notifications</h3>${d.notifications.map(n => `<div class="note mono">${esc(n.sent_at)} [${esc(n.channels)}] ${esc(n.title)}</div>`).join("") || `<div class="note">None yet</div>`}</section>
    <section class="panel"><h3>Audit log</h3>${d.audit.map(a => `<div class="note mono">${esc(a.ts)} ${esc(a.actor)} ${esc(a.action)} ${esc(a.detail || "")}</div>`).join("") || `<div class="note">Empty</div>`}</section></main>`;
  const bind = (id, fn) => { const el = document.getElementById(id); if (el) el.onclick = fn; };
  bind("resume", async () => { await api("/api/system/resume", { method: "POST" }); toast("Resumed"); renderSystem(); });
  bind("scan", async () => { const r = await api("/api/system/scan-now", { method: "POST", body: { slot: "every_scan" } }); toast(`Queued ${r.enqueued.search} searches + ${r.enqueued.local} local`); });
  bind("pull-model", async () => { await api("/api/system/pull-model", { method: "POST" }); toast("Downloading on your desktop. Takes a few minutes."); });
  bind("process", async () => { const r = await api("/api/system/process", { method: "POST" }); toast(`Scored ${r.stats.scored}`); });
  bind("sample-toggle", async () => { const on = !state.meta?.sample_mode; await api("/api/system/sample", { method: "POST", body: { on } }); state.meta = { ...(state.meta || {}), sample_mode: on }; toast(on ? "Sample data on" : "Sample data hidden"); renderSystem(); });
}

// ---------------------------------------------------------------- login
function renderLogin() {
  $tabbar.classList.add("hidden");
  $app.innerHTML = `<div class="login"><form class="box" id="lf">${ICON.radar.replace('class="logo"', 'class="logo" width="44" height="44"')}
    <h1>Goodwill Radar</h1><p>Private. Enter your password.</p>
    <input class="inp" type="password" id="pw" autocomplete="current-password" placeholder="Password" autofocus>
    <button class="btn primary" style="width:100%;justify-content:center;margin-top:12px">Sign in</button><div class="note" id="lerr" style="margin-top:10px"></div></form></div>`;
  document.getElementById("lf").onsubmit = async e => {
    e.preventDefault();
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: document.getElementById("pw").value }) });
    if (r.ok) { await boot(); } else { document.getElementById("lerr").textContent = (await r.json()).detail || "Wrong password"; }
  };
}

async function boot() {
  const me = await (await fetch("/api/me", { credentials: "same-origin" })).json();
  if (!me.authed) return renderLogin();
  try { const s = await api("/api/settings"); state.settings = s.settings; } catch (_) {}
  route();
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
// refresh feed views every 2 minutes while open so discoveries show up through the day
setInterval(() => { const v = (location.hash.replace(/^#\/?/, "") || "resale").split("/")[0]; if (VIEWS[v] && document.visibilityState === "visible") renderFeed(v).catch(() => {}); }, 120000);
boot();
})();
