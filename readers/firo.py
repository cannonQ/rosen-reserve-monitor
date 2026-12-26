"""Firo, from explorer.firo.org (insight API), chainz.cryptoid.info as second source for balances.

Unit 1e-8 FIRO. No tokens. Private (Spark) outputs have no address and show as address None.
"""
from . import BadReply, TokensNotSupported
from ._http import fetch, to_int, to_units, need, as_list, entry, spend, newest_first

INSIGHT = "https://explorer.firo.org/insight-api-zcoin"
CHAINZ = "https://chainz.cryptoid.info/firo/api.dws"


def _insight_balance(addr):
    return fetch(f"{INSIGHT}/addr/{addr}/balance", lambda d: to_int(d, "balance"))


def _chainz_balance(addr):
    # chainz answers in FIRO with decimals, and plain 0 for an unknown address
    return fetch(f"{CHAINZ}?q=getbalance&a={addr}", lambda d: to_units(d, 8, "balance"))


def native_balance(addr):
    try:
        return _insight_balance(addr)
    except Exception as first:
        try:
            return _chainz_balance(addr)
        except Exception as second:
            raise type(second)(f"{first}; {second}") from second


def native_balance_by_source(addr):
    out = {}
    for host, fn in (("explorer.firo.org", _insight_balance), ("chainz.cryptoid.info", _chainz_balance)):
        try:
            out[host] = fn(addr)
        except Exception as e:
            out[host] = f"error: {e}"
    return out


def token_balance(addr, token):
    raise TokensNotSupported("firo has no tokens")


def token_supply(token):
    raise TokensNotSupported("firo has no tokens")


def _parse_tx(t, addr):
    inputs = [entry(addr, to_int(v["valueSat"])) for v in t["vin"] if v.get("addr") == addr]
    if not inputs:
        return None
    outputs = []
    for o in t["vout"]:
        addresses = o["scriptPubKey"].get("addresses") or []
        outputs.append(entry(addresses[0] if len(addresses) == 1 else None, to_units(o["value"], 8, "output")))
    height = to_int(t.get("blockheight", -1))
    confirmed = height >= 0
    fee = to_units(t["fees"], 8, "fee") if "fees" in t else None
    return spend(t["txid"], to_int(t["time"]) if confirmed else None, height if confirmed else None,
                 fee, inputs, outputs)


def spends(addr, since):
    found, page = {}, 0
    while True:
        def parse(d):
            total = to_int(d["pagesTotal"], "pagesTotal")
            txs = as_list(d["txs"], "txs")
            need(txs or page >= total, f"empty page {page} of {total}")
            need(total or page, "no transactions for this address")
            return txs, total
        txs, total = fetch(f"{INSIGHT}/txs?address={addr}&pageNum={page}", parse)
        for t in txs:
            if to_int(t.get("blockheight", -1)) < 0 or to_int(t["time"]) >= since:
                s = _parse_tx(t, addr)
                if s:
                    found[s["txid"]] = s
        page += 1
        confirmed = [t for t in txs if to_int(t.get("blockheight", -1)) >= 0]
        if page >= total or (confirmed and all(to_int(t["time"]) < since for t in confirmed)):
            return newest_first(found.values())
