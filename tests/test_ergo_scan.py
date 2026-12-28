"""Offline tests for readers/ergo_scan.py and readers/deposits.py. Run: python3 -m unittest tests.test_ergo_scan

`Chain` is a small Ergo chain in memory that answers as the public explorer, as the local node and as the public nodes do. Its
contracts are the real ones, and its headers are hashed as real ones are. The ids of its transactions and boxes are made up, so the
two checks of these ids are switched off for it (the bytes of a transaction are the real ones); `RealBlocks` tests them. The boxes in fixtures/ergo_scan/real.json.gz are real, one trigger per generation, as both sources gave them."""
import copy
import gzip
import hashlib
import itertools
import json
import pathlib
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from readers import BadReply, ReaderError, SourceError, _http, bitcoin_runes, deposits, ethereum  # noqa: E402
from readers import ergo_scan as s  # noqa: E402
from checks import triggers  # noqa: E402
from tests.test_readers_offline import Stubbed  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/ergo_scan"
CONTRACTS = s.load_contracts(FIXTURES)
LOCK = CONTRACTS["lock_address"]
NODE = "http://127.0.0.1:9053"
PERMIT_TREE = "aa01"        # stands for the watcher permit; its hash is put into the contracts the chain below uses
USER_TREE = "bb02"
SCRIPTS = {*CONTRACTS["trigger"], *CONTRACTS["commitment"]}


def h(text):
    return hashlib.sha256(str(text).encode()).hexdigest()


def vlq(n):
    out = b""
    while n > 127:
        out, n = out + bytes([n & 127 | 128]), n >> 7
    return out + bytes([n])


def coll(b):
    return (b"\x0e" + vlq(len(b)) + b).hex()


def colls(parts):
    return (b"\x1a" + vlq(len(parts)) + b"".join(vlq(len(p)) + p for p in parts)).hex()


def event_parts(source_tx, **change):
    d = dict(source_tx=source_tx, frm="cardano", to="bitcoin", frm_address="addr1sender", to_address="bc1qrecipient", amount=5000, bridge=10,
             network=20, token="tok.name", target="btc", block="b" * 64, height=77)
    d.update(change)
    text = lambda v: v if isinstance(v, bytes) else v.encode()
    n = lambda v: v if isinstance(v, bytes) else v.to_bytes(8, "big")
    return [text(d["source_tx"]), text(d["frm"]), text(d["to"]), text(d["frm_address"]), text(d["to_address"]), n(d["amount"]), n(d["bridge"]),
            n(d["network"]), text(d["token"]), text(d["target"]), text(d["block"]), n(d["height"])]


def contracts():
    """The real contracts, with the permit script hash of the stand-in permit."""
    c = copy.deepcopy(CONTRACTS)
    for x in c["by_key"].values():
        x["permit_hash"] = s.blake(bytes.fromhex(PERMIT_TREE))
    for kind in ("trigger", "commitment"):
        c[kind] = {x[f"{kind}_tree"]: x for x in c["by_key"].values()}
    return c


class Chain:
    """Boxes and transactions, and the replies of the two sources."""

    def __init__(self, tip=1000):
        self.boxes, self.txs, self.tip, self.contracts = {}, {}, tip, contracts()
        self.off = set()        # transactions that are in no block of the main chain

    def box(self, bid, tree, tx, height, tokens=(), regs=None, address="9user", value=1000, created=None):
        self.boxes[bid] = {"id": bid, "tree": tree, "tx": tx, "height": height, "tokens": list(tokens), "regs": regs or {}, "address": address,
                           "value": value, "created": height if created is None else created, "spent": None, "n": len(self.boxes)}
        return bid

    def tx(self, name, height, inputs, outputs):
        """outputs: keyword dicts for box(). Returns the id."""
        txid = h(name)
        for i in inputs:
            self.boxes[i]["spent"] = txid
        outs = [self.box(h(f"{name}/{n}"), tx=txid, height=height, **o) for n, o in enumerate(outputs)]
        self.txs[txid] = {"id": txid, "height": height, "inputs": list(inputs), "outputs": outs}
        return txid

    def commit(self, event, watcher, height, key="3:cardano", **box):
        c = self.contracts["by_key"][key]
        wrap = (lambda b: colls([b])) if c["generation"] == 1 else coll
        regs = {"R4": wrap(bytes.fromhex(h(watcher))), "R5": wrap(bytes.fromhex(event)), "R6": coll(b"\1" * 32), "R7": coll(b"\2" * 32)}
        out = dict(tree=c["commitment_tree"], tokens=[(c["rwt"], 100)], regs=regs, **box)
        return self.boxes[h(f"commit {event} {watcher} {height}/0")]["id"] if self.tx(f"commit {event} {watcher} {height}", height, [], [out]) else None

    def trigger(self, source_tx, height, key="3:cardano", watchers=2, name=None, token=None, regs=None, created=None, commitments=True, **parts):
        """A trigger box made from `watchers` commitments of the five blocks before it. Returns its box id."""
        c, data = self.contracts["by_key"][key], event_parts(source_tx, **parts)
        event = s.blake(data[0])
        ids = [bytes.fromhex(h(f"w{i}")) for i in range(watchers)]
        spent = [self.commit(event, f"w{i}", height - 5, key) for i in range(watchers)] if commitments else []
        r = {"R4": colls(ids) if c["generation"] == 1 else coll(b"\3" * 32), "R5": colls(data), "R6": coll(bytes.fromhex(c["permit_hash"]))}
        if c["generation"] > 1:
            r["R7"] = (b"\x04" + vlq(watchers * 2)).hex()
        r.update(regs or {})
        name = name or f"trigger {source_tx} {height}"
        self.tx(name, height, spent, [dict(tree=c["trigger_tree"], tokens=[(token or c["rwt"], 200)], regs=r, created=created)])
        return h(f"{name}/0")

    def pay(self, trigger, height, payment="f" * 64, extra=(), first=PERMIT_TREE, signed=True, to=None):
        """The reward transaction of a trigger. `extra`: other boxes it spends."""
        lock = self.box(h(f"lock {trigger}"), "cc03", h("genesis"), 1, address=LOCK if signed else "9other")
        outs = [dict(tree=first, address="permit"), dict(tree="cc03", address=LOCK, regs={"R4": coll(payment.encode())})]
        if to:
            outs.append(dict(tree=USER_TREE, address=to))
        return self.tx(f"pay {trigger}", height, [trigger, *extra, lock], outs)

    def drop(self, above):
        """A replaced piece of chain: everything above a height is gone."""
        for t in [t for t in self.txs.values() if t["height"] > above]:
            for i in t["inputs"]:
                if i in self.boxes:
                    self.boxes[i]["spent"] = None
            for o in t["outputs"]:
                del self.boxes[o]
            del self.txs[t["id"]]

    # -- replies
    def _box(self, b, node):
        regs = b["regs"] if node else {k: {"serializedValue": v, "renderedValue": "x"} for k, v in b["regs"].items()}
        return {"boxId": b["id"], "transactionId": b["tx"], "ergoTree": b["tree"], "address": b["address"], "value": b["value"], "creationHeight": b["created"], "blockId": h(b["height"]), "mainChain": True,
                "inclusionHeight" if node else "settlementHeight": b["height"], "additionalRegisters": regs,
                "assets": [{"tokenId": t, "amount": n} for t, n in b["tokens"]], "spentTransactionId": b["spent"]}

    COIN = {"id": h("coin"), "tree": USER_TREE, "tx": h("genesis"), "height": 1, "created": 1, "tokens": [], "regs": {}, "address": "9x", "value": 1, "spent": None}

    def _input(self, b, node):
        d = self._box(b, node)
        if not node:    # the explorer names these fields otherwise in an input
            d.update(outputTransactionId=d.pop("transactionId"), outputSettledAt=d.pop("settlementHeight"))
            del d["spentTransactionId"], d["mainChain"]
        return d

    def _tx(self, t, node):
        return {"id": t["id"], "inclusionHeight": t["height"], "timestamp": (1_800_000_000 + t["height"] * 120) * 1000,
                "inputs": [self._input(self.boxes[i], node) for i in t["inputs"]] or [self._input(self.COIN, node)],
                "outputs": [self._box(self.boxes[o], node) for o in t["outputs"]]}

    def _listed(self, code, digest):
        kinds = {digest(t): t for ts in self.contracts["templates"].values() for t in ts}
        end = kinds[code].hex()
        return [b for b in self.boxes.values() if b["tree"].endswith(end) and len(b["tree"]) > 100]

    def explorer(self, url, body):
        path = url.split("/api/v1", 1)[1]
        if path == "/networkState":
            return {"height": self.tip}
        m = re.fullmatch(r"/boxes/(unspent/)?byErgoTreeTemplateHash/(\w+)\?offset=(\d+)&limit=(\d+)", path)
        if m:
            rows = sorted(self._listed(m[2], lambda t: hashlib.sha256(t).hexdigest()), key=lambda b: (b["created"], b["n"]))
            rows = [b for b in rows if not (m[1] and b["spent"])]
            return {"items": [self._box(b, False) for b in rows[int(m[3]):int(m[3]) + int(m[4])]], "total": len(rows)}
        m = re.fullmatch(r"/boxes/unspent/byAddress/(\w+)\?offset=(\d+)&limit=(\d+)", path)
        if m:
            tree = s.tree_of(m[1]).hex()
            rows = [b for b in self.boxes.values() if b["tree"] == tree and not b["spent"]]
            return {"items": [self._box(b, False) for b in rows[int(m[2]):int(m[2]) + int(m[3])]], "total": len(rows)}
        return self._one(path.replace("/boxes/", "/box/").replace("/transactions/", "/tx/"), False)

    def node(self, url, body):
        path = url.split(":9053", 1)[1]
        if path.startswith("/blocks/"):
            return self.block(url)
        if path == "/blockchain/indexedHeight":
            return {"indexedHeight": self.tip, "fullHeight": self.tip}
        if path == "/info":
            return {"appVersion": "6", "network": "mainnet", "isExplorer": True, "fullHeight": self.tip, "headersHeight": self.tip}
        m = re.fullmatch(r"/blockchain/box/byTemplateHash/(\w+)\?offset=(\d+)&limit=(\d+)", path)
        if m:
            rows = sorted(self._listed(m[1], s.blake), key=lambda b: (-b["height"], -b["n"]))
            return {"items": [self._box(b, True) for b in rows[int(m[2]):int(m[2]) + int(m[3])]], "total": len(rows)}
        return self._one(path.replace("/blockchain/box/byId/", "/box/").replace("/blockchain/transaction/byId/", "/tx/"), True)

    # -- blocks
    fork = 1        # another number gives other blocks above `forked`, with the same contents
    forked = 10 ** 9

    def block_time(self, height):
        return 1_800_000_000 + height * 120

    def headers(self):
        """[header] of heights 0 to the tip: with the ids and parents that the contents give."""
        key = (self.tip, self.fork, self.forked, frozenset((t["id"], t["height"], *t["inputs"], *t["outputs"]) for t in self.txs.values() if t["id"] not in self.off))
        if getattr(self, "_headers", (None,))[0] != key:
            rows, parent, by = [], "00" * 32, {}
            for t in self.txs.values():
                if t["id"] not in self.off:
                    by.setdefault(t["height"], []).append(t)
            for height in range(self.tip + 1):
                d = {"version": 4, "parentId": parent, "adProofsRoot": "11" * 32, "transactionsRoot": s.transactions_root(self._contents(by.get(height, []), height)),
                     "stateRoot": "22" * 33, "timestamp": self.block_time(height) * 1000, "extensionHash": "33" * 32,
                     "nBits": self.fork if height > self.forked else 1, "height": height, "votes": "000000", "unparsedBytes": "", "powSolutions": {"pk": "02" * 33, "n": "00" * 8}}
                parent = d["id"] = s.header_id(d)
                rows.append(d)
            self._headers = key, rows, by
        return self._headers[1]

    def _contents(self, txs, height):
        coin = {"id": h(f"coinbase {height}"), "inputs": [self.COIN["id"]], "outputs": []}
        return [{"id": t["id"], "inputs": [{"boxId": i, "spendingProof": {"proofBytes": "", "extension": {}}} for i in t["inputs"] or [self.COIN["id"]]], "dataInputs": [],
                 "outputs": [self._box(self.boxes[o], True) for o in t["outputs"]]} for t in [coin, *txs]]

    def block(self, url, body=None):
        """The replies of a node about blocks, and its /info."""
        path = url.split("//", 1)[1].split("/", 1)[1]
        if path == "info":
            return {"network": "mainnet", "fullHeight": self.tip}
        m = re.fullmatch(r"blocks/chainSlice\?fromHeight=(\d+)&toHeight=(\d+)", path)
        if m:
            return self.headers()[int(m[1]) + 1:int(m[2]) + 1]
        found = [d for d in self.headers() if path == f"blocks/{d['id']}/transactions"]
        return {"headerId": found[0]["id"], "transactions": self._contents(self._headers[2].get(found[0]["height"], []), found[0]["height"])} if found else (404, b"none")

    def _one(self, path, node):
        kind, what = path.strip("/").split("/")
        rows = self.boxes if kind == "box" else self.txs
        return (404, b"none") if what not in rows else (self._box if kind == "box" else self._tx)(rows[what], node)


class ChainTest(Stubbed):
    def setUp(self):
        super().setUp()
        real = s.tx_id

        def made_up(t):     # its own id, and the bytes as they are hashed; a register that is no hex, which no real block holds, is left out
            return t["id"], real(dict(t, outputs=[dict(o, additionalRegisters={k: v for k, v in o["additionalRegisters"].items() if v != "zz"}) for o in t["outputs"]]))[1]
        self.chain = Chain()
        self.explorer, self.node = s.Explorer(), s.Node(NODE)
        self.route("api.ergoplatform.com", lambda u, b: self.chain.explorer(u, b))
        self.route("127.0.0.1:9053", lambda u, b: self.chain.node(u, b))
        self.public = {}        # node address -> another answer than the chain's own
        for node in s.PUBLIC_NODES:
            self.route(node, lambda u, b, node=node: self.public.get(node, self.chain.block)(u, b))
        for name, value in (("tx_id", made_up), ("box_id", lambda o, *_: o["boxId"])):
            p = mock.patch.object(s, name, value)
            p.start()
            self.addCleanup(p.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        shutil.copy(FIXTURES / "contracts.json", self.folder)
        lock = tempfile.TemporaryDirectory()
        self.addCleanup(lock.cleanup)
        p = mock.patch.object(s, "LOCK_FILE", pathlib.Path(lock.name) / "table.lock")
        p.start()
        self.addCleanup(p.stop)

    def read(self, table=None, source=None):
        """One update. A new table is read whole, from the node, which is made to be 10 blocks ahead."""
        if table is None:
            table, tip = s.new_table(), self.chain.tip
            self.chain.tip += s.NODE_CONFIRMATIONS
            try:
                self.got = s.update(table, self.node, self.chain.contracts)
            finally:
                self.chain.tip = tip
        else:
            self.got = s.update(table, source or self.explorer, self.chain.contracts)
        return table

    def no_blocks(self):
        """The public nodes are down: what the lists alone give."""
        self.public = dict.fromkeys(s.PUBLIC_NODES, lambda u, b: OSError("down"))

    def without_ids(self, table):
        """The table as it was saved before blocks were read one by one."""
        for k in ("scanned_to_id", "scanned_to_time", "block_ids"):
            table["meta"].pop(k)
        return table

    def hide(self, *ids, spends=()):
        """The explorer's lists do not show these boxes, or not that they are spent; asked for by its id each is there."""
        real = self.chain.explorer

        def reply(url, body):
            boxes, spent = self.chain.boxes, {k: self.chain.boxes[k]["spent"] for k in spends}
            if "?offset" in url:
                self.chain.boxes = {k: dict(b, spent=None) if k in spent else b for k, b in boxes.items() if k not in ids}
            try:
                return real(url, body)
            finally:
                self.chain.boxes = boxes
        self.chain.explorer = reply

    def hosts(self):
        return [url.split("/")[2] for url, *_ in self.calls]

    def other_box(self, height, **box):
        """A box of another deployment of the trigger contract."""
        tree = CONTRACTS["by_key"]["3:cardano"]["trigger_tree"].replace(CONTRACTS["lock_hash"], "cd" * 32)
        return self.chain.tx(f"other {height} {box}", height, [], [dict(tree=tree, address="elsewhere", **box)])

    def facts(self, table):
        """What must not depend on the source or on the number of top-ups."""
        by = table["watchers"]
        left = {k: sorted([by[b[0]], *b[1:]] for b in e["boxes"]) for k, e in table["events"].items()}
        return (table["triggers"], table["rejected"], left, {k: [sorted(by[i] for i in e[f]) for f in s.FOLDED] + [e["first"], e["last"]] for k, e in table["events"].items()})


class Decode(unittest.TestCase):
    def test_real_boxes_of_every_generation_from_both_sources(self):
        real = json.loads(gzip.decompress((FIXTURES / "real.json.gz").read_bytes()))
        self.assertEqual(sorted(real), ["1", "2", "3"])
        for g, r in real.items():
            rows = []
            for source, name in ((s.Node, "node"), (s.Explorer(), "explorer")):
                box = source._norm(r[name]["box"])
                contract = CONTRACTS["trigger"][box["tree"]]
                self.assertEqual(contract["generation"], int(g))
                self.assertIsNone(s.why_not(box, contract))
                row = s.read_trigger(box, contract)
                regs = s.Explorer._regs if name == "explorer" else lambda o: o["additionalRegisters"]
                tx, spend = s._tx(r[name]["tx"], row["tx"], regs), s._tx(r[name]["spend"], box["spent"], regs)
                self.assertEqual(tx["height"], row["height"])
                row["spent"] = s.describe_spend(row, contract, spend, LOCK)
                self.assertEqual(row["spent"]["kind"], "reward")
                self.assertEqual(row["event"], s.event_id(row["source_tx"]))
                c = source._norm(r[name]["commitment"])
                rows.append((row, s.read_commitment(c, CONTRACTS["commitment"][c["tree"]])))
                self.assertEqual(rows[-1][1][1], row["event"])
                self.assertEqual(c["spent"], row["tx"])
            self.assertEqual(rows[0], rows[1])

    def test_event_id_is_blake2b_of_the_source_transaction_text(self):
        self.assertEqual(s.event_id("abc"), hashlib.blake2b(b"abc", digest_size=32).hexdigest())

    def test_register_rejects_what_it_cannot_read(self):
        self.assertEqual(s.register(coll(b"ab")), b"ab")
        self.assertEqual(s.register(colls([b"a", b""])), [b"a", b""])
        self.assertEqual(s.register("0407"), -4)
        for bad in (None, "", "0", "zz", "0e05aa", "0e01aabb", "05aa", "1a", "1a02", "1affffffffffff7f", "0e" + "ff" * 12, 7, "0E01AA"):
            with self.subTest(bad), self.assertRaises(BadReply):
                s.register(bad)

    def test_address_checksum_and_kind(self):
        address = CONTRACTS["doc"]["contracts"][0]["trigger"]
        s.tree_of(address)
        for bad in (address[:-1] + ("A" if address[-1] != "A" else "B"), "0OIl", "9f4QF8AD1nQ3nJahQVkMj8hFSVVzVom77b52JU7EW71Zexg6N8v"):
            with self.subTest(bad[:8]), self.assertRaises(BadReply):
                s.tree_of(bad)

    def test_contracts_file_must_name_the_lock_wallet_and_pair_up(self):
        doc = json.loads((FIXTURES / "contracts.json").read_text())
        self.assertEqual(len(doc["contracts"]), 18)
        with tempfile.TemporaryDirectory() as d:
            def broken(change):
                x = copy.deepcopy(doc)
                change(x["contracts"])
                (pathlib.Path(d) / "contracts.json").write_text(json.dumps(x))
                with self.assertRaises(BadReply):
                    s.load_contracts(d)
            broken(lambda c: c[0].update(commitment=c[1]["commitment"]))
            broken(lambda c: c[0].update(trigger=c[0]["commitment"]))
            broken(lambda c: c.append(c[0]))
            broken(lambda c: c[0].update(rwt="x"))
            (pathlib.Path(d) / "contracts.json").write_text(json.dumps(dict(doc, lock_address=doc["contracts"][0]["commitment"])))
            with self.assertRaisesRegex(BadReply, "does not name the lock wallet"):
                s.load_contracts(d)

    def test_first_token_must_be_some_of_the_watcher_token(self):
        contract = CONTRACTS["by_key"]["3:cardano"]
        self.assertEqual(s.why_not({"tokens": [(contract["rwt"], 0)]}, contract), "holds none of the watcher token")

    @unittest.skipUnless((ROOT / "state/ergo-scan/contracts.json").exists(), "no state/ in this copy")
    def test_saved_contracts_are_the_tested_ones(self):
        self.assertEqual((ROOT / "state/ergo-scan/contracts.json").read_bytes(), (FIXTURES / "contracts.json").read_bytes())


class Reading(ChainTest):
    def fill(self):
        c = self.chain
        self.t1 = c.trigger("11" * 32, 100, "1:cardano")
        c.pay(self.t1, 110, extra=[c.commit(s.event_id("11" * 32), "late", 101, "1:cardano")])
        self.t2 = c.trigger("22" * 32, 500, "2:binance", to="ergo", to_address="9user")
        c.pay(self.t2, 510, payment="", to="9user")
        self.t3 = c.trigger("33" * 32, 990)
        self.lone = c.commit("dd" * 32, "w0", 300)
        return c

    def test_whole_history(self):
        self.fill()
        with self.assertRaisesRegex(BadReply, "whole history from a node"):
            self.read(s.new_table(), self.explorer)
        a = self.read()
        t = a["triggers"]
        self.assertEqual({k: (x["contract"], x["spent"] and x["spent"]["kind"]) for k, x in t.items()},
                         {self.t1: ("1:cardano", "reward"), self.t2: ("2:binance", "reward"), self.t3: ("3:cardano", None)})
        self.assertEqual(t[self.t1]["spent"]["payment"], "f" * 64)
        self.assertEqual((t[self.t2]["spent"]["payment"], t[self.t2]["spent"]["outputs_to_recipient"]), ("", 1))
        self.assertEqual((t[self.t3]["amount"], t[self.t3]["bridge_fee"], t[self.t3]["watchers"]), ("5000", "10", 2))
        self.assertEqual(t[self.t3]["time"], 1_800_000_000 + 990 * 120)
        e = a["events"][t[self.t1]["event"]]
        self.assertEqual((len(e["merged"]), len(e["rewarded"]), e["boxes"]), (2, 1, []))
        self.assertEqual([b[1] for b in a["events"]["dd" * 32]["boxes"]], [self.lone])

    def test_node_leaves_out_unconfirmed_blocks(self):
        c = self.chain
        old = c.trigger("44" * 32, 900)
        c.pay(old, 995)
        c.trigger("55" * 32, 995)
        t = self.read(s.new_table(), self.node)
        self.assertEqual(list(t["triggers"]), [old])
        self.assertIsNone(t["triggers"][old]["spent"])
        c.tip = 1010
        self.read(t, self.node)
        self.assertEqual(len(t["triggers"]), 2)
        self.assertEqual(t["triggers"][old]["spent"]["height"], 995)

    def test_top_ups_give_what_one_whole_read_gives(self):
        for source in (self.explorer, self.node):
            with self.subTest(source.name):
                c = self.chain = Chain(tip=100)
                table, late = s.new_table(), 10
                boxes = []
                for step in range(12):
                    height = 90 + step * 25
                    boxes.append(c.trigger(h(step), height, watchers=3))
                    c.commit(s.event_id(h(step)), "slow", height + 1)
                    c.commit(h(f"alone {step}"), "w1", height)
                    if step >= 2:
                        c.pay(boxes[step - 2], height + 2)
                    c.tip = height + 5 + late
                    self.other_box(height + 5)      # so that the lists show a box at the height the read ends
                    if step == 0 and source is self.explorer:
                        table = self.read()
                    else:
                        self.read(table, source)
                    s.save(table, self.folder)
                    table = s.load(self.folder)
                c.tip -= late
                self.assertEqual(self.facts(table), self.facts(self.read()))
                self.assertGreater(sum(len(e["merged"]) for e in table["events"].values()), 20)

    def test_explorer_paging_over_many_pages(self):
        ids = {self.chain.trigger(h(i), 200 + i, commitments=False) for i in range(260)}
        code = [t for t in self.chain.contracts["templates"]["trigger"] if bytes.fromhex(self.chain.contracts["by_key"]["3:cardano"]["trigger_tree"]).endswith(t)][0]
        for low, hint, want in ((0, None, 260), (0, 260, 260), (0, 300, 260), (400, 255, 60), (455, 355, 5), (900, 260, 0)):
            rows, total = self.explorer.boxes(code, low, 1000, hint)
            self.assertEqual((sum(b["height"] >= low for b in rows), total), (want, 260))
            self.assertLessEqual({b["id"] for b in rows}, ids)
        table = self.read()
        self.calls.clear()
        self.chain.tip = 1001
        self.chain.commit(h("new"), "w1", 1001)
        self.read(table)
        self.assertIn(h("new"), table["events"])
        self.assertLess(self.hosts().count("api.ergoplatform.com"), 20)
        self.assertEqual(sum("/unspent/byAddress/" in url for url, *_ in self.calls), 9)

    def test_explorer_top_up_reads_commitments_of_the_newest_generation(self):
        table = self.read()
        self.chain.tip = 1100
        old, new = self.chain.commit(h("a"), "w", 1050, "2:cardano"), self.chain.commit(h("b"), "w", 1050)
        late = self.chain.trigger("c1" * 32, 1060, "1:ergo", commitments=False)
        self.read(table)
        self.assertEqual((set(table["events"]), set(table["triggers"])), ({h("a"), h("b")}, {late}))      # h("a") is found in its block
        self.assertEqual(self.got["missed"]["boxes"], [[1050, old]])
        self.no_blocks()
        self.chain = Chain()
        table = self.read()
        self.chain.tip = 1100
        old, new = self.chain.commit(h("a"), "w", 1050, "2:cardano"), self.chain.commit(h("b"), "w", 1050)
        self.read(table)
        self.assertEqual(set(table["events"]), {h("b")})
        self.assertIsNotNone(old and new)

    def test_paging_that_repeats_boxes_is_refused(self):
        for i in range(260):
            self.chain.trigger(h(i), 200 + i, commitments=False)
        template = [t for t in self.chain.contracts["templates"]["trigger"] if bytes.fromhex(self.chain.contracts["by_key"]["3:cardano"]["trigger_tree"]).endswith(t)][0]
        whole = lambda: self.explorer.boxes(template, 0, 1000)
        real = self.chain.explorer

        def repeats(url, body):     # the second page starts 20 boxes too early, as when boxes move while the list is read
            d = real(re.sub(r"offset=90\b", "offset=70", url), body)
            return d
        self.chain.explorer = repeats
        with self.assertRaisesRegex(BadReply, "does not join"):
            whole()

        def twice(url, body):       # one page holds a box twice, so another is missing
            d = real(url, body)
            if "/by" in url and len(d["items"]) > 9:
                d["items"][5] = d["items"][4]
            return d
        self.chain.explorer = twice
        with self.assertRaisesRegex(BadReply, "repeats a box"):
            whole()

        def short(url, body):
            d = real(url, body)
            if "/by" in url:
                d["items"] = d["items"][:50]
            return d
        self.chain.explorer = short
        with self.assertRaisesRegex(BadReply, "a page of 50 boxes"):
            whole()

    def test_explorer_boxes_of_replaced_blocks(self):
        """The list marks them mainChain false. The box itself, asked for by id, says whether the main chain has it."""
        c = self.chain
        t = self.read()
        c.tip = 1050
        good, marked, gone = (c.trigger(x * 32, 1040 + i) for i, x in enumerate(("a1", "a2", "a3")))
        c.pay(marked, 1045)     # so it is in no list of unspent boxes: the mark alone leads to it
        lone, lone_gone = c.commit(h("x"), "w", 1041), c.commit(h("y"), "w", 1041)
        real, c.off = c.explorer, {c.boxes[gone]["tx"], c.boxes[lone_gone]["tx"]}
        for k in c.txs[c.boxes[gone]["tx"]]["inputs"]:
            c.boxes[k]["spent"] = None

        def reply(url, body):
            d = real(url, body)
            for b in d.get("items", ()):
                if "/by" in url and b["boxId"] in (marked, gone, lone, lone_gone):
                    b["mainChain"] = False
            if url.endswith((gone, lone_gone)):
                d["mainChain"] = False
            return (404, b"no such transaction") if url.endswith(c.boxes[gone]["tx"]) else d
        c.explorer = reply
        self.read(t)
        self.assertEqual(set(t["triggers"]), {good, marked})
        self.assertIn(h("x"), t["events"])
        self.assertNotIn(h("y"), t["events"])
        c.tip = 1100
        self.read(t)
        self.assertEqual(set(t["triggers"]), {good, marked})

    def test_order_of_a_page_is_checked(self):
        for i in range(5):
            self.chain.trigger(h(i), 200 + i, commitments=False)
        real = self.chain.explorer

        def turned(url, body):
            d = real(url, body)
            if "/boxes/byErgoTree" in url:
                d["items"].reverse()
            return d
        self.chain.explorer = turned
        with self.assertRaisesRegex(BadReply, "not in the order"):
            self.explorer.boxes(self.template(), 0, 1000)

    def template(self, key="3:cardano"):
        tree = bytes.fromhex(self.chain.contracts["by_key"][key]["trigger_tree"])
        return [t for t in self.chain.contracts["templates"]["trigger"] if tree.endswith(t)][0]

    def test_boxes_up_to_late_blocks_below_the_window_are_listed(self):
        c = self.chain
        for i in range(100):
            c.trigger(h(i), 100 + i, commitments=False)
        late = c.trigger(h("late"), 990, created=900, commitments=False)
        for i in range(140):
            c.trigger(h(f"n{i}"), 980, created=950 if i < 30 else 980, commitments=False)
        rows, total = self.explorer.boxes(self.template(), 971, 1000, 241)
        self.assertEqual(total, 241)
        self.assertIn(late, {b["id"] for b in rows})

    def test_unspent_list_that_ends_early_is_refused(self):
        self.chain.trigger("a1" * 32, 900)
        real = self.chain.explorer
        self.chain.explorer = lambda u, b: {"items": [], "total": 1} if "/unspent/" in u else real(u, b)
        with self.assertRaisesRegex(BadReply, "unspent list ended with 0 of 1"):
            self.explorer.unspent(self.template(), lambda b: False)

    def test_empty_page_of_the_node_is_refused(self):
        for i in range(30):
            self.chain.commit(h(f"e{i}"), "w", 200 + i)
        real = self.chain.node

        def empty(url, body):
            return dict(real(url, body), items=[]) if "byTemplateHash" in url and len(self.calls) < 50 else real(url, body)
        self.chain.node = empty
        with self.assertRaisesRegex(BadReply, "empty page at offset 0 of 30"):
            self.read(source=self.node)

    def test_another_transaction_than_the_one_asked_for_is_refused(self):
        a, b = self.chain.trigger("a1" * 32, 900), self.chain.trigger("a2" * 32, 901)
        ids = [self.chain.boxes[k]["tx"] for k in (a, b)]
        real = self.chain.node
        self.chain.node = lambda u, body: real(u.replace(ids[0], ids[1]), body)
        with self.assertRaisesRegex(BadReply, "another transaction"):
            self.node.tx(ids[0])

    def test_transaction_that_does_not_spend_the_trigger_is_refused(self):
        a, b = self.chain.trigger("a1" * 32, 900), self.chain.trigger("a2" * 32, 901)
        self.chain.pay(a, 910)
        self.chain.boxes[a]["spent"] = self.chain.pay(b, 911)
        with self.assertRaisesRegex(BadReply, "said to spend it does not"):
            self.read()

    def test_node_list_that_ends_early_is_refused(self):
        for i in range(30):
            self.chain.commit(h(f"e{i}"), "w", 200 + i)
        real = self.chain.node

        def doubled(url, body):
            d = real(url, body)
            if "byTemplateHash" in url and d["items"]:
                d["items"][5] = d["items"][4]
            return d
        self.chain.node = doubled
        with self.assertRaisesRegex(BadReply, "29 of 30"):
            self.read(source=self.node)

    def test_node_list_pushed_down_while_read(self):
        with mock.patch.object(s, "NODE_PAGE", 10):
            for i in range(35):
                self.chain.commit(h(f"e{i}"), "w", 200 + i)
            real, pages = self.chain.node, []

            def grows(url, body):
                if "byTemplateHash" in url:
                    pages.append(url)
                    self.chain.commit(h(f"new{len(pages)}"), "w", 999)
                return real(url, body)
            self.chain.node = grows
            table = self.read(source=self.node)
            self.assertTrue({h(f"e{i}") for i in range(35)} <= set(table["events"]))

    def test_forged_boxes_at_a_trigger_address_do_not_count(self):
        c = self.chain
        other = CONTRACTS["by_key"]["2:cardano"]["rwt"]
        good = c.trigger("66" * 32, 700)
        forged = [c.trigger("66" * 32, 701, name="other token", token="ab" * 32, commitments=False),
                  c.trigger("66" * 32, 702, name="older rwt", token=other, commitments=False), c.trigger("66" * 32, 703, name="none", commitments=False),
                  c.trigger("66" * 32, 704, name="second place", commitments=False)]
        c.boxes[forged[2]]["tokens"] = []
        c.boxes[forged[3]]["tokens"] = [("ab" * 32, 1), (CONTRACTS["by_key"]["3:cardano"]["rwt"], 5)]
        t = self.read()
        self.assertEqual(list(t["triggers"]), [good])
        self.assertEqual({k: r["readable"] for k, r in t["rejected"].items()}, dict.fromkeys(forged, True))

    def test_hostile_registers_are_listed_never_dropped(self):
        c, data = self.chain, event_parts("77" * 32)
        cases = [{"R5": colls(data[:11])}, {"R5": coll(b"x")}, {"R5": "zz"}, {"R5": colls(data[:5] + [b"1"] + data[6:])}, {"R6": coll(b"\0" * 32)},
                 {"R7": "0400"}, {"R7": coll(b"1")}, {"R4": colls([b"x"])}, {"R5": "1a" + "ff" * 9 + "01"}]
        bad = [c.trigger("77" * 32, 700 + i, name=f"bad{i}", regs=r, commitments=False) for i, r in enumerate(cases)]
        # text no terminal should get, text that is not UTF-8, an amount at the top of the range
        odd = c.trigger(b"\x1b[31m\xff", 800, frm=b"\xfe\xff", to="ergo\n!!", amount=2 ** 64 - 1, commitments=False)
        lone = c.commit("88" * 32, "w", 801)
        c.boxes[lone]["regs"]["R5"] = coll(b"short")
        t = self.read()
        self.assertEqual({k for k, r in t["rejected"].items() if not r["readable"]}, {*bad, lone})
        row = t["triggers"][odd]
        self.assertEqual((row["from"], row["amount"], row["source_tx"]), ("hex:feff", str(2 ** 64 - 1), "hex:" + b"\x1b[31m\xff".hex()))
        self.assertEqual(row["event"], s.blake(b"\x1b[31m\xff"))
        s.save(t, self.folder)
        self.assertEqual(self.facts(s.load(self.folder)), self.facts(t))
        self.assertEqual(len((self.folder / "triggers.jsonl").read_bytes().splitlines()), 1)

    def test_two_triggers_for_one_event_are_both_kept(self):
        a = self.chain.trigger("99" * 32, 700, "2:cardano")
        b = self.chain.trigger("99" * 32, 800, "3:cardano")
        t = self.read()["triggers"]
        self.assertEqual({k: x["event"] for k, x in t.items()}, dict.fromkeys((a, b), s.event_id("99" * 32)))

    def test_new_contract_with_the_lock_wallet_is_reported_and_other_deployments_are_not(self):
        c = self.chain
        tree = CONTRACTS["by_key"]["3:cardano"]["trigger_tree"]
        nft = [x for x in s.split_tree(bytes.fromhex(tree))[0] if isinstance(x, str)][1]
        c.tx("new contract", 600, [], [dict(tree=tree.replace(nft, "ab" * 32), address="newaddress")])
        c.tx("other bridge", 601, [], [dict(tree=tree.replace(CONTRACTS["lock_hash"], "cd" * 32), address="elsewhere")])
        t = self.read()
        self.assertEqual(t["meta"]["unknown_contracts"], {"newaddress": {"boxes": {h("new contract/0"): 600}}})
        self.assertEqual((t["triggers"], self.got["other_deployments"]), ({}, 2))
        self.chain.tip = 2000
        self.read(t)
        self.assertEqual(t["meta"]["unknown_contracts"], {"newaddress": {"boxes": {h("new contract/0"): 600}}})

    def unknown(self, name, height):
        """A box at a contract with the lock wallet built in that is not in contracts.json. Returns its id."""
        tree = CONTRACTS["by_key"]["3:cardano"]["trigger_tree"]
        nft = [x for x in s.split_tree(bytes.fromhex(tree))[0] if isinstance(x, str)][1]
        self.chain.tx(name, height, [], [dict(tree=tree.replace(nft, "ab" * 32), address="newaddress")])
        return h(f"{name}/0")

    def test_the_boxes_of_an_unknown_contract_are_kept_over_many_runs(self):
        c = self.chain
        a, b = self.unknown("A", 960), self.unknown("B", 985)
        first = self.read()
        want = {"newaddress": {"boxes": {a: 960, b: 985}}}
        self.assertEqual(first["meta"]["unknown_contracts"], want)
        s.save(first, self.folder)
        for source in (self.node, self.explorer):
            table = s.load(self.folder)
            self.assertEqual(table["meta"]["unknown_contracts"], want)
            for tip in (1010, 1030, 1060):
                c.tip = tip
                self.read(table, source)
                self.assertEqual(table["meta"]["unknown_contracts"], want)
        d = self.unknown("D", 1055)
        c.tip = 1100
        self.read(table)
        self.assertEqual(table["meta"]["unknown_contracts"], {"newaddress": {"boxes": {a: 960, b: 985, d: 1055}}})

    def test_a_box_of_an_unknown_contract_goes_only_when_its_block_was_replaced(self):
        c = self.chain
        a, b, d = self.unknown("A", 960), self.unknown("B", 985), self.unknown("D", 990)
        table = self.read()
        # the list lacks one that is still in the chain, and one is in a later block now
        c.boxes[d]["height"] = c.txs[c.boxes[d]["tx"]]["height"] = 995
        real, c.tip = c.node, 1010
        c.node = lambda u, body: dict(real(u, body), items=[x for x in real(u, body)["items"] if x["boxId"] != b], total=real(u, body)["total"] - 1) if "byTemplateHash" in u and any(
            x["boxId"] == b for x in real(u, body)["items"]) else real(u, body)
        self.read(table, self.node)
        self.assertEqual(table["meta"]["unknown_contracts"], {"newaddress": {"boxes": {a: 960, b: 985, d: 995}}})
        c.node = real
        c.drop(980)
        self.read(table, self.node)
        self.assertEqual(table["meta"]["unknown_contracts"], {"newaddress": {"boxes": {a: 960}}})

    def test_an_unknown_contract_whose_boxes_are_all_gone_leaves_nothing(self):
        self.unknown("A", 985)
        table = self.read()
        self.chain.drop(980)
        self.chain.tip = 1010
        self.read(table, self.node)
        self.assertEqual(table["meta"]["unknown_contracts"], {})

    def test_an_unknown_contract_as_an_older_table_has_it(self):
        a, b = self.unknown("A", 960), self.unknown("B", 985)
        table = self.read()
        table["meta"]["unknown_contracts"] = {"newaddress": {"boxes": 2, "first_seen": a}}
        s.save(table, self.folder)
        table = s.load(self.folder)
        self.chain.tip = 1010
        self.read(table, self.node)
        self.assertEqual(table["meta"]["unknown_contracts"], {"newaddress": {"boxes": {a: None, b: 985}}})
        # the older table counted a box that it did not name: the address stays, whatever becomes of the one it did name
        self.chain.drop(950)
        self.read(table, self.node)
        self.assertEqual(table["meta"]["unknown_contracts"], {"newaddress": {"boxes": {a: None}}})

    def test_spend_that_is_not_a_reward(self):
        c = self.chain
        fraud_tree = "dd04"
        a, b, d = (c.trigger(x * 32, 700) for x in ("a1", "a2", "a3"))
        c.contracts["by_key"]["3:cardano"]["fraud_hash"] = s.blake(bytes.fromhex(fraud_tree))
        c.pay(a, 710, first=fraud_tree)
        c.pay(b, 711, first=USER_TREE)
        c.pay(d, 712, signed=False)
        t = self.read()["triggers"]
        self.assertEqual([t[k]["spent"]["kind"] for k in (a, b, d)], ["fraud", "other", "other"])
        self.assertIsNone(t[b]["spent"]["payment"])

    def test_amount_paid_to_an_ergo_recipient(self):
        c, tok = self.chain, "ee" * 32
        rows = {}
        for n, (target, outs) in enumerate(((tok, [(5, [(tok, 40)]), (6, [("ab" * 32, 9), (tok, 2)])]), (tok, [(1, [])]), ("erg", [(700, [(tok, 3)]), (1, [])]))):
            t = c.trigger(f"{n:02x}" * 32, 800 + n, to="ergo", to_address="9me", target=target)
            lock = c.box(h(f"lock {n}"), "cc03", h("genesis"), 1, address=LOCK)
            c.tx(f"reward {n}", 810 + n, [t, lock], [dict(tree=PERMIT_TREE, address="permit"), dict(tree="cc03", address=LOCK, tokens=[(tok, 10 ** 9)])]
                 + [dict(tree=USER_TREE, address="9me", value=v, tokens=k) for v, k in outs])
            rows[t] = ("42", "0", "701")[n]
        got = self.read()["triggers"]
        self.assertEqual({k: x["spent"]["paid_to_recipient"] for k, x in got.items()}, rows)


class TopUp(ChainTest):
    def test_replaced_blocks(self):
        c = self.chain
        old = c.trigger("a1" * 32, 900)
        stays, lost = c.trigger("a2" * 32, 960), c.trigger("a3" * 32, 990)
        c.pay(old, 991)
        c.pay(stays, 992)
        table = self.read()
        before = len(table["triggers"])
        self.assertEqual((before, table["triggers"][old]["spent"]["height"]), (3, 991))
        c.drop(980)
        c.tip = 1003
        new = c.trigger("a4" * 32, 1001)
        c.pay(stays, 1002, payment="e" * 64)
        self.read(table)
        self.assertEqual(set(table["triggers"]), {old, stays, new})
        self.assertIsNone(table["triggers"][old]["spent"])
        self.assertEqual(table["triggers"][stays]["spent"]["payment"], "e" * 64)
        self.assertEqual([t["box"] for t in self.got["gone"]], [lost])
        self.assertNotIn(s.event_id("a3" * 32), table["events"])
        self.assertEqual(self.facts(table), self.facts(self.read()))

    def test_chain_that_moves_between_two_requests_is_refused(self):
        c = self.chain
        t = c.trigger("a1" * 32, 990)
        real = c.explorer

        def moved(url, body):
            d = real(url, body)
            if "/transactions/" in url:
                d["inclusionHeight"] += 1
            return d
        c.explorer = moved
        table = s.new_table()
        with self.assertRaisesRegex(BadReply, "different heights"):
            self.read(table)
        self.assertEqual(table, s.new_table())
        self.assertIn(t, c.boxes)

    def test_source_behind_the_table_is_refused(self):
        table = self.read()
        self.chain.tip = 999
        with self.assertRaisesRegex(BadReply, "behind the table"):
            self.read(table)

    def test_empty_lists_are_refused_and_change_nothing(self):
        c = self.chain
        c.trigger("a1" * 32, 900)
        c.trigger("a1" * 32, 995, name="second")
        table = self.read()
        held, real = copy.deepcopy(table), c.explorer
        c.tip = 1010
        c.explorer = lambda u, b: {"items": [], "total": 0} if "?offset" in u else real(u, b)
        with self.assertRaisesRegex(BadReply, "a box list of 0 boxes|no box in a list"):
            self.read(table)
        self.assertEqual(table, held)

    def test_a_list_far_shorter_than_the_last_time_is_refused(self):
        for i in range(260):
            self.chain.trigger(h(i), 200 + i, commitments=False)
        code = Reading.template(self)
        self.assertEqual(len(self.explorer.boxes(code, 0, 1000, 360)[0]), 260)
        with self.assertRaisesRegex(BadReply, "260 boxes, 361 at the last read"):
            self.explorer.boxes(code, 0, 1000, 361)

    def test_a_list_that_ends_early_does_not_move_the_height_and_is_made_good(self):
        for blocks in (False, True):
            with self.subTest(blocks=blocks):
                c = self.chain = Chain()
                c.trigger("a1" * 32, 900)
                table = self.read()
                second = c.trigger("a1" * 32, 1005, name="second")
                c.pay(second, 1010)
                real = c.explorer

                def lagging(url, body):
                    boxes = c.boxes
                    c.boxes = {k: v for k, v in boxes.items() if v["height"] <= 940} if "?offset" in url else boxes
                    try:
                        return real(url, body)
                    finally:
                        c.boxes = boxes
                c.tip, c.explorer = 1200, lagging
                if blocks:
                    self.public = {}
                    self.read(table)
                    self.assertEqual((table["meta"]["scanned_to"], table["meta"]["chain_height"]), (1190, 1190))
                else:
                    self.no_blocks()
                    self.read(table)
                    self.assertEqual((table["meta"]["scanned_to"], table["meta"]["chain_height"]), (1000, 1190))
                    self.assertNotIn(second, table["triggers"])
                    c.tip, c.explorer = 1210, real
                    self.read(table)
                self.assertEqual(table["triggers"][second]["spent"]["height"], 1010)

    def test_a_box_below_the_height_of_the_table_that_a_list_shows_late_is_taken(self):
        c = self.chain
        c.trigger("a1" * 32, 900)
        second = c.trigger("a1" * 32, 995, name="second")
        c.pay(second, 1000)
        table, event = self.read(), s.event_id("a1" * 32)
        del table["triggers"][second]       # as if no list and no block had shown it
        for blocks in (True, False):
            for tip in (1009, 1200):
                with self.subTest(blocks=blocks, tip=tip):
                    held, c.tip, self.public = copy.deepcopy(table), tip, {}
                    if not blocks:
                        self.no_blocks()
                    self.read(held)
                    self.assertEqual((held["triggers"][second]["spent"]["height"], self.got["new_triggers"]), (1000, 1))
                    self.assertEqual(held["triggers"][second]["event"], event)

    def test_the_next_read_starts_at_the_newest_box_the_list_showed(self):
        c = self.chain
        for i in range(400):
            c.trigger(h(i), 201 + i, commitments=False)
        table = self.read()
        name = s.blake(Reading.template(self))
        self.assertEqual(table["meta"]["newest"], {name: 600})
        table["meta"]["totals"][name] += 60         # the last total counted boxes of replaced blocks too, so the read starts too far on
        missed = c.trigger(h("missed"), 620, commitments=False)
        c.pay(missed, 630)
        for i in range(150):
            c.trigger(h(f"n{i}"), 860, commitments=False)
        c.tip = 1010
        self.read(self.without_ids(table))
        self.assertIn(missed, table["triggers"])
        self.assertEqual((table["meta"]["newest"][name], table["meta"]["scanned_to"]), (860, 1000))

    def test_a_trigger_on_a_page_that_was_read_is_taken_whatever_its_height(self):
        c = self.chain
        c.trigger("a1" * 32, 900)
        table = self.read()
        second = c.trigger("a1" * 32, 700, name="second")
        c.pay(second, 705)
        self.read(self.without_ids(table))
        self.assertEqual(table["triggers"][second]["spent"]["height"], 705)
        self.assertEqual(self.got["new_triggers"], 1)

    def test_a_trigger_leaves_the_table_only_on_the_answer_to_its_own_id(self):
        c = self.chain
        c.trigger("a1" * 32, 900)
        lost = c.trigger("a2" * 32, 990)
        for source, late in ((self.explorer, 0), (self.node, 10)):
            c = self.chain = Chain(tip=1000)
            c.trigger("a1" * 32, 900)
            lost = c.trigger("a2" * 32, 990)
            table, real, name = self.read(), getattr(c, source.name), source.name
            if source is self.explorer:     # a table without block ids and without blocks to read: only the explorer's word
                self.without_ids(table)
                self.no_blocks()
            c.tip = 1001 + late
            answer = {}

            def without(url, body):
                if url.endswith(lost) and answer["is"] != "there":
                    return answer["is"]
                d = real(url, body)
                if "?offset" in url and any(b["boxId"] == lost for b in d["items"]):
                    d.update(items=[b for b in d["items"] if b["boxId"] != lost], total=d["total"] - 1)
                return d
            setattr(c, name, without)
            for answer["is"], error in (("there", "in the main chain"), ((500, b"down"), "HTTP 500"), ((403, b"no"), "HTTP 403")):
                held = copy.deepcopy(table)
                with self.subTest(name, answer=answer["is"]), self.assertRaisesRegex(ReaderError, error):
                    self.read(held, source)
                self.assertEqual(held, table)
            answer["is"] = (404, b"")
            self.read(table, source)
            self.assertEqual([(t["box"], t["replaced"]) for t in self.got["gone"]], [(lost, False)])
            self.assertNotIn(lost, table["triggers"])

    def test_table_box_off_the_main_chain_is_not_taken_as_unspent(self):
        c = self.chain
        old = c.trigger("a1" * 32, 800)
        table, real = self.read(), c.explorer

        def off(url, body):
            if "/unspent/" in url:
                return {"items": [], "total": 0}
            d = real(url, body)
            return dict(d, mainChain=False) if url.endswith(old) else d
        c.explorer = off
        with self.assertRaisesRegex(BadReply, "no longer in the main chain"):
            self.read(table)

    def test_unspent_lists_that_lack_an_unspent_box_are_refused(self):
        c = self.chain
        c.trigger("a1" * 32, 800)
        table, real = self.read(), c.explorer
        self.no_blocks()        # with the blocks read the run goes on: see ReadingBlocks
        c.explorer = lambda u, b: {"items": [], "total": 0} if "/unspent/byErgoTree" in u else real(u, b)
        with self.assertRaisesRegex(BadReply, "trigger box .* does not hold it"):
            self.read(copy.deepcopy(table))
        c.explorer = real
        c.commit(h("open"), "w", 700)
        table = self.read()
        c.explorer = lambda u, b: {"items": [], "total": 0} if "/unspent/byAddress" in u else real(u, b)
        with self.assertRaisesRegex(BadReply, "commitment box .* does not hold it"):
            self.read(table)

    def test_an_unspent_list_older_than_the_table_does_not_undo_a_spend(self):
        c = self.chain
        a = c.trigger("a1" * 32, 900)
        c.pay(a, 995)
        table, real = self.read(), c.explorer

        def older(url, body):
            if "/unspent/byErgoTree" in url:
                c.boxes[a]["spent"], spent = None, c.boxes[a]["spent"]
                try:
                    return real(url, body)
                finally:
                    c.boxes[a]["spent"] = spent
            return real(url, body)
        c.explorer = older
        self.read(table)
        self.assertEqual(table["triggers"][a]["spent"]["height"], 995)

    def second_from_open_commitments(self, output=None):
        """A trigger for a known event, made from commitments that are open in the table, with an old creation height, and spent."""
        c = self.chain
        event = s.event_id("a1" * 32)
        for i in range(400):
            c.trigger(h(i), 500 + i, commitments=False)
        c.trigger("a1" * 32, 950)
        open_ones = [c.commit(event, f"x{i}", 999) for i in range(2)]
        table = self.read()
        if output:
            c.tx("second", 1010, open_ones, [output])
            return table, None, event
        second = c.trigger("a1" * 32, 1010, name="second", commitments=False, created=600)
        tx = c.boxes[second]["tx"]
        c.txs[tx]["inputs"] = open_ones
        for k in open_ones:
            c.boxes[k]["spent"] = tx
        return table, second, event

    def test_a_trigger_the_lists_did_not_show_is_found_through_its_commitments(self):
        table, second, event = self.second_from_open_commitments()
        self.chain.pay(second, 1015)
        self.chain.tip = 1200
        self.no_blocks()        # else the blocks show it first
        self.read(table)
        self.assertEqual(table["triggers"][second]["spent"]["height"], 1015)
        self.assertEqual((self.got["found_by_commitments"], self.got["opened"]), (1, 1))
        self.assertEqual(sum(b[3] == table["triggers"][second]["tx"] for b in table["events"][event]["boxes"]), 2)     # stored: the next run takes it back if need be
        self.public = {}
        self.read(table)
        self.read(table)
        self.assertIn(second, table["triggers"])
        self.assertEqual((len(table["events"][event]["merged"]), table["events"][event]["returned"]), (4, []))

    def test_a_commitment_is_filed_as_returned_only_when_the_permit_came_back(self):
        for tree, returned, odd in ((PERMIT_TREE, 2, 0), (USER_TREE, 0, 1)):
            with self.subTest(tree):
                self.chain = Chain()
                table, _, event = self.second_from_open_commitments(dict(tree=tree))
                self.chain.tip = 1200
                self.other_box(1200)
                self.read(table)
                e = table["events"][event]
                self.assertEqual((len(e["returned"]), len(e["boxes"]), len(self.got["odd"])), (returned, 2 - returned, odd))

    def test_node_leaves_a_commitment_open_while_its_spend_is_not_confirmed(self):
        c = self.chain
        c.trigger("a1" * 32, 950)
        event = s.event_id("a1" * 32)
        x = c.commit(event, "x", 960)
        table = self.read()
        c.tip = 1050
        second = c.trigger("a1" * 32, 1045, name="second", commitments=False)
        c.txs[c.boxes[second]["tx"]]["inputs"] = [x]
        c.boxes[x]["spent"] = c.boxes[second]["tx"]
        self.read(table, self.node)
        self.assertEqual((len(table["triggers"]), [b[3] for b in table["events"][event]["boxes"]], table["events"][event]["returned"]), (1, [None], []))
        c.tip = 1055
        self.read(table, self.node)
        self.assertIn(second, table["triggers"])

    def test_a_top_up_keeps_the_record_of_the_full_read(self):
        self.chain.trigger("a1" * 32, 900)
        table = self.read()
        full = dict(table["meta"]["full_read"])
        self.assertEqual((full["source"], full["height"]), ("node", 1000))
        table["meta"]["contracts_note"] = "kept"
        self.chain.tip = 1100
        self.other_box(1100)
        self.read(table)
        self.assertEqual((table["meta"]["full_read"], table["meta"]["scanned_to"]), (full, 1090))
        self.assertEqual((table["meta"]["contracts_sha256"], table["meta"]["contracts_note"]), (CONTRACTS["sha256"], "kept"))

    def test_late_box_with_an_old_creation_height(self):
        """The explorer sorts by creation height: such a box is far from the end of its list."""
        c = self.chain
        for i in range(400):
            c.trigger(h(i), 300 + i, commitments=False)
        table = self.read()
        c.tip = 1100
        near = c.trigger("b1" * 32, 1090, created=1000)
        far = c.trigger("b2" * 32, 1091, created=310)
        self.read(table)
        self.assertEqual(self.got["new_triggers"], 2)
        self.assertEqual({near, far} - set(table["triggers"]), set())

    def test_source_that_fails_anywhere_changes_nothing(self):
        c = self.chain
        a = c.trigger("a1" * 32, 900)
        c.trigger("a2" * 32, 950)
        table = self.read()
        s.save(table, self.folder)
        files = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        c.tip = 1100
        c.trigger("a3" * 32, 1050)
        c.pay(a, 1060)
        real, n = c.explorer, 0
        self.calls.clear()
        self.read(copy.deepcopy(table))
        requests = self.hosts().count("api.ergoplatform.com")
        self.assertGreater(requests, 8)
        for stop in range(requests):
            for failure in (OSError("down"), (200, b""), (200, b'{"items":[]}'), (404, b"")):
                n = 0

                def fails(url, body):
                    nonlocal n
                    n += 1
                    return failure if n > stop else real(url, body)
                c.explorer = fails
                held = copy.deepcopy(table)
                with self.subTest(stop=stop, failure=failure), self.assertRaises(ReaderError):
                    self.read(held)
                self.assertEqual(held, table)
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, files)

    def test_commitments_the_explorer_shows_as_inputs_or_unspent(self):
        c = self.chain
        ids = [c.commit(h(f"open{i}"), "w", 100 + i) for i in range(15)]
        old = c.commit(h("old"), "w", 90, "2:cardano")
        above = c.commit(h("above"), "w", 995)
        table = self.read()
        c.tip = 1100
        c.tx("back", 1050, [ids[-1]], [dict(tree=PERMIT_TREE)])
        c.tx("old back", 1050, [old], [dict(tree=PERMIT_TREE)])
        c.tx("above back", 1051, [above], [dict(tree=PERMIT_TREE)])
        paid = c.trigger("a1" * 32, 1060, watchers=3)       # its commitments are made and spent between the two reads
        c.pay(paid, 1065, extra=[c.commit(s.event_id("a1" * 32), "slow", 1061)])
        self.read(table)
        self.assertEqual((self.got["looked_up"], self.got["not_asked"]), (2, 1))        # `above` too: its block still stands, so it is held
        spent = lambda e: [b[3] for b in table["events"][h(e)]["boxes"]]
        self.assertEqual([spent(e) for e in ("open14", "open3", "old", "above")], [[h("back")], [None], [h("old back")], [h("above back")]])
        self.assertEqual(self.got["missed"], {"boxes": [], "spends": [[1050, old]]})        # the lists do not cover the older contract
        self.assertEqual(s.commitments_of(table["events"][s.event_id("a1" * 32)]), 4)
        self.assertEqual({k: v for k, v in table["triggers"].items()}, self.read()["triggers"])


class ReadingBlocks(ChainTest):
    """An explorer run reads each block above the table's height, and only that moves the height."""

    def start(self):
        """A table read to height 1000, with one paid trigger."""
        self.first = self.chain.trigger("a1" * 32, 900)
        self.chain.pay(self.first, 910)
        return self.read()

    def refused(self, table, message):
        held = copy.deepcopy(table)
        with self.assertRaisesRegex(ReaderError, message):
            self.read(table)
        self.assertEqual(table, held)

    def test_a_bridge_at_rest_is_read_to_the_tip_less_ten(self):
        table = self.start()
        for tip in (1041, 1041, 1050, 1300):
            before, self.chain.tip = table["meta"]["scanned_to"], tip
            self.calls.clear()
            self.read(table)
            meta, ids = table["meta"], [d["id"] for d in self.chain.headers()]
            self.assertEqual((meta["scanned_to"], meta["chain_height"], self.got["blocks"]["stopped"]), (tip - 10, tip - 10, None))
            self.assertEqual((meta["scanned_to_id"], meta["scanned_to_time"]), (ids[tip - 10], self.chain.block_time(tip - 10)))
            self.assertEqual(meta["block_ids"], [[n, ids[n]] for n in range(tip - 40, tip - 9)])
            self.assertEqual([r[0] for r in self.got["blocks"]["rows"]], list(range(before + 1, tip - 9)))
            self.assertEqual([self.hosts().count(x.split("/")[2]) for x in s.PUBLIC_NODES], [2 + tip - 10 - before, 2, 1, 1])     # each is asked for its height
            self.assertTrue(all(body is None for _, body, *_ in self.calls))
            s.save(table, self.folder)
            table = s.load(self.folder)

    def test_a_trigger_made_and_spent_between_two_top_ups_that_no_list_shows(self):
        c = self.chain
        self.start()
        for i in range(400):
            c.trigger(h(i), 500 + i, commitments=False)
        table = self.read()
        c.tip = 1100
        second = c.trigger("a1" * 32, 1050, name="second", created=600, watchers=3)
        c.pay(second, 1060)
        self.no_blocks()
        lists_only = self.read(copy.deepcopy(table))
        self.assertNotIn(second, lists_only["triggers"])      # what the explorer's lists alone give
        self.public = {}
        self.read(table)
        self.assertEqual((table["triggers"][second]["spent"]["height"], table["triggers"][second]["event"]), (1060, s.event_id("a1" * 32)))
        self.assertIn([1050, second], self.got["missed"]["boxes"])
        self.assertEqual(s.commitments_of(table["events"][s.event_id("a1" * 32)]), 5)
        self.assertEqual(self.facts(table)[0], self.facts(self.read())[0])

    def test_spends_no_list_shows(self):
        c, table = self.chain, self.start()
        t, lone = c.trigger("a2" * 32, 950), c.commit(h("x"), "w", 960)
        table = self.read()
        c.tip = 1100
        c.pay(t, 1050)
        c.tx("back", 1051, [lone], [dict(tree=PERMIT_TREE)])
        real = c.explorer

        def stale(url, body):       # every answer of the explorer about these two boxes still calls them unspent
            d = real(url, body)
            for b in d.get("items", [d]) if isinstance(d, dict) else ():
                if b.get("boxId") in (t, lone):
                    b["spentTransactionId"] = None
            if "/unspent/" in url and "offset=0" in url and any(m in url for m in (hashlib.sha256(Reading.template(self)).hexdigest(), CONTRACTS["by_key"]["3:cardano"]["commitment"])):
                d["items"].append(real(f"https://x/api/v1/boxes/{t if 'Template' in url else lone}", None) | {"spentTransactionId": None})
                d["total"] += 1
            return d
        c.explorer = stale
        self.read(table)
        self.assertEqual(table["triggers"][t]["spent"]["height"], 1050)
        self.assertEqual(table["events"][h("x")]["boxes"][0][3], h("back"))
        self.assertEqual(self.got["missed"], {"boxes": [], "spends": [[1050, t], [1051, lone]]})
        self.assertEqual(self.got["opened"], 1)

    def test_a_commitment_made_and_returned_between_two_top_ups(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        k = c.commit(h("x"), "w", 1050)
        c.tx("back", 1055, [k], [dict(tree=PERMIT_TREE)])
        self.read(table)
        self.assertEqual([b[1:] for b in table["events"][h("x")]["boxes"]], [[k, 1050, h("back")]])

    def test_what_is_found_in_a_block_is_judged_like_a_listed_box(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        forged = c.trigger("a3" * 32, 1050, name="forged", token="ab" * 32, commitments=False)
        broken = c.trigger("a4" * 32, 1051, name="broken", regs={"R5": "zz"}, commitments=False)
        lone = c.commit(h("x"), "w", 1052)
        c.boxes[lone]["regs"]["R5"] = coll(b"short")
        tree = CONTRACTS["by_key"]["3:cardano"]["trigger_tree"]
        c.tx("new contract", 1053, [], [dict(tree="aa" * 9 + CONTRACTS["lock_hash"], address="newaddress")])
        self.assertIn(CONTRACTS["lock_hash"], tree)
        self.hide(forged, broken, lone)
        self.read(table)
        self.assertEqual({k: r["readable"] for k, r in table["rejected"].items()}, {forged: True, broken: False, lone: False})
        self.assertEqual(table["meta"]["unknown_contracts"], {"newaddress": {"boxes": {h("new contract/0"): 1053}}})
        self.assertEqual(len(self.got["missed"]["boxes"]), 4)
        c.tip = 1200
        self.read(table)
        self.assertEqual((len(table["rejected"]), self.got["missed"]["boxes"]), (3, []))

    def test_a_listed_box_is_not_called_missed(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        c.pay(c.trigger("a3" * 32, 1050), 1060)
        c.trigger("a4" * 32, 1050, name="forged", token="ab" * 32, commitments=False)
        nft = [x for x in s.split_tree(bytes.fromhex(CONTRACTS["by_key"]["3:cardano"]["trigger_tree"]))[0] if isinstance(x, str)][1]
        c.tx("new contract", 1055, [], [dict(tree=CONTRACTS["by_key"]["3:cardano"]["trigger_tree"].replace(nft, "ab" * 32), address="newaddress")])
        self.read(table)
        self.assertEqual(self.got["missed"], {"boxes": [], "spends": []})
        self.assertEqual(table["meta"]["unknown_contracts"], {"newaddress": {"boxes": {h("new contract/0"): 1055}}})

    def test_a_box_of_a_block_that_the_explorer_does_not_have_or_has_otherwise_is_refused(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        k = c.trigger("a2" * 32, 1050, commitments=False)
        self.hide(k)
        shown = c.explorer
        for change, message in ((lambda d: (404, b"none"), "makes bridge box .* does not have it"), (lambda d: dict(d, mainChain=False), "does not have it"),
                                (lambda d: dict(d, settlementHeight=1049), "the explorer and the block at height 1050 differ"),
                                (lambda d: dict(d, transactionId=h("z")), "differ"), (lambda d: dict(d, ergoTree=USER_TREE), "differ")):
            c.explorer = lambda u, b, change=change: change(shown(u, b)) if u.endswith(k) else shown(u, b)
            with self.subTest(message):
                self.refused(table, message)

    def test_a_box_or_a_spend_that_its_block_does_not_hold_is_refused(self):
        for what, message in (("trigger", "box .* has it at height 1050, and the block there does not make it"), ("commitment", "commitment box .* at height 1050, and the block"),
                              ("spend", "differ on the transaction that spent it"), ("forged", "at height 1050, and the block there")):
            with self.subTest(what):
                c = self.chain = Chain()
                table = self.start()
                old = c.trigger("a2" * 32, 950, commitments=False)
                table = self.read()
                c.tip = 1100
                if what == "commitment":
                    c.off = {c.boxes[c.commit(h("x"), "w", 1050)]["tx"]}
                elif what == "spend":
                    c.off = {c.pay(old, 1050)}
                else:
                    c.off = {c.boxes[c.trigger("a3" * 32, 1050, commitments=False, token="ab" * 32 if what == "forged" else None)]["tx"]}
                self.refused(table, message)

    def test_a_spend_by_another_transaction_than_the_explorer_says_is_refused(self):
        c, table = self.chain, self.start()
        t = c.trigger("a2" * 32, 950, commitments=False)
        table = self.read()
        c.tip = 1100
        c.pay(t, 1050)
        other = c.tx("other", 1051, [], [dict(tree=USER_TREE)])
        c.txs[other]["inputs"], c.txs[c.boxes[t]["spent"]]["inputs"] = c.txs[c.boxes[t]["spent"]]["inputs"], [t, c.box(h("more"), "cc03", h("genesis"), 1, address=LOCK)]
        self.refused(table, "differ on the transaction that spent it")

    def test_a_spend_of_a_block_that_the_explorer_has_at_another_height_is_refused(self):
        c = self.chain
        self.start()
        t = c.trigger("a2" * 32, 950)
        table = self.read()
        c.tip = 1100
        spend = c.pay(t, 1050)
        self.hide(spends=[t])
        shown = c.explorer
        c.explorer = lambda u, b: dict(shown(u, b), inclusionHeight=1049) if u.endswith(spend) else dict(shown(u, b), spentTransactionId=None) if u.endswith(t) else shown(u, b)
        self.refused(table, "give a spend different heights")

    def test_the_commitments_of_a_trigger_found_in_a_block_come_with_it(self):
        """Also one that is older than the blocks read and that the table does not have."""
        c, table = self.chain, self.without_ids(self.start())
        old = c.commit(s.event_id("a2" * 32), "slow", 940, "2:cardano")
        c.tip = 1100
        t = c.trigger("a2" * 32, 1050)
        c.txs[c.boxes[t]["tx"]]["inputs"].append(old)
        c.boxes[old]["spent"] = c.boxes[t]["tx"]
        self.hide(t)
        self.read(table)
        self.assertIn([1050, t], self.got["missed"]["boxes"])
        self.assertEqual(s.commitments_of(table["events"][s.event_id("a2" * 32)]), 3)

    def test_replaced_blocks_are_read_again_from_the_last_one_that_stands(self):
        c, table = self.chain, self.start()
        self.read(table)
        for forked in (999, 985, 970):
            with self.subTest(forked=forked):
                c.tip, c.fork, c.forked = 1050, 2 + forked, forked
                t = copy.deepcopy(table)
                self.read(t)
                self.assertEqual((self.got["blocks"]["from"], t["meta"]["scanned_to"], t["meta"]["scanned_to_id"]), (forked + 1, 1040, c.headers()[1040]["id"]))
        c.forked = 969
        self.refused(table, "height 1000 was replaced, and so were the 30 before it: read the whole history again with --full")

    def test_a_trigger_of_a_replaced_block_goes_and_the_new_one_comes(self):
        c, table = self.chain, self.start()
        lost, spent = c.trigger("a2" * 32, 995), c.trigger("a3" * 32, 940)
        lone = c.commit(h("x"), "w", 940)
        c.pay(spent, 994)
        c.tx("back", 994, [lone], [dict(tree=PERMIT_TREE)])
        table = self.read()
        c.drop(990)
        c.tip, c.fork, c.forked = 1050, 2, 990
        new = c.trigger("a4" * 32, 1001)
        c.pay(spent, 1002, payment="e" * 64)
        c.tx("back again", 1003, [lone], [dict(tree=PERMIT_TREE)])
        self.read(table)
        self.assertEqual((set(table["triggers"]), table["triggers"][spent]["spent"]["height"]), ({self.first, spent, new}, 1002))
        self.assertEqual([(t["box"], t["replaced"]) for t in self.got["gone"]], [(lost, True)])
        self.assertEqual(table["events"][h("x")]["boxes"][0][3], h("back again"))

    def test_replaced_blocks_that_cannot_be_read_are_refused(self):
        c, table = self.chain, self.start()
        c.tip, c.fork, c.forked = 1050, 2, 990
        gone = c.headers()[995]["id"]
        self.public = dict.fromkeys(s.PUBLIC_NODES, lambda u, b: (404, b"none") if gone in u else c.block(u, b))
        self.refused(table, "blocks above height 990 were replaced, and the new ones could not be read")

    def test_a_long_gap_is_read_in_steps(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        late = c.trigger("a2" * 32, 1070)
        with mock.patch.object(s, "BLOCK_LIMIT", 40):
            for height, stopped in ((1040, "one run reads at most 40 blocks"), (1080, "one run reads at most 40 blocks"), (1090, None), (1090, None)):
                self.read(table)
                self.assertEqual((table["meta"]["scanned_to"], table["meta"]["chain_height"], self.got["blocks"]["stopped"]), (height, 1090, stopped))
                self.assertEqual(table["meta"]["scanned_to_id"], c.headers()[height]["id"])
                self.assertIn(late, table["triggers"])      # what the lists show is taken at once
        self.assertEqual(self.facts(table)[0], self.facts(self.read())[0])

    def test_a_node_that_fails_is_replaced_by_the_next_and_the_height_is_that_of_the_last_block_read(self):
        c, table = self.chain, self.start()
        c.tip = 1050
        stop = c.headers()[1020]["id"]
        fails = lambda u, b: OSError("down") if stop in u else c.block(u, b)
        self.public = {s.PUBLIC_NODES[0]: fails}
        t = self.read(copy.deepcopy(table))
        self.assertEqual((t["meta"]["scanned_to"], self.got["blocks"]["stopped"]), (1040, None))
        self.assertEqual({r[6] for r in self.got["blocks"]["rows"]}, set(s.PUBLIC_NODES[:2]))
        self.public = dict.fromkeys(s.PUBLIC_NODES, fails)
        self.read(table)
        self.assertEqual((table["meta"]["scanned_to"], table["meta"]["scanned_to_id"], table["meta"]["chain_height"]), (1019, c.headers()[1019]["id"], 1040))
        self.assertRegex(self.got["blocks"]["stopped"], "^block 1020: .*down")
        self.public = {}
        self.read(table)
        self.assertEqual((self.got["blocks"]["from"], table["meta"]["scanned_to"]), (1020, 1040))

    def test_without_two_agreeing_nodes_the_height_stays(self):
        c, table = self.chain, self.start()
        c.tip = 1050
        fork, other = Chain(tip=1050), Chain(tip=1050)
        other.fork, other.forked = 7, 5
        behind = Chain(tip=999)
        a, b, d, e = s.PUBLIC_NODES
        down = lambda u, b: OSError("down")
        for public, message in (({a: down, b: down, d: down}, "fewer than two public nodes answer"), ({b: fork.block, d: other.block, e: down}, "two public nodes give different blocks at height 1040"),
                                ({b: behind.block, d: down, e: down}, "at height 999, behind the table at 1000"),
                                ({a: down, b: down, d: lambda u, x: {"network": "testnet", "fullHeight": 1050}}, "not a mainnet node")):
            self.public = public
            with self.subTest(message):
                t = self.read(copy.deepcopy(table))
                self.assertRegex(self.got["blocks"]["stopped"], message)
                self.assertEqual(t["meta"]["chain_height"], 1040)
                self.assertEqual({k: t["meta"][k] for k in ("scanned_to", "scanned_to_id", "block_ids")}, {k: table["meta"][k] for k in ("scanned_to", "scanned_to_id", "block_ids")})
        self.public = {a: down}
        self.read(table)
        self.assertEqual((table["meta"]["scanned_to"], self.got["blocks"]["nodes"]), (1040, [b, d]))
        self.assertEqual([n for n, _ in self.got["blocks"]["dropped"]], [a])

    def test_the_lower_of_two_nodes_counts_and_a_slower_one_takes_nothing_back(self):
        c, table = self.chain, self.start()
        c.tip = 1050
        slow = lambda u, b: {"network": "mainnet", "fullHeight": tip} if u.endswith("/info") else c.block(u, b)
        self.public = {s.PUBLIC_NODES[1]: slow}
        for tip, height in ((1045, 1035), (1040, 1035), (1039, 1040)):      # more than 10 behind the others: not used
            self.read(table)
            self.assertEqual((table["meta"]["scanned_to"], table["meta"]["chain_height"], self.got["blocks"]["stopped"]), (height, height, None))

    def test_headers_that_do_not_hold_together_are_refused(self):
        rows = self.chain.headers()
        cases = [("the id is not the hash", lambda d: [dict(x, timestamp=x["timestamp"] + 1) if x["height"] == 995 else x for x in d]),
                 ("not the headers 990 to 1000", lambda d: d[:-1]), ("not the headers", lambda d: d[1:]), ("not the headers", lambda d: []),
                 ("unexpected shape", lambda d: [dict(x, powSolutions=None) for x in d]), ("nBits", lambda d: [dict(x, nBits=2 ** 40) for x in d])]

        def other_parent(d):
            x = dict(d[5], parentId="44" * 32)
            return d[:5] + [dict(x, id=s.header_id(x))] + d[6:]
        cases.append(("do not follow each other", other_parent))
        for message, change in cases:
            self.public = {s.PUBLIC_NODES[0]: lambda u, b, change=change: change(rows[990:1001])}
            with self.subTest(message), self.assertRaisesRegex(BadReply, message):
                s.read_headers(s.PUBLIC_NODES[0], 990, 1000)
        self.public = {}
        self.assertEqual([x["id"] for x in s.read_headers(s.PUBLIC_NODES[0], 990, 1000)], [x["id"] for x in rows[990:1001]])

    def test_a_block_with_a_transaction_left_out_is_refused(self):
        c, table = self.chain, self.start()
        c.tip = 1050
        c.trigger("a2" * 32, 1020, commitments=False)
        block = c.headers()[1020]["id"]

        def short(url, body):
            d = c.block(url, body)
            return dict(d, transactions=d["transactions"][:-1]) if block in url else d
        self.public = dict.fromkeys(s.PUBLIC_NODES, short)
        self.read(table)
        self.assertRegex(self.got["blocks"]["stopped"], "block 1020: not all of its transactions")
        self.assertEqual(table["meta"]["scanned_to"], 1019)

    def test_a_table_from_before_the_block_reads(self):
        """Read again from REREAD below its height, or from the height of the full read from a node."""
        c, table = self.chain, self.without_ids(self.start())
        c.tip = 1050
        t = self.read(copy.deepcopy(table))
        self.assertEqual((self.got["blocks"]["from"], t["meta"]["scanned_to"], len(t["meta"]["block_ids"])), (971, 1040, 31))
        table["meta"]["full_read"]["height"] = 850
        t = self.read(copy.deepcopy(table))
        self.assertEqual((self.got["blocks"]["from"], t["meta"]["scanned_to"]), (851, 1040))
        self.assertEqual(self.facts(t), self.facts(self.read_to(1040)))       # the commitments of heights 851 to 970 are not taken twice
        for change in (dict(source="explorer"), dict(height=280)):
            x = copy.deepcopy(table)
            x["meta"]["full_read"].update(change)
            self.read(x)
            self.assertEqual(self.got["blocks"]["from"], 971)
        self.no_blocks()
        self.read(table)
        self.assertEqual((table["meta"]["scanned_to"], "scanned_to_id" in table["meta"]), (1000, False))

    def read_to(self, height):
        tip, self.chain.tip = self.chain.tip, height
        try:
            return self.read()
        finally:
            self.chain.tip = tip

    def test_a_first_step_that_ends_below_the_height_moves_nothing(self):
        c, table = self.chain, self.without_ids(self.start())
        c.tip = 1050
        stop = c.headers()[980]["id"]
        self.public = dict.fromkeys(s.PUBLIC_NODES, lambda u, b: OSError("down") if stop in u else c.block(u, b))
        self.read(table)
        self.assertEqual((table["meta"]["scanned_to"], "scanned_to_id" in table["meta"], table["meta"]["chain_height"]), (1000, False, 1040))
        self.assertIsNotNone(self.got["blocks"]["stopped"])

    # -- what the table holds up to a block that still stands
    def off(self, answer, *ids):
        """The explorer's answer to the id of a box is `answer` of the true one, and no list shows it."""
        self.hide(*ids)
        shown = self.chain.explorer
        self.chain.explorer = lambda u, b: answer(shown(u, b)) if u.endswith(ids) else shown(u, b)
        return shown

    def test_a_trigger_in_a_block_that_stands_is_not_taken_away_by_the_explorer(self):
        for spent in (True, False):
            for name, answer in (("404", lambda d: (404, b"none")), ("mainChain false", lambda d: dict(d, mainChain=False))):
                with self.subTest(name, spent=spent):
                    c = self.chain = Chain()
                    self.start()
                    k = c.trigger("a1" * 32, 990, name="second", commitments=False)
                    if spent:
                        c.pay(k, 995)
                    table = self.read()
                    c.tip = 1050
                    healed = self.off(answer, k)
                    if spent:
                        self.read(table)
                        self.assertEqual((self.got["gone"], table["meta"]["scanned_to"]), ([], 1040))
                        self.assertEqual(table["triggers"][k]["spent"]["height"], 995)
                    else:       # what the explorer does not have it cannot call unspent either: nothing changes until it has the box
                        self.refused(table, "404|no longer in the main chain")
                    c.explorer = healed
                    for tip in (1051, 1300):        # its lists still lack the box
                        c.tip = tip
                        self.read(table)
                        self.assertIn(k, table["triggers"])
                        self.assertEqual((table["meta"]["scanned_to"], self.got["gone"]), (tip - 10, []))

    def test_a_trigger_above_the_last_block_read_goes_when_its_id_is_not_in_the_main_chain(self):
        c, table = self.chain, self.start()
        c.tip = 1050
        k = c.trigger("a2" * 32, 1045, commitments=False)
        self.read(table)
        self.assertIn(k, table["triggers"])
        self.off(lambda d: (404, b"none"), k)
        c.off = {c.boxes[k]["tx"]}
        c.tip = 1070
        self.read(table)
        self.assertNotIn(k, table["triggers"])
        self.assertEqual([(t["box"], t["replaced"]) for t in self.got["gone"]], [(k, False)])

    def test_only_a_box_at_a_replaced_height_goes_because_of_the_replacement(self):
        c, table = self.chain, self.start()
        c.tip = 1050
        read, listed = c.trigger("a2" * 32, 1035, commitments=False), c.trigger("a3" * 32, 1045, commitments=False)
        self.read(table)        # to 1040: the second is known from the lists only
        c.drop(1030)
        c.tip, c.fork, c.forked = 1070, 2, 1030
        self.read(table)
        self.assertEqual({t["box"]: t["replaced"] for t in self.got["gone"]}, {read: True, listed: False})

    def unspent_by_id(self, *ids):
        """Every answer of the explorer calls these boxes unspent."""
        self.hide(spends=ids)
        shown = self.chain.explorer
        self.chain.explorer = lambda u, b: dict(shown(u, b), spentTransactionId=None) if u.endswith(ids) else shown(u, b)

    def test_a_spend_read_in_a_block_stays_while_the_explorer_calls_the_box_unspent(self):
        c = self.chain
        self.start()
        k = c.trigger("a2" * 32, 950)
        table = self.read()
        c.tip = 1100
        c.pay(k, 1075)
        self.unspent_by_id(k)
        self.read(table)
        self.assertEqual(self.got["missed"]["spends"], [[1075, k]])
        for tip, public in ((1101, True), (1200, True), (1210, False)):
            c.tip = tip
            if not public:
                self.no_blocks()
            self.read(table)
            self.assertEqual((table["triggers"][k]["spent"]["height"], table["meta"]["scanned_to"]), (1075, 1190 if tip > 1200 else tip - 10))

    def test_what_only_the_blocks_showed_does_not_stop_the_next_runs(self):
        for at in (1075, 1050):
            with self.subTest(at):
                c, self.public = Chain(), {}
                self.chain = c
                table = self.start()
                c.tip = 1100
                k, lone = c.trigger("a2" * 32, at, commitments=False), c.commit(h("x"), "w", at)
                self.hide(k, lone)
                self.read(table)
                self.assertEqual({x for _, x in self.got["missed"]["boxes"]}, {k, lone})
                for tip in (1100, 1101, 1200, 2000):
                    c.tip = max(tip, table["meta"]["scanned_to"] + 10)
                    self.read(table)
                    self.assertEqual((table["triggers"][k]["spent"], table["meta"]["scanned_to"], self.got["blocks"]["stopped"]), (None, min(tip - 10, 1910), None if tip < 2000 else "one run reads at most 720 blocks"))
                    self.assertEqual(table["events"][h("x")]["boxes"][0][1:], [lone, at, None])
                self.public, c.tip = {}, 2010
                c.pay(k, 1995)
                self.read(table)
                self.assertEqual(table["triggers"][k]["spent"]["height"], 1995)
                self.no_blocks()        # then the lists are all there is, and one that lacks a box is refused
                second = c.trigger("a3" * 32, 2000, commitments=False)
                c.tip = 2015
                self.public = {}
                self.read(table)
                self.assertIn(second, table["triggers"])
                self.hide(second)
                self.no_blocks()
                self.refused(table, "trigger box .* does not hold it, and no block could be read: fewer than two public nodes")

    def test_a_trigger_above_the_blocks_that_the_lists_no_longer_show(self):
        c, table = self.chain, self.start()
        c.tip = 1050
        k = c.trigger("a2" * 32, 1045, commitments=False)
        self.read(table)        # from the lists, its block is not read yet
        self.hide(k)
        with mock.patch.dict(self.public, dict.fromkeys(s.PUBLIC_NODES, lambda u, b: OSError("down"))):
            self.refused(table, "the list that must hold it does not, and no block could be read")
        c.tip = 1070
        self.read(table)
        self.assertEqual((table["meta"]["scanned_to"], table["triggers"][k]["height"]), (1060, 1045))

    def test_a_spend_the_explorer_puts_into_a_block_that_an_earlier_run_read(self):
        """A trigger: refused. A commitment: not stored. In heights that no node showed, the explorer is all there is."""
        c = self.chain
        self.start()
        k, lone = c.trigger("a2" * 32, 950, commitments=False), c.commit(h("x"), "w", 950)
        table = self.read()
        c.off = {c.tx("back", 990, [lone], [dict(tree=PERMIT_TREE)])}
        c.tip = 1050
        self.read(table)
        self.assertEqual((table["events"][h("x")]["boxes"][0][3], self.got["denied"]), (None, [[990, lone, h("back")]]))
        c.off.add(c.pay(k, 991))
        self.refused(table, "differ on the transaction that spent it")
        table["meta"]["lists_only"] = [980, 1000]
        self.read(table)
        self.assertEqual((table["triggers"][k]["spent"]["height"], table["events"][h("x")]["boxes"][0][3]), (991, h("back")))

    def test_a_spend_of_a_commitment_that_its_block_does_not_hold_is_not_stored(self):
        for first in ("blocks", "no blocks"):
            with self.subTest(first):
                c = self.chain = Chain()
                self.start()
                lone, other = c.commit(h("x"), "w", 950), c.commit(h("y"), "w", 950)
                table, self.public = self.read(), {}
                c.tip = 1100
                c.off = {c.tx("back", 1050, [lone], [dict(tree=PERMIT_TREE)])}
                c.tx("true back", 1051, [other], [dict(tree=PERMIT_TREE)])
                if first == "no blocks":        # a spend above the last block read is not stored: nothing could take it back later
                    self.no_blocks()
                    self.read(table)
                    self.assertEqual((table["events"][h("x")]["boxes"][0][3], table["events"][h("y")]["boxes"][0][3], self.got["denied"]), (None, None, []))
                    self.public = {}
                for tip in (1100, 1101, 1300):
                    c.tip = tip
                    self.read(table)
                    self.assertEqual((table["events"][h("x")]["boxes"][0][3], table["events"][h("y")]["boxes"][0][3]), (None, h("true back")))
                    self.assertEqual((self.got["denied"], table["meta"]["scanned_to"]), ([[1050, lone, h("back")]], tip - 10))

    def test_a_commitment_that_a_reward_does_not_spend_in_its_block_stays_open(self):
        c, table = self.chain, self.start()
        lone = c.commit(h("x"), "w", 950)
        table = self.read()
        c.tip = 1100
        paid = c.trigger("a2" * 32, 1050, commitments=False)
        reward = c.pay(paid, 1060)
        c.headers()
        real = c.explorer

        def more(url, body):        # the explorer's reward transaction has one input more than the block's
            if url.endswith(reward):
                c.txs[reward]["inputs"].append(lone)
                try:
                    return real(url, body)
                finally:
                    c.txs[reward]["inputs"].pop()
            return real(url, body)
        c.explorer = more
        self.read(table)
        self.assertEqual((table["events"][h("x")]["boxes"][0][3], self.got["denied"]), (None, [[1060, lone, reward]]))

    def test_a_stored_spend_of_a_commitment_is_not_changed_by_what_the_explorer_says_later(self):
        c = self.chain
        self.start()
        lone = c.commit(h("x"), "w", 950)
        c.tx("back", 990, [lone], [dict(tree=PERMIT_TREE)])
        table = self.read()
        c.tip = 1100
        k = c.trigger("a2" * 32, 1095, commitments=False)
        c.txs[c.boxes[k]["tx"]]["inputs"].append(lone)      # above the last block read
        self.read(table)
        self.assertIn(k, table["triggers"])
        self.assertEqual(table["events"][h("x")]["boxes"][0][3], h("back"))

    # -- nodes
    def test_one_bad_node_does_not_stop_the_reading(self):
        a, b, d, e = s.PUBLIC_NODES
        c, first = self.chain, self.start()
        at = lambda tip: lambda u, x: {"network": "mainnet", "fullHeight": tip} if u.endswith("/info") else c.block(u, x)
        fork = Chain(tip=1700)
        no_slice = lambda u, x: (404, b"no") if "chainSlice" in u else c.block(u, x)
        for name, bad, answer, why, pair in (
                ("behind the table", b, at(990), "at height 990, behind the table at", [a, d]), ("stalled", b, at(1003), "at height 1003, (and others|behind)", [a, d]),
                ("another chain", b, fork.block, "gives another block at height .* than https://node.ergo.watch", [a, d]), ("another chain, first", a, fork.block, "gives another block at height .* than", [b, d]),
                ("no chainSlice, first", a, no_slice, "HTTP 404", [b, d]), ("no chainSlice, second", b, no_slice, "HTTP 404", [a, d]),
                ("far ahead", a, at(10 ** 7), None, [a, b]), ("far ahead, third", d, at(10 ** 7), None, [a, b])):
            self.public, table = {bad: answer}, copy.deepcopy(first)
            for tip in (1100, 1400, 1700):
                with self.subTest(name, tip=tip):
                    c.tip = tip
                    self.read(table)
                    self.assertEqual((table["meta"]["scanned_to"], table["meta"]["chain_height"], self.got["blocks"]["stopped"]), (tip - 10, tip - 10, None))
                    self.assertEqual((self.got["blocks"]["nodes"], [n for n, _ in self.got["blocks"]["dropped"]]), (pair, [bad] if why else []))
                    if why:
                        self.assertRegex(self.got["blocks"]["dropped"][0][1], why)

    def test_two_false_nodes_are_noticed_by_the_next_honest_run(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        k = c.trigger("a1" * 32, 1050, name="second", commitments=False)
        self.hide(k)
        fork = copy.deepcopy(c)
        fork._headers, fork.off, fork.fork, fork.forked = (None,), {c.boxes[k]["tx"]}, 9, 1000
        self.public = dict.fromkeys(s.PUBLIC_NODES[:2], fork.block)
        self.read(table)
        self.assertEqual((k in table["triggers"], table["meta"]["scanned_to"]), (False, 1090))      # what the top of the file says is not noticed
        self.assertEqual([], self.got["blocks"]["dropped"])
        self.public, c.tip = {}, 1105
        self.refused(table, "read the whole history again with --full")

    def test_the_other_nodes_give_the_blocks_when_the_first_two_fail(self):
        a, b, d, e = s.PUBLIC_NODES
        c, table = self.chain, self.start()
        c.tip = 1060
        ids = [x["id"] for x in c.headers()]

        def without(*heights):
            return lambda u, x: (404, b"none") if any(f"/blocks/{ids[n]}/" in u for n in heights) else c.block(u, x)
        self.public = {a: without(1020), b: without(1020), d: without(1030), e: without(1020, 1030)}       # 1020 needs the third, 1030 a node that failed before
        self.read(table)
        self.assertEqual((table["meta"]["scanned_to"], self.got["blocks"]["stopped"]), (1050, None))
        by = {r[0]: r[6] for r in self.got["blocks"]["rows"]}
        self.assertEqual((by[1019], by[1020], by[1030]), (a, d, a))

    def test_blocks_the_explorer_knows_and_the_nodes_do_not_count_as_not_read(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        for tip, known in ((1095, 1085), (1094, 1090), (1060, 1090)):
            self.public = dict.fromkeys(s.PUBLIC_NODES, lambda u, b: {"network": "mainnet", "fullHeight": tip} if u.endswith("/info") else c.block(u, b))
            t = self.read(copy.deepcopy(table))
            self.assertEqual((t["meta"]["scanned_to"], t["meta"]["chain_height"], self.got["blocks"]["stopped"]), (tip - 10, known, None))
        self.no_blocks()
        c.tip = 1003        # ten confirmations end below the table: its own height counts
        self.read(table)
        self.assertEqual((table["meta"]["scanned_to"], table["meta"]["chain_height"]), (1000, 1000))

    def test_replaced_blocks_read_again_to_the_old_height_give_the_new_ids(self):
        c, table = self.chain, self.start()
        c.tip, c.fork, c.forked = 1010, 2, 990
        self.read(table)
        ids = [x["id"] for x in c.headers()]
        self.assertEqual((table["meta"]["scanned_to"], table["meta"]["scanned_to_id"]), (1000, ids[1000]))
        self.assertEqual(table["meta"]["block_ids"], [[n, ids[n]] for n in range(970, 1001)])
        self.assertEqual([r[0] for r in self.got["blocks"]["rows"]], list(range(991, 1001)))

    def test_a_listed_commitment_that_does_not_count_is_not_called_missed(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        lone = c.commit(h("x"), "w", 1050)
        c.boxes[lone]["regs"]["R5"] = coll(b"short")
        self.read(table)
        self.assertEqual((set(table["rejected"]), self.got["missed"]["boxes"]), ({lone}, []))

    def test_heights_no_node_showed_are_kept_until_a_full_read(self):
        c, table = self.chain, self.without_ids(self.start())
        c.tip = 1800
        table["meta"]["scanned_to"] = 1750
        for height, gap in ((1031, None), (1030, [1031, 1720])):       # less than 720 blocks away: read from there
            t = copy.deepcopy(table)
            t["meta"]["full_read"]["height"] = height
            self.read(t)
            self.assertEqual((t["meta"].get("lists_only"), self.got["blocks"]["from"]), (gap, 1721 if gap else 1032))
        k = c.trigger("a1" * 32, 1400, name="second", created=300, commitments=False)
        c.pay(k, 1410)
        self.hide(k)
        for tip, source in ((1800, self.explorer), (1810, self.explorer), (1830, self.node)):
            c.tip = tip
            self.read(table, source)
            self.assertEqual((k in table["triggers"], table["meta"]["lists_only"], table["meta"]["scanned_to"]), (source is self.node, [1001, 1720], tip - 10))      # so few boxes that one page of the node shows it
            s.save(table, self.folder)
            table = s.load(self.folder)
        whole = self.read()
        self.assertEqual((k in whole["triggers"], "lists_only" in whole["meta"]), (True, False))

    # -- replies with the right ids that hide something
    def upper(self, side, field):
        def reply(url, body):
            d = copy.deepcopy(self.chain.block(url, body))
            for t in d["transactions"] if "/transactions" in url else ():
                for x in t[side]:
                    x[field] = x[field].upper()
            return d
        return reply

    def test_a_script_or_an_input_in_upper_case_is_refused_and_the_next_node_asked(self):
        c = self.chain
        self.start()
        old = c.trigger("a2" * 32, 950)
        table = self.read()
        c.tip = 1100
        k = c.trigger("a1" * 32, 1050, name="second", commitments=False)
        c.pay(old, 1060)
        self.hide(k)
        self.unspent_by_id(old)
        for side, field in (("outputs", "ergoTree"), ("inputs", "boxId")):
            with self.subTest(field):
                self.public = {s.PUBLIC_NODES[0]: self.upper(side, field)}
                t = self.read(copy.deepcopy(table))
                self.assertEqual((k in t["triggers"], t["triggers"][old]["spent"]["height"], t["meta"]["scanned_to"]), (True, 1060, 1090))
                self.public = dict.fromkeys(s.PUBLIC_NODES, self.upper(side, field))
                t = self.read(copy.deepcopy(table))
                self.assertRegex(self.got["blocks"]["stopped"], "not lower-case hex")
                self.assertLess(t["meta"]["scanned_to"], 1060)

    def test_a_hidden_spend_of_a_box_found_in_an_earlier_block_of_the_same_run(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        k = c.trigger("a2" * 32, 1050, commitments=False)
        c.pay(k, 1060)
        self.hide(k)
        self.unspent_by_id(k)

        def moved(url, body):       # the same bytes hold the id, and the reply shows it as a data input
            d = copy.deepcopy(c.block(url, body))
            for t in d["transactions"] if "/transactions" in url else ():
                t["dataInputs"] += [{"boxId": k} for i in t["inputs"] if i["boxId"] == k]
                t["inputs"] = [i for i in t["inputs"] if i["boxId"] != k]
            return d
        self.public = {s.PUBLIC_NODES[0]: moved}
        self.read(table)
        self.assertEqual((table["triggers"][k]["spent"]["height"], self.got["missed"]["spends"]), (1060, [[1060, k]]))

    def test_bridge_bytes_in_another_place_need_a_second_node(self):
        """A stranger wrote a script, the lock wallet's hash or the id of an open box into a register. The blocks are read all the same."""
        c = self.chain
        self.start()
        old, lone = c.trigger("a2" * 32, 950), c.commit(h("x"), "w", 950)
        table = self.read()
        tree = CONTRACTS["by_key"]["3:cardano"]
        for what in (tree["trigger_tree"], tree["commitment_tree"], CONTRACTS["lock_hash"], old, lone):
            with self.subTest(what[:16]):
                c.tip, self.public = 1050, {}
                c.tx("stranger", 1020, [], [dict(tree=USER_TREE, regs={"R4": coll(bytes.fromhex(what))})])
                self.calls.clear()
                t = self.read(copy.deepcopy(table))
                self.assertEqual((t["meta"]["scanned_to"], self.got["missed"]), (1040, {"boxes": [], "spends": []}))
                block = c.headers()[1020]["id"]
                self.assertEqual(sum(block in url for url, *_ in self.calls), 2)
                self.public = dict.fromkeys(s.PUBLIC_NODES[1:], lambda u, b: (404, b"none") if block in u else c.block(u, b))
                t = self.read(copy.deepcopy(table))
                self.assertEqual(t["meta"]["scanned_to"], 1019)
                self.assertRegex(self.got["blocks"]["stopped"], "does not show it, and no second node gives the same")

    def test_a_node_run_saves_the_id_and_reads_no_public_source(self):
        c, table = self.chain, self.start()
        c.tip = 1100
        self.calls.clear()
        self.read(table, self.node)
        self.assertEqual((table["meta"]["scanned_to"], table["meta"]["scanned_to_id"]), (1090, c.headers()[1090]["id"]))
        self.assertEqual((set(self.hosts()), self.got["blocks"]), ({"127.0.0.1:9053"}, None))


class RealBlocks(Stubbed):
    """A real block with a trigger, and the two headers up to it, as a node gave them: every id is worked out from the contents."""

    def setUp(self):
        super().setUp()
        real = json.loads(gzip.decompress((FIXTURES / "block.json.gz").read_bytes()))
        self.headers, self.block, self.trigger = real["headers"], real["block"], real["trigger"]
        self.nodes, self.ids, self.others = ["https://node.example"], set(), {}     # others: node -> another answer than `block`
        self.route("/transactions", lambda u, b: self.others.get(u.split("/blocks")[0], self.block))
        self.route("/blocks/chainSlice", lambda u, b: self.headers)

    def transactions(self):
        low, top = self.headers[0]["height"], self.headers[-1]["height"]
        return s.Blocks(self.nodes).transactions(s.read_headers(self.nodes[0], low, top)[-1], SCRIPTS, CONTRACTS["lock_hash"], self.ids)[1]

    def test_ids_come_from_the_contents(self):
        rows = self.transactions()
        self.assertEqual([t[0] for t in rows], [t["id"] for t in self.block["transactions"]])
        self.assertIn(self.trigger, [k for *_, outs in rows for k, tree in outs if tree in CONTRACTS["trigger"]])
        self.assertTrue(any(i["spendingProof"]["extension"] for t in self.block["transactions"] for i in t["inputs"]))

    def test_any_change_is_refused(self):
        x, good = self.block["transactions"], copy.deepcopy(self.block)
        n = next(i for i, t in enumerate(x) if any(o["boxId"] == self.trigger for o in t["outputs"]))
        k = next(i for i, o in enumerate(x[n]["outputs"]) if o["boxId"] == self.trigger)

        def tree(t):
            t[n]["outputs"][k]["ergoTree"] = "0008cd" + "02" * 33
        cases = {"another script": tree, "an output less": lambda t: t[n]["outputs"].pop(), "an input less": lambda t: t[n]["inputs"].pop(),
                 "another input": lambda t: t[n]["inputs"][0].update(boxId="ab" * 32), "another box id": lambda t: t[n]["outputs"][k].update(boxId="ab" * 32),
                 "another amount": lambda t: t[n]["outputs"][k]["assets"][0].update(amount=1), "another token": lambda t: t[n]["outputs"][k]["assets"][0].update(tokenId="ab" * 32),
                 "another register": lambda t: t[n]["outputs"][k]["additionalRegisters"].update(R5="0e00"), "another value": lambda t: t[n]["outputs"][k].update(value=1),
                 "another data input": lambda t: t[n]["dataInputs"].append({"boxId": "ab" * 32}), "a transaction less": lambda t: t.pop(), "another order": lambda t: t.reverse(),
                 "another proof": lambda t: t[0]["inputs"][0]["spendingProof"].update(proofBytes="00"), "another id": lambda t: t[n].update(id="ab" * 32),
                 "another creation height": lambda t: t[n]["outputs"][k].update(creationHeight=1),
                 "another extension": lambda t: next(i for q in t for i in q["inputs"] if i["spendingProof"]["extension"])["spendingProof"].update(extension={}),
                 "no transaction": lambda t: t.clear(), "a negative value": lambda t: t[n]["outputs"][k].update(value=-1)}
        for name, change in cases.items():
            self.block = copy.deepcopy(good)
            change(self.block["transactions"])
            with self.subTest(name), self.assertRaises(ReaderError):
                self.transactions()
        self.block = dict(good, headerId=self.headers[0]["id"])
        with self.assertRaisesRegex(ReaderError, "another block"):
            self.transactions()

    def hidden(self, index, place=0):
        """The block, with one output of a transaction given so that its script stands in a register: same bytes, same ids."""
        block = copy.deepcopy(self.block)
        t = block["transactions"][index]
        o = t["outputs"][place]
        zero = lambda token: b"\0"
        whole, value = s._box_bytes(o, zero), s._number(o["value"])
        body = whole[len(value):]
        for p in range(1, len(body)):       # a place that reads as creation height, one token with index 0, an amount, a number of registers
            try:
                height, j = s._vlq(body, p)
                amount, k = s._vlq(body, j + 2)
            except BadReply:
                continue
            if body[j:j + 2] != b"\1\0" or k >= len(body) or not body[k]:
                continue
            regs = {f"R{i:03}": "" for i in range(body[k])} | {"R000": body[k + 1:].hex()}
            new = dict(o, ergoTree=body[:p].hex(), creationHeight=height, assets=[dict(o["assets"][0], amount=amount)], additionalRegisters=regs)
            try:
                same = s._box_bytes(new, zero) == whole
            except (BadReply, ValueError):
                continue
            if same:
                t["outputs"][place] = dict(new, boxId=s.box_id(new, t["id"], place))
                return block
        self.fail("no other reading of this box")

    def test_a_reply_with_the_same_ids_that_shows_no_bridge_script_is_refused(self):
        n = next(i for i, t in enumerate(self.block["transactions"]) if any(o["boxId"] == self.trigger for o in t["outputs"]))
        good, false = self.transactions(), self.hidden(n)
        self.assertEqual(s.tx_id(false["transactions"][n]), s.tx_id(self.block["transactions"][n]))
        self.assertFalse([o for o in false["transactions"][n]["outputs"] if o["ergoTree"] in SCRIPTS])
        self.nodes = ["https://bad.example", "https://node.example"]
        self.others = {self.nodes[0]: false}
        self.assertEqual(self.transactions(), good)
        self.others = dict.fromkeys(self.nodes[:1], false) | {self.nodes[1]: (404, b"none")}
        with self.assertRaisesRegex(ReaderError, "holds a script of the bridge in a place where the reply does not show it, and no second node gives the same"):
            self.transactions()

    def test_two_doubtful_replies_that_differ_are_refused(self):
        n = next(i for i, t in enumerate(self.block["transactions"]) if any(o["boxId"] == self.trigger for o in t["outputs"]))
        good = self.transactions()
        token = next(o for o in self.block["transactions"][n]["outputs"] if o["boxId"] == self.trigger)["assets"][0]["tokenId"]
        self.ids, self.nodes = {token}, ["https://bad.example", "https://node.example"]       # bytes that no reply shows as an input
        self.assertEqual(self.transactions(), good)
        self.others = {self.nodes[0]: self.hidden(n)}
        with self.assertRaisesRegex(ReaderError, "no second node gives the same"):
            self.transactions()

    def test_a_box_id_that_the_reply_does_not_show_as_an_input_is_missed_by_the_count(self):
        t = next(t for t in self.block["transactions"] if any(o["boxId"] == self.trigger for o in t["outputs"]))
        raw, spent = s.tx_id(t)[1], t["inputs"][0]["boxId"]
        look = lambda t, ids: s.not_shown(t, raw, SCRIPTS, CONTRACTS["lock_hash"], ids)
        self.assertIsNone(look(t, {i["boxId"] for i in t["inputs"]} | {"ab" * 32}))
        self.assertEqual(look(dict(t, inputs=t["inputs"][1:]), {spent}), f"box {spent}")

    def test_a_box_made_and_spent_in_one_block_is_looked_for_too(self):
        rows = [{"id": h(n), "inputs": [{"boxId": i, "spendingProof": {"proofBytes": "", "extension": {}}}], "dataInputs": d, "outputs": o} for n, i, d, o in (
            (1, "ab" * 32, [], [{"boxId": h("made"), "ergoTree": sorted(SCRIPTS)[0], "value": 1, "creationHeight": 1, "assets": [], "additionalRegisters": {}}]),
            (2, "cd" * 32, [{"boxId": h("made")}], []))]
        real, head = s.tx_id, {"id": h("block"), "height": 5, "root": s.transactions_root(rows)}
        self.block = {"headerId": head["id"], "transactions": rows}
        with mock.patch.object(s, "tx_id", lambda t: (t["id"], real(t)[1])), mock.patch.object(s, "box_id", lambda o, *_: o["boxId"]):
            with self.assertRaisesRegex(ReaderError, f"holds box {h('made')} in a place"):
                s.Blocks(self.nodes).transactions(head, SCRIPTS, CONTRACTS["lock_hash"], set())

    def test_hex_is_taken_in_lower_case_only(self):
        head, t = self.headers[-1], next(t for t in self.block["transactions"] if any(o["boxId"] == self.trigger for o in t["outputs"]))
        o = next(o for o in t["outputs"] if o["boxId"] == self.trigger)
        for bad in ("AB" * 32, "ab" * 31 + "a", "ab " * 32, None, 7):
            deep = copy.deepcopy(t)
            for change in (lambda: s.header_id(dict(head, stateRoot=bad)), lambda: s.header_id(dict(head, unparsedBytes=bad)), lambda: s.box_id(dict(o, ergoTree=bad), t["id"], 0),
                           lambda: s.box_id(o, bad, 0), lambda: s.box_id(dict(o, additionalRegisters={"R4": bad}), t["id"], 0),
                           lambda: s.box_id(dict(o, assets=[{"tokenId": bad, "amount": 1}]), t["id"], 0), lambda: s.tx_id(dict(deep, dataInputs=[{"boxId": bad}])),
                           lambda: s.tx_id(dict(deep, inputs=[dict(deep["inputs"][0], boxId=bad)])), lambda: s.tx_id(dict(deep, outputs=[dict(o, assets=[{"tokenId": bad, "amount": 1}])])),
                           lambda: s.tx_id(dict(deep, inputs=[{"boxId": "ab" * 32, "spendingProof": {"extension": {"0": bad}}}])), lambda: s.transactions_root([dict(deep, id=bad)]),
                           lambda: s.transactions_root([dict(deep, inputs=[{"spendingProof": {"proofBytes": bad}}])])):
                with self.subTest(bad), self.assertRaisesRegex(BadReply, "not lower-case hex"):
                    change()

    def test_the_order_of_the_registers_in_a_reply_does_not_matter_and_a_number_is_a_whole_one(self):
        for t in self.block["transactions"]:
            for o in t["outputs"]:
                o["additionalRegisters"] = dict(reversed(o["additionalRegisters"].items()))
        self.transactions()
        for bad in (True, -1, "5", None, 1.0):
            with self.subTest(bad), self.assertRaises(BadReply):
                s._number(bad)

    def test_every_field_of_a_header_is_part_of_its_id(self):
        head = self.headers[-1]
        for k, v in dict(version=3, parentId="ab" * 32, adProofsRoot="ab" * 32, transactionsRoot="ab" * 32, stateRoot="ab" * 33, timestamp=1, extensionHash="ab" * 32, nBits=1,
                         height=1, votes="010000", unparsedBytes="00", powSolutions=dict(head["powSolutions"], n="00" * 8)).items():
            with self.subTest(k):
                self.assertNotEqual(s.header_id(dict(head, **{k: v})), head["id"])
        self.assertNotEqual(s.header_id(dict(head, powSolutions=dict(head["powSolutions"], pk="02" * 33))), head["id"])
        with self.assertRaisesRegex(BadReply, "version 1"):
            s.header_id(dict(head, version=1))


class Saving(ChainTest):
    def tables(self):
        self.chain.trigger("a1" * 32, 900)
        old = self.read()
        self.chain.tip = 1100
        self.chain.trigger("a2" * 32, 1050)
        return old, self.read(copy.deepcopy(old))

    def test_a_save_cut_off_anywhere_leaves_the_old_table_or_the_new(self):
        old, new = self.tables()
        old_facts, new_facts, seen = self.facts(old), self.facts(new), set()
        for call in ("fsync", "replace"):
            for stop in range(1, 6):
                with tempfile.TemporaryDirectory() as d:
                    shutil.copy(FIXTURES / "contracts.json", d)
                    s.save(old, d)
                    real, n = getattr(s.os, call), 0

                    def cut(*a):
                        nonlocal n
                        n += 1
                        if n == stop:
                            raise KeyboardInterrupt
                        return real(*a)
                    with mock.patch.object(s.os, call, cut):
                        try:
                            s.save(new, d)
                        except KeyboardInterrupt:
                            pass
                    got = self.facts(s.load(d))
                    self.assertIn(got, (old_facts, new_facts))
                    seen.add(got == new_facts)
                    s.save(new, d)
                    self.assertEqual(self.facts(s.load(d)), new_facts)
        self.assertEqual(seen, {True, False})

    def test_a_table_cut_short_is_refused(self):
        old, _ = self.tables()
        s.save(old, self.folder)
        for name in s.TABLES:
            raw = (self.folder / name).read_bytes()
            (self.folder / name).write_bytes(raw[:-20] if raw else b"{}\n")
            with self.subTest(name), self.assertRaisesRegex(BadReply, name):
                s.load(self.folder)
            (self.folder / name).write_bytes(raw)
        s.load(self.folder)

    def test_a_table_read_with_other_contracts_is_refused(self):
        old, _ = self.tables()
        s.save(old, self.folder)
        path = self.folder / "contracts.json"
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaisesRegex(BadReply, "contracts changed: read the history again with --full"):
            s.load(self.folder)

    def test_a_save_that_another_run_overtook_raises(self):
        old, new = self.tables()
        real, n = s._finish_save, 0

        def overtaken(folder):
            nonlocal n
            n += 1
            if n == 1:      # both runs have written their files; the other one's are there when this one renames
                files = s.dump(new)
                for name, raw in files.items():
                    (folder / f"{name}.new").write_bytes(raw)
                meta = dict(new["meta"], sha256={k: hashlib.sha256(b).hexdigest() for k, b in files.items()})
                (folder / "meta.json.new").write_text(json.dumps(meta))
            return real(folder)
        with mock.patch.object(s, "_finish_save", overtaken), self.assertRaisesRegex(BadReply, "at the same time"):
            s.save(old, self.folder)

    def test_only_one_run_holds_the_lock(self):
        with s.lock():
            with self.assertRaisesRegex(BadReply, "another run is using"), s.lock():
                pass
        with s.lock():
            pass

    def test_amounts_are_text(self):
        old, _ = self.tables()
        s.save(old, self.folder)
        row = json.loads((self.folder / "triggers.jsonl").read_bytes().splitlines()[0])
        self.assertEqual([type(row[k]) for k in ("amount", "bridge_fee", "network_fee")], [str] * 3)


class Deposits(Stubbed):
    TX = "ab" * 32

    def test_only_a_transaction_id_is_asked_for(self):
        for bad in ("../secret", "ab" * 31, "ab" * 32 + "?x=1", "", "hex:ff", None, 5):
            with self.subTest(bad), self.assertRaises(BadReply):
                deposits.outputs("bitcoin", bad)
        self.assertEqual(self.calls, [])

    def test_bitcoin(self):
        tx = {"txid": self.TX, "status": {"confirmed": True, "block_height": 5}, "vin": [{"prevout": {"scriptpubkey_address": "bc1me", "value": 9}}, {"prevout": None}],
              "vout": [{"scriptpubkey_address": "bc1q", "value": 7}, {"value": 0}]}
        self.route("/tx/", tx)
        got = deposits.outputs("bitcoin", self.TX)
        self.assertEqual((got["confirmed"], got["failed"], got["outputs"][0]), (True, False, {"address": "bc1q", "amount": 7, "tokens": []}))
        self.assertEqual([i["address"] for i in got["inputs"]], ["bc1me", None])
        tx["status"] = {"confirmed": False}
        self.assertFalse(deposits.outputs("bitcoin", self.TX)["confirmed"])

    def test_doge_firo_handshake(self):
        cases = [("doge", "blockcypher", "block_height", {"hash": self.TX, "vin_sz": 1, "vout_sz": 1, "inputs": [{"addresses": ["me"], "output_value": 9}],
                                                           "outputs": [{"addresses": ["lock"], "value": 7}]}),
                 ("firo", "insight", "blockheight", {"txid": self.TX, "vin": [{"addr": "me", "valueSat": 9}], "vout": [{"value": "0.00000007", "scriptPubKey": {"addresses": ["lock"]}}]}),
                 ("handshake", "/tx/", "height", {"hash": self.TX, "inputs": [{"coin": {"address": "me", "value": 9}}], "outputs": [{"address": "lock", "value": 7}]})]
        for chain, host, height, tx in cases:
            with self.subTest(chain):
                self.routes.clear()
                self.route(host, tx)
                tx[height] = 5
                side = lambda address, n: [{"address": address, "amount": n, "tokens": []}]
                self.assertEqual(deposits.outputs(chain, self.TX), {"confirmed": True, "failed": False, "inputs": side("me", 9), "outputs": side("lock", 7)})
                tx[height] = -1
                self.assertFalse(deposits.outputs(chain, self.TX)["confirmed"])

    def test_cardano_inputs(self):
        box = lambda a, n: {"payment_addr": {"bech32": a}, "value": str(n), "asset_list": []}
        self.route("tx_info", [{"tx_hash": self.TX, "inputs": [box("addr_me", 9)], "outputs": [box("addr_lock", 7)]}])
        got = deposits.outputs("cardano", self.TX)
        self.assertEqual([got["inputs"][0]["address"], got["outputs"][0]["address"]], ["addr_me", "addr_lock"])
        self.assertTrue(json.loads(self.calls[0][1])["_inputs"])

    def test_not_found_needs_every_source_to_say_so(self):
        n = len(__import__("readers.bitcoin", fromlist=["x"])._urls("/tx/x"))
        self.route("/tx/", [(404, b"")] * n)
        self.assertIsNone(deposits.outputs("bitcoin", self.TX))
        self.routes.clear()
        answers = iter([(404, b"")] + [OSError("down")] * 20)
        self.route("/tx/", lambda u, b: next(answers))
        with self.assertRaises(ReaderError):
            deposits.outputs("bitcoin", self.TX)

    def test_another_transaction_is_refused(self):
        self.route("/tx/", {"txid": "cd" * 32, "status": {"confirmed": False}, "vin": [], "vout": []})
        with self.assertRaisesRegex(BadReply, "another transaction"):
            deposits.outputs("bitcoin", self.TX)

    def test_cardano_unknown(self):
        self.route("tx_info", [])
        self.assertIsNone(deposits.outputs("cardano", self.TX))

    def evm(self, tx, receipt):
        def reply(url, body):
            method = json.loads(body)["method"]
            r = tx if "ByHash" in method else receipt
            return r if isinstance(r, tuple) else {"jsonrpc": "2.0", "id": 1, "result": r}
        self.routes.clear()
        self.route("https://", reply)

    def test_evm(self):
        txid, lock, token, user, other = "0x" + self.TX, "0x" + "11" * 20, "0x" + "22" * 20, "0x" + "33" * 20, "0x" + "44" * 20
        word = lambda a: "0x" + a[2:].rjust(64, "0")
        tx = {"hash": txid, "from": user, "to": token, "value": "0x0", "blockNumber": "0x5", "blockHash": "0x" + "B5" * 32,
              "input": "0x" + ethereum.TRANSFER.removeprefix("0x") + lock[2:].rjust(64, "0") + hex(900)[2:].rjust(64, "0") + "ff"}
        log = {"address": token, "topics": [deposits.TRANSFER_LOG, word(other), word(lock)], "data": hex(900)}
        payer = {"address": user, "amount": 0, "tokens": []}
        paid = [payer, {"address": other, "amount": 0, "tokens": [{"token": token, "amount": 900}]}]
        want = [{"address": lock, "amount": 0, "tokens": [{"token": token, "amount": 900}]}]
        receipt = {"transactionHash": txid, "blockNumber": "0x5", "blockHash": "0x" + "b5" * 32, "status": "0x1", "logs": [log]}
        self.evm(tx, receipt)
        self.assertEqual(deposits.outputs("ethereum", txid), {"confirmed": True, "failed": False, "inputs": paid, "outputs": want})
        # a log of another contract is that contract's token, and a log of another kind with three topics is no transfer
        self.evm(tx, dict(receipt, logs=[log, dict(log, address=other), dict(log, topics=["0x" + "77" * 32, *log["topics"][1:]])]))
        self.assertEqual([o["tokens"][0]["token"] for o in deposits.outputs("ethereum", txid)["outputs"]], [token, other])
        self.evm(tx, dict(receipt, status="0x0", logs=[]))
        self.assertTrue(deposits.outputs("ethereum", txid)["failed"])
        self.evm(tx, (403, b"archive"))
        self.assertEqual(deposits.outputs("binance", txid), {"confirmed": True, "failed": None, "inputs": [payer], "outputs": want})
        self.evm(tx, (401, b"key?"))        # any other refusal is a failure to read
        with self.assertRaises(SourceError):
            deposits.outputs("binance", txid)
        self.evm(dict(tx, input="0xdeadbeef"), (403, b"archive"))
        with self.assertRaises(BadReply):
            deposits.outputs("binance", txid)
        self.evm(dict(tx, blockNumber=None), receipt)
        self.assertFalse(deposits.outputs("ethereum", txid)["confirmed"])
        # Binance: the transaction from the usual source, its receipt from the one that gives receipts
        self.evm(tx, receipt)
        self.calls.clear()
        got = deposits.outputs("binance", txid)
        self.assertEqual((got["failed"], got["receipt_from"]), (False, "bsc-dataseed.bnbchain.org"))
        self.assertEqual([(url.split("/")[2], json.loads(body)["method"]) for url, body, *_ in self.calls],
                         [("bsc-rpc.publicnode.com", "eth_getTransactionByHash"), ("bsc-dataseed.bnbchain.org", "eth_getTransactionReceipt")])

    def test_runes(self):
        base = {"confirmed": True, "failed": False, "height": 5, "outputs": [{"address": "bc1p", "amount": 546, "tokens": []}]}
        event = {"txid": self.TX, "type": "receive", "vout": 0, "address": "bc1p", "runeId": "1:2", "amount": "30"}
        with mock.patch.object(deposits, "_bitcoin", lambda t: copy.deepcopy(base)), mock.patch.object(bitcoin_runes, "_events", lambda t, n: [event, dict(event, type="send")]):
            self.assertEqual(deposits.outputs("bitcoin-runes", self.TX)["outputs"][0]["tokens"], [{"token": "1:2", "amount": 30}])
            event["address"] = "bc1other"
            with self.assertRaises(BadReply):
                deposits.outputs("bitcoin-runes", self.TX)

    def test_ergo_uses_the_scan_source(self):
        class Source:
            def tx(self, txid):
                raise SourceError("api: HTTP 404: b''")
        self.assertIsNone(deposits.outputs("ergo", self.TX, Source()))


class Receipts(Stubbed):
    """The receipt of an Ethereum or Binance deposit: who is asked, in which order, and what is taken as an answer."""
    TX, USER, LOCK, TOKEN = "0x" + "ab" * 32, "0x" + "33" * 20, "0x" + "11" * 20, "0x" + "22" * 20
    NODE, FURTHER = "ethereum-rpc.publicnode.com", ["eth.drpc.org", "rpc.mevblocker.io", "cloudflare-eth.com"]
    HASH, GET = "eth_getTransactionByHash", "eth_getTransactionReceipt"

    def setUp(self):
        super().setUp()
        silent = mock.patch.object(deposits, "_silent", set())
        silent.start()
        self.addCleanup(silent.stop)
        word = lambda a: "0x" + a[2:].rjust(64, "0")
        self.tx = {"hash": self.TX, "from": self.USER, "to": self.TOKEN, "value": "0x0", "blockNumber": "0x5", "blockHash": "0x" + "b5" * 32,
                   "input": ethereum.TRANSFER + word(self.LOCK)[2:] + hex(900)[2:].rjust(64, "0")}
        log = {"address": self.TOKEN, "topics": [deposits.TRANSFER_LOG, word(self.USER), word(self.LOCK)], "data": hex(900)}
        self.receipt = {"transactionHash": self.TX, "blockNumber": "0x5", "blockHash": "0x" + "b5" * 32, "status": "0x1", "logs": [log]}

    def look(self, *receipts, chain="ethereum", silent=(), **tx):
        """`receipts`: what each receipt source answers, in the order they are to be asked; a list: its answers in turn. `silent`: the
        sources that gave no answer earlier."""
        deposits._silent.clear()
        deposits._silent.update(silent)
        self.routes.clear()
        self.calls.clear()
        rpc = lambda r: r if isinstance(r, (tuple, Exception)) else {"jsonrpc": "2.0", "id": 1, "result": r}
        hosts = [self.NODE, *self.FURTHER] if chain == "ethereum" else ["bsc-dataseed.bnbchain.org"]
        answers = dict(zip(hosts, receipts))
        answer = lambda host: answers[host].pop(0) if isinstance(answers[host], list) else answers[host]
        self.route("https://", lambda url, body: rpc(None if tx.get("unknown") else dict(self.tx, **tx)) if json.loads(body)["method"] == self.HASH
                   else rpc(answer(url.split("/")[2])))
        return deposits.outputs(chain, self.TX)

    def not_read(self, *receipts, error=SourceError, **k):
        with self.assertRaises(error) as e:
            self.look(*receipts, **k)
        self.assertNotIn("TypeError", str(e.exception))
        return str(e.exception)

    def asked(self):
        """The hosts asked for the receipt."""
        return [url.split("/")[2] for url, body, *_ in self.calls if json.loads(body)["method"] == self.GET]

    def test_the_first_source_gives_it(self):
        got = self.look(self.receipt)
        self.assertEqual((got["confirmed"], got["failed"], got["outputs"][0]["tokens"]), (True, False, [{"token": self.TOKEN, "amount": 900}]))
        self.assertNotIn("receipt_from", got)
        self.assertEqual(self.asked(), [self.NODE])

    def both(self, a=0, b=1):
        return f"{self.FURTHER[a]} and {self.FURTHER[b]}"

    def moved(self, amount):
        return dict(self.receipt, logs=[dict(self.receipt["logs"][0], data=hex(amount))])

    def test_the_further_sources_are_asked_in_their_order_until_two_give_it(self):
        want, r = self.look(self.receipt), self.receipt
        for answers, a, b in (([r, r], 0, 1), ([r, None, r], 0, 2), ([None, r, r], 1, 2)):
            with self.subTest(str((a, b))):
                self.assertEqual(self.look(None, *answers), dict(want, receipt_from=self.both(a, b)))
                self.assertEqual(self.asked(), [self.NODE, *self.FURTHER[:b + 1]])
                self.assertEqual({headers["User-Agent"] for _, _, headers, _ in self.calls}, {"rosen-reserve-monitor/0"})

    def test_two_further_sources_that_differ_are_refused_and_no_third_is_asked(self):
        r, log = self.receipt, self.receipt["logs"][0]
        for name, other in (("status", dict(r, status="0x0")), ("amount", self.moved(901)), ("extra log", dict(r, logs=[log, log])), ("no log", dict(r, logs=[]))):
            for answers in ((r, other), (other, r)):
                with self.subTest(name):
                    self.assertEqual(self.not_read(None, *answers, r, error=BadReply), self.both() + " give different receipts for the transaction")
                    self.assertEqual(self.asked(), [self.NODE, *self.FURTHER[:2]])

    def test_one_further_source_alone_is_not_enough(self):
        self.assertEqual(self.not_read(None, self.receipt, (503, b""), None), "it is mined; only eth.drpc.org gave a receipt, two must agree: "
                         "ethereum-rpc.publicnode.com (none), rpc.mevblocker.io (HTTP 503), cloudflare-eth.com (none)")
        self.assertEqual(self.not_read(None, None, (404, b""), self.receipt), "it is mined; only cloudflare-eth.com gave a receipt, two must agree: "
                         "ethereum-rpc.publicnode.com (none), eth.drpc.org (none), rpc.mevblocker.io (HTTP 404)")
        self.not_read((404, b""), self.receipt, (404, b""), (404, b""))
        self.assertEqual(self.asked(), [self.NODE, *self.FURTHER])

    def test_a_silent_source_is_not_asked_again(self):
        for down in (TimeoutError("timed out"), OSError("down")):
            with self.subTest(str(down)):
                self.look(None, down, self.receipt, self.receipt)
                silent = set(deposits._silent)
                self.assertEqual(silent, {self.FURTHER[0]})
                self.assertEqual(self.look(None, None, self.receipt, self.receipt, silent=silent)["receipt_from"], self.both(1, 2))
                self.assertEqual(self.asked(), [self.NODE, *self.FURTHER[1:]])
                self.assertEqual(self.not_read(None, None, None, None, silent=silent), "it is mined; no receipt from ethereum-rpc.publicnode.com (none), "
                                 "rpc.mevblocker.io (none), cloudflare-eth.com (none), eth.drpc.org (not asked, no answer earlier)")
        for answers in ((503, b""), None, (200, b"")):      # these are answers
            self.look(None, answers, self.receipt, self.receipt)
            self.assertEqual(deposits._silent, set())
        self.look((503, b""), self.receipt, self.receipt)
        self.not_read(OSError("down"), None, None, None)        # the first source has its own tries, each time
        self.assertEqual(deposits._silent, set())

    def test_a_further_source_is_asked_with_the_pace_and_the_short_time_out(self):
        self.look(None, self.receipt, self.receipt)
        self.assertEqual([t for *_, t in self.calls], [_http.TIMEOUT] * 2 + [15] * 2)
        with mock.patch.object(_http, "_pace") as pace:
            self.look(None, self.receipt, self.receipt)
        self.assertEqual([c.args[0] for c in pace.call_args_list], [self.NODE] * 2 + self.FURTHER[:2])

    def test_an_answer_to_another_request_is_no_answer(self):
        other = (200, json.dumps({"jsonrpc": "2.0", "id": 2, "result": self.receipt}).encode())
        self.assertIn("eth.drpc.org (bad reply)", self.not_read(None, other, None, None))

    def test_the_text_of_a_network_error_is_left_out(self):
        self.route("https://", OSError("<b>: HTTP 404"))
        with self.assertRaises(SourceError) as e:
            deposits._ask_once(deposits.ETHEREUM_RECEIPTS[0], self.GET, [self.TX])
        self.assertEqual(str(e.exception), "eth.drpc.org: OSError")

    def test_the_first_source_keeps_its_tries(self):
        got = self.look([(503, b""), (503, b""), self.receipt])
        self.assertEqual((got["failed"], self.asked()), (False, [self.NODE] * 3))
        self.assertNotIn("receipt_from", got)

    def test_the_coin_that_goes_with_a_call_is_kept(self):
        for answers in ([self.receipt], [None, self.receipt, self.receipt]):
            got = self.look(*answers, value="0x9")
            self.assertEqual([(o["address"], o["amount"]) for o in got["outputs"]], [(self.TOKEN, 9), (self.LOCK, 0)])
            self.assertEqual(got["inputs"][0]["amount"], 9)

    def test_a_transfer_of_a_numbered_token_is_not_an_amount(self):
        log = self.receipt["logs"][0]
        nft = dict(log, topics=[*log["topics"], "0x" + "7".rjust(64, "0")], data="0x")      # four topics: the number of the token is the last
        self.assertEqual(self.look(dict(self.receipt, logs=[log, nft])), self.look(self.receipt))

    def test_a_reply_nested_too_deeply_is_a_bad_reply(self):
        deep = (200, b"[" * 200000)
        self.assertEqual(self.look(None, deep, self.receipt, self.receipt)["receipt_from"], self.both(1, 2))
        self.assertIn("ethereum-rpc.publicnode.com (bad reply)", self.not_read(deep, None, None, None))

    def test_log_data_longer_than_one_word(self):
        self.look(self.moved(2 ** 256 - 1))
        long = dict(self.receipt["logs"][0], data="0x" + "f" * 8000)
        self.assertEqual(self.not_read(None, dict(self.receipt, logs=[long]), error=BadReply), "eth.drpc.org: its receipt cannot be read")
        other = dict(long, topics=["0x" + "77" * 32])       # a log of another kind may be long
        self.assertEqual(self.look(dict(self.receipt, logs=[*self.receipt["logs"], other])), self.look(self.receipt))

    def test_no_source_gives_it(self):
        self.assertEqual(self.not_read(None, None, None, None), "it is mined; no receipt from ethereum-rpc.publicnode.com (none), eth.drpc.org (none), "
                         "rpc.mevblocker.io (none), cloudflare-eth.com (none)")
        self.assertEqual(self.asked(), [self.NODE, *self.FURTHER])

    def test_a_source_that_fails_is_asked_once_and_passed_over(self):
        for bad in ((503, b""), (429, b""), (404, b""), (403, b"no"), TimeoutError("timed out"), (200, b"<html>"), (200, b""), (200, b"null"), (200, b"[]"),
                    (200, b'{"jsonrpc": "2.0", "id": 1, "error": {"code": -32005, "message": "limit"}}')):
            with self.subTest(str(bad)):
                got = self.look(None, bad, self.receipt, self.receipt)
                self.assertEqual((got["failed"], got["receipt_from"], self.asked()), (False, self.both(1, 2), [self.NODE, *self.FURTHER]))

    def test_the_first_source_fails_and_the_next_two_give_it(self):
        for bad in ((503, b""), (404, b""), TimeoutError("timed out")):
            with self.subTest(str(bad)):
                self.assertEqual(self.look(bad, self.receipt, self.receipt)["receipt_from"], self.both())

    def test_sources_that_all_fail_never_make_a_mined_deposit_unknown(self):
        self.assertIn("eth.drpc.org (HTTP 404)", self.not_read(*[(404, b"")] * 4))
        self.assertIn("bsc-dataseed.bnbchain.org (HTTP 404)", self.not_read((404, b""), chain="binance"))
        self.assertIn("(HTTP 503), rpc.mevblocker.io (no answer), cloudflare-eth.com (bad reply)", self.not_read(None, (503, b""), OSError("down"), (200, b"")))

    def test_the_longest_reason_is_not_cut_in_the_report(self):
        with self.assertRaises(SourceError) as e:
            self.look(*[(200, b"")] * 4)
        self.assertTrue(triggers.said(e.exception).endswith("cloudflare-eth.com (bad reply)"))
        bad, longest = (200, b""), 0
        for giver in (None, 0, 1, 2):
            others = [h for i, h in enumerate(self.FURTHER) if i != giver]
            for silent in (c for n in range(len(others) + 1) for c in itertools.combinations(others, n)):
                with self.subTest(giver=giver, silent=silent), self.assertRaises(SourceError) as e:
                    self.look(bad, *[self.receipt if i == giver else bad for i in range(3)], silent=silent)
                text = triggers.said(e.exception)
                self.assertFalse(text.endswith("..."), text)
                self.assertTrue(all(h in text for h in (self.NODE, *self.FURTHER)), text)
                longest = max(longest, len(text))
        self.assertLess(longest, 200)

    def test_a_receipt_that_disagrees_is_refused_and_no_other_source_asked(self):
        for change, why in (({"transactionHash": "0x" + "cd" * 32}, "is for another transaction"), ({"blockHash": "0x" + "c5" * 32}, "names another block"),
                            ({"blockNumber": "0x6"}, "names another block"), ({"logs": None}, "cannot be read"), ({"status": ": HTTP 404"}, "cannot be read"),
                            ({"blockHash": None}, "cannot be read")):
            for before in ([], [None], [None, None], [None, self.receipt]):
                with self.subTest(why, before=len(before)):
                    text = self.not_read(*before, dict(self.receipt, **change), *[self.receipt] * 3, error=BadReply)
                    host = [self.NODE, *self.FURTHER][len(before)]
                    self.assertTrue(text.startswith(f"{host}: its receipt {why}"), text)
                    self.assertEqual(self.asked()[-1], host)
            with self.subTest(why, chain="binance"):
                self.assertIn("bsc-dataseed.bnbchain.org: its receipt " + why, self.not_read(dict(self.receipt, **change), chain="binance", error=BadReply))

    def test_no_receipt_is_asked_for_when_it_is_not_mined_or_not_known(self):
        self.assertEqual(self.look(blockNumber=None, blockHash=None)["confirmed"], False)
        self.assertEqual(self.asked(), [])
        self.assertIsNone(self.look(unknown=True))
        self.assertEqual(self.asked(), [])

    def test_a_refusal_of_the_first_source_leaves_the_call_data_when_no_other_has_the_receipt(self):
        no = (403, b"archive")
        for chain, answers, hosts in (("ethereum", [no, None, (503, b""), no], [self.NODE, *self.FURTHER]), ("binance", [no], ["bsc-dataseed.bnbchain.org"])):
            with self.subTest(chain):
                got = self.look(*answers, chain=chain)
                self.assertEqual((got["confirmed"], got["failed"], got["outputs"][0]["tokens"]), (True, None, [{"token": self.TOKEN, "amount": 900}]))
                self.assertEqual(self.asked(), hosts)
        with self.assertRaisesRegex(BadReply, "not a plain transfer"):
            self.look(no, None, None, None, input="0xdeadbeef")
        self.assertIn("eth.drpc.org (HTTP 403)", self.not_read(None, no, no, no))       # a refusal by a further source is no reason for it

    def test_a_refusal_of_the_first_source_and_two_others_have_the_receipt(self):
        got = self.look((403, b"archive"), self.receipt, self.receipt, input="0xdeadbeef", value="0x9")
        self.assertEqual((got["failed"], got["receipt_from"], self.asked()), (False, self.both(), [self.NODE, *self.FURTHER[:2]]))
        self.assertEqual(got["outputs"][1]["address"], self.LOCK)

    def test_a_refusal_of_the_first_source_and_one_other_has_the_receipt(self):
        self.assertEqual(self.not_read((403, b"archive"), None, self.receipt, None), "it is mined; only rpc.mevblocker.io gave a receipt, two must agree: "
                         "ethereum-rpc.publicnode.com (HTTP 403), eth.drpc.org (none), cloudflare-eth.com (none)")

    def test_binance_without_a_receipt(self):
        self.assertEqual(self.not_read(None, chain="binance"), "it is mined; no receipt from bsc-dataseed.bnbchain.org (none)")
        self.assertEqual(self.asked(), ["bsc-dataseed.bnbchain.org"] * 2)

    def test_binance_answers_null_and_then_gives_the_receipt(self):
        got = self.look([None, self.receipt], chain="binance")
        self.assertEqual((got["failed"], got["receipt_from"], self.asked()), (False, "bsc-dataseed.bnbchain.org", ["bsc-dataseed.bnbchain.org"] * 2))

    def test_a_failed_transaction_read_through_a_further_source(self):
        reverted = dict(self.receipt, status="0x0", logs=[])
        got = self.look(None, reverted, reverted)
        self.assertEqual((got["confirmed"], got["failed"], got["outputs"], got["receipt_from"]), (True, True, [], self.both()))

    def test_the_report_says_how_many_receipts_a_source_gave(self):
        from tests import test_triggers as t        # it imports this file
        two = "eth.drpc.org and rpc.mevblocker.io"
        for hosts, want in (([two, two], f"alarm 2 (receipts from {two})"), ([two, None], f"alarm 2 (1 receipt from {two})"), ([None, None], "alarm 2"),
                            ([two, two, None, "other"], f"alarm 4 (2 receipts from {two}, 1 receipt from other)")):
            with self.subTest(want):
                data = t.inputs([t.trigger("0x" + h(f"tx{i}"), **{"from": "ethereum", "source_token": "0xusd"}) for i in range(len(hosts))])
                F, facts = triggers.check(data)
                wanted = triggers.wanted_deposits(facts["triggers"], F.flagged, 20)
                data["deposits"] = {triggers.deposit_key(x): dict(t.GOOD, failed=True, **({"receipt_from": host} if host else {})) for x, host in zip(wanted, hosts)}
                self.assertIn("   ethereum: " + want, triggers.report(data, F, facts, wanted, t.BOOK)[0])


if __name__ == "__main__":
    unittest.main()
