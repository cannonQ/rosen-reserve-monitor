"""Dogecoin, from BlockCypher (rate limited without a token). Unit 1e-8 DOGE. No tokens.

native_balance is the confirmed balance. This reader has no second source.
"""
import calendar
import re
import time

from . import BadReply, TokensNotSupported
from ._http import fetch, mask, to_int, need, as_list, entry, spend, newest_first

API = "https://api.blockcypher.com/v1/doge/main"
PAGE = 50


def native_balance(addr):
    def parse(d):
        need(d["address"] == addr, "address mismatch")
        return to_int(d["balance"], "balance")
    return fetch(f"{API}/addrs/{addr}/balance", parse)


def token_balance(addr, token):
    raise TokensNotSupported("doge has no tokens")


def token_supply(token):
    raise TokensNotSupported("doge has no tokens")


def _time(stamp):
    need(isinstance(stamp, str) and re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", stamp), mask(f"bad time {stamp!r}"))
    return calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S"))


def _complete(tx):
    """BlockCypher cuts long input/output lists and links the rest; follow the links."""
    for side, count, link in (("inputs", "vin_sz", "next_inputs"), ("outputs", "vout_sz", "next_outputs")):
        rows, url = list(tx[side]), tx.get(link)
        while url and len(rows) < to_int(tx[count]):
            need(url.startswith(API + "/txs/"), mask(f"unexpected continuation link {url!r}"))

            def parse(d):
                more = as_list(d[side], side)
                need(more, "empty continuation page")
                return more, d.get(link)
            more, url = fetch(url, parse)
            rows += more
        need(len(rows) == to_int(tx[count]), f"{tx['hash']}: {len(rows)} of {tx[count]} {side}")
        tx[side] = rows
    return tx


def _parse_tx(t, addr):
    ins = [i for i in t["inputs"] if addr in (i.get("addresses") or [])]
    if not ins:
        return None
    inputs = [entry(addr, to_int(i["output_value"])) for i in ins]
    # an output with several or no addresses (multisig, data) has no single recipient
    outputs = [entry(o["addresses"][0] if len(o.get("addresses") or []) == 1 else None, to_int(o["value"]))
               for o in t["outputs"]]
    height = to_int(t["block_height"])
    confirmed = height >= 0
    return spend(t["hash"], _time(t["confirmed"]) if confirmed else None, height if confirmed else None,
                 to_int(t["fees"]), inputs, outputs)


def spends(addr, since):
    found, before, seen = {}, None, set()
    while True:
        url = f"{API}/addrs/{addr}/full?limit={PAGE}&txlimit=100" + (f"&before={before}" if before else "")

        def parse(d):
            need(d["address"] == addr, "address mismatch")
            txs = d.get("txs", [])
            need(txs or (before is None and to_int(d["n_tx"]) == 0), "empty transaction page")
            return txs, bool(d.get("hasMore"))
        txs, more = fetch(url, parse)
        fresh = [t for t in txs if t["hash"] not in seen]
        for t in fresh:
            seen.add(t["hash"])
            if to_int(t["block_height"]) < 0 or _time(t["confirmed"]) >= since:
                t = _complete(t)
                s = _parse_tx(t, addr)
                if s:
                    found[s["txid"]] = s
        heights = [to_int(t["block_height"]) for t in txs if to_int(t["block_height"]) >= 0]
        older = heights and all(_time(t["confirmed"]) < since for t in txs if to_int(t["block_height"]) >= 0)
        if not more or older:
            return newest_first(found.values())
        need(fresh and heights, "paging did not advance")
        before = min(heights) + 1  # `before` is exclusive; +1 keeps the rest of the lowest block
