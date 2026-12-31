"""One deposit on its source chain: the inputs and outputs of a transaction, by its id. Read-only, public sources.

    outputs(chain, txid, ergo=None) -> {"confirmed": bool, "failed": bool | None, "inputs": [entry, ...], "outputs": [entry, ...]}
    None                            the source says it knows no such transaction
    block_time(chain, txid, ergo=None) -> {"time": Unix seconds of the block the transaction is in, "source": the host that said so}
    None                            the transaction is in no block, or the source knows no such transaction

An entry is as in readers/__init__: address, amount in the chain's smallest unit, tokens. An input shows who paid; its tokens are
given only for Ethereum, Binance and Cardano. Every source is one the balance readers already use, but for the receipt sources below;
none needs a key.
Ethereum and Binance: the native coin goes to the address the transaction names, and a token move is a Transfer log of the receipt,
listed with the contract that wrote it as its token. Inputs there: the sender of the transaction, and the sender each Transfer log
names. Anyone can write such a log at a contract of his own, so its token must be looked at. Native coin sent on by contract code
is not seen. Bitcoin Runes: the rune amounts are UniSat's reading of the transaction. Any other failure raises.

Binance receipts come from bsc-dataseed.bnbchain.org: publicnode gives an old Binance transaction but refuses its receipt (HTTP 403,
"Archive requests require a personal token", also for one 15 hours old, 2026-12-25).

Ethereum receipts come from publicnode, which answers null once the transaction is some days old (one 3.5 days old, 2026-12-27) though
it still gives the transaction. So a fresh receipt rests on publicnode alone, and an older one on two further sources that must agree.
When publicnode gives no receipt, ETHEREUM_RECEIPTS are asked in their order until two have given one, one request each. A source that
fails or answers null is passed over. One that did not answer at all is not asked again while the program runs. If the two receipts
differ, BadReply names both sources, and no third is asked. If only one source gives a receipt, or none, SourceError names those asked:
the transaction is mined, so it is not missing; whether it succeeded is not known. What a source does give must be the receipt of this
transaction, in the block the transaction is in, or BadReply names the source and no other is asked. Binance has one receipt source,
which is asked a second time when it answers null.

"receipt_from" is there when the receipt came from another source than the transaction, and names it, or both: "one and other".

The time of the block is asked for alone (`block_time`), without a receipt and without rune amounts: one request, and on Ethereum and Binance a second
one, for the block that the transaction names. Its hash must be the one in the transaction. The sources are asked in their order, one
that is set aside last (readers/_http.py), until one answers. That a transaction is not known is only believed when every source says so.
A reply without a time is a bad reply, never a time.

failed None: the first receipt source refuses the receipt (HTTP 403) and no further source gives one. Then a plain
transfer(address,uint256) is taken from the call data, which shows what was asked for, not that it happened: the deposit is not proven.
"""
import json
import re

from . import BadReply, ReaderError, SourceError, _http, binance, bitcoin, bitcoin_runes, cardano, doge, ethereum, firo, handshake
from ._evm import Rpc, quantity
from ._http import as_list, entry, fetch, first_answer, need, to_int, to_units

TRANSFER_LOG = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"    # Transfer(address,address,uint256)
BINANCE_RECEIPTS = Rpc("binance", "https://bsc-dataseed.bnbchain.org", "bnb")
# three different operators. Each gave the receipt of a transaction 10 days old on 2026-12-27; the first two also gave old ones for reference/eth-tchart.md
ETHEREUM_RECEIPTS = tuple(Rpc("ethereum", url, "eth") for url in ("https://eth.drpc.org", "https://rpc.mevblocker.io", "https://cloudflare-eth.com"))
ONCE_TIMEOUT = 15       # seconds for one request to a further source: with the usual 45, 20 deposits could use up the time of the trigger step
_silent = set()         # the further sources that gave no answer in this process (a time-out or a network error). They are not asked again


def _any(urls, parse):
    """The first source that gives the transaction. That there is none is only believed when every source says so."""
    return first_answer(urls, lambda url, others: fetch(url, parse, others=others), _none_if_unknown)


def _bitcoin(txid):
    def parse(t):
        need(t["txid"] == txid, "another transaction")
        s = t["status"]
        return {"confirmed": bool(s["confirmed"]), "failed": False, "height": to_int(s["block_height"]) if s["confirmed"] else None,
                "inputs": [entry(p.get("scriptpubkey_address"), to_int(p.get("value", 0))) for p in ((v.get("prevout") or {}) for v in t["vin"])],
                "outputs": [entry(o.get("scriptpubkey_address"), to_int(o["value"])) for o in t["vout"]]}
    return _any(bitcoin._urls(f"/tx/{txid}"), parse)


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


def _host(rpc):
    return rpc.url.split("/")[2]


def _ask_once(rpc, method, params):
    """The result of one request, with no second try: the next source is the second try."""
    _http._pace(_host(rpc))
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    headers = {"User-Agent": _http.USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"}
    try:
        status, raw = _http._transport(rpc.url, body, headers, ONCE_TIMEOUT)
    except Exception as e:      # network errors and timeouts
        _silent.add(_host(rpc))
        raise SourceError(f"{_host(rpc)}: {type(e).__name__}") from e
    if status != 200:
        raise SourceError(f"{_host(rpc)}: HTTP {status}")
    d = _http.decode(raw)
    need(isinstance(d, dict) and d.get("id") == 1 and "result" in d, "no result")
    return d["result"]


def _why(e):
    """Why a request gave nothing, in two words. The text of the reply is left out: `outputs` and the caller read meaning into error texts."""
    status = re.match(r"\S+: (HTTP [0-9]+)", str(e))
    return "bad reply" if isinstance(e, BadReply) else status[1] if status else "no answer"


def _listed(asked):
    """[(host, why it gave no receipt)] as text. Those not asked stand together at the end, so that the report need not cut the line."""
    skipped = [host for host, why in asked if why is None]
    return ", ".join([f"{host} ({why})" for host, why in asked if why] + ([f"{' and '.join(skipped)} (not asked, no answer earlier)"] if skipped else []))


def _evm(rpc, receipts=None, more=()):
    """`receipts`: another source for the receipt only. `more`: the sources asked after it when it gives none; two of them must agree."""
    first = receipts or rpc

    def read(txid):
        def parse_tx(t):
            if t is None:
                return None
            need(t["hash"].lower() == txid.lower(), "another transaction")
            return {"from": t["from"].lower(), "to": (t["to"] or "").lower() or None, "value": quantity(t["value"]), "input": t["input"].lower(),
                    "block": None if t["blockNumber"] is None else (quantity(t["blockNumber"]), t["blockHash"].lower())}
        t = rpc.call("eth_getTransactionByHash", [txid], parse_tx)
        if t is None:
            return None
        payer = entry(t["from"], t["value"])
        if t["block"] is None:
            return {"confirmed": False, "failed": False, "inputs": [payer], "outputs": []}

        def judged(r, source):
            try:
                wrong = ("is for another transaction" if r["transactionHash"].lower() != txid.lower() else
                         "names another block than the transaction" if (quantity(r["blockNumber"]), r["blockHash"].lower()) != t["block"] else None)
                if wrong is None:
                    out, paid = [entry(t["to"], t["value"])] if t["value"] else [], [payer]
                    for log in as_list(r["logs"], "logs"):
                        topics = log["topics"]
                        if len(topics) == 3 and topics[0].lower() == TRANSFER_LOG:
                            need(len(log["data"]) <= 66, "log data")        # one word. A far longer number could not be saved as JSON
                            moved = [{"token": log["address"].lower(), "amount": quantity(log["data"])}]
                            paid.append(entry("0x" + topics[1][-40:].lower(), 0, moved))
                            out.append(entry("0x" + topics[2][-40:].lower(), 0, moved))
                    return {"confirmed": True, "failed": quantity(r["status"]) != 1, "inputs": paid, "outputs": out,
                            **({} if source is rpc else {"receipt_from": _host(source)})}
            except (BadReply, KeyError, IndexError, TypeError, AttributeError, ValueError):
                wrong = "cannot be read"
            raise BadReply(f"{_host(source)}: its receipt {wrong}")

        def from_first():
            return first.call("eth_getTransactionReceipt", [txid], lambda r: r)

        asked, given = [], None         # given: the receipt of the first further source that has one, as judged
        for source in (first, *more):
            if source is not first and _host(source) in _silent:
                asked.append((_host(source), None))
                continue
            try:
                r = from_first() if source is first else _ask_once(source, "eth_getTransactionReceipt", [txid])
                if r is None and not more:
                    r = from_first()        # no further source is the second try
            except ReaderError as e:
                asked.append((_host(source), _why(e)))
                continue
            if r is None:
                asked.append((_host(source), "none"))
                continue
            found = judged(r, source)
            if source is first:
                return found
            if given is None:
                given = found
                continue
            both = f"{given['receipt_from']} and {found['receipt_from']}"
            if dict(given, receipt_from=both) != dict(found, receipt_from=both):
                raise BadReply(f"{both} give different receipts for the transaction")
            return dict(found, receipt_from=both)
        if given is None and asked[0][1] == "HTTP 403":
            return asked_for(t, payer)
        # two parts, and the first names no HTTP status: `outputs` must never take this for a transaction that is not known
        raise SourceError(f"it is mined; no receipt from {_listed(asked)}" if given is None else
                          f"it is mined; only {given['receipt_from']} gave a receipt, two must agree: {_listed(asked)}")

    def asked_for(t, payer):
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
    return _any([f"{api}/tx/{txid}" for api in handshake.APIS], parse)


# ---------------------------------------------------------------- the time of the block alone

# a source is (its address, ask). ask(others): as `others` of _http.fetch. Only _get passes it on: the rest has one source, or a node that is asked as one

def _get(url, txid, name, height, time_of):
    """One source that gives the transaction with the time of its block. name: the field with the id. height: from the reply, below 0 for no block."""
    def parse(t):
        need(t[name] == txid, "another transaction")
        return time_of(t) if height(t) else None
    return url, lambda others: fetch(url, parse, others=others)


def _of_koios(txid):
    def parse(d):
        rows = as_list(d, "tx_info")
        need(len(rows) < 2 and all(r["tx_hash"] == txid for r in rows), "another transaction")
        return to_int(rows[0]["tx_timestamp"], "time") if rows else None
    return cardano.API, lambda others: fetch(f"{cardano.API}/tx_info", parse, body={"_tx_hashes": [txid], "_inputs": True, "_assets": True})


def _of_block(rpc, more, txid):
    """[(address, ask)]: the block that the transaction names, from the first source that has it."""
    def parse_tx(t):
        if t is None:
            return None
        need(t["hash"].lower() == txid.lower(), "another transaction")
        return None if t["blockNumber"] is None else (hex(quantity(t["blockNumber"])), t["blockHash"].lower())
    block = rpc.call("eth_getTransactionByHash", [txid], parse_tx)

    def ask(source):
        def parse(b):
            need(b["hash"].lower() == block[1], "another block than the transaction names")
            return quantity(b["timestamp"])
        return source.call("eth_getBlockByNumber", [block[0], False], parse)
    return [(source.url, lambda others, source=source: ask(source)) for source in (rpc, *more)] if block else [(rpc.url, lambda others: None)]


def _time_sources(chain, txid):
    if chain in ("bitcoin", "bitcoin-runes"):
        return [_get(url, txid, "txid", lambda t: t["status"]["confirmed"] is True, lambda t: to_int(t["status"]["block_time"], "time")) for url in bitcoin._urls(f"/tx/{txid}")]
    if chain == "cardano":
        return [_of_koios(txid)]
    if chain == "doge":
        return [_get(f"{doge.API}/txs/{txid}?limit=100", txid, "hash", lambda t: to_int(t["block_height"]) >= 0, lambda t: doge._time(t["confirmed"]))]
    if chain == "firo":
        return [_get(f"{firo.INSIGHT}/tx/{txid}", txid, "txid", lambda t: to_int(t.get("blockheight", -1)) >= 0, lambda t: to_int(t["time"], "time"))]
    if chain == "handshake":
        return [_get(f"{api}/tx/{txid}", txid, "hash", lambda t: to_int(t["height"]) >= 0, lambda t: to_int(t["time"], "time")) for api in handshake.APIS]
    return _of_block(*{"ethereum": (ethereum._rpc, ETHEREUM_RECEIPTS[:1]), "binance": (binance._rpc, (BINANCE_RECEIPTS,))}[chain], txid)


def ergo_host(ergo):
    """The name of the Ergo source for a report. The address of a node of one's own is not shown."""
    return "an indexed Ergo node" if hasattr(ergo, "base") else "api.ergoplatform.com"


def _none_if_unknown(e):
    """Whether this is an error by which every source that was asked says that it knows no such transaction. "HTTP 404" from one and a
    time-out from the other is not an answer."""
    parts = str(e).split("; ")
    return isinstance(e, SourceError) and all(re.search(r": HTTP 404\b", p) for p in parts)


def _checked(txid):
    """The id comes from a register a stranger can write, or from a list: only hex is asked for."""
    need(isinstance(txid, str) and re.fullmatch(r"(0x)?[0-9a-fA-F]{64}", txid), "the source transaction id is not a transaction id")


def block_time(chain, txid, ergo=None):
    """`ergo`: the Ergo source of readers/ergo_scan.py. Raises when no source gave an answer."""
    _checked(txid)
    need(chain in CHAINS, "no reader for this chain")
    try:
        if chain == "ergo":
            t, host = ergo.tx(txid)["time"], ergo_host(ergo)
        else:
            sources = dict(_time_sources(chain, txid))
            t, host = first_answer(sources, lambda url, others: (sources[url](others), url.split("/")[2]), _none_if_unknown)
        return None if t is None else {"time": t, "source": host}
    except SourceError as e:
        if _none_if_unknown(e):
            return None
        raise


READ = {"bitcoin": _bitcoin, "bitcoin-runes": _runes, "cardano": _cardano, "ethereum": _evm(ethereum._rpc, more=ETHEREUM_RECEIPTS),
        "binance": _evm(binance._rpc, BINANCE_RECEIPTS), "doge": _doge, "firo": _firo, "handshake": _handshake}
CHAINS = ("ergo", *READ)


def outputs(chain, txid, ergo=None):
    """`ergo`: the Ergo source of readers/ergo_scan.py."""
    _checked(txid)
    try:
        if chain == "ergo":
            t = ergo.tx(txid)
            return {"confirmed": True, "failed": False, "inputs": [entry(i["address"], None) for i in t["inputs"]],
                    "outputs": [entry(o["address"], o["value"], [{"token": k, "amount": n} for k, n in o["tokens"]])
                                for o in t["outputs"]]}
        return READ[chain](txid)
    except SourceError as e:
        if _none_if_unknown(e):
            return None
        raise
