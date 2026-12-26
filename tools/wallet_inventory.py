#!/usr/bin/env python3
"""Rosen Bridge wallet inventory with chain evidence. Read-only, stdlib only.

  python3 tools/wallet_inventory.py            gather evidence (cached) and write wallets.json,
                                               wallets-tieout.json, and into .cache/wallets/
                                               the holder lists and wallet reads behind them
                                               (made by the run, not part of this repository)
  python3 tools/wallet_inventory.py --check    recompute the tie-out using the wallet list in
                                               wallets.json; exit 1 if a wrapped token/chain pair
                                               neither ties nor has a written explanation
                                               or, without --offline, if a reply is over 1 hour old
  --offline                                    use .cache/ws1/ only; a missing reply raises
  --refresh                                    ignore .cache/ws1/ and read the sources again
  --accept-api-changes                         rewrite wallets.json although the Rosen API now
                                               omits a wallet it listed, reports an unknown one, or
                                               starts to report one it did not list

Raw replies are cached (gzip) under .cache/ws1/. A malformed or empty reply raises; it is never
read as a zero balance. Amounts are integers in the chain's own units.
"""
import argparse, datetime, gzip, hashlib, json, pathlib, sys, time, urllib.error, urllib.parse, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache" / "ws1"
EVIDENCE = ROOT / ".cache" / "wallets"
ROSEN = "https://app.rosen.tech/api/v1"
ERGO = "https://api.ergoplatform.com/api/v1"
KOIOS = "https://api.koios.rest/api/v1"
UNISAT = "https://open-api.unisat.io/v1/indexer"
RPC = {"ethereum": "https://ethereum-rpc.publicnode.com", "binance": "https://bsc-rpc.publicnode.com"}
PACE = {"open-api.unisat.io": 2.1, "api.blockcypher.com": 2.1}
REFRESH = False
OFFLINE = False
MAX_CHECK_AGE = datetime.timedelta(hours=1)
_last = {}
STAMPS = []  # read time of every reply used in this run
FRESH = set()  # replies already re-read under --refresh
RSN_AT_RETIRED = 946600152177  # raw units (3 decimals), Koios read 2026-12-24

DEFILLAMA_CHAIN = {"binance": "bsc"}
EVM_RELEASE_COLD = "0xc7ffbc04430945a9a71b894b02faeedd1043aaec"
EVM_COLD = "0x5f64a7a5fdaa1cf64e4507e7ca5be164e59efbbf"
EVM_RETIRED = "0x4f68032ebe64b353a22fe1d9b7a6af43dd38bacb"
CARDANO_RETIRED = "addr1q9natawjmgt2h4rycrs52a60jdjcxp4e5efatmkqhz0qdyuswar59uaz2t4rus7uutr95kku39v2ccvlfgah5vt5l4msfczj5t"
ERGO_DEPLOYER = "9iHgXoqrq6mTqTeUUY6XQs1Ea6yjWsM8YdoipKDXzp5NJ6su3zM"
RUNES_COLD = "bc1pzqctqtrxjqmcz4mflsn22taum324uc5caxtm5slg52mjqscue2aq7vq82n"
REPO_NFT = "eedb853086719c0783f2270f13f8dfae0d39d559deea10ff8f3eeb64567cfb6b"
# Fee wallets: address -> (output of reward transaction FEE_TX, guard-service config name it lines up with)
FEE_TX = "21f6eefe0dd37203e0bd04fe3108823309044173de5dc1262f92cb96448a1d38"
FEE_WALLETS = {
    "HNJiaJVyw1qz5jgKrEemNwnJd2Mc5FJgsNTDMkMrx73pVyxcinng2m8cDyMktacXQjvBsvNoMxucxmme66RPeCAz9bV3fPFYPo4umKZVwkQosRktScyUvQ8o8PPe64K6fu5iFVCvMbjgi47q3CBQS42e9xDNa8xwVf35a6sL7sXMzDZVfgbo7S9F1ufKhDgC4nFuxucyJp1Q7TXQifbuorHEfACknKoXhyvS7ddHBXPFVdrDTWpi17HUsgZPZQGosjUjkHWHZRuBv8H73JwB3ifA2R8HSriN2xgNNZWE4sWYhvVdVQ6UiXxjD1yqKwABKg189v4chCgTFNd4qy6RVoMVJs17Fe1vxRN9eaMwAowi3ok1hLGjMSsinxKY8vHkRdXPTqLyUTDQVkZ8DrDfsbdoDYrqpybrUjsD6wBPGpqr13NqFbyW727FYwV8SoAnvDRbkcZ21EQ8u4HeYePgDdQMEMwqzqRUHgVY3evBtPfEELbQphjVTm1p5FkRcF5yuvREj72oG4xt3": (41, "bridgeFeeDefaultAddress"),
    "HNJiaJVyw1z7GmWFmy7YmwutB3rDGSMsGc81obWpaStTYhmvW6rKkQfJg8MZxbVqnv5Y63z4Au3FNEeB69jpz4rqa8PyAVmjcPdD3tHWePSYTfzWNgXAoyxAMdZ8ETcPiATVNMKCZK75r8jusU7sr4q7zCCt9L9hrfddaR1HcA7NdGsTPFdNQ68wEF2nuHQPpkAbvMg5WYNYXSD9VZwKLa9KnqtnoS1JqMwXJj3PdTzbncA7TGEXw1Z2k3SdMXyE3S4yDJcn49yt18r1eB51JGjMznbY3vSPsuKw5tQMvnCjssGLzjLgs54ZMqv1Hm84TpiPVfmjyCcuxoNeckufito7Ks46EmigKhteMXYHUWNBGoCHLh3x3wuJ7QnnspX9HqEub6t9J1pP7HQfDg8Wgioais1pCMVVSRmbq7hRjXhgHEkLeiixxh3XSb8hXkwbdi5JyDDVJ94jXLdRpZfG4rWjrwm5PLCF9sCENPxFrMEqWmQoj3MpMUzkZDEqjrvTgWyshbgwbqPCA": (44, "emissionAddress"),
    "9hp3fH6LkT5tkKqrYUXX4J2D1TEYcBht62RhU6EXnSXCdrBH5jQ": (45, "networkFeeRepoAddress"),
}
# Ergo holder lists are re-read this many times when offset paging returned fewer boxes than the total
ERGO_REREADS = 3
# the share of a token's supply above which a holder is treated as holding pre-minted stock
PREMINT_SHARE = 100  # 1/100
DUST = 10  # raw units; a balance or a shortfall of this size or less is ignored


def is_short(locked_minus_circulating):
    """Locked is below circulating by more than dust (many assets show a constant offset of 1 unit)."""
    return locked_minus_circulating < -DUST
# Ergo holder lists are paged by offset and the explorer times out on deep offsets; above this many
# boxes the list is not read and only the supply-minus-bridge bound applies.
MAX_ERGO_BOXES = 5000


def wallet_table():
    """(chain, address, role). Lock and cold wallets in the release file are taken from it."""
    rel = json.loads((ROOT / "reference" / "contracts-public-launch-7.2.0.json").read_text())
    llama = json.loads((ROOT / "llama_addresses.json").read_text())["owners"]
    ergo_cold, cardano_cold = rel["ergo"]["addresses"]["cold"], rel["cardano"]["addresses"]["cold"]
    lock = {c: rel[c]["addresses"]["lock"] for c in
            ("ergo", "cardano", "bitcoin", "ethereum", "binance", "doge", "firo", "handshake", "bitcoin-runes")}
    table = [(c, a, "lock") for c, a in lock.items()]
    table += [("ergo", ergo_cold, "cold"), ("cardano", cardano_cold, "cold"), ("bitcoin-runes", RUNES_COLD, "cold")]
    for c in ("ethereum", "binance"):
        table += [(c, EVM_COLD, "cold"), (c, EVM_RELEASE_COLD, "cold"), (c, EVM_RETIRED, "retired")]
    table += [("cardano", CARDANO_RETIRED, "retired"), ("ergo", ERGO_DEPLOYER, "deployer")]
    table += [("ergo", a, "fee") for a in FEE_WALLETS]
    order = ["ergo", "cardano", "bitcoin", "ethereum", "binance", "doge", "firo", "handshake", "bitcoin-runes"]
    table.sort(key=lambda r: (order.index(r[0]), ["lock", "cold", "retired", "deployer", "fee"].index(r[2])))
    return [(c, norm(a), r) for c, a, r in table], rel, llama


# ---------------------------------------------------------------- fetch and cache
def fetch(url, body=None, valid=lambda r: True, again=False):
    """GET (or POST when body is given) JSON, paced per host, cached on disk after validation.

    again=True reads the source even when a reply is cached."""
    data = None if body is None else json.dumps(body, sort_keys=True).encode()
    key = hashlib.sha256(url.encode() + b"\0" + (data or b"")).hexdigest()[:32]
    path = CACHE / f"{key}.json.gz"
    if path.exists() and not again and (not REFRESH or key in FRESH):
        saved = json.loads(gzip.decompress(path.read_bytes()))
        STAMPS.append(saved["read"])
        return saved["reply"]
    if OFFLINE:
        raise RuntimeError(f"--offline: no cached reply for {url} {'' if body is None else str(body)[:120]}")
    host = urllib.parse.urlsplit(url).netloc
    err = None
    for attempt in range(6):
        wait = _last.get(host, 0) + PACE.get(host, 1.05) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            headers = {"User-Agent": "rosen-reserve-monitor/0", "Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            raw = urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=90).read()
            reply = json.loads(raw)
            if not valid(reply):
                raise ValueError(f"unexpected reply: {raw[:200]!r}")
            break
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code} {e.read()[:200]!r}"
            if e.code != 429 and e.code < 500:
                raise RuntimeError(f"{url}: {err}")
        except Exception as e:  # timeouts, resets, bad JSON, invalid shape
            err = repr(e)
        finally:
            _last[host] = time.monotonic()
        print(f"  retry {attempt + 1} {host}: {err[:160]}", file=sys.stderr)
        time.sleep(5 * 2 ** attempt)
    else:
        raise RuntimeError(f"fetch failed {url}: {err}")
    CACHE.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
    STAMPS.append(stamp)
    FRESH.add(key)
    path.write_bytes(gzip.compress(json.dumps({"url": url, "body": body, "read": stamp, "reply": reply}).encode()))
    return reply


def is_int(x):
    return isinstance(x, int) or (isinstance(x, str) and x.isascii() and x.isdigit())


def norm(a):
    return a.lower() if a.startswith("0x") else a


# ---------------------------------------------------------------- reference and Rosen API
def token_map():
    return json.loads((ROOT / "reference" / "tokensMap-public-launch-7.2.0.json").read_text())["tokens"]


def rosen_assets():
    items, total = [], 1
    while len(items) < total:
        page = fetch(f"{ROSEN}/assets?offset={len(items)}&limit=100",
                     valid=lambda r: isinstance(r.get("items"), list) and r["items"] and is_int(r.get("total")))
        items += page["items"]
        total = int(page["total"])
    return items


def rosen_detail(asset_id):
    return fetch(f"{ROSEN}/assets/detail/{urllib.parse.quote(asset_id, safe='')}",
                 valid=lambda r: isinstance(r.get("token"), dict) and isinstance(r.get("bridged"), list))


def assets_table():
    """One record per token-map entry, joined to the Rosen asset by the Ergo-side token id."""
    by_ergo = {}
    for a in rosen_assets():
        other = by_ergo.get(a["ergoSideTokenId"])
        if other is not None:
            raise RuntimeError(f"two Rosen API assets share ergoSideTokenId {a['ergoSideTokenId']}: "
                               f"{other['name']} and {a['name']}")
        by_ergo[a["ergoSideTokenId"]] = a
    known = {entry["ergo"]["tokenId"] for entry in token_map()}
    extra = [f"{a['name']} ({i})" for i, a in by_ergo.items() if i not in known]
    if extra:
        raise RuntimeError(f"Rosen API assets missing from the token map: {', '.join(extra)}")
    out = []
    for entry in token_map():
        ergo_id = entry["ergo"]["tokenId"]
        a = by_ergo.get(ergo_id)
        if a is None:
            raise RuntimeError(f"token map entry {entry['ergo']['name']} has no Rosen API asset")
        home = [c for c, v in entry.items() if v["residency"] == "native"]
        if len(home) != 1:
            raise RuntimeError(f"{ergo_id}: expected one home chain, got {home}")
        out.append({"name": a["name"], "entry": entry, "api": a, "home": home[0]})
    return out


# ---------------------------------------------------------------- per-chain holder reads
def ergo_balance(addr):
    r = fetch(f"{ERGO}/addresses/{addr}/balance/confirmed",
              valid=lambda r: is_int(r.get("nanoErgs")) and isinstance(r.get("tokens"), list))
    return int(r["nanoErgs"]), {t["tokenId"]: int(t["amount"]) for t in r["tokens"]}


def ergo_token(token_id):
    """(supply, holder totals, incomplete) from every unspent box holding the token.

    Offset paging can repeat some boxes and so miss others. The list is then read again, and
    incomplete is {"read": distinct boxes, "total": boxes reported} if it never matched."""
    info = fetch(f"{ERGO}/tokens/{token_id}", valid=lambda r: is_int(r.get("emissionAmount")))
    supply = int(info["emissionAmount"])
    for attempt in range(1 + ERGO_REREADS):
        boxes, offset = {}, 0
        while True:
            page = fetch(f"{ERGO}/boxes/unspent/byTokenId/{token_id}?offset={offset}&limit=100",
                         valid=lambda r: isinstance(r.get("items"), list) and is_int(r.get("total"))
                         and int(r["total"]) > 0 and (r["items"] or offset >= int(r["total"])),
                         **({"again": True} if attempt else {}))
            total = int(page["total"])
            if total > MAX_ERGO_BOXES:  # too deep to page
                return supply, None, None
            if total == 0 or (not page["items"] and offset < total):
                raise RuntimeError(f"token {token_id}: empty holder page at offset {offset} of {total}")
            for b in page["items"]:
                amt = sum(int(x["amount"]) for x in b["assets"] if x["tokenId"] == token_id)
                boxes[b["boxId"]] = (b["address"], amt)
            offset += 100
            if offset >= total:
                break
        incomplete = None if len(boxes) == total else {"read": len(boxes), "total": total}
        if incomplete is None or OFFLINE:
            break
    holders = {}
    for addr, amt in boxes.values():
        holders[addr] = holders.get(addr, 0) + amt
    return supply, holders, incomplete


def cardano_supplies(units):
    reply = fetch(f"{KOIOS}/asset_info", {"_asset_list": units},
                  valid=lambda r: isinstance(r, list) and len(r) == len(units) and all(is_int(x.get("total_supply")) for x in r))
    return {(x["policy_id"], x["asset_name"] or ""): int(x["total_supply"]) for x in reply}


def cardano_holders(policy, name):
    holders, offset = {}, 0
    while True:
        page = fetch(f"{KOIOS}/asset_addresses?_asset_policy={policy}&_asset_name={name}&offset={offset}&limit=1000",
                     valid=lambda r: isinstance(r, list) and (offset > 0 or r) and all(is_int(x.get("quantity")) for x in r))
        for x in page:
            holders[x["payment_address"]] = holders.get(x["payment_address"], 0) + int(x["quantity"])
        if len(page) < 1000:
            return holders
        offset += 1000


def runes_token(rune_id):
    info = fetch(f"{UNISAT}/runes/{rune_id}/info",
                 valid=lambda r: r.get("code") == 0 and is_int((r.get("data") or {}).get("supply")))["data"]
    holders, start = {}, 0
    while True:
        d = fetch(f"{UNISAT}/runes/{rune_id}/holders?start={start}&limit=100",
                  valid=lambda r: r.get("code") == 0 and isinstance((r.get("data") or {}).get("detail"), list))["data"]
        for x in d["detail"]:
            holders[x["address"]] = int(x["amount"])
        start += 100
        if start >= int(d["total"]):
            return int(info["supply"]), int(info["divisibility"]), holders


def evm_rpc(chain, calls):
    """JSON-RPC batch of (method, params); returns results in order, raising on any error."""
    out = []
    for i in range(0, len(calls), 40):
        body = [{"jsonrpc": "2.0", "id": n, "method": m, "params": p} for n, (m, p) in enumerate(calls[i:i + 40])]
        reply = fetch(RPC[chain], body, valid=lambda r: isinstance(r, list) and len(r) == len(body)
                      and all(isinstance(x.get("result"), str) and x["result"].startswith("0x") for x in r))
        out += [x["result"] for x in sorted(reply, key=lambda x: x["id"])]
    return out


def evm_uint(word):
    if len(word) != 66:
        raise RuntimeError(f"expected a 32-byte word, got {word!r}")
    return int(word, 16)


def evm_tokens(chain, tokens, wallets):
    """{token: (total supply, {wallet: balance})} for the given ERC-20 tokens and wallets."""
    calls = []
    for t in tokens:
        calls.append(("eth_call", [{"to": t, "data": "0x18160ddd"}, "latest"]))
        for w in wallets:
            calls.append(("eth_call", [{"to": t, "data": "0x70a08231" + w[2:].rjust(64, "0")}, "latest"]))
    res = iter(evm_rpc(chain, calls))
    return {t: (evm_uint(next(res)), {w: evm_uint(next(res)) for w in wallets}) for t in tokens}


# ---------------------------------------------------------------- tie-out
def scale(api_amount, chain_decimals, significant):
    """Rosen API amount (significantDecimals) as chain units, and the size of one API unit."""
    if chain_decimals < significant:
        raise RuntimeError("chain has fewer decimals than the API reports")
    unit = 10 ** (chain_decimals - significant)
    return int(api_amount) * unit, unit


def tie_out(wallets):
    """Every wrapped token on every chain: supply minus bridge holdings against the Rosen figure."""
    assets = assets_table()
    held_by = {}
    for w in wallets:
        if w["bridge_held"]:
            held_by.setdefault(w["chain"], []).append(w["address"])
    wrapped = {}
    for a in assets:
        for chain, v in a["entry"].items():
            if v["residency"] == "wrapped":
                wrapped.setdefault(chain, []).append((a, v))
    # the Rosen figures are read first, next to the chain reads they are compared with
    details = {a["api"]["id"]: rosen_detail(a["api"]["id"]) for a in assets}
    for a in assets:
        chains = [b["chain"] for b in details[a["api"]["id"]]["bridged"]]
        allowed = {c for c, v in a["entry"].items() if v["residency"] == "wrapped"}
        if len(chains) != len(set(chains)):
            raise RuntimeError(f"{a['name']}: the Rosen API repeats a chain in bridged: {chains}")
        if set(chains) - allowed:
            raise RuntimeError(f"{a['name']}: the Rosen API reports wrapped supply on {sorted(set(chains) - allowed)}, "
                               "which the token map does not list as wrapped")
    reads = {}  # (chain, token id) -> (supply, holders or None, {bridge wallet: amount})
    incomplete = {}  # (chain, token id) -> {"read": distinct boxes, "total": boxes reported}
    for chain, items in wrapped.items():
        print(f"reading {chain}: {len(items)} wrapped tokens", file=sys.stderr, flush=True)
        if chain == "ergo":
            balances = {w: ergo_balance(w)[1] for w in held_by.get(chain, [])}
            for a, v in items:
                t = v["tokenId"]
                supply, holders, short = ergo_token(t)
                if short:
                    incomplete[chain, t] = short
                # bridge wallets come from the atomic balance read, not from the paged box list
                reads[chain, t] = (supply, holders, {w: b.get(t, 0) for w, b in balances.items()})
        elif chain == "cardano":
            units = [[v["extra"]["policyId"], v["extra"]["assetName"]] for _, v in items]
            supplies = cardano_supplies(units)
            for a, v in items:
                p, n = v["extra"]["policyId"], v["extra"]["assetName"]
                holders = cardano_holders(p, n)
                reads[chain, v["tokenId"]] = (supplies[p, n], holders, {w: holders.get(w, 0) for w in held_by.get(chain, [])})
        elif chain == "bitcoin-runes":
            for a, v in items:
                supply, divisibility, holders = runes_token(v["tokenId"])
                if divisibility != v["decimals"]:
                    raise RuntimeError(f"rune {v['tokenId']}: divisibility {divisibility} != token map {v['decimals']}")
                # UniSat returns supply and holder amounts in the rune's smallest unit
                reads[chain, v["tokenId"]] = (supply, holders, {w: holders.get(w, 0) for w in held_by.get(chain, [])})
        elif chain in RPC:
            res = evm_tokens(chain, [v["tokenId"] for _, v in items], held_by.get(chain, []))
            for a, v in items:
                supply, bal = res[v["tokenId"]]
                reads[chain, v["tokenId"]] = (supply, None, bal)
        else:
            raise RuntimeError(f"wrapped tokens on a chain with no reader: {chain}")
    rows = []
    for a in assets:
        api = a["api"]
        detail = details[api["id"]]
        theirs = {b["chain"]: b for b in detail["bridged"]}
        locked = sum(int(x["amount"]) for x in api.get("lockedPerAddress") or [])
        for chain, v in a["entry"].items():
            if v["residency"] != "wrapped":
                continue
            supply, holders, held = reads[chain, v["tokenId"]]
            circulating = supply - sum(held.values())
            row = {"asset": a["name"], "chain": chain, "home_chain": a["home"], "token_id": v["tokenId"],
                   "decimals": v["decimals"], "significant_decimals": api["significantDecimals"],
                   "supply": supply, "held": held, "circulating": circulating,
                   "rosen_wrapped": None, "difference": None,
                   "rosen_locked_on_home": scale(locked, v["decimals"], api["significantDecimals"])[0]}
            if chain in theirs:
                if norm(theirs[chain]["birdgedTokenId"]) != norm(v["tokenId"]):
                    raise RuntimeError(f"{a['name']} {chain}: Rosen token id differs from the token map")
                amount, unit = scale(theirs[chain]["amount"], v["decimals"], api["significantDecimals"])
                row.update(rosen_wrapped=amount, difference=circulating - amount, api_unit=unit)
            if (chain, v["tokenId"]) in incomplete:
                row["holder_list_incomplete"] = incomplete[chain, v["tokenId"]]
            if holders is not None:
                row["_holders"] = holders
                if sum(holders.values()) != supply:
                    row["holder_list_minus_supply"] = sum(holders.values()) - supply
            rows.append(row)
    return rows


def explain(row):
    """(status, explanation). status: exact, explained or unexplained."""
    if row["difference"] == 0:
        return "exact", ""
    if row["difference"] is not None and 0 < row["difference"] < row["api_unit"]:
        return "explained", "The API states amounts in significantDecimals; the remainder is below one API unit."
    for rule in EXPLANATIONS:
        if rule["match"](row):
            return "explained", rule["text"]
    return "unexplained", ""


# Written explanations. Each one is bounded, so a larger or different gap stays unexplained.
EXPLANATIONS = [
    {"match": lambda r: r["chain"] == "cardano" and r["asset"] == "RSN"
        and r["held"].get(CARDANO_RETIRED) == RSN_AT_RETIRED and r["difference"] == -RSN_AT_RETIRED,
     "text": "The Rosen API counts the RSN in the retired Cardano wallet (addr1q9nataw...) as wrapped outstanding; "
             "this file counts it as bridge-held. The difference equals that holding to the unit (946,600,152.177 RSN). "
             "With it subtracted, circulating wrapped RSN is below the RSN locked on Ergo; counted as circulating it "
             "would exceed the locked amount by about 946.6M RSN. The wallet is counted as the bridge's: "
             "DefiLlama's list named it as cold from 2025-01-26 to 2025-11-12."},
]


# ---------------------------------------------------------------- wallet reads
def read_wallet(chain, addr, wrapped):
    """Native balance (chain units) and holdings of the wrapped tokens of this chain."""
    tokens = [v["tokenId"] for _, v in wrapped]
    out = {"native": None, "wrapped": {}}
    if chain == "ergo":
        nano, held = ergo_balance(addr)
        out.update(native=nano, native_source="api.ergoplatform.com balance/confirmed",
                   wrapped={t: held[t] for t in tokens if held.get(t)}, token_types=len(held),
                   repo_nft_units=held.get(REPO_NFT, 0))
    elif chain == "cardano":
        info = fetch(f"{KOIOS}/address_info", {"_addresses": [addr]},
                     valid=lambda r: isinstance(r, list) and len(r) == 1 and is_int(r[0].get("balance")))
        held, offset = {}, 0
        while True:
            page = fetch(f"{KOIOS}/address_assets?offset={offset}&limit=1000", {"_addresses": [addr]},
                         valid=lambda r: isinstance(r, list) and all(is_int(x.get("quantity")) for x in r))
            for x in page:
                held[x["policy_id"], x["asset_name"] or ""] = int(x["quantity"])
            if len(page) < 1000:
                break
            offset += 1000
        mine = {v["tokenId"]: held.get((v["extra"]["policyId"], v["extra"]["assetName"]), 0) for _, v in wrapped}
        out.update(native=int(info[0]["balance"]), native_source="Koios address_info",
                   wrapped={t: n for t, n in mine.items() if n}, token_types=len(held))
    elif chain in RPC:
        native, code = evm_rpc(chain, [("eth_getBalance", [addr, "latest"]), ("eth_getCode", [addr, "latest"])])
        res = evm_tokens(chain, tokens, [addr]) if tokens else {}
        mine = {t: bal[addr] for t, (_, bal) in res.items() if bal[addr]}
        out.update(native=int(native, 16), native_source=f"{RPC[chain]} eth_getBalance",
                   code_bytes=(len(code) - 2) // 2, wrapped=mine, token_types=len(mine))
    elif chain in ("bitcoin", "bitcoin-runes"):
        r = fetch(f"https://mempool.space/api/address/{addr}",
                  valid=lambda r: is_int((r.get("chain_stats") or {}).get("funded_txo_sum")))["chain_stats"]
        out.update(native=r["funded_txo_sum"] - r["spent_txo_sum"], native_source="mempool.space confirmed sats")
    elif chain == "doge":
        r = fetch(f"https://api.blockcypher.com/v1/doge/main/addrs/{addr}/balance",
                  valid=lambda r: is_int(r.get("final_balance")))
        out.update(native=int(r["balance"]), native_source="api.blockcypher.com balance (confirmed)")
    elif chain == "firo":
        r = fetch(f"https://explorer.firo.org/insight-api-zcoin/addr/{addr}/?noTxList=1",
                  valid=lambda r: is_int(r.get("balanceSat")))
        out.update(native=int(r["balanceSat"]), native_source="explorer.firo.org balanceSat")
    elif chain == "handshake":
        r = fetch(f"https://hsd.ergexplorer.com/coin/address/{addr}",
                  valid=lambda r: isinstance(r, list) and r and all(is_int(x.get("value")) for x in r))
        out.update(native=sum(int(x["value"]) for x in r), native_source=f"hsd.ergexplorer.com, {len(r)} coins")
    return out


def address_class(chain, addr, wallets, contracts):
    if (chain, addr) in wallets:
        return f"bridge wallet ({wallets[chain, addr]})"
    if chain == "ergo":
        if addr in contracts:
            return f"release-file contract {contracts[addr]}"
        return "key address (P2PK)" if addr.startswith("9") and len(addr) == 51 else "script address (contract)"
    if chain == "cardano":
        script = addr.startswith(("addr1z", "addr1x", "addr12", "addr1w"))
        return "script address (contract)" if script else "key address"
    return "address (not classifiable from its form)"


def api_changes(old_wallets, table, api_addr):
    """What a rebuild would absorb silently: wallets the Rosen API stopped or started listing, and unknown ones."""
    out = [f"NO LONGER REPORTED {w['chain']}: {w['address']} (role {w['role']})" for w in old_wallets
           if w["sources"]["rosen_api"] and (w["chain"], norm(w["address"])) not in api_addr]
    out += [f"NOW REPORTED {w['chain']}: {w['address']} (role {w['role']})" for w in old_wallets
            if not w["sources"]["rosen_api"] and (w["chain"], norm(w["address"])) in api_addr]
    listed = {(c, a) for c, a, _ in table}
    out += [f"NOT IN THE WALLET TABLE {c}: {a} (reported for {', '.join(names)})"
            for (c, a), names in sorted(api_addr.items()) if (c, a) not in listed]
    return out


def build(accept_api_changes=False):
    table, rel, llama = wallet_table()
    assets = assets_table()
    wrapped = {}
    for a in assets:
        for chain, v in a["entry"].items():
            if v["residency"] == "wrapped":
                wrapped.setdefault(chain, []).append((a, v))
    api_addr = {}
    for a in assets:
        for x in a["api"].get("lockedPerAddress") or []:
            api_addr.setdefault((a["api"]["chain"], norm(x["address"])), []).append(a["name"])
    previous = ROOT / "wallets.json"
    if previous.exists():
        changes = api_changes(json.loads(previous.read_text())["wallets"], table, api_addr)
        for line in changes:
            print(f"API CHANGE {line}")
        if changes and not accept_api_changes:
            print("Nothing written. Check each change, then run again with --accept-api-changes.")
            sys.exit(1)
    print("reading wallets", file=sys.stderr, flush=True)
    reads = {(c, a): read_wallet(c, a, wrapped.get(c, [])) for c, a, _ in table}

    wallets = []
    for chain, addr, role in table:
        r = reads[chain, addr]
        release = [k for k, v in rel.get(chain, {}).get("addresses", {}).items() if norm(v) == addr] if addr else []
        llama_key = DEFILLAMA_CHAIN.get(chain, chain)
        wallets.append({"chain": chain, "address": addr, "role": role, "bridge_held": role in ("lock", "cold"),
                        "sources": {"holder_evidence": False,
                                    "release_7_2_0": bool(release),
                                    "rosen_api": (chain, addr) in api_addr,
                                    "defillama": addr in {norm(x) for x in llama.get(llama_key, [])}}})

    # retired and deployer wallets count as bridge-held only if they hold pre-minted stock
    supplies = {(r["chain"], r["token_id"]): r["supply"] for r in tie_out(wallets)}
    for w in wallets:
        held = reads[w["chain"], w["address"]]["wrapped"]
        premint = [t for t, n in held.items() if n * PREMINT_SHARE >= supplies[w["chain"], t]]
        reads[w["chain"], w["address"]]["premint_tokens"] = len(premint)
        # a fee wallet's wrapped balance is fee income in circulation, not pre-minted stock
        w["sources"]["holder_evidence"] = bool(held) and w["role"] != "fee"
        if w["role"] in ("retired", "deployer"):
            w["bridge_held"] = bool(premint)
    rows = tie_out(wallets)
    for w in wallets:
        if w["chain"] != "bitcoin-runes":
            continue
        # Runes holdings come from the holder lists
        r, mine = reads[w["chain"], w["address"]], [x for x in rows if x["chain"] == "bitcoin-runes"]
        r["wrapped"] = {x["token_id"]: x["held"][w["address"]] for x in mine if x["held"].get(w["address"])}
        r["premint_tokens"] = sum(x["held"].get(w["address"], 0) * PREMINT_SHARE >= x["supply"] for x in mine)
        w["sources"]["holder_evidence"] = bool(r["wrapped"])

    for w in wallets:
        r = reads[w["chain"], w["address"]]
        key = (w["chain"], w["address"])
        text = [f"Run {max(STAMPS)[:10]}: native balance {r['native']} raw units ({r['native_source']});"]
        if w["chain"] in wrapped:
            text.append(f"holds {len(r['wrapped'])} of {len(wrapped[w['chain']])} wrapped tokens of this chain, "
                        f"{r['premint_tokens']} of them at 1% or more of supply.")
        if "code_bytes" in r:
            text.append(f"eth_getCode: {r['code_bytes']} bytes.")
        text.append(f"Rosen API lockedPerAddress lists it for {len(api_addr[key])} assets." if key in api_addr
                    else "Rosen API lockedPerAddress does not list it.")
        text.append("Release file and DefiLlama flags were read from reference/ and llama_addresses.json.")
        if w["role"] == "fee":
            output, _ = FEE_WALLETS[w["address"]]
            text.append(f"Read on 2026-12-24: output {output} of transaction {FEE_TX} pays it. Role inferred from the "
                        "output order of reward transaction 21f6eefe… against guard-service eventOrder.ts at b1f5ab6; "
                        "no production guard config seen; ownership not proven.")
        w["evidence"] = " ".join(text)
        w["notes"] = note(w, r, max(STAMPS)[:10])

    public = [public_row(r) for r in rows]
    contracts = {v: f"{c}.{k}" for c, d in rel.items() if isinstance(d, dict)
                 for k, v in d.get("addresses", {}).items() if v}
    roles = {(w["chain"], w["address"]): w["role"] for w in wallets}
    totals = []
    for a in assets:
        mine = [p for p in public if p["asset"] == a["name"] and p["token_id"] in
                {v["tokenId"] for v in a["entry"].values()}]
        if not mine:
            continue
        # circulating sums are compared in Rosen significant decimals, rounded down
        sig = a["api"]["significantDecimals"]
        circ = sum(p["circulating"] // 10 ** (p["decimals"] - sig) for p in mine)
        locked = sum(int(x["amount"]) for x in a["api"].get("lockedPerAddress") or [])
        listed = int(a["api"]["bridged"])
        totals.append({"asset": a["name"], "rosen_list_bridged": listed,
                       "rosen_detail_sum": sum(int(b["amount"]) for b in rosen_detail(a["api"]["id"])["bridged"]),
                       "locked_source": "Rosen API lockedPerAddress", "home_chain": a["home"], "significant_decimals": sig,
                       "rosen_locked": locked, "circulating_from_chains": circ, "locked_minus_circulating": locked - circ})

    spare = {t["asset"]: t["locked_minus_circulating"] for t in totals}
    holders_out, candidates, not_listed = [], [], []
    for r in rows:
        if "_holders" not in r:
            not_listed.append({"chain": r["chain"], "asset": r["asset"], "supply": r["supply"],
                               "held_outside_bridge": r["circulating"], "rosen_locked_on_home": r["rosen_locked_on_home"]})
            continue
        ranked = sorted(r["_holders"].items(), key=lambda x: (-x[1], x[0]))
        top = []
        for i, (addr, n) in enumerate(ranked):
            cls = address_class(r["chain"], addr, roles, contracts)
            why = []
            if (r["chain"], addr) not in roles:
                if n * PREMINT_SHARE >= r["supply"]:
                    why.append("1% or more of supply")
                if n > r["rosen_locked_on_home"]:
                    why.append("more than is locked on the home chain")
                if n > DUST and n * 20 >= r["circulating"]:
                    why.append("5% or more of circulating")
                unit = 10 ** (r["decimals"] - r["significant_decimals"])
                if is_short(spare[r["asset"]]) and n > -spare[r["asset"]] * unit:
                    why.append("more than the asset's shortfall")
            if why:
                candidates.append({"chain": r["chain"], "asset": r["asset"], "address": addr, "amount": n,
                                   "supply": r["supply"], "rosen_locked_on_home": r["rosen_locked_on_home"],
                                   "class": cls, "why": why})
            if i < 5:
                top.append({"address": addr, "amount": n, "class": cls})
        holders_out.append({"chain": r["chain"], "asset": r["asset"], "holders": len(ranked),
                            "held_outside_bridge": r["circulating"], "top": top})

    for c in candidates:
        if c["amount"] <= DUST:
            c["verdict"] = "not a bridge wallet: dust of 10 raw units or fewer"
        elif not is_short(spare[c["asset"]]):
            c["verdict"] = "no deficit requires this to be a bridge wallet; ownership not checked"
        else:
            c["verdict"] = "UNRESOLVED: circulating supply of the asset exceeds what is locked"

    native_only = []
    for chain in ("bitcoin", "doge", "firo", "handshake"):
        a = [x for x in assets if x["home"] == chain and x["entry"][chain]["tokenId"] in
             ("btc", "doge", "firo", "hns")]
        if len(a) != 1:
            raise RuntimeError(f"expected one native coin on {chain}")
        t = [t for t in totals if t["asset"] == a[0]["name"]][0]
        lock = [w["address"] for w in wallets if w["chain"] == chain]
        decimals, sig = a[0]["entry"][chain]["decimals"], t["significant_decimals"]
        native_only.append({"chain": chain, "asset": a[0]["name"], "decimals": decimals,
                            "lock_balance_from_chain": sum(reads[chain, x]["native"] for x in lock),
                            "rosen_locked": t["rosen_locked"] * 10 ** (decimals - sig),
                            "circulating_wrapped_from_chains": t["circulating_from_chains"] * 10 ** (decimals - sig),
                            "unlisted_cold_wallet": "not proven either way"})

    day = max(STAMPS)[:10]
    exact = sum(p["status"] == "exact" for p in public)
    bad = sum(p["status"] == "unexplained" for p in public)
    summary = {"pairs": len(public), "exact": exact, "explained": len(public) - exact - bad, "unexplained": bad}
    write(ROOT / "wallets.json", {
        "read": day, "replies_read_between": [min(STAMPS), max(STAMPS)], "tie_out_file": "wallets-tieout.json",
        "generated_by": "tools/wallet_inventory.py",
        "source_flags": {"holder_evidence": "today the wallet holds a balance of at least one wrapped token of its chain; "
                                            "always false for fee wallets, whose balances are fee income in circulation",
                         "release_7_2_0": "lock or cold in reference/contracts-public-launch-7.2.0.json",
                         "rosen_api": "in lockedPerAddress of the live /assets reply",
                         "defillama": "in llama_addresses.json (registry as read 2026-12-24)"},
        "wallets": wallets, "not_proven": NOT_PROVEN + holder_notes(rows, spare, roles)})
    write(ROOT / "wallets-tieout.json", {"read": day, "units": "integers in each chain's own decimals",
                                         "summary": summary, "pairs": public, "asset_totals": totals,
                                         "chains_without_wrapped_tokens": native_only})
    write(EVIDENCE / "holders.json", {"read": day, "candidate_rule": "not a listed wallet, and holds 1% of supply, or more than is locked, or 5% "
                                      "of circulating (over 10 raw units), or more than the asset's shortfall (over 10 raw units)",
                                      "tokens": holders_out, "candidates": candidates,
                                      "no_holder_list": not_listed})
    write(EVIDENCE / "wallet-reads.json", {"read": day, "wallets": [
        {"chain": c, "address": a, "role": role, **{k: v for k, v in reads[c, a].items()}} for c, a, role in table]})
    print(json.dumps(summary), f"candidates {len(candidates)}")


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False) + "\n")


NOTES = {
    CARDANO_RETIRED:
        "An old cold wallet of the bridge: DefiLlama's list named it as cold from 2025-01-26 to 2025-11-12 "
        "(DefiLlama-Adapters, projects/rosen-bridge/index.js). Not in release 7.2.0 or the Rosen API. "
        "Holds pre-minted wrapped RSN, so bridge_held is true. It also "
        "holds rsDOGE, rsUSE and rsNIGHT units under token ids that release 7.2.0 does not list.",
    EVM_RETIRED:
        "An old hot wallet of the bridge on Binance: DefiLlama's list named it from 2025-02-18 to 2025-11-12 "
        "(DefiLlama-Adapters, projects/rosen-bridge/index.js). "
        "Holds no wrapped token of release 7.2.0 on either EVM chain, so bridge_held is false.",
    EVM_COLD:
        "Cold wallet in use: holds pre-minted wrapped supply. Named by the Rosen API and DefiLlama, not by release 7.2.0. "
        "No contract code (plain key wallet).",
    RUNES_COLD:
        "In no list (release 7.2.0 has an empty cold field for bitcoin-runes). Found from the UniSat rune holder lists.",
}


def note(wallet, read, day):
    """The note of a wallet row. Balances it states come from this run's read."""
    chain, addr = wallet["chain"], wallet["address"]
    held = read["wrapped"]
    wrapped = "no wrapped token" if not held else "wrapped tokens (raw units) " + ", ".join(
        f"{t}: {n}" for t, n in sorted(held.items()))
    if addr == EVM_RELEASE_COLD:
        coin = "no coin" if read["native"] == 0 else f"{read['native']} raw units of the native coin"
        code = f"A deployed contract ({read['code_bytes']} bytes)" if read["code_bytes"] else "An address with no contract code"
        past = "It received and later sent 0.0099269732 BNB in 2025. " if chain == "binance" else ""
        return (f"Cold wallet named by release 7.2.0. {code} that held {coin} and {wrapped} on {day}. {past}"
                "Kept as bridge_held so that funds moved into it are counted.")
    if addr == ERGO_DEPLOYER:
        return (f"Deployer wallet, not a reserve wallet. Holds {read['repo_nft_units']} units of the watcher repo NFT "
                f"eedb8530...cfb6b and {wrapped} of release 7.2.0 (read {day}), so bridge_held is "
                f"{str(wallet['bridge_held']).lower()}.")
    if addr in FEE_WALLETS:
        return (f"Fee wallet, inferred to be the guards' {FEE_WALLETS[addr][1]}. Not a reserve wallet; what it holds "
                "counts as circulating, so bridge_held is false.")
    return NOTES.get((chain, addr), NOTES.get(addr, ""))


def holder_notes(rows, spare, roles):
    """not_proven entries that depend on the holder lists of this run."""
    out = []
    short = [f"{r['asset']} on {r['chain']} ({r['holder_list_incomplete']['read']} of "
             f"{r['holder_list_incomplete']['total']} boxes)" for r in rows if "holder_list_incomplete" in r]
    out.append(
        "Some Ergo and Cardano holder lists sum to less than the token supply (holder_list_minus_supply in the "
        "tie-out). Ergo offset paging repeats some boxes and so misses others: seen on 2026-12-24 for FIRO (689 rows, "
        "619 distinct boxes) and ADA (1,169 rows, 1,166 distinct). Lists still incomplete after re-reading in this "
        f"run: {', '.join(short) or 'none'}. For the other lists, burned units were not told apart from other causes. "
        "Bridge holdings are read separately, so the tie-out does not depend on any holder list.")
    for r in rows:
        if r["asset"] == "ADA" and r["chain"] == "ergo" and is_short(spare["ADA"]) and "_holders" in r:
            unit = 10 ** (r["decimals"] - r["significant_decimals"])
            count = sum((r["chain"], a) not in roles and n > -spare["ADA"] * unit for a, n in r["_holders"].items())
            word = dict(enumerate("no one two three four five six seven eight nine ten".split())).get(count, str(count))
            out.append(f"ADA: circulating wrapped exceeds locked by about {-spare['ADA'] / 10 ** r['significant_decimals']:,.0f} "
                       f"ADA; {word} unlisted Ergo holders each hold more than the gap; none has been tied to the bridge, "
                       "and none has been ruled out. The gap itself is explained by payout costs on Cardano (3.4 ADA per "
                       "payout; accepted by the operator 2026-12-24), so it does not depend "
                       "on these holders.")
    return out


NOT_PROVEN = [
    "Whether bitcoin, doge, firo or handshake have a cold wallet that no source lists. There are no wrapped tokens on those "
    "chains, so the holder method cannot find one. A lock balance that covers circulating supply does not rule one out.",
    "Ethereum and Binance holders were not listed (no keyless holder list). The check there is supply minus known wallets "
    "against the Rosen figure and against the locked amount.",
    "Ergo HOSKY holders were not listed (about 45,000 boxes; the explorer times out on deep pages).",
    "The Rosen figure may be computed from the same wallet list the bridge configures, so an exact tie does not by itself "
    "prove the list complete; the locked-against-circulating comparison is the independent part, and for locked amounts it "
    "uses the Rosen API.",
    "Read on 2026-12-24: outputs 42 and 43 of reward transaction 21f6eefe0dd37203e0bd04fe3108823309044173de5dc1262f92cb96448a1d38 "
    "pay the plain key addresses 9hGN3Tgxtq7eHmyg77GAGoQqGBdLgZHXCkxaBamsjQBqkfTG4JH and "
    "9gW1Pqk3B3YsiBo38peWLfYaRuCzWyphD7C2FydRVZBj6vQBx49, 181611145 raw rsFIRO (1.81611145) each. They sit where "
    "guard-service eventOrder.ts at b1f5ab6 puts the bridge-fee distribution receivers. They are not recorded as wallets, "
    "and who controls them is not established.",
    "Two more fee receivers, measured by checks/flows.py from Ergo reward transactions on 2026-12-24: "
    "9ftbNfjPDa7hVsrkb4r15PG84aFaTGYQDYR9bNkW4iYmiahBwzX received about 10% of the FIRO bridge fee on events 5551 to "
    "5950 and was replaced by 9gW1Pqk3B3YsiBo38peWLfYaRuCzWyphD7C2FydRVZBj6vQBx49 from event 5954; "
    "9fEXn4kGujJwqt3R2ZzPkv2SQ15tind34iHbEQuMA7dAnKUfZq1 receives about 10% of the HNS bridge fee (events 6027 to "
    "6174). They are not recorded as wallets, and who controls them is not established.",
]


# ---------------------------------------------------------------- main
def public_row(row):
    out = {k: v for k, v in row.items() if not k.startswith("_")}
    out["status"], out["explanation"] = explain(row)
    return out


def check(offline=False):
    wallets = json.loads((ROOT / "wallets.json").read_text())["wallets"]
    rows = [public_row(r) for r in tie_out(wallets)]
    bad = [r for r in rows if r["status"] == "unexplained"]
    exact = sum(r["status"] == "exact" for r in rows)
    print(f"{len(rows)} wrapped token/chain pairs: {exact} exact, {len(rows) - exact - len(bad)} explained, {len(bad)} unexplained")
    oldest = min(STAMPS)
    print(f"replies read between {oldest} and {max(STAMPS)}")
    age = datetime.datetime.now(datetime.UTC) - datetime.datetime.fromisoformat(oldest)
    stale = not offline and age > MAX_CHECK_AGE
    if offline:
        print("CACHED DATA, NOT A CURRENT CHECK")
    if stale:
        print(f"STALE: the oldest reply is over {MAX_CHECK_AGE} old; run --check --refresh")
    for r in bad:
        print(f"  UNEXPLAINED {r['chain']} {r['asset']}: circulating {r['circulating']} rosen {r['rosen_wrapped']} difference {r['difference']} (decimals {r['decimals']})")
    return 1 if bad or stale else 0


def main():
    global REFRESH, OFFLINE
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--accept-api-changes", action="store_true")
    args = ap.parse_args()
    if args.offline and args.refresh:
        ap.error("--offline and --refresh contradict each other")
    REFRESH, OFFLINE = args.refresh, args.offline
    if args.check:
        sys.exit(check(args.offline))
    build(args.accept_api_changes)


if __name__ == "__main__":
    main()
