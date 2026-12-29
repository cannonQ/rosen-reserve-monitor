"""Offline tests for checks/triggers.py. Run: python3 -m unittest tests.test_triggers"""
import collections
import contextlib
import copy
import gzip
import io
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
from checks import run as checks_run, triggers as c  # noqa: E402
from readers import SourceError, ergo_scan  # noqa: E402
from tests.test_ergo_scan import FIXTURES, ChainTest, h  # noqa: E402

T0 = 1_800_000_000
BOOK = {"locks": {"cardano": ["addr_lock"], "ethereum": ["0xlock"]}, "bridge": {"cardano": ["addr_lock", "addr_cold"], "ethereum": ["0xlock"]},
        "tokens": {("cardano", "tok"): (False, 1), ("cardano", "ada"): (True, 1), ("ethereum", "0xusd"): (False, 1000), ("ergo", "btc"): (False, 1)},
        "pairs": {("cardano", "tok"): {"bitcoin": "btc", "ergo": "btc"}, ("cardano", "ada"): {"bitcoin": "btc"}, ("ethereum", "0xusd"): {"bitcoin": "btc"}},
        "earlier": [("6.0.0", {("cardano", "tok"): {"bitcoin": "oldbtc"}})]}


def trigger(source="aa" * 32, n=1, **change):
    t = {"box": h(f"box{source}{n}"), "tx": h(f"tx{source}{n}"), "height": 1000 + n, "time": T0 + n * 120, "contract": "3:cardano",
         "event": ergo_scan.event_id(source), "source_tx": source, "from": "cardano", "to": "bitcoin", "from_address": "addr_a", "to_address": "bc1q",
         "amount": "5000", "bridge_fee": "10", "network_fee": "20", "source_token": "tok", "target_token": "btc", "source_block": "bb", "source_height": 7,
         "watchers": 2, "spent": {"tx": h(f"reward{source}{n}"), "height": 1010 + n, "time": T0 + 2000, "kind": "reward", "payment": h(f"payment{source}{n}")}}
    t.update(change)
    return t


def api_event(t, n=1, **change):
    s = t["spent"]
    e = {"id": n, "eventId": t["event"], "status": "COMPLETED", "fromChain": t["from"], "toChain": t["to"], "fromAddress": t["from_address"],
         "toAddress": t["to_address"], "amount": t["amount"], "bridgeFee": t["bridge_fee"], "networkFee": t["network_fee"], "sourceTxId": t["source_tx"],
         "lockToken": {"id": t["source_token"]}, "triggerTxId": t["tx"], "spendTxId": s and s["tx"], "paymentTxId": s and s["payment"], "timestamp": T0}
    e.update(change)
    return e


def commitments(t):
    return {"contract": t["contract"], "first": 990, "last": 990, "merged": list(range(t["watchers"])), "rewarded": [], "returned": [], "boxes": []}


def payout(t, **change):
    r = {"chain": t["to"], "txid": t["spent"]["payment"], "time": T0 + 1500, "class": "matched", "event": t["event"], "named": []}
    r.update(change)
    return r


def inputs(triggers, events=None, payouts=None, read=None, table_events=None, rejected=(), unknown=None, scan=T0 + 90000, listed=T0 + 90000):
    paid = [payout(t) for t in triggers if t["spent"] and t["spent"]["payment"] and t["to"] != "ergo"] if payouts is None else payouts
    stamp = ergo_scan.stamp
    return {"now": T0 + 100000, "events": [api_event(t, i + 1) for i, t in enumerate(triggers)] if events is None else events,
            "window": {"read_from": stamp(listed), "read_to": stamp(listed + 60)}, "errors": [], "notes": [], "per_chain": 20, "deposits": {},
            "payouts": {"rows": {f"{r['chain']} {r['txid']}": r for r in paid}, "read": {"bitcoin": [[T0 - 10000, T0 + 95000]]} if read is None else read, "files": ["f"]},
            "table": {"triggers": {t["box"]: t for t in triggers}, "rejected": {r["box"]: r for r in rejected}, "watchers": ["w"] * 9,
                      "events": {t["event"]: commitments(t) for t in triggers} | (table_events or {}),
                      "meta": {"scanned_to": 2000, "scanned_to_time": T0 + 99000, "source": "explorer", "read_from": stamp(scan), "read_to": stamp(scan + 60),
                               "full_read": {"source": "node", "height": 1500}, "unknown_contracts": unknown or {},
                               "counts": {"triggers": len(triggers), "commitments": 2, "events_with_commitments": 1, "watchers": 9, "rejected": 0}}}}


GOOD = {"found": True, "confirmed": True, "failed": False, "inputs": [{"address": "addr_user", "amount": 9, "tokens": []}],
        "outputs": [{"address": "addr_lock", "amount": 0, "tokens": [{"token": "tok", "amount": 5000}]}]}


def run(data, deposit=GOOD, **by_key):
    """(alarm kinds, listed titles, exit code, text)"""
    data = json.loads(json.dumps(data))
    F, facts = c.check(data)
    wanted = c.wanted_deposits(facts["triggers"], F.flagged, data["per_chain"])
    data["deposits"] = {f"{t['from']} {t['source_tx']}": deposit for t in wanted}
    lines, code = c.report(data, F, facts, wanted, BOOK)
    return [a.split(":")[0] for a in F.alarms], F.lists, code, "\n".join(lines)


class Checks(unittest.TestCase):
    def test_clean(self):
        alarms, lists, code, text = run(inputs([trigger(), trigger("bb" * 32)]))
        self.assertEqual((alarms, dict(lists), code), ([], {}, 0), text)
        self.assertIn("spent and paid 2", text)

    def test_two_triggers_for_one_deposit(self):
        a, b = trigger(), trigger(n=2, tx=h("other"), spent=None)
        data = inputs([a, b], events=[api_event(a)], table_events={a["event"]: dict(commitments(a), merged=[0, 1, 2, 3])})
        alarms, _, code, text = run(data)
        self.assertEqual((alarms[0], code), ("TWO TRIGGERS FOR ONE DEPOSIT", 2))
        self.assertEqual(alarms.count("TWO TRIGGERS FOR ONE DEPOSIT"), 1)
        self.assertIn("one event id", text)
        self.assertIn(b["box"], text)

    def test_one_source_transaction_written_in_two_ways(self):
        a, b = trigger("0x" + "ab" * 32), trigger("AB" * 32, 2)
        self.assertNotEqual(a["event"], b["event"])
        alarms, _, _, text = run(inputs([a, b]))
        self.assertEqual(alarms, ["SOURCE TRANSACTION ID IN AN ODD FORM", "SOURCE TRANSACTION ID IN AN ODD FORM", "TWO TRIGGERS FOR ONE DEPOSIT"])
        self.assertIn("2 event ids, one source transaction", text)
        # bitcoin and bitcoin-runes are one chain
        a, b = trigger("ab" * 32, **{"from": "bitcoin"}), trigger("AB" * 32, 2, **{"from": "bitcoin-runes"})
        self.assertIn("TWO TRIGGERS FOR ONE DEPOSIT", run(inputs([a, b]))[0])

    def test_source_transaction_id_in_an_odd_form(self):
        x = "ab" * 32
        for chain, txid, odd in (("cardano", x, False), ("ethereum", "0x" + x, False), ("binance", "0x" + x, False), ("cardano", "0x" + x, True), ("ethereum", x, True),
                                 ("cardano", x.upper(), True), ("ethereum", "0x0x" + x, True), ("cardano", x + "00", True), ("cardano", x + "\0", True), ("cardano", x + "\n", True)):
            with self.subTest(chain=chain, txid=txid):
                F = c.Findings()
                self.assertEqual(c.two_triggers([trigger(txid, **{"from": chain})], {}, F), 0)
                self.assertEqual([a.split(":")[0] for a in F.alarms], ["SOURCE TRANSACTION ID IN AN ODD FORM"] * odd)

    def test_two_triggers_with_one_event_id_whatever_else_they_say(self):
        a = trigger()
        b = dict(trigger("bb" * 32, 2, **{"from": "ergo"}), event=a["event"])
        self.assertEqual(c.two_triggers([a, b], {}, c.Findings()), 1)

    def test_trigger_with_no_api_event(self):
        a, b = trigger(), trigger("bb" * 32)
        alarms, _, code, text = run(inputs([a, b], events=[api_event(a)]))
        self.assertEqual((alarms, code), (["TRIGGER NOT IN THE API LIST"], 2))
        self.assertIn(b["box"], text)
        alarms, lists, code, _ = run(inputs([a, b], events=[api_event(a)], listed=T0 + 60, scan=T0 + 86400, payouts=[payout(a), payout(b)]))
        self.assertEqual((alarms, code), ([], 0))
        self.assertIn("triggers newer than the API list", lists)

    def test_an_old_api_list_is_not_a_clean_result(self):
        a, b = trigger(), trigger("bb" * 32)
        for listed, code in ((T0 + 90000 - 86400, 0), (T0 + 90000 - 86401, 3)):
            got = run(inputs([a, b], listed=listed))
            self.assertEqual((got[0], got[2]), ([], code))
        self.assertIn("the API list: it was read 1.0 days before the scan", got[3])

    def test_one_event_twice_in_the_api_list(self):
        t = trigger()
        for first in ({}, {"triggerTxId": h("x")}, {"paymentTxId": h("x")}):
            alarms, lists, code, _ = run(inputs([t], events=[api_event(t, 1, **first), api_event(t, 2)]))
            self.assertEqual(alarms, ["API LISTS ONE EVENT TWICE"] + ["TRIGGER AND API DISAGREE"] * ("triggerTxId" in first))
            self.assertEqual(("payment named on Ergo is not the one the API gives" in lists, code), ("paymentTxId" in first, 2))

    def test_api_event_with_no_trigger(self):
        a, gone = trigger(), trigger("cc" * 32)
        for change, alarmed in (({}, True), ({"status": "processing"}, True), ({"status": {"status": "invalid", "reason": "x"}}, True),
                                ({"status": "processing", "triggerTxId": None, "spendTxId": None, "paymentTxId": None}, False),
                                ({"status": "COMPLETED", "triggerTxId": None, "spendTxId": None, "paymentTxId": None}, True)):
            with self.subTest(change):
                alarms, lists, code, _ = run(inputs([a], events=[api_event(a), api_event(gone, 2, **change)]))
                self.assertEqual(alarms, ["API EVENT WITH NO TRIGGER"] * alarmed)
                self.assertEqual(sum(map(len, lists.values())), 0 if alarmed else 1)
        # an event newer than the scan is no alarm
        alarms, lists, _, _ = run(inputs([a], events=[api_event(a), api_event(gone, 2, timestamp=T0 + 9000)], scan=T0 + 10000))
        self.assertEqual((alarms, list(lists)), ([], ["API events newer than the scan"]))

    def test_fields(self):
        t = trigger()
        for change in ({"fromChain": "ergo"}, {"toChain": "doge"}, {"toAddress": "bc1other"}, {"triggerTxId": h("x")}, {"spendTxId": h("x")}, {"spendTxId": None},
                       {"amount": "5002"}, {"bridgeFee": "8"}, {"networkFee": 99}, {"sourceTxId": "aA" + "aa" * 31}):
            with self.subTest(change):
                alarms, _, _, _ = run(inputs([t], events=[api_event(t, **change)]))
                self.assertEqual(alarms, ["TRIGGER AND API DISAGREE"])
        alarms, lists, code, _ = run(inputs([t], events=[api_event(t, amount="5001", lockToken=None, fromAddress="?")]))
        self.assertEqual((alarms, code, list(lists)), ([], 0, ["trigger and API differ by one unit", "other figures"]))

    def test_a_trigger_the_api_list_does_not_name_yet(self):
        kind, title = "TRIGGER AND API DISAGREE", "trigger not yet named in the API list"
        t = trigger(spent=None)
        edge = t["time"] + c.LIST_LAG       # a list read then: the trigger is exactly as old as the allowance

        def look(listed, t=t, **row):
            data = inputs([t], events=[api_event(t, **{"status": "CREATED", "triggerTxId": None, **row})], listed=listed, scan=listed + 100)
            F, _ = c.check(json.loads(json.dumps(data)))
            return [a.split(":")[0] for a in F.alarms], F.lists.get(title, []), [[x[0] for x in a.facts["differs"]] for a in F.alarms]
        for listed in (t["time"] - 60, t["time"] + 60, edge - 1):
            alarms, notes, _ = look(listed)
            self.assertEqual((alarms, len(notes)), ([], 1), listed)
            self.assertIn(t["box"], notes[0])
        for listed in (edge, edge + 1):
            self.assertEqual(look(listed), ([kind], [], [["trigger transaction"]]), listed)
        # another transaction is named, however new the trigger is
        self.assertEqual(look(t["time"] + 60, triggerTxId=h("x")), ([kind], [], [["trigger transaction"]]))
        for status in ("CREATED", "processing"):
            self.assertEqual(look(t["time"] + 60, status=status)[0], [], status)
        for status in ("TRIGGERED", "PAYMENT_SENT", "REWARD_SENT", "COMPLETED", *c.event_list.STOPPED, {"status": "Invalid", "reason": "x"}):
            self.assertEqual(look(t["time"] + 60, status=status), ([kind], [], [["trigger transaction"]]), status)
        # the trigger is already spent, and the API calls the event completed but names no transaction
        self.assertEqual(look(t["time"] + 60, trigger(), status="COMPLETED", spendTxId=None, paymentTxId=None), ([kind], [], [["trigger transaction"]]))
        # the time of the trigger is not known
        F, u = c.Findings(), dict(t, time=None)
        data = inputs([u], events=[api_event(u, status="CREATED", triggerTxId=None)], listed=T0, scan=T0)
        c.against_api([u], {u["event"]: [u]}, data["events"], data["window"], T0, F)
        self.assertEqual(([a.facts["differs"] for a in F.alarms], dict(F.lists)), ([[("trigger transaction", u["tx"], None)]], {}))
        # another field differs too: that one is told, without the trigger transaction
        for row, field in (({"fromChain": "ergo"}, "from chain"), ({"toChain": "doge"}, "to chain"), ({"toAddress": "bc1other"}, "recipient"),
                           ({"sourceTxId": h("x")}, "source transaction"), ({"spendTxId": h("x")}, "reward transaction"), ({"amount": "5002"}, "amount"),
                           ({"bridgeFee": "8"}, "bridge fee"), ({"networkFee": "99"}, "network fee")):
            with self.subTest(field):
                alarms, notes, fields = look(t["time"] + 60, **row)
                self.assertEqual((alarms, len(notes), fields), ([kind], 1, [[field]]))

    def test_how_it_ended(self):
        spent = trigger()["spent"]
        cases = [(dict(spent, kind="fraud", payment=None), "TRIGGER SLASHED"), (dict(spent, kind="other", payment=None), "TRIGGER SPENT OTHERWISE"),
                 (dict(spent, payment=None), "TRIGGER SPENT, NO PAYOUT NAMED"), (dict(spent, payment=""), "TRIGGER SPENT, NO PAYOUT NAMED")]
        for s, kind in cases:
            with self.subTest(kind):
                alarms, _, code, _ = run(inputs([trigger(spent=s)], read={}))
                self.assertEqual((alarms, code), ([kind], 2))
        alarms, _, _, text = run(inputs([trigger(spent=dict(spent, payment=None), contract="1:cardano")], read={}))
        self.assertEqual(alarms, [])
        self.assertIn("NOT CHECKED: 1 rewards of generation 1", text)
        alarms, lists, code, text = run(inputs([trigger(spent=None)]))
        self.assertEqual((alarms, code), ([], 0))
        self.assertIn("open for 1.2 days", text)

    def test_transfer_to_ergo_is_paid_in_the_reward_transaction(self):
        good = trigger(to="ergo", to_address="9u", spent=dict(trigger()["spent"], payment="", outputs_to_recipient=1, paid_to_recipient="4970"))
        self.assertEqual(run(inputs([good]))[0], [])
        good["spent"]["outputs_to_recipient"] = 0
        self.assertEqual(run(inputs([good]))[0], ["TRIGGER SPENT, NO PAYOUT NAMED"])

    def to_ergo(self, n, paid, **change):
        spent = dict(trigger(h(n))["spent"], payment="", outputs_to_recipient=1, paid_to_recipient=paid)
        return trigger(h(n), to="ergo", to_address="9u", spent=spent, **change)

    def test_amount_of_a_transfer_to_ergo(self):
        alarms, lists, code, text = run(inputs([self.to_ergo(1, "4970"), self.to_ergo(2, "5100"), self.to_ergo(3, "4969")]))
        self.assertEqual((alarms, code), ([], 0))
        self.assertIn("equal 1, more 1, less 1, lowest 0.9998 of it", text)
        self.assertIn("got 4969 units of btc, amount less both fees is 4970: 0.9998 of it", lists[c.SHORT][0])
        alarms, _, code, text = run(inputs([self.to_ergo(1, "0")]))
        self.assertEqual((alarms, code), (["TRANSFER TO ERGO PAID NONE OF ITS TOKEN"], 2))
        # a table that does not hold the amount, and a token whose decimals are not known
        for t in (self.to_ergo(1, None), self.to_ergo(1, "5", target_token="new")):
            self.assertIn("NOT CHECKED: the amount of 1 transfers to Ergo", run(inputs([t]))[3])
        with mock.patch.dict(BOOK["tokens"], {("ergo", "btc"): (False, 100)}):
            self.assertIn("equal 1, more 0, less 0", run(inputs([self.to_ergo(1, "497000")]))[3])

    def test_only_the_ten_largest_shortfalls_are_printed(self):
        _, lists, _, text = run(inputs([self.to_ergo(n, str(4000 + n)) for n in range(15)]))
        self.assertEqual(len(lists[c.SHORT]), 15)
        self.assertEqual([n for n in range(15) if f"got {4000 + n} units" in text], list(range(10)))
        self.assertIn("  and 5 more", text)

    def test_token_pairs(self):
        alarms, lists, code, text = run(inputs([trigger(h(n), n, target_token="something better") for n in range(3)]))
        self.assertEqual((alarms, code), (["TARGET TOKEN DOES NOT BELONG TO THE SOURCE TOKEN"], 2))
        self.assertIn("3 triggers from cardano token tok to bitcoin token something better, 2027-01-15 08:00 to 2027-01-15 08:04", text)
        alarms, lists, code, text = run(inputs([trigger(target_token="oldBTC")]))
        self.assertEqual((alarms, code), ([], 0))
        self.assertIn("token map of release 6.0.0", lists["token pairs accepted because an earlier official token map had them"][0])
        alarms, _, _, text = run(inputs([trigger(source_token="new"), trigger("bb" * 32, target_token="BTC")]))
        self.assertEqual(alarms, [])
        self.assertIn("1 as in the token map, 0 as in an earlier official map, 0 in none; NOT CHECKED: 1 whose source token", text)
        self.assertEqual(run(inputs([trigger(to="doge", spent=None)]))[0], ["TARGET TOKEN DOES NOT BELONG TO THE SOURCE TOKEN"])

    def test_the_real_token_maps(self):
        book = c.load_book()
        rsn = "8b08cdd5449a9592a9e79711d7d79249d7a03c535d17efaee83e216e80a44c4b"
        now, (release, before) = book["pairs"]["ergo", rsn], book["earlier"][0]
        self.assertEqual((release, before["ergo", rsn]["cardano"]), ("7.0.0", "04b95368393c821f180deee8229fbd941baaf9bd748ebcdbf7adbb14.727352534e"))
        self.assertNotEqual(now["cardano"], before["ergo", rsn]["cardano"])
        self.assertEqual(book["bridge"]["bitcoin"], book["bridge"]["bitcoin-runes"])
        for chain, locks in book["locks"].items():
            self.assertLessEqual(set(locks), set(book["bridge"][chain]))

    def test_one_payment_for_two_events(self):
        a = trigger()
        b = trigger("bb" * 32, spent=dict(a["spent"], tx=h("r2"), payment="0x" + a["spent"]["payment"].upper()))
        self.assertIn("ONE PAYMENT FOR TWO EVENTS", run(inputs([a, b]))[0])

    def test_trigger_spent_and_no_payout(self):
        t = trigger()
        alarms, _, code, text = run(inputs([t], payouts=[]))
        self.assertEqual((alarms, code), (["TRIGGER SPENT, PAYOUT NOT FOUND"], 2))
        self.assertIn(t["spent"]["payment"], text)
        for read in ({}, {"bitcoin": [[T0 + 1000, T0 + 95000]]}, {"doge": [[T0 - 10000, T0 + 95000]]}):
            alarms, _, _, text = run(inputs([t], payouts=[], read=read))
            self.assertEqual(alarms, [])
            self.assertIn("NOT CHECKED: target chain not read for its time 1", text)

    def test_payout_with_no_trigger(self):
        t, lost = trigger(), h("an event nobody triggered")
        for r in (payout(t, txid=h("p"), event=lost), payout(t, txid=h("p"), event=None, named=[lost], **{"class": "alarm"})):
            alarms, _, code, text = run(inputs([t], payouts=[payout(t), r]))
            self.assertEqual((alarms, code), (["PAYOUT WITH NO TRIGGER"], 2))
            self.assertIn(lost, text)
        self.assertEqual(run(inputs([t], payouts=[payout(t, time=T0 - 50)]))[0], ["PAID BEFORE THE TRIGGER"])

    def test_deposits(self):
        t = trigger()
        out = lambda **k: dict(GOOD, outputs=[dict(GOOD["outputs"][0], **k)])
        cases = [({"found": False}, "DEPOSIT NOT FOUND"), (dict(GOOD, failed=True), "DEPOSIT FAILED"), (dict(GOOD, confirmed=False), "DEPOSIT NOT CONFIRMED"),
                 (out(address="addr_x"), "DEPOSIT NOT TO A LOCK WALLET"), (out(address=None), "DEPOSIT NOT TO A LOCK WALLET"),
                 (out(tokens=[]), "DEPOSIT SMALLER THAN CLAIMED"), (out(tokens=[{"token": "other", "amount": 9999}]), "DEPOSIT SMALLER THAN CLAIMED"),
                 (out(tokens=[{"token": "tok", "amount": 4999}]), "DEPOSIT SMALLER THAN CLAIMED")]
        for d, kind in cases:
            with self.subTest(kind):
                alarms, _, code, _ = run(inputs([t]), d)
                self.assertEqual((alarms, code), ([kind], 2))
        alarms, lists, code, _ = run(inputs([t]), out(tokens=[{"token": "tok", "amount": 5001}]))
        self.assertEqual((alarms, code, list(lists)), (["DEPOSIT LARGER THAN CLAIMED"], 2, []))
        self.assertIn("as claimed 1 (receipts from host)", run(inputs([t]), dict(GOOD, receipt_from="host"))[3])
        self.assertEqual(run(inputs([trigger(source_token="ada")]), out(amount=5000, tokens=[]))[2], 0)
        # the event counts in thousands of the token's smallest unit
        e = trigger("0x" + "ab" * 32, **{"from": "ethereum", "source_token": "0xUSD"})
        for amount, code in ((5000000, 0), (4999999, 2)):
            self.assertEqual(run(inputs([e]), out(address="0xLOCK", tokens=[{"token": "0xusd", "amount": amount}]))[2], code)

    def test_deposit_paid_by_the_bridge_itself(self):
        side = lambda address, amount=0, tokens=(): {"address": address, "amount": amount, "tokens": list(tokens)}
        for payer in ("addr_lock", "addr_cold"):
            alarms, _, code, text = run(inputs([trigger()]), dict(GOOD, inputs=[side("addr_user", 5), side(payer, 5, [{"token": "x", "amount": 1}])]))
            self.assertEqual((alarms, code), (["DEPOSIT IS A TRANSACTION OF THE BRIDGE"], 2))
            self.assertIn(payer, text)
        # on Ethereum: the sender, or a log that moves some of a mapped token; a log anybody can write is no proof
        e = trigger("0x" + "ab" * 32, **{"from": "ethereum", "source_token": "0xusd"})
        good = dict(GOOD, outputs=[side("0xlock", 0, [{"token": "0xusd", "amount": 5000000}])])
        for payer, bad in ((side("0xLock"), True), (side("0xlock", 0, [{"token": "0xusd", "amount": 1}]), True), (side("0xlock", 0, [{"token": "0xusd", "amount": 0}]), False),
                           (side("0xlock", 0, [{"token": "0xforged", "amount": 5}]), False)):
            self.assertEqual(run(inputs([e]), dict(good, inputs=[side("0xuser"), payer]))[0], ["DEPOSIT IS A TRANSACTION OF THE BRIDGE"] * bad)

    def test_what_could_not_be_read_is_never_clean(self):
        for d in ({"error": "SourceError: down"},):
            alarms, _, code, text = run(inputs([trigger()]), d)
            self.assertEqual((alarms, code), ([], 3))
            self.assertIn("COULD NOT READ: 1", text)
        self.assertEqual(run(inputs([trigger(source_token="new")]))[2], 3)
        data = inputs([trigger()])
        data["errors"] = ["top-up failed"]
        self.assertEqual(run(data)[2], 3)
        _, _, code, text = run(inputs([trigger()]), dict(GOOD, failed=None))
        self.assertEqual(code, 3)
        self.assertIn("not proven: as claimed by its call data", text)
        self.assertIn("no source says whether the transaction succeeded", text)
        # a run saved before the inputs were kept
        _, _, code, text = run(inputs([trigger()]), {k: v for k, v in GOOD.items() if k != "inputs"})
        self.assertEqual(code, 3)
        self.assertIn("the inputs of 1 deposits", text)

    def test_heights_the_lists_did_not_show(self):
        for ahead, code in ((0, 0), (1, 3), (300, 3)):
            data = inputs([trigger()])
            data["table"]["meta"]["chain_height"] = 2000 + ahead
            _, _, got, text = run(data)
            self.assertEqual((got, f"NOT CHECKED: heights 2001 to {2000 + ahead}" in text), (code, ahead > 0))

    def test_a_last_block_that_is_old_is_not_a_clean_result(self):
        for source, late, code in (("explorer", 7200, 0), ("explorer", 7201, 3), ("node", 7200, 0)):
            data = dict(inputs([trigger()]), now=T0 + 90000)
            data["table"]["meta"].update(source=source, scanned_to_time=T0 + 90000 - late, chain_height=2000)
            _, _, got, text = run(data)
            self.assertEqual((got, "height 2000, was 2.0 hours old at the time of the scan" in text), (code, code == 3))

    def test_heights_only_the_lists_covered_are_named_in_every_run(self):
        data = inputs([trigger()])
        data["table"]["meta"]["lists_only"] = [1501, 1970]
        _, _, code, text = run(data)
        self.assertEqual(code, 3)
        self.assertIn("NOT CHECKED: heights 1501 to 1970 of the trigger table: only the explorer's lists covered them", text)

    @unittest.skipUnless((ROOT / "state/ergo-scan/meta.json").exists(), "no state/ in this copy")
    def test_the_saved_table_has_no_such_heights(self):
        self.assertNotIn("lists_only", json.loads((ROOT / "state/ergo-scan/meta.json").read_text()))

    def test_quiet_blocks_can_be_allowed(self):
        data = inputs([trigger()])
        data["table"]["meta"]["chain_height"] = 2030
        with mock.patch.object(ergo_scan, "QUIET", 30):
            self.assertEqual(run(data)[2], 0)
        with mock.patch.object(ergo_scan, "QUIET", 29):
            self.assertEqual(run(data)[2], 3)

    def test_commitments_with_no_trigger(self):
        t, lone = trigger(), dict(commitments(trigger()), merged=[], first=1280, boxes=[[0, h("c"), 1280, None], [1, h("d"), 1281, h("back")]])
        alarms, lists, code, _ = run(inputs([t], table_events={"ee" * 32: lone}))
        self.assertEqual((alarms, code), ([], 0))
        line = lists["commitments, no trigger, no API event"][0]
        self.assertIn("2 commitments, 1 unspent, first at height 1280, about 1.0 days ago", line)
        data = inputs([t], table_events={t["event"]: dict(commitments(t), merged=[0])})
        self.assertIn("triggers whose commitments do not add up", run(data)[1])

    def test_scan_findings(self):
        row = {"box": h("r"), "tx": h("t"), "height": 5, "contract": "3:cardano", "kind": "trigger", "why": "R5: cut\x1b[31m", "readable": False}
        for x in ({"boxes": {h("c"): 901, h("b"): 900}}, {"boxes": 2, "first_seen": h("b")}):
            alarms, _, _, text = run(inputs([trigger()], rejected=[row], unknown={"A" * 60: x}))
            self.assertEqual(alarms, ["UNKNOWN TRIGGER CONTRACT", "TRIGGER NOT READABLE"])
            self.assertIn(f"2 boxes at {'A' * 16}...{'A' * 8}, whose script names the bridge's lock wallet; first seen: box {h('b')}.", text)
            self.assertNotIn("\x1b", text)
        self.assertEqual(run(inputs([trigger()], rejected=[dict(row, readable=True)]))[0], [])

    def test_hostile_text_cannot_reach_the_terminal(self):
        bad = "\x1b]0;x\x07\nexit 0 \u202e" + "A" * 5000
        t = trigger(bad, **{"from": bad, "to": bad, "to_address": bad, "source_token": bad, "from_address": bad}, spent=None)
        _, _, code, text = run(inputs([t], events=[]), {"error": "NOT COVERED"})
        self.assertEqual(code, 2)
        self.assertTrue(all(32 <= ord(x) < 127 or x == "\n" for x in text))
        self.assertFalse([x for x in text.splitlines() if x.startswith("exit 0")])
        self.assertLess(max(map(len, text.splitlines())), 1500)
        for status in ("COMPLETED", "processing"):      # the event id of a row of the API that no trigger has
            row = api_event(LOST, 2, eventId=bad, status=status, **({} if status == "COMPLETED" else dict.fromkeys(("triggerTxId", "spendTxId", "paymentTxId"))))
            text = run(inputs([trigger()], events=[api_event(trigger()), row]))[3]
            self.assertIn("event 2 (\\x1b]0;x", text)
            self.assertTrue(all(32 <= ord(x) < 127 or x == "\n" for x in text))

    def test_deposit_choice(self):
        rows = [trigger(h(i), i) for i in range(30)] + [trigger("0x" + h("e"), 3, **{"from": "ethereum"})]
        chosen = c.wanted_deposits(rows, {rows[2]["box"]: rows[2]}, 20)
        self.assertEqual(len(chosen), 22)
        self.assertIn(rows[2], chosen)
        self.assertIn(rows[29], chosen)

    def test_reading_deposits(self):
        ok, bad, odd = trigger(), trigger("bb" * 32), trigger("cc" * 32, **{"from": "newchain"})
        odd2, odd3 = trigger("dd" * 32), trigger("ee" * 32)      # success not proven; not confirmed
        cache, asked = {}, []

        def outputs(chain, txid, source):
            asked.append(txid)
            if txid == bad["source_tx"]:
                raise SourceError("host: down")
            return dict(GOOD, height=5, **({"failed": None} if txid == odd2["source_tx"] else {"confirmed": False} if txid == odd3["source_tx"] else {}))
        with mock.patch.object(c.deposits, "outputs", outputs):
            got = c.read_deposits([ok, bad, odd], cache, object(), lambda s: None)
            c.read_deposits([ok], cache, object(), lambda s: None)
            n = len(asked)
            c.read_deposits([odd2, odd3], cache, object(), lambda s: None)
            c.read_deposits([odd2, odd3], cache, object(), lambda s: None)
            self.assertEqual(len(asked) - n, 4)
            for stale in (dict(GOOD, failed=None), {k: v for k, v in GOOD.items() if k != "inputs"}):      # as an older version stored them
                c.read_deposits([ok], {f"cardano {ok['source_tx']}": stale}, object(), lambda s: None)
            self.assertEqual(len(asked) - n, 6)
            del asked[n:]
        self.assertEqual(got[f"cardano {ok['source_tx']}"], GOOD)
        self.assertIn("SourceError", got[f"cardano {bad['source_tx']}"]["error"])
        self.assertIn("NOT COVERED", got[f"newchain {odd['source_tx']}"]["error"])
        self.assertEqual((asked, len(cache)), ([ok["source_tx"], bad["source_tx"]], 1))

    def test_a_deposit_of_an_earlier_alarm_is_not_taken_from_the_cache(self):
        t, other = trigger(), trigger("bb" * 32)
        key, wrong, asked = f"cardano {t['source_tx']}", dict(GOOD, outputs=[]), []
        cache = {key: wrong, f"cardano {other['source_tx']}": GOOD}
        answers = [SourceError("host: down"), GOOD]

        def outputs(chain, txid, source):
            asked.append(txid)
            x = answers.pop(0)
            if isinstance(x, Exception):
                raise x
            return x
        with mock.patch.object(c.deposits, "outputs", outputs):
            read = lambda source: c.read_deposits([t, other], cache, source, lambda s: None, {key})
            self.assertEqual((read(None)[key], asked), (wrong, []))     # without a request there is only what is saved
            self.assertIn("SourceError", read(object())[key]["error"])
            self.assertEqual(cache[key], wrong)
            self.assertEqual((read(object())[key], cache[key]), (GOOD, GOOD))
        self.assertEqual(asked, [t["source_tx"]] * 2)

    def test_payout_files(self):
        t = h("event")
        row = {"txid": "p1", "time": "2026-10-01 00:00:00", "class": "alarm", "event": None}
        doc = {"since": "2026-09-01T00:00:00Z", "run": "2026-10-02T00:00:00Z", "chains": {
            "binance": {"covered": True, "payouts_checked": 1, "rows": [row, dict(row, txid="p2", **{"class": "fee"})], "alarms": [{"txid": "p1", "line": f"UNMATCHED: names event {t}"}]},
            "doge": {"covered": False}}}
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "payout-replay-1.json").write_text(json.dumps(doc))
            got = c.load_payouts(d)
            doc["chains"]["binance"]["payouts_checked"] = 0
            (pathlib.Path(d) / "payout-replay-1.json").write_text(json.dumps(doc))
            self.assertEqual(c.load_payouts(d)["read"], {})
        self.assertEqual([r["named"] for r in got["rows"].values()], [[t]])
        self.assertEqual(got["read"], {"binance": [[c.seconds("2026-09-01 00:00:00"), c.seconds("2026-10-02 00:00:00")]]})


def keys(data, deposit=GOOD):
    """{kind: [key, ...]}"""
    data = json.loads(json.dumps(data))
    F, facts = c.check(data)
    wanted = c.wanted_deposits(facts["triggers"], F.flagged, data["per_chain"])
    data["deposits"] = {f"{t['from']} {t['source_tx']}": deposit for t in wanted}
    c.report(data, F, facts, wanted, BOOK)
    out = {}
    for a in F.alarms:
        out.setdefault(a.split(":")[0], []).append(a.key)
    return out


def entry(key, **change):
    return {"key": key, "reviewed": "2027-01-01", "reason": "made up for a test", "alarm": "SOME ALARM: its text", **change}


def listed(*entries):
    return json.dumps({"reviewed": list(entries)})


def spent(**change):
    return dict(trigger()["spent"], **change)


def to_ergo(**change):
    return trigger(to="ergo", to_address="9u", spent=spent(payment="", **change))


REJECTED = {"box": h("r"), "tx": h("t"), "height": 5, "contract": "3:cardano", "kind": "trigger", "why": "R5: cut", "readable": False}
NO_PAYOUT = {"payouts": [], "read": {}}
LOST = trigger("cc" * 32)
OUT = lambda **k: dict(GOOD, outputs=[dict(GOOD["outputs"][0], **k)])
TOK = lambda n: OUT(tokens=[{"token": "tok", "amount": n}])
PAYER = lambda who: dict(GOOD, inputs=[{"address": who, "amount": 5, "tokens": []}])
API_ROW = lambda **k: [api_event(trigger()), api_event(LOST, 2, **k)]
NOBODY = lambda **k: dict({"chain": "bitcoin", "txid": h("p"), "time": T0, "class": "matched", "event": "dd" * 32, "named": []}, **k)
SECOND = lambda **k: trigger(n=2, **k)
LATER = lambda n, **k: payout(trigger(), txid=h(f"later {n}"), time=T0 + 5000, **k)


def quiet(waiting=3, hours=12, first=1, last=1, **change):
    """A run at T0 + 100000, by a table that reaches it. One trigger, paid, and `waiting` younger ones that are not, the oldest of them made
    `hours` hours before the run."""
    done = trigger(h(f"done{last}"), last, time=T0 - 9000, spent=spent(tx=h(f"reward{last}"), payment=h("payment"), time=T0 + 3000))
    begin = T0 + 100000 - int(hours * 3600)
    data = inputs([done, *(trigger(h(f"w{first + i}"), 10 + i, time=begin + i * 60, spent=None) for i in range(waiting))], **change)
    data["table"]["meta"]["scanned_to_time"] = data["now"]
    return data


ROW_CHANGES = ({"fromChain": "doge"}, {"toChain": "doge"}, {"sourceTxId": h("o")}, {"bridgeFee": "11"}, {"networkFee": "21"}, {"fromAddress": "other"},
               {"lockToken": {"id": "worth more"}}, {"lockToken": None})
# kind: [(inputs, deposit), ...]. The first is the alarm reviewed. Each of the others has one other fact, and must not have its key
FACTS = {
    "TWO TRIGGERS FOR ONE DEPOSIT": [(inputs([trigger(), x]), GOOD) for x in (SECOND(spent=None), SECOND(), SECOND(spent=spent(tx=h("o"))), SECOND(spent=None, amount="5001"),
                                                                              SECOND(spent=None, box=h("o")))]
    + [(inputs([trigger(), SECOND(spent=None), trigger(n=3, spent=None)]), GOOD)],
    "SOURCE TRANSACTION ID IN AN ODD FORM": [(inputs([trigger(x, **k)]), GOOD) for x, k in (("AB" * 32, {}), ("Ab" * 32, {}), ("AB" * 32, {"spent": None}), ("AB" * 32, {"box": h("o")}))],
    "API LISTS ONE EVENT TWICE": [(inputs([trigger()], events=[api_event(trigger()), *x]), GOOD) for x in (
        [api_event(trigger(), 2)], [api_event(trigger(), 3)], [api_event(trigger(), 2, paymentTxId=h("o"))], [api_event(trigger(), 2), api_event(trigger(), 3)],
        *([api_event(trigger(), 2, **k)] for k in ROW_CHANGES))],
    "TRIGGER NOT IN THE API LIST": [(inputs([t], events=[]), GOOD) for t in (trigger(), trigger(spent=None), trigger(amount="1"), trigger("bb" * 32), trigger(to_address="bc1other"))],
    "TRIGGER AND API DISAGREE": [(inputs([trigger()], events=[api_event(trigger(), **k)]), GOOD) for k in (
        {"amount": "5002"}, {"amount": "5003"}, {"amount": "5002", "toAddress": "bc1other"}, {"bridgeFee": "12"}, {"amount": "5002", "id": 9}, {"toAddress": "x" * 90 + "1"}, {"toAddress": "x" * 90 + "2"})],
    "API EVENT WITH NO TRIGGER": [(inputs([trigger()], events=API_ROW(**k)), GOOD) for k in (
        {}, {"paymentTxId": h("o")}, {"spendTxId": None}, {"triggerTxId": h("o")}, {"amount": "7"}, {"toAddress": "bc1other"}, {"status": "processing"}, *ROW_CHANGES)],
    "TRIGGER SLASHED": [(inputs([trigger(spent=spent(kind="fraud", payment=None, **k))]), GOOD) for k in ({}, {"tx": h("o")})],
    "TRIGGER SPENT OTHERWISE": [(inputs([trigger(spent=spent(kind="other", payment=None, **k))]), GOOD) for k in ({}, {"tx": h("o")})],
    "TRIGGER SPENT, NO PAYOUT NAMED": [(inputs([trigger(**k)], **NO_PAYOUT), GOOD) for k in (
        {"spent": spent(payment=None)}, {"spent": spent(payment=None, tx=h("o"))}, {"spent": spent(payment=None), "amount": "5001"}, {"spent": spent(payment="")})]
    + [(inputs([to_ergo(outputs_to_recipient=0)]), GOOD)],
    "TRANSFER TO ERGO PAID NONE OF ITS TOKEN": [(inputs([to_ergo(paid_to_recipient="0", **k)]), GOOD) for k in (
        {"outputs_to_recipient": 1}, {"outputs_to_recipient": 2}, {"outputs_to_recipient": 1, "tx": h("o")})],
    "ONE PAYMENT FOR TWO EVENTS": [(inputs([trigger(), *x], **NO_PAYOUT), GOOD) for x in (
        [trigger("bb" * 32, spent=spent(tx=h("r2")))], [trigger("bb" * 32, spent=spent(tx=h("r3")))],
        [trigger("bb" * 32, spent=spent(tx=h("r2"))), trigger("cc" * 32, spent=spent(tx=h("r4")))])],
    "TRIGGER SPENT, PAYOUT NOT FOUND": [(inputs([trigger(spent=spent(**k))], payouts=[]), GOOD) for k in ({}, {"payment": h("o")}, {"tx": h("o")})],
    "PAYOUT WITH NO TRIGGER": [(inputs([trigger()], payouts=[payout(trigger()), x]), GOOD) for x in (
        NOBODY(), NOBODY(txid=h("o")), NOBODY(chain="doge"), NOBODY(event="ee" * 32), NOBODY(event=None, named=["dd" * 32], **{"class": "alarm"}))],
    "PAID BEFORE THE TRIGGER": [(inputs([trigger()], payouts=[payout(trigger(), **k)]), GOOD) for k in ({"time": T0}, {"time": T0 - 1}, {"time": T0, "txid": h("o")})]
    + [(inputs([trigger(time=T0 + 121)], payouts=[payout(trigger(), time=T0)]), GOOD)],
    "DEPOSIT NOT FOUND": [(inputs([t]), {"found": False}) for t in (trigger(), trigger("bb" * 32), trigger(spent=None), trigger(amount="1"))],
    "DEPOSIT FAILED": [(inputs([t]), dict(GOOD, failed=True)) for t in (trigger(), trigger("bb" * 32), trigger(spent=None))],
    "DEPOSIT NOT CONFIRMED": [(inputs([t]), dict(GOOD, confirmed=False)) for t in (trigger(), trigger("bb" * 32), trigger(spent=None))],
    "DEPOSIT NOT TO A LOCK WALLET": [(inputs([t]), OUT(address="addr_x")) for t in (trigger(), trigger("bb" * 32), trigger(spent=None))],
    "DEPOSIT IS A TRANSACTION OF THE BRIDGE": [(inputs([trigger()]), PAYER(x)) for x in ("addr_lock", "addr_cold")],
    "DEPOSIT SMALLER THAN CLAIMED": [(inputs([trigger()]), TOK(n)) for n in (4000, 4001)] + [(inputs([trigger(amount="5001")]), TOK(4000))],
    "DEPOSIT LARGER THAN CLAIMED": [(inputs([trigger()]), TOK(n)) for n in (6000, 6001)] + [(inputs([trigger(amount="5001")]), TOK(6000))],
    "TARGET TOKEN DOES NOT BELONG TO THE SOURCE TOKEN": [(inputs([trigger(target_token=x), *more]), GOOD) for x, more in (
        ("bad", []), ("worse", []), ("bad", [trigger("bb" * 32, target_token="bad")]))],
    "UNKNOWN TRIGGER CONTRACT": [(inputs([trigger()], unknown={a: {"boxes": dict.fromkeys(map(h, ids), 900)}}), GOOD) for a, ids in (
        ("A" * 60, "bc"), ("A" * 60, "bcd"), ("A" * 60, "b"), ("A" * 60, "bo"), ("A" * 30 + "B" + "A" * 29, "bc"))]
    # as a table from before the ids were kept has them
    + [(inputs([trigger()], unknown={"A" * 60: {"boxes": n, "first_seen": h(b)}}), GOOD) for n, b in ((2, "b"), (3, "b"), (2, "o"))],
    "TRIGGER NOT READABLE": [(inputs([trigger()], rejected=[dict(REJECTED, **k)]), GOOD) for k in ({}, {"box": h("o")}, {"tx": h("o")}, {"contract": "2:cardano"})],
    "BRIDGE HAS GONE QUIET": [(quiet(**k), GOOD) for k in ({}, {"last": 2}, {"first": 2})],
    "TRANSFERS WAITING UNPAID": [(quiet(hours=13, first=n), GOOD) for n in (1, 2, 3)],
}
ABOUT_NO_TRIGGER = {"API LISTS ONE EVENT TWICE", "API EVENT WITH NO TRIGGER", "PAYOUT WITH NO TRIGGER", "UNKNOWN TRIGGER CONTRACT", "TRIGGER NOT READABLE", "BRIDGE HAS GONE QUIET",
                    "TRANSFERS WAITING UNPAID"}
PAIR = "TARGET TOKEN DOES NOT BELONG TO THE SOURCE TOKEN"


def paid(data, *rows):
    """The same run after these payouts were found as well."""
    data = json.loads(json.dumps(data))
    data["payouts"]["rows"].update((f"{r['chain']} {r['txid']}", r) for r in rows)
    return data


for kind in set(FACTS) - ABOUT_NO_TRIGGER - {PAIR}:      # a payout found later, and one more. One that only names the event is no match
    data, deposit = FACTS[kind][0]
    how = {"event": None, "named": [data["table"]["triggers"][min(data["table"]["triggers"])]["event"]], "class": "alarm"}
    if kind != "TRIGGER SPENT, PAYOUT NOT FOUND":
        how = {"event": how["named"][0]}
    FACTS[kind] += [(paid(data, LATER(1, **how)), deposit), (paid(data, LATER(2, **how)), deposit), (paid(data, LATER(1, **how), LATER(2, **how)), deposit)]


class Reviewed(unittest.TestCase):
    def judged(self, text, data=None, deposit=GOOD):
        data = data or inputs([trigger(spent=spent(payment=None))], **NO_PAYOUT)
        alarms, lists, code, out = run(dict(data, reviewed=text), deposit)
        return alarms, lists, code, out

    def test_every_kind_of_alarm_is_in_the_list_of_facts(self):
        source = pathlib.Path(c.__file__).read_text()
        kinds = set(re.findall(r'(?:F\.alarm\(|fault\(|bad = \()"([A-Z, ]+)"', source))
        self.assertEqual(kinds, set(FACTS))
        self.assertLess(ABOUT_NO_TRIGGER | {PAIR}, kinds)
        self.assertEqual(source.count("F.alarm("), len(re.findall(r'F\.alarm\((?:"|kind, )', source)))
        self.assertEqual({k for k in kinds if k.startswith("DEPOSIT ")}, set(c.DEPOSIT_KINDS))

    def test_a_fact_that_changes_makes_another_key(self):
        for kind, cases in FACTS.items():
            with self.subTest(kind):
                got = [keys(*case)[kind] for case in cases]
                self.assertTrue(all(len(x) == 1 for x in got), got)
                self.assertEqual(len({x[0] for x in got}), len(cases), got)
                self.assertRegex(got[0][0], "^[a-z-]+/[0-9A-Za-z._-]+/[0-9a-f]{32}$")

    def test_what_is_no_fact_of_the_alarm_leaves_the_key(self):
        """Later runs: another time, more of other things, other words, another order, a block replaced."""
        for kind, cases in FACTS.items():
            data, deposit = cases[0]
            first = keys(data, deposit)[kind][0]
            later = json.loads(json.dumps(data))
            later["now"] += 10 ** 6
            later["table"]["meta"]["scanned_to_time"] += 10 ** 6
            other = trigger("f1" * 32, 9)
            later["table"]["triggers"][other["box"]] = other
            later["table"]["events"][other["event"]] = commitments(other)
            later["events"].insert(0, api_event(other, 77))
            later["payouts"]["rows"]["x"] = payout(other)
            later["events"].reverse()
            for e in later["events"]:
                e["reports"] = 99
                if e["status"] != "COMPLETED":
                    e["status"] = {"status": "Invalid", "reason": "in other words"}
            for t in later["table"]["triggers"].values():
                t["height"] += 1
                if kind != "PAID BEFORE THE TRIGGER":
                    t["time"] += 60
                if t["spent"]:
                    t["spent"].update(height=5000, time=t["spent"]["time"] + 60)
            for x in later["table"]["rejected"].values():
                x.update(why="in other words", height=6)
            with self.subTest(kind):
                self.assertIn(first, keys(later, deposit)[kind])

    def later(self, first, then):
        """The first run is reviewed whole. -> (alarms, new keys, exit code, text) of a second run with that list."""
        old = [k for ks in keys(*first).values() for k in ks]
        alarms, _, code, text = run(dict(then[0], reviewed=listed(*map(entry, old))), then[1])
        return alarms, [k for ks in keys(*then).values() for k in ks if k not in old], code, text

    def test_a_payout_found_after_the_review_makes_the_alarm_new(self):
        one, more = [payout(trigger(), txid=h("P1"))], [payout(trigger(), txid=h("P2"))]
        for name, triggers, deposit in (("deposit failed", [trigger(spent=None)], dict(GOOD, failed=True)), ("deposit not found", [trigger(spent=None)], {"found": False}),
                                        ("slashed", [trigger(spent=spent(kind="fraud", payment=None))], GOOD), ("no payout named", [trigger(spent=spent(payment=None))], GOOD),
                                        ("two triggers", [trigger(spent=None), SECOND(spent=None)], GOOD)):
            with self.subTest(name):
                before, once, twice = ((inputs(triggers, payouts=p, read={}), deposit) for p in ([], one, one + more))
                self.assertEqual(self.later(before, before)[1:3], ([], 0))
                for first, then, rows in ((before, once, one), (once, twice, more)):
                    alarms, new, code, text = self.later(first, then)
                    about = [x for x in alarms if x not in ABOUT_NO_TRIGGER]
                    self.assertEqual((len(new), code), (len(about), 2))
                    self.assertIn(f"ALARMS: {len(about)} new, {len(alarms) - len(about)} reviewed", text)

    def test_an_alarm_names_the_payouts_of_its_event(self):
        t = trigger(spent=spent(payment=None))
        words = "payouts found for this event: "
        text = run(inputs([t], payouts=[LATER(1, event=t["event"]), LATER(2, event=None, named=[t["event"]], chain="aa", **{"class": "alarm"})], read={}))[3]
        self.assertRegex(text, f"!! TRIGGER SPENT, NO PAYOUT NAMED: .*names no payment; {words}aa {h('later 2')}, bitcoin {h('later 1')}\n     key: ")
        self.assertNotIn("payouts found", run(inputs([t], **NO_PAYOUT))[3])
        # an alarm about two events says which payout is whose
        a, b = trigger(), trigger("bb" * 32, spent=spent(tx=h("r2")))
        text = run(inputs([a, b], payouts=[LATER(1), LATER(2, event=b["event"])], read={}))[3]
        for x, n in ((a, 1), (b, 2)):
            self.assertRegex(text, f"ONE PAYMENT FOR TWO EVENTS: .*; payouts found for event {x['event']}: bitcoin {h(f'later {n}')}[;\n]")
        # two triggers with one event: once
        text = run(inputs([trigger(spent=None), SECOND(spent=None)], payouts=[LATER(1)], read={}))[3]
        line, = [x for x in text.splitlines() if "!! TWO TRIGGERS" in x]
        self.assertEqual((line.count("payouts found"), words in line), (1, True))

    def test_a_reviewed_alarm_that_came_back_says_so(self):
        t = trigger(spent=spent(payment=None))
        runs = [inputs([t], payouts=[LATER(n) for n in range(k)], read={}) for k in range(3)]
        for first, then, known, added in ((runs[0], runs[1], [], [0]), (runs[1], runs[2], [0], [1])):
            old = str(c.check(json.loads(json.dumps(first)))[0].alarms[0])
            (key,), = keys(first).values()
            _, lists, code, text = self.judged(listed(entry(key, alarm=old)), then)
            (new,), = keys(then).values()
            now = str(c.check(json.loads(json.dumps(then)))[0].alarms[0])
            self.assertIn(f"  !! {now}\n     key: {new}\n     REVIEWED BEFORE, NEW AGAIN: this alarm was reviewed 2027-01-01: made up for a test\n"
                          f"     the facts it rests on have changed since\n     its text when reviewed: {old}\n", text)
            for n in known + added:
                self.assertEqual((h(f"later {n}") in now, h(f"later {n}") in old), (True, n in known))
            self.assertEqual((code, len(lists[c.NOT_RAISED])), (2, 1))
            self.assertIn("ALARMS: 1 new, 0 reviewed", text)
            self.assertNotIn("its text when reviewed", self.judged(listed(entry(key, alarm=now)), then)[3])

    def test_what_is_not_a_reviewed_alarm_that_came_back(self):
        t = trigger(spent=spent(payment=None))
        data = inputs([t], **NO_PAYOUT)
        (key,), = keys(data).values()
        kind, thing, digest = key.split("/")
        for other in (f"trigger-slashed/{thing}/0", f"{kind}/{'ee' * 32}/0", f"{kind}/0", kind, "x"):
            self.assertNotIn("REVIEWED BEFORE", self.judged(listed(entry(other)), data)[3])
        self.assertIn("REVIEWED BEFORE", self.judged(listed(entry(f"{kind}/{thing}/0")), data)[3])
        self.assertNotIn("REVIEWED BEFORE", self.judged(listed(entry(key), entry(f"{kind}/{thing}/0")), data)[3])
        # two payouts that name one event without a trigger: the first still stands as reviewed, and the second is another alarm
        data = inputs([trigger()], payouts=[payout(trigger()), NOBODY(), NOBODY(txid=h("o"))])
        (a, b), = keys(data).values()
        _, _, code, text = self.judged(listed(entry(a)), data)
        self.assertEqual((code, "ALARMS: 1 new, 1 reviewed" in text, "REVIEWED BEFORE" in text), (2, True, False))
        # the list itself, which has no key
        self.assertNotIn("REVIEWED BEFORE", self.judged(listed(entry("x"), entry("y", reason="")), inputs([trigger()]))[3])

    def test_a_key_that_does_not_show_the_whole_thing_proves_no_earlier_review(self):
        a, b = (inputs([trigger(target_token="x" * 90 + n)]) for n in "12")
        (key,), = keys(a).values()
        text = self.judged(listed(entry(key)), b)[3]
        self.assertIn("     PERHAPS REVIEWED BEFORE: an alarm whose key begins the same, but does not show all it is about, was reviewed 2027-01-01: made up for a test\n"
                      "     either the facts have changed since, or it was about something else\n     its text when reviewed: SOME ALARM: its text\n", text)
        self.assertNotIn("NEW AGAIN", text)

    def test_a_payout_leaves_the_key_of_a_token_pair(self):
        data, deposit = FACTS[PAIR][0]
        self.assertEqual(keys(paid(data, LATER(1)), deposit)[PAIR], keys(data, deposit)[PAIR])

    def test_the_payouts_of_an_event(self):
        rows = [payout(trigger(), txid="b"), payout(trigger(), txid="a"), dict(LATER(1), txid="a", chain="aa", event=None, named=[trigger()["event"], "x"])]
        want = {trigger()["event"]: [["aa", "a"], ["bitcoin", "a"], ["bitcoin", "b"]], "x": [["aa", "a"]]}
        self.assertEqual([c.payouts_of(rows), c.payouts_of(rows[::-1])], [want, want])

    def test_the_order_of_the_triggers_is_not_in_the_key(self):
        """After a replaced block two triggers can stand the other way round."""
        for kind, a, b in (("TWO TRIGGERS FOR ONE DEPOSIT", trigger(spent=None), SECOND(spent=None)),
                           (PAIR, trigger(target_token="bad"), trigger("bb" * 32, 2, target_token="bad"))):
            with self.subTest(kind):
                first, swapped = (keys(inputs([dict(a, height=x), dict(b, height=y)]))[kind] for x, y in ((1001, 1002), (1002, 1001)))
                self.assertEqual(first, swapped)

    def test_one_payout_id_on_two_chains_gives_two_keys(self):
        rows = [payout(trigger(), time=T0), payout(trigger(), time=T0, chain="bitcoin-runes")]
        got = keys(inputs([trigger()], payouts=rows))["PAID BEFORE THE TRIGGER"]
        self.assertEqual((len(got), len(set(got))), (2, 2))

    def test_the_case_of_an_address_is_not_in_the_key(self):
        kind = "DEPOSIT IS A TRANSACTION OF THE BRIDGE"
        self.assertEqual(keys(inputs([trigger()]), PAYER("addr_cold"))[kind], keys(inputs([trigger()]), PAYER("ADDR_Cold"))[kind])

    def test_the_heights_of_the_boxes_of_an_unknown_contract_are_not_in_the_key(self):
        got = [keys(inputs([trigger()], unknown={"A" * 60: {"boxes": x}})) for x in ({h("b"): 900, h("c"): 901}, {h("c"): 899, h("b"): 950}, {h("c"): 899, h("b"): None})]
        self.assertEqual((got[0], got[0]), (got[1], got[2]))

    def test_each_fault_of_a_deposit_is_its_own_alarm(self):
        bridge = PAYER("addr_cold")
        for outputs, kind, words in ((TOK(1), "DEPOSIT SMALLER THAN CLAIMED", "1 units of tok reached the lock wallet, the trigger claims 5000"),
                                     (TOK(6000), "DEPOSIT LARGER THAN CLAIMED", "6000 units of tok reached the lock wallet"),
                                     (OUT(address="addr_x"), "DEPOSIT NOT TO A LOCK WALLET", "none of its outputs goes to the bridge's lock wallet")):
            with self.subTest(kind):
                deposit = dict(bridge, outputs=outputs["outputs"])
                got = keys(inputs([trigger()]), deposit)
                self.assertEqual(list(got), ["DEPOSIT IS A TRANSACTION OF THE BRIDGE", kind])
                for reviewed in ([0], [1], [0, 1]):
                    ks = [list(got.values())[i][0] for i in reviewed]
                    _, _, code, text = self.judged(listed(*map(entry, ks)), inputs([trigger()]), deposit)
                    self.assertEqual(code, 0 if len(ks) == 2 else 2)
                    self.assertIn(words, text)
                self.assertIn("cardano: alarm 1\n", text)
        # a token that the map does not have is not hidden either
        alarms, _, _, text = run(inputs([trigger(source_token="new")]), bridge)
        self.assertEqual(alarms, ["DEPOSIT IS A TRANSACTION OF THE BRIDGE"])
        self.assertIn("token new is not in the token map, amount not checked", text)
        # no such transaction, or none that counts: then nothing else is said of it
        for change, kind in (({"found": False}, "DEPOSIT NOT FOUND"), ({"failed": True}, "DEPOSIT FAILED"), ({"confirmed": False}, "DEPOSIT NOT CONFIRMED"),
                             ({"confirmed": False, "failed": None}, "DEPOSIT NOT CONFIRMED")):
            alarms, _, _, text = run(inputs([trigger()]), dict(bridge, outputs=[], **change))
            self.assertEqual((alarms, "COULD NOT READ" in text), ([kind], False))

    def test_a_reviewed_alarm_does_not_hide_that_success_is_not_confirmed(self):
        data = inputs([trigger()])
        for name, deposit, alarmed in (("smaller", TOK(4000), 1), ("larger", TOK(6000), 1), ("as claimed", TOK(5000), 0), ("bridge", PAYER("addr_cold"), 1),
                                       ("no lock wallet", OUT(address="addr_x"), 1)):
            with self.subTest(name):
                deposit = dict(deposit, failed=None)
                alarms, new, code, text = self.later((data, deposit), (data, deposit))
                self.assertEqual((len(alarms), new, code), (alarmed, [], 3))
                self.assertIn("COULD NOT READ: 1;", text)
                self.assertIn("no source says whether the transaction succeeded", text)
                self.assertEqual("not proven: as claimed by its call data" in text, not alarmed)

    def test_the_deposit_of_a_reviewed_deposit_alarm_is_looked_up_whatever_its_age(self):
        old, newer = trigger(), [trigger(f"{i:02x}" * 32, i + 1, time=T0) for i in range(1, 22)]
        (key,), = keys(inputs([old]), TOK(1)).values()

        def judged(text):
            data = json.loads(json.dumps(dict(inputs([old] + newer), reviewed=text)))
            F, facts = c.check(data)
            wanted = c.wanted_deposits(facts["triggers"], F.flagged, 20)
            data["deposits"] = {f"{t['from']} {t['source_tx']}": TOK(1) if t["box"] == old["box"] else GOOD for t in wanted}
            lines, code = c.report(data, F, facts, wanted, BOOK)
            return len(wanted), [a.key for a in F.alarms], code, "\n".join(lines)
        n, got, code, text = judged(listed(entry(key)))
        self.assertEqual((n, got, code), (21, [key], 0))
        self.assertIn("ALARMS: 0 new, 1 reviewed", text)
        self.assertNotIn(c.NOT_RAISED, text)
        # its facts have changed since: still looked up, and new
        self.assertEqual(judged(listed(entry(key[:-1] + "x")))[:3], (21, [key], 2))
        # an entry of another kind about the event, one that is not complete, one about an event without a trigger
        for x in (entry(key.replace("deposit-", "trigger-", 1)), entry(key, reason=""), entry("deposit-failed/" + "ee" * 32 + "/0"), entry("deposit-failed/")):
            self.assertEqual(judged(listed(x))[:2], (20, [None] * (x["reason"] == "")))
        self.assertEqual(judged(None)[:3], (20, [], 0))

    def test_the_status_text_of_the_api_is_not_in_the_key(self):
        t = trigger(spent=spent(payment=None))
        got = [run(inputs([t], events=[api_event(t, status=x)], **NO_PAYOUT))[3] for x in ("COMPLETED", "processing", {"status": "Invalid", "reason": "x"})]
        self.assertEqual(len({x.split("ALARMS:")[1].split("key:")[0] for x in got}), 3)
        self.assertEqual(len({x.split("key:")[1].split()[0] for x in got}), 1)
        got = [keys(inputs([trigger()], events=API_ROW(status=x)))["API EVENT WITH NO TRIGGER"][0] for x in ("processing", {"status": "Invalid", "reason": "x"})]
        self.assertEqual(got[0], got[1])

    def test_an_alarm_names_the_status_and_leaves_the_reason_out(self):
        status = {"reason": "a reason with the word SECRETWORD in it", "status": "Seized", "severity": "error"}
        for data in (inputs([trigger(spent=spent(payment=None))], events=[api_event(trigger(spent=spent(payment=None)), status=status)], **NO_PAYOUT),
                     inputs([trigger()], events=API_ROW(status=status))):
            text = run(data)[3]
            self.assertIn("the Rosen API gives it the status Seized", text)
            for words in ("SECRETWORD", "API status"):
                self.assertNotIn(words, text)

    def test_the_hash_is_over_the_whole_text(self):
        a, b = (c.key_of("SOME KIND", "x" * 80 + y, {}) for y in "12")
        self.assertEqual(a.rsplit("/", 1)[0], b.rsplit("/", 1)[0])
        self.assertNotEqual(a, b)
        self.assertNotEqual(c.key_of("SOME KIND", "a", {}), c.key_of("SOME, KIND", "a", {}))
        self.assertNotEqual(c.key_of("SOME KIND", "a;b", {}), c.key_of("SOME KIND", "a b", {}))
        self.assertEqual(c.key_of("SOME, KIND", "$(x)\n\x1b/é", {}).rsplit("/", 1)[0], "some-kind/__x_____")

    def test_a_reviewed_alarm_is_printed_and_does_not_change_the_exit_code(self):
        data = inputs([trigger(spent=spent(payment=None))], **NO_PAYOUT)
        (key,), = keys(data).values()
        alarms, _, code, text = self.judged(listed(entry(key)))
        self.assertEqual((alarms, code), (["TRIGGER SPENT, NO PAYOUT NAMED"], 0))
        self.assertIn("ALARMS: 0 new, 1 reviewed", text)
        self.assertIn("REVIEWED, NOT EXPLAINED: 1;", text)
        self.assertRegex(text, f"  -- TRIGGER SPENT, NO PAYOUT NAMED: .*\n     key: {key}\n     reviewed 2027-01-01: made up for a test\n     its text when reviewed: SOME ALARM")
        self.assertNotIn("!!", text)
        whole = str(c.check(json.loads(json.dumps(data)))[0].alarms[0])
        self.assertNotIn("its text when reviewed", self.judged(listed(entry(key, alarm=whole)))[3])
        # with something that was not read
        self.assertEqual(self.judged(listed(entry(key)), dict(data, errors=["top-up failed"]))[2], 3)

    def test_an_alarm_that_is_not_on_the_list(self):
        data = inputs([trigger(spent=spent(payment=None)), trigger("bb" * 32, 2, spent=spent(payment=None, tx=h("r2")))], **NO_PAYOUT)
        (a, b), = keys(data).values()
        _, _, code, text = self.judged(listed(entry(a)), data)
        self.assertEqual(code, 2)
        self.assertIn("ALARMS: 1 new, 1 reviewed", text)
        self.assertLess(text.index("!! TRIGGER"), text.index("REVIEWED, NOT EXPLAINED"))
        self.assertLess(text.index(b), text.index("REVIEWED, NOT EXPLAINED"))
        self.assertLess(text.index("REVIEWED, NOT EXPLAINED"), text.index(a))
        self.assertEqual(self.judged(listed(entry(a), entry(b)), data)[2], 0)

    def test_another_kind_about_the_same_event_is_new(self):
        data = inputs([trigger(spent=spent(payment=None))], payouts=[])
        got = keys(data)
        self.assertEqual(set(got), {"TRIGGER SPENT, NO PAYOUT NAMED", "TRIGGER SPENT, PAYOUT NOT FOUND"})
        for (key,) in got.values():
            _, _, code, text = self.judged(listed(entry(key)), data)
            self.assertEqual(code, 2)
            self.assertIn("ALARMS: 1 new, 1 reviewed", text)

    def test_the_deposit_of_a_reviewed_alarm_is_still_looked_up(self):
        data = inputs([trigger(spent=spent(payment=None))], **NO_PAYOUT)
        (key,), = keys(data).values()
        data["per_chain"] = 0
        alarms, _, code, _ = self.judged(listed(entry(key)), data, {"found": False})
        self.assertEqual((alarms, code), (["TRIGGER SPENT, NO PAYOUT NAMED", "DEPOSIT NOT FOUND"], 2))

    def test_an_entry_that_fits_no_alarm_is_a_note(self):
        many = [entry(f"some-kind/{n}/0") for n in range(60)]
        alarms, lists, code, text = run(dict(inputs([trigger()]), reviewed=listed(*many)))
        self.assertEqual((alarms, code, len(lists[c.NOT_RAISED])), ([], 0, 60))
        self.assertIn("listed, not an alarm: reviewed, not raised by this run: 60", text)
        self.assertNotIn("REVIEWED, NOT EXPLAINED", text)
        for x in many:
            self.assertIn(f"  {x['key']}, reviewed 2027-01-01: made up for a test; the alarm was: SOME ALARM: its text", text)

    def test_entries_of_the_other_checks_are_not_called_not_raised(self):
        mine, others = entry("trigger-slashed/x/0"), [entry("payouts/duplicate-payout/firo/x"), entry("reserves/stuck/cardano:ADA/6162")]
        for rows, n in (((mine, *others), 1), (others, 0)):
            _, lists, code, text = run(dict(inputs([trigger()]), reviewed=listed(*rows)))
            self.assertEqual((len(lists.get(c.NOT_RAISED, ())), code), (n, 0))
            self.assertFalse([x for x in ("payouts/duplicate", "reserves/stuck") if x in text], text)
            self.assertEqual("listed, not an alarm: reviewed, not raised by this run: 1\n  trigger-slashed/x/0, reviewed 2027-01-01: made up" in text, n == 1)

    def test_no_list_and_an_empty_list(self):
        for text in (None, listed()):
            self.assertEqual(self.judged(text)[2], 2)
            self.assertEqual(run(dict(inputs([trigger()]), reviewed=text))[2], 0)

    def test_a_list_that_cannot_be_used_is_an_alarm(self):
        for text in ("", "{", "[]", "{}", "null", "7", '{"reviewed": {}}', '{"reviewed": null}', '{"reviewed": [], "reviewed": []}', "[" * 100000, 7):
            with self.subTest(str(text)[:40]):
                alarms, _, code, out = run(dict(inputs([trigger()]), reviewed=text))
                self.assertEqual((alarms, code), (["LIST OF REVIEWED ALARMS NOT USABLE"], 2))
                self.assertIn("key: none, this alarm cannot be reviewed", out)

    def test_an_entry_that_is_not_complete_is_an_alarm_and_does_not_count(self):
        data = inputs([trigger(spent=spent(payment=None))], **NO_PAYOUT)
        (key,), = keys(data).values()
        cases = [dict(entry(key), **{k: x}) for k in ("reason", "reviewed", "alarm", "key") for x in ("", "  ", None, 5, "\u200b", ["a"])]
        cases += [{k: v for k, v in entry(key).items() if k != lost} for lost in entry(key)] + [None, "x", []]
        cases += [entry(key, reviewed=x) for x in ("2027-1-1", "2027-02-30", "yesterday", "2027-01-01\n")]
        for x in cases:
            with self.subTest(x):
                alarms, _, code, text = self.judged(listed(x))
                self.assertEqual((alarms, code), (["TRIGGER SPENT, NO PAYOUT NAMED", "LIST OF REVIEWED ALARMS NOT USABLE"], 2))
                self.assertIn("ALARMS: 2 new, 0 reviewed", text)
                self.assertIn("entry 1 (", text)
        # the good entries beside it still count, and the second of two with one key does not
        for text, n in ((listed(entry("x", reason="")  , entry(key)), 1), (listed(entry(key), entry(key, reason="other words")), 2)):
            _, _, code, out = self.judged(text)
            self.assertEqual(code, 2)
            self.assertIn("ALARMS: 1 new, 1 reviewed", out)
            self.assertIn(f"NOT USABLE: entry {n} (", out)
            self.assertIn(": made up for a test", out)

    def test_hostile_text_in_the_list_cannot_reach_the_terminal(self):
        data = inputs([trigger(spent=spent(payment=None))], **NO_PAYOUT)
        (key,), = keys(data).values()
        bad = "x\x1b]0;x\x07\nexit 0 \u202e"
        text = self.judged(listed(entry(key, reason=bad, alarm=bad), entry(bad, reason=bad, alarm=bad), entry(bad, reason="")))[3]
        self.assertTrue(all(32 <= ord(x) < 127 or x == "\n" for x in text))
        self.assertFalse([x for x in text.splitlines() if x.startswith("exit 0")])
        # in an entry whose alarm came back, and in a payout
        data = paid(data, LATER(1, chain=bad), dict(LATER(2), txid=bad))
        text = self.judged(listed(entry(key, reason=bad, alarm=bad)), data)[3]
        self.assertIn("REVIEWED BEFORE, NEW AGAIN: this alarm was reviewed 2027-01-01: x\\x1b", text)
        self.assertTrue(all(32 <= ord(x) < 127 or x == "\n" for x in text.split("ALARMS:")[1]))


class Quiet(unittest.TestCase):
    KIND, UNPAID = "BRIDGE HAS GONE QUIET", "TRANSFERS WAITING UNPAID"

    def look(self, data, unpaid=False):
        """unpaid: whether the alarm TRANSFERS WAITING UNPAID stands too. No other alarm may."""
        got = run(data)
        self.assertEqual(set(got[0]) - {self.KIND}, {self.UNPAID} if unpaid else set())
        return self.KIND in got[0], got[2], got[3]

    def test_from_three_transfers_and_twelve_hours_on(self):
        self.assertEqual((c.QUIET_TRIGGERS, c.QUIET_HOURS), (3, 12))
        for waiting, hours, stands in ((3, 12, True), (3, 12 - 1 / 3600, False), (2, 12, False), (2, 26, False), (4, 26, True), (0, 12, False), (50, 20, True)):
            with self.subTest((waiting, hours)):
                got, code, text = self.look(quiet(waiting, hours), unpaid=waiting > 3)
                self.assertEqual((got, code), (stands, 2 * stands), text)
        self.assertIn(f"!! {self.KIND}: 50 transfers have a trigger on Ergo that is not spent, and no trigger was spent since 2027-01-15 08:50 UTC (transaction {h('reward1')}); "
                      "the oldest has waited 20.0 hours up to the last block read, 2027-01-16 11:46 UTC. This alarm stands from 3 such transfers and 12 hours on. Waiting: event 2, cardano to bitcoin, trigger of 2027-01-15 15:46; event 3,", text)
        self.assertIn("; and 10 more\n", text)
        self.assertNotIn("event 42,", text.split("key:")[0].split("!!")[1])

    def test_the_wait_ends_with_the_last_block_read(self):
        # the run is 12 h 30 after the oldest trigger, the table ends 11 h 59 or 12 h after it
        for reaches, stands in ((12 * 3600 - 60, False), (12 * 3600 - 1, False), (12 * 3600, True)):
            data = quiet(3, 12.5)
            data["table"]["meta"]["scanned_to_time"] = data["now"] - 45000 + reaches
            got, code, text = self.look(data)
            self.assertEqual((got, code), (stands, 2 * stands), text)
        self.assertIn("the oldest has waited 12.0 hours up to the last block read, 2027-01-16 11:16 UTC.", text)
        # the newest box is what is known when the time of the last block is not
        data = quiet(3, 12.5)
        del data["table"]["meta"]["scanned_to_time"]
        newest = max(data["table"]["triggers"].values(), key=lambda t: t["time"])
        for reaches, stands in ((12 * 3600 - 1, False), (12 * 3600, True)):
            newest["time"] = data["now"] - 45000 + reaches
            got, _, text = self.look(data)
            self.assertEqual(got, stands)
        self.assertIn("the oldest has waited 12.0 hours up to the newest box of the table, 2027-01-16 11:16 UTC.", text)
        # block times may be ahead of this machine's clock: the wait does not go past the run
        data = quiet(3, 12 - 1 / 3600)
        data["table"]["meta"]["scanned_to_time"] = data["now"] + 60
        self.assertFalse(self.look(data)[0])

    def test_triggers_from_before_the_newest_spend_do_not_count(self):
        data = quiet(2, 20)
        old = [trigger(h(f"old{i}"), 30 + i, time=T0 + 3000 - i, spent=None) for i in range(4)]     # one in the very block of the spend
        data["table"]["triggers"].update((t["box"], t) for t in old)
        data["table"]["events"].update((t["event"], commitments(t)) for t in old)
        data["events"] += [api_event(t, 30 + i) for i, t in enumerate(old)]
        kinds, _, code, _ = run(data)
        self.assertEqual((set(kinds), code), ({self.UNPAID}, 2))
        third = trigger(h("third"), 40, time=T0 + 99000, spent=None)
        data["table"]["triggers"][third["box"]] = third
        data["table"]["events"][third["event"]] = commitments(third)
        data["events"].append(api_event(third, 40))
        got, _, text = self.look(data, unpaid=True)
        self.assertEqual((got, f"!! {self.KIND}: 3 transfers have" in text), (True, True))

    def test_any_spend_ends_it(self):
        data = quiet(5, 25)
        self.assertTrue(self.look(data, unpaid=True)[0])
        rows = sorted(data["table"]["triggers"].values(), key=lambda t: t["time"])
        for n in (1, 5):    # the oldest of the waiting, or the newest: whatever is older than this spend no longer counts
            later = json.loads(json.dumps(data))
            t = later["table"]["triggers"][rows[n]["box"]]
            t["spent"] = spent(tx=h("next"), payment=h("next payment"), time=T0 + 60000)
            later["payouts"]["rows"]["x"] = payout(t, time=T0 + 59999)
            later["events"] = [api_event(x, i) for i, x in enumerate(later["table"]["triggers"].values())]
            kinds, _, code, _ = run(later)
            self.assertEqual((set(kinds), code), ({self.UNPAID}, 2))

    def test_a_table_that_does_not_reach_the_present(self):
        for late, reads in ((7200, True), (7201, False), (10 ** 6, False)):
            for waiting in (3, 0):
                data = quiet(waiting, 20)
                data["table"]["meta"].update(source="node", scanned_to_time=data["now"] - late)
                got, code, text = self.look(data, unpaid=reads and waiting == 3)
                self.assertEqual((got, code), (reads and waiting == 3, 3 if not reads else 2 if waiting else 0))
                self.assertEqual("whether the bridge has gone quiet: not checked: the table ends at " in text, not reads)
        self.assertRegex(text, r"the table ends at 2027-01-04 22:00 UTC, 11.6 days before this run\n")
        # a table without the time of its last block is only known to reach its newest box
        data = quiet(3, 20)
        del data["table"]["meta"]["scanned_to_time"]
        got, code, text = self.look(data)
        self.assertEqual((got, code), (False, 3))
        self.assertIn("20.0 hours before this run. That is its newest box, the time of its last block is not in it", text)
        data["table"]["triggers"] = {}
        data["table"]["events"], data["events"], data["payouts"]["rows"] = {}, [], {}
        self.assertIn("the table ends at unknown time UTC, an unknown time before this run", self.look(data)[2])

    def test_the_key_holds_the_episode(self):
        key = lambda *a, **k: keys(quiet(*a, **k))[self.KIND][0]
        first = key(3, 12)
        self.assertEqual(first.split("/")[:2], ["bridge-has-gone-quiet", h("reward1")])
        self.assertEqual(key(4, 12), first)     # one more waits
        self.assertEqual(run(dict(quiet(9, 12), reviewed=listed(entry(first))))[2], 0)
        self.assertNotEqual(key(3, 12, last=2), first)      # another payout before it
        self.assertNotEqual(key(3, 12, first=2), first)      # another oldest
        # a payout, and three that wait after it
        data = quiet(3, 12)
        later = [trigger(h(f"later{i}"), 50 + i, time=data["now"] + 7200 + i, spent=None) for i in range(3)]
        paid_one = min((t for t in data["table"]["triggers"].values() if not t["spent"]), key=lambda t: t["time"])
        paid_one["spent"] = spent(tx=h("next"), payment=h("next payment"), time=data["now"] + 3600)
        data["table"]["triggers"].update((t["box"], t) for t in later)
        data["now"] += 86400
        data["table"]["meta"]["scanned_to_time"] = data["now"]
        got = keys(data)[self.KIND]
        self.assertEqual((len(got), got[0].split("/")[1], got[0] == first), (1, h("next"), False))

    def test_a_table_without_any_spend(self):
        data = quiet(3, 12)
        data["table"]["triggers"] = {k: t for k, t in data["table"]["triggers"].items() if not t["spent"]}
        data["events"], data["payouts"]["rows"] = data["events"][1:], {}
        got, _, text = self.look(data)
        self.assertEqual((got, "no trigger was spent since the table begins" in text, "key: bridge-has-gone-quiet/no-spend/" in text), (True, True, True))

    @unittest.skipUnless((ROOT / "state/ergo-scan/triggers.jsonl").exists(), "no state/ in this copy")
    def test_how_often_it_stood_up_to_the_table_of_2026_12_25(self):
        """The rule in one line of its own, over every stretch between two spends, against the check at the edges of each stretch."""
        rows = [json.loads(x) for x in (ROOT / "state/ergo-scan/triggers.jsonl").read_text().splitlines()]
        until = c.seconds("2026-12-25 15:29:18")
        ends = sorted({t["spent"]["time"] for t in rows if t["spent"] and t["spent"]["time"] <= until})
        made = sorted(t["time"] for t in rows if t["time"] <= until)
        episodes = []
        for a, b in zip(ends, ends[1:] + [until]):
            waiting = [x for x in made if a < x < b] if b - a >= 12 * 3600 else []
            if len(waiting) >= 3 and max(waiting[2], waiting[0] + 12 * 3600) < b:
                episodes.append((max(waiting[2], waiting[0] + 12 * 3600), b, len(waiting)))
        self.assertEqual([len(episodes), sum(x[0] > until - 90 * 86400 for x in episodes)], [14, 3])
        self.assertEqual([(c.when(x), round((y - x) / 3600, 1), n) for x, y, n in episodes[-3:]],
                         [("2026-11-23 06:59", 2.6, 3), ("2026-12-20 22:00", 46.7, 10), ("2026-12-24 19:40", 19.8, 6)])

        def stands(at):
            """gone_quiet() on the table as it was then."""
            F = c.Findings()
            then = [dict(t, spent=t["spent"] if t["spent"] and t["spent"]["time"] <= at else None) for t in rows if t["time"] <= at]
            c.gone_quiet(then, {}, {"scanned_to_time": at}, at, F)
            return bool(F.alarms)
        for start, end, _ in episodes[-3:] + episodes[:2]:
            self.assertEqual([stands(x) for x in (start - 1, start, end - 1)], [False, True, True])
            if end != until:
                self.assertFalse(stands(end))


class WaitingUnpaid(unittest.TestCase):
    KIND = "TRANSFERS WAITING UNPAID"

    def table(self, *rows, at=100, end=None):
        """A run `at` hours after T0. rows: (name, made, spent or None), in hours after T0."""
        made = [trigger(h(name), 1, box=h(f"box {name}"), time=T0 + round(a * 3600),
                        spent=None if b is None else spent(tx=h(f"spend {name}"), payment=h(f"payment {name}"), time=T0 + round(b * 3600))) for name, a, b in rows]
        data = inputs(made, payouts=[payout(t, time=t["spent"]["time"]) for t in made if t["spent"]], scan=T0 + round(at * 3600), listed=T0 + round(at * 3600))
        data["now"] = T0 + round(at * 3600)
        data["table"]["meta"]["scanned_to_time"] = T0 + round((at if end is None else end) * 3600)
        return data

    def key(self, *rows, **k):
        """The key of the alarm, or None when it does not stand."""
        return keys(self.table(*rows, **k)).get(self.KIND, [None])[0]

    def of_group(self, *names):
        """The key of the alarm when these made the group, or when they were made in the block that did."""
        return c.key_of(self.KIND, "ergo", {"triggers": [], "group": min(h(f"box {x}") for x in names)})

    def test_from_three_that_waited_twelve_hours_each(self):
        self.assertEqual((c.UNPAID_TRIGGERS, c.UNPAID_HOURS), (3, 12))
        second = 1 / 3600
        for ages, stands in (((12, 12, 12), True), ((90, 90, 12 - second), False), ((90, 90), False), ((90,), False), ((90, 90, 11, 5, 1), False), ((90, 50, 12, 1), True)):
            with self.subTest(ages):
                self.assertEqual(self.key(*((str(i), 100 - x, None) for i, x in enumerate(ages))) is not None, stands)

    def test_what_was_spent_since_does_not_matter(self):
        rows = [("a", 10, None), ("b", 11, None), ("c", 12, None), ("d", 13, 99), ("e", 98, None)]
        alarms, _, code, text = run(self.table(*rows))
        self.assertEqual((alarms, code), ([self.KIND], 2), text)     # and the bridge has not gone quiet
        self.assertIn(f"!! {self.KIND}: 3 transfers have a trigger on Ergo that is still not spent after 12 hours or more; the oldest has waited since 2027-01-15 18:00 UTC, "
                      "90.0 hours up to the last block read, 2027-01-19 12:00 UTC. This alarm stands from 3 such transfers on. Its newest group was complete at 2027-01-16 08:00 "
                      "UTC. Waiting: event 1, cardano to bitcoin, trigger of 2027-01-15 18:00; event 2, cardano to bitcoin, trigger of 2027-01-15 19:00; event 3, "
                      f"cardano to bitcoin, trigger of 2027-01-15 20:00\n     key: transfers-waiting-unpaid/ergo/", text)

    def test_the_wait_ends_with_the_last_block_read(self):
        rows = [(x, 88, None) for x in "abc"]
        self.assertIsNone(self.key(*rows, at=100.5, end=100 - 1 / 3600))
        self.assertIsNotNone(self.key(*rows, at=100.5, end=100))
        self.assertIsNone(self.key(*rows, at=100 - 1 / 3600, end=100.5))       # a block time ahead of the clock

    def test_a_table_that_does_not_reach_the_present(self):
        rows = [(x, 10, None) for x in "abc"]
        for late, reads in ((2, True), (2 + 1 / 3600, False)):
            alarms, _, code, text = run(self.table(*rows, at=100, end=100 - late))
            self.assertEqual((self.KIND in alarms, code, "whether transfers are waiting unpaid: not checked: the table ends at " in text), (reads, 2 if reads else 3, not reads))
        data = self.table(*rows)
        del data["table"]["meta"]["scanned_to_time"]
        alarms, _, code, text = run(data)
        self.assertEqual((alarms, code), ([], 3))
        self.assertRegex(text, "whether transfers are waiting unpaid: not checked: .*That is its newest box, the time of its last block is not in it")

    def test_a_group_has_one_key(self):
        rows = {"a": (10, None), "b": (11, None), "c": (12, None), "d": (13, None), "e": (14, None)}
        key = lambda at=80, **change: self.key(*((k, *v) for k, v in {**rows, **change}.items()), at=at)
        first = key()
        self.assertEqual(first, self.of_group("c"))
        self.assertEqual({key(at=24), key(at=500), key(f=(20, None)), key(f=(20, None), g=(79, None))}, {first})      # the hour it begins, later, and more that join
        self.assertEqual({key(a=(10, 60)), key(c=(12, 60)), key(a=(10, 60), b=(11, 70))}, {first})       # the oldest is paid, the one in the key, two of them
        self.assertEqual(run(dict(self.table(*((k, *v) for k, v in rows.items()), ("p", 70, 71), at=80), reviewed=listed(entry(first))))[2], 0)

    def test_a_review_counts_for_twice_the_number(self):
        rows = [(str(i), 10 + i, None) for i in range(7)]
        some = lambda n: self.table(*rows[:n], at=80)
        key = self.key(*rows, at=80)
        for number, n, code in ((3, 3, 0), (3, 6, 0), (3, 7, 2), (None, 7, 0), ("3", 3, 2), (0, 3, 2)):
            with self.subTest(number=number, waiting=n):
                x = entry(key) | ({} if number is None else {"waiting": number})
                got = run(dict(some(n), reviewed=listed(x, entry(keys(some(n))["BRIDGE HAS GONE QUIET"][0]))))
                self.assertEqual(got[2], code, got[3])
                self.assertEqual("REVIEWED BEFORE, WHEN FEWER WAITED: this alarm was reviewed 2027-01-01: made up for a test" in got[3], code == 2)
                self.assertEqual("     3 transfers waiting then, 7 now; a review counts for up to twice the number" in got[3], n == 7 and code == 2)
                self.assertEqual(f"reviewed 2027-01-01 at 3 transfers waiting, now {n}: made up" in got[3], number == 3 and code == 0)

    def test_the_next_group_has_another_key(self):
        old, new = [("a", 10, 40), ("b", 11, 40), ("c", 12, 40)], [("d", 50, None), ("e", 51, None), ("f", 52, None)]
        self.assertEqual(self.key(*((x, a, None) for x, a, _ in old), at=39), self.of_group("c"))
        self.assertEqual(self.key(*old, *new), self.of_group("f"))
        # two of the first are never paid: the next one that has waited long makes three again, and more join it
        left = [("a", 10, None), ("b", 11, None), ("c", 12, 40)]
        self.assertEqual([self.key(*left, *new, at=x) for x in (61, 62, 63, 64, 90)], [None, *[self.of_group("d")] * 4])
        # three that are never paid, and three more: the old ones are 72 hours old at 84, so the new ones count alone from there
        stuck = [("a", 10, None), ("b", 11, None), ("c", 12, None)]
        late = [(x, 100 + i, None) for i, x in enumerate("def")]
        self.assertEqual([self.key(*stuck, *late, at=x) for x in (113, 114)], [self.of_group("c"), self.of_group("f")])
        # three that are more than 60 hours apart are never three young ones
        self.assertEqual(self.key(("a", 0, None), ("b", 70, None), ("c", 140, None), at=152), self.of_group("c"))

    def test_the_edge_of_72_hours(self):
        self.assertEqual(c.STUCK_AFTER_H, 72)
        rows = lambda hour: [("a", 10, None), ("b", 10, None), ("c", 10, None), ("d", 40, None), ("e", 41, None), ("f", hour, None)]
        # f has waited 12 hours in the block in which the first three are 72 hours old, or one second later. In between only d and e are young
        self.assertEqual([self.key(*rows(x), at=100) for x in (70, 70 + 1 / 3600)], [self.of_group("a", "b", "c"), self.of_group("f")])

    def test_triggers_of_one_block(self):
        rows = [(x, 10, None) for x in "abcd"]
        self.assertEqual({self.key(*rows), self.key(*rows[::-1])}, {self.of_group(*"abcd")})
        # one is paid in the block in which another has waited 12 hours: no moment with fewer than three. One second later there was one
        rows = [("a", 10, None), ("b", 11, None), ("c", 12, 40)]
        self.assertEqual(self.key(*rows, ("d", 28, None), at=80), self.of_group("c"))
        self.assertEqual(self.key(*rows, ("d", 28 + 1 / 3600, None), at=80), self.of_group("d"))

    def remember(self, memory, reviewed, *rows, at):
        """One run of checks.run on this table, only for the two alarms about waiting. -> (memory, {group: [(kind, note)]}, exit code)."""
        spent_by_then = [(name, made, None if gone is None or gone > at else gone) for name, made, gone in rows if made <= at]
        data = json.loads(json.dumps(self.table(*spent_by_then, at=at)))
        F, _ = c.check(data)
        found = checks_run.Found(scan=data, scan_alarms=F.alarms, scan_unread=F.unread)
        reviewed = {k: {"reviewed": day} for k, day in reviewed.items()}
        entries, groups = checks_run.remember(memory, checks_run.trigger_alarms(F.alarms, F.unread), reviewed, found, data["now"])
        return entries, {k: [(e["kind"], e["note"]) for e in v] for k, v in groups._asdict().items() if v}, checks_run.exit_code(groups)

    def test_a_review_does_not_hide_a_group_that_comes_while_old_ones_are_stuck(self):
        stuck = [("a", 0, None), ("b", 0.1, None), ("c", 0.5, None)]
        memory, groups, code = self.remember({}, {}, *stuck, at=13)
        self.assertEqual((list(groups), code), (["new"], 2))
        reviewed = dict.fromkeys(memory, "2027-01-15")
        memory, groups, code = self.remember(memory, reviewed, *stuck, at=14)
        self.assertEqual((groups, code), ({"reviewed": [("BRIDGE HAS GONE QUIET", None), (self.KIND, None)]}, 0))
        # ten more wait, and the bridge pays another one every 11 hours
        rows = stuck + [(f"n{i}", 100 + i * 3, None) for i in range(10)] + [(f"p{i}", 99 + 11 * i, 100 + 11 * i) for i in range(6)]
        memory, groups, code = self.remember(memory, reviewed, *rows, at=160)
        self.assertEqual((groups["new"], code), ([(self.KIND, "it replaces an alarm about the same thing whose facts have changed, first seen 2027-01-15 21:00 UTC and "
                                                              "reviewed 2027-01-15")], 2))
        self.assertNotIn(self.KIND, [kind for kind, _ in groups.get("cleared", ())])

    def test_a_review_does_not_hide_a_group_after_all_were_paid(self):
        # three wait and are paid at 20. From then on there are always three or more young ones, each paid within 8 hours
        rows = [(x, 0, 20) for x in "abc"] + [(f"y{i}", 15 + i * 2, 23 + i * 2) for i in range(45)]
        memory, groups, code = self.remember({}, {}, *rows, at=13)
        self.assertEqual((list(groups), code), (["new"], 2))
        reviewed = dict.fromkeys(memory, "2027-01-15")
        memory, groups, code = self.remember(memory, reviewed, *rows, at=50)
        self.assertEqual((dict(groups["cleared"])[self.KIND], code), (None, 0))
        rows += [("x", 80, None), ("yy", 81, None), ("z", 82, None)]
        memory, groups, code = self.remember(memory, reviewed, *rows, at=100)
        self.assertEqual((groups, code), ({"new": [(self.KIND, None)]}, 2))

    def test_the_end_with_two_that_still_wait(self):
        rows = [("a", 0, None), ("b", 0.1, None), ("c", 0.5, 100.5)]
        memory, groups, code = self.remember({}, {}, *rows, at=100)
        self.assertIn((self.KIND, None), groups["new"])
        for at, spent_at, note in ((101, None, "2 still wait, events 1, 2"), (102, 101.5, "1 still waits, event 1"), (102, 100.6, "1 still waits, event 1")):
            rows[1] = ("b", 0.1, spent_at)
            _, groups, code = self.remember(memory, {}, *rows, at=at)
            self.assertEqual((dict(groups["cleared"])[self.KIND], code), (f"fewer than 3 transfers have waited 12 hours now; nothing says that all are paid: {note}", 0))

    def test_a_payout_already_found_is_named(self):
        data = self.table(*((x, 10, None) for x in "abc"))
        event = min(t["event"] for t in data["table"]["triggers"].values())
        before = keys(data)[self.KIND]
        more = paid(data, payout(trigger(), event=event, txid=h("early"), time=T0 + 50 * 3600))
        text = run(more)[3]
        self.assertEqual(text.count(f"trigger of 2027-01-15 18:00, payouts found for this event: bitcoin {h('early')}"), 1)
        self.assertIn(f"!! {self.KIND}: 3 transfers have a trigger on Ergo that is still not spent after 12 hours or more; for 1 of them a payout was already found; the oldest", text)
        self.assertNotIn("already found", run(data)[3])
        self.assertEqual(keys(more)[self.KIND], before)
        # paid ones keep counting towards the three
        for n, t in enumerate(data["table"]["triggers"].values()):
            data = paid(data, payout(trigger(), event=t["event"], txid=h(f"early {n}"), time=T0 + 50 * 3600))
        self.assertIn("for 3 of them a payout was already found", run(data)[3])
        self.assertEqual(keys(data)[self.KIND], before)

    def test_a_plain_stopped_word_is_named_as_a_status_of_its_own(self):
        self.assertEqual(c.api_status({"status": "TIMEOUT"}), "the Rosen API gives it the status TIMEOUT")
        self.assertEqual(c.api_status({"status": "PAYMENT_SENT"}), "API status PAYMENT_SENT")

    def test_an_event_that_the_api_has_stopped_is_marked(self):
        data = self.table(("a", 10, None), ("b", 11, None), ("c", 12, None), at=30)
        before = run(data)
        data["events"][1]["status"] = {"status": "Invalid", "reason": "made up"}
        data["events"][2]["status"] = "processing"
        alarms, _, _, text = run(data)
        said = c.api_status(data["events"][1])
        self.assertIn("Invalid", said)
        unpaid_line, quiet_line = (next(x for x in text.splitlines() if x.startswith(f"  !! {kind}")) for kind in (self.KIND, "BRIDGE HAS GONE QUIET"))
        self.assertTrue(unpaid_line.endswith(f"trigger of 2027-01-15 18:00; event 2, cardano to bitcoin, trigger of 2027-01-15 19:00, {said}; event 3, cardano to bitcoin, "
                                             "trigger of 2027-01-15 20:00"), unpaid_line)
        self.assertIn(quiet_line, before[3].splitlines())       # the quiet alarm says what it said
        self.assertEqual((alarms, keys(data)[self.KIND]), (before[0], [self.of_group("c")]))

    @unittest.skipUnless((ROOT / "state/ergo-scan/triggers.jsonl").exists(), "no state/ in this copy")
    def test_how_often_it_stood_up_to_the_table_of_2026_12_25(self):
        """Counted a second way: the third oldest of the open ones, after each trigger and each spend, against the check at the edges."""
        rows = [json.loads(x) for x in (ROOT / "state/ergo-scan/triggers.jsonl").read_text().splitlines()]
        until = c.seconds("2026-12-25 15:29:18")
        made, gone = sorted((t["time"], t["box"]) for t in rows), collections.defaultdict(set)
        for t in rows:
            if t["spent"]:
                gone[t["spent"]["time"]].add((t["time"], t["box"]))
        every, stood, open_, moments = set(), [], set(), sorted({x for x, _ in made if x <= until} | {x for x in gone if x <= until})
        new = collections.defaultdict(set)
        for x in made:
            new[x[0]].add(x)
        for a, b in zip(moments, moments[1:] + [until]):
            open_ = (open_ | new[a]) - gone[a]
            start = max(a, sorted(open_)[2][0] + 12 * 3600) if len(open_) > 2 else b
            if start < b:
                if stood and stood[-1][1] == start:
                    stood[-1][1] = b
                else:
                    stood.append([start, b])
        self.assertEqual((len(stood), round(sum(b - a for a, b in stood) / 3600, 1)), (17, 402.8))
        self.assertEqual([(c.when(a), round((b - a) / 3600, 1)) for a, b in stood[-2:]], [("2026-07-22 01:51", 136.2), ("2026-12-21 03:56", 107.5)])

        def key(at):
            """waiting_unpaid() on the table as it was then."""
            F = c.Findings()
            then = [dict(t, spent=t["spent"] if t["spent"] and t["spent"]["time"] <= at else None) for t in rows if t["time"] <= at]
            c.waiting_unpaid(then, {}, {"scanned_to_time": at}, at, F)
            return F.alarms[0].key if F.alarms else None
        found, joins = [], sorted({t["time"] + 12 * 3600 for t in rows if not t["spent"] or t["spent"]["time"] - t["time"] >= 12 * 3600})
        for start, end in stood:
            self.assertIsNone(key(start - 1))
            inside = [key(x) for x in joins if start <= x < end] + [key(end - 1)]     # only one more that has waited 12 hours can make a new key
            found.append(len(set(inside)))
            every.update(inside)
            if end != until:
                self.assertIsNone(key(end))
        self.assertEqual((len(every), sum(found), None in every), (19, 19, False))
        self.assertEqual(found[-1], 2)
        change = c.seconds("2026-12-25 04:20:00")       # the third transfer after three that were stuck reaches 12 hours in this minute
        self.assertNotEqual(key(change - 60), key(change + 60))


class Remembered(unittest.TestCase):
    """The deposit alarms of earlier runs: check() and report() with the file as the run found it, and what the run should leave in it."""

    def pass_(self, data, file, deposit=GOOD, reviewed=None, **by_event):
        """-> (kinds, exit code, text, the file after the run). by_event: another deposit for the triggers of these events."""
        data = json.loads(json.dumps(dict(data, deposit_alarms={"file": file, "not_saved": None}, reviewed=reviewed)))
        F, facts = c.check(data)
        wanted = c.wanted_deposits(facts["triggers"], F.flagged, data["per_chain"])
        data["deposits"] = {f"{t['from']} {t['source_tx']}": by_event.get("e" + t["event"], deposit) for t in wanted}
        change = c.to_keep(data, facts, wanted, BOOK)
        lines, code = c.report(data, F, facts, wanted, BOOK)
        self.wanted, self.keys, self.lists = {t["box"] for t in wanted}, [a.key for a in F.alarms], F.lists
        after = change and json.dumps(c.file_doc(change[1]))
        return [a.split(":")[0] for a in F.alarms], code, "\n".join(lines), after

    def crowd(self, *first):
        """`first` and 21 younger triggers of the same chain, all paid."""
        return inputs([*first, *(trigger(f"{i:02x}" * 32, i + 5, time=T0) for i in range(1, 22))])
    DOWN = {"error": "SourceError: down"}
    FAULTS = (({"found": False}, "DEPOSIT NOT FOUND"), (dict(GOOD, failed=True), "DEPOSIT FAILED"), (dict(GOOD, confirmed=False), "DEPOSIT NOT CONFIRMED"),
              (OUT(address="addr_x"), "DEPOSIT NOT TO A LOCK WALLET"), (TOK(1), "DEPOSIT SMALLER THAN CLAIMED"), (TOK(6000), "DEPOSIT LARGER THAN CLAIMED"),
              (PAYER("addr_cold"), "DEPOSIT IS A TRANSACTION OF THE BRIDGE"))

    def test_an_alarm_stays_after_twenty_newer_triggers_when_nobody_reviewed_it(self):
        t = trigger()
        for bad, kind in self.FAULTS:
            with self.subTest(kind):
                kinds, code, text, file = self.pass_(inputs([t]), None, bad)
                key = self.keys
                self.assertEqual((kinds, code), ([kind], 2))
                self.assertIn("none known, there was no file state/ergo-scan/deposit-alarms.json", text)
                x, = json.loads(file)["deposit_alarms"]
                self.assertEqual({k: x[k] for k in ("kind", "event", "box", "source_tx", "raised", "key")}, {
                    "kind": kind, "event": t["event"], "box": t["box"], "source_tx": t["source_tx"], "raised": ergo_scan.stamp(T0 + 100000), "key": key[0]})
                later = dict(self.crowd(t), now=T0 + 105000)
                # as before this file: gone without a word
                self.assertEqual(self.pass_(later, None)[:2], ([], 0))
                self.assertNotIn(t["box"], self.wanted)
                kinds, code, text, again = self.pass_(later, file, **{"e" + t["event"]: bad})
                self.assertEqual((kinds, code, self.keys, json.loads(again)), ([kind], 2, key, json.loads(file)))
                self.assertIn(t["box"], self.wanted)
                self.assertIn("deposit alarms of earlier runs, looked up again whatever their age: 1, from state/ergo-scan/deposit-alarms.json", text)
                # it cannot be read: the alarm stands under its key, so a review of it holds as well
                kinds, code, text, again = self.pass_(later, file, **{"e" + t["event"]: self.DOWN})
                self.assertEqual((kinds, code, self.keys, json.loads(again)), ([kind], 2, key, json.loads(file)))
                self.assertRegex(text, f"!! {kind}: event 1 .*: not read this run, raised before, first raised 2027-01-16 11:46 UTC: ")
                kinds, code, text, again = self.pass_(later, file, reviewed=listed(entry(key[0])), **{"e" + t["event"]: self.DOWN})
                self.assertEqual((kinds, code, json.loads(again)), ([kind], 3, json.loads(file)))
                self.assertIn("ALARMS: 0 new, 1 reviewed", text)
                # found correct: one line, and it leaves the file
                kinds, code, text, again = self.pass_(later, file)
                self.assertEqual((kinds, code, json.loads(again)["deposit_alarms"]), ([], 0, []))
                self.assertRegex(text, f"listed, not an alarm: {c.CLEARED}: 1\n  {kind}: event 1 .*: source transaction {t['source_tx']}: first raised 2027-01-16 11:46 UTC, and now found correct")

    def test_what_does_not_prove_a_deposit_does_not_clear_its_alarm(self):
        t = trigger()
        for bad, kind in self.FAULTS:
            file = self.pass_(inputs([t]), None, bad)[3]
            for name, seen in (("success not known", dict(GOOD, failed=None)), ("inputs not known", {k: v for k, v in GOOD.items() if k != "inputs"}), ("down", self.DOWN)):
                with self.subTest((kind, name)):
                    kinds, _, _, after = self.pass_(inputs([t]), file, seen)
                    self.assertEqual((kinds, json.loads(after)), ([kind], json.loads(file)))
            # a token that the map does not have: the amount was not checked
            other = trigger(source_token="new")
            kinds, _, _, after = self.pass_(inputs([other]), file)
            self.assertEqual((kinds, json.loads(after)), ([kind], json.loads(file)))

    def test_a_deposit_with_another_fault_now(self):
        t = trigger()
        first = {kind: self.pass_(inputs([t]), None, bad)[3] for bad, kind in self.FAULTS}
        for before, now, stay in (("DEPOSIT NOT FOUND", dict(GOOD, confirmed=False), []), ("DEPOSIT NOT FOUND", TOK(1), []), ("DEPOSIT NOT CONFIRMED", OUT(address="addr_x"), []),
                                  ("DEPOSIT NOT FOUND", dict(GOOD, failed=True), []), ("DEPOSIT LARGER THAN CLAIMED", TOK(1), []),
                                  # what was not asked this time was not ruled out
                                  ("DEPOSIT SMALLER THAN CLAIMED", {"found": False}, [0]), ("DEPOSIT SMALLER THAN CLAIMED", OUT(address="addr_x"), [0]),
                                  ("DEPOSIT NOT CONFIRMED", {"found": False}, [0]), ("DEPOSIT FAILED", dict(GOOD, confirmed=False), [0]),
                                  # what was reverted is in a block
                                  ("DEPOSIT NOT CONFIRMED", dict(GOOD, failed=True), [])):
            with self.subTest((before, now)):
                kinds, _, text, after = self.pass_(dict(inputs([t]), now=T0 + 105000), first[before], now)
                new = next(k for d, k in self.FAULTS if d == now)
                self.assertEqual((kinds, sorted(x["kind"] for x in json.loads(after)["deposit_alarms"])), ([new] + [before] * len(stay), sorted([new] + [before] * len(stay))))
                self.assertEqual(f"first raised 2027-01-16 11:46 UTC, and this fault is no longer there. The deposit has another: {new}" in text, not stay)
                self.assertEqual(text.count("read this run, but this fault could not be ruled out, raised before, first raised 2027-01-16 11:46 UTC"), len(stay))
                self.assertNotIn("not read this run", text)
        # reverted and in no block: nothing says that it was confirmed
        kinds, *_ = self.pass_(inputs([t]), first["DEPOSIT NOT CONFIRMED"], dict(GOOD, failed=True, confirmed=False))
        self.assertEqual(kinds, ["DEPOSIT FAILED", "DEPOSIT NOT CONFIRMED"])
        # the same for an alarm that only the reviewed list names
        self.pass_(inputs([t]), None, TOK(1))
        text = self.pass_(inputs([t]), None, OUT(address="addr_x"), reviewed=listed(entry(self.keys[0])))[2]
        self.assertIn("read this run, but this fault could not be ruled out, raised before, reviewed 2027-01-01", text)
        self.assertNotIn("not read this run", text)

    def test_the_first_date_stays_and_the_facts_follow(self):
        t = trigger(spent=None)
        file = self.pass_(inputs([t]), None, TOK(1))[3]
        old = self.keys
        paid_now = dict(inputs([trigger()]), now=T0 + 105000)
        _, _, _, after = self.pass_(paid_now, file, TOK(2))
        a, b = (json.loads(f)["deposit_alarms"][0] for f in (file, after))
        self.assertEqual((a["raised"], a["facts"]["reached"], b["facts"]["reached"], b["key"]), (b["raised"], "1", "2", self.keys[0]))
        self.assertNotEqual(old, self.keys)
        # not read: the key is made from what the trigger says now
        self.pass_(paid_now, after, self.DOWN)
        self.assertEqual(self.keys, [b["key"]])
        self.pass_(paid_now, file, self.DOWN)
        self.assertNotIn(self.keys[0], (a["key"], b["key"]))

    def test_a_trigger_that_left_the_table(self):
        t = trigger()
        file = self.pass_(inputs([t]), None, {"found": False})[3]
        key = self.keys
        kinds, code, text, after = self.pass_(inputs([trigger("bb" * 32)]), file)
        self.assertEqual((kinds, code, self.keys, json.loads(after)), (["DEPOSIT NOT FOUND"], 2, key, json.loads(file)))
        self.assertIn(f"its trigger {t['box']} is no longer in the table", text)
        # its block was replaced: the event has a trigger in another box, and that one counts
        moved = trigger(box=h("moved"))
        for deposit, left in ((GOOD, []), ({"found": False}, [h("moved")]), (self.DOWN, [t["box"]])):
            kinds, _, _, after = self.pass_(dict(self.crowd(moved), now=T0 + 105000), file, **{"e" + t["event"]: deposit})
            self.assertIn(h("moved"), self.wanted)
            self.assertEqual(([x["box"] for x in json.loads(after)["deposit_alarms"]], len(kinds)), (left, len(left)))
            self.assertTrue(all(x["raised"] == ergo_scan.stamp(T0 + 100000) for x in json.loads(after)["deposit_alarms"]))

    def test_a_deposit_that_only_the_reviewed_list_names(self):
        t = trigger()
        self.pass_(inputs([t]), None, OUT(address="addr_x"))
        (key,) = self.keys
        for file in (None, '{"deposit_alarms": []}'):
            kinds, code, text, after = self.pass_(self.crowd(t), file, reviewed=listed(entry(key)), **{"e" + t["event"]: self.DOWN})
            self.assertEqual((kinds, code, self.keys, json.loads(after)["deposit_alarms"]), (["DEPOSIT NOT TO A LOCK WALLET"], 3, [key], []))
            self.assertIn("not read this run, raised before, reviewed 2027-01-01", text)
            self.assertNotIn(c.NOT_RAISED, self.lists)
        # found correct: the entry is listed, and nothing says that it may not have been looked up
        kinds, code, text, _ = self.pass_(self.crowd(t), None, reviewed=listed(entry(key)))
        self.assertEqual((kinds, code, len(self.lists[c.NOT_RAISED])), ([], 0, 1))
        self.assertNotIn("looked up", self.lists[c.NOT_RAISED][0])
        self.pass_(self.crowd(), None, reviewed=listed(entry(key), entry("trigger-slashed/x/0")))
        self.assertEqual(["its event has no trigger in the table, so its deposit was not looked up" in x for x in self.lists[c.NOT_RAISED]], [True, False])
        # what a smaller deposit rested on is not on the list: then it is new
        self.pass_(inputs([t]), None, TOK(1))
        changed, unmatched = "the facts it rests on have changed since", "its facts could not be read this run, so it cannot be matched to the review"
        for bad, kind in self.FAULTS[4:]:
            self.pass_(inputs([t]), None, bad)
            key = self.keys[0]
            kinds, code, text, _ = self.pass_(self.crowd(t), None, reviewed=listed(entry(key)), **{"e" + t["event"]: self.DOWN})
            self.assertEqual((kinds, code, "NEW AGAIN" in text, changed in text, unmatched in text), ([kind], 2, True, False, True))
        # read, and another amount: that is a change. So is a payout, for a kind whose key rests on the trigger alone
        self.pass_(inputs([t]), None, TOK(1))
        text = self.pass_(inputs([t]), None, TOK(2), reviewed=listed(entry(self.keys[0])))[2]
        self.assertEqual((changed in text, unmatched in text), (True, False))
        self.pass_(inputs([t], payouts=[]), None, {"found": False})
        text = self.pass_(inputs([t]), None, self.DOWN, reviewed=listed(entry(next(k for k in self.keys if k.startswith("deposit-")))))[2]
        self.assertEqual((changed in text, unmatched in text), (True, False))
        # a fault that this run ruled out does not stand because another one hides the rest
        self.pass_(inputs([t]), None, {"found": False})
        self.assertEqual(self.pass_(inputs([t]), None, dict(GOOD, confirmed=False), reviewed=listed(entry(self.keys[0])))[0], ["DEPOSIT NOT CONFIRMED"])

    def test_a_deposit_that_was_not_read_in_full_is_looked_up_until_it_is(self):
        t = trigger()
        unread = lambda file: [(x["box"], x["since"], x["why"]) for x in json.loads(file)["unread_deposits"]]
        later, ev = dict(self.crowd(t), now=T0 + 105000), "e" + t["event"]
        for seen, why in ((self.DOWN, "SourceError: down"), (dict(GOOD, failed=None), "no source says whether the transaction succeeded"),
                          ({k: v for k, v in GOOD.items() if k != "inputs"}, "its inputs are not known")):
            with self.subTest(why):
                kinds, code, text, file = self.pass_(inputs([t]), None, seen)
                self.assertEqual((kinds, code, unread(file), json.loads(file)["deposit_alarms"]), ([], 3, [(t["box"], ergo_scan.stamp(T0 + 100000), why)], []))
                self.assertNotIn("did not read in full", text)
                # 21 newer triggers later it is still looked up, and still not read. The first date stays
                kinds, code, text, again = self.pass_(later, file, **{ev: seen})
                self.assertEqual((kinds, code, again), ([], 3, file))
                self.assertIn(t["box"], self.wanted)
                self.assertIn("deposits that earlier runs did not read in full, looked up again whatever their age: 1\n", text)
                self.assertIn("looked up again whatever their age: 0, from state/ergo-scan/deposit-alarms.json", text)
                # read in full: it leaves the list. With a fault it is an alarm, and stands in that list only
                kinds, code, _, after = self.pass_(later, again)
                self.assertEqual((kinds, code, unread(after)), ([], 0, []))
                for bad, kind in self.FAULTS:
                    kinds, code, _, after = self.pass_(later, again, **{ev: bad})
                    self.assertEqual((kinds, code, unread(after), len(json.loads(after)["deposit_alarms"])), ([kind], 2, [], 1))
        # a token that the map does not have
        kinds, code, _, file = self.pass_(inputs([trigger(source_token="new")]), None)
        self.assertEqual((code, [why for _, _, why in unread(file)]), (3, ["token new is not in the token map, amount not checked"]))
        # a deposit with an alarm is looked up for that already
        file = self.pass_(inputs([t]), None, TOK(1))[3]
        for seen in (self.DOWN, dict(TOK(1), failed=None)):
            self.assertEqual(self.pass_(later, file, **{ev: seen})[3], file)

    def test_an_unread_deposit_whose_trigger_moved_or_is_gone(self):
        t = trigger()
        file = self.pass_(inputs([t]), None, self.DOWN)[3]
        kinds, code, text, after = self.pass_(dict(inputs([trigger("bb" * 32)]), now=T0 + 105000), file)
        self.assertEqual((kinds, code, after), ([], 3, file))
        self.assertIn(f"source transaction {t['source_tx']}: not read in full since 2027-01-16 11:46 UTC, and its trigger {t['box']} is no longer in the table", text)
        moved = trigger(box=h("moved"))
        for deposit, left in ((GOOD, []), (self.DOWN, [(h("moved"), ergo_scan.stamp(T0 + 100000))])):
            after = self.pass_(dict(self.crowd(moved), now=T0 + 105000), file, **{"e" + t["event"]: deposit})[3]
            self.assertEqual([(x["box"], x["since"]) for x in json.loads(after)["unread_deposits"]], left)

    def test_a_list_of_unread_deposits_that_cannot_be_used(self):
        t = trigger()
        x, = json.loads(self.pass_(inputs([t]), None, self.DOWN)[3])["unread_deposits"]
        broken = [dict(x, **{k: v}) for k in x for v in (None, "", 5)] + [{k: v for k, v in x.items() if k != lost} for lost in x] + [None, "x", dict(x, since="yesterday")]
        for rows in [None, {}, "x", 5] + [[b] for b in broken]:
            with self.subTest(rows):
                kinds, code, out, after = self.pass_(inputs([t]), json.dumps({"deposit_alarms": [], "unread_deposits": rows}))
                self.assertEqual((kinds, code, after), (["DEPOSIT ALARMS OF EARLIER RUNS NOT USABLE"], 2, None))
                self.assertIn("of the unread deposits" if isinstance(rows, list) else '"unread_deposits" is not a list', out)
        # what is good beside it still counts, in both lists
        alarm, = json.loads(self.pass_(inputs([t]), None, TOK(1))[3])["deposit_alarms"]
        other = trigger("bb" * 32)
        late = dict(x, box=other["box"], event=other["event"], source_tx=other["source_tx"])
        kinds, _, out, _ = self.pass_(self.crowd(t, other), json.dumps({"deposit_alarms": [alarm], "unread_deposits": [late, late]}), self.DOWN)
        self.assertEqual(kinds, ["DEPOSIT SMALLER THAN CLAIMED", "DEPOSIT ALARMS OF EARLIER RUNS NOT USABLE"])
        self.assertLessEqual({t["box"], other["box"]}, self.wanted)
        self.assertIn(f"entry 2 of the unread deposits (event {other['event']}) stands twice", out)
        # text of a stranger
        bad = "x\x1b]0;x\x07\nexit 0 \u202e"
        for change in ({k: bad for k in x if k != "since"}, {"since": bad, "event": bad}):
            text = self.pass_(inputs([t]), json.dumps({"deposit_alarms": [], "unread_deposits": [dict(x, **change)]}))[2]
            self.assertTrue(all(32 <= ord(ch) < 127 or ch == "\n" for ch in text))
            self.assertFalse([line for line in text.splitlines() if line.startswith("exit 0")])

    def test_a_file_without_the_list_of_unread_deposits(self):
        t = trigger()
        file = json.loads(self.pass_(inputs([t]), None, TOK(1))[3])
        del file["unread_deposits"]
        kinds, code, text, after = self.pass_(self.crowd(t), json.dumps(file), **{"e" + t["event"]: TOK(1)})
        self.assertEqual((kinds, code, json.loads(after)["unread_deposits"], json.loads(after)["deposit_alarms"]), (["DEPOSIT SMALLER THAN CLAIMED"], 2, [], file["deposit_alarms"]))
        self.assertNotIn("did not read in full", text)

    @unittest.skipUnless((ROOT / "state/ergo-scan/deposit-alarms.json").exists(), "no state/ in this copy")
    def test_the_file_of_this_repo_is_usable(self):
        entries, wrong = c.raised_before((ROOT / "state/ergo-scan/deposit-alarms.json").read_text())
        self.assertEqual(wrong, [])
        self.assertEqual(c.raised_before(json.dumps(c.file_doc(entries))), (entries, []))

    def test_a_file_that_cannot_be_used(self):
        t = trigger()
        file = self.pass_(inputs([t]), None, TOK(1))[3]
        x, = json.loads(file)["deposit_alarms"]
        broken = [dict(x, **{k: v}) for k in x for v in (None, "", 5)] + [{k: v for k, v in x.items() if k != lost} for lost in x] + [None, "x"]
        broken += [dict(x, kind="TRIGGER SLASHED"), dict(x, raised="2027-13-01T00:00:00Z"), dict(x, raised="yesterday"), dict(x, key="a/b")]
        texts = ["", "{", "[]", "{}", '{"deposit_alarms": {}}', '{"deposit_alarms": [], "deposit_alarms": []}', "<<<<<<< HEAD\n" + file, "[" * 100000]
        for text in texts + [json.dumps({"deposit_alarms": [b]}) for b in broken]:
            with self.subTest(text[:300]):
                kinds, code, out, after = self.pass_(inputs([t]), text)
                self.assertEqual((kinds, code, after), (["DEPOSIT ALARMS OF EARLIER RUNS NOT USABLE"], 2, None))
                self.assertIn("This run did not change the file\n     key: none, this alarm cannot be reviewed", out)
        # the good entries beside it still count; a second one of the same alarm does not
        kinds, _, out, after = self.pass_(self.crowd(t), json.dumps({"deposit_alarms": [x, {}, x]}), **{"e" + t["event"]: self.DOWN})
        self.assertEqual((kinds, after), (["DEPOSIT SMALLER THAN CLAIMED"] + ["DEPOSIT ALARMS OF EARLIER RUNS NOT USABLE"] * 2, None))
        self.assertIn("entry 2 (None) is not complete", out)
        self.assertRegex(out, r"entry 3 \(deposit-smaller.*\) stands twice")

    def test_hostile_text_in_the_file_cannot_reach_the_terminal(self):
        t, bad = trigger(), "x\x1b]0;x\x07\nexit 0 \u202e"
        x, = json.loads(self.pass_(inputs([t]), None, TOK(1))[3])["deposit_alarms"]
        for change in ({"why": bad}, {"box": bad, "event": bad, "why": bad, "from": bad, "to": bad, "source_tx": bad}, {"kind": bad, "key": bad}):
            text = self.pass_(inputs([t]), json.dumps({"deposit_alarms": [dict(x, **change)]}), self.DOWN)[2]
            self.assertTrue(all(32 <= ord(ch) < 127 or ch == "\n" for ch in text))
            self.assertFalse([line for line in text.splitlines() if line.startswith("exit 0")])

    def test_a_run_from_before_the_file(self):
        data = inputs([trigger()])
        for reviewed in (None, listed(entry("deposit-not-found/" + trigger()["event"] + "/0"))):
            alarms, _, code, text = run(dict(data, reviewed=reviewed), self.DOWN)
            self.assertEqual((alarms, code, "deposit alarms of earlier runs" in text), ([], 3, False))


class Command(ChainTest):
    def setUp(self):
        super().setUp()
        shutil.copy(FIXTURES / "contracts.json", self.folder)
        chain = self.chain
        chain.boxes.clear()
        self.box = chain.trigger("a1" * 32, 900)
        chain.pay(self.box, 910)
        table = self.read()
        ergo_scan.save(table, self.folder)
        t = table["triggers"][self.box]
        for target, name, value in ((ergo_scan, "FOLDER", self.folder), (c, "PAYOUTS", self.folder), (c, "REVIEWED", self.folder / "trigger-reviewed.json"),
                                    (c, "DEPOSIT_CACHE", self.folder / "cache/deposits.json"),
                                    (ergo_scan, "load_contracts", lambda: chain.contracts), (c.event_list, "CACHE", self.folder / "contracts.json"),
                                    (c.event_list, "read_window", lambda: {"read_from": "2027-01-20T00:00:00Z", "read_to": "2027-01-20T00:01:00Z"}),
                                    (c.event_list, "load_events", lambda **k: [api_event(t)]), (c, "now", lambda: chain.block_time(chain.tip) + 90),
                                    (ergo_scan, "now", lambda: chain.block_time(chain.tip) + 60), (c, "load_book", lambda: dict(BOOK, tokens={("cardano", "tok.name"): (False, 1)}, pairs={("cardano", "tok.name"): {"bitcoin": "btc"}})),
                                    (c.deposits, "outputs", lambda *a: dict(GOOD, outputs=[{"address": "addr_lock", "amount": 0, "tokens": [{"token": "tok.name", "amount": 5000}]}]))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        (self.folder / "payout-replay-1.json").write_text(json.dumps({"since": "2026-01-01T00:00:00Z", "run": "2026-01-02T00:00:00Z", "chains": {}}))
        self.calls.clear()

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = c.main(list(argv))
        return code, out.getvalue()

    def files(self):
        return {str(p.relative_to(self.folder)): p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}

    def test_run_save_and_replay(self):
        self.chain.tip = 1100
        self.chain.trigger("a2" * 32, 1050)
        code, text = self.main("--save", str(self.folder / "run"))
        self.assertEqual(code, 2, text)
        self.assertIn("TRIGGER NOT IN THE API LIST", text)
        self.assertRegex(text, "requests of this run: .*api.ergoplatform.com 15")
        self.assertEqual(len(ergo_scan.load(self.folder)["triggers"]), 2)
        self.assertEqual((self.folder / "run/transfers-to-ergo-below-amount-less-fees.txt").read_text(), "")
        self.calls.clear()
        before = self.files()
        self.assertEqual(self.main("--replay", str(self.folder / "run")), (code, text))
        self.assertEqual((self.calls, self.files()), ([], before))

    def test_without_an_event_list_it_names_the_command_that_reads_it(self):
        with mock.patch.object(c.event_list, "CACHE", self.folder / "none.json"):
            code, text = self.main()
        self.assertEqual((code, "no event list in .cache/events: run python3 -B -m checks.payouts first" in text), (3, True), text)

    def test_a_bridge_at_rest_ends_clean_and_the_blocks_are_in_the_saved_run(self):
        self.chain.tip = 1100
        code, text = self.main("--save", str(self.folder / "run"))
        self.assertEqual(code, 0, text)
        self.assertIn("Ergo read to height 1090 from the explorer", text)
        self.assertIn("blocks 1001 to 1090 read one by one from https://node.ergo.watch: 90 blocks, 90 transactions, 0 boxes with a script of the bridge", text)
        saved = json.loads(gzip.decompress((self.folder / "run/inputs.json.gz").read_bytes()))
        ids = [d["id"] for d in self.chain.headers()]
        self.assertEqual([(r[0], r[1], r[2]) for r in saved["blocks"]["rows"]], [(n, ids[n], ids[n - 1]) for n in range(1001, 1091)])
        self.calls.clear()
        before = self.files()
        self.assertEqual(self.main("--replay", str(self.folder / "run")), (code, text))
        self.assertEqual((self.calls, self.files()), ([], before))
        del saved["blocks"]     # a run saved before the block reads
        (self.folder / "run/inputs.json.gz").write_bytes(gzip.compress(json.dumps(saved).encode()))
        self.assertEqual(self.main("--replay", str(self.folder / "run")), (code, text))
        code, text = self.main()
        self.assertEqual(code, 0, text)
        self.assertIn("no new block with 10 confirmations: the block at height 1090 is still the one saved", text)

    def test_blocks_that_were_not_read_are_not_a_clean_result(self):
        self.chain.tip = 1100
        with mock.patch.object(ergo_scan, "BLOCK_LIMIT", 50):
            code, text = self.main()
            self.assertEqual(code, 3, text)
            self.assertIn("NOT CHECKED: heights 1051 to 1090, where the blocks were not read", text)
            self.assertIn("one run reads at most 50 blocks", text)
            self.assertEqual(self.main("--no-read")[0], 3)
            self.assertEqual(self.main()[0], 0)
        self.chain.tip = 1105
        self.public = dict.fromkeys(ergo_scan.PUBLIC_NODES, lambda u, b: OSError("/srv/somebody/secret"))
        code, text = self.main()
        self.assertEqual(code, 3)
        self.assertIn("the blocks above height 1090: SourceError: fewer than two public nodes answer", text)
        self.assertNotIn("somebody", text)

    def test_what_only_the_blocks_show_raises_the_alarm_and_is_named(self):
        self.chain.tip = 1100
        second = self.chain.trigger("a1" * 32, 1050, name="second")
        self.hide(second, *self.chain.txs[self.chain.boxes[second]["tx"]]["inputs"])
        code, text = self.main()
        self.assertEqual(code, 2)
        self.assertIn("TWO TRIGGERS FOR ONE DEPOSIT", text)
        self.assertIn(f"FOUND ONLY BY READING THE BLOCKS, now in the table: box {second} at height 1050", text)

    def second(self, height):
        """A second trigger for the deposit of the first, which only its block shows."""
        k = self.chain.trigger("a1" * 32, height, name="second", commitments=False)
        self.hide(k)
        return k

    def test_an_alarm_stays_when_the_explorer_denies_the_box(self):
        c = self.chain
        k, c.tip = self.second(1080), 1100
        self.assertEqual(self.main()[0], 2)
        c.tip, shown = 1101, c.explorer
        c.explorer = lambda u, b: (404, b"none") if u.endswith(k) else shown(u, b)
        code, text = self.main()
        self.assertEqual(code, 2)
        self.assertIn("ALARMS: 2 new, 0 reviewed", text)
        self.assertIn("TWO TRIGGERS FOR ONE DEPOSIT", text)
        self.assertNotIn("NO LONGER ON CHAIN", text)
        self.assertNotIn("NOT IN THE MAIN CHAIN", text)

    def test_the_report_says_no_longer_on_chain_only_after_a_replacement(self):
        c = self.chain
        # read to 1040: the first is in a block that was read and replaced; read to 1140: the second is above that, only the lists had it
        for tip, height, replaced in ((1050, 1035, True), (1150, 1145, False)):
            with self.subTest(replaced=replaced):
                c.tip = tip
                k = c.trigger("a2" * 32, height, commitments=False)
                self.main()
                self.assertIn(k, ergo_scan.load(self.folder)["triggers"])
                c.drop(height - 1)
                c.tip = tip + 20
                if replaced:
                    c.fork, c.forked = 2, height - 1
                text = self.main()[1]
                self.assertNotIn(k, ergo_scan.load(self.folder)["triggers"])
                line = f"trigger {k} of event {ergo_scan.event_id('a2' * 32)}, last seen at height {height}"
                self.assertIn(("NO LONGER ON CHAIN after a block was replaced: " if replaced else "NOT IN THE MAIN CHAIN by the answer to its own id, and never read in a "
                               "block that still stands: ") + line, text)
                self.assertEqual("NO LONGER ON CHAIN" in text, replaced)

    def test_a_script_in_upper_case_hides_no_alarm(self):
        c = self.chain
        self.second(1050)
        c.tip = 1100

        def bad(url, body):
            d = copy.deepcopy(c.block(url, body))
            for t in d["transactions"] if "/transactions" in url else ():
                for o in t["outputs"]:
                    o["ergoTree"] = o["ergoTree"].upper()
            return d
        self.public = {ergo_scan.PUBLIC_NODES[0]: bad}
        self.assertEqual(self.main()[0], 2)
        self.public = {}
        self.assertEqual(self.main()[0], 2)

    def test_a_node_that_lags_is_named_and_hides_no_alarm(self):
        c = self.chain
        self.second(1070)
        c.tip = 1100
        slow = lambda u, b: {"network": "mainnet", "fullHeight": 1060} if u.endswith("/info") else c.block(u, b)
        before = self.files()
        self.public = {ergo_scan.PUBLIC_NODES[1]: slow}
        code, text = self.main()
        self.assertEqual(code, 2)
        self.assertIn(f"public node not used: {ergo_scan.PUBLIC_NODES[1]}: it is at height 1060, and others are at 1100", text)
        for name, raw in before.items():
            (self.folder / name).write_bytes(raw)
        self.public = dict.fromkeys(ergo_scan.PUBLIC_NODES, slow)       # all of them: then the heights the explorer knows are named
        code, text = self.main()
        self.assertEqual(code, 3)
        self.assertIn("NOT CHECKED: heights 1051 to 1090, where the blocks were not read", text)

    def test_the_reason_a_node_is_not_used_shows_no_path(self):
        self.chain.tip = 1100
        self.public = {ergo_scan.PUBLIC_NODES[0]: lambda u, b: OSError("/srv/somebody/secret")}
        code, text = self.main()
        self.assertEqual(code, 0, text)
        self.assertIn(f"public node not used: {ergo_scan.PUBLIC_NODES[0]}: node.ergo.watch: OSError: (path)", text)
        self.assertNotIn("somebody", text)

    def test_a_commitment_spend_that_was_not_stored_is_in_the_report(self):
        c = self.chain
        lone = c.commit(h("x"), "w", 1005)
        c.tip = 1020
        self.main()
        back = c.tx("back", 1050, [lone], [dict(tree="aa01")])
        c.off, c.tip = {back}, 1100
        for _ in range(2):
            self.assertIn(f"NOT TAKEN FROM THE EXPLORER: it says that transaction {back} spent commitment box {lone} at height 1050", self.main()[1])

    def test_replay_of_a_damaged_run(self):
        self.chain.tip = 1100
        path = self.folder / "run/inputs.json.gz"
        good, _ = self.main("--save", str(self.folder / "run"))
        saved = json.loads(gzip.decompress(path.read_bytes()))

        def replay(change):
            data = copy.deepcopy(saved)
            change(data["blocks"]["rows"], data["table"]["meta"])
            path.write_bytes(gzip.compress(json.dumps(data).encode()))
            return self.main("--replay", str(self.folder / "run"))
        self.assertEqual(replay(lambda rows, meta: None)[0], good)
        for name, change in {"cut": lambda rows, meta: rows.pop(), "another id": lambda rows, meta: rows[1].__setitem__(1, "00" * 32), "gap": lambda rows, meta: rows.pop(5),
                             "height": lambda rows, meta: rows[5].__setitem__(0, 7), "table higher": lambda rows, meta: meta.update(scanned_to=5000, chain_height=5000),
                             "table id": lambda rows, meta: meta.update(scanned_to_id="00" * 32), "last id": lambda rows, meta: rows[-1].__setitem__(1, "00" * 32)}.items():
            with self.subTest(name):
                code, text = replay(change)
                self.assertEqual(code, 3)
                self.assertIn("the saved run is damaged", text)

    def test_replay_of_the_first_step_of_an_old_table_that_did_not_reach_its_height(self):
        c, table = self.chain, ergo_scan.load(self.folder)
        ergo_scan.save(self.without_ids(table), self.folder)
        c.tip = 1050
        stop = c.headers()[980]["id"]
        self.public = dict.fromkeys(ergo_scan.PUBLIC_NODES, lambda u, b: OSError("down") if stop in u else c.block(u, b))
        got = self.main("--save", str(self.folder / "run"))
        self.assertIn("blocks 971 to 979 read one by one", got[1])
        self.assertEqual(got[0], 3)
        self.assertEqual(self.main("--replay", str(self.folder / "run")), got)

    def test_no_read_makes_no_request_and_writes_nothing(self):
        before = self.files()
        code, text = self.main("--no-read")
        self.assertEqual((code, self.calls, self.files()), (3, [], before), text)
        self.assertIn("requests of this run: none", text)

    def crowded(self, first):
        """21 more triggers of the chain, known to the API list, and a reader of deposits that gives `first` for the oldest one: a deposit, an error, or None
        for a transaction that is not there."""
        self.first = first
        good = dict(GOOD, outputs=[{"address": "addr_lock", "amount": 0, "tokens": [{"token": "tok.name", "amount": 5000}]}])
        asked = self.asked = []

        def outputs(chain, txid, source):
            asked.append(txid)
            if txid != "a1" * 32:
                return good
            if isinstance(self.first, Exception):
                raise self.first
            return self.first
        self.good = good
        p = mock.patch.object(c.deposits, "outputs", outputs)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(c.event_list, "load_events", lambda **k: [api_event(t, i) for i, t in enumerate(ergo_scan.load(self.folder)["triggers"].values(), 1)])
        p.start()
        self.addCleanup(p.stop)

    def test_a_deposit_alarm_outlives_newer_triggers_and_a_fresh_checkout(self):
        path, run = self.folder / "deposit-alarms.json", str(self.folder / "run")
        self.crowded(None)
        code, text = self.main("--save", run)
        self.assertEqual((code, "!! DEPOSIT NOT FOUND" in text, len(json.loads(path.read_text())["deposit_alarms"])), (2, True, 1), text)
        first = path.read_bytes()
        for n in range(21):
            self.chain.pay(self.chain.trigger(f"{n + 16:02x}" * 32, 991 + n), 1015 + n, payment=h(f"payment {n}"))
        self.chain.tip = 1050
        self.first = SourceError("host: down")
        shutil.rmtree(self.folder / "cache")        # a fresh checkout has no .cache/
        self.asked.clear()
        code, late = self.main("--save", run + "2")
        self.assertEqual((code, len(ergo_scan.load(self.folder)["triggers"]), "a1" * 32 in self.asked), (2, 22, True), late)
        self.assertRegex(late, "!! DEPOSIT NOT FOUND: .*: not read this run, raised before, first raised 2027-01-16 17:21 UTC: the source chain knows no such transaction")
        self.assertEqual(path.read_bytes(), first)
        # without a request it stands as well, and the file is not written
        code, none = self.main("--no-read")
        self.assertEqual((code, "!! DEPOSIT NOT FOUND" in none, path.read_bytes()), (2, True, first))
        self.first = self.good
        code, text3 = self.main("--save", run + "3")
        self.assertEqual((code, "and now found correct" in text3, json.loads(path.read_text())["deposit_alarms"]), (0, True, []), text3)
        self.assertNotIn("found correct", self.main("--no-read")[1])        # said once
        # a replay uses the file its run found, whatever is there today, and leaves that as it is
        for change in (lambda: None, lambda: path.write_bytes(b"{"), path.unlink):
            change()
            before = self.files()
            for folder, want in ((run, (2, text)), (run + "2", (2, late)), (run + "3", (0, text3))):
                self.assertEqual(self.main("--replay", folder), want)
            self.assertEqual(self.files(), before)

    def test_a_deposit_that_was_never_read_is_not_forgotten(self):
        path, run = self.folder / "deposit-alarms.json", str(self.folder / "run")
        self.crowded(SourceError("host: down"))
        code, text = self.main("--save", run)
        self.assertEqual((code, len(json.loads(path.read_text())["unread_deposits"])), (3, 1), text)
        first = path.read_bytes()
        for n in range(21):
            self.chain.pay(self.chain.trigger(f"{n + 16:02x}" * 32, 991 + n), 1015 + n, payment=h(f"payment {n}"))
        self.chain.tip = 1050
        code, late = self.main("--save", run + "2")
        self.assertEqual((code, path.read_bytes()), (3, first), late)
        self.assertRegex(late, "COULD NOT READ: 1;.*\n  deposit of event 1 .*: SourceError: host: down\n")
        self.first = None
        code, text3 = self.main("--save", run + "3")
        self.assertEqual((code, "!! DEPOSIT NOT FOUND" in text3), (2, True), text3)
        self.assertEqual([len(json.loads(path.read_text())[k]) for k in ("deposit_alarms", "unread_deposits")], [1, 0])
        for folder, want in ((run, (3, text)), (run + "2", (3, late)), (run + "3", (2, text3))):
            self.assertEqual(self.main("--replay", folder), want)

    def test_a_wrong_answer_that_was_saved_does_not_stand_for_ever(self):
        self.crowded(None)
        self.first = dict(self.good, outputs=[{"address": "addr_lock", "amount": 0, "tokens": [{"token": "tok.name", "amount": 1}]}])
        self.assertIn("!! DEPOSIT SMALLER THAN CLAIMED", self.main()[1])
        self.assertIn("a1" * 32, (self.folder / "cache/deposits.json").read_text())
        self.first = self.good
        self.asked.clear()
        code, text = self.main()
        self.assertEqual((code, self.asked, "and now found correct" in text), (0, ["a1" * 32], True), text)
        # that answer is saved, and the deposit has no alarm now
        self.asked.clear()
        self.assertEqual((self.main()[0], self.asked), (0, []))

    def test_a_file_of_deposit_alarms_that_cannot_be_written(self):
        path, run = self.folder / "deposit-alarms.json", str(self.folder / "run")
        path.write_text("{")
        self.crowded(None)
        code, text = self.main()
        self.assertEqual((code, path.read_text(), "!! DEPOSIT ALARMS OF EARLIER RUNS NOT USABLE" in text), (2, "{", True))
        path.write_bytes(b"\xff\xfe")
        code, text = self.main()
        self.assertEqual((code, path.read_bytes(), "!! DEPOSIT ALARMS OF EARLIER RUNS NOT USABLE" in text), (2, b"\xff\xfe", True))
        path.unlink()
        path.symlink_to(self.folder / "elsewhere")
        code, text = self.main("--save", run)
        self.assertEqual((code, path.is_symlink(), "!! DEPOSIT ALARMS NOT KEPT: state/ergo-scan/deposit-alarms.json could not be written (it is a symbolic link)" in text), (2, True, True))
        self.assertEqual(self.main("--replay", run), (code, text))
        path.unlink()
        real = c.os.replace

        def refused(a, b):
            if pathlib.Path(b) == path:
                raise PermissionError("/srv/somebody/secret")
            real(a, b)
        with mock.patch.object(c.os, "replace", refused):
            code, text = self.main()
        self.assertEqual((code, "could not be written (PermissionError)" in text, "somebody" in text, path.exists()), (2, True, False, False))

    def test_two_runs_that_end_in_another_order_lose_nothing(self):
        path = self.folder / "deposit-alarms.json"
        a, b, x = ({"kind": "DEPOSIT NOT FOUND", "event": n * 64, "box": n * 64, "from": "cardano", "to": "ergo", "source_tx": n, "raised": f"2027-01-0{i}T00:00:00Z",
                    "why": "w", "facts": {}, "key": f"deposit-not-found/{n}/0"} for i, n in enumerate("abc", 1))
        rows = lambda *xs: {(e["box"], e["kind"]): e for e in xs}
        there = lambda: c.raised_before(path.read_text())
        self.assertIsNone(c.keep_deposit_alarms({}, {}))
        self.assertEqual((there(), json.loads(path.read_text())["deposit_alarms"]), (({}, []), []))
        self.assertIsNone(c.keep_deposit_alarms({}, rows(a, b)))
        # both runs loaded a and b. One clears a, the other, which began earlier, adds x
        self.assertIsNone(c.keep_deposit_alarms(rows(a, b), rows(b)))
        self.assertIsNone(c.keep_deposit_alarms(rows(a, b), rows(a, b, x)))
        self.assertEqual(there(), (rows(b, x), []))
        # another run changed b: a run that would clear the one it knew leaves it, and an earlier date is kept
        self.assertIsNone(c.keep_deposit_alarms(rows(b), rows(dict(b, key="d/e/1", raised="2027-01-09T00:00:00Z"))))
        self.assertEqual(there()[0][b["box"], b["kind"]], dict(b, key="d/e/1"))
        self.assertIsNone(c.keep_deposit_alarms(rows(b), {}))
        self.assertEqual(there()[0].keys(), rows(b, x).keys())
        # the same for the unread deposits, beside the alarms
        u = {k: a[k] for k in ("event", "box", "from", "to", "source_tx", "why")} | {"since": "2027-01-02T00:00:00Z"}
        k, others = (u["box"], c.NOT_IN_FULL), there()[0]
        self.assertIsNone(c.keep_deposit_alarms({}, {k: u}))
        self.assertIsNone(c.keep_deposit_alarms({}, {k: dict(u, since="2027-01-05T00:00:00Z", why="later")}))
        self.assertEqual(there(), (others | {k: dict(u, why="later")}, []))
        self.assertIsNone(c.keep_deposit_alarms({k: u}, {}))        # another run changed it
        self.assertIn(k, there()[0])
        self.assertIsNone(c.keep_deposit_alarms({k: dict(u, why="later")}, {}))
        self.assertEqual(there(), (others, []))
        path.write_text("{")
        self.assertEqual((c.keep_deposit_alarms({}, rows(a)), path.read_text()), ("what is there now cannot be used", "{"))
        self.assertFalse(list(self.folder.glob("*.tmp")))

    def test_the_quiet_alarm_in_a_replay(self):
        run = str(self.folder / "run")
        self.crowded(None)
        self.first = self.good
        for n in range(3):
            self.chain.trigger(f"{n + 16:02x}" * 32, 991 + n)
        self.chain.tip = 991 + 360 + 10
        code, text = self.main("--save", run)
        self.assertEqual((code, text.count("!! BRIDGE HAS GONE QUIET: 3 transfers")), (2, 1), text)
        with mock.patch.object(c, "now", lambda: T0 + 10 ** 8):
            self.assertEqual(self.main("--replay", run), (code, text))
            late = self.main("--no-read")[1]
        self.assertIn("whether the bridge has gone quiet: not checked: the table ends at", late)
        self.assertNotIn("!! BRIDGE", late)

    def test_the_unpaid_alarm_in_a_replay_and_its_review(self):
        run = str(self.folder / "run")
        self.crowded(None)
        self.first = self.good
        for n in range(3):
            self.chain.trigger(f"{n + 16:02x}" * 32, 991 + n)
        self.chain.tip = 991 + 400 + 10
        code, text = self.main("--save", run)
        self.assertEqual((code, text.count("!! TRANSFERS WAITING UNPAID: 3 transfers")), (2, 1), text)
        self.assertEqual(self.main("--replay", run), (code, text))
        key = re.search("key: (transfers-waiting-unpaid/[^ \n]*)", text)[1]
        code, said = self.main("--replay", run, "--review", key, "--reason", "Known pause, pass.")
        self.assertEqual((code, "WRITTEN" in said), (0, True), said)
        text = self.main("--no-read")[1]
        self.assertNotIn("!! TRANSFERS WAITING", text)

    def test_from_the_node(self):
        self.assertEqual(self.main("--node", "http://127.0.0.1:9053")[0], 3)     # it stops 10 blocks below the table
        self.chain.tip = 1010
        code, text = self.main("--node", "http://127.0.0.1:9053")
        self.assertEqual(code, 0, text)
        self.assertTrue(all(url.startswith("http://127.0.0.1:9053/") and body is None for url, body, *_ in self.calls))
        self.assertFalse([k for *_, headers, _ in self.calls for k in headers if "key" in k.lower()])

    def test_failed_top_up_checks_the_saved_table_and_says_so(self):
        self.chain.explorer = lambda u, b: OSError("/srv/somebody/secret")
        before = self.files()
        code, text = self.main()
        self.assertEqual(code, 3)
        self.assertIn("top-up of the trigger table: SourceError: api.ergoplatform.com: OSError", text)
        self.assertNotIn("somebody", text)
        self.assertIn("1 trigger boxes", text)
        after = self.files()
        self.assertEqual({k: v for k, v in after.items() if k in before}, before)

    def raised(self):
        """A saved run with two alarms: its folder and their keys."""
        self.chain.tip = 1100
        for n in (2, 3):
            self.chain.trigger(f"a{n}" * 32, 1050 + n)
        run = str(self.folder / "run")
        code, text = self.main("--save", run)
        self.assertEqual(code, 2, text)
        found = re.findall("     key: (.*)", text)
        self.assertEqual(len(found), 2)
        self.calls.clear()
        return run, found

    def test_review_writes_one_entry_and_the_next_run_uses_it(self):
        run, (a, b) = self.raised()
        path = c.REVIEWED
        before = self.files()
        code, text = self.main("--replay", run, "--review", a, "--reason", " made up\nfor a test ")
        self.assertEqual((code, self.calls), (0, []), text)
        self.assertIn(f"WRITTEN to state/{path.name}, one entry:", text)
        self.assertEqual({k: v for k, v in self.files().items() if k != path.name}, before)
        first, = json.loads(path.read_text())["reviewed"]
        self.assertEqual({k: v for k, v in first.items() if k != "alarm"}, {"key": a, "reviewed": "2027-01-16", "reason": "made up for a test"})
        self.assertTrue(first["alarm"].startswith("TRIGGER NOT IN THE API LIST: event "))
        # the replay keeps the list the run had, which was none
        self.assertIn("ALARMS: 2 new, 0 reviewed", self.main("--replay", run)[1])
        code, text = self.main("--no-read")
        self.assertEqual(code, 2)
        self.assertIn("ALARMS: 1 new, 1 reviewed", text)
        self.assertNotIn("its text when reviewed", text)
        code, text = self.main("--no-read", "--review", b, "--reason", "also made up")
        self.assertEqual(code, 0, text)
        got = json.loads(path.read_text())["reviewed"]
        self.assertEqual((got[0], got[1]["key"], len(got)), (first, b, 2))
        code, text = self.main("--save", run)
        self.assertEqual(code, 0, text)
        self.assertIn("ALARMS: 0 new, 2 reviewed", text)
        # the replay uses the list as the run had it, and never the one of today
        for change in (path.unlink, lambda: path.write_text("{")):
            change()
            self.assertEqual(self.main("--replay", run), (0, text))
        self.assertEqual(self.main("--no-read")[0], 2)

    def test_review_writes_the_number_of_waiting_transfers(self):
        a = c.alarm("TRANSFERS WAITING UNPAID: x")
        a.key = "transfers-waiting-unpaid/ergo/0"

        def review(n, reason):
            a.size = {"waiting": n}
            with mock.patch.object(c, "tie_out", lambda args: ([], 2, [a])):
                return self.main("--no-read", "--review", a.key, "--reason", reason)
        code, out = review(6, "one")
        self.assertEqual(code, 0)
        self.assertIn("  It counts for up to 12 waiting transfers, twice the number now. With more, the alarm is open again\nexit 0", out)
        self.assertIn("on the list already", review(12, "two")[1])
        self.assertIn("  It takes the place of the review of 2027-01-16 at 6 transfers waiting, which is kept in the entry\nexit 0", review(13, "two")[1])
        x, = json.loads(c.REVIEWED.read_text())["reviewed"]
        self.assertEqual((x["waiting"], x["reason"], x["earlier"]), (13, "two", [{"reviewed": "2027-01-16", "reason": "one", "waiting": 6}]))
        c.REVIEWED.write_text(listed(entry(a.key)))         # without a number it counts for any, so it is not replaced
        self.assertIn("on the list already", review(99, "x")[1])

    def test_what_review_refuses(self):
        run, (a, b) = self.raised()
        path = c.REVIEWED
        full = {"reviewed": [entry(a, more="kept")], "more": "kept"}
        for text, key, why in ((None, "x" + a, "this run raised no alarm with the key"), (None, "", "this run raised no alarm with the key"), (None, a[:-1], "this run raised no alarm with the key"),
                               (json.dumps(full), a, "on the list already, reviewed 2027-01-01"), ("{", a, "must be put right first"), ("", a, "must be put right first"),
                               (listed(entry("x", reason=" ")), a, "must be put right first")):
            with self.subTest(why, key=key):
                path.unlink(missing_ok=True)
                if text is not None:
                    path.write_text(text)
                before = self.files()
                code, out = self.main("--replay", run, "--review", key, "--reason", "made up")
                self.assertEqual((code, self.files()), (2, before))
                self.assertIn("NOT WRITTEN: ", out)
                self.assertIn(why, out)
        path.write_text(json.dumps(full))
        self.assertEqual(self.main("--replay", run, "--review", b, "--reason", "made up")[0], 0)
        got = json.loads(path.read_text())
        self.assertEqual((got["more"], got["reviewed"][0], len(got["reviewed"])), ("kept", full["reviewed"][0], 2))
        for reason in ("", "  ", "\u200b"):
            with self.assertRaisesRegex(c.Refused, "the reason is blank"):
                c.add_review(b, reason, [])

    def test_the_alarm_about_the_list_cannot_be_reviewed(self):
        run, _ = self.raised()
        c.REVIEWED.write_text("{")
        self.assertEqual(self.main("--no-read")[1].count("LIST OF REVIEWED ALARMS NOT USABLE"), 1)
        for key in ("None", "none, this alarm cannot be reviewed"):
            self.assertEqual(self.main("--no-read", "--review", key, "--reason", "made up")[0], 2)
        self.assertEqual(c.REVIEWED.read_text(), "{")
        # nor after the file was put right, from a saved run that had the bad one
        self.main("--no-read", "--save", run)
        c.REVIEWED.unlink()
        for key in ("None", ""):
            self.assertEqual(self.main("--replay", run, "--review", key, "--reason", "made up")[0], 2)
        self.assertFalse(c.REVIEWED.exists())

    def test_review_stops_when_another_run_is_at_work_or_the_run_fails(self):
        run, (a, _) = self.raised()
        with ergo_scan.lock():
            self.assertEqual(self.main("--replay", run, "--review", a, "--reason", "made up"), (2, "NOT WRITTEN: another run is at work, try again\nexit 2\n"))
        self.assertEqual(self.main("--replay", run + "x", "--review", a, "--reason", "made up")[0], 3)
        self.assertFalse(c.REVIEWED.exists())

    def test_a_list_that_is_a_link_is_not_written(self):
        run, (a, _) = self.raised()
        real = self.folder / "elsewhere.json"
        c.REVIEWED.symlink_to(real)
        for text in (listed(entry("x")), None):     # None: the link leads nowhere
            real.unlink(missing_ok=True)
            if text is not None:
                real.write_text(text)
            code, out = self.main("--replay", run, "--review", a, "--reason", "made up")
            self.assertEqual((code, out), (2, "NOT WRITTEN: the list is a symbolic link: put the file itself in its place\nexit 2\n"))
            self.assertTrue(c.REVIEWED.is_symlink())
            self.assertEqual(real.read_text() if real.exists() else None, text)

    def test_what_review_prints_is_safe_for_a_terminal(self):
        bad = "\x1b]0;x\x07 \u202e"
        a = c.alarm("SOME ALARM: " + bad)
        a.key = "some-alarm/x/0"
        with mock.patch.object(c, "tie_out", lambda args: ([], 2, [a])):
            code, out = self.main("--no-read", "--review", a.key, "--reason", bad + " reason")
        self.assertEqual(code, 0)
        self.assertTrue(all(32 <= ord(x) < 127 or x == "\n" for x in out), out)
        saved, = json.loads(c.REVIEWED.read_text())["reviewed"]
        self.assertEqual((saved["alarm"], saved["reason"]), (str(a), bad + " reason"))

    def test_a_list_file_that_cannot_be_read_or_written(self):
        run, (a, b) = self.raised()
        c.REVIEWED.write_bytes(json.dumps({"reviewed": [entry(a, reason="@")]}).encode().replace(b"@", b"a\xff"))
        self.assertIn("NOT USABLE", self.main("--no-read")[1])
        c.REVIEWED.unlink()
        c.REVIEWED.mkdir()
        code, text = self.main("--no-read")
        self.assertEqual(code, 2)
        self.assertIn("NOT USABLE", text)
        c.REVIEWED.rmdir()
        with mock.patch.object(pathlib.Path, "replace", side_effect=PermissionError("/srv/somebody/secret")):
            code, text = self.main("--replay", run, "--review", a, "--reason", "made up")
        self.assertEqual((code, text), (2, "NOT WRITTEN: the file could not be written: PermissionError\nexit 2\n"))
        self.assertFalse(c.REVIEWED.exists())

    @unittest.skipUnless((ROOT / "state").exists(), "no state/ in this copy")
    def test_the_list_in_this_repo_is_usable(self):
        path = ROOT / "state/trigger-reviewed.json"
        self.assertEqual(c.reviewed_list(path.read_text() if path.exists() else None)[1], [])

    def test_empty_box_lists(self):
        self.chain.trigger("a1" * 32, 995, name="second")
        self.chain.tip = 1003
        self.assertIn("TWO TRIGGERS FOR ONE DEPOSIT", self.main()[1])
        real, self.chain.tip = self.chain.explorer, 1010
        self.chain.explorer = lambda u, b: {"items": [], "total": 0} if "?offset" in u else real(u, b)
        before = self.files()
        code, text = self.main()
        self.assertEqual(code, 2)
        self.assertIn("TWO TRIGGERS FOR ONE DEPOSIT", text)
        self.assertRegex(text, "top-up of the trigger table: BadReply: no box in a list that had 2 at the last read")
        self.assertNotIn("NO LONGER ON CHAIN", text)
        self.assertEqual({k: v for k, v in self.files().items() if "cache" not in k}, {k: v for k, v in before.items() if "cache" not in k})

    def test_no_payout_file(self):
        (self.folder / "payout-replay-1.json").unlink()
        code, text = self.main()
        self.assertEqual(code, 3)
        self.assertIn("no state/payout-replay file", text)

    def test_full_read_starts_from_nothing(self):
        table = ergo_scan.load(self.folder)
        row = dict(table["triggers"][self.box], box="ff" * 32, event="ee" * 32)
        table["triggers"]["ff" * 32] = row
        table["meta"]["full_read"]["height"] = 5
        ergo_scan.save(table, self.folder)
        self.chain.tip = 1010
        code, text = self.main("--full", "--node", "http://127.0.0.1:9053")
        self.assertEqual(code, 0, text)
        got = ergo_scan.load(self.folder)
        self.assertEqual((list(got["triggers"]), got["meta"]["full_read"]["height"]), ([self.box], 1000))

    def test_node_that_is_still_indexing(self):
        self.chain.tip, real = 1010, self.chain.node

        def behind(url, body):
            d = real(url, body)
            return dict(d, fullHeight=5000) if url.endswith("/indexedHeight") else d
        self.chain.node = behind
        code, text = self.main("--node", "http://127.0.0.1:9053")
        self.assertEqual(code, 3)
        self.assertIn("still indexing", text)

    def test_contracts_added_after_the_full_read(self):
        path = self.folder / "contracts.json"
        path.write_bytes(path.read_bytes() + b" ")
        code, text = self.main()
        self.assertEqual((code, self.calls), (3, []))
        self.assertIn("contracts changed: read the history again with --full", text)

    def test_a_second_run_at_the_same_time_stops(self):
        with ergo_scan.lock():
            before = self.files()
            code, text = self.main()
        self.assertEqual((code, self.calls, self.files()), (3, [], before))
        self.assertIn("another run is using the trigger table", text)
        self.assertEqual(self.main()[0], 0)

    def test_broken_table_is_not_read_as_empty(self):
        (self.folder / "triggers.jsonl").write_bytes(b"")
        code, text = self.main()
        self.assertEqual(code, 3)
        self.assertIn("Nothing was checked", text)
        shutil.rmtree(self.folder / "cache", ignore_errors=True)
        (self.folder / "meta.json").unlink()
        code, text = self.main()
        self.assertEqual(code, 3)
        self.assertNotIn(str(self.folder), text)

    def test_command_line(self):
        for argv in (["--full"], ["--node", "http://example.org:9053"], ["--no-read", "--node", "http://127.0.0.1:9053"], ["--replay", "x", "--save", "y"], ["--review", "x"], ["--reason", "x"],
                     ["--review", "x", "--reason", " "], ["--review", "x", "--reason", ""]):
            with self.subTest(argv), self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()):
                c.main(argv)
            self.assertEqual(e.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
