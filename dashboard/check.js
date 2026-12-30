// Checks for dashboard/index.html. Run from the project folder: node dashboard/check.js [page.html]
// The page's own script runs here with a stand-in document, address, clock and fetch. Nothing goes to the network.
// Exit code 0 only if every check passes.
"use strict";
const fs = require("fs"), path = require("path"), vm = require("vm"), crypto = require("crypto");
const PAGE = process.argv[2] || path.join(__dirname, "index.html");
const HTML = fs.readFileSync(PAGE, "utf8");
const SAMPLE = JSON.parse(fs.readFileSync(path.join(__dirname, "sample-status.json"), "utf8"));
const SCRIPT = HTML.slice(HTML.indexOf("<script>") + 8, HTML.lastIndexOf("</script>"));
const CSS = HTML.slice(HTML.indexOf("<style>"), HTML.indexOf("</style>"));

const NOW = Date.parse("2026-12-24T12:05:00Z"); // inside the sample's own valid time
const REAL_KEYS = ["ergo", "cardano", "bitcoin", "bitcoin-runes", "ethereum", "binance", "doge", "firo", "handshake"];
const NAMES = SAMPLE.chains.map(c => c.name);
const clone = o => JSON.parse(JSON.stringify(o));
// The transfers of the sample name real chains, as the rules of the file ask. Here, as in the page's preview, each stands for the sample's chain in the same place.
const renameMoves = (d, to) => { const b = d.recent_transfers; if (!b || !b.transfers) return; for (const r of b.transfers) { r.from = to[r.from] || r.from; r.to = to[r.to] || r.to; } for (const c of b.counts) c.chain = to[c.chain] || c.chain; };
const file = change => { const d = clone(SAMPLE); renameMoves(d, Object.fromEntries(REAL_KEYS.map((k, i) => [k, d.chains[i].key]))); if (change) change(d); return d; };
const count = (h, re) => (h.match(re) || []).length;
const text = h => h.replace(/<\/?bdi>/g, "").replace(/<[^>]+>/g, " ").replace(/&#39;/g, "'").replace(/\s+/g, " ").trim();
const cards = h => count(h, /class="passport-card v-/g);
const cardStates = h => [...h.matchAll(/class="passport-card v-(\w+)"/g)].map(m => m[1]);
const stamps = h => [...h.matchAll(/class="stamp [^"]*?s-(\w+)/g)].map(m => m[1]);
const blocks = h => h.split('<div class="asset-block ').slice(1).map(b => b.slice(0, b.indexOf("</table>")));
const block = (h, name) => blocks(h).find(b => b.includes(`>${name}</strong>`)) || "";
const card = (h, name) => (h.split('<a class="passport-card ').slice(1).find(c => c.includes(`>${name}</h2>`)) || "").split("</a>")[0];
const top = h => (h.match(/top-verdict"><div class="[^"]*?s-(\w+)/) || [])[1];
// The words of every stamp on the page, and of the bridge's own.
const stampWords = h => [...h.matchAll(/class="stamp [^"]*"[^>]*>([^]*?)<\/div>/g)].map(m => text(m[1]));
const topWords = h => stampWords(h.slice(h.indexOf('<div class="top-verdict">')))[0];
const headline = h => text((h.match(/verdict-main">([^]*?)<\/h1>/) || ["", ""])[1]);
// The sample with every chain and asset "covered" (balanced, in the page's words) and no alarms. Alder keeps its coin off by tx fees.
const calm = change => file(d => {
  d.chains.forEach(c => { c.verdict = "covered"; c.verdict_line = "Balanced."; c.card_line = ""; c.assets.forEach(a => { if (a.status !== "nothing bridged") a.status = "covered"; for (const k of ["custody", "balance"]) a[k] = a[k] || { text: "1.0" }; a.circulating = a.circulating || { total: { text: "1.0" }, by_chain: [] }; }); });
  for (const k of Object.keys(d.bridge)) if (/^chains_(?!total)/.test(k)) d.bridge[k] = 0;
  Object.assign(d.bridge, { verdict: "covered", chains_covered: 9, alarms_count: 0 }); d.alarms = [];
  if (change) change(d);
});
const BAD_WORD = /\b(undefined|null|NaN|Infinity)\b|\[object/;
const tick = () => new Promise(r => setImmediate(r));

// The elements in the page's text that match a selector such as "a[data-chain], h1". Enough for what the page looks up.
function find(owner, sel, doc) {
  const plain = t => t.replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
  if (owner.seenIn !== owner.innerHTML) {
    owner.seenIn = owner.innerHTML;
    owner.parts = [...owner.innerHTML.matchAll(/<([a-z]\w*)((?:\s+[\w-]+="[^"]*")*)\s*>/g)].map(m => {
      const attrs = Object.fromEntries([...m[2].matchAll(/([\w-]+)="([^"]*)"/g)].map(a => [a[1], plain(a[2])]));
      const e = { tagName: m[1].toUpperCase(), owner, scrolled: false, hasAttribute: k => k in attrs, getAttribute: k => k in attrs ? attrs[k] : null,
        focus() { doc.activeElement = e; }, scrollIntoView() { e.scrolled = true; } };
      return e;
    });
  }
  const want = sel.split(",").map(x => x.trim().match(/^([a-z]\w*)?(?:\[([\w-]+)\])?$/));
  return owner.parts.filter(e => want.some(([, tag, attr]) => (!tag || e.tagName === tag.toUpperCase()) && (!attr || e.hasAttribute(attr))));
}

// Opens the page as a browser would. "reply" says what status.json gives: an object, "404", "down", "hang" (answers only when
// answerLate is called, or fails when the page stops waiting), "cut" (the answer breaks off) or {raw:"..."}. "readings" says the same for the list of
// kept readings, and "kept" for each of them by its name.
async function open({ search = "", hash = "", reply = file(), history = "404", readings = "404", kept = {}, wait = true } = {}) {
  const els = {}, timers = [], on = {}, asked = [];
  const el = id => els[id] || (els[id] = {
    id, innerHTML: "", handlers: {}, classes: new Set(),
    classList: { add: c => els[id].classes.add(c), remove: c => els[id].classes.delete(c), toggle() {} },
    addEventListener(t, f) { this.handlers[t] = f; }, contains: e => e.owner === els[id] && els[id].parts.includes(e) && els[id].seenIn === els[id].innerHTML,
    querySelectorAll: sel => find(els[id], sel, doc), querySelector: sel => find(els[id], sel, doc)[0] || null
  });
  const doc = { title: "", getElementById: el, querySelectorAll: () => [], addEventListener: (t, f) => { on[t] = f; }, activeElement: null };
  if (/id="preview-toolbar"[^>]*hidden/.test(HTML)) el("preview-toolbar").classes.add("hidden");
  const p = { now: NOW, reply, history, readings, kept, stack: [], asked, timers, waits: new Map(), scrolls: 0, draws: 0 };
  let page = "";
  Object.defineProperty(el("app"), "innerHTML", { get: () => page, set: h => { page = h; p.draws++; els.app.seenIn = null; if (doc.activeElement && doc.activeElement.owner === els.app) doc.activeElement = null; } });
  const location = { search, hash, pathname: "/index.html" };
  class Clock extends Date { constructor(...a) { a.length ? super(...a) : super(p.now); } static now() { return p.now; } }
  const box = {
    document: doc,
    URLSearchParams, AbortController, Date: Clock,
    setInterval: (f, ms) => timers.push({ f, ms }), setTimeout: (f, ms) => { p.waits.set(p.waits.size + 1, { f, ms }); return p.waits.size; }, clearTimeout: id => p.waits.set(id, null),
    fetch: async (url, opt) => {
      asked.push({ url, cache: opt && opt.cache });
      const own = (url.match(/^readings\/(.*)\.json$/) || [])[1]; // the same kinds of answer for every file
      const r = url === "history.json" ? p.history : own === "index" ? p.readings : own !== undefined ? (Object.prototype.hasOwnProperty.call(p.kept, own) ? p.kept[own] : "404") : p.reply;
      if (r === "down") throw new TypeError("network");
      if (r === "hang") return new Promise((ok, no) => {
        if (opt && opt.signal) opt.signal.addEventListener("abort", () => no(new Error("stopped")));
        p.answerLate = d => ok({ ok: true, status: 200, json: async () => box.parse(JSON.stringify(d)) }); });
      if (r === "cut") return { ok: true, status: 200, json: async () => { throw new TypeError("broke off"); } };
      if (r === "404") return { ok: false, status: 404, json: async () => ({}) };
      return { ok: true, status: 200, json: async () => box.parse(r && r.raw !== undefined ? r.raw : JSON.stringify(r)) };
    }
  };
  box.window = box;
  box.location = location;
  box.addEventListener = (t, f) => { const before = on[t]; on[t] = before ? e => { before(e); f(e); } : f; };
  box.scrollTo = () => { p.scrolls++; };
  const goTo = url => { location.hash = (url.match(/#.*/) || [""])[0]; location.search = (url.match(/\?[^#]*/) || [""])[0]; };
  box.history = { replaceState: (a, b, url) => { p.replaced = url; goTo(url); }, pushState: (a, b, url) => { p.stack.push(location.pathname + location.search + location.hash); p.pushed = url; goTo(url); } };
  vm.createContext(box);
  vm.runInContext("var parse = s => JSON.parse(s);", box);
  vm.runInContext(SCRIPT + "\n;globalThis.inside={state,render,SAMPLE_DATA,ORDER_PALETTE,CHAIN_LOOKS,esc,pctNum,part,coinText,shortAmount};", box);
  Object.assign(p, {
    inside: box.inside, location, doc, box, app: el("app"),
    event: t => { on[t](); return p.html(); },
    live: () => el("live-state").textContent || "",
    find: sel => find(el("app"), sel, doc),
    click: e => { let kept = true; el("app").handlers.click({ target: { closest: sel => find(el("app"), sel, doc).includes(e) ? e : null }, preventDefault() { kept = false; } }); return !kept; },
    waitOver: () => { for (const w of p.waits.values()) if (w && w.ms <= 45000) w.f(); return p.settle(); },
    html: () => el("app").innerHTML,
    toolbar: () => el("preview-toolbar"),
    settle: async () => { for (let i = 0; i < 4; i++) await tick(); return p.html(); },
    reload: async r => { if (r !== undefined) p.reply = r; timers.filter(t => t.ms === 60000).forEach(t => t.f()); return p.settle(); },
    clockOnly: () => { timers.filter(t => t.ms !== 60000).forEach(t => t.f()); return p.html(); },
    back: () => { goTo(p.stack.pop()); on.popstate(); return p.settle(); },
    address: () => location.search + location.hash,
    pick: name => { const s = p.find("[data-reading]")[0]; el("app").handlers.change({ target: { value: name, closest: q => q === "[data-reading]" ? s : null } }); return p.settle(); },
    go: h => { location.hash = h ? "#" + encodeURIComponent(h) : ""; if (on.hashchange) on.hashchange(); return p.html(); },
    sim: async m => { const b = { getAttribute: () => m }; el("preview-toolbar").handlers.click({ target: { closest: () => b } }); return p.settle(); }
  });
  if (wait) await p.settle();
  return p;
}

// How far apart two colours look (0 is the same), and the contrast between them.
const linear = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255).map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const lab = h => { const [r, g, b] = linear(h), f = Math.cbrt, l = f(.4122214708 * r + .5363325363 * g + .0514459929 * b), m = f(.2119034982 * r + .6806995451 * g + .1073969566 * b), s = f(.0883024619 * r + .2817188376 * g + .6299787005 * b); return [.2104542553 * l + .793617785 * m - .0040720468 * s, 1.9779984951 * l - 2.428592205 * m + .4505937099 * s, .0259040371 * l + .7827717662 * m - .808675766 * s]; };
const apart = (a, b) => { a = lab(a); b = lab(b); return 100 * Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]); };
const contrast = (a, b) => { const [x, y] = [a, b].map(h => linear(h).reduce((t, c, i) => t + c * [.2126, .7152, .0722][i], 0)).sort((p, q) => q - p); return (x + .05) / (y + .05); };
// The state colours a chain colour must keep away from: short, unresolved, not read, the amber once used for short with a cause (no state wears it now), in flight and balanced, in light then dark.
const STATE_COLOURS = [...CSS.matchAll(/--c-(short|unresolved|not-read|short-exp|in-flight|covered):\s*(#\w{6})/g)].map((m, i) => ({ name: `${m[1]} ${i < 6 ? "light" : "dark"}`, hex: m[2] }));
// The colour of each real chain. The two Bitcoin chains share one.
const CHAIN_COLOURS = { ergo: "#ff5537", cardano: "#0033ad", bitcoin: "#f7931a", "bitcoin-runes": "#f7931a", ethereum: "#8c8ceb", binance: "#f0b90b", doge: "#757575", firo: "#9b1c2e", handshake: "#693afa" };
// The logo of each real chain: the start of the sha256 of its view and its shapes. A logo changed on purpose needs a new value here.
const CHAIN_LOGOS = { ergo: "997cffcfdef4b384", cardano: "7f1b40f4ec7a6185", bitcoin: "2448f8848c301eea", "bitcoin-runes": "7943d1a039cb34ba", ethereum: "00f821dbf1241d96", binance: "2e0d50a8e08a63ae", doge: "32be62f3addcb53a", firo: "02018932ea9e1c30", handshake: "58b9037bd8060809" };
const logoHash = svg => { const m = svg.match(/^<svg viewBox="([^"]*)"[^>]*>([^]*)<\/svg>$/); return m ? crypto.createHash("sha256").update(m[1] + m[2]).digest("hex").slice(0, 16) : "no logo"; };
const BADGES = ["ERG", "ADA", "BTC", "RUN", "ETH", "BNB", "DOG", "FIR", "HNS"];
// The sample with its nine invented chains renamed to the nine real keys.
const realChains = change => file(d => {
  const to = Object.fromEntries(d.chains.map((c, i) => [c.key, REAL_KEYS[i]]));
  d.chains.forEach((c, i) => { c.key = REAL_KEYS[i]; c.name = "N-" + REAL_KEYS[i]; c.badge = BADGES[i]; for (const a of c.assets) for (const x of (a.circulating && a.circulating.by_chain) || []) x.chain = to[x.chain] || x.chain; });
  for (const x of [d.bridge, ...d.chains]) for (const s of (x.sitting && x.sitting.by_chain) || []) s.chain = to[s.chain] || s.chain;
  renameMoves(d, to);
  if (change) change(d);
});
const medallion = h => (h.match(/<div class="medallion sans" style="([^"]*)">([^]*?)<\/div>/) || []).slice(1);

// The three bars of the landing page: the custody segments, the blocks under them with their slices, and the segments of what sits on each chain.
const segments = row => [...row.matchAll(/<div class="bar-(seg|none)([^"]*)"(?: style="width:([\d.]+)%;background:([^;"]+)[^"]*")? title="([^"]*)"><span>([^]*?)<\/span><\/div>/g)].map(m => ({ none: m[1] === "none", unread: / unread/.test(m[2]), width: m[3], color: m[4], title: m[5], label: text(m[6]) }));
const bars = h => {
  const own = h.slice(h.indexOf(">Held in custody, by chain<")), from = own.indexOf('<div class="bar-row bar-sit">'), total = own.indexOf(">What sits on each chain<"), row = s => (s.match(/<div class="bar-row">[^]*?<\/div><\/div>/) || [""])[0];
  return { custody: segments(row(own)), blocks: from < 0 ? [] : own.slice(from, total).split('<div class="bar-block" style="width:').slice(1).map(b => ({ width: b.match(/^([\d.]+)%"><div class="bar-fill">/)[1], slices: segments(b) })),
    sitting: total < 0 ? null : segments(row(own.slice(total))), legend: total < 0 ? [] : [...own.slice(total).split('<div class="stat-note')[0].matchAll(/<span class="leg-swatch" style="background:([^;"]+)"><\/span><strong>([^<]*)<\/strong> <span class="mono">([^<]*)<\/span>/g)].map(m => m.slice(1)) };
};
const sitTable = h => { const t = (h.split('data-more="sitting"')[1] || "").split("</details>")[0]; return { head: [...t.matchAll(/<th[^>]*>([^<]*)<\/th>/g)].map(m => m[1]), rows: t.split("<tbody>").slice(1).join("").split("<tr>").slice(1).map(r => [...r.matchAll(/<td data-label="([^"]*)"[^>]*>([^]*?)<\/td>/g)].map(m => [m[1], text(m[2])])) }; };

// How the page shows an amount of a coin: any zero is 0.0, anything else is the text of the file.
const amountShown = t => /^-?0(\.0*)?$/.test(t) ? "0.0" : t;
// The same for an amount with its short form: that is in sight, and the exact one is the title of the element.
const shownAs = x => `<span class="mono"${amountShown(x.text) === x.short ? "" : ` title="${x.text}"`}>${x.short.replace("<", "&lt;")}</span>`;
// Figures with more than four decimals in the words of a page. Left out: dollars, the cause recorded with a baseline (the owner's own words) and the
// full text of an alarm, which is a finished line of the monitor. Dates, numbers of transfers and transaction ids have no such decimals.
const longFigures = h => text(h.replace(/<div class="(?:cause-box sans|full-text)">[^]*?<\/div>/g, " ")).match(/(?<![\d.,$])[\d,]+\.\d{5,}/g) || [];
// The foot of a card, or null when it has none.
const foot = (h, name) => { const m = card(h, name).match(/<div class="card-foot sans">([^]*?)<\/div>/); return m && text(m[1]); };

const results = [];
async function check(id, says, fn) {
  let why = "";
  const want = (ok, msg) => { if (!ok && !why) why = msg; };
  try { await fn(want); } catch (e) { why = why || "error: " + e.message; }
  results.push(!why);
  console.log(`${why ? "FAIL" : "PASS"} ${id}: ${says}${why ? "\n     why: " + why : ""}`);
}
// The banners of a page without a usable reading, and the one over an old reading of the sample.
const NO_LOAD = /⊘ The reading could not be loaded\. Nothing is shown\./, DAMAGED = /⊘ The reading file is damaged\. Nothing is shown\./, NO_END = /⊘ The reading does not say how long it counts\. Nothing is shown\./;
const OLD_BANNER = /class="stale-banner sans">Last reading 2026-12-24 12:00 UTC, (\d+ (?:minute|hour|day)s?|less than a minute) ago\. There is no newer reading\.<\/div>/;
const OLD_FAILED = /class="stale-banner sans">Last reading 2026-12-24 12:00 UTC, (\d+ (?:minute|hour|day)s?|less than a minute) ago\. A newer one could not be loaded\.<\/div>/;
// Every stamp, card frame and coin frame that has the look of a live state, also the grey one of a live "not read".
const liveLooks = h => [...h.matchAll(/class="(?:stamp|passport-card|asset-block) [^"]*"/g)].map(m => m[0]).filter(c => !/ [sv]-old\b/.test(c) || /[sv]-(short|unresolved|not_read|in_flight|short_explained|covered)\b/.test(c));
// A file that says nothing about how long it counts: it cannot be used, whatever the clock says.
const endless = d => { delete d.valid_until; return d; };
// Every amount and count text in the file that must not be seen on a page without a usable reading.
function figures(d) {
  const out = new Set();
  (function walk(v, k) {
    if (Array.isArray(v)) return v.forEach(x => walk(x, k));
    if (v && typeof v === "object") return Object.keys(v).forEach(x => walk(v[x], x));
    if (["text", "short", "percent", "watchers_percent", "guards_percent", "verdict_line", "card_line", "read_error"].includes(k) && v && /\d/.test(v)) { out.add(String(v)); out.add(amountShown(String(v))); }
    if (["count", "transfers_completed"].includes(k) && v > 9) out.add(String(v));
  })([d.bridge, d.chains], "");
  return [...out].filter(s => s.length > 1);
}
// The words of a file on a page of an old or earlier reading.
const thatDay = t => t.replace(/\btoday's/g, "that day's").replace(/\btoday\b/g, "then").replace(/\bToday\b/g, "Then");
const seen = (h, list) => { const t = " " + text(h).replace(/\d{4}-\d\d-\d\dT[\d:.]+Z/g, "") + " "; return list.filter(s => new RegExp("(^|[^\\d.,])" + s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "($|[^\\d])").test(t)); };

// What of the file "d" is on a page that may show its notice only: cards, stamps, names, alarms, bars, history, figures. "" when nothing is.
const leftOf = (h, d = SAMPLE) => {
  const t = text(h), names = d.chains.filter(Boolean).flatMap(c => [c.name, ...(Array.isArray(c.assets) ? c.assets : []).map(a => a && a.name)]).filter(n => typeof n === "string" && new RegExp(`(^|[^\\w])${n.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}($|[^\\w])`).test(t));
  const alarms = (d.alarms || []).filter(a => t.includes(a.text) || t.includes(a.plain));
  return [cards(h) && "cards", stamps(h).length && "stamps", names.length && "names " + names, alarms.length && "alarms", /alarm-box|open alarm|data-chain|data-more|bar-row|leg-item|summary-grid|class="hist|<svg|\$\d/.test(h) && "a part of the page",
    seen(h, figures(d)).length && "figures " + seen(h, figures(d)), count(h, /class="stale-banner/g) !== 1 && "not one banner"].filter(Boolean).join("; ");
};
// The ways a load can bring no file at all. "hang" is stopped by the page's own time limit.
const NO_FILE = ["down", "404", "cut", "hang"];
const failTo = async (p, how) => { const h = await p.reload(how); return how === "hang" ? p.waitOver() : h; };

(async () => {
  // Item 1
  await check("1a", "a reload that brings a reading that cannot be used, a damaged one or one that cannot be drawn: every chain page is the notice and nothing else, no stamp, no name, no alarm and no figure of it or of the one before", async want => {
    const d = file(), figs = figures(d), p = await open({ reply: d });
    want(figs.length > 80, "too few figures to look for: " + figs.length); want(leftOf(p.html()) !== "", "leftOf sees nothing on a whole page");
    for (const [n, f, banner] of [["no end", endless(clone(d)), NO_END], ["damaged", { raw: "{" }, DAMAGED], ["cannot be drawn", file(x => { x.chains[0].assets.push(null); }), DAMAGED]]) {
      await p.reload(f); for (const c of d.chains) { const h = p.go(c.key); want(banner.test(h) && !leftOf(h), `${n}, ${c.key}: ${text(h).slice(0, 90)} | ${leftOf(h)}`); }
      p.go(""); want(liveLooks(await p.reload(file())).length > 0, n + ": no recovery");
    }
  });
  await check("1b", "a failed reload changes nothing on any chain page while the held reading is current: the same page to the letter, in its live look, without a banner", async want => {
    for (const how of NO_FILE) { const p = await open(), was = SAMPLE.chains.map(c => p.go(c.key)); await failTo(p, how); want(p.inside.state.failed, how + ": the load did not fail");
      SAMPLE.chains.forEach((c, i) => { const h = p.go(c.key); want(h === was[i] && liveLooks(h).length > 0 && !/stale-banner/.test(h), `${how}, ${c.key}: ${text(h).slice(0, 90)}`); }); }
  });
  await check("1c", "the landing page of a reading that cannot be used is the notice and nothing else, as the first file and after a good one: no card, stamp, chain, alarm, bar or figure, not even the number of assets", async want => {
    for (const p of [await open({ reply: endless(file()) }), await open()]) { const h = await p.reload(endless(file())); want(NO_END.test(h) && !leftOf(h), leftOf(h)); want(!/\d+ assets?\b/.test(text(h)), "asset counts left"); want(text(h) === "⊘ The reading does not say how long it counts. Nothing is shown. Independent Bridge Monitor This page tries again every 60 seconds.", text(h)); }
  });
  await check("1d", "open alarms stay listed when the reading is old, also while reloads fail, on both views, under a heading that gives the last reading's time; a failed load leaves those of a current one as they are; a reading that cannot be used lists none", async want => {
    for (const bad of ["old", "old, failed"]) {
      const p = await open(); p.now = NOW + 3600e3; if (bad !== "old") p.reply = "404";
      let t = text(await p.reload());
      want(/2 open alarms from the last reading \( 2026-12-24T12:00:05Z \)/.test(t), bad + ": no heading");
      want(t.includes(SAMPLE.alarms[0].text) && t.includes(SAMPLE.alarms[1].text), bad + ": alarm lost on landing");
      t = text(p.go("birch"));
      want(/1 open alarm for Birch from the last reading \( 2026-12-24T12:00:05Z \)/.test(t) && t.includes(SAMPLE.alarms[0].text), bad + ": alarm lost on the chain page");
      want(!t.includes(SAMPLE.alarms[1].text), bad + ": another chain's alarm shown");
    }
    const p = await open(); want(!/last reading/.test(p.html()), "fresh page says last reading");
    const t = text(await p.reload("404")); want(/2 open alarms\. Show/.test(t) && !/last reading/.test(t) && SAMPLE.alarms.every(a => t.includes(a.text)), "failed, still current");
    for (const v of ["", "birch"]) { p.go(v); const h = await p.reload(endless(file())); want(!/alarm/.test(h) && !SAMPLE.alarms.some(a => text(h).includes(a.text) || text(h).includes(a.plain)), "alarms of a reading that cannot be used " + v); }
  });

  // Item 2
  const isError = h => /The page could not be drawn\. Nothing is shown\./.test(h) && /stale-banner/.test(h) && !cards(h) && !stamps(h).length;
  await check("2a", "an error while drawing replaces the page with the could-not-be-drawn banner", async want => {
    const p = await open(); want(/s-covered/.test(p.html()), "no good page first");
    p.box.encodeURIComponent = () => { throw new Error("broken"); }; p.now = NOW + 3600e3;
    want(isError(p.clockOnly()), text(p.html()).slice(0, 80)); want(/^Not read/.test(p.live()) && /^Not read/.test(p.doc.title), "title or status line: " + p.live());
    p.box.encodeURIComponent = encodeURIComponent; p.now = NOW;
    want(cards(await p.reload(file())) === 9, "page does not recover with the next good file");
  });
  await check("2b", "a file that cannot be drawn is refused, on the landing page and on a chain page: neither it nor the last good one is drawn, also not after a further failure, until a good file comes", async want => {
    for (const [n, f] of [["an empty asset entry", d => d.chains[0].assets.push(null)], ["a key that cannot be an address", d => { d.chains[1].key = "\ud800"; }]]) for (const hash of ["", "#birch"]) {
      const p = await open({ hash }), h = await p.reload(file(f));
      want(DAMAGED.test(h) && !leftOf(h), `${n} ${hash}: ${text(h).slice(0, 90)} | ${leftOf(h)}`);
      const next = await p.reload("down"); want(NO_LOAD.test(next) && !leftOf(next), n + ": after the next failure " + leftOf(next));
      want(/s-short /.test(await p.reload(file())), n + ": no recovery");
      const first = (await open({ reply: file(f) })).html(); want(DAMAGED.test(first) && !leftOf(first), n + " as first file");
    }
  });
  await check("2c", "an open page turns from current to old by the clock alone, when reloads hang or never run: the figures stay, every live look goes; more time alone never blanks it", async want => {
    const hold = async p => { p.reply = "hang"; await p.reload(); };
    for (const hash of ["", "#birch", "#alder"]) for (const r of [null, hold]) {
      const p = await open({ hash }); if (r) await r(p);
      want(p.timers.some(t => t.ms <= 5000), "no separate clock timer");
      p.now = Date.parse(SAMPLE.valid_until); const before = p.clockOnly(); want(!/stale-banner/.test(before) && liveLooks(before).length > 0, hash + " went old too early");
      for (const [later, ago] of [[1000, "30 minutes"], [90 * 60e3, "2 hours"], [400 * 864e5, "400 days"]]) {
        p.now = Date.parse(SAMPLE.valid_until) + later; const h = p.clockOnly();
        want((h.match(OLD_BANNER) || [])[1] === ago && !liveLooks(h).length, `${hash} after ${ago}: ${text(h).slice(0, 90)} ${liveLooks(h)}`);
        want(seen(h, figures(SAMPLE)).length > (hash ? 5 : 40) && seen(h, figures(SAMPLE).map(thatDay)).join() === seen(before, figures(SAMPLE)).map(thatDay).join(), hash + " figures lost");
      }
    }
  });
  await check("2d", "the clock timer still works after a drawing error", async want => {
    const p = await open(); p.box.encodeURIComponent = () => { throw new Error("broken"); }; p.inside.render(); want(isError(p.html()), "no error page");
    p.now += 3600e3; want(isError(p.clockOnly()), "error page lost"); p.now = NOW; p.box.encodeURIComponent = encodeURIComponent; want(cards(await p.reload(file())) === 9, "no recovery");
  });

  // Item 3
  await check("3a", "a viewed chain missing from the next file leads to a drawn landing page and a cleared address, preview kept", async want => {
    const p = await open({ search: "?preview", hash: "#birch" }); want(/<h1[^>]*>Birch/.test(p.html()), "chain page not drawn");
    const h = await p.reload(file(d => d.chains.splice(1, 1)));
    want(cards(h) === 8, "cards " + cards(h)); want(p.replaced === "/index.html?preview" && p.location.hash === "", "address " + p.replaced);
    want(!BAD_WORD.test(text(h)), "bad word");
  });
  await check("3b", "a part of the page that returns nothing raises an error, so its value cannot be printed", async want => {
    const { part } = (await open()).inside;
    for (const v of [undefined, null, 5, {}]) { let threw = false; try { part(v); } catch (e) { threw = true; } want(threw, "accepted " + v); }
  });
  await check("3c", "any one field removed, null, empty or of the wrong kind: every view still draws or shows a banner, and undefined, null, NaN never appear", async want => {
    const paths = []; (function walk(v, at) { if (v && typeof v === "object") for (const k of Object.keys(v)) { paths.push([...at, k]); walk(v[k], [...at, k]); } })({ ...SAMPLE, recent_transfers: null }, []); // the transfers have a check of their own, TR12
    const p = await open(); let n = 0, drawn = 0;
    for (const at of paths) for (const put of ["remove", null, "", {}, [], true, "shrot", -1]) {
      const d = clone(SAMPLE); let o = d; for (const k of at.slice(0, -1)) o = o[k];
      const last = at[at.length - 1];
      if (put === "remove") { if (Array.isArray(o)) o.splice(last, 1); else delete o[last]; } else o[last] = put;
      p.go(""); await p.reload(d);
      const views = [p.html()];
      if (at[0] === "chains" && at.length > 1 && d.chains[at[1]] && typeof d.chains[at[1]].key === "string") views.push(p.go(SAMPLE.chains[at[1]].key));
      for (const h of views) {
        n++; if (/masthead/.test(h)) drawn++;
        want(h && !BAD_WORD.test(text(h)) && !/(undefined|NaN|\[object)/.test(h), `${at.join(".")} = ${JSON.stringify(put)}: ${(text(h).match(/.{0,30}(undefined|null|NaN|\[object).{0,20}/) || ["bad attribute or empty"])[0]}`);
      }
    }
    want(n > 10000 && drawn === n, `views ${n}, drawn ${drawn}`);
  });

  // Item 4
  await check("4a", "without ?preview and with no status.json: load-failed banner, no cards, no sample chain, no toolbar", async want => {
    for (const s of ["", "?x=1", "?nopreview", "?preview=0", "?preview=false", "?preview=1", "?a=1&preview", "?PREVIEW"]) for (const r of ["404", "down"]) {
      const p = await open({ search: s, reply: r }), h = p.html();
      want(NO_LOAD.test(h) && !cards(h) && !stamps(h).length, s + r + ": " + text(h).slice(0, 80));
      want(!NAMES.some(x => h.includes(x)), "sample chain drawn");
      want(p.toolbar().innerHTML === "" && p.toolbar().classes.has("hidden"), "toolbar shown");
      await p.reload(); want(!cards(p.html()), "cards after the second failure");
    }
    want(!/Preview Mode|data-sim/.test(HTML.slice(HTML.indexOf("<body>"), HTML.indexOf("<script>"))), "toolbar is in the page's own HTML");
  });
  await check("4b", "with ?preview and no status.json: toolbar and built-in sample, 30 minutes ahead, still fresh after later reloads", async want => {
    for (const s of ["?preview"]) {
      const p = await open({ search: s, reply: "404" }), h = p.html();
      want(cards(h) === 9 && /SAMPLE DATA/.test(h) && !/stale-banner/.test(h), "sample not drawn for " + s);
      want(/Preview Mode/.test(p.toolbar().innerHTML) && !p.toolbar().classes.has("hidden"), "no toolbar");
      want(h.includes("2026-12-24T12:35:00.000Z"), "valid_until not 30 minutes ahead");
      for (let i = 0; i < 8; i++) { p.now += 2 * 3600e3; await p.reload(); want(!/stale-banner/.test(p.html()) && /SAMPLE DATA/.test(p.html()), "sample went stale, failed or lost its tag on reload"); }
    }
  });
  await check("4c", "with ?preview, a real status.json is drawn instead, and later failures never bring the sample back", async want => {
    const p = await open({ search: "?preview", reply: file(d => { d.sample = false; d.chains[0].name = "RealOne"; }) });
    want(/RealOne/.test(p.html()) && !/SAMPLE DATA/.test(p.html()), "real file not drawn");
    for (const r of ["down", "404"]) { const h = await p.reload(r); want(/RealOne/.test(h) && !/Alder|SAMPLE DATA/.test(h) && !/stale-banner/.test(h), "sample came back: " + r); }
    const h = await p.reload({ raw: "{" }); want(DAMAGED.test(h) && !leftOf(h) && !/RealOne/.test(h), "after a damaged file"); const n = await p.reload("404"); want(NO_LOAD.test(n) && !leftOf(n), "sample came back after both");
  });
  await check("4d", "the preview buttons work: an old reading with its figures and no live look, a load error, and back to normal", async want => {
    const p = await open({ search: "?preview", reply: "404" });
    const h = await p.sim("stale"); want(/Last reading 2026-12-24 12:05 UTC, less than a minute ago\. There is no newer reading\./.test(h) && !liveLooks(h).length && cards(h) === 9 && h.includes("1,840,250.0 ALD"), "stale: " + text(h).slice(0, 90)); const f = await p.sim("fail"); want(NO_LOAD.test(f) && !leftOf(f), "fail");
    want(/s-covered/.test(await p.sim("live")), "live");
  });
  await check("4e", "the built-in sample equals the sample file, value for value and field for field", async want => {
    const own = clone((await open()).inside.SAMPLE_DATA);
    let n = 0; (function walk(a, b, at) { if (a && typeof a === "object") { want(b && typeof b === "object" && Array.isArray(a) === Array.isArray(b) && (!Array.isArray(a) || a.length === b.length), "shape differs at " + at); want(Object.keys(a).sort().join() === Object.keys(b).sort().join(), "fields differ at " + at); for (const k of Object.keys(a)) walk(a[k], b[k], at + "/" + k); } else { n++; want(a === b, `${at}: ${a} is not ${b}`); } })(own, SAMPLE, "");
    want(n > 800, "only " + n + " values compared");
  });
  await check("4f", "the only requests are status.json with cache no-store, once at the start and every 60 seconds, and history.json and the list of kept readings beside it; the page holds no picture and no data: address but its empty icon", async want => {
    const p = await open(); await p.reload(); const own = p.asked.filter(a => a.url === "status.json"); want(own.length === 2 && own.every(a => a.cache === "no-store") && p.asked.map(a => a.url).sort().join() === "history.json,history.json,readings/index.json,status.json,status.json", JSON.stringify(p.asked));
    want(p.timers.filter(t => t.ms === 60000).length === 1, "no 60 second timer");
    want(!/<image\b/i.test(HTML) && !/data:[a-z]+\//i.test(HTML), "a picture or a data: address");
    const named = [...HTML.matchAll(/\b(src|srcset|href|action|poster)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi)].map(m => m[2]).filter(v => !["\"data:,\"", "\"#\"", "\"${esc(chainAddress(c.key))}\"", "\"${esc(url)}\"", "\"#transfers\"", ...["transfer-${r.event}", "transfers-${way}-${c.key}", "transfers-${other}-${route.chain}"].map(x => "\"${esc(chainAddress(`" + x + "`))}\"")].includes(v));
    // The sites a reader can follow a transaction to. They stand in one table, only links are made of them, and nothing else on the page names a site.
    const sites = (SCRIPT.match(/const TX_PAGES = \{[^]*?\n\};/) || [""])[0]; want(count(sites, /"https:\/\/[\w.]+\/[\w\/.?]*"/g) === 9 && count(SCRIPT, /\bTX_PAGES\b/g) === 3 && count(SCRIPT, /\btxAddress\(/g) === 2, "the table of sites, or its use");
    // The one address of the project's own papers, spelled out in full here. A copy of the monitor kept elsewhere changes it here and in the page.
    const repo = 'const REPO_FILES = "https://github.com/cannonQ/rosen-reserve-monitor/blob/main/";'; want(SCRIPT.split(repo).length === 2 && count(SCRIPT, /\bREPO_FILES\b/g) === 2 && count(SCRIPT, /\bchartAddress\(/g) === 2, "the address of the project's papers, or its use");
    want(!named.length && !/url\(|image-set\(|@import|https?:\/\/|["'`]\/\/[\w-]/.test(HTML.replace(sites, '').replace(repo, '')), "the page names another file or site: " + named);
    want(!/setAttribute\(\s*["'`](src|href|srcset|style)["'`]/i.test(HTML), "the script sets an address or a style on an element");
    want(count(HTML, /<link\b/g) === 1 && count(HTML, /<script\b/g) === 1 && !/<(img|iframe|object|embed|video|audio|source|form)\b/i.test(HTML), "a tag that can load something");
    want(count(SCRIPT, /\bfetch\(/g) === 1 && !/new (Image|XMLHttpRequest|WebSocket|EventSource|Worker)|sendBeacon|importScripts|\bimport\s*\(/.test(SCRIPT), "another way out in the script");
  });

  // Items 5, 6, 7
  await check("5", "each card is a link to its chain, and links and buttons have a visible focus style", async want => {
    const h = (await open()).html(), links = [...h.matchAll(/<a class="passport-card [^>]*href="#([^"]+)"/g)].map(m => m[1]);
    want(links.join() === SAMPLE.chains.map(c => c.key).join(), "links " + links); want(!/tabindex="-1"/.test(h), "taken out of tab order");
    want(/\.passport-card:focus-visible\s*\{\s*outline:\s*3px solid/.test(CSS) && /\.btn:focus-visible/.test(CSS), "no focus style");
  });
  await check("6a", "no inline event handler anywhere, and a key with quotes stays inside its attributes and still opens", async want => {
    want(!/\son\w+\s*=\s*["']/.test(HTML), "inline handler in the page");
    const key = `a');alert(1);('"><b>`, p = await open({ reply: file(d => { d.chains[0].key = key; }) }), h = p.html();
    want(!/\son\w+=/.test(h) && !h.includes(key), "raw key in the page");
    want(h.includes('data-chain="a&#39;);alert(1);(&#39;&quot;&gt;&lt;b&gt;"'), "key not escaped in data-chain");
    want(/<h1[^>]*>Alder/.test(p.go(key)), "chain does not open");
  });
  await check("6b", "markup in every text of the file at once never becomes a tag, an attribute or a style", async want => {
    const evil = `"><img src=x onerror='alert(1)'>;color:red`, keep = new Set(["key", "chain", "verdict", "status", "read_to", "valid_until", "state", "finding"]);
    const d = file(); (function walk(o) { for (const k of Object.keys(o)) { if (o[k] && typeof o[k] === "object") walk(o[k]); else if (typeof o[k] === "string" && !keep.has(k)) o[k] = evil; } })(d);
    d.chains.forEach(c => { c.order = evil; }); d.chains[1].verdict = evil; d.chains[0].assets[0].status = evil;
    // Every second transfer keeps its two chains, so that the views of one chain have rows too. The names of the sources are texts of the file as well.
    const moves = d.recent_transfers, own = file().recent_transfers.transfers; moves.read_error = null; moves.sources[evil] = evil; moves.transfers.forEach((r, i) => { if (i % 2) { r.from = own[i].from; r.to = own[i].to; } });
    const p = await open({ reply: d }), okAttr = new Set(["class", "style", "title", "href", "data-chain", "data-home", "data-alarm-link", "data-alarm-list", "data-more", "data-summary", "data-label", "data-coins", "data-transfer", "data-counts", "data-row", "aria-label", "colspan"]), moved = ["transfers", "transfer-90445", ...SAMPLE.chains.flatMap(c => ["out", "in"].map(w => `transfers-${w}-${c.key}`))];
    want(count(p.html(), /class="card-counts/g) === 9 && count(p.html(), /class="move"/g) === 10, "the transfers are not on the front page");
    for (const v of ["", ...SAMPLE.chains.map(c => c.key), ...moved]) {
      const h = p.go(v); want(!isError(h) && !/stale-banner sans">⊘ (?!The file disagrees)/.test(h) && (moved.includes(v) ? /<h1>Transfers/.test(h) && !/the list is damaged/.test(h) : stamps(h).length > 0) && h.includes("&lt;img"), "view not drawn: " + v); want(!/<img|onerror='/.test(h), "tag got in: " + v);
      for (const [, attrs] of h.matchAll(/<\w+((?:\s+[\w-]+="[^"]*")*)\s*\/?>/g)) for (const m of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) {
        want(okAttr.has(m[1]), "attribute " + m[1]); if (m[1] === "style") want(!/red|img/.test(m[2]), "style " + m[2]);
      }
    }
  });
  await check("6c", "widths are always numbers from 0 to 100, whatever the percent says; a bad share is left out of the bar", async want => {
    const { pctNum } = (await open()).inside;
    want(pctNum("100") === 100 && pctNum(0) === 0 && pctNum("69.47") === 69.47, "good percents"); for (const v of ["250", 100.01, -5, "-5", "1;x", "5%", "", null, "1e3", NaN, {}]) want(pctNum(v) === null, "took " + v);
    const p = await open({ reply: file(d => { d.chains[0].custody_share.percent = "10;position:fixed"; d.chains[2].custody_share.percent = "900"; d.chains[1].rewards.watchers_percent = "70%;x"; }) });
    for (const h of [p.html(), p.go("birch")]) for (const m of h.matchAll(/width:([^;"]*)/g)) want(/^\d+(\.\d+)?%$|^\d+px$/.test(m[1]) && parseFloat(m[1]) <= 100, "width " + m[1]);
    want(/Left out of bar[^)]*\): Alder, Cedar, Juniper/.test(text(p.go(""))) && !/900/.test(p.html()), "bad share not named");
  });
  await check("7", "a chain page opens from its address on load, follows back and forward, and works with ?preview", async want => {
    for (const s of ["", "?preview"]) {
      const p = await open({ search: s, hash: "#black-walnut" }); want(/<h1[^>]*>Black Walnut/.test(p.html()), "not opened on load");
      want(cards(p.go("")) === 9, "back"); want(/<h1[^>]*>Elm/.test(p.go("elm")), "forward"); want(/<a class="btn" href="#"/.test(p.html()), "no link to the landing page");
    }
    want(cards((await open({ hash: "#nowhere" })).html()) === 9, "unknown chain"); want(cards((await open({ hash: "#%E0%A4%A" })).html()) === 9, "broken address");
  });

  // Item 8
  await check("8", "Loading shows in the not-read look until the first answer, with no cards", async want => {
    const p = await open({ reply: "hang" }), h = p.html(); want(/class="stale-banner[^>]*>⊘ LOADING/.test(h) && !cards(h), text(h).slice(0, 60));
    want(/\.stale-banner \{[^}]*--c-not-read[^}]*dashed/.test(CSS), "not the not-read look");
    const q = await open({ wait: false }); want(/LOADING/.test(q.html()), "not shown at once"); want(cards(await q.settle()) === 9, "never replaced");
  });

  // Item 9
  await check("9", "chains the page has no entry for: nine different colours by order, dark enough for white text, each away from every state colour", async want => {
    const pal = (await open()).inside.ORDER_PALETTE; want(pal.length === 9 && new Set(pal).size === 9, "not nine"); want(STATE_COLOURS.length === 12, "state colours " + STATE_COLOURS.length);
    pal.forEach((c, i) => { want(contrast(c, "#ffffff") >= 4.5, c + " too light for white text"); STATE_COLOURS.forEach(s => want(apart(c, s.hex) >= 10, `${c} near state ${s.name}`)); if (i) want(apart(c, pal[i - 1]) >= 15, `${c} near ${pal[i - 1]}`); });
  });
  await check("9a", "the nine real chains: eight different colours, Bitcoin and Bitcoin Runes sharing one orange by choice, each the colour set for its key", async want => {
    const looks = (await open()).inside.CHAIN_LOOKS; want(Object.keys(looks).join() === REAL_KEYS.join(), "keys " + Object.keys(looks));
    for (const k of REAL_KEYS) want(looks[k].color === CHAIN_COLOURS[k], `${k} is ${looks[k].color}`);
    want(new Set(REAL_KEYS.map(k => looks[k].color)).size === 8 && looks.bitcoin.color === looks["bitcoin-runes"].color, "not eight, or the shared one is not Bitcoin's");
    REAL_KEYS.forEach((k, i) => { if (i && k !== "bitcoin-runes") want(apart(looks[k].color, looks[REAL_KEYS[i - 1]].color) >= 15, `${k} near ${REAL_KEYS[i - 1]}`); });
  });
  await check("9b", "real chain colours keep away from every state colour, except for these near clashes, known and accepted: Ergo orange-red near short (dark), Cardano blue near in flight (light), both Bitcoin oranges near unresolved (dark), Ethereum violet near in flight (dark), Binance yellow near the amber no state wears now (dark), Firo red near short and unresolved (light)", async want => {
    const looks = (await open()).inside.CHAIN_LOOKS, near = REAL_KEYS.flatMap(k => STATE_COLOURS.filter(s => apart(looks[k].color, s.hex) < 10).map(s => `${k}: ${s.name}`));
    want(STATE_COLOURS.length === 12, "state colours " + STATE_COLOURS.length);
    want(near.join() === ["ergo: short dark", "cardano: in-flight light", "bitcoin: unresolved dark", "bitcoin-runes: unresolved dark", "ethereum: in-flight dark", "binance: short-exp dark", "firo: short light", "firo: unresolved light"].join(), "near " + near.join(", "));
  });
  await check("9c", "text on each real chain's colour reaches a contrast of 4.5 and its logo 3, except four logos drawn in white as Rosen draws them: Binance (1.80), Bitcoin and Bitcoin Runes (2.30) and Ethereum (2.97)", async want => {
    const looks = (await open()).inside.CHAIN_LOOKS;
    for (const k of REAL_KEYS) { const { color, text: ink, logo } = looks[k]; want(contrast(color, ink) >= 4.5, `${k} text ${contrast(color, ink).toFixed(2)}`); const low = { binance: "1.80", bitcoin: "2.30", "bitcoin-runes": "2.30", ethereum: "2.97" }, got = contrast(color, logo); want(logo === "#ffffff" && (low[k] ? got.toFixed(2) === low[k] : got >= 3), `${k} logo ${got.toFixed(2)}`); }
    const p = await open({ reply: realChains() }), front = p.html(), segs = h => [...h.matchAll(/class="bar-seg sans" style="width:[\d.]+%;background:([^;"]+);color:([^;"]+)"/g)].map(m => m[1] + m[2]), pairs = REAL_KEYS.map(k => looks[k].color + looks[k].text);
    for (const h of [front, p.go("bitcoin")]) want(count(h, /class="bar-seg sans"/g) > 0 && segs(h).length === count(h, /class="bar-seg sans"/g) && segs(h).every(x => pairs.includes(x)), "a bar label without its own text colour");
  });

  // Items 10, 11
  await check("10", "every bar label sits in the wrap-and-hide holder, so a label that does not fit is hidden whole; the legend names all", async want => {
    want(/\.bar-seg \{[^}]*overflow: hidden[^}]*flex-wrap: wrap/.test(CSS) && /\.bar-seg::before \{[^}]*height: 100%/.test(CSS) && /\.bar-seg > span \{ flex: none/.test(CSS), "rule missing");
    const p = await open(); for (const h of [p.html(), p.go("cedar")]) { want(count(h, /class="bar-seg/g) > 0 && [...h.matchAll(/class="bar-seg[^>]*>([^]*?)<\/div>/g)].every(m => /^<span>[^<]+<\/span>$/.test(m[1].replace(/<\/?bdi>/g, ""))), "bare label"); }
    const [held, sits] = p.go("").split(">What sits on each chain<"); want(count(held, /class="leg-item"/g) === 8 && count(sits, /class="leg-item"/g) === 9, "legend");
  });
  await check("11", "alarms name the chain by its name, not its key; a chain not in the file keeps its key", async want => {
    const p = await open({ reply: file(d => { d.alarms[0].chain = "black-walnut"; d.alarms[1].chain = "gone"; }) });
    want(/BALANCE FELL Black Walnut · Pebble/.test(text(p.html())) && !/>[^<]*black-walnut/.test(p.html()), "key shown"); want(/NOT READ gone 2026/.test(text(p.html())), "unknown chain lost");
  });

  // The states, the amounts and the loading of the file
  await check("S1", "valid JSON of the wrong shape, and broken JSON, are a damaged file: the notice and nothing else, as first file, after a good one and in the preview", async want => {
    const bad = { "no chains": file(d => { delete d.chains; }), "chains not a list": file(d => { d.chains = {}; }), "empty chains": file(d => { d.chains = []; }), "no bridge": file(d => { delete d.bridge; }), "schema 2": file(d => { d.schema = 2; }), "no schema": file(d => { delete d.schema; }), "a chain is null": file(d => { d.chains[3] = null; }), "same key twice": file(d => { d.chains[1].key = "alder"; }), "null": { raw: "null" }, "list": { raw: "[]" }, "text": { raw: '"x"' }, "broken": { raw: '{"schema":1,' } };
    for (const k of Object.keys(bad)) {
      const p = await open(); let h = await p.reload(bad[k]);
      want(DAMAGED.test(h) && !leftOf(h), k + " after a good file: " + text(h).slice(0, 80) + leftOf(h));
      h = (await open({ reply: bad[k] })).html(); want(DAMAGED.test(h) && !leftOf(h), k + " as first file");
      h = (await open({ search: "?preview", reply: bad[k] })).html(); want(DAMAGED.test(h) && !leftOf(h), k + " in preview drew something");
    }
  });
  await check("S2", "a failed reload keeps the real chains as they are drawn, never the sample; after a damaged file nothing is drawn, and a good one recovers", async want => {
    const real = file(d => { d.sample = false; d.chains.forEach((c, i) => { c.key = REAL_KEYS[i]; c.name = "Real " + i; }); }), p = await open({ reply: real }), was = p.html();
    for (const r of NO_FILE) { const h = await failTo(p, r); want(h === was && cards(h) === 9 && /Real 0/.test(h) && !/Alder|SAMPLE DATA/.test(h), r); }
    const h = await p.reload({ raw: "{" }); want(DAMAGED.test(h) && !leftOf(h, real), "damaged: " + leftOf(h, real));
    want(await p.reload(real) === was, "no recovery");
  });
  await check("S3", "only a reading whose times are sound can be old: valid_until past draws it as old; missing, null, not a time, without a time zone, over 24 hours after the reading or before it, or a reading ahead of the clock, draws nothing of it, now and at any later time", async want => {
    const figs = figures(SAMPLE), blank = (h, words, n) => { want(h.includes(`⊘ ${words} Nothing is shown.</div>`) && count(h, /stale-banner/g) === 1, n + ": banner " + text(h).slice(0, 110)); want(!leftOf(h), n + ": left " + leftOf(h)); };
    const timed = (r, v) => file(d => { d.read_to = r; d.valid_until = v; });
    { const h = (await open({ reply: timed("2026-12-24T12:00:05Z", "2026-12-24T12:04:59Z") })).html(); want((h.match(OLD_BANNER) || [])[1] === "4 minutes" && !liveLooks(h).length && seen(h, figs).length > 40, "past"); }
    for (const v of [undefined, null, "", "soon", 9999999999999, "2027", "2027-01-01T00:00:00"]) for (const later of [0, 40 * 864e5]) { const p = await open({ reply: file(d => { d.valid_until = v; }) }); p.now += later; p.clockOnly(); blank(await p.reload(), "The reading does not say how long it counts.", `${v} after ${later}`); }
    for (const v of ["2026-12-24T12:05:01Z", "2026-12-24T12:05:01.5+00:00"]) want(!/stale-banner/.test((await open({ reply: file(d => { d.valid_until = v; }) })).html()), "fresh time refused " + v);
    for (const v of ["2026-12-24T12:05:01Z", "2026-12-24T12:05:00Z"]) { const p = await open({ reply: file(d => { d.valid_until = v; }) }); p.now = Date.parse(v) + 500; want(OLD_BANNER.test(p.clockOnly()) && !liveLooks(p.html()).length, "half a second past " + v); }
    const MISSING = "The time of the reading is missing.", UNREAD = "The last run could not read the chains.", AHEAD = "The time of the reading is ahead of this device's clock.".replace("'", "&#39;"), LONG = "The reading says that it counts for more than 24 hours.", BACKWARDS = "The reading says that it ended before it was made.";
    for (const [n, r, v, words] of [["read_to missing", undefined, "2026-12-24T12:30:05Z", UNREAD], ["read_to null", null, "2026-12-24T12:30:05Z", UNREAD], ["a run that read nothing", null, null, UNREAD], ["read_to not a time", "soon", "2026-12-24T12:30:05Z", MISSING], ["read_to without a zone", "2026-12-24T12:00:05", "2026-12-24T12:30:05Z", MISSING], ["read_to missing, over", undefined, "2026-12-24T12:01:00Z", UNREAD], ["read_to over 5 minutes ahead", "2026-12-24T12:10:01Z", "2026-12-24T12:30:05Z", AHEAD], ["read two hours ahead", "2026-12-24T14:00:00Z", "2026-12-24T14:30:00Z", AHEAD], ["valid over 24 hours", "2026-12-24T12:00:00Z", "2026-12-25T12:00:01Z", LONG], ["valid until 2099", "2026-12-20T00:00:00Z", "2099-01-01T00:00:00Z", LONG], ["valid over 24 hours, over", "2026-12-20T00:00:00Z", "2026-12-24T00:00:00Z", LONG], ["ended before it was made", "2026-12-24T12:00:00Z", "2026-12-24T11:00:00Z", BACKWARDS]])
      { blank((await open({ reply: timed(r, v) })).html(), words, n); const p = await open({ hash: "#birch" }); blank(await p.reload(timed(r, v)), words, n + ", over a good one"); }
    for (const g of [undefined, null, "", "soon", 5, "2026-12-24T12:00:30", "2026-12-24T22:00:00Z"]) blank((await open({ reply: file(d => { d.read_to = null; d.generated = g; }) })).html(), MISSING, "no read_to, generated " + g);
    want(!/stale-banner/.test((await open({ reply: timed("2026-12-24T12:10:00Z", "2026-12-24T12:30:00Z") })).html()), "5 minutes ahead refused");
    want(!/stale-banner/.test((await open({ reply: timed("2026-12-24T12:00:00Z", "2026-12-25T12:00:00Z") })).html()), "24 hours refused");
  });
  await check("S4", "an unknown verdict or status draws as not read, with no balanced look and no amounts", async want => {
    for (const w of ["shrot", "constructor", "toString", "Covered", null, undefined, 7]) {
      const p = await open({ reply: file(d => { d.chains[0].verdict = w; d.chains[0].assets[0].status = w; d.chains[1].assets[1].status = w; }) }), h = p.html(), c = card(h, "Alder");
      want(/^v-not_read/.test(c) && /⊘ NOT READ/.test(c) && !/covered|balanced/i.test(c) && !/\$/.test(c), w + " card"); want(top((await open({ reply: calm(d => { d.bridge.verdict = w; }) })).html()) === "not_read", w + " bridge stamp");
      want(/Custody: —/.test(text(p.go("alder"))), w + " custody on the chain page");
      const a = p.go("alder"); want(/NOT READ/.test(block(a, "ALD")) && !/\d,\d/.test(block(a, "ALD")) && !/All 4 assets are balanced/.test(a), w + " asset"); want(/^v-not_read/.test(block(p.go("birch"), "Pebble")), w + " Pebble");
    }
  });
  await check("S5", "the six states each draw with their own symbol and words; the two balanced ones share one calm look and the other four have their own border style, as has a reading that is not current, in light and dark", async want => {
    const p = await open(), h = p.html(), say = { Birch: "short ▲ SHORT", Elm: "unresolved ◆ UNRESOLVED", Juniper: "not_read ⊘ NOT READ", Dogwood: "short_explained ≈ BALANCED, TX FEES", Cedar: "in_flight ◩ IN FLIGHT", Alder: "covered ≈ BALANCED, TX FEES", Fir: "covered ● BALANCED" };
    for (const n of Object.keys(say)) { const [v, ...w] = say[n].split(" "); want(card(h, n).startsWith("v-" + v + '"') && card(h, n).includes(`<span>${w.join(" ")}</span>`), n); }
    const borders = [...CSS.matchAll(/\.v-(\w+) \{ border: ([^;]+);/g)].map(m => m[2]); want(borders.length === 6 && new Set(borders).size === 6 && /\n  \.v-old \{ border: 1\.5px dashed var\(--c-not-read\)/.test(CSS), "borders " + borders);
    want(CSS.includes(".v-short_explained, .v-covered { border: 1.5px solid var(--rule); background: var(--paper); }") && CSS.includes(".stamp.s-short_explained, .stamp.s-covered { color: var(--c-covered); background: var(--bg-covered); }") && CSS.includes(".hist .s-fill-short_explained, .hist .s-fill-covered { fill: var(--c-covered); background: var(--c-covered); }") && count(CSS, /short_explained/g) === 3 && !/var\(--(c|bg)-short-exp\)/.test(CSS), "the two balanced states do not share one look");
    want(count(CSS, /--c-(short|unresolved|not-read|short-exp|in-flight|covered):/g) === 12, "a state colour is missing in light or dark");
    want(cardStates(h).join() === SAMPLE.chains.map(c => c.verdict).join(), "a card's state differs from the file");
  });
  await check("S6", "null is a dash or words, never zero, and partial totals say at least", async want => {
    const p = await open({ reply: file(d => { d.bridge.owed_value = null; d.bridge.transfers_completed = null; d.chains[3].traffic = null; d.chains[3].rewards = null; d.chains[3].watchers = null; }) }), h = p.html(), t = text(h);
    want(/Custody Value at least \$3,022,729\.34 \(7 unpriced\)/.test(t), "at least"); want(/Owed Value — /.test(t) && /Completed Transfers — at least \$19,612,575\.68/.test(t), "bridge null");
    want(/Custody: —/.test(text(card(h, "Juniper"))) && !/\$|\b0\b/.test(text(card(h, "Juniper"))), "Juniper card");
    const j = text(block(p.go("juniper"), "JUN")); want(/Held in custody Not read Owed \(circulating total\) Not read/.test(j) && !/\$|\d/.test(j), "Juniper asset " + j);
    want(/Withdrawals — \/ — Completed Value — .*Watchers registered Not read .*Watchers: — Guards: — Locked by watchers Not read /.test(text(p.go("dogwood"))), "nulls on a chain page");
  });
  await check("S7", "chains stay in the order given by the order field, whatever their state or place in the file", async want => {
    const h = (await open({ reply: file(d => { d.chains.reverse(); d.chains[0].verdict = "short"; }) })).html(); want([...h.matchAll(/card-name">([^<]+)/g)].map(m => m[1]).join() === NAMES.join(), "order");
  });
  await check("S8", "every amount is printed on its own chain page as the short figure of the file, with the exact one as its title, and a file without short figures gives the exact one in sight; dollars are as the file gives them", async want => {
    const p = await open();
    for (const c of SAMPLE.chains) { const h = p.go(c.key); for (const a of c.assets) for (const x of [a.custody, a.circulating && a.circulating.total, a.balance, a.balance_if_owed]) if (x) want(h.includes(shownAs(x)), `${a.key} ${x.text}`);
      for (const x of [c.traffic.value_completed, c.traffic.bridge_fee_value, c.traffic.network_fee_value, c.custody_value]) if (x) want(h.includes(x.text), c.key + " " + x.text); }
    const cut = x => { if (x && typeof x === "object") { delete x.short; Object.values(x).forEach(cut); } }, old = await open({ reply: file(cut) });
    for (const c of SAMPLE.chains) { const h = old.go(c.key); for (const a of c.assets) for (const x of [a.custody, a.balance]) if (x) want(h.includes(`<span class="mono">${amountShown(x.text)}</span>`), "without a short figure: " + a.key); }
  });
  await check("S9", "the headline has one fixed order, short, unresolved, not read, in flight, balanced with tx fees, balanced, and leaves out states with a count of zero", async want => {
    want(text((await open()).html()).includes("9 chains: 1 short, 1 unresolved, 1 not read, 1 in flight, 2 balanced with tx fees, 3 balanced"), "sample headline");
    const t = text((await open({ reply: file(d => { d.worst_first.reverse(); }) })).html()); want(t.includes("9 chains: 1 short, 1 unresolved, 1 not read"), "the file changed the order");
    want(headline((await open({ reply: calm() })).html()) === "9 chains: 1 balanced with tx fees, 8 balanced", "zero shown");
  });
  await check("S10", "alarms: a whole-bridge alarm and one with empty fields both show; a missing alarm list is not taken for none", async want => {
    const p = await open({ reply: file(d => { d.alarms.push({ kind: "DUPLICATE PAYOUT", chain: null, asset: null, since: null, text: "XYZZY" }, { kind: null, chain: null, asset: null, since: null, text: null }); }) }), t = text(p.html());
    want(cards(p.html()) === 9 && /DUPLICATE PAYOUT Whole bridge — — — — — Full text XYZZY/.test(t) && /ALARM Whole bridge — — — — — Full text —/.test(t), "alarms " + t.match(/open alarms\..*/));
    want(/no alarm list/.test((await open({ reply: file(d => { delete d.alarms; }) })).html()), "missing list");
  });
  await check("S11", "the nine real chain keys: each draws its own logo on its own colour, on its card and on its own page, and no letter badge", async want => {
    const p = await open({ reply: realChains() }), front = p.html(), looks = p.inside.CHAIN_LOOKS; want(new Set(REAL_KEYS.map(k => looks[k].mark)).size === 9, "two chains share a logo");
    for (const k of REAL_KEYS) { const page = p.go(k); want(new RegExp(`<h1[^>]*>N-${k}</h1>`).test(page), k + " page");
      for (const h of [card(front, "N-" + k), page]) { const [style, mark] = medallion(h); want(style.endsWith(`background:${CHAIN_COLOURS[k]};color:${looks[k].text}`), `${k} colour ${style}`); want(mark.startsWith(`<svg viewBox="${looks[k].view}" fill="${looks[k].logo}" aria-hidden="true">`) && logoHash(mark) === CHAIN_LOGOS[k], `${k} logo ${logoHash(mark)}`); } }
  });
  await check("S11a", "a chain key the page does not know, even one named like a built-in word, shows its letter badge on the colour of its order", async want => {
    const p = await open(), h = p.html(), pal = p.inside.ORDER_PALETTE; SAMPLE.chains.forEach((c, i) => { for (const x of [card(h, c.name), p.go(c.key)]) { const [style, mark] = medallion(x); want(style.endsWith("background:" + pal[i]) && mark === c.badge, `${c.key}: ${style} ${mark}`); } }); want(!/<svg viewBox/.test(h), "a logo on invented chains");
    for (const k of ["constructor", "__proto__", "toString", "Ergo", "ergo ", "bitcoin-cash"]) { const [style, mark] = medallion(card((await open({ reply: realChains(d => { d.chains[0].key = k; }) })).html(), "N-ergo")); want(style === "background:" + pal[0] && mark === "ERG", `${k}: ${style} ${mark}`); }
  });
  await check("S11b", "a real chain's colour follows its key and not its order, on cards, share bar, legend and destinations, also when a destination is missing from the list of chains", async want => {
    const p = await open({ reply: realChains(d => d.chains.forEach(c => { c.order = 10 - c.order; })) }), h = p.html(), looks = p.inside.CHAIN_LOOKS; want(h.indexOf(">N-handshake</h2>") < h.indexOf(">N-ergo</h2>"), "the order did not change");
    let bars = 0; const of = (html, re) => { for (const m of html.matchAll(re)) { bars++; want(m[1] === CHAIN_COLOURS[m[2]], `${m[2]} drawn ${m[1]}`); } };
    for (const k of REAL_KEYS) want(medallion(card(h, "N-" + k))[0] === `background:${CHAIN_COLOURS[k]};color:${looks[k].text}`, k);
    for (const x of [h, ...REAL_KEYS.map(k => p.go(k))]) { of(x, /class="bar-seg sans" style="width:[\d.]+%;background:([^;"]+)[^"]*" title="N-([\w-]+):/g); of(x, /class="leg-swatch" style="background:([^;"]+)"><\/span><(?:strong|span)>(?:<bdi>)?N-([\w-]+)/g); }
    want(bars > 12, "bars and legends seen: " + bars);
    const gone = (await open({ reply: realChains(d => { d.chains = d.chains.filter(c => c.key !== "cardano"); }) })).go("bitcoin");
    for (const re of [/style="width:[\d.]+%;background:([^;"]+)[^"]*" title="cardano:/, /class="leg-swatch" style="background:([^;"]+)"><\/span><span>(?:<bdi>)?cardano/]) { const m = gone.match(re); want(m && m[1] === CHAIN_COLOURS.cardano, "destination missing from the chains: " + (m ? m[1] : "not drawn")); }
  });
  await check("S11c", "all nine logos hold plain shapes only: no script, handler, style, id, link or outside address, and under 20 KB in all", async want => {
    const looks = (await open()).inside.CHAIN_LOOKS; let size = 0;
    for (const k of REAL_KEYS) { const { view, mark, ...rest } = looks[k]; size += mark.length; want(/^-?[\d.]+ -?[\d.]+ [\d.]+ [\d.]+$/.test(view) && Object.keys(rest).join() === "color,text,logo" && Object.values(rest).every(x => /^#[0-9a-f]{6}$/.test(x)), k + " entry");
      want(/^(<path( fill-rule="evenodd")? d="[MmLlHhVvCcSsAaZz\d\s.,-]+"\/>|<circle cx="[\d.]+" cy="[\d.]+" r="[\d.]+"\/>)+$/.test(mark), k + " holds something other than plain shapes"); }
    want(size < 20000, "size " + size);
  });
  await check("S11d", "the real chains keep their logos and colours on an old reading; on one that cannot be used no chain is drawn, by name or logo", async want => {
    const d = realChains(), p = await open({ reply: d }); p.now = NOW + 3600e3; const h = p.clockOnly(); want(OLD_BANNER.test(h) && cards(h) === 9, "drawn");
    for (const k of REAL_KEYS) { const [style, mark] = medallion(card(h, "N-" + k)); want(style.startsWith("background:" + CHAIN_COLOURS[k]) && mark.startsWith("<svg "), k); }
    const n = await p.reload(endless(clone(d))); want(NO_END.test(n) && !leftOf(n, d) && !/<svg|medallion|N-/.test(n), "left: " + leftOf(n, d));
  });
  await check("S11e", "the logos fill their discs, which keep a border in the page's own ink, so a disc shows on light and dark; the discs keep their colours in high contrast mode; a print keeps the colour behind logos, bars and legend; no other rule names a disc or a drawing", async want => {
    want(/\.medallion \{[^}]*border: 1\.5px solid var\(--ink\)/.test(CSS) && /\.leg-swatch \{[^}]*border: 1px solid var\(--ink\)/.test(CSS) && /\.bar-row \{[^}]*border: 1\.5px solid var\(--rule\)/.test(CSS), "border");
    want(/@media print \{[^]*\.medallion, \.bar-seg, \.leg-swatch \{[^}]*print-color-adjust: exact/.test(CSS), "print"); want(/\.bar-seg \{[^}]*border-right: 1px solid rgba\(255,255,255,0\.45\);/.test(CSS), "divider between two segments of one colour");
    // Every rule that names a disc, a drawing or a part of one, in page order and in full, so that no added rule can hide or reshape a logo. A rule changed on purpose needs its new text here.
    const rules = [...CSS.replace(/\/\*[^]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(m => /\.medallion\b|\bsvg\b|\bimage\b|\bpath\b|\bcircle\b/.test(m[1])).map(m => m[0].replace(/\s+/g, " ").trim());
    const expected = [
      ".mono, .card-name, .medallion, h1, strong, td { unicode-bidi: isolate; }",
      ".medallion { width: 38px; height: 38px; border-radius: 50%; flex-shrink: 0; display: grid; place-items: center; font-weight: 700; font-size: 13px; color: #fff; border: 1.5px solid var(--ink); forced-color-adjust: none; }",
      ".medallion svg { display: block; width: 100%; height: 100%; border-radius: 50%; }",
      ".hist select:focus-visible, .hist svg:focus-visible, .hist summary:focus-visible { outline: 3px solid var(--ink); outline-offset: 2px; }",
      ".hist svg { display: block; width: 100%; height: auto; touch-action: pan-y; }",
      ".hist svg text { font-size: 11px; fill: var(--muted); font-variant-numeric: tabular-nums; }",
      ".medallion, .bar-seg, .leg-swatch { -webkit-print-color-adjust: exact; print-color-adjust: exact; }",
    ];
    want(rules.join("\n") === expected.join("\n"), "rules on discs and drawings: not expected " + JSON.stringify(rules.filter(x => !expected.includes(x))) + ", missing " + JSON.stringify(expected.filter(x => !rules.includes(x))));
  });
  await check("S11f", "a real chain whose name is missing from the file has its logo read out by its key, on its card and on its own page", async want => {
    for (const k of REAL_KEYS) { const p = await open({ reply: realChains(d => { delete d.chains[REAL_KEYS.indexOf(k)].name; }) }), own = p.html().split('<a class="passport-card ').find(c => c.includes(`data-chain="${k}"`)) || "";
      for (const h of [own, p.go(k)]) { const mark = medallion(h)[1] || ""; want(new RegExp(`^<svg [^>]*role="img" aria-label="${k}">`).test(mark) && !/aria-hidden/.test(mark) && logoHash(mark) === CHAIN_LOGOS[k], "logo " + mark.slice(0, 120)); } }
  });
  await check("S12", "21 assets off by tx fees and 8 nothing-bridged assets sit in the compact table in words, with no full block", async want => {
    const p = await open({ hash: "#alder", reply: file(d => { const a = d.chains[0].assets; d.chains[0].assets_total = 31; for (let i = 0; i < 20; i++) a.push({ ...clone(a[2]), name: "Dust" + i }); for (let i = 0; i < 7; i++) a.push({ ...clone(a[3]), name: "None" + i }); }) }), h = p.html();
    want(blocks(h).length === 0 && count(h, /<tr><td><div class="coin-name"><strong>/g) === 31, "blocks " + blocks(h).length); for (const at of ["sans coin-status", "coin-state sans"]) want(count(h, new RegExp(`class="${at}">balanced, tx fees<`, "g")) === 21 && count(h, new RegExp(`class="${at}">nothing bridged<`, "g")) === 8, "words, " + at);
  });
  await check("S13", "asset blocks: cause wording, the if-owed line, the in-flight label and destination names", async want => {
    const p = await open(); want(/Cause, as recorded with the baseline \(not established\)/.test(p.go("birch")), "false"); want(/held less owed less in flight/.test(block(p.html(), "Acorn")) && /held minus owed/.test(block(p.html(), "Pebble")), "labels");
    want(/Cause, as recorded with the baseline \(partly established\)/.test(p.go("elm")) && /Balance if unpaid deposits are owed.*-14,000\.00000000/.test(p.html()), "Elm"); want(/Cause, as recorded with the baseline \(established\)/.test(p.go("dogwood")) && /Alder 100\.00%/.test(text(p.html())), "Dogwood");
  });
  await check("S14", "the sample tag shows for any sample value but false, null or absent, on every page", async want => {
    want(/SAMPLE DATA/.test((await open()).html()), "missing"); for (const v of [false, null, undefined]) { const p = await open({ reply: file(d => { d.sample = v; }) }); want(!/SAMPLE DATA/.test(p.html() + p.go("birch")), "shown for " + v); }
    for (const v of [true, 1, "true", "false", 0, "", {}]) { const p = await open({ reply: file(d => { d.sample = v; }) }); for (const h of [p.html(), p.go("birch"), p.go("fir")]) want(/SAMPLE DATA/.test(h), "missing for " + JSON.stringify(v)); }
  });
  await check("S15", "a slow old answer cannot replace a newer one", async want => {
    const p = await open(); p.reply = "hang"; await p.reload(); p.reply = file(d => { d.chains[0].name = "Newer"; }); want(/Newer/.test(await p.reload()), "newer answer not drawn");
    p.answerLate(file(d => { d.chains[0].name = "Older"; })); const h = await p.settle(); want(/Newer/.test(h) && !/Older/.test(h), "the old answer replaced the newer one");
  });

  // Files that disagree with themselves, and the order of files
  await check("C1", "a file that disagrees with itself is drawn at its worst state, on cards, stamps, chain pages and in the headline, and says so", async want => {
    const says = h => /The file disagrees with itself\. Each/.test(text(h));
    for (const f of [file, calm]) { const h = (await open({ reply: f() })).html(); want(!/disagrees/.test(h) && !/stale-banner/.test(h), "a sound file is said to disagree"); }
    let p = await open({ reply: file(d => { d.bridge.verdict = "covered"; }) }), h = p.html(); want(top(h) === "short" && says(h), "bridge covered over a short chain");
    p = await open({ reply: calm(d => { d.chains[1].assets[1].status = "short"; d.chains[0].assets[0].status = "shrot"; }) }); h = p.html();
    want(top(h) === "short" && cardStates(h).join() === "not_read,short" + ",covered".repeat(7) && says(h), "assets worse than their chains: " + cardStates(h));
    want(headline(h) === "9 chains: 1 short, 1 not read, 7 balanced", "headline " + headline(h));
    want(/The file disagrees with itself/.test(card(h, "Birch")) && !/>Balanced\.</.test(card(h, "Birch")) && foot(h, "Fir") === null, "card lines");
    h = p.go("birch"); want(stamps(h)[0] === "short" && /stale-banner[^>]*>⊘ The file disagrees/.test(h) && !/Balanced\./.test(text(h)), "chain page"); want(!/disagrees/.test(p.go("fir")), "a sound chain's page says it disagrees");
    p = await open({ reply: calm(d => d.chains.forEach(c => { delete c.assets; })) }); want(top(p.html()) === "not_read" && cardStates(p.html()).every(s => s === "not_read"), "asset lists missing");
    for (const n of [3, 5, "4", null, undefined]) want(cardStates((await open({ reply: calm(d => { d.chains[0].assets_total = n; }) })).html())[0] === "not_read", "assets_total " + n);
    want(cardStates((await open({ reply: calm(d => { d.chains[0].assets = []; d.chains[0].assets_total = 0; }) })).html())[0] === "not_read", "empty asset list");
    for (const st of ["covered", "covered, pending in flight"]) for (const cut of [a => { a.custody = null; }, a => { a.balance = { text: "" }; }, a => { delete a.circulating.total; }]) {
      p = await open({ reply: calm(d => { d.chains[0].assets[0].status = st; cut(d.chains[0].assets[0]); }) }); want(top(p.html()) === "not_read" && cardStates(p.html())[0] === "not_read", st + " without its figures"); h = p.go("alder"); want(/^v-not_read/.test(block(h, "ALD")) && !/\d,\d/.test(block(h, "ALD")), "asset without its figures");
    }
    p = await open({ reply: file(d => { d.chains.splice(1, 1); }) }); h = p.html(); want(cards(h) === 8 && says(h) && !/\b1 short,/.test(headline(h)), "a chain missing from the file: " + headline(h));
    want(top((await open({ reply: calm(d => { d.chains.splice(1, 1); }) })).html()) === "not_read", "calm file with a chain missing");
  });
  await check("C2", "a state count that is missing, of the wrong kind or does not add up gives counts not read, never a headline without that state", async want => {
    for (const v of [null, undefined, "1", 1.5, -1, 0, 2]) want(headline((await open({ reply: file(d => { d.bridge.chains_short = v; }) })).html()) === "9 chains: counts not read", "chains_short " + v);
    want(headline((await open({ reply: file(d => { d.bridge.chains_total = null; }) })).html()) === "— chains: counts not read", "no total");
  });
  await check("C3", "an older file never replaces a newer one and is never drawn: it counts as a failed load, so a current held reading stays the same to the letter and an old one stays old, with the word that a newer one could not be loaded; a newer file or a page reload is taken", async want => {
    const old = calm(d => { d.read_to = "2026-12-24T11:40:00Z"; d.generated = "2026-12-24T11:40:10Z"; d.valid_until = "2026-12-24T12:10:00Z"; d.chains[0].name = "Offered"; d.chains[0].custody_coin = { name: "ALD", text: "777,777.123456", short: "777,777.1" }; });
    const ofOld = h => /777,777|Offered|11:40/.test(h), views = ["", ...SAMPLE.chains.map(c => c.key)];
    for (const [n, held, offered] of [["by generated", file(), old], ["by read_to", file(d => { delete d.generated; }), old], ["by read_to, generated bad", file(), { ...old, generated: "soon" }]]) {
      const p = await open({ reply: held }), was = views.map(v => p.go(v)); p.go(""); const drawn = p.draws; await p.reload(offered); await p.reload(offered); want(p.inside.state.failed && p.draws === drawn, n + ": drawn again");
      views.forEach((v, i) => { const h = p.go(v); want(h === was[i] && liveLooks(h).length > 0 && !/stale-banner/.test(h) && !ofOld(h), `${n} ${v}: ${text(h).slice(0, 120)}`); });
      p.now = Date.parse(SAMPLE.valid_until) + 1;
      for (const again of [false, true]) { p.go(""); p.clockOnly(); if (again) await p.reload(offered); for (const v of views) { const h = p.go(v); want(OLD_FAILED.test(h) && count(h, /stale-banner/g) === 1 && !liveLooks(h).length && stamps(h).length > 0 && !ofOld(h), `${n}, old ${v}: ${text(h).slice(0, 120)}`); } }
      p.go(""); want(OLD_BANNER.test(await p.reload(held)), n + ": the held file is refused when offered again"); want(OLD_FAILED.test(await p.reload(offered)), n + ": over an old one"); p.now = NOW;
      want(top(await p.reload(calm(d => { d.generated = "2026-12-24T12:01:00Z"; d.read_to = "2026-12-24T12:00:50Z"; }))) === "covered", n + ": a newer file is refused");
    }
    { const p = await open(); await p.reload({ raw: "{" }); const h = await p.reload(old); want(!leftOf(h) && !leftOf(h, old), "an older file after a damaged one brings something back: " + leftOf(h)); }
    want(top((await open({ reply: old })).html()) === "covered", "a page reload does not take the older file");
    const p = await open({ search: "?preview", reply: "404" }); want(!/stale-banner/.test(await p.reload(file())), "the built-in sample counts as a newer file");
  });

  // Alarms, contrast, limits, focus and the status line
  await check("C4", "an empty alarm entry is listed as an alarm and hides nothing else", async want => {
    for (const x of [null, "x", 5, []]) { const p = await open(), h = await p.reload(file(d => { d.alarms = [d.alarms[0], x]; })), t = text(h); want(top(h) === "short" && t.includes(SAMPLE.alarms[0].text) && /ALARM — — — — — — Full text —/.test(t) && cards(h) === 9, JSON.stringify(x) + ": " + t.slice(0, 80)); want(/<h1[^>]*>Birch/.test(p.go("birch")) && !/ALARM/.test(text(p.html()).replace(/Alarms?/g, "")), "chain page"); }
  });
  await check("C5", "characters that reorder or hide text are replaced, and file text beside other text is set apart", async want => {
    const { esc } = (await open()).inside;
    for (const c of [0, 0x1f, 0x7f, 0x9f, 0x61c, 0x200b, 0x200f, 0x202a, 0x202e, 0x2060, 0x2066, 0x2069, 0xfeff]) want(esc("a" + String.fromCharCode(c) + "b") === "a\ufffdb", "kept " + c.toString(16));
    want(esc("é – ▲ ש") === "é – ▲ ש", "changed ordinary text"); want(/\.mono, \.card-name, \.medallion, h1, strong, td \{ unicode-bidi: isolate; \}/.test(CSS), "no isolate rule");
    const p = await open({ reply: file(d => { d.chains[1].name = "\u202eBirch"; d.chains[1].assets[1].name = "\u202ePeb"; d.alarms[0].asset = "\u202ePeb"; d.alarms[0].text = "\u202ePeb: 4,200"; }) });
    for (const h of [p.html(), p.go("birch")]) want(!/[\u202a-\u202e]/.test(h) && h.includes("<bdi>\ufffdPeb: 4,200</bdi>"), "alarm text"); want(/<strong[^>]*>\ufffdPeb<\/strong>/.test(p.html()), "asset name");
  });
  await check("C6", "every stamp and the banner reach a contrast of 4.5 in light and dark", async want => {
    const vars = t => Object.fromEntries([...t.matchAll(/--([\w-]+):\s*(#\w{6})/g)].map(m => [m[1], m[2]])), at = CSS.indexOf("@media (prefers-color-scheme: dark)"), light = vars(CSS.slice(0, at)), dark = { ...light, ...vars(CSS.slice(at)) };
    const lum = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255).map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4).reduce((x, c, i) => x + c * [.2126, .7152, .0722][i], 0);
    const rules = [...CSS.matchAll(/(\.stamp\.s-\w+|\.stale-banner) \{([^}]*)\}/g)].filter(m => !/#000/.test(m[2])); want(rules.length === 7, "rules " + rules.length);
    for (const [mode, v] of [["light", light], ["dark", dark]]) for (const [, name, rule] of rules) {
      const pick = re => v[(rule.match(re) || [])[1]], fg = pick(/(?:^|[\s;])color: var\(--([\w-]+)\)/), bg = pick(/background: var\(--([\w-]+)\)/); want(fg && bg, name + ": colours not found");
      const [a, z] = [lum(fg), lum(bg)].sort((x, y) => y - x), ratio = (a + .05) / (z + .05); want(ratio >= 4.5, `${name} ${mode} ${ratio.toFixed(2)}`);
    }
  });
  await check("C7", "transfers past the limit show unless the count is exactly 0, a dash when missing; the oldest transfer's time shows beside the count", async want => {
    const box = h => text((h.match(/<section class="verdict-box">([^]*?)<\/section>/) || ["", ""])[1]), get = async o => (await open({ reply: file(d => { d.bridge.pending_overdue = o; }) })).html();
    want(!/past the/.test(await get({ count: 0, limit_hours: 72 })), "shown at 0"); let h = await get({ count: 5, limit_hours: 48 }); want(/5 transfers past the 48-hour limit/.test(box(h)) && /top-notes[^]*?past the/.test(h), "5: " + box(h));
    want(/1 transfer past the 72-hour/.test(box(await get({ count: 1, limit_hours: 72 }))), "1"); for (const o of [undefined, null, {}, { count: null, limit_hours: 72 }]) want(/— transfers past the/.test(box(await get(o))), "missing " + JSON.stringify(o));
    const p = await open(); for (const t of [text(card(p.html(), "Birch")), text(p.go("birch"))]) want(/In flight: 2 , oldest since 2026-12-24T09:41:00Z/.test(t), "Birch: " + t.slice(0, 200));
    want(!/In flight:/.test(text(card(p.go(""), "Alder")) + text(p.go("alder"))), "shown at 0 in flight");
    const q = await open({ reply: file(d => { d.chains[0].pending_count = null; delete d.chains[1].pending_oldest_since; }) }); want(/In flight: —/.test(text(card(q.html(), "Alder"))) && /In flight: 2 (?!,)/.test(text(card(q.html(), "Birch"))), "missing count or time");
  });
  await check("C8", "a total is whole only when the file says so in full; a partial negative one reads or lower", async want => {
    const get = async o => (text((await open({ reply: file(d => { d.bridge.custody_value = o; }) })).html()).match(/Custody Value (.*?) Owed Value/) || [])[1], ok = { text: "$5.00", complete: true, assets_unpriced: 0 };
    want(await get(ok) === "$5.00", "whole"); want(await get({ ...ok, text: "-$5.00" }) === "-$5.00", "whole negative");
    for (const x of [{ complete: undefined }, { complete: null }, { complete: "true" }, { is_minimum: true }, { assets_unpriced: null }, { assets_unpriced: "0" }]) want(await get({ ...ok, ...x }) === "at least $5.00", JSON.stringify(x));
    want(await get({ text: "$5.00", assets_unpriced: "7" }) === "at least $5.00 (7 unpriced)", "7 unpriced"); want(await get({ ...ok, text: "-$5.00", complete: false }) === "-$5.00 or lower", "partial negative");
  });
  await check("C9", "the alarm count is the list's own; a different count in the file is pointed out, also over an empty list", async want => {
    let t = text((await open()).html()); want(/2 open alarms\. Show/.test(t) && !/list differ/.test(t), "sample");
    t = text((await open({ reply: file(d => { d.bridge.alarms_count = 0; }) })).html()); want(/2 open alarms, the file's count \(0\) and list differ\. Show/.test(t), "count 0 over two");
    t = text((await open({ reply: file(d => { d.alarms = []; }) })).html()); want(/0 open alarms, the file's count \(2\) and list differ\./.test(t) && !/Show the table/.test(t), "count 2 over none");
  });
  await check("C10", "the number of open alarms stands under the bridge stamp and leads to the list", async want => {
    const under = h => text((h.match(/class="top-verdict"[^]*?<div class="top-notes sans">([^]*?)<\/div>\s*<section class="(?:moves sans|grid)">/) || ["", ""])[1]);
    const p = await open(); want(under(p.html()) === "2 open alarms", under(p.html()));
    const drawn = p.draws; want(p.click(p.find("[data-alarm-link]")[0]) && p.draws === drawn, "the link leaves the page"); const list = p.find("[data-alarm-list]")[0]; want(list.scrolled && p.doc.activeElement === list, "does not lead to the list");
    want(!p.click(p.find("[data-chain]")[0]), "a card's own link is stopped");
    want(under((await open({ reply: file(d => { delete d.alarms; }) })).html()) === "alarms not read", "list missing"); want(under((await open({ reply: calm() })).html()) === "0 open alarms", "none open");
    want(under(await p.reload("down")) === "2 open alarms", "failed, still current"); p.now = NOW + 3600e3; want(under(p.clockOnly()) === "2 open alarms at the last reading", "failed and old"); const q = await open({ reply: calm() }); want(under(await q.reload("down")) === "0 open alarms", "failed with an empty list");
    want(!/alarm/.test(await p.reload(endless(file()))), "a number of alarms from a reading that cannot be used");
  });
  await check("C11", "long unbroken text can break, and grid items can shrink", async want => { want(/\.sheet \{[^}]*overflow-wrap: anywhere/.test(CSS) && /\.grid > \*, \.summary-grid > \* \{ min-width: 0; \}/.test(CSS), "rule missing"); });
  await check("C12", "a chain whose key is landing opens like any other", async want => {
    const p = await open({ reply: file(d => { d.chains[1].key = "landing"; }) }); want(/<h1[^>]*>Birch/.test(p.go("landing")), "does not open"); want(cards(p.go("")) === 9, "no way back");
  });
  await check("C13", "the tab title and a status line outside the page body give the state, written only when it changes", async want => {
    want(/<div id="live-state"[^>]*role="status"><\/div>\s*<div id="app">/.test(HTML), "no status line"); want(!/display:\s*none|visibility:\s*hidden/.test((CSS.match(/\.live-state \{([^}]*)\}/) || [])[1] || "display: none"), "hidden from screen readers");
    const p = await open(); let writes = 0, now = p.live(); Object.defineProperty(p.box.document.getElementById("live-state"), "textContent", { get: () => now, set: v => { now = v; writes++; } });
    want(p.live() === "Bridge short" && /^Bridge short \|/.test(p.doc.title), "short: " + p.doc.title); await p.reload(); await p.reload(); want(writes === 0, "written again with no change");
    await p.reload("down"); want(p.live() === "Bridge short" && writes === 0, "a failed load over a current reading: " + p.live()); const f = await open({ reply: "down" }); want(/^Load failed/.test(f.live()) && /^Load failed/.test(f.doc.title), "first load failed");
    await p.reload(endless(file())); want(p.live() === "Not read, the reading cannot be used" && p.doc.title.startsWith(p.live() + " |"), "cannot be used: " + p.live()); await p.reload(file()); p.now += 3600e3; p.clockOnly(); const old = "Old reading of 2026-12-24 12:00 UTC: bridge short"; want(p.live() === old && p.doc.title.startsWith(old + " |") && writes === 3, "old, writes " + writes + ": " + p.live()); p.now += 5 * 864e5; p.clockOnly(); want(writes === 3, "said again as it ages");
  });
  await check("C14", "focus goes to the heading of a chain page, to the card just left on the way back, and stays put when the page is redrawn", async want => {
    const p = await open(), at = () => p.doc.activeElement; p.go("cedar"); want(at() && at().tagName === "H1" && p.find("h1")[0] === at(), "opening"); await p.reload(); want(p.find("h1")[0] === at(), "heading lost on redraw");
    p.find("[data-home]")[0].focus(); await p.reload(); want(p.find("[data-home]")[0] === at(), "link lost on redraw");
    p.go(""); want(p.find("[data-chain]").includes(at()) && at().getAttribute("data-chain") === "cedar", "back"); await p.reload(); want(p.find("[data-chain]").includes(at()) && at().getAttribute("data-chain") === "cedar", "card lost on redraw");
    want(p.scrolls === 2, "not scrolled to the top: " + p.scrolls);
  });

  // Loading, the clock, and what must not be hidden
  await check("L1", "a load that hangs is stopped after 30 seconds and counts as failed; an answer that breaks off is a failed load, not a bad file; as the first load both give the notice, over a sound reading neither changes the page", async want => {
    const p = await open(), was = p.html(); p.reply = "hang"; await p.reload(); want([...p.waits.values()].filter(Boolean).map(w => w.ms).join() === "30000", "wait " + JSON.stringify([...p.waits.values()])); want(p.html() === was && !p.inside.state.failed, "changed while it hangs");
    want(await p.waitOver() === was && p.inside.state.failed, "still waiting, or the page changed"); const q = await open(); want(await q.reload("cut") === was && q.inside.state.failed, "broke off");
    const f = await open({ reply: "hang" }); want(/LOADING/.test(f.html()), "not loading"); for (const h of [await f.waitOver(), (await open({ reply: "cut" })).html()]) want(NO_LOAD.test(h) && !/damaged/.test(h) && !leftOf(h), "first load: " + text(h).slice(0, 90));
  });
  await check("L2", "the clock runs every second and when the page is shown again, and does not redraw a failed page that has not changed", async want => {
    const p = await open(); want(p.timers.filter(t => t.ms === 1000).length === 1, "clock timer"); p.now = Date.parse(SAMPLE.valid_until) + 1; want(OLD_BANNER.test(p.event("visibilitychange")), "not checked when shown again");
    for (const reply of [file(), "down", endless(file())]) { const q = await open({ reply }); await q.reload("down"); const n = q.draws; q.clockOnly(); want(q.draws === n, "redrawn"); }
  });
  await check("L3", "no rule or style hides the banner, the alarm box, a stamp or the bridge's stamp", async want => {
    for (const [, sel, rule] of CSS.replace(/\/\*[^]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)) if (/stale-banner|alarm-box|stamp|top-verdict|top-notes|verdict-box|passport-card|\.sheet|\.grid|#app/.test(sel)) want(!/display:\s*none|visibility:\s*(hidden|collapse)|opacity:|font-size:\s*0|(^|[\s;])(max-)?(height|width):\s*0|clip|text-indent|position:/.test(rule), sel.trim());
    const p = await open(); for (const h of [p.html(), p.go("birch"), await p.reload("down"), await p.reload(endless(file()))]) want(!/style="[^"]*(display:\s*none|visibility|opacity)/.test(h) && !/class="[^"]*\b(hidden|live-state)\b/.test(h), "hidden in the page");
  });
  await check("L4", "landing page: stamp from the bridge, each card's line, in-flight count, reading time, alarm times and totals, each in its place", async want => {
    const h = (await open()).html(), t = text(h); want(top((await open({ reply: calm(d => { d.bridge.verdict = "unresolved"; }) })).html()) === "unresolved", "bridge stamp");
    for (const c of SAMPLE.chains) { const k = text(card(h, c.name)); want(["covered", "in_flight", "short_explained"].includes(c.verdict) === (c.card_line === "") && foot(h, c.name) === (c.card_line || null) && (c.card_line === c.verdict_line || !k.includes(c.verdict_line)), c.key + " line"); want(k.includes(" Open →"), c.key + " no link words"); if (c.custody_coin) want(k.includes(`Custody: ${c.custody_coin.short} ${c.custody_coin.name}`), c.key + " custody"); want(c.pending_count ? k.includes("In flight: " + c.pending_count) : !/In flight:/.test(k), c.key + " in flight"); }
    want(t.includes("Reading: 2026-12-24T12:00:05Z · Valid until: 2026-12-24T12:30:05Z"), "reading time"); for (const a of SAMPLE.alarms) want(t.includes(`${a.since.slice(0, 16).replace("T", " ")} UTC`), "alarm time");
    want(t.includes("Unresolved balance if owed: -$137.20"), "if owed"); want(t.includes("Below what is owed (All / Tx fees / Short) $461.40 Tx fees: $243.00 · Short: $218.40 Only coins below what is owed, by more than dust. No surplus is set against it."), "tile for coins below what is owed"); want(t.includes("Owed Value at least $3,022,164.94"), "owed");
    for (const c of SAMPLE.chains) if (c.custody_share) want(t.includes(`${c.name} ${c.key === "fir" ? "less than 0.01" : c.custody_share.percent}%`), c.key + " share in the legend"); want(/class="leg-item">[^]*?<strong>Fir<\/strong> <span class="mono">less than 0\.01%</.test(h) && /class="leg-item">[^]*?<strong>Alder<\/strong> <span class="mono">69\.47%/.test(h), "legend percent");
  });
  await check("L5", "chain page: stamp, line, read error, banner words, traffic, rewards, prices, destination amounts and values, each in its place", async want => {
    const p = await open();
    for (const c of SAMPLE.chains) {
      const h = p.go(c.key), t = text(h), head = h.slice(h.indexOf("l2-head"), h.indexOf("<p ")); want(stamps(head).join() === c.verdict, c.key + " stamp"); want(t.includes(c.verdict_line), c.key + " line"); if (c.read_error) want(t.includes("Read Error: " + c.read_error), c.key + " read error");
      want(t.includes("← All 9 Chains"), c.key + " number of chains"); want(t.includes(`Deposits / Withdrawals ${c.traffic.deposits.count} / ${c.traffic.withdrawals.count} `), c.key + " traffic"); want(t.includes(`Watchers ${c.rewards.watchers_percent}% / Guards ${c.rewards.guards_percent}%`), c.key + " rewards");
      for (const a of c.assets) { const b = text(block(h, a.name)), row = text((h.match(new RegExp(`<tr><td><div class="coin-name"><strong>${a.name}</strong>[^]*?</tr>`)) || [""])[0]); want(b || row, a.key + " not shown");
        if (b && a.price) want(b.includes(`(${a.price.short})`), a.key + " price"); if (b && a.circulating) for (const x of a.circulating.by_chain) want(b.includes(`: ${x.amount.short.replace("<", "&lt;")} (${x.percent === "0.00" ? "less than 0.01" : x.percent}%)`), a.key + " destination"); if (row) want(row.endsWith(a.custody_value ? a.custody_value.text : "—"), a.key + " value " + row); }
    }
    for (const pend of [null, undefined, {}, { count: null }]) { const b = text(block((await open({ hash: "#birch", reply: file(d => { d.chains[1].assets[1].pending = pend; }) })).html(), "Pebble")); want(/In flight Not read/.test(b) && /less in flight/.test(b), "in flight missing: " + b); }
    const h = await p.reload(endless(file())); want(NO_END.test(h) && !leftOf(h), "without a usable reading: " + leftOf(h));
  });
  await check("L6", "an ampersand in the file stays an ampersand, and cannot write a character by its code", async want => { const { esc } = (await open()).inside; want(esc("a & &lt;b&gt;") === "a &amp; &amp;lt;b&amp;gt;", esc("a & &lt;b&gt;")); });

  // The table of open alarms, the links to a transaction, and what a chain holds
  const ID = "ab".repeat(32), ID_0X = "0x" + ID, SITES = {
    ergo: `https://ergexplorer.com/transactions/${ID}`, cardano: `https://cardanoscan.io/transaction/${ID}`, bitcoin: `https://mempool.space/tx/${ID}`, "bitcoin-runes": `https://mempool.space/tx/${ID}`,
    ethereum: `https://etherscan.io/tx/${ID_0X}`, binance: `https://bscscan.com/tx/${ID_0X}`, doge: `https://dogechain.com/tx/${ID}`, firo: `https://chainz.cryptoid.info/firo/tx.dws?${ID}.htm`, handshake: `https://shakeshift.com/transaction/${ID}` };
  const HIST_LOG = { source: "an invented memory", read_to: "2026-12-24T12:01:00Z", missed: null, log_from: null, rows: [{ key: "k", kind: "STUCK", about: "f".repeat(64), chain: null, asset: null, level: "alarm", state: "open", first_seen: "2026-12-20T08:15:00Z", last_seen: "2026-12-24T12:00:00Z", cleared: null, reviewed: null, looked_at: true }] };
  const idOf = k => k === "ethereum" || k === "binance" ? ID_0X : ID;
  const alarm = more => ({ kind: "DUPLICATE PAYOUT", chain: "birch", asset: null, since: "2026-12-24T08:15:00Z", text: "the old words", plain: "Paid twice, see transaction A.", event: 77, route: { from: "alder", to: "birch" }, txs: [{ label: "A", chain: "ergo", txid: ID, role: "the payout" }], reviewed: null, ...more });
  const only = (...list) => file(d => { d.alarms = list; d.bridge.alarms_count = list.length; });
  const alarmBox = h => { const at = h.indexOf('<div class="alarm-box sans" data-alarm-list'); return at < 0 ? "" : h.slice(at, h.indexOf("</table>", at)); };
  const rowsOf = h => alarmBox(h).split("<tbody>").slice(1);
  const cell = (row, name) => (row.match(new RegExp(`<td data-label="${name}">([^]*?)</td>`)) || ["", "MISSING"])[1];
  const links = h => [...h.matchAll(/<a href="(https?:[^"]*)"([^>]*)>([^<]*)<\/a>/g)].map(m => ({ url: m[1], attrs: m[2], words: m[3] }));
  const isOpen = (h, id) => { const m = h.match(new RegExp(`<details data-more="${id}"( open="open")?>`)); return m ? !!m[1] : null; };
  const tokens = h => { const at = h.indexOf('<details class="tokens"'); return at < 0 ? "" : h.slice(at, h.indexOf("</details>", at) + 10); };
  const turn = (p, id, open) => p.app.handlers.toggle({ target: { getAttribute: () => id, open } });

  await check("T1", "the open alarms are one line with a closed toggle, on the landing page and on a chain page, fresh and old", async want => {
    const p = await open(), line = h => text((alarmBox(h).match(/<summary[^>]*>([^]*?)<\/summary>/) || ["", ""])[1]);
    want(isOpen(p.html(), "alarms") === false && line(p.html()) === "2 open alarms. Show the table Hide the table", "landing: " + line(p.html())); want(count(p.html(), /<details[^>]* open=/g) === 0, "something is open");
    want(isOpen(p.go("birch"), "alarms of birch") === false && line(p.html()) === "1 open alarm for Birch. Show the table Hide the table", "chain page: " + line(p.html())); want(alarmBox(p.go("alder")) === "", "a chain without alarms");
    want(/details\[open\] > summary > \.when-shut, details:not\(\[open\]\) > summary > \.when-open \{ display: none; \}/.test(CSS), "both hints show at once");
    p.now = NOW + 3600e3; for (const [v, id] of [["", "alarms"], ["birch", "alarms of birch"]]) want(isOpen(p.go(v), id) === false && rowsOf(p.html()).length > 0 && OLD_BANNER.test(p.html()), "old: " + id);
  });
  await check("T2", "what the reader opened stays open over reloads, a new file and a failed load, each on its own; closing it stays too", async want => {
    const p = await open(), row = p.find("[data-more]").map(e => e.getAttribute("data-more")).filter(k => /^alarm /.test(k)); want(row.length === 2 && new Set(row).size === 2, "row toggles " + row); // the first of the two has a transaction, so a new text does not close it
    const shut = () => p.find("[data-more]").filter(e => /^alarm/.test(e.getAttribute("data-more"))).filter(e => !e.hasAttribute("open")).map(e => e.getAttribute("data-more")).join();
    turn(p, "alarms", true); turn(p, row[0], true); await p.reload(); want(shut() === row[1], "after a reload closed: " + shut());
    await p.reload(file(d => { d.generated = "2026-12-24T12:01:30Z"; d.alarms.reverse(); d.alarms.unshift(alarm()); d.alarms[2].text = "changed"; })); want(p.find("[data-more]").filter(e => e.hasAttribute("open")).map(e => e.getAttribute("data-more")).join() === "alarms," + row[0], "the open row did not follow its alarm");
    await p.reload("down"); want(isOpen(p.html(), "alarms") === true, "closed by a failed load"); want(isOpen(p.go("birch"), "alarms of birch") === false, "the chain page opened with it");
    p.go(""); turn(p, "alarms", false); want(isOpen(await p.reload(), "alarms") === false, "opened again");
    const same = await open({ reply: only(alarm(), alarm()) }), ids = same.find("[data-more]").map(e => e.getAttribute("data-more")).filter(k => /^alarm/.test(k)); want(new Set(ids).size === 3, "two equal alarms share one toggle");
  });
  await check("T2b", "two alarms that differ only in their transaction, or have none and differ only in their text, do not hand the open toggle to each other", async want => {
    for (const [one, two] of [[{ text: "one", txs: [{ label: "A", chain: "ergo", txid: ID, role: "" }] }, { text: "two", txs: [{ label: "B", chain: "ergo", txid: "cd".repeat(32), role: "" }] }], [{ text: "one", txs: [] }, { text: "two", txs: [] }], [{ text: "one", txs: null }, { text: "two", txs: [null] }]]) {
      const x = await open({ reply: only(alarm(one), alarm(two)) }), shown = () => rowsOf(x.html()).filter(r => /<details data-more="alarm [^>]* open="open">/.test(r)).map(r => text((r.match(/class="full-text">([^]*?)<\/div>/) || [])[1])).join();
      turn(x, x.find("[data-more]").map(e => e.getAttribute("data-more")).find(k => /^alarm /.test(k)), true); await x.reload(); want(shown() === "one", "open: " + shown());
      await x.reload(only(alarm(two))); want(shown() === "", "the other alarm opened: " + shown()); await x.reload(only(alarm(two), alarm(one))); want(shown() === "one", "after both came back: " + shown());
    }
  });
  await check("T3", "the count under the bridge stamp opens the table, goes to it, and it stays open", async want => {
    const p = await open(); p.click(p.find("[data-alarm-link]")[0]); want(p.find("[data-more]").find(e => e.getAttribute("data-more") === "alarms").open === true, "not opened at once"); want(p.find("[data-alarm-list]")[0].scrolled, "not scrolled to"); want(isOpen(await p.reload(), "alarms") === true, "closed at the next reload");
  });
  await check("T4", "seven columns, each value in its own, names for keys, and the full text behind a toggle in every row", async want => {
    const p = await open({ reply: only(alarm({ reviewed: { on: "2026-12-23", reason: "Known." } }), alarm({ chain: null, event: null, route: null, txs: [], plain: "Nothing else." }), alarm({ asset: "Pebble", event: null })) }), h = p.html(), r = rowsOf(h);
    want([...alarmBox(h).matchAll(/<th>([^<]*)<\/th>/g)].map(m => m[1]).join("|") === "Alarm|Where|Since|In plain words|Transfer|Transactions|Reviewed", "columns");
    const all = row => ["Alarm", "Where", "Since", "In plain words", "Transfer", "Transactions", "Reviewed"].map(k => text(cell(row, k))).join("|");
    want(all(r[0]) === "DUPLICATE PAYOUT|Birch|2026-12-24 08:15 UTC|Paid twice, see transaction A .|77 Alder to Birch|transaction A the payout|2026-12-23 Known.", all(r[0]));
    want(all(r[1]) === "DUPLICATE PAYOUT|Whole bridge|2026-12-24 08:15 UTC|Nothing else.|—|—|—", all(r[1])); want(/\|Birch · Pebble\|.*\|Alder to Birch\|/.test(all(r[2])), all(r[2]));
    for (const x of r) want(/<details data-more="alarm [^"]*"><summary[^>]*>Full text<\/summary><div class="full-text"><bdi>the old words<\/bdi>/.test(x), "full text"); want(rowsOf(p.go("birch")).length === 2, "chain page");
  });
  await check("T5", "a transaction is linked only on a chain with a known site and with a well-formed id, in a new tab that is told nothing", async want => {
    const get = async t => rowsOf((await open({ reply: only(alarm({ txs: [{ label: "A", role: "the payout", ...t }] })) })).html())[0];
    for (const k of REAL_KEYS) { const l = links(await get({ chain: k, txid: idOf(k) })); want(l.length === 2 && l.every(x => x.url === SITES[k] && x.words === "transaction A" && /target="_blank" rel="noopener noreferrer"/.test(x.attrs)), k + ": " + JSON.stringify(l)); }
    const bad = [["ergo", ID_0X], ["bitcoin", ID_0X], ["ethereum", ID], ["binance", ID], ["birch", ID], ["constructor", ID], ["__proto__", ID], ["Ergo", ID], [null, ID], [["ergo"], ID]];
    for (const x of [ID.slice(1), ID + "a", ID + "\n", " " + ID, "g".repeat(64), "javascript:alert(1)", `${ID}"onclick="x`, "../" + ID, "", null, 5, [ID], {}]) bad.push(["ergo", x]);
    for (const [chain, txid] of bad) { const r = await get({ chain, txid }); want(!/<a /.test(r) && /<span[^>]*>transaction A<\/span>/.test(cell(r, "Transactions")), `linked: ${chain} ${txid}`); }
    want((await get({ chain: "birch", txid: ID })).includes(`<span title="${ID}">transaction A</span>`), "the full id is out of reach");
  });
  await check("T6", "the words transaction X in the sentence are the same link, only for a label of that alarm that stands for one transaction", async want => {
    const tx = (label, k) => ({ label, chain: k, txid: idOf(k), role: "" }), get = async (plain, txs) => links(cell(rowsOf((await open({ reply: only(alarm({ plain, txs })) })).html())[0], "In plain words")).map(l => l.words + " " + l.url).join();
    want(await get("See transaction A and transaction AB, not transaction B.", [tx("A", "ergo"), tx("AB", "firo")]) === `transaction A ${SITES.ergo},transaction AB ${SITES.firo}`, "two links"); want(await get("Transaction A first.", [tx("A", "ergo")]) === `Transaction A ${SITES.ergo}`, "at the start");
    want(await get("See transaction Abc and transaction a.", [tx("A", "ergo")]) === "", "part of a word"); want(await get("See transaction A.", [tx("A", "ergo"), tx("A", "firo")]) === "", "one label for two transactions"); want(await get("See transaction A.", []) === "", "not in the list");
    const p = await open({ reply: only(alarm({ plain: "transaction A transaction A", txs: [tx("A", "ergo")] })) }); want(text(cell(rowsOf(p.html())[0], "In plain words")) === "transaction A transaction A" && /<\/a> <a /.test(p.html()), "the space between two links is lost");
    p.find("[data-tx]")[1].focus(); const was = p.doc.activeElement.getAttribute("data-tx"); await p.reload(); want(p.doc.activeElement && p.doc.activeElement.getAttribute("data-tx") === was && new Set(p.find("[data-tx]").map(e => e.getAttribute("data-tx"))).size === 3, "focus on a link is lost at a reload");
  });
  await check("T7", "markup in any of the new fields stays text and makes no link", async want => {
    const evil = `"><script>alert(1)</script><a href="javascript:alert(1)">transaction A</a>`, p = await open({ reply: file(d => { d.alarms = [alarm({ plain: evil, event: evil, route: { from: evil, to: evil }, since: evil, kind: evil, reviewed: { on: evil, reason: evil }, txs: [{ label: evil, chain: "ergo", txid: evil, role: evil }, { label: "A", chain: "ergo", txid: evil, role: evil }] })]; d.chains[1].custody_coin = { name: evil, text: evil }; }) });
    for (const v of ["", "birch"]) { const h = p.go(v); want(rowsOf(h).length === 1 && h.includes("&lt;script&gt;"), "not drawn " + v); want(!/<script|javascript:[^&]*"/.test(h.replace(/title="[^"]*"/g, "")) && links(h).length === 0 && !/<a href="(?!#|https:)/.test(h), "markup or a link got in " + v); }
  });
  await check("T7b", "a label with markup on an id that does get a link stays text, and the link is still the right one", async want => {
    const words = `<img src=x onerror=alert(1)>"><script>alert(1)</script><a href="javascript:alert(1)">transaction A</a>`, q = await open({ reply: only(alarm({ txs: [{ label: words, chain: "ergo", txid: ID, role: "the payout" }] })) }), c = cell(rowsOf(q.html())[0], "Transactions"), l = links(c);
    want(l.length === 1 && l[0].url === SITES.ergo && l[0].words.startsWith("transaction &lt;img src=x onerror=alert(1)&gt;&quot;&gt;&lt;script&gt;"), "the link: " + c); want(!/<(?!\/?(a|div|span|bdi)[ >])/.test(c) && count(c, /<a /g) === 1 && !/<img|<script/.test(q.html()), "markup got into the words of a link: " + c);
  });
  await check("T8", "a file without the new fields, or with new fields of the wrong kind, still draws: a dash, and the full text in reach", async want => {
    const old = file(d => { d.alarms.forEach(a => { for (const k of ["plain", "event", "route", "txs", "reviewed"]) delete a[k]; }); d.chains.forEach(c => { delete c.custody_coin; }); }), p = await open({ reply: old }), r = rowsOf(p.html());
    want(cards(p.html()) === 9 && r.length === 2 && r.every(x => ["In plain words", "Transfer", "Transactions", "Reviewed"].every(k => cell(x, k) === "—")), "cells"); r.forEach((x, i) => want(x.includes(`<bdi>${old.alarms[i].text}</bdi>`), "full text"));
    for (const x of [5, "x", true, [], [null, 5, "x"], {}]) { const h = (await open({ reply: only(alarm({ plain: x === "x" ? null : x, event: null, route: x, txs: x, reviewed: x })) })).html(); want(cards(h) === 9 && cell(rowsOf(h)[0], "Transactions") === "—" && cell(rowsOf(h)[0], "Reviewed") === "—" && !BAD_WORD.test(text(h)), JSON.stringify(x)); }
  });
  await check("T9", "custody on a card and on a chain page: the coin, the other assets and today's value; without the coin the number of assets; the same on an old reading, at the prices of its day, also after a failed load; without a usable reading, no line", async want => {
    const p = await open({ reply: file(d => { delete d.chains[1].custody_coin; d.chains[2].custody_coin = null; d.chains[4].custody_value = null; d.chains[6].custody_coin = { name: "HAW", text: null }; }) }), h = p.html();
    const say = { Alder: ["1,840,250.0 ALD and 2 other assets", "orth at least $2,099,800.74 at today's prices (2 unpriced)"], Birch: ["5 assets", "orth at least $24,932.60 at today's prices (3 unpriced)"], Cedar: ["1 asset", "orth $308,800.00 at today's prices"], Dogwood: ["3,998,200.0 DGW and 1 other asset", "orth at least $539,757.00 at today's prices (1 unpriced)"], Elm: ["95,000.0 ELM", "alue not known"], Hawthorn: ["1 asset", "orth $48,000.00 at today's prices"], "Black Walnut": ["3.1000 BWN", "orth $388.00 at today's prices"] };
    for (const [n, [held, worth]] of Object.entries(say)) { const big = worth[0] === "o" ? "W" : "V", key = SAMPLE.chains.find(c => c.name === n).key, t = text(card(h, n)); want(t.includes(`Custody: ${held} ${big}${worth}`), n + ": " + t); const c = text(p.go(key)); want(c.includes(`Custody: ${held} , ${big.toLowerCase()}${worth}`) || c.includes(`Custody: ${held}, ${big.toLowerCase()}${worth}`), n + " page: " + (c.match(/Custody:.{0,140}/) || [])[0]); }
    want(/Custody: — Not read/.test(text(card(h, "Juniper"))), "Juniper: " + text(card(h, "Juniper")));
    p.go(""); p.now = NOW + 3600e3; const o = await p.reload(); for (const n of NAMES) want(OLD_BANNER.test(o) && text("<a " + card(o, n)) === text("<a " + card(h, n)).replace("at today's prices", "at that day's prices").replace("Balanced today.", "Balanced then."), "old " + n + ": " + text(card(o, n))); want(!/today's prices/.test(o + p.go("birch")), "today on an old reading"); p.go("");
    const s = await p.reload("down"); for (const n of NAMES) want(OLD_FAILED.test(s) && card(s, n) === card(o, n), "failed " + n); want(/Custody: 1,840,250\.0 ALD/.test(text(p.go("alder"))), "failed page"); for (const v of ["", "alder"]) { p.go(v); want(!/Custody/.test(await p.reload(endless(file()))), "a line without a usable reading"); }
  });
  await check("T9b", "the number of assets on the custody line leaves out those with nothing bridged and the coin itself, by the list or else by the counts, and is never zero", async want => {
    const line = async (i, f) => { const p = await open({ reply: file(d => f(d.chains[i])) }), c = SAMPLE.chains[i], on = h => (text(h).match(/Custody: (.*?) ?,? [Ww]orth/) || ["", "no line"])[1], a = on(card(p.html(), c.name)), z = on(p.go(c.key)); want(a === z, `card "${a}", page "${z}"`); return a; };
    const is = async (i, f, words) => { const got = await line(i, f); want(got === words, `"${got}" is not "${words}"`); }, ALD = "1,840,250.0 ALD", none = a => { a.status = "nothing bridged"; };
    await is(0, c => { c.assets_nothing_bridged = 0; }, ALD + " and 2 other assets"); await is(0, c => { none(c.assets[1]); }, ALD + " and 1 other asset"); await is(0, c => { c.assets.slice(1).forEach(none); }, ALD);
    await is(0, c => { none(c.assets[0]); }, ALD + " and 2 other assets"); await is(0, c => { c.custody_coin = null; }, "3 assets"); await is(0, c => { c.custody_coin = null; c.assets.slice(1).forEach(none); }, "1 asset"); await is(0, c => { c.custody_coin = null; c.assets.forEach(none); }, "—");
    for (const gone of [undefined, []]) { const by = (total, bare, coin) => c => { c.assets = gone; c.assets_total = total; c.assets_nothing_bridged = bare; if (!coin) c.custody_coin = null; };
      await is(0, by(21, 7, true), ALD + " and 13 other assets"); await is(0, by(8, 7, true), ALD); await is(0, by(7, 7, true), ALD); await is(0, by(9, null, true), ALD); await is(0, by(9, 2, false), "7 assets"); await is(0, by(2, 2, false), "—"); }
  });
  await check("T10", "the alarms table and the alarm log wrap inside the page, and on a narrow screen each row is a block with its labels", async want => {
    const h = (await open({ history: { schema: 1, sample: true, traffic: null, speed: null, reserves: null, alarms: HIST_LOG } })).html(), at = h.indexOf('<details data-more="alarm-log"'), log = h.slice(at, h.indexOf("</table>", at));
    want(/<table class="ledger stack alarm-table">/.test(h) && /<table class="ledger stack">/.test(log), "a table is not of the kind that wraps"); want([...log.matchAll(/<td data-label="([^"]*)"/g)].map(m => m[1]).join() === "First seen,Alarm,Where,About,State,Reviewed", "labels of the log");
    want(/table\.stack \{ table-layout: fixed; overflow-wrap: anywhere; \}/.test(CSS) && /\.hist details \.stack td \{ vertical-align: top; white-space: normal; \}/.test(CSS), "no wrapping"); const narrow = CSS.slice(CSS.indexOf("@media (max-width: 900px)")); want(/\.stack td \{ display: block; \}/.test(narrow) && /content: attr\(data-label\)/.test(narrow), "no blocks on a narrow screen");
  });

  // History, from history.json. Every figure is invented, for the invented chains of the sample.
  const HIST = {
    schema: 1, sample: true, read_to: "2026-12-24T12:01:00Z",
    traffic: { source: "an invented table", read_to: "2026-12-24T12:00:00Z", missed: null, left_out: [{ why: "still open", transfers: 3 }],
      chains: ["alder", "birch", "cedar"], coins: [{ key: "a:1", name: "Moss", chain: "alder", decimals: 3 }, { key: "b:1", name: "Pebble", chain: "birch", decimals: 6 }],
      rows: [
        ["2026-10-31", 0, 1, 0, 2, "1234.5", "1.5", "0.25", "exact", 2000000000, 3000000, 500000, 0],
        ["2026-12-01", 1, 0, 1, 3, "9007199254740993.000001", "1", "1", "unpriced", null, null, null, 0],
        ["2026-12-23", 0, 1, 0, 1, "0.5", "0.1", "0.1", "carried", 1005000, 100000, 50000, 0],
        ["2026-12-24", 2, 0, 0, 1, "10", null, null, "exact", 7000000, null, null, 1]] },
    speed: { source: "an invented table", read_to: "2026-12-24T12:00:00Z", missed: null, to_time: "2026-12-24T11:50:00Z", first_day: "2026-10-31",
      waits: [["2026-10-31", [600, 1200, 3600]], ["2026-12-23", [60000]]], open: Array.from({ length: 55 }, (_, i) => i === 54 ? 4 : i === 30 ? 2 : 0),
      quiet_rule: { triggers: 3, hours: 12 }, quiet: [
        { from: "2026-12-02T00:00:00Z", to: "2026-12-02T06:00:00Z", last_spend: "2026-12-01T00:00:00Z", oldest_trigger: "2026-12-01T12:00:00Z", waiting: 3 },
        { from: "2026-12-24T01:50:00Z", to: null, last_spend: "2026-12-23T01:00:00Z", oldest_trigger: "2026-12-23T13:50:00Z", waiting: 4 }] },
    reserves: { source: "invented reads", read_to: "2026-12-24T12:00:00Z", missed: null, days: [["2026-12-18", "2026-12-18T23:00:00Z", 9], ["2026-12-21", "2026-12-21T23:00:00Z", 9]],
      runs: ["2026-12-22T01:00:00Z", "2026-12-24T11:00:00Z", "2026-12-24T12:00:00Z"], runs_without_state: ["2026-12-22T01:00:00Z"],
      coins: [
        { key: "birch:BIR", name: "BIR", chain: "birch", days: [["2026-12-18", "covered", "5", "5", "0", null, null, "covered"]], runs: [["2026-12-22T01:00:00Z", "covered", "5", "5", "0"]] },
        { key: "birch:Pebble", name: "Pebble", chain: "birch", days: [["2026-12-18", "covered", "140000", "140000", "0", "-70.25", "2026-12-18T04:05:06Z", "short"]],
          runs: [["2026-12-22T01:00:00Z", null, "140000", "140000", "0"], ["2026-12-24T11:00:00Z", "not_read", null, null, null], ["2026-12-24T12:00:00Z", "short", "135800.000001", "140000.000001", "-4200"]] }] },
    alarms: { source: "an invented memory", read_to: "2026-12-24T12:01:00Z", missed: null, log_from: null, rows: [
      { key: "k/1/h", kind: "BALANCE FELL", about: "Pebble", chain: "birch", asset: "Pebble", level: "alarm", state: "open", first_seen: "2026-12-24T08:15:00Z", last_seen: "2026-12-24T12:01:00Z", cleared: null, reviewed: "2026-12-24", looked_at: false },
      { key: "k/2/h", kind: "STUCK", about: "f".repeat(64), chain: null, asset: null, level: "alarm", state: "cleared", first_seen: "2026-12-20T08:15:00Z", last_seen: "2026-12-21T12:00:00Z", cleared: "2026-12-21T13:00:00Z", reviewed: null, looked_at: true }] }
  };
  const past = change => { const h = clone(HIST); if (change) change(h); return h; };
  const hist = h => { const at = h.indexOf('<section class="hist'); return at < 0 ? "" : h.slice(at, h.indexOf("</section>", at)); };
  const says = (p, id) => p.find("[data-readout]").length && (p.html().match(new RegExp(`data-readout="${id}">([^<]*)<`)) || ["", ""])[1];
  const press = (p, id, key) => {
    const svg = p.find("[data-chart]").find(e => e.getAttribute("data-chart") === id); svg.setAttribute = () => {}; p.find("[data-cross]").forEach(e => { e.setAttribute = () => {}; });
    p.app.handlers.keydown({ key, target: { closest: () => svg }, preventDefault() {} }); return p.find("[data-readout]").find(e => e.getAttribute("data-readout") === id).textContent;
  };
  const choose = (p, attr, value) => { const el = p.find(`[${attr}]`)[0]; p.app.handlers.change({ target: { value, closest: s => s === `[${attr}]` ? el : null } }); return p.html(); };

  await check("H1", "with no history file, a broken one, one of another form or one with no usable part: history not read, no chart, no zero, and the rest of the page is the same", async want => {
    for (const hash of ["", "#birch"]) {
      const plain = (await open({ hash })).html(), rest = h => h.replace(hist(h), "");
      want(/History not read/.test(hist(plain)), "nothing said"); 
      for (const bad of ["404", "down", "cut", { raw: "{" }, { raw: "[]" }, { raw: "null" }, past(h => { h.schema = 2; }), { schema: 1 }, { schema: 1, traffic: null, speed: null, reserves: null, alarms: null }]) {
        const h = (await open({ hash, history: bad })).html(); want(/History not read/.test(hist(h)) && !/<svg/.test(h) && !/\b0\b|\$/.test(text(hist(h))), "shown for " + JSON.stringify(bad).slice(0, 40)); want(rest(h) === rest(plain), "the rest changed");
      }
      const good = (await open({ hash, history: past() })).html(); want(/<svg/.test(hist(good)) && rest(good) === rest(plain), "the rest changed with a good file");
    }
  });
  await check("H2", "a part of the history that is missing or damaged is not read, and the others are drawn", async want => {
    const spoil = { traffic: [h => { h.traffic = null; }, h => { h.traffic.rows[0].pop(); }, h => { h.traffic.rows[0].push(0); }, h => { h.traffic.rows[0][9] = null; }, h => { h.traffic.rows[1][9] = 0; }, h => { h.traffic.rows[0][1] = 9; }, h => { h.traffic.rows[0][4] = "2"; }, h => { delete h.traffic.read_to; }, h => { h.traffic.rows[0][0] = "x"; }, h => { h.traffic.rows[0][5] = "1,5"; }],
      speed: [h => { h.speed = null; }, h => { h.speed.open[3] = null; }, h => { h.speed.waits[0][1][0] = -1; }, h => { h.speed.quiet[0].from = "x"; }, h => { h.speed.to_time = null; }, h => { delete h.speed.quiet_rule; }],
      alarms: [h => { h.alarms = null; }, h => { h.alarms.rows[0].state = "fine"; }, h => { h.alarms.rows.push(null); }] };
    const words = { traffic: "Transfers, value and fees: not read", speed: "How fast the bridge pays: not read", alarms: "The alarm log: not read" };
    for (const k of Object.keys(spoil)) for (const f of spoil[k]) { const t = text(hist((await open({ history: past(f) })).html())); for (const x of Object.keys(words)) want(t.includes(words[x]) === (x === k), `${k} ${f}: ${x}`); }
    for (const f of [h => { h.reserves = null; }, h => { h.reserves.coins[1].runs[0][1] = "fine"; }, h => { h.reserves.coins[1].runs[0][2] = null; }, h => { h.reserves.runs[0] = 5; }, h => { h.reserves.coins[1].days[0].pop(); }]) {
      const h = (await open({ hash: "#birch", history: past(f) })).html(); want(/Held against owed: not read/.test(text(h)) && /Deposits and withdrawals/.test(text(h)) && /data-chart="chain-count"/.test(h), "reserves " + f);
    }
    const t = text(hist((await open({ hash: "#cedar", history: past() })).html())); want(/Held against owed: not read/.test(t), "a chain with no coin in the file");
  });
  await check("H3", "sums are exact, a missing price is never zero and makes the sum a minimum, and what is left out is named", async want => {
    const p = await open({ history: past() }), t = text(hist(p.html()));
    want(/7 transfers paid, worth at least \$2,008\.01 \. Fees charged: at least \$3\.10 bridge fee and at least \$0\.55 network fee\. Since 2026-10-31/.test(t), t.slice(0, 260));
    want(/3 transfers of coins without a price on that day are in the counts/.test(t) && /fees of 1 transfer are left out/.test(t) && /Not counted: 3 still open/.test(t), "left out not named");
    const lead = async list => { const q = await open({ history: past(h => { h.traffic.left_out = list; }) }); return text(((q.html().match(/<p><strong>[\d,]+ transfers?<\/strong> paid, [^]*?<\/p>/)) || [""])[0]); };
    for (const [list, says] of [[[{ why: "x", transfers: 3 }], " 3 transfers are not counted."], [[{ why: "x", transfers: 1 }], " 1 transfer is not counted."], [[{ why: "x", transfers: 1200 }, { why: "y", transfers: 34 }, { why: "z", transfers: 0 }], " 1,234 transfers are not counted."], [[], ""], [[{ why: "x", transfers: 0 }], ""]]) { const got = await lead(list); want(got.endsWith("Since 2026-10-31." + says), "in sight: " + got); }
    const old = async span => { const q = await open({ history: past(h => { h.traffic.rows[0][0] = "2023-12-21"; }) }); return text((choose(q, "data-span", span).match(/<p><strong>[\d,]+ transfers?<\/strong> paid, [^]*?<\/p>/) || [""])[0]); };
    want(/Since 2023-12-21\. 3 transfers are not counted\.$/.test(await old("month")), "every day: " + await old("month")); for (const span of ["week", "day"]) want(/Since 202[56]-\d\d-\d\d\. In the whole table, 3 transfers are not counted\.$/.test(await old(span)), `by ${span}: ${await old(span)}`);
    want(says(p, "value") === "Dec 2026, not over yet: at least $8.01, 3 transfers without a price", says(p, "value"));
    want(press(p, "value", "Home") === "Oct 2026: $2,000.00", "first month"); want(press(p, "value", "ArrowRight") === "Nov 2026: no transfer", "empty month");
    want(press(p, "fees", "End") === "Dec 2026, not over yet: bridge fee at least $0.10, network fee at least $0.05", "fees");
    const q = await open({ history: past(h => { h.traffic.rows = [h.traffic.rows[1]]; }) }); want(/worth no price \./.test(text(hist(q.html()))) && !/\$0\.00/.test(text(hist(q.html()))), "no price at all: " + text(hist(q.html())).slice(0, 120));
    want(!/<path/.test(q.html().split('data-chart="value"')[1].split("</svg>")[0]), "a bar for no price");
  });
  await check("H4", "months, weeks and days: the right number of bars, the choice stays over a reload and scopes every figure", async want => {
    const p = await open({ history: past() }), bars = id => count(p.html().split(`data-chart="${id}"`)[1].split("</svg>")[0], /<path/g);
    want(bars("count") === 2, "months " + bars("count"));
    choose(p, "data-span", "day"); want(bars("count") === 4, "days " + bars("count")); want(press(p, "count", "End") === "2026-12-24, not over yet: 1 transfer", press(p, "count", "End"));
    choose(p, "data-span", "week"); want(says(p, "count") === "Week of 2026-12-21, not over yet: 2 transfers", says(p, "count"));
    await p.reload(file(d => { d.generated = "2026-12-24T12:01:30Z"; })); want(/value="week" selected="selected"/.test(p.html()), "choice lost");
    choose(p, "data-span", "nonsense"); want(/value="week" selected/.test(p.html()), "took a choice that does not exist");
    const old = await open({ history: past(h => { h.traffic.rows[0][0] = "2024-10-31"; }) }); choose(old, "data-span", "week"); want(/5 transfers paid/.test(text(old.html())), "last 52 weeks not scoped");
    choose(old, "data-span", "month"); want(/7 transfers paid/.test(text(old.html())) && press(old, "count", "Home") === "Oct 2024: 2 transfers", "months not since the start");
    const near = await open({ history: past(h => { h.traffic.rows[0][0] = "2026-10-25"; }) }); choose(near, "data-span", "day"); want(/5 transfers paid/.test(text(near.html())), "last 60 days not scoped");
  });
  await check("H5", "how fast the bridge pays: middle, nine of ten, longest, slow ones, open ones, and every quiet time marked", async want => {
    const p = await open({ history: past() }), t = text(hist(p.html()));
    want(press(p, "speed", "Home") === "Oct 2026: half within 20 minutes, nine of ten within 60 minutes, the longest 60 minutes; 3 transfers", press(p, "speed", "Home"));
    want(press(p, "speed", "ArrowRight") === "Nov 2026: no transfer closed", "empty month"); want(/half within 16\.7 hours.*the bridge was quiet twice$/.test(press(p, "speed", "End")), press(p, "speed", "End"));
    want(press(p, "slow", "End") === "Dec 2026, not over yet: 1 of 1 transfer, the longest 16.7 hours", press(p, "slow", "End"));
    want(press(p, "slow", "Home") === "Oct 2026: 0 of 3 transfers, the longest 60 minutes", press(p, "slow", "Home"));
    const old = await open({ history: past(h => { h.speed.quiet.unshift({ from: "2026-10-31T01:00:00Z", to: "2026-10-31T02:00:00Z", last_spend: null, oldest_trigger: "2026-10-31T00:00:00Z", waiting: 3 }); }) });
    want(/the bridge was quiet twice$/.test(press(old, "speed", "End")) && /the bridge was quiet once$/.test(press(old, "speed", "Home")), "a quiet time counted in a later month: " + press(old, "speed", "End"));
    want(press(p, "open", "ArrowLeft") === "Nov 2026: 2 transfers open at its end" && press(p, "open", "End") === "Dec 2026, not over yet: 4 transfers open at 2026-12-24 11:50 UTC", "open");
    want(count(p.html(), /data-quiet="1"/g) === 2 && /Twice since 2026-10-31/.test(t) && /at least 3 transfers wait.*waited 12 hours/.test(t), "quiet"); want(/still quiet at 2026-12-24 11:50 UTC/i.test(t) && /6\.0 hours 3 /.test(t) && /10\.0 hours 4 /.test(t), "quiet table");
  });
  await check("H6", "the alarm log: first seen, cleared, reviewed, not looked at, no longer followed", async want => {
    const t = text(hist((await open({ history: past(h => { h.alarms.rows.push({ ...h.alarms.rows[1], state: "not followed", cleared: null }); h.alarms.log_from = "2026-01-01T00:00:00Z"; }) })).html()));
    want(/2026-12-24 08:15 UTC BALANCE FELL Birch, Pebble Pebble open , not looked at in the last run 2026-12-24/.test(t), "open"); want(/2026-12-20 08:15 UTC STUCK Whole bridge ffffffffff\.\.\. cleared 2026-12-21 13:00 UTC —/.test(t), "cleared");
    want(/no longer followed, the time it cleared is not known/.test(t) && /cleared up to 2026-01-01 00:00 UTC are no longer in the log/.test(t), "lost"); want(/3 alarms, 1 open/.test(t), "count");
    want(/The newest 40 are shown\. All 41 are in history\.json/.test(text(hist((await open({ history: past(h => { h.alarms.rows = Array(41).fill(h.alarms.rows[1]); }) })).html()))) && !/The newest/.test(t), "the log is cut without a word");
    want(/No alarm has been logged/.test((await open({ history: past(h => { h.alarms.rows = []; }) })).html()), "empty log");
  });
  await check("H7", "each part says up to when it was read, and says so when that is long ago, ahead of the clock or when the last run missed it", async want => {
    want(!/class="old"/.test((await open({ history: past() })).html()), "fresh parts called old"); want(!/class="old"/.test((await open({ history: past(h => { h.traffic.read_to = "2026-12-24T10:06:00Z"; }) })).html()), "called old before two hours");
    for (const [k, hash] of [["traffic", ""], ["speed", ""], ["alarms", ""], ["reserves", "#birch"], ["traffic", "#birch"]]) for (const [read, missed, word] of [["2026-12-24T10:04:00Z", null, "Not read since then"], ["2026-12-24T12:15:00Z", null, "ahead of this device"], ["2026-12-24T12:00:00Z", "2026-12-24T12:03:00Z", "The run of 2026-12-24 12:03 UTC could not read it"]]) {
      const h = hist((await open({ hash, history: past(x => { x[k].read_to = read; x[k].missed = missed; }) })).html()); want(count(h, /class="old"/g) === 1 && h.includes(word) && h.includes(read.slice(0, 16).replace("T", " ")), `${k} ${word}`);
    }
  });
  await check("H8", "held against owed: a row holds until the next, the low and the worst of a day show, unread is not zero, a day with no run breaks the line", async want => {
    const p = await open({ hash: "#birch", history: past() }), h = p.html(), svg = id => h.split(`data-chart="${id}"`)[1].split("</svg>")[0];
    want(/birch:Pebble" selected="selected"/.test(h), "the worst coin is not the first shown");
    want(says(p, "held") === "2026-12-24 12:00 UTC: held 135,800.0, owed 140,000.0", says(p, "held")); want(says(p, "difference") === "2026-12-24 12:00 UTC: difference -4,200.0, short", says(p, "difference"));
    const D = "difference 0.0, lowest -70.3 at 2026-12-18 04:05 UTC, worst state of the day: short"; want(press(p, "difference", "Home") === "2026-12-18, last reading: " + D && press(p, "difference", "ArrowRight") === "2026-12-21, last reading: " + D, "day row: " + press(p, "difference", "Home"));
    want(press(p, "difference", "ArrowRight") && press(p, "held", "ArrowLeft") === "2026-12-24 11:00 UTC: not read", "unread"); want(/no state kept$/.test(press(p, "difference", "Home") && press(p, "difference", "ArrowRight") && press(p, "difference", "ArrowRight")), "state not kept"); want(/made before the rules of today for tx fees\. A state is the one its run gave, /.test(text(h)), "why no state is kept");
    want(count(svg("held"), /class="l1"/g) === 1 && count(svg("held"), /class="f1"/g) === 4, `lines ${count(svg("held"), /class="l1"/g)} dots ${count(svg("held"), /class="f1"/g)}`); want(count(svg("difference"), /data-low/g) === 2, "lows"); want(count((svg("held").match(/class="l1" d="([^"]*)"/) || ["", ""])[1], /L/g) === 1, "the line runs over days with no run");
    for (const s of ["short", "not_read", "none"]) want(svg("difference").includes(`s-fill-${s}"`), "strip " + s); want(/not read not read not read not read ⊘ not read/.test(text(h)), "table");
    want(says((choose(p, "data-coin", "birch:BIR"), p), "held") === "2026-12-24 12:00 UTC: held 5.0000, owed 5.0000", "other coin");
    const strips = [...p.html().split('data-chart="difference"')[1].split("</svg>")[0].matchAll(/<rect class="s-fill-covered" x="([\d.]+)"[^>]* width="([\d.]+)"/g)].map(m => [+m[1], +m[1] + +m[2]]); want(strips.length === 3 && strips[0][1] < strips[1][0] - 20, "a state is drawn over days with no run: " + JSON.stringify(strips));
    want(count(p.html().split('data-chart="difference"')[1].split("</svg>")[0], /s-fill-covered"/g) === 3, "the state strip runs over days with no run: " + count(p.html().split('data-chart="difference"')[1].split("</svg>")[0], /s-fill-covered"/g));
  });
  await check("H9", "reserve charts draw with one reading, with two, and with two years of days; a coin never read has no chart", async want => {
    const coin = (n, days) => past(h => { h.reserves.runs = days ? [] : h.reserves.runs.slice(0, n); h.reserves.days = !days ? [] : Array.from({ length: n }, (_, i) => { const d = new Date(Date.parse("2024-12-24") + i * 864e5).toISOString().slice(0, 10); return [d, d + "T23:00:00Z", 5]; });
      h.reserves.coins = [{ key: "birch:BIR", name: "BIR", chain: "birch", days: h.reserves.days.map((d, i) => [d[0], "covered", String(i + 1), String(i), "1", null, null, "covered"]), runs: days ? [] : [["2026-12-22T01:00:00Z", "covered", "5", "5", "0"]] }]; });
    for (const [n, days] of [[1, false], [2, false], [1, true], [730, true]]) { const h = hist((await open({ hash: "#birch", history: coin(n, days) })).html()); want(/data-chart="held"/.test(h) && !/NaN|Infinity|undefined/.test(h) && text(h).includes(`${n} reading${n === 1 ? "" : "s"} since`), `${n} ${days}`);
      want(/worst state of the day\. A state is the one its run gave, by the causes on record and the rules of that time\. It can change while the amount stays the same\. /.test(text(h)), "a state can change while the amount stays"); want(count(h.split('data-chart="held"')[1].split("</svg>")[0], /<circle/g) <= 24, "too many dots"); }
    const h = (await open({ hash: "#birch", history: past(x => { x.reserves.coins = [{ key: "birch:BIR", name: "BIR", chain: "birch", days: [], runs: [["2026-12-22T01:00:00Z", "not_read", null, null, null]] }]; }) })).html(); want(/BIR: not read in any run/.test(text(h)) && !/data-chart="held"/.test(h), "never read");
  });
  await check("H10", "a chain's deposits and withdrawals: only its own, with the amounts by coin summed exactly, shown short, and the exact sum as the title", async want => {
    const p = await open({ hash: "#alder", history: past() }), t = text(hist(p.html()));
    want(/3 deposits taken in on Alder, worth \$2,001\.01, and 4 withdrawals paid out on it, worth at least \$7\.00/.test(t), t.slice(0, 400)); want(/Moss 3 1,235\.0 \$2,001\.01 1 10\.0 \$7\.00/.test(t) && /Pebble 0 — — 3 9,007,199,254,740,993\.0 no price/.test(t) && p.html().includes(`<span class="mono" title="9,007,199,254,740,993.000001">9,007,199,254,740,993.0</span>`), "by coin: " + (t.match(/By coin.{0,200}/) || [])[0]);
    want(says(p, "chain-count") === "Dec 2026, not over yet: deposits 1, withdrawals 4" && press(p, "chain-value", "ArrowLeft") === "Nov 2026: deposits none, withdrawals none", says(p, "chain-count"));
    want(/No paid transfer from or to Elm/.test(text((await open({ hash: "#elm", history: past() })).html())), "a chain without transfers");
  });
  await check("H11", "text of the history is never markup, and no attribute takes it raw", async want => {
    const evil = `"><img src=x onerror='alert(1)'>`, d = past(h => { h.sample = evil; for (const b of ["traffic", "speed", "reserves", "alarms"]) h[b].source = evil; h.traffic.left_out[0].why = evil; h.traffic.coins.forEach(c => { c.name = evil; }); h.traffic.chains[2] = evil;
      h.reserves.coins.forEach(c => { c.name = evil; c.key += evil; }); h.alarms.rows.forEach(r => { for (const k of ["kind", "about", "chain", "asset", "reviewed", "first_seen"]) r[k] = evil; }); h.reserves.coins[1].days[0][6] = evil; });
    for (const hash of ["", "#birch", "#alder"]) { const h = (await open({ hash, history: d })).html(); want(/<svg/.test(h) && h.includes("&lt;img"), "not drawn " + hash); want(!/<img|onerror='/.test(h) && !/\son\w+="/.test(h.replace(/&quot;/g, "")), "markup got in " + hash);
      for (const m of h.matchAll(/ (d|x|y|x1|x2|y1|y2|width|height|cx|cy|r)="([^"]*)"/g)) want(/^[-\d. MLVHQZ]+$/.test(m[2]), `${m[1]}=${m[2]}`); }
  });
  await check("H12", "the history is read again only with a new status file or when it is missing; a failed read is never drawn as the old one; it stays when the reading turns old", async want => {
    const p = await open({ history: past() }), n = () => p.asked.filter(a => a.url === "history.json").length;
    want(n() === 1 && p.asked[1].cache === "no-cache", "first read"); await p.reload(); await p.reload(); want(n() === 1, "read without a new status: " + n());
    const next = file(d => { d.generated = "2026-12-24T12:01:30Z"; }); p.history = "404"; want(/History not read/.test(await p.reload(next)) && n() === 2, "a failed read"); p.history = past(); want(/<svg/.test(await p.reload(next)) && n() === 3, "no new try");
    p.now = NOW + 5 * 3600e3; const h = p.clockOnly(); want(OLD_BANNER.test(h) && /<svg/.test(h) && /Not read since then/.test(hist(h)), "old"); const q = await open({ reply: "404", history: past() }); want(!q.asked.some(a => a.url === "history.json") && !/<svg/.test(q.html()), "drawn without a status file");
    const slow = await open({ history: "hang" }), late = slow.answerLate; slow.history = past(); await slow.reload(next); want(/3 alarms|2 alarms/.test(text(slow.html())), "the newer answer"); late(past(h => { h.alarms.rows = []; })); want(!/No alarm has been logged/.test(await slow.settle()), "a late answer replaced a newer one");
  });
  await check("H13", "sample tag from the history's own mark; open tables stay open and focus stays on a chart and a choice when the page is redrawn; keys and focus have a style", async want => {
    want(/History <span class="sample-tag">/.test((await open({ history: past(), reply: file(d => { d.sample = false; }) })).html()) && !/History <span/.test((await open({ history: past(h => { h.sample = false; }) })).html()), "tag");
    const p = await open({ history: past() }); p.app.handlers.toggle({ target: { getAttribute: () => "quiet", open: true } }); p.inside.render(); want(/data-more="quiet" open="open"/.test(p.html()) && !/data-more="bridge-speed" open/.test(p.html()), "table closed");
    for (const a of ["data-chart", "data-span", "data-summary"]) { p.find(`[${a}]`)[0].focus(); const was = p.doc.activeElement.getAttribute(a); p.inside.render(); want(p.doc.activeElement && p.doc.activeElement.getAttribute(a) === was, "focus lost: " + a); }
    want(/\.hist select:focus-visible, \.hist svg:focus-visible, \.hist summary:focus-visible \{ outline: 3px/.test(CSS), "no focus style"); want(count(p.html(), /<svg /g) === count(p.html(), /<svg [^>]*tabindex="0" role="img" aria-label="[^"]{20,}"/g), "a chart without a name");
  });
  await check("H14", "the pointer reads the nearest value", async want => {
    const p = await open({ history: past() }), svg = p.find("[data-chart]").find(e => e.getAttribute("data-chart") === "count"); svg.getBoundingClientRect = () => ({ left: 100, width: 458 }); p.find("[data-cross]").forEach(e => { e.setAttribute = (k, v) => { e[k] = v; }; });
    const at = x => { p.app.handlers.pointermove({ clientX: x, target: { closest: () => svg } }); return p.find("[data-readout]").find(e => e.getAttribute("data-readout") === "count").textContent; };
    want(/^Oct/.test(at(110)) && /^Nov/.test(at(340)) && /^Dec/.test(at(550)), "wrong month"); const c = p.find("[data-cross]").find(e => e.getAttribute("data-cross") === "count"); want(c.class === "cross" && c.x1 > 370, "no line at the value");
  });

  await check("H15", "fees that are not known are not zero, prices of an earlier day are counted, and the two totals of the page are told apart", async want => {
    const only = await open({ history: past(h => { h.traffic.rows = [h.traffic.rows[3]]; }) }), t = text(hist(only.html()));
    want(/worth \$7\.00 \. Fees charged: not known\. Since/.test(t), "top line: " + t.slice(0, 200)); want(says(only, "fees") === "Dec 2026, not over yet: bridge fee not known, network fee not known", says(only, "fees"));
    want(/not over yet 1 \$7\.00 0 not known not known/.test(t) && !/\$0\.00/.test(t), "fee table"); want(!/<path/.test(only.html().split('data-chart="fees"')[1].split("</svg>")[0]), "a bar for fees that are not known");
    const none = await open({ history: past(h => { h.traffic.rows = [h.traffic.rows[0]]; Object.assign(h.traffic.rows[0], { 10: 0, 11: 0 }); }) }); want(/Fees charged: \$0\.00 bridge fee and \$0\.00 network fee/.test(text(hist(none.html()))), "fees that are zero");
    const p = await open({ history: past() }), all = text(hist(p.html())); want(/at the price on the day of each transfer\. 1 transfer uses the price of up to 3 days earlier\./.test(all), "one of an earlier day");
    want(/3 transfers use the price of up to 3 days earlier/.test(text(hist((await open({ history: past(h => { h.traffic.rows[0][8] = "carried"; }) })).html()))), "three of an earlier day");
    want(!/days earlier\./.test(text(hist(none.html()))), "none of an earlier day"); want(count(p.html(), /at the price on the day of each transfer, or of up to 3 days earlier/g) === 2, "under the charts");
    want(/at the top of the page are from the bridge's own list, by the day of the deposit\. These are from our own table, by the day of the trigger/.test(all), "two totals");
  });
  await check("H16", "half and nine of ten are the shortest waits within which that share was closed", async want => {
    const H = 3600, ten = [1, 2, 3, 4, 5, 6, 7, 8, 9, 100].map(x => x * H);
    for (const [list, half, nine] of [[[H], "60 minutes", "60 minutes"], [[H, 30 * H], "60 minutes", "30.0 hours"], [[H, 2 * H, 3 * H], "2.0 hours", "3.0 hours"], [ten, "5.0 hours", "9.0 hours"], [[...ten, 200 * H], "6.0 hours", "4.2 days"], [[...Array(9).fill(H), 100 * H], "60 minutes", "60 minutes"],
      [Array.from({ length: 60 }, (_, i) => (i + 1) * H), "30.0 hours", "2.3 days"]]) {
      const p = await open({ history: past(h => { h.speed.waits = [["2026-12-23", list]]; }) }), said = says(p, "speed"); want(said.includes(`half within ${half}, nine of ten within ${nine}, the longest`), `${list.length} waits: ${said}`);
      want(text(hist(p.html())).includes(`not over yet ${list.length} ${half} ${nine} `), `${list.length} waits, table`);
    }
  });

  // The drawing, read back. An axis is what its printed numbers say: a value belongs at the height worked out from two of them.
  const near = (a, b) => Math.abs(a - b) < 0.6;
  const drawn = (p, id) => {
    const svg = p.html().split(`data-chart="${id}"`)[1].split("</svg>")[0], tag = re => [...svg.matchAll(re)];
    const printed = tag(/<text x="[\d.]+" y="([\d.]+)" text-anchor="end">([^<]*)</g).map(m => ({ y: +m[1] - 4, v: Number(m[2].replace(/[$,KMB]/g, "")) * ({ K: 1e3, M: 1e6, B: 1e9 }[m[2].slice(-1)] || 1) }));
    const zero = printed.find(a => a.v === 0), line = svg.match(/data-cross="[^"]*" x1="0" x2="0" y1="([\d.]+)" y2="([\d.]+)"/);
    if (id.startsWith("chain-")) printed.forEach(a => { if (a.y > zero.y) a.v = -a.v; });   // the numbers under the line have no sign
    const [a, z] = [printed[0], printed[printed.length - 1]], y = v => a.y + (v - a.v) / (z.v - a.v) * (z.y - a.y);
    return { y, printed, whole: near(z.y, +line[1]) && near(a.y, +line[2]) && printed.every(q => near(q.y, y(q.v))),
      labels: tag(/<text x="([\d.]+)" y="[\d.]+" text-anchor="middle">([^<]*)</g).map(m => ({ x: +m[1], words: m[2] })),
      bars: cls => tag(new RegExp(`<path class="${cls}" d="M([\\d.]+) ([\\d.]+)V[\\d.]+Q[\\d.]+ ([\\d.]+) [^H]*H([\\d.]+)`, "g")).map(m => ({ x: (+m[1] + +m[4]) / 2, from: +m[2], to: +m[3] })),
      dots: cls => tag(new RegExp(`<circle class="${cls}" cx="([\\d.]+)" cy="([\\d.]+)"`, "g")).map(m => ({ x: +m[1], y: +m[2] })),
      path: cls => tag(new RegExp(`<path class="${cls}" d="M([^"]*)"`, "g")).map(m => m[1].split("L").map(q => q.split(" ").map(Number))),
      strip: tag(/<rect class="s-fill-(\w+)" x="([\d.]+)"/g).map(m => ({ state: m[1], x: +m[2] })).sort((q, r) => q.x - r.x) };
  };
  // Each bar stands over the name of its period and reaches from one value to another. want: {name: [from, to]}
  const standing = (c, cls, bars) => { const got = c.bars(cls), names = Object.keys(bars); return got.length === names.length && names.every((k, i) => { const at = c.labels.find(q => q.words === k); return at && Math.abs(got[i].x - at.x) < 2.6 && Math.abs(got[i].from - c.y(bars[k][0])) < 1.6 && near(got[i].to, c.y(bars[k][1])); }); };
  await check("H17", "bars are as high as the axis says, over the name of their period", async want => {
    const p = await open({ history: past() });
    for (const [id, cls, bars] of [["count", "f1", { "Oct 26": [0, 2], "Dec 26": [0, 5] }], ["value", "f1", { "Oct 26": [0, 2000], "Dec 26": [0, 8.005] }], ["fees", "f1", { "Oct 26": [0, 3], "Dec 26": [0, 0.1] }], ["fees", "f2", { "Oct 26": [3, 3.5], "Dec 26": [0.1, 0.15] }],
      ["slow", "f1", { "Dec 26": [0, 1] }], ["open", "f1", { "Nov 26": [0, 2], "Dec 26": [0, 4] }]]) { const c = drawn(p, id); want(c.whole, id + ": the axis does not fill the chart evenly"); want(standing(c, cls, bars), `${id} ${cls}: ${JSON.stringify([c.bars(cls), c.labels, c.printed])}`); }
  });
  await check("H18", "deposits stand above the line and withdrawals below it, as high as the axis says", async want => {
    const p = await open({ hash: "#alder", history: past() });
    for (const [id, cls, bars] of [["chain-count", "f1", { "Oct 26": [0, 2], "Dec 26": [0, 1] }], ["chain-count", "f2", { "Dec 26": [0, -4] }], ["chain-value", "f1", { "Oct 26": [0, 2000], "Dec 26": [0, 1.005] }], ["chain-value", "f2", { "Dec 26": [0, -7] }]]) {
      const c = drawn(p, id); want(c.whole && c.printed.some(a => a.v < 0), id + ": axis"); want(standing(c, cls, bars), `${id} ${cls}: ${JSON.stringify([c.bars(cls), c.labels, c.printed])}`); }
  });
  await check("H19", "lines, dots and the strip of states are where the axis and the time say", async want => {
    const s = drawn(await open({ history: past(h => { h.speed.waits.splice(1, 0, ["2026-11-10", [2 * 3600, 8 * 3600, 90 * 3600]]); }) }), "speed"), half = [1 / 3, 8, 50 / 3], at = s.path("l1")[0];
    want(s.whole && at.length === 3 && at.every((q, i) => near(q[1], s.y(half[i])) && near(q[0], s.labels[i].x)), "waits: " + JSON.stringify([at, s.printed, s.labels]));
    const quiet = await open({ history: past() }); choose(quiet, "data-span", "day"); const q = drawn(quiet, "speed"), marks = [...quiet.html().matchAll(/data-quiet="1" x="([\d.]+)" y="[\d.]+" width="([\d.]+)"/g)].map(m => [+m[1], +m[1] + +m[2]]);
    const day = (q.dots("f1").pop().x - q.dots("f1")[0].x) / 53; want(marks.length === 2 && near(marks[1][0], q.dots("f1").pop().x + day * (0.5 + 110 / 1440)) && near(marks[1][1] - marks[1][0], day * 600 / 1440 > 3 ? day * 600 / 1440 : 3), "a quiet time: " + JSON.stringify([marks, day]));
    const month = await open({ history: past(x => { x.speed.quiet = [{ ...x.speed.quiet[0], from: "2026-11-01T00:00:00Z", to: "2026-11-16T00:00:00Z" }]; }) }), nov = drawn(month, "speed").labels[1].x, wide = nov - drawn(month, "speed").labels[0].x, m = month.html().match(/data-quiet="1" x="([\d.]+)" y="[\d.]+" width="([\d.]+)"/); want(near(+m[1], nov - wide / 2) && near(+m[2], wide / 2), "a quiet half month: " + m);
    const p = await open({ hash: "#birch", history: past() }), h = drawn(p, "held"), d = drawn(p, "difference"), start = Date.parse("2026-12-18T23:00:00Z"), end = Date.parse("2026-12-24T12:00:00Z");
    const x = t => { const [l, r] = [h.dots("f1")[0].x, h.dots("f1").pop().x]; return l + (Date.parse(t) - start) / (end - start) * (r - l); }, times = ["2026-12-18T23:00:00Z", "2026-12-21T23:00:00Z", "2026-12-22T01:00:00Z", "2026-12-24T12:00:00Z"];
    for (const [c, cls, values] of [[h, "f1", [140000, 140000, 140000, 135800]], [h, "f2", [140000, 140000, 140000, 140000]], [d, "f1", [0, 0, 0, -4200]]]) { const dots = c.dots(cls).sort((a, z) => a.x - z.x); want(c.whole && dots.length === 4 && dots.every((q, i) => near(q.y, c.y(values[i])) && near(q.x, x(times[i]))), `${cls} ${JSON.stringify([dots, c.printed])}`); }
    const want5 = [["short", times[0]], ["short", times[1]], ["none", times[2]], ["not_read", "2026-12-24T11:00:00Z"], ["short", times[3]]]; want(d.strip.length === 5 && d.strip.every((q, i) => q.state === want5[i][0] && Math.abs(q.x - x(want5[i][1])) < 4.6), "strip: " + JSON.stringify(d.strip));
  });
  await check("H20", "the busiest routes: eight by name with their own figures, and the rest together", async want => {
    const names = ["alder", "birch", "cedar", "dogwood"], pairs = names.flatMap((_, i) => names.map((_, k) => [i, k])).filter(([i, k]) => i !== k).slice(0, 10);
    const p = await open({ history: past(h => { h.traffic.chains = names; h.traffic.rows = pairs.map(([i, k], n) => ["2026-12-23", i, k, 0, 20 - n, "1", "0", "0", "exact", (n + 1) * 1e6, 0, 0, 0]); }) }), t = text(hist(p.html()).split("Busiest routes")[1].split("</table>")[0]);
    const cap = x => x[0].toUpperCase() + x.slice(1), rows = pairs.slice(0, 8).map(([i, k], n) => `${cap(names[i])} to ${cap(names[k])} ${20 - n} $${n + 1}.00`);
    want(t.endsWith(`Route Transfers Value ${rows.join(" ")} 2 other routes 23 $19.00`), t);
    want(!/other routes/.test(hist((await open({ history: past() })).html())), "other routes where there are none");
  });
  await check("H21", "the first and the last time or period of a chart always have their label, and no two labels touch", async want => {
    const runs = ["2026-12-23T18:28:00Z", "2026-12-24T03:00:00Z", "2026-12-24T11:49:00Z"], p = await open({ hash: "#birch", history: past(h => { Object.assign(h.reserves, { days: [], runs, read_to: runs[2] }); h.reserves.coins = [{ key: "birch:BIR", name: "BIR", chain: "birch", days: [], runs: [[runs[0], "covered", "5", "5", "0"]] }]; }) });
    const long = await open({ history: past(h => { h.traffic.rows[0][0] = "2023-12-21"; }) });
    for (const [q, id, first, last] of [[p, "held", "23 Dec 18:28", "24 Dec 11:49"], [p, "difference", "23 Dec 18:28", "24 Dec 11:49"], [long, "count", "Dec 23", "Dec 26"]]) {
      const l = drawn(q, id).labels; want(l[0].words === first && l[l.length - 1].words === last && l.length > 2, id + ": " + JSON.stringify(l)); want(l.every((a, i) => !i || a.x - l[i - 1].x > (a.words.length + l[i - 1].words.length) * 3.1), id + ": labels touch");
    }
  });

  // The words for a coin whose books agree
  // A file in the old words: the same machine values, and the sentences an older run wrote.
  const oldFile = change => file(d => { d.sample = false; d.chains.forEach(c => { delete c.card_line; }); d.chains[0].verdict_line = "All 4 assets covered. 1 is short by dust."; d.chains[3].verdict_line = "DGW is short by 1,800. The cause is established."; if (change) change(d); });
  await check("BAL1", "a coin: exact is balanced, off by dust or short with an established cause is balanced, tx fees, and one with transfers in flight is balanced, transfers in flight", async want => {
    const p = await open({ reply: oldFile() }), h = p.go("alder"), row = n => (text(h).match(new RegExp(n + " (balanced, tx fees|balanced|nothing bridged|covered[^\\d]*)")) || [])[1];
    want(row("ALD") === "balanced" && row("Fern") === "balanced, tx fees", `Alder: ${row("ALD")} / ${row("Fern")}`); want(/>Tokens - Balanced \(4\)</.test(h), "table heading");
    want(stampWords(block(p.go("dogwood"), "DGW")).join() === "≈ BALANCED, TX FEES", "DGW: " + stampWords(block(p.html(), "DGW")));
    want(stampWords(block(p.go("birch"), "Acorn")).join() === "◩ BALANCED, TRANSFERS IN FLIGHT" && stampWords(block(p.html(), "Pebble")).join() === "▲ SHORT", "Birch"); want(stampWords(block(p.go("elm"), "ELM")).join() === "◆ SHORT IF UNPAID DEPOSITS ARE OWED", "Elm");
    for (const cause of [{ established: "partly", text: "x" }, false]) { const q = await open({ reply: file(d => { d.chains[1].assets.find(a => a.name === "Pebble").cause = cause; }) }), got = stampWords(block(q.go("birch"), "Pebble")).join(); want(got === "▲ SHORT", `a short coin with the cause ${JSON.stringify(cause)}: ${got}`); }
  });
  await check("BAL2", "a chain: balanced only when none of its coins is off by tx fees, by the count or by the list; one such coin, or a coin with an established cause, makes it balanced, tx fees, on its card and on its page", async want => {
    const is = async (change, words, what) => { const p = await open({ reply: calm(change) }), c = stampWords(card(p.html(), "Alder")).join(), own = stampWords(p.go("alder"))[0]; want(c === words && own === words, `${what}: ${c} / ${own}`); };
    const none = d => { d.chains[0].assets_within_dust = 0; d.chains[0].assets.forEach(a => { a.within_dust = false; }); };
    await is(none, "● BALANCED", "no coin off"); await is(() => {}, "≈ BALANCED, TX FEES", "one coin off");
    await is(d => { d.chains[0].assets_within_dust = 0; }, "≈ BALANCED, TX FEES", "only the list says so"); await is(d => { none(d); d.chains[0].assets_within_dust = 1; }, "≈ BALANCED, TX FEES", "only the count says so");
    await is(d => { none(d); d.chains[0].verdict = "short_explained"; d.chains[0].assets[0].status = "short, explained"; }, "≈ BALANCED, TX FEES", "established cause");
    await is(d => { d.chains[0].verdict = "short"; d.chains[0].assets[0].status = "short"; }, "▲ SHORT", "a short coin beside one off by tx fees");
    await is(d => { d.chains[0].verdict = "unresolved"; d.chains[0].assets[0].status = "short if unpaid deposits are owed"; }, "◆ UNRESOLVED", "an unresolved coin beside one off by tx fees");
    await is(d => { d.chains[0].verdict = "in_flight"; d.chains[0].assets[0].status = "covered, pending in flight"; }, "◩ IN FLIGHT", "a coin in flight beside one off by tx fees");
  });
  await check("BAL3", "the bridge: balanced only when every chain is, else balanced, tx fees, in its stamp, in the tab title and in the status line", async want => {
    const clean = d => { d.bridge.assets_within_dust = 0; d.chains[0].assets_within_dust = 0; d.chains[0].assets.forEach(a => { a.within_dust = false; }); };
    const is = async (change, stamp, words) => { const p = await open({ reply: calm(change) }); want(topWords(p.html()) === stamp && p.live() === "Bridge " + words && p.doc.title.startsWith(`Bridge ${words} |`), `${topWords(p.html())} / ${p.live()}`); };
    await is(clean, "● BALANCED", "balanced"); await is(() => {}, "≈ BALANCED, TX FEES", "balanced, tx fees"); await is(d => { clean(d); d.bridge.assets_within_dust = 2; }, "≈ BALANCED, TX FEES", "balanced, tx fees");
    await is(d => { clean(d); d.bridge.verdict = d.chains[3].verdict = "short_explained"; d.chains[3].assets[0].status = "short, explained"; d.bridge.chains_covered = 8; d.bridge.chains_short_explained = 1; }, "≈ BALANCED, TX FEES", "balanced, tx fees");
    for (const [verdict, status, stamp, words] of [["unresolved", "short if unpaid deposits are owed", "◆ UNRESOLVED", "unresolved"], ["in_flight", "covered, pending in flight", "◩ IN FLIGHT", "in flight"]])
      await is(d => { d.bridge.verdict = d.chains[0].verdict = verdict; d.chains[0].assets[0].status = status; d.bridge.chains_covered = 8; d.bridge["chains_" + verdict] = 1; }, stamp, words);
  });
  await check("BAL4", "the headline counts the chains by the stamp they show, on any mix of states", async want => {
    for (const reply of [file(), oldFile(), calm(), realChains(), calm(d => { d.chains[1].assets_within_dust = 1; d.chains[2].assets[0].within_dust = true; })]) {
      const h = (await open({ reply })).html(), n = w => stampWords(h).slice(1).filter(x => x.endsWith(" " + w)).length;
      const says = [["SHORT", "short"], ["UNRESOLVED", "unresolved"], ["NOT READ", "not read"], ["IN FLIGHT", "in flight"], ["BALANCED, TX FEES", "balanced with tx fees"], ["BALANCED", "balanced"]].filter(([w]) => n(w)).map(([w, s]) => `${n(w)} ${s}`).join(", ");
      want(stampWords(h).length === 10 && headline(h) === "9 chains: " + says, `${headline(h)} but the stamps say ${says}`);
    }
  });
  await check("BAL5", "no view says covered, dust or short, explained of a coin, in its text, titles or labels: also for a file in the old words, and an old reading, failed, loading or not drawn; only sentences of the file are printed as given, and the tile for coins below what is owed has its one note", async want => {
    const OLD = /covered|\bdust\b|short,? explained|short with|cause established|\bexpl\b|unexpl\b|shortfall/i;
    const own = (h, d) => { let t = h; for (const c of (d && d.chains) || []) if (c.verdict_line) t = t.split(c.verdict_line).join(""); return text(t.replace(/<(?:"[^"]*"|[^">])*>/g, m => m + [...m.matchAll(/(?:title|aria-label|data-label)="([^"]*)"/g)].map(x => ` ${x[1]} `).join(""))) + " " + [...t.matchAll(/(?:title|aria-label|data-label)="([^"]*)"/g)].map(x => x[1]).join(" "); };
    const kept = clone(HIST), TILE_NOTE = "Only coins below what is owed, by more than dust. No surplus is set against it."; // seen once, and only on the landing page
    for (const reply of [oldFile(), file(), calm()]) {
      const p = await open({ reply, history: kept }); let n = 0;
      const look = (h, what) => { n++; const m = own(h, reply).match(OLD); want(!m, `${what}: "${m && own(h, reply).slice(Math.max(0, m.index - 30), m.index + 30)}"`); };
      want(p.html().split(TILE_NOTE).length === 2, "the note on the tile for coins below what is owed"); look(p.html().replace(TILE_NOTE, ""), "landing"); for (const c of reply.chains) look(p.go(c.key), c.key); want(!OLD.test(p.live() + p.doc.title), "title " + p.live());
      p.go(""); p.now = NOW + 3600e3; look(p.clockOnly().replace(TILE_NOTE, ""), "old"); want(OLD_BANNER.test(p.html()), "not old"); look(p.go("alder"), "old chain"); p.go(""); p.now = NOW; look((await p.reload("down")).replace(TILE_NOTE, ""), "failed"); look(await p.reload(endless(clone(reply))), "cannot be used"); want(n === 14, "views " + n);
    }
    want(!OLD.test(own((await open({ reply: "down" })).html())) && !OLD.test(own((await open({ reply: "hang" })).html())), "no data");
    const p = await open(); p.box.encodeURIComponent = () => { throw new Error("broken"); }; p.inside.render(); want(!OLD.test(own(p.html())) && isError(p.html()), "not drawn");
    want(/All 4 assets covered\. 1 is short by dust\./.test((await open({ reply: oldFile() })).html()), "a sentence of the file was changed"); want(!/covered|dust|short with/i.test(SAMPLE.chains.map(c => c.verdict_line).join()), "the sample's own sentences");
  });
  await check("BAL6", "the history: a balanced reading below zero is said to be balanced, tx fees, in the read-out, the legend and the table, and an exact one balanced", async want => {
    const h = clone(HIST), t = h.reserves.runs; h.reserves.coins = [{ key: "birch:BIR", name: "BIR", chain: "birch", days: [], runs: [[t[0], "covered", "5", "5", "0"], [t[1], "covered", "4", "5", "-1"], [t[2], "short_explained", "3", "5", "-2"]] }]; h.reserves.days = [];
    const p = await open({ hash: "#birch", history: h }), x = p.html(), rows = (x.split('data-more="reserves"')[1] || "").split("</details>")[0];
    want(/≈ balanced, tx fees[^≈●]*≈ balanced, tx fees[^≈●]*● balanced</.test(rows), "table: " + text(rows).slice(0, 200)); want(/≈ BALANCED, TX FEES<\/span>.*● BALANCED<\/span>/.test(x) && !/△/.test(x), "legend");
    want(/difference -2\.0000, balanced, tx fees/.test(x), "read-out");
    // A day that ended at zero but was below zero in between.
    h.reserves.days = [["2026-12-18", "2026-12-18T23:00:00Z", 9]]; Object.assign(h.reserves.coins[0], { days: [["2026-12-18", "covered", "5", "5", "0", "-1", "2026-12-18T04:05:06Z", "covered"]], runs: [] });
    const day = ((await open({ hash: "#birch", history: h })).html().split('data-more="reserves"')[1] || "").split("</details>")[0]; want(count(day, /≈ (worst state of the day: )?balanced, tx fees/g) === 1 && !day.includes("●"), "a day below zero: " + text(day).slice(0, 300));
  });

  await check("F1", "the foot of the page says that the project is not part of the bridge, in the words of the README, and names the price source", async want => {
    const foot = text((HTML.match(/<div id="app"><\/div>\s*<footer class="page-foot[^>]*>([^]*?)<\/footer>/) || ["", ""])[1]);
    const own = "This project is not part of Rosen Bridge and is not endorsed by its team.", readme = path.join(__dirname, "..", "README.md");
    want(foot.includes(own) && fs.readFileSync(readme, "utf8").includes(own), "whose project it is: " + foot);
    want(foot.includes("Prices: DefiLlama, including CoinGecko data."), "price source: " + foot);
    want(!/\.page-foot[^{]*\{[^}]*(display:\s*none|visibility|position:)/.test(CSS), "the foot is hidden or lies over the page");
  });

  // The two bars of where the coins sit
  // The sample as it would be on a day without any price: no custody share, and nothing known to sit anywhere.
  const NO_PRICES = d => { d.chains.forEach(c => { c.custody_share = null; if (c.sitting) c.sitting = { value: { usd: "0.00", text: "$0.00", complete: false, assets_unpriced: c.assets.length }, by_chain: [] }; });
    Object.assign(d.bridge.sitting.value, { usd: "0.00", text: "$0.00", complete: false, assets_unpriced: 12 }); d.bridge.sitting.by_chain.forEach(x => { Object.assign(x, { value: { usd: "0.00", text: "$0.00" }, percent: "0.00", complete: false }); }); };
  await check("BAR1", "the second bar has one block under each custody segment, of the same width and in the same order, each cut by the file's percents with the figures in the hover text", async want => {
    for (const d of [file(), realChains(), file(x => { x.chains.reverse(); })]) {
      const b = bars((await open({ reply: d })).html()), own = [...d.chains].sort((a, z) => a.order - z.order).filter(c => c.custody_share && Number(c.custody_share.percent) > 0), name = k => d.chains.find(c => c.key === k).name;
      want(own.length === 7 && b.custody.length === 7 && b.blocks.length === 7, `segments ${b.custody.length}, blocks ${b.blocks.length}`);
      own.forEach((c, i) => { want(b.blocks[i].width === b.custody[i].width && Number(b.blocks[i].width) === Number(c.custody_share.percent), `${c.key} block ${b.blocks[i].width}`); want(b.custody[i].title.startsWith(c.name + ":"), c.key + " order");
        const say = c.sitting.by_chain.filter(x => Number(x.percent) > 0), got = b.blocks[i].slices.filter(s => !s.none); want(got.length === say.length, c.key + " slices " + got.length);
        say.forEach((x, n) => want(got[n] && Number(got[n].width) === Number(x.percent) && got[n].title === `${c.name} coins sitting on ${name(x.chain)}: ${x.value.text} (${x.percent}%)` && got[n].label === `${name(x.chain)} ${x.percent}%`, `${c.key} on ${x.chain}: ${JSON.stringify(got[n])}`)); });
    }
    // The page prints a figure as given and does no sum: figures that do not fit each other are printed all the same.
    const h = (await open({ reply: file(d => { Object.assign(d.chains[0].sitting.by_chain[0], { percent: "12.34", value: { usd: "1.00", text: "$9,876.54" } }); }) })).html(); want(bars(h).blocks[0].slices[0].title === "Alder coins sitting on Birch: $9,876.54 (12.34%)" && bars(h).blocks[0].slices[0].width === "12.34", "a figure was worked out on the page");
  });
  await check("BAR2", "each slice and each segment of what sits on a chain has the colour of the chain the coins sit on, by its key and not by order or by the custody chain", async want => {
    for (const turned of [false, true]) {
      const d = realChains(x => { if (turned) x.chains.forEach(c => { c.order = 10 - c.order; }); }), b = bars((await open({ reply: d })).html()); let n = 0;
      for (const s of [...b.blocks.flatMap(x => x.slices.filter(y => !y.none)), ...b.sitting]) { const k = (s.title.match(/[Ss]itting on N-([\w-]+):/) || [])[1]; n++; want(k && s.color === CHAIN_COLOURS[k], `${s.title}: ${s.color}`); }
      for (const [color, name] of b.legend) want(color === CHAIN_COLOURS[name.slice(2)], "legend " + name + " " + color); want(n > 9 && b.legend.length === 9, "seen " + n);
    }
    const q = realChains(x => { x.chains[0].sitting.by_chain[0].chain = "bitcoin"; x.chains[0].sitting.by_chain[1].chain = "bitcoin-runes"; }), two = bars((await open({ reply: q })).html()).blocks[0].slices; want(two.length === 3 && two[0].color === CHAIN_COLOURS.bitcoin && two[1].color === CHAIN_COLOURS["bitcoin-runes"] && /N-bitcoin:/.test(two[0].title) && /N-bitcoin-runes:/.test(two[1].title), "the slices of the two Bitcoin chains are not two");
    // Juniper has no custody segment. Coins that sit on it still carry its name and colour.
    const p = await open({ reply: file(x => { x.chains[0].sitting.by_chain[0].chain = "juniper"; }) }), s = bars(p.html()).blocks[0].slices[0]; want(/sitting on Juniper:/.test(s.title) && s.color === p.inside.ORDER_PALETTE[7], "a chain outside the custody bar: " + s.title + " " + s.color);
  });
  await check("BAR3", "the third bar follows the bridge's own percents, and its legend names every chain in page order: those known to have nothing on them together in one last entry without a percent, the others with not known where something may be missing and less than 0.01% for a little", async want => {
    for (const d of [file(), realChains()]) { const b = bars((await open({ reply: d })).html()), by = d.bridge.sitting.by_chain, name = k => d.chains.find(c => c.key === k).name;
      want(b.legend.map(x => x[1]).join() === by.map(x => name(x.chain)).join() && b.legend.map(x => x[2]).join() === "26.60%,49.58%,15.20%,less than 0.01%,not known,8.62%,not known,not known,not known", "legend " + b.legend); want(d.chains[7].read_error && b.legend[7][2] === "not known", "the chain that was not read");
      want(b.sitting.map(s => s.title).join() === by.filter(x => Number(x.percent) > 0).map(x => `Sitting on ${name(x.chain)}: ${x.value.text} (${x.percent}%)`).join() && b.sitting.every((s, i) => Number(s.width) === Number(by.filter(x => Number(x.percent) > 0)[i].percent)), "segments " + b.sitting.map(s => s.title)); }
    const gone = bars((await open({ reply: file(d => { d.bridge.sitting.by_chain = d.bridge.sitting.by_chain.filter(x => x.chain !== "elm"); }) })).html()).legend; want(gone.length === 9 && gone[4][1] === "Elm" && gone[4][2] === "—", "a chain the file leaves out: " + gone[4]);
    const none = bars((await open({ reply: file(d => { d.bridge.sitting = null; }) })).html()); want(none.sitting.length === 1 && none.sitting[0].unread && none.sitting[0].title === "not read" && none.legend.every(x => x[2] === "—"), "null");
    const failed = (await open({ reply: file(d => { d.bridge.sitting = null; d.chains.forEach(c => { c.sitting = null; }); }) })).html(), all = sitTable(failed).rows; want(all.length === 10 && all[9].slice(1).every(x => x[1] === "not read") && !/\$0\.00|0\.0+%|none|No wrapped coins on/.test(text(failed.slice(failed.indexOf(">What sits on each chain<")))) && bars(failed).blocks.every(b => b.slices[0].unread), "no chain read, and a zero is shown");
    const zero = bars((await open({ reply: file(d => { d.bridge.sitting.value = { usd: "0.00", text: "$0.00", complete: true, assets_unpriced: 0 }; d.bridge.sitting.by_chain.forEach(x => { x.value = { usd: "0.00", text: "$0.00" }; x.percent = "0.00"; x.complete = true; }); }) })).html()); want(zero.sitting.length === 1 && zero.sitting[0].title === "nothing issued" && zero.legend.length === 0, "all zero");
    // Only the flag of the chain itself decides, and only when it is true. A file from before the flag has none.
    const flags = async f => bars((await open({ reply: file(d => { d.bridge.sitting.by_chain.forEach(f); }) })).html()).legend.map(x => x[2]);
    const one = await flags(x => { x.complete = x.chain !== "juniper"; }); want(one.join() === "26.60%,49.58%,15.20%,less than 0.01%,8.62%,not known", "one chain not read: " + one);
    for (const v of [undefined, null, "true", 1]) { const got = await flags(x => { if (v === undefined) delete x.complete; else x.complete = v; }); want(!got.includes("0.0%") && !got.includes("0.00%") && got.length === 9 && got.filter(x => x === "not known").length === 4, `the flag ${v}: ${got}`); }
    const noPrices = (await open({ reply: file(NO_PRICES) })).html(), empty = bars(noPrices); want(empty.legend.length === 9 && empty.legend.every(x => x[2] === "not known") && empty.sitting[0].title === "wrapped coins without a price (12 assets)" && !/0\.0+%|No wrapped coins on/.test(text(noPrices.slice(noPrices.indexOf(">What sits on each chain<")))), "no prices: " + empty.legend);
  });
  await check("BAR4", "the table behind its closed toggle has a row for each chain and one for all, and every figure in it is the file's; it stays open over a reload", async want => {
    const p = await open(), t = sitTable(p.html()), cols = ["alder", "birch", "cedar", "dogwood", "fir"], name = k => SAMPLE.chains.find(c => c.key === k).name;
    want(isOpen(p.html(), "sitting") === false, "not closed at first"); want(t.head.join() === ["Coins of", ...cols.map(k => "on " + name(k)), "In all"].join(), "columns " + t.head);
    want(t.rows.length === 10 && t.rows.map(r => r[0][1]).join() === [...NAMES, "All chains"].join() && t.rows.every(r => r.map(x => x[0]).join() === t.head.join()), "rows " + t.rows.map(r => r[0][1]));
    [...SAMPLE.chains, SAMPLE.bridge].forEach((c, i) => { const r = t.rows[i].slice(1).map(x => x[1]), s = c.sitting; if (!s) return want(r.every(x => x === "not read"), "null row " + r);
      cols.forEach((k, n) => { const x = s.by_chain.find(y => y.chain === k); want(r[n] === (x ? x.value.text : s.value.complete ? "none" : "—"), `row ${i} on ${k}: ${r[n]}`); });
      const v = s.value; want(r[cols.length] === (v.complete ? v.text : `at least ${v.text} (${v.assets_unpriced} unpriced)`), `row ${i} in all: ${r[cols.length]}`); });
    turn(p, "sitting", true); want(isOpen(await p.reload(), "sitting") === true && isOpen(p.html(), "alarms") === false, "closed by a reload, or another toggle opened"); turn(p, "sitting", false); want(isOpen(await p.reload(), "sitting") === false, "opened again");
  });
  await check("BAR5", "a chain not read has a dashed block that says not read, a chain with nothing issued an empty block that says so, and neither has a figure or a chain colour", async want => {
    const at = async v => { const h = (await open({ reply: file(d => { if (v === undefined) delete d.chains[3].sitting; else d.chains[3].sitting = v; }) })).html(); return { block: bars(h).blocks[3], row: sitTable(h).rows[3], h }; }, zero = { usd: "0.00", text: "$0.00", complete: true, assets_unpriced: 0 };
    for (const v of [null, undefined, 5, "x", [], {}, { value: zero }, { value: null, by_chain: [] }, { value: { ...zero, usd: "5.00", text: "$5.00" }, by_chain: [] }, { value: zero, by_chain: [null] }, { value: zero, by_chain: [{ chain: "alder", value: null, percent: "100.00" }] }, { value: zero, by_chain: [{ chain: "alder", value: { text: "$1.00" }, percent: "9;x" }] }]) {
      const { block, row, h } = await at(v), s = block.slices; want(s.length === 1 && s[0].none && s[0].unread && s[0].title === "Dogwood coins: not read" && s[0].label === "not read" && block.width === "17.86", JSON.stringify(v) + ": " + JSON.stringify(s)); want(row.slice(1).every(x => x[1] === "not read") && !BAD_WORD.test(text(h)), "row " + row); }
    const n = (await at({ value: zero, by_chain: [] })).block.slices; want(n.length === 1 && n[0].none && !n[0].unread && n[0].title === "Dogwood coins: nothing issued", JSON.stringify(n));
    const u = (await at({ value: { ...zero, complete: false, assets_unpriced: 2 }, by_chain: [] })).block.slices; want(u.length === 1 && !u[0].unread && u[0].title === "Dogwood coins: wrapped coins without a price (2 assets)", JSON.stringify(u));
    const part = (await at({ value: { ...zero, complete: false }, by_chain: [] })).block.slices; want(part.length === 1 && part[0].title === "Dogwood coins: not read in full", "a zero that is not complete is taken for nothing issued: " + JSON.stringify(part));
    const tiny = await at({ value: { usd: "50.00", text: "$50.00", complete: true, assets_unpriced: 0 }, by_chain: [{ chain: "alder", value: { usd: "50.00", text: "$50.00" }, percent: "100.00" }, { chain: "birch", value: { usd: "0.00", text: "less than $0.01" }, percent: "0.00" }] }); want(tiny.block.slices.length === 1 && !tiny.block.slices[0].none && tiny.row[2][1] === "less than $0.01" && tiny.row[3][1] === "none", "below one cent: " + JSON.stringify(tiny.row));
    want(bars((await open()).html()).blocks[6].slices[0].title === "Black Walnut coins: nothing issued", "the sample's own"); want(/\.bar-none\.unread \{ border: 2px dashed var\(--c-not-read\); \}/.test(CSS), "not dashed");
  });
  await check("BAR6", "a file from before these figures draws neither bar, nor their table, and is otherwise the same page with the legend under the custody bar", async want => {
    const old = d => { delete d.bridge.sitting; d.chains.forEach(c => { delete c.sitting; }); }, h = (await open({ reply: file(old) })).html(), b = bars(h), now = (await open()).html();
    want(b.custody.length === 7 && b.blocks.length === 0 && b.sitting === null && !/bar-sit|bar-block|bar-none|sit-more|"sitting"|Where each|today's prices\. Wrapped/.test(h), "something of the new bars is drawn"); want(/<div class="block-label sans">Held in custody, by chain<\/div>\s*<div class="bar-row">[^]*?<\/span><\/div><\/div><div class="bar-legend sans">/.test(h), "the custody bar and its legend");
    const cut = x => x.split('<div class="block-pair">')[0]; want(cut(h) === cut(now) && cut(h).length > 5000, "the page above the bars changed"); const end = x => x.slice(x.lastIndexOf("</main>") - 40); want(end(h) !== "" && count(h, /class="leg-item"/g) === 8, "legend");
  });
  await check("BAR7", "markup, styles and built-in words as chain keys, names, amounts and percents of these figures stay text and never set a colour or a width", async want => {
    const evil = `"><img src=x onerror='alert(1)'>;color:red`;
    for (const bad of [evil, "constructor", "__proto__", "\u202eabc"]) for (const where of ["chain", "bridge", "name", "text", "percent"]) {
      const p = await open({ reply: file(d => { const x = [d.chains[0].sitting.by_chain[0], d.bridge.sitting.by_chain[1]]; if (where === "chain") x[0].chain = bad; if (where === "bridge") x[1].chain = bad; if (where === "name") d.chains.forEach(c => { c.name = bad; }); if (where === "text") x.forEach(y => { y.value.text = bad; }); if (where === "percent") x.forEach(y => { y.percent = bad; }); }) }), h = p.html(), at = where + " " + bad;
      want(cards(h) === 9 && !/<img|onerror='|\u202e/.test(h), at + ": markup got in"); for (const m of h.matchAll(/style="([^"]*)"/g)) want(!/red|img|function|object/.test(m[1]), at + ": style " + m[1]);
      for (const m of h.matchAll(/<(\w+)((?:\s+[\w-]+="[^"]*")*)\s*\/?>/g)) want(!/\son\w+=/.test(m[2].replace(/"[^"]*"/g, '""')), at + ": handler"); want(!BAD_WORD.test(text(h)), at + ": bad word"); want(count(h, /<\w/g) === count(h, /<\w+(?:\s+[\w-]+="[^"]*")*\s*\/?>/g), at + ": a broken tag");
      if (where === "chain") { const s = bars(h).blocks[0].slices[0]; want(s.color === (SCRIPT.match(/const NO_COLOR = "(#\w{6})";/) || [])[1] && !s.none, at + ": " + JSON.stringify(s)); want(bars(h).legend.length === 10, at + ": not in the legend"); }
      if (where === "percent") want(bars(h).blocks[0].slices[0].unread && bars(h).sitting[0].unread, at + ": drawn");
    }
  });
  await check("BAR8", "on a reading that cannot be used all three bars, their legend, their table and their titles are gone; after a failed load and on an old reading they are all there", async want => {
    { const p = await open(), b = bars(p.html()), t = sitTable(p.html()); p.now = NOW + 3600e3; const h = await p.reload(); want(OLD_BANNER.test(h) && b.custody.length === 7 && JSON.stringify(bars(h)) === JSON.stringify(b) && JSON.stringify(sitTable(h)) === JSON.stringify(t) && text(h).includes("In dollars at that day's prices."), "old: a bar changed"); }
    { const p = await open(), was = p.html(); turn(p, "sitting", true); for (const how of NO_FILE) { const h = await failTo(p, how); want(JSON.stringify(bars(h)) === JSON.stringify(bars(was)) && JSON.stringify(sitTable(h)) === JSON.stringify(sitTable(was)) && bars(h).custody.length === 7, how + ": a bar changed"); }
      const h = await p.reload(endless(file())); want(!/bar-row|bar-seg|bar-block|bar-none|leg-item|"sitting"|custody/i.test(h) && !leftOf(h), "cannot be used: " + leftOf(h)); }
  });
  await check("BAR9", "the bars' styles: a block has the padding and border of the segment above it, a label of its table on a phone has room for a chain's name, the ground between blocks is light in light and dark, print and high contrast mode keep the colours, the custody legend stands above its bar, each bar has its title and the table its own, and the line under them says what is left out", async want => {
    const rule = s => { const i = CSS.indexOf("\n  " + s + " {"); return i < 0 ? "" : CSS.slice(i, CSS.indexOf("}", i)); }, seg = rule(".bar-seg"), block = rule(".bar-block");
    want(/padding: 0 4px;/.test(seg) && /padding: 0 4px;/.test(block) && /border-right: 1px solid /.test(seg) && /border-right: 1px solid transparent;/.test(block) && /overflow: hidden;/.test(block), "padding or border"); want(/\.sit-more table\.stack td \{ padding-left: 150px; \}\s*\.sit-more table\.stack td::before \{ width: 144px; text-align: left;/.test(CSS), "labels on a phone"); want(/\.bar-seg:last-child \{ border-right: none; \}/.test(CSS) && /\.bar-block:last-child \{ border-right: none; \}/.test(CSS), "last one");
    want(/background: #fffdf8;/.test(rule(".bar-sit")) && /inset: 0 2px 0 0;/.test(rule(".bar-fill")), "gap"); want(/\.bar-row, \.leg-swatch \{ forced-color-adjust: none; \}/.test(CSS), "high contrast"); want(/@media print \{[^]*\.bar-sit, \.bar-fill, \.bar-none \{ -webkit-print-color-adjust: exact; print-color-adjust: exact; \}/.test(CSS), "print");
    want(/display: flex;/.test(rule(".bar-fill")) && /\{ padding: 0; min-width: min\(3px, 25%\); $/.test(rule(".bar-fill > .bar-seg")), "slices: " + rule(".bar-fill") + rule(".bar-fill > .bar-seg"));
    for (const m of CSS.replace(/\/\*[^]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)) if (m[1].split(",").some(x => /\.(bar-sit|sit-more)$/.test(x.trim()))) want(!/display:\s*none/.test(m[2]), "hidden: " + m[0].trim());
    const drawn = (await open()).html(), pair = drawn.slice(drawn.indexOf(">Held in custody, by chain<")), at = ['<div class="bar-legend sans">', '<div class="bar-row">', ">Where each chain's coins sit now<", '<div class="bar-row bar-sit">', ">What sits on each chain<", '<div class="sit-more sans">'].map(x => pair.indexOf(x)); want(at.every((x, i) => x > (i ? at[i - 1] : 0)), "legend, bars and table in order: " + at);
    want([...drawn.matchAll(/<div class="block-label sans"[^>]*>([^<]*)<\/div>\s*(?=<div class="bar-)/g)].map(m => m[1]).join("|") === "Held in custody, by chain|Where each chain's coins sit now|What sits on each chain", "titles of the bars"); want(drawn.includes('<summary data-summary="sitting">Where the coins sit, as a table</summary>'), "title of the table");
    const say = async f => text((await open({ reply: file(f) })).html()); want((await say()).includes("In dollars at today's prices. Each dollar figure is at least that much. The percents are of the coins that were read and have a price. Wrapped coins without a price are left out: 5 assets. Coins of a chain that was not read are left out. The blocks of the second bar line up with the bar above it."), "line"); want((await say(d => { d.bridge.sitting.value.assets_unpriced = 1; })).includes("left out: 1 asset."), "one"); want(!/left out:? ?\d* ?asset|Wrapped coins without/.test(await say(d => { d.bridge.sitting.value.assets_unpriced = 0; })), "none left out");
    // The words that nothing sits on a chain need a complete reading.
    const whole = d => { d.chains[7].assets.forEach(a => { a.status = "covered"; }); d.chains[7].sitting = { value: { usd: "0.00", text: "$0.00", complete: true, assets_unpriced: 0 }, by_chain: [] }; [d.bridge, ...d.chains].forEach(x => Object.assign(x.sitting.value, { complete: true, assets_unpriced: 0 })); }, full = await say(whole), partly = await say(d => { whole(d); d.bridge.sitting.value.complete = false; });
    want(/today's prices\. The blocks/.test(full) && full.includes("A chain with no coins on it has no column."), "complete"); for (const t of [await say(), partly]) want(/Each dollar figure is at least that much\. The percents are of the coins that (were read and )?have a price\./.test(t) && !/Each figure|no coins on it|nothing sits/i.test(t) && t.includes("A chain with no priced coins on it has no column."), "not complete, and the page says nothing is there");
    // Chains and coins that were not read, and a day without the second bar.
    const read = d => { d.chains[7].assets.forEach(a => { a.status = "covered"; }); d.chains[7].sitting = { value: { usd: "0.00", text: "$0.00", complete: true, assets_unpriced: 0 }, by_chain: [] }; };
    want((await say(read)).includes("The percents are of the coins that have a price. Wrapped coins without a price are left out: 5 assets. The blocks"), "all read, some without a price");
    const some = await say(d => { read(d); d.chains[0].assets[1].status = "not read"; }); want(some.includes("The percents are of the coins that were read and have a price.") && some.includes("5 assets. Assets that were not read are left out. The blocks"), "a coin that was not read on a chain that was"); want(![await say(), await say(read), full].some(t => t.includes("Assets that were not read")), "assets not read, and all were");
    const lines = "The blocks of the second bar line up with the bar above it.", bare = await say(NO_PRICES); want(full.includes(lines) && !bare.includes(lines) && !/Where each chain's coins sit now/.test(bare) && /What sits on each chain/.test(bare), "a second bar is described that is not there"); want(!(await say(d => { d.chains.forEach(c => { if (c.custody_share) c.custody_share.percent = "0.00"; }); })).includes(lines), "shares of zero");
  });

  // Zeros, and the link to a coin's T-chart
  const ZEROS = ["0", "0.0", "0.00", "0.000000", "0.000000000000000000", "-0.000", "\u22120.00", "+0.0", "0,000.00", ".00", " 0.00 ", 0], NOT_ZERO = ["0.000001", "-0.010", "0.10", "0.000000000000000001", "10", "100.00", "1,000.000", "-4,200.000000", "0.00000000000000000000000000000000000000000001"];
  // Birch with one text for every amount of a coin, beside dollars, percents and counts of zero and sentences with a zero in them.
  const SAID = "Off by 0.000000 PEB, or 0.00.", amounts = v => file(d => {
    const c = d.chains[1], one = () => ({ text: v }), usd = () => ({ usd: "0.00", text: "$0.00", complete: true, assets_unpriced: 0 });
    c.custody_coin = { name: "BIR", text: v }; c.verdict_line = c.card_line = SAID; c.custody_value = usd(); c.traffic.value_completed = usd(); c.traffic.deposits.count = 0; c.rewards = { token: "REWARD", watchers: one(), guards: one(), watchers_percent: "0.00", guards_percent: "100.00" };
    d.alarms[0].text = d.alarms[0].plain = SAID;
    c.assets.forEach(a => Object.assign(a, { custody: one(), balance: one(), circulating: { total: one(), by_chain: [{ chain: "alder", amount: one(), percent: "100.00" }, { chain: "cedar", amount: one(), percent: "0.00" }] }, custody_value: usd() }));
    Object.assign(c.assets[1], { pending: { count: 2, amount: one() }, balance_if_owed: one(), price: { text: "$0.00" }, cause: { established: false, text: SAID } });
  });
  await check("Z1", "every amount of a coin that is zero reads 0.0 in each place it is printed, whatever zero the file gives; any other amount of a file without short figures keeps every digit; dollars, counts and sentences stay as they are, and a percent of zero is 0.0% of nothing and less than 0.01% of a little", async want => {
    const { coinText } = (await open()).inside; for (const v of ["$0.00", "-$0.00", "0.00%", "0 transfers", "0.00 ERG", "0.0.0", "0x0", "", "-", ".", "1.0", "0.01", null, undefined]) want(coinText(v) === v, "changed: " + v);
    for (const [list, show] of [[ZEROS, () => "0.0"], [NOT_ZERO, v => v]]) for (const v of list) {
      const p = await open({ reply: amounts(v) }), front = card(p.html(), "Birch"), h = p.go("birch"), b = block(h, "Pebble"), row = (h.match(/<tr><td><div class="coin-name"><strong>Thistle<\/strong>[^]*?<\/tr>/) || [""])[0], x = show(v), t = text(h);
      const line = name => text((b.match(new RegExp(`<td>${name}[^]*?</td><td class="num">([^]*?)</td>`)) || ["", "MISSING"])[1]), cells = [...row.matchAll(/<td class="num">([^]*?)<\/td>/g)].map(m => text(m[1]));
      const places = { "card, custody": (front.match(/Custody: <strong class="mono">(.*?) BIR</) || [])[1], "head of the chain page, custody": (h.slice(h.indexOf("l2-head")).match(/Custody: <strong class="mono">(.*?) BIR</) || [])[1],
        "block, held": line("Held in custody"), "block, owed": line("Owed \\(circulating total\\)"), "block, in flight": line("In flight"), "block, difference": line("held less owed less in flight"), "block, if owed": line("Balance if unpaid deposits are owed"),
        "custody bar": (b.match(/<span><bdi>([^<]*)<\/bdi> <bdi>Pebble<\/bdi><\/span>/) || [])[1], "destination, hover text": (b.match(/title="Alder: ([^"]*)"/) || [])[1],
        "destination, legend": (b.match(/<bdi>Alder<\/bdi>:<\/span> <span class="mono">([^<]*)<\/span> \(100\.00%\)/) || [])[1], "second destination, legend": (b.match(/<bdi>Cedar<\/bdi>:<\/span> <span class="mono">([^<]*)<\/span> \((?:0\.0|less than 0\.01)%\)/) || [])[1],
        "table, held": cells[0], "table, owed": cells[1], "table, difference": cells[2], "rewards of watchers": (h.match(/Watchers: <strong class="mono">([^<]*)</) || [])[1], "rewards of guards": (h.match(/Guards: <strong class="mono">([^<]*)</) || [])[1] };
      for (const [k, got] of Object.entries(places)) want(got === x, `${k}: "${got}" for ${JSON.stringify(v)}`);
      want(cells[3] === "$0.00" && b.includes("($0.00)") && /worth <span class="mono">\$0\.00</.test(h) && /Completed Value \$0\.00 /.test(t), "a dollar value changed"); want(t.includes(`Watchers ${x === "0.0" ? "0.0%" : "less than 0.01%"} / Guards 100.00%`) && b.includes(x === "0.0" ? "(0.0%)" : "(less than 0.01%)"), "a percent, of nothing or of a little"); want(/Deposits \/ Withdrawals 0 \/ \d/.test(t) && /In flight \(2\)/.test(text(b)), "a count changed");
      want(h.split(`<bdi>${SAID}</bdi>`).length === 5 && front.includes(SAID), "a sentence of the file changed: " + h.split(`<bdi>${SAID}</bdi>`).length);
    }
    // The share of the rewards. Its amount can name its tokens and be a sum.
    for (const [amount, percent, says] of [["0.001 RSN", "0.000", "less than 0.001%"], ["at least 0.000 RSN + 0.004 eRSN", "0.000", "less than 0.001%"], ["0.001 RSN", "0.00", "less than 0.01%"], ["0.000 RSN", "0.000", "0.0%"], ["0.000 RSN + 0.000 T2", "0.000", "0.0%"], ["0", "0.000", "0.0%"], [null, "0.000", "—"], ["", "0.000", "—"], ["0.001 RSN", null, "—"], ["5 RSN", "0.001", "0.001%"]]) {
      const got = (text((await open({ hash: "#birch", reply: file(d => { Object.assign(d.chains[1].rewards, { watchers: { text: amount }, watchers_percent: percent, guards_percent: "100.000" }); }) })).html()).match(/— Watchers (.*?) \/ Guards 100\.000%/) || ["", "MISSING"])[1]; want(got === says, `rewards of ${amount}, ${percent}: ${got}`); }
    const gone = text((await open({ hash: "#birch", reply: file(d => { Object.assign(d.chains[1].rewards, { watchers: null, watchers_percent: "0.000" }); }) })).html()); want(gone.includes("Watchers — / Guards "), "a missing amount");
  });
  await check("Z2", "the history: a zero amount of a coin reads 0.0 in the read-outs, the table of readings and the table by coin; any other is short, and never reads as zero; counts and dollars of zero stay", async want => {
    for (const v of ["0", "0.0", "0.000", "0.000000000000000000", "-0.00", "0.000010", "-0.50"]) {
      const x = { "0.000010": "<0.0001", "-0.50": "-0.5000" }[v] || "0.0", p = await open({ hash: "#birch", history: past(d => { const c = d.reserves.coins[1]; c.runs[2] = ["2026-12-24T12:00:00Z", "short", v, v, v]; c.days[0] = ["2026-12-18", "covered", v, v, v, v, "2026-12-18T04:05:06Z", "short"]; for (const r of d.traffic.rows) { r[5] = v.replace("-", ""); r[9] = r[9] === null ? null : 0; } }) }), h = p.html(), t = text(h).replace(/&lt;/g, "<"), read = (...a) => press(p, ...a).replace(/&lt;/g, "<"), line = id => says(p, id).replace(/&lt;/g, "<");
      want(line("held") === `2026-12-24 12:00 UTC: held ${x}, owed ${x}`, line("held")); want(line("difference").startsWith(`2026-12-24 12:00 UTC: difference ${x}, `), line("difference")); const day = read("difference", "Home"); want(day.startsWith(`2026-12-18, last reading: difference ${x}, lowest ${x} at `), day);
      want(t.includes(`2026-12-24 12:00 UTC ${x} ${x} ${x} ${x} `), "table of readings for " + v); if (x !== "0.0") continue;
      want(/ Moss 0 — — 3 0\.0 \$0\.00 /.test(t) && / Pebble 3 0\.0 no price 0 — — /.test(t), "by coin: " + (t.match(/By coin.{0,160}/) || [])[0]);
    }
  });
  await check("TC1", "a coin's cause text has a link to its T-chart behind it, in a new tab that is told nothing and named for the coin, only for a path of the one accepted form; any other value draws no link and changes nothing", async want => {
    const REPO = "https://github.com/cannonQ/rosen-reserve-monitor/blob/main/", cause = h => (h.match(/<div class="cause-box sans">[^]*?<\/div>/) || [""])[0], said = SAMPLE.chains[3].assets[0].cause.text;
    const page = async (put, more) => (await open({ hash: "#dogwood", reply: file(d => { const a = d.chains[3].assets[0]; put(a.cause); if (more) more(a); }) })).html();
    for (const path of ["reference/erg-tchart.md", "reference/dogwood-tchart.md", "reference/a-1-b-tchart.md"]) { const h = await page(c => { c.chart = path; }), l = links(h);
      want(l.length === 1 && l[0].url === REPO + path && l[0].words === "T-chart" && links(cause(h)).length === 1, path + ": " + JSON.stringify(l)); want(/ target="_blank"/.test(l[0].attrs) && / rel="noopener noreferrer"/.test(l[0].attrs) && / aria-label="T-chart of DGW"/.test(l[0].attrs) && !/tabindex|title=/.test(l[0].attrs), "attributes " + l[0].attrs);
      want(cause(h).includes(`<bdi>${said}</bdi> <a href=`), "the cause text, or the link's place"); }
    const bare = await page(c => { delete c.chart; }); want(!links(bare).length && cause(bare).endsWith(`<bdi>${said}</bdi></div>`), "a file without the field");
    for (const bad of [null, "", "https://evil.example/x-tchart.md", "//evil.example/x-tchart.md", "javascript:alert(1)", "reference/../x-tchart.md", "reference/a/../x-tchart.md", "Reference/ERG-tchart.md", "reference/ERG-tchart.md", "evidence/erg-tchart.md", "/reference/erg-tchart.md", "x/reference/erg-tchart.md", " reference/erg-tchart.md", "reference/erg-tchart.md\n", "reference/erg-tchart.md#x", "reference/erg-tchart.md?x", "reference/erg-tchart.mdx", "reference/erg-tchartxmd", "reference/-tchart", "reference/erg.md", "reference/erg-tchart.md\nreference/erg-tchart.md", 5, 0, true, {}, { path: "reference/erg-tchart.md" }, [], ["reference/erg-tchart.md"]])
      want(await page(c => { c.chart = bad; }) === bare, "drawn or changed for " + JSON.stringify(bad));
    for (const words of [REPO + "reference/erg-tchart.md", "reference/erg-tchart.md"]) { const h = await page(c => { c.text = words; c.chart = null; }); want(!links(h).length && cause(h).includes(`<bdi>${words}</bdi></div>`), "a cause text was made a link"); const g = await page(c => { c.text = words; c.chart = "reference/moss-tchart.md"; }); want(links(g).length === 1 && links(g)[0].url === REPO + "reference/moss-tchart.md", "the address is not from the path"); }
    const odd = await page(() => {}, a => { a.name = `"><b x="`; }); want(links(odd).length === 1 && odd.includes('aria-label="T-chart of &quot;&gt;&lt;b x=&quot;"'), "a coin's name in the link's name");
    want(!links(await page(() => {}, a => { a.cause.text = null; })).length, "a link without a cause text"); want(/\.cause-box a:focus-visible \{ outline: 3px solid/.test(CSS), "no focus style");
    const p = await open(); want(!links(p.html()).length, "a link on the landing page"); for (const c of SAMPLE.chains) want(links(p.go(c.key)).filter(l => l.words === "T-chart").length === (c.key === "dogwood" ? 1 : 0), "sample, " + c.key); p.go("dogwood"); want(!links(await p.reload(endless(file()))).length, "a link without a reading");
  });

  // What a reader asked for after looking at the page on a phone, 2026-12-27
  await check("P1", "a card prints the file's line for cards, of at most 66 characters, and the chain's own page the whole line; an empty one leaves a balanced card without a foot; without a usable one the card has the whole line; it is text, the same on an old reading, and gone without a usable one", async want => {
    const LINE = "Short 4,200.0 Pebble. 1 more, see the page.", whole = SAMPLE.chains[1].verdict_line, on = async v => foot((await open({ reply: file(d => { d.chains[1].card_line = v; }) })).html(), "Birch");
    const p = await open({ reply: file(d => { d.chains[1].card_line = LINE; }) }); want(foot(p.html(), "Birch") === LINE, "card: " + foot(p.html(), "Birch")); want(text(p.go("birch")).includes(whole), "the chain's own page is cut short");
    for (const v of ["Short " + "x".repeat(60), "Short " + "\u{1F600}".repeat(60), "Short: 1 asset. See the page."]) want(await on(v) === v, "not shown: " + v);
    for (const v of [undefined, null, 5, true, {}, ["x"], "Short " + "x".repeat(61), whole + " More.", "", "  ", "Balanced.", "Balanced today. Short 1.0 A.", "Not read.", "Something else."]) { const got = await on(v); want(got === whole, JSON.stringify(v) + ": " + got); }
    want(card((await open({ reply: file(d => { d.chains[1].card_line = "Short 9.0 A\u2022B."; }) })).html(), "Birch").includes("A\u2022<wbr>B."), "a long name cannot break");
    // each verdict has its own start, and only a balanced one may have no text
    for (const [i, good, bad] of [[4, ["Short 3.0 E if event 7 is owed.", "Balanced today. Short 3.0 E if event 7 is owed."], ["", " ", "Balanced.", "Balanced today.", "Not read: E."]], [7, ["Not read: JUN.", "Not read. This chain could not be checked."], ["", "Balanced.", "Short 1.0 JUN."]], [0, ["", "Not checked: 48.5 ADA lower, may be a payout."], []], [2, ["", "Not checked: 1 asset. See the page."], []], [3, [""], []]])
      for (const v of [...good, ...bad]) { const c = SAMPLE.chains[i], got = foot((await open({ reply: file(d => { d.chains[i].card_line = v; }) })).html(), c.name); want(got === (good.includes(v) ? v || null : c.verdict_line), `${c.key} ${JSON.stringify(v)}: ${got}`); }
    const evil = (await open({ reply: file(d => { d.chains[1].card_line = `Short <img src=x onerror='alert(1)'>`; }) })).html(); want(!/<img/.test(evil) && card(evil, "Birch").includes("&lt;img"), "markup got in");
    p.go(""); p.now = NOW + 3600e3; const o = p.clockOnly(); want(OLD_BANNER.test(o) && foot(o, "Birch") === LINE && foot(o, "Alder") === null, "old: " + foot(o, "Birch")); want(foot(await p.reload("down"), "Birch") === LINE, "failed"); want(foot(await p.reload(endless(file())), "Birch") === null && !p.html().includes("card-foot"), "gone");
    const own = (await open({ search: "?preview", reply: "404" })).html(); want(foot(own, "Birch") === "Short 4,200.0 Pebble. Cause not established." && foot(own, "Alder") === null, "the built-in sample: " + foot(own, "Birch"));
  });
  await check("P1b", "a balanced card, of whatever kind, has no foot, so no text, line or gap for one; the way in stands in the head of the card, inside its one link", async want => {
    const h = (await open()).html(); let n = 0;
    for (const c of SAMPLE.chains) { const k = card(h, c.name), balanced = /≈ BALANCED|● BALANCED|◩ IN FLIGHT/.test(text(k)); n += balanced; want(balanced === !k.includes("card-foot"), c.key + ": " + text(k)); if (balanced) want(/<\/div>\s*$/.test(k) && !/Balanced/.test(text(k)), c.key + " words"); want(/<div class="card-top">[^]*<span class="card-open sans">Open →<\/span>\s*<\/div>/.test(k) && !/<a\b/.test(k), c.key + " way in"); }
    want(n === 6, "balanced cards: " + n); want(!/line-clamp|text-overflow/.test(CSS) && /\.card-foot \{[^}]*font-size: 12px/.test(CSS), "text hidden or made small");
  });
  await check("A1", "no page shows an amount of a coin with more than four decimals, and every short figure has the exact one as its title: landing page and all chain pages, history open, each coin chosen", async want => {
    let hist = 0; for (const how of [{}, { history: past() }]) { const p = await open(how); want(!longFigures(p.html()).length, "landing: " + longFigures(p.html()));
      for (const c of SAMPLE.chains) { const h = p.go(c.key); want(!longFigures(h).length, c.key + ": " + longFigures(h)); for (const [, k] of h.matchAll(/<option value="([^"]*:[^"]*)"/g)) { hist++; const g = choose(p, "data-coin", k) || p.html(); want(!longFigures(p.html()).length, k + ": " + longFigures(p.html())); } } }
    want(hist > 1, "no coin of the history was chosen"); want(longFigures("held 5.123456 (0.12345)").length === 2 && !longFigures(`<td>$0.1548753</td> 2026-12-24 1,234.5678 <div class="full-text">0.123456</div>`).length, "the pattern itself");
    const old = file(d => { delete d.chains[0].assets[0].custody.short; }), q = await open({ hash: "#alder", reply: old }); want(longFigures(q.html()).length > 0, "a long figure is not seen");
  });
  await check("A1b", "each short figure has the exact one as its title: custody on a card, on the head of a page and in its bar, the coins on each destination, both rewards, and the table of readings; the rewards are short too", async want => {
    const p = await open(), front = p.html(), cell = (x, name = "") => `<strong class="mono" title="${x.text}">${x.short}${name}</strong>`; let n = 0;
    for (const c of SAMPLE.chains) {
      const h = p.go(c.key), coin = c.custody_coin; if (coin) { want(card(front, c.name).includes(`Custody: ${cell(coin, " " + coin.name)}`), c.key + ": card"); want(h.slice(0, h.indexOf('class="asset-block')).includes(cell(coin, " " + coin.name)), c.key + ": head of the page"); }
      for (const who of ["watchers", "guards"]) want(/^[\d,]+\.\d$/.test(c.rewards[who].short) && h.includes(`${who === "watchers" ? "Watchers" : "Guards"}: ${cell(c.rewards[who])}`), `${c.key}: ${who}`);
      for (const a of c.assets) { const b = block(h, a.name); if (!b || !a.circulating) continue; n++; if (a.circulating.by_chain.length) want(b.includes(` title="${a.custody.text}"><span><bdi>${a.custody.short}</bdi> `), a.key + ": bar");
        for (const x of a.circulating.by_chain) want(b.includes(`<span class="mono" title="${x.amount.text}">${x.amount.short.replace("<", "&lt;")}</span> (`), `${a.key}: on ${x.chain}`); }
    }
    want(n >= 5, "coins looked at: " + n); want(text(p.go("alder")).includes("Watchers: 1,610,000.0 Guards: 690,000.0"), "the rewards in full");
    const h = (await open({ hash: "#birch", history: past(d => { d.reserves.coins[1].runs[2] = ["2026-12-24T12:00:00Z", "short", "1234.567891", "1200.000001", "34.567890"]; }) })).html(), row = (h.match(/<tr><td[^>]*>2026-12-24 12:00 UTC<\/td>[^]*?<\/tr>/) || [""])[0];
    for (const [long, says] of [["1,234.567891", "1,234.6"], ["1,200.000001", "1,200.0"], ["34.567890", "34.6"]]) want(row.includes(`<span class="mono" title="${long}">${says}</span>`), `readings, ${long}: ${row}`);
  });
  await check("A3", "the price of a coin is the file's short one with the full one as its title, and the full one in a file without it", async want => {
    const at = async price => ((await open({ hash: "#birch", reply: file(d => { d.chains[1].assets[1].price = price; }) })).html().match(/>Pebble<\/strong> (<span[^]*?<\/span>)/) || [])[1], usd = { usd: "0.1548753332995216", text: "$0.1548753332995216", price_time: "2026-12-24T11:58:00Z" };
    want(await at({ ...usd, short: "$0.1549" }) === `<span class="stat-note mono" title="$0.1548753332995216">($0.1549)</span>`, "short: " + await at({ ...usd, short: "$0.1549" }));
    want(await at({ ...usd, text: "$0.00001", short: "less than $0.0001" }) === `<span class="stat-note mono" title="$0.00001">(less than $0.0001)</span>`, "very small"); want(await at({ ...usd, text: "$0.0261", short: "$0.0261" }) === `<span class="stat-note mono">($0.0261)</span>`, "a title that says the same");
    for (const short of [undefined, null, "", 5, {}]) want(await at({ ...usd, short }) === `<span class="stat-note mono">($0.1548753332995216)</span>`, "without it: " + JSON.stringify(short)); want(/\(unpriced\)/.test(await at(null)), "no price");
    const p = await open(); for (const c of SAMPLE.chains) want(!/\$\d[\d,]*\.(\d{1}|\d{3}|\d{5,})(?!\d)/.test(text(p.go(c.key))), c.key + ": a price that is not short");
  });
  await check("A2", "the page's short form of an amount of the history: one decimal from 10 on, four below, decided on the rounded figure, half up, by its digits and not as a number", async want => {
    const { shortAmount } = (await open()).inside;
    for (const [v, says] of [["0", "0.0"], ["0.000000", "0.0"], ["3", "3.0000"], ["12", "12.0"], ["9.99994", "9.9999"], ["9.99995", "10.0"], ["10", "10.0"], ["10.04", "10.0"], ["10.05", "10.1"], ["0.00212608", "0.0021"], ["0.12345", "0.1235"], ["0.99995", "1.0000"], ["99.95", "100.0"], ["999.95", "1,000.0"], ["0.00005", "0.0001"],
      ["0.00004999", "<0.0001"], ["0.000000000000000001", "<0.0001"], ["2.552799117687764250", "2.5528"], ["232953077402.086726", "232,953,077,402.1"], ["9007199254740993.05", "9,007,199,254,740,993.1"]]) {
      want(shortAmount(v) === says, `${v}: ${shortAmount(v)}`); want(shortAmount("-" + v) === (says === "0.0" ? "" : "-") + says, `-${v}: ${shortAmount("-" + v)}`); }
  });
  await check("P2", "the figure below what is owed and its two parts each say at least and the number of assets without a price when the file calls them partial, and neither when it calls them whole", async want => {
    const tile = async f => text((await open({ reply: file(d => f && f(d.bridge)) })).html()).match(/Below what is owed \(All \/ Tx fees \/ Short\) (.*?) Only coins/)[1];
    want(await tile() === "$461.40 Tx fees: $243.00 · Short: $218.40", "whole: " + await tile());
    for (const [k, says] of [["shortfall_value", "at least $461.40 (3 unpriced) Tx fees: $243.00 · Short: $218.40"], ["shortfall_explained_value", "$461.40 Tx fees: at least $243.00 (3 unpriced) · Short: $218.40"], ["shortfall_unexplained_value", "$461.40 Tx fees: $243.00 · Short: at least $218.40 (3 unpriced)"]]) { const got = await tile(b => { Object.assign(b[k], { complete: false, assets_unpriced: 3 }); }); want(got === says, k + ": " + got); }
  });
  await check("P3", "the number of open alarms stands in two places on the front page, the button and the line over the table, and not under the headline, where the balance if owed stays", async want => {
    for (const how of ["fresh", "old"]) { const p = await open(); if (how === "old") p.now = NOW + 3600e3; const h = p.clockOnly(), box = text((h.match(/<section class="verdict-box">([^]*?)<\/section>/) || ["", ""])[1]); want(count(text(h), /open alarms?/gi) === 2, how + ": " + count(text(h), /open alarms?/gi)); want(/Unresolved balance if owed: /.test(box) && !/alarm/i.test(box), how + ": " + box); }
  });
  await check("P4", "chains with exactly no wrapped coins on them are named once, in page order, in the last entry of the third legend only; a real share that rounds to zero is less than 0.01% and one of exactly nothing 0.0%", async want => {
    const third = h => h.slice(h.indexOf(">What sits on each chain<")).split('<div class="stat-note')[0], entries = h => third(h).split('<span class="leg-item">').slice(1).map(text);
    const h = (await open({ reply: file(d => { d.bridge.sitting.by_chain.forEach(x => { x.complete = x.chain !== "juniper"; }); }) })).html(), e = entries(h);
    want(e.length === 7 && e[6] === "No wrapped coins on: Elm, Hawthorn, Black Walnut" && e[3] === "Dogwood less than 0.01%" && e[5] === "Juniper not known" && count(text(h), /No wrapped coins on/g) === 1, "legend: " + e.join(" | "));
    want(!/No wrapped coins on/.test((await open()).html()), "an entry where no chain is known to be empty");
    const turned = entries((await open({ reply: file(d => { d.chains.forEach(c => { c.order = 10 - c.order; }); d.bridge.sitting.by_chain.forEach(x => { x.complete = true; }); }) })).html()); want(turned[turned.length - 1] === "No wrapped coins on: Black Walnut, Juniper, Hawthorn, Elm", "not in page order: " + turned[turned.length - 1]);
    const first = async v => text((await open({ reply: file(d => { d.chains[5].custody_value = v; }) })).html()).match(/Fir (\S+(?: than 0\.01%| known)?) Hawthorn 1\.59%/)[1], usd = (t, whole) => ({ usd: "0.00", text: t, complete: whole, assets_unpriced: whole ? 0 : 1 });
    for (const [v, says] of [[usd("$120.00", true), "less than 0.01%"], [usd("less than $0.01", true), "less than 0.01%"], [usd("$0.00", true), "0.0%"], [usd("$0.00", false), "not known"]]) { const got = await first(v); want(got === says, `first bar, ${v.text} ${v.complete}: ${got}`); }
  });
  await check("P5", "at the width of a phone no two labels under a chart come closer than 20 units, by month, week or day, and the first and the last stand; the labels are measured where the device can", async want => {
    const rows = past(h => { h.traffic.rows[0][0] = "2023-12-21"; h.speed.first_day = "2023-12-21"; h.speed.open = Array(1100).fill(0); });
    for (const hash of ["", "#alder", "#birch"]) for (const per of [null, 7]) { const p = await open({ hash, history: rows }); p.box.innerWidth = 390;
      if (per) vm.runInContext(`pen = { measureText: s => ({ width: s.length * ${per} }) };`, p.box);
      for (const span of ["month", "week", "day"]) { choose(p, "data-span", span); for (const id of p.find("[data-chart]").map(e => e.getAttribute("data-chart"))) { const l = drawn(p, id).labels, wide = q => q.words.length * (per || 6.2);
        want(l.length >= 2 && l.every((q, i) => !i || q.x - wide(q) / 2 - (l[i - 1].x + wide(l[i - 1]) / 2) >= 19.9), `${hash} ${span} ${id}: ${JSON.stringify(l)}`);
        if (id === "count" && span === "month") want(l[0].words === "Dec 23" && l[l.length - 1].words === "Dec 26" && l.length >= 4, "first or last: " + JSON.stringify(l)); } } }
    const size = [SCRIPT.match(/pen\.font = "([\d.]+px) "/), CSS.match(/\.hist svg text \{ font-size: ([\d.]+px);/)].map(m => m && m[1]); want(size[0] && size[0] === size[1], "measured and drawn in different sizes: " + size); want(count(CSS, /svg text\b/g) === 1, "another rule for the labels");
  });
  await check("P6", "the small print of each part of the history is behind a toggle of its own that starts closed and stays as the reader left it; that a part is old or was missed is said outside it", async want => {
    const start = { "how-traffic": "Dollar values are at the price on the day", "how-speed": "For a transfer to another chain the payout", "how-reserves": "5 readings since", "how-chain-traffic": "Dollar values are at the price on the day" }, part = { "how-traffic": "traffic", "how-speed": "speed", "how-reserves": "reserves", "how-chain-traffic": "traffic" };
    const inside = (h, id) => (h.split(`<details data-more="${id}"`)[1] || "").split("</details>")[0];
    for (const [hash, ids] of [["", ["how-traffic", "how-speed"]], ["#birch", ["how-reserves", "how-chain-traffic"]]]) for (const id of ids) {
      const p = await open({ hash, history: past() }), t = text(inside(p.html(), id).replace(/^[^>]*>/, "")); want(isOpen(p.html(), id) === false && t.startsWith("How these figures are counted " + start[id]) && /Read up to 2026-12-24 12:00 UTC \. Source: /.test(t), `${id}: ${t.slice(0, 120)}`);
      want(text(p.html()).split(start[id]).length === 2, id + ": the text stands twice, or outside"); turn(p, id, true); await p.reload(); want(isOpen(p.html(), id) === true, id + " closed by a reload");
      const old = hist((await open({ hash, history: past(h => { h[part[id]].read_to = "2026-12-24T09:00:00Z"; }) })).html()), at = old.indexOf('class="old"'); want(at > 0 && !/class="old"/.test(inside(old, id)) && text(inside(old, id)).includes(start[id]) && count(old, /Read up to <span class="mono">2026-12-24 09:00/g) === 1, id + ": a warning is hidden");
      const missed = hist((await open({ hash, history: past(h => { h[part[id]].missed = "2026-12-24T12:00:00Z"; }) })).html()), said = "The run of 2026-12-24 12:00 UTC could not read it."; want(text(missed).includes(said) && !text(inside(missed, id)).includes(said) && text(inside(missed, id)).includes(start[id]), id + ": that a run missed it is hidden");
    }
  });
  await check("P6b", "the rules are in the style sheet, by its text and not as a browser draws it: on a phone each entry of a chart's legend has a line of its own, and the bars have air and a line between them", async want => {
    want(/@media \(max-width: 500px\) \{ \.hist \.bar-legend \{ flex-direction: column;/.test(CSS), "legend entries share a line on a phone");
    want(/\.block-pair \+ \.block-pair \{ margin-top: 1\dpx; border-top: 1px solid [^;]+; padding-top: 1\dpx; \}/.test(CSS) && /<div class="block-label sans" style="margin-top:1\dpx;border-top:1px solid [^;]+;padding-top:1\dpx">Where each chain/.test((await open()).html()), "nothing between the bars");
  });
  await check("P6c", "a print has every part of the small print open, and afterwards each is as the reader left it, also over a reload while it prints", async want => {
    for (const [hash, ids] of [["", ["how-traffic", "how-speed"]], ["#birch", ["how-reserves", "how-chain-traffic"]]]) {
      const p = await open({ hash, history: past() }); turn(p, ids[0], true); await p.reload();
      const all = p.find("[data-more]"); all.forEach(e => { e.open = e.hasAttribute("open"); }); const was = all.map(e => e.open).join(), kept = JSON.stringify(p.inside.state.look.open), how = all.filter(e => e.getAttribute("data-more").startsWith("how-"));
      p.event("beforeprint"); want(how.length === 2 && how.every(e => e.open), "closed in a print"); want(all.filter(e => !how.includes(e)).every(e => e.open === e.hasAttribute("open")), "something else was opened");
      const tell = () => how.forEach(e => p.app.handlers.toggle({ target: e })); tell(); want(JSON.stringify(p.inside.state.look.open) === kept, "the print was taken for the reader's choice");
      p.event("afterprint"); want(all.map(e => e.open).join() === was, "not as before"); tell(); want(JSON.stringify(p.inside.state.look.open) === kept, "the end of the print was taken for the reader's choice"); await p.reload(); want(isOpen(p.html(), ids[0]) === true && isOpen(p.html(), ids[1]) === false, "not as the reader left it");
      turn(p, ids[1], true); want(isOpen(await p.reload(), ids[1]) === true, "the reader can no longer open it");
    }
  });
  // The style sheet by its text: the rules inside "@media (max-width: 500px)", and those outside any @media.
  const rulesOf = css => [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(m => [m[1].replace(/\/\*[^]*?\*\//g, "").trim(), m[2].trim()]);
  const media = [...CSS.replace(/\/\*[^]*?\*\//g, "").matchAll(/@media ([^{]*)\{((?:[^{}]*\{[^{}]*\})*)[^{}]*\}/g)], PHONE = media.filter(m => m[1].trim() === "(max-width: 500px)").flatMap(m => rulesOf(m[2])), WIDE = rulesOf(media.reduce((c, m) => c.replace(m[0], ""), CSS.replace(/\/\*[^]*?\*\//g, "")));
  const bodyOf = (rules, sel) => rules.filter(([s]) => s.split(",").some(x => x.trim() === sel)).map(x => x[1]).join(" ");
  await check("P1c", "by the numbers in the style sheet and not as a browser draws it: at every width from 320 to 1920 px the text of a card has the 262 px a line that its 66 characters need for two lines, the frame of a short chain and a scroll bar counted; the letters stay 12 px", async want => {
    const at = media.filter(m => /^\(max-width: \d+px\)$/.test(m[1].trim())).map(m => [+m[1].match(/\d+/)[0], rulesOf(m[2])]), px = v => +v.match(/^([\d.]+)px$/)[1];
    const value = (w, sel, prop) => { let v = null; for (const rules of [WIDE, ...at.filter(([n]) => w <= n).map(x => x[1])]) for (const [s, body] of rules) if (s.split(",").some(x => x.trim() === sel)) for (const d of body.split(";")) { const [k, x] = d.split(/:(.*)/).map(y => (y || "").trim()); if (k === prop) v = x; else if (prop === "padding-left" && k === "padding") v = x.split(" ")[1] || x; } return v; };
    const room = (w, bar) => { const cols = value(w, ".grid", "grid-template-columns"), n = cols === "1fr" ? 1 : +cols.match(/^repeat\((\d), 1fr\)$/)[1], sheet = Math.min(px(value(w, ".sheet", "max-width")), w - bar - 2 * px(value(w, "body", "padding"))) - 2 * px(value(w, ".sheet", "padding")) - 2 * px(value(w, ".sheet", "border").split(" ")[0]);
      return (sheet - (n - 1) * px(value(w, ".grid", "gap"))) / n - 2 * px(value(w, ".v-short", "border").split(" ")[0]) - 2 * px(value(w, ".card-foot", "padding-left")); };
    for (let w = 320; w <= 1920; w++) { const got = room(w, w < 600 ? 0 : 15); if (!(got >= 262)) { want(false, `${w} px: ${got} px for a line`); break; } }
    want(room(390, 0) === 390 - 32 - 32 - 6 - 24 && room(1920, 0) === (936 - 24) / 3 - 30, "the sum itself: " + room(390, 0) + ", " + room(1920, 0)); want(value(320, ".card-foot", "font-size") === "12px" && /const CARD_MAX = 66;/.test(SCRIPT), "letters or limit");
  });
  await check("P7", "the rules are in the style sheet, by its text and not as a browser draws it: the figures of the compact table of a chain do not wrap, it scrolls inside its own box, and its letters are 11 px or more, or 10 for the figures of a phone too narrow for them", async want => {
    const h = (await open({ hash: "#alder" })).html(); want(/<div class="table-scroll coins-box" data-coins="1"><table class="ledger coins">\s*<thead><tr class="sans"><th>Asset<\/th><th class="coin-status">Status<\/th><th class="num">Held<\/th>/.test(h), "table");
    want(/white-space: nowrap;/.test(bodyOf(WIDE, "table.coins td")) && /overflow-x: auto;/.test(bodyOf(WIDE, ".table-scroll")), "rule"); const all = [...WIDE, ...PHONE], coins = all.filter(([s]) => /\.coin/.test(s)); want(coins.length >= 10, "rules not found: " + coins.length);
    for (const [s, body] of coins) for (const m of body.matchAll(/font-size: ([\d.]+)px/g)) want(+m[1] >= (s === ".coins-tight table.coins td.num" ? 10 : 11), `${m[1]} px: ${s}`);
    for (const [s, body] of all) if (/white-space: (?!nowrap)/.test(body)) want(s === ".coin-name" || s.split(",").every(x => /\.stack|\.full-text|\.toolbar/.test(x)), "a rule may wrap a figure: " + s);
    want(/padding-left: 1\dpx;/.test(bodyOf(PHONE, "table.coins td.num")), "no room before a figure");
  });
  await check("P10", "the state of a coin is the second line of its first cell and a column of its own; the rules, by their text only, show the one on a phone and the other elsewhere, never both; a note names the later columns by their heads", async want => {
    const h = (await open({ hash: "#birch" })).html(), box = h.slice(h.indexOf('data-coins="1"')), rows = box.slice(box.indexOf("<tbody>"), box.indexOf("</tbody>")).split("<tr>").slice(1), heads = [...box.slice(0, box.indexOf("</thead>")).matchAll(/<th class="num">([^<]*)<\/th>/g)].map(m => m[1]);
    want(rows.length === 3, "rows " + rows.length); for (const row of rows) { const m = row.match(/^<td><div class="coin-name"><strong>[^]*?<\/strong><div class="coin-state sans">([^<]+)<\/div><\/div><\/td><td class="sans coin-status">([^<]+)<\/td>/); want(m && m[1] === m[2], "state in a row: " + row.slice(0, 160)); }
    const note = (box.match(/<\/table><\/div><div class="stat-note sans coins-note">([^<]*)<\/div>/) || [])[1]; want(heads.length === 4 && note === `Scroll the table sideways for ${heads.slice(1, -1).join(", ")} and ${heads[3]}.`, "note: " + note);
    const name = text((await open({ hash: "#birch", reply: file(d => { d.chains[1].assets.forEach(a => { a.name = "A\u2022<b>\u2022C"; }); }) })).html().split('<div class="coin-name"><strong>')[1].split("</strong>")[0].replace(/<wbr>/g, "|")); want(name === "A\u2022|&lt;b&gt;\u2022|C", "breaks in a name: " + name);
    const hides = (rules, sel) => /display: none;/.test(bodyOf(rules, sel)), hiders = CSS.match(/[^{}]*\.coin-status[^{}]*\{[^{}]*\}/g) || [];
    want(hiders.length === 1 && hides(PHONE, "table.coins .coin-status") && !WIDE.some(([s]) => /coin-status/.test(s)), "the column is hidden elsewhere, or not on a phone"); want(hides(WIDE, ".coin-state") && /display: block;/.test(bodyOf(PHONE, ".coin-state")), "the second line");
    want(hides(WIDE, ".coins-note") && /display: block;/.test(bodyOf(PHONE, ".coins-wide + .coins-note")) && !bodyOf(PHONE, ".coins-note"), "the note"); want(/width: var\(--name-w, \d+px\); white-space: normal; overflow-wrap: anywhere;/.test(bodyOf(PHONE, ".coin-name")) && /width: max-content;/.test(bodyOf(PHONE, "table.coins")), "the width of the names"); want(hides(WIDE, ".coin-name wbr") && /display: inline;/.test(bodyOf(PHONE, ".coin-name wbr")), "a name breaks after a dot elsewhere, or not on a phone");
  });
  await check("P11", "by invented widths: a name gets what the held column leaves of the box, with smaller figures only when that is under 96 px; worked out again for a new width, another chain and a new file; the note is only for a table wider than its box", async want => {
    const p = await open({ hash: "#alder" }), real = p.app.querySelectorAll, classes = new Set(), at = { box: 326, held: 161, small: 147, table: 700 }; let set = null, asked = 0;
    const el = width => ({ getBoundingClientRect: () => ({ width: width() }) }), name = { ...el(() => 100), parentElement: el(() => 106) }, held = el(() => classes.has("coins-tight") ? at.small : at.held);
    const box = { ...el(() => at.box), classList: { toggle: (c, on) => { classes[on ? "add" : "delete"](c); } }, style: { setProperty: (k, v) => { set = k + " " + v; } }, querySelector: s => s === ".coin-name" ? name : s === "th.num" ? held : null, get scrollWidth() { return at.table; }, get clientWidth() { return at.box; } };
    p.app.querySelectorAll = sel => sel === "[data-coins]" ? (asked++, [box]) : real(sel);
    const is = async (how, width, tight, wide) => { const n = asked; set = null; await how(); want(asked > n && set === `--name-w ${width}px` && classes.has("coins-tight") === tight && classes.has("coins-wide") === wide, `${JSON.stringify(at)}: ${set}, ${[...classes]}, ${asked - n} times`); };
    await is(() => p.event("resize"), 159, false, true); at.box = 256; await is(() => p.event("resize"), 103, true, true); at.box = 257; await is(() => p.go("birch"), 90, false, true); at.held = 100; await is(() => p.reload(file(d => { d.generated = "2026-12-24T12:01:30Z"; })), 151, false, true);
    at.table = 257; await is(() => p.event("resize"), 151, false, false); at.held = at.small = 250; await is(() => p.event("resize"), 42, true, false);
  });
  await check("P8", "the balance if owed names its deposits, one or more, from the file's own list of them and from no sentence; without a usable list the bare label stands", async want => {
    const label = async (i, put) => { const c = SAMPLE.chains[i]; const h = (await open({ hash: "#" + c.key, reply: file(d => { if (put) put(d.chains[i].assets[0], d.chains[i]); }) })).html(); return text((h.match(/<td>(Balance if unpaid[^]*?)<\/td>/) || ["", "MISSING"])[1]); };
    const bare = "Balance if unpaid deposits are owed", own = (x, i) => label(i || 4, a => { a.owed_events = x; });
    want(await label(4) === bare + " (event 90388)", "one: " + await label(4)); want(await own([5565, 5968]) === bare + " (events 5565, 5968)", "two: " + await own([5565, 5968]));
    want(await label(3, a => { a.balance_if_owed = { text: "-1,820.000000" }; a.owed_events = [9]; }) === bare + " (event 9)", "a coin balanced once fees are counted");
    want(await label(4, (a, c) => { c.verdict_line = c.card_line = "ELM has to be paid back."; }) === bare + " (event 90388)", "the words of the sentence matter");
    want(await label(4, a => { delete a.owed_events; }) === bare, "a file from before the field"); for (const bad of [null, [], "90388", 90388, {}, { length: 1, 0: 5 }, ["5"], [5, null], [5.5], ["<b>"], [5, "6"]]) want(await own(bad) === bare, JSON.stringify(bad) + ": " + await own(bad));
    want(await label(3, a => { a.owed_events = [5]; }) === "MISSING", "a row without a balance if owed");
  });
  await check("P9", "every line and band of a chart is named in the legend over that chart: held less owed, zero, the lowest of a day when one is drawn, each state of the strip, and the quiet times", async want => {
    const legend = (h, id) => { const own = h.slice(h.lastIndexOf("<h3>", h.indexOf(`data-readout="${id}"`)), h.indexOf(`data-readout="${id}"`)); return [...own.matchAll(/<span class="leg-item"><span class="key ([\w-]+)"><\/span>([^<]*)<\/span>/g)].map(m => `${m[1]}: ${m[2]}`).join("|"); };
    const p = await open({ hash: "#birch", history: past() }), h = p.html(); want(legend(h, "difference") === "k1: Held less owed|kl: Down to the lowest of the day|kz: Zero, held equals owed|s-fill-short: ▲ SHORT|s-fill-not_read: ⊘ NOT READ|s-fill-none: · NO STATE KEPT", legend(h, "difference")); want(legend(h, "held") === "k1: Held|k2: Owed", legend(h, "held"));
    const other = choose(p, "data-coin", "birch:BIR"); want(legend(other, "difference") === "k1: Held less owed|kz: Zero, held equals owed|s-fill-covered: ● BALANCED", "a coin without lows: " + legend(other, "difference"));
    const open_ = (await open({ hash: "#birch", history: past(d => { d.reserves.coins[1].runs[2][1] = "unresolved"; }) })).html(); want(legend(open_, "difference") === "k1: Held less owed|kl: Down to the lowest of the day|kz: Zero, held equals owed|s-fill-short: ▲ SHORT|s-fill-unresolved: ◆ UNRESOLVED|s-fill-not_read: ⊘ NOT READ|s-fill-none: · NO STATE KEPT", "an unresolved coin: " + legend(open_, "difference"));
    for (const x of [h, other]) want(count(hist(x), /class="bar-legend"/g) === count(hist(x), /data-readout=/g), "a legend that is not over a chart"); for (const k of ["k1", "k2", "kl", "kz"]) want(new RegExp(`\\.hist \\.${k} \\{[^}]*background: var\\(--(h1|h2|muted)\\)`).test(CSS), "no colour for " + k);
    want(legend((await open({ history: past() })).html(), "speed") === "k1: Half closed within|k0: The bridge was quiet, under the chart", "waits");
  });

  // An old reading: drawn whole, and never in the look of a live one
  const VIEWS = ["", ...SAMPLE.chains.map(c => c.key)];
  await check("O1", "no stamp, card or coin has the look of a live state once the reading is past its time, whatever its states are, on every view, also as the first file; the words stay", async want => {
    const mixes = { sample: file(), calm: calm(), "all short": file(d => { d.chains.forEach(c => { c.verdict = "short"; c.assets.forEach(a => { a.status = "short"; }); }); }), disagrees: calm(d => { d.chains[5].assets[0].status = "short"; }), unknown: file(d => { d.chains.forEach(c => { c.verdict = "new word"; }); d.bridge.verdict = 7; }) };
    for (const [n, reply] of Object.entries(mixes)) {
      const p = await open({ reply }), live = VIEWS.map(v => p.go(v)); want(live.every(h => liveLooks(h).length === count(h, /class="(stamp|passport-card|asset-block) /g)), n + ": the live page"); p.go("");
      p.now = Date.parse(SAMPLE.valid_until) + 1; const q = await open({ reply, wait: false }); q.now = p.now; await q.settle(); p.clockOnly();
      for (const [i, v] of VIEWS.entries()) for (const x of [p, q]) { const h = x.go(v); want(OLD_BANNER.test(h) && !liveLooks(h).length && stamps(h).length > 0 && stamps(h).every(k => k === "old"), `${n} ${v}: ${liveLooks(h)}`); want(stampWords(h).map(w => w.replace(/ as of .*/, "")).join() === stampWords(live[i]).join(), `${n} ${v}: words ${stampWords(h)}`); }
    }
    for (const k of ["\\.stamp\\.s-old", "\\.v-old"]) { const rule = (CSS.match(new RegExp(`${k} \\{([^}]*)\\}`)) || ["", ""])[1]; want(/dashed/.test(rule) && [...rule.matchAll(/var\(--([\w-]+)\)/g)].every(m => ["c-not-read", "bg-not-read", "paper"].includes(m[1])) && !/#/.test(rule), k + " " + rule); }
    want(count(SCRIPT, /(?<!transfer)s-\$\{|v-\$\{/g) === 4 && count(SCRIPT, /[sv]-\$\{lookOf\(/g) === 4, "a look that does not come from lookOf()");
  });
  await check("O2", "the age of an old reading: minutes under an hour, hours under 48, then days, one without an s; it goes on by the page's own timer and draws nothing in between", async want => {
    const min = 60e3, p = await open({ reply: file(d => { d.valid_until = "2026-12-24T12:00:30Z"; }) }), at = Date.parse(SAMPLE.read_to);
    for (const [ms, words] of [[59e3, "less than a minute"], [min, "1 minute"], [2 * min - 1, "1 minute"], [59 * min + 59e3, "59 minutes"], [60 * min, "1 hour"], [119 * min, "1 hour"], [6 * 60 * min, "6 hours"], [48 * 60 * min - 1, "47 hours"], [48 * 60 * min, "2 days"], [73 * 60 * min, "3 days"]]) for (const v of ["", "birch"]) { p.go(v); p.now = at + ms; want((p.clockOnly().match(OLD_BANNER) || [])[1] === words, `${ms} ${v}: ${text(p.html()).slice(0, 80)}`); }
    p.now = at + 5 * min; p.clockOnly(); const n = p.draws; p.now += 40e3; p.clockOnly(); want(p.draws === n, "drawn again with no change"); p.now += 20e3; p.clockOnly(); want(p.draws === n + 1, "not drawn as the minute changes");
  });
  await check("O3", "the bridge's stamp on an old reading says as of when; no other stamp does, a live one never does, and a balanced card gets no sentence", async want => {
    const p = await open({ reply: calm() }), live = p.html(); want(!/as of/.test(live), "a live stamp has a time"); p.now = NOW + 3600e3; const h = p.clockOnly();
    want(topWords(h) === "≈ BALANCED, TX FEES as of 24 Dec 12:00 UTC", topWords(h)); want(count(h, /as of/g) === 1 && !/as of/.test(p.go("alder")), "another stamp has a time"); for (const n of NAMES) want(foot(h, n) === null, n + ": " + foot(h, n));
    want(/\.stamp-time \{[^}]*text-transform: none/.test(CSS) && /\.stamp-lg \{ flex-wrap: wrap;/.test(CSS), "the time on the stamp has no style");
  });
  await check("O4", "a reload that brings nothing new leaves the page as it is, so a list that is open stays open; one that brings something draws it", async want => {
    const p = await open({ history: past() }), n = p.draws, at = press(p, "count", "Home"); await p.reload(); await p.reload(); want(p.draws === n && p.find("[data-readout]").find(e => e.getAttribute("data-readout") === "count").textContent === at, "drawn again"); want(press(p, "count", "ArrowRight") !== at, "the chart forgot where the reader was");
    want(/Newer/.test(await p.reload(file(d => { d.chains[0].name = "Newer"; }))) && p.draws === n + 1, "a change is not drawn");
  });

  // The list of earlier readings
  const NEWEST = "20261224T120005Z", ONE = "20261224T080005Z", TWO = "20261223T214500Z", THREE = "20261223T010000Z";
  const isoOf = n => n.replace(/^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z$/, "$1-$2-$3T$4:$5:$6Z");
  // An earlier reading: the calm sample with times, a figure and a name of its own.
  const earlier = (name, change) => calm(d => { const t = Date.parse(isoOf(name)), z = ms => new Date(ms).toISOString().replace(".000", ""); Object.assign(d, { read_to: isoOf(name), read_from: z(t - 6e4), generated: z(t + 1e4), valid_until: z(t + 72e5) }); d.chains[0].custody_coin = { name: "ALD", text: "777,777.123456", short: "777,777.1" }; d.chains[0].name = "Alder of " + name; if (change) change(d); });
  const line = (name, verdict = "balanced, tx fees", alarms = 0, more) => ({ time: isoOf(name), file: name + ".json", verdict, alarms, ...more });
  const listOf = (...rows) => ({ schema: 1, readings: rows }), LIST = listOf(line(TWO, "short", 4), line(NEWEST, "short", 2), line(THREE, "not read", 12), line(ONE, "balanced", 1));
  const KEPT = { [NEWEST]: file(), [ONE]: earlier(ONE), [TWO]: earlier(TWO, d => { d.alarms = clone(SAMPLE.alarms); d.bridge.alarms_count = 2; }), [THREE]: earlier(THREE) };
  const past_ = more => open({ readings: LIST, kept: KEPT, ...more });
  const picker = h => (h.match(/<label class="reading-pick">[^]*?<\/label>/) || [""])[0];
  const options = h => [...picker(h).matchAll(/<option value="([^"]*)"( selected="selected")?>([^<]*)<\/option>/g)].map(m => [m[1], m[3], Boolean(m[2])]);
  const chosen = h => (options(h).find(o => o[2]) || [""])[0];
  const pastBanner = (name, also) => `<div class="stale-banner sans">You are looking at the reading of ${isoOf(name).slice(0, 16).replace("T", " ")} UTC. ${also ? "This is also the latest reading." : "Not current."} <button type="button" class="btn" data-latest="1">Back to latest</button></div>`;
  const askedFor = p => p.asked.map(a => a.url).filter(u => u.startsWith("readings/") && u !== "readings/index.json");

  await check("R1", "without a list, or with an empty or broken one, there is no choice, and the page is the same to the letter; no error is shown", async want => {
    for (const hash of ["", "#birch"]) { const plain = (await open({ hash })).html(); want(!/<select data-reading|reading-pick/.test(plain), "a choice without a list");
      for (const readings of ["404", "down", "cut", "hang", { raw: "{" }, { raw: "null" }, { raw: "[]" }, listOf(), { schema: 2, readings: LIST.readings }, { schema: 1 }, { schema: 1, readings: {} }, { schema: 1, readings: "x" }, listOf(null, 5, "x", [], {})]) want((await open({ hash, readings, kept: KEPT })).html() === plain, `${hash} ${JSON.stringify(readings).slice(0, 60)}`); }
  });
  await check("R2", "the list: Latest first and chosen, then the readings newest first whatever the order in the file, grouped by UTC day, each with its day, time, word and number of alarms, so the closed list says which day; the latest reading itself is not offered a second time, but the last good one is when the latest cannot be used; on the front page, a chain page and a page without a usable reading", async want => {
    const p = await past_(), rows = [["", "Latest", true], [NEWEST, "24 Dec 12:00 · short · 2 alarms", false], [ONE, "24 Dec 08:00 · balanced · 1 alarm", false], [TWO, "23 Dec 21:45 · short · 4 alarms", false], [THREE, "23 Dec 01:00 · not read · 12 alarms", false]];
    const same = (h, newest) => JSON.stringify(options(h)) === JSON.stringify(rows.filter(o => newest || o[0] !== NEWEST).map((o, i) => i ? o : [o[0], o[1], false])) && [...picker(h).matchAll(/<optgroup label="([^"]*)">([^]*?)<\/optgroup>/g)].map(m => `${m[1]}:${count(m[2], /<option/g)}`).join() === `2026-12-24 UTC:${newest ? 2 : 1},2026-12-23 UTC:2` && picker(h).indexOf("Latest") < picker(h).indexOf("<optgroup") && /<header[^]*class="reading-pick"[^]*<\/header>/.test(h);
    want(same(p.html()), "front page " + JSON.stringify(options(p.html()))); want(same(p.go("birch")), "chain page"); want(same(await p.reload("down")), "failed"); want(same(p.go("")) && liveLooks(p.html()).length > 0, "failed, front page"); const none = await past_({ reply: "404" }); want(same(none.html(), true) && NO_LOAD.test(none.html()), "no file at all");
    const bad = await p.reload({ raw: "{" }); want(DAMAGED.test(bad) && same(bad, true), "the last good one is not offered beside a damaged file"); want(same(await p.reload(file())), "offered twice after the recovery"); const end = await p.reload(endless(file())); want(NO_END.test(end) && same(end, true), "not offered beside one without an end");
    const older = await past_({ reply: file() }); older.now = NOW + 864e5; want(same(older.clockOnly()) && OLD_BANNER.test(older.html()), "an old reading");
    want(/\.reading-pick select:focus-visible \{ outline: 3px/.test(CSS) && /\.reading-pick select \{[^}]*max-width: 100%/.test(CSS), "style");
  });
  await check("R3", "picking a reading draws the whole page from its file, on every view, with its banner and no live look; the chain stays in the address; the way back by the button and by the browser", async want => {
    const p = await past_({ hash: "#alder" }), latest = p.html(); let h = await p.pick(TWO);
    want(p.address() === `?reading=${TWO}#alder` && askedFor(p).join() === `readings/${TWO}.json`, p.address() + " " + askedFor(p)); want(h.includes(`<h1 style="margin:0;font-size:26px">Alder of ${TWO}</h1>`) && h.includes("777,777.1 ALD") && chosen(h) === TWO, "chain page not from the file");
    for (const v of VIEWS) { h = p.go(v); want(h.includes(pastBanner(TWO)) && count(h, /stale-banner/g) === 1 && !liveLooks(h).length && stamps(h).length > 0 && chosen(h) === TWO, v + ": " + text(h).slice(0, 100)); want(!/today's prices/.test(h) && p.address() === `?reading=${TWO}` + (v ? "#" + v : ""), v + " address " + p.address()); }
    h = p.go(""); want(topWords(h) === "≈ BALANCED, TX FEES as of 23 Dec 21:45 UTC" && headline(h) === "9 chains: 1 balanced with tx fees, 8 balanced" && cards(h) === 9 && /2 open alarms at that reading/.test(text(h)) && /2 open alarms at the reading of 2026-12-23 21:45 UTC \./.test(text(h)), "front page: " + topWords(h) + headline(h)); want(p.live() === "Reading of 2026-12-23 21:45 UTC: bridge balanced, tx fees", p.live());
    h = await p.pick(ONE); want(h.includes(pastBanner(ONE)) && /Alder of 20261224T080005Z/.test(h) && !h.includes(TWO + "</h2>"), "a second pick");
    want((await p.back()).includes(pastBanner(TWO)) && p.address() === `?reading=${TWO}`, "browser back");
    p.go("alder"); const b = p.find("[data-latest]")[0]; p.click(b); h = await p.settle(); want(h === latest && p.address() === "#alder" && p.doc.activeElement === p.find("[data-reading]")[0], "the way back: " + p.address()); want(h.includes('<option value="">Latest') && !chosen(h) && liveLooks(h).length > 0, "Latest is not live again");
    h = await p.pick(TWO); h = await p.pick(""); want(h === latest && p.address() === "#alder", "Latest in the list");
  });
  await check("R4", "a reading that fails any check of the page cannot be shown, and nothing of it is; the way back works", async want => {
    const wrong = { "missing": "404", "broken off": "cut", "down": "down", "not JSON": { raw: "{" }, "no chains": earlier(ONE, d => { d.chains = []; }), "schema": earlier(ONE, d => { d.schema = 2; }), "cannot be judged": earlier(ONE, d => { d.chains[0].assets.push(null); }), "cannot be drawn": earlier(ONE, d => { d.chains[1].key = "\ud800"; }), "another reading": earlier(TWO), "no end": earlier(ONE, d => { delete d.valid_until; }), "no time": earlier(ONE, d => { delete d.read_to; }),
      "end without a zone": earlier(ONE, d => { d.valid_until = "2026-12-24T10:00:05"; }), "too long": earlier(ONE, d => { d.valid_until = "2026-12-30T10:00:05Z"; }), "ended before": earlier(ONE, d => { d.valid_until = "2026-12-24T07:00:05Z"; }) };
    for (const [n, f] of Object.entries(wrong)) for (const hash of ["", "#alder"]) { const p = await past_({ hash, kept: { [ONE]: f } }), latest = p.html(), h = await p.pick(ONE);
      want(text(h).startsWith("⊘ This reading cannot be shown. Back to latest Independent Bridge Monitor") && !cards(h) && !stamps(h).length && !/Alder|\$|777/.test(h) && chosen(h) === ONE, `${n} ${hash}: ${text(h).slice(0, 120)}`); want(p.live() === "This reading cannot be shown", p.live()); p.click(p.find("[data-latest]")[0]); want(await p.settle() === latest, n + ": no way back"); }
    const ahead = "20261224T130000Z", p = await past_({ readings: listOf(line(ahead)), kept: { [ahead]: earlier(ahead) } }); want(/This reading cannot be shown/.test(await p.pick(ahead)), "a reading ahead of the clock");
  });
  await check("R5", "?reading= in the address opens that reading of that chain; any other value, or one that is not in the list, is the latest without an error, and no request is made of it", async want => {
    for (const hash of ["", "#alder"]) { const p = await past_({ search: `?reading=${TWO}`, hash }), h = p.html(); want(h.includes(pastBanner(TWO)) && h.includes(`Alder of ${TWO}`) && p.address() === `?reading=${TWO}${hash}` && !p.stack.length, "not opened: " + p.address()); }
    { const p = await past_({ search: `?reading=${TWO}`, wait: false }); want(/LOADING/.test(p.html()) && !stamps(p.html()).length, "the latest flashes up"); }
    { const p = await past_({ search: `?a=1&reading=${TWO}&b=2` }); want(p.html().includes(pastBanner(TWO)), "beside other words"); p.click(p.find("[data-latest]")[0]); want(p.address() === "?a=1&b=2", "other words lost: " + p.address()); }
    const plain = (await past_({ hash: "#birch" })).html();
    for (const v of ["", "20261222T000000Z", "../status", "%2e%2e", "..%2f..%2fstatus", "%2e%2e/status.json", "https://evil.example/x.json", "//evil.example/x", "index", "index.json", TWO + ".json", TWO + "/..", TWO + "%00", " " + TWO, TWO.toLowerCase(), "20261223T214500", "99999999T999999Z", "constructor", "%E0%A4%A", "<b>", "null"]) { const p = await past_({ search: "?reading=" + v, hash: "#birch" });
      want(p.html() === plain && p.address() === "#birch", `${v}: ${p.address()} ${text(p.html()).slice(0, 60)}`); want(p.asked.every(a => ["status.json", "history.json", "readings/index.json"].includes(a.url)), v + " asked for " + p.asked.map(a => a.url)); }
    for (const v of ["../status", "index", TWO + ".json"]) { const p = await past_({ search: "?reading=" + v, hash: "#birch", readings: "hang", wait: false }); want(/Birch/.test(await p.settle()), v + ": the page waits for the list"); }
    for (const readings of ["404", { raw: "{" }, "down"]) { const p = await past_({ search: `?reading=${TWO}`, hash: "#birch", readings }); want(p.html() === (await open({ hash: "#birch" })).html() && p.address() === "#birch" && !askedFor(p).length, "without a list"); }
    { const p = await past_({ search: "?preview" }); want(!picker(p.html()) && !p.asked.some(a => /readings/.test(a.url)), "a list in the preview"); }
  });
  await check("R6", "an entry of the list is data: only a file named by its own time is offered, markup stays text, and a bad entry hides none of the others", async want => {
    const NOT_LATEST = "20261224T110005Z", evil = `"><img src=x onerror='alert(1)'></option></select>`, bad = [line(TWO, "short", 1, { file: "../status.json" }), line(TWO, "short", 1, { file: "https://evil.example/x.json" }), line(TWO, "short", 1, { file: ONE + ".json" }), line(TWO, "short", 1, { file: evil }), line(TWO, "short", 1, { time: evil }), line(TWO, "short", 1, { time: null }), line(TWO, "short", 1, { file: ["x"] }), line(TWO, "short", 1, { file: TWO + ".json/../x" }), line(TWO, "short", 1, { file: TWO + ".json\n" }), { time: "+012026-12-23T21:45:00Z", file: "x.json" }];
    const p = await past_({ readings: listOf(...bad, line(ONE, evil, evil), line(THREE, { a: 1 }, -1), line(THREE, "again", 5), line(NOT_LATEST, "x".repeat(500), 1e3)) }), h = p.html();
    want(options(h).map(o => o[0]).join() === ["", NOT_LATEST, ONE, THREE].join(), "offered: " + options(h).map(o => o[0])); want(!/<img|onerror='/.test(h) && picker(h).includes("&lt;img") && count(h, /<\/select>/g) === count(h, /<select /g), "markup got in"); want(options(h)[3][1] === "23 Dec 01:00" && options(h)[1][1] === `24 Dec 11:00 · ${"x".repeat(30)} · 1,000 alarms`, JSON.stringify(options(h)));
    for (const v of ["../status", evil, "https://evil.example/x", TWO]) { await p.pick(v); want(!askedFor(p).length && p.html() === h && p.address() === "", "picked " + v); }
  });
  await check("R7", "an earlier reading does not change with the clock: nothing on it is counted to now, apart from the note on the age of the history", async want => {
    for (const hash of ["", "#alder", "#birch"]) { const p = await past_({ search: `?reading=${TWO}`, hash, history: past() }), h = p.html(), rest = x => x.replace(hist(x), ""); want(!/\bago\b/.test(h) && /<svg/.test(hist(h)) && h.includes("2026-10-31"), "a time counted to now, or no history"); const n = p.draws; p.now += 40 * 864e5; p.clockOnly(); want(p.draws === n, "redrawn by the clock"); p.inside.render(); want(rest(p.html()) === rest(h) && p.html().includes(pastBanner(TWO)), hash + " changed with the clock"); }
  });
  await check("R8", "a chosen reading stays while the latest one is reloaded, turns old or fails; the list is read again with a new status file only; a late answer for an earlier pick is not drawn", async want => {
    const p = await past_({ search: `?reading=${TWO}` }), h = p.html(), lists = () => p.asked.filter(a => a.url === "readings/index.json").length; await p.reload(); await p.reload("down"); want(p.html() === h && lists() === 1, "changed by a reload: " + lists());
    p.readings = listOf(line("20261224T120400Z"), ...LIST.readings); await p.reload(file(d => { d.generated = "2026-12-24T12:04:10Z"; d.read_to = "2026-12-24T12:04:00Z"; })); want(lists() === 2 && options(p.html()).length === 5 && p.html().includes(pastBanner(TWO)), "the new list"); want(askedFor(p).length === 1, "the reading is loaded again");
    p.readings = "down"; await p.reload(file(d => { d.generated = "2026-12-24T12:04:50Z"; })); want(lists() === 3 && options(p.html()).length === 5, "a failed read takes the list away");
    const q = await past_({ kept: { ...KEPT, [ONE]: "hang" } }); await q.pick(ONE); want(/LOADING/.test(q.html()) && !stamps(q.html()).length, "drawn while it loads"); const late = q.answerLate; await q.pick(TWO); late(KEPT[ONE]); want((await q.settle()).includes(pastBanner(TWO)), "a late answer replaced the pick");
    const s = await past_({ kept: { ...KEPT, [ONE]: "hang" } }); await s.pick(ONE); const slow = s.answerLate; await s.pick(""); slow(KEPT[ONE]); want(!/You are looking/.test(await s.settle()) && liveLooks(s.html()).length > 0, "a late answer replaced the latest");
  });
  await check("R9", "a chain that the chosen reading does not have leads to its front page, still with the choice; keyboard focus stays on the list over a pick", async want => {
    const p = await past_({ hash: "#birch", kept: { ...KEPT, [ONE]: earlier(ONE, d => { d.chains.splice(1, 1); d.bridge.chains_total = 8; }) } }); p.find("[data-reading]")[0].focus(); const h = await p.pick(ONE); want(cards(h) === 8 && p.address() === `?reading=${ONE}` && h.includes(pastBanner(ONE)), p.address()); want(p.doc.activeElement === p.find("[data-reading]")[0], "focus lost");
    p.box.encodeURIComponent = () => { throw new Error("broken"); }; p.inside.render(); want(isError(p.html()) && p.find("[data-latest]").length === 1, "no way back when it cannot be drawn");
  });

  await check("R10", "the latest reading opened by its own link: grey as any earlier one, still in the list, and the banner says that it is also the latest; when it is past its time, or a newer one has come, the banner says not current", async want => {
    const LATER = "2026-12-24T12:04:00Z", later = file(d => { d.read_to = LATER; d.generated = "2026-12-24T12:04:10Z"; });
    for (const hash of ["", "#birch"]) {
      const p = await past_({ search: `?reading=${NEWEST}`, hash }), h = p.html(); want(h.includes(pastBanner(NEWEST, true)) && !/Not current/.test(h) && !liveLooks(h).length && stamps(h).length > 0 && chosen(h) === NEWEST, hash + ": " + text(h).slice(0, 120));
      want(p.html() === await p.reload("down"), "changed by a failed reload"); const n = p.draws; p.now = Date.parse(SAMPLE.valid_until); p.clockOnly(); want(p.draws === n, "drawn before its time is over");
      p.now += 1; const o = p.clockOnly(); want(o.includes(pastBanner(NEWEST)) && !/also the latest/.test(o) && p.draws === n + 1, hash + " past its time: " + text(o).slice(0, 120));
      const q = await past_({ search: `?reading=${NEWEST}`, hash }); want((await q.reload(later)).includes(pastBanner(NEWEST)) && !/also the latest/.test(q.html()), "a newer one has come");
      const b = await past_({ search: `?reading=${NEWEST}`, hash }); want((await b.reload({ raw: "{" })).includes(pastBanner(NEWEST)), "the latest cannot be used");
      q.click(q.find("[data-latest]")[0]); await q.settle(); want(options(q.html()).some(x => x[0] === NEWEST) && liveLooks(q.html()).length > 0, "the way back");
    }
    const t = await past_({ search: `?reading=${TWO}` }); want(t.html().includes(pastBanner(TWO)) && !/also the latest/.test(t.html()), "said of another reading");
  });
  await check("R11", "an earlier reading that is shown does not change on any view when the background reload of the latest fails, before and after that one is past its time; nor when it brings a file that cannot be used", async want => {
    for (const how of NO_FILE) { const p = await past_({ search: `?reading=${TWO}` }), was = VIEWS.map(v => p.go(v)); p.go(""); const n = p.draws; await failTo(p, how); p.now = NOW + 3600e3; p.clockOnly(); await failTo(p, how); want(p.inside.state.failed && p.draws === n, how + ": drawn again"); want(VIEWS.every((v, i) => p.go(v) === was[i]), how + ": changed"); }
    { const p = await past_({ search: `?reading=${TWO}` }), h = p.html(), n = p.draws; await p.reload(earlier(ONE)); want(p.inside.state.failed && p.html() === h && p.draws === n, "changed by an older latest file"); }
    const p = await past_({ search: `?reading=${TWO}` }); for (const f of [{ raw: "{" }, endless(file())]) { const h = await p.reload(f); want(h.includes(pastBanner(TWO)) && !/⊘ The reading/.test(h) && cards(h) === 9, "a bad latest file"); }
  });

  // A reload that fails, and one that brings a bad file, over a sound reading
  await check("O5", "a reload that fails or hangs never blanks a sound reading: while it is current every view is the same to the letter, live, with no word about the failure, however often it fails", async want => {
    for (const how of NO_FILE) { const p = await open({ history: past() }), was = VIEWS.map(v => p.go(v)); p.go(""); const n = p.draws; for (let i = 0; i < 3; i++) await failTo(p, how); want(p.inside.state.failed && p.draws === n, how + ": drawn again");
      VIEWS.forEach((v, i) => { const h = p.go(v); want(h === was[i] && liveLooks(h).length > 0 && !/stale-banner|could not be loaded/.test(h), `${how} ${v}: ${text(h).slice(0, 90)}`); }); want(p.live() === "Bridge short", p.live()); }
  });
  await check("O6", "the held reading turns old at its own time while reloads fail, with no live look on any view, and the banner then says that a newer one could not be loaded; when a load works again it says that there is none, or draws the new one", async want => {
    for (const how of NO_FILE) { const p = await open(); await failTo(p, how); p.now = Date.parse(SAMPLE.valid_until); want(liveLooks(p.clockOnly()).length > 0 && !/stale-banner/.test(p.html()), how + ": old too early"); p.now += 1;
      for (const again of [false, true]) { p.go(""); p.clockOnly(); if (again) await failTo(p, how); for (const v of VIEWS) { const h = p.go(v); want((h.match(OLD_FAILED) || [])[1] === "30 minutes" && count(h, /stale-banner/g) === 1 && !liveLooks(h).length && stamps(h).length > 0, `${how} ${v}: ${text(h).slice(0, 120)} ${liveLooks(h)}`); } }
      p.go(""); want(OLD_BANNER.test(await p.reload(file())), how + ": the same file again"); want(OLD_FAILED.test(await failTo(p, how)), how + ": fails again");
      const h = await p.reload(file(d => { d.read_to = "2026-12-24T12:29:00Z"; d.generated = "2026-12-24T12:29:10Z"; d.valid_until = "2026-12-24T14:29:00Z"; })); want(!/stale-banner/.test(h) && liveLooks(h).length > 0, how + ": the new one"); }
    const p = await open(); p.now = NOW + 3600e3; p.clockOnly(); want(OLD_BANNER.test(await p.reload("hang")), "said before the load has failed"); want(OLD_FAILED.test(await p.waitOver()), "not said after it");
  });
  await check("O7", "a reload that brings a bad file is not a failed one: the notice for its cause and nothing else, on every view and also over an old reading, and a load that then fails does not bring the held reading back", async want => {
    const bad = [["damaged", { raw: "{" }, DAMAGED], ["schema", file(d => { d.schema = 2; }), DAMAGED], ["cannot be drawn", file(d => { d.chains[1].key = "\ud800"; }), DAMAGED], ["no end", endless(file()), NO_END], ["ahead", file(d => { d.read_to = "2026-12-24T22:00:00Z"; d.generated = "2026-12-24T22:00:10Z"; d.valid_until = "2026-12-24T23:59:00Z"; }), /ahead of this device&#39;s clock\. Nothing is shown\./]];
    for (const [n, f, banner] of bad) for (const old of [false, true]) { const p = await open({ history: past() }); if (old) { p.now = NOW + 3600e3; p.clockOnly(); } await p.reload(f);
      for (const v of VIEWS) { const h = p.go(v); want(banner.test(h) && !leftOf(h), `${n} ${old} ${v}: ${text(h).slice(0, 90)} | ${leftOf(h)}`); } for (const how of NO_FILE) { const h = await failTo(p, how); want(NO_LOAD.test(h) && !leftOf(h), `${n}, then ${how}: ${leftOf(h)}`); } p.clockOnly(); want(!leftOf(p.html()), n + ": back by the clock"); }
    for (const how of NO_FILE) { const p = await open({ reply: how }), h = how === "hang" ? await p.waitOver() : p.html(); want(text(h) === "⊘ The reading could not be loaded. Nothing is shown. Independent Bridge Monitor This page tries again every 60 seconds.", "first load, " + how + ": " + text(h)); }
  });

  await check("O8", "an old and an earlier reading never say today, or where coins sit now, outside the history and the alarms: the texts of the file say then and that day's, a live one says them as given, and no card text gets longer", async want => {
    const LINE = "Short 0.0021 BIR by the baseline. Today 0.0090 above what is owed.", FULL = "BIR is short by 0.0021. That is the figure of the baseline. Today BIR is 0.0090 above what is owed.";
    const words = d => { Object.assign(d.chains[1], { card_line: LINE, verdict_line: FULL }); d.chains[1].assets.forEach(a => { a.cause = { text: "Today's fee, as of today.", established: true }; }); d.chains[2].card_line = "Not checked: 1 asset lower today."; Object.assign(d.chains[7], { read_error: "Not reached today." }); };
    const own = h => text(h.replace(hist(h), " ").replace(/<div class="alarm-box sans" data-alarm-list[^]*?(<\/table><\/details>\s*<\/div>|<\/strong>[^<]*<\/div>)/g, " ")), SAYS_NOW = /\btoday\b|\bsit now\b/i;
    const kept = file(d => { const t = Date.parse(isoOf(TWO)), z = ms => new Date(ms).toISOString().replace(".000", ""); Object.assign(d, { read_to: isoOf(TWO), read_from: z(t - 6e4), generated: z(t + 1e4), valid_until: z(t + 72e5) }); words(d); });
    const live = await past_({ reply: file(words), kept: { [TWO]: kept }, history: past() }); let h = live.html();
    want(foot(h, "Birch") === LINE && foot(h, "Elm") === "Balanced today. Short 14,000.0 ELM if event 90388 is owed." && text(h).includes("Where each chain's coins sit now"), "live front page"); want(text(live.go("birch")).includes(FULL) && live.html().includes("Today&#39;s fee, as of today."), "live chain page"); live.go("");
    const old = await past_({ reply: file(words), kept: { [TWO]: kept }, history: past() }); old.now = NOW + 3600e3; old.clockOnly(); await live.pick(TWO);
    for (const [n, p] of [["old", old], ["earlier", live]]) { for (const v of VIEWS) { const t = own(p.go(v)); want(t.length > 300 && !SAYS_NOW.test(t), `${n} ${v}: ${(t.match(/.{0,40}(today|sit now).{0,20}/i) || [""])[0]}`); }
      h = p.go(""); want(foot(h, "Birch") === LINE.replace("Today", "Then") && foot(h, "Elm") === "Balanced then. Short 14,000.0 ELM if event 90388 is owed." && foot(h, "Cedar") === "Not checked: 1 asset lower then." && />Where each chain's coins sit<\/div>/.test(h), n + ": " + foot(h, "Birch") + foot(h, "Elm")); for (const c of kept.chains) want((foot(h, c.name) || "").length <= Math.max(c.card_line.length, 0), n + ": longer, " + c.name);
      want(text(p.go("birch")).includes(FULL.replace("Today", "Then")) && text(p.html()).includes("That day's fee, as of then."), n + " birch"); want(text(p.go("elm")).includes("ELM is balanced on that day's figures. ELM is short"), n + " elm"); want(text(p.go("juniper")).includes("Read Error: Not reached then."), n + " juniper"); }
  });

  await check("TK1", "a chain page has its balanced tokens and those with nothing bridged in one section, closed on a fresh load, headed Tokens - Balanced with the number of its rows; the heading is the summary, and the table and its note are inside", async want => {
    for (const how of ["live", "old"]) { const p = await open(); if (how === "old") p.now = NOW + 3600e3; p.clockOnly(); let n = 0;
      for (const c of SAMPLE.chains) { const h = p.go(c.key), s = tokens(h), plain = c.assets.filter(a => ["covered", "nothing bridged"].includes(a.status)); want(!/Nothing Bridged</.test(h), "the old heading"); if (!plain.length) { want(!s, c.key + ": an empty section"); continue; } n++;
        want(isOpen(h.replace('class="tokens" ', ""), "tokens of " + c.key) === false && s.includes(`<summary data-summary="tokens of ${c.key}"><h3 class="sans">Tokens - Balanced (${plain.length})</h3></summary>`), `${how} ${c.key}: ${s.slice(0, 200)}`);
        want(count(h, /data-coins="1"/g) === 1 && s.includes('data-coins="1"') && s.includes("coins-note") && count(s, /class="coin-name"/g) === plain.length && plain.every(a => s.includes(`<strong>${a.name}</strong>`)), `${how} ${c.key}: rows`); }
      want(n > 4, "sections " + n); }
    want(/\.tokens summary \{ cursor: pointer; padding: 12px 0;/.test(CSS) && /\.tokens summary:focus-visible \{ outline: 3px/.test(CSS) && !/\.tokens[^{]*\{[^}]*(list-style|display: (none|flex|block))/.test(CSS), "style");
    const odd = await open({ reply: file(d => { d.chains[0].key = `a"><i\u202e`; }) }); const o = odd.go(`a"><i\u202e`); want(tokens(o).length > 0 && !/\u202e|<i\b/.test(o), "a key broke out");
  });
  await check("TK2", "the section stays as the reader left it over a reload, a new file, a failed load and the page's own timer, on that chain only; opening it fits the names to the width", async want => {
    for (const later of [0, 3600e3]) { const p = await open({ hash: "#alder" }), is = () => /<details class="tokens" [^>]*open="open">/.test(p.html()); p.now += later; p.clockOnly(); want(!is(), "open at first");
      const redrawn = async (on, n = 0) => { const next = file(d => { d.generated = `2026-12-24T12:01:${30 + n}Z`; d.chains[0].name = "Alder " + n; }); for (const f of [() => p.reload(), () => p.reload(next), () => p.reload("down"), () => { p.now += 61e3; p.clockOnly(); p.inside.render(); }]) { await f(); want(is() === on, `${on ? "closed" : "opened"} by a redraw: ${f}`); } };
      await redrawn(false, 1); let fits = 0; const real = p.app.querySelectorAll; p.app.querySelectorAll = s => { if (s === "[data-coins]") fits++; return real(s); }; turn(p, "tokens of alder", true); want(fits === 1, "not fitted when opened"); p.app.querySelectorAll = real;
      await redrawn(true, 2); p.go("birch"); want(!is(), "another chain's section opened with it"); p.go("alder"); turn(p, "tokens of alder", false); await redrawn(false, 3); }
  });
  await check("TK3", "no token that is short, unresolved, in flight, short with a cause or not read is inside the section: each has its own block outside it, in sight; what is inside is balanced or has nothing bridged", async want => {
    const p = await open(); let outside = 0; for (const c of SAMPLE.chains) { const h = p.go(c.key), s = tokens(h), rest = h.replace(s, ""); for (const a of c.assets.filter(x => !["covered", "nothing bridged"].includes(x.status))) { outside++; want(!s.includes(`<strong>${a.name}</strong>`) && block(rest, a.name), `${c.key} ${a.name}`); }
      want([...s.matchAll(/class="sans coin-status">([^<]*)</g)].every(m => ["balanced", "balanced, tx fees", "nothing bridged"].includes(m[1])) && !/asset-block|class="stamp|alarm-box/.test(s), c.key + ": something else inside"); }
    want(outside >= 5 && block(p.go("birch"), "Pebble") && !tokens(p.html()).includes("Pebble") && block(p.go("elm"), "ELM") && !tokens(p.html()), "the short and the unresolved one: " + outside);
  });

  // ---- the watchers. `list` is the closed table of a chain page, `box` the whole part about them, `line` the sentence of the front page
  const WATCHED = SAMPLE.chains.filter(c => c.watchers.count !== null), wbox = h => (h.match(/<section class="watch-box sans">[^]*?<\/section>/) || [""])[0], wlist = h => (h.match(/<details class="watch-list"[^]*?<\/details>/) || [""])[0], wline = h => text((h.match(/<p class="watch-line sans">[^]*?<\/p>/) || [""])[0]);
  const wtile = h => text((h.match(/<div class="stat-label">Watchers registered<\/div>[^]*?(?=<div style="margin-top:10px">)/) || [""])[0]), wopen = h => /^<details class="watch-list" data-more="[^"]*" open="open">/.test(wlist(h));
  const beforeThem = d => { delete d.bridge.watchers; d.chains.forEach(c => { c.watchers = { count: null, source: "not read" }; }); };
  await check("WA1", "the tile of a chain page has the number registered, how many must agree and the source; a chain that was not read says so with the reason, and no number", async want => {
    const p = await open(); want(WATCHED.length === 8, "the sample");
    for (const c of WATCHED) { const w = c.watchers, t = wtile(p.go(c.key)); want(t === `Watchers registered ${w.count} ${w.must_agree} must agree ${w.source}`, c.key + ": " + t); }
    const h = p.go("juniper"); want(wtile(h) === "Watchers registered Not read The repo box says 5 watchers, and 4 collateral boxes were found." && text(wbox(h)) === "Locked by watchers Not read" && !wlist(h), wtile(h) + " | " + text(wbox(h)));
    const none = await open({ hash: "#alder", reply: file(d => { const w = d.chains[0].watchers; w.count = 0; w.must_agree = 2; w.list = []; }) }); want(/^Watchers registered 0 2 must agree/.test(wtile(none.html())) && !wlist(none.html()), "nobody registered");
  });
  await check("WA2", "Locked by watchers has the two collaterals, the RSN for permits and the dollars with whose prices they are, apart from the reserves; without a price it says so", async want => {
    const p = await open();
    for (const c of WATCHED) { const l = c.watchers.locked, h = p.go(c.key), t = text(wbox(h).replace(/<details[^]*/, "")); want(t.startsWith(`Locked by watchers RSN collateral ${l.rsn_collateral.short} ERG collateral ${l.erg_collateral.short} RSN for permits ${l.rsn_for_permits.short} In dollars ${l.value.text} at today's prices `) && /no part of the custody or of what is owed\./.test(t), c.key + ": " + t);
      for (const k of ["rsn_collateral", "erg_collateral", "rsn_for_permits"]) want(wbox(h).includes(shownAs(l[k])), `${c.key} ${k}: not exact for the pointer`); want(count(h, /Locked by watchers/g) === 1 && !/Locked by/.test(h.split('class="watch-box')[0]), "place"); }
    want(/\.watch-box \{ border: 1\.5px dashed/.test(CSS), "not set apart");
    const part_ = await open({ hash: "#alder", reply: file(d => { Object.assign(d.chains[0].watchers.locked.value, { complete: false, assets_unpriced: 1 }); d.chains[0].watchers.list.forEach(r => { r[5] = null; }); d.chains[1].watchers.locked.value = null; }) }); want(/In dollars at least \$[\d,.]+ \(1 unpriced\)/.test(text(wbox(part_.html()))) && count(wlist(part_.html()), /no price/g) === 6, "one price missing"); want(/In dollars Not known no price/.test(text(wbox(part_.go("birch")))), "no price");
  });
  await check("WA3", "no figure of the reserves changes when the figures of the watchers do: without their own parts the pages are the same to the letter", async want => {
    const rest = h => h.replace(wbox(h), "").replace(/<p class="watch-line[^]*?<\/p>/, "").replace(/<div><div class="stat-label">Watchers registered<\/div>[^]*?(?=<div style="margin-top:10px">)/, ""), usd = { usd: "999999999.00", text: "$999,999,999.00", complete: true, assets_unpriced: 0 };
    const a = await open(), b = await open({ reply: file(d => { d.bridge.watchers = { ...d.bridge.watchers, registrations: 9999, value: usd, value_whole: "$999,999,999", rsn: { text: "888,888,888.000", short: "888,888,888.0" } }; for (const c of d.chains) if (c.watchers.count !== null) { c.watchers.locked.value = usd; c.watchers.locked.erg_collateral = { text: "777,777,777.000000000", short: "777,777,777.0" }; c.watchers.must_agree = 77; } }) });
    for (const v of ["", ...SAMPLE.chains.map(c => c.key)]) { const x = a.go(v), y = b.go(v); want(rest(x) === rest(y) && !/999,999,999|777,777,777|888,888,888/.test(rest(y)), v + ": the reserves have some of it"); want(v === "juniper" || x !== y, v + ": nothing changed, so nothing was checked"); }
  });
  await check("WA4", "the list is closed on a fresh load, headed Watchers with its number, has one row for each watcher in the order of the permits, and short figures with the exact ones for the pointer", async want => {
    for (const later of [0, 3600e3]) { const p = await open(); p.now += later; p.clockOnly();
      for (const c of WATCHED) { const w = c.watchers, s = wlist(p.go(c.key)), rows = s.split("<tbody>")[1].split("</tbody>")[0].split("<tr>").slice(1); want(!wopen(p.html()) && s.includes(`<summary data-summary="watchers of ${c.key}"><h3 class="sans">Watchers (${w.count})</h3></summary>`), c.key + ": the heading, or open");
        want(rows.length === w.count && rows.every((r, i) => r.startsWith(`<td><span class="mono">${w.list[i][0]}</span></td>`)), c.key + ": rows"); const permits = w.list.map(r => Number(r[1])); want(permits.every((n, i) => !i || n <= permits[i - 1]), c.key + ": order");
        w.list.forEach((x, i) => { for (const n of [1, 3, 4]) { const all = x[n].replace(/^\d+/, d => d.replace(/\B(?=(\d{3})+$)/g, ",")), short = p.inside.shortAmount(x[n]); want(rows[i].includes(`<span class="mono"${all === short ? "" : ` title="${all}"`}>${short}</span>`), `${c.key} ${x[0]} column ${n}: ${rows[i]}`); } want(text(rows[i]).endsWith(` $${Number(x[5]).toLocaleString("en-US", { minimumFractionDigits: 2 })}`), "dollars " + text(rows[i])); }); } }
    const h = wlist((await open({ hash: "#alder" })).html()); want([...h.matchAll(/<th(?: [^>]*)?>([^<]*)</g)].map(m => m[1]).join() === "Watcher,Permits (RWT),Reports allowed,RSN locked,ERG locked,$", "columns"); want(!/<a\b|https?:/.test(h), "a link"); want(count(h, /title="/g) >= 6, "no exact figure behind a short one");
    want(h.includes('data-coins="watchers"') && /\.watch-list \.coins-wide \+ \.coins-note \{ display: block;/.test(CSS) && /coins-note">Scroll the table sideways for/.test(h) && /\.watch-list summary \{ cursor: pointer; padding: 12px 0;/.test(CSS) && /\.watch-list summary:focus-visible \{ outline: 3px/.test(CSS), "the phone, or the style");
    for (const change of [w => { w.list.pop(); }, w => { w.count = 7; }, w => { w.list[0][1] = "x"; }, w => { w.list = null; }]) { const t = text(wbox((await open({ hash: "#alder", reply: file(d => change(d.chains[0].watchers)) })).html())); want(/The list of the watchers was not read\./.test(t) && !/Watchers \(/.test(t), "a list that does not fit: " + t); }
  });
  await check("WA5", "the list stays as the reader left it over a reload, a new file, a failed load and the page's own timer, on that chain only, and opening it looks at its width", async want => {
    const p = await open({ hash: "#alder" }), next = n => file(d => { d.generated = `2026-12-24T12:01:${30 + n}Z`; d.chains[0].name = "Alder " + n; });
    const redrawn = async (on, n) => { for (const f of [() => p.reload(), () => p.reload(next(n)), () => p.reload("down"), () => { p.now += 61e3; p.clockOnly(); p.inside.render(); }]) { await f(); want(wopen(p.html()) === on, `${on ? "closed" : "opened"} by a redraw: ${f}`); } };
    await redrawn(false, 1); let fits = 0; const real = p.app.querySelectorAll; p.app.querySelectorAll = s => { if (s === "[data-coins]") fits++; return real(s); }; turn(p, "watchers of alder", true); want(fits === 1, "not looked at"); p.app.querySelectorAll = real;
    await redrawn(true, 2); want(!/<details class="tokens" [^>]*open=/.test(p.html()), "the tokens opened too"); p.go("birch"); want(!wopen(p.html()), "another chain's"); p.go("alder"); want(wopen(p.html()), "forgotten"); turn(p, "watchers of alder", false); await redrawn(false, 3);
  });
  await check("WA6", "the front page has one line on the watchers after the totals and outside their box, whole, for 8 of 9 chains, with a price missing, and not read", async want => {
    const b = SAMPLE.bridge.watchers, said = async change => { const h = (await open({ reply: file(change) })).html(); want(count(h, /watch-line/g) === 1 && h.indexOf("watch-line") > h.indexOf("Completed Transfers") && /<\/section>\s*<p class="watch-line sans">/.test(h), "place"); return wline(h); };
    let t = await said(); want(t === "30 watcher registrations on 8 of 9 chains read. At least $19,786 locked by watchers.", t); want((await open()).html().includes(`title="${b.value.text}">${b.value_whole}</span>`), "the exact value");
    t = await said(d => { d.bridge.watchers.chains_read = 9; d.bridge.watchers.registrations = 237; }); want(t === "237 watcher registrations on 9 chains. $19,786 locked by watchers.", t);
    t = await said(d => { Object.assign(d.bridge.watchers, { chains_read: 9, value: { ...d.bridge.watchers.value, complete: false, assets_unpriced: 1 } }); }); want(/on 9 chains\. At least \$19,786 locked/.test(t), t);
    t = await said(d => { Object.assign(d.bridge.watchers, { chains_read: 9, value: null, value_whole: null }); }); want(t === "30 watcher registrations on 9 chains. The value locked by watchers is not known.", t);
    for (const change of [d => { Object.assign(d.bridge.watchers, { registrations: null, chains_read: 0, value: null }); }, beforeThem]) { t = await said(change); want(t === "Watcher registrations: not read.", t); }
  });
  await check("WA7", "an old reading and an earlier one have their own prices and no colour of a live one; a reading from before these figures draws as not read, on every page", async want => {
    const old = await open(); old.now = NOW + 3600e3; old.clockOnly();
    for (const p of [old, await past_({ search: `?reading=${TWO}` })]) { want(/At least \$19,786 locked by watchers at that day's prices\.$/.test(wline(p.go(""))), "the line: " + wline(p.html())); const h = p.go("alder"); want(/In dollars \$[\d,.]+ at that day's prices/.test(text(wbox(h))) && !/today's prices/.test(h) && !liveLooks(h).length, "the chain page"); }
    want(!/var\(--c-|class="([^"]* )?s-/.test(wbox((await open({ hash: "#alder" })).html())), "a colour of a state");
    for (const later of [0, 3600e3]) { const p = await open({ reply: file(beforeThem) }); p.now += later; p.clockOnly(); for (const c of SAMPLE.chains) { const h = p.go(c.key); want(/masthead/.test(h) && wtile(h) === "Watchers registered Not read" && text(wbox(h)) === "Locked by watchers Not read" && !BAD_WORD.test(text(h)), c.key + ": " + wtile(h)); } }
  });
  await check("WA8", "the sentence on a new contract release stands under the tile and after the line of the front page, raises nothing and is absent without one; hostile values are printed as text", async want => {
    const note = "Rosen published contract release 7.3.0; the watcher figures are read with the ids of 7.2.0 and may be out of date.", plain = await open(), p = await open({ reply: file(d => { d.bridge.watchers.release_note = note; d.chains.forEach(c => { c.watchers.release_note = note; }); }) });
    for (const c of SAMPLE.chains) { const h = p.go(c.key), was = plain.go(c.key); want(wtile(h).endsWith(note) && count(h, /Rosen published/g) === 1 && !/Rosen published/.test(was), c.key + ": " + wtile(h)); want(count(h, /class="stamp|alarm-box|stale-banner/g) === count(was, /class="stamp|alarm-box|stale-banner/g), "an alarm"); } const front = p.go(""), before = plain.go("");
    want(wline(front) === `${wline(before)} ${note}` && count(front, /Rosen published/g) === 1 && !/Rosen published/.test(before) && front.replace(/<p class="watch-line[^]*?<\/p>/, "") === before.replace(/<p class="watch-line[^]*?<\/p>/, ""), "the front page: " + wline(front));
    const unread_ = wline((await open({ reply: file(d => { Object.assign(d.bridge.watchers, { registrations: null, chains_read: 0, value: null, release_note: note }); }) })).html()); want(unread_ === `Watcher registrations: not read. ${note}`, unread_);
    const bad = `"><img src=x onerror=alert(1)>\u202e`, q = await open({ reply: file(d => { const w = d.chains[0].watchers; w.source = w.release_note = bad; w.list[0][0] = bad; w.locked.rsn_collateral = { text: bad, short: bad }; w.locked.value.text = bad; d.chains[7].watchers.read_error = bad; d.bridge.watchers.value.text = d.bridge.watchers.value_whole = d.bridge.watchers.release_note = bad; }) });
    for (const v of ["", "alder", "juniper"]) { const h = q.go(v); want(!/<img|\u202e/.test(h) && h.includes("&lt;img"), v + ": markup"); }
  });
  await check("WA10", "watchers that were not read put no alarm box on a chain page and none on the front page, and the count of open alarms stays", async want => {
    const gone = w => { Object.assign(w, { count: null, source: "not read", must_agree: null, reports_allowed: null, permits: null, locked: null, read_error: "The list of its boxes did not come whole.", list: null }); };
    const alarmsOf = h => text((h.match(/<div class="top-notes sans">[^]*?<\/div>/) || [""])[0]) + count(h, /class="alarm-box/g), plain = await open();
    for (const some of [["alder"], SAMPLE.chains.map(c => c.key)]) {
      const p = await open({ reply: file(d => { d.chains.filter(c => some.includes(c.key)).forEach(c => gone(c.watchers)); }) }), h = p.go("alder");
      want(wtile(h) === "Watchers registered Not read The list of its boxes did not come whole." && !/alarm-box|open alarm/.test(h), `${some.length} not read: an alarm on the chain page`);
      want(alarmsOf(p.go("")) === alarmsOf(plain.go("")) && /^2 open alarms/.test(alarmsOf(p.html())), `${some.length} not read: ${alarmsOf(p.html())}`); }
    const none = await open({ reply: file(d => { d.alarms = []; d.bridge.alarms_count = 0; d.chains.forEach(c => gone(c.watchers)); }) }); want(/^0 open alarms/.test(alarmsOf(none.html())) && !/alarm-box/.test(none.html()), "without any alarm: " + alarmsOf(none.html()));
  });
  await check("WA9", "nothing the page says about watchers claims that they run, or who they are", async want => {
    const p = await open(); let all = wline(p.html()); for (const c of SAMPLE.chains) { const h = p.go(c.key); all += " " + wtile(h) + " " + text(wbox(h)); }
    want(all.length > 2000 && !/\b(online|active|offline|people|persons?|operators?|owners?|staked?)\b/i.test(all), "a word: " + (all.match(/\b(online|active|offline|people|persons?|operators?|owners?|staked?)\b/i) || [])[0]);
    want(count(all, /It does not say that it is running\./g) === WATCHED.length, "what registered means");
  });

  await check("FW1", "the short address leads to the page with the chain and a well-formed ?reading= as they are, and with no other query", async want => {
    const root = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8"), code = root.slice(root.indexOf("<script>") + 8, root.indexOf("</script>"));
    const to = (search, hash = "") => { let url = null; vm.runInNewContext(code, { location: { search, hash, replace: u => { url = u; } } }); return url; };
    want(to("") === "dashboard/" && to("", "#firo") === "dashboard/#firo", "plain"); want(to(`?reading=${TWO}`, "#firo") === `dashboard/?reading=${TWO}#firo` && to(`?reading=${TWO}`) === `dashboard/?reading=${TWO}`, "the reading is dropped: " + to(`?reading=${TWO}`, "#firo"));
    for (const v of ["?preview", "?reading=", "?reading=../x", `?reading=${TWO}&x=1`, `?a=1&reading=${TWO}`, `?reading=${TWO}\n`, `?reading=${TWO.toLowerCase()}`, "?reading=https://evil.example/x"]) want(to(v, "#firo") === "dashboard/#firo", "passed on: " + v);
  });

  // The recent transfers: the list over the cards, the counts on each card, and the page with all of them
  const MOVES = SAMPLE.recent_transfers, moves = change => realChains(d => { if (change) change(d.recent_transfers, d); });
  const noLogo = h => h.replace(/<svg[^]*?<\/svg>/g, "");
  const listed = h => [...h.matchAll(/<a class="move" href="#transfer-(\d+)" data-transfer="\1">([^]*?)<\/a>/g)].map(m => ({ n: +m[1], html: m[2], words: text(noLogo(m[2])) }));
  const inTable = h => [...((h.split('<table class="ledger stack moves-table">')[1] || "").split("</table>")[0]).matchAll(/<tbody([^>]*)>([^]*?)<\/tbody>/g)].map(m => {
    const cells = Object.fromEntries([...m[2].matchAll(/<td data-label="([^"]*)">([^]*?)<\/td>/g)].map(c => [c[1], noLogo(c[2])]));
    return { n: +text(cells.Transfer), marked: / data-row="/.test(m[1]), cells, more: text((m[2].match(/<td colspan="8">([^]*?)<\/td>/) || ["", ""])[1]).replace(/ (?=[.,:;])/g, "") }; });
  const rowOf = (h, n) => inTable(h).find(r => r.n === n), movesPart = h => h.slice(h.indexOf('<section class="moves sans">'), h.indexOf('<section class="grid">'));
  const corner = (h, name) => { const c = h.split('<div class="card-cell"').slice(1).find(x => x.includes(`>${name}</h2>`)); return c ? [...c.split('<div class="card-counts sans">')[1].split("</div>")[0].matchAll(/<a href="#([^"]*)" data-counts="\1" title="([^"]*)" aria-label="([^"]*)">([^]*?)<\/a>/g)].map(m => ({ to: m[1], title: m[2], label: m[3], html: m[4], words: text(m[4]) })) : []; };
  const amber = h => [...h.matchAll(/<span class="t-slow(?: t-tag)?">((?:<span[^>]*>[^<]*<\/span>|[^<])*)<\/span>/g)].map(m => text(m[1]));
  const TRIGGER = "Trigger, UTC", sourcesOf = h => text((h.split('data-more="transfer-sources"')[1] || "").split("</details>")[0]).replace(/ (?=[.,:;])/g, ""), EARLIER = "20261224T090000Z";
  // An earlier reading of 24 December, 09:00, chosen in the address, with the transfers of the sample.
  const earlierMoves = (change, more) => { const kept = moves(change), t = Date.parse("2026-12-24T09:00:00Z"), z = ms => new Date(ms).toISOString().replace(".000", ""); Object.assign(kept, { read_from: z(t - 6e4), read_to: z(t), generated: z(t + 1e4), valid_until: z(t + 72e5) });
    return open({ search: `?reading=${EARLIER}`, reply: moves(), readings: { schema: 1, readings: [{ time: z(t), file: EARLIER + ".json", verdict: "short", alarms: 2 }] }, kept: { [EARLIER]: kept }, ...more }); };
  const moveOnly = (n, change) => moves(b => { b.transfers = b.transfers.filter(r => r.event === n); if (change) change(b.transfers[0], b); });
  await check("TR1", "the list stands over the cards: slow ones first, then the newest, ten at most, no stopped one, and one link under it to all of them", async want => {
    const h = (await open({ reply: moves() })).html(), got = listed(h).map(r => r.n), rows = MOVES.transfers.filter(r => r.state !== "stopped"), order = [...rows.filter(r => r.state === "slow"), ...rows.filter(r => r.state !== "slow")].map(r => r.event);
    want(rows.length > 10 && got.length === 10 && got.join() === order.slice(0, 10).join(), "order " + got); want(got.slice(0, 6).join() === "90449,90445,90443,90440,90439,90436" && got.slice(6, 9).join() === "90434,90431,90452", "slow first");
    want(h.indexOf('class="moves ') > h.indexOf('class="top-notes') && h.indexOf('class="moves ') < h.indexOf('<section class="grid">'), "place"); want(count(movesPart(h), /<a href="#transfers"/g) === 1 && text(movesPart(h)).endsWith(" All transfers"), "link");
    const few = (await open({ reply: moves(b => { b.transfers = b.transfers.slice(0, 3); }) })).html(); want(listed(few).map(r => r.n).join() === "90452,90451,90450", "three"); const none = (await open({ reply: moves(b => { b.transfers = []; }) })).html(); want(!listed(none).length && /No transfers in the last 72 hours\. All transfers/.test(text(none)), "none");
    const stopped = (await open({ reply: moveOnly(90441) })).html(); want(!listed(stopped).length && text(movesPart(stopped)) === "Newest transfers All transfers", "only a stopped one: " + text(movesPart(stopped)));
  });
  await check("TR2", "a line of the list has the number, from and to with their logos and colours, the short amount with its token, the time of the deposit in UTC and the state", async want => {
    const p = await open({ reply: moves() }), r = listed(p.html()).find(x => x.n === 90445), look = p.inside.CHAIN_LOOKS;
    want(r.words === "90445 N-ergo → N-binance 22.4 ALD deposit 24 Dec 02:32 UTC slow 9.4 h", r.words); want(r.html.includes(`background:${look.ergo.color}`) && r.html.includes(`background:${look.binance.color}`) && count(r.html, /<svg /g) === 2, "logos"); want(r.html.includes('title="22.400000000">22.4</span>'), "exact amount");
  });
  await check("TR3", "each state has its own words with its hours, on the list and in the table; a paid one that took more than the limit says slow behind it, one of exactly the limit does not; one paid in the window and deposited before it is drawn like any other", async want => {
    const say = { 90452: "active 0.4 h", 90449: "slow 3.4 h", 90450: "processed in 0.9 h", 90448: "processed in 4.3 h (slow)", 90446: "not read", 90441: "stopped", 90430: "processed in 40.2 h (slow)" };
    for (const n of Object.keys(say)) { const p = await open({ reply: moveOnly(+n) }), l = listed(p.html()); want(n === "90441" ? !l.length : l[0].words.endsWith(" UTC " + say[n]), n + ": " + (l[0] || {}).words); const s = text(rowOf(p.go("transfers"), +n).cells.State); want(s === say[n], n + " in the table: " + s); }
    const p = await open({ reply: moveOnly(90448, r => { r.seconds = 10800; r.hours = "3.0"; }) }); want(listed(p.html())[0].words.endsWith("processed in 3.0 h"), listed(p.html())[0].words);
  });
  await check("TR4", "amber is only on what is slow and only on a live reading; no part of this has the red or any other state colour; the amber reaches a contrast of 4.5 in light and dark", async want => {
    const p = await open({ reply: moves() }), main = p.html(), page = p.go("transfers"), all = [...amber(main), ...amber(page)];
    want(all.length > 20 && all.length === count(main + page, /class="t-slow/g) && all.every(x => /^\(?(slow [\d.]+ h|\d+ slow|slow|\d+ older, slow)\)?$/.test(x)), "amber on " + all); want(!/t-slow/.test(listed(main).find(r => r.n === 90452).html), "active is amber");
    want(corner(main, "N-bitcoin")[0].html.includes('<span class="t-quiet">0 slow</span>') && corner(main, "N-ergo")[0].html.includes('<span class="t-slow">3 slow</span>'), "zero grey, more amber");
    const rules = [...CSS.replace(/\/\*[^]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(m => /\.(move|moves|t|route|card-c(?!ustody))[-\w]*\b/.test(m[1]) && /\.(moves?\b|move-|moves-|t-|route|card-cell|card-counts)/.test(m[1])), red = rules.filter(m => /--(c|bg)-(?!slow)|#[0-9a-f]{3}|\bred\b/i.test(m[2]));
    want(rules.length > 25 && !red.length, `${rules.length} rules, a state colour: ` + red.map(m => m[1].trim())); want(rules.filter(m => /--(bg-)?slow/.test(m[2])).map(m => m[1].trim()).join() === ".t-slow,.t-tag", "amber elsewhere");
    const v = k => [...CSS.matchAll(new RegExp(`--${k}: (#\\w{6});`, "g"))].map(m => m[1]); want(v("slow").join() === "#854d0e,#facc15" && v("bg-slow").join() === "#fefce8,#2a2410", "the two ambers, light and dark: " + v("slow") + " on " + v("bg-slow")); v("slow").forEach((c, i) => { for (const b of ["bg-slow", "bg-short", "bg-unresolved", "bg-in-flight", "bg-not-read", "bg", "paper"]) want(contrast(c, v(b)[i]) >= 4.5, `${c} on ${b}`); });
    want(![...movesPart(main).matchAll(/class="([^"]*)"/g)].some(m => /\b[sv]-|alarm/.test(m[1])), "the look of a state or an alarm"); p.go(""); p.now = NOW + 3600e3; const old = p.clockOnly(); want(listed(old).length === 10 && !/t-slow|t-tag/.test(old) && listed(old)[0].words === listed(main)[0].words, "amber on an old reading"); want(!/t-slow/.test(p.go("transfers")) && /Last reading/.test(p.html()), "amber on the old page");
  });
  await check("TR5", "a card has two lines, sent from its chain and to be received on it; a transfer from firo to ethereum is in firo's out and ethereum's in and nowhere else; what the three counts leave out is on the card too", async want => {
    const zero = { active: 0, slow: 0, processed: 0, processed_late: 0, not_read: 0, slow_older: 0 };
    const h = (await open({ reply: moveOnly(90450, (r, b) => { r.from = "firo"; r.to = "ethereum"; b.counts.forEach(c => { c.from = { ...zero, processed: +(c.chain === "firo") }; c.to = { ...zero, processed: +(c.chain === "ethereum") }; }); }) })).html();
    for (const k of REAL_KEYS) { const [out, into] = corner(h, "N-" + k); want(out.words === `out 0 active | 0 slow | ${+(k === "firo")} processed` && into.words === `in 0 active | 0 slow | ${+(k === "ethereum")} processed`, `${k}: ${out.words} / ${into.words}`); want(out.to === `transfers-out-${k}` && into.to === `transfers-in-${k}` && out.title === `Sent from N-${k}, last 72 hours` && into.title === `To be received on N-${k}, last 72 hours` && out.label === `${out.title}: 0 active, 0 slow, ${+(k === "firo")} processed`, k + " link"); }
    const full = (await open({ reply: moves() })).html(); want(corner(full, "N-ergo")[0].label === "Sent from N-ergo, last 72 hours: 1 active, 3 slow, 3 processed (1 slow), 1 not read", "for a screen reader: " + corner(full, "N-ergo")[0].label); for (const c of MOVES.counts) { const got = corner(full, "N-" + c.chain); for (const [i, w] of [[0, "from"], [1, "to"]]) { const n = c[w], more = [n.not_read && `${n.not_read} not read`, n.slow_older && `${n.slow_older} older, slow`].filter(Boolean).join(" | "); want(got[i].words === `${i ? "in" : "out"} ${n.active} active | ${n.slow} slow | ${n.processed} processed${n.processed_late ? ` (${n.processed_late} slow)` : ""}${more ? " " + more : ""}`, c.chain + ": " + got[i].words); } }
    want(cards(full) === 9 && full.includes('<div class="card-cell" style="--lines:3">') && !/<a\b/.test(card(full, "N-ergo")) && !card(full, "N-ergo").includes("card-counts"), "a link inside a link, or the room for the lines"); want(/calc\(var\(--lines\) \* 24px \+ 10px\)/.test(CSS) && /\.card-counts \{[^}]*line-height: 24px/.test(CSS), "the room and the lines differ");
  });
  await check("TR6", "#transfers has every transfer in one table, also the stopped one, with its figures, its times and short ids that lead to the explorer of the right chain; what was left out is named under it", async want => {
    const p = await open({ reply: moves(), hash: "#transfers" }), h = p.html(), rows = inTable(h); want(/<h1>Transfers<\/h1>/.test(h) && !cards(h) && rows.map(r => r.n).join() === MOVES.transfers.map(r => r.event).join(), "rows " + rows.map(r => r.n));
    want(text(h).includes("Last 72 hours: 2 active | 7 slow | 7 processed (2 slow) | 1 not read | 1 older, slow | 1 older, paid in these hours | 1 stopped"), "counts: " + text(h).slice(0, 300));
    { const paid = rows.filter(r => MOVES.transfers.find(x => x.event === r.n).state === "processed").length; want(paid === 8, "the line adds up to the rows: 7 processed and 1 older and paid are the " + paid + " processed rows"); const none = text((await open({ hash: "#transfers", reply: moves(b => { b.transfers = b.transfers.filter(r => r.event !== 90430); }) })).html()); want(!/older, paid/.test(none), "no older paid one, no such words"); } want(text(h).includes("Left out: transfer 90447, from or to a chain that this monitor does not know"), "left out");
    for (const none of [null, undefined]) { const t = text((await open({ hash: "#transfers", reply: moves(b => { b.left_out = [{ event: none, why: "its event number is no whole number" }]; }) })).html()); want(t.includes("Left out: a transfer without a number, its event number is no whole number") && !/transfer (null|undefined|—)/.test(t), "left out without a number"); }
    const at = { ergo: "https://ergexplorer.com/transactions/", bitcoin: "https://mempool.space/tx/", firo: "https://chainz.cryptoid.info/firo/tx.dws?", binance: "https://bscscan.com/tx/" };
    for (const [n, col, chain, part] of [[90448, "Deposit, UTC", "ergo", "deposit"], [90448, "Payout, UTC", "bitcoin", "payout"], [90448, "Trigger, UTC", "ergo", "trigger"], [90433, "Deposit, UTC", "firo", "deposit"], [90433, "Trigger, UTC", "ergo", "trigger"], [90435, "Deposit, UTC", "binance", "deposit"]]) { const id = MOVES.transfers.find(r => r.event === n)[part].tx, c = rowOf(h, n).cells[col]; want(c.includes(`<a href="${at[chain]}${id}${chain === "firo" ? ".htm" : ""}" target="_blank" rel="noopener noreferrer"`) && c.includes(`>${id.slice(0, 10)}…</a>`) && /^\d+ Dec \d\d:\d\d /.test(text(c)), n + col + ": " + c); }
    want(!text(h).match(/[0-9a-f]{20}/), "a whole id in sight"); want(text(rowOf(h, 90448).cells.Amount) === "0.0125 CED" && text(rowOf(h, 90448).cells["Amount due"]) === "0.0121 CED" && text(rowOf(h, 90452).cells["Trigger, UTC"]) === "none yet" && text(rowOf(h, 90452).cells["Payout, UTC"]) === "—", "cells"); want(rowOf(h, 90441).more === "The Rosen API gives it the status Invalid", "note");
    want(rowOf(h, 90440).more.endsWith("A payout of it was seen that is not confirmed yet") && !/not confirmed yet/.test(p.go("")), "the note of one that may be paid, on this page only"); p.go("transfers");
    // A trigger the file does not give: whether nobody read them, or it is not there yet, or it is only not known. A file from before the field says nothing of the first.
    for (const [read, open_, other] of [[true, "none yet", "not known"], [undefined, "none yet", "not known"], [false, "not read", "not read"]]) { const t = (await open({ hash: "#transfers", reply: moves(b => { if (read === undefined) delete b.triggers_read; else b.triggers_read = read; b.transfers.forEach(r => { if (r.event !== 90433) r.trigger = null; }); }) })).html();
      for (const r of MOVES.transfers) { const got = text(rowOf(t, r.event).cells[TRIGGER]); want(r.event === 90433 ? /^22 Dec 05:05 /.test(got) : got === (["active", "slow"].includes(r.state) ? open_ : other), `${r.state}, triggers_read ${read}: ${got}`); } }
    const bad = await open({ hash: "#transfers", reply: moveOnly(90451, r => { r.deposit.tx = `"><img src=x>`; }) }); want(!/<img/.test(bad.html()) && !/<a /.test(rowOf(bad.html(), 90451).cells["Deposit, UTC"]), "a bad id is a link");
  });
  await check("TR7", "#transfer-NUMBER opens the page at that transfer, marked, scrolled to and with the focus, on load and from the list; it does not scroll again on a reload; one that is not there is said to be missing", async want => {
    const p = await open({ reply: moves(), hash: "#transfer-90445" }), marked = () => inTable(p.html()).filter(r => r.marked).map(r => r.n).join(), row = () => p.find("[data-row]")[0];
    want(marked() === "90445" && row().scrolled && p.doc.activeElement === row(), "on load: " + marked()); want(rowOf(p.html(), 90445).more.endsWith("Read from: deposit: chain read, an invented source; trigger: our own table of Ergo; hot wallet: chain read, an invented source, holds 0.8400 FIR, needs 0.0052 for the chain fee") && count(p.html(), /Read from:/g) === 1, "its sources: " + rowOf(p.html(), 90445).more); await p.reload(moves(b => { b.transfers[0].hours = "0.5"; })); want(!row().scrolled && p.doc.activeElement === row(), "after a reload");
    p.go(""); want(p.doc.activeElement && p.doc.activeElement.getAttribute("data-transfer") === "90445", "focus on the way back"); p.go("transfer-90441"); want(marked() === "90441" && row().scrolled, "a stopped one from an address"); p.go("transfers"); want(marked() === "" && p.doc.activeElement === p.find("h1")[0], "all of them");
    want(/Transfer 5 is not in this list\./.test(p.go("transfer-5")) && inTable(p.html()).length === MOVES.transfers.length, "a missing one"); for (const v of ["transfer-", "transfer-x", "transfer-1x", "transfersx", "transfers-out-nowhere", "transfers-up-firo"]) want(cards(p.go(v)) === 9 && p.location.hash === "", v);
    const c = await open({ hash: "#transfers", reply: realChains(d => { d.chains[0].key = "transfers"; }) }); want(/<h1[^>]*>N-ergo/.test(c.html()), "a chain with that key does not open");
  });
  await check("TR8", "the link of a count opens the transfers of that chain in that direction only, with a way to the other direction and to all", async want => {
    const p = await open({ reply: moves() }); for (const k of REAL_KEYS) for (const [way, f] of [["out", "from"], ["in", "to"]]) { const h = p.go(`transfers-${way}-${k}`); want(inTable(h).map(r => r.n).join() === MOVES.transfers.filter(r => r[f] === k).map(r => r.event).join() && text(h).includes(`Transfers ${way === "out" ? "from" : "to"} N-${k} `), `${way} ${k}`); want(h.includes(`href="#transfers-${way === "out" ? "in" : "out"}-${k}"`) && h.includes('href="#transfers"'), "ways on"); }
    p.go("transfers-in-firo"); p.go(""); want(p.doc.activeElement && p.doc.activeElement.getAttribute("href") === "#transfers-in-firo", "focus on the way back");
    // Each link of a count names its own target, so a reload gives the focus back to the same one.
    for (const [view, href] of [["", "#transfers-out-ergo"], ["", "#transfers-in-firo"], ["", "#transfers"], ["transfers-in-firo", "#transfers"], ["transfers-in-firo", "#transfers-out-firo"]]) { p.go(view); const all = p.find("[data-counts]"); want(new Set(all.map(e => e.getAttribute("data-counts"))).size === all.length && all.every(e => e.getAttribute("href") === "#" + e.getAttribute("data-counts")), "targets of " + view);
      const link = all.find(e => e.getAttribute("href") === href), hours = String(p.draws); link.focus(); await p.reload(moves(b => { b.transfers.forEach(r => { r.hours = hours; }); })); want(p.doc.activeElement && p.doc.activeElement !== link && p.doc.activeElement.getAttribute("href") === href, `focus of ${href} on "${view}" after a reload`); }
  });
  await check("TR9", "a deposit time that is not from the chain says so beside it, whatever the words of its source, and only then; where every number was read is behind one toggle, as the file says it", async want => {
    const p = await open({ reply: moves(b => { b.transfers.find(r => r.event === 90444).deposit.from_chain = false; b.transfers.find(r => r.event === 90444).deposit.source = "the chain shows no block for it"; }), hash: "#transfers" }), h = p.html(); for (const r of inTable(h)) want(/time from Rosen's list/.test(text(r.cells["Deposit, UTC"])) === [90438, 90444].includes(r.n), "" + r.n);
    const s = sourcesOf(h); for (const x of [...Object.values(MOVES.sources), "chain read, an invented source", "the chain shows no block for it", "our own table of Ergo", "our own payout check", "invented-hot-wallet-90445", "Rosen's list 24 Dec 11:58 UTC, payouts 24 Dec 11:59 UTC, hot wallets 24 Dec 12:00 UTC", MOVES.transfers.find(r => r.event === 90445).hot_wallet.fee.source, "holds 1,200.5 ALD, needs 0.0033 for the chain fee; chain fee: the highest", "holds 0.8400 FIR, needs 0.0052 for the chain fee;", "holds 0.0310 CED, needs a chain fee that is not known;", "holds 0.1000 BIR, needs 8.3500: 0.3500 for the chain fee and 8.0000 that goes out with the payouts, with 1 older transfer;", "holds 0.1000 BIR, needs 5.0000 to pay it, and 0.3500 on top for the chain fee;"]) want(s.includes(x), "source missing: " + x); want(!/data-more="transfer-sources" open/.test(h), "open on a fresh load");
    want(count(s, /holds /g) === 6 && !/that goes out/.test(rowOf(h, 90436).more), "the coin beside a wallet without figures, or in the row"); const m = rowOf(p.go("transfer-90436"), 90436).more; want(m.endsWith("hot wallet: chain read, an invented source, holds 0.1000 BIR, needs 8.3500: 0.3500 for the chain fee and 8.0000 that goes out with the payouts, with 1 older transfer"), "the marked row: " + m);
    for (const own of [true, false]) { const l = listed((await open({ reply: moveOnly(90438, r => { r.deposit.from_chain = own; }) })).html())[0]; want(l.html.includes(`<span class="move-time" title="deposit time${own ? "" : " from Rosen's list"}">`) && !/Rosen/.test(l.words), `the time in the list, from the chain ${own}: ${l.html}`); }
  });
  await check("TR10", "the hot wallet of a slow transfer in one line, for each finding; where the coin of the chain is short, against the fee and the coin that goes with the payouts together", async want => {
    const amount = (t, short, decimals = 4) => ({ text: t, short, raw: String(BigInt(t.replace(".", ""))), decimals }), line = async (n, change) => rowOf((await open({ hash: "#transfers", reply: moveOnly(n, r => change && change(r.hot_wallet)) })).html(), n).more;
    const say = async (n, words, change) => { const got = await line(n, change); want(got === words, `${n}: ${got}`); };
    await say(90449, "Hot wallet holds enough to pay it: 48,300.0 BIR, needs 4,059.0"); await say(90445, "Hot wallet holds 12.5 ALD, needs 32.1 with 1 older transfer: needs a top-up"); await say(90436, "Hot wallet holds 0.1000 BIR, needs 8.3500 for the chain fee and the coin that goes with the payouts: needs a top-up");
    await say(90436, "Hot wallet holds 0.1000 BIR, needs 0.3500 for the chain fee: needs a top-up", w => { w.fee.with_payouts = amount("0.000000", "0.0", 6); }); await say(90436, "Hot wallet holds 0.1000 BIR, needs 0.3500 for the chain fee: needs a top-up", w => { delete w.fee.with_payouts; });
    await say(90440, "Hot wallet holds enough DGW: 11,000.0 DGW, needs 8,910.0. The chain fee is not known A payout of it was seen that is not confirmed yet"); await say(90439, "Hot wallet: not read, the hot wallet was not read in this run"); await say(90443, "Hot wallet: not known, the amount due is not known: the token is not known on the receiving chain The amount due is not known: the token is not known on the receiving chain"); await say(90439, "Hot wallet: not read, the hot wallet was not read in this run", w => { delete w.wallet_was_read; });
    // Paid out in the chain's own coin, it also needs what older payouts of tokens take of that coin: those are named beside the fee, and each counts once. For a token they are not in what it needs of the token.
    for (const [same, coin, n] of [[[], [90431], "1 older transfer"], [[90431], [90431, 90430], "2 older transfers"], [[90431], undefined, "1 older transfer"]]) { const h = (await open({ hash: "#transfers", reply: moveOnly(90434, r => { r.hot_wallet.older_unpaid = same; r.hot_wallet.fee.older_unpaid = coin; }) })).html();
      want(rowOf(h, 90434).more === `Hot wallet holds 0.1000 BIR, needs 5.0000 with ${n} and needs 0.3500 BIR on top for the chain fee: needs a top-up` && sourcesOf(h).includes(`needs 5.0000 to pay it, with ${n}, and 0.3500 on top for the chain fee`), `older ones of the coin: ${rowOf(h, 90434).more} / ${sourcesOf(h)}`); }
    await say(90445, "Hot wallet holds 12.5 ALD, needs 32.1 with 1 older transfer: needs a top-up", w => { w.fee.older_unpaid = [90431, 90430]; });
    // A finding without its amounts, or against its own two answers, is no finding.
    for (const [n, change] of [[90449, w => { w.token.holds = null; }], [90449, w => { w.token.needs = { text: "" }; }], [90449, w => { w.token.enough = false; }], [90449, w => { w.fee.enough = false; }], [90449, w => { w.fee.enough = null; }], [90445, w => { w.token.enough = true; }], [90445, w => { w.token.holds.text = null; }], [90436, w => { w.fee.enough = true; }], [90431, w => { w.finding = "fee not known"; }], [90431, w => { w.finding = "not enough"; }]]) {
      const h = (await open({ hash: "#transfers", reply: moveOnly(n, r => change(r.hot_wallet)) })).html(); want(rowOf(h, n).more === "Hot wallet: not read" && !/holds/.test(sourcesOf(h)), `${n}, ${change}: ${rowOf(h, n).more}`); }

    await say(90445, "Hot wallet holds 12.5 ALD, needs 32.1 with 1 older transfer; and 0.0010 FIR, needs 0.0052 for the chain fee: needs a top-up", w => { w.fee.holds = amount("0.0010", "0.0010"); w.fee.enough = false; });
    await say(90436, "Hot wallet holds 900.0 Fern, needs 306.9, and 0.3500 BIR on top for the chain fee: needs a top-up", w => { w.fee.on_top = true; w.fee.with_payouts = null; w.fee.older_unpaid = []; }); await say(90445, "Hot wallet holds 12.5 ALD, needs 32.1 with 1 older transfer and needs 0.0052 FIR on top for the chain fee: needs a top-up", w => { w.fee.on_top = true; w.fee.enough = false; });
    await say(90445, "Hot wallet holds 32.1 ALD, needs 32.1004 with 1 older transfer: needs a top-up", w => { w.token.holds = amount("32.1000", "32.1"); w.token.needs = amount("32.1004", "32.1"); }); await say(90445, "Hot wallet: not read", w => { w.finding = "something else"; w.note = null; });
  });
  await check("TR11", "a file without the block draws no list, no counts and no page of it, and the rest of the front page and every chain page is the same to the letter; so it is when the block was not read, with one line that says so", async want => {
    const a = await open({ reply: moves() }), b = await open({ reply: moves((x, d) => { delete d.recent_transfers; }) }), c = await open({ reply: moves((x, d) => { d.recent_transfers = { ...Object.fromEntries(Object.keys(x).map(k => [k, null])), read_error: "the step <b>gave</b> no result", late_after_hours: 3, window_hours: 72 }; }) });
    const bare = h => h.replace(/<section class="moves sans">[^]*?<\/section>/, "").replace(/<div class="card-cell" style="--lines:\d">/g, "").replace(/<div class="card-counts sans">[^]*?<\/div><\/div>/g, ""), h = b.html();
    want(!/moves|card-cell|card-counts|ransfers: not read|#transfer/.test(h) && cards(h) === 9, "something of it is drawn"); want(bare(a.html()) === h && a.html() !== h, "the front page is another one"); want(bare(c.html()) === h && text(movesPart(c.html())) === "Transfers: not read", "not read: " + text(movesPart(c.html())));
    for (const k of REAL_KEYS) want(a.go(k) === b.go(k) && c.go(k) === b.go(k), k + " is another page"); for (const v of ["transfers", "transfer-90445", "transfers-in-firo"]) want(cards(b.go(v)) === 9 && b.location.hash === "", v); const t = c.go("transfers"); want(/Transfers: not read\. .*the step &lt;b&gt;gave/.test(t) && !inTable(t).length, "the reason: " + text(t));
  });
  await check("TR12", "any one field of the block removed, null, empty or of the wrong kind never stops the page, never shows undefined, null or NaN, and is never a tag", async want => {
    const small = moves(b => { b.transfers = b.transfers.filter(r => [90436, 90448, 90441].includes(r.event)); b.counts = b.counts.slice(0, 2); }), paths = [["recent_transfers"]]; (function walk(v, at) { if (v && typeof v === "object") for (const k of Object.keys(v)) { paths.push([...at, k]); walk(v[k], [...at, k]); } })(small.recent_transfers, ["recent_transfers"]);
    const p = await open({ reply: small }); let n = 0; for (const at of paths) for (const put of ["remove", null, "", {}, [], `"'><img src=x>`, -1]) { const d = clone(small); let o = d; for (const k of at.slice(0, -1)) o = o[k]; const last = at[at.length - 1]; if (put === "remove") { if (Array.isArray(o)) o.splice(last, 1); else delete o[last]; } else o[last] = put;
      p.go(""); await p.reload(d); for (const h of [p.html(), p.go("transfers")]) { n++; want(/masthead/.test(h) && !/stale-banner/.test(h) && !BAD_WORD.test(text(h)) && !/undefined|NaN|\[object|<img/.test(h), `${at.join(".")} = ${JSON.stringify(put)}: ${(text(h).match(/.{0,30}(undefined|null|NaN|\[object).{0,20}/) || [text(h).slice(0, 90)])[0]}`); } } want(n > 1500, "views " + n);
    const key = `"'><img src=x>`, k = await open({ hash: "#transfers", reply: moves(b => { b.sources = { [key]: "an invented source", ...b.sources }; }) }); want(!/<img/.test(k.html()) && k.html().includes("<br>&quot;&#39;&gt;&lt;img src=x&gt;: an invented source"), "the name of a source is a tag");
    const q = await open({ hash: "#transfers", reply: moves(b => { b.transfers.forEach(r => { r.deposit.tx = key; }); }) }); want(!/<img/.test(q.html()) && count(q.html(), /<span title="&quot;&#39;&gt;&lt;img src=x&gt;">/g) === MOVES.transfers.length, "a quote ends the title of a transaction");
  });
  await check("TR13", "amounts of zero read 0.0, no amount has more than four decimals, and the word late is nowhere", async want => {
    const p = await open({ reply: moves(b => { b.transfers.find(r => r.event === 90449).amount = { text: "0.000000", short: "0.0", raw: "0", decimals: 6 }; }) }); want(listed(p.html())[0].words.includes(" 0.0 BIR "), "the list"); want(!longFigures(p.html()).length, "list"); const h = p.go("transfers"); want(text(rowOf(h, 90442).cells["Amount due"]) === "0.0 HAW" && !longFigures(h).length, "the table"); want(!/\blate\b/i.test(text(h) + text(movesPart(p.go("")))), "late");
  });
  await check("TR14", "an earlier reading has its own transfers in no live look, and the built-in sample shows them on its own invented chains", async want => {
    const p = await earlierMoves(null, { hash: "#transfer-90445", reply: moves((x, d) => { delete d.recent_transfers; }) }); want(/You are looking at the reading of/.test(p.html()) && rowOf(p.html(), 90445).marked && !/t-slow/.test(p.html()) && p.find("[data-row]")[0].scrolled, "earlier: " + text(p.html()).slice(0, 120));
    // Its hours end at the reading and not now, and so do those of an old reading.
    const before = /72 hours before this reading/, front = p.go(""); want(text(p.go("transfers")).includes("72 hours before this reading: 2 active") && corner(front, "N-firo")[0].title === "Sent from N-firo, 72 hours before this reading" && !/last 72 hours/i.test(front + p.html()), "the hours of an earlier reading");
    const none = (await earlierMoves(b => { b.transfers = []; })).html(); want(/No transfers in the 72 hours before this reading\. All transfers/.test(text(none)), "none in an earlier one"); const old = await open({ reply: moves(), hash: "#transfers" }); want(/Last 72 hours: /.test(text(old.html()))); old.now = NOW + 3600e3; want(before.test(old.clockOnly()) && !/last 72 hours/i.test(old.html()), "an old one");
    // One from before the list shows its front page and keeps the address, so the way back to the latest leads to the transfer again. An address of nothing is still dropped.
    const without = (x, d) => { delete d.recent_transfers; }, bare = await earlierMoves(without, { hash: "#transfer-90445" }); want(cards(bare.html()) === 9 && bare.location.hash === "#transfer-90445", "the place is lost: " + bare.address()); await bare.pick(""); want(rowOf(bare.html(), 90445).marked && bare.address() === "#transfer-90445", "back at the latest: " + bare.address());
    const lost = await earlierMoves(without, { hash: "#transfers-out-nowhere" }); want(cards(lost.html()) === 9 && lost.location.hash === "", "an address of nothing: " + lost.address());
    const s = await open({ search: "?preview", reply: "404" }), h = s.html(); want(/^90449 B Birch → A Alder /.test(listed(h)[0].words), listed(h)[0].words); want(corner(h, "Alder")[0].words.startsWith("out 1 active | ") && corner(h, "Juniper").length === 2, "counts in the sample"); want(inTable(s.go("transfers")).length === MOVES.transfers.length, "its page");
  });

  const bad = results.filter(r => !r).length;
  console.log(`\n${results.length - bad} PASS, ${bad} FAIL`);
  process.exitCode = bad ? 1 : 0;
})();
