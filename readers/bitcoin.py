"""Bitcoin, from mempool.space with blockstream.info (same API shape) as second source. Unit satoshi.

No tokens. native_balance is the confirmed balance.

spends walks the history on one source from start to end, and starts again on the other source if
that one fails or is set aside (a source that does not know the page anchor answers an empty page,
which would end the walk early). It begins on a source that is not set aside (readers/_http.py). If
both fail, it starts once more on one that was left early and was never too slow. A
walk that ends because there are no more pages must have seen at least as many
confirmed transactions as that source's address statistics count.
"""
from . import BadReply, ReaderError, SourceError, TokensNotSupported
from ._http import ALONE, by_turn, fetch, to_int, need, as_list, entry, spend, newest_first

APIS = ("https://mempool.space/api", "https://blockstream.info/api")
CHAIN_PAGE = 25


def _urls(path):
    return [api + path for api in APIS]


def _balance(addr, urls):
    def parse(d):
        need(d["address"] == addr, "address mismatch")
        c = d["chain_stats"]
        return to_int(c["funded_txo_sum"]) - to_int(c["spent_txo_sum"])
    return fetch(urls, parse)


def native_balance(addr):
    return _balance(addr, _urls(f"/address/{addr}"))


def native_balance_by_source(addr):
    """Each source on its own, for side-by-side printing: {host: int or error text}."""
    out = {}
    for api in APIS:
        try:
            out[api.split("/")[2]] = _balance(addr, [f"{api}/address/{addr}"])
        except Exception as e:
            out[api.split("/")[2]] = f"error: {e}"
    return out


def token_balance(addr, token):
    raise TokensNotSupported("bitcoin has no tokens here (Runes are the bitcoin-runes reader)")


def token_supply(token):
    raise TokensNotSupported("bitcoin has no tokens here (Runes are the bitcoin-runes reader)")


def _parse_tx(t, addr):
    prevs = [v.get("prevout") or {} for v in t["vin"]]
    inputs = [entry(addr, to_int(p["value"])) for p in prevs if p.get("scriptpubkey_address") == addr]
    if not inputs:
        return None
    status = t["status"]
    time_ = to_int(status["block_time"]) if status["confirmed"] else None
    height = to_int(status["block_height"]) if status["confirmed"] else None
    outputs = [entry(o.get("scriptpubkey_address"), to_int(o["value"])) for o in t["vout"]]
    s = spend(t["txid"], time_, height, to_int(t["fee"]), inputs, outputs)
    # (txid, vout) of the coins spent from addr; the Runes reader needs them
    s["prevouts"] = [(v["txid"], to_int(v["vout"])) for v in t["vin"]
                     if (v.get("prevout") or {}).get("scriptpubkey_address") == addr]
    return s


def _page(api, addr, path, others=ALONE):
    return fetch(f"{api}/address/{addr}/txs{path}", lambda d: as_list(d, "txs"), others=others)


def _walk(api, addr, since, others=ALONE):
    """The whole walk on one source. others: whether the other source can take over, as by_turn gives it."""
    def parse(d):
        need(d["address"] == addr, "address mismatch")
        return to_int(d["chain_stats"]["tx_count"]), to_int(d["mempool_stats"]["tx_count"])
    # read before the walk, so that a block arriving during it cannot make the walk look short
    on_chain, in_mempool = fetch(f"{api}/address/{addr}", parse, others=others)
    found, seen = {}, set()

    def take(page):
        confirmed = [t for t in page if t["status"]["confirmed"]]
        for t in page:
            if t["status"]["confirmed"]:
                seen.add(t["txid"])
            if not t["status"]["confirmed"] or to_int(t["status"]["block_time"]) >= since:
                s = _parse_tx(t, addr)
                if s:
                    found[s["txid"]] = s
        return confirmed

    page = _page(api, addr, "", others)
    need(page or on_chain + in_mempool == 0,
         f"empty transaction list for an address with {on_chain + in_mempool} transactions")
    confirmed = take(page)
    if not confirmed:  # a first page of mempool transactions only says nothing about the chain
        confirmed = take(_page(api, addr, "/chain", others))
    last = None
    while confirmed and not all(to_int(t["status"]["block_time"]) < since for t in confirmed):
        nxt = confirmed[-1]["txid"]
        need(nxt != last, "paging did not advance")
        last = nxt
        confirmed = take(_page(api, addr, f"/chain/{last}", others))
    if not confirmed:  # ran out of pages, not of time
        need(len(seen) >= on_chain, f"history ended with {len(seen)} of {on_chain} confirmed transactions")
    return newest_first(found.values())


def spends(addr, since):
    errors = {}
    for api, others in by_turn(APIS, errors):
        try:
            return _walk(api, addr, since, others)
        except ReaderError as e:
            errors[api] = e
    cls = BadReply if all(isinstance(e, BadReply) for e in errors.values()) else SourceError
    raise cls("; ".join(str(e) for e in errors.values()))
