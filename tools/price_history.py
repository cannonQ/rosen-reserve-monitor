"""Build or top up reference/prices-daily.json: one US dollar price per UTC day for every bridged asset.

  python3 -B -m tools.price_history            read the sources, add the days the table does not hold, write it
  python3 -B -m tools.price_history --dry-run  the same, but write nothing

checks/flows.py values each event from this table and never asks a price source itself.

  * A day already held is never rewritten. When the source now gives another figure for it, the stored one stays and the
    difference is counted and printed. The run still exits 0.
  * A new day is compared with the days around it first (see `nearest_median`). A price more than FACTOR times above or below
    them is not stored: it goes to the table's `suspect` list and is printed. The day stays missing, so every later run reads
    and tests it again, and stores it once later days bear it out. Fewer than MIN_NEAR days around it: stored untested.
  * An asset has one identifier and one symbol. If either changes, or if most of the days held no longer match what the source
    gives (more than half of them off by over 20%), the run stops, nothing written.
  * Any failed request stops the run, nothing written. An empty reply is not a failure: that asset has no price.
  * The series of an asset starts flows.CARRY_DAYS before its first event, so that a missing first day can be carried.

Source: DefiLlama, keyless. CoinGecko without a key refuses anything older than 365 days (HTTP 401, error 10012, run on
2026-12-24), and the bridge's first event is of 2023-12-21. Where the identifier starts with "coingecko:" the figures are
CoinGecko's, served by DefiLlama. About 80 requests, one a second. Only public coin identifiers are sent.
"""
import argparse
import datetime
import json
import os
import sys
import urllib.parse
from decimal import Decimal

from checks import flows
from readers import BadReply, SourceError
from readers._http import fetch, need, to_int

SOURCE = "defillama"
URL = "https://coins.llama.fi/chart/{id}?start={start}&span={n}&period=1d&searchWidth=6h"
MAX_SPAN = 500          # the source's limit of points in one reply
WIDTH = 6 * 3600        # a point may be this far from 00:00 UTC
DAY = 86400
FACTOR = 3              # a new price above 3 times, or below a third of, the days around it is suspect
NEAR, MIN_NEAR = 3, 3   # "around it": at most 3 days before and after; tested only when at least 3 of those have a price

NATIVE = {"btc": "bitcoin", "eth": "ethereum", "bnb": "binancecoin", "doge": "dogecoin", "firo": "zcoin",
          "hns": "handshake", "ada": "cardano", "erg": "ergo"}
# Assets whose own token id gives no or few prices at DefiLlama. CoinGecko lists these coins under the same token id (read
# 2026-12-24 from coins/list; for GIZMO from the explorer links on its coin entry).
BY_COINGECKO_ID = {
    "cardano:a0028f350aaabe0545fdcb56b039bfb08e4bb4d8c4d7c3c7d481c235.484f534b59": "coingecko:hosky",
    "cardano:766fce8055f39d40fcfc19721677b3deb2e7846950ae08dce757f1e7.53554741522042555348": "coingecko:sugar-bush",
    "bitcoin-runes:840000:3": "coingecko:dog-go-to-the-moon-rune",
    "bitcoin-runes:840000:45": "coingecko:magic-internet-money-runes",
    "bitcoin-runes:840000:41": "coingecko:rune-pups",
    "bitcoin-runes:865193:4006": "coingecko:gizmo-imaginary-kitten-runes",
}
ABOUT = [
    "US dollar price per UTC day of every asset bridged by Rosen. Written by tools/price_history.py, read by checks/flows.py.",
    "Daily point: the source's price nearest to 00:00 UTC at the START of that day, at most 6 hours away (`max_seconds_from_midnight` says how far, per asset). Not a close and not an average.",
    "Prices are the source's own figures as decimal strings, not rounded here. A day the source does not have is left out, never filled in.",
    "Days once held are never rewritten, with one deliberate exception, the correction of 2026-12-24 below.",
    "`suspect`: prices the source gave that are more than 3 times above or below the median of the days around them (3 days either side, at least 3 with a price; of an even number of days, the middle value nearer to the price). They are NOT used as prices. Such a day counts as missing and is tested again at every run.",
    "Correction of 2026-12-24: that test was applied once to the days already stored, and 3 were moved to `suspect`. PALM 2026-04-14 (0.000772 between days at 0.00017; CoinGecko's own API gives 0.0001711 for that day): a glitch at the source, which had valued event 5310 at about 4.5 times its worth. CYPX 2026-12-23 and 2026-12-24 (a quarter of the days before, no later days yet to tell a fall from a glitch): used by no event.",
    "CoinGecko asks for attribution when its data is shown publicly. That covers every id that starts with coingecko: (CoinGecko data served by DefiLlama). DefiLlama may use CoinGecko for other ids too.",
]


def ident_of(key):
    """The source's identifier for an asset key of checks/flows.py."""
    if key in BY_COINGECKO_ID:
        return BY_COINGECKO_ID[key]
    home, tid = key.split(":", 1)
    if tid in NATIVE:
        return "coingecko:" + NATIVE[tid]
    return {"binance": "bsc", "ergo-token": "ergo"}.get(home, home) + ":" + (tid.replace(".", "") if home == "cardano" else tid)


def wanted_assets(events, rewards, ctx):
    """{key: (name, home decimals, day number of the first event)}. RSN and eRSN are paid as rewards from the first event on."""
    res = flows.build(events, rewards, ctx)
    out = {k: (a["name"], a["home_decimals"], number(res["traffic"][k]["first"])) for k, a in res["assets"].items() if a["ergo_id"]}
    start = min(e["timestamp"] for e in events) // DAY
    for k, name in (("ergo:" + ctx["rsn"], "RSN"), ("ergo:" + ctx["ersn"], "eRSN")):
        out[k] = (name, 3, start)
    return out


def read_days(ident, first, last, decimals=None):
    """({day number: (price, seconds from 00:00 UTC)} for the days first..last that the source has, the source's symbol or None)."""
    out, symbols = {}, set()

    def add(ts, price):
        d = (ts + DAY // 2) // DAY
        off = abs(ts - d * DAY)
        price = price if isinstance(price, Decimal) else Decimal(to_int(price, "price"))
        need(price.is_finite() and price > 0, f"{ident}: price {price}")
        if first <= d <= last and off <= WIDTH and (d not in out or off < out[d][1]):
            out[d] = (price, off)

    def parse(r):
        need(isinstance(r["coins"], dict) and len(r["coins"]) <= 1, "coins: expected at most one")
        for c in r["coins"].values():
            need(decimals is None or "decimals" not in c or c["decimals"] == decimals, f"{ident}: decimals differ from the token map")
            symbol = c.get("symbol")
            need(symbol is None or isinstance(symbol, str), f"{ident}: symbol {symbol!r}")
            return symbol, [(to_int(p["timestamp"]), p["price"]) for p in c["prices"]]
        return None, []
    for start in range(first, last + 1, MAX_SPAN):
        url = URL.format(id=urllib.parse.quote(ident, safe=":"), start=start * DAY, n=min(MAX_SPAN, last + 1 - start))
        symbol, points = fetch(url, parse)
        symbols |= {symbol} - {None}
        for ts, price in points:
            add(ts, price)
    need(len(symbols) <= 1, f"{ident}: more than one symbol: {sorted(symbols)}")
    return out, (symbols.pop() if symbols else None)


def nearest_median(prices, d):
    """The median of the prices at most NEAR days either side of day number d, itself left out; None with fewer than MIN_NEAR.
    Of an even number of prices both middle ones are medians: the one nearer to the price of d is taken. Their average would
    keep the first day of a fall to under a fifth suspect for ever (SPF 2025-09-21), however long the new level lasts."""
    near = sorted(prices[x] for x in range(d - NEAR, d + NEAR + 1) if x != d and x in prices)
    if len(near) < MIN_NEAR:
        return None
    low, high = near[(len(near) - 1) // 2], near[len(near) // 2]
    return high if prices[d] > high else low if prices[d] < low else prices[d]


def is_suspect(price, median):
    return median is not None and (price > FACTOR * median or FACTOR * price < median)


def number(d):
    """Day number of an ISO day."""
    return (datetime.date.fromisoformat(d) - datetime.date(1970, 1, 1)).days


def span_of(days):
    """The figures of assets[key] that follow from the days held."""
    first, last = min(days), max(days)
    return {"first_day": first, "last_day": last, "days_held": len(days), "days_missing_inside": number(last) - number(first) + 1 - len(days)}


def content(table):
    """What makes a table worth writing: everything but the read times."""
    drop = lambda rows: {k: {x: y for x, y in v.items() if x not in ("last_read", "read_at")} for k, v in rows.items()}
    return [table["about"], table["prices"], drop(table["assets"]), drop(table["no_price"]), {k: drop(v) for k, v in table.get("suspect", {}).items()}]


def top_up(table, wanted, last, read=read_days, now="", log=print):
    """(new table, days added, [(name, day, stored, now)]). `table` is None for the first dump; it is not changed."""
    table = json.loads(json.dumps(table)) if table else {"about": ABOUT, "assets": {}, "no_price": {}, "prices": {}}
    table["about"] = ABOUT
    suspects = table.setdefault("suspect", {})
    added, differ = 0, []
    for key in sorted(wanted, key=lambda k: (wanted[k][0], k)):
        name, decimals, first = wanted[key]
        ident = ident_of(key)
        held, info = table["prices"].get(key, {}), table["assets"].get(key)
        need(info is None or info["id"] == ident, f"{name}: the table was built from {info and info['id']}, this run would use {ident}. "
             "Two identifiers are not mixed in one series")
        got, symbol = read(ident, first - flows.CARRY_DAYS, last, decimals)
        known = info and info.get("symbol")
        need(not known or not symbol or symbol == known, f"{name}: the source now calls {ident} {symbol}, the table has {known}")
        both = [(Decimal(held[d]), got[number(d)][0]) for d in held if number(d) in got]
        off20 = sum(5 * abs(b - a) > a for a, b in both)
        need(len(both) < 3 or 2 * off20 <= len(both), f"{name}: the source's history no longer matches the table ({off20} of {len(both)} days off by over 20%)")
        around = {d: price for d, (price, _) in got.items()} | {number(d): Decimal(p) for d, p in held.items()}
        odd = suspects.pop(key, {})
        new = 0
        for d, (price, off) in sorted(got.items()):
            median = nearest_median(around, d)
            d, text = flows.day(d * DAY), f"{price:f}"
            if d not in held and is_suspect(price, median):
                found, seen = {"price": text, "median": f"{median:f}"}, odd.get(d, {})
                odd[d] = seen if found.items() <= seen.items() else found | {"read_at": now}
                log(f"  {name:26} SUSPECT {d}: {text} against a median of {median:f} around it, not stored")
            elif d not in held:
                if odd.pop(d, None):
                    log(f"  {name:26} NO LONGER SUSPECT {d}: {text}, stored")
                held[d] = text
                new += 1
                far = max(off, info["max_seconds_from_midnight"] if info else 0)
                info = (info or {"name": name, "source": SOURCE, "id": ident, "url": URL, "first_read": now}) | {"max_seconds_from_midnight": far}
            elif Decimal(held[d]) != price:
                differ.append((name, d, held[d], text))
        added += new
        if odd:
            suspects[key] = dict(sorted(odd.items()))
        if symbol and info:
            info = info | {"symbol": symbol}
        if not held:
            table["no_price"][key] = {"name": name, "asked": f"{SOURCE} {ident}", "read_at": now, "reason": "the source has no price for this identifier"}
            log(f"  {name:26} NO PRICE  {ident}")
            continue
        table["no_price"].pop(key, None)
        table["prices"][key] = dict(sorted(held.items()))
        s = span_of(held)
        table["assets"][key] = info | {"last_read": now, "first_event_day": flows.day(first * DAY)} | s
        log(f"  {name:26} {s['first_day']} to {s['last_day']}  {s['days_held']} days, {s['days_missing_inside']} missing inside, {new} added  {ident}")
        if last - number(s["last_day"]) > flows.CARRY_DAYS:
            log(f"  {name:26} FEED ENDED {s['last_day']}")
    return table, added, differ


def main(argv=None):
    ap = argparse.ArgumentParser(description="Add the missing days to reference/prices-daily.json.")
    ap.add_argument("--dry-run", action="store_true", help="read and compare, write nothing")
    a = ap.parse_args(argv)
    path = flows.PRICE_TABLE
    try:
        events, _ = flows.load_events(advice="run python3 -B -m checks.payouts first")
        rewards = {r["id"]: flows.expand(r) for r in flows.read_jsonl(flows.REWARDS)[0]}
        old = flows.load_price_table(path) if os.path.exists(path) else None
        now = flows.clock()
        # a day counts once its 00:00 is more than WIDTH ago: before that a nearer point may still come
        table, added, differ = top_up(old, wanted_assets(events, rewards, flows.load_context()), int(now - WIDTH) // DAY, now=flows.iso(now))
    except (SourceError, BadReply) as e:
        print(f"stopped: {e}. Nothing written.")
        return 1
    print(f"{added} days added; {len(table['assets'])} assets with prices, {len(table['no_price'])} without: "
          + ", ".join(sorted(x["name"] for x in table["no_price"].values())))
    print(f"{len(differ)} stored prices differ from what the source gives now; the stored ones are kept")
    for name, d, stored, given in differ[:20]:
        print(f"  {name} {d}: stored {stored}, source now {given}")
    odd = [(table["assets"].get(k, {}).get("name", k), d, x) for k, days in table["suspect"].items() for d, x in days.items()]
    print(f"{len(odd)} suspect prices, not stored as prices")
    for name, d, x in odd:
        print(f"  {name} {d}: {x['price']}, median around it {x['median']}, read {x['read_at']}")
    if a.dry_run or not table["prices"] or (old and content(old) == content(table)):
        print("nothing written" + ("" if a.dry_run else ": nothing new to store"))
        return 0
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(table, f, indent=0, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)
    print(f"written {path}, {os.path.getsize(path):,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
