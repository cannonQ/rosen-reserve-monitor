"""Check the seed: is every trigger box of the table that came with the repo really on the Ergo chain, with the same contents?

    python3 -B -m checks.seed                     every row, from two public Ergo nodes (about four and a half hours, calculated
                                                  from 2.6 seconds a row, measured on samples of 2026-12-25)
    python3 -B -m checks.seed --sample N          N random rows; the seed of the choice is printed, --seed S repeats it
    python3 -B -m checks.seed --since HEIGHT      only rows made or spent at HEIGHT or above, and all unspent ones
    python3 -B -m checks.seed --proof             each row is also tied to its block, see level 2; about 7 seconds a row, so use --sample
    python3 -B -m checks.seed --node URL          every row, from this machine's indexed Ergo node, e.g. http://127.0.0.1:9053
                                                  (6,085 rows took 29 minutes on 2026-12-25)

Who needs it. Somebody who takes state/ergo-scan/ from the repo instead of reading the history from a node takes the word of whoever
made it. A trigger that is in the table and not on chain could hide a payout with no transfer behind it: the reserve check lets a
payout spend fees when its trigger is in the table. This command only reads the table. It never changes it.

What is compared. A box id is the hash of the box's contents, its transaction id and its place in the transaction. The id is computed
again from what the source gives, so a source cannot give other contents under the right id. Then the contents are read by the same
code as in the scan, and each field of the row is compared: contract, watcher token, transaction, height, event id, source transaction,
chains, addresses, amount, both fees, both tokens, source block and height, number of watchers, and the spend: unspent, or by which
transaction. A row that is unspent in the table and was spent after the height the table was read to does not differ. It is not confirmed
either: such rows are counted on their own, in the headline too, and listed with the node that says so. A table that gives a height far too
low could hide spends this way, so the number of rows above that height is printed: a true table has few or none. A table with a row more
than MOST_LEAD blocks above it contradicts itself and is NOT READ.
The hash does not bind the height and the spend: these are the word of the source.

What each level proves
  1  default        Two nodes run under different names were asked for each box and both gave it, with these contents and this spend. That
                    the box is on chain is the word of these two nodes. Anyone can compute an id for a box that never was, so the
                    hash alone does not show that a box exists. The transaction that spent it is read from two nodes too, not always
                    the same two, and hashed again. Both must show the same spend, and what the row says of it is compared: height,
                    time, kind, payment, what the recipient got. The reserve check ties a payout to its trigger by that payment id.
                    All of this rests on two nodes. The hash of a transaction does not bind how its bytes are split into fields
                    (readers/ergo_scan.py, "Block reads"), the names of its registers, its height and time, or the addresses of the
                    boxes it spends, which decide `kind`. The names must run from R4 without a gap, and the address beside an output
                    must be that of its script, else the reply is false. The time of the row itself is not compared, only that it
                    has one.
  2  --proof        Also: the transaction that made the box is read from one node and hashed again, the box is one of its outputs, and both
                    transactions are in a block: the id leads through the block's hash tree to the transactions root in the header, and
                    the header hashes to the block id that two nodes give for that height. The time of the row is compared too. Not
                    proven: that this header is on the main chain is the word of two nodes, the work spent on it is not checked. That a
                    box is UNSPENT cannot be proven by any block. How the bytes of the spending transaction are split into fields, and
                    the addresses of the boxes it spends, stay the word of two nodes. A spend after the table's height is not
                    followed to its block.
  3  --node URL     The same comparison of every field, time and spend included, against the runner's own node. That node has checked the
                    chain itself, so this rests on no other party. No hash tree is needed for that.

A false reply, one whose contents do not hash to the id or whose proof does not lead to the root, says nothing about the row: another node
is asked, and if too few are left the row is NOT READ. The same goes for nodes that do not agree on a block or on a spending transaction.

What no level shows: that the table is COMPLETE. A trigger on chain that is missing from the table is not found here. Building the table
fresh from an indexed node shows it: python3 -B -m checks.triggers --full --node URL.
Also taken as it is: state/ergo-scan/contracts.json, which came with the table and says which scripts are the bridge's and which tokens
its watcher tokens are. Compare it with the release files of rosen-bridge/contract.

Beside the rows, the last blocks named in meta.json are compared with the headers of the same sources: ids, parents, time. If it
names none, that is NOT READ.

Sources. Measured on 2026-12-25: three of the four nodes in PUBLIC_NODES keep the index that knows spent boxes. In 60 single box reads
each, one a second, they and the public explorer refused none. The explorer is not used here: the nodes are enough,
it shares a domain with one of them, and the table's own top-ups come from it. All requests are GET requests.

An interrupted run goes on where it stopped: confirmed rows are kept in .cache/seed/ until a run ends with every row it chose read. That
file is believed, so do not take one from somebody else; --fresh ignores it. A row whose read failed is NOT READ, never confirmed.

Exit code: 0 every row that was chosen was read, and is confirmed or was spent since the table was read; the headline gives the number of
the latter, and says ALL only if there are none. At least one row is confirmed. 2 at least one row differs or is not on chain, or a saved block does; 3 no
difference, but something could not be read, no row was chosen, or none was confirmed. A wrong command line also exits 2.
"""
import argparse
import collections
import fcntl
import functools
import hashlib
import json
import pathlib
import random
import re
import secrets
import sys
import time
import urllib.parse

from readers import BadReply, ReaderError, SourceError, _http
from readers import ergo_scan as scan
from readers._http import fetch, need, to_int

from . import flows
from .triggers import Counter, said, shown

FOLDER = scan.FOLDER
PROGRESS = scan.ROOT / ".cache/seed"
MOVE_AFTER = 3      # failed reads in a row after which a node is asked last
STOP_AFTER = 5      # rows in a row that could not be read after which the run stops
FULL_ROWS = 20      # differing rows printed with the row and the replies; the others by id
MOST_LEAD = 720     # blocks a row may lie above the height the table was read to. An update can save rows a little above it. 720 is about a day of
                    # Ergo blocks, far above any honest lead: a chosen default, not a measured one
CHECK = 2           # the version of this check: one higher with each change of what "confirmed" means, so that older progress does not count
now = time.time
raw_hash = lambda data: hashlib.blake2b(data, digest_size=32).digest()


# ---------------------------------------------------------------- the table

def good_row(r):
    whole = lambda n: isinstance(n, int) and not isinstance(n, bool)
    is_id = lambda x: isinstance(x, str) and scan.HEX64.fullmatch(x)
    if not (isinstance(r, dict) and is_id(r.get("box")) and is_id(r.get("tx")) and whole(r.get("height")) and whole(r.get("time"))
            and isinstance(r.get("contract"), str) and "spent" in r):
        return False
    s = r["spent"]
    return s is None or isinstance(s, dict) and is_id(s.get("tx")) and whole(s.get("height"))


def top_of(row):
    """The height a row was made at, or was spent at if it was."""
    return max(row["height"], row["spent"]["height"] if row["spent"] else 0)


def load(folder):
    """(rows, meta, contracts, sha256 of the triggers, of the contracts). Unlike ergo_scan.load it never finishes a save that was cut
    off: this command writes nothing beside the table."""
    folder = pathlib.Path(folder)
    need(not (folder / "meta.json.new").exists(), "a save of the table was cut off or is under way: run checks.triggers once, then try again")
    meta = json.loads((folder / "meta.json").read_text())
    contracts = scan.load_contracts(folder)
    need(meta["contracts_sha256"] == contracts["sha256"], "contracts.json is not the one the table was read with")
    for name in scan.TABLES:
        raw = (folder / name).read_bytes()
        need(hashlib.sha256(raw).hexdigest() == meta["sha256"][name], f"{name} does not belong to meta.json")
        if name == "triggers.jsonl":
            rows = [json.loads(x) for x in raw.splitlines()]
    for n, r in enumerate(rows):
        need(good_row(r), f"line {n + 1} of triggers.jsonl is not a trigger row")
    need(isinstance(meta["scanned_to"], int), "meta.json gives no height")
    high = max(map(top_of, rows), default=0)
    need(high <= meta["scanned_to"] + MOST_LEAD, f"the table says it was read to height {meta['scanned_to']}, and holds a row of height {high}")
    return rows, meta, contracts, meta["sha256"]["triggers.jsonl"], contracts["sha256"]


# ---------------------------------------------------------------- one box, one transaction

def absent(e):
    """Whether a node answered that it does not have the thing. Any other 404 (a wrong path, a proxy) is a failed read."""
    return ": HTTP 404" in str(e) and '"not-found"' in str(e)


def ask(url, parse):
    try:
        return fetch(url, parse)
    except SourceError as e:
        if absent(e):
            return None
        raise


def read_box(base, box):
    """The box as a node has it in the main chain, with `raw`, the reply; None: the node does not have it. Contents that do not hash to the
    id raise: such a reply is false, and says nothing about the row."""
    def parse(b):
        need(b["boxId"] == box, "another box")
        need(scan.box_id(b, b["transactionId"], b["index"]) == box, f"false reply: the contents it gives for box {box} do not hash to that id")
        return dict(scan.Node._norm(b), raw=b)
    return ask(f"{base}/blockchain/box/byId/{box}", parse)


@functools.lru_cache(10000)      # the same few scripts come again and again
def address_of(tree):
    """The address of a script (hex), as the nodes write it: pay-to-public-key, pay-to-script-hash, or the script itself."""
    kind, body = 3, bytes.fromhex(tree)
    if re.fullmatch("0008cd0[23][0-9a-f]{64}", tree):
        kind, body = 1, body[3:]
    elif re.fullmatch("00ea02d193b4cbe4e3010e040004300e18[0-9a-f]{48}d40801", tree):
        kind, body = 2, body[17:41]
    raw = bytes([kind]) + body
    n, text = int.from_bytes(raw + raw_hash(raw)[:4], "big"), ""
    while n:
        n, digit = divmod(n, 58)
        text = scan.ALPHABET[digit] + text
    return text


def read_tx(base, txid):
    """A transaction as ergo_scan.Node.tx, with `block`; None: the node does not have it. A reply is false, and raises, if its contents do not
    hash to the ids. The hash does not bind the names of the registers and the address beside an output, so these are checked too."""
    def parse(t):
        need(isinstance(t["blockId"], str) and scan.HEX64.fullmatch(t["blockId"]), "transaction without a block")
        need(scan.tx_id(t)[0] == txid and all(scan.box_id(o, txid, n) == o["boxId"] for n, o in enumerate(t["outputs"])),
             f"false reply: the contents it gives for transaction {txid} do not hash to its id or to the ids of its boxes")
        for o in t["outputs"]:
            names = sorted(o["additionalRegisters"])
            need(names == [f"R{n}" for n in range(4, 4 + len(names))], f"false reply: the registers of box {o['boxId']} do not run from R4 without a gap")
            need(o["address"] == address_of(o["ergoTree"]), f"false reply: the address it gives for box {o['boxId']} is not that of its script")
        return dict(scan._tx(t, txid, lambda o: o["additionalRegisters"]), block=t["blockId"])
    return ask(f"{base}/blockchain/transaction/byId/{txid}", parse)


def unequal(ours, theirs, where=""):
    """One line for each field in which the table and the chain differ."""
    text = lambda d, k: json.dumps(d[k], sort_keys=True) if k in d else "nothing"
    return [f"{where}{shown(k)}: the table has {shown(text(ours, k), 300)}, the chain has {shown(text(theirs, k), 300)}"
            for k in sorted({*ours, *theirs}) if text(ours, k) != text(theirs, k)]


def compare_box(row, box, contracts):
    """What differs between a row and the box, without the time of the row and the spend."""
    contract = contracts["by_key"].get(row["contract"])
    if contract is None:
        return [f"contract {shown(row['contract'])} is not in contracts.json"]
    if box["tree"] != contract["trigger_tree"]:
        other = contracts["trigger"].get(box["tree"])
        return [f"contract: the table has {row['contract']}, the box has " + (f"the script of {other['key']}" if other else "a script that is no trigger script")]
    why = scan.why_not(box, contract)
    if why:
        return [f"the box is no trigger of the bridge: it {why}" if why.startswith("holds") else f"the box is no trigger of the bridge: {why}"]
    try:
        found = scan.read_trigger(box, contract)
    except BadReply as e:
        return [f"the box cannot be read as a trigger: {shown(e, 200)}"]
    less = lambda d: {k: v for k, v in d.items() if k not in ("time", "spent")}
    return unequal(less(row), less(found))


def compare_spend(base, row, box, scanned_to):
    """(what differs, the later spend or None): only by which transaction."""
    ours, theirs = row["spent"] and row["spent"]["tx"], box["spent"]
    if ours == theirs:
        return [], None
    if theirs is None:
        return [f"spend: the table has it spent by {ours}, this source has it unspent"], None
    if ours is None:
        tx = read_tx(base, theirs)
        if tx and tx["height"] > scanned_to and any(i["id"] == row["box"] for i in tx["inputs"]):
            return [], (tx["height"], theirs)
        return [f"spend: the table has it unspent at height {scanned_to}, this source has it spent by {theirs}"
                + (f" at height {tx['height']}" if tx else ", a transaction it does not have")], None
    return [f"spend: the table has it spent by {ours}, this source by {theirs}"], None


def compare_made(base, row, contracts):
    """(what differs, the transaction): the one that made the box."""
    tx = read_tx(base, row["tx"])
    if tx is None:
        return [f"made: transaction {row['tx']} was not found"], None
    box = next((o for o in tx["outputs"] if o["id"] == row["box"]), None)
    if box is None:
        return [f"made: transaction {row['tx']} does not make this box"], tx
    return compare_box(row, dict(box, tx=tx["id"], height=tx["height"]), contracts) + unequal({"time": row["time"]}, {"time": tx["time"]}), tx


def read_spend(base, row, contracts):
    """What a node shows of the spend the row names: {"why": what is wrong with it} or {"spent": as in a row, "block"}."""
    tx = read_tx(base, row["spent"]["tx"])
    if tx is None:
        return {"why": f"spend: transaction {row['spent']['tx']} was not found"}
    if not any(i["id"] == row["box"] for i in tx["inputs"]):
        return {"why": f"spend: transaction {tx['id']} does not spend this box"}
    return {"spent": scan.describe_spend(row, contracts["by_key"][row["contract"]], tx, contracts["lock_address"]), "block": tx["block"]}


def root_of(proof):
    """The root that a node's proof for a transaction leads to. 0: the hash so far stands on the left, 1: on the right."""
    h = raw_hash(b"\0" + bytes.fromhex(proof["leafData"]))
    for other, side in proof["levels"]:
        other = scan._hex(other)
        need(side in (0, 1) and len(other) in (0, 32), "malformed proof")
        h = raw_hash(b"\1" + (h + other if side == 0 else other + h))
    return h.hex()


def prove(sources, base, txid, at, when, block):
    """Raises unless `base` shows that the transaction is in the block that two nodes have at height `at`. A proof that fails says nothing
    about the row."""
    header, _ = sources.agree(lambda b: scan.read_headers(b, at, at)[0], f"block at height {at}")
    need((block, when) == (header["id"], header["time"]), f"{base}: the block or time given for transaction {txid} is not that of the block at height {at}")

    def parse(p):
        need(p["leafData"] == txid, "a proof for another transaction")
        need(root_of(p) == header["root"], f"the proof this node gave for transaction {txid} does not lead to the root of the block at height {at}")
    fetch(f"{base}/blocks/{header['id']}/proofFor/{txid}", parse)


# ---------------------------------------------------------------- the sources

class Sources:
    """The nodes that are asked. `need`: how many must confirm a row."""

    def __init__(self, bases, wanted, dropped=()):
        self.bases, self.wanted, self.dropped, self.failed = list(bases), wanted, list(dropped), collections.Counter()

    def each(self, read):
        """[(node, read(node))] of the first `wanted` nodes that answer, and the errors of the others."""
        got, errors = [], []
        for base in list(self.bases):
            if len(got) == self.wanted:
                break
            try:
                got.append((base, read(base)))
                self.failed[base] = 0
            except ReaderError as e:
                errors.append(said(e))
                self.failed[base] += 1
                if self.failed[base] % MOVE_AFTER == 0:
                    self.bases.remove(base)
                    self.bases.append(base)
        return got, errors

    def agree(self, read, what, used=()):
        """(answer, [nodes]): what read(node) gives alike at `wanted` nodes, those not in `used` asked first. Raises if there are not that many."""
        got, error = [], None
        for base in sorted(self.bases, key=lambda b: (self.failed[b] >= MOVE_AFTER, b in used)):
            try:
                got.append((base, read(base)))
                self.failed[base] = 0
            except ReaderError as e:
                self.failed[base] += 1
                error = e
                continue
            same = [b for b, answer in got if answer == got[-1][1]]
            if len(same) == self.wanted:
                return got[-1][1], same
        if len(got) > 1:
            raise BadReply(f"{' and '.join(b for b, _ in got)} do not give the same {what}")
        raise error or SourceError(f"too few nodes for the {what}")

    def one(self, read):
        """read(node) of the first node that answers. Raises the last error."""
        for base in sorted(self.bases, key=lambda b: self.failed[b] >= MOVE_AFTER):
            try:
                got = read(base)
                self.failed[base] = 0
                return got
            except ReaderError as e:
                self.failed[base] += 1
                error = e
        raise error


def open_public(last):
    """The public nodes that keep the index, are on mainnet and have indexed the table's height."""
    good, dropped = [], []
    for base in scan.PUBLIC_NODES:
        _http.NO_REDIRECT_HOSTS.add(urllib.parse.urlsplit(base).hostname)      # one node that hands on to another would make two of them one

        def info(d):
            need(d["network"] == "mainnet", "not a mainnet node")
            return d["isExplorer"] is True
        try:
            if not fetch(f"{base}/info", info):
                dropped.append([base, "it keeps no index of spent boxes"])
                continue
            at = fetch(f"{base}/blockchain/indexedHeight", lambda d: to_int(d["indexedHeight"], "height"))
            need(at >= last, f"its index is at height {at}, behind the table at {last}")
            good.append(base)
        except ReaderError as e:
            dropped.append([base, said(e)])
    if len(good) < 2:
        raise SourceError("fewer than two public nodes can be used: " + "; ".join(f"{b}: {why}" for b, why in dropped))
    return Sources(good, 2, dropped)


def open_own(url, last):
    base = flows.node_address(url)
    _http.SLOW_HOSTS[urllib.parse.urlsplit(base).netloc] = flows.NODE_GAP
    at = flows.check_node(base)["indexed_height"]
    need(at >= last, f"the node's index is at height {at}, behind the table at {last}")
    return Sources([base], 1)


# ---------------------------------------------------------------- the check

def check_row(row, sources, mode, contracts, scanned_to):
    """{"differs": [text], "errors": [text], "later": [(node, height, transaction)] of a spend after the table's height, "sources": [node],
    "replies": [(node, box)]}"""
    def one(base):
        box = read_box(base, row["box"])
        if box is None:
            return None, ["NOT ON CHAIN: this source has no such box in the main chain"], None
        differs, later = compare_spend(base, row, box, scanned_to)
        return box["raw"], compare_box(row, box, contracts) + differs, later

    def made(base):
        differs, tx = compare_made(base, row, contracts)
        if mode == "proof" and not differs:
            prove(sources, base, tx["id"], tx["height"], tx["time"], tx["block"])
        return [f"{base}: {d}" for d in differs]
    got, errors = sources.each(one)
    result = {"differs": [f"{base}: {d}" for base, (_, differs, _) in got for d in differs], "sources": [base for base, _ in got],
              "errors": errors if len(got) < sources.wanted else [], "later": [(base, *x[2]) for base, x in got if x[2]],
              "replies": [(base, x[0]) for base, x in got]}
    if result["differs"] or result["errors"]:
        return result
    try:
        if mode != "boxes":
            result["differs"] = sources.one(made)
        if row["spent"] and not result["differs"]:
            txid = row["spent"]["tx"]
            found, nodes = sources.agree(lambda b: read_spend(b, row, contracts), f"account of transaction {txid}", result["sources"])
            differs = [found["why"]] if "why" in found else unequal(row["spent"], found["spent"], "spent.")
            result["differs"] = [f"{' and '.join(nodes)}: {d}" for d in differs]
            if mode == "proof" and not differs:
                sources.one(lambda b: prove(sources, b, txid, found["spent"]["height"], found["spent"]["time"], found["block"]))
    except ReaderError as e:
        result["errors"] = [said(e)]
    return result


def check_blocks(meta, sources):
    """(what differs, what could not be read, what fits) about the block ids in meta.json."""
    ids = meta.get("block_ids")
    if not ids:
        return [], ["meta.json names no blocks, so nothing shows that the table was read to the height it gives"], None
    try:
        low, top = ids[0][0], ids[-1][0]
        fits = [h for h, _ in ids] == list(range(low, top + 1)) and [top, ids[-1][1]] == [meta["scanned_to"], meta["scanned_to_id"]]
    except (KeyError, TypeError, IndexError):
        fits = False
    if not fits:
        return ["meta.json: the saved blocks do not follow each other up to the height of the table"], [], None
    try:
        headers, nodes = sources.agree(lambda base: scan.read_headers(base, low, top), f"blocks {low} to {top}")
    except ReaderError as e:
        return [], [said(e)], None
    who, bad = " and ".join(nodes), [h["height"] for h, (_, k) in zip(headers, ids) if h["id"] != k]
    if bad:
        return [f"{who}: {len(bad)} of the {len(ids)} saved blocks are not in the main chain, the lowest at height {bad[0]}"], [], None
    if headers[-1]["time"] != meta.get("scanned_to_time"):
        return [f"{who}: the block at height {top} has the time {headers[-1]['time']}, meta.json has {shown(meta.get('scanned_to_time'))}"], [], None
    return [], [], f"the {len(ids)} saved blocks, {low} to {top}, and the time of the last one are the same at {who}"


# ---------------------------------------------------------------- progress

def mark(row, contracts, scanned_to):
    """Stands for what was confirmed. An unspent row is confirmed only for the height the table was read to."""
    facts = [CHECK, row, contracts["by_key"].get(row["contract"]), None if row["spent"] else scanned_to]
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()


class Progress:
    """The confirmed rows of a run that is not finished, one line each. One run at a time for each mode. `lost`: why it could not be
    saved, or None. That does not stop the run."""

    def __init__(self, mode, fresh):
        PROGRESS.mkdir(parents=True, exist_ok=True)
        self.path = PROGRESS / f"{mode}.jsonl"
        self.lock = open(PROGRESS / f"{mode}.lock", "a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise BadReply("another run of this check is at work: try again later") from None
        self.done, self.lost = {}, None
        for line in self.path.read_bytes().splitlines() if self.path.exists() and not fresh else ():
            try:
                x = json.loads(line)
                self.done[x["mark"]] = {"mark": x["mark"], "at": int(x["at"]), "sources": [str(b) for b in x["sources"]]}
            except (ValueError, KeyError, TypeError):
                pass        # cut off while writing: that row is read again
        self.rewrite()

    def rewrite(self):
        new = self.path.with_suffix(".new")
        new.write_text("".join(json.dumps(x) + "\n" for x in self.done.values()))
        new.replace(self.path)

    def add(self, key, sources):
        self.done[key] = {"mark": key, "at": int(now()), "sources": sources}
        with open(self.path, "a") as f:
            f.write(json.dumps(self.done[key]) + "\n")

    def close(self, finished):
        """`finished`: the marks a finished run no longer needs."""
        for key in finished:
            self.done.pop(key, None)
        try:
            self.rewrite()
            self.lost = None        # the whole file was written now
        except OSError as e:
            self.lost = e.strerror or type(e).__name__
        self.lock.close()


# ---------------------------------------------------------------- run and report

LEVELS = {
    "boxes": "Level 1 of 3. Two public nodes were asked for each box by its id. The box id was computed again from the contents they gave, so the "
             "contents are those of the id. That the box is on chain, its height and which transaction spent it are the word of these two nodes. "
             "That transaction was read from two nodes too and hashed again. Both had to show the same spend, and all that the row says of it was compared. "
             "The payment, what the recipient got, the kind, the height and the time of the spend rest on how these two nodes split and labelled the "
             "transaction: its hash does not bind that. Not compared: the time of a row.",
    "proof": "Level 2 of 3. As level 1, and the transactions that made and spent each box were followed through the hash tree of "
             "their block to its header. Every field of the row was compared. That these blocks are on the main chain is the word of "
             "two nodes: the work spent on them was not checked. That a box is unspent is the word of two nodes too. The payment, what the recipient got and "
             "the kind of a spend rest on how two nodes split and labelled the transaction: its hash does not bind that. "
             "A spend after the table was read was not followed to its block.",
    "node": "Level 3 of 3. The node on this machine was asked for each box and for the transactions that made and spent it, and every field of the row "
            "was compared. It rests on that node, which has checked the chain itself, and on no other party."}


def tie_out(args, log=lambda s: print(s, file=sys.stderr, flush=True)):
    """(lines of the report, exit code)"""
    rows, meta, contracts, table_sha, contracts_sha = load(FOLDER)
    last = meta["scanned_to"]
    twice = [k for k, n in collections.Counter(r["box"] for r in rows).items() if n > 1]
    chosen = rows if args.since is None else [r for r in rows if r["spent"] is None or top_of(r) >= args.since]
    within = len(chosen)
    seed = args.seed if args.seed is not None else secrets.randbelow(10 ** 9)
    if args.sample is not None and args.sample < within:
        chosen = random.Random(seed).sample(chosen, args.sample)
    mode = "node" if args.node else "proof" if args.proof else "boxes"
    start, by = now(), collections.Counter()
    differing, unread, reasons, later, new, old, stopped = [], [], collections.Counter(), [], 0, [], None
    with Counter() as used:
        progress = Progress(mode, args.fresh)
        finished = ()
        try:
            sources = open_own(args.node, last) if args.node else open_public(last)
            block_differs, block_errors, block_fits = check_blocks(meta, sources)
            streak, asked, clock = 0, 0, time.monotonic()
            for n, row in enumerate(chosen):
                key = mark(row, contracts, last)
                if key in progress.done:
                    old.append(progress.done[key]["at"])
                    by[" and ".join(sorted(progress.done[key]["sources"]))] += 1
                    continue
                if stopped:
                    unread.append(row["box"])
                    continue
                try:
                    got = check_row(row, sources, mode, contracts, last)
                except (ReaderError, OSError, ValueError, KeyError, TypeError) as e:       # what was found so far is still reported
                    got = {"differs": [], "errors": [said(e)]}
                except KeyboardInterrupt:
                    stopped = "the run was interrupted"
                    unread.append(row["box"])
                    continue
                asked += 1
                streak = streak + 1 if got["errors"] else 0
                if got["differs"]:
                    differing.append((row, got))
                elif got["errors"]:
                    unread.append(row["box"])
                    reasons.update(got["errors"])
                    if streak == STOP_AFTER:
                        stopped = f"{STOP_AFTER} rows in a row could not be read"
                else:
                    if got["later"]:
                        later.append((row["box"], got))
                    else:
                        new += 1
                        by[" and ".join(sorted(got["sources"]))] += 1
                        try:
                            progress.add(key, got["sources"])
                        except OSError as e:
                            progress.lost = e.strerror or type(e).__name__
                if asked % 100 == 0:
                    log(f"{n + 1} of {len(chosen)} rows, {len(differing)} differ, {len(unread)} not read, {(time.monotonic() - clock) / asked:.2f} s a row")
            if not unread:
                finished = [mark(r, contracts, last) for r in chosen]
        finally:
            progress.close(finished)
    end = now()

    confirmed = new + len(old)
    code = 2 if differing or block_differs or twice else 3 if unread or block_errors or not confirmed else 0
    head = "THE TABLE AND THE CHAIN DIFFER" if code == 2 else "NOTHING WAS CHECKED" if not chosen else "NOTHING WAS CONFIRMED" if not confirmed else \
        "NOT ALL COULD BE READ" if code else f"{confirmed} OF {len(chosen)} ROWS LOOKED UP ARE CONFIRMED" if later else \
        f"ALL {len(chosen)} ROWS LOOKED UP ARE CONFIRMED"
    head += f", {len(later)} SPENT SINCE THE TABLE WAS READ" if later else ""
    above = sum(top_of(r) > last for r in rows)
    out = [f"CHECK OF THE SEED, state/ergo-scan/triggers.jsonl: {head}",
           f"run {scan.stamp(start)} to {scan.stamp(end)}, {end - start:.0f} seconds",
           f"table: {len(rows)} rows, {sum(r['spent'] is None for r in rows)} unspent, read to height {last} (counted in the file)",
           f"  rows made or spent above that height: {above}" + (". An update can leave a few. Many mean that the height is not the true one" if above else ""),
           f"  sha256 of triggers.jsonl {table_sha}", f"  sha256 of contracts.json  {contracts_sha}", ""]
    if args.since is not None:
        out.append(f"rows made or spent at height {args.since} or above, or unspent: {within}")
    if len(chosen) < within:
        out.append(f"SAMPLE ONLY: {len(chosen)} random rows of {within}, seed {seed}. If one single row of these {within} were false, a sample of this size "
                   f"would find it {len(chosen)} times in {within} (calculated)")
    if not chosen:
        out.append("no row was chosen: the table is empty, or no row lies that high")
    if len(chosen) < len(rows):
        out.append(f"NOT CHECKED: {len(rows) - len(chosen)} rows of the table that were not chosen")
    out += [f"confirmed: {confirmed} of {len(chosen)}" + (f", {len(old)} of them by an earlier run that did not finish, {scan.stamp(min(old))} to "
                                                          f"{scan.stamp(max(old))} (.cache/seed/{mode}.jsonl)" if old else ""),
            *(f"  {n} by {who}" for who, n in by.most_common()),
            f"spent since the table was read, not counted as confirmed: {len(later)}",
            f"differ or not on chain: {len(differing)}", f"NOT READ: {len(unread)}" + (f", {stopped}" if stopped else "")]
    out += [f"  {n} times: {why}" for why, n in reasons.most_common(10)]
    out += [f"TWICE IN THE TABLE: box {k}" for k in twice]
    for k, got in later:
        for at, tx in dict.fromkeys(x[1:] for x in got["later"]):
            who = [x[0] for x in got["later"] if x[1:] == (at, tx)]
            others = [b for b in got["sources"] if b not in [x[0] for x in got["later"]]]
            out.append(f"  spent after the table was read: box {k}, at height {at} by {tx}, says {' and '.join(who)}"
                       + (f"; {' and '.join(others)} has it unspent" if others else ""))
    if progress.lost:
        out.append(f"PROGRESS NOT SAVED: {shown(progress.lost)}. A later run asks for these rows again")
    for row, got in differing[:FULL_ROWS]:
        out += ["", f"DIFFERS: box {row['box']}, event {shown(row.get('event'))}", *(f"  {d}" for d in got["differs"]), f"  the row: {shown(json.dumps(row), 6000)}"]
        out += [f"  the reply of {base}: {shown(json.dumps(raw, default=str), 12000) if raw else 'not found'}" for base, raw in got["replies"]]
    out += [f"DIFFERS: box {row['box']}: {got['differs'][0]}" for row, got in differing[FULL_ROWS:]]
    out += ["", "blocks named in meta.json: " + (block_fits or "see below")]
    out += [f"DIFFERS: {d}" for d in block_differs] + [f"NOT READ: {e}" for e in block_errors]
    out += ["", "What this shows. " + (LEVELS[mode] if chosen else "Nothing about any row."),
            "What this does not show. A trigger on chain that is missing from the table is not found here: nothing above says that the table is complete. "
            "Building it fresh from an indexed node of your own shows that: python3 -B -m checks.triggers --full --node URL",
            "NOT CHECKED: contracts.json, which came with the table and says which scripts and watcher tokens are the bridge's (compare it with the release files "
            "of rosen-bridge/contract); commitments.jsonl and rejected.jsonl, only that they belong to meta.json; deposit-alarms.json, the saved deposit alarms, from which an entry can be missing; in meta.json "
            "unknown_contracts, lists_only, newest, chain_height, the counts, totals, times and sources",
            "", "sources, in the order they were asked at the end: " + ", ".join(sources.bases)]
    out += [f"not used: {base}: {why}" for base, why in sources.dropped]
    out += ["requests of this run: " + ", ".join(f"{h} {n}" for h, n in sorted(used.hosts.items())), f"exit {code}"]
    return out, code


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m checks.seed", description="Look up every trigger box of the saved table on chain. Reads only.")
    ap.add_argument("--node", metavar="URL", help="ask this machine's indexed Ergo node instead of two public ones")
    ap.add_argument("--proof", action="store_true", help="also tie each row to its block; slow, use it with --sample")
    ap.add_argument("--sample", type=int, metavar="N", help="only N random rows")
    ap.add_argument("--seed", type=int, metavar="S", help="the seed of an earlier sample, to choose the same rows")
    ap.add_argument("--since", type=int, metavar="HEIGHT", help="only rows made or spent at this height or above, and the unspent ones")
    ap.add_argument("--fresh", action="store_true", help="do not go on from an interrupted run")
    args = ap.parse_args(argv)
    if args.node and args.proof:
        ap.error("--proof is for public nodes: your own node has checked the blocks itself")
    if args.sample is not None and args.sample < 1:
        ap.error("--sample needs a number above 0")
    if args.seed is not None and args.sample is None:
        ap.error("--seed goes with --sample")
    if args.node:
        try:
            flows.node_address(args.node)
        except ValueError as e:
            ap.error(str(e))
    try:
        lines, code = tie_out(args)
    except (ReaderError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"NOT READ: {said(e)}\nNothing was checked. exit 3")
        return 3
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
