"""Ergo, from api.ergoplatform.com. Native unit nanoERG; tokens in raw token units.

spends: confirmed transactions only (the mempool is not read). A total of 0 raises: the explorer
answers that for a wrong address or an empty index too.
"""
from . import BadReply, TokensNotSupported
from ._http import fetch, to_int, need, entry, spend, newest_first

API = "https://api.ergoplatform.com/api/v1"
FEE_TREE_PREFIX = "1005040004000e36100204a00b08cd0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"
PAGE = 50  # larger pages time out on this explorer


def _balance(addr):
    def parse(d):
        tokens = {}
        need(isinstance(d["tokens"], list), "tokens: expected a list")
        for t in d["tokens"]:
            tokens[t["tokenId"]] = tokens.get(t["tokenId"], 0) + to_int(t["amount"], "token amount")
        return to_int(d["nanoErgs"], "nanoErgs"), tokens
    return fetch(f"{API}/addresses/{addr}/balance/confirmed", parse)


def native_balance(addr):
    return _balance(addr)[0]


def token_balance(addr, token):
    if token == "erg":
        return native_balance(addr)
    return _balance(addr)[1].get(token, 0)


def token_supply(token):
    if token == "erg":
        raise TokensNotSupported("ergo: ERG is the native coin, it has no token supply")

    def parse(d):
        need(d["id"] == token, "token id mismatch")
        return to_int(d["emissionAmount"], "emissionAmount")
    return fetch(f"{API}/tokens/{token}", parse)


def _assets(box):
    return [{"token": a["tokenId"], "amount": to_int(a["amount"], "asset amount")} for a in box["assets"]]


def _parse_tx(t, addr):
    inputs = [entry(i["address"], to_int(i["value"]), _assets(i)) for i in t["inputs"] if i["address"] == addr]
    if not inputs:
        return None
    outputs = [entry(o["address"], to_int(o["value"]), _assets(o)) for o in t["outputs"]]
    fee = sum(to_int(o["value"]) for o in t["outputs"] if o["ergoTree"].startswith(FEE_TREE_PREFIX))
    return spend(t["id"], to_int(t["timestamp"]) // 1000, to_int(t["inclusionHeight"]), fee, inputs, outputs)


def spends(addr, since):
    found, seen, offset, expected = {}, set(), 0, None
    while True:
        def parse(d):
            need(isinstance(d["items"], list), "items: expected a list")
            total = to_int(d["total"], "total")
            need(total > 0, "no transactions for this address")
            need(d["items"] or offset >= total, f"empty page at offset {offset} of {total}")
            return total, d["items"]
        total, items = fetch(f"{API}/addresses/{addr}/transactions?limit={PAGE}&offset={offset}", parse)
        expected = total if expected is None else expected  # later arrivals must not count
        for t in items:
            seen.add(t["id"])
            if to_int(t["timestamp"]) // 1000 >= since:
                s = _parse_tx(t, addr)
                if s:
                    found[s["txid"]] = s
        offset += len(items)  # a page may be shorter than asked for
        if offset >= total:
            need(len(seen) >= expected, f"history ended with {len(seen)} of {expected} transactions")
            return newest_first(found.values())
        # newest first: once a whole page is older than `since`, nothing further can qualify
        if all(to_int(t["timestamp"]) // 1000 < since for t in items):
            return newest_first(found.values())
