"""Offline tests for checks/payouts.py. Run: python3 -m unittest tests.test_payouts"""
import contextlib
import copy
import io
import json
import os
import pathlib
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import payouts as p  # noqa: E402
from checks.run import payout_alarms  # noqa: E402
from readers import NotAvailable, SourceError, _http, binance, bitcoin, ethereum  # noqa: E402
from readers._evm import History  # noqa: E402

INCIDENT = ROOT / "tests/fixtures/double-payout-2026-12-23"
DUPLICATE = "9bcc6dd72692d3e1ff1810244749fa3d387bd298f5522cdc5e3529e7b5b51f87"
RECORDED = "aac88311cc012f8bdbca8fa654750f02392dce54fd7fe220975cac9ce67debe6"
BOOK = p.Book()
LOCK = {c: a for c, r, a in BOOK.wallets if r == "lock"}
FEE = [a for (c, a), r in BOOK.role.items() if c == "ergo" and r == "fee"]
RSADA = "0x00ea2a20351793c754f1d3f33ef6459642fd78d7"
USER = "0x" + "ab" * 20


def fixture(name):
    d = json.loads((ROOT / f"tests/fixtures/payouts/{name}.json").read_text())
    return d["events"], d["spends"]


def incident():
    event = json.loads((INCIDENT / "rosen-event-0d15d878.json").read_text())
    txs = [bitcoin._parse_tx(json.loads((INCIDENT / f"mempool-tx-{t}.json").read_text()), LOCK["bitcoin"])
           for t in (DUPLICATE, RECORDED)]
    return event, txs


def out(address, amount, *tokens):
    return {"address": address, "amount": amount, "tokens": [{"token": t, "amount": n} for t, n in tokens]}


def kinds(result):
    return [a["kind"] for a in result["alarms"]]


def rows(result):
    return {r["txid"]: r for r in result["rows"]}


def eth_event(**kw):
    e = {"id": 1, "eventId": "11" * 32, "fromChain": "cardano", "toChain": "ethereum", "toAddress": USER,
         "amount": "1000000", "bridgeFee": "100000", "networkFee": "20000", "paymentTxId": "0xunsignedhash",
         "spendTxId": "aa", "triggerTxId": "bb", "timestamp": 100, "status": "COMPLETED",
         "lockToken": {"chain": "cardano", "id": "ada"}, "originalToken": None}
    return dict(e, **kw)


def eth_tx(txid, amount, event_id="11" * 32, to=USER, when=200, **kw):
    call = "0xa9059cbb" + to[2:].rjust(64, "0") + f"{amount:064x}" + event_id
    t = {"txid": txid, "time": when, "height": 1, "confirmed": True, "fee": 1, "failed": False,
         "inputs": [out(LOCK["ethereum"], 0, (RSADA, amount))], "outputs": [out(to, 0, (RSADA, amount))],
         "input": call, "sent_by_addr": True}
    return dict(t, **kw)


def plain(tx):
    """The same payment without an event id in its call data."""
    return dict(tx, input=None)


def command(argv, events, reader, now=None, listed="b"):
    """Run main offline -> (exit code, printed text, saved JSON). `reader` is the side effect of spends(address, since). listed: when the event list was read."""
    from checks import events as event_list
    clock = types.SimpleNamespace(time=lambda: now or time.time(), gmtime=time.gmtime, strftime=time.strftime)
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(p.readers, "get_reader") as get, \
            mock.patch.object(event_list, "load_events", return_value=events), \
            mock.patch.object(event_list, "recheck", return_value=(events, {"read_from": "a", "read_to": listed})), \
            mock.patch.object(_http, "fetch", side_effect=SourceError("offline")), mock.patch.object(p, "time", clock), \
            mock.patch.object(p, "Book", return_value=BOOK), mock.patch.object(p, "ROOT", pathlib.Path(tmp)), \
            contextlib.redirect_stdout(io.StringIO()) as printed:
        get.return_value.spends.side_effect = reader
        code = p.main(argv)
        saved, = (pathlib.Path(tmp) / "state").glob("payout-replay-*.json")
        return code, printed.getvalue(), json.loads(saved.read_text())


class Incident(unittest.TestCase):
    def test_duplicate_is_flagged_and_the_recorded_payout_matches(self):
        event, txs = incident()
        r = p.classify("bitcoin", txs, event, BOOK)
        self.assertEqual(kinds(r), ["DUPLICATE PAYOUT"])
        self.assertEqual((r["alarms"][0]["txid"], r["alarms"][0]["event"]), (DUPLICATE, 6176))
        self.assertIn(RECORDED, r["alarms"][0]["line"])
        got = rows(r)[RECORDED]
        self.assertEqual((got["class"], got["rule"], got["fit"], got["due"], got["paid"]), ("matched", "txid", "exact", 100546, 100546))

    def test_a_clean_payout_raises_nothing(self):
        event, txs = incident()
        self.assertEqual(p.classify("bitcoin", txs[1:], event, BOOK)["alarms"], [])

    def test_the_duplicate_does_not_need_a_real_payment_id(self):
        for recorded in ("", None, "ff" * 32):
            with self.subTest(recorded):
                event, txs = incident()
                event[0]["paymentTxId"] = recorded
                r = p.classify("bitcoin", txs, event, BOOK)
                self.assertEqual(kinds(r), ["AMBIGUOUS PAYMENT", "DUPLICATE PAYOUT"])
                self.assertEqual(sorted(x["class"] for x in r["rows"]), ["alarm", "matched"])
                self.assertTrue(next(x for x in r["rows"] if x["class"] == "matched")["weak"])

    def test_recorded_payment_older_than_the_history_still_makes_a_duplicate(self):
        event, txs = incident()
        r = p.classify("bitcoin", txs[:1], event, BOOK, history_from=event[0]["timestamp"] + 1)
        self.assertEqual(kinds(r), ["DUPLICATE PAYOUT"])
        self.assertIn("not in the history read", r["alarms"][0]["line"])

    def test_recorded_but_unfinished_event_with_another_payment_is_a_duplicate(self):
        event, txs = incident()
        event[0]["status"] = "processing"
        self.assertEqual(kinds(p.classify("bitcoin", txs[:1], event, BOOK)), ["DUPLICATE PAYOUT"])

    def test_unpaid_event_of_the_same_recipient_is_preferred_to_a_duplicate(self):
        event, txs = incident()
        second = dict(event[0], id=7000, eventId="22" * 32, paymentTxId=None, status="processing", spendTxId=None)
        # younger than three hours when it was read: a note; then the alarm
        r = p.classify("bitcoin", txs, event + [second], BOOK, as_of=txs[0]["time"] + 3 * 3600 - 1)
        self.assertEqual((rows(r)[DUPLICATE]["event"]["id"], rows(r)[DUPLICATE]["weak"], r["alarms"]), (7000, True, []))
        self.assertIn("transfer 7000, which waits to be paid, and also transfer 6176, for which a payout is already known", rows(r)[DUPLICATE]["held"])
        self.assertEqual(p.report({"bitcoin": dict(r, not_covered=[], covered=True)})[1], 0)
        r = p.classify("bitcoin", txs, event + [second], BOOK, as_of=txs[0]["time"] + 3 * 3600)
        self.assertEqual((rows(r)[DUPLICATE]["event"]["id"], rows(r)[DUPLICATE]["weak"]), (7000, True))
        self.assertEqual([(a["kind"], a["event"]) for a in r["alarms"]], [("AMBIGUOUS PAYMENT", 7000)])
        self.assertIn("event 6176 (" + event[0]["eventId"], r["alarms"][0]["line"])  # the paid one is named too
        self.assertEqual(p.report({"bitcoin": dict(r, not_covered=[], covered=True)})[1], 2)

    def test_weak_match_to_a_completed_event_is_ambiguous(self):
        event, txs = incident()
        for recorded, words in (("", "records no payment"), ("cc" * 32, "cc" * 32 + ", which is not in the history read")):
            r = p.classify("bitcoin", txs[1:], [dict(event[0], paymentTxId=recorded)], BOOK)
            self.assertEqual(kinds(r), ["AMBIGUOUS PAYMENT"])
            self.assertIn(words, r["alarms"][0]["line"])

    def test_weak_match_to_the_only_event_that_fits_is_quiet_while_it_is_processing(self):
        event, txs = incident()
        r = p.classify("bitcoin", txs[1:], [dict(event[0], paymentTxId=None, status="processing")], BOOK)
        self.assertEqual((r["rows"][0]["weak"], r["alarms"]), (True, []))

    def test_the_cut_off_second_and_unconfirmed_spends_are_reported(self):
        event, txs = incident()
        r = p.classify("bitcoin", txs, event, BOOK, since=txs[0]["time"])
        self.assertEqual(kinds(r), ["DUPLICATE PAYOUT"])
        txs[0]["time"] = None
        r = p.classify("bitcoin", txs, event, BOOK, since=10 ** 11)
        self.assertEqual(kinds(r), ["DUPLICATE PAYOUT"])
        self.assertNotIn("came first", r["alarms"][0]["line"])

    def test_through_the_command_line(self):
        event, txs = incident()
        txs[1]["time"] -= 2 * 86400  # paid before the cut-off, known only from the context days
        event[0]["timestamp"] -= 2 * 86400
        code, text, data = command(["--days", "1", "--chain", "bitcoin"], event, lambda a, since: [t for t in txs if t["time"] >= since],
                                   now=txs[0]["time"] + 3600)
        self.assertEqual((code, data["exit"], text.count("  !! ")), (2, 2, 1))
        self.assertIn(f"!! DUPLICATE PAYOUT bitcoin 2026-12-23 14:28:47 {DUPLICATE} event 6176", text)
        self.assertIn(f"the event's recorded payment is {RECORDED}", text)

    def test_only_spends_after_the_cut_off_are_reported(self):
        event, txs = incident()
        r = p.classify("bitcoin", txs, event, BOOK, since=txs[0]["time"] + 1)
        self.assertEqual((r["rows"], r["alarms"]), ([], []))


class Held(unittest.TestCase):
    """Transfer 1 is paid by 0x1, which the list names. Transfer 2 has the same recipient and amount and waits. 0x2 pays it, and the list does not say so yet."""
    DUE, AT = 880000, 50_000

    def events(self, first=(), **second):
        return [eth_event(paymentTxId="0x1", **dict(first)),
                eth_event(**{"id": 2, "eventId": "22" * 32, "paymentTxId": None, "spendTxId": None, "status": "processing", "timestamp": 300} | second)]

    def paid(self, txid="0x2", when=AT, amount=DUE, **kw):
        return plain(eth_tx(txid, amount, when=when)) | kw

    def look(self, age=3600, events=None, more=(), pay=None, **kw):
        """The result when 0x2 was so many seconds old at the reading. None: that time is not known."""
        txs = [self.paid("0x1", 200), pay or self.paid(), *more]
        return p.classify("ethereum", txs, events or self.events(), BOOK, as_of=None if age is None else self.AT + age, **kw)

    def test_a_payout_that_the_list_does_not_name_yet_has_a_note(self):
        r = self.look()
        row = rows(r)["0x2"]
        said = ("Transaction 0x2 on ethereum fits transfer 2, which waits to be paid, and also transfer 1, for which a payout is already known. "
                "Rosen's list does not name it yet. No alarm before it is 3 hours old.")
        self.assertEqual((r["alarms"], row["alarms"], row["held"]), ([], [], said))
        self.assertEqual((row["class"], row["rule"], row["weak"], row["event"]["id"], row["paid"], row["fit"]), ("matched", "amount", True, 2, self.DUE, "exact"))
        self.assertEqual(row["notes"], [said, "WEAK match: recipient and amount only"])
        self.assertNotIn("held", rows(r)["0x1"])
        lines, code = p.report({"ethereum": dict(r, not_covered=[], covered=True)})
        self.assertEqual((code, lines.count(f"  note 0x2 event 2: {said}"), lines.count("ALARMS: 0")), (0, 1, 1))
        self.assertEqual(p.held_notes({"chains": {"doge": {"rows": [{"txid": "x"}]}, "ethereum": r}}), [said])

    def test_the_alarm_comes_at_three_hours(self):
        self.assertEqual(p.HOLD_H, 3)
        for age, want in ((0, []), (1, []), (10799, []), (10799.5, []), (10800, ["AMBIGUOUS PAYMENT"]), (10801, ["AMBIGUOUS PAYMENT"]), (10 ** 7, ["AMBIGUOUS PAYMENT"])):
            with self.subTest(age):
                r = self.look(age)
                self.assertEqual((kinds(r), "held" in rows(r)["0x2"]), (want, not want))
        a, = r["alarms"]
        self.assertEqual(a["line"], "AMBIGUOUS PAYMENT ethereum 1970-01-01 13:53:20 0x2 event 2 (" + "22" * 32 + "): booked as this event's payout by recipient and amount only; "
                                    "it also fits event 1 (" + "11" * 32 + "), which is paid, and may be its second payment: the event's recorded payment is 0x1 at 1970-01-01 00:03:20")
        self.assertEqual(rows(r)["0x2"]["notes"], ["WEAK match: recipient and amount only"])

    def test_a_time_of_the_reading_that_cannot_be_used_gives_the_alarm(self):
        for age in (None, -7201, -10 ** 9, float("nan"), float("inf"), float("-inf")):
            with self.subTest(age):
                self.assertEqual(kinds(self.look(age)), ["AMBIGUOUS PAYMENT"])
        for odd in ("2027-01-01T00:00:00Z", True, [], {}):
            self.assertEqual(kinds(p.classify("ethereum", [self.paid("0x1", 200), self.paid()], self.events(), BOOK, as_of=odd)), ["AMBIGUOUS PAYMENT"], odd)
        self.assertEqual(kinds(p.classify("ethereum", [self.paid("0x1", 200), self.paid()], self.events(), BOOK, as_of=self.AT + 60, read_to=10 ** 9)), [])
        # the clock of a miner can be a little ahead
        self.assertEqual([kinds(self.look(age)) for age in (-1, -7200)], [[], []])

    def test_the_clock_of_the_machine_does_not_count(self):
        for now in (self.AT, self.AT + 10 ** 8):
            with mock.patch.object(p.time, "time", return_value=now):
                self.assertEqual([kinds(self.look(age)) for age in (60, 10800)], [[], ["AMBIGUOUS PAYMENT"]])

    def test_the_time_of_the_reading_does_not_limit_what_was_not_paid(self):
        late = self.events() + [eth_event(id=3, eventId="33" * 32, paymentTxId=None, toAddress="0x" + "cd" * 20, timestamp=self.AT + 7200)]
        self.assertEqual(kinds(self.look(events=late)), ["NO PAYOUT FOUND"])
        self.assertEqual(kinds(self.look(events=late, read_to=self.AT + 7199)), [])
        self.assertEqual(kinds(self.look(10800, events=late, read_to=self.AT)), ["AMBIGUOUS PAYMENT"])

    def test_a_completed_event_has_the_alarm_at_once(self):
        for recorded in (None, "", "0xgone"):
            r = self.look(events=self.events(status="COMPLETED", paymentTxId=recorded))
            self.assertEqual((kinds(r), rows(r)["0x2"]["event"]["id"]), (["AMBIGUOUS PAYMENT"], 2))
            self.assertIn("it also fits event 1 ", r["alarms"][0]["line"])
            self.assertIn("event 2 is COMPLETED", r["alarms"][0]["line"])
            self.assertNotIn("held", rows(r)["0x2"])

    def test_every_status_of_a_transfer_on_its_way_waits_and_no_other(self):
        for word in p.event_list.IN_FLIGHT:
            self.assertEqual(kinds(self.look(events=self.events(status=word))), [], word)
        for status in (*p.event_list.STOPPED, {"status": "Seized", "reason": "x"}, {"status": "processing", "reason": "x"}):
            self.assertEqual(kinds(self.look(events=self.events(status=status))), ["DUPLICATE PAYOUT"], status)

    def test_a_second_payment_that_no_waiting_transfer_fits_has_the_alarm_at_once(self):
        r = self.look(events=self.events()[:1])
        self.assertEqual([(a["kind"], a["event"], a["txid"]) for a in r["alarms"]], [("DUPLICATE PAYOUT", 1, "0x2")])
        # the transfer that waits was made after the payment, or the list already names another payment for it
        self.assertEqual(kinds(self.look(events=self.events(timestamp=self.AT + 1))), ["DUPLICATE PAYOUT"])
        self.assertEqual(kinds(self.look(events=self.events(paymentTxId="0x3"))), ["DUPLICATE PAYOUT"])

    def test_two_payments_and_one_transfer_that_waits(self):
        r = self.look(more=[self.paid("0x3", self.AT + 60)])
        self.assertEqual([(a["kind"], a["txid"]) for a in r["alarms"]], [("DUPLICATE PAYOUT", "0x3")])
        self.assertEqual([x["txid"] for x in r["rows"] if x.get("held")], ["0x2"])
        # two transfers that wait, each with its payment: both have the note
        two = self.events() + [dict(self.events()[1], id=3, eventId="33" * 32)]
        r = self.look(more=[self.paid("0x3", self.AT + 60)], events=two)
        self.assertEqual((r["alarms"], sorted(x["event"]["id"] for x in r["rows"] if x.get("held"))), ([], [2, 3]))
        self.assertIn("and also transfers 2 and 1, for which payouts are already known.", rows(r)["0x3"]["held"])

    def test_any_other_alarm_about_the_payout_stays(self):
        user = out(USER, 0, (RSADA, self.DUE))
        for change, want in (({"outputs": [user, out("0x" + "cd" * 20, 0, (RSADA, 5))]}, "EXTRA OUTPUT"), ({"fee": p.FEE_LIMIT["ethereum"] + 1}, "FEE TOO HIGH"),
                             ({"outputs": [out(USER, 0, (RSADA, self.DUE + 1))]}, "OVERPAID"), ({"outputs": [out(USER, 7, (RSADA, self.DUE))]}, "OVERPAID")):
            with self.subTest(want, **change):
                r = self.look(pay=self.paid(**change))
                self.assertEqual((kinds(r), rows(r)["0x2"]["alarms"], "held" in rows(r)["0x2"]), ([want], [want], True))
                self.assertEqual(sorted(kinds(self.look(10800, pay=self.paid(**change)))), sorted(["AMBIGUOUS PAYMENT", want]))
        short = self.paid(amount=self.DUE - 10)
        reward = {"time": 1, "outputs": [out(p.NETWORK_WALLET, p.ERGO_FEE_BOX[-1], (BOOK.asset(self.events()[1], "ergo")[0], 120000))]}
        r = self.look(pay=short, rewards=lambda e, ask: reward if e["id"] == 2 else None)
        self.assertEqual((kinds(r), "held" in rows(r)["0x2"]), (["UNDERPAID"], True))

    def test_a_payment_that_names_another_event_has_the_alarm_at_once(self):
        named = eth_tx("0x2", self.DUE, "ee" * 32, when=self.AT)
        self.assertEqual(kinds(self.look(pay=named)), ["AMBIGUOUS PAYMENT"])

    def test_a_payout_that_is_not_in_a_block_has_the_note_whatever_the_time(self):
        for age in (None, 60, 10800, -10 ** 9):
            r = self.look(age, pay=self.paid(when=None, confirmed=False, height=None))
            self.assertEqual((r["alarms"], rows(r)["0x2"]["time"]), ([], "unconfirmed"))
            self.assertTrue(rows(r)["0x2"]["held"].endswith("Rosen's list does not name it yet. It is not yet in a block, so there is no alarm."))
        # a transfer that is COMPLETED does not wait
        r = self.look(pay=self.paid(when=None, confirmed=False, height=None), events=self.events(status="COMPLETED"))
        self.assertEqual(kinds(r), ["AMBIGUOUS PAYMENT"])

    def test_once_the_list_names_it_nothing_is_said(self):
        r = self.look(events=self.events(paymentTxId="0x2"))
        self.assertEqual((r["alarms"], rows(r)["0x2"]["rule"], rows(r)["0x2"]["notes"]), ([], "txid", []))

    def test_an_only_fit_has_no_note_of_this_kind(self):
        r = self.look(events=self.events(first={"toAddress": "0x" + "cd" * 20}))
        self.assertNotIn("held", rows(r)["0x2"])

    def read(self, *argv, listed, now):
        return command(["--days", "1", "--chain", "ethereum", *argv], self.at_now(), lambda a, since: self.spends if a == LOCK["ethereum"] else [], now=now, listed=p.event_list.stamp(listed))

    def at_now(self):
        base = 1_800_000_000
        self.spends = [self.paid("0x1", base - 9000), self.paid("0x2", base)]
        return self.events(first={"timestamp": base - 9900}, timestamp=base - 9000)

    def test_through_the_command_line_the_age_ends_with_the_read_of_the_list(self):
        base = 1_800_000_000
        for listed, now, want in ((base + 10799, base + 10 ** 4, 0), (base + 10799, base + 10900, 0), (base + 10800, base + 10 ** 4, 2), (base + 10800, base + 60, 2)):
            code, text, data = self.read(listed=listed, now=now)
            self.assertEqual((code, data["exit"], "!! AMBIGUOUS PAYMENT" in text, len(p.held_notes(data))), (want, want, bool(want), int(not want)))
        code, _, _ = command(["--days", "1", "--chain", "ethereum"], self.at_now(), lambda a, since: self.spends if a == LOCK["ethereum"] else [], now=base + 60)
        self.assertEqual(code, 2)       # the time of the list cannot be read

    def test_with_reused_histories_the_age_ends_with_the_read_of_the_list_too(self):
        """However old the histories are: the list is read again in every run."""
        base = 1_800_000_000
        for read in (base + 60, base + 10000):
            with tempfile.TemporaryDirectory() as tmp:
                events, cache = self.at_now(), p.disk_cache(10 ** 9, pathlib.Path(tmp))
                with mock.patch.object(p.readers, "get_reader") as get, mock.patch.object(p.time, "time", return_value=read):
                    get.return_value.spends.side_effect = lambda a, since: self.spends if a == LOCK["ethereum"] else []
                    p.read_history(["ethereum"], 0, BOOK, cache)
                for listed, want in ((base + 10799, 0), (base + 10800, 2), (base + 50_000, 2)):
                    with mock.patch.object(p, "disk_cache", return_value=cache):
                        code, _, data = command(["--days", "1", "--chain", "ethereum", "--reuse", "1"], events, AssertionError("read again"), now=listed + 60,
                                                listed=p.event_list.stamp(listed))
                    self.assertEqual((code, len(p.held_notes(data)), data["wallets_reused_oldest_read"]), (want, int(not want), p.utc(read)), (read - base, listed - base))


class Utxo(unittest.TestCase):
    def run_one(self, change=None, outputs=None):
        event, txs = incident()
        event[0].update(change or {})
        tx = copy.deepcopy(txs[1])
        if outputs is not None:
            tx["outputs"] = outputs
        return p.classify("bitcoin", [tx], event, BOOK), event[0]["toAddress"]

    def test_internal_move(self):
        _, txs = incident()
        txs[0]["outputs"] = [out(LOCK["bitcoin"], 5)]
        r = p.classify("bitcoin", txs[:1], [], BOOK)
        self.assertEqual((r["rows"][0]["class"], r["alarms"]), ("internal", []))

    def test_overpaid_by_one_unit(self):
        r, user = self.run_one(outputs=[out("bc1qza9df6nslp6346860x0x24gd2w78rq04zeuf4s", 100547)])
        self.assertEqual(kinds(r), ["OVERPAID"])

    def test_paid_in_two_outputs_is_added_up(self):
        user = "bc1qza9df6nslp6346860x0x24gd2w78rq04zeuf4s"
        self.assertEqual(kinds(self.run_one(outputs=[out(user, 100546), out(user, 100546)])[0]), ["OVERPAID"])

    def test_wrong_recipient(self):
        r, _ = self.run_one(outputs=[out("bc1qother", 100546), out(LOCK["bitcoin"], 9)])
        self.assertEqual(kinds(r), ["NO PAYOUT FOUND", "WRONG RECIPIENT"])

    def test_extra_output(self):
        r, _ = self.run_one(outputs=[out("bc1qza9df6nslp6346860x0x24gd2w78rq04zeuf4s", 100546), out("bc1qother", 1)])
        self.assertEqual(kinds(r), ["EXTRA OUTPUT"])

    def test_event_not_payable(self):
        r, _ = self.run_one({"status": {"reason": "x", "status": "Invalid"}})
        self.assertEqual(kinds(r), ["EVENT NOT PAYABLE"])

    def test_a_status_with_a_reason_is_not_payable_whatever_its_word(self):
        for word in p.PAYABLE:
            with self.subTest(word):
                r, _ = self.run_one({"status": {"reason": "x", "status": word}})
                self.assertEqual(kinds(r), ["EVENT NOT PAYABLE"])
                self.assertIn(f"the event's status is '{word}'", r["alarms"][0]["line"])

    def test_a_payout_of_a_transfer_on_its_way_is_no_alarm(self):
        for word in ("CREATED", "TRIGGERED", "PAYMENT_PENDING", "PAYMENT_SIGNING", "PAYMENT_SIGNED", "PAYMENT_SENT", "REWARD_PENDING", "REWARD_SIGNING",
                     "REWARD_SIGNED", "REWARD_SENT", "processing"):
            for recorded in ({}, {"paymentTxId": None}):       # matched by its id, and by recipient and amount
                with self.subTest(word, **recorded):
                    r, _ = self.run_one({"status": word, **recorded})
                    self.assertEqual([(x["class"], x["event"]["id"], x["weak"]) for x in r["rows"]], [("matched", 6176, bool(recorded))])
                    self.assertEqual(r["alarms"], [])

    def test_a_payout_of_a_stopped_transfer_names_its_status(self):
        for word in ("REJECTED", "TIMEOUT", "REACHED_LIMIT", "FRAUD", "UNKNOWN"):
            with self.subTest(word):
                r, _ = self.run_one({"status": word})
                self.assertEqual(kinds(r), ["EVENT NOT PAYABLE"])
                self.assertIn(f"the event's status is '{word}'", r["alarms"][0]["line"])
                self.assertEqual(kinds(self.run_one({"status": word, "paymentTxId": None})[0]), ["UNMATCHED SPEND"])      # nothing names the event

    def test_no_event_and_empty_payload(self):
        _, txs = incident()
        self.assertEqual(kinds(p.classify("bitcoin", txs[:1], [], BOOK)), ["UNMATCHED SPEND"])

    def test_a_spend_that_closed_an_event_says_which(self):
        tx = {"txid": "c1" * 32, "time": 200, "height": 1, "confirmed": True, "fee": 1, "failed": False, "inputs": [out(LOCK["ergo"], 9)], "outputs": [out("stranger", 8)]}
        def run(*spent):
            events = [eth_event(id=n, eventId=f"{n:064x}", toChain="ergo", toAddress="9user", paymentTxId=None, spendTxId=s, triggerTxId=None) for n, s in enumerate(spent, 1)]
            a, = [a for a in p.classify("ergo", [tx], events, BOOK)["alarms"] if a["kind"] == "UNMATCHED SPEND"]
            made, = payout_alarms({"chains": {"ergo": {"alarms": [a], "not_covered": []}}})
            return a["line"].partition(f"{tx['txid']}: ")[2], made.key
        what, key = "0.000000008 erg to stranger", f"payouts/unmatched-spend/ergo/{tx['txid']}"
        for spent, want in (([], "no event explains it"), (["d2" * 32, None], "no event explains it"),
                            ([None, tx["txid"]], "no payout of an event matches it; it is the transaction that closed event 2 on Ergo"),
                            ([tx["txid"]] * 2, "no payout of an event matches it; it is the transaction that closed events 1, 2 on Ergo"),
                            ([tx["txid"]] * 9, "no payout of an event matches it; it is the transaction that closed events 1, 2, 3, 4, 5, 6, 7, 8 on Ergo")):
            self.assertEqual(run(*spent), (f"{want}: {what}", key))

    def test_non_reserve_wallet_is_its_own_alarm(self):
        tx = fixture("ergo-reward-6155")[1][0]
        tx["outputs"] = [out(FEE[0], 10), out(LOCK["ergo"], 5)]
        self.assertEqual(kinds(p.classify("ergo", [tx], [], BOOK)), ["NON-RESERVE WALLET"])

    def test_unknown_asset_is_not_clean(self):
        r, _ = self.run_one({"lockToken": None, "originalToken": None})
        self.assertEqual(kinds(r), ["NOT CHECKED"])

    def test_unconfirmed_runes_amount_is_not_checked(self):
        e = eth_event(toChain="bitcoin-runes", toAddress="bc1puser", paymentTxId="t")
        tx = {"txid": "t", "time": None, "height": None, "confirmed": False, "fee": 1, "failed": False, "inputs": [],
              "outputs": [{"address": "bc1puser", "amount": 330, "tokens": None}]}
        r = p.classify("bitcoin-runes", [tx], [e], BOOK)
        self.assertEqual((r["rows"][0]["fit"], r["alarms"]), ("not checked", []))


    def test_miner_fee_above_the_limit_alarms_on_any_class(self):
        event, txs = incident()
        txs[0].update(inputs=[out(LOCK["bitcoin"], 10 ** 9)], outputs=[out(LOCK["bitcoin"], 5)], fee=10 ** 9 - 5)
        self.assertEqual(kinds(p.classify("bitcoin", txs[:1], [], BOOK)), ["FEE TOO HIGH"])
        for fee, want in ((p.FEE_LIMIT["bitcoin"], []), (p.FEE_LIMIT["bitcoin"] + 1, ["FEE TOO HIGH"])):
            self.assertEqual(kinds(p.classify("bitcoin", [dict(txs[1], fee=fee)], event, BOOK)), want)
        burn = {"txid": "g", "time": 5, "height": 1, "confirmed": True, "fee": 10 ** 14, "failed": False,
                "inputs": [out(LOCK["ergo"], 10 ** 14 + 1)], "outputs": [out(p.MINER_FEE, 10 ** 14), out(LOCK["ergo"], 1)]}
        r = p.classify("ergo", [burn], [], BOOK)
        self.assertEqual((r["rows"][0]["class"], kinds(r)), ("internal", ["FEE TOO HIGH"]))

    def test_fee_limits(self):
        self.assertEqual(set(p.FEE_LIMIT), set(p.ORDER))
        self.assertEqual([c for c, v in p.FEE_LIMIT.items() if v is None], ["binance"])
        self.assertEqual((p.FEE_LIMIT["bitcoin"], p.FEE_LIMIT["doge"]), (7620, 220304220))
        with mock.patch.dict(p.FEE_LIMIT, {"doge": None}):
            lines, _ = p.report({"doge": {"rows": [], "alarms": [], "not_covered": [], "covered": True}})
        self.assertIn("  no miner fee limit is set for this chain: fees are unlimited", lines)


class ContractWallet(unittest.TestCase):
    """Native coin leaves a contract wallet in a transaction somebody else sent."""
    SAFE = "0xc7ffbc04430945a9a71b894b02faeedd1043aaec"

    def tx(self, txid, wallet, to, own):
        return {"txid": txid, "time": 9, "height": 1, "confirmed": True, "fee": 7 if own else None, "failed": False, "input": "0x" if own else None,
                "sent_by_addr": own, "inputs": [out(wallet, 5)], "outputs": [out(to, 5)]}

    def test_native_coin_moved_by_someone_else_is_not_forged(self):
        r = p.classify("binance", [self.tx("0x1", self.SAFE, USER, False)], [], BOOK)
        self.assertEqual(kinds(r), ["UNMATCHED SPEND"])

    def test_one_transaction_out_of_two_wallets_shows_both_payments(self):
        both = [self.tx("0x1", LOCK["binance"], self.SAFE, True), self.tx("0x1", self.SAFE, USER, False)]
        for spends in (both, both[::-1]):
            r = p.classify("binance", spends, [], BOOK)
            self.assertEqual((kinds(r), r["rows"][0]["miner_fee"]), (["UNMATCHED SPEND"], 7))


    def test_outputs_are_joined_only_where_each_history_lists_its_own(self):
        spend = {"txid": "t", "time": 9, "height": 1, "confirmed": True, "fee": 1, "failed": False, "outputs": [out(USER, 8)]}
        row, = p.merge([dict(spend, inputs=[out("a", 5)]), dict(spend, inputs=[out("b", 4)])])
        self.assertEqual((len(row["inputs"]), row["outputs"]), (2, [out(USER, 8)]))    # a UTXO history lists every output already

    def test_what_the_owners_of_a_safe_execute_is_an_alarm(self):
        execution = dict(self.tx("0x1", self.SAFE, USER, True), fee=None, inputs=[out(self.SAFE, 0)], outputs=[], input="0x0d582f13" + "0" * 128)
        r = p.classify("binance", [execution], [], BOOK)
        self.assertEqual(kinds(r), ["UNMATCHED SPEND"])
        self.assertIn("nothing moved, call data 0x0d582f13", r["alarms"][0]["line"])
        foreign = "0x" + "cd" * 20
        r = p.classify("binance", [dict(execution, outputs=[out(USER, 0, (foreign, 7))])], [], BOOK)
        self.assertIn(f"7 units of {foreign} to {USER}", r["alarms"][0]["line"])


class RetiredWallet(unittest.TestCase):
    OLD = next(a for c, r, a in BOOK.wallets if r == "retired")

    def test_every_bridge_held_wallet_is_read(self):
        listed = json.loads((ROOT / "wallets.json").read_text())["wallets"]
        self.assertEqual({(c, a) for c, _, a in BOOK.wallets}, {(w["chain"], w["address"]) for w in listed if w["bridge_held"]})
        with mock.patch.object(p.readers, "get_reader") as get:
            get.return_value.spends.side_effect = lambda a, since: [{"from": a}]
            self.assertIn({"from": self.OLD}, p.read_history(["cardano"], 0, BOOK)["cardano"]["spends"])

    def test_its_spends_are_checked_and_it_is_not_reserve(self):
        tx = {"txid": "r", "time": 5, "height": 1, "confirmed": True, "fee": 1, "failed": False, "inputs": [out(self.OLD, 9)],
              "outputs": [out("addr1stranger", 8)]}
        self.assertEqual(kinds(p.classify("cardano", [tx], [], BOOK)), ["UNMATCHED SPEND"])
        for inside in (LOCK["cardano"], next(w for c, r, w in BOOK.wallets if (c, r) == ("cardano", "cold"))):
            self.assertEqual(kinds(p.classify("cardano", [dict(tx, outputs=[out(inside, 8)])], [], BOOK)), [])
        into = dict(tx, inputs=[out(LOCK["cardano"], 9)], outputs=[out(self.OLD, 8)])
        self.assertEqual(kinds(p.classify("cardano", [into], [], BOOK)), ["NON-RESERVE WALLET"])


class Firo(unittest.TestCase):
    """Real replies: events 6148 and 6155 were each paid twice, event 6162 shows no payment."""

    def test_december(self):
        events, txs = fixture("firo-2026-12")
        r = p.classify("firo", txs, events, BOOK)
        self.assertEqual([(a["kind"], a["event"]) for a in r["alarms"]],
                         [("DUPLICATE PAYOUT", 6148), ("DUPLICATE PAYOUT", 6155), ("NO PAYOUT FOUND", 6162)])
        self.assertEqual({a["txid"] and a["txid"][:8] for a in r["alarms"]}, {"86724184", "0cb23774", None})
        self.assertEqual(sum(x["class"] == "matched" and x["fit"] == "exact" for x in r["rows"]), 3)
        line = {a["event"]: a["line"] for a in r["alarms"]}
        self.assertIn("payment is 1f71843cfea38fa830f83ef03acfadc0973fc64ac554e85402c6a9f0f37ce709 at 2026-12-20 02:43:55; "
                      "this one is not recorded and came first", line[6155])
        self.assertTrue(line[6148].endswith("this one is not recorded"))

    def test_completed_event_created_just_before_the_cut_off_is_still_checked(self):
        events, _ = fixture("firo-2026-12")
        event = [e for e in events if e["id"] == 6162]
        at = event[0]["timestamp"]
        self.assertEqual(kinds(p.classify("firo", [], event, BOOK, since=at + 1, history_from=at)), ["NO PAYOUT FOUND"])
        self.assertEqual(kinds(p.classify("firo", [], event, BOOK, since=at + 9, history_from=at + 1)), [])

    def test_fees_above_the_declared_ones_are_listed_and_do_not_alarm(self):
        events, (reward,) = fixture("ergo-reward-6061")
        history = {"ergo": {"spends": [reward], "not_covered": [], "read": 1}}
        res = p.run(["ergo"], history, events, BOOK, 0, 0)
        lines, code = p.report(res)
        self.assertEqual((code, res["ergo"]["rows"][0]["tied"]), (0, False))
        self.assertIn("  1 rewards not checked against a payout (binance 0, other 1)", lines)
        self.assertIn("FEES ABOVE DECLARED: 1 (in units of the event amount; not an alarm)", lines)
        line = lines[-1]
        self.assertTrue(line.startswith("  event 6061 ("))
        self.assertIn("network fee 23183947 taken, 5000000 declared (4.64 times, ", line)
        row, = p.fees_above(res)
        self.assertEqual((row["fees"]["network"]["taken"], row["fees"]["network"]["ratio"], row["fees"]["bridge"]["ratio"]), (23183947, "4.64", "1.00"))
        res["ergo"]["rows"][0]["fees_taken"]["network"] = 5000000
        self.assertIn("FEES ABOVE DECLARED: 0", p.report(res)[0])

    def test_reward_that_takes_more_than_the_event_amount(self):
        events, (reward,) = fixture("ergo-reward-6155")
        box = next(o for o in reward["outputs"] if o["address"] == p.NETWORK_WALLET)
        token = next(t for t in box["tokens"] if t["amount"] == 500452)
        room = int(events[0]["amount"]) - 8288297701
        for amount, want in ((room, []), (room + 1, ["OVERPAID"])):
            token["amount"] = amount
            self.assertEqual(kinds(p.classify("ergo", [reward], [dict(events[0], toChain="binance")], BOOK)), want)

    def test_foreign_token_or_odd_box_in_a_reward(self):
        events, (reward,) = fixture("ergo-reward-6155")
        for change in (lambda b: b["tokens"].append({"token": "ff" * 32, "amount": 1}), lambda b: b.update(amount=b["amount"] + 1)):
            tx = copy.deepcopy(reward)
            change(next(o for o in tx["outputs"] if o["address"] == p.NETWORK_WALLET))
            self.assertEqual(kinds(p.classify("ergo", [tx], events, BOOK)), ["EXTRA OUTPUT"])

    def test_reward_is_classified_and_tied_to_the_payout(self):
        events, (reward,) = fixture("ergo-reward-6155")
        r = p.classify("ergo", [reward], events, BOOK)
        self.assertEqual((r["rows"][0]["class"], r["alarms"]), ("reward", []))
        self.assertEqual(r["rows"][0]["fees_taken"], {"bridge": 8288297701, "network": 500452})
        paid = [t for t in fixture("firo-2026-12")[1] if t["txid"] == events[0]["paymentTxId"]]
        history = {"ergo": {"spends": [reward], "not_covered": [], "read": 1}, "firo": {"spends": paid, "not_covered": [], "read": 1}}
        with mock.patch.object(_http, "fetch", side_effect=SourceError("offline")):
            res = p.run(["firo", "ergo"], history, events, BOOK, 0, 0, p.reward_source(history, BOOK))
        self.assertTrue(res["ergo"]["rows"][0]["tied"])
        self.assertEqual(res["firo"]["alarms"], [])

    def test_reward_that_takes_too_much_or_pays_a_stranger(self):
        events, (reward,) = fixture("ergo-reward-6155")
        paid = [t for t in fixture("firo-2026-12")[1] if t["txid"] == events[0]["paymentTxId"]]
        greedy, token = copy.deepcopy(reward), events[0]["originalToken"]["ergoSideTokenId"]
        box = next(o for o in greedy["outputs"] if o["address"] == p.NETWORK_WALLET)
        next(t for t in box["tokens"] if t["token"] == token)["amount"] += 1
        r = p.classify("firo", paid, events, BOOK, rewards=lambda e, ask: greedy)
        self.assertEqual(kinds(r), ["OVERPAID"])
        reward["outputs"].append(out("9stranger", 1500000, (token, 5)))
        self.assertEqual(kinds(p.classify("ergo", [reward], events, BOOK)), ["EXTRA OUTPUT"])

    def test_receiver_of_another_chain_and_former_receiver_are_strangers(self):
        events, (reward,) = fixture("ergo-reward-6061")  # from firo, so its fee receivers are paid
        r = p.classify("ergo", [reward], events, BOOK)
        self.assertEqual((r["alarms"], r["rows"][0]["fees_taken"]), ([], {"bridge": 1906941266, "network": 23183947}))
        former = "9ftbNfjPDa7hVsrkb4r15PG84aFaTGYQDYR9bNkW4iYmiahBwzX"
        for address, when, want in (("9fEXn4kGujJwqt3R2ZzPkv2SQ15tind34iHbEQuMA7dAnKUfZq1", reward["time"], ["EXTRA OUTPUT"]),
                                    (former, reward["time"], ["EXTRA OUTPUT"]), (former, 1793000000, [])):
            tx = copy.deepcopy(reward)
            tx["outputs"].append(out(address, 1500000))
            tx["time"] = when
            self.assertEqual(kinds(p.classify("ergo", [tx], events, BOOK)), want)

    def test_shortfall(self):
        events, (reward,) = fixture("ergo-reward-6155")
        paid = copy.deepcopy([t for t in fixture("firo-2026-12")[1] if t["txid"] == events[0]["paymentTxId"]])
        user = next(o for o in paid[0]["outputs"] if o["address"] == events[0]["toAddress"])
        user["amount"] -= 7
        self.assertEqual(kinds(p.classify("firo", paid, events, BOOK, rewards=lambda e, ask: reward)), ["UNDERPAID"])
        no_fee = {"txid": "r", "time": 1, "fee": 0, "inputs": [], "outputs": [], "failed": False}
        self.assertEqual(kinds(p.classify("firo", paid, events, BOOK, rewards=lambda e, ask: no_fee)), ["UNDERPAID"])
        r = p.classify("firo", paid, events, BOOK, rewards=lambda e, ask: None)
        self.assertEqual((kinds(r), r["rows"][0]["fit"]), (["NOT CHECKED"], "no"))
        self.assertIn("paid 0.00000007 FIRO less than due", r["alarms"][0]["line"])
        r = p.classify("firo", paid, [dict(events[0], status="processing")], BOOK, rewards=lambda e, ask: None)
        self.assertEqual((r["alarms"], r["rows"][0]["fit"]), ([], "no"))
        self.assertIn("not explained", r["rows"][0]["notes"][0])
        box = next(o for o in reward["outputs"] if o["address"] == p.NETWORK_WALLET)
        next(t for t in box["tokens"] if t["amount"] == 500452)["amount"] += 7
        r = p.classify("firo", paid, events, BOOK, rewards=lambda e, ask: reward)
        self.assertEqual((r["alarms"], r["rows"][0]["fit"]), ([], "exact with the fees taken"))


class Ergo(unittest.TestCase):
    def setUp(self):
        self.events, self.txs = fixture("ergo-payment-6170")

    def test_payment_and_rewards_in_one_transaction(self):
        r = p.classify("ergo", self.txs, self.events, BOOK)
        self.assertEqual((r["rows"][0]["class"], r["rows"][0]["fit"], r["alarms"]), ("matched", "exact", []))

    def test_user_overpaid_and_stranger_paid(self):
        self.txs[0]["outputs"].append(out(self.events[0]["toAddress"], 1))
        self.assertIn("OVERPAID", kinds(p.classify("ergo", self.txs, self.events, BOOK)))
        self.txs[0]["outputs"][-1]["address"] = "9stranger"
        self.assertEqual(kinds(p.classify("ergo", self.txs, self.events, BOOK)), ["EXTRA OUTPUT"])

    def test_second_payment_without_any_id(self):
        again = copy.deepcopy(self.txs[0])
        again["txid"], user = "again", self.events[0]["toAddress"]
        again["outputs"] = [o for o in again["outputs"] if o["address"] in (user, LOCK["ergo"])]
        self.assertEqual(kinds(p.classify("ergo", self.txs + [again], self.events, BOOK)), ["DUPLICATE PAYOUT"])


class Evm(unittest.TestCase):
    DUE = 880000

    def test_call_data_matches_when_the_recorded_id_is_not_real(self):
        r = p.classify("ethereum", [eth_tx("0x1", self.DUE)], [eth_event()], BOOK)
        self.assertEqual((r["rows"][0]["rule"], r["rows"][0]["fit"], r["alarms"]), ("call-data", "exact", []))

    def test_two_payments_with_one_event_id(self):
        r = p.classify("ethereum", [eth_tx("0x1", self.DUE), eth_tx("0x2", self.DUE, when=300)], [eth_event()], BOOK)
        self.assertEqual([(a["kind"], a["txid"]) for a in r["alarms"]], [("DUPLICATE PAYOUT", "0x2")])

    def test_repeat_of_an_event_older_than_the_history(self):
        e = eth_event(paymentTxId="0xrealfirst")
        r = p.classify("ethereum", [eth_tx("0x2", self.DUE, when=9000)], [e], BOOK, since=8000, history_from=101)
        self.assertEqual([(a["kind"], a["txid"], a["event"]) for a in r["alarms"]], [("DUPLICATE PAYOUT", "0x2", 1)])
        self.assertIn("records payment 0xrealfirst, which is not in the history read", r["alarms"][0]["line"])
        self.assertEqual(p.report({"ethereum": dict(r, not_covered=[], covered=True)})[1], 2)
        r = p.classify("ethereum", [eth_tx("0x2", self.DUE, when=9000)], [e], BOOK, since=8000, history_from=100)
        self.assertEqual((r["rows"][0]["class"], r["alarms"]), ("matched", []))

    def test_the_recorded_payment_counts_even_if_it_came_second(self):
        txs = [eth_tx("0x1", self.DUE), eth_tx("0x2", self.DUE, when=300)]
        r = p.classify("ethereum", txs, [eth_event(paymentTxId="0x2")], BOOK)
        self.assertEqual([(a["kind"], a["txid"]) for a in r["alarms"]], [("DUPLICATE PAYOUT", "0x1")])
        self.assertIn("came first", r["alarms"][0]["line"])

    def test_range_of_an_unlabelled_second_payment(self):
        # due 880,000, fees 120,000: from 868,000 to 900,000
        for amount, want in ((867999, "UNMATCHED SPEND"), (868000, "DUPLICATE PAYOUT"), (900000, "DUPLICATE PAYOUT"), (900001, "UNMATCHED SPEND")):
            r = p.classify("ethereum", [eth_tx("0x1", self.DUE), plain(eth_tx("0x2", amount, when=300))], [eth_event()], BOOK)
            self.assertEqual(kinds(r), [want], amount)
        r = p.classify("ethereum", [eth_tx("0x1", 500000), plain(eth_tx("0x2", 500000, when=300))], [eth_event()], BOOK)
        self.assertEqual(kinds(r), ["NOT CHECKED", "DUPLICATE PAYOUT"])

    def test_choice_among_unpaid_events_that_fit(self):
        def chosen(**second):
            a = eth_event(paymentTxId=None, status="processing")
            b = dict(a, **dict({"id": 2, "eventId": "22" * 32, "timestamp": 150}, **second))
            r = p.classify("ethereum", [plain(eth_tx("0x1", self.DUE))], [a, b], BOOK)
            self.assertEqual(r["alarms"], [])
            return r["rows"][0]["event"]["id"]
        self.assertEqual(chosen(), 2)  # the latest
        self.assertEqual(chosen(amount="1000010"), 1)  # the closest amount
        self.assertEqual(chosen(timestamp=250), 1)  # not one created after the payment
        self.assertEqual(chosen(status={"reason": "x", "status": "Invalid"}), 1)  # not one that may not be paid
        self.assertEqual(chosen(status={"reason": "x", "status": "PAYMENT_SIGNING"}), 1)

    def test_coin_or_another_token_beside_the_due_token(self):
        for extra in (out(USER, 1), out(USER, 0, ("0x" + "ef" * 20, 1))):
            tx = eth_tx("0x1", self.DUE)
            tx["outputs"].append(extra)
            self.assertEqual(kinds(p.classify("ethereum", [tx], [eth_event()], BOOK)), ["OVERPAID"])

    def test_second_payment_without_the_event_id(self):
        r = p.classify("ethereum", [eth_tx("0x1", self.DUE), eth_tx("0x2", self.DUE, "ee" * 32, when=300)], [eth_event()], BOOK)
        self.assertEqual(kinds(r), ["UNMATCHED SPEND"])
        self.assertIn("names event " + "ee" * 32 + ", not in the list", r["alarms"][0]["line"])
        self.assertIn("also fits paid event 1 (", r["alarms"][0]["line"])
        r = p.classify("ethereum", [eth_tx("0x1", self.DUE), plain(eth_tx("0x2", self.DUE, when=300))], [eth_event()], BOOK)
        self.assertEqual(kinds(r), ["DUPLICATE PAYOUT"])

    def test_event_2768_with_three_transactions_is_benign(self):
        events, txs = fixture("ethereum-2768")
        self.assertEqual(len(txs), 3)
        r = p.classify("ethereum", txs, events, BOOK)
        self.assertEqual((sorted(x["class"] for x in r["rows"]), r["alarms"]), (["internal", "matched", "no-value"], []))

    def test_failed_transaction_is_not_a_payment(self):
        failed = eth_tx("0x0", self.DUE, when=150, failed=True, outputs=[])
        r = p.classify("ethereum", [failed, eth_tx("0x1", self.DUE)], [eth_event()], BOOK)
        self.assertEqual((sorted(x["class"] for x in r["rows"]), r["alarms"]), (["failed", "matched"], []))

    def test_forged_log_neither_pays_nor_duplicates(self):
        forged = json.loads((ROOT / "tests/fixtures/routescan_tokentx_forged.json").read_text())["result"][0]
        token = forged["contractAddress"].lower()
        self.assertNotIn(token, ethereum.MAPPED)
        fake = eth_tx("0xfake", self.DUE, when=300, sent_by_addr=False, input=None, fee=None, outputs=[out(USER, 0, (token, self.DUE))])
        r = p.classify("ethereum", [fake, eth_tx("0x1", self.DUE)], [eth_event()], BOOK)
        self.assertEqual((rows(r)["0xfake"]["class"], r["alarms"]), ("forged", []))
        r = p.classify("ethereum", [fake], [eth_event()], BOOK)
        self.assertEqual(kinds(r), ["NO PAYOUT FOUND"])

    def test_mapped_token_moved_by_a_stranger_is_an_alarm(self):
        taken = eth_tx("0xt", 5, to="0x" + "cd" * 20, sent_by_addr=False, input=None, fee=None)
        self.assertEqual(kinds(p.classify("ethereum", [taken], [], BOOK)), ["UNMATCHED SPEND"])

    def test_call_that_moves_nothing_is_an_alarm_unless_it_is_only_an_event_id(self):
        approve = eth_tx("0xa", 5, outputs=[], input="0x095ea7b3" + "00" * 64)
        self.assertEqual(kinds(p.classify("ethereum", [approve], [], BOOK)), ["UNMATCHED SPEND"])
        tail = dict(approve, input=approve["input"] + "11" * 32)
        self.assertIn("WRONG RECIPIENT", kinds(p.classify("ethereum", [tail], [eth_event()], BOOK)))

    def test_event_id_with_another_recipient(self):
        r = p.classify("ethereum", [eth_tx("0x1", self.DUE, to="0x" + "cd" * 20)], [eth_event()], BOOK)
        self.assertEqual(kinds(r), ["NO PAYOUT FOUND", "WRONG RECIPIENT"])


class Units(unittest.TestCase):
    def test_doge_events_are_scaled_and_matched_weakly(self):
        events, txs = fixture("doge-4340")
        r = p.classify("doge", txs, events, BOOK)
        got = r["rows"][0]
        self.assertEqual((got["paid"], got["fit"], got["weak"], kinds(r)), (22403846500, "exact", True, ["AMBIGUOUS PAYMENT"]))
        self.assertIn("event 4340 is COMPLETED and records payment " + events[0]["paymentTxId"], r["alarms"][0]["line"])

    def test_minimum_coin_and_legacy_rsn(self):
        for chain, coin, minimum in (("cardano", "ada", 3_000_000), ("handshake", "hns", 1_000)):
            e = eth_event(toChain=chain, fromChain="ethereum", lockToken={"chain": chain, "id": coin})
            self.assertEqual(p.Due(e, BOOK).main, 880000 + minimum)
        (chain, now), old = next(x for x in p.LEGACY.items() if x[0][0] == "ethereum")
        e = eth_event(lockToken={"chain": chain, "id": now})
        due = p.Due(e, BOOK).main
        r = p.classify("ethereum", [eth_tx("0x1", due, outputs=[out(USER, 0, (old, due))])], [e], BOOK)
        self.assertEqual((r["rows"][0]["fit"], r["alarms"]), ("exact", []))

    def test_merge_keeps_the_inputs_of_both_wallets(self):
        a = eth_tx("0x1", 5)
        self.assertEqual(p.merge([a, dict(a, inputs=[out("0xcold", 1)])])[0]["inputs"], a["inputs"] + [out("0xcold", 1)])

    def test_show_is_exact(self):
        self.assertEqual(p.show(100546, 8), "0.00100546")
        self.assertEqual(p.show(-1234567890123456789012, 18), "-1,234.567890123456789012")


class Coverage(unittest.TestCase):
    def test_a_raising_reader_is_not_covered_and_not_clean(self):
        for error in (NotAvailable("no source"), SourceError("HTTP 429"), KeyError("x")):
            with mock.patch.object(p.readers, "get_reader") as get:
                get.return_value.spends.side_effect = error
                history = p.read_history(["firo"], 0, BOOK)
            res = p.run(["firo"], history, fixture("firo-2026-12")[0], BOOK, 0, 0)
            lines, code = p.report(res)
            self.assertEqual((res["firo"]["covered"], code), (False, 3))
            self.assertTrue(any(x.startswith("firo: NOT COVERED") for x in lines))
            self.assertFalse(any("spends, matched" in x for x in lines))

    def test_a_file_that_was_not_finished_does_not_have_the_name(self):
        """The trigger check of every later run would read it and fail."""
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(tempfile, "TemporaryDirectory", return_value=contextlib.nullcontext(tmp)), \
                    mock.patch.object(p.os, "replace", side_effect=OSError("stopped here")), self.assertRaisesRegex(OSError, "stopped here"):
                command(["--chain", "firo"], [], lambda address, since: [])
            left = list((pathlib.Path(tmp) / "state").iterdir())
            self.assertEqual([x.suffix for x in left], [".tmp"])
            self.assertEqual([x for x in left if x.match("payout-replay-*.json")], [])

    def test_lock_wallet_not_read_does_not_make_payouts_missing(self):
        def spends(address, since):
            if address == LOCK["ethereum"]:
                raise SourceError("HTTP 429")
            return []
        events = [eth_event(id=i, eventId=f"{i:064x}") for i in range(3)]
        with mock.patch.object(p.readers, "get_reader") as get:
            get.return_value.spends.side_effect = spends
            history = p.read_history(["ethereum"], 0, BOOK)
        res = p.run(["ethereum"], history, events, BOOK, 0, 0)
        lines, code = p.report(res)
        self.assertEqual((res["ethereum"]["covered"], res["ethereum"]["alarms"], code), (True, [], 3))
        self.assertIn("  completed events not checked for a payout: lock wallet not read", lines)
        self.assertTrue(any(x.startswith(f"ethereum: NOT COVERED lock wallet {LOCK['ethereum']}") for x in lines))
        history["ethereum"]["not_covered"] = [("cold", "0xcold", "x")]  # the lock wallet read: they are checked
        res = p.run(["ethereum"], history, events, BOOK, 0, 0)
        self.assertEqual((kinds(res["ethereum"]), p.report(res)[1]), (["NO PAYOUT FOUND"] * 3, 2))

    def test_malformed_event_costs_neither_the_run_nor_silence(self):
        events, txs = fixture("firo-2026-12")
        bad = [dict(events[0], id=1, eventId="ab" * 32, toChain="cardano", amount=None),
               dict(events[0], id=2, eventId="ac" * 32, toChain="litecoin")]
        code, text, data = command(["--days", "36500"], events + bad, lambda a, since: txs if a == LOCK["firo"] else [])
        self.assertEqual((code, text.count("!! DUPLICATE PAYOUT")), (2, 2))
        self.assertRegex(text, "NO PAYOUT FOUND cardano .* event 1: malformed, TypeError")
        self.assertIn("event 2 goes to chain 'litecoin', which this check does not know: not checked", text)
        code, text, data = command(["--days", "36500"], events + [dict(bad[0], timestamp=None)], lambda a, since: txs if a == LOCK["firo"] else [])
        self.assertEqual((code, text.count("!! DUPLICATE PAYOUT"), data["chains"]["cardano"]["covered"]), (2, 2, False))
        self.assertIn(f"cardano: NOT COVERED lock wallet {LOCK['cardano']}: read, but the check failed: TypeError", text)

    def test_days_below_one_is_refused(self):
        for days in ("0", "-5"):
            with self.assertRaises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()) as said, \
                    mock.patch.object(p, "read_history", side_effect=AssertionError("ran")):
                p.main(["--days", days, "--chain", "firo"])
            self.assertEqual(stop.exception.code, 2)
            self.assertIn("--days must be at least 1", said.getvalue())

    def test_reused_histories_are_dated_and_do_not_make_payouts_missing(self):
        events, txs = fixture("firo-2026-12")
        read = next(e for e in events if e["id"] == 6162)["timestamp"] - 1
        old = [t for t in txs if t["time"] <= read]
        now = max(t["time"] for t in txs) + 3600
        with tempfile.TemporaryDirectory() as tmp:
            cache = p.disk_cache(10 ** 9, pathlib.Path(tmp))
            with mock.patch.object(p.readers, "get_reader") as get, mock.patch.object(p.time, "time", return_value=read):
                get.return_value.spends.return_value = old
                p.read_history(["firo"], 0, BOOK, cache)
            self.assertEqual(cache.reused, [])
            with mock.patch.object(p, "disk_cache", return_value=cache):
                code, text, data = command(["--days", "36500", "--chain", "firo", "--reuse", "1"], events, AssertionError("read again"), now)
        self.assertIn(f"wallet histories reused, oldest read {p.utc(read)} UTC", text)
        self.assertEqual(data["wallets_reused_oldest_read"], p.utc(read))
        self.assertNotIn("NO PAYOUT FOUND", text)

    def test_a_reused_history_does_not_repeat_the_calls_of_its_read(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(p.readers, "get_reader") as get:
            get.return_value.spends.return_value = History([], ["proof", binance.CALLS + "1 eth_blockNumber (5 units)"])
            cache = p.disk_cache(10 ** 9, pathlib.Path(tmp))
            self.assertEqual([len(cache("binance", "0xa", 0).notes) for _ in range(2)], [2, 1])
            self.assertEqual(cache("binance", "0xa", 0).notes, ["proof"])

    def test_none_is_not_an_empty_history(self):
        with mock.patch.object(p.readers, "get_reader") as get:
            get.return_value.spends.return_value = None
            self.assertEqual(p.read_history(["firo"], 0, BOOK)["firo"]["read"], 0)

    def test_exit_codes(self):
        clean = {"rows": [], "alarms": [], "not_covered": [], "covered": True}
        self.assertEqual(p.report({"firo": clean})[1], 0)
        self.assertEqual(p.report({"firo": dict(clean, alarms=[{"line": "x", "time": ""}])})[1], 2)
        self.assertEqual(p.report({"firo": dict(clean, alarms=[{"line": "x", "time": ""}], not_covered=[("cold", "a", "b")])})[1], 2)
        self.assertEqual(p.report({"firo": dict(clean, not_covered=[("cold", "a", "b")])})[1], 3)

    def test_binance_reader_is_reported_as_not_covered(self):
        with mock.patch.object(_http, "_transport", side_effect=AssertionError("network")), \
                mock.patch.dict(os.environ, {"NODEREAL_API_KEY": ""}), mock.patch.object(binance, "ENV_FILE", ROOT / "no-such-file"):
            h = p.read_history(["binance"], 0, BOOK)["binance"]
        self.assertEqual((h["read"], len(h["not_covered"])), (0, 3))
        self.assertIn("NODEREAL_API_KEY", h["not_covered"][0][2])

    def test_history_not_proven_complete_is_checked_and_never_clean(self):
        cold = next(a for c, r, a in BOOK.wallets if c == "binance" and r == "cold")
        paid = {"txid": "0x1", "time": 9, "height": 1, "confirmed": True, "fee": None, "failed": False, "input": None, "sent_by_addr": False,
                "inputs": [out(cold, 5)], "outputs": [out(USER, 5)]}

        def read(address, since):
            return History([paid], ["proof"], "nothing counts it") if address == cold else History([], ["whole"])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(p.readers, "get_reader") as get:
            get.return_value.spends.side_effect = read
            for cache in (None, p.disk_cache(10 ** 9, pathlib.Path(tmp)), p.disk_cache(10 ** 9, pathlib.Path(tmp))):
                h = p.read_history(["binance"], 0, BOOK, cache)
                lines, code = p.report(p.run(["binance"], h, [], BOOK, 0, 0))
                self.assertEqual(code, 2)
                self.assertIn(f"  history of cold wallet {cold}: proof", lines)
                self.assertTrue(any(x.startswith(f"binance: NOT COVERED cold wallet {cold}: 1 spends read") for x in lines))
                self.assertTrue(any("UNMATCHED SPEND binance" in x for x in lines))
            self.assertEqual(get.return_value.spends.call_count, 6)    # the third round came from the disk
            paid["outputs"] = [out(LOCK["binance"], 5)]
            lines, code = p.report(p.run(["binance"], p.read_history(["binance"], 0, BOOK), [], BOOK, 0, 0))
        self.assertEqual(code, 3)

    def test_command_line_writes_the_replay_and_returns_the_code(self):
        events, txs = fixture("firo-2026-12")
        code, text, data = command(["--days", "36500", "--chain", "firo"], events, lambda a, since: txs)
        self.assertEqual((code, data["exit"], len(data["chains"]["firo"]["rows"])), (2, 2, 5))
        self.assertEqual(text.count("!! DUPLICATE PAYOUT"), 2)
        self.assertIsInstance(data["chains"]["firo"]["rows"][0]["paid"], str)
        self.assertEqual(data["fees_above_declared"], [])


if __name__ == "__main__":
    unittest.main()
