"""Handshake, from hsd.ergexplorer.com with hsd.hns.au as second source. Unit 1e-6 HNS. No tokens.

native_balance is the confirmed balance. It sums the confirmed coins hsd lists for the address,
and adds back the confirmed coins that a mempool transaction (height -1) is spending: hsd no longer
lists those. Coin list and history are read from the same server, so both see one mempool. A listed
mempool coin whose transaction the history already shows as mined raises (a block arrived between
the two reads).

spends: hsd returns the whole history in one reply on these two servers (a limit parameter was
ignored). The history is replayed and compared with the coin list; a mismatch, or a spent coin
whose creating transaction is missing, raises. This detects a cut history; it does not prove
completeness (a missing set of transactions that is self-contained would still pass).
"""
from . import BadReply, TokensNotSupported
from ._http import ALONE, fetch, first_answer, mask, to_int, need, as_list, entry, spend, newest_first

APIS = ("https://hsd.ergexplorer.com", "https://hsd.hns.au/api/v1")


def _coins(addr, apis=APIS, others=ALONE):
    def parse(d):
        coins = as_list(d, "coins")
        need(all(c["address"] == addr for c in coins), "coin for another address")
        return [(c["hash"], to_int(c["index"]), to_int(c["value"]), to_int(c["height"])) for c in coins]
    coins = fetch([f"{a}/coin/address/{addr}" for a in apis], parse, others=others)
    if not coins and len(apis) > 1:
        # an empty list is only believed when every source says so: none can take over, so each is asked as an only source
        for api in apis:
            coins = coins or fetch(f"{api}/coin/address/{addr}", parse)
    return coins


def _confirmed_balance(addr, coins, txs):
    mined, pending_spends = {}, []
    for t in txs:
        height = to_int(t["height"])
        for i, o in enumerate(t["outputs"]):
            if height >= 0 and o["address"] == addr:
                mined[(t["hash"], i)] = to_int(o["value"])
        if height < 0:
            pending_spends += [(i["prevout"]["hash"], to_int(i["prevout"]["index"])) for i in t["inputs"]
                               if (i.get("coin") or {}).get("address") == addr]
    need(not any(c[3] < 0 and (c[0], c[1]) in mined for c in coins),
         "a block arrived between the coin list and the history")
    held = {(c[0], c[1]): c[2] for c in coins if c[3] >= 0}
    held.update({k: mined[k] for k in pending_spends if k in mined})
    return sum(held.values())


def _balance_at(addr, api, others):
    """The balance by one source, or None if it lists no coin and no history."""
    coins = _coins(addr, (api,), others)
    txs = _history(addr, (api,), allow_empty=True, others=others)
    need(txs or not coins, "coins listed for an address with no history")
    return _confirmed_balance(addr, coins, txs) if txs else None


def _balance(addr, apis):
    """The first balance that a source gives. No coin and no history is only believed when every source says so."""
    def ask(api, others):
        try:
            return _balance_at(addr, api, others)
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise BadReply(f"{api}: unexpected shape ({type(e).__name__}: {mask(e)})") from e
    return first_answer(apis, ask, lambda x: x is None) or 0


def native_balance(addr):
    return _balance(addr, APIS)


def native_balance_by_source(addr):
    out = {}
    for api in APIS:
        try:
            out[api.split("/")[2]] = _balance(addr, (api,))
        except Exception as e:
            out[api.split("/")[2]] = f"error: {e}"
    return out


def token_balance(addr, token):
    raise TokensNotSupported("handshake has no tokens here")


def token_supply(token):
    raise TokensNotSupported("handshake has no tokens here")


def _history(addr, apis=APIS, allow_empty=False, others=ALONE):
    def parse(d):
        txs = as_list(d, "txs")
        need(txs or allow_empty, "no transactions for this address")
        return txs
    return fetch([f"{a}/tx/address/{addr}" for a in apis], parse, others=others)


def spends(addr, since):
    txs = _history(addr)
    created, spent = {}, set()
    for t in txs:
        for i, o in enumerate(t["outputs"]):
            if o["address"] == addr:
                created[(t["hash"], i)] = to_int(o["value"])
        for i in t["inputs"]:
            if (i.get("coin") or {}).get("address") == addr:
                spent.add((i["prevout"]["hash"], to_int(i["prevout"]["index"])))
    need(spent <= set(created), "history spends coins it never received: incomplete")
    replay = {k: v for k, v in created.items() if k not in spent}
    listed = {(c[0], c[1]): c[2] for c in _coins(addr)}
    need(replay == listed, f"history does not add up to the coin list ({sum(replay.values())} against "
                           f"{sum(listed.values())}): incomplete, or a block arrived between the two reads")
    found = []
    for t in txs:
        inputs = [entry(addr, to_int(i["coin"]["value"])) for i in t["inputs"]
                  if (i.get("coin") or {}).get("address") == addr]
        if not inputs:
            continue
        height = to_int(t["height"])
        confirmed = height >= 0
        time_ = to_int(t["time"]) if confirmed else None
        if confirmed and time_ < since:
            continue
        found.append(spend(t["hash"], time_, height if confirmed else None, to_int(t["fee"]), inputs,
                           [entry(o["address"], to_int(o["value"])) for o in t["outputs"]]))
    return newest_first(found)
