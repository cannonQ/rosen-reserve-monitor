"""Offline tests for checks/seed.py. Run: python3 -m unittest tests.test_seed

fixtures/seed/real.json.gz holds four real rows of the trigger table (generations 1, 3 and 2, spent, and one unspent) and what an Ergo node
answered about them, by path. The public nodes here answer from it; a test changes the reply of one of them, or the table."""
import contextlib
import copy
import gzip
import hashlib
import io
import json
import pathlib
import shutil
import sys
import tempfile
import unittest
import urllib.parse
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import seed as c  # noqa: E402
from readers import _http, ergo_scan  # noqa: E402

REAL = json.loads(gzip.decompress((ROOT / "tests/fixtures/seed/real.json.gz").read_bytes()))
A, B, C, D = "node.ergopool.io", "ergo1.oette.info", "node-p2p.ergoplatform.com", "node.ergo.watch"
OWN = "127.0.0.1:9053"
GONE = (404, {"error": 404, "reason": "not-found", "detail": None})
BOX, TX = "/blockchain/box/byId/", "/blockchain/transaction/byId/"
OTHER = "ab" * 32
TOP = REAL["meta"]["scanned_to"]


class Table(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder, self.progress = pathlib.Path(tmp.name) / "table", pathlib.Path(tmp.name) / "seed"
        self.folder.mkdir()
        shutil.copy(ROOT / "tests/fixtures/ergo_scan/contracts.json", self.folder)
        self.rows, self.meta = copy.deepcopy(REAL["rows"]), copy.deepcopy(REAL["meta"])
        self.changes, self.calls, self.sleeps = {}, [], []      # (host or None, path) -> reply, or a function of the usual reply
        for p in (mock.patch.object(c, "FOLDER", self.folder), mock.patch.object(c, "PROGRESS", self.progress), mock.patch.object(_http, "_transport", self.transport),
                  mock.patch.object(_http, "_sleep", self.sleeps.append), mock.patch.dict(_http._last_call), mock.patch.dict(_http.SLOW_HOSTS),
                  mock.patch.object(_http, "NO_REDIRECT_HOSTS", set())):
            p.start()
            self.addCleanup(p.stop)

    def transport(self, url, body, headers, timeout):
        u = urllib.parse.urlsplit(url)
        path = u.path + ("?" + u.query if u.query else "")
        self.assertIsNone(body)
        self.assertEqual(headers["User-Agent"], "rosen-reserve-monitor/0")
        self.calls.append((u.netloc, path))
        if path == "/info":
            reply = {"network": "mainnet", "appVersion": "6", "isExplorer": u.netloc != D, "fullHeight": TOP + 12, "headersHeight": TOP + 12}
        elif path == "/blockchain/indexedHeight":
            reply = {"indexedHeight": TOP + 12, "fullHeight": TOP + 12}
        else:
            reply = copy.deepcopy(REAL["replies"].get(path, GONE))
        change = self.changes.get((u.netloc, path), self.changes.get((None, path)))
        if change is not None:
            reply = change(reply) if callable(change) else change
        if isinstance(reply, BaseException):
            raise reply
        status, reply = reply if isinstance(reply, tuple) else (200, reply)
        return status, json.dumps(reply, indent=2).encode()

    def save(self):
        """The table on disk, its hashes right: a forger can compute them too."""
        files = {"triggers.jsonl": "".join(json.dumps(r) + "\n" for r in self.rows), "commitments.jsonl": '{"watchers":[]}\n', "rejected.jsonl": ""}
        for name, text in files.items():
            (self.folder / name).write_text(text)
        meta = dict(self.meta, sha256={n: hashlib.sha256(t.encode()).hexdigest() for n, t in files.items()})
        meta.setdefault("contracts_sha256", hashlib.sha256((self.folder / "contracts.json").read_bytes()).hexdigest())
        (self.folder / "meta.json").write_text(json.dumps(meta))

    def read_to(self, height):
        """The table as if it had been read to `height`, a block of the fixture, and with that one block saved."""
        block = REAL["replies"][f"/blocks/chainSlice?fromHeight={height - 1}&toHeight={height}"][-1]
        self.meta.update(scanned_to=height, scanned_to_id=block["id"], scanned_to_time=block["timestamp"] // 1000, block_ids=[[height, block["id"]]])

    def run_it(self, *args, save=True):
        if save:
            self.save()
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        self.calls.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = c.main(list(args))
        self.assertEqual({p.name: p.read_bytes() for p in self.folder.iterdir()}, before, "the command wrote beside the table")
        self.text = out.getvalue()
        self.assertIn(f"exit {code}", self.text)
        return code

    def boxes_asked(self, host=None):
        return [p[len(BOX):] for h, p in self.calls if p.startswith(BOX) and host in (None, h)]

    def differs(self, message, *args, code=2):
        self.assertEqual(self.run_it(*args), code, self.text)
        self.assertIn(message, self.text)
        self.assertIn("differ or not on chain: 1", self.text)
        self.assertIn("confirmed: 3 of 4", self.text)


    def differs_not(self, message, *args):
        """Not read, and no difference: exit 3."""
        self.assertEqual(self.run_it(*args, "--fresh"), 3, self.text)
        self.assertIn("triggers.jsonl: NOT ALL COULD BE READ\n", self.text)
        self.assertIn(message, self.text)
        self.assertIn("differ or not on chain: 0", self.text)
        self.assertIn("NOT READ: 1\n", self.text)
        self.assertIn("confirmed: 3 of 4", self.text)


class Confirmed(Table):
    def test_every_row_from_two_nodes(self):
        self.assertEqual(self.run_it(), 0)
        self.assertIn("ALL 4 ROWS LOOKED UP ARE CONFIRMED", self.text)
        self.assertIn("confirmed: 4 of 4", self.text)
        self.assertIn(f"4 by https://{B} and https://{A}", self.text)
        for host in (A, B):
            self.assertEqual(sorted(self.boxes_asked(host)), sorted(r["box"] for r in self.rows))
        self.assertEqual(self.boxes_asked(C), [])
        for host in (C, A):
            self.assertEqual([p[len(TX):] for h, p in self.calls if p.startswith(TX) and h == host], [r["spent"]["tx"] for r in self.rows[:3]])
        self.assertEqual(len([p for _, p in self.calls if p.startswith(TX)]), 6)
        self.assertIn("spent since the table was read, not counted as confirmed: 0", self.text)
        self.assertIn("rows made or spent above that height: 0\n", self.text)
        self.assertIn(f"not used: https://{D}: it keeps no index of spent boxes", self.text)
        self.assertIn("the 31 saved blocks", self.text)
        self.assertIn("nothing above says that the table is complete", self.text)
        self.assertIn("Level 1 of 3", self.text)
        self.assertEqual({A, B, C, D}, _http.NO_REDIRECT_HOSTS)

    def test_own_node(self):
        self.assertEqual(self.run_it("--node", f"http://{OWN}"), 0)
        self.assertIn("Level 3 of 3", self.text)
        self.assertEqual({h for h, _ in self.calls}, {OWN})
        self.assertEqual(len([p for _, p in self.calls if p.startswith(TX)]), 7)      # 4 made, 3 spent

    def test_proof(self):
        self.assertEqual(self.run_it("--proof"), 0)
        self.assertIn("Level 2 of 3", self.text)
        self.assertEqual(len([p for h, p in self.calls if "/proofFor/" in p and h == A]), 7)
        self.assertEqual(len([p for h, p in self.calls if "chainSlice" in p and h == B]), 8)      # 7 and the saved blocks

    def test_only_reading_paths(self):
        for args in ((), ("--proof",), ("--node", f"http://{OWN}")):
            self.run_it(*args)
            self.assertTrue(all(p == "/info" or p.startswith(("/blockchain/", "/blocks/")) for _, p in self.calls))

    def test_spent_after_the_table_was_read(self):
        row, spent = self.rows[1], self.rows[1]["spent"]
        self.read_to(row["height"])
        self.rows = [self.rows[0], dict(row, spent=None), self.rows[2]]
        line = f"spent after the table was read: box {row['box']}, at height {spent['height']} by {spent['tx']}, says "
        for args, who in (((), f"https://{A} and https://{B}"), (("--proof",), f"https://{A} and https://{B}"), (("--node", f"http://{OWN}"), f"http://{OWN}")):
            with self.subTest(args):
                self.assertEqual(self.run_it(*args), 0)
                self.assertIn(line + who + "\n", self.text)
                self.assertIn("triggers.jsonl: 2 OF 3 ROWS LOOKED UP ARE CONFIRMED, 1 SPENT SINCE THE TABLE WAS READ\n", self.text)
                self.assertNotIn("ALL ", self.text)
                self.assertIn("confirmed: 2 of 3", self.text)
                self.assertIn("not counted as confirmed: 1", self.text)
                self.assertIn("rows made or spent above that height: 0\n", self.text)

    def test_the_two_nodes_differ_on_a_later_spend(self):
        """The one that has it unspent may be a block behind, so the row does not differ. The report says whose word it is."""
        row, spent = self.rows[1], self.rows[1]["spent"]
        self.read_to(row["height"])
        self.rows = [self.rows[0], dict(row, spent=None), self.rows[2]]
        for late, other in ((A, B), (B, A)):
            self.changes = {(late, BOX + row["box"]): lambda b: dict(b, spentTransactionId=None)}
            self.assertEqual(self.run_it("--fresh"), 0)
            self.assertIn(f"by {spent['tx']}, says https://{other}; https://{late} has it unspent", self.text)
            self.assertIn("1 SPENT SINCE THE TABLE WAS READ", self.text)

    def test_two_nodes_that_name_different_later_spends(self):
        real = c.compare_spend

        def two(base, row, box, last):
            return ([], (TOP + 1, base[-3:])) if row["box"] == self.rows[3]["box"] else real(base, row, box, last)
        with mock.patch.object(c, "compare_spend", two):
            self.assertEqual(self.run_it(), 0)
        self.assertIn(f"by .io, says https://{A}\n", self.text)
        self.assertIn(f"by nfo, says https://{B}\n", self.text)
        self.assertIn("1 SPENT SINCE THE TABLE WAS READ", self.text)

    def test_a_row_spent_above_the_height_of_the_table(self):
        self.read_to(self.rows[0]["height"])
        self.rows = self.rows[:1]
        self.assertEqual(self.run_it(), 0)
        self.assertIn("rows made or spent above that height: 1. An update can leave a few", self.text)

    def test_what_was_not_checked_is_named(self):
        for args in ((), ("--proof",), ("--node", f"http://{OWN}")):
            self.run_it(*args)
            line = next(x for x in self.text.splitlines() if x.startswith("NOT CHECKED: contracts.json"))
            for name in ("commitments.jsonl", "rejected.jsonl", "deposit-alarms.json", "unknown_contracts", "lists_only", "newest", "chain_height"):
                self.assertIn(name, line)

    def test_a_false_reply_about_a_later_spend(self):
        """A transaction that does not hash to its id shows no spend: the third node is asked in place of the one that gave it."""
        row = self.rows[3]

        def lie(t):
            t["inclusionHeight"], t["inputs"][0]["boxId"] = TOP + 5, row["box"]
            return t
        self.changes = {(A, BOX + row["box"]): lambda b: dict(b, spentTransactionId=row["tx"]), (A, TX + row["tx"]): lie}
        self.assertEqual(self.run_it(), 0)
        self.assertIn("ALL 4 ROWS LOOKED UP ARE CONFIRMED\n", self.text)
        self.assertIn(f"1 by https://{B} and https://{C}", self.text)

    def test_the_fixture_has_the_contracts_of_the_table(self):
        path = ROOT / "state/ergo-scan/contracts.json"
        if not path.exists():
            self.skipTest("no state/ in this copy")
        self.assertEqual(path.read_bytes(), (ROOT / "tests/fixtures/ergo_scan/contracts.json").read_bytes())


class Differs(Table):
    def test_each_field_of_the_row(self):
        for key, value in [("tx", OTHER), ("height", 5), ("event", OTHER), ("source_tx", "x"), ("from", "doge"), ("to", "doge"), ("from_address", "x"), ("to_address", "x"),
                           ("amount", "1"), ("bridge_fee", "1"), ("network_fee", "1"), ("source_token", "x"), ("target_token", "x"), ("source_block", "x"),
                           ("source_height", 1), ("watchers", 1), ("more", 1)]:
            with self.subTest(key):
                self.rows = copy.deepcopy(REAL["rows"])
                self.rows[0][key] = value
                self.differs(f"https://{A}: {key}: the table has")
                self.assertIn(f"https://{B}: {key}: the table has", self.text)

    def test_a_missing_field(self):
        del self.rows[0]["amount"]
        self.differs("amount: the table has nothing, the chain has")

    def test_a_number_is_not_its_text(self):
        self.rows[0]["amount"] = int(self.rows[0]["amount"])
        self.differs("amount: the table has")

    def test_contract(self):
        self.rows[0]["contract"] = "2:ergo"
        self.differs(f"contract: the table has 2:ergo, the box has the script of {REAL['rows'][0]['contract']}")
        self.rows[0]["contract"] = "9:ergo"
        self.differs("contract 9:ergo is not in contracts.json")

    def test_box_not_on_chain(self):
        box = self.rows[0]["box"]
        self.rows[0]["box"] = OTHER
        self.differs(f"https://{A}: NOT ON CHAIN")
        self.assertIn(f"DIFFERS: box {OTHER}", self.text)
        self.assertIn(f"the reply of https://{B}: not found", self.text)
        self.assertNotIn(box, self.text)

    def test_one_node_alone_does_not_have_it(self):
        self.changes[B, BOX + self.rows[0]["box"]] = GONE
        self.differs(f"https://{B}: NOT ON CHAIN")
        self.assertNotIn(f"https://{A}: NOT ON CHAIN", self.text)

    def test_contents_that_do_not_hash_to_the_id(self):
        """Such a reply is false and says nothing about the row: another node is asked, and the row is not read if none is left."""
        def lie(b):
            return dict(b, value=b["value"] + 1)
        self.changes[B, BOX + self.rows[0]["box"]] = lie
        self.assertEqual(self.run_it(), 0)
        self.assertIn(f"1 by https://{C} and https://{A}", self.text)
        self.changes[C, BOX + self.rows[0]["box"]] = lie
        self.differs_not("do not hash to that id")
        self.changes[OWN, BOX + self.rows[0]["box"]] = lie
        self.differs_not("do not hash to that id", "--node", f"http://{OWN}")

    def test_a_box_without_the_watcher_token(self):
        """A stranger's box at the address of a trigger: right id, right registers, no token of the bridge."""
        raw = copy.deepcopy(REAL["replies"][BOX + self.rows[0]["box"]])
        for assets, why in ([], "holds no token"), ([{"tokenId": OTHER, "amount": 5}], "its first token is not"):
            raw["assets"] = assets
            raw["boxId"] = self.rows[0]["box"] = ergo_scan.box_id(raw, raw["transactionId"], raw["index"])
            self.changes[None, BOX + raw["boxId"]] = raw
            self.differs("the box is no trigger of the bridge")
            self.assertIn(why, self.text)

    def test_a_box_that_cannot_be_read(self):
        raw = copy.deepcopy(REAL["replies"][BOX + self.rows[0]["box"]])
        raw["additionalRegisters"]["R5"] = "0e00"
        raw["boxId"] = self.rows[0]["box"] = ergo_scan.box_id(raw, raw["transactionId"], raw["index"])
        self.changes[None, BOX + raw["boxId"]] = raw
        self.differs("the box cannot be read as a trigger")

    def test_spend_state(self):
        spent = self.rows[0]["spent"]
        self.rows[0]["spent"] = None
        self.differs(f"the table has it unspent at height {TOP}, this source has it spent by {spent['tx']} at height {spent['height']}")
        self.rows = copy.deepcopy(REAL["rows"])
        self.rows[3]["spent"] = spent
        self.differs(f"the table has it spent by {spent['tx']}, this source has it unspent")

    def test_spent_by_another_transaction(self):
        true = self.rows[0]["spent"]["tx"]
        self.rows[0]["spent"]["tx"] = OTHER
        self.differs(f"the table has it spent by {OTHER}, this source by {true}")

    def test_a_spend_in_the_last_block_of_the_table(self):
        spent = self.rows[0]["spent"]
        self.rows[0]["spent"] = None
        self.rows, self.meta["scanned_to"], self.meta["block_ids"] = self.rows[:1], spent["height"], []
        self.assertEqual(self.run_it(), 2)
        self.assertIn(f"the table has it unspent at height {spent['height']}, this source has it spent", self.text)

    def test_one_node_differs_and_no_other_answers(self):
        for host in (B, C):
            self.changes[host, BOX + self.rows[0]["box"]] = (400, {})
        self.rows[0]["amount"] = "1"
        self.differs(f"https://{A}: amount: the table has")

    def test_the_row_is_printed(self):
        self.rows[0]["amount"] = "1"
        self.differs("  the row: " + json.dumps(self.rows[0])[:300])

    def test_a_later_spend_by_a_transaction_that_does_not_spend_it(self):
        box = self.rows[3]["box"]
        for tx, fields in (self.rows[3]["tx"], {"inclusionHeight": TOP + 5}), (OTHER, None):
            self.changes[None, BOX + box] = lambda b: dict(b, spentTransactionId=tx)
            if fields:
                self.changes[None, TX + tx] = lambda t: dict(t, **fields)
            self.differs(f"unspent at height {TOP}, this source has it spent by {tx}")

    def test_a_row_twice(self):
        self.rows.append(self.rows[0])
        self.assertEqual(self.run_it(), 2)
        self.assertIn(f"TWICE IN THE TABLE: box {self.rows[0]['box']}", self.text)

    def test_a_difference_goes_before_a_failed_read(self):
        self.rows[0]["amount"] = "1"
        self.changes[None, BOX + self.rows[1]["box"]] = (400, {})
        self.assertEqual(self.run_it(), 2)
        self.assertIn("NOT READ: 1", self.text)

    def test_many_differences_are_all_named(self):
        for r in self.rows:
            r["amount"] = "1"
        with mock.patch.object(c, "FULL_ROWS", 1):
            self.assertEqual(self.run_it(), 2)
        self.assertTrue(all(f"DIFFERS: box {r['box']}" in self.text for r in self.rows))
        self.assertEqual(self.text.count("  the row: "), 1)

    def test_text_of_a_stranger_is_escaped(self):
        self.rows[0]["to_address"] = "a\x1b[2Jb"
        self.differs("to_address")
        self.assertNotIn("\x1b", self.text)


class Deeper(Table):
    """What the reading of the transactions shows. The one that made the box is read with --node and --proof, the one that spent it always."""
    modes = (("--node", f"http://{OWN}"), ("--proof",))

    def both(self, message, always=False):
        for args in self.modes + ((),) * always:
            with self.subTest(args):
                self.differs(message, *args)

    def test_time_and_spend_of_the_row(self):
        for where, key, value, message in (("row", "time", 1, "time: the table has 1"), ("spent", "height", 5, "spent.height: the table has 5"),
                                           ("spent", "time", 1, "spent.time: the table has 1"), ("spent", "kind", "fraud", "spent.kind"),
                                           ("spent", "payment", "x", "spent.payment"), ("spent", "paid_to_recipient", "7", "spent.paid_to_recipient")):
            self.rows = copy.deepcopy(REAL["rows"])
            (self.rows[1] if where == "row" else self.rows[1]["spent"])[key] = value
            self.both(message, always=where == "spent")
        self.rows = copy.deepcopy(REAL["rows"])
        self.rows[1]["time"] = 1
        self.assertEqual(self.run_it(), 0)
        self.assertIn("Not compared: the time of a row.", self.text)

    def test_spending_transaction(self):
        tx = self.rows[0]["spent"]["tx"]

        def other_input(t):
            t["inputs"][1]["boxId"] = OTHER
            return t
        self.changes = {(None, TX + tx): GONE}
        self.both(f"spend: transaction {tx} was not found", always=True)
        self.changes = {(None, TX + tx): other_input}
        for args in self.modes + ((),):
            self.differs_not(f"false reply: the contents it gives for transaction {tx[:20]}", *args)
        for change in ((400, {}), other_input, GONE):      # one node alone: the two others give the same
            self.changes = {(C, TX + tx): change}
            self.assertEqual(self.run_it(), 0)
            self.assertEqual(list(dict.fromkeys(h for h, p in self.calls if p == TX + tx)), [C, A, B])
        self.changes = {(None, TX + tx): (400, {})}
        self.differs_not("HTTP 400")
        self.changes = {(h, TX + tx): (400, {}) for h in (B, C)}
        self.differs_not("HTTP 400")       # one node is not two

    def test_nodes_that_show_a_spend_otherwise(self):
        """The hash binds neither the height nor the address of an input. One node that lies about them neither confirms a false row nor
        makes a true one differ."""
        tx, true = self.rows[0]["spent"]["tx"], copy.deepcopy(self.rows)

        def no_guards(t):
            for i in t["inputs"]:
                i["address"] = "x"
            return t
        lies = (("height", 7, lambda t: dict(t, inclusionHeight=7)), ("time", 7, lambda t: dict(t, timestamp=7000)), ("kind", "other", no_guards))
        for key, value, lie in lies:
            for liar in (A, B, C):
                for args in ((), ("--proof",)):
                    with self.subTest(key=key, liar=liar, args=args):
                        self.rows = copy.deepcopy(true)
                        self.changes = {(liar, TX + tx): lie}
                        self.assertEqual(self.run_it(*args), 0, self.text)
                        self.rows[0]["spent"][key] = value
                        if key == "kind":
                            self.rows[0]["spent"]["payment"] = None
                        self.differs(f"spent.{key}: the table has", *args)
        self.rows = true
        self.changes = {(A, TX + tx): lies[0][2], (B, "/info"): (400, {})}      # two nodes are left, and they differ
        self.differs_not(f"https://{A} and https://{C} do not give the same account of transaction {tx[:20]}")

    def one_lies(self, n, lie, **false):
        """The lie of one node about the spend of row `n`, which says `false` of it: found by every way to run, whichever node it is."""
        tx, true = self.rows[n]["spent"]["tx"], copy.deepcopy(self.rows)
        for liar in (A, B, C):
            for args in ((), ("--proof",)):
                with self.subTest(liar=liar, args=args):
                    self.rows = copy.deepcopy(true)
                    self.changes = {(liar, TX + tx): lie}
                    self.assertEqual(self.run_it(*args), 0, self.text)
                    self.rows[n]["spent"].update(false)
                    for key in false:
                        self.differs(f"spent.{key}: the table has", *args)
        self.changes = {(OWN, TX + tx): lie}
        self.differs_not("false reply", "--node", f"http://{OWN}")
        self.changes = {(h, TX + tx): lie for h in (A, B)}       # two that lie alike are not believed either: such a reply never counts
        self.differs_not("false reply")

    def test_a_node_that_labels_another_output_with_the_address_of_the_recipient(self):
        row = self.rows[1]
        self.assertEqual(row["spent"]["outputs_to_recipient"], 1)

        def lie(t):
            next(o for o in t["outputs"][::-1] if o["address"] != row["to_address"])["address"] = row["to_address"]
            return t
        self.one_lies(1, lie, outputs_to_recipient=2, paid_to_recipient="2478631893065")

    def test_a_node_that_hides_the_payout(self):
        row = self.rows[1]

        def lie(t):
            for o in t["outputs"]:
                if o["address"] == row["to_address"]:
                    o["address"] = t["outputs"][0]["address"]
            return t
        self.one_lies(1, lie, outputs_to_recipient=0, paid_to_recipient="0")

    def test_a_node_that_renames_a_register(self):
        paid = self.rows[2]["spent"]["payment"]

        def lie(t):
            for o in t["outputs"]:
                regs = o["additionalRegisters"]
                if paid in regs.get("R4", ""):
                    o["additionalRegisters"] = {f"R{int(k[1]) + 1}": v for k, v in regs.items()}
            return t
        self.one_lies(2, lie, payment=None)

    def test_the_address_of_a_script(self):
        """Pay-to-public-key and pay-to-script from real outputs. Pay-to-script-hash: the form of its script, and an address that decodes to it."""
        outputs = [o for path, t in REAL["replies"].items() if path.startswith(TX) for o in t["outputs"]]
        self.assertEqual({o["address"][0] == "9" for o in outputs}, {True, False})
        for o in outputs:
            self.assertEqual(c.address_of(o["ergoTree"]), o["address"])
        text, n = c.address_of("00ea02d193b4cbe4e3010e040004300e18" + "ab" * 24 + "d40801"), 0
        for x in text:
            n = n * 58 + ergo_scan.ALPHABET.index(x)
        raw = n.to_bytes(29, "big")
        self.assertEqual((raw[0], raw[1:25].hex(), raw[25:]), (2, "ab" * 24, c.raw_hash(raw[:25])[:4]))
        self.assertEqual(ergo_scan.tree_of(c.address_of("0008cd" + "05" * 33)).hex(), "0008cd" + "05" * 33)      # no public key: the script itself

    def test_transaction_not_there(self):
        self.changes[None, TX + self.rows[0]["tx"]] = GONE
        self.both(f"made: transaction {self.rows[0]['tx']} was not found")

    def test_a_reply_that_does_not_hash_to_the_ids(self):
        def other_input(t):
            t["inputs"][0]["boxId"] = OTHER
            return t

        def other_id(t):
            t["outputs"][-1]["boxId"] = OTHER
            return t
        for lie in (other_input, other_id):
            self.changes = {(None, TX + self.rows[0]["tx"]): lie}
            for args in self.modes:
                self.differs_not(f"false reply: the contents it gives for transaction {self.rows[0]['tx'][:20]}", *args)
            self.changes = {(A, TX + self.rows[0]["tx"]): lie}
            self.assertEqual(self.run_it("--proof"), 0)

    def test_a_box_that_its_transaction_does_not_make(self):
        """The forgery that the hash of the box alone does not show: contents of one's own, with the id of a real transaction."""
        raw = copy.deepcopy(REAL["replies"][BOX + self.rows[3]["box"]])
        raw["creationHeight"] += 1
        raw["boxId"] = self.rows[3]["box"] = ergo_scan.box_id(raw, raw["transactionId"], raw["index"])
        self.changes[None, BOX + raw["boxId"]] = raw
        self.both("does not make this box")
        self.assertEqual(self.run_it(), 0)      # two nodes that both lie are believed at level 1, as its text says
        self.assertIn("are the word of these two nodes", self.text)

    def test_a_box_that_the_transaction_shows_otherwise(self):
        """The hashed bytes do not say where a register ends: the same bytes and the same id, and the last byte of R6 is one of R7."""
        def split(t):
            regs = next(o for o in t["outputs"] if o["boxId"] == self.rows[1]["box"])["additionalRegisters"]
            regs["R6"], regs["R7"] = regs["R6"] + regs["R7"][:2], regs["R7"][2:]
            return t
        self.changes[None, TX + self.rows[1]["tx"]] = split
        self.both("the box cannot be read as a trigger")

    def test_a_time_that_is_not_that_of_the_block(self):
        self.rows[0]["time"] += 1
        self.changes[A, TX + self.rows[0]["tx"]] = lambda t: dict(t, timestamp=t["timestamp"] + 1000)
        self.differs(f"https://{B}: time: the table has", "--proof")

    def test_a_spend_that_does_not_spend(self):
        tx = self.rows[1]["spent"]["tx"]
        self.changes[None, BOX + self.rows[0]["box"]] = lambda b: dict(b, spentTransactionId=tx)
        self.rows[0]["spent"] = self.rows[1]["spent"]
        self.both(f"spend: transaction {tx} does not spend this box", always=True)

    def test_proof(self):
        """A proof that fails, or a block that two nodes do not give alike, says nothing about the row."""
        def flipped(p):
            p["levels"][0][1] ^= 1
            return p

        def elsewhere(slice_):
            slice_[-1]["votes"] = "010000"
            slice_[-1]["id"] = ergo_scan.header_id(slice_[-1])
            return slice_
        for txid, at in ((self.rows[0]["tx"], self.rows[0]["height"]), (self.rows[0]["spent"]["tx"], self.rows[0]["spent"]["height"])):
            block = REAL["replies"][TX + txid]["blockId"]
            path, slice_ = f"/blocks/{block}/proofFor/{txid}", f"/blocks/chainSlice?fromHeight={at - 1}&toHeight={at}"
            for where, change, message in ((path, flipped, f"the proof this node gave for transaction {txid[:20]}"),
                                           (TX + txid, lambda t: dict(t, blockId=OTHER), f"the block or time given for transaction {txid[:20]}")):
                with self.subTest(message):
                    for liar in (A, B, C):
                        self.changes = {(liar, where): change}
                        self.assertEqual(self.run_it("--proof"), 0, self.text)
                    self.changes = {(None, where): change}
                    self.differs_not(message, "--proof")
            for liar in (A, B, C):
                self.changes = {(liar, slice_): elsewhere}
                self.assertEqual(self.run_it("--proof"), 0, self.text)
            self.changes[C, "/info"] = (400, {})
            self.changes[B, slice_] = elsewhere
            self.differs_not(f"https://{A} and https://{B} do not give the same block at height {at}", "--proof")

    def test_a_proof_that_cannot_be_read(self):
        row = self.rows[0]
        path = f"/blocks/{REAL['replies'][TX + row['tx']]['blockId']}/proofFor/{row['tx']}"
        for reply in ((500, {}), lambda p: dict(p, leafData=OTHER), lambda p: dict(p, levels=[["ab", 0]]),
                      lambda p: dict(p, levels=[[OTHER, 2]]), GONE):
            self.changes = {(A, path): reply}
            self.assertEqual(self.run_it("--proof"), 0)
            self.changes = {(None, path): reply}
            self.differs_not("  1 times: ", "--proof")

    def test_a_true_proof_for_another_transaction(self):
        """It leads to the root of the block, and says nothing about the transaction that was asked for."""
        row, real = self.rows[0], c.root_of
        self.changes[None, f"/blocks/{REAL['replies'][TX + row['tx']]['blockId']}/proofFor/{row['tx']}"] = lambda p: dict(p, leafData=OTHER)
        with mock.patch.object(c, "root_of", lambda p: real(dict(p, leafData=row["tx"]) if p["leafData"] == OTHER else p)):
            self.differs_not("a proof for another transaction", "--proof")

    def test_a_block_with_one_transaction(self):
        """An odd row in the hash tree has no neighbour: the proof gives an empty one."""
        t = {"id": OTHER, "inputs": [{"spendingProof": {"proofBytes": "aa"}}]}
        three = [t, dict(t, id="cd" * 32), dict(t, id="ef" * 32)]
        leaf = lambda x: c.raw_hash(b"\0" + x)
        witness = leaf(c.raw_hash(b"\xaa")[1:])
        self.assertEqual(c.root_of({"leafData": OTHER, "levels": [[witness.hex(), 0]]}), ergo_scan.transactions_root([t]))
        pair = lambda *x: c.raw_hash(b"\1" + b"".join(x))
        ids = [leaf(bytes.fromhex(x["id"])) for x in three]
        levels = [[ids[1].hex(), 0], [pair(ids[2], witness).hex(), 0], [pair(pair(witness, witness)).hex(), 0]]
        self.assertEqual(c.root_of({"leafData": OTHER, "levels": levels}), ergo_scan.transactions_root(three))
        odd = pair(pair(ids[0], ids[1]), pair(ids[2]))
        self.assertEqual(c.root_of({"leafData": three[2]["id"], "levels": [["", 0], [pair(ids[0], ids[1]).hex(), 1]]}), odd.hex())


class NotRead(Table):
    def test_a_failed_read_is_not_confirmed(self):
        for reply in ((500, {}), (429, {}), (404, {"message": "no route"}), OSError("down"), {"boxId": OTHER}, [], lambda b: dict(b, boxId=OTHER)):
            with self.subTest(str(reply)):
                self.changes[None, BOX + self.rows[0]["box"]] = reply
                self.assertEqual(self.run_it("--fresh"), 3)
                self.assertIn("NOT ALL COULD BE READ", self.text)
                self.assertIn("confirmed: 3 of 4", self.text)
                self.assertIn("NOT READ: 1", self.text)
                self.assertIn("differ or not on chain: 0", self.text)

    def test_one_node_is_not_two(self):
        for host in (B, C):
            self.changes[host, BOX + self.rows[0]["box"]] = (400, {})
        self.assertEqual(self.run_it(), 3)
        self.assertIn("NOT READ: 1", self.text)

    def test_the_third_node_stands_in(self):
        self.changes[A, BOX + self.rows[0]["box"]] = (400, {})
        self.assertEqual(self.run_it(), 0)
        self.assertIn(f"1 by https://{B} and https://{C}", self.text)
        self.assertEqual(self.boxes_asked(C), [self.rows[0]["box"]])

    def test_a_node_that_fails_goes_to_the_end(self):
        sources = c.Sources(["a", "b", "x"], 2)

        def read(base):
            if base == "a":
                raise c.SourceError("down")
            return base
        for _ in range(c.MOVE_AFTER):
            self.assertEqual([b for b, _ in sources.each(read)[0]], ["b", "x"])
        self.assertEqual(sources.bases, ["b", "x", "a"])
        self.assertEqual(sources.each(read), ([("b", "b"), ("x", "x")], []))

    def test_the_first_node_that_answers(self):
        sources, asked = c.Sources(["a", "b", "x"], 2), []

        def read(base):
            asked.append(base)
            if base == "a":
                raise c.SourceError("down")
            return base
        for _ in range(c.MOVE_AFTER + 1):
            self.assertEqual(sources.one(read), "b")
        self.assertEqual(asked, ["a", "b"] * c.MOVE_AFTER + ["b"])      # and then no longer first
        with self.assertRaisesRegex(c.SourceError, "down"):
            sources.one(lambda base: read("a"))

    def test_two_that_agree(self):
        sources, asked = c.Sources(["a", "b", "x"], 2), []

        def read(answers):
            def one(base):
                asked.append(base)
                if answers[base] is None:
                    raise c.SourceError("down")
                return answers[base]
            return one
        self.assertEqual(sources.agree(read(dict(a=1, b=1, x=1)), "thing", ["a", "b"]), (1, ["x", "a"]))
        self.assertEqual(asked, ["x", "a"])
        self.assertEqual(sources.agree(read(dict(a=1, b=1, x=2)), "thing", ["a", "b"]), (1, ["a", "b"]))
        self.assertEqual(sources.agree(read(dict(a=1, b=2, x=1)), "thing"), (1, ["a", "x"]))
        with self.assertRaisesRegex(c.BadReply, "a and b and x do not give the same thing"):
            sources.agree(read(dict(a=1, b=2, x=3)), "thing")
        with self.assertRaisesRegex(c.SourceError, "down"):
            sources.agree(read(dict(a=1, b=None, x=None)), "thing")
        for _ in range(c.MOVE_AFTER):
            sources.agree(read(dict(a=None, b=1, x=1)), "thing")
        asked.clear()
        sources.agree(read(dict(a=None, b=1, x=1)), "thing")
        self.assertEqual(asked, ["b", "x"])

    def test_failures_with_an_answer_between_them_do_not_add_up(self):
        sources, answers = c.Sources(["a", "b", "x"], 2), iter([0, 0, 1, 0, 0])

        def read(base):
            if base == "a" and not next(answers):
                raise c.SourceError("down")
            return base
        for _ in range(5):
            sources.each(read)
        self.assertEqual(sources.bases, ["a", "b", "x"])

    def test_rows_with_an_answer_between_them_do_not_stop_it(self):
        for r in self.rows[::2]:
            self.changes[None, BOX + r["box"]] = (400, {})
        with mock.patch.object(c, "STOP_AFTER", 2):
            self.assertEqual(self.run_it(), 3)
        self.assertIn("NOT READ: 2\n", self.text)
        self.assertIn("confirmed: 2 of 4", self.text)

    def test_it_waits_after_a_refusal(self):
        refusals = [(429, {})] * 2
        self.changes[A, BOX + self.rows[0]["box"]] = lambda usual: refusals.pop() if refusals else usual
        self.assertEqual(self.run_it(), 0)
        self.assertTrue(set(_http.BACKOFF[:2]) <= set(self.sleeps))
        self.assertEqual(self.boxes_asked(C), [])

    def test_it_stops_when_nothing_answers(self):
        for r in self.rows:
            self.changes[None, BOX + r["box"]] = (400, {})
        with mock.patch.object(c, "STOP_AFTER", 2):
            self.assertEqual(self.run_it(), 3)
        self.assertEqual(len(set(self.boxes_asked())), 2)
        self.assertIn("NOT READ: 4, 2 rows in a row could not be read", self.text)

    def test_fewer_than_two_nodes(self):
        for change in ({"network": "testnet"}, {"isExplorer": False}):
            for host in (B, C):
                self.changes[host, "/info"] = lambda d: dict(d, **change)
            self.assertEqual(self.run_it(), 3)
            self.assertIn("fewer than two public nodes", self.text)
        self.changes = {(h, "/blockchain/indexedHeight"): {"indexedHeight": TOP - 1} for h in (B, C)}
        self.assertEqual(self.run_it(), 3)
        self.assertEqual(self.boxes_asked(), [])

    def test_own_node_behind_or_not_on_this_machine(self):
        self.changes[OWN, "/blockchain/indexedHeight"] = {"indexedHeight": TOP - 1, "fullHeight": TOP - 1}
        self.changes[OWN, "/info"] = lambda d: dict(d, fullHeight=TOP - 1, headersHeight=TOP - 1)
        self.assertEqual(self.run_it("--node", f"http://{OWN}"), 3)
        self.assertIn("behind the table", self.text)

    def test_a_table_that_does_not_fit_together(self):
        self.save()
        (self.folder / "triggers.jsonl").write_text("")
        self.assertEqual(self.run_it(save=False), 3)
        self.assertIn("does not belong to meta.json", self.text)
        self.meta["contracts_sha256"] = OTHER
        self.assertEqual(self.run_it(), 3)
        self.assertIn("contracts.json is not the one", self.text)
        self.assertEqual(self.calls, [])

    def test_a_save_under_way(self):
        self.save()
        (self.folder / "meta.json.new").write_text("{}")
        self.assertEqual(self.run_it(save=False), 3)
        self.assertIn("cut off or is under way", self.text)

    def test_a_malformed_row(self):
        for change in ({"time": None}, {"time": "5"}, {"box": "../info"}, {"box": 5}, {"tx": None}, {"height": "5"}, {"height": True}, {"contract": []}, {"spent": {}}, {"spent": {"tx": "x", "height": 1}}):
            with self.subTest(change):
                self.rows[1] = dict(REAL["rows"][1], **change)
                self.assertEqual(self.run_it(), 3)
                self.assertIn("line 2 of triggers.jsonl is not a trigger row", self.text)
                self.assertEqual(self.calls, [])
        self.rows[1] = {k: v for k, v in REAL["rows"][1].items() if k != "time"}
        self.assertEqual(self.run_it(), 3)
        self.assertIn("line 2 of triggers.jsonl is not a trigger row\nNothing was checked.", self.text)

    def test_the_other_tables_must_belong_to_it(self):
        for name in ("commitments.jsonl", "rejected.jsonl"):
            with self.subTest(name):
                self.save()
                (self.folder / name).write_text("{}\n")
                self.assertEqual(self.run_it(save=False), 3)
                self.assertIn(f"{name} does not belong to meta.json", self.text)
                self.assertEqual(self.calls, [])

    def test_an_error_late_in_the_run_keeps_what_was_found(self):
        self.rows[0]["amount"] = "1"
        for where in ("add", "rewrite"):
            real, calls = getattr(c.Progress, where), []

            def full(progress, *args):
                calls.append(args)
                if where == "rewrite" and len(calls) == 1:
                    return real(progress)       # at the start there was room
                raise OSError(28, "No space left on device")
            with self.subTest(where), mock.patch.object(c.Progress, where, full):
                self.differs("amount: the table has")
                self.assertEqual("PROGRESS NOT SAVED: No space left on device" in self.text, where == "rewrite", self.text)
                self.assertNotIn("Nothing was checked", self.text)
        with mock.patch.object(c.Progress, "add", full), mock.patch.object(c.Progress, "rewrite", full):
            calls.clear()
            self.differs("PROGRESS NOT SAVED: No space left on device")

    def test_an_error_nobody_thought_of(self):
        real = c.check_row

        def check(row, *args):
            if row["box"] == self.rows[1]["box"]:
                raise KeyError("x")
            return real(row, *args)
        with mock.patch.object(c, "check_row", check):
            self.differs_not("1 times: KeyError")
            self.rows[0]["amount"] = "1"
            self.assertEqual(self.run_it(), 2)
        self.assertIn("DIFFERS: box", self.text)


class Blocks(Table):
    path = f"/blocks/chainSlice?fromHeight={TOP - 31}&toHeight={TOP}"

    def test_a_saved_block_that_is_not_there(self):
        self.meta["block_ids"][3][1] = OTHER
        self.assertEqual(self.run_it(), 2)
        self.assertIn(f"https://{A} and https://{B}: 1 of the 31 saved blocks are not in the main chain, the lowest at height {TOP - 27}", self.text)
        self.assertIn("confirmed: 4 of 4", self.text)

    def test_the_time(self):
        self.meta["scanned_to_time"] += 1
        self.assertEqual(self.run_it(), 2)
        self.assertIn("has the time", self.text)
        del self.meta["scanned_to_time"]
        self.assertEqual(self.run_it(), 2)
        self.assertIn("meta.json has None", self.text)

    def test_blocks_that_do_not_reach_the_height(self):
        for change in ({"scanned_to_id": OTHER}, {"block_ids": self.meta["block_ids"][:-1]}, {"block_ids": self.meta["block_ids"][:3] + self.meta["block_ids"][4:]}, {"block_ids": [1]}):
            self.meta = dict(copy.deepcopy(REAL["meta"]), **change)
            self.assertEqual(self.run_it(), 2)
            self.assertIn("do not follow each other", self.text)

    def test_not_read(self):
        for hosts in (A, B, C), (B, C):     # one node alone is not enough
            self.changes = {(h, self.path): (400, {}) for h in hosts}
            self.assertEqual(self.run_it(), 3)
            self.assertIn("triggers.jsonl: NOT ALL COULD BE READ\n", self.text)
            self.assertIn("confirmed: 4 of 4", self.text)
            self.assertIn("NOT READ: SourceError", self.text)

    def test_one_node_with_other_blocks(self):
        def other(blocks):
            blocks[-1]["votes"] = "010000"
            blocks[-1]["id"] = ergo_scan.header_id(blocks[-1])
            return blocks
        self.changes[A, self.path] = other
        self.assertEqual(self.run_it(), 0)
        self.assertIn(f"are the same at https://{B} and https://{C}", self.text)
        self.changes[C, "/info"] = (400, {})
        self.assertEqual(self.run_it(), 3)
        self.assertIn("do not give the same blocks", self.text)

    def test_no_blocks_named(self):
        for change in ([], None):
            self.meta["block_ids"] = change
            for args in ((), ("--proof",), ("--node", f"http://{OWN}")):
                self.assertEqual(self.run_it(*args), 3)
                self.assertIn("triggers.jsonl: NOT ALL COULD BE READ\n", self.text)
                self.assertIn("NOT READ: meta.json names no blocks", self.text)

    def test_a_table_far_above_its_own_height(self):
        """Spent rows made unspent, under a height so low that every spend would count as a later one."""
        true = copy.deepcopy(self.rows)
        for blocks in [], None, REAL["meta"]["block_ids"]:
            for r in self.rows:
                r["spent"] = None
            self.meta.update(scanned_to=1000, block_ids=blocks)
            for args in ((), ("--proof",), ("--node", f"http://{OWN}")):
                self.assertEqual(self.run_it(*args), 3)
                self.assertIn(f"the table says it was read to height 1000, and holds a row of height {true[3]['height']}\nNothing was checked.", self.text)
                self.assertEqual(self.calls, [])

    def test_how_far_a_row_may_lie_above_the_height(self):
        for rows, high in ([self.rows[3]], self.rows[3]["height"]), (self.rows[:1], self.rows[0]["spent"]["height"]):
            self.rows = rows
            self.meta["scanned_to"] = high - 720
            self.save()
            self.assertEqual(c.load(self.folder)[0], rows)
            self.meta["scanned_to"] -= 1
            self.save()
            with self.assertRaisesRegex(c.BadReply, f"read to height {high - 721}, and holds a row of height {high}"):
                c.load(self.folder)

    def test_nothing_confirmed(self):
        """All rows spent since, under a height that is not too far off and has its true block; or none that could be read."""
        self.read_to(self.rows[0]["height"])
        self.rows = [dict(self.rows[0], spent=None)]
        for args in ((), ("--proof",), ("--node", f"http://{OWN}")):
            self.assertEqual(self.run_it(*args), 3)
            self.assertIn("triggers.jsonl: NOTHING WAS CONFIRMED, 1 SPENT SINCE THE TABLE WAS READ\n", self.text)
            self.assertIn("confirmed: 0 of 1", self.text)
        self.changes[None, BOX + self.rows[0]["box"]] = (400, {})
        self.assertEqual(self.run_it(), 3)
        self.assertIn("triggers.jsonl: NOTHING WAS CONFIRMED\n", self.text)
        self.changes.clear()
        self.rows[0]["amount"] = "1"        # a difference still goes first
        self.assertEqual(self.run_it(), 2)
        self.assertIn("THE TABLE AND THE CHAIN DIFFER", self.text)


class Choice(Table):
    def test_sample(self):
        self.assertEqual(self.run_it("--sample", "2", "--seed", "5"), 0)
        first = self.boxes_asked(A)
        self.assertEqual(len(first), 2)
        self.assertIn("SAMPLE ONLY: 2 random rows of 4, seed 5", self.text)
        self.assertIn("would find it 2 times in 4 (calculated)", self.text)
        self.assertIn("NOT CHECKED: 2 rows of the table", self.text)
        self.run_it("--sample", "2", "--seed", "5")
        self.assertEqual(self.boxes_asked(A), first)
        self.assertGreater(len({tuple(self.boxes_asked(A)) for n in range(8) if not self.run_it("--sample", "2", "--seed", str(n))}), 1)

    def test_a_seed_is_made_and_printed(self):
        with mock.patch.object(c.secrets, "randbelow", lambda n: 77):
            self.run_it("--sample", "1")
        self.assertIn("seed 77", self.text)

    def test_since(self):
        first, second = sorted(self.rows[:3], key=lambda r: r["spent"]["height"])[-2:]
        self.assertEqual(self.run_it("--since", str(second["spent"]["height"])), 0)
        self.assertEqual(sorted(self.boxes_asked(A)), sorted([second["box"], self.rows[3]["box"]]))
        self.run_it("--since", str(first["spent"]["height"]))
        self.assertEqual(len(self.boxes_asked(A)), 3)
        self.assertIn("unspent: 3", self.text)

    def test_sample_and_since_together(self):
        """The chance is that among the rows of --since. The rows not chosen are counted against the whole table."""
        high = sorted(r["spent"]["height"] for r in self.rows[:3])[-1]
        self.assertEqual(self.run_it("--since", str(high), "--sample", "1", "--seed", "3"), 0)
        self.assertIn("SAMPLE ONLY: 1 random rows of 2, seed 3", self.text)
        self.assertIn("would find it 1 times in 2 (calculated)", self.text)
        self.assertIn("NOT CHECKED: 3 rows of the table that were not chosen", self.text)

    def test_an_empty_choice_checks_nothing(self):
        for rows, args in ([], ()), (self.rows[:3], ("--since", "99999999")):
            for mode in ((), ("--proof",), ("--node", f"http://{OWN}")):
                with self.subTest(args=args, mode=mode):
                    self.rows = rows
                    self.assertEqual(self.run_it(*args, *mode), 3)
                    self.assertIn("triggers.jsonl: NOTHING WAS CHECKED\n", self.text)
                    self.assertNotIn("Level", self.text)
        self.meta["scanned_to_time"] += 1
        self.assertEqual(self.run_it("--since", "99999999"), 2)

    def test_wrong_command_lines(self):
        for args in (["--sample", "0"], ["--seed", "1"], ["--node", "http://example.org:9053"], ["--node", f"http://{OWN}", "--proof"]):
            with self.subTest(args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                c.main(args)
            self.assertEqual(e.exception.code, 2)
        self.assertEqual(self.calls, [])


class Resume(Table):
    def interrupted(self):
        self.changes[None, BOX + self.rows[2]["box"]] = KeyboardInterrupt()
        self.assertEqual(self.run_it(), 3)
        self.assertIn("NOT READ: 2, the run was interrupted", self.text)
        self.assertIn("confirmed: 2 of 4", self.text)
        self.changes.clear()

    def test_goes_on_where_it_stopped(self):
        self.interrupted()
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.boxes_asked(A), [r["box"] for r in self.rows[2:]])
        self.assertIn("confirmed: 4 of 4, 2 of them by an earlier run that did not finish", self.text)
        self.assertIn(f"4 by https://{B} and https://{A}", self.text)
        self.assertEqual(self.run_it(), 0)      # that run finished: the next one asks for everything
        self.assertEqual(len(self.boxes_asked(A)), 4)
        self.assertNotIn("earlier run", self.text)

    def test_fresh(self):
        self.interrupted()
        self.run_it("--fresh")
        self.assertEqual(len(self.boxes_asked(A)), 4)

    def test_a_changed_row_is_read_again(self):
        self.interrupted()
        self.rows[0]["amount"] = "1"
        self.differs("amount: the table has")

    def test_an_unspent_row_is_read_again_when_the_table_moved(self):
        self.rows.insert(0, self.rows.pop())
        self.interrupted()
        self.read_to(self.rows[0]["height"])
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.boxes_asked(A), [self.rows[0]["box"], self.rows[2]["box"], self.rows[3]["box"]])

    def test_rows_confirmed_by_an_older_version_of_the_check_are_read_again(self):
        with mock.patch.object(c, "CHECK", c.CHECK - 1):
            self.interrupted()
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(len(self.boxes_asked(A)), 4)

    def test_rows_of_a_contract_that_changed_are_read_again(self):
        self.interrupted()
        real = c.scan.load_contracts

        def changed(folder):
            found = real(folder)
            found["by_key"][self.rows[0]["contract"]]["more"] = 1
            return found
        with mock.patch.object(c.scan, "load_contracts", changed):
            self.assertEqual(self.run_it(), 0)
        self.assertIn(self.rows[0]["box"], self.boxes_asked(A))

    def test_rows_confirmed_before_it_stopped_are_kept(self):
        for r in self.rows[1:]:
            self.changes[None, BOX + r["box"]] = (400, {})
        with mock.patch.object(c, "STOP_AFTER", 2):
            self.assertEqual(self.run_it(), 3)
        self.assertIn("2 rows in a row could not be read", self.text)
        self.changes.clear()
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.boxes_asked(A), [r["box"] for r in self.rows[1:]])

    def test_each_level_has_its_own(self):
        self.interrupted()
        self.run_it("--proof")
        self.assertEqual(len(self.boxes_asked(A)), 4)

    def test_a_row_that_was_not_read_or_differs_is_asked_again(self):
        self.changes[None, BOX + self.rows[1]["box"]] = (400, {})
        self.rows[0]["amount"] = "1"
        self.assertEqual(self.run_it(), 2)
        self.changes.clear()
        self.assertEqual(self.run_it(), 2)
        self.assertEqual(self.boxes_asked(A), [r["box"] for r in self.rows[:2]])

    def test_a_sample_leaves_the_rest_of_an_interrupted_run(self):
        self.interrupted()
        done = {r["box"] for r in self.rows[:2]}
        self.run_it("--sample", "3", "--seed", "1")
        chosen = {r["box"] for r in c.random.Random(1).sample(self.rows, 3)}
        self.assertEqual(set(self.boxes_asked(A)), chosen - done)
        self.run_it()
        self.assertEqual(set(self.boxes_asked(A)), {r["box"] for r in self.rows} - (done - chosen))

    def test_a_row_spent_later_is_listed_again(self):
        row = self.rows[1]
        self.read_to(row["height"])
        self.rows = [dict(row, spent=None), self.rows[0], self.rows[2]]
        self.changes[None, BOX + self.rows[2]["box"]] = KeyboardInterrupt()
        self.assertEqual(self.run_it(), 3)
        self.assertIn("confirmed: 1 of 3", self.text)
        self.changes.clear()
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.boxes_asked(A), [self.rows[0]["box"], self.rows[2]["box"]])
        self.assertIn(f"spent after the table was read: box {row['box']}", self.text)

    def test_a_line_cut_off(self):
        self.interrupted()
        path = self.progress / "boxes.jsonl"
        path.write_bytes(path.read_bytes()[:-20])
        self.assertEqual(self.run_it(), 0)
        self.assertEqual(self.boxes_asked(A), [r["box"] for r in self.rows[1:]])

    def test_two_runs_at_once(self):
        self.save()
        first = c.Progress("boxes", False)
        self.addCleanup(first.lock.close)
        self.assertEqual(self.run_it(), 3)
        self.assertIn("another run of this check", self.text)


if __name__ == "__main__":
    unittest.main()
