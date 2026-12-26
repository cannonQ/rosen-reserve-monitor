"""One deposit on its source chain: the inputs and outputs of a transaction, by its id. Read-only, public sources.

    outputs(chain, txid, ergo=None) -> {"confirmed": bool, "failed": bool | None, "inputs": [entry, ...], "outputs": [entry, ...]}
    None                            the source says it knows no such transaction

An entry is as in readers/__init__: address, amount in the chain's smallest unit, tokens. An input shows who paid; its tokens are
given only for Ethereum, Binance and Cardano. Every source but one is one the balance readers already use; none needs a key.
Ethereum and Binance: the native coin goes to the address the transaction names, and a token move is a Transfer log of the receipt,
listed with the contract that wrote it as its token. Inputs there: the sender of the transaction, and the sender each Transfer log
names. Anyone can write such a log at a contract of his own, so its token must be looked at. Native coin sent on by contract code
is not seen. Bitcoin Runes: the rune amounts are UniSat's reading of the transaction. Any other failure raises.

Binance receipts come from bsc-dataseed.bnbchain.org: publicnode gives an old Binance transaction but refuses its receipt (HTTP 403,
"Archive requests require a personal token", also for one 15 hours old, 2026-12-25). The reply then names it as "receipt_from".

failed None: no source says whether the transaction succeeded. Then a plain transfer(address,uint256) is taken from the call data,
which shows what was asked for, not that it happened: the deposit is not proven.
"""
import re

from . import SourceError, binance, bitcoin, bitcoin_runes, cardano, doge, ethereum, firo, handshake
from ._evm import Rpc, quantity
from ._http import as_list, entry, fetch, need, to_int, to_units

TRANSFER_LOG = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"    # Transfer(address,address,uint256)
BINANCE_RECEIPTS = Rpc("binance", "https://bsc-dataseed.bnbchain.org", "bnb")


def _bitcoin(txid):
    def parse(t):
        need(t["txid"] == txid, "another transaction")
        s = t["status"]
        return {"confirmed": bool(s["confirmed"]), "failed": False, "height": to_int(s["block_height"]) if s["confirmed"] else None,
                "inputs": [entry(p.get("scriptpubkey_address"), to_int(p.get("value", 0))) for p in ((v.get("prevout") or {}) for v in t["vin"])],
                "outputs": [entry(o.get("scriptpubkey_address"), to_int(o["value"])) for o in t["vout"]]}
    return fetch(bitcoin._urls(f"/tx/{txid}"), parse)


def _runes(txid):
    found = _bitcoin(txid)
    if found["confirmed"]:
        for ev in bitcoin_runes._events(txid, found["height"]):
            need(ev["txid"] == txid, "event for another transaction")
            if ev["type"] == "receive":
                out = found["outputs"][to_int(ev["vout"])]
                need(out["address"] == ev["address"], "rune receive does not match the output address")
                bitcoin_runes._merge(out["tokens"], ev["runeId"], to_int(ev["amount"], "event amount"))
    return found


def _cardano(txid):
    def parse(d):
        rows = as_list(d, "tx_info")
        if not rows:
            return None
        need(len(rows) == 1 and rows[0]["tx_hash"] == txid, "another transaction")
        need(rows[0]["inputs"] and rows[0]["outputs"], "transaction without inputs or outputs")
        return {"confirmed": True, "failed": False, "inputs": [cardano._side(b) for b in rows[0]["inputs"]],
                "outputs": [cardano._side(b) for b in rows[0]["outputs"]]}
    return fetch(f"{cardano.API}/tx_info", parse, body={"_tx_hashes": [txid], "_inputs": True, "_assets": True})


def _evm(rpc, receipts=None):
    """`receipts`: another source for the receipt only."""
    def read(txid):
        def parse_tx(t):
            if t is None:
                return None
            need(t["hash"].lower() == txid.lower(), "another transaction")
            return {"from": t["from"].lower(), "to": (t["to"] or "").lower() or None, "value": quantity(t["value"]),
                    "mined": t["blockNumber"] is not None, "input": t["input"].lower()}
        t = rpc.call("eth_getTransactionByHash", [txid], parse_tx)
        if t is None:
            return None
        payer = entry(t["from"], t["value"])
        if not t["mined"]:
            return {"confirmed": False, "failed": False, "inputs": [payer], "outputs": []}

        def parse_receipt(r):
            need(r["transactionHash"].lower() == txid.lower(), "another receipt")
            out, paid = [entry(t["to"], t["value"])] if t["value"] else [], [payer]
            for log in as_list(r["logs"], "logs"):
                topics = log["topics"]
                if len(topics) == 3 and topics[0].lower() == TRANSFER_LOG:
                    moved = [{"token": log["address"].lower(), "amount": quantity(log["data"])}]
                    paid.append(entry("0x" + topics[1][-40:].lower(), 0, moved))
                    out.append(entry("0x" + topics[2][-40:].lower(), 0, moved))
            return {"confirmed": True, "failed": quantity(r["status"]) != 1, "inputs": paid, "outputs": out,
                    **({"receipt_from": receipts.url.split("/")[2]} if receipts else {})}
        try:
            return (receipts or rpc).call("eth_getTransactionReceipt", [txid], parse_receipt)
        except SourceError as e:
            if ": HTTP 403" not in str(e):
                raise
        call = re.match(ethereum.TRANSFER + "0{24}([0-9a-f]{40})([0-9a-f]{64})", t["input"])
        out = [entry(t["to"], t["value"])] if t["value"] else []
        if call:
            out.append(entry("0x" + call[1], 0, [{"token": t["to"], "amount": int(call[2], 16)}]))
        need(out, "the source gives no receipt, and the call data is not a plain transfer")
        return {"confirmed": True, "failed": None, "inputs": [payer], "outputs": out}
    return read


def _doge(txid):
    def parse(t):
        need(t["hash"] == txid, "another transaction")
        return t
    t = doge._complete(fetch(f"{doge.API}/txs/{txid}?limit=100", parse))
    one = lambda x: x["addresses"][0] if len(x.get("addresses") or []) == 1 else None
    return {"confirmed": to_int(t["block_height"]) >= 0, "failed": False,
            "inputs": [entry(one(i), to_int(i.get("output_value", 0))) for i in t["inputs"]], "outputs": [entry(one(o), to_int(o["value"])) for o in t["outputs"]]}


def _firo(txid):
    def parse(t):
        need(t["txid"] == txid, "another transaction")
        outs = []
        for o in t["vout"]:
            addresses = o["scriptPubKey"].get("addresses") or []
            outs.append(entry(addresses[0] if len(addresses) == 1 else None, to_units(o["value"], 8, "output")))
        return {"confirmed": to_int(t.get("blockheight", -1)) >= 0, "failed": False,
                "inputs": [entry(v.get("addr"), to_int(v.get("valueSat", 0))) for v in t["vin"]], "outputs": outs}
    return fetch(f"{firo.INSIGHT}/tx/{txid}", parse)


def _handshake(txid):
    def parse(t):
        need(t["hash"] == txid, "another transaction")
        return {"confirmed": to_int(t["height"]) >= 0, "failed": False,
                "inputs": [entry(c.get("address"), to_int(c.get("value", 0))) for c in ((i.get("coin") or {}) for i in t["inputs"])],
                "outputs": [entry(o["address"], to_int(o["value"])) for o in t["outputs"]]}
    return fetch([f"{api}/tx/{txid}" for api in handshake.APIS], parse)


READ = {"bitcoin": _bitcoin, "bitcoin-runes": _runes, "cardano": _cardano, "ethereum": _evm(ethereum._rpc), "binance": _evm(binance._rpc, BINANCE_RECEIPTS),
        "doge": _doge, "firo": _firo, "handshake": _handshake}
CHAINS = ("ergo", *READ)


def outputs(chain, txid, ergo=None):
    """`ergo`: the Ergo source of readers/ergo_scan.py. The id comes from a register a stranger can write: only hex is asked for."""
    need(isinstance(txid, str) and re.fullmatch(r"(0x)?[0-9a-fA-F]{64}", txid), "the source transaction id is not a transaction id")
    try:
        if chain == "ergo":
            t = ergo.tx(txid)
            return {"confirmed": True, "failed": False, "inputs": [entry(i["address"], None) for i in t["inputs"]],
                    "outputs": [entry(o["address"], o["value"], [{"token": k, "amount": n} for k, n in o["tokens"]])
                                for o in t["outputs"]]}
        return READ[chain](txid)
    except SourceError as e:
        # every source that was asked must say so: "HTTP 404" from one and a time-out from the other is not an answer
        parts = str(e).split("; ")
        if parts and all(re.search(r": HTTP 404\b", p) for p in parts):
            return None
        raise
