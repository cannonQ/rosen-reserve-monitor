"""Bitcoin Runes, from UniSat (keyless today, a keyed product: expect limits).

native_balance is the BTC (satoshi) on the address. Token amounts are raw rune units.
token is the rune id "block:tx" as the token map gives it.

spends: the Bitcoin transactions come from the bitcoin reader; rune amounts per input and
output come from UniSat's runes/event?txid=. For unconfirmed transactions tokens is None.
A "burn" event's amount is put on the first output without an address (the OP_RETURN), or on an
added output {address None, amount 0} if there is none. Its vout is not used: on burn events it
does not point at the OP_RETURN.
"""
from . import BadReply, bitcoin
from ._http import fetch, mask, to_int, need, as_list, entry

API = "https://open-api.unisat.io/v1/indexer"
PAGE = 100


def _unisat(path, parse):
    def check(d):
        need(d["code"] == 0, f"UniSat code {d.get('code')}: {d.get('msg')}")
        need(isinstance(d["data"], dict), "UniSat: data is not an object")
        return parse(d["data"])
    return fetch(API + path, check)


def native_balance(addr):
    return bitcoin.native_balance(addr)


def token_balance(addr, token):
    # balance-list, not runes/{id}/balance: the latter answers data:null when nothing is held,
    # which cannot be told apart from a failed read
    total_seen, amount = 0, 0
    while True:
        def parse(data):
            rows = as_list(data["detail"], "detail")
            total = to_int(data["total"], "total")
            need(rows or total_seen >= total, "empty page before the end of the list")
            return rows, total
        rows, total = _unisat(f"/address/{addr}/runes/balance-list?start={total_seen}&limit={PAGE}", parse)
        amount += sum(to_int(r["amount"], "rune amount") for r in rows if r["runeid"] == token)
        total_seen += len(rows)
        if total_seen >= total:
            return amount


def token_supply(token):
    def parse(data):
        need(data["runeid"] == token, "rune id mismatch")
        return to_int(data["supply"], "supply")
    return _unisat(f"/runes/{token}/info", parse)


def _events(txid, height):
    rows = []
    while True:
        def parse(data):
            need(to_int(data["height"]) >= height, f"UniSat indexer is behind block {height}")
            page = as_list(data["detail"], "detail")
            total = to_int(data["total"])
            need(page or len(rows) >= total, "empty event page before the end")
            return page, total
        page, total = _unisat(f"/runes/event?txid={txid}&start={len(rows)}&limit={PAGE}", parse)
        rows += page
        if len(rows) >= total:
            return rows


def _merge(tokens, rune, amount):
    for t in tokens:
        if t["token"] == rune:
            t["amount"] += amount
            return
    tokens.append({"token": rune, "amount": amount})


def spends(addr, since):
    result = bitcoin.spends(addr, since)
    for s in result:
        prevouts = s.pop("prevouts")
        if not s["confirmed"]:
            for e in s["inputs"] + s["outputs"]:
                e["tokens"] = None
            continue
        for ev in _events(s["txid"], s["height"]):
            need(ev["txid"] == s["txid"], "event for another transaction")
            amount = to_int(ev["amount"], "event amount")
            if ev["type"] == "send":
                key = (ev["spentTxid"], to_int(ev["spentVout"]))
                if ev["address"] == addr:
                    need(key in prevouts, f"rune send from {key}, which is not an input from this address")
                    _merge(s["inputs"][prevouts.index(key)]["tokens"], ev["runeId"], amount)
            elif ev["type"] == "receive":
                out = s["outputs"][to_int(ev["vout"])]
                need(out["address"] == ev["address"], "rune receive does not match the output address")
                _merge(out["tokens"], ev["runeId"], amount)
            elif ev["type"] == "burn":
                sink = next((o for o in s["outputs"] if o["address"] is None), None)
                if sink is None:
                    sink = entry(None, 0)
                    s["outputs"].append(sink)
                _merge(sink["tokens"], ev["runeId"], amount)
            else:
                raise BadReply(f"unknown rune event type {mask(repr(ev['type']))} in {s['txid']}")
    return result
