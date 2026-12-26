#!/usr/bin/env python3
"""Live side by side: our chain readers, the Rosen API, and figures recorded on 2026-12-24.

    python3 tests/readers_vs_rosen.py              live run
    python3 tests/readers_vs_rosen.py --cache      development: replay replies saved in .cache/ws2/

Verdicts: MATCH  ours agrees with the Rosen API (at the API's precision) and with the recorded figure
          MOVED  ours agrees with the API but not with the recorded figure (a balance has moved)
          UNCONF a balance differs from the recorded figure and the API has none to confirm it
          DIFF   ours does not agree with the Rosen API, or a fixed token supply differs from the
                 recorded one, or the two sources of a chain disagree, or an incident payout is wrong
          NOREF  neither the API nor the record has a figure to compare with
          ERROR  our reader or the API read failed
Only wallets with role lock or cold have a reference; every other role is NOREF.
The "held" lines carry no verdict: the API figure for them is derived from the circulating amount,
so they repeat the "circulating" comparison. Exit code 1 if any line is DIFF or ERROR.
Read-only, public data only.
"""
import argparse
import calendar
import hashlib
import json
import pathlib
import sys
import time
from decimal import Decimal

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from readers import get_reader, NotAvailable  # noqa: E402
from readers import _http  # noqa: E402

ROSEN = "https://app.rosen.tech/api/v1"
TOKENS = json.loads((ROOT / "reference/tokensMap-public-launch-7.2.0.json").read_text())["tokens"]
RELEASE_COLD = "0xc7ffbc04430945a9a71b894b02faeedd1043aaec"  # a contract: ethereum spends refuses it
# days of history sampled per cold wallet; a chain not named is read from the start
COLD_DAYS = {"ergo": 30}
NATIVE = {"ergo": "erg", "cardano": "ada", "bitcoin": "btc", "ethereum": "eth", "binance": "bnb",
          "doge": "doge", "firo": "firo", "handshake": "hns"}
# recorded on 2026-12-24, per wallet and as totals over a chain's wallets, in coins
RECORDED_WALLET = {("cardano", "addr1v8kqhz"): "116437.49", ("cardano", "addr1x8x6ca"): "49.21"}
RECORDED_TOTAL = {"ergo": "2710516.31", "cardano": "116486.69", "bitcoin": "1.94606709", "doge": "1495.059177",
              "firo": "262451.33", "handshake": "12195621.387"}
INCIDENT_PAYEE, INCIDENT_SATS = "bc1qza9df6nslp6346860x0x24gd2w78rq04zeuf4s", 100546  # the double payout of 2026-12-23
INCIDENT = ("aac88311cc012f8bdbca8fa654750f02392dce54fd7fe220975cac9ce67debe6",
            "9bcc6dd72692d3e1ff1810244749fa3d387bd298f5522cdc5e3529e7b5b51f87")
# recorded on 2026-12-24: ADA held by the bridge's wallets on each chain, and circulating (its own column)
HELD_ADA = {"ergo": ("44999883186.149384", "116813.850614"), "ethereum": ("44999999480.378975", "519.621025"),
            "binance": ("44999995414.039902", "4585.960101"), "bitcoin-runes": ("44999999837.3032", "162.6968")}

results = []


def install_cache():
    live, folder = _http._transport, ROOT / ".cache/ws2/http"
    folder.mkdir(parents=True, exist_ok=True)

    def cached(url, body, headers, timeout):
        f = folder / hashlib.sha256(url.encode() + (body or b"")).hexdigest()
        if f.exists():
            return 200, f.read_bytes()
        status, raw = live(url, body, headers, timeout)
        if status == 200:
            f.write_bytes(raw)
        return status, raw
    _http._transport = cached


def load_wallets():
    """The wallet list comes from wallets.json only. A missing or malformed file is an error, not a fallback."""
    rows = json.loads((ROOT / "wallets.json").read_text())["wallets"]
    out = [(w["chain"], w["address"], w["role"]) for w in rows]
    if not out:
        raise SystemExit("wallets.json lists no wallet")
    return out, "wallets.json"


def token_of(name, chain):
    """(tokenId, decimals) of the asset whose home-chain name is `name`, on `chain`."""
    for t in TOKENS:
        if any(v["residency"] == "native" and v["name"] == name for v in t.values()) and chain in t:
            return t[chain]["tokenId"], t[chain]["decimals"]
    raise KeyError(f"{name} on {chain}")


def native_decimals(chain):
    if chain == "bitcoin-runes":
        return 8  # the BTC on the Runes addresses
    for t in TOKENS:
        if chain in t and t[chain]["tokenId"] == NATIVE[chain]:
            return t[chain]["decimals"]
    raise KeyError(chain)


def api_assets():
    items, total = [], 1
    while len(items) < total:
        page = _http.fetch(f"{ROSEN}/assets?offset={len(items)}&limit=100",
                           lambda d: (d["items"], _http.to_int(d["total"])))
        _http.need(page[0], "empty asset page")
        items += page[0]
        total = page[1]
    return {(a["chain"], a["id"]): a for a in items}


def api_detail(asset_id):
    """Wrapped amount per chain as the API reports it, and its scale."""
    return _http.fetch(f"{ROSEN}/assets/detail/{asset_id}",
                       lambda d: ({b["chain"]: _http.to_int(b["amount"]) for b in d["bridged"]},
                                  _http.to_int(d["token"]["significantDecimal"])))


def coins(units, decimals):
    return f"{Decimal(units).scaleb(-decimals):,f}"


def close_to_recorded(units, decimals, recorded):
    k = Decimal(recorded.replace(",", ""))
    step = Decimal(1).scaleb(k.as_tuple().exponent)
    value = Decimal(units).scaleb(-decimals)
    return value == k if -k.as_tuple().exponent >= decimals else abs(value - k) < step


def show(label, ours, decimals, api=None, api_decimals=None, recorded=None, note="", fixed=False):
    """Print one line. ours / api are ints in their own scales; recorded is a string in coins.
    fixed: the figure cannot move (a token supply), so missing the recorded one is a DIFF."""
    if isinstance(ours, str):
        verdict = "ERROR"
        line = f"{label} | ours {ours}"
    else:
        api_ok = None if api is None else abs(ours - api * 10 ** (decimals - api_decimals)) < 10 ** (decimals - api_decimals)
        recorded_ok = None if recorded is None else close_to_recorded(ours, decimals, recorded)
        if api_ok is False or (fixed and recorded_ok is False):
            verdict = "DIFF"
        elif recorded_ok is False:
            verdict = "UNCONF" if api is None else "MOVED"
        elif api_ok or recorded_ok:
            verdict = "MATCH"
        else:
            verdict = "NOREF"
        api_text = "n/a" if api is None else f"{coins(api, api_decimals)} (API 1e-{api_decimals})"
        line = (f"{label} | ours {coins(ours, decimals)} (chain 1e-{decimals}) | rosen {api_text} "
                f"| recorded {recorded or 'n/a'}")
    line = f"{verdict:5} | {line}" + (f" | {note}" if note else "")
    results.append((verdict, line))
    print(line, flush=True)


def record(verdict, text):
    line = f"{verdict:5} | {text}"
    results.append((verdict, line))
    print(line, flush=True)


def attempt(fn, *args):
    try:
        return fn(*args)
    except Exception as e:  # printed as ERROR, the run goes on
        return f"{type(e).__name__}: {e}"


def native_balances(wallets, assets):
    print("\n== native balance per wallet")
    ours_by_chain = {}
    for chain, addr, role in wallets:
        reader, dec = get_reader(chain), native_decimals(chain)
        ours = attempt(reader.native_balance, addr)
        api = api_dec = recorded = None
        referenced = role in ("lock", "cold")
        a = assets.get((chain, NATIVE.get(chain))) if referenced else None
        if a:
            for x in a.get("lockedPerAddress") or []:
                if x["address"].lower() == addr.lower():
                    api, api_dec = _http.to_int(x["amount"]), a["significantDecimals"]
        if referenced:
            recorded = next((v for (c, p), v in RECORDED_WALLET.items() if c == chain and addr.startswith(p)), None)
        show(f"native {chain} {role} {addr[:14]}", ours, dec, api, api_dec, recorded)
        if role in ("lock", "cold") and chain in NATIVE:
            ours_by_chain.setdefault(chain, []).append((ours, api))
        if hasattr(reader, "native_balance_by_source"):
            by = reader.native_balance_by_source(addr)
            good = {v for v in by.values() if isinstance(v, int)}
            if len(good) > 1:
                line = f"DIFF  | sources disagree {chain} {addr[:14]}: {by}"
                results.append(("DIFF", line))
                print(line)
            else:
                print(f"      |   by source: " + ", ".join(f"{h}={v}" for h, v in by.items()))
    print("\n== native total over lock + cold wallets")
    for chain, recorded in RECORDED_TOTAL.items():
        pairs = ours_by_chain.get(chain, [])
        bad = [o for o, _ in pairs if isinstance(o, str)]
        a = assets.get((chain, NATIVE[chain]))
        api = sum(_http.to_int(x["amount"]) for x in a["lockedPerAddress"]) if a else None
        ours = bad[0] if bad or not pairs else sum(o for o, _ in pairs)
        show(f"total {chain}", ours if pairs else "no wallet in the list", native_decimals(chain), api,
             a["significantDecimals"] if a else None, recorded)


def supplies():
    print("\n== token_supply (the Rosen API reports no supply, so its column is empty)")
    cases = [("BTC", c, "2100000000000000") for c in ("ergo", "cardano", "binance")]
    cases += [("ADA", c, "45000000000000000") for c in ("ergo", "ethereum", "binance", "bitcoin-runes")]
    out = {}
    for name, chain, raw in cases:
        token, dec = token_of(name, chain)
        ours = attempt(get_reader(chain).token_supply, token)
        out[name, chain] = ours
        note = "" if isinstance(ours, str) else f"raw {ours}, recorded raw {raw}"
        show(f"supply rs{name} {chain}", ours, dec, recorded=coins(int(raw), dec).replace(",", ""), note=note,
             fixed=True)
    return out


def held(wallets, supply):
    print("\n== wrapped ADA held by the bridge wallets (token_balance), and circulating = supply - held")
    api, api_dec = api_detail("ada")
    for chain, (recorded, recorded_circulating) in HELD_ADA.items():
        token, dec = token_of("ADA", chain)
        reader = get_reader(chain)
        parts = [(role, addr, attempt(reader.token_balance, addr, token))
                 for c, addr, role in wallets if c == chain and role in ("lock", "cold")]
        for role, addr, value in parts:
            print(f"      |   {chain} {role} {addr[:14]} holds "
                  + (value if isinstance(value, str) else coins(value, dec)))
        total = supply.get(("ADA", chain))
        values = [v for _, _, v in parts]
        bad = [v for v in values + [total] if isinstance(v, str)]
        ours = bad[0] if bad else sum(values)
        # no verdict: the API gives circulating, not holdings, so this is the next line rearranged
        if not bad:
            note = "not an independent check"
            off = ours - int(Decimal(recorded).scaleb(dec))
            gap = Decimal("45000000000") - Decimal(recorded) - Decimal(recorded_circulating)
            if gap:  # the table's two columns do not add up to the supply
                note += (f"; known error in the recorded table: its held + circulating misses the supply by {-gap} ADA, "
                         f"ours differs from its held by {off} raw units")
            elif not close_to_recorded(ours, dec, recorded):
                note += f"; differs from the recorded held by {off} raw units"
            print(f"      | held rsADA {chain} | ours {coins(ours, dec)} | recorded {recorded} | {note}")
        show(f"circulating rsADA {chain}", bad[0] if bad else total - ours, dec, api[chain], api_dec,
             recorded_circulating)


def describe(s):
    outs = "; ".join(f"{str(o['address'])[:14]} {o['amount']}" + (f" +{len(o['tokens'])}tok" if o["tokens"] else "")
                     for o in s["outputs"][:4])
    when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(s["time"])) if s["time"] else "unconfirmed"
    return f"{when} {s['txid']} fee {s['fee']} inputs {len(s['inputs'])} outputs {len(s['outputs'])}: {outs}"


def sample_spends(chain, role, addr, days):
    """Read one wallet's recent spends; days None means the whole history."""
    since = 0 if days is None else int(time.time()) - days * 86400
    label = f"spends {chain} {role} {addr[:14]}"
    try:
        got = get_reader(chain).spends(addr, since)
    except NotAvailable as e:
        if chain == "binance" or (chain == "ethereum" and addr.lower() == RELEASE_COLD):
            print(f"      | {label}: not available, as expected: {e}")
        else:
            record("ERROR", f"{label} | NotAvailable: {e}")
        return
    except Exception as e:
        record("ERROR", f"{label} | {type(e).__name__}: {e}")
        return
    span = "whole history" if days is None else f"last {days} days"
    print(f"      | {label}, {span}: {len(got)}" + (f"; {describe(got[0])}" if got else ""), flush=True)


def spends_checks(wallets):
    lock = {c: a for c, a, r in reversed(wallets) if r == "lock"}
    since = calendar.timegm((2026, 12, 23, 0, 0, 0))
    print("\n== spends, Bitcoin lock wallet since 2026-12-23 00:00 UTC (incident)")
    got = attempt(get_reader("bitcoin").spends, lock["bitcoin"], since)
    if isinstance(got, str):
        record("ERROR", f"spends bitcoin | {got}")
    else:
        print(f"      | {len(got)} spends")
        for txid in INCIDENT:
            s = next((s for s in got if s["txid"] == txid), None)
            paid = [o["amount"] for o in s["outputs"] if o["address"] == INCIDENT_PAYEE] if s else []
            record("MATCH" if paid == [INCIDENT_SATS] else "DIFF",
                   f"incident tx {describe(s) if s else txid + ' NOT RETURNED'} | to the recipient: {paid}, "
                   f"expected [{INCIDENT_SATS}]")
    print("\n== spends, one sample per lock wallet (newest entry)")
    for chain, days in (("ergo", 2), ("cardano", 3), ("bitcoin-runes", 120), ("ethereum", 14), ("binance", 14),
                        ("doge", 365), ("firo", 3), ("handshake", 7)):
        sample_spends(chain, "lock", lock[chain], days)
    print("\n== spends, cold wallets (newest entry)")
    for chain, addr, role in wallets:
        if role == "cold":
            sample_spends(chain, role, addr, COLD_DAYS.get(chain))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", action="store_true")
    if ap.parse_args().cache:
        install_cache()
    wallets, source = load_wallets()
    print(f"run {time.strftime('%Y-%m-%d %H:%M', time.gmtime())} UTC, {len(wallets)} wallets from {source}")
    assets = api_assets()
    native_balances(wallets, assets)
    supply = supplies()
    held(wallets, supply)
    spends_checks(wallets)
    counts = {v: sum(1 for x, _ in results if x == v)
              for v in ("MATCH", "MOVED", "UNCONF", "DIFF", "NOREF", "ERROR")}
    print("\n== summary: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    for v, line in results:
        if v in ("DIFF", "ERROR"):
            print(line)
    return 1 if counts["DIFF"] or counts["ERROR"] else 0


if __name__ == "__main__":
    sys.exit(main())
