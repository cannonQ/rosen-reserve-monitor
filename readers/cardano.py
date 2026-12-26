"""Cardano, from Koios. Native unit lovelace; tokens in raw units. token = "policyId.assetNameHex".

Koios needs _inputs/_assets set on tx_info, otherwise inputs come back empty.
spends: confirmed transactions only (Koios has no mempool view).
"""
from . import BadReply, TokensNotSupported
from ._http import fetch, to_int, need, as_list, entry, spend, newest_first

API = "https://api.koios.rest/api/v1"
PAGE = 1000
TX_BATCH = 20


def _split(token):
    policy, dot, name = token.partition(".")
    if not dot or len(policy) != 56:
        raise TokensNotSupported(f"cardano: {token!r} is not a policyId.assetNameHex token")
    return policy, name


def _address(addr):
    def parse(d):
        rows = as_list(d, "address_info")
        need(len(rows) == 1 and rows[0]["address"] == addr, "address_info: no row for this address")
        row = rows[0]
        balance = to_int(row["balance"], "balance")
        utxos = as_list(row["utxo_set"], "utxo_set")
        tokens, total = {}, 0
        for u in utxos:
            total += to_int(u["value"], "utxo value")
            for a in u["asset_list"] or []:
                key = f'{a["policy_id"]}.{a["asset_name"] or ""}'
                tokens[key] = tokens.get(key, 0) + to_int(a["quantity"], "quantity")
        need(total == balance, f"utxo_set sums to {total}, balance says {balance}")
        return balance, tokens
    return fetch(f"{API}/address_info", parse, body={"_addresses": [addr]})


def native_balance(addr):
    return _address(addr)[0]


def token_balance(addr, token):
    if token == "ada":
        return native_balance(addr)
    _split(token)
    return _address(addr)[1].get(token, 0)


def token_supply(token):
    policy, name = _split(token)

    def parse(d):
        rows = as_list(d, "asset_info")
        need(len(rows) == 1 and rows[0]["policy_id"] == policy and (rows[0]["asset_name"] or "") == name,
             "asset_info: no row for this asset")
        return to_int(rows[0]["total_supply"], "total_supply")
    return fetch(f"{API}/asset_info", parse, body={"_asset_list": [[policy, name]]})


def _assets(box):
    return [{"token": f'{a["policy_id"]}.{a["asset_name"] or ""}', "amount": to_int(a["quantity"])}
            for a in box["asset_list"] or []]


def _side(box):
    return entry(box["payment_addr"]["bech32"], to_int(box["value"]), _assets(box))


def _tx_hashes(addr, since):
    hashes, offset = [], 0
    while True:
        def parse(d):
            rows = as_list(d, "address_txs")
            need(rows or offset, "address_txs: empty for this address")
            return rows
        rows = fetch(f"{API}/address_txs?order=block_height.desc,tx_hash.asc&limit={PAGE}&offset={offset}", parse,
                     body={"_addresses": [addr]})
        hashes += [r["tx_hash"] for r in rows if to_int(r["block_time"]) >= since]
        if len(rows) < PAGE or to_int(rows[-1]["block_time"]) < since:
            return list(dict.fromkeys(hashes))
        offset += PAGE


def spends(addr, since):
    hashes, found = _tx_hashes(addr, since), []
    for i in range(0, len(hashes), TX_BATCH):
        batch = hashes[i:i + TX_BATCH]

        def parse(d):
            rows = as_list(d, "tx_info")
            need({r["tx_hash"] for r in rows} == set(batch), "tx_info: not every transaction returned")
            need(all(r["inputs"] and r["outputs"] for r in rows), "tx_info: transaction without inputs or outputs")
            return rows
        for t in fetch(f"{API}/tx_info", parse, body={"_tx_hashes": batch, "_inputs": True, "_assets": True}):
            inputs = [_side(b) for b in t["inputs"] if b["payment_addr"]["bech32"] == addr]
            if inputs:
                found.append(spend(t["tx_hash"], to_int(t["tx_timestamp"]), to_int(t["block_height"]),
                                   to_int(t["fee"]), inputs, [_side(b) for b in t["outputs"]]))
    return newest_first(found)
