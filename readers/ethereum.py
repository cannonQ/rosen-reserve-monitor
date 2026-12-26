"""Ethereum. Balances and supply over JSON-RPC (publicnode); history from Routescan's keyless
Etherscan-style API. Native unit wei; tokens in raw units.

spends: confirmed transactions only. Merges the transactions the address sent (txlist) with
ERC-20 transfers out of it (tokentx), one entry per transaction hash. A reverted transaction is
returned with failed=True and no outputs. Entries also carry two extra keys:

    "input"         call data of a transaction the address sent (None otherwise)
    "sent_by_addr"  True when the address itself sent the transaction. False for a transaction
                    someone else sent that moved a mapped token out of the address (for example a
                    transferFrom under an allowance); its fee is None.

Any contract can log Transfer(from=any address). So in a transaction the address did not send,
a tokentx row is dropped when its amount is zero or its contract is not an ethereum tokenId of the
release token map. Rows of transactions the address sent are never dropped.

A contract wallet (eth_getCode not empty) raises NotAvailable: its value leaves by internal
transfers, which are not read.

Matching to bridge events: do not rely on the Rosen API's paymentTxId here. On 2026-12-24, 155
of 287 events to Ethereum (created 2024-10-19 to 2025-11-14) had a paymentTxId that is not any
transaction of the bridge wallets, while every one of the 287 had a transaction whose "input"
ends with the eventId.

Completeness checks, each of which raises: the address's sent transactions must have consecutive
nonces up to the node's transaction count; the list must reach nonce 0 or hold a row older than
`since`; and every successful transfer(address,uint256) the address sent must have its tokentx row
(same hash, contract, recipient and amount).
"""
import json
import pathlib
import re
from collections import Counter

from . import NotAvailable
from ._evm import Rpc
from ._http import fetch, to_int, need, as_list, entry, spend, newest_first

_rpc = Rpc("ethereum", "https://ethereum-rpc.publicnode.com", "eth")
HISTORY = "https://api.routescan.io/v2/network/mainnet/evm/1/etherscan/api"
PAGE = 100
TRANSFER = "0xa9059cbb"  # transfer(address,uint256)
_TOKEN_MAP = pathlib.Path(__file__).resolve().parent.parent / "reference" / "tokensMap-public-launch-7.2.0.json"
MAPPED = {t["ethereum"]["tokenId"].lower() for t in json.loads(_TOKEN_MAP.read_text())["tokens"] if "ethereum" in t}

native_balance = _rpc.native_balance
token_balance = _rpc.token_balance
token_supply = _rpc.token_supply


def _rows(action, addr, since):
    """Records of one Routescan list, newest first, back to `since`."""
    # tokentx rows have no log index: identical rows are identical transfers, so keep as many of one
    # as any single page holds (a repeat across pages is only the overlap of the paging)
    kept, rows, end = Counter(), [], None
    while True:
        url = f"{HISTORY}?module=account&action={action}&address={addr}&sort=desc&page=1&offset={PAGE}"
        if end is not None:
            url += f"&startblock=0&endblock={end}"

        def parse(d):
            # "No transactions found" (status 0, result []) is the only accepted status-0 reply
            result = as_list(d["result"], "result")
            need(d["status"] == "1" or (d["status"] == "0" and d["message"] == "No transactions found"
                                        and not result), f"history API: {d.get('message')}")
            return result
        page = fetch(url, parse)
        fresh, here = 0, Counter()
        for r in page:
            key = tuple(sorted((k, str(v)) for k, v in r.items() if k != "confirmations"))
            here[key] += 1
            if here[key] > kept[key]:
                kept[key] += 1
                rows.append(r)
                fresh += 1
        if len(page) < PAGE or to_int(page[-1]["timeStamp"]) < since:
            return rows
        need(fresh, "paging did not advance (more records in one block than a page holds)")
        end = to_int(page[-1]["blockNumber"])


def spends(addr, since):
    addr = addr.lower()
    if _rpc.code(addr) != "0x":
        raise NotAvailable("contract wallet, history not supported")
    count = _rpc.nonce(addr)
    sent = _rows("txlist", addr, since)
    moved = _rows("tokentx", addr, since)
    transfers = {(r["hash"], r["contractAddress"].lower(), r["to"].lower(), to_int(r["value"]))
                 for r in moved if r["from"].lower() == addr}
    found = {}
    nonces = []
    for r in sent:
        if r["from"].lower() != addr:
            continue
        nonces.append(to_int(r["nonce"]))
        when = to_int(r["timeStamp"])
        if when < since:
            continue
        failed = r["isError"] != "0"
        to = (r["to"] or r.get("contractAddress") or "").lower() or None
        value = 0 if failed else to_int(r["value"])
        if not failed and r["input"].startswith(TRANSFER):
            need(re.fullmatch(TRANSFER + "[0-9a-fA-F]{128,}", r["input"]), f"{r['hash']}: short transfer() call")
            call = (r["hash"], to, "0x" + r["input"][34:74].lower(), int(r["input"][74:138], 16))
            need(call in transfers, f"tokentx has no row for the transfer() of {r['hash']}: short or lagging")
        s = spend(r["hash"], when, to_int(r["blockNumber"]), to_int(r["gasUsed"]) * to_int(r["gasPrice"]),
                  [entry(addr, value)], [], failed)
        if value:
            s["outputs"].append(entry(to, value))
        s["input"], s["sent_by_addr"] = r["input"], True
        found[r["hash"]] = s
    nonces.sort()
    need(not count or nonces, f"history lists no sent transaction, the node counts {count}")
    if nonces:
        need(nonces == list(range(nonces[0], nonces[-1] + 1)), "history has a gap in the nonces")
        need(nonces[-1] + 1 >= count, f"history stops at nonce {nonces[-1]}, the node counts {count}")
        need(nonces[0] == 0 or min(to_int(r["timeStamp"]) for r in sent) < since,
             f"history starts at nonce {nonces[0]} and does not reach back to {since}")
    for r in moved:
        when = to_int(r["timeStamp"])
        if r["from"].lower() != addr or when < since:
            continue
        token, amount = r["contractAddress"].lower(), to_int(r["value"])
        s = found.get(r["hash"])
        if (s is None or not s["sent_by_addr"]) and (not amount or token not in MAPPED):
            continue  # anyone can log this; only the address's own transactions are taken as they are
        if s is None:  # moved by a transaction someone else sent (transferFrom); fee not paid by addr
            s = found[r["hash"]] = spend(r["hash"], when, to_int(r["blockNumber"]), None, [entry(addr, 0)], [])
            s["input"], s["sent_by_addr"] = None, False
        _add(s["inputs"][0]["tokens"], token, amount)
        s["outputs"].append(entry(r["to"].lower(), 0, [{"token": token, "amount": amount}]))
    return newest_first(found.values())


def _add(tokens, token, amount):
    for t in tokens:
        if t["token"] == token:
            t["amount"] += amount
            return
    tokens.append({"token": token, "amount": amount})
