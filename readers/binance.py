"""BNB Smart Chain ("binance" in Rosen). Balances and supply over JSON-RPC (publicnode, no key); history from
NodeReal's nr_getAssetTransfers, which needs a free key: no source without a key worked reliably on 2026-12-24. Native unit wei;
tokens in raw units.

Key: the environment variable NODEREAL_API_KEY, or else the line NODEREAL_API_KEY=... of the file .env at the repository
root. Without it `spends` raises NotAvailable. The key is part of the request URL, so it is removed from every reply before the
reply is read, a redirect is refused, and no error shows text of the source: only the method, the HTTP status, the type of the
exception and the JSON-RPC error code. The key is never written to the cache.

spends: the same entries as the ethereum reader's, "input" and "sent_by_addr" included, in a _evm.History, a list with
`notes` and `unproven`. Native coin moved out by contract code (internal transfers) is read too: it is an output of its
transaction, and for a transaction the address did not send it makes an entry with sent_by_addr=False.

Rows in transactions the address did not send follow the ethereum rule: a token row is dropped when its amount is zero or
its contract is not a binance tokenId of the release token map. A mapped token contract logs a non-zero Transfer only
when it moves a balance, so a real transferFrom is kept. The notes count what was dropped and show the newest of other contracts.
An execution of a Safe is the wallet's own, whoever sent the transaction. One that is not a plain payment or the transfer() of a
mapped token is an entry with sent_by_addr=True and the inner call data as "input", also when it moved nothing. Its fee is None.

Completeness. The whole history is always read or taken from the saved table, whatever `since` is, and checked whole:
  key wallet   the transactions it sent must be as many as publicnode's eth_getTransactionCount, and every successful
               transfer(address,uint256) it sent must have its token row. Otherwise the read raises.
  contract     it has no count of sent transactions. If it is a Safe, its own nonce() (from publicnode) counts the
               executions its owners approved, and as many execTransaction calls to it must be found. The value or transfer()
               of each must have its row, no module may be enabled now or by one of them, and none may be a delegatecall.
               Otherwise `unproven` says what is missing; the entries found are returned all the same.
A key wallet with an EIP-7702 delegation is always `unproven`: its count also rises without a sent transaction.
Not detected: a row the source does not list for a move that changes no count (a transferFrom by someone else, or a token
moved by any other call than transfer()).
A window with more rows than one reply holds is read again one category at a time, because the source repeats rows when it pages
through several. Token rows are then asked for each mapped token alone (of a list of contracts the source uses only the last), so
other tokens are not seen there. A note says so, and a transfer() of such a token becomes an entry that moved nothing.

Economy: a refused call is billed, so no call is ever sent twice. Rows are kept in .cache/binance/, saved after each window,
so a broken read goes on where it stopped. A top-up reads the last OVERLAP blocks again, at no extra call, which replaces rows of
reorganised blocks and picks up late ones. After a good check the saved table is used while the count stands still, for at most a
day. After a failed or unproven check the same reason is given again while the count stands still, for at most an hour (HOLD).
A call that got no answer (network, HTTP status, JSON-RPC error) is not a check: the next run calls again.
"""
import contextlib
import json
import os
import pathlib
import re
import time
from collections import Counter
from decimal import Decimal

from . import BadReply, NotAvailable, SourceError, _http
from ._evm import History, Rpc, _address, quantity
from ._http import as_list, entry, need, newest_first, spend
from .ethereum import TRANSFER, _add

ROOT = pathlib.Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
CACHE = ROOT / ".cache/binance"
HOST = "bsc-mainnet.nodereal.io"
START = 40_000_000    # first block read (2024-06). A sent transaction before it would fail the count check
SPAN = 1_999_999      # blocks in one call; the source refuses 2,000,000
OVERLAP = 1_000_000
PAGE = 1000
MAX_PAGES = 20        # page keys of one window must stay below this: more is not this bridge's traffic, and each page costs
FULL_CHECK = 86400    # seconds a saved table may be used without a read
CALLS = "NodeReal calls for this read: "
HOLD = 3600           # seconds a failed or unproven check stands before it is paid for again
UNITS = {"nr_getAssetTransfers": 250, "eth_blockNumber": 5}
EXEC = "0x6a761202"   # Safe: execTransaction(...)
ENABLE_MODULE = "0x610b5925"
MOVES = {"call", "create", "create2", "selfdestruct", "suicide"}    # internal frames that carry value away
STAYS = {"delegatecall", "callcode", "staticcall"}                  # these repeat a value without moving it out
_TOKEN_MAP = ROOT / "reference" / "tokensMap-public-launch-7.2.0.json"
MAPPED = {t["binance"]["tokenId"].lower() for t in json.loads(_TOKEN_MAP.read_text())["tokens"] if "binance" in t}
TOKENS = sorted(t for t in MAPPED if re.fullmatch("0x[0-9a-f]{40}", t))

_http.SLOW_HOSTS[HOST] = 2.0    # 250 units a call, 150 a second allowed
_http.NO_REDIRECT_HOSTS.add(HOST)    # the key is in the URL
_rpc = Rpc("binance", "https://bsc-rpc.publicnode.com", "bnb")
_now = time.time


def _utc(t):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t)) + " UTC"


native_balance = _rpc.native_balance
token_balance = _rpc.token_balance
token_supply = _rpc.token_supply


# ------------------------------------------------------------------ the keyed source

def _key():
    key = os.environ.get("NODEREAL_API_KEY", "").strip()
    if not key and ENV_FILE.is_file():
        for line in ENV_FILE.read_text().splitlines():
            m = re.fullmatch(r"\s*(?:export\s+)?NODEREAL_API_KEY\s*=\s*(.*?)\s*", line)
            if m:
                key = m[1].strip("\"'")
    if not key:
        raise NotAvailable("binance: the history of sent transactions needs a free NodeReal key; set the environment variable "
                           "NODEREAL_API_KEY, or put the line NODEREAL_API_KEY=... in the file .env at the repository root "
                           "(see The Binance key in README.md)")
    if not re.fullmatch(r"[0-9A-Za-z_-]{8,}", key):
        raise NotAvailable("binance: NODEREAL_API_KEY is set but does not look like a NodeReal key")
    return key


def _ask(key, method, params, used):
    """One call, sent once. The key is cut out of the reply before it is looked at. No error shows text of the reply."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    headers = {"User-Agent": _http.USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"}
    _http._pace(HOST)
    used[method] += 1
    failed = d = None
    try:
        status, raw = _http._transport(f"https://{HOST}/v1/{key}", body, headers, _http.TIMEOUT)
    except Exception as e:
        failed = type(e).__name__
    if failed:    # raised outside the except block, so the original exception does not travel along
        raise SourceError(f"{HOST}: {method}: {failed}")
    raw = re.sub(re.escape(key.encode()), b"<key>", raw, flags=re.I)
    try:
        d = json.loads(raw.decode("utf-8", "replace"), parse_float=Decimal, parse_constant=_http._no_constant)
    except ValueError:
        failed = "not JSON"
    error = d.get("error") if isinstance(d, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    said = f", JSON-RPC error {code}" if type(code) is int and abs(code) < 100_000 else ", JSON-RPC error without a code" if error else ""
    if status != 200:
        raise SourceError(f"{HOST}: {method}: HTTP {status}{said}")
    if failed or error or not isinstance(d, dict) or d.get("id") != 1 or d.get("result") is None:
        x = BadReply(f"{HOST}: {method}: HTTP 200{said or ', ' + (failed or 'no result')}")
        x.unanswered = True    # not a failed check, see _remember
        raise x
    return d["result"]


def _field(r, name, parse):
    """A field of a reply, read by `parse`. A bad one is named; what it holds is not shown."""
    try:
        return parse(r[name])
    except (BadReply, KeyError, TypeError, AttributeError, ValueError) as e:
        failed = type(e).__name__
    raise BadReply(f"{HOST}: bad {name} ({failed})")


def _row(r, addr, side, low, high):
    """A transfer of the source, checked and cut to what is used."""
    kind = _field(r, "category", str)
    need(kind in ("external", "internal", "20"), f"{HOST}: unknown category")
    hash_ = _field(r, "hash", str.lower)
    need(re.fullmatch("0x[0-9a-f]{64}", hash_), f"{HOST}: not a transaction hash")
    need(_field(r, side, str.lower) == addr, f"{hash_}: a row of another address")
    block = _field(r, "blockNum", quantity)
    need(low <= block <= high, f"{hash_}: block {block} is outside {low} to {high}")
    need(r.get("receiptsStatus") in (0, 1), f"{hash_}: unknown status")
    row = {"kind": kind, "hash": hash_, "block": block, "time": _field(r, "blockTimeStamp", _http.to_int),
           "to": _field(r, "to", lambda x: _address(x) if x else None), "value": _field(r, "value", quantity),
           "ok": r["receiptsStatus"] == 1, "index": 0}
    if kind == "external":
        row["fee"] = _field(r, "gasUsed", _http.to_int) * _field(r, "gasPrice", _http.to_int)
        row["input"] = _field(r, "input", str.lower)
        need(re.fullmatch("0x[0-9a-f]*", row["input"]), f"{hash_}: call data is not hex")
    elif kind == "internal":
        row["type"], row["index"] = _field(r, "type", str.lower), _field(r, "traceIndex", _http.to_int)
        need(row["type"] in MOVES | STAYS, f"{hash_}: unknown internal call type")
    else:
        row["token"], row["index"] = _field(r, "contractAddress", _address), _field(r, "logIndex", _http.to_int)
    return row


def _window(key, addr, side, low, high, used):
    """(every row of one window of blocks, True if only mapped tokens were asked for)."""
    need(0 < low <= high < low + SPAN + 1, f"bad window {low} to {high}")
    where = f"in blocks {low} to {high}"
    kinds = ["external", "internal", "20"] if side == "from" else ["external"]
    base = {side + "Address": addr, "category": kinds, "fromBlock": hex(low), "toBlock": hex(high), "order": "asc",
            "excludeZeroValue": False, "maxCount": hex(PAGE)}
    queries, rows, further, mapped_only = [base], [], 0, False
    while queries:
        query, seen = queries.pop(0), set()
        while True:
            result = _ask(key, "nr_getAssetTransfers", [query], used)
            fresh = [_row(r, addr, side, low, high) for r in _field(result, "transfers", as_list)]
            page = result.get("pageKey")
            if page and len(query["category"]) > 1:    # paging through several categories repeats rows: read each alone
                mapped_only = True
                queries = [dict(base, category=[k]) for k in kinds if k != "20"]
                queries += [dict(base, category=["20"], contractAddresses=[t]) for t in TOKENS]
                break
            asked = query.get("contractAddresses")
            need(all(r["kind"] in query["category"] and (asked is None or r["token"] in asked) for r in fresh),
                 f"{HOST}: rows of a category or token not asked for {where}")
            rows += fresh
            if not page:
                break
            need(isinstance(page, str) and page not in seen, f"{HOST}: paging did not advance {where}")
            further += 1
            need(further < MAX_PAGES, f"{HOST}: more than {MAX_PAGES} pages {where}")
            seen.add(page)
            query = dict(query, pageKey=page)
    ids = {(r["kind"], r["hash"], r["index"]) for r in rows}
    need(len(ids) == len(rows), f"{HOST}: a transfer is listed twice {where}")
    return rows, mapped_only


# ------------------------------------------------------------------ the saved table

def _file(addr, side):
    return CACHE / f"{addr}-{side}.json"


def _load(addr, side):
    f = _file(addr, side)
    if f.exists():
        d = json.loads(f.read_text())
        if (d["address"], d["side"], d["start"]) == (addr, side, START):
            return d
    return {"address": addr, "side": side, "start": START, "read_to": START - 1, "read_at": 0, "checked": None, "rows": []}


def _save(d):
    f = _file(d["address"], d["side"])
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d))
    os.replace(tmp, f)


@contextlib.contextmanager
def _remember(d, count, used):
    """Save a check that fails after a paid read, so that it is not paid for again before HOLD is over."""
    try:
        yield
    except BadReply as e:
        if used and not getattr(e, "unanswered", False):
            _fail(d, count, str(e), True)
            _save(d)
        raise


def _fail(d, count, why, raised):
    d["checked"], d["failed"] = None, {"at": int(_now()), "count": count, "why": why, "raised": raised}


def _held(d, count):
    """The failed or unproven check that still stands, or None."""
    f = d.get("failed")
    return f if f and f["count"] == count and 0 <= _now() - f["at"] < HOLD else None


def _cut(d, low):
    """The block ranges below `low` where only mapped tokens were asked for."""
    return [[a, min(b, low - 1)] for a, b in d.get("mapped_only", []) if a < low]


def _unseen(d, r, token):
    """True if a transfer of `token` in the block of row `r` was not asked for."""
    return token not in MAPPED and any(a <= r["block"] <= b for a, b in d.get("mapped_only", []))


def _top_up(key, d, tip, used):
    """Read from the last block read, less the overlap, up to `tip`."""
    d["checked"] = None
    started = int(_now())
    low = max(START, d["read_to"] - OVERLAP + 1)
    while low <= tip:
        high = min(low + SPAN - 1, tip)
        fresh, mapped_only = _window(key, d["address"], d["side"], low, high, used)
        d["rows"] = [r for r in d["rows"] if r["block"] < low] + fresh
        d["mapped_only"] = _cut(d, low) + ([[low, high]] if mapped_only else [])
        d["read_to"] = high
        _save(d)
        low = high + 1
    d["read_at"] = started


# ------------------------------------------------------------------ spends

def _safe_nonce(addr):
    """Executions a Safe has made, None if the contract does not answer nonce()."""
    try:
        return _rpc.call("eth_call", [{"to": addr, "data": "0xaffed0e0"}, "latest"],
                         lambda x: int(x, 16) if re.fullmatch("0x[0-9a-fA-F]{64}", x) else None)
    except BadReply:
        return None


def _modules(addr):
    """Number of enabled modules on the first page of ten, None if not answered."""
    data = "0xcc2f8452" + format(1, "064x") + format(10, "064x")    # getModulesPaginated(0x1, 10)
    try:
        return _rpc.call("eth_call", [{"to": addr, "data": data}, "latest"],
                         lambda x: int(x[130:194], 16) if re.fullmatch("0x([0-9a-fA-F]{64}){3,}", x) else None)
    except BadReply:
        return None


def spends(addr, since):
    key, addr = _key(), _address(addr)
    code = _rpc.code(addr)
    delegated = code.startswith("0xef0100")    # a key wallet with an EIP-7702 delegation
    contract = code != "0x" and not delegated
    count = _safe_nonce if contract else _rpc.nonce
    before = after = count(addr)
    tables = [_load(addr, side) for side in (("from", "to") if contract else ("from",))]
    used, held = Counter(), None
    if before is None or any(d["checked"] != before or not 0 <= _now() - d["read_at"] < FULL_CHECK for d in tables):
        held = _held(tables[0], before)
        if held and held["raised"]:
            raise BadReply(f"{held['why']} (found {_utc(held['at'])}; while the count stands still NodeReal is not asked again before "
                           f"{_utc(held['at'] + HOLD)})")
        if not held:
            tables[0].pop("failed", None)
            with _remember(tables[0], before, used):
                tip = _field({"eth_blockNumber": _ask(key, "eth_blockNumber", [], used)}, "eth_blockNumber", quantity)
                for d in tables:
                    _top_up(key, d, tip, used)
            after = count(addr)
    rows, runs = tables[0]["rows"], set()
    with _remember(tables[0], after, used):
        if contract:
            sent = []
            good, unproven, runs, found = _check_safe(addr, tables[1]["rows"], tables[0], before, after)
        else:
            sent = [r for r in rows if r["kind"] == "external"]
            found = _check_wallet(addr, sent, tables[0], before, after, delegated)
            good = [f"{len(sent)} transactions sent" + ("" if delegated else ", as many as publicnode's transaction count")]
            unproven = "delegated wallet: its nonce also counts authorizations" if delegated else None
    if held:
        unproven = held["why"]
    failed = {r["hash"] for d in tables for r in d["rows"] if r["kind"] == "external" and not r["ok"]}
    dropped, others = Counter(), []
    for r in rows:
        if r["kind"] == "external" or r["hash"] in failed or not r["ok"]:
            continue
        own = r["hash"] in runs or r["hash"] in found and found[r["hash"]]["sent_by_addr"]
        if r["kind"] == "internal":
            if r["type"] in STAYS or not r["value"]:
                continue
        elif not own and (not r["value"] or r["token"] not in MAPPED):    # anyone can log this
            dropped["of amount zero" if not r["value"] else "of a contract not in the token map"] += 1
            if r["value"]:
                others.append(r)
            continue
        s = found.get(r["hash"])
        if s is None:
            s = found[r["hash"]] = spend(r["hash"], r["time"], r["block"], None, [entry(addr, 0)], [])
            s["input"], s["sent_by_addr"] = None, False
        if r["kind"] == "internal":
            s["inputs"][0]["amount"] += r["value"]
            s["outputs"].append(entry(r["to"], r["value"]))
        else:
            _add(s["inputs"][0]["tokens"], r["token"], r["value"])
            s["outputs"].append(entry(r["to"], 0, [{"token": r["token"], "amount": r["value"]}]))
    if used:
        for d in tables:
            d["checked"] = before if contract else len(sent)
            if unproven:
                _fail(d, after, unproven, False)
            _save(d)
    read = min(tables, key=lambda d: d["read_at"])
    kinds = Counter(r["kind"] for r in rows)
    notes = [f"whole history, blocks {START} to {read['read_to']}, read {_utc(read['read_at'])}: "
             f"{kinds['external']} sent transactions, {kinds['20']} token rows, {kinds['internal']} internal rows"]
    notes += good
    notes.append("token rows dropped, in transactions the wallet did not send: " + (", ".join(f"{n} {k}" for k, n in sorted(dropped.items())) or "none"))
    if others:
        newest = sorted(others, key=lambda r: (-r["block"], r["hash"], r["index"]))[:5]
        notes.append(f"token rows dropped of a contract not in the token map, the newest {len(newest)} of {len(others)}: "
                     + "; ".join(f"{r['value']} units of {r['token']} in {r['hash']}" for r in newest))
    for low, high in tables[0].get("mapped_only", []):
        notes.append(f"blocks {low} to {high} hold more transfers than one reply: tokens outside the token map were not looked at there")
    notes.append(CALLS + (", ".join(f"{n} {m}" for m, n in sorted(used.items()))
                 + f" ({sum(UNITS[m] * n for m, n in used.items())} units)" if used else "none, the saved table was used"
                 + (f"; the check of {_utc(held['at'])} stands until {_utc(held['at'] + HOLD)}" if held else "")))
    if not used:
        notes.append(f"tokens moved by someone else's transaction after {_utc(read['read_at'])} are not seen")
    return History(newest_first(s for s in found.values() if s["time"] >= since), notes, unproven)


def _again(addr):
    return f"; if this lasts, delete .cache/binance/{addr}-from.json to read the whole history again"


def _check_wallet(addr, sent, table, before, after, delegated):
    """{hash: entry} of the transactions a key wallet sent, or BadReply if one, or a token row, is missing. The count of a
    delegated wallet proves nothing and is not compared."""
    advice = "" if delegated else _again(addr)
    hashes = {r["hash"] for r in sent}
    need(len(hashes) == len(sent), "a sent transaction is listed twice")
    need(delegated or before <= len(hashes) <= after, f"history lists {len(hashes)} sent transactions, the node counts {before}"
         + (f" to {after}" if after != before else "") + advice)
    transfers = _transfers(table["rows"])
    found = {}
    for r in sent:
        value = r["value"] if r["ok"] else 0
        if r["ok"] and r["input"].startswith(TRANSFER):
            need(re.fullmatch(TRANSFER + "[0-9a-f]{128,}", r["input"]), f"{r['hash']}: short transfer() call")
            need((r["hash"], *_transfer(r["to"], r["input"])) in transfers or _unseen(table, r, r["to"]),
                 f"no token row for the transfer() of {r['hash']}: short or lagging{advice}")
        s = found[r["hash"]] = spend(r["hash"], r["time"], r["block"], r["fee"], [entry(addr, value)], [], not r["ok"])
        if value:
            s["outputs"].append(entry(r["to"], value))
        s["input"], s["sent_by_addr"] = r["input"], True
    return found


def _transfers(rows):
    return {(r["hash"], r["token"], r["to"], r["value"]) for r in rows if r["kind"] == "20" and r["ok"]}


def _transfer(token, data):
    """(token, recipient, amount) of transfer() call data."""
    return token, "0x" + data[34:74], int(data[74:138], 16)


def _check_safe(addr, calls, table, before, after):
    """(notes, None or why the list is not proven complete, hashes of the executions, {hash: entry} of those that are not a
    plain payment or the transfer() of a mapped token) for a contract wallet."""
    rows, found, other = table["rows"], {}, 0
    need(not any(r["kind"] == "external" for r in rows), "a contract is listed as the sender of a transaction")
    if before is None or after is None:
        return [], "a contract that does not answer nonce(): nothing counts what it did", set(), {}
    runs = [r for r in calls if r["ok"] and r["input"].startswith(EXEC)]
    why = []
    if not before <= len(runs) <= after:
        why.append(f"the Safe counts {after} executions, {len(runs)} direct execTransaction calls were found")
    else:
        modules = _modules(addr)
        if modules != 0:
            why.append("enabled modules of the Safe could not be read" if modules is None
                       else f"the Safe has {modules} or more modules, which act without a count")
    tokens = _transfers(rows)
    native = {(r["hash"], r["to"], r["value"]) for r in rows if r["kind"] == "internal" and r["ok"] and r["type"] in MOVES}
    for r in runs:
        try:
            to, value, data, operation = _execution(r["input"])
        except ValueError:
            why.append(f"the execTransaction call data of {r['hash']} cannot be read")
            continue
        transfer = not operation and re.match(TRANSFER + "[0-9a-f]{128}", data)
        if operation:
            why.append(f"{r['hash']} runs foreign code in the Safe (delegatecall): what it moved cannot be checked")
        elif value and (r["hash"], to, value) not in native:
            why.append(f"{r['hash']} should send {value} wei to {to}, no such row: it failed inside or the source is short")
        elif transfer and (r["hash"], *_transfer(to, data)) not in tokens and not _unseen(table, r, to):
            why.append(f"{r['hash']} should transfer a token of {to}, no such row: it failed inside or the source is short")
        if to == addr and data.startswith(ENABLE_MODULE):
            why.append(f"{r['hash']} enables a module of the Safe: what a module did has no count")
        plain = data == "0x" and not operation
        other += not plain and not transfer
        if not plain and not (transfer and to in MAPPED):
            s = found[r["hash"]] = spend(r["hash"], r["time"], r["block"], None, [entry(addr, 0)], [])
            s["input"], s["sent_by_addr"] = data, True
    hashes = {r["hash"] for r in runs}
    if why:
        return [], why[0], hashes, found
    return [f"a Safe with no module: {len(runs)} executions found, as many as its own nonce() on publicnode; "
            f"{other} of them made some other call than a payment or transfer(), each listed as a spend of its own"], None, hashes, found


def _execution(data):
    """(to, value, inner call data, operation) of execTransaction(address,uint256,bytes,uint8,...)."""
    body = data[10:]

    def word(i):
        w = body[64 * i:64 * i + 64]
        if len(w) != 64:
            raise ValueError("short call data")
        return int(w, 16)
    at, rest = divmod(word(2), 32)
    size = word(at)
    inner = body[64 * (at + 1):64 * (at + 1) + 2 * size]
    if rest or len(inner) != 2 * size:
        raise ValueError("bad offset or length")
    return "0x" + format(word(0), "040x"), word(1), "0x" + inner, word(3)
