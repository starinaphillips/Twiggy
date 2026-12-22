/* Twiggy Genie web app. Plain JS, no build step.
 *
 * One rule runs through this file: every price, dish name and total on screen is drawn from tool-result DATA that
 * the server sent (catalog / cart / preview / order events, or REST responses). The model's text is only prose.
 * Amounts in that prose that are not in the turn's data get a wavy underline (see markGrounding).
 */
"use strict";

const DEMO_PASSWORD = "twiggy-demo-1234";          // public on purpose: it is in the README
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/** Tiny element builder. Text is always set with textContent, never innerHTML. */
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const rupees = (n) => "₹" + Number(n).toLocaleString("en-IN");

/* ------------------------------------------------------------------ state */
const state = {
  token: localStorage.getItem("twiggy_token"),
  user: null,
  cart: null,
  busy: false,
  turn: null,                 // the assistant turn being drawn
  numbers: new Set(),         // every number seen in this turn's data
  orders: new Map(),          // order_id -> latest order view
  streams: new Map(),         // order_id -> AbortController
  activePreview: null,
};

/* -------------------------------------------------------------------- api */
async function api(path, { method = "GET", body, auth = true } = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (auth && state.token) headers.Authorization = "Bearer " + state.token;
  let res;
  try {
    res = await fetch("/api" + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new Error("Can't reach the server. Check your connection.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && auth) signedOut();
    const err = new Error(data.message || `Something went wrong (${res.status}).`);
    err.code = data.error;
    throw err;
  }
  return data;
}

/** POST/GET that answers with Server-Sent Events, read with fetch so the Authorization header can be sent. */
async function sse(path, { method = "GET", body, signal, onEvent }) {
  const headers = { Authorization: "Bearer " + state.token };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch("/api" + path, { method, headers, signal, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) signedOut();
    const err = new Error(data.message || `Something went wrong (${res.status}).`);
    err.code = data.error;
    throw err;
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const raw = buf.slice(0, i);
      buf = buf.slice(i + 2);
      let event = "message", data = "";
      for (const line of raw.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trimStart();
      }
      if (!data) continue;                       // a ": keep-alive" comment
      try { onEvent(event, JSON.parse(data)); } catch (e) { console.error("bad event", event, e); }
    }
  }
}

/* ------------------------------------------------------------------ toast */
let toastTimer;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 3500);
}

/* ------------------------------------------------------------ screens/auth */
function showAuth() {
  $("#app").hidden = true;
  $("#auth").hidden = false;
}
function showApp() {
  $("#auth").hidden = true;
  $("#app").hidden = false;
}
function signedOut() {
  localStorage.removeItem("twiggy_token");
  state.token = null;
  for (const c of state.streams.values()) c.abort();
  state.streams.clear();
  showAuth();
}

function authError(msg) {
  const el = $("#auth-error");
  el.textContent = msg || "";
  el.hidden = !msg;
}

function setAuthTab(which) {
  const login = which === "login";
  $("#tab-login").setAttribute("aria-selected", login);
  $("#tab-signup").setAttribute("aria-selected", !login);
  $("#login-form").hidden = !login;
  $("#signup-form").hidden = login;
  authError("");
}

async function finishAuth(result) {
  state.token = result.token;
  state.user = result.user;
  localStorage.setItem("twiggy_token", result.token);
  await startApp();
}

async function doLogin(email, password, button) {
  authError("");
  button.disabled = true;
  try {
    await finishAuth(await api("/auth/login", { method: "POST", body: { email, password }, auth: false }));
  } catch (e) {
    authError(e.message);
  } finally {
    button.disabled = false;
  }
}

$("#tab-login").onclick = () => setAuthTab("login");
$("#tab-signup").onclick = () => setAuthTab("signup");
$("#login-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  doLogin(f.get("email"), f.get("password"), $("button[type=submit]", e.target));
});
$("#demo-login").onclick = (e) => doLogin($("#demo-user").value, DEMO_PASSWORD, e.target);
$("#signup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const btn = $("button[type=submit]", e.target);
  const body = {
    email: f.get("email"), password: f.get("password"), diet: f.get("diet"), city: f.get("city"),
    allergens: String(f.get("allergens") || ""), address: String(f.get("address") || "") || null,
    budget: f.get("budget") ? Number(f.get("budget")) : null,
  };
  authError("");
  btn.disabled = true;
  try {
    await finishAuth(await api("/auth/signup", { method: "POST", body, auth: false }));
  } catch (err) {
    authError(err.message);
  } finally {
    btn.disabled = false;
  }
});

$("#logout").onclick = async () => {
  try { await api("/auth/logout", { method: "POST" }); } catch { /* signing out anyway */ }
  signedOut();
};
$("#new-chat").onclick = async () => {
  if (state.busy) return;
  try { await api("/chat/reset", { method: "POST" }); } catch { /* ignore */ }
  $("#log").replaceChildren();
  state.activePreview = null;
  welcome();
};

/* --------------------------------------------------------------- app start */
async function startApp() {
  try {
    if (!state.user) state.user = await api("/profile");
  } catch { return; }
  showApp();
  renderProfile();
  $("#log").replaceChildren();
  welcome();
  renderSuggestions();
  try { renderCart(await api("/cart")); } catch { renderCart(null); }
  renderOrdersPanel();
  try {
    const { orders } = await api("/orders");
    for (const o of orders.slice().reverse()) trackOrder(o);
  } catch { /* the orders panel just stays empty */ }
  setTab("chat");
  $("#input").focus();
}

function renderProfile() {
  const u = state.user || {};
  const chips = [];
  if (u.city) chips.push("📍 " + u.city);
  if (u.diet) chips.push(u.diet);
  if (u.allergens && u.allergens.length) chips.push("allergic: " + u.allergens.join(", "));
  if (u.budget) chips.push("budget " + rupees(u.budget));
  $("#profile-chips").replaceChildren(...chips.map((c) => h("span", { class: "chip" }, c)));
}

function welcome() {
  const u = state.user || {};
  const first = h("div", { class: "msg bot" },
    h("div", { class: "bubble" },
      h("p", {}, "Hi! I'm Genie. Tell me what you feel like eating" + (u.city ? " in " + u.city : "") + "."),
      h("p", {}, "I only show dishes that fit your diet" + (u.allergens && u.allergens.length ? " and allergies" : "") +
        ", and I never place an order until you say yes.")));
  $("#log").append(first);
}

function renderSuggestions() {
  const u = state.user || {};
  const ideas = ["Something spicy under ₹300", "What's popular tonight?", "Show me desserts", "My usual order"];
  if (u.city) ideas[1] = "Best rated in " + u.city;
  const box = $("#suggestions");
  box.replaceChildren(...ideas.map((t) => h("button", { type: "button", onclick: () => send(t) }, t)));
}

/* ------------------------------------------------------------------- tabs */
function setTab(name) {
  $(".panes").dataset.tab = name;
  $$(".tabbar button").forEach((b) => b.classList.toggle("on", b.dataset.go === name));
}
$$(".tabbar button").forEach((b) => (b.onclick = () => setTab(b.dataset.go)));

/* ------------------------------------------------------------- markdown */
const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function inline(s) {
  s = esc(s);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*\w])\*([^*\s][^*]*)\*(?!\w)/g, "$1<em>$2</em>");
  return s;
}

function splitRow(line) {
  let t = line.trim();
  if (t.startsWith("|")) t = t.slice(1);
  if (t.endsWith("|")) t = t.slice(0, -1);
  return t.split("|").map((c) => c.trim());
}
const isSep = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line) && line.includes("-");

/** Markdown subset: paragraphs, headings, bullet/numbered lists, bold/italic/code, pipe tables. No links, no raw HTML. */
function markdown(src) {
  const lines = src.replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (line.includes("|") && i + 1 < lines.length && isSep(lines[i + 1])) {
      const head = splitRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(splitRow(lines[i++]));
      out.push('<div class="tablewrap"><table><thead><tr>' + head.map((c) => `<th>${inline(c)}</th>`).join("") +
        "</tr></thead><tbody>" + rows.map((r) => "<tr>" + head.map((_, k) => `<td>${inline(r[k] || "")}</td>`).join("") + "</tr>").join("") +
        "</tbody></table></div>");
      continue;
    }
    const hd = /^(#{1,4})\s+(.*)$/.exec(line);
    if (hd) { out.push(`<h4>${inline(hd[2])}</h4>`); i++; continue; }
    if (/^\s*[-*•]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) items.push(inline(lines[i++].replace(/^\s*[-*•]\s+/, "")));
      out.push("<ul>" + items.map((x) => `<li>${x}</li>`).join("") + "</ul>");
      continue;
    }
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) items.push(inline(lines[i++].replace(/^\s*\d+[.)]\s+/, "")));
      out.push("<ol>" + items.map((x) => `<li>${x}</li>`).join("") + "</ol>");
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !/^\s*([-*•]|\d+[.)])\s+/.test(lines[i]) && !/^#{1,4}\s/.test(lines[i]) &&
           !(lines[i].includes("|") && i + 1 < lines.length && isSep(lines[i + 1]))) para.push(inline(lines[i++]));
    out.push("<p>" + para.join("<br>") + "</p>");
  }
  return out.join("");
}

/* ----------------------------------------------------------- price grounding */
const AMOUNT = /(?:₹|\brs\.?\s?|\binr\s?)\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*(?:rupees?\b)/gi;
const MONEY_KEY = /price|total|amount|remaining|limit|budget|cost/i;

/** Collect the rupee amounts in tool data: numbers under money-like keys, and ₹ amounts written inside strings.
 *  Digits in ids or names ("D0286", "Dragon Hub 67") are NOT amounts. */
function collectNumbers(value, set, key = "") {
  if (typeof value === "number") { if (MONEY_KEY.test(key)) set.add(value); }
  else if (typeof value === "string") {
    for (const m of value.matchAll(AMOUNT)) set.add(Number((m[1] || m[2]).replace(/,/g, "")));
  } else if (Array.isArray(value)) value.forEach((v) => collectNumbers(v, set, key));
  else if (value && typeof value === "object") for (const [k, v] of Object.entries(value)) collectNumbers(v, set, k);
}

/** Wavy-underline every rupee amount in the model's prose that is not in this turn's data. Returns how many. */
function markGrounding(root, allowed) {
  let bad = 0;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    const text = node.nodeValue;
    AMOUNT.lastIndex = 0;
    let last = 0, m, frag = null;
    while ((m = AMOUNT.exec(text))) {
      const value = Number((m[1] || m[2]).replace(/,/g, ""));
      if (allowed.has(value)) continue;
      bad++;
      frag = frag || document.createDocumentFragment();
      frag.append(text.slice(last, m.index));
      frag.append(h("span", { class: "ungrounded", title: "Genie wrote this amount, but it isn't in the restaurant data for this answer. Check the cards." }, m[0]));
      last = m.index + m[0].length;
    }
    if (frag) { frag.append(text.slice(last)); node.replaceWith(frag); }
  }
  return bad;
}

/* ------------------------------------------------------------------- chat */
const log = () => $("#log");
function scrollDown(force) {
  const el = log();
  if (force || el.scrollHeight - el.scrollTop - el.clientHeight < 160) el.scrollTop = el.scrollHeight;
}

function beginTurn() {
  const box = h("div", { class: "msg bot" });
  log().append(box);
  state.turn = { box, text: null, raw: "", trace: null, steps: new Map(), cards: null, pending: false };
  state.numbers = new Set();
  return state.turn;
}

function textBlock(t) {
  if (!t.text) {
    t.text = h("div", { class: "bubble typing" });
    t.raw = "";
    t.box.append(t.text);
    t.cards = null;
    t.trace = null;
  }
  return t.text;
}
let renderQueued = false;
function renderText(t) {
  if (renderQueued) return;
  renderQueued = true;
  requestAnimationFrame(() => {
    renderQueued = false;
    if (t.text && !t.finished) { t.text.innerHTML = markdown(t.raw); scrollDown(); }
  });
}

function traceStep(t, id, label) {
  if (!t.trace) {
    t.text = null;                       // text after tools starts a new bubble
    t.trace = h("div", { class: "trace" });
    t.box.append(t.trace);
  }
  const s = h("span", { class: "step run", title: label }, label);
  t.steps.set(id, s);
  t.trace.append(s);
}

function addCards(t, ...els) {
  if (!t.cards) {
    t.text = null;
    t.cards = h("div", { class: "cards" });
    t.box.append(t.cards);
  }
  t.cards.append(...els);
}

async function send(text) {
  text = (text || "").trim();
  if (!text || state.busy) return;
  state.busy = true;
  setComposerEnabled(false);
  $("#suggestions").hidden = true;
  retirePreview();
  log().append(h("div", { class: "msg user" }, text));
  state.userNumbers = new Set();
  for (const m of text.matchAll(/\d[\d,]*(?:\.\d+)?/g)) state.userNumbers.add(Number(m[0].replace(/,/g, "")));
  const t = beginTurn();
  scrollDown(true);
  let failed = false;
  try {
    await sse("/chat", { method: "POST", body: { message: text }, onEvent: (ev, data) => onChatEvent(t, ev, data) });
  } catch (e) {
    failed = true;
    textBlock(t);
    t.text.classList.remove("typing");
    t.text.classList.add("err");
    t.text.textContent = e.message;
  } finally {
    finishTurn(t, failed);
  }
}

function finishTurn(t, failed) {
  t.finished = true;                      // a queued animation-frame render must not overwrite the marked text
  if (t.text) {
    t.text.classList.remove("typing");
    if (!failed) {
      t.text.innerHTML = markdown(t.raw);
      const allowed = new Set([...state.numbers, ...(state.userNumbers || [])]);
      if (state.cart && state.cart.budget) allowed.add(state.cart.budget.amount);
      if (state.user && state.user.budget) allowed.add(state.user.budget);
      markGrounding(t.text, allowed);
    }
  }
  if (!t.box.children.length) t.box.remove();
  state.busy = false;
  setComposerEnabled(true);
  scrollDown(true);
  if (!matchMedia("(max-width: 860px)").matches) $("#input").focus();
}

function onChatEvent(t, ev, d) {
  switch (ev) {
    case "token": {
      const b = textBlock(t);
      t.raw += d.text;
      renderText(t);
      break;
    }
    case "tool_call":
      traceStep(t, d.id, d.label);
      break;
    case "tool_result": {
      const s = t.steps.get(d.id);
      if (s) {
        s.className = "step " + (d.blocked ? "blocked" : d.ok ? "ok" : "bad");
        s.textContent = (t.steps.get(d.id).title || "") + " — " + d.summary;
        s.title = s.textContent;
      }
      break;
    }
    case "catalog":
      collectNumbers(d.result, state.numbers);
      addCards(t, ...catalogCards(d));
      break;
    case "cart":
      collectNumbers(d, state.numbers);
      renderCart(d);
      break;
    case "preview":
      collectNumbers(d, state.numbers);
      addCards(t, previewCard(d));
      break;
    case "order":
      collectNumbers(d, state.numbers);
      addCards(t, trackerCard(d.order_id));
      trackOrder(d);
      break;
    case "error":
      textBlock(t);
      t.text.classList.remove("typing");
      t.text.classList.add("err");
      t.text.textContent = d.message || "Something went wrong.";
      break;
    case "done":
      break;
  }
  scrollDown();
}

function setComposerEnabled(on) {
  $("#input").disabled = !on;
  $("#send").disabled = !on;
}

$("#composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("#input");
  const text = input.value;
  input.value = "";
  autosize();
  send(text);
});
$("#input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("#composer").requestSubmit();
  }
});
function autosize() {
  const el = $("#input");
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 128) + "px";
}
$("#input").addEventListener("input", autosize);

/* --------------------------------------------------------- restaurant cards */
function vegDot(type) {
  return h("span", { class: "vt " + (type === "egg" ? "egg" : type === "nonveg" ? "nonveg" : ""), title: type });
}

function dishRow(d, restaurant) {
  const meta = [];
  if (d.spice_level >= 4) meta.push("🌶 spicy");
  else if (d.spice_level <= 1) meta.push("mild");
  meta.push("★ " + d.rating);
  meta.push((d.eta_minutes || d.prep_minutes) + " min");
  if (d.jain_friendly) meta.push("Jain");
  const allergens = (d.allergens || []).length ? "contains " + d.allergens.join(", ") : "";
  const add = h("button", { class: "small add", type: "button", disabled: !restaurant.is_open, "aria-label": "Add " + d.name }, "Add +");
  add.onclick = () => addToCart(d, add);
  return h("div", { class: "dish" },
    vegDot(d.veg_type),
    h("div", {}, h("div", { class: "dname" }, d.name), h("div", { class: "dmeta" }, meta.join(" · ")),
      allergens && h("div", { class: "dmeta" }, allergens)),
    h("div", { class: "dbuy" }, h("div", { class: "dprice" }, rupees(d.price)), add));
}

function restaurantCard(r, dishes, { collapse = 3 } = {}) {
  const meta = [r.cuisine, "★ " + r.rating, r.city];
  if (r.distance_km != null) meta.push(r.distance_km + " km");
  const card = h("div", { class: "rcard" },
    h("div", { class: "rhead" }, h("b", {}, r.name), h("span", { class: "pill " + (r.is_open ? "" : "closed") }, r.is_open ? "open" : "closed"),
      h("span", { class: "meta" }, meta.join(" · "))),
    r.warning && h("div", { class: "rwarn" }, r.warning));
  const rows = dishes.map((d) => dishRow(d, r));
  rows.slice(0, collapse).forEach((x) => card.append(x));
  if (rows.length > collapse) {
    const rest = rows.slice(collapse);
    const more = h("button", { type: "button", class: "more" }, `Show ${rest.length} more`);
    more.onclick = () => { more.replaceWith(...rest); };
    card.append(more);
  }
  return card;
}

function catalogCards(d) {
  const res = d.result;
  const out = [];
  if (d.tool === "get_menu") {
    out.push(restaurantCard(res.restaurant, res.dishes, { collapse: 6 }));
    if (res.hidden_by_your_profile) out.push(h("div", { class: "note" }, `${res.hidden_by_your_profile} dish(es) hidden because of your diet or allergies.`));
    return out;
  }
  if (res.no_exact_match) {
    const note = h("div", { class: "note" }, h("b", {}, "Nothing matches exactly in " + res.city_used + "."));
    if (res.other_cities && res.other_cities.length) {
      note.append(h("span", {}, "For information, a match exists in other cities:"),
        h("ul", {}, res.other_cities.map((o) => h("li", {}, `${o.name} (${o.cuisine}, ${o.city})`))));
    }
    out.push(note);
    return out;
  }
  for (const r of res.results || []) out.push(restaurantCard(r, r.matching_dishes || []));
  if (!res.results || !res.results.length) out.push(h("div", { class: "note" }, "No results."));
  return out;
}

async function addToCart(dish, button) {
  button.disabled = true;
  try {
    renderCart(await api("/cart/items", { method: "POST", body: { dish_id: dish.id, quantity: 1 } }));
    toast("Added " + dish.name);
  } catch (e) {
    toast(e.message);
  } finally {
    button.disabled = false;
  }
}

/* ---------------------------------------------------------- cart (order slip) */
function renderCart(cart) {
  state.cart = cart;
  const slip = $("#cart-slip");
  const count = cart ? cart.item_count : 0;
  const badge = $("#cart-badge");
  badge.hidden = !count;
  badge.textContent = count;
  slip.replaceChildren(h("h3", {}, "Your order"));
  if (!cart || !cart.items.length) {
    slip.append(h("div", { class: "empty" }, "Your cart is empty.", h("br"), "Ask Genie for something tasty."));
    return;
  }
  slip.append(h("div", { class: "sub" }, cart.restaurant ? cart.restaurant.name + " · " + cart.restaurant.city : ""), h("hr"));
  for (const it of cart.items) {
    const minus = h("button", { type: "button", "aria-label": "One less " + it.name }, "−");
    const plus = h("button", { type: "button", "aria-label": "One more " + it.name }, "+");
    minus.onclick = () => cartCall(minus, () => api(`/cart/items/${encodeURIComponent(it.dish_id)}?quantity=1`, { method: "DELETE" }));
    plus.onclick = () => cartCall(plus, () => api("/cart/items", { method: "POST", body: { dish_id: it.dish_id, quantity: 1 } }));
    slip.append(h("div", { class: "sline" },
      h("div", { class: "nm" }, it.name, h("br"), h("span", { class: "qty" }, minus, h("b", {}, "× " + it.quantity), plus,
        h("span", { class: "dmeta" }, " @ " + rupees(it.unit_price)))),
      h("div", { class: "amt" }, rupees(it.line_total))));
  }
  slip.append(h("hr"), h("div", { class: "stotal" }, h("span", {}, "TOTAL"), h("span", {}, rupees(cart.total))));
  if (cart.eta_minutes) slip.append(h("div", { class: "dmeta" }, `About ${cart.eta_minutes} min · ${cart.distance_km} km`));

  if (cart.budget) {
    const pct = Math.min(100, Math.round((cart.total / cart.budget.amount) * 100));
    const bar = h("div", { class: "bar" + (cart.budget.over_budget ? " over" : pct >= 80 ? " warn" : ""), role: "progressbar",
      "aria-valuemin": 0, "aria-valuemax": cart.budget.amount, "aria-valuenow": cart.total, "aria-label": "Budget used" }, h("i"));
    bar.firstChild.style.width = pct + "%";
    slip.append(h("div", { class: "budget" }, bar, h("div", { class: "bud-label" },
      h("span", {}, "Budget " + rupees(cart.budget.amount)),
      h("span", {}, cart.budget.over_budget ? rupees(-cart.budget.remaining) + " over" : rupees(cart.budget.remaining) + " left"))));
  }
  for (const w of cart.warnings || []) slip.append(h("div", { class: "dmeta" }, "⚠ " + w));
  for (const p of cart.problems || []) slip.append(h("div", { class: "problem" }, "⛔ " + p.message));
  if (cart.high_value) slip.append(h("div", { class: "dmeta" }, `Orders above ${rupees(cart.high_value_limit)} need an extra confirmation.`));

  const review = h("button", { type: "button", class: "primary", disabled: state.busy || (cart.problems || []).length > 0 }, "Review order");
  review.onclick = () => { setTab("chat"); send("Please preview my order."); };
  const clear = h("button", { type: "button", class: "ghost" }, "Clear");
  clear.onclick = () => cartCall(clear, () => api("/cart", { method: "DELETE" }));
  slip.append(h("div", { class: "btns" }, clear, review));
}

async function cartCall(button, fn) {
  button.disabled = true;
  try { renderCart(await fn()); } catch (e) { toast(e.message); button.disabled = false; }
}

/* -------------------------------------------------------- confirmation card */
function previewCard(p) {
  const yes = h("button", { type: "button", class: "primary" }, "Yes, place it");
  const change = h("button", { type: "button" }, "Change");
  const card = h("div", { class: "confirm", role: "group", "aria-label": "Confirm your order" },
    h("h4", {}, "Confirm your order"),
    h("div", { class: "facts" }, p.restaurant ? p.restaurant.name + " · " + p.restaurant.city : ""),
    h("ul", { class: "lines" }, (p.items || []).map((it) =>
      h("li", {}, h("span", {}, `${it.quantity} × ${it.name}`), h("span", {}, rupees(it.line_total))))),
    h("div", { class: "total" }, h("span", {}, "Total"), h("span", {}, rupees(p.total))),
    h("div", { class: "facts" }, `Arrives in about ${p.eta_minutes} min → ${p.delivery_address}`),
    (p.warnings || []).length ? h("ul", { class: "warns" }, p.warnings.map((w) => h("li", {}, w))) : null,
    p.requires_high_value_ack ? h("div", { class: "facts" }, `This is above ${rupees(2000)}, so I will ask you once more.`) : null,
    h("div", { class: "btns" }, change, yes));
  yes.onclick = () => { retirePreview(); send("Yes, place the order."); };
  change.onclick = () => {
    retirePreview();
    $("#input").placeholder = "What would you like to change?";
    $("#input").focus();
  };
  retirePreview();
  state.activePreview = card;
  return card;
}

function retirePreview() {
  const c = state.activePreview;
  if (!c) return;
  c.classList.add("done");
  $$("button", c).forEach((b) => (b.disabled = true));
  state.activePreview = null;
}

/* ------------------------------------------------------------ order tracker */
const STEP_LABEL = { PLACED: "Placed", ACCEPTED: "Accepted", PREPARING: "Preparing", OUT_FOR_DELIVERY: "On the way", DELIVERED: "Delivered" };
const TERMINAL = new Set(["DELIVERED", "CANCELLED"]);

function trackerCard(orderId) {
  const el = h("div", { class: "tracker", "data-order": orderId });
  paintTracker(el, state.orders.get(orderId));
  return el;
}

function paintTracker(el, o) {
  if (!o) { el.replaceChildren(h("div", { class: "sub" }, "Loading order…")); return; }
  const cancelled = o.status === "CANCELLED";
  el.classList.toggle("cancelled", cancelled);
  const current = o.timeline.filter((s) => s.reached).length - 1;
  const stateText = cancelled ? "Cancelled" : o.status === "DELIVERED" ? "Delivered 🎉" : STEP_LABEL[o.status];
  const live = !TERMINAL.has(o.status);
  const cancel = o.can_cancel ? h("button", { type: "button", class: "small" }, "Cancel order") : null;
  if (cancel) cancel.onclick = async () => {
    cancel.disabled = true;
    try { applyOrder(await api(`/orders/${encodeURIComponent(o.order_id)}/cancel`, { method: "POST" })); }
    catch (e) { toast(e.message); cancel.disabled = false; }
  };
  el.replaceChildren(...[
    h("h4", {}, h("span", {}, "Order " + o.order_id), h("span", { class: "state " + (cancelled ? "bad" : o.status === "DELIVERED" ? "good" : "") },
      live && h("i", { class: "live" }), stateText)),
    h("div", { class: "sub" }, o.restaurant.name + " · " + rupees(o.total) +
      (live ? ` · about ${o.minutes_remaining} min left` : "")),
    h("ol", { class: "steps" }, o.timeline.map((s, i) => h("li", {
      class: (s.reached ? "reached" : "") + (i === current && live ? " current" : "") }, STEP_LABEL[s.status]))),
    h("ul", { class: "lines" }, o.items.map((it) => h("li", {}, h("span", {}, `${it.quantity} × ${it.name}`), h("span", {}, rupees(it.line_total))))),
    h("div", { class: "facts" }, "To " + (o.delivery_address || "your address")),
    cancel && h("div", { class: "btns" }, cancel)].filter(Boolean));
}

function applyOrder(o) {
  state.orders.set(o.order_id, o);
  $$(`.tracker[data-order="${CSS.escape(o.order_id)}"]`).forEach((el) => paintTracker(el, o));
  renderOrdersPanel();
}

/** Remember an order and, if it is still moving, follow it live over SSE. */
function trackOrder(o) {
  if (!o || !o.order_id) return;
  if (o.timeline) applyOrder(o);
  if (TERMINAL.has(o.status) || state.streams.has(o.order_id)) return;
  const ctl = new AbortController();
  state.streams.set(o.order_id, ctl);
  (async function follow() {
    try {
      await sse(`/orders/${encodeURIComponent(o.order_id)}/stream`, {
        signal: ctl.signal,
        onEvent: (ev, data) => { if (ev === "status") applyOrder(data); },
      });
    } catch (e) {
      if (e.name !== "AbortError" && state.token) setTimeout(() => { state.streams.delete(o.order_id); const cur = state.orders.get(o.order_id); if (cur && !TERMINAL.has(cur.status)) trackOrder(cur); }, 3000);
      return;
    }
    state.streams.delete(o.order_id);
  })();
}

function renderOrdersPanel() {
  const box = $("#orders-panel");
  const all = [...state.orders.values()].sort((a, b) => (a.placed_at < b.placed_at ? 1 : -1));
  box.replaceChildren(h("h2", {}, "Your orders"));
  if (!all.length) { box.append(h("div", { class: "empty" }, "No orders yet.")); return; }
  for (const o of all.slice(0, 6)) box.append(trackerCard(o.order_id));
}

/* ------------------------------------------------------------------ boot */
(async function boot() {
  setAuthTab("login");
  if (!state.token) return showAuth();
  try {
    state.user = await api("/profile");
    await startApp();
  } catch {
    showAuth();
  }
})();
