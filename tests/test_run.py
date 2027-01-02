"""Offline tests of checks/run.py. No network: the checks are stood in for by small programs.   python3 -m unittest tests.test_run"""
import contextlib
import copy
import fcntl
import gzip
import io
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import events as E, reserves as R, run, status, triggers as T  # noqa: E402
from readers import ergo_scan  # noqa: E402
from tools import publish_live as P  # noqa: E402
from tests import test_payouts as held_payouts  # noqa: E402
from tests.test_status import custody, on_page, traffic, unread  # noqa: E402
from tests.test_watchers import World, document as watchers_file  # noqa: E402

AT = R.seconds("2026-12-24T18:40:00Z")
ACCEPTED = "2026-12-20T00:00:00Z"
BOOK = T.load_book()
LOCK = sorted(BOOK["locks"]["cardano"])[0]
ERG_SIDE = BOOK["pairs"]["cardano", "ada"]["ergo"]


def h(n):
    return f"{n:064x}"


def trigger(n, to="ergo", spent=True, made=AT - 90000):
    """A transfer of ADA. To Ergo: spent by a reward transaction that pays the recipient."""
    source = h(n)
    return {"box": h(n + 1000), "tx": h(n + 2000), "height": 1000 + n, "time": made + n, "contract": "3:cardano", "event": ergo_scan.event_id(source), "source_tx": source,
            "from": "cardano", "to": to, "from_address": "a", "to_address": "b", "amount": "5000", "bridge_fee": "10", "network_fee": "20", "source_token": "ada",
            "target_token": BOOK["pairs"]["cardano", "ada"][to], "source_block": "bb", "source_height": 7, "watchers": 2,
            "spent": {"tx": h(n + 3000), "height": 1100, "time": AT - 50000 + n, "kind": "reward", "payment": None if to == "ergo" else h(n + 4000),
                      "outputs_to_recipient": 1, "paid_to_recipient": "4970"} if spent else None}


def api_event(t, n):
    s = t["spent"]
    return {"id": n, "eventId": t["event"], "status": "COMPLETED" if s else "processing", "fromChain": t["from"], "toChain": t["to"], "fromAddress": "a", "toAddress": "b",
            "amount": t["amount"], "bridgeFee": "10", "networkFee": "20", "sourceTxId": t["source_tx"], "lockToken": {"id": "ada"}, "triggerTxId": t["tx"],
            "spendTxId": s and s["tx"], "paymentTxId": s and s["payment"], "timestamp": t["time"] - 1000}


def scan(rows, payouts=(), errors=(), reviewed=None, deposits=None, at=AT):
    """What checks.triggers --save leaves."""
    good = {"found": True, "confirmed": True, "failed": False, "inputs": [{"address": "a", "amount": 9, "tokens": []}], "outputs": [{"address": LOCK, "amount": 5000, "tokens": []}]}
    stamp = R.stamp
    return {"now": at, "events": [api_event(t, 6000 + i) for i, t in enumerate(rows)], "window": {"read_from": stamp(at - 900), "read_to": stamp(at - 890)}, "errors": list(errors),
            "notes": [], "per_chain": 20, "deposits": {f"{t['from']} {t['source_tx']}": good for t in rows} | (deposits or {}), "blocks": None, "reviewed": reviewed,
            "payouts": {"rows": {f"{r['chain']} {r['txid']}": r for r in payouts}, "read": {}, "files": ["f"]},
            "table": {"triggers": {t["box"]: t for t in rows}, "rejected": {}, "watchers": ["w"] * 9,
                      "events": {t["event"]: {"contract": t["contract"], "first": 1, "last": 1, "merged": [0, 1], "rewarded": [], "returned": [], "boxes": []} for t in rows},
                      "meta": {"scanned_to": 2000, "scanned_to_time": at - 300, "source": "explorer", "read_from": stamp(at - 300), "read_to": stamp(at - 280), "full_read": {"source": "node", "height": 1500},
                               "unknown_contracts": {}, "counts": {"triggers": len(rows), "commitments": 2, "events_with_commitments": 1, "watchers": 9, "rejected": 0}}}}


def paid_event(n, chain="binance"):
    """A payout that names an event with no trigger: an alarm of the trigger check."""
    return {"chain": chain, "txid": "0x" + h(n), "time": AT - 5000, "class": "alarm", "event": None, "named": [h(n + 1)]}


def payouts(alarms=(), rows=(), chain="firo", at=AT, not_covered=(), covered=True, checked=True, days=30):
    utc = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t))
    c = {"rows": [{"txid": x} for x in rows], "alarms": list(alarms), "not_covered": [list(x) for x in not_covered], "covered": covered, "payouts_checked": checked}
    return {"run": utc(at - 60), "since": utc(at - 60 - days * 86400), "exit": 2 if alarms else 3 if not_covered else 0, "chains": {chain: c}}


def payouts_of(at, age, **kw):
    """The payout file as the payout check makes it from the wallets and the list of test_payouts.Held, `age` seconds after the payout 0x2."""
    result = held_payouts.Held().look(age, **kw)
    return payouts(at=at) | {"exit": 2 if result["alarms"] else 0, "since": "1970-01-01 00:00:00", "chains": {"ethereum": {
        "not_covered": [], "covered": True, "payouts_checked": True} | json.loads(json.dumps(run.payouts._strings(result)))}}


def payout_alarm(kind="DUPLICATE PAYOUT", txid=h(77), event=6148, when="2026-12-19 12:57:21", line=None):
    return {"kind": kind, "chain": "firo", "time": when, "txid": txid, "event": event, "line": line or f"{kind} firo {when} {txid} event {event}: paid 5 FIRO"}


def fell(raw_now, asset="cardano:ADA", explained=0, **more):
    """A custody document with BALANCE FELL on one coin. The baseline is 0 for it."""
    def make(doc):
        a = next(x for c in doc["chains"].values() for x in c["native_assets"] if x["key"] == asset)
        a["baseline"].update(accepted=more.get("accepted", ACCEPTED), balance={"raw": 0, "decimals": 6, "text": "0"})
        a["balance"]["raw"] = raw_now
        a["custody"]["ours"]["raw"] = raw_now + a["circulating"]["ours"]["raw"] + a["pending"]["amount"]["raw"]
        left = -raw_now - explained
        a["running_costs"] = {"status": more.get("status", "measured"), "not_explained": {"raw": left}, "above_the_mark": {"raw": more.get("gap", 0)}, "refused": {"raw": more.get("refused", 0)}}
        doc["alarms"] = [f"BALANCE FELL {asset}: 0 -> {raw_now}, down {-raw_now} since the baseline of x"]
        return doc
    return make


def coin(doc, asset="cardano:ADA"):
    return next(x for c in doc["chains"].values() for x in c["native_assets"] if x["key"] == asset)


def with_alarms(*texts, change=None):
    doc = custody(change)
    doc["alarms"] = list(texts)
    return doc


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)
        self.memory, self.status = self.dir / "alarms-seen.json", self.dir / "status.json"

    def end(self, custody_doc=None, scan_doc=None, payouts_doc=None, traffic_doc=None, reviewed=False, at=AT, problems=(), **more):
        """One run on documents. -> (exit code, summary, memory entries)"""
        found = run.Found(custody=custody_doc, payouts=payouts_doc, traffic=traffic_doc)
        if scan_doc:
            folder = self.dir / "scan"
            folder.mkdir(exist_ok=True)
            (folder / "inputs.json.gz").write_bytes(gzip.compress(json.dumps(scan_doc).encode()))
            for k, v in run.load_scan(folder).items():
                setattr(found, k, v)
        for name, why in problems:
            found.failed(name, why)
        said = []
        code = run.finish(found, reviewed, at, self.memory, self.status, keep=said.append, **more)
        return code, said[0], json.loads(self.memory.read_text())["alarms"]

    def forget(self):
        """As before the first run."""
        for p in (self.memory, self.status, self.status.with_name("history.json"), self.memory.with_name(run.STATUSES)):
            p.unlink(missing_ok=True)

    def clean(self, **change):
        """Documents of a run in which everything was read and nothing alarms."""
        return {"custody_doc": with_alarms(), "scan_doc": scan([trigger(1)]), "payouts_doc": payouts(), "traffic_doc": traffic(R.stamp(AT - 900))} | change

    def page(self):
        doc = json.loads(self.status.read_text())
        self.assertEqual(status.faults(doc), [])
        return doc


class Order(unittest.TestCase):
    def test_the_plan(self):
        plan = run.in_order(run.steps(pathlib.Path("x")))
        self.assertEqual([s.name for s in plan], ["events", "payouts", "triggers", "reserves", "watchers", "traffic", "late"])
        self.assertIn("x/triggers", plan[2].argv)
        self.assertEqual((plan[6].argv, plan[6].codes, plan[6].minutes), (("-m", "checks.late", "--save", "x/late.json"), (0,), 4))
        self.assertEqual((plan[4].argv, plan[4].codes, plan[4].minutes), (("-m", "checks.watchers"), (0, 3), 6))
        self.assertEqual(plan[5].argv, ("-m", "checks.flows", "--fetch", "200", "--backfill"))      # else a fresh copy never has all it needs
        self.assertNotIn("--node", plan[2].argv)
        self.assertEqual([s.name for s in run.steps(pathlib.Path("x"), "http://127.0.0.1:9053") if "--node" in s.argv], ["triggers", "traffic", "late"])

    def test_another_order_is_refused(self):
        plan = {s.name: s for s in run.steps(pathlib.Path("x"))}
        for names in (["payouts", "events", "triggers", "reserves", "traffic"], ["events", "triggers", "reserves", "payouts", "traffic"],
                      ["events", "payouts", "reserves", "triggers", "traffic"], ["events", "payouts", "triggers", "traffic", "reserves"],
                      ["traffic", "events", "payouts", "triggers", "reserves"], ["events", "triggers", "payouts", "reserves", "traffic"]):
            with self.subTest(names), self.assertRaises(ValueError):
                run.in_order([plan[n] for n in names])


class Exit(Case):
    def test_clean(self):
        code, text, entries = self.end(**self.clean())
        self.assertEqual((code, entries), (0, {}), text)
        self.assertIn("CLEAN: no open alarm, and nothing this run set out to read is missing", text)
        self.assertNotIn("are not read yet", text)
        self.assertTrue(text.endswith("exit 0"))
        doc = self.page()
        self.assertEqual((doc["alarms"], doc["bridge"]["transfers_completed"]), ([], 5))

    def test_a_payout_that_is_not_named_yet_is_a_note_in_the_summary_and_then_a_new_alarm(self):
        """The payout file as the payout check makes it, one hour after the payout, four hours after it, and when the list names it."""
        held, doc = held_payouts.Held(), payouts_of
        line = ("note: Transaction 0x2 on ethereum fits transfer 2, which waits to be paid, and also transfer 1, for which a payout is already known. "
                "Rosen's list does not name it yet. No alarm before it is 3 hours old.")
        code, text, entries = self.end(**self.clean(payouts_doc=doc(AT, 3600)))
        self.assertEqual((code, text.splitlines().count(line), entries, self.page()["alarms"]), (0, 1, {}, []), text)
        self.assertNotIn("does not name it yet", self.status.read_text())
        code, text, entries = self.end(**self.clean(payouts_doc=doc(AT, 4 * 3600)))
        key, = entries
        self.assertEqual((code, key, entries[key]["state"], "note: " in text), (2, "payouts/ambiguous-payment/ethereum/0x2/2", "open", False), text)
        self.assertIn("ALARM: 1 new, 0 standing, not reviewed", text)
        code, text, entries = self.end(**self.clean(payouts_doc=doc(AT, 4 * 3600, events=held.events(paymentTxId="0x2"))))
        self.assertEqual((code, entries[key]["state"], "note: " in text), (0, "cleared", False), text)
        # a payout file without rows, or none at all
        self.assertNotIn("note: ", self.end(**self.clean())[1])
        self.assertNotIn("note: ", self.end(**self.clean(payouts_doc=None))[1])

    WAITS = "the payout fits a waiting transfer now, and Rosen's list does not name it yet"
    SECOND, DOUBT = "payouts/duplicate-payout/ethereum/0x2/1", "payouts/ambiguous-payment/ethereum/0x2/2"

    def after(self, minutes, age, **kw):
        """One run of a sequence, with the payout so many seconds old. The runs are close together, so that the other documents stay new enough.
        -> (exit code, summary, {key: state}, memory entries)"""
        code, text, entries = self.end(**self.clean(payouts_doc=payouts_of(AT, age, **kw)), at=AT + 60 * minutes)
        return code, text, {k: e["state"] for k, e in entries.items()}, entries

    def test_an_alarm_that_was_given_stands_while_the_payout_has_the_note(self):
        """0x2 is seen before the list has transfer 2, so it is a second payment of transfer 1. Then the list has transfer 2, which waits."""
        events = held_payouts.Held().events
        before = lambda: self.after(0, 600, events=events()[:1])

        def noted():
            code, text, states, entries = self.after(20, 1800)
            self.assertEqual((code, states, entries[self.SECOND]["not_looked_at"], entries[self.SECOND]["new_at"]), (2, {self.SECOND: "open"}, self.WAITS, R.stamp(AT)), text)
            self.assertIn("ALARM: 0 new, 1 standing, not reviewed\n", text)
            self.assertIn(f"       since 2026-12-24 18:40 UTC; not looked at in this run: {self.WAITS}\n", text)
            self.assertIn("\nnote: Transaction 0x2 on ethereum fits transfer 2, ", text)
            a, = self.page()["alarms"]
            self.assertEqual((a["kind"], a["since"]), ("DUPLICATE PAYOUT", R.stamp(AT)))
            self.assertTrue(a["text"].endswith(f". Not looked at in the last run: {self.WAITS}"), a["text"])
            self.assertTrue(a["plain"].endswith(" It was not looked at again in the last run."), a["plain"])
        # the list does not name it in three hours: the other alarm takes its place
        self.assertEqual(before()[::2], (2, {self.SECOND: "open"}))
        noted()
        code, text, states, entries = self.after(30, 10800)
        self.assertEqual((code, states, entries[self.SECOND]["not_looked_at"]), (2, {self.SECOND: "cleared", self.DOUBT: "open"}, None), text)
        self.assertIn("ALARM: 1 new, 0 standing, not reviewed\n", text)
        code, text, states, _ = self.after(40, 14400)
        self.assertEqual((code, states), (2, {self.SECOND: "cleared", self.DOUBT: "open"}), text)
        self.assertIn("Alarms: 0 new, 1 standing, 0 cleared, 0 reviewed", text)
        # the list names it as the payout of transfer 2: nothing stands
        self.forget()
        before(), noted()
        code, text, states, _ = self.after(40, 3000, events=events(paymentTxId="0x2"))
        self.assertEqual((code, states), (0, {self.SECOND: "cleared"}), text)
        # the list names another payment for transfer 2: a second payment after all, now of transfer 2, and one alarm about it
        self.forget()
        before(), noted()
        code, text, states, _ = self.after(40, 3000, events=events(paymentTxId="0x3"))
        self.assertEqual((code, states), (2, {self.SECOND: "cleared", self.SECOND[:-1] + "2": "open"}), text)

    def test_the_two_other_kinds_that_the_note_can_take_the_place_of(self):
        events = held_payouts.Held().events
        # no time of the list, so the alarm came at once. Then the time is known
        self.assertEqual(self.after(0, None)[::2], (2, {self.DOUBT: "open"}))
        code, text, states, entries = self.after(20, 1800)
        self.assertEqual((code, states, entries[self.DOUBT]["not_looked_at"]), (2, {self.DOUBT: "open"}, self.WAITS), text)
        code, text, states, entries = self.after(30, 10800)
        self.assertEqual((code, states, entries[self.DOUBT]["new_at"], entries[self.DOUBT]["not_looked_at"]), (2, {self.DOUBT: "open"}, R.stamp(AT), None), text)
        self.assertEqual(self.after(40, 12000, events=events(paymentTxId="0x2"))[::2], (0, {self.DOUBT: "cleared"}))
        # the list had neither of the two transfers, and then both
        self.forget()
        one, two = (f"payouts/unmatched-spend/ethereum/{x}" for x in ("0x1", "0x2"))
        self.assertEqual(self.after(0, 600, events=[held_payouts.eth_event(toAddress="0x" + "cd" * 20, status="processing", paymentTxId=None)])[::2], (2, {one: "open", two: "open"}))
        code, text, states, entries = self.after(20, 1800)
        self.assertEqual((code, states, entries[two]["not_looked_at"]), (2, {one: "cleared", two: "open"}, self.WAITS), text)
        self.assertEqual(self.after(30, 10800)[::2], (2, {one: "cleared", two: "cleared", self.DOUBT: "open"}))

    def test_an_alarm_of_another_kind_does_not_stand_because_of_the_note(self):
        """Its key has the transfer the payout was matched to. The check raises it again under the new one, and the old one is gone."""
        held = held_payouts.Held()
        fee = "payouts/fee-too-high/ethereum/0x2/"
        high = {"fee": run.payouts.FEE_LIMIT["ethereum"] + 1}
        self.assertEqual(self.after(0, 600, events=held.events()[:1], pay=held.paid(**high))[::2], (2, {self.SECOND: "open", fee + "1": "open"}))
        code, text, states, entries = self.after(20, 1800, pay=held.paid(**high))
        self.assertEqual((code, states, entries[self.SECOND]["not_looked_at"]), (2, {self.SECOND: "open", fee + "1": "cleared", fee + "2": "open"}, self.WAITS), text)

    def test_the_summary_names_the_source_that_answered(self):
        """Taken from what the reserve check wrote. An older file without it, and a reserve check that gave nothing, have no such line."""
        docs = self.clean()
        named = docs["custody_doc"]["sources"]["chains"] = R.CHAIN_SOURCE | {"bitcoin": "blockstream.info (mempool.space set aside: 2 tries too slow)", "firo": "explorer.firo.org",
                                                                             "handshake": "hsd.hns.au (hsd.ergexplorer.com not asked again: 3 tries too slow)"}
        code, text, _ = self.end(**docs)
        line = ("chain sources: bitcoin from blockstream.info (mempool.space set aside: 2 tries too slow); firo from explorer.firo.org; "
                "handshake from hsd.hns.au (hsd.ergexplorer.com not asked again: 3 tries too slow)")
        lines = text.splitlines()
        at = lines.index(f"                  {line}")
        self.assertEqual((code, lines[at - 1].split()[0], text.count("chain sources")), (0, "chains", 1))
        self.assertNotIn("mempool.space", self.status.read_text())
        named.pop("cardano")        # only the chains with two sources are looked at
        self.assertIn(line, self.end(**docs)[1])
        for sources in ({}, None, {"chains": {c: x for c, x in named.items() if c != "bitcoin"}}, {"chains": named | {"bitcoin": None}}, {"chains": "a text"}, {"chains": ["bitcoin", "firo", "handshake"]}):
            docs["custody_doc"]["sources"] = sources
            self.assertNotIn("chain sources", self.end(**docs)[1])
        self.assertNotIn("chain sources", self.end(**self.clean(custody_doc=None))[1])

    def test_a_missing_source_is_never_clean(self):
        for name in ("custody_doc", "scan_doc", "payouts_doc", "traffic_doc"):
            with self.subTest(name):
                self.forget()
                code, text, _ = self.end(**self.clean(**{name: None}), problems=[(name, "it broke off")])
                self.assertEqual(code, 3, text)
                self.assertNotIn("CLEAN", text)
                self.assertIn("NOT FULLY CHECKED", text)
                self.assertEqual([a["kind"] for a in self.page()["alarms"]], ["NOT CHECKED"])
        self.assertEqual(self.page()["bridge"]["transfers_completed"], None)
        self.end(**self.clean(custody_doc=None), problems=[("reserves", "x")])
        self.assertEqual({c["verdict"] for c in self.page()["chains"]}, {"not_read"})

    def test_what_a_check_could_not_read_is_never_clean(self):
        for change in ({"scan_doc": scan([trigger(1)], errors=["top-up failed"])}, {"payouts_doc": payouts(not_covered=[("cold", "0xabc", "NotAvailable: x")])}):
            self.forget()
            code, text, entries = self.end(**self.clean(**change))
            self.assertEqual((code, len(entries), next(iter(entries.values()))["level"]), (3, 1, "not checked"), text)

    def test_alarms(self):
        rise = "UNEXPLAINED RISE cardano:ADA: 1 -> 2, up 1 since the baseline of x"
        for texts in (["STUCK cardano:ADA: event 5, 1 a to b, in flight"], [rise], ["NOT READ cardano:ADA: HTTP 503"]):
            self.forget()
            self.assertEqual(self.end(**self.clean(custody_doc=with_alarms(*texts)))[0], 2)
            self.assertEqual(self.end(**self.clean(custody_doc=with_alarms(*texts)), at=AT + 60)[0], 2)     # standing
        # an alarm outranks what was not read
        self.assertEqual(self.end(**self.clean(custody_doc=with_alarms(rise)), problems=[("traffic", "x")])[0], 2)

    def test_an_old_source_counts_as_not_read(self):
        for age, code in ((run.FRESH_H * 3600, 0), (run.FRESH_H * 3600 + 1, 3)):
            self.forget()
            got = self.end(**self.clean(payouts_doc=payouts(at=AT + 60 - age)))
            self.assertEqual(got[0], code, got[1])
        self.assertIn("counts as not read", got[1])
        late = AT + 3 * 3600
        got = self.end(**self.clean(), at=late)
        self.assertEqual({c["verdict"] for c in self.page()["chains"]}, {"not_read"})
        self.assertIn("Coins: NOT READ", got[1])
        self.assertIn("Taken in and not yet paid: NOT READ", got[1])

    def test_a_source_that_is_too_old_keeps_its_alarms(self):
        old = AT - 7260
        late = scan([trigger(1)], [paid_event(50)])
        late["table"]["meta"]["read_to"] = R.stamp(old)
        stuck = with_alarms("STUCK cardano:ADA: event 7, 1 a to b")
        stuck["bridge"]["read_to"] = R.stamp(old)
        for change, kind, says in (({"payouts_doc": payouts([payout_alarm()], at=old + 60)}, "DUPLICATE PAYOUT", None), ({"scan_doc": late}, "PAYOUT WITH NO TRIGGER", "Taken in and not yet paid: NOT READ"),
                                   ({"custody_doc": stuck}, "STUCK", "Coins: NOT READ")):
            with self.subTest(kind):
                self.forget()
                code, text, entries = self.end(**self.clean(**change))
                self.assertEqual(code, 2, text)
                self.assertIn("ALARM: 1 new, 0 standing, not reviewed; 1 thing not read", text)
                self.assertIn("counts as not read", text)
                self.assertIn(says or "", text)
                self.assertEqual(sorted(e["kind"] for e in entries.values()), sorted([kind, "NOT CHECKED"]))
                self.assertEqual([a["kind"] for a in self.page()["alarms"]], [kind, "NOT CHECKED"])

    def test_a_source_that_is_too_old_clears_nothing(self):
        self.end(**self.clean(payouts_doc=payouts([payout_alarm()])))
        entries = self.end(**self.clean(payouts_doc=payouts([payout_alarm(event=6150)], at=AT - 7200)), at=AT + 60)[2]
        self.assertEqual([(e["state"], e["not_looked_at"]) for k, e in entries.items() if k.endswith("/6148")], [("open", "the payout check did not run")])

    def test_a_source_with_a_time_to_come_counts_as_not_read(self):
        for ahead, code in ((run.AHEAD, 0), (run.AHEAD + 1, 3)):
            t, c = AT + ahead, with_alarms()
            c["bridge"]["read_to"] = R.stamp(t)
            table = scan([trigger(1)])
            table["table"]["meta"]["read_to"] = R.stamp(t)
            for name, change in (("payouts", {"payouts_doc": payouts(at=t + 60)}), ("reserves", {"custody_doc": c}), ("traffic", {"traffic_doc": traffic(R.stamp(t))}),
                                 ("triggers", {"scan_doc": table})):
                with self.subTest(name, ahead=ahead):
                    self.forget()
                    got = self.end(**self.clean(**change))
                    self.assertEqual(got[0], code, got[1])
                    self.assertEqual(f"?? [run] {name}: read" in got[1] and "after the end of this run by the clock" in got[1], code == 3)
        self.assertEqual(self.end(**self.clean(payouts_doc=payouts([payout_alarm()], at=AT + 864000)), at=AT + 60)[0], 2)      # its alarms are kept

    def test_reward_transactions_that_were_not_read_are_named(self):
        code, text, _ = self.end(**self.clean(traffic_doc=traffic(R.stamp(AT - 900), events_not_read=50)))
        self.assertEqual(code, 0)
        self.assertIn("the reward transactions of 50 events are not read yet", text)
        self.assertNotIn("everything was read", text)

    def test_a_document_that_cannot_be_used(self):
        broken = payouts([payout_alarm()])
        del broken["chains"]["firo"]["alarms"][0]["kind"]
        code, text, _ = self.end(**self.clean(payouts_doc=broken))
        self.assertEqual(code, 3)
        self.assertIn("its alarms cannot be read, KeyError", text)
        broken = with_alarms()
        broken["bridge"]["assets_covered"] += 1
        code, text, _ = self.end(**self.clean(custody_doc=broken))
        self.assertEqual(code, 3)
        self.assertIn("status.json shows every coin as not read", text)
        self.assertEqual({c["verdict"] for c in self.page()["chains"]}, {"not_read"})


class Keys(Case):
    def keys(self, *texts, change=None):
        return [(a.key, a.chain, a.asset) for a in run.reserve_alarms(with_alarms(*texts, change=change))]

    def test_reserve_alarms(self):
        doc = with_alarms()
        next(a for a in doc["chains"]["cardano"]["native_assets"])["baseline"]["accepted"] = ACCEPTED
        for text, key, chain, asset in (
                ("STUCK ergo:ERG: event 6164, 1,000.0 ergo to cardano, in flight since 2026-12-20T15:18:40Z, more than 72 hours", "stuck/ergo:ERG/6164", "ergo", None),
                ("STUCK cardano:ADA: event 7, 2 cardano to ergo, in flight since x", "stuck/cardano:ADA/7", "cardano", "ADA"),
                ("NOT READ cardano:ADA: cardano: HTTP 503", "not-read/cardano:ADA", "cardano", "ADA"),
                ("NO BASELINE cardano:ADA: balance 5, never reviewed", "no-baseline/cardano:ADA", "cardano", "ADA"),
                ("BALANCE FELL cardano:ADA: 5 -> 4, down 1", f"balance-fell/cardano:ADA/{ACCEPTED}", "cardano", "ADA"),
                ("UNEXPLAINED RISE cardano:ADA: 5 -> 6", f"unexplained-rise/cardano:ADA/{ACCEPTED}", "cardano", "ADA"),
                ("ROSE, THEN FELL cardano:ADA: baseline 5, 9,000 in the run read 2026-12-23T01:02:03Z, now 50: down 8,950 since that run",
                 f"rose-then-fell/cardano:ADA/{ACCEPTED}/2026-12-23T01:02:03Z", "cardano", "ADA"),
                ("SPEND NOT ALLOWED FOR cardano:ADA: 2 spends", f"spend-not-allowed-for/cardano:ADA/{ACCEPTED}", "cardano", "ADA"),
                ("DIFFERS FROM ROSEN API cardano:ADA: ours less theirs, custody 1", "differs-from-rosen-api/cardano:ADA", "cardano", "ADA"),
                ("UNATTRIBUTED EVENT 12 firo to ergo: no token", "unattributed-event/12", None, None),
                ("UNATTRIBUTED EVENT 12 firo to firo: no token", "unattributed-event/12", "firo", None),
                ("UNPAID EVENT, NOT REVIEWED: 13 firo:FIRO 5.0: closed", "unpaid-event-not-reviewed/13", "firo", "FIRO"),
                ("NOT IN TOKEN MAP doge token abc: the Rosen API lists it, the token map does not; it is in no figure of this run", None, "doge", None),
                ("EARLIER RUN NOT USED state/reserves-1.json: broken. It may", "earlier-run-not-used/state/reserves-1.json", None, None),
                ("PREVIOUS RUN NOT READ: no comparison", "previous-run-not-read/-", None, None),
                ("NOT READ: the Rosen API asset list, so no comparison was made (HTTP 500)", "not-read/the-rosen-asset-list", None, None)):
            with self.subTest(text):
                doc["alarms"] = [text]
                a, = run.reserve_alarms(doc)
                if key:
                    self.assertEqual(a.key, f"reserves/{key}")
                self.assertEqual((a.chain, a.asset, a.level), (chain, asset, "alarm"))

    def test_figures_and_reasons_are_not_in_a_key(self):
        for one, other in (("BALANCE FELL cardano:ADA: 5 -> 4, down 1", "BALANCE FELL cardano:ADA: 5 -> 3, down 2"), ("NOT READ cardano:ADA: HTTP 503", "NOT READ cardano:ADA: HTTP 429"),
                           ("STUCK cardano:ADA: event 7, 1 a to b, more", "STUCK cardano:ADA: event 7, 2 a to b, more")):
            self.assertEqual(self.keys(one), self.keys(other))
        for one, other in (("STUCK cardano:ADA: event 7, 1", "STUCK cardano:ADA: event 8, 1"), ("NOT READ cardano:ADA: x", "NOT READ bitcoin:BTC: x"),
                           ("BALANCE FELL cardano:ADA: x", "NO BASELINE cardano:ADA: x"), ("SOMETHING NEW: 5", "SOMETHING NEW: 6")):
            self.assertNotEqual(self.keys(one), self.keys(other))

    def test_costs_not_measured_is_one_alarm_for_each_coin(self):
        why = "the trigger table is 2 hours behind, ergo:RSN: x"
        doc = with_alarms(f"RUNNING COSTS NOT MEASURED cardano:ADA, bitcoin:BTC: {why}")
        got = run.reserve_alarms(doc)
        self.assertEqual([(a.key, a.chain, a.text) for a in got], [(f"reserves/running-costs-not-measured/{k}", k.split(":")[0], f"RUNNING COSTS NOT MEASURED {k}: {why}")
                                                                  for k in ("cardano:ADA", "bitcoin:BTC")])
        self.assertEqual(len(run.reserve_alarms(with_alarms("RUNNING COSTS NOT MEASURED cardano:ADA, nobody:X: why"))), 1)

    def test_the_longest_coin_name_wins(self):
        doc = with_alarms("NOT READ ergo:GluonW GAUC: x")
        row = doc["chains"]["ergo"]["native_assets"][0]
        for name in ("GluonW GAU", "GluonW GAUC", "GluonW"):
            doc["chains"]["ergo"]["native_assets"].append(row | {"key": f"ergo:{name}", "asset": name})
        self.assertEqual(run.reserve_alarms(doc)[0].asset, "GluonW GAUC")

    def test_payout_alarms(self):
        a, b, c = run.payout_alarms(payouts([payout_alarm(), payout_alarm("NO PAYOUT FOUND", None, 6162)], not_covered=[("cold", "0xabc", "NotAvailable: x")]))
        self.assertEqual((a.key, b.key, c.key), (f"payouts/duplicate-payout/firo/{h(77)}/6148", "payouts/no-payout-found/firo/6162", "payouts/not-covered/firo/cold/0xabc"))
        self.assertEqual((a.level, c.level, a.chain, a.asset), ("alarm", "not checked", "firo", None))
        other = run.payout_alarms(payouts([payout_alarm(line="other words, 6 FIRO")]))[0]
        self.assertEqual(a.key, other.key)
        self.assertNotEqual(a.key, run.payout_alarms(payouts([payout_alarm(txid=h(78))]))[0].key)

    def test_trigger_alarms_keep_their_own_key(self):
        _, _, entries = self.end(**self.clean(scan_doc=scan([trigger(1)], [paid_event(50)])))
        key, e = next(iter(entries.items()))
        self.assertRegex(key, "^payout-with-no-trigger/" + h(51) + "/[0-9a-f]{32}$")
        self.assertEqual((e["chain"], e["kind"], e["source"]), ("binance", "PAYOUT WITH NO TRIGGER", "triggers"))

    def test_rose_then_fell_in_other_words_can_only_look_new(self):
        one, other = (self.keys(f"ROSE, THEN FELL cardano:ADA: {x}")[0][0] for x in ("down 1", "down 2"))
        self.assertNotEqual(one, other)
        self.assertEqual(self.keys("ROSE, THEN FELL cardano:ADA: down 1")[0][0], one)

    def test_an_alarm_about_two_chains_is_of_neither(self):
        a, b = trigger(1, to="binance"), trigger(1, to="ergo")
        b["box"] = h(5001)
        found = [x for x in run.trigger_alarms(run.triggers.check(scan([a, b]))[0].alarms, []) if x.kind == "TWO TRIGGERS FOR ONE DEPOSIT"]
        self.assertEqual([x.chain for x in found], [None])
        self.assertIn("to binance", found[0].text)
        self.assertIn("to ergo", found[0].text)
        b["to"] = "binance"
        self.assertEqual({x.chain for x in run.trigger_alarms(run.triggers.check(scan([a, b]))[0].alarms, []) if x.kind == "TWO TRIGGERS FOR ONE DEPOSIT"}, {"binance"})

    def test_the_keys_of_the_kept_runs_stay(self):
        """The memory of the first live run holds these three."""
        self.assertEqual([k for k, _, _ in self.keys(*(f"STUCK ergo:ERG: event {n}, 1,000.000000000 ergo to cardano, in flight since 2026-12-20T15:18:40Z, more than 72 hours"
                                                      for n in (6164, 6165, 6166)))], [f"reserves/stuck/ergo:ERG/{n}" for n in (6164, 6165, 6166)])

    def test_text_from_outside(self):
        a, = run.reserve_alarms(with_alarms("STUCK cardano:ADA: event 7, \x1b[2J\u202e /tmp/some/where\nline"))
        self.assertTrue(a.text.isprintable())
        self.assertNotIn("/tmp", a.text)


class Memory(Case):
    STUCK = "STUCK cardano:ADA: event 7, 1 cardano to ergo, in flight since x, more than 72 hours"

    def go(self, n, **change):
        got = self.end(**self.clean(**change), at=AT + 60 * n, **({"reviewed": self.listed} if hasattr(self, "listed") else {}))
        return got

    def test_new_standing_cleared_and_new_again(self):
        on, off = {"custody_doc": with_alarms(self.STUCK)}, {}
        code, text, m = self.go(0, **on)
        self.assertIn("Alarms: 1 new, 0 standing, 0 cleared, 0 reviewed", text)
        code, text, m = self.go(1, **on)
        e, = m.values()
        self.assertIn("Alarms: 0 new, 1 standing, 0 cleared", text)
        self.assertEqual((e["first_seen"], e["last_seen"], e["new_at"], e["state"]), (R.stamp(AT), R.stamp(AT + 60), R.stamp(AT), "open"))
        code, text, m = self.go(2, **off)
        e, = m.values()
        self.assertEqual((code, e["state"], e["cleared_at"], e["last_seen"]), (0, "cleared", R.stamp(AT + 120), R.stamp(AT + 60)))
        self.assertIn("Alarms: 0 new, 0 standing, 1 cleared", text)
        self.assertEqual(self.page()["alarms"], [])
        code, text, m = self.go(3, **off)
        self.assertIn("0 cleared", text)
        code, text, m = self.go(4, **on)
        e, = m.values()
        self.assertEqual((code, e["first_seen"], e["new_at"], e["state"]), (2, R.stamp(AT + 240), R.stamp(AT + 240), "open"))
        self.assertIn("1 new", text)
        self.assertIn("had cleared", text)

    def test_the_page_has_the_time_an_alarm_was_first_seen(self):
        self.go(0, custody_doc=with_alarms(self.STUCK))
        self.go(5, custody_doc=with_alarms(self.STUCK))
        a, = self.page()["alarms"]
        self.assertEqual(a, {"kind": "STUCK", "chain": "cardano", "asset": "ADA", "since": R.stamp(AT), "text": self.STUCK.removeprefix("STUCK "),
                             "plain": "Transfer 7 has been on its way, for more than 72 hours.", "event": 7, "route": None, "txs": [], "reviewed": None})

    def test_a_check_that_did_not_run_clears_nothing(self):
        self.go(0, custody_doc=with_alarms(self.STUCK), payouts_doc=payouts([payout_alarm()]), scan_doc=scan([trigger(1)], [paid_event(50)]))
        code, text, m = self.end(None, None, None, None, at=AT + 60, problems=[("all", "x")])
        self.assertEqual((code, sorted(e["state"] for e in m.values())), (2, ["open"] * 4))
        self.assertEqual({e["not_looked_at"] for e in m.values() if e["level"] == "alarm"},
                         {"the reserve check gave no figures", "the payout check did not run", "the trigger check did not run"})
        self.assertIn("0 new, 3 standing, 0 cleared", text)
        self.assertIn("Not looked at in the last run", self.page()["alarms"][0]["text"])
        self.go(2)      # the triggers alarm stays: its payout is in no file that was used
        code, text, m = self.go(3)
        self.assertEqual({e["source"]: (e["state"], e["not_looked_at"]) for e in m.values() if e["level"] == "alarm"},
                         {"reserves": ("cleared", None), "payouts": ("cleared", None), "triggers": ("open", "no file of the payout check that was used covers it")})

    def test_a_coin_or_chain_that_was_not_read_clears_nothing(self):
        self.go(0, custody_doc=fell(-500)(custody()))
        code, text, m = self.go(1, custody_doc=with_alarms("NOT READ cardano:ADA: HTTP 503", change=unread("cardano")))
        e = m[f"reserves/balance-fell/cardano:ADA/{ACCEPTED}"]
        self.assertEqual((e["state"], e["not_looked_at"], code), ("open", "its coin was not read", 2))
        code, text, m = self.go(2)
        self.assertEqual({e["state"] for e in m.values()}, {"cleared"})
        self.go(3, custody_doc=with_alarms("DIFFERS FROM ROSEN API cardano:ADA: ours less theirs"))
        code, text, m = self.go(4, custody_doc=with_alarms("NOT READ: the Rosen API asset list, so no comparison was made (x)"))
        self.assertEqual(m["reserves/differs-from-rosen-api/cardano:ADA"]["state"], "open")

    def test_payout_alarms_clear_only_when_the_payment_was_looked_at(self):
        a = payout_alarm()
        nothing = payout_alarm("NO PAYOUT FOUND", None, 6162, "2026-12-20 09:43:59")
        for given, doc, state in (
                (a, payouts(rows=[h(77)]), "cleared"), (a, payouts(), "cleared"), (a, payouts(days=3), "open"), (a, payouts(rows=[h(77)], not_covered=[("cold", "x", "y")]), "cleared"),
                (a, payouts(not_covered=[("cold", "x", "y")]), "open"), (a, payouts(chain="doge"), "open"), (a, payouts(covered=False), "open"),
                (nothing, payouts(), "cleared"), (nothing, payouts(checked=False), "open"), (nothing, payouts(days=1), "cleared"), (dict(nothing, time="2026-12-16 09:00:00"), payouts(days=1), "open"),
                (payout_alarm(when="unconfirmed"), payouts(days=1), "cleared")):
            with self.subTest(given["kind"], doc=doc):
                self.forget()
                self.go(0, payouts_doc=payouts([given]))
                m = self.go(1, payouts_doc=doc)[2]
                self.assertEqual(next(e for e in m.values() if e["kind"] == given["kind"])["state"], state)

    def test_a_deposit_that_is_no_longer_looked_up(self):
        t = trigger(1)
        key = f"cardano {t['source_tx']}"
        bad = {"found": False}
        _, _, m = self.go(0, scan_doc=scan([t], deposits={key: bad}))
        self.assertEqual([e["kind"] for e in m.values()], ["DEPOSIT NOT FOUND"])
        gone = scan([t])
        gone["per_chain"], gone["deposits"] = 0, {}
        code, text, m = self.go(1, scan_doc=gone)
        e, = m.values()
        self.assertEqual((code, e["state"], e["not_looked_at"]), (2, "open", "its deposit was not looked up, it is no longer among the newest"))
        self.assertEqual(next(iter(self.go(2, scan_doc=scan([t]))[2].values()))["state"], "cleared")

    def test_an_unread_part_of_the_trigger_check_clears_nothing(self):
        t = trigger(1)
        self.go(0, scan_doc=scan([t], deposits={f"cardano {t['source_tx']}": {"found": False}}))
        m = self.go(1, scan_doc=scan([t], errors=["top-up failed"]))[2]
        self.assertEqual(sorted((e["kind"], e["state"]) for e in m.values()), [("DEPOSIT NOT FOUND", "open"), ("NOT READ", "open")])

    def test_changed_facts_replace_an_alarm(self):
        t = trigger(1)
        small = lambda got: scan([t], deposits={f"cardano {t['source_tx']}": {"found": True, "confirmed": True, "failed": False, "inputs": [], "outputs": [
            {"address": LOCK, "amount": got, "tokens": []}]}})
        self.go(0, scan_doc=small(4000))
        code, text, m = self.go(1, scan_doc=small(3000))
        self.assertIn("Alarms: 1 new, 0 standing, 0 cleared", text)
        self.assertIn("it replaces an alarm about the same thing whose facts have changed", text)
        self.assertEqual(sorted(e["state"] for e in m.values()), ["cleared", "open"])

    def test_unpaid_transfers_that_still_wait_when_the_alarm_ends(self):
        rows = lambda *paid: scan([trigger(n, spent=n in paid) for n in (1, 2, 3)])
        kind = "TRANSFERS WAITING UNPAID"
        unpaid = lambda m: next(e for e in m.values() if e["kind"] == kind)
        for paid, mark, note in (((1,), "--", "2 still wait, events 6001, 6002"), ((1, 3), "--", "1 still waits, event 6001"), ((1, 2, 3), "ok", None)):
            with self.subTest(paid):
                self.forget()
                self.assertEqual(self.go(0, scan_doc=rows())[0], 2)
                code, text, m = self.go(1, scan_doc=rows(*paid))
                note = note and f"fewer than 3 transfers have waited 12 hours now; nothing says that all are paid: {note}"
                self.assertEqual((code, unpaid(m)["state"], unpaid(m)["note"]), (0, "cleared", note))
                self.assertIn(f"  {mark} [triggers] {kind}", text)
                self.assertEqual(f"       {note}\n" in text, note is not None)
        # without a table that reaches the run nothing is said about payment, and the alarm stays open
        late = rows(1)
        late["table"]["meta"]["scanned_to_time"] = AT - 7201
        for scan_doc in (late, None):
            self.forget()
            self.go(0, scan_doc=rows())
            _, text, m = self.go(1, scan_doc=scan_doc)
            self.assertEqual((unpaid(m)["state"], unpaid(m)["note"], "nothing says" in text), ("open", None, False))
        self.assertIsNone(T.still_waiting(late))
        self.assertIsNone(run.cleared_with_some_left({"kind": kind}, run.Found()))

    def test_a_new_baseline_makes_a_new_alarm(self):
        self.go(0, custody_doc=fell(-500)(custody()))
        text = self.go(1, custody_doc=fell(-500, accepted="2026-12-24T00:00:00Z")(custody()))[1]
        self.assertIn("1 new, 0 standing, 0 cleared", text)

    def test_a_fall_that_grows_is_new(self):
        groups = []
        for n, raw in enumerate((-500, -505, -510, -511, -600, -550, -590)):    # dust is 10
            text = self.go(n, custody_doc=fell(raw)(custody()))[1]
            groups.append("1 new" in text)
        self.assertEqual(groups, [True, False, False, True, True, False, True])     # 550 is the lowest since 600, and 590 has grown from there
        self.assertIn("it has grown by more than dust since its lowest figure after it was last reported as new, ", self.go(8, custody_doc=fell(-700)(custody()))[1])

    def test_only_a_run_that_could_look_lowers_the_size_of_an_alarm(self):
        """With a payout that could not be looked for the figure is a lower bound: 20 reads as 5 and is 20 again in the next full run."""
        def of(raw, whole=True):
            doc = fell(-raw)(custody())
            coin(doc)["payouts_not_looked_for"] = not whole
            return doc

        def rise(raw, whole=True):
            doc = with_alarms("UNEXPLAINED RISE cardano:ADA: 0 -> x, up x since the baseline of x")
            coin(doc).update(unexplained_rise={"raw": raw}, payouts_not_looked_for=not whole)
            coin(doc)["baseline"]["balance"] = {"raw": 0, "decimals": 6, "text": "0"}
            return doc
        for make in (of, rise):
            for whole, want, figure in ((False, [True, False, False], 200), (True, [True, False, True], 200)):
                self.forget()
                got = [self.go(n, custody_doc=make(raw, w)) for n, (raw, w) in enumerate(((200, True), (50, whole), (200, True)))]
                self.assertEqual(["1 new" in text for _, text, _ in got], want)
                self.assertEqual([next(iter(m.values()))["figure"] for _, _, m in got], [200, 200 if not whole else 50, figure])
            # within dust it does not move, so steps up add up
            self.forget()
            self.assertEqual(["1 new" in self.go(n, custody_doc=make(raw))[1] for n, raw in enumerate((200, 190, 205, 211))], [True, False, False, True])

    def test_a_run_without_measured_costs_does_not_change_the_size_of_a_fall(self):
        said = []
        for n, (raw, explained, status_) in enumerate(((-500, 400, "measured"), (-500, 0, "not read"), (-500, 400, "measured"), (-890, 400, "measured"))):
            code, text, m = self.go(n, custody_doc=fell(raw, explained=explained, status=status_)(custody()))
            said.append(("1 new" in text, m[f"reserves/balance-fell/cardano:ADA/{ACCEPTED}"]["figure"]))
        self.assertEqual(said, [(True, 100), (False, 100), (False, 100), (True, 490)])

    def test_the_size_is_kept_when_a_review_is_withdrawn_in_a_run_without_measured_costs(self):
        key = f"reserves/balance-fell/cardano:ADA/{ACCEPTED}"
        self.listed = json.dumps({"reviewed": [{"key": key, "reviewed": "2026-12-24", "reason": "seen", "alarm": "x", "figure": 100, "decimals": 6}]})
        self.go(0, custody_doc=fell(-500, explained=400)(custody()))
        self.listed = json.dumps({"reviewed": []})
        m = self.go(1, custody_doc=fell(-500, status="not read")(custody()))[2]
        self.assertEqual((m[key]["new_at"], m[key]["figure"]), (R.stamp(AT + 60), 100))
        self.assertIn("1 new", self.go(2, custody_doc=fell(-890, explained=400)(custody()))[1])

    def test_a_rise_and_a_difference_that_grow_are_new(self):
        def rise(raw):
            doc = with_alarms("UNEXPLAINED RISE cardano:ADA: 0 -> x, up x since the baseline of x")
            coin(doc)["unexplained_rise"] = {"raw": raw}
            coin(doc)["baseline"]["balance"] = {"raw": 0, "decimals": 6, "text": "0"}
            return doc

        def differs(raw, k="custody"):
            doc = with_alarms("DIFFERS FROM ROSEN API cardano:ADA: ours less theirs, custody x, circulating x; not the difference on record")
            for name in ("custody", "circulating"):
                coin(doc)[name] |= {"rosen_api": {"raw": 1}, "difference": {"raw": raw if name == k else 1}}
            return doc
        for make in (rise, differs, lambda raw: differs(-raw), lambda raw: differs(-raw, "circulating")):
            self.forget()
            self.assertEqual(["1 new" in self.go(n, custody_doc=make(raw))[1] for n, raw in enumerate((20, 30, 31, 25, 9000000))], [True, False, True, False, True])

    def test_two_falls_after_a_rise_are_two_alarms(self):
        text = "ROSE, THEN FELL cardano:ADA: baseline 0, {} in the run read {}, now 5: down {} since that run"
        self.go(0, custody_doc=with_alarms(text.format("500", "2026-12-24T01:00:00Z", "495")))
        code, said, m = self.go(1, custody_doc=with_alarms(text.format("9,000,000", "2026-12-24T02:00:00Z", "8,999,995")))
        self.assertIn("Alarms: 1 new, 0 standing, 1 cleared", said)
        self.assertNotIn("it replaces", said)
        self.assertEqual(sorted(e["state"] for e in m.values()), ["cleared", "open"])

    def test_two_alarms_with_one_key_are_one_with_both_texts(self):
        a = payout_alarm("OVERPAID", line="OVERPAID firo t: the recipient also got [token], which the event does not name " + "x" * 300)
        b = payout_alarm("OVERPAID", line="OVERPAID firo t: paid 1,000,005 FIRO, 1,000,000 FIRO too much")
        code, text, m = self.go(0, payouts_doc=payouts([a, b, b]))
        e, = m.values()
        self.assertIn("Alarms: 1 new", text)
        for where in (text, e["text"], self.page()["alarms"][0]["text"]):
            self.assertIn("the recipient also got [token]", where)
            self.assertEqual(where.count("1,000,000 FIRO too much"), 1)
        self.assertEqual(list(m), [run.payout_alarms(payouts([a]))[0].key])
        self.assertIn("0 new, 1 standing", self.go(1, payouts_doc=payouts([a, b]))[1])

    def test_a_comparison_that_was_not_made_clears_nothing(self):
        def costs(raw, there=True):
            doc = with_alarms()
            coin(doc)["running_costs"] = {"status": "not read", "refused": {"raw": raw}} if there else None
            return doc

        def listed(api):
            doc = with_alarms()
            coin(doc)["custody"]["rosen_api"] = api
            return doc
        spend, differs = "SPEND NOT ALLOWED FOR cardano:ADA: 1 spend took 5,000 ADA", "DIFFERS FROM ROSEN API cardano:ADA: ours less theirs, custody -9"
        rose, no_list = "ROSE, THEN FELL cardano:ADA: baseline 0, 9 in the run read x, now 5: down 4 since that run", "NOT READ: the Rosen API asset list, so no comparison was made (x)"
        unmapped = "NOT IN TOKEN MAP doge token abc: the Rosen API lists it, the token map does not; it is in no figure of this run"
        for text, after, state in ((spend, costs(None), "open"), (spend, costs(None, False), "open"), (spend, costs(0), "cleared"), (differs, listed(None), "open"), (differs, listed({"raw": 1}), "cleared"),
                                   (rose, with_alarms("PREVIOUS RUN NOT READ: no comparison with its balances was made (x)"), "open"), (rose, with_alarms(), "cleared"),
                                   (unmapped, with_alarms(no_list), "open"), (unmapped, with_alarms(), "cleared")):
            with self.subTest(text, state=state):
                self.forget()
                self.go(0, custody_doc=with_alarms(text))
                code, said, m = self.go(1, custody_doc=after)
                e = next(e for e in m.values() if text.startswith(e["kind"]))
                self.assertEqual((e["state"], bool(e["not_looked_at"])), (state, state == "open"))

    def test_what_counts_as_the_size_of_a_fall(self):
        size = lambda doc: run.reserve_alarms(doc)[0].figure
        self.assertEqual(size(fell(-500, explained=200)(custody())), 300)
        self.assertEqual(size(fell(-500, explained=500, gap=70)(custody())), 70)
        doc = fell(-500)(custody())
        next(a for a in doc["chains"]["cardano"]["native_assets"])["running_costs"] = None
        self.assertEqual(size(doc), 500)
        self.assertIsNone(size(fell(-500, status="not read")(custody())))
        doc = fell(-500, refused=44)(custody())
        doc["alarms"] = ["SPEND NOT ALLOWED FOR cardano:ADA: x"]
        self.assertEqual(size(doc), 44)

    FELL = f"reserves/balance-fell/cardano:ADA/{ACCEPTED}"
    UNKNOWN = f"reserves/size-not-known/balance-fell/cardano:ADA/{ACCEPTED}"

    def on_the_list(self, key=None, **size):
        self.listed = json.dumps({"reviewed": [{"key": key or self.FELL, "reviewed": "2026-12-24", "reason": "seen", "alarm": "x"} | size]})

    def falls(self, *rows):
        """Runs with these falls, or None for none. -> [(exit code, group)]"""
        got = []
        for n, raw in enumerate(rows):
            self.code, self.text, self.m = self.go(n, custody_doc=with_alarms() if raw is None else fell(-raw)(custody()))
            line = self.text.splitlines()[3]
            got.append((self.code, next((x for x in ("new", "standing", "reviewed") if f"1 {x}" in line), None)))
        return got

    def test_a_reviewed_fall_that_grows_is_open_again(self):
        """The review counts up to its size and dust, which is 10. Small steps add up, and what is back within the size is reviewed again."""
        self.on_the_list(figure=1100, decimals=6)
        self.assertEqual(self.falls(1100, 1105, 1110, 1111, 1111, 500 * 10 ** 9, 500 * 10 ** 9, 1100, 600 * 10 ** 9),
                         [(0, "reviewed")] * 3 + [(2, "new"), (2, "standing"), (2, "new"), (2, "standing"), (0, "reviewed"), (2, "new")])
        self.assertIn("       reviewed 2026-12-24 at 0.0011 ADA, now 600,000 ADA: beyond the size it was reviewed at\n       key: ", self.text)
        self.assertEqual(self.text.count("beyond the size"), 1)
        # after it cleared, the same
        self.forget()
        self.assertEqual(self.falls(1100, None, 900, None, 900 * 10 ** 9), [(0, "reviewed"), (0, None), (0, "reviewed"), (0, None), (2, "new")])
        # each run says it
        self.assertEqual(self.falls(900 * 10 ** 9, 900 * 10 ** 9)[1], (2, "standing"))
        self.assertIn("now 900,000 ADA: beyond the size it was reviewed at", self.text)

    def test_the_line_of_a_reviewed_fall_has_both_sizes(self):
        self.on_the_list(figure=1100, decimals=6)
        for now, words in ((1100, "at 0.0011 ADA: seen"), (400, "at 0.0011 ADA, now 0.0004 ADA: seen")):
            self.forget()
            self.falls(now)
            self.assertIn(f"  = [reserves] BALANCE FELL cardano:ADA {ACCEPTED}, reviewed 2026-12-24 {words}", self.text)

    def test_an_entry_without_a_usable_size_does_not_count(self):
        for size in ({}, {"figure": "1100", "decimals": 6}, {"figure": 1100}, {"figure": 1100, "decimals": 9}, {"figure": 1100, "decimals": -1}, {"custody": 1100, "circulating": 0, "decimals": 6}):
            with self.subTest(size):
                self.forget()
                self.on_the_list(**size)
                self.assertEqual(self.falls(1100, 1100), [(2, "new"), (2, "standing")])
        self.on_the_list()
        self.falls(1100)
        self.assertIn("does not count: it does not say how large the alarm was", self.text)

    def test_a_reviewed_fall_whose_costs_were_not_measured(self):
        """The last known size decides. While it stays reviewed, that its size is not known is not checked."""
        lost = lambda n: self.go(n, custody_doc=fell(-500 * 10 ** 9, status="not read")(custody()))
        self.on_the_list(figure=1100, decimals=6)
        self.falls(1100)
        code, text, m = lost(5)
        self.assertEqual((code, m[self.FELL]["reviewed"], m[self.UNKNOWN]["level"]), (3, "2026-12-24", "not checked"), text)
        self.assertIn("  ?? [reserves] BALANCE FELL cardano:ADA: its size is not known in this run, so it was not checked against the review of 2026-12-24 at 0.0011 ADA", text)
        self.assertIn("at 0.0011 ADA, now not known: seen", text)
        code, text, m = lost(6)
        self.assertEqual((code, m[self.FELL]["reviewed"]), (3, "2026-12-24"))
        code, text, m = self.go(7, custody_doc=fell(-1100)(custody()))
        self.assertEqual((code, m[self.UNKNOWN]["state"]), (0, "cleared"))
        # beyond the size when it was last known: it stays an alarm, also when it was smaller in between
        self.forget()
        self.falls(1100, 5000)
        code, text, m = lost(5)
        self.assertEqual((code, self.UNKNOWN in m, m[self.FELL]["reviewed"]), (2, False, None))
        self.assertIn("0 new, 1 standing", text)
        self.forget()
        self.falls(1100, 5000, 1100)
        self.assertEqual(lost(5)[0], 3)
        # a memory of an earlier version has only the figure
        self.forget()
        self.falls(5000)
        doc = json.loads(self.memory.read_text())
        self.assertEqual(doc["alarms"][self.FELL].pop("size"), {"figure": 5000, "decimals": 6, "dust": 10})
        self.memory.write_text(json.dumps(doc))
        self.assertEqual(lost(5)[0], 2)

    def test_a_reviewed_fall_that_is_not_looked_at(self):
        for raw, reviewed in ((1100, "2026-12-24"), (5000, None)):
            self.forget()
            self.on_the_list(figure=1100, decimals=6)
            self.falls(raw)
            code, text, m = self.go(5, custody_doc=lost("cardano"))
            self.assertEqual((code, m[self.FELL]["reviewed"], m[self.FELL]["not_looked_at"]), (3 if reviewed else 2, reviewed, "its coin was not read"))
            # and without a list, by what the memory has of it
            self.listed = False
            self.assertEqual(self.go(6, custody_doc=fell(-raw)(custody()))[2][self.FELL]["reviewed"], reviewed)
            self.assertEqual(self.go(7, custody_doc=fell(-500 * 10 ** 9)(custody()))[0], 2)

    def test_a_reviewed_difference_holds_for_both_parts_with_their_signs(self):
        key = "reserves/differs-from-rosen-api/cardano:ADA"
        self.on_the_list(key, custody=5000, circulating=-300, decimals=6)

        def differs(a, b):
            doc = with_alarms("DIFFERS FROM ROSEN API cardano:ADA: ours less theirs, custody x, circulating x; not the difference on record")
            for name, raw in (("custody", a), ("circulating", b)):
                coin(doc)[name] |= {"rosen_api": {"raw": 1}, "difference": {"raw": raw}}
            return doc
        for a, b, code in ((5000, -300, 0), (5010, -310, 0), (0, 0, 0), (-10, 10, 0), (5011, -300, 2), (-5000, -300, 2), (5000, 300, 2), (5000, -311, 2), (100, -4000, 2)):
            with self.subTest(custody=a, circulating=b):
                self.forget()
                got = self.go(0, custody_doc=differs(a, b))
                self.assertEqual(got[0], code, got[1])
        self.assertIn("reviewed 2026-12-24 at custody 0.005, circulating -0.0003 ADA, now custody 0.0001, circulating -0.004 ADA: beyond", got[1])

    def test_a_rise_and_a_spend_have_a_size_too(self):
        doc = fell(-500, refused=44)(custody())
        doc["alarms"] = ["SPEND NOT ALLOWED FOR cardano:ADA: x", "UNEXPLAINED RISE cardano:ADA: 0 -> x"]
        coin(doc)["unexplained_rise"] = {"raw": 70}
        self.assertEqual([a.size for a in run.reserve_alarms(doc)], [{"figure": n, "decimals": 6, "dust": 10} for n in (44, 70)])

    def test_a_review_of_waiting_transfers_counts_for_twice_their_number(self):
        paid = trigger(900, made=AT - 200000)
        paid["spent"]["time"] = AT - 100000
        waiting = lambda n: scan([paid] + [trigger(i, spent=False) for i in range(1, n + 1)])
        m = self.go(0, scan_doc=waiting(6))[2]
        keys = [k for k, e in m.items() if e["kind"] in ("BRIDGE HAS GONE QUIET", "TRANSFERS WAITING UNPAID")]
        self.assertEqual([m[k]["size"] for k in keys], [{"waiting": 6}] * 2)
        both = lambda **size: json.dumps({"reviewed": [{"key": k, "reviewed": "2026-12-24", "reason": "seen", "alarm": "x"} | size for k in keys]})
        self.listed = both(waiting=6)
        got = [self.go(n, scan_doc=waiting(k)) for n, k in enumerate((7, 12, 13, 13, 12, 60), 1)]
        self.assertEqual([(x[0], x[1].splitlines()[3]) for x in got], [(c, f"Alarms: {a} new, {b} standing, 0 cleared, {d} reviewed") for c, a, b, d in (
            (0, 0, 0, 2), (0, 0, 0, 2), (2, 2, 0, 0), (2, 0, 2, 0), (0, 0, 0, 2), (2, 2, 0, 0))])
        self.assertIn("reviewed 2026-12-24 at 6 transfers waiting, now 12 transfers waiting: seen", got[1][1])
        self.assertIn("reviewed 2026-12-24 at 6 transfers waiting, now 13 transfers waiting: more than twice as many", got[3][1])
        self.listed = both()        # an entry without a number counts for any
        self.assertEqual(self.go(8, scan_doc=waiting(60))[0], 0)
        self.listed = both(waiting="6")
        self.assertEqual(self.go(9, scan_doc=waiting(6))[0], 2)

    def test_what_was_not_checked_is_never_set_aside(self):
        """Entries written by hand do not count, and one line says so. Everything else is reviewed."""
        why = "event 9 kept changing while the chains were read"
        costs = with_alarms("RUNNING COSTS NOT MEASURED cardano:ADA: the trigger table is behind")
        coin(costs)["running_costs"] = {"status": "not read", "refused": {"raw": None}}
        chain = with_alarms("RUNNING COSTS NOT MEASURED cardano:ADA: HTTP 503")
        coin(chain)["running_costs"] = {"status": "not read", "refused": {"raw": None}, "chain_not_read": True}
        whole = json.loads(json.dumps(R.failure_doc(run.token_assets()[0], "SourceError: x", R.stamp(AT), None)))
        for name, change, code in (
                ("the whole check", {"custody_doc": whole}, 2), ("the Rosen list", {"custody_doc": with_alarms("NOT READ: the Rosen API asset list, so no comparison was made (x)")}, 2),
                ("a coin", {"custody_doc": with_alarms(f"NOT READ cardano:ADA: {why}")}, 2), ("costs", {"custody_doc": costs}, 2), ("costs, for its chain", {"custody_doc": chain}, 3),
                ("a payout in flight", {"custody_doc": self.in_flight(500)}, 3),
                ("the run before", {"custody_doc": with_alarms("PREVIOUS RUN NOT READ: x")}, 2), ("an earlier run", {"custody_doc": with_alarms("EARLIER RUN NOT USED state/reserves-1.json: x")}, 2),
                ("a payout", {"payouts_doc": payouts([payout_alarm("NOT CHECKED")])}, 2), ("a wallet", {"payouts_doc": payouts(not_covered=[("cold", "x", "y")])}, 3),
                ("a chain", {"custody_doc": lost("cardano")}, 3), ("the trigger check", {"scan_doc": scan([trigger(1)], errors=["top-up failed"])}, 3)):
            with self.subTest(name):
                self.forget()
                self.listed = json.dumps({"reviewed": []})
                _, _, m = self.go(0, **change)
                self.assertTrue(m)
                self.listed = json.dumps({"reviewed": [{"key": k, "reviewed": "2026-12-24", "reason": "seen", "alarm": "x", "figure": 1, "decimals": 6} for k in m]})
                got, text, after = self.go(1, **change)
                self.assertEqual((got, {e["reviewed"] for e in after.values()}), (code, {None}), text)
                self.assertIn(f"NOT COUNTED on the list of reviewed alarms: {len(m)}. What was not read or not checked", text)
                self.assertNotIn("       key: ", text)
                self.assertNotIn("nothing this run set out to read is missing", text)
        self.listed = json.dumps({"reviewed": []})
        self.assertNotIn("NOT COUNTED", self.go(2)[1])

    OPEN = "reserves/in-flight-payout-not-checked/cardano:ADA"

    def in_flight(self, part, beyond=0):
        """ADA is `part` lower, which may be a payout in flight, and `beyond` lower than that."""
        doc = fell(-part - beyond)(custody())
        coin(doc)["fall_not_checked"] = {"amount": {"raw": part, "text": str(part)}, "of_the_fall": {"raw": part}, "status_balance": {"raw": -beyond, "text": str(-beyond)}}
        doc["alarms"] = doc["alarms"] * bool(beyond) + [f"IN-FLIGHT PAYOUT NOT CHECKED cardano:ADA: {part} of the fall since the baseline is not checked; the payout history of ergo was not read, and transfer 5 to ergo is in flight"]
        return doc

    def test_a_fall_that_may_be_a_payout_in_flight_is_not_checked(self):
        code, text, m = self.go(0, custody_doc=self.in_flight(500))
        self.assertEqual((code, list(m), m[self.OPEN]["level"], m[self.OPEN]["chain"], m[self.OPEN]["asset"]), (3, [self.OPEN], "not checked", "cardano", "ADA"), text)
        self.assertIn("  ?? [reserves] IN-FLIGHT PAYOUT NOT CHECKED cardano:ADA: 500 of the fall since the baseline is not checked; the payout history of ergo", text)
        self.assertNotIn("BALANCE FELL", text)
        self.assertEqual([(a["kind"], a["text"][:9]) for a in self.page()["alarms"]], [("IN-FLIGHT PAYOUT NOT CHECKED", "cardano:A")])
        self.assertFalse(run.can_be_reviewed(self.OPEN))
        # other figures, the same line; then the history is read
        self.assertEqual(list(self.go(1, custody_doc=self.in_flight(700))[2]), [self.OPEN])
        code, _, m = self.go(2)
        self.assertEqual((code, m[self.OPEN]["state"]), (0, "cleared"))

    def test_the_size_of_a_fall_is_without_what_was_not_checked(self):
        """A fall of 20 stands. A payout of 500 in flight that could not be looked for does not make it larger, or new."""
        self.assertEqual(self.go(0, custody_doc=fell(-20)(custody()))[2][self.FELL]["figure"], 20)
        code, text, m = self.go(1, custody_doc=self.in_flight(500, beyond=20))
        self.assertEqual((code, m[self.FELL]["figure"], m[self.FELL]["new_at"], m[self.OPEN]["level"]), (2, 20, R.stamp(AT), "not checked"), text)
        # a loss beside it is new
        self.assertEqual(self.go(2, custody_doc=self.in_flight(500, beyond=2000))[2][self.FELL]["new_at"], R.stamp(AT + 120))
        # covered by the payout in flight as a whole: nobody can say that the fall is made good
        m = self.go(3, custody_doc=self.in_flight(500))[2]
        self.assertEqual((m[self.FELL]["state"], m[self.FELL]["not_looked_at"]), ("open", "the balance is lower, and that may be a payout in flight that was not checked"))
        # nor is a rise gone because a payout in flight may hide it
        rose = with_alarms("UNEXPLAINED RISE cardano:ADA: 0 -> x, up x since the baseline of x")
        coin(rose)["unexplained_rise"] = {"raw": 900}
        self.forget()
        self.go(0, custody_doc=rose)
        e = next(x for x in self.go(1, custody_doc=self.in_flight(500))[2].values() if x["kind"] == "UNEXPLAINED RISE")
        self.assertEqual((e["state"], e["not_looked_at"]), ("open", "the balance is lower, and that may be a payout in flight that was not checked"))
        # a token has no running costs
        doc = self.in_flight(500, beyond=20)
        coin(doc)["running_costs"] = None
        self.assertEqual(run.fall_of(coin(doc)), 20)

    def test_a_fall_that_was_not_checked_is_not_cleared(self):
        """The history of the chain was not read, so the reserve check does not say whether running costs explain the fall."""
        self.go(0, custody_doc=fell(-500)(custody()))
        for left, state in ((500, "open"), (0, "cleared")):
            doc = fell(-left, status="not read")(custody())
            doc["alarms"] = ["RUNNING COSTS NOT MEASURED cardano:ADA: HTTP 503"]
            coin(doc)["running_costs"]["chain_not_read"] = True
            m = self.go(1, custody_doc=doc)[2]
            self.assertEqual((m[self.FELL]["state"], bool(m[self.FELL]["not_looked_at"])), (state, state == "open"))
        # nor is a spend, when only some were judged
        self.forget()
        self.go(0, custody_doc=with_alarms("SPEND NOT ALLOWED FOR cardano:ADA: x"))
        coin(doc)["running_costs"]["refused"] = {"raw": 0}
        self.assertEqual(next(iter(self.go(1, custody_doc=doc)[2].values()))["not_looked_at"], "the spends of its coin were not judged")

    def test_reviewed(self):
        key = next(iter(self.end(**self.clean(scan_doc=scan([trigger(1)], [paid_event(50)])))[2]))
        entry = {"key": key, "reviewed": "2026-12-24", "reason": "seen", "alarm": "x"}
        doc = scan([trigger(1)], [paid_event(50)])
        self.listed = json.dumps({"reviewed": [entry]})
        code, text, m = self.go(1, scan_doc=doc)
        self.assertEqual((code, m[key]["reviewed"]), (0, "2026-12-24"))
        self.assertIn("0 new, 0 standing, 0 cleared, 1 reviewed", text)
        self.assertIn("NO OPEN ALARM but the reviewed ones", text)
        self.assertNotIn("CLEAN", text)
        self.assertTrue(self.page()["alarms"][0]["text"].endswith(". Reviewed 2026-12-24: seen"))
        # a check that did not run leaves it reviewed
        code, _, m = self.end(**self.clean(scan_doc=None), at=AT + 90, reviewed=self.listed, problems=[("triggers", "x")])
        self.assertEqual((code, m[key]["state"], m[key]["reviewed"]), (3, "open", "2026-12-24"))
        text, = (a["text"] for a in self.page()["alarms"] if "Reviewed" in a["text"])
        self.assertTrue(text.endswith(". Reviewed 2026-12-24: seen. Not looked at in the last run: the trigger check did not run"), text)
        self.listed = json.dumps({"reviewed": []})
        code, text, m = self.go(2, scan_doc=doc)
        self.assertEqual((code, m[key]["new_at"]), (2, R.stamp(AT + 120)))
        self.assertIn("and is no longer", text)

    def test_the_page_gives_the_reason_of_a_review(self):
        doc = scan([trigger(1)], [paid_event(50)])
        key = next(iter(self.end(**self.clean(scan_doc=doc))[2]))
        listed = lambda reason: json.dumps({"reviewed": [{"key": key, "reviewed": "2026-12-24", "reason": reason, "alarm": "x"}]})
        said = lambda: self.page()["alarms"][0]["text"].partition(". Reviewed ")[2]
        for n, (reason, want) in enumerate((("Known. Paid later.", "Known. Paid later."), ("two\nlines\x1b", "two lines?"), ("<b>x</b>", "<b>x</b>"))):    # the page escapes it with the rest of the text
            _, _, m = self.end(**self.clean(scan_doc=doc), reviewed=listed(reason), at=AT + 60 + n)
            self.assertEqual((said(), list(m)), (f"2026-12-24: {want}", [key]))
        # a sentence that follows does not make two full stops
        self.end(**self.clean(scan_doc=None), reviewed=listed("Known."), at=AT + 90, problems=[("triggers", "x")])
        self.assertIn(". Reviewed 2026-12-24: Known. Not looked at in the last run: ", next(a["text"] for a in self.page()["alarms"] if "Reviewed" in a["text"]))
        # a run that has no list has no reason
        self.end(**self.clean(scan_doc=doc), reviewed=False, at=AT + 120)
        self.assertEqual(said(), "2026-12-24")

    def test_each_alarm_on_the_page_gets_its_own_reason(self):
        doc = scan([trigger(1)], [paid_event(50), paid_event(51)])
        m = self.end(**self.clean(scan_doc=doc))[2]
        self.assertEqual(len(m), 2)
        listed = json.dumps({"reviewed": [{"key": k, "reviewed": "2026-12-24", "reason": f"reason number {n}", "alarm": "x"} for n, k in enumerate(m)]})
        m = self.end(**self.clean(scan_doc=doc), reviewed=listed, at=AT + 60)[2]
        want = sorted((m[k]["text"].removeprefix(m[k]["kind"]).lstrip(": "), f"reason number {n}") for n, k in enumerate(m))
        got = sorted(tuple(a["text"].split(". Reviewed 2026-12-24: ")) for a in self.page()["alarms"])
        self.assertEqual(got, want)

    def test_a_review_withdrawn_while_the_alarm_is_not_looked_at(self):
        doc = scan([trigger(1)], [paid_event(50)])
        key = next(iter(self.end(**self.clean(scan_doc=doc))[2]))
        on, off = (json.dumps({"reviewed": rows}) for rows in ([{"key": key, "reviewed": "2026-12-24", "reason": "seen", "alarm": "x"}], []))
        self.end(**self.clean(scan_doc=doc), reviewed=on, at=AT + 60)
        lost = self.clean(scan_doc=None) | {"problems": [("triggers", "x")]}
        code, text, m = self.end(**lost, reviewed=off, at=AT + 120)
        self.assertEqual((code, m[key]["state"], m[key]["reviewed"], m[key]["new_at"], m[key]["not_looked_at"]), (2, "open", None, R.stamp(AT + 120), "the trigger check did not run"))
        self.assertIn("Alarms: 1 new, 0 standing", text)
        self.assertIn("it was on the list of reviewed alarms, reviewed 2026-12-24, and is no longer", text)
        self.assertIn("not looked at in this run: the trigger check did not run", text)
        code, text, m = self.end(**lost, reviewed=off, at=AT + 180)
        self.assertEqual((m[key]["new_at"], "0 new, 1 standing" in text), (R.stamp(AT + 120), True))
        # a list that is not known changes nothing
        self.end(**lost, reviewed=on, at=AT + 240)
        self.assertEqual(self.end(**lost, reviewed=False, at=AT + 300)[2][key]["reviewed"], "2026-12-24")

    def test_an_alarm_that_only_became_new_by_the_list_replaces_nothing(self):
        entry = lambda about, listed: {"source": "payouts", "about": about, "state": "open", "level": "alarm", "kind": "X", "chain": "firo", "asset": None, "text": "x", "time": "2026-01-01 00:00:00",
                                       "txid": None, "first_seen": R.stamp(AT), "last_seen": R.stamp(AT), "new_at": R.stamp(AT), "reviewed": listed, "figure": None}
        old = {"payouts/x/firo/1": entry("same", "2026-12-24"), "payouts/x/firo/2": entry("same", None) | {"time": "2026-12-24 00:00:00"}}
        m, groups = run.remember(old, [], {}, run.Found(payouts=payouts()), AT + 60)
        self.assertEqual([len(groups.new), len(groups.cleared), m["payouts/x/firo/2"]["note"]], [1, 1, None])

    def test_an_entry_on_the_list_counts_for_every_source(self):
        key = run.payout_alarms(payouts([payout_alarm()]))[0].key
        self.listed = json.dumps({"reviewed": []})
        self.go(0, payouts_doc=payouts([payout_alarm()]))
        self.listed = json.dumps({"reviewed": [{"key": key, "reviewed": "2026-12-24", "reason": "seen", "alarm": "x"}]})
        code, text, m = self.go(1, payouts_doc=payouts(days=3))
        self.assertEqual((code, m[key]["state"], m[key]["reviewed"]), (0, "open", "2026-12-24"))
        self.assertIn("1 reviewed", text)

    def test_a_list_that_cannot_be_used_is_an_alarm(self):
        self.listed = "{"
        code, text, m = self.go(0)
        self.assertEqual((code, [e["kind"] for e in m.values()]), (2, [run.BAD_LIST]))
        # the list the saved run had does not count when another one is used
        self.forget()
        self.listed = None
        self.assertEqual(self.go(0, scan_doc=scan([trigger(1)], reviewed="{"))[0], 0)
        self.forget()
        self.listed = False
        self.assertEqual(self.go(0, scan_doc=scan([trigger(1)], reviewed="{"))[0], 2)

    def test_a_memory_with_an_entry_of_another_version_stops_no_run(self):
        def lacks(k):
            return lambda m: [e.pop(k) for e in m.values()]

        def one_part(m):
            m["x"] = m.pop(next(k for k, e in m.items() if e["source"] == "triggers"))
        changes = {k: lacks(k) for k in ("time", "txid", "chain", "asset", "about", "reviewed", "figure", "text")}
        changes |= {"one part": one_part, "a figure in words": lambda m: [e.update(figure="5") for e in m.values()], "no time of day": lambda m: [e.update(time="soon") for e in m.values()],
                    "time null": lambda m: [e.update(time=None) for e in m.values()]}
        for how, change in changes.items():
            with self.subTest(how):
                self.forget()
                self.go(0, payouts_doc=payouts([payout_alarm()]), scan_doc=scan([trigger(1)], [paid_event(50)]))
                doc = json.loads(self.memory.read_text())
                change(doc["alarms"])
                self.memory.write_text(json.dumps(doc))
                code, text, m = self.go(1, custody_doc=with_alarms(self.STUCK))
                self.assertEqual((code, [e["kind"] for e in m.values() if e["level"] == "alarm"]), (2, ["STUCK"]))
                self.assertIn("every alarm counts as new", text)
                self.assertEqual(json.loads((self.dir / "alarms-seen.damaged-20261224T184100Z.json").read_text()), doc)

    def test_the_memory_of_a_run_is_read_back(self):
        """Every kind of entry that a run writes."""
        self.listed = "{"
        doc = scan([trigger(1)], [paid_event(50)], errors=["top-up failed"])
        given = {"scan_doc": doc, "payouts_doc": payouts([payout_alarm(), payout_alarm(txid=h(5), when="unconfirmed")], not_covered=[("cold", "x", "y")]), "custody_doc": fell(-500)(custody())}
        self.go(0, **given)
        code, text, m = self.go(1, **given)
        self.assertNotIn("alarm-memory", text)
        self.assertIn("Alarms: 0 new, 5 standing", text)

    def test_no_memory(self):
        words = "o alarm memory found: first run, or it was lost"
        code, text, _ = self.go(0)
        self.assertEqual((code, words in text), (0, True))
        self.assertNotIn(words, self.go(1)[1])
        self.memory.unlink()        # status.json is still there
        code, text, m = self.go(2)
        self.assertEqual((code, words in text, list(m)), (3, True, ["run/alarm-memory"]))
        self.assertEqual(self.go(3)[0], 0)
        self.forget()
        self.assertEqual(self.end(**self.clean(), been_here=True)[0], 3)

    def test_a_live_run_after_a_run_under_a_wrong_clock(self):
        for last, code, says in ((AT + 31536000, 2, True), (AT + 60 + run.AHEAD, 2, False)):
            self.forget()
            self.go(0, payouts_doc=payouts([payout_alarm()]))
            doc = json.loads(self.memory.read_text())
            self.memory.write_text(json.dumps(doc | {"last_run": R.stamp(last)}))
            self.status.unlink()
            got, text, m = self.end(**self.clean(payouts_doc=None, custody_doc=with_alarms(self.STUCK)), at=AT + 60, live=True)
            self.assertEqual((got, "ahead of the clock of this machine" in text), (code, says))
            self.assertEqual({e["kind"] for e in m.values() if e["state"] == "open" and e["level"] == "alarm"}, {"STUCK", "DUPLICATE PAYOUT"})
            self.assertEqual((json.loads(self.memory.read_text())["last_run"], self.status.exists()), (R.stamp(AT + 60), True))

    def test_a_key_that_is_cut_does_not_name_an_heir(self):
        def found(n, whole):
            a = R.alarm(f"UNKNOWN TRIGGER CONTRACT: contract {n}", *())
            a.key, a.whole = f"unknown-trigger-contract/{'P' * 80}/{n}", whole
            return run.trigger_alarms([a], [])
        all_read = run.Found(scan=scan([trigger(1)]), scan_unread=[])
        for whole, cleared, note in ((False, 1, False), (True, 0, True)):
            m, _ = run.remember({}, found(1, whole), {}, all_read, AT)
            m, groups = run.remember(m, found(2, whole), {}, all_read, AT + 60)
            self.assertEqual((len(groups.new), len(groups.cleared), bool(groups.new[0]["note"])), (1, cleared, note))

    def test_a_damaged_memory(self):
        for bad in ("{", "[]", '{"alarms": {}}', '{"alarms": {"a": {}}, "last_run": "2026-12-24T18:00:00Z"}', '{"alarms": {}, "last_run": "x"}'):
            with self.subTest(bad):
                self.memory.write_text(bad)
                code, text, m = self.go(0)
                self.assertEqual(code, 3)
                self.assertIn("every alarm counts as new", text)
                self.assertEqual((self.dir / "alarms-seen.damaged-20261224T184000Z.json").read_text(), bad)
                self.assertEqual(self.go(1)[0], 0)

    def test_an_older_run_writes_nothing(self):
        self.go(5, custody_doc=with_alarms(self.STUCK))
        before = self.memory.read_text(), self.status.read_text()
        for code, change in ((3, {}), (2, {"custody_doc": with_alarms(self.STUCK)})):
            got, text, _ = self.go(1, **change)
            self.assertEqual((got, (self.memory.read_text(), self.status.read_text())), (code, before))
        self.assertIn("later than this one; nothing is written", text)

    def test_nothing_can_be_written(self):
        with mock.patch.object(run, "write_json", side_effect=PermissionError(13, "no")):
            found = run.Found(custody=with_alarms())
            said = []
            self.assertEqual(run.finish(found, False, AT, self.memory, self.status, keep=said.append), 3)
        self.assertIn("status.json was not written", said[0])
        self.assertIn("will call the same alarms new", said[0])

    def test_two_runs_do_not_change_the_old_entries(self):
        old = self.go(0, custody_doc=with_alarms(self.STUCK))[2]
        kept = copy.deepcopy(old)
        run.remember(old, [], None, run.Found(custody=with_alarms()), AT + 60)
        self.assertEqual(old, kept)


def lost(*chains, more=(), problems=None):
    """The custody document of a run that could not read these chains, with the line that the reserve check gives for each coin."""
    def change(s):
        for c in chains:
            unread(c)(s)
    doc = with_alarms(change=change)
    for key, extra in (problems or {}).items():
        coin(doc, key).setdefault("problems", []).extend(extra)
    doc["alarms"] = [f"NOT READ {a['key']}: {'; '.join(a['problems'])}" for c in doc["chains"].values() for a in c["native_assets"] if a["status"] == R.NOT_READ] + list(more)
    return doc


class ChainNotRead(Case):
    """A chain that cannot be read is one line, "not checked", and no alarm."""
    LINE = "reserves/chain-not-read/cardano"

    def go(self, n, **change):
        return self.end(**self.clean(**change), at=AT + 60 * n)

    def test_one_line_for_the_chain(self):
        doc = lost("cardano")
        self.assertGreater(len(doc["alarms"]), 4)
        code, text, m = self.go(0, custody_doc=doc)
        self.assertEqual((code, list(m)), (3, [self.LINE]), text)
        self.assertEqual((m[self.LINE]["level"], m[self.LINE]["chain"]), ("not checked", "cardano"))
        self.assertIn(f"  ?? [reserves] NOT READ cardano: SourceError: HTTP 503. Not checked because of it: {len(doc['alarms'])} coins", text)
        self.assertIn("NOT FULLY CHECKED: no open alarm in what was checked; 1 thing not read or not checked", text)
        self.assertEqual([(a["kind"], a["chain"]) for a in self.page()["alarms"]], [("NOT READ", "cardano")])
        code, text, m = self.go(1)
        self.assertEqual((code, m[self.LINE]["state"]), (0, "cleared"), text)

    def test_two_chains_are_two_lines(self):
        code, text, m = self.go(0, custody_doc=lost("cardano", "doge"))
        self.assertEqual((code, sorted(m)), (3, [self.LINE, "reserves/chain-not-read/doge"]))

    def test_an_alarm_from_before_stands_and_is_not_new_after(self):
        spend, stuck = "SPEND NOT ALLOWED FOR cardano:ADA: 1 spend took 5,000 ADA", Memory.STUCK
        self.go(0, custody_doc=with_alarms(spend, stuck))
        code, text, m = self.go(1, custody_doc=lost("cardano", more=[stuck]))
        self.assertIn("Alarms: 0 new, 2 standing, 0 cleared", text)
        self.assertIn("not looked at in this run: its coin was not read", text)
        self.assertEqual(code, 2)
        code, text, m = self.go(2, custody_doc=with_alarms(spend, stuck))
        self.assertIn("Alarms: 0 new, 2 standing, 1 cleared", text)      # what cleared is the line of the chain
        self.assertEqual({e["new_at"] for k, e in m.items() if k != self.LINE}, {R.stamp(AT)})

    def test_another_cause_stays_an_alarm(self):
        why = "event 9 kept changing while the chains were read"
        code, text, m = self.go(0, custody_doc=lost("cardano", problems={"cardano:ADA": [why]}))
        self.assertEqual((code, sorted(m)), (2, [self.LINE, "reserves/not-read/cardano:ADA"]))
        self.assertEqual(m["reserves/not-read/cardano:ADA"]["text"], f"NOT READ cardano:ADA: {why}")
        code, text, m = self.go(1, custody_doc=lost("cardano"))         # it could not be told in this run
        self.assertEqual((m["reserves/not-read/cardano:ADA"]["state"], m["reserves/not-read/cardano:ADA"]["not_looked_at"]), ("open", "its coin was not read"))

    def test_a_history_that_was_not_read(self):
        why = "event 9: payout to firo cannot be confirmed: that chain's history cannot be read"
        doc = lost("cardano", problems={"cardano:ADA": [why]})
        m = self.go(0, custody_doc=doc)[2]
        self.assertEqual(sorted(m), [self.LINE, "reserves/chain-not-read/firo"])
        self.assertEqual(m["reserves/chain-not-read/firo"]["text"], "NOT READ firo: its history could not be read. Not checked because of it: cardano:ADA")

    def test_costs_that_were_not_measured_because_of_the_chain(self):
        for flag, code in ((True, 3), (False, 2)):
            self.forget()
            doc = with_alarms("RUNNING COSTS NOT MEASURED cardano:ADA: SourceError: HTTP 503")
            coin(doc)["running_costs"] = {"status": "not read", "chain_not_read": flag, "refused": {"raw": None}}
            got = self.go(0, custody_doc=doc)
            self.assertEqual((got[0], list(got[2])), (code, ["reserves/running-costs-not-measured/cardano:ADA"]))

    def test_the_payouts_of_a_chain_that_was_not_read_at_all_are_in_its_line(self):
        doc = payouts(chain="cardano", covered=False, not_covered=[("lock", "a1", "HTTP 503"), ("cold", "a2", "HTTP 503")])
        code, text, m = self.go(0, custody_doc=lost("cardano"), payouts_doc=doc)
        self.assertEqual((code, list(m)), (3, [self.LINE]))
        self.assertTrue(m[self.LINE]["text"].endswith(". Nor were the payouts from it, 2 wallets"), m)
        # read by the reserve check: then the wallets have their own lines
        self.assertEqual(len(self.go(1, payouts_doc=doc)[2]), 3)
        # a wallet line from before stays while the chain is not read
        m = self.go(2, custody_doc=lost("cardano"), payouts_doc=doc)[2]
        self.assertEqual({e["state"] for e in m.values()}, {"open"})

    def test_payouts_that_wait_for_ergo(self):
        """A payout below what was due is explained by the fees taken on Ergo. Without Ergo that is not known, and it is no alarm."""
        a = payout_alarm("NOT CHECKED", line="NOT CHECKED firo t: paid 5 FIRO less than due; no reward transaction read, so not explained")
        under = payout_alarm("UNDERPAID", txid=h(78))
        doc = lambda alarms, **ergo: (lambda d: d["chains"].update(ergo=payouts(chain="ergo", **ergo)["chains"]["ergo"]) or d)(payouts(alarms, rows=[h(77), h(78)]))
        self.assertEqual(self.go(0, payouts_doc=doc([a]))[0], 2)
        self.forget()
        self.go(0, payouts_doc=doc([under]))
        code, text, m = self.go(1, payouts_doc=doc([a, a], covered=False))
        self.assertEqual(sorted(m), ["payouts/fees-not-read/ergo", f"payouts/underpaid/firo/{h(78)}/6148"])
        self.assertIn("because Ergo could not be read: 2 on firo", text)
        self.assertIn("0 new, 1 standing, 0 cleared", text)
        self.assertIn("0 new, 1 standing, 1 cleared", self.go(2, payouts_doc=doc([under]))[1])


class Statuses(Case):
    """An event whose status the Rosen list changes. Statuses as in the list of 2026-12-25."""
    SEIZED = {"reason": "Guards manually halted this event and seized the assets.", "status": "Seized", "severity": "error"}
    LOST = payout_alarm("NO PAYOUT FOUND", txid=None, event=6162, when="2026-12-20 09:43:59")

    def setUp(self):
        super().setUp()
        self.file = self.dir / "event-status.json"

    def go(self, n, status="COMPLETED", alarms=(), listed=True, live=True, custody_doc=None, **more):
        at = AT + n * 3600
        rows = [{"id": i, "eventId": h(i), "fromChain": "ethereum", "toChain": "firo", "status": s} for i, s in ((6161, "COMPLETED"), (6162, status), (6164, "processing"))]
        found = run.Found(custody=custody_doc or with_alarms(), payouts=more.pop("payouts_doc", None) or payouts(alarms, at=at), traffic=traffic(R.stamp(at - 900)), scan=scan([trigger(1)], at=at),
                          scan_alarms=[], scan_unread=[])
        found.listed = (rows, {"read_from": R.stamp(at - 900), "read_to": R.stamp(at - 890)}) if listed else None
        found.custody["bridge"].update(read_from=R.stamp(at - 60), read_to=R.stamp(at - 30))
        said = []
        code = run.finish(found, False, at, self.memory, self.status, keep=said.append, live=live, **more)
        return code, said[0], json.loads(self.memory.read_text())["alarms"]

    KEY = "payouts/no-payout-found/firo/6162"

    def test_an_alarm_that_is_gone_because_of_the_status_says_so(self):
        self.assertEqual(self.go(0, alarms=[self.LOST])[0], 2)
        code, text, m = self.go(1, self.SEIZED)
        self.assertEqual((code, m[self.KEY]["state"]), (0, "cleared"))
        self.assertIn("event 6162, ethereum to firo: was COMPLETED, is Seized now (list read 2026-12-24T19:25:00Z)", text)
        self.assertIn("STATUS CHANGED in the Rosen event list since the run before: 1", text)
        self.assertIn("cleared because the Rosen list has another status for event 6162: it was COMPLETED, it is Seized (list read 2026-12-24T19:25:00Z)", text)
        self.assertIn("nothing says that this one was paid", text)
        self.assertNotIn("Guards manually", text)
        self.assertNotIn("STATUS CHANGED", self.go(2, self.SEIZED)[1])      # told once

    def test_an_alarm_that_clears_for_another_reason_keeps_its_words(self):
        self.go(0, alarms=[self.LOST])
        code, text, m = self.go(1)
        self.assertEqual((code, m[self.KEY]["state"], m[self.KEY]["note"]), (0, "cleared", None))
        self.assertNotIn("cleared because", text)
        # the status changed, and a payout was found as well
        self.forget()
        self.go(0, alarms=[self.LOST])
        doc = payouts(at=AT + 3600)
        doc["chains"]["firo"]["rows"] = [{"txid": h(5), "event": {"id": 6162, "eventId": h(6162)}}]
        self.assertNotIn("cleared because", self.go(1, self.SEIZED, payouts_doc=doc)[1])
        # an alarm of another kind about the same event
        self.forget()
        self.go(0, alarms=[payout_alarm(event=6162)])
        rows = payouts(rows=[h(77)], at=AT + 3600)
        code, text, m = self.go(1, self.SEIZED, payouts_doc=rows)
        self.assertEqual([e["note"] for e in m.values()], [None])

    def test_the_reason_is_there_when_the_check_looks_again_later(self):
        """The change is seen by a run whose payout check did not look; the alarm clears one run later."""
        self.go(0, alarms=[self.LOST])
        _, text, m = self.go(1, self.SEIZED, payouts_doc=payouts(covered=False, at=AT + 3600))
        self.assertEqual((m[self.KEY]["state"], "STATUS CHANGED" in text), ("open", True))
        self.assertIn("it was COMPLETED, it is Seized", self.go(2, self.SEIZED)[1])

    def test_a_change_from_before_the_alarm_is_no_reason(self):
        self.go(0, self.SEIZED)
        self.go(1)      # COMPLETED again
        self.go(2, alarms=[self.LOST])
        self.assertNotIn("cleared because", self.go(3)[1])

    def test_a_stuck_event_that_was_stopped(self):
        """What the custody file of the run says of the event decides what the note says of a payment."""
        stuck = with_alarms("STUCK cardano:ADA: event 6162, 1 cardano to ergo, in flight since x, more than 72 hours")
        because = "it was processing, it is Seized (list read 2026-12-24T19:25:00Z), "
        one = [{"id": 6162, "amount": {"text": "1"}}]
        coin = lambda doc: next(a for a in doc["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")
        for name, change, mark, note in (
                ("held", lambda a: a["taken_in_not_paid_out"].update(events=one), "--", because + "so it no longer counts as in flight; nothing says that it was paid"),
                ("in neither list", lambda a: None, "ok", because + "and its payout and fees are confirmed on chain"),
                ("not read", lambda a: [a.pop(k) for k in ("pending", "taken_in_not_paid_out")] and a.update(status=R.NOT_READ), "--", because + "so it no longer counts as in flight"),
                ("fees still owed", lambda a: a["pending"].update(events=one), "ok", None)):
            with self.subTest(name):
                self.forget()
                self.go(0, "processing", custody_doc=copy.deepcopy(stuck))
                doc = with_alarms()
                change(coin(doc))
                _, text, m = self.go(1, self.SEIZED, custody_doc=doc)
                e = m["reserves/stuck/cardano:ADA/6162"]
                self.assertEqual((e["state"], e["note"]), ("cleared", note and f"cleared because the Rosen list has another status for event 6162: {note}"))
                self.assertIn(f"  {mark} [reserves] STUCK cardano:ADA", text)

    def test_a_stuck_event_without_a_custody_file(self):
        e = {"source": "reserves", "kind": "STUCK", "last_seen": R.stamp(AT), "chain": "cardano", "asset": "ADA"}
        change = {"event": 6162, "was": "processing", "now": "Seized", "own": True, "seen": R.stamp(AT), "list_read": "x"}
        note = run.cleared_by_status(e, "reserves/stuck/cardano:ADA/6162", run.Found(changes=[change]))
        self.assertTrue(note.endswith("(list read x), so it no longer counts as in flight"), note)

    def test_an_alarm_that_clears_into_or_out_of_a_word_on_its_way(self):
        def note(source, kind, was, word):
            e = {"source": source, "kind": kind, "last_seen": R.stamp(AT), "chain": "firo", "asset": None, "note": None}
            change = {"event": 6162, "was": was, "now": word, "own": word in E.STOPPED, "seen": R.stamp(AT), "list_read": "x"}
            return run.cleared_by_status(e, f"{source}/x/6162", run.Found(changes=[change]))
        said = "cleared because the Rosen list has another status for event 6162: it was {}, it is {} (list read x)"
        for word in E.IN_FLIGHT:
            self.assertEqual(note("payouts", "EVENT NOT PAYABLE", "TIMEOUT", word), said.format("TIMEOUT", word))
            self.assertEqual(note("reserves", "UNPAID EVENT, NOT REVIEWED", "TIMEOUT", word), said.format("TIMEOUT", word) + ", so it no longer counts as stopped")
            self.assertIsNone(note("reserves", "UNPAID EVENT, NOT REVIEWED", word, "COMPLETED"))       # it was not stopped before

    def test_the_mark_of_an_alarm_that_nobody_resolved(self):
        self.go(0, alarms=[self.LOST])
        self.assertIn("  -- [payouts] NO PAYOUT FOUND", self.go(1, self.SEIZED)[1])
        self.forget()
        self.go(0, alarms=[self.LOST])
        self.assertIn("  ok [payouts] NO PAYOUT FOUND", self.go(1)[1])

    def test_a_status_that_changed_twice_before_the_check_looked_again(self):
        self.go(0, alarms=[self.LOST])
        self.go(1, self.SEIZED, payouts_doc=payouts(covered=False, at=AT + 3600))
        text = self.go(2, self.SEIZED | {"status": "Invalid"})[1]
        self.assertIn("it was COMPLETED, it is Invalid (list read 2026-12-24T20:25:00Z)", text)
        # there and back is no reason
        self.forget()
        self.go(0, alarms=[self.LOST])
        self.go(1, self.SEIZED, payouts_doc=payouts(covered=False, at=AT + 3600))
        self.assertNotIn("cleared because", self.go(2)[1])

    def test_an_unpaid_event_that_is_no_longer_stopped(self):
        held = with_alarms("UNPAID EVENT, NOT REVIEWED: 6162 cardano:ADA 1: the Rosen API gives it the status Seized; the API names no payout transaction")
        for status in ("COMPLETED", "processing"):
            with self.subTest(status):
                self.forget()
                self.assertEqual(self.go(0, self.SEIZED, custody_doc=copy.deepcopy(held))[0], 2)
                code, text, _ = self.go(1, status)
                self.assertEqual(code, 0)
                self.assertIn(f"it was Seized, it is {status} (list read 2026-12-24T19:25:00Z), so it no longer counts as stopped", text)
        self.forget()
        self.go(0, self.SEIZED, custody_doc=copy.deepcopy(held))
        self.assertNotIn("cleared because", self.go(1, self.SEIZED)[1])      # its payout was found, or it was reviewed

    def test_an_event_that_falls_back_to_processing_is_listed(self):
        self.go(0)
        code, text, _ = self.go(1, "processing")
        self.assertEqual(code, 0)
        self.assertIn("STATUS CHANGED in the Rosen event list since the run before: 1", text)
        self.assertIn("event 6162, ethereum to firo: was COMPLETED, is processing now", text)

    def test_the_same_word_with_a_reason_makes_sense(self):
        self.go(0)
        self.assertIn("was COMPLETED, is COMPLETED (with a reason) now", self.go(1, {"status": "COMPLETED", "reason": "x"})[1])

    def test_a_run_that_is_killed_leaves_the_change_for_the_next_one(self):
        self.go(0, alarms=[self.LOST])
        before = self.file.read_bytes()
        with mock.patch.object(run.history, "update", side_effect=SystemExit(3)), self.assertRaises(SystemExit):
            self.go(1, self.SEIZED)
        self.assertEqual(self.file.read_bytes(), before)
        text = self.go(2, self.SEIZED)[1]
        self.assertIn("was COMPLETED, is Seized now", text)
        self.assertIn("cleared because the Rosen list has another status for event 6162", text)

    def test_the_statuses_are_written_after_the_alarm_memory(self):
        real, order = run.write_json, []
        with mock.patch.object(run, "write_json", lambda path, doc, *lay: (order.append(path.name), real(path, doc, *lay))):
            self.go(0)
        self.assertEqual(order[-2:], [self.memory.name, self.file.name])

    def test_a_damaged_one_stays_in_place_when_the_run_is_killed(self):
        self.go(0)
        self.file.write_text("{")
        with mock.patch.object(run.history, "update", side_effect=SystemExit(3)), self.assertRaises(SystemExit):
            self.go(1)
        self.assertEqual((self.file.read_text(), list(self.dir.glob("event-status.damaged*"))), ("{", []))

    def test_no_memory(self):
        code, text, m = self.go(0)
        self.assertEqual((code, list(m)), (0, []))
        self.assertIn("No memory of event statuses found", text)
        self.file.unlink()
        code, text, m = self.go(1, self.SEIZED)
        self.assertEqual((code, list(m)), (3, ["run/event-statuses"]))
        self.assertIn("event-statuses: not compared: no memory of event statuses found", text)
        self.assertEqual(self.go(2, self.SEIZED)[0], 0)

    def test_a_damaged_one_stops_nothing_and_is_kept(self):
        for bad in ("{", "[]", '{"completed": [[1, 2]]}'):
            with self.subTest(bad):
                self.forget()
                self.file.unlink(missing_ok=True)
                self.go(0)
                self.file.write_text(bad)
                code, text, _ = self.go(1, self.SEIZED, alarms=[self.LOST])
                self.assertEqual(code, 2)
                self.assertIn("event-statuses: not compared: the file event-status.json", text)
                self.assertEqual((self.dir / "event-status.damaged-20261224T194000Z.json").read_text(), bad)
                self.assertEqual(E.load_memory(self.file)["own"], {"Seized": [6162]})

    def test_a_memory_of_a_later_list(self):
        self.go(5)
        self.memory.unlink()
        code, text, _ = self.go(1, self.SEIZED)
        self.assertEqual(code, 3)
        self.assertIn("later than the one of this run", text)
        self.assertNotIn("STATUS CHANGED", text)

    def test_one_that_cannot_be_written_stops_nothing(self):
        real = run.write_json
        def write(path, doc, *lay):
            if path == self.file:
                raise PermissionError(13, "no")
            real(path, doc, *lay)
        with mock.patch.object(run, "write_json", write):
            code, text, m = self.go(0)
        self.assertEqual((code, list(m)), (3, ["run/event-statuses"]))
        self.assertIn("not kept for the next run, PermissionError", text)

    def test_a_replay_neither_reads_nor_writes_it(self):
        self.go(0, live=False)
        self.assertFalse(self.file.exists())
        self.go(1)
        before = self.file.read_bytes()
        self.assertNotIn("STATUS CHANGED", self.go(2, self.SEIZED, live=False)[1])
        self.assertEqual(self.file.read_bytes(), before)

    def test_many_changes_stay_a_screen(self):
        change = {"from": "a", "to": "b", "was": "COMPLETED", "now": "Seized", "list_read": "x"}
        found = run.Found(custody=with_alarms(), changed=[change | {"event": i} for i in range(500)])
        lines, _ = run.summary(found, run.Groups([], [], [], [], []), AT, "")
        self.assertIn("  and 488 more; state/event-status.json has the newest 500", lines)

    def test_a_status_the_monitor_does_not_know_is_named(self):
        own = [{"status": "Seized", "known_status": True}, {"status": "Halted", "known_status": False}]
        text = self.end(**self.clean(traffic_doc=traffic(R.stamp(AT - 900)) | {"events_with_own_status": own}))[1]
        self.assertIn("the status Halted, which this monitor does not know", text)
        self.assertNotIn("the status Seized", text)


class Watchers(Case):
    """The watcher step in the run. Its figures raise no alarm, and a fault in them costs nothing else."""

    def run_with(self, doc, at=AT, **more):
        """run.finish with the documents of a clean run and these watchers. -> (exit code, summary, memory)"""
        real = run.Found
        with mock.patch.object(run, "Found", lambda **k: real(**k, watchers=doc)):
            return self.end(**self.clean(), at=at, **more)

    def setUp(self):
        super().setUp()
        self.verdicts = [c["verdict"] for c in status.build(with_alarms(), traffic(R.stamp(AT - 900)), [], AT)["chains"]]

    @staticmethod
    def lost(*chains):
        w = World()
        for c in chains:
            w.repo(c)["regs"]["R5"] = "0e00"
        return watchers_file(w.read(), at=R.stamp(AT))

    def test_the_figures_reach_the_page_and_the_history(self):
        code, text, m = self.run_with(watchers_file(at=R.stamp(AT)))
        self.assertEqual((code, m), (0, {}), text)
        self.assertIn("watchers        27 registered on 9 of 9 chains, a.source, blocks 100 to 100", text)
        page = self.page()
        self.assertEqual((page["bridge"]["watchers"]["registrations"], {c["watchers"]["count"] for c in page["chains"]}), (27, {3}))
        h_ = json.loads(self.status.with_name("history.json").read_text())["watchers"]
        self.assertEqual(h_["chains"]["doge"], [[R.stamp(AT), 3, 3, "108000.003", "2400"]])

    def test_a_chain_not_read_is_no_alarm(self):
        code, text, m = self.run_with(self.lost("doge"))
        self.assertEqual((code, list(m), {e["level"] for e in m.values()}), (3, ["watchers/not-read/doge"], {run.UNREAD}))
        self.assertIn("NOT READ the watchers of doge: the number of watchers in the repo box cannot be read", text)
        self.assertNotIn("ALARM:", text)
        page = self.page()
        self.assertEqual({c["key"]: c["watchers"]["count"] for c in page["chains"] if c["watchers"]["count"] != 3}, {"doge": None})
        self.assertEqual([c["verdict"] for c in page["chains"]], self.verdicts)
        code, text, m = self.run_with(watchers_file(at=R.stamp(AT + 60)), at=AT + 60)
        self.assertEqual((code, m["watchers/not-read/doge"]["state"]), (0, "cleared"))

    def test_watchers_not_read_are_no_open_alarm_on_the_page(self):
        """Not one chain's, not all, and not when the step gave nothing. The summary, the memory and the exit code have them."""
        stopped = World()
        stopped.heights = [100, 300]
        ways = {"read": (watchers_file(at=R.stamp(AT)), ()), "one": (self.lost("doge"), ()), "all": (watchers_file(stopped.read(), at=R.stamp(AT)), ()),
                "no step": (None, [("watchers", "stopped after 6 minutes without an end")]), "old": (watchers_file(at=R.stamp(AT - 2 * 86400)), ())}
        for standing in ([], ["STUCK doge:DOGE: event 5, 1 a to b, in flight"]):
            seen = {}
            for name, (doc, problems) in ways.items():
                self.forget()
                real = run.Found
                with mock.patch.object(run, "Found", lambda **k: real(**k, watchers=doc)):
                    code, text, m = self.end(**self.clean(custody_doc=with_alarms(*standing)), problems=problems)
                lost = [k for k in m if "watchers" in k]
                self.assertEqual((code, len(lost), "?? [" in text), (2 if standing else 0 if name == "read" else 3, name != "read", name != "read"), text)
                page = self.page()
                self.assertEqual((page["bridge"]["alarms_count"], [a["kind"] for a in page["alarms"]]), (len(standing), ["STUCK"] * len(standing)), name)
                if shutil.which("node"):
                    drawn = on_page(page, page["read_to"])
                    seen[name] = [re.findall(r"\d+ open alarms?(?: for \w+)?", x) for x in (drawn["landing"], drawn["chains"]["doge"])]
                    self.assertEqual("Watchers registered Not read" in drawn["chains"]["doge"], name != "read")
            self.assertEqual([x for x in seen.values() if x != seen.get("read")], [])
            if seen:
                self.assertEqual(seen["read"], [["1 open alarm"] * 2, ["1 open alarm for Doge"]] if standing else [["0 open alarms"], []])

    def test_watchers_not_read_are_no_row_of_the_alarm_log(self):
        """Not of one chain, not of all, and not when the step gave nothing. A row of an older file does no harm and does not count as open."""
        log, stopped = self.status.with_name("history.json"), World()
        stopped.heights = [100, 300]
        lost = {"watchers/not-read/doge": (self.lost("doge"), ()), "watchers/not-read/all": (watchers_file(stopped.read(), at=R.stamp(AT)), ()),
                "run/watchers": (None, [("watchers", "stopped after 6 minutes without an end")])}
        of = lambda: [(r["key"], r["state"]) for r in json.loads(log.read_text())["alarms"]["rows"]]
        for standing in ([], ["STUCK doge:DOGE: event 5, 1 a to b, in flight"]):
            self.forget()
            real = run.Found

            def go(doc, problems=(), at=AT):
                with mock.patch.object(run, "Found", lambda **k: real(**k, watchers=doc)):
                    return self.end(**self.clean(custody_doc=with_alarms(*standing)), problems=problems, at=at)
            go(watchers_file(at=R.stamp(AT)))
            want = of()
            self.assertEqual([state for _, state in want], ["open"] * len(standing))
            for key, (doc, problems) in lost.items():
                with self.subTest(key, standing=standing):
                    self.forget()
                    code, text, m = go(doc, problems)
                    self.assertEqual((of(), code, m[key]["state"], "?? [" in text), (want, 2 if standing else 3, "open", True), text)
                    old = json.loads(log.read_text())
                    old["alarms"]["rows"].append({"key": key, "kind": "NOT READ", "about": "x", "chain": None, "asset": None, "level": run.UNREAD, "state": "open", "first_seen": R.stamp(AT),
                                                  "last_seen": R.stamp(AT), "cleared": None, "reviewed": None, "looked_at": True})
                    log.write_text(json.dumps(old))
                    _, text, m = go(doc, problems, AT + 60)
                    self.assertNotIn("run/history-file", m)
                    self.assertEqual((sorted(of()), json.loads(log.read_text())["alarms"]["read_to"]), (sorted([*want, (key, "not followed")]), R.stamp(AT + 60)))

    def test_what_was_not_read_is_never_reviewed(self):
        for key in ("watchers/not-read/doge", "watchers/not-read/all", "run/watchers"):
            self.assertEqual(run.no_review(key), "this is something that was not read or not checked, not an alarm")

    def test_an_old_file_counts_as_not_read(self):
        code, text, m = self.run_with(watchers_file(at=R.stamp(AT - 2 * 86400)))
        self.assertEqual((code, list(m)), (3, ["run/watchers"]), text)
        self.assertIn("counts as not read", m["run/watchers"]["text"])
        self.assertEqual({c["watchers"]["count"] for c in self.page()["chains"]}, {None})

    def test_nine_chains_with_one_reason_are_one_line(self):
        w = World()
        w.heights = [100, 300]
        code, text, m = self.run_with(watchers_file(w.read(), at=R.stamp(AT)))
        self.assertEqual((code, list(m), text.count("NOT READ the watchers")), (3, ["watchers/not-read/all"], 1))

    def test_another_release_is_said_once_and_raises_nothing(self):
        code, text, m = self.run_with(watchers_file(at=R.stamp(AT), latest="7.3.0"))
        self.assertEqual((code, m), (0, {}))
        self.assertEqual(text.count("Rosen published contract release 7.3.0; the watcher figures are read with the ids of 7.2.0 and may be out of date."), 1)

    def test_a_fault_in_the_watchers_costs_only_the_watchers(self):
        real = status.watchers_of
        with mock.patch.object(status, "watchers_of", lambda chain, doc, *more: real(chain, doc, *more) | ({"count": 99} if doc else {})):
            code, text, m = self.run_with(watchers_file(at=R.stamp(AT)))
        self.assertEqual(code, 3)
        self.assertIn("run/watchers", m)
        page = self.page()
        self.assertEqual(({c["watchers"]["count"] for c in page["chains"]}, page["bridge"]["watchers"]["registrations"]), ({None}, None))
        self.assertTrue(page["bridge"]["custody_value"]["usd"])
        self.assertEqual([c["verdict"] for c in page["chains"]], self.verdicts)


class History(Case):
    STUCK = Memory.STUCK

    def setUp(self):
        super().setUp()
        self.history = self.status.with_name("history.json")

    def test_a_run_writes_it_beside_the_status_file(self):
        code, _, m = self.end(**self.clean(custody_doc=with_alarms(self.STUCK)))
        doc = json.loads(self.history.read_text())
        self.assertEqual((code, doc["read_to"], [r["key"] for r in doc["alarms"]["rows"]]), (2, R.stamp(AT), list(m)))
        self.assertEqual((doc["traffic"]["transfers_counted"], len(doc["reserves"]["runs"]), doc["traffic"]["missed"]), (1, 1, None))
        self.assertNotIn("not_read", {c["runs"][-1][1] for c in doc["reserves"]["coins"]})
        # what was not read is marked, and what was there stays
        self.end(None, None, None, None, at=AT + 60, problems=[("all", "x")])
        after = json.loads(self.history.read_text())
        self.assertEqual((after["traffic"]["missed"], after["traffic"]["rows"]), (R.stamp(AT + 60), doc["traffic"]["rows"]))
        self.assertEqual({c["runs"][-1][1] for c in after["reserves"]["coins"]}, {"not_read"})

    def test_a_damaged_one_is_left_alone(self):
        self.history.write_text("{")
        code, text, m = self.end(**self.clean(custody_doc=with_alarms(self.STUCK)))
        self.assertEqual((code, self.history.read_text()), (2, "{"))
        self.assertIn("?? [run] history-file: history.json was not brought up to date, ValueError", text)
        self.assertEqual({e["kind"] for e in m.values()}, {"STUCK", "NOT CHECKED"})
        self.assertEqual([a["kind"] for a in self.page()["alarms"]], ["STUCK", "NOT CHECKED"])
        self.assertEqual(self.end(**self.clean(), at=AT + 60)[0], 3)

    def test_an_older_run_does_not_touch_it(self):
        self.end(**self.clean(), at=AT + 300)
        before = self.history.read_bytes()
        self.end(**self.clean(custody_doc=with_alarms(self.STUCK)))
        self.assertEqual(self.history.read_bytes(), before)


class Summary(Case):
    def test_transfers_not_paid_yet(self):
        rows = [trigger(1), trigger(2, spent=False), trigger(3, spent=False, made=AT - 7200), trigger(4, spent=False, made=AT - 3600)]
        text = self.end(**self.clean(scan_doc=scan(rows)))[1]
        self.assertIn("Taken in and not yet paid: 3 triggers unspent", text)
        self.assertIn(f"the bridge last paid: {T.when(AT - 49999)} UTC, 13.9 hours before this run", text)
        self.assertIn(f"2 of the 3 were made after that, the first {T.when(AT - 7197)} UTC", text)
        self.assertIn("event 6001  cardano to ergo, amount not read: trigger of", text)
        self.assertIn("open 2.0 hours", text)
        lines = [x for x in text.splitlines() if x.startswith("    event ")]
        self.assertEqual([x.split()[1] for x in lines], ["6001", "6002", "6003"])
        never = self.end(**self.clean(scan_doc=scan([trigger(2, spent=False)])), at=AT + 60)[1]
        self.assertIn("never, by this table", never)

    def test_a_payout_that_waits_for_its_reward(self):
        t = trigger(2, to="binance", spent=False)
        r = {"chain": "binance", "txid": "0x" + h(9), "time": AT - 5, "class": "matched", "event": t["event"], "named": []}
        self.assertIn("found a payout, the reward transaction is still to come", self.end(**self.clean(scan_doc=scan([trigger(1), t], [r])))[1])

    def test_only_a_reward_is_a_payment(self):
        a, b = trigger(1), trigger(2)
        b["spent"] |= {"kind": "fraud", "time": AT - 10}
        found = run.Found(scan=scan([a, b]))
        self.assertEqual(run.unpaid(found)[1], a["spent"]["time"])

    def test_coins(self):
        text = self.end(**self.clean(custody_doc=with_alarms(change=unread("doge"))))[1]
        self.assertIn("not read: doge:DOGE", text)
        self.assertIn("1 short if unpaid deposits are owed: firo:FIRO", text)
        self.assertIn('worst state "short"', text)

    def test_the_words_of_the_coin_lines(self):
        """The machine values stay in the file. A reader sees the words of an account that agrees."""
        doc = custody()
        coins = [a for c in doc["chains"].values() for a in c["native_assets"]]
        ada = next(a for a in coins if a["key"] == "cardano:ADA")
        ada["status"] = R.SHORT_EXPLAINED
        b = doc["bridge"]
        b.update(assets_total=9, assets_covered=5, assets_nothing_bridged=1, assets_in_flight=2, assets_within_dust=3, assets_short=0, assets_unresolved=0,
                 assets_not_read=0, assets_short_explained=1)
        rest = '5 balanced, 1 nothing bridged, 2 balanced with transfers in flight; 3 of these "balanced, tx fees"'
        for verdict, small, words in (("short_explained", 3, "balanced, tx fees"), ("covered", 3, "balanced, tx fees"), ("covered", 0, "balanced"),
                                      ("in_flight", 3, "balanced, transfers in flight"), ("not_read", 3, "not read")):
            b.update(verdict=verdict, assets_within_dust=small)
            self.assertEqual(run.coin_lines(doc), [f'Coins: 9, worst state "{words}". ' + rest.replace("3 of", f"{small} of"), '  1 other "balanced, tx fees": cardano:ADA'])

    def test_every_open_alarm_has_its_key(self):
        """New and standing ones are never cut. The other groups are."""
        many = [f"STUCK cardano:ADA: event {n}, 1 a to b, in flight {'x' * 900}" for n in range(300)]
        for n, word in enumerate(("new", "standing")):
            text = self.end(**self.clean(custody_doc=with_alarms(*many)), at=AT + 60 * n)[1]
            self.assertIn(f"{300} {word}", text)
            self.assertEqual({x.split("/")[-1] for x in text.splitlines() if x.startswith("       key: reserves/stuck/")}, {str(n) for n in range(300)})
            self.assertLess(max(map(len, text.splitlines())), 300)
        text = self.end(**self.clean(), at=AT + 200)[1]
        self.assertLess(len(text.splitlines()), 50)
        self.assertIn(f"and {300 - run.SHOW} more", text)
        self.assertEqual(run.brief("tx " + "ab" * 32 + " 0x" + "cd" * 32), "tx abababab.. 0xcdcdcdcd..")

    def test_a_fall_that_is_told_once_is_not_called_made_good(self):
        self.end(**self.clean(custody_doc=with_alarms("ROSE, THEN FELL cardano:ADA: baseline 1, 9 in the run read x, now 5: down 4 since that run")))
        self.assertIn("nothing says the fall is made good", self.end(**self.clean(), at=AT + 60)[1])


class Live(Case):
    """run.main() with small programs in place of the checks. They copy a file to where the check would write it."""

    def setUp(self):
        super().setUp()
        self.made = self.dir / "made"
        for d in ("state", "dashboard", ".cache", "reference", "made"):
            (self.dir / d).mkdir()
        shutil.copy(ROOT / R.TOKEN_MAP, self.dir / R.TOKEN_MAP)
        self.at = int(time.time())
        now = R.stamp(self.at + 5)
        c = with_alarms()
        c["generated"], c["bridge"]["exit_code"], c["bridge"]["read_from"], c["bridge"]["read_to"] = now, 0, R.stamp(self.at - 9), R.stamp(self.at)
        self.docs = {"custody": c, "payouts": payouts(at=self.at), "traffic": traffic(R.stamp(self.at - 60)) | {"generated_at": now}, "reserves": {},
                     "watchers": watchers_file(at=now),
                     "late": {"read_from": R.stamp(self.at), "read_to": now, "events_read": {"read_from": R.stamp(self.at - 70), "read_to": R.stamp(self.at - 60)}, "events": [], "deposits": {}}}
        self.scan = scan([trigger(1, made=self.at - 90000)], at=self.at)
        self.docs["list"] = {"read_from": R.stamp(self.at - 70), "read_to": R.stamp(self.at - 60), "items": [api_event(trigger(1), 6000)]}
        self.codes = {}
        self.instead = {}
        state = self.dir / "state"
        patch = mock.patch.multiple(run, ROOT=self.dir, STATE=state, CUSTODY=state / "custody-by-chain.json", TRAFFIC=state / "traffic-by-chain.json", WATCHERS=state / "watchers.json",
                                    MEMORY=self.memory, STATUS=self.dir / "dashboard/status.json", REPORTS=self.dir / ".cache/run", LOCK_FILE=self.dir / ".cache/run.lock", EVENTS=self.dir / ".cache/events/all.json",
                                    steps=self.steps)
        patch.start()
        self.addCleanup(patch.stop)
        clock = mock.patch.object(run, "now", lambda: self.at)      # else a test fails when a second, or five, pass before a step begins
        clock.start()
        self.addCleanup(clock.stop)
        reviewed = mock.patch.object(T, "REVIEWED", self.dir / "none.json")
        reviewed.start()
        self.addCleanup(reviewed.stop)
        self.status = self.dir / "dashboard/status.json"

    REAL = staticmethod(run.steps)

    def steps(self, folder, node=None):
        for k, v in self.docs.items():
            (self.made / k).write_text(json.dumps(v))
        (self.made / "scan").write_bytes(gzip.compress(json.dumps(self.scan).encode()))
        to = {"payouts": [("payouts", "state/payout-replay-new.json")], "reserves": [("reserves", "state/reserves-new.json"), ("custody", "state/custody-by-chain.json")],
              "traffic": [("traffic", "state/traffic-by-chain.json")], "watchers": [("watchers", "state/watchers.json")], "triggers": [("scan", f"{folder}/triggers/inputs.json.gz")], "events": [("list", ".cache/events/all.json")],
              "late": [("late", f"{folder}/late.json")]}
        out = []
        for s in self.REAL(folder, node):
            lines = ["import os, shutil, sys", f"open({str(self.dir / 'order')!r}, 'a').write({s.name + ' '!r})"]
            for a, b in to[s.name]:
                lines += [f"os.makedirs(os.path.dirname({b!r}), exist_ok=True)", f"shutil.copy('made/{a}', {b!r})"]
            lines += [f"print('NOT READ: words of {s.name}')", f"sys.exit({self.codes.get(s.name, 0)})"]
            out.append(run.dataclasses.replace(s, argv=("-c", self.instead.get(s.name, "\n".join(lines)))))
        return tuple(out)

    def go(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = run.main(list(args))
        return code, out.getvalue()

    def test_a_clean_run(self):
        code, text = self.go()
        self.assertEqual(code, 0, text)
        self.assertEqual((self.dir / "order").read_text().split(), ["events", "payouts", "triggers", "reserves", "watchers", "traffic", "late"])
        self.assertIn("reserves: exit 0 after", text)
        self.assertIn("\nTransfer history: 0 kept in state/transfers.jsonl, 0 new, 0 updated\n", text)       # tests/test_transfer_history.py has the rest
        self.assertEqual(self.page()["bridge"]["transfers_completed"], 5)
        folder, = (self.dir / ".cache/run").iterdir()
        self.assertEqual((folder / "summary.txt").read_text(), text)
        self.assertIn("words of payouts", (folder / "payouts.txt").read_text())

    def test_old_run_files(self):
        """A live run removes them, a second look at the plan has nothing left, and the run after it still works."""
        t = self.at - 200 * 86400
        stamp = run.compact(t)
        old = [self.dir / x for x in (f".cache/run/{stamp}/summary.txt", f".cache/ws3/runs/{stamp}/events.json.gz", f"state/payout-replay-{stamp}.json")]
        for p in old:
            p.parent.mkdir(parents=True, exist_ok=True)
        old[0].write_text("x")
        old[1].write_text("x")
        old[2].write_text(json.dumps(payouts(at=t)))
        name = run.compact(self.at)
        (self.dir / f".cache/ws3/runs/{name}").mkdir()
        (self.dir / f".cache/run/{run.compact(self.at - 3600)}").mkdir()
        (self.dir / f"state/payout-replay-{name}.json").write_text(json.dumps(payouts(at=self.at)))
        there = lambda: [p.exists() for p in old]
        code, text = self.command("--plan")
        self.assertEqual((code, there()), (0, [True] * 3), text)
        self.assertIn("This is a plan: nothing was removed\nTo remove: 3, ", text)
        self.scan["table"]["meta"]["scanned_to_time"] = self.at - 3 * 86400
        self.memory.write_text(json.dumps({"alarms": {}, "last_run": R.stamp(self.at - 60)}))
        code, text = self.go()
        self.assertIn("Old run files: none removed. The newest block of Ergo that was read does not confirm the clock", text)
        self.assertEqual(there(), [True] * 3)
        self.scan["table"]["meta"]["scanned_to_time"] = self.at - 300
        (self.dir / "state/payout-replay-new.json").unlink()
        (self.dir / "state/reserves-new.json").unlink()
        self.docs["custody"]["generated"] = self.docs["traffic"]["generated_at"] = R.stamp(self.at + 60)
        code, text = self.go_later()
        self.assertEqual((code, there()), (0, [False] * 3), text)
        line = next(x for x in text.splitlines() if x.startswith("Old run files: "))
        self.assertIn("Old run files: 3 removed (1 report folder, 1 folder of saved replies, 1 payout file), ", line)
        self.assertIn("can no longer be replayed. List: .cache/run/", line)
        self.assertIn("To remove: 0", self.command("--plan")[1])

    def kept(self):
        """The files in the folder of the kept readings, and the names on the list."""
        folder = self.dir / "dashboard/readings"
        return {p.name for p in folder.iterdir()} if folder.exists() else None, [x["file"] for x in json.loads((folder / "index.json").read_text())["readings"]] if folder.exists() else None

    def test_a_live_run_keeps_its_reading_for_the_page(self):
        code, text = self.go()
        name = f"{run.compact(self.at)}.json"       # the time of the reading, not that of the end of the run
        self.assertEqual((code, self.kept()), (0, ({name, "index.json"}, [name])), text)
        self.assertEqual((self.dir / "dashboard/readings" / name).read_bytes(), self.status.read_bytes())
        entry, = json.loads((self.dir / "dashboard/readings/index.json").read_text())["readings"]
        page = self.page()
        self.assertEqual((entry["time"], entry["alarms"], entry["verdict"]), (page["read_to"], page["bridge"]["alarms_count"], run.readings.stamp_word(page)))
        self.assertNotIn("Kept readings", text)

    def test_a_plan_a_review_and_a_run_that_is_no_reading_keep_none(self):
        self.command("--plan")
        self.command("--review", "k", "--reason", "x")
        self.assertIsNone(self.kept()[0])
        self.instead["reserves"] = "import sys; sys.exit(1)"
        code, text = self.go()
        self.assertEqual((code, self.page()["read_to"]), (3, None), text)
        self.assertIn("Kept readings of the page: this run has no time of a reading", text)
        self.assertIsNone(self.kept()[0])

    def test_a_reading_that_cannot_be_kept_does_not_change_the_result(self):
        (self.dir / "dashboard/readings").write_text("a file in the way")
        code, text = self.go()
        self.assertEqual(code, 0, text)
        self.assertIn("Kept readings of the page: this one was not kept", text)
        self.assertNotIn(str(self.dir), text)

    def test_seven_days_of_readings_stay_also_with_the_shorter_time_for_run_files(self):
        with mock.patch.object(run.retention, "KEEP_ALL_DAYS", run.retention.KEEP_ALL_DAYS):
            self.scan["table"]["meta"]["scanned_to_time"] = self.at - 300
            self.go()
            folder, page = self.dir / "dashboard/readings", self.page()
            noon = lambda days: (self.at // 86400 - days) * 86400 + 43200
            put = lambda t: (folder / f"{run.compact(t)}.json").write_text(json.dumps(page | {"read_to": R.stamp(t)}))
            young, old = [noon(n) + x for n in (2, 5) for x in (0, 60)], [noon(9) + x for x in (0, 60)]
            for t in young + old:
                put(t)
            code, text = self.command("--plan", "--keep-all-days", "1")
            self.assertIn("Kept readings of the page: 1 file to remove, ", text)
            self.assertIn(f"  dashboard/readings/{run.compact(old[0])}.json  ", text)
            self.assertEqual(len(self.kept()[0]), 8)
            (self.dir / "state/payout-replay-new.json").unlink()
            (self.dir / "state/reserves-new.json").unlink()
            code, text = self.go_later("--keep-all-days", "1")
            self.assertEqual(run.retention.KEEP_ALL_DAYS, 1)
            self.assertIn("Kept readings of the page: 1 removed, ", text)
            files, names = self.kept()
            self.assertEqual({f"{run.compact(t)}.json" for t in young + old[1:]} - files, set())
            self.assertNotIn(f"{run.compact(old[0])}.json", files)
            self.assertEqual(files, {*names, "index.json"})

    def two_of_one_day(self):
        """Two payout files of one day, two days old, and the newest one. -> the first two"""
        noon = (int(self.at) // 86400 - 2) * 86400 + 43200
        old = [self.dir / f"state/payout-replay-{run.compact(t)}.json" for t in (noon, noon + 3600)]
        for p, t in zip(old, (noon, noon + 3600)):
            p.write_text(json.dumps(payouts(at=t)))
        return old

    def test_a_shorter_time_for_all_run_files(self):
        """--keep-all-days 1: of a day that is over only the last run stays. Without the option it is seven days, as before."""
        with mock.patch.object(run.retention, "KEEP_ALL_DAYS", run.retention.KEEP_ALL_DAYS):
            self.assertEqual(run.retention.KEEP_ALL_DAYS, 7)
            first, last = self.two_of_one_day()
            newest = self.dir / f"state/payout-replay-{run.compact(self.at)}.json"
            newest.write_text(json.dumps(payouts(at=self.at)))
            self.assertIn("To remove: 0", self.command("--plan")[1])
            code, text = self.command("--plan", "--keep-all-days", "1")
            self.assertEqual(code, 0, text)
            self.assertIn("To remove: 1, ", text)
            self.assertIn(f"  state/{first.name}  ", text)
            run.retention.KEEP_ALL_DAYS = 7
            newest.unlink()
            self.scan["table"]["meta"]["scanned_to_time"] = self.at - 300
            code, text = self.go("--keep-all-days", "1")
            self.assertEqual((code, first.exists(), last.exists()), (0, False, True), text)

    def test_the_shorter_time_does_not_touch_what_a_check_compares_with(self):
        """The older file of the day has a payout that no newer file has: the trigger check still takes it from there."""
        with mock.patch.object(run.retention, "KEEP_ALL_DAYS", run.retention.KEEP_ALL_DAYS):
            first, last = self.two_of_one_day()
            first.write_text(json.dumps(payouts(at=self.at - 2 * 86400, rows=[h(77)])))
            self.scan["table"]["meta"]["scanned_to_time"] = self.at - 300
            code, text = self.go("--keep-all-days", "1")
            self.assertEqual((code, first.exists(), last.exists()), (0, True, True), text)

    def test_the_time_for_all_run_files_is_a_whole_number_of_days(self):
        with mock.patch.object(run.retention, "KEEP_ALL_DAYS", run.retention.KEEP_ALL_DAYS):
            for args in (["0"], ["-1"], ["1.5"], ["x"], [""], ["1", "--replay", "--out", "o", "--payouts", "p"], ["1", "--review", "k", "--reason", "x"]):
                self.assertEqual(self.command("--keep-all-days", *args), (2, ""), args)
            self.assertEqual(run.retention.KEEP_ALL_DAYS, 7)

    def test_no_old_run_file_goes_without_the_memory_or_the_list(self):
        with mock.patch.object(run.retention, "clean_up", side_effect=AssertionError("called")):
            (self.dir / "none.json").write_text("{")
            self.assertIn("Old run files: none removed, because the list of reviewed alarms cannot be used", self.go()[1])
            (self.dir / "none.json").unlink()
            for p in (self.dir / "state").iterdir():
                p.unlink()
            self.docs["custody"]["generated"] = self.docs["traffic"]["generated_at"] = R.stamp(self.at + 60)
            real = run.write_json

            def write(path, doc, *lay):
                if path == self.memory:
                    raise PermissionError(13, "no")
                real(path, doc, *lay)
            with mock.patch.object(run, "write_json", write):
                self.assertIn("Old run files: none removed, because the alarm memory was not written", self.go_later()[1])

    def command(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), mock.patch.object(run.subprocess, "Popen", side_effect=AssertionError("a program")), \
                mock.patch("socket.socket", side_effect=AssertionError("a request")), mock.patch.object(ergo_scan, "LOCK_FILE", self.dir / ".cache/table.lock"):
            try:
                code = run.main(list(args))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def alarmed(self):
        """A live run with an alarm of each check. -> {source: key}"""
        spend = payout_alarm("UNMATCHED SPEND", event=None)
        self.docs["payouts"] = payouts([payout_alarm(), payout_alarm("NO PAYOUT FOUND", None, 6162), spend], at=self.at)
        self.docs["custody"]["alarms"], self.docs["custody"]["bridge"]["exit_code"] = [Memory.STUCK], 2
        self.docs["custody"]["generated"] = R.stamp(self.at)
        self.scan = scan([trigger(1, made=self.at - 90000)], [paid_event(50) | {"time": self.at - 5000}], at=self.at)
        self.codes = {"payouts": 2, "reserves": 2, "triggers": 2}
        self.keys = [f"payouts/duplicate-payout/firo/{h(77)}/6148", "payouts/no-payout-found/firo/6162", f"payouts/unmatched-spend/firo/{h(77)}", "reserves/stuck/cardano:ADA/7"]
        code, text = self.go()
        self.assertEqual(code, 2, text)
        os.rename(self.dir / "state/payout-replay-new.json", self.dir / f"state/payout-replay-{run.compact(self.at - 60)}.json")
        m = json.loads(self.memory.read_text())["alarms"]
        self.keys.append(next(k for k in m if k.startswith("payout-with-no-trigger/")))
        self.assertLessEqual(set(self.keys), set(m))
        for k in self.keys:
            self.assertIn(f"       key: {k}", text)
        return text

    def test_review_of_an_alarm_of_each_check(self):
        self.alarmed()
        listed = self.dir / "none.json"
        before = {p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}
        for n, k in enumerate(self.keys):
            code, text = self.command("--review", k, "--reason", f" made up\nreason {n} ")
            self.assertEqual(code, 0, text)
            self.assertIn(f"  key: {k}\n  reviewed ", text)
            self.assertIn(f": made up reason {n}\nThe next run lists it under REVIEWED\nexit 0", text)
            self.assertEqual(self.command("--review", k, "--reason", "again")[1].splitlines()[0][:59], "NOT WRITTEN: this alarm is on the list already, reviewed 20")
        self.assertEqual([x["key"] for x in json.loads(listed.read_text())["reviewed"]], self.keys)
        self.assertEqual({p: p.read_bytes() for p in before}, before)      # nothing else changed
        for p in (self.dir / "state").iterdir():
            p.unlink()
        self.docs["custody"]["generated"] = self.docs["traffic"]["generated_at"] = R.stamp(self.at + 60)
        code, text = self.go_later()
        self.assertEqual(code, 0, text)
        self.assertIn("0 new, 0 standing, 0 cleared, 5 reviewed", text)
        day = time.strftime("%Y-%m-%d", time.gmtime())
        for x in (f"  = [payouts] DUPLICATE PAYOUT firo {h(77)[:8]}.. 6148, reviewed {day}: made up reason 0", f"  = [reserves] STUCK cardano:ADA 7, reviewed {day}: made up reason 3"):
            self.assertIn(x, text)
        # the same thing about another transaction is new
        for p in (self.dir / "state").iterdir():
            p.unlink()
        self.docs["payouts"]["chains"]["firo"]["alarms"][0] = payout_alarm(txid=h(79))
        with mock.patch.object(run, "now", lambda: self.at + 4):
            code, text = self.go()
        self.assertEqual(code, 2)
        self.assertIn("1 new, 0 standing", text)

    def test_what_review_refuses(self):
        self.alarmed()
        listed = self.dir / "none.json"
        k = self.keys[0]
        for key, why in ((k + "0", "no saved run raises an alarm with the key"), ("", "no saved run raises"), ("reserves/stuck/cardano:ADA/8", "no saved run raises"),
                         ("run/traffic", "not read or not checked, not an alarm"), ("triggers/list-not-usable/1", "cannot be reviewed")):
            code, text = self.command("--review", key, "--reason", "x")
            self.assertEqual((code, why in text, listed.exists()), (2, True, False), text)
        doc = json.loads(self.memory.read_text())
        doc["alarms"][k] |= {"state": "cleared", "cleared_at": "2031-01-01T00:00:00Z"}
        self.memory.write_text(json.dumps(doc))
        self.assertIn("NOT WRITTEN: this alarm cleared at 2031-01-01T00:00:00Z", self.command("--review", k, "--reason", "x")[1])
        # the memory alone is not enough: a file of a saved run must raise it
        for p in (self.dir / "state").glob("payout-replay-*"):
            p.unlink()
        self.assertIn("no saved run raises", self.command("--review", self.keys[2], "--reason", "x")[1])
        self.memory.write_text("{")
        self.assertIn("NOT WRITTEN: the alarm memory cannot be read", self.command("--review", self.keys[2], "--reason", "x")[1])
        self.assertFalse(listed.exists())
        for args in (["--review", k], ["--reason", "x"], ["--review", k, "--reason", " "], ["--review", k, "--reason", "x", "--plan"], ["--review", k, "--reason", "x", "--replay"],
                     ["--review", k, "--reason", "x", "--payouts", "p"], ["--review", k, "--reason", "x", "--out", "o"], ["--plan", "--replay"]):
            self.assertEqual(self.command(*args), (2, ""), args)

    def test_review_of_an_alarm_that_only_an_older_payout_file_raises(self):
        """The long payout checks go back further than the regular run, so the memory does not have what they found."""
        t = self.at - 86400
        old = payout_alarm("UNMATCHED SPEND", event=None, when="2026-10-27 06:10:31")
        write = lambda t, doc: (self.dir / f"state/payout-replay-{run.compact(t)}.json").write_text(json.dumps(doc))
        write(t, payouts([old], at=t, days=700))
        write(t + 60, payouts(at=t + 60))
        key = f"payouts/unmatched-spend/firo/{h(77)}"
        write(t + 120, payouts(at=t + 120, rows=[h(77)], days=700))       # a later file read that transaction and has no alarm
        self.assertIn("a later saved run looked at the same thing", self.command("--review", key, "--reason", "x")[1])
        (self.dir / f"state/payout-replay-{run.compact(t + 120)}.json").unlink()
        code, text = self.command("--review", key, "--reason", "x")
        self.assertEqual(code, 0, text)

    def test_review_from_a_saved_run(self):
        p = self.dir / "p.json"
        p.write_text(json.dumps(payouts([payout_alarm()])))
        code, text = self.command("--replay", "--payouts", str(p), "--review", f"payouts/duplicate-payout/firo/{h(77)}/6148", "--reason", "x")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.command("--replay", "--payouts", str(p), "--review", "x", "--reason", "x")[0], 2)
        self.assertEqual(self.command("--replay", "--payouts", str(p) + "no", "--review", "x", "--reason", "x")[0], 3)

    def test_review_leaves_the_other_entries_as_they_are(self):
        self.alarmed()
        real = (ROOT / "state/trigger-reviewed.json").read_bytes() if (ROOT / "state/trigger-reviewed.json").exists() else b'{\n "reviewed": []\n}\n'
        listed = self.dir / "none.json"
        listed.write_bytes(real)
        self.assertEqual(self.command("--review", self.keys[3], "--reason", "x")[0], 0)
        got, tail = listed.read_bytes(), b"\n ]\n}\n"
        if real.endswith(tail):
            self.assertTrue(got.startswith(real.removesuffix(tail) + b",\n"))
        self.assertEqual(json.loads(got)["reviewed"][:-1], json.loads(real)["reviewed"])

    def test_review_says_when_the_key_does_not_hold_the_amount(self):
        doc = fell(-500, accepted=R.stamp(self.at))(custody())
        doc["generated"] = R.stamp(self.at)
        (self.dir / "state/custody-by-chain.json").write_text(json.dumps(doc))
        code, text = self.command("--review", f"reserves/balance-fell/cardano:ADA/{R.stamp(self.at)}", "--reason", "x")
        self.assertEqual(code, 0, text)
        self.assertIn("  It counts up to the size of now, 0.0005 ADA. If that grows by more than dust, the alarm is open again\nThe next run", text)

    def test_a_fall_is_reviewed_again_at_a_larger_size(self):
        """Its entry keeps the old size, date and reason. Nothing else on the list changes, and nothing else can be replaced."""
        real, tail = (ROOT / "state/trigger-reviewed.json").read_bytes(), b"\n ]\n}\n"
        listed, key = self.dir / "none.json", f"reserves/balance-fell/cardano:ADA/{R.stamp(self.at)}"
        listed.write_bytes(real)

        def review(raw, reason, day, **more):
            doc = fell(-raw, accepted=R.stamp(self.at), **more)(custody())
            doc["generated"] = R.stamp(self.at)
            (self.dir / "state/custody-by-chain.json").write_text(json.dumps(doc))
            with mock.patch.object(T, "now", lambda: R.seconds(day + "T12:00:00Z")):
                return self.command("--review", key, "--reason", reason)
        self.assertEqual(review(1100, "dust", "2026-12-25")[0], 0)
        first = listed.read_bytes()
        self.assertTrue(real.endswith(tail) and first.startswith(real.removesuffix(tail) + b",\n"))
        for raw in (1100, 1110, 3):
            self.assertEqual(review(raw, "again", "2026-12-26"), (2, "NOT WRITTEN: this alarm is on the list already, reviewed 2026-12-25\nexit 2\n"))
        self.assertIn("NOT WRITTEN: the run does not know how large this alarm is", review(9999, "again", "2026-12-26", status="not read")[1])
        self.assertEqual(listed.read_bytes(), first)
        code, text = review(500 * 10 ** 6, "a payout", "2026-12-27")
        self.assertEqual(code, 0, text)
        self.assertIn("  It counts up to the size of now, 500 ADA. If that grows by more than dust, the alarm is open again\n"
                      "  It takes the place of the review of 2026-12-25 at 0.0011 ADA, which is kept in the entry\n", text)
        review(900 * 10 ** 6, "another", "2026-12-28")
        self.assertTrue(listed.read_bytes().startswith(real.removesuffix(tail) + b",\n"))
        rows = json.loads(listed.read_text())["reviewed"]
        self.assertEqual(rows[:-1], json.loads(real)["reviewed"])
        self.assertEqual({k: v for k, v in rows[-1].items() if k != "alarm"}, {
            "key": key, "reviewed": "2026-12-28", "reason": "another", "figure": 900 * 10 ** 6, "decimals": 6, "earlier": [
                {"reviewed": "2026-12-25", "reason": "dust", "figure": 1100, "decimals": 6}, {"reviewed": "2026-12-27", "reason": "a payout", "figure": 500 * 10 ** 6, "decimals": 6}]})
        self.assertIn("down 900000000 ", rows[-1]["alarm"])
        # an entry without a size does not count, and it is not replaced
        for k in ("figure", "decimals"):
            del rows[-1][k]
        listed.write_text(json.dumps({"reviewed": rows}))
        self.assertIn("NOT WRITTEN: the entry on the list does not say how large the alarm was, so it does not count: remove it by hand first", review(5, "x", "2026-12-29")[1])

    def test_review_refuses_what_was_not_checked(self):
        costs = "reserves/running-costs-not-measured/cardano:ADA"
        doc = with_alarms("RUNNING COSTS NOT MEASURED cardano:ADA: the trigger table is behind", "NOT READ cardano:ADA: x", "PREVIOUS RUN NOT READ: x", "EARLIER RUN NOT USED state/r: x")
        doc["generated"] = R.stamp(self.at)
        (self.dir / "state/custody-by-chain.json").write_text(json.dumps(doc))
        saved = self.dir / "p.json"
        saved.write_text(json.dumps(payouts([payout_alarm("NOT CHECKED")])))
        keys = [a.key for a in run.reserve_alarms(doc) + run.payout_alarms(json.loads(saved.read_text()))]
        self.assertEqual((len(keys), costs in keys), (5, True))
        for key in keys + ["reserves/not-read/the-whole-check", "reserves/size-not-known/x", "triggers/could-not-read"]:
            for more in ([], ["--replay", "--payouts", str(saved)]):
                self.assertEqual(self.command(*more, "--review", key, "--reason", "x"), (2, "NOT WRITTEN: this is something that was not read or not checked, not an alarm\nexit 2\n"))
        self.assertFalse((self.dir / "none.json").exists())

    def test_a_step_that_breaks_off(self):
        for name in ("events", "payouts", "triggers", "reserves", "watchers", "traffic"):
            for broken in ("raise SystemExit(1)", "import os; os.kill(os.getpid(), 9)", "print('nothing written')"):
                if name == "events" and broken.startswith("print"):
                    continue
                with self.subTest(name, how=broken):
                    for p in (*(self.dir / "state").iterdir(), self.dir / "order", self.memory):
                        p.unlink(missing_ok=True)
                    shutil.rmtree(self.dir / ".cache/run", ignore_errors=True)
                    self.instead = {name: broken}
                    code, text = self.go()
                    self.assertEqual(code, 3, text)
                    self.assertIn(f"?? [run] {name}: ", text)
                    self.assertEqual(len((self.dir / "order").read_text().split()), 6)      # the others ran
                    self.page()

    def test_the_memory_of_statuses(self):
        file = self.dir / "event-status.json"
        self.go()
        self.assertEqual(E.load_memory(file)["completed"], [[6000, 6000]])
        self.docs["list"]["items"][0]["status"] = Statuses.SEIZED
        self.docs["custody"]["generated"] = self.docs["traffic"]["generated_at"] = R.stamp(self.at + 60)
        for p in (self.dir / "state").iterdir():
            p.unlink()
        code, text = self.go_later()
        self.assertEqual(code, 0, text)
        self.assertIn("event 6000, cardano to ergo: was COMPLETED, is Seized now", text)
        # a list of long ago, or none, is not compared
        for p in (self.dir / "state").iterdir():
            p.unlink()
        self.docs["list"]["read_to"] = R.stamp(self.at - 86400)
        before = file.read_bytes()
        with mock.patch.object(run, "now", lambda: self.at + 4):
            code, text = self.go()
        self.assertEqual((code, file.read_bytes()), (3, before), text)
        self.assertIn("event-statuses: not compared with the run before, the Rosen event list of this run cannot be used", text)

    def test_the_progress_of_a_fresh_copy_is_in_the_summary(self):
        self.instead = {"traffic": "print('nothing written'); print('NOT READ IN FULL: reward transactions read: 197 of 6076; x'); raise SystemExit(1)"}
        code, text = self.go()
        self.assertEqual(code, 3)
        self.assertIn("traffic: it ended with exit 1 and gave no result: NOT READ IN FULL: reward transactions read: 197 of 6076", text)

    def test_old_files_are_not_taken_for_this_run(self):
        self.go()
        shutil.rmtree(self.dir / ".cache/run")
        old = R.stamp(self.at - 600)
        self.docs["custody"]["generated"] = self.docs["traffic"]["generated_at"] = old
        code, text = self.go()      # the payout and reserve files are there from the first run, so nothing is new
        self.assertEqual(code, 3)
        for words in ("payouts: its output cannot be used", "reserves: its output cannot be used, ValueError: it did not write", "traffic: its output cannot be used"):
            self.assertIn(words, text)
        self.assertEqual({c["verdict"] for c in self.page()["chains"]}, {"not_read"})

    def test_which_file_is_new(self):
        (self.dir / "a-1").write_text("")
        before = set(self.dir.glob("a-*"))
        with self.assertRaisesRegex(ValueError, "0 new files"):
            run.one_new(before, self.dir, "a-*")
        (self.dir / "a-2").write_text("")
        self.assertEqual(run.one_new(before, self.dir, "a-*").name, "a-2")
        (self.dir / "a-3").write_text("")
        with self.assertRaisesRegex(ValueError, "2 new files"):
            run.one_new(before, self.dir, "a-*")

    def test_an_exit_code_that_does_not_fit_the_file(self):
        for name in ("payouts", "triggers", "reserves", "watchers", "traffic"):
            with self.subTest(name):
                for p in (*(self.dir / "state").iterdir(), self.memory):
                    p.unlink(missing_ok=True)
                shutil.rmtree(self.dir / ".cache/run", ignore_errors=True)
                self.codes = {name: 2}
                code, text = self.go()
                self.assertEqual(code, 3, text)
                self.assertIn(f"?? [run] {name}: ", text)

    def test_an_exit_code_that_does_not_fit_the_file_keeps_its_alarms(self):
        self.docs["payouts"] = payouts([payout_alarm()], at=self.at)
        self.docs["custody"]["alarms"], self.docs["custody"]["bridge"]["exit_code"] = [Memory.STUCK], 2
        self.codes = {"payouts": 3, "reserves": 3}
        code, text = self.go()
        self.assertEqual(code, 2, text)
        self.assertIn("ALARM: 2 new, 0 standing, not reviewed; 2 things not read", text)
        for words in ("[payouts] DUPLICATE PAYOUT firo", "[reserves] STUCK cardano:ADA", "payouts: it ended with exit 3, and its file says 2",
                      "reserves: it ended with exit 3, and its file says 2", "Coins: NOT READ"):
            self.assertIn(words, text)
        self.assertEqual({c["verdict"] for c in self.page()["chains"]}, {"not_read"})

    def test_a_reserve_run_without_its_own_file_is_not_taken(self):
        self.instead = {"reserves": "import shutil; shutil.copy('made/custody', 'state/custody-by-chain.json')"}
        code, text = self.go()
        self.assertEqual(code, 3, text)
        self.assertIn("reserves: its output cannot be used, ValueError: it left 0 new files reserves-*.json", text)

    def test_signs_of_an_earlier_run_without_a_memory(self):
        self.go()
        for p in (self.memory, self.status, *(self.dir / "state").iterdir()):
            p.unlink(missing_ok=True)
        code, text = self.go_later()
        self.assertEqual(code, 3, text)
        self.assertIn("There are signs of an earlier run", text)
        self.assertEqual(self.memory.exists(), True)

    def go_later(self, *args):
        with mock.patch.object(run, "now", lambda: self.at + 2):       # another folder for its reports
            return self.go(*args)

    def test_a_memory_written_under_a_wrong_clock_is_written_again(self):
        self.go()
        doc = json.loads(self.memory.read_text())
        self.memory.write_text(json.dumps(doc | {"last_run": R.stamp(self.at + 31536000)}))
        for p in (self.dir / "state").iterdir():
            p.unlink()
        code, text = self.go_later()
        self.assertEqual(code, 3, text)
        self.assertIn("ahead of the clock of this machine", text)
        self.assertLess(R.seconds(json.loads(self.memory.read_text())["last_run"]), self.at + 600)

    def test_a_step_that_is_stopped_takes_what_it_started_with_it(self):
        self.instead = {"traffic": f"import subprocess, sys, time; p = subprocess.Popen(['sleep', '60']); open({str(self.dir / 'pid')!r}, 'w').write(str(p.pid)); time.sleep(60)"}
        real = self.steps
        with mock.patch.object(run, "steps", lambda *a: tuple(run.dataclasses.replace(s, minutes=0.05 if s.name == "traffic" else s.minutes) for s in real(*a))):
            self.go()
        self.assertTrue(self.gone(int((self.dir / "pid").read_text())))

    @staticmethod
    def gone(pid):
        """True when the process ends within some seconds. One that has ended and waits for its parent counts as gone."""
        for _ in range(100):
            try:
                if pathlib.Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z":
                    return True
            except (FileNotFoundError, ProcessLookupError):
                return True
            time.sleep(0.05)
        return False

    def test_a_signal_ends_the_check_too(self):
        parts = {"ROOT": "", "STATE": "state", "MEMORY": "alarms-seen.json", "STATUS": "dashboard/status.json", "REPORTS": ".cache/run", "LOCK_FILE": ".cache/run.lock"}
        program = "\n".join([
            "import os, pathlib, signal, sys, time", f"sys.path.insert(0, {str(ROOT)!r})", "from checks import run", f"here = pathlib.Path({str(self.dir)!r})",
            "signal.signal(signal.SIGHUP, signal.SIG_DFL)", *(f"run.{k} = here / {v!r}" for k, v in parts.items()),
            "words = \"import os, time; open('pid.tmp', 'w').write(str(os.getpid())); os.rename('pid.tmp', 'pid'); time.sleep(60)\"",
            "run.steps = lambda *a: (run.Step('events', 'x', ('-c', words), (), 1),)", "sys.exit(run.main([]))"])
        pid = self.dir / "pid"
        for s in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(s.name):
                pid.unlink(missing_ok=True)
                shutil.rmtree(self.dir / ".cache/run", ignore_errors=True)
                with subprocess.Popen([sys.executable, "-B", "-c", program], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as parent:
                    try:
                        for _ in range(200):
                            if pid.exists():
                                break
                            time.sleep(0.05)
                        child = int(pid.read_text())
                        parent.send_signal(s)
                        self.assertEqual(parent.wait(20), 3)
                        self.assertTrue(self.gone(child))
                    finally:
                        parent.kill()
                        if pid.exists() and not self.gone(int(pid.read_text())):
                            os.kill(int(pid.read_text()), signal.SIGKILL)

    def test_a_run_that_was_told_to_ignore_the_terminal_does(self):
        for before, handled in ((signal.SIG_DFL, {signal.SIGTERM, signal.SIGHUP}), (signal.SIG_IGN, set())):
            with mock.patch.object(run.signal, "getsignal", return_value=before), mock.patch.object(run.signal, "signal") as setting:
                run.end_on_signals()
            self.assertEqual({c.args[0] for c in setting.call_args_list}, handled)

    def test_a_reserve_run_that_gave_no_figures_is_an_alarm(self):
        assets, _ = run.token_assets()
        self.docs["custody"] = R.failure_doc(assets, "SourceError: down", R.stamp(self.at + 5), None)
        # such a run leaves no file of its own in state/
        self.instead = {"reserves": "import shutil, sys; shutil.copy('made/custody', 'state/custody-by-chain.json'); sys.exit(2)"}
        code, text = self.go()
        self.assertEqual(code, 2, text)
        self.assertIn("[reserves] NOT READ: SourceError: down", text)
        self.assertEqual({c["verdict"] for c in self.page()["chains"]}, {"not_read"})

    def test_a_step_that_hangs_is_stopped(self):
        real = self.steps
        self.instead = {"traffic": "import time; time.sleep(60)"}
        with mock.patch.object(run, "steps", lambda *a: tuple(run.dataclasses.replace(s, minutes=0.02 if s.name == "traffic" else s.minutes) for s in real(*a))):
            started = time.time()
            code, text = self.go()
        self.assertEqual(code, 3)
        self.assertLess(time.time() - started, 30)
        self.assertIn("traffic: stopped after 0.02 minutes without an end. It did not say what it was waiting for", text)

    def test_a_step_that_does_not_end_when_asked_is_killed(self):
        folder = self.dir / "made"
        step = run.Step("x", "x", ("-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('begun', flush=True); time.sleep(60)"), (), 1)
        started = time.time()
        with mock.patch.object(run, "LAST_WORDS", 0.5):
            self.assertEqual(run.call(step, folder, 0.02), (None, "It did not say what it was waiting for"))
        self.assertTrue(1.5 < time.time() - started < 20)
        self.assertEqual((folder / "x.txt").read_text(), "begun\n")

    # stands for a step whose source never answers. The address has a key, a path and a query
    HANGS = ("import sys, time; sys.path.insert(0, {root!r}); from readers import _http; _http._last_call.clear(); replies = [(429, b''), (429, b'')]; "
             "_http._sleep = lambda s: None; _http._exchange = lambda *a: replies.pop() if replies else time.sleep(60); "
             "_http.fetch('https://user:SECRETKEY@slow.example:8443/v1/SECRETKEY?key=SECRETKEY', lambda d: d)")

    def test_a_stopped_payouts_step_does_not_cost_the_reading(self):
        """It says what it was waiting for, the later steps run, the page has the reserves, and the reading is published."""
        self.instead = {"payouts": self.HANGS.format(root=str(ROOT))}
        real, err = self.steps, io.StringIO()
        with mock.patch.object(run, "steps", lambda *a: tuple(run.dataclasses.replace(s, minutes=0.05 if s.name == "payouts" else s.minutes) for s in real(*a))), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(err):
            code = run.main(["--step-minutes", "10", "--minutes", "32"])
        text = out.getvalue()
        self.assertEqual(code, 3, text)
        said = r"payouts: stopped after 0\.05 minutes without an end\. It was waiting for slow\.example for \d s\. Most time: slow\.example \d s, 2 failed tries \(HTTP 429\)"
        self.assertRegex(text, said)
        self.assertRegex(err.getvalue(), said)
        self.assertEqual((self.dir / "order").read_text().split(), ["events", "triggers", "reserves", "watchers", "traffic", "late"])
        self.assertEqual([x.partition(" after")[0] for x in re.search("^Steps: (.*)$", text, re.M)[1].split("; ")],
                         ["events: exit 0", "payouts: stopped", "triggers: exit 0", "reserves: exit 0", "watchers: exit 0", "traffic: exit 0", "late: exit 0"])
        page, memory = self.page(), json.loads(self.memory.read_text())["alarms"]
        self.assertEqual(page["read_to"], R.stamp(self.at))
        self.assertIn("covered", {c["verdict"] for c in page["chains"]})
        self.assertEqual({k for k, e in memory.items() if e["state"] == "open"}, {"run/payouts"})
        self.assertEqual(status.faults(page), [])
        for p in self.dir.rglob("*"):
            if p.is_file():
                self.assertNotIn(b"SECRETKEY", p.read_bytes(), p)
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], cwd=self.dir, check=True, capture_output=True)
        shutil.copy(self.memory, self.dir / P.MEMORY)       # these tests keep it elsewhere
        (self.dir / P.PRICES).write_text("{}")
        for name in ("index.html", "LICENSE", *P.OWNERS):
            (self.dir / name).write_text("{}")
        git("init", "-q")
        git("add", "index.html", "LICENSE", *P.OWNERS)
        git("commit", "-q", "-m", "x")
        P.stage(self.dir, self.dir / "tree", code, self.at, text)
        self.assertEqual((self.dir / "tree" / P.STATUS).read_bytes(), self.status.read_bytes())

    def limits(self, *args, takes=0):
        """The minutes that each step was given, in a run where each takes so many minutes, and the report."""
        given, at = {}, [1000.0]
        shutil.rmtree(self.dir / ".cache/run", ignore_errors=True)      # the clock of the test stands still, and a run makes a folder with its time

        def call(step, folder, minutes):
            given[step.name] = round(minutes, 2)
            at[0] += min(takes, minutes) * 60
            return (1, "x") if takes <= minutes else (None, "It was waiting for x")
        with mock.patch.object(run, "call", call), mock.patch.object(run, "clock", lambda: at[0]):
            return given, self.go(*args)[1]

    def test_the_limits_of_the_steps(self):
        own = {"events": 15, "payouts": 45, "triggers": 45, "reserves": 45, "late": 4, "watchers": 6, "traffic": 45}
        self.assertEqual(self.limits(takes=5)[0], own)
        self.assertEqual(self.limits("--step-minutes", "10")[0], {k: min(v, 10) for k, v in own.items()})
        self.assertEqual(self.limits("--step-minutes", "60")[0], own)
        given, text = self.limits("--minutes", "32", "--step-minutes", "10", takes=9)
        self.assertEqual(given, {"events": 10, "payouts": 10, "triggers": 10, "reserves": 5})
        self.assertIn("reserves: stopped after 5 minutes without an end. It was waiting for x", text)
        for name in ("watchers", "traffic"):
            self.assertIn(f"{name}: not run, because no time was left of the 32 minutes for all steps", text)
            self.assertIn(f"{name}: not run", re.search("^Steps: (.*)$", text, re.M)[1])
        self.assertIn("late: not run", re.search("^Steps: (.*)$", text, re.M)[1])
        self.assertIn("Transfers and how long they wait: not read, ", text)
        self.assertEqual(self.limits("--minutes", "11", takes=10)[0], {"events": 11, "payouts": 1})        # one whole minute is enough
        self.assertIn("events: stopped after 1 minute without an end", self.limits("--minutes", "1", takes=9)[1])

    def test_a_limit_for_one_step(self):
        own = {"events": 15, "payouts": 45, "triggers": 45, "reserves": 45, "late": 4, "watchers": 6, "traffic": 45}
        self.assertEqual(self.limits("--step-minutes", "payouts=8")[0], own | {"payouts": 8})
        self.assertEqual(self.limits("--step-minutes", "payouts=8", "--step-minutes", "12", "--step-minutes", "watchers=2")[0],
                         {k: min(v, 12) for k, v in own.items()} | {"payouts": 8, "watchers": 2})
        # its own number holds, not the general one, and never more than the limit of the step
        self.assertEqual(self.limits("--step-minutes", "5", "--step-minutes", "payouts=8", "--step-minutes", "events=60")[0],
                         {k: min(v, 5) for k, v in own.items()} | {"payouts": 8, "events": 15})
        self.assertEqual(self.limits("--step-minutes", "payouts=8", "--minutes", "10", takes=5)[0], {"events": 10, "payouts": 5})

    def test_a_limit_that_is_refused(self):
        for args, said in ((["nobody=5"], "no step has the name 'nobody'. The steps are events, payouts, triggers, reserves, watchers, traffic, late"),
                           (["=5"], "no step has the name ''"),
                           (["payouts=8", "payouts=9"], "--step-minutes is given more than once for the step payouts"),
                           (["10", "15"], "--step-minutes is given more than once for every step"),
                           *(([x], "a whole number of minutes, 1 or more") for x in ("0", "-1", "1.5", "x", "", "payouts=0", "payouts=1.5", "payouts=", "payouts"))):
            with self.subTest(args), contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as end:
                run.main([f"--step-minutes={x}" for x in args])
            self.assertEqual(end.exception.code, 2)
            self.assertIn(said, err.getvalue())
        self.assertFalse((self.dir / "order").exists())

    def test_the_limits_go_with_a_live_run_only(self):
        for args in (["--replay", "--out", "x", "--payouts", "x"], ["--plan"], ["--review", "k", "--reason", "x"]):
            for limit in ("--minutes", "--step-minutes"):
                with self.subTest(args, limit=limit), contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                    run.main([*args, limit, "5"])
                self.assertIn("--step-minutes and --minutes go with a live run", err.getvalue())
        for wrong in ("0", "-1", "1.5", "x"):
            with self.subTest(wrong), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                run.main(["--minutes", wrong])

    def test_every_step_says_what_it_waited_for(self):
        """Each real step loads the reader that has the count, also the one that is a line of code. Nothing is run: only what it imports is looked at."""
        for step in self.REAL(self.dir):
            module = step.argv[1] if step.argv[0] == "-m" else re.match("from checks import (\\w+);", step.argv[1]).expand(r"checks.\1")
            code = (f"import os, signal, sys, threading, {module}; from readers import _http; "
                    "print(_http.IN_A_STEP in os.environ, threading.active_count(), signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, ()))")
            for env, there in (({run._http.IN_A_STEP: "1"}, "False 2 True"), ({}, "False 1 False")):
                with self.subTest(step.name, env=env):
                    done = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=os.environ | env, capture_output=True, text=True, timeout=60)
                    self.assertEqual((done.returncode, done.stdout.strip(), done.stderr), (0, there, ""))

    def test_the_watcher_file_of_an_earlier_run_is_not_taken_for_this_one(self):
        """The file is carried from run to run. A step that ends well and does not write it leaves the old one there, an hour old."""
        self.docs["watchers"] = watchers_file(at=R.stamp(self.at - 3600))
        code, text = self.go()
        self.assertEqual(code, 3, text)
        self.assertIn("it did not write state/watchers.json", text)
        page = self.page()
        self.assertEqual(({c["watchers"]["count"] for c in page["chains"]}, page["bridge"]["watchers"]["registrations"]), ({None}, None))
        self.assertNotIn("27 registered", text)

    def test_one_run_at_a_time(self):
        with open(self.dir / ".cache/run.lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_SH)
            code, text = self.go()
        self.assertEqual((code, list((self.dir / "state").iterdir()), self.memory.exists()), (3, [], False))
        self.assertIn("another run is at work", text)

    def test_a_wrong_order_runs_nothing(self):
        real = self.steps
        with mock.patch.object(run, "steps", lambda *a: tuple(reversed(real(*a)))):
            code, text = self.go()
        self.assertEqual((code, (self.dir / "order").exists()), (3, False))


class Replay(Case):
    def go(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                code = run.main(["--replay", *map(str, args)])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def saved(self, **change):
        folder = self.dir / "saved"
        folder.mkdir(exist_ok=True)
        (folder / "inputs.json.gz").write_bytes(gzip.compress(json.dumps(scan([trigger(1)], [paid_event(50)], **change)).encode()))
        for name, doc in (("p", payouts()), ("t", traffic(R.stamp(AT - 900)))):
            (folder / name).write_text(json.dumps(doc))
        return folder

    def test_writes_only_where_told_and_makes_no_request(self):
        folder, out = self.saved(), self.dir / "out"
        before = {p: p.stat().st_mtime_ns for d in ("state", "dashboard") for p in (ROOT / d).rglob("*")}
        with mock.patch("socket.socket", side_effect=AssertionError("a request")), mock.patch.object(run.subprocess, "Popen", side_effect=AssertionError("a program")):
            code, text = self.go("--out", out, "--triggers", folder, "--payouts", folder / "p", "--traffic", folder / "t")
        self.assertEqual(code, 2, text)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["alarms-seen.json", "history.json", "status.json"])
        self.assertIn("?? [run] reserves: not part of this replay", text)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for d in ("state", "dashboard") for p in (ROOT / d).rglob("*")})
        written = (out / "history.json").read_bytes()
        self.assertIn("0 new, 1 standing", self.go("--out", out, "--triggers", folder, "--payouts", folder / "p", "--traffic", folder / "t")[1])
        self.assertEqual((out / "history.json").read_bytes(), written)      # the same run twice

    def test_the_watchers_of_a_replay_come_from_the_file(self):
        folder, out = self.saved(), self.dir / "out"
        (folder / "w").write_text(json.dumps(watchers_file(at=R.stamp(AT))))
        with mock.patch("readers._http._transport", side_effect=AssertionError("a request")), mock.patch("socket.socket", side_effect=AssertionError("a request")), \
                mock.patch.object(run, "load_reserves", lambda _: with_alarms()):
            code, text = self.go("--out", out, "--triggers", folder, "--reserves", folder, "--watchers", folder / "w")
        self.assertIn("27 registered on 9 of 9 chains", text)
        self.assertNotIn("watchers: not part of this replay", text)
        rows = json.loads((out / "history.json").read_text())["watchers"]["chains"]
        self.assertEqual(({len(r) for r in rows.values()}, rows["ergo"][0][1]), ({1}, 3))
        out = self.dir / "without"          # without the reserves nothing is shown and nothing is stored
        self.assertIn("27 registered on 9 of 9 chains", self.go("--out", out, "--triggers", folder, "--watchers", folder / "w")[1])
        self.assertEqual({c["watchers"]["read_error"] for c in json.loads((out / "status.json").read_text())["chains"]}, {status.NOT_SHOWN})
        self.assertIsNone(json.loads((out / "history.json").read_text())["watchers"])
        (folder / "w").write_text(json.dumps(watchers_file(at=R.stamp(AT)) | {"exit": 3}))
        self.assertIn("?? [run] watchers: ", self.go("--out", out, "--triggers", folder, "--watchers", folder / "w")[1])

    def test_only_a_live_run_keeps_a_reading_for_the_page(self):
        for live in (False, True):
            code, text, _ = self.end(**self.clean(), live=live)
            self.assertIsNotNone(json.loads(self.status.read_text())["read_to"], text)        # there is a reading to keep
            self.assertEqual(((self.dir / "readings/index.json").exists(), "Kept readings" in text), (live, False), text)

    def test_the_list_of_the_saved_run_or_another(self):
        folder, out = self.saved(), self.dir / "out"
        self.go("--out", out, "--triggers", folder)
        key = next(k for k, e in json.loads((out / "alarms-seen.json").read_text())["alarms"].items() if e["source"] == "triggers")
        listed = self.dir / "list"
        listed.write_text(json.dumps({"reviewed": [{"key": key, "reviewed": "2026-12-24", "reason": "seen", "alarm": "x"}]}))
        code, text = self.go("--out", out, "--triggers", folder, "--reviewed", listed)
        self.assertEqual(code, 3)
        self.assertIn("1 reviewed", text)

    def test_what_is_refused(self):
        folder = self.saved()
        for args in (["--triggers", folder], ["--out", self.dir], ["--out", ROOT / "state", "--triggers", folder], ["--out", ROOT / "dashboard/x", "--triggers", folder],
                     ["--out", self.dir, "--triggers", folder, "--node", "http://127.0.0.1:1"], ["--out", self.dir, "--triggers", folder, "--reviewed", self.dir / "no"]):
            self.assertEqual(self.go(*args), (2, ""))     # a usage message, no report
        with contextlib.redirect_stderr(io.StringIO()):
            for args in (["--out", "x"], ["--triggers", "x"], ["--node", "http://example.com"]):
                with self.assertRaises(SystemExit):
                    run.main(args)

    def test_a_saved_run_that_cannot_be_used(self):
        code, text = self.go("--out", self.dir / "out", "--triggers", self.dir / "nothing", "--reserves", self.dir)
        self.assertEqual(code, 3)
        self.assertIn("NOTHING READ", text)
        self.assertFalse((self.dir / "out").exists())
        code, text = self.go("--out", self.dir / "out", "--triggers", self.saved(), "--reserves", self.dir)
        self.assertIn("reserves: the saved run cannot be used", text)

    RUNS = ROOT / ".cache/ws3/runs/20261225T155557Z", ROOT / ".cache/ergo-scan/run-2026-12-25-1556"

    @unittest.skipUnless(all(p.exists() for p in RUNS), "needs two saved live runs under .cache/, which only the machine that made them has")
    def test_the_saved_runs_of_2026_12_25(self):
        # the list as it stood on the day of these runs: what is reviewed later must not move these counts
        listed = json.loads((ROOT / "state/trigger-reviewed.json").read_text())["reviewed"]
        then = self.dir / "reviewed-then.json"
        then.write_text(json.dumps({"reviewed": [x for x in listed if x["reviewed"] <= "2026-12-25"]}))
        args = ["--out", self.dir / "out", "--reserves", self.RUNS[0], "--triggers", self.RUNS[1], "--reviewed", then]
        code, text = self.go(*args)
        self.assertEqual(code, 2)
        self.assertIn("Alarms: 5 new, 0 standing, 0 cleared, 10 reviewed", text)
        made = json.loads((self.dir / "out/alarms-seen.json").read_text())["alarms"]
        self.assertEqual({k for k, e in made.items() if e["level"] == "alarm" and not e["reviewed"]}, {f"reserves/stuck/ergo:ERG/{n}" for n in (6164, 6165, 6166)} | {
            "bridge-has-gone-quiet/0f9bd657fb7a54683a466b2e78d9a2adab6190b0b5141d5bc1a5b4ac4090d4a8/ab12eaa65887143d097223cd5cdcfd1e",
            "transfers-waiting-unpaid/ergo/0868436a19d0ae9fd43a241bc45b1781"})
        self.assertIn("9 triggers unspent", text)
        self.assertIn("the bridge last paid: 2026-12-24 05:29 UTC", text)
        self.assertIn("6 of the 9 were made after that, the first 2026-12-24 07:40 UTC", text)
        self.assertEqual(status.faults(json.loads((self.dir / "out/status.json").read_text())), [])
        self.assertIn("Alarms: 0 new, 5 standing, 0 cleared, 10 reviewed", self.go(*args)[1])


if __name__ == "__main__":
    unittest.main()
