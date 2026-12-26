// Checks for dashboard/index.html. Run from the project folder: node dashboard/check.js [page.html]
// The page's own script runs here with a stand-in document, address, clock and fetch. Nothing goes to the network.
// Exit code 0 only if every check passes.
"use strict";
const fs = require("fs"), path = require("path"), vm = require("vm");
const PAGE = process.argv[2] || path.join(__dirname, "index.html");
const HTML = fs.readFileSync(PAGE, "utf8");
const SAMPLE = JSON.parse(fs.readFileSync(path.join(__dirname, "sample-status.json"), "utf8"));
const SCRIPT = HTML.slice(HTML.indexOf("<script>") + 8, HTML.lastIndexOf("</script>"));
const CSS = HTML.slice(HTML.indexOf("<style>"), HTML.indexOf("</style>"));

const NOW = Date.parse("2026-12-24T12:05:00Z"); // inside the sample's own valid time
const REAL_KEYS = ["ergo", "cardano", "bitcoin", "bitcoin-runes", "ethereum", "binance", "doge", "firo", "handshake"];
const NAMES = SAMPLE.chains.map(c => c.name);
const clone = o => JSON.parse(JSON.stringify(o));
const file = change => { const d = clone(SAMPLE); if (change) change(d); return d; };
const count = (h, re) => (h.match(re) || []).length;
const text = h => h.replace(/<\/?bdi>/g, "").replace(/<[^>]+>/g, " ").replace(/&#39;/g, "'").replace(/\s+/g, " ").trim();
const cards = h => count(h, /class="passport-card v-/g);
const cardStates = h => [...h.matchAll(/class="passport-card v-(\w+)"/g)].map(m => m[1]);
const stamps = h => [...h.matchAll(/class="stamp [^"]*?s-(\w+)/g)].map(m => m[1]);
const blocks = h => h.split('<div class="asset-block ').slice(1).map(b => b.slice(0, b.indexOf("</table>")));
const block = (h, name) => blocks(h).find(b => b.includes(`>${name}</strong>`)) || "";
const card = (h, name) => (h.split('<a class="passport-card ').slice(1).find(c => c.includes(`>${name}</h2>`)) || "").split("</a>")[0];
const top = h => (h.match(/top-verdict"><div class="[^"]*?s-(\w+)/) || [])[1];
const headline = h => text((h.match(/verdict-main">([^]*?)<\/h1>/) || ["", ""])[1]);
// The sample with every chain and asset covered and no alarms.
const calm = change => file(d => {
  d.chains.forEach(c => { c.verdict = "covered"; c.verdict_line = "Covered."; c.assets.forEach(a => { if (a.status !== "nothing bridged") a.status = "covered"; for (const k of ["custody", "balance"]) a[k] = a[k] || { text: "1.0" }; a.circulating = a.circulating || { total: { text: "1.0" }, by_chain: [] }; }); });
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
// answerLate is called, or fails when the page stops waiting), "cut" (the answer breaks off) or {raw:"..."}.
async function open({ search = "", hash = "", reply = file(), history = "404", wait = true } = {}) {
  const els = {}, timers = [], on = {}, asked = [];
  const el = id => els[id] || (els[id] = {
    id, innerHTML: "", handlers: {}, classes: new Set(),
    classList: { add: c => els[id].classes.add(c), remove: c => els[id].classes.delete(c), toggle() {} },
    addEventListener(t, f) { this.handlers[t] = f; }, contains: e => e.owner === els[id] && els[id].parts.includes(e) && els[id].seenIn === els[id].innerHTML,
    querySelectorAll: sel => find(els[id], sel, doc), querySelector: sel => find(els[id], sel, doc)[0] || null
  });
  const doc = { title: "", getElementById: el, querySelectorAll: () => [], addEventListener: (t, f) => { on[t] = f; }, activeElement: null };
  if (/id="preview-toolbar"[^>]*hidden/.test(HTML)) el("preview-toolbar").classes.add("hidden");
  const p = { now: NOW, reply, history, asked, timers, waits: new Map(), scrolls: 0, draws: 0 };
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
      const r = url === "history.json" ? p.history : p.reply; // the same kinds of answer for both files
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
  box.addEventListener = (t, f) => { on[t] = f; };
  box.scrollTo = () => { p.scrolls++; };
  box.history = { replaceState: (a, b, url) => { p.replaced = url; location.hash = (url.match(/#.*/) || [""])[0]; } };
  vm.createContext(box);
  vm.runInContext("var parse = s => JSON.parse(s);", box);
  vm.runInContext(SCRIPT + "\n;globalThis.inside={state,render,SAMPLE_DATA,ORDER_PALETTE,esc,pctNum,part};", box);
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
    go: h => { location.hash = h ? "#" + encodeURIComponent(h) : ""; if (on.hashchange) on.hashchange(); return p.html(); },
    sim: async m => { const b = { getAttribute: () => m }; el("preview-toolbar").handlers.click({ target: { closest: () => b } }); return p.settle(); }
  });
  if (wait) await p.settle();
  return p;
}

const results = [];
async function check(id, says, fn) {
  let why = "";
  const want = (ok, msg) => { if (!ok && !why) why = msg; };
  try { await fn(want); } catch (e) { why = why || "error: " + e.message; }
  results.push(!why);
  console.log(`${why ? "FAIL" : "PASS"} ${id}: ${says}${why ? "\n     why: " + why : ""}`);
}
// Every amount and count text in the file that must not be seen on a stale page.
function figures(d) {
  const out = new Set();
  (function walk(v, k) {
    if (Array.isArray(v)) return v.forEach(x => walk(x, k));
    if (v && typeof v === "object") return Object.keys(v).forEach(x => walk(v[x], x));
    if (["text", "percent", "watchers_percent", "guards_percent", "verdict_line", "read_error"].includes(k) && v && /\d/.test(v)) out.add(String(v));
    if (["count", "transfers_completed"].includes(k) && v > 9) out.add(String(v));
  })([d.bridge, d.chains], "");
  return [...out].filter(s => s.length > 1);
}
const seen = (h, list) => { const t = " " + text(h).replace(/\d{4}-\d\d-\d\dT[\d:.]+Z/g, "") + " "; return list.filter(s => new RegExp("(^|[^\\d.,])" + s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "($|[^\\d])").test(t)); };

(async () => {
  // Item 1
  for (const [id, how] of [["1a", "stale"], ["1b", "failed"]]) {
    await check(id, `${how} data: on every chain page all stamps are NOT READ, no figure from the file is left, traffic, fees, watchers and rewards are dashes`, async want => {
      const d = file(x => { x.alarms = []; }), figs = figures(d), p = await open({ reply: d });
      want(figs.length > 80, "too few figures to look for: " + figs.length);
      if (how === "stale") p.now = NOW + 3600e3; else p.reply = "down";
      await p.reload();
      for (const c of d.chains) {
        const h = p.go(c.key), t = text(h);
        want(t.includes(c.name) && blocks(h).length === c.assets.length, c.key + ": wrong page or missing assets");
        want(c.assets.every(a => /NOT READ/.test(block(h, a.name))), c.key + ": an asset is not NOT READ");
        want(stamps(h).every(s => s === "not_read"), c.key + ": stamps " + stamps(h));
        want(!/unpriced|cause-box|Read Error/.test(h), c.key + ": cause, price or read error left");
        want(!seen(h, figs).length, c.key + ": figures left: " + seen(h, figs));
        want(/Deposits \/ Withdrawals — \/ — Completed Value — Bridge \/ Network Fees — \/ — Watchers —/.test(t), c.key + ": traffic not dashed: " + t.slice(-400));
        want(/Watchers: — Guards: —/.test(t) && !/width:[1-9][\d.]*%/.test(h), c.key + ": rewards not dashed");
        want(/class="stale-banner/.test(h), c.key + ": no banner");
      }
    });
  }
  await check("1c", "stale landing page: nine not-read cards, no figure from the file, not even the number of assets", async want => {
    const d = file(x => { x.alarms = []; }), p = await open({ reply: d }); p.now = NOW + 3600e3;
    const h = await p.reload();
    want(cards(h) === 9 && cardStates(h).every(s => s === "not_read") && stamps(h).every(s => s === "not_read"), "states " + stamps(h));
    want(!seen(h, figures(d)).length, "left: " + seen(h, figures(d)));
    want(!/\d+ assets?\b/.test(text(h)), "asset counts left");
  });
  await check("1d", "open alarms stay listed when stale or failed, on both views, under a heading that gives the last reading's time", async want => {
    for (const bad of ["stale", "failed"]) {
      const p = await open(); if (bad === "stale") p.now = NOW + 3600e3; else p.reply = "404";
      let t = text(await p.reload());
      want(/Open alarms from the last reading \( 2026-12-24T12:00:05Z \)/.test(t), bad + ": no heading");
      want(t.includes(SAMPLE.alarms[0].text) && t.includes(SAMPLE.alarms[1].text), bad + ": alarm lost on landing");
      t = text(p.go("birch"));
      want(/Open alarms for Birch from the last reading \( 2026-12-24T12:00:05Z \)/.test(t) && t.includes(SAMPLE.alarms[0].text), bad + ": alarm lost on the chain page");
      want(!t.includes(SAMPLE.alarms[1].text), bad + ": another chain's alarm shown");
    }
    const p = await open(); want(!/last reading/.test(p.html()), "fresh page says last reading");
  });

  // Item 2
  const isError = h => /could not be shown/.test(h) && /stale-banner/.test(h) && !cards(h) && !stamps(h).length;
  await check("2a", "an error while drawing replaces the page with the could-not-be-shown banner", async want => {
    const p = await open(); want(/s-covered/.test(p.html()), "no good page first");
    p.box.encodeURIComponent = () => { throw new Error("broken"); }; p.now = NOW + 3600e3;
    want(isError(p.clockOnly()), text(p.html()).slice(0, 80)); want(/^Not read/.test(p.live()) && /^Not read/.test(p.doc.title), "title or status line: " + p.live());
    p.box.encodeURIComponent = encodeURIComponent; p.now = NOW;
    want(cards(await p.reload(file())) === 9, "page does not recover with the next good file");
  });
  await check("2b", "a file that cannot be drawn is refused, on the landing page and on a chain page: the last good file's alarms and chains stay", async want => {
    for (const [n, f] of [["an empty asset entry", d => d.chains[0].assets.push(null)], ["a key that cannot be an address", d => { d.chains[1].key = "\ud800"; }]]) for (const hash of ["", "#birch"]) {
      const p = await open({ hash }), h = await p.reload(file(f)), t = text(h);
      want(/DATA LOAD FAILED/.test(t) && stamps(h).every(s => s === "not_read") && t.includes(SAMPLE.alarms[0].text), `${n} ${hash}: ${t.slice(0, 90)}`);
      if (!hash) want(/not in the expected form/.test(t) && cards(h) === 9, n + ": cards " + cards(h));
      want(text(await p.reload("down")).includes(SAMPLE.alarms[0].text), n + ": alarm gone at the next failure");
      want(/s-short /.test(await p.reload(file())), n + ": no recovery");
      want(!cards((await open({ reply: file(f) })).html()), n + " as first file");
    }
  });
  await check("2c", "an open page goes stale by the clock alone, when reloads fail, hang or never run", async want => {
    for (const r of [null, "hang"]) {
      const p = await open(); if (r) { p.reply = r; await p.reload(); }
      want(p.timers.some(t => t.ms <= 5000), "no separate clock timer");
      want(/s-covered/.test(p.clockOnly()), "went stale too early");
      p.now = Date.parse(SAMPLE.valid_until) + 1000;
      const h = p.clockOnly();
      want(/DATA IS STALE/.test(h) && cardStates(h).every(s => s === "not_read"), "still fresh after valid_until");
    }
    const p = await open({ hash: "#birch" }); p.now = Date.parse(SAMPLE.valid_until) + 1000;
    want(stamps(p.clockOnly()).every(s => s === "not_read"), "chain page still fresh");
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
    const paths = []; (function walk(v, at) { if (v && typeof v === "object") for (const k of Object.keys(v)) { paths.push([...at, k]); walk(v[k], [...at, k]); } })(SAMPLE, []);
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
      want(/DATA LOAD FAILED/.test(h) && !cards(h) && !stamps(h).length, s + r + ": " + text(h).slice(0, 80));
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
    const h = await p.reload("down"); want(/RealOne/.test(h) && !/Alder/.test(h) && /DATA LOAD FAILED/.test(h), "sample came back");
  });
  await check("4d", "the preview buttons work: stale, load error and back to normal", async want => {
    const p = await open({ search: "?preview", reply: "404" });
    want(/DATA IS STALE/.test(await p.sim("stale")), "stale"); want(/DATA LOAD FAILED/.test(await p.sim("fail")), "fail");
    want(/s-covered/.test(await p.sim("live")), "live");
  });
  await check("4e", "the built-in sample equals the sample file, value for value", async want => {
    let n = 0; (function walk(a, b, at) { if (a && typeof a === "object") { want(b && typeof b === "object" && Array.isArray(a) === Array.isArray(b) && (!Array.isArray(a) || a.length === b.length), "shape differs at " + at); for (const k of Object.keys(a)) walk(a[k], b[k], at + "/" + k); } else { n++; want(a === b, `${at}: ${a} is not ${b}`); } })((await open()).inside.SAMPLE_DATA, SAMPLE, "");
    want(n > 800, "only " + n + " values compared");
  });
  await check("4f", "the only requests are status.json with cache no-store, once at the start and every 60 seconds, and history.json beside it", async want => {
    const p = await open(); await p.reload(); const own = p.asked.filter(a => a.url !== "history.json"); want(own.length === 2 && own.every(a => a.url === "status.json" && a.cache === "no-store") && p.asked.length === 4, JSON.stringify(p.asked));
    want(p.timers.filter(t => t.ms === 60000).length === 1, "no 60 second timer");
    const named = [...HTML.matchAll(/\b(src|srcset|href|action|poster)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi)].map(m => m[2]).filter(v => !["\"data:,\"", "\"#\"", "\"${esc(chainAddress(c.key))}\""].includes(v));
    want(!named.length && !/url\(|@import|https?:\/\//.test(HTML), "the page names another file or site: " + named);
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
    const evil = `"><img src=x onerror='alert(1)'>;color:red`, keep = new Set(["key", "chain", "verdict", "status", "valid_until"]);
    const d = clone(SAMPLE); (function walk(o) { for (const k of Object.keys(o)) { if (o[k] && typeof o[k] === "object") walk(o[k]); else if (typeof o[k] === "string" && !keep.has(k)) o[k] = evil; } })(d);
    d.chains.forEach(c => { c.order = evil; }); d.chains[1].verdict = evil; d.chains[0].assets[0].status = evil;
    const p = await open({ reply: d }), okAttr = new Set(["class", "style", "title", "href", "data-chain", "data-home", "data-alarm-link", "data-alarm-list"]);
    for (const v of ["", ...SAMPLE.chains.map(c => c.key)]) {
      const h = p.go(v); want(!isError(h) && h.includes("&lt;img"), "view not drawn: " + v); want(!/<img|onerror='/.test(h), "tag got in: " + v);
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
  await check("9", "nine different chain colours by order, dark enough for white text, each away from every state colour", async want => {
    const pal = (await open()).inside.ORDER_PALETTE; want(pal.length === 9 && new Set(pal).size === 9, "not nine");
    const rgb = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255).map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
    const lab = h => { const [r, g, b] = rgb(h), f = Math.cbrt, l = f(.4122214708 * r + .5363325363 * g + .0514459929 * b), m = f(.2119034982 * r + .6806995451 * g + .1073969566 * b), s = f(.0883024619 * r + .2817188376 * g + .6299787005 * b); return [.2104542553 * l + .793617785 * m - .0040720468 * s, 1.9779984951 * l - 2.428592205 * m + .4505937099 * s, .0259040371 * l + .7827717662 * m - .808675766 * s]; };
    const dist = (a, b) => { a = lab(a); b = lab(b); return 100 * Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]); };
    const states = [...CSS.matchAll(/--c-(short|unresolved|not-read|short-exp|covered):\s*(#\w{6})/g)].map(m => m[2]); want(states.length === 10, "state colours " + states.length);
    pal.forEach((c, i) => { const [r, g, b] = rgb(c); want(1.05 / (.2126 * r + .7152 * g + .0722 * b + .05) >= 4.5, c + " too light for white text"); states.forEach(s => want(dist(c, s) >= 10, `${c} near state ${s}`)); if (i) want(dist(c, pal[i - 1]) >= 15, `${c} near ${pal[i - 1]}`); });
  });

  // Items 10, 11
  await check("10", "every bar label sits in the wrap-and-hide holder, so a label that does not fit is hidden whole; the legend names all", async want => {
    want(/\.bar-seg \{[^}]*overflow: hidden[^}]*flex-wrap: wrap/.test(CSS) && /\.bar-seg::before \{[^}]*height: 100%/.test(CSS) && /\.bar-seg > span \{ flex: none/.test(CSS), "rule missing");
    const p = await open(); for (const h of [p.html(), p.go("cedar")]) { want(count(h, /class="bar-seg/g) > 0 && [...h.matchAll(/class="bar-seg[^>]*>([^]*?)<\/div>/g)].every(m => /^<span>[^<]+<\/span>$/.test(m[1].replace(/<\/?bdi>/g, ""))), "bare label"); }
    want(count(p.go(""), /class="leg-item"/g) === 8, "legend");
  });
  await check("11", "alarms name the chain by its name, not its key; a chain not in the file keeps its key", async want => {
    const p = await open({ reply: file(d => { d.alarms[0].chain = "black-walnut"; d.alarms[1].chain = "gone"; }) });
    want(/\( ?Black Walnut · Pebble/.test(text(p.html())) && !/>[^<]*black-walnut/.test(p.html()), "key shown"); want(/\(gone/.test(text(p.html())), "unknown chain lost");
  });

  // The states, the amounts and the loading of the file
  await check("S1", "valid JSON of the wrong shape, and broken JSON, count as a failed load: last good chains not read, or no cards", async want => {
    const bad = { "no chains": file(d => { delete d.chains; }), "chains not a list": file(d => { d.chains = {}; }), "empty chains": file(d => { d.chains = []; }), "no bridge": file(d => { delete d.bridge; }), "schema 2": file(d => { d.schema = 2; }), "no schema": file(d => { delete d.schema; }), "a chain is null": file(d => { d.chains[3] = null; }), "same key twice": file(d => { d.chains[1].key = "alder"; }), "null": { raw: "null" }, "list": { raw: "[]" }, "text": { raw: '"x"' }, "broken": { raw: '{"schema":1,' } };
    for (const k of Object.keys(bad)) {
      const p = await open(); let h = await p.reload(bad[k]);
      want(/DATA LOAD FAILED/.test(h) && /not in the expected form/.test(h) && cards(h) === 9 && cardStates(h).every(s => s === "not_read"), k + " after a good file: " + text(h).slice(0, 80));
      h = (await open({ reply: bad[k] })).html(); want(/DATA LOAD FAILED/.test(h) && !cards(h), k + " as first file");
      h = (await open({ search: "?preview", reply: bad[k] })).html(); want(/DATA LOAD FAILED/.test(h) && !cards(h), k + " in preview drew something");
    }
  });
  await check("S2", "a failed reload keeps the real chains in the not-read look, never the sample, and recovers", async want => {
    const real = file(d => { d.sample = false; d.chains.forEach((c, i) => { c.key = REAL_KEYS[i]; c.name = "Real " + i; }); }), p = await open({ reply: real });
    for (const r of ["down", "404"]) { const h = await p.reload(r); want(cards(h) === 9 && cardStates(h).every(s => s === "not_read") && /Real 0/.test(h) && !/Alder|SAMPLE DATA/.test(h) && /DATA LOAD FAILED/.test(h), r); }
    want(/s-covered/.test(await p.reload(real)), "no recovery");
  });
  await check("S3", "valid_until past, missing, null, not a time or without a time zone is stale", async want => {
    for (const v of ["2026-12-24T12:04:59Z", undefined, null, "", "soon", 9999999999999, "2027", "2027-01-01T00:00:00"]) { const h = (await open({ reply: file(d => { d.valid_until = v; }) })).html(); want(/DATA IS STALE/.test(h) && cardStates(h).every(s => s === "not_read") && stamps(h).every(s => s === "not_read"), String(v)); }
    for (const v of ["2026-12-24T12:05:01Z", "2026-12-24T12:05:01.5+00:00"]) want(!/stale-banner/.test((await open({ reply: file(d => { d.valid_until = v; }) })).html()), "fresh time refused " + v);
    for (const v of ["2026-12-24T12:05:01Z", "2026-12-24T12:05:00Z"]) { const p = await open({ reply: file(d => { d.valid_until = v; }) }); p.now = Date.parse(v) + 500; want(/DATA IS STALE/.test(p.clockOnly()), "half a second past " + v); }
    const timed = (r, v) => file(d => { d.read_to = r; d.valid_until = v; });
    for (const [n, r, v] of [["read_to missing", undefined, "2026-12-24T12:30:05Z"], ["read_to null", null, "2026-12-24T12:30:05Z"], ["read_to without a zone", "2026-12-24T12:00:05", "2026-12-24T12:30:05Z"], ["read_to over 5 minutes ahead", "2026-12-24T12:10:01Z", "2026-12-24T12:30:05Z"], ["read two hours ahead", "2026-12-24T14:00:00Z", "2026-12-24T14:30:00Z"], ["valid over 24 hours", "2026-12-24T12:00:00Z", "2026-12-25T12:00:01Z"], ["valid until 2099", "2026-12-20T00:00:00Z", "2099-01-01T00:00:00Z"]]) {
      const h = (await open({ reply: timed(r, v) })).html(); want(/DATA IS STALE/.test(h) && stamps(h).every(s => s === "not_read"), n);
    }
    want(!/stale-banner/.test((await open({ reply: timed("2026-12-24T12:10:00Z", "2026-12-24T12:30:00Z") })).html()), "5 minutes ahead refused");
    want(!/stale-banner/.test((await open({ reply: timed("2026-12-24T12:00:00Z", "2026-12-25T12:00:00Z") })).html()), "24 hours refused");
  });
  await check("S4", "an unknown verdict or status draws as not read, with no covered look and no amounts", async want => {
    for (const w of ["shrot", "constructor", "toString", "Covered", null, undefined, 7]) {
      const p = await open({ reply: file(d => { d.chains[0].verdict = w; d.chains[0].assets[0].status = w; d.chains[1].assets[1].status = w; }) }), h = p.html(), c = card(h, "Alder");
      want(/^v-not_read/.test(c) && /⊘ NOT READ/.test(c) && !/covered/i.test(c) && !/\$/.test(c), w + " card"); want(top((await open({ reply: calm(d => { d.bridge.verdict = w; }) })).html()) === "not_read", w + " bridge stamp");
      want(/Custody: —/.test(text(p.go("alder"))), w + " custody on the chain page");
      const a = p.go("alder"); want(/NOT READ/.test(block(a, "ALD")) && !/\d,\d/.test(block(a, "ALD")) && !/All 4 assets covered/.test(a), w + " asset"); want(/^v-not_read/.test(block(p.go("birch"), "Pebble")), w + " Pebble");
    }
  });
  await check("S5", "the six states each draw with their own symbol, word and border style, in light and dark", async want => {
    const p = await open(), h = p.html(), say = { Birch: "short ▲ SHORT", Elm: "unresolved ◆ UNRESOLVED", Juniper: "not_read ⊘ NOT READ", Dogwood: "short_explained △ SHORT, EXPLAINED", Cedar: "in_flight ◩ IN FLIGHT", Alder: "covered ● COVERED" };
    for (const n of Object.keys(say)) { const [v, ...w] = say[n].split(" "); want(card(h, n).startsWith("v-" + v + '"') && card(h, n).includes(`<span>${w.join(" ")}</span>`), n); }
    const borders = [...CSS.matchAll(/\.v-(\w+) \{ border: ([^;]+);/g)].map(m => m[2]); want(borders.length === 6 && new Set(borders).size === 6, "borders " + borders);
    want(count(CSS, /--c-(short|unresolved|not-read|short-exp|in-flight|covered):/g) === 12, "a state colour is missing in light or dark");
    want(cardStates(h).join() === SAMPLE.chains.map(c => c.verdict).join(), "a card's state differs from the file");
  });
  await check("S6", "null is a dash or words, never zero, and partial totals say at least", async want => {
    const p = await open({ reply: file(d => { d.bridge.owed_value = null; d.bridge.transfers_completed = null; d.chains[3].traffic = null; d.chains[3].rewards = null; d.chains[3].watchers = null; }) }), h = p.html(), t = text(h);
    want(/Custody Value at least \$3,022,729\.34 \(7 unpriced\)/.test(t), "at least"); want(/Owed Value — /.test(t) && /Completed Transfers — at least \$19,612,575\.68/.test(t), "bridge null");
    want(/Custody: —/.test(text(card(h, "Juniper"))) && !/\$|\b0\b/.test(text(card(h, "Juniper"))), "Juniper card");
    const j = text(block(p.go("juniper"), "JUN")); want(/Held in custody Not read Owed \(circulating total\) Not read/.test(j) && !/\$|\d/.test(j), "Juniper asset " + j);
    want(/Withdrawals — \/ — Completed Value — .*Watchers Not read .*Watchers: — Guards: —/.test(text(p.go("dogwood"))), "nulls on a chain page");
  });
  await check("S7", "chains stay in the order given by the order field, whatever their state or place in the file", async want => {
    const h = (await open({ reply: file(d => { d.chains.reverse(); d.chains[0].verdict = "short"; }) })).html(); want([...h.matchAll(/card-name">([^<]+)/g)].map(m => m[1]).join() === NAMES.join(), "order");
  });
  await check("S8", "every amount text is printed exactly as the file gives it, on its own chain page", async want => {
    const p = await open();
    for (const c of SAMPLE.chains) { const h = p.go(c.key); for (const a of c.assets) for (const x of [a.custody, a.circulating && a.circulating.total, a.balance, a.balance_if_owed]) if (x) want(h.includes(`<span class="mono">${x.text}</span>`), `${a.key} ${x.text}`);
      for (const x of [c.traffic.value_completed, c.traffic.bridge_fee_value, c.traffic.network_fee_value, c.custody_value]) if (x) want(h.includes(x.text), c.key + " " + x.text); }
  });
  await check("S9", "the headline is worst first and leaves out states with a count of zero", async want => {
    want(text((await open()).html()).includes("9 chains: 1 short, 1 unresolved, 1 not read, 1 short with the cause established, 1 in flight, 4 covered"), "sample headline");
    const t = text((await open({ reply: file(d => { d.worst_first.reverse(); }) })).html()); want(t.includes("9 chains: 1 short, 1 unresolved, 1 not read"), "the file changed the order");
    want(headline((await open({ reply: calm() })).html()) === "9 chains: 9 covered", "zero shown");
  });
  await check("S10", "alarms: a whole-bridge alarm and one with empty fields both show; a missing alarm list is not taken for none", async want => {
    const p = await open({ reply: file(d => { d.alarms.push({ kind: "DUPLICATE PAYOUT", chain: null, asset: null, since: null, text: "XYZZY" }, { kind: null, chain: null, asset: null, since: null, text: null }); }) }), t = text(p.html());
    want(cards(p.html()) === 9 && /DUPLICATE PAYOUT \(Whole bridge\): XYZZY/.test(t) && /ALARM \(Whole bridge\): —/.test(t), "alarms " + t.match(/Open Alarms.*/));
    want(/no alarm list/.test((await open({ reply: file(d => { delete d.alarms; }) })).html()), "missing list");
  });
  await check("S11", "the nine real chain keys: nine colours, their own badges, and each opens its own page", async want => {
    const badges = ["ERG", "ADA", "BTC", "RUN", "ETH", "BNB", "DOG", "FIR", "HNS"], p = await open({ reply: file(d => d.chains.forEach((c, i) => { c.key = REAL_KEYS[i]; c.name = "N-" + REAL_KEYS[i]; c.badge = badges[i]; })) }), m = [...p.html().matchAll(/class="medallion sans" style="background:([^"]+)">([^<]+)/g)];
    want(new Set(m.map(x => x[1])).size === 9 && m.map(x => x[2]).join() === badges.join(), "medallions"); for (const k of REAL_KEYS) want(new RegExp(`<h1[^>]*>N-${k}</h1>`).test(p.go(k)), k);
  });
  await check("S12", "21 dust and 8 nothing-bridged assets sit in the compact table in words, with no full block", async want => {
    const p = await open({ hash: "#alder", reply: file(d => { const a = d.chains[0].assets; d.chains[0].assets_total = 31; for (let i = 0; i < 20; i++) a.push({ ...clone(a[2]), name: "Dust" + i }); for (let i = 0; i < 7; i++) a.push({ ...clone(a[3]), name: "None" + i }); }) }), h = p.html();
    want(blocks(h).length === 0 && count(h, /<tr><td><strong>/g) === 31, "blocks " + blocks(h).length); want(count(h, />covered, short by dust</g) === 21 && count(h, />nothing bridged</g) === 8, "words");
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
  await check("B1", "a file that disagrees with itself is drawn at its worst state, on cards, stamps, chain pages and in the headline, and says so", async want => {
    const says = h => /The file disagrees with itself\. Each/.test(text(h));
    for (const f of [file, calm]) { const h = (await open({ reply: f() })).html(); want(!/disagrees/.test(h) && !/stale-banner/.test(h), "a sound file is said to disagree"); }
    let p = await open({ reply: file(d => { d.bridge.verdict = "covered"; }) }), h = p.html(); want(top(h) === "short" && says(h), "bridge covered over a short chain");
    p = await open({ reply: calm(d => { d.chains[1].assets[1].status = "short"; d.chains[0].assets[0].status = "shrot"; }) }); h = p.html();
    want(top(h) === "short" && cardStates(h).join() === "not_read,short" + ",covered".repeat(7) && says(h), "assets worse than their chains: " + cardStates(h));
    want(headline(h) === "9 chains: 1 short, 1 not read, 7 covered", "headline " + headline(h));
    want(/The file disagrees with itself/.test(card(h, "Birch")) && !/>Covered\.</.test(card(h, "Birch")) && /Covered\./.test(card(h, "Fir")), "card lines");
    h = p.go("birch"); want(stamps(h)[0] === "short" && /stale-banner[^>]*>⊘ The file disagrees/.test(h) && !/Covered\./.test(text(h)), "chain page"); want(!/disagrees/.test(p.go("fir")), "a sound chain's page says it disagrees");
    p = await open({ reply: calm(d => d.chains.forEach(c => { delete c.assets; })) }); want(top(p.html()) === "not_read" && cardStates(p.html()).every(s => s === "not_read"), "asset lists missing");
    for (const n of [3, 5, "4", null, undefined]) want(cardStates((await open({ reply: calm(d => { d.chains[0].assets_total = n; }) })).html())[0] === "not_read", "assets_total " + n);
    want(cardStates((await open({ reply: calm(d => { d.chains[0].assets = []; d.chains[0].assets_total = 0; }) })).html())[0] === "not_read", "empty asset list");
    for (const st of ["covered", "covered, pending in flight"]) for (const cut of [a => { a.custody = null; }, a => { a.balance = { text: "" }; }, a => { delete a.circulating.total; }]) {
      p = await open({ reply: calm(d => { d.chains[0].assets[0].status = st; cut(d.chains[0].assets[0]); }) }); want(top(p.html()) === "not_read" && cardStates(p.html())[0] === "not_read", st + " without its figures"); h = p.go("alder"); want(/^v-not_read/.test(block(h, "ALD")) && !/\d,\d/.test(block(h, "ALD")), "asset without its figures");
    }
    p = await open({ reply: file(d => { d.chains.splice(1, 1); }) }); h = p.html(); want(cards(h) === 8 && says(h) && !/\b1 short,/.test(headline(h)), "a chain missing from the file: " + headline(h));
    want(top((await open({ reply: calm(d => { d.chains.splice(1, 1); }) })).html()) === "not_read", "calm file with a chain missing");
  });
  await check("B2", "a state count that is missing, of the wrong kind or does not add up gives counts not read, never a headline without that state", async want => {
    for (const v of [null, undefined, "1", 1.5, -1, 0, 2]) want(headline((await open({ reply: file(d => { d.bridge.chains_short = v; }) })).html()) === "9 chains: counts not read", "chains_short " + v);
    want(headline((await open({ reply: file(d => { d.bridge.chains_total = null; }) })).html()) === "— chains: counts not read", "no total");
  });
  await check("B3", "an older file never replaces a newer one: the held file stays, marked failed, until a newer one or a page reload", async want => {
    const old = calm(d => { d.read_to = "2026-12-24T11:40:00Z"; d.generated = "2026-12-24T11:40:10Z"; d.valid_until = "2026-12-24T12:10:00Z"; });
    for (const [n, held, offered] of [["by generated", file(), old], ["by read_to", file(d => { delete d.generated; }), old], ["by read_to, generated bad", file(), { ...old, generated: "soon" }]]) {
      const p = await open({ reply: held }), h = await p.reload(offered), t = text(h);
      want(/DATA LOAD FAILED/.test(t) && /offered is older than the last one read/.test(t) && cardStates(h).every(s => s === "not_read") && t.includes(SAMPLE.alarms[0].text) && t.includes("2026-12-24T12:00:05Z"), n + ": " + t.slice(0, 120));
      want(top(await p.reload(held)) === "short", n + ": the held file is refused when offered again");
      want(top(await p.reload(calm(d => { d.generated = "2026-12-24T12:01:00Z"; d.read_to = "2026-12-24T12:00:50Z"; }))) === "covered", n + ": a newer file is refused");
    }
    want(top((await open({ reply: old })).html()) === "covered", "a page reload does not take the older file");
    const p = await open({ search: "?preview", reply: "404" }); want(!/LOAD FAILED/.test(await p.reload(file())), "the built-in sample counts as a newer file");
  });

  // Alarms, contrast, limits, focus and the status line
  await check("M1", "an empty alarm entry is listed as an alarm and hides nothing else", async want => {
    for (const x of [null, "x", 5, []]) { const p = await open(), h = await p.reload(file(d => { d.alarms = [d.alarms[0], x]; })), t = text(h); want(top(h) === "short" && t.includes(SAMPLE.alarms[0].text) && /ALARM : —/.test(t) && cards(h) === 9, JSON.stringify(x) + ": " + t.slice(0, 80)); want(/<h1[^>]*>Birch/.test(p.go("birch")) && !/ALARM/.test(text(p.html()).replace(/Alarms?/g, "")), "chain page"); }
  });
  await check("M2", "characters that reorder or hide text are replaced, and file text beside other text is set apart", async want => {
    const { esc } = (await open()).inside;
    for (const c of [0, 0x1f, 0x7f, 0x9f, 0x61c, 0x200b, 0x200f, 0x202a, 0x202e, 0x2060, 0x2066, 0x2069, 0xfeff]) want(esc("a" + String.fromCharCode(c) + "b") === "a\ufffdb", "kept " + c.toString(16));
    want(esc("é – ▲ ש") === "é – ▲ ש", "changed ordinary text"); want(/\.mono, \.card-name, \.medallion, h1, strong, td \{ unicode-bidi: isolate; \}/.test(CSS), "no isolate rule");
    const p = await open({ reply: file(d => { d.chains[1].name = "\u202eBirch"; d.chains[1].assets[1].name = "\u202ePeb"; d.alarms[0].asset = "\u202ePeb"; d.alarms[0].text = "\u202ePeb: 4,200"; }) });
    for (const h of [p.html(), p.go("birch")]) want(!/[\u202a-\u202e]/.test(h) && h.includes("<bdi>\ufffdPeb: 4,200</bdi>"), "alarm text"); want(/<strong[^>]*>\ufffdPeb<\/strong>/.test(p.html()), "asset name");
  });
  await check("M3", "every stamp and the banner reach a contrast of 4.5 in light and dark", async want => {
    const vars = t => Object.fromEntries([...t.matchAll(/--([\w-]+):\s*(#\w{6})/g)].map(m => [m[1], m[2]])), at = CSS.indexOf("@media (prefers-color-scheme: dark)"), light = vars(CSS.slice(0, at)), dark = { ...light, ...vars(CSS.slice(at)) };
    const lum = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255).map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4).reduce((x, c, i) => x + c * [.2126, .7152, .0722][i], 0);
    const rules = [...CSS.matchAll(/(\.stamp\.s-\w+|\.stale-banner) \{([^}]*)\}/g)].filter(m => !/#000/.test(m[2])); want(rules.length === 7, "rules " + rules.length);
    for (const [mode, v] of [["light", light], ["dark", dark]]) for (const [, name, rule] of rules) {
      const pick = re => v[(rule.match(re) || [])[1]], fg = pick(/(?:^|[\s;])color: var\(--([\w-]+)\)/), bg = pick(/background: var\(--([\w-]+)\)/); want(fg && bg, name + ": colours not found");
      const [a, z] = [lum(fg), lum(bg)].sort((x, y) => y - x), ratio = (a + .05) / (z + .05); want(ratio >= 4.5, `${name} ${mode} ${ratio.toFixed(2)}`);
    }
  });
  await check("M4", "transfers past the limit show unless the count is exactly 0, a dash when missing; the oldest transfer's time shows beside the count", async want => {
    const box = h => text((h.match(/<section class="verdict-box">([^]*?)<\/section>/) || ["", ""])[1]), get = async o => (await open({ reply: file(d => { d.bridge.pending_overdue = o; }) })).html();
    want(!/past the/.test(await get({ count: 0, limit_hours: 72 })), "shown at 0"); let h = await get({ count: 5, limit_hours: 48 }); want(/5 transfers past the 48-hour limit/.test(box(h)) && /top-notes[^]*?past the/.test(h), "5: " + box(h));
    want(/1 transfer past the 72-hour/.test(box(await get({ count: 1, limit_hours: 72 }))), "1"); for (const o of [undefined, null, {}, { count: null, limit_hours: 72 }]) want(/— transfers past the/.test(box(await get(o))), "missing " + JSON.stringify(o));
    const p = await open(); for (const t of [text(card(p.html(), "Birch")), text(p.go("birch"))]) want(/In flight: 2 , oldest since 2026-12-24T09:41:00Z/.test(t), "Birch: " + t.slice(0, 200));
    want(!/In flight:/.test(text(card(p.go(""), "Alder")) + text(p.go("alder"))), "shown at 0 in flight");
    const q = await open({ reply: file(d => { d.chains[0].pending_count = null; delete d.chains[1].pending_oldest_since; }) }); want(/In flight: —/.test(text(card(q.html(), "Alder"))) && /In flight: 2 (?!,)/.test(text(card(q.html(), "Birch"))), "missing count or time");
  });
  await check("M5", "a total is whole only when the file says so in full; a partial negative one reads or lower", async want => {
    const get = async o => (text((await open({ reply: file(d => { d.bridge.custody_value = o; }) })).html()).match(/Custody Value (.*?) Owed Value/) || [])[1], ok = { text: "$5.00", complete: true, assets_unpriced: 0 };
    want(await get(ok) === "$5.00", "whole"); want(await get({ ...ok, text: "-$5.00" }) === "-$5.00", "whole negative");
    for (const x of [{ complete: undefined }, { complete: null }, { complete: "true" }, { is_minimum: true }, { assets_unpriced: null }, { assets_unpriced: "0" }]) want(await get({ ...ok, ...x }) === "at least $5.00", JSON.stringify(x));
    want(await get({ text: "$5.00", assets_unpriced: "7" }) === "at least $5.00 (7 unpriced)", "7 unpriced"); want(await get({ ...ok, text: "-$5.00", complete: false }) === "-$5.00 or lower", "partial negative");
  });
  await check("m1", "the alarm count is the list's own; a different count in the file is pointed out, also over an empty list", async want => {
    let t = text((await open()).html()); want(/Open Alarms \(2\):/.test(t) && /Open alarms: 2 /.test(t) && !/list differ/.test(t), "sample");
    t = text((await open({ reply: file(d => { d.bridge.alarms_count = 0; }) })).html()); want(/Open Alarms \(2, the file's count \(0\) and list differ\)/.test(t) && /Open alarms: 2 /.test(t), "count 0 over two");
    t = text((await open({ reply: file(d => { d.alarms = []; }) })).html()); want(/Open Alarms \(0, the file's count \(2\) and list differ\)/.test(t), "count 2 over none");
  });
  await check("m2", "the number of open alarms stands under the bridge stamp and leads to the list", async want => {
    const under = h => text((h.match(/class="top-verdict"[^]*?<div class="top-notes sans">([^]*?)<\/div>\s*<section class="grid">/) || ["", ""])[1]);
    const p = await open(); want(under(p.html()) === "2 open alarms", under(p.html()));
    const drawn = p.draws; want(p.click(p.find("[data-alarm-link]")[0]) && p.draws === drawn, "the link leaves the page"); const list = p.find("[data-alarm-list]")[0]; want(list.scrolled && p.doc.activeElement === list, "does not lead to the list");
    want(!p.click(p.find("[data-chain]")[0]), "a card's own link is stopped");
    want(under((await open({ reply: file(d => { delete d.alarms; }) })).html()) === "alarms not read", "list missing"); want(under((await open({ reply: calm() })).html()) === "0 open alarms", "none open");
    want(under(await p.reload("down")) === "2 open alarms at the last reading", "failed"); const q = await open({ reply: calm() }); want(under(await q.reload("down")) === "alarms not read", "failed with an empty list");
  });
  await check("m5", "long unbroken text can break, and grid items can shrink", async want => { want(/\.sheet \{[^}]*overflow-wrap: anywhere/.test(CSS) && /\.grid > \*, \.summary-grid > \* \{ min-width: 0; \}/.test(CSS), "rule missing"); });
  await check("m7", "a chain whose key is landing opens like any other", async want => {
    const p = await open({ reply: file(d => { d.chains[1].key = "landing"; }) }); want(/<h1[^>]*>Birch/.test(p.go("landing")), "does not open"); want(cards(p.go("")) === 9, "no way back");
  });
  await check("m8", "the tab title and a status line outside the page body give the state, written only when it changes", async want => {
    want(/<div id="live-state"[^>]*role="status"><\/div>\s*<div id="app">/.test(HTML), "no status line"); want(!/display:\s*none|visibility:\s*hidden/.test((CSS.match(/\.live-state \{([^}]*)\}/) || [])[1] || "display: none"), "hidden from screen readers");
    const p = await open(); let writes = 0, now = p.live(); Object.defineProperty(p.box.document.getElementById("live-state"), "textContent", { get: () => now, set: v => { now = v; writes++; } });
    want(p.live() === "Bridge short" && /^Bridge short \|/.test(p.doc.title), "short: " + p.doc.title); await p.reload(); await p.reload(); want(writes === 0, "written again with no change");
    await p.reload("down"); want(/^Load failed/.test(p.live()) && /^Load failed/.test(p.doc.title), "failed"); await p.reload(file()); p.now += 3600e3; p.clockOnly(); want(/stale/.test(p.live()) && /stale/.test(p.doc.title) && writes === 3, "stale, writes " + writes);
  });
  await check("m9", "focus goes to the heading of a chain page, to the card just left on the way back, and stays put when the page is redrawn", async want => {
    const p = await open(), at = () => p.doc.activeElement; p.go("cedar"); want(at() && at().tagName === "H1" && p.find("h1")[0] === at(), "opening"); await p.reload(); want(p.find("h1")[0] === at(), "heading lost on redraw");
    p.find("[data-home]")[0].focus(); await p.reload(); want(p.find("[data-home]")[0] === at(), "link lost on redraw");
    p.go(""); want(p.find("[data-chain]").includes(at()) && at().getAttribute("data-chain") === "cedar", "back"); await p.reload(); want(p.find("[data-chain]").includes(at()) && at().getAttribute("data-chain") === "cedar", "card lost on redraw");
    want(p.scrolls === 2, "not scrolled to the top: " + p.scrolls);
  });

  // Loading, the clock, and what must not be hidden
  await check("L1", "a load that hangs is stopped after 30 seconds and counts as failed; an answer that breaks off is a failed load, not a bad file", async want => {
    const p = await open(); p.reply = "hang"; await p.reload(); want([...p.waits.values()].filter(Boolean).map(w => w.ms).join() === "30000", "wait " + JSON.stringify([...p.waits.values()]));
    want(/DATA LOAD FAILED/.test(await p.waitOver()), "still waiting"); const h = await (await open()).reload("cut"); want(/status\.json could not be loaded/.test(h) && !/expected form/.test(h), "broke off");
  });
  await check("L2", "the clock runs every second and when the page is shown again, and does not redraw a failed page that has not changed", async want => {
    const p = await open(); want(p.timers.filter(t => t.ms === 1000).length === 1, "clock timer"); p.now = Date.parse(SAMPLE.valid_until) + 1; want(/DATA IS STALE/.test(p.event("visibilitychange")), "not checked when shown again");
    const q = await open(); await q.reload("down"); const n = q.draws; q.clockOnly(); want(q.draws === n, "redrawn");
  });
  await check("L3", "no rule or style hides the banner, the alarm box, a stamp or the bridge's stamp", async want => {
    for (const [, sel, rule] of CSS.replace(/\/\*[^]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)) if (/stale-banner|alarm-box|stamp|top-verdict|top-notes|verdict-box|passport-card|\.sheet|\.grid|#app/.test(sel)) want(!/display:\s*none|visibility:\s*(hidden|collapse)|opacity:|font-size:\s*0|(^|[\s;])(max-)?(height|width):\s*0|clip|text-indent|position:/.test(rule), sel.trim());
    const p = await open(); for (const h of [p.html(), p.go("birch"), await p.reload("down")]) want(!/style="[^"]*(display:\s*none|visibility|opacity)/.test(h) && !/class="[^"]*\b(hidden|live-state)\b/.test(h), "hidden in the page");
  });
  await check("L4", "landing page: stamp from the bridge, each card's line, in-flight count, reading time, alarm times and totals, each in its place", async want => {
    const h = (await open()).html(), t = text(h); want(top((await open({ reply: calm(d => { d.bridge.verdict = "unresolved"; }) })).html()) === "unresolved", "bridge stamp");
    for (const c of SAMPLE.chains) { const k = text(card(h, c.name)); want(k.includes(c.verdict_line), c.key + " line"); want(c.pending_count ? k.includes("In flight: " + c.pending_count) : !/In flight:/.test(k), c.key + " in flight"); }
    want(t.includes("Reading: 2026-12-24T12:00:05Z · Valid until: 2026-12-24T12:30:05Z"), "reading time"); for (const a of SAMPLE.alarms) want(t.includes("since " + a.since), "alarm time");
    want(t.includes("Unresolved balance if owed: -$137.20"), "if owed"); want(t.includes("Shortfall (All / Expl. / Unexpl.) $461.40 Expl: $243.00 · Unexpl: $218.40"), "shortfall"); want(t.includes("Owed Value at least $3,022,552.94"), "owed");
    for (const c of SAMPLE.chains) if (c.custody_share) want(t.includes(`${c.name} ${c.custody_share.percent}%`), c.key + " share in the legend"); want(/class="leg-item">[^]*?<strong>Fir<\/strong> <span class="mono">0\.00%/.test(h) && /class="leg-item">[^]*?<strong>Alder<\/strong> <span class="mono">69\.47%/.test(h), "legend percent");
  });
  await check("L5", "chain page: stamp, line, read error, banner words, traffic, rewards, prices, destination amounts and values, each in its place", async want => {
    const p = await open();
    for (const c of SAMPLE.chains) {
      const h = p.go(c.key), t = text(h), head = h.slice(h.indexOf("l2-head"), h.indexOf("<p ")); want(stamps(head).join() === c.verdict, c.key + " stamp"); want(t.includes(c.verdict_line), c.key + " line"); if (c.read_error) want(t.includes("Read Error: " + c.read_error), c.key + " read error");
      want(t.includes("← All 9 Chains"), c.key + " number of chains"); want(t.includes(`Deposits / Withdrawals ${c.traffic.deposits.count} / ${c.traffic.withdrawals.count} `), c.key + " traffic"); want(t.includes(`Watchers ${c.rewards.watchers_percent}% / Guards ${c.rewards.guards_percent}%`), c.key + " rewards");
      for (const a of c.assets) { const b = text(block(h, a.name)), row = text((h.match(new RegExp(`<tr><td><strong>${a.name}</strong>[^]*?</tr>`)) || [""])[0]); want(b || row, a.key + " not shown");
        if (b && a.price) want(b.includes(`(${a.price.text})`), a.key + " price"); if (b && a.circulating) for (const x of a.circulating.by_chain) want(b.includes(`: ${x.amount.text} (${x.percent}%)`), a.key + " destination"); if (row) want(row.endsWith(a.custody_value ? a.custody_value.text : "—"), a.key + " value " + row); }
    }
    for (const pend of [null, undefined, {}, { count: null }]) { const b = text(block((await open({ hash: "#birch", reply: file(d => { d.chains[1].assets[1].pending = pend; }) })).html(), "Pebble")); want(/In flight Not read/.test(b) && /less in flight/.test(b), "in flight missing: " + b); }
    const h = await p.reload("down"); want(/Chain status cannot be verified/.test(h), "banner words");
  });
  await check("L6", "an ampersand in the file stays an ampersand, and cannot write a character by its code", async want => { const { esc } = (await open()).inside; want(esc("a & &lt;b&gt;") === "a &amp; &amp;lt;b&amp;gt;", esc("a & &lt;b&gt;")); });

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
    want(says(p, "held") === "2026-12-24 12:00 UTC: held 135,800.000001, owed 140,000.000001", says(p, "held")); want(says(p, "difference") === "2026-12-24 12:00 UTC: difference -4,200, short", says(p, "difference"));
    const D = "difference 0, lowest -70.25 at 2026-12-18 04:05 UTC, worst state of the day: short"; want(press(p, "difference", "Home") === "2026-12-18, last reading: " + D && press(p, "difference", "ArrowRight") === "2026-12-21, last reading: " + D, "day row: " + press(p, "difference", "Home"));
    want(press(p, "difference", "ArrowRight") && press(p, "held", "ArrowLeft") === "2026-12-24 11:00 UTC: not read", "unread"); want(/no state kept$/.test(press(p, "difference", "Home") && press(p, "difference", "ArrowRight") && press(p, "difference", "ArrowRight")), "state not kept"); want(/made before the rules of today for dust and for explained shortfalls\./.test(text(h)), "why no state is kept");
    want(count(svg("held"), /class="l1"/g) === 1 && count(svg("held"), /class="f1"/g) === 4, `lines ${count(svg("held"), /class="l1"/g)} dots ${count(svg("held"), /class="f1"/g)}`); want(count(svg("difference"), /data-low/g) === 2, "lows"); want(count((svg("held").match(/class="l1" d="([^"]*)"/) || ["", ""])[1], /L/g) === 1, "the line runs over days with no run");
    for (const s of ["short", "not_read", "none"]) want(svg("difference").includes(`s-fill-${s}"`), "strip " + s); want(/not read not read not read not read ⊘ not read/.test(text(h)), "table");
    want(says((choose(p, "data-coin", "birch:BIR"), p), "held") === "2026-12-24 12:00 UTC: held 5, owed 5", "other coin");
    const strips = [...p.html().split('data-chart="difference"')[1].split("</svg>")[0].matchAll(/<rect class="s-fill-covered" x="([\d.]+)"[^>]* width="([\d.]+)"/g)].map(m => [+m[1], +m[1] + +m[2]]); want(strips.length === 3 && strips[0][1] < strips[1][0] - 20, "a state is drawn over days with no run: " + JSON.stringify(strips));
    want(count(p.html().split('data-chart="difference"')[1].split("</svg>")[0], /s-fill-covered"/g) === 3, "the state strip runs over days with no run: " + count(p.html().split('data-chart="difference"')[1].split("</svg>")[0], /s-fill-covered"/g));
  });
  await check("H9", "reserve charts draw with one reading, with two, and with two years of days; a coin never read has no chart", async want => {
    const coin = (n, days) => past(h => { h.reserves.runs = days ? [] : h.reserves.runs.slice(0, n); h.reserves.days = !days ? [] : Array.from({ length: n }, (_, i) => { const d = new Date(Date.parse("2024-12-24") + i * 864e5).toISOString().slice(0, 10); return [d, d + "T23:00:00Z", 5]; });
      h.reserves.coins = [{ key: "birch:BIR", name: "BIR", chain: "birch", days: h.reserves.days.map((d, i) => [d[0], "covered", String(i + 1), String(i), "1", null, null, "covered"]), runs: days ? [] : [["2026-12-22T01:00:00Z", "covered", "5", "5", "0"]] }]; });
    for (const [n, days] of [[1, false], [2, false], [1, true], [730, true]]) { const h = hist((await open({ hash: "#birch", history: coin(n, days) })).html()); want(/data-chart="held"/.test(h) && !/NaN|Infinity|undefined/.test(h) && text(h).includes(`${n} reading${n === 1 ? "" : "s"} since`), `${n} ${days}`); want(count(h.split('data-chart="held"')[1].split("</svg>")[0], /<circle/g) <= 24, "too many dots"); }
    const h = (await open({ hash: "#birch", history: past(x => { x.reserves.coins = [{ key: "birch:BIR", name: "BIR", chain: "birch", days: [], runs: [["2026-12-22T01:00:00Z", "not_read", null, null, null]] }]; }) })).html(); want(/BIR: not read in any run/.test(text(h)) && !/data-chart="held"/.test(h), "never read");
  });
  await check("H10", "a chain's deposits and withdrawals: only its own, with exact amounts by coin", async want => {
    const p = await open({ hash: "#alder", history: past() }), t = text(hist(p.html()));
    want(/3 deposits taken in on Alder, worth \$2,001\.01, and 4 withdrawals paid out on it, worth at least \$7\.00/.test(t), t.slice(0, 400)); want(/Moss 3 1,235 \$2,001\.01 1 10 \$7\.00/.test(t) && /Pebble 0 — — 3 9,007,199,254,740,993\.000001 no price/.test(t), "by coin: " + (t.match(/By coin.{0,200}/) || [])[0]);
    want(says(p, "chain-count") === "Dec 2026, not over yet: deposits 1, withdrawals 4" && press(p, "chain-value", "ArrowLeft") === "Nov 2026: deposits none, withdrawals none", says(p, "chain-count"));
    want(/No paid transfer from or to Elm/.test(text((await open({ hash: "#elm", history: past() })).html())), "a chain without transfers");
  });
  await check("H11", "text of the history is never markup, and no attribute takes it raw", async want => {
    const evil = `"><img src=x onerror='alert(1)'>`, d = past(h => { h.sample = evil; for (const b of ["traffic", "speed", "reserves", "alarms"]) h[b].source = evil; h.traffic.left_out[0].why = evil; h.traffic.coins.forEach(c => { c.name = evil; }); h.traffic.chains[2] = evil;
      h.reserves.coins.forEach(c => { c.name = evil; c.key += evil; }); h.alarms.rows.forEach(r => { for (const k of ["kind", "about", "chain", "asset", "reviewed", "first_seen"]) r[k] = evil; }); h.reserves.coins[1].days[0][6] = evil; });
    for (const hash of ["", "#birch", "#alder"]) { const h = (await open({ hash, history: d })).html(); want(/<svg/.test(h) && h.includes("&lt;img"), "not drawn " + hash); want(!/<img|onerror='/.test(h) && !/\son\w+="/.test(h.replace(/&quot;/g, "")), "markup got in " + hash);
      for (const m of h.matchAll(/ (d|x|y|x1|x2|y1|y2|width|height|cx|cy|r)="([^"]*)"/g)) want(/^[-\d. MLVHQZ]+$/.test(m[2]), `${m[1]}=${m[2]}`); }
  });
  await check("H12", "the history is read again only with a new status file or when it is missing; a failed read is never drawn as the old one; it stays when the status goes stale", async want => {
    const p = await open({ history: past() }), n = () => p.asked.filter(a => a.url === "history.json").length;
    want(n() === 1 && p.asked[1].cache === "no-cache", "first read"); await p.reload(); await p.reload(); want(n() === 1, "read without a new status: " + n());
    const next = file(d => { d.generated = "2026-12-24T12:01:30Z"; }); p.history = "404"; want(/History not read/.test(await p.reload(next)) && n() === 2, "a failed read"); p.history = past(); want(/<svg/.test(await p.reload(next)) && n() === 3, "no new try");
    p.now = NOW + 5 * 3600e3; const h = p.clockOnly(); want(/DATA IS STALE/.test(h) && /<svg/.test(h) && /Not read since then/.test(hist(h)), "stale"); const q = await open({ reply: "404", history: past() }); want(!q.asked.some(a => a.url === "history.json") && !/<svg/.test(q.html()), "drawn without a status file");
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

  await check("F1", "the foot of the page says that the project is not part of the bridge, in the words of the README, and names the price source", async want => {
    const foot = text((HTML.match(/<div id="app"><\/div>\s*<footer class="page-foot[^>]*>([^]*?)<\/footer>/) || ["", ""])[1]);
    const own = "This project is not part of Rosen Bridge and is not endorsed by its team.", readme = path.join(__dirname, "..", "README.md");
    want(foot.includes(own) && fs.readFileSync(readme, "utf8").includes(own), "whose project it is: " + foot);
    want(foot.includes("Prices: DefiLlama, including CoinGecko data."), "price source: " + foot);
    want(!/\.page-foot[^{]*\{[^}]*(display:\s*none|visibility|position:)/.test(CSS), "the foot is hidden or lies over the page");
  });

  const bad = results.filter(r => !r).length;
  console.log(`\n${results.length - bad} PASS, ${bad} FAIL`);
  process.exitCode = bad ? 1 : 0;
})();
