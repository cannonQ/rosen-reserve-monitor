"""Many figures per request, for the reserve tie-out. Same sources, units and strictness as the chain modules.

    balances(chain, addrs, tokens) -> {"native": {addr: int}, "tokens": {addr: {token: int}}, "at": dict}
    supplies(chain, tokens)        -> {token: int}, every one above 0: every token asked for is minted in advance,
                                      so a source that answers 0 is wrong, and the call raises

`tokens` are token-map tokenIds; the chain's native coin is not one of them, it is always in "native".
Every address and every token asked for is in the reply: a token a wallet does not hold is an explicit 0,
taken from a complete listing of the wallet (ergo, cardano, runes) or from balanceOf (EVM). Anything
missing, empty or malformed raises. "at" says what the reads were pinned to ({"block": n} on EVM).

On ethereum and binance all balances of one call are read at one block, a few blocks behind the tip,
so a move between two bridge wallets cannot be counted twice or not at all. The other sources
offer no such pin; there the wallets are read one after the other.
"""
from . import NotAvailable, ReaderError, TokensNotSupported, _evm, cardano, ergo, get_reader
from . import bitcoin_runes, ethereum, binance
from ._http import as_list, fetch, mask, need, to_int

EVM = {"ethereum": ethereum._rpc, "binance": binance._rpc}
RPC_BATCH = 50
BLOCKS_BEHIND = 3


def _rpc_batch(rpc, calls):
    """calls: [(method, params, parse)] -> results in order. One missing or failed call fails the batch."""
    out = []
    for i in range(0, len(calls), RPC_BATCH):
        part = calls[i:i + RPC_BATCH]

        def check(d):
            rows = {r["id"]: r for r in as_list(d, "JSON-RPC batch")}
            need(len(d) == len(part) and set(rows) == set(range(1, len(part) + 1)), "JSON-RPC batch: ids do not match")
            for r in rows.values():
                need("result" in r and r.get("error") is None, f"JSON-RPC batch: {mask(r.get('error'))[:150]}")
            return [part[n - 1][2](rows[n]["result"]) for n in range(1, len(part) + 1)]
        out += fetch(rpc.url, check, body=[{"jsonrpc": "2.0", "id": n, "method": m, "params": p}
                                           for n, (m, p, _) in enumerate(part, 1)])
    return out


def _evm_balances(rpc, addrs, tokens):
    block = rpc.call("eth_blockNumber", [], _evm.quantity) - BLOCKS_BEHIND
    need(block > 0, "block number is not positive")
    tag, calls = hex(block), []
    for a in addrs:
        calls.append(("eth_getBalance", [_evm._address(a), tag], _evm.quantity))
        for t in tokens:
            data = "0x70a08231" + "0" * 24 + _evm._address(a)[2:]
            calls.append(("eth_call", [{"to": _evm._address(t), "data": data}, tag], _evm.word))
    values = iter(_rpc_batch(rpc, calls))
    native, held = {}, {}
    for a in addrs:
        native[a] = next(values)
        held[a] = {t: next(values) for t in tokens}
    return native, held, {"block": block}


def _rune_balances(addr):
    held, seen = {}, 0
    while True:
        def parse(data):
            rows, total = as_list(data["detail"], "detail"), to_int(data["total"], "total")
            need(rows or seen >= total, "empty page before the end of the list")
            return [(r["runeid"], to_int(r["amount"], "rune amount")) for r in rows], total
        rows, total = bitcoin_runes._unisat(
            f"/address/{addr}/runes/balance-list?start={seen}&limit={bitcoin_runes.PAGE}", parse)
        for rune, amount in rows:
            need(rune not in held, f"rune {rune} listed twice")
            held[rune] = amount
        seen += len(rows)
        if seen >= total:
            return held


def balances(chain, addrs, tokens=()):
    if not addrs:
        raise ReaderError(f"{chain}: no address given")
    tokens = list(tokens)
    if chain in EVM:
        native, held, at = _evm_balances(EVM[chain], addrs, tokens)
        return {"native": native, "tokens": held, "at": at}
    native, held = {}, {}
    for a in addrs:
        if chain == "ergo":
            native[a], got = ergo._balance(a)
        elif chain == "cardano":
            native[a], got = cardano._address(a)
        elif chain == "bitcoin-runes":
            native[a], got = bitcoin_runes.native_balance(a), _rune_balances(a)
        elif tokens:
            raise TokensNotSupported(f"{chain} has no tokens")
        else:
            native[a], got = get_reader(chain).native_balance(a), {}
        held[a] = {t: got.get(t, 0) for t in tokens}
    return {"native": native, "tokens": held, "at": {}}


def supplies(chain, tokens):
    got = _supplies(chain, list(tokens))
    for token, n in got.items():
        need(n > 0, f"{chain}: supply of {token} is {n}")
    return got


def _supplies(chain, tokens):
    if not tokens:
        return {}
    if chain in EVM:
        calls = [("eth_call", [{"to": _evm._address(t), "data": "0x18160ddd"}, "latest"], _evm.word) for t in tokens]
        return dict(zip(tokens, _rpc_batch(EVM[chain], calls)))
    if chain == "cardano":
        pairs = [cardano._split(t) for t in tokens]

        def parse(d):
            got = {}
            for r in as_list(d, "asset_info"):
                key = f'{r["policy_id"]}.{r["asset_name"] or ""}'
                need(key not in got, f"asset_info: {key} listed twice")
                got[key] = to_int(r["total_supply"], "total_supply")
            need(set(got) == set(tokens), f"asset_info: {len(got)} assets returned, {len(tokens)} asked for")
            return got
        return fetch(f"{cardano.API}/asset_info", parse, body={"_asset_list": [list(p) for p in pairs]})
    if chain in ("ergo", "bitcoin-runes"):
        reader = get_reader(chain)
        return {t: reader.token_supply(t) for t in tokens}
    raise NotAvailable(f"{chain}: no token supply on this chain")
