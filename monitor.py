#!/usr/bin/env python3
"""Rosen Bridge reserve and payout monitor, v0. Read-only, public data only, stdlib only.

Check A (payouts, Bitcoin): every transaction that spends from the bridge's Bitcoin lock
address must be the recorded payment of exactly one bridge event. Anything else is flagged:
a second payment to an already-paid event (DUPLICATE), or a spend no event explains (UNMATCHED).

Check B (reserves): for every bridged asset, the amount locked on its home chain must be at
least the wrapped supply outstanding on the other chains. Reports the surplus per asset and
lists standing gaps, and raises an alarm when a surplus fell since the previous run.

Check C (addresses): the bridge wallets are kept in wallets.json, with a role and the sources
that list each one. An alarm is raised when the Rosen API reports a wallet that is not in the
file, stops reporting a wallet the file marks as listed by the API (sources.rosen_api), or
starts reporting a wallet the file marks as not listed by it.

Data: app.rosen.tech public API (events, assets) and mempool.space (Bitcoin).
Exit code 0 = clean, 2 = at least one alarm.
"""
import json, sys, time, urllib.request, pathlib, datetime, argparse

ROSEN = "https://app.rosen.tech/api/v1"
BTC = "https://mempool.space/api"
STATE = pathlib.Path(__file__).resolve().parent / "state"
WALLETS = json.loads((pathlib.Path(__file__).resolve().parent / "wallets.json").read_text())["wallets"]
def norm(a): return a.lower() if a.startswith("0x") else a
DUST = 10  # raw units; many assets show a constant 1-unit offset in the public figures

def get(url, tries=4):
    err = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "rosen-reserve-monitor/0", "Accept": "application/json"})
            return json.loads(urllib.request.urlopen(req, timeout=40).read())
        except Exception as e:  # network errors are retried, then reported
            err = e; time.sleep(2 + 2 * i)
    raise RuntimeError(f"GET failed {url}: {err}")

def utc(ts): return datetime.datetime.fromtimestamp(ts, datetime.UTC).strftime("%Y-%m-%d %H:%M")

# ---------------------------------------------------------------- Check C: wallet list
def compare_addresses(wallets, seen_addr):
    """wallets: rows of wallets.json. seen_addr: {chain: set of addresses the Rosen API reports}."""
    known, expected, role = {}, {}, {}
    for w in wallets:
        role[w["chain"], norm(w["address"])] = w["role"]
        known.setdefault(w["chain"], set()).add(norm(w["address"]))
        if w["sources"]["rosen_api"]:
            expected.setdefault(w["chain"], set()).add(norm(w["address"]))
    alarms = []
    for ch in sorted(set(seen_addr) | set(known)):
        theirs = {norm(x) for x in seen_addr.get(ch, set())}
        for x in sorted(theirs - known.get(ch, set())): alarms.append(f"NEW ADDRESS {ch}: the Rosen API reports {x}, which is not in wallets.json")
        for x in sorted(theirs & known.get(ch, set()) - expected.get(ch, set())): alarms.append(f"ADDRESS NOW REPORTED {ch}: {x} (role {role[ch, x]}) is in wallets.json but was not marked as reported by the Rosen API")
        for x in sorted(expected.get(ch, set()) - theirs): alarms.append(f"ADDRESS DROPPED {ch}: {x} is marked as reported by the Rosen API in wallets.json but is no longer reported")
    return alarms

# ---------------------------------------------------------------- Check B: reserves
# Rosen API amounts are in significantDecimals, not in the asset's native decimals.
def significant(asset):
    sd = asset.get("significantDecimals")
    if type(sd) is not int: raise RuntimeError(f"asset {asset.get('name')}: significantDecimals is missing or not an integer: {sd!r}")
    return sd

def units(raw, sd): return f"{raw / 10 ** sd:,.6f}"

def gap_line(chain, name, locked, bridged, sd):
    return f"{chain} {name}: locked {units(locked, sd)} < wrapped supply {units(bridged, sd)} (short {units(bridged - locked, sd)})"

def check_reserves():
    alarms, rows = [], []
    first = get(f"{ROSEN}/assets?offset=0&limit=100")
    items = first["items"]; total = int(first["total"])
    while len(items) < total:
        items += get(f"{ROSEN}/assets?offset={len(items)}&limit=100")["items"]
    prev_file = STATE / "reserves.json"
    prev = json.loads(prev_file.read_text()) if prev_file.exists() else {}
    snap = {}
    gaps = []
    seen_addr = {}
    for a in items:
        for x in a.get("lockedPerAddress") or []: seen_addr.setdefault(a["chain"], set()).add(norm(x["address"]))
    alarms += compare_addresses(WALLETS, seen_addr)
    for a in items:
        locked = sum(int(x["amount"]) for x in a.get("lockedPerAddress") or [])
        bridged = int(a["bridged"]); surplus = locked - bridged
        key = f'{a["chain"]}:{a["id"]}'
        sd = significant(a)
        snap[key] = {"name": a["name"], "locked": locked, "bridged": bridged, "surplus": surplus, "decimal": a["decimal"], "significantDecimals": sd}
        rows.append((a["chain"], a["name"], sd, locked, bridged, surplus))
        if surplus < -DUST:
            gaps.append(gap_line(a["chain"], a["name"], locked, bridged, sd))
        p = prev.get(key)
        if p and surplus < p["surplus"] - DUST:
            alarms.append(f'SURPLUS FELL {a["chain"]} {a["name"]}: {p["surplus"]} -> {surplus} raw units since last run ({units(p["surplus"]-surplus, sd)} {a["name"]})')
    STATE.mkdir(exist_ok=True); prev_file.write_text(json.dumps(snap, indent=1))
    return rows, gaps, alarms

# ---------------------------------------------------------------- Check A: Bitcoin payouts
def bitcoin_events():
    out, off = [], 0
    while True:
        page = get(f"{ROSEN}/events?offset={off}&limit=100&toChain=bitcoin")
        out += page["items"]; off += 100
        if len(page["items"]) < 100: break
    return out

def lock_address():
    # from wallets.json, not from the Rosen API
    locks = [w["address"] for w in WALLETS if w["chain"] == "bitcoin" and w["role"] == "lock"]
    if not locks: raise RuntimeError("wallets.json names no Bitcoin lock wallet")
    return locks

def address_txs(addr, since_ts):
    txs, last = [], None
    while True:
        page = get(f"{BTC}/address/{addr}/txs" + (f"/chain/{last}" if last else ""))
        if not page: break
        for t in page:
            bt = t["status"].get("block_time")
            if bt is not None and bt < since_ts: return txs
            txs.append(t)
        confirmed = [t for t in page if t["status"].get("confirmed")]
        if not confirmed: break
        last = confirmed[-1]["txid"]
    return txs

def check_bitcoin_payouts(days):
    alarms, notes = [], []
    locks = set(lock_address())
    events = bitcoin_events()
    by_tx = {e["paymentTxId"]: e for e in events if e.get("paymentTxId")}
    by_addr = {}
    for e in events: by_addr.setdefault(e["toAddress"], []).append(e)
    since = time.time() - days * 86400
    seen, spends = set(), []
    for addr in locks:
        for t in address_txs(addr, since):
            if t["txid"] in seen: continue
            seen.add(t["txid"])
            if any((v.get("prevout") or {}).get("scriptpubkey_address") in locks for v in t["vin"]):
                spends.append(t)
    matched = 0
    for t in sorted(spends, key=lambda t: t["status"].get("block_time") or 1e18):
        when = utc(t["status"]["block_time"]) if t["status"].get("confirmed") else "unconfirmed"
        outs = [(v.get("scriptpubkey_address"), v["value"]) for v in t["vout"] if v.get("scriptpubkey_address") not in locks and v["value"] > 0]
        if not outs:
            notes.append(f'{when} {t["txid"]} internal move (all outputs back to the lock address)'); continue
        e = by_tx.get(t["txid"])
        if e:
            matched += 1
            paid = sum(v for a, v in outs if a == e["toAddress"])
            cap = int(e["amount"]) - int(e["bridgeFee"])
            stray = [(a, v) for a, v in outs if a != e["toAddress"]]
            if paid > cap: alarms.append(f'OVERPAID {when} {t["txid"]} event {e["eventId"][:12]}: paid {paid} sats, at most {cap} due')
            if stray: alarms.append(f'EXTRA OUTPUT {when} {t["txid"]} event {e["eventId"][:12]}: {stray}')
            continue
        dup = None
        for a, v in outs:
            for c in by_addr.get(a, []):
                fees = int(c["bridgeFee"]) + int(c["networkFee"])
                lo, hi = int(c["amount"]) - fees, int(c["amount"]) - int(c["bridgeFee"])
                if c.get("paymentTxId") and c["paymentTxId"] != t["txid"] and lo <= v <= hi: dup = (c, a, v)
        if dup:
            c, a, v = dup
            alarms.append(f'DUPLICATE PAYOUT {when} {t["txid"]}: paid {v} sats to {a}; event {c["eventId"]} was already paid by {c["paymentTxId"]}')
        else:
            alarms.append(f'UNMATCHED SPEND {when} {t["txid"]}: {outs} has no bridge event')
    return {"events": len(events), "spends": len(spends), "matched": matched, "days": days}, notes, alarms

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--days", type=int, default=14); ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    rows, gaps, a_b = check_reserves()
    stats, notes, a_a = check_bitcoin_payouts(args.days)
    print(f"run {utc(time.time())} UTC")
    print(f"\nCheck A, Bitcoin payouts, last {stats['days']} days: {stats['spends']} spends from the lock address, {stats['matched']} matched to an event, {stats['events']} Bitcoin events on record")
    if not args.quiet:
        for n in notes: print("  note:", n)
    print(f"\nCheck B, reserves: {len(rows)} assets")
    if not args.quiet:
        for chain, name, dec, locked, bridged, surplus in sorted(rows, key=lambda r: r[5] / 10 ** r[2] if r[2] else r[5]):
            print(f"  {chain:9} {name:12} locked {locked/10**dec:>22,.{min(dec,8)}f}  wrapped {bridged/10**dec:>22,.{min(dec,8)}f}  surplus {surplus:>16,} raw")
    print(f"\nStanding gaps (locked below wrapped supply by more than {DUST} raw units; need an explanation, not counted as alarms): {len(gaps)}")
    for g in gaps: print("  ?", g)
    alarms = a_a + a_b
    print(f"\nALARMS: {len(alarms)}")
    for a in alarms: print("  !!", a)
    sys.exit(2 if alarms else 0)
