"""Every event trigger and every watcher commitment of the bridge, read from the Ergo chain. Not from the Rosen API.

How a transfer shows on Ergo (contract source: rosen-bridge/contract, EventTrigger.es, Commitment.es, Permit.es):
  * each watcher that sees a deposit makes a COMMITMENT box: its watcher id, the event id, a digest of the event data;
  * when enough agree, one of them spends those boxes into one TRIGGER box, which holds the event data in the open;
  * the guards pay, and spend the trigger in the reward transaction; a trigger nobody pays can be slashed as a fraud.

Which contracts are the bridge's own. Every trigger contract has the script hash of the bridge's Ergo lock wallet built in, and
every commitment contract the script hash of its trigger contract. `load_contracts` checks both for each address of
state/ergo-scan/contracts.json. The scan asks for every box with the same contract TEMPLATE (the script without its constants),
so a new trigger contract that names the lock wallet is found without being told (`unknown_contracts`). A contract with a new
template is not found this way.

Which boxes count. Anyone can make a box at a trigger address, with any registers. A box is a trigger only if its first token is
the watcher token (RWT) of that contract. Those tokens can leave a watcher permit only into a commitment, and a commitment only
into a trigger that has enough of them, or back. A box without the token is listed as rejected. A box WITH the token whose
registers cannot be read is listed as unreadable, never dropped.

Registers, from the contract source, the same order as rosen-bridge/scanner eventTriggerExtractor.ts (f69dba92cc), confirmed on
real boxes:
  trigger     R4 watcher ids (generation 1: the list; later: blake2b256 of them)   R5 event data   R6 permit script hash
              R7 number of watcher ids (from generation 2)
  R5          source tx id, from chain, to chain, from address, to address, amount, bridge fee, network fee, source token,
              target token, source block id, source height. Text is UTF-8, numbers are 8 bytes, big-endian
  commitment  R4 watcher id   R5 event id   R6 digest of event data and watcher id   R7 permit script hash
              (generation 1 wraps R4 and R5 in a list of one)
  event id    blake2b256 of the source transaction id as text (the contract computes the same)

Tables, in state/ergo-scan/, public chain facts only:
  triggers.jsonl     one line per trigger box. `contract` is GENERATION:CHAIN, its address is in contracts.json
  commitments.jsonl  first line: the list of watcher ids. Then one line per event id with the positions in that list of the
                     commitments that were `merged` (spent into the trigger), `rewarded` (spent by the reward transaction) and
                     `returned` (the spending transaction was opened: its first output is a watcher permit, and it made no
                     trigger). `boxes` holds in full [watcher, box id, height, spending transaction or null] what is unspent,
                     recent, of an event that has no trigger, or spent in a way that is none of the three. `contract` is that of
                     one of them: an event can have commitments at two generations. The ids of merged and rewarded boxes are the inputs of the transactions in triggers.jsonl
  rejected.jsonl     boxes at these addresses that do not count, with the reason
  meta.json          `scanned_to`, the height read to; `scanned_to_id` and `scanned_to_time`, the id and the unix seconds of the block
                     there; `block_ids`, height and id of that block and the REREAD before it; `lists_only`, the first and last of the
                     heights that no node ever showed (see "Block reads"), until a full read; `chain_height`, the height of the
                     newest block known to have enough confirmations, from the public nodes, or from the explorer if it is more than
                     TIP_LAG blocks ahead of them; `newest`, per trigger template the creation height of the newest box
                     seen; `unknown_contracts`, per address of a script that names the lock wallet and is not in contracts.json, the
                     box ids seen there, each with its height (null for the one id that a table from before the ids were kept had:
                     that one stays until a full read); times, source, counts, the SHA-256 of the three tables, and that of the
                     contracts.json the whole history was read with. A table is not loaded with another contracts.json: the history of a contract added
                     later was never read
A table is saved whole or not at all: new files are written beside the old ones, meta.json.new last, then all are renamed. A
broken rename is finished by the next load. A read that fails half-way saves nothing. `lock` keeps two runs apart.

Top-up. It asks again for everything above a height, or from the newest box seen if that is lower, so boxes of blocks that were
replaced go and the new ones come in. From the local node, and for a table without `block_ids`, that height is REREAD blocks below the
last one. An explorer run of a table with `block_ids` first reads the headers from the public nodes: the height is that of the newest
saved block that still stands, and the last height if no headers can be read. What the table holds up to there, triggers and their
spends, is not asked for again: no answer of the explorer takes it away. If the explorer has a spend in a block up to there that the
table does not have, a commitment stays open, and for a trigger the run is refused, as for the blocks read now. REREAD is 30, about an hour: three times the 10
confirmations asked of the local node, and it costs no extra request, because one page holds more than that. Only a full read repairs a
replacement deeper than 30 blocks. The return of a commitment that is undone by a replacement stays marked as spent; no check rests on it.
A box of the table goes only when it was asked for by its id and is not in the main chain. A list that is empty, or that is more than a
page shorter than the last time, is refused, and nothing is changed. So is a list that lacks a box it should hold, but only if no block
could be read: else the box is taken as the answer to its id says, and the blocks decide on its spend.

Sources. The public explorer (default) lists oldest first, the local node newest first. Offset paging can repeat boxes and so
skip others: explorer pages must overlap, and what the node lists is counted against its total. From the node only blocks with 10
confirmations are taken, and its index says how far it has read. The explorer does not say how far its box lists go: a list that
ends early and a bridge at rest look the same. So after the lists an explorer run reads every block above `scanned_to`, one by one,
from public nodes (class Blocks), and `scanned_to` moves only to the last block read. Every public node is asked for its height. One
behind the table, or more than FAR_BEHIND blocks behind the others, is not used. The others are tried in pairs, in their order, until two
give valid headers and the same block at the top. The report names each node that was not used, and why.
The explorer also lists boxes of replaced blocks, marked mainChain false, and sometimes a box that is in the main chain only with
that mark (28 of 34 such rows of one template on 2026-12-25). So each box with the mark is asked for by its id, which gives the
main chain's answer. Its total is no check: two replies of one minute said 6,281 and 6,283.
The explorer sorts by the CREATION height a transaction writes into its boxes, which can be lower than the height of its block.
On 2026-12-25 the largest gap of all 7,742 boxes of the trigger templates was 42 blocks. So an explorer top-up starts LATE blocks
lower, and compares the list of unspent trigger boxes with the table: an unspent trigger with any creation height is found. Every
trigger on a page that was read is taken, whatever its height. And each transaction that spent a commitment and is no known trigger
or reward transaction is opened: a trigger it made is added.
The explorer cannot list commitments: it did not answer for the end of the largest list (HTTP 503 after 30 seconds, four times out
of four on 2026-12-25), and its lists by address are in no order. So the whole history is read from a node, and an explorer
top-up takes commitments from two places: the unspent ones of the newest generation of each chain, and the inputs of the trigger
and reward transactions it reads anyway. What these lists miss (a commitment made and returned between two top-ups, one at an older
contract, a trigger with an old creation height that is already spent) is found in the blocks. In heights that only an explorer
run from before the block reads covered, it stays missed. Triggers are read for every generation.

Block reads. What one block shows:
  * the block is the one of that height in the main chain: its id is the hash of its header, the header names the block before it as
    parent, down to a block whose id is saved in `block_ids`, and a second node has the same id at the top of the piece read;
  * the transactions are all of them: the root in the header is computed again from their ids and their proofs, each transaction id
    from its contents, each box id from the box. So a node cannot leave out a transaction, or change the bytes it was hashed from.
    The ids do NOT bind how these bytes are split into fields: scripts and registers are hashed without their length, so a node can
    give a transaction with other fields and the same id, and a bridge script can stand in a register there. The keys of a context
    extension and the names of the registers are not bound either, and the box ids follow from the fields as the node gives them;
  * so what the scan looks for is counted in the bytes: each trigger script and each commitment script must be there as often as outputs
    have it as their script, the lock wallet's script hash as often as the scripts of the outputs hold it, and the id of each box whose
    spend is looked for as often as it is an input. A reply where one of them is there more often counts only if a second node gives the
    same ids, inputs and scripts: a stranger can write such bytes into a register. In 37,553 transactions of 3,289 real blocks no
    count differed (2026-12-25). Two nodes that give the same false reply are not noticed. The tokens, the registers and the value
    of a box are not taken from the block at all, but from the explorer, for the box id, transaction, script and height the block gives;
  * each output is compared with the trigger scripts, the commitment scripts and the lock wallet's script hash, and each input with
    the boxes of the table. A bridge box or a spend that the lists did not show is asked for at the explorer by its id and taken
    into the table by the same code as a listed one. If the explorer does not have it, or has it otherwise, or has a box or a
    spend of a trigger that the block of its height does not hold, the run is refused and nothing is changed. The spend of a
    COMMITMENT that its block does not hold does not refuse the run: it is not stored, the box stays open, and the report says so.
    No check rests on it, and a refusal could stop every later run. The spend of a commitment above the last block read is not
    stored either, unless it is by a trigger or reward transaction: the next run asks again.
The work spent on a header is not checked: that the two nodes are on the main chain rests on their agreement.
A table without `block_ids` (from before the block reads) has no block to join. Its first top-up reads from REREAD blocks below its
height, or from the height of the full read from a node if that is lower and less than BLOCK_LIMIT blocks away: all that only the
explorer's lists have covered. If the full read is farther away, the heights between are in no block read: `lists_only` keeps them, and
every report counts them as NOT CHECKED until the whole history is read again. Commitments are then taken from REREAD below its height
on: older ones are held as positions only.
If the block at `scanned_to` was replaced, the blocks are read from the newest saved one that is still in the chain. If none is, the
replacement is deeper than REREAD: the run is refused, and the whole history has to be read again.
At most BLOCK_LIMIT blocks are read in one run, and a node that fails ends the reading: then `scanned_to` is the last block read, the
rest counts as not read (exit 3), and the next run goes on from there.
"""
import collections
import contextlib
import fcntl
import hashlib
import itertools
import json
import os
import pathlib
import re
import time

from . import BadReply, SourceError
from ._http import as_list, fetch, need, to_int

ROOT = pathlib.Path(__file__).resolve().parent.parent
FOLDER = ROOT / "state/ergo-scan"
LOCK_FILE = ROOT / ".cache/ergo-scan/table.lock"     # empty; held by the run that uses the table
API = "https://api.ergoplatform.com/api/v1"
REREAD = 30             # blocks below the last height that every top-up reads again
NODE_CONFIRMATIONS = 10
EXPLORER_PAGE = 100
LATE = 100              # blocks a box may be written after its creation height and still be found by an explorer top-up
EXPLORER_OVERLAP = 10   # boxes each explorer page shares with the one before it: the proof that no box lies between them
NODE_PAGE = 1000
TABLES = ("triggers.jsonl", "commitments.jsonl", "rejected.jsonl")
QUIET = 0               # blocks between the last one read and `chain_height` that still pass as read: none, each block is read
# Public Ergo nodes that answer without a key. Each gives itself another name, which is all that is known of who runs them. Measured on
# 2026-12-25: 40 blocks at one request a second, no refusal from any of the four, 0.3 to 1.2 s a reply. The last one stands under the
# same domain as the explorer, so it may be run by the same people: it comes after the others. Only https: a reply over plain http can
# be changed or redirected on its way. Redirects between hosts are not checked: a node that redirects to another one of the list would
# make two of them one.
PUBLIC_NODES = ("https://node.ergo.watch", "https://node.ergopool.io", "https://ergo1.oette.info", "https://node-p2p.ergoplatform.com")
FAR_BEHIND = 10         # blocks a public node may be behind the others and still be used
TIP_LAG = 5             # blocks the public nodes may be behind the explorer before the blocks between count as not read
BLOCK_CONFIRMATIONS = NODE_CONFIRMATIONS    # the same as from the local node, so both kinds of run end at the same height
BLOCK_LIMIT = 720       # blocks one run reads, about a day of them. On 2026-12-25 that many took 13 min 52 s and 178 MB
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX = re.compile(r"([0-9a-f]{2})*")
now = time.time


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def blake(data):
    return hashlib.blake2b(data, digest_size=32).hexdigest()


# ---------------------------------------------------------------- addresses, scripts, registers

def tree_of(address):
    """The script bytes of a pay-to-script address, checksum checked."""
    n = 0
    for c in address:
        need(c in ALPHABET, "address: not base58")
        n = n * 58 + ALPHABET.index(c)
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    need(len(raw) > 5 and hashlib.blake2b(raw[:-4], digest_size=32).digest()[:4] == raw[-4:], "address: bad checksum")
    need(raw[0] == 3, "address: not a mainnet pay-to-script address")
    return raw[1:-4]


def _vlq(b, i):
    n = shift = 0
    while True:
        need(i < len(b) and shift < 64, "cut short")
        n |= (b[i] & 127) << shift
        shift += 7
        i += 1
        if b[i - 1] < 128:
            return n, i


def _bytes(b, i):
    n, i = _vlq(b, i)
    need(i + n <= len(b), "cut short")
    return b[i:i + n], i + n


def split_tree(tree):
    """(constants, template) of a script with its constants in front. Byte strings come as hex, numbers as int."""
    need(tree[:1] == b"\x10", "script without separate constants")
    count, i = _vlq(tree, 1)
    constants = []
    for _ in range(count):
        need(i < len(tree), "cut short")
        kind, i = tree[i], i + 1
        if kind in (1, 2):
            need(i < len(tree), "cut short")
            value, i = tree[i], i + 1
        elif kind in (4, 5):
            value, i = _vlq(tree, i)
            value = (value >> 1) ^ -(value & 1)
        else:
            need(kind == 0x0E, f"constant of type {kind}")
            value, i = _bytes(tree, i)
            value = value.hex()
        constants.append(value)
    return constants, tree[i:]


def register(text):
    """A register: bytes, a list of bytes, or an int. Any other type, and any byte too many or too few, raises."""
    need(isinstance(text, str) and re.fullmatch(r"([0-9a-f]{2})+", text), "not hex")
    b = bytes.fromhex(text)
    if b[0] == 0x0E:
        value, i = _bytes(b, 1)
    elif b[0] == 0x1A:
        count, i = _vlq(b, 1)
        need(count <= len(b), "cut short")
        value = []
        for _ in range(count):
            part, i = _bytes(b, i)
            value.append(part)
    elif b[0] == 0x04:
        value, i = _vlq(b, 1)
        value = (value >> 1) ^ -(value & 1)
    else:
        raise BadReply(f"register of type {b[0]}")
    need(i == len(b), "bytes left over")
    return value


def as_text(b):
    """Bytes a stranger may have written, as text; what is not UTF-8 is shown as hex and marked."""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return "hex:" + b.hex()


def event_id(source_tx):
    return blake(source_tx.encode())


# ---------------------------------------------------------------- contracts

def load_contracts(folder=None):
    """contracts.json, checked, with what the scan needs added: scripts, hashes, templates."""
    raw = (pathlib.Path(folder or FOLDER) / "contracts.json").read_bytes()
    doc = json.loads(raw)
    lock = blake(tree_of(doc["lock_address"]))
    found, templates = {}, collections.defaultdict(set)
    for c in doc["contracts"]:
        key = f"{c['generation']}:{c['chain']}"
        trigger, commitment = tree_of(c["trigger"]), tree_of(c["commitment"])
        (consts, t_template), (c_consts, c_template) = split_tree(trigger), split_tree(commitment)
        need(consts[-1] == lock, f"contract {key}: the trigger script does not name the lock wallet")
        need(blake(trigger) in c_consts, f"contract {key}: the commitment script does not name the trigger script")
        need(HEX64.fullmatch(c["rwt"]) and HEX64.fullmatch(c["permit_hash"]) and key not in found, f"contract {key}: malformed")
        hashes = [x for x in consts if isinstance(x, str)]
        found[key] = dict(c, key=key, fraud_hash=hashes[0], trigger_tree=trigger.hex(), commitment_tree=commitment.hex())
        templates["trigger"].add(t_template)
        templates["commitment"].add(c_template)
    return {"doc": doc, "sha256": hashlib.sha256(raw).hexdigest(), "by_key": found, "lock_address": doc["lock_address"], "lock_hash": lock,
            "trigger": {c["trigger_tree"]: c for c in found.values()}, "commitment": {c["commitment_tree"]: c for c in found.values()},
            "templates": {kind: sorted(ts) for kind, ts in templates.items()}}


# ---------------------------------------------------------------- one box

def read_trigger(box, contract):
    """A trigger box -> its row. Raises BadReply when a register cannot be read."""
    regs = box["regs"]
    ids, data, permit = register(regs.get("R4")), register(regs.get("R5")), register(regs.get("R6"))
    need(isinstance(data, list) and len(data) == 12, "R5: not the 12 parts of an event")
    need(all(len(data[i]) == 8 for i in (5, 6, 7, 11)), "R5: a number is not 8 bytes")
    need(isinstance(permit, bytes) and permit.hex() == contract["permit_hash"], "R6: not this contract's permit script")
    if contract["generation"] == 1:
        need(isinstance(ids, list), "R4: not a list")
        watchers = len(ids)
    else:
        watchers = register(regs.get("R7"))
        need(isinstance(ids, bytes) and isinstance(watchers, int), "R4 or R7: wrong type")
    need(watchers > 0, "no watcher ids")
    number = lambda i: str(int.from_bytes(data[i], "big"))
    source = as_text(data[0])
    return {"box": box["id"], "tx": box["tx"], "height": box["height"], "time": None, "contract": contract["key"],
            "event": blake(data[0]), "source_tx": source, "from": as_text(data[1]), "to": as_text(data[2]),
            "from_address": as_text(data[3]), "to_address": as_text(data[4]), "amount": number(5), "bridge_fee": number(6),
            "network_fee": number(7), "source_token": as_text(data[8]), "target_token": as_text(data[9]),
            "source_block": as_text(data[10]), "source_height": int.from_bytes(data[11], "big"), "watchers": watchers, "spent": None}


def read_commitment(box, contract):
    """(watcher id, event id) of a commitment box."""
    regs = box["regs"]
    out = []
    for name in ("R4", "R5"):
        value = register(regs.get(name))
        if contract["generation"] == 1:
            need(isinstance(value, list) and len(value) == 1, f"{name}: not a list of one")
            value = value[0]
        need(isinstance(value, bytes) and len(value) == 32, f"{name}: not 32 bytes")
        out.append(value.hex())
    register(regs.get("R6"))
    return tuple(out)


def why_not(box, contract):
    """Why a box at the address does not count, or None."""
    if not box["tokens"]:
        return "holds no token"
    token, amount = box["tokens"][0]
    if token != contract["rwt"]:
        return "its first token is not this contract's watcher token"
    return None if amount > 0 else "holds none of the watcher token"


def reject(box, contract, kind, why, readable):
    """The row of a box that does not count. readable False: it holds the watcher token and yet cannot be read."""
    return {"box": box["id"], "tx": box["tx"], "height": box["height"], "contract": contract["key"], "kind": kind, "readable": readable, "why": why}


def describe_spend(row, contract, tx, lock_address):
    """How a trigger was spent. Kinds, from EventTrigger.es: `reward` (the first output is a watcher permit and the lock wallet
    signs), `fraud` (the first output is the fraud contract). Anything else is `other`: the contract does not allow it.
    payment: the id the guards wrote in the first output that is not a permit and has bytes in R4, read as
    eventTriggerExtractor.ts does. "" = written empty, which stands for this same transaction. None = nothing written."""
    first = blake(bytes.fromhex(tx["outputs"][0]["tree"]))
    signed = any(i["address"] == lock_address for i in tx["inputs"])
    kind = "fraud" if first == contract["fraud_hash"] else "reward" if first == contract["permit_hash"] and signed else "other"
    payment = None
    for o in tx["outputs"] if kind == "reward" else ():
        if o["tree"] == tx["outputs"][0]["tree"]:
            continue
        try:
            value = register(o["regs"].get("R4"))
        except BadReply:
            continue
        if isinstance(value, bytes):
            text = as_text(value)
            payment = text if not value or re.fullmatch(r"[0-9a-zA-Z\-_.]+", text) else value.hex()
            break
    spent = {"tx": tx["id"], "height": tx["height"], "time": tx["time"], "kind": kind, "payment": payment}
    if row["to"] == "ergo":
        mine = [o for o in tx["outputs"] if o["address"] == row["to_address"]]
        spent["outputs_to_recipient"] = len(mine)
        # what they hold of the target token, in its smallest unit, as text like every amount here
        spent["paid_to_recipient"] = str(sum(o["value"] if row["target_token"] == "erg" else sum(n for k, n in o["tokens"] if k == row["target_token"])
                                             for o in mine))
    return spent


# ---------------------------------------------------------------- sources

def _box(b, height, regs):
    need(HEX64.fullmatch(b["boxId"]) and HEX64.fullmatch(b["transactionId"]), "box without ids")
    spent = b["spentTransactionId"]
    need(spent is None or HEX64.fullmatch(spent), "box: bad spending transaction")
    return {"id": b["boxId"], "tx": b["transactionId"], "height": to_int(height, "height"), "address": b["address"], "tree": b["ergoTree"],
            "tokens": [(a["tokenId"], to_int(a["amount"], "token amount")) for a in as_list(b["assets"], "assets")], "regs": regs, "spent": spent}


def _tx(t, txid, regs, made=None):
    need(t["id"] == txid, "another transaction")
    need(t["inputs"] and t["outputs"], "transaction without inputs or outputs")
    return {"id": txid, "height": to_int(t["inclusionHeight"], "height"), "time": to_int(t["timestamp"]) // 1000,
            "inputs": [{"id": i["boxId"], "address": i["address"], "box": made and made(i)} for i in t["inputs"]],
            "outputs": [{"id": o["boxId"], "address": o["address"], "tree": o["ergoTree"], "value": to_int(o["value"]), "regs": regs(o),
                         "tokens": [(a["tokenId"], to_int(a["amount"])) for a in o["assets"]]} for o in t["outputs"]]}


class Explorer:
    """api.ergoplatform.com. Boxes come oldest first."""
    name = "explorer"

    @staticmethod
    def _regs(b):
        regs = b["additionalRegisters"]
        need(isinstance(regs, dict), "registers: expected an object")
        return {k: v["serializedValue"] for k, v in regs.items()}

    def _norm(self, b):
        need(isinstance(b["mainChain"], bool), "box: no mainChain flag")
        return dict(_box(b, b["settlementHeight"], self._regs(b)), created=to_int(b["creationHeight"], "creation height"), block=b["blockId"], main=b["mainChain"])

    def tip(self):
        return fetch(f"{API}/networkState", lambda d: to_int(d["height"], "height"))

    def _page(self, code, offset):
        def parse(d):
            total, rows = to_int(d["total"], "total"), [self._norm(b) for b in as_list(d["items"], "items")]
            need(all(a["created"] <= b["created"] for a, b in zip(rows, rows[1:])), "boxes are not in the order of their creation height")
            need(len({(b["id"], b["block"]) for b in rows}) == len(rows), "a page repeats a box")
            need(len(rows) == EXPLORER_PAGE or offset + len(rows) >= total, f"a page of {len(rows)} boxes at offset {offset} of {total}")
            return total, rows
        return fetch(f"{API}/boxes/byErgoTreeTemplateHash/{code}?offset={offset}&limit={EXPLORER_PAGE}", parse)

    def boxes(self, template, low, tip, hint=None):
        """(every box of the pages read, total): all from height `low` on, and what older ones the pages held. `hint` is the total
        of the last read: where to start, and what the list may not fall far short of."""
        code = hashlib.sha256(template).hexdigest()
        offset = 0 if hint is None else max(0, hint - EXPLORER_PAGE // 2)
        total, rows = self._page(code, offset)
        if hint:
            need(total >= hint - EXPLORER_PAGE, f"a box list of {total} boxes, {hint} at the last read")
        start, last_offset, last_rows, found, stale = offset, offset, rows, {}, {}

        def add(rows):
            for b in rows:
                if b["main"]:
                    found[b["id"]] = b
                elif b["height"] >= low:
                    stale[b["id"]] = True
        add(rows)

        def join(rows, others, offset):
            """Each page must share a box with its neighbour: the proof that no box lies between them."""
            need({b["id"] for b in rows} & {b["id"] for b in others}, f"the page at offset {offset} does not join the one beside it")
            add(rows)
        first_rows = rows
        while start and (not first_rows or first_rows[0]["created"] >= low - LATE):     # not yet back to `low`, or the list got shorter
            start = max(0, start - (EXPLORER_PAGE - EXPLORER_OVERLAP))
            total, rows = self._page(code, start)
            if first_rows:
                join(rows, first_rows, start)
            else:
                add(rows)
                last_offset, last_rows = start, rows
            first_rows = rows
        while len(last_rows) == EXPLORER_PAGE:      # a page that is not full is the end of the list
            last_offset += EXPLORER_PAGE - EXPLORER_OVERLAP
            total, rows = self._page(code, last_offset)
            join(rows, last_rows, last_offset)
            last_rows = rows
        for k in stale:
            if k not in found:
                b = self.again(k)
                if b:
                    found[k] = b
        need(found or not hint, f"no box in a list that had {hint} at the last read")
        return list(found.values()), total

    def again(self, box_id):
        """The box as the main chain has it, asked for by its id, or None when the answer is that it is not there."""
        try:
            b = self._one(box_id)
        except SourceError as e:
            if ": HTTP 404" in str(e):
                return None
            raise
        return b if b["main"] else None

    def _unspent(self, path):
        """{id: box} of the unspent boxes of a template or address."""
        seen = {}
        while True:
            def parse(d):
                return to_int(d["total"], "total"), {b["boxId"]: self._norm(b) for b in as_list(d["items"], "items")}
            total, rows = fetch(f"{API}/boxes/unspent/{path}?offset={len(seen)}&limit={EXPLORER_PAGE}", parse)
            before = len(seen)
            seen.update(rows)
            if len(seen) >= total:
                return seen
            need(len(seen) == before + len(rows) and rows, f"unspent list ended with {len(seen)} of {total}")

    def unspent(self, template, known):
        """(ids of the unspent boxes of the template, those of them that are not in `known` as boxes)."""
        seen = self._unspent(f"byErgoTreeTemplateHash/{hashlib.sha256(template).hexdigest()}")
        fresh = [b if b["main"] else self.again(k) for k, b in seen.items() if not known(b)]
        return set(seen), [b for b in fresh if b and b["spent"] is None]

    @staticmethod
    def watched(contracts):
        """The keys of the contracts whose unspent commitments are read: the newest generation of each chain."""
        return {c["chain"]: k for k, c in sorted(contracts["by_key"].items(), key=lambda x: x[1]["generation"])}.values()

    def commitments(self, contracts, low, tip, inputs, slim):
        """(name, rows) of each list: see the top of this file. `inputs`: the boxes the trigger and reward transactions spent."""
        need(low > 0, "the explorer gives only top-ups: read the whole history from a node")
        for k in self.watched(contracts):
            boxes = self._unspent(f"byAddress/{contracts['by_key'][k]['commitment']}")
            boxes = [b if b["main"] else self.again(i) for i, b in boxes.items()]
            yield k, [slim(b) for b in boxes if b and b["spent"] is None]
        yield "inputs of the transactions read", [slim(b) for b in inputs if b["tree"] in contracts["commitment"]]

    @staticmethod
    def should_list(box, low, tip):
        """Whether `boxes` had to give this box of the main chain: it reads back to LATE blocks below `low`, by creation height."""
        return box["created"] >= low - LATE

    def _one(self, box_id):
        def parse(b):
            need(b["boxId"] == box_id, "another box")
            return self._norm(b)
        return fetch(f"{API}/boxes/{box_id}", parse)

    def box(self, box_id):
        b = self._one(box_id)
        need(b["main"], f"box {box_id} of the table is no longer in the main chain: read the history again")
        return b

    def tx(self, txid):
        def made(i):
            return _box(dict(i, transactionId=i["outputTransactionId"], spentTransactionId=txid), i["outputSettledAt"], self._regs(i))
        return fetch(f"{API}/transactions/{txid}", lambda t: _tx(t, txid, self._regs, made))


class Node:
    """An indexed Ergo node on this machine; the caller has checked its address, network and index. Only GET requests.
    Boxes come newest first. Nothing above `tip`, 10 blocks below the newest one, is taken."""
    name = "node"

    def __init__(self, base):
        self.base = base

    @staticmethod
    def _norm(b):
        need(isinstance(b["additionalRegisters"], dict), "registers: expected an object")
        return _box(b, b["inclusionHeight"], b["additionalRegisters"])

    def tip(self):
        return fetch(f"{self.base}/blockchain/indexedHeight", lambda d: to_int(d["indexedHeight"], "height")) - NODE_CONFIRMATIONS

    def boxes(self, template, low, tip, hint=None, slim=lambda box: box):
        """As Explorer.boxes. New blocks push the list down while it is read: boxes repeat then, and none is skipped."""
        found, offset, first_total = {}, 0, None
        while True:
            def parse(d):
                return to_int(d["total"], "total"), [self._norm(b) for b in as_list(d["items"], "items")]
            total, rows = fetch(f"{self.base}/blockchain/box/byTemplateHash/{blake(template)}?offset={offset}&limit={NODE_PAGE}", parse)
            first_total = total if first_total is None else first_total
            need(rows or offset >= total, f"empty page at offset {offset} of {total}")
            found.update((b["id"], slim(b)) for b in rows)
            offset += len(rows)
            if offset >= total:
                need(len(found) >= first_total, f"list ended with {len(found)} of {first_total} boxes")
                break
            if rows[-1]["height"] < low:
                break
        return [b for b in found.values() if b["height"] <= tip], total

    def unspent(self, template, known):
        return None, []     # the caller asks box by box; that is cheap here

    @staticmethod
    def watched(contracts):
        return contracts["by_key"]

    def commitments(self, contracts, low, tip, inputs, slim):
        for template in contracts["templates"]["commitment"]:
            yield blake(template)[:8], [b for b in self.boxes(template, low, tip, slim=slim)[0] if b["height"] >= low]

    def again(self, box_id):
        try:
            return self.box(box_id)
        except SourceError as e:
            if ": HTTP 404" in str(e):
                return None
            raise

    @staticmethod
    def should_list(box, low, tip):
        return True         # it lists by the height of the block

    def box(self, box_id):
        def parse(b):
            need(b["boxId"] == box_id, "another box")
            return self._norm(b)
        return fetch(f"{self.base}/blockchain/box/byId/{box_id}", parse)

    def tx(self, txid):
        return fetch(f"{self.base}/blockchain/transaction/byId/{txid}", lambda t: _tx(t, txid, lambda o: o["additionalRegisters"]))


# ---------------------------------------------------------------- blocks

def _number(n):
    need(isinstance(n, int) and not isinstance(n, bool) and n >= 0, "not a whole number")
    out = b""
    while n > 127:
        out, n = out + bytes([n & 127 | 128]), n >> 7
    return out + bytes([n])


def _hex(text):
    """Hex as a node writes it. Upper case gives the same bytes and another text, and texts are what the scan compares."""
    need(isinstance(text, str) and HEX.fullmatch(text), "not lower-case hex")
    return bytes.fromhex(text)


def header_id(h):
    """The id of a block, from the fields of its header."""
    x, extra, work = _hex, _hex(h["unparsedBytes"]) if h["version"] > 1 else None, h["powSolutions"]
    need(h["version"] > 1, "a block of version 1")      # the last one was made in February 2021
    need(isinstance(h["nBits"], int) and 0 <= h["nBits"] < 2 ** 32, "nBits out of range")
    return blake(bytes([h["version"]]) + x(h["parentId"]) + x(h["adProofsRoot"]) + x(h["transactionsRoot"]) + x(h["stateRoot"])
                 + _number(h["timestamp"]) + x(h["extensionHash"]) + h["nBits"].to_bytes(4, "big") + _number(h["height"]) + x(h["votes"])
                 + bytes([len(extra)]) + extra + x(work["pk"]) + x(work["n"]))


def _box_bytes(o, token):
    """A box as it is hashed; `token` gives the bytes that stand for a token id."""
    regs = o["additionalRegisters"]
    return (_number(o["value"]) + _hex(o["ergoTree"]) + _number(o["creationHeight"]) + bytes([len(o["assets"])])
            + b"".join(token(a["tokenId"]) + _number(a["amount"]) for a in o["assets"])
            + bytes([len(regs)]) + b"".join(_hex(regs[k]) for k in sorted(regs)))


def tx_id(t):
    """(id, the bytes it is the hash of) of a transaction, from its contents. The proofs are not part of it."""
    place = {}
    for o in t["outputs"]:
        for a in o["assets"]:
            place.setdefault(a["tokenId"], _number(len(place)))
    out = _number(len(t["inputs"]))
    for i in t["inputs"]:
        extension = i["spendingProof"]["extension"]
        out += _hex(i["boxId"]) + b"\0" + bytes([len(extension)]) + b"".join(bytes([int(k)]) + _hex(v) for k, v in extension.items())
    out += _number(len(t["dataInputs"])) + b"".join(_hex(d["boxId"]) for d in t["dataInputs"])
    out += _number(len(place)) + b"".join(map(_hex, place)) + _number(len(t["outputs"]))
    out += b"".join(_box_bytes(o, place.get) for o in t["outputs"])
    return blake(out), out


def box_id(o, txid, index):
    return blake(_box_bytes(o, _hex) + _hex(txid) + _number(index))


def transactions_root(transactions):
    """The root a header holds: over the ids of all transactions, then over the hashes of their proofs."""
    raw = lambda data: hashlib.blake2b(data, digest_size=32).digest()
    row = [_hex(t["id"]) for t in transactions]
    row += [raw(b"".join(_hex(i["spendingProof"]["proofBytes"]) for i in t["inputs"]))[1:] for t in transactions]
    row = [raw(b"\0" + leaf) for leaf in row]
    while len(row) > 1:
        row = [raw(b"\1" + b"".join(row[i:i + 2])) for i in range(0, len(row), 2)]
    return row[0].hex()


def not_shown(t, raw, scripts, lock_hash, ids):
    """What the hashed bytes of a transaction hold more often than the reply shows, or None. The bytes have no mark where a script or a
    register ends, so one id fits several replies, and one of them can leave a bridge script or an input out of sight."""
    trees, inputs = [o["ergoTree"] for o in t["outputs"]], [i["boxId"] for i in t["inputs"]]
    if any(raw.count(_hex(x)) != trees.count(x) for x in scripts) or raw.count(_hex(lock_hash)) != sum(_hex(x).count(_hex(lock_hash)) for x in trees):
        return "a script of the bridge"
    for x in ids:
        if raw.count(_hex(x)) != inputs.count(x):
            return f"box {x}"
    return None


def read_headers(base, low, top):
    """[{height, id, parent, time, root}] of the blocks `low` to `top` from one node: each id checked, each block the parent of the next."""
    def parse(d):
        need([h["height"] for h in as_list(d, "headers")] == list(range(low, top + 1)), f"not the headers {low} to {top}")
        for h in d:
            need(header_id(h) == h["id"], f"block {h['height']}: the id is not the hash of its header")
        need(all(b["parentId"] == a["id"] for a, b in zip(d, d[1:])), "headers that do not follow each other")
        return [{"height": h["height"], "id": h["id"], "parent": h["parentId"], "time": h["timestamp"] // 1000, "root": h["transactionsRoot"]} for h in d]
    return fetch(f"{base}/blocks/chainSlice?fromHeight={low - 1}&toHeight={top}", parse)


class Blocks:
    """Blocks of the main chain from public nodes, only GET requests. See "Block reads" at the top."""

    def __init__(self, nodes=PUBLIC_NODES):
        self.nodes, self.dropped = list(nodes), []

    def open(self, last, low, most):
        """(height there is to read to, headers from `low` to there or to `most`, as read_headers), from the first two nodes that agree on
        the block at the top. Every node is asked for its height. The two go to the front of `nodes`, `dropped` says [node, why] of
        those that are not used."""
        def parse(d):
            need(d["network"] == "mainnet", "not a mainnet node")
            return to_int(d["fullHeight"], "height")
        tips, out, differ = {}, {}, []
        for node in self.nodes:
            try:
                tips[node] = fetch(f"{node}/info", parse)
            except (SourceError, BadReply) as e:
                out[node] = str(e)
        reached = sorted(tips.values())[-2:]    # the highest that two nodes have: one node alone could make all others look late
        for node, tip in tips.items():
            if tip < last:
                out[node] = f"it is at height {tip}, behind the table at {last}"
            elif tip < reached[0] - FAR_BEHIND:
                out[node] = f"it is at height {tip}, and others are at {reached[0]}"
        usable = [n for n in tips if n not in out]
        for a, b in itertools.combinations(usable, 2):
            if a in out or b in out:
                continue
            target = max(min(tips[a], tips[b]) - BLOCK_CONFIRMATIONS, last)     # what was read is not taken back for a slower node
            top, asked = min(target, most), a
            try:
                rows, asked = read_headers(a, low, top), b
                other = read_headers(b, top, top)[0]["id"]
            except (SourceError, BadReply) as e:
                out[asked] = str(e)
                continue
            if other != rows[-1]["id"]:
                differ.append((a, b, top))
                continue
            for x, y, at in differ:
                for one, two in ((x, y), (y, x)):
                    if one not in (a, b) and two in (a, b):
                        out.setdefault(one, f"it gives another block at height {at} than {two}")
            self.dropped = [[n, out[n]] for n in self.nodes if n in out]
            self.nodes = [a, b, *(n for n in usable if n not in out and n not in (a, b))]
            return target, rows
        why = [f"{n}: {x}" for n, x in out.items()]
        if differ:
            raise SourceError("; ".join([f"two public nodes give different blocks at height {at}: {x} and {y}" for x, y, at in differ] + why))
        raise SourceError("fewer than two public nodes answer as they should: " + "; ".join(why))

    def transactions(self, header, scripts, lock_hash, ids):
        """(node, [(id, [ids of the boxes it spends], [(box id, script)])]) of one block. A node that fails goes to the end of the list. A
        reply that hides one of `scripts`, `lock_hash` or box `ids` (not_shown) counts only if a second node gives the same: anyone
        can write such bytes into a register, and then the honest replies look like this too."""
        def parse(d):
            need(d["headerId"] == header["id"], "another block")
            rows, hidden = as_list(d["transactions"], "transactions"), None
            watched = {*ids, *(o["boxId"] for t in rows for o in t["outputs"] if o["ergoTree"] in scripts)}     # also what is spent in the same block
            need(rows and transactions_root(rows) == header["root"], f"block {header['height']}: not all of its transactions")
            for t in rows:
                txid, raw = tx_id(t)
                need(txid == t["id"], f"transaction {t['id']} is not what its id says")
                need(all(box_id(o, t["id"], n) == o["boxId"] for n, o in enumerate(t["outputs"])), f"transaction {t['id']}: a box is not what its id says")
                found = not_shown(t, raw, scripts, lock_hash, watched)
                hidden = hidden or found and f"transaction {t['id']} holds {found} in a place where the reply does not show it"
            return [(t["id"], [i["boxId"] for i in t["inputs"]], [(o["boxId"], o["ergoTree"]) for o in t["outputs"]]) for t in rows], hidden
        errors, doubted = [], []
        for _ in range(len(self.nodes)):
            node = self.nodes[0]
            try:
                got, hidden = fetch(f"{node}/blocks/{header['id']}/transactions", parse)
                if not hidden or got in doubted:
                    return node, got
                doubted.append(got)
                errors.append(f"{node}: {hidden}, and no second node gives the same")
            except (SourceError, BadReply) as e:
                errors.append(str(e))
            self.nodes.append(self.nodes.pop(0))
        raise SourceError("; ".join(errors))


def join_blocks(blocks, meta):
    """Before the lists: the headers of the blocks there are to read, joined to the saved ones. -> {"from", "to": the heights read, "target":
    the height there is to read to, "base": what the table holds up to there is not asked for again, "replaced": the first height of
    the replaced blocks or None, "lists_only": the heights that no node ever showed, or None, "headers", "todo": the headers of the
    blocks to read, "rows": what was read, for the record, "made": {box id: (height, transaction, script)} of the boxes with a script of the bridge,
    "spent": {box id: (transaction, height)} of every input, "stopped": why it did not go on, or None}."""
    last, saved, full = meta["scanned_to"], dict(meta.get("block_ids", [])), meta["full_read"]
    base = start = last if saved else last - REREAD
    whole, lists_only = full["height"] if full["source"] == "node" else 0, meta.get("lists_only")
    if not saved:
        if full["source"] == "node" and last - whole < BLOCK_LIMIT:
            start = min(start, whole)
        start = max(0, start)
        lists_only = [whole + 1, start] if whole < start else None
    got = {"from": last + 1, "to": last, "target": None, "base": base, "replaced": None, "lists_only": lists_only, "headers": [], "todo": [], "rows": [],
           "made": {}, "spent": {}, "stopped": None, "nodes": [], "dropped": []}
    try:
        got["target"], headers = blocks.open(last, max(1, min(last - REREAD, start)), start + BLOCK_LIMIT)
    except (SourceError, BadReply) as e:
        return dict(got, stopped=str(e))
    if saved:
        start = max((h["height"] for h in headers if saved.get(h["height"]) == h["id"]), default=None)
        need(start is not None, f"the block at height {last} was replaced, and so were the {REREAD} before it: read the whole history again with --full")
        got.update(base=start, replaced=start + 1 if start < last else None)
    return dict(got, **{"from": start + 1}, headers=headers, todo=[h for h in headers if h["height"] > start], nodes=blocks.nodes[:2], dropped=blocks.dropped)


def read_blocks(blocks, contracts, meta, got, ids, log):
    """After the lists: the blocks of `got`, from join_blocks, read one by one. `ids`: the boxes whose spend is looked for."""
    last, saved, todo, ids = meta["scanned_to"], meta.get("block_ids"), got["todo"], set(ids)
    if got["target"] is None:
        return
    trees = {*contracts["trigger"], *contracts["commitment"]}
    for n, h in enumerate(todo):
        try:
            node, transactions = blocks.transactions(h, trees, contracts["lock_hash"], ids)
        except (SourceError, BadReply) as e:
            got["stopped"] = f"block {h['height']}: {e}"
            break
        mine = []
        for txid, spends, outputs in transactions:
            got["spent"].update((i, (txid, h["height"])) for i in spends)
            for k, tree in outputs:
                if tree in trees or contracts["lock_hash"] in tree:
                    got["made"][k] = (h["height"], txid, tree)
                    mine.append(k)
        ids.update(mine)
        got["rows"].append([h["height"], h["id"], h["parent"], h["time"], h["root"], len(transactions), node, mine])
        if n % 60 == 59:
            log(f"{n + 1} of {len(todo)} blocks read")
    read = got["rows"][-1][0] if got["rows"] else got["from"] - 1
    # below the table's height nothing may be left half read: commitments there are held as positions and cannot be taken again
    need(read >= last or not saved, f"blocks above height {got['from'] - 1} were replaced, and the new ones could not be read: {got['stopped']}")
    if read >= last:
        got["to"] = read
    else:
        got["headers"] = []
    if not got["stopped"] and read < got["target"]:
        got["stopped"] = f"one run reads at most {BLOCK_LIMIT} blocks"


# ---------------------------------------------------------------- the table

def new_table():
    return {"triggers": {}, "events": {}, "watchers": [], "rejected": {}, "meta": {"scanned_to": None, "totals": {}}}


def new_event(contract):
    return {"contract": contract, "first": None, "last": None, "merged": [], "rewarded": [], "returned": [], "boxes": []}


FOLDED = ("merged", "rewarded", "returned")     # commitments kept as a position in the watcher list only


def load(folder=None):
    """The saved table. Raises BadReply when the files do not belong together."""
    folder = pathlib.Path(folder or FOLDER)
    meta = _finish_save(folder)
    need(meta.get("contracts_sha256") == hashlib.sha256((folder / "contracts.json").read_bytes()).hexdigest(),
         "contracts changed: read the history again with --full")
    lines = {}
    for name in TABLES:
        raw = (folder / name).read_bytes()
        need(hashlib.sha256(raw).hexdigest() == meta["sha256"][name], f"{name} does not belong to meta.json: restore the folder or read it again")
        lines[name] = [json.loads(x) for x in raw.splitlines()]
    head, *events = lines["commitments.jsonl"]
    return {"triggers": {t["box"]: t for t in lines["triggers.jsonl"]}, "events": {e.pop("event"): e for e in events},
            "watchers": head["watchers"], "rejected": {r["box"]: r for r in lines["rejected.jsonl"]},
            "meta": {k: v for k, v in meta.items() if k != "sha256"}}


@contextlib.contextmanager
def lock():
    """Held from `load` to the end of `save`. Raises BadReply when another run holds it. The system frees it when a run ends."""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BadReply("another run is using the trigger table: try again later") from None
        yield


def _finish_save(folder):
    """meta.json, after finishing the renames of a save that was cut off once everything had been written."""
    fresh = folder / "meta.json.new"
    if fresh.exists():
        try:
            meta = json.loads(fresh.read_text())
            ready = {}
            for name in TABLES:
                new = folder / f"{name}.new"
                ready[name] = new if new.exists() else folder / name
                need(hashlib.sha256(ready[name].read_bytes()).hexdigest() == meta["sha256"][name], "incomplete")
        except (OSError, ValueError, KeyError, TypeError, BadReply):
            pass    # cut off while writing: the old files are untouched
        else:
            for name in TABLES:
                if ready[name].suffix == ".new":
                    os.replace(ready[name], folder / name)
            os.replace(fresh, folder / "meta.json")
    return json.loads((folder / "meta.json").read_text())


def dump(table):
    """{file name: bytes} of the three tables."""
    line = lambda x: json.dumps(x, separators=(",", ":")) + "\n"
    order = lambda x: (x["height"], x["box"])
    events = sorted(table["events"].items(), key=lambda x: (x[1]["first"], x[0]))
    return {"triggers.jsonl": "".join(line(t) for t in sorted(table["triggers"].values(), key=order)).encode(),
            "commitments.jsonl": (line({"watchers": table["watchers"]}) + "".join(line({"event": k} | e) for k, e in events)).encode(),
            "rejected.jsonl": "".join(line(r) for r in sorted(table["rejected"].values(), key=order)).encode()}


def save(table, folder=None):
    """Raises when the files on disk are not the ones written here."""
    folder = pathlib.Path(folder or FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "meta.json").exists():
        _finish_save(folder)
    (folder / "meta.json.new").unlink(missing_ok=True)      # so that new tables are never paired with an old meta.json.new
    files = dump(table)
    meta = dict(table["meta"], sha256={n: hashlib.sha256(b).hexdigest() for n, b in files.items()})
    for name, raw in list(files.items()) + [("meta.json", (json.dumps(meta, indent=1) + "\n").encode())]:
        with open(folder / f"{name}.new", "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
    need(_finish_save(folder) == json.loads(json.dumps(meta)), "another run saved the trigger table at the same time")


def commitments_of(event):
    return sum(len(event[k]) for k in FOLDED + ("boxes",))


# ---------------------------------------------------------------- reading

def update(table, source, contracts, log=lambda s: None, blocks=None):
    """Bring the table up to date from `source`; an empty table is read whole. Changes `table` only when every read worked, and
    returns what happened. `blocks`: where an explorer run reads the blocks from. If these stop early, the table still takes what
    the lists showed, and its height moves to the last block read."""
    started, meta = now(), table["meta"]
    last = meta["scanned_to"]
    tip = source.tip()
    need(last is None or tip >= last, f"{source.name} is at height {tip}, behind the table at {last}: nothing read, try again later")
    explorer = source.name == "explorer" and last is not None
    blocks = blocks or Blocks()
    proof = join_blocks(blocks, meta) if explorer else None
    base = -1 if last is None else proof["base"] if explorer else last - REREAD
    triggers = {k: dict(t, spent=None if t["spent"] and t["spent"]["height"] > base else t["spent"])
                for k, t in table["triggers"].items() if t["height"] <= base}
    rejected = {k: r for k, r in table["rejected"].items() if r["height"] <= base}
    # spends by transactions above `base` count again only if they are read again
    undone = {t["tx"] for t in table["triggers"].values() if t["height"] > base}
    undone |= {t["spent"]["tx"] for t in table["triggers"].values() if t["spent"] and t["spent"]["height"] > base}
    events = {}
    for k, e in table["events"].items():
        kept = [b for b in e["boxes"] if b[2] <= base]
        if kept or any(e[f] for f in FOLDED):
            events[k] = dict(e, **{f: list(e[f]) for f in FOLDED}, boxes=[[*b[:3], None if b[3] in undone else b[3]] for b in kept])
    stored = {k: t["spent"] for k, t in triggers.items()} | {b[1]: b[3] for e in events.values() for b in e["boxes"]}
    watchers = list(table["watchers"])
    position = {w: i for i, w in enumerate(watchers)}
    totals, foreign = dict(meta.get("totals", {})), 0

    def slim_commitment(box):
        """Only what the table needs: hundreds of thousands of these are held at once."""
        out, contract = {"id": box["id"], "height": box["height"]}, contracts["commitment"].get(box["tree"])
        if contract is None:
            return out
        out["contract"] = contract["key"]
        why, readable = why_not(box, contract), True
        if not why:
            try:
                out["watcher"], out["event"] = read_commitment(box, contract)
                out["spent"] = box["spent"]
            except BadReply as e:
                why, readable = str(e), False
        if why:
            out["rejected"] = reject(box, contract, "commitment", why, readable)
        return out

    # triggers
    fresh, spent_in, unspent, inputs, gone, late_lists = [], {}, set(), [], [], []
    newest, lows, looked = dict(meta.get("newest", {})), {}, set()
    old_unknown = {a: {x["first_seen"]: None} if "first_seen" in x else x["boxes"] for a, x in meta.get("unknown_contracts", {}).items()}
    unknown = {a: {k: at for k, at in boxes.items() if at is None or at <= base} for a, boxes in old_unknown.items()}

    def judge(box):
        """File a box whose script is a trigger script under triggers or rejected."""
        nonlocal foreign
        looked.add(box["id"])
        contract, recent = contracts["trigger"].get(box["tree"]), box["height"] > base
        if contract is None:
            foreign += recent
            if contracts["lock_hash"] in box["tree"]:
                unknown.setdefault(box["address"], {}).setdefault(box["id"], box["height"])
            return
        why, readable = why_not(box, contract), True
        if not why:
            try:
                triggers[box["id"]] = read_trigger(box, contract)
            except BadReply as e:
                why, readable = str(e), False
        if why:
            rejected[box["id"]] = reject(box, contract, "trigger", why, readable)
            return
        fresh.append(box["id"])
        spent_in[box["id"]] = box["spent"]

    def lacks(message):
        """A list that lacks a box it must hold. The blocks make that good; if none can be read, the run is refused below."""
        need(explorer, message)
        late_lists.append(message)

    for template in contracts["templates"]["trigger"]:
        name = blake(template)
        low = lows[template] = min(base + 1, newest.get(name, base + 1))
        rows, totals[name] = source.boxes(template, low, tip, totals.get(name))
        log(f"trigger template {name[:8]}: {sum(b['height'] > base for b in rows)} boxes from height {base + 1}, {totals[name]} in all")
        if rows:
            newest[name] = max(b.get("created", b["height"]) for b in rows)
        here = {b["id"] for b in rows} | set(triggers) | set(rejected)
        listed, late = source.unspent(template, lambda b: b["id"] in here or contracts["lock_hash"] not in b["tree"])
        unspent = None if listed is None else unspent | listed
        for box in rows + late:     # also what lies below `base` and is not in the table
            if box["id"] not in triggers and box["id"] not in rejected:
                judge(box)
    for k, old in [*table["triggers"].items(), *table["rejected"].items()]:
        if k in triggers or k in rejected:
            continue
        box = source.again(k)       # nothing leaves the table without this answer
        if box is None:
            replaced = proof and proof["replaced"] and proof["replaced"] <= old["height"] <= last
            gone += [dict(old, replaced=bool(replaced))] if k in table["triggers"] else []
        elif old.get("kind") == "commitment":
            rejected[k] = old
        else:
            tree = bytes.fromhex(contracts["by_key"][old["contract"]]["trigger_tree"])
            if source.should_list(box, next(low for t, low in lows.items() if tree.endswith(t)), tip):
                lacks(f"box {k} of the table is in the main chain, and the list that must hold it does not")
            judge(box)
    for k in [k for boxes in old_unknown.values() for k, at in boxes.items() if at is not None and at > base]:
        box = None if k in looked else source.again(k)      # here too: only this answer takes a box away
        if box:
            judge(box)
    for k, t in triggers.items():
        if t["spent"] or spent_in.get(k) or unspent is None and k in spent_in:
            continue
        if unspent is not None and k in unspent and not table["triggers"].get(k, t)["spent"]:
            continue        # a list that calls a box unspent whose spend is in the table is not believed without asking
        spent_in[k] = source.box(k)["spent"]
        if not spent_in[k] and unspent is not None and k not in unspent:
            lacks(f"trigger box {k} is unspent, and the list of unspent boxes does not hold it")
    spender = {}    # box id -> the transaction that spends it, from the transactions read now
    made_read, spend_read = set(), set()

    def follow():
        """Read the transactions that made and that spent the triggers found so far."""
        todo = [k for k in fresh if k not in made_read]
        for n, k in enumerate(todo):
            made_read.add(k)
            tx = source.tx(triggers[k]["tx"])
            need(tx["height"] == triggers[k]["height"], f"trigger {k}: the box and its transaction give different heights")
            triggers[k]["time"] = tx["time"]
            spender.update((i["id"], tx["id"]) for i in tx["inputs"])
            inputs.extend(i["box"] for i in tx["inputs"] if i["box"])
            if n % 500 == 499:
                log(f"{n + 1} of {len(todo)} trigger transactions read")
        todo = [(k, t) for k, t in spent_in.items() if t and k not in spend_read]
        for n, (k, txid) in enumerate(todo):
            spend_read.add(k)
            tx = source.tx(txid)
            need(any(i["id"] == k for i in tx["inputs"]), f"trigger {k}: the transaction said to spend it does not")
            if tx["height"] > tip and source.name == "node":
                continue    # not confirmed enough: still open
            triggers[k]["spent"] = describe_spend(triggers[k], contracts["by_key"][triggers[k]["contract"]], tx, contracts["lock_address"])
            spender.update((i["id"], tx["id"]) for i in tx["inputs"])
            inputs.extend(i["box"] for i in tx["inputs"] if i["box"])
            if n % 500 == 499:
                log(f"{n + 1} of {len(todo)} spending transactions read")
    follow()

    # commitments
    held, still_open, seen = {b[1] for e in events.values() for b in e["boxes"]}, set(), 0
    before = {b[1] for e in table["events"].values() for b in e["boxes"] if b[2] > base}

    def take(rows):
        nonlocal foreign, seen
        for box in rows:
            foreign += "contract" not in box
            if "rejected" in box:
                rejected[box["id"]] = box["rejected"]
            elif "contract" in box:
                if box["spent"] is None:
                    still_open.add(box["id"])
                if box["id"] in held:
                    continue
                held.add(box["id"])
                if box["watcher"] not in position:
                    position[box["watcher"]] = len(watchers)
                    watchers.append(box["watcher"])
                e = events.setdefault(box["event"], new_event(box["contract"]))
                e["boxes"].append([position[box["watcher"]], box["id"], box["height"], box["spent"]])
                seen += 1
    for name, rows in source.commitments(contracts, base + 1, tip, inputs, slim_commitment):
        log(f"commitments, {name}: {len(rows)} boxes")
        take(rows)
        del rows
    take(slim_commitment(b) for b in map(source.again, sorted(before - held)) if b)
    open_ones, not_asked, watched = [], 0, set(source.watched(contracts))
    for e in events.values():
        for b in e["boxes"]:
            if b[2] <= base:
                if b[3] is None or not (explorer and "block_ids" in meta):      # a spend read up to a block that stands is not the explorer's to change
                    b[3] = spender.get(b[1], b[3])
                if b[3] is None and b[1] not in still_open:
                    if e["contract"] in watched:
                        open_ones.append(b)
                    else:
                        not_asked += 1
    for b in open_ones:
        box = source.box(b[1])
        if not box["spent"] and unspent is not None and contracts["commitment"][box["tree"]]["key"] in watched:
            lacks(f"commitment box {b[1]} is unspent, and the list of unspent boxes does not hold it")
        b[3] = box["spent"]

    # the blocks themselves: see "Block reads" at the top
    missed, denied = {"boxes": [], "spends": []}, []
    if not explorer:
        height, chain_height = tip, tip
        headers = read_headers(source.base, max(1, tip - REREAD), tip)
    else:
        open_ids = [k for k, t in triggers.items() if not stored.get(k)] + [b[1] for e in events.values() for b in e["boxes"] if not stored.get(b[1])]
        read_blocks(blocks, contracts, meta, proof, open_ids, log)
        need(proof["rows"] or not proof["stopped"] or not late_lists, f"{(late_lists or [''])[0]}, and no block could be read: {proof['stopped']}")
        height, headers = proof["to"], proof["headers"]
        chain_height, seen_by_explorer = proof["target"], tip - BLOCK_CONFIRMATIONS
        if chain_height is None or seen_by_explorer > chain_height + TIP_LAG:
            chain_height = max(height, seen_by_explorer)
        within = lambda h: proof["rows"] and proof["from"] <= h <= proof["rows"][-1][0]
        gap = proof["lists_only"]

        def closed(k, at):
            """Whether an earlier run read the block at this height, with the box in the table, and found no spend of it."""
            return "block_ids" in meta and at <= base and k in stored and not stored[k] and not (gap and gap[0] <= at <= gap[1])
        for k, (at, txid, tree) in proof["made"].items():
            if k in triggers or k in rejected or k in held or k in looked or tree in contracts["commitment"] and at <= base:
                continue
            box = source.again(k)
            need(box, f"the block at height {at} makes bridge box {k}, and the explorer does not have it")
            need((box["height"], box["tx"], box["tree"]) == (at, txid, tree), f"box {k}: the explorer and the block at height {at} differ")
            if tree in contracts["commitment"]:
                take([slim_commitment(box)])
            else:
                judge(box)
            missed["boxes"].append([at, k])
        for k, r in [*triggers.items(), *rejected.items()]:
            need(not within(r["height"]) or proof["made"].get(k, ())[:2] == (r["height"], r["tx"]),
                 f"box {k}: the explorer has it at height {r['height']}, and the block there does not make it")
        for k, t in triggers.items():
            txid, at = proof["spent"].get(k, (None, None))
            if t["spent"] is None and txid:
                spent_in[k] = txid
                missed["spends"].append([at, k])
            elif t["spent"]:
                need(txid == t["spent"]["tx"] if txid or within(t["spent"]["height"]) else not closed(k, t["spent"]["height"]),
                     f"trigger {k}: the explorer and the blocks differ on the transaction that spent it")
        read = len(inputs)
        follow()
        need(all(triggers[k]["spent"]["height"] == at for at, k in missed["spends"]), "the explorer and the blocks give a spend different heights")
        take(slim_commitment(b) for b in inputs[read:] if b["tree"] in contracts["commitment"])
        heights = {t["tx"]: t["height"] for t in triggers.values()} | {t["spent"]["tx"]: t["spent"]["height"] for t in triggers.values() if t["spent"]}
        for e in events.values():
            for b in e["boxes"]:
                need(not within(b[2]) or proof["made"].get(b[1], (None,))[0] == b[2],
                     f"commitment box {b[1]}: the explorer has it at height {b[2]}, and the block there does not make it")
                txid, at = proof["spent"].get(b[1], (None, None))
                if txid and b[3] != txid:       # also when the table still holds a spend that a replaced block undid
                    b[3] = txid
                    missed["spends"].append([at, b[1]])
                elif b[3] and not txid and within(heights.get(b[3], -1)):
                    denied.append([heights[b[3]], b[1], b[3]])
                    b[3] = None

    # what else spent a commitment: only a look into that transaction tells a return from a trigger the lists did not show
    was = {b[1]: b[3] for e in table["events"].values() for b in e["boxes"]}
    later = {}      # spends in blocks that are not read yet
    permits, returns, found_so = {c["permit_hash"] for c in contracts["by_key"].values()}, {}, 0
    settled = height - REREAD
    while True:
        made = {t["tx"]: t["height"] for t in triggers.values()}
        ended = {t["spent"]["tx"]: t["spent"]["height"] for t in triggers.values() if t["spent"]}
        triggered = {t["event"] for t in triggers.values()}
        ask = collections.defaultdict(list)
        for k, e in events.items():
            for b in e["boxes"]:
                if b[3] and b[3] not in made and b[3] not in ended and b[3] not in returns and (b[3] != was.get(b[1]) or b[2] <= settled and k in triggered):
                    ask[b[3]].append(b)
        if not ask:
            break
        read = len(inputs)
        for n, (txid, spent) in enumerate(ask.items()):
            tx = source.tx(txid)
            need({b[1] for b in spent} <= {i["id"] for i in tx["inputs"]}, f"transaction {txid} does not spend the commitment it is said to spend")
            if tx["height"] > tip and source.name == "node":
                for b in spent:
                    b[3] = None     # not confirmed enough: still open
                continue
            wrong = [b for b in spent if explorer and (proof["spent"].get(b[1], ("",))[0] != txid if within(tx["height"]) else closed(b[1], tx["height"]))]
            for b in wrong:
                b[3] = None     # the block decides
                denied.append([tx["height"], b[1], txid])
            if len(wrong) == len(spent):
                continue
            if tx["height"] > height:
                later[txid] = spent
            returns[txid] = blake(bytes.fromhex(tx["outputs"][0]["tree"])) in permits
            for o in tx["outputs"]:
                if (o["tree"] in contracts["trigger"] or contracts["lock_hash"] in o["tree"]) and o["id"] not in triggers and o["id"] not in rejected:
                    judge(source.box(o["id"]))
                    found_so += o["id"] in triggers
            if n % 500 == 499:
                log(f"{n + 1} of {len(ask)} other transactions that spent commitments read")
        follow()
        take(slim_commitment(b) for b in inputs[read:] if b["tree"] in contracts["commitment"])
    for txid, spent in later.items():
        if txid not in {t["tx"] for t in triggers.values()}:
            for b in spent:
                b[3] = None     # still open: the next run asks again, and has the block
    odd = sorted({b[3] for e in events.values() for b in e["boxes"] if returns.get(b[3]) is False and b[3] not in made and b[3] not in ended})
    for k, e in events.items():
        heights = [b[2] for b in e["boxes"]]
        if any(e[f] for f in FOLDED):    # their heights are no longer held one by one
            heights += [e["first"], min(e["last"], base)]
        e["first"], e["last"] = min(heights), max(heights)
        keep = []
        for b in e["boxes"]:
            fold = None
            if b[2] <= settled and b[3]:
                if b[3] in made:
                    fold = "merged" if made[b[3]] <= settled else None
                elif b[3] in ended:
                    fold = "rewarded" if ended[b[3]] <= settled else None
                elif k in triggered and returns.get(b[3]):
                    fold = "returned"
            if fold:
                e[fold].append(b[0])
            else:
                keep.append(b)
        e["boxes"] = sorted(keep, key=lambda b: (b[2], b[1]))

    known = set(table["triggers"])
    table.update(triggers=triggers, events=events, watchers=watchers, rejected=rejected)
    ids = [[h["height"], h["id"]] for h in headers if height - REREAD <= h["height"] <= height]
    if ids:
        at = {"scanned_to_id": ids[-1][1], "scanned_to_time": next(h["time"] for h in headers if h["height"] == height), "block_ids": ids}
    else:       # no block could be read: the table stays where it was
        at = {k: meta[k] for k in ("scanned_to_id", "scanned_to_time", "block_ids") if k in meta}
    lists_only = proof["lists_only"] if explorer else meta.get("lists_only")
    table["meta"] = {"scanned_to": height, **at, **({"lists_only": lists_only} if lists_only else {}), "chain_height": chain_height, "newest": newest, "reread": REREAD,
                     "read_from": stamp(started), "read_to": stamp(now()), "source": source.name,
                     "full_read": meta.get("full_read") or {"source": source.name, "read_to": stamp(now()), "height": height}, "totals": totals,
                     # the contracts the whole history was read with; a top-up does not change it
                     "contracts_sha256": contracts["sha256"] if last is None else meta.get("contracts_sha256"),
                     **({"contracts_note": meta["contracts_note"]} if "contracts_note" in meta else {}),
                     "counts": {"triggers": len(triggers), "unspent_triggers": sum(t["spent"] is None for t in triggers.values()),
                                "events_with_commitments": len(events), "commitments": sum(map(commitments_of, events.values())),
                                "watchers": len(watchers), "rejected": len(rejected)},
                     "unknown_contracts": {a: {"boxes": dict(sorted(boxes.items(), key=lambda x: (x[1] or 0, x[0])))} for a, boxes in unknown.items() if boxes}}
    return {"from_height": base + 1, "tip": tip, "triggers_read": len(fresh), "new_triggers": sum(k not in known for k in fresh),
            "spends_read": len(spend_read), "commitments_read": seen, "other_deployments": foreign, "gone": gone,
            "looked_up": len(open_ones), "not_asked": not_asked, "opened": len(returns), "found_by_commitments": found_so, "odd": odd,
            "missed": missed, "denied": denied, "blocks": proof and {k: proof[k] for k in ("from", "to", "target", "rows", "nodes", "dropped", "stopped")}}
