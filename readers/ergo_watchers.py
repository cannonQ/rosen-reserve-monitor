"""The boxes on Ergo that say who watches a chain for the bridge: from the public explorer, or from a public node with an index. Only GET requests.

Both sources give the same boxes in two forms. Here they come out in one:
    {"id", "height": the block it was written in, "address", "erg": nanoERG, "tokens": [(token id, raw amount)], "regs": {"R4": hex, ...}}
    height()        -> the newest block of the source
    boxes(token)    -> every unspent box with this token, or NotWhole
A list that did not come whole is never given in part. What a register holds is not looked at here: anybody can write a box.
"""
import re
import time

from . import ReaderError
from ._http import as_list, fetch, need, to_int
from .ergo_scan import _vlq

EXPLORER = "https://api.ergoplatform.com/api/v1"
NODE = "https://node.ergopool.io"
EXPLORER_PAGE = 50      # larger pages time out on this explorer
NODE_PAGE = 100
MOST = 5000             # boxes of one list. No list of the bridge comes near it
MOST_AGE = 3 * 3600     # seconds. A source whose newest block is older than that has stopped
MOST_LAG = 5            # blocks the index of a node may be behind its chain
TRIES = 2               # requests for one page: there is another source to ask, or the next run
HEX64 = re.compile("[0-9a-f]{64}")


class NotWhole(ReaderError):
    """The source answered, and the list it gave has boxes missing, or twice."""


def _box(b, height):
    need(HEX64.fullmatch(b["boxId"]) and b.get("spentTransactionId") is None, "not an unspent box")
    need(isinstance(b["address"], str) and isinstance(b["additionalRegisters"], dict), "box: another form")
    tokens = [(a["tokenId"], to_int(a["amount"], "token amount")) for a in as_list(b["assets"], "assets")]
    erg = to_int(b["value"], "value")
    need(erg >= 0 and all(n >= 0 for _, n in tokens), "box: a negative amount")
    return {"id": b["boxId"], "height": to_int(height, "height"), "address": b["address"], "erg": erg, "tokens": tokens,
            "regs": {k: v["serializedValue"] if isinstance(v, dict) else v for k, v in b["additionalRegisters"].items()}}


def _whole(boxes, total):
    if len(boxes) != total or len({b["id"] for b in boxes}) != total:
        raise NotWhole(f"{len(boxes)} boxes came of a list of {total}")
    return boxes


class Explorer:
    name = "api.ergoplatform.com"

    def height(self):
        def parse(d):
            block, = d["items"]
            need(time.time() - to_int(block["timestamp"], "time") / 1000 < MOST_AGE, "its newest block is hours old")
            return to_int(block["height"], "height")
        return fetch(f"{EXPLORER}/blocks?limit=1", parse, tries=TRIES)

    def boxes(self, token):
        def parse(d):
            return to_int(d["total"], "total"), [_box(b, b["settlementHeight"]) for b in as_list(d["items"], "items")]
        found, whole = [], None
        while whole is None or len(found) < whole:
            total, page = fetch(f"{EXPLORER}/boxes/unspent/byTokenId/{token}?limit={EXPLORER_PAGE}&offset={len(found)}", parse, tries=TRIES)
            whole = total if whole is None else whole
            if total != whole or whole > MOST or not page and len(found) < whole:
                raise NotWhole(f"the list of {whole} boxes changed or ended while it was read")
            found += page
        return _whole(found, whole)


class Node:
    def __init__(self, base=NODE):
        self.base, self.name = base, base.removeprefix("https://")

    def height(self):
        def parse(d):
            n = to_int(d["indexedHeight"], "height")
            need(to_int(d["fullHeight"], "height") - n <= MOST_LAG, "its index is behind")
            return n

        def newest(d):      # a node that has stopped has an index that is not behind its own chain
            block, = as_list(d)
            need(time.time() - to_int(block["timestamp"], "time") / 1000 < MOST_AGE, "its newest block is hours old")
        fetch(f"{self.base}/blocks/lastHeaders/1", newest, tries=TRIES)
        return fetch(f"{self.base}/blockchain/indexedHeight", parse, tries=TRIES)

    def boxes(self, token):
        """A node does not say how many there are. The list has ended when a page is not full."""
        found = []
        while True:
            page = fetch(f"{self.base}/blockchain/box/unspent/byTokenId/{token}?limit={NODE_PAGE}&offset={len(found)}",
                         lambda d: [_box(b, b["inclusionHeight"]) for b in as_list(d)], tries=TRIES)
            found += page
            if len(page) != NODE_PAGE:
                return _whole(found, len({b["id"] for b in found}))
            if len(found) > MOST:
                raise NotWhole("a list without an end")


# ---------------------------------------------------------------- registers

def _raw(text, kind):
    need(isinstance(text, str) and re.fullmatch("([0-9a-f]{2})+", text), "register: not hex")
    b = bytes.fromhex(text)
    need(b[0] == kind, "register: of another type")
    return b


def _long(b, i):
    n, i = _vlq(b, i)
    need(n < 1 << 64, "register: too large")
    return (n >> 1) ^ -(n & 1), i


def one_long(text):
    """A register of the type Long."""
    b = _raw(text, 0x05)
    n, i = _long(b, 1)
    need(i == len(b), "register: bytes left over")
    return n


def longs(text):
    """A register of the type Coll[Long]."""
    b = _raw(text, 0x11)
    count, i = _vlq(b, 1)
    need(count <= len(b), "register: cut short")
    out = []
    for _ in range(count):
        n, i = _long(b, i)
        out.append(n)
    need(i == len(b), "register: bytes left over")
    return out


def token_id(text):
    """A register of the type Coll[Byte] with an id of 32 bytes, as hex."""
    b = _raw(text, 0x0E)
    need(len(b) == 34 and b[1] == 32, "register: not an id")
    return b[2:].hex()
