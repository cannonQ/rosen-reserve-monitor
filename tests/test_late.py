"""Offline tests of checks/late.py, of the times that readers/deposits.py gives it, and of its place in a run. No network.   python3 -m unittest tests.test_late"""
import collections
import contextlib
import copy
import io
import json
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import late, payouts as P, reserves as R, run, status  # noqa: E402
from readers import BadReply, SourceError, _http, deposits  # noqa: E402
from tests import test_run  # noqa: E402
from tests.test_status import custody, on_page  # noqa: E402
from tests.test_watchers import World, document as watchers_file  # noqa: E402
from tests.test_ergo_scan import Stubbed  # noqa: E402

AT = R.seconds("2026-12-24T18:40:00Z")      # when the payouts were read
H = 3600
BOOK = P.Book()
CUSTODY = custody()
DAYS = 30
NOT_FOR_READERS = r"\w+(Error|Exception)\b|BadReply|NotAvailable|Unknown\b|Disconnected|gaierror|Traceback|\.cache|state/|/home|\(path\)|\.py\b|Errno"


def h(n):
    return f"{n:064x}"


def token(chain, name):
    """The id of a token on a chain, as the Rosen list has it."""
    return next({"chain": chain, "id": x["tokenId"]} for t in BOOK.sets.values() for c, x in t.items() if c == chain and x["name"] == name)


def event(n, hours=1.0, to="ergo", chain="cardano", name="ADA", amount=1_000_000_000, state="processing", **more):
    return {"id": n, "eventId": h(n + 10 ** 6), "status": state, "fromChain": chain, "toChain": to, "fromAddress": "a", "toAddress": "b", "amount": str(amount), "bridgeFee": "10000000",
            "networkFee": "20000000", "sourceTxId": h(n), "lockToken": token(chain, name), "triggerTxId": None, "spendTxId": None, "paymentTxId": None, "timestamp": int(AT - hours * H) + 60} | more


def match(e, hours, rule="txid", fee=1000, **more):
    """A row of the payout file: a payout of e, so many hours after its deposit."""
    return {"class": "matched", "chain": e["toChain"], "txid": h(e["id"] + 5000), "time": P.utc(e["timestamp"] - 60 + int(hours * H)), "rule": rule, "event": {"id": e["id"]}, "miner_fee": fee} | more


def weak_match(e, hours):
    """The same, made by the payout check itself from a payment to the recipient that no id ties to e. So it has the names that the check uses."""
    due = P.Due(e, BOOK)
    lock = next(a for c, role, a in BOOK.wallets if (c, role) == (e["toChain"], "lock"))
    paid = lambda address: {"address": address, "amount": P.MINIMUM[e["toChain"]] if due.token else due.main, "tokens": [{"token": due.token, "amount": due.main}] if due.token else []}
    tx = {"txid": h(e["id"] + 5000), "time": e["timestamp"] - 60 + int(hours * H), "height": 1, "confirmed": True, "fee": 1000, "failed": False, "inputs": [paid(lock)], "outputs": [paid(e["toAddress"])]}
    row, = P.classify(e["toChain"], [tx], [e], BOOK)["rows"]
    return row


def fee_row(chain, fee, **more):
    """An older payout, which shows what a fee is."""
    return {"class": "matched", "chain": chain, "txid": h(9), "time": P.utc(AT - 20 * 86400), "rule": "txid", "event": {"id": 99}, "miner_fee": fee} | more


def payout_file(rows=(), unread=(), days=DAYS):
    return {"run": P.utc(AT), "since": P.utc(AT - days * 86400), "chains": {c: {"rows": [r for r in rows if r["chain"] == c], "alarms": [], "not_covered": [], "covered": c not in unread, "payouts_checked": True}
                                                                            for c in status.CHAINS}}


def step_file(events, lost=(), **times):
    """late.json. The chain gives a time one minute before that of the Rosen list."""
    found = {late.key_of(e): {"error": "x.test: down"} if e.get("id") in lost else {"time": e["timestamp"] - 60, "source": "x.test"} for e in events}
    return {"read_from": R.stamp(AT), "read_to": R.stamp(AT + 20), "events_read": {"read_from": R.stamp(AT - 100), "read_to": R.stamp(AT - 90)}, "events": events, "deposits": found}


def with_hot(chain, coin=None, **tokens):
    """The custody document with other amounts in the hot wallet of a chain: the coin, and by asset key the token. None: not there."""
    doc = copy.deepcopy(CUSTODY)
    if coin is not None:
        doc["chains"][chain]["wallets"]["lock"][0]["native_coin"]["raw"] = coin
    for key, raw in tokens.items():
        a = next(a for c in doc["chains"].values() for a in c["native_assets"] if a["key"] == key.replace("_", ":"))
        x = a["circulating"]["by_chain"][chain]
        x["hot_wallet"] = None if raw is None else dict(x["hot_wallet"] or {"decimals": x["decimals"]}, raw=raw)
    return doc


class Blocks(unittest.TestCase):
    def make(self, events, rows=(), scan=None, wallets=CUSTODY, lost=(), watch=None, **more):
        b = late.block(step_file(events, lost), payout_file(rows, **more), scan, wallets, watch)
        self.assertEqual(status.transfer_faults(b), [])
        late.lines(b)
        return b

    def one(self, e, *args, **more):
        b = self.make([e], *args, **more)
        self.assertEqual(b["left_out"], [])
        return b["transfers"][0]


class States(Blocks):
    def test_the_limit_of_three_hours(self):
        for seconds, state, hours in ((3 * H - 1, "active", "2.9"), (3 * H, "slow", "3.0"), (3 * H + 1, "slow", "3.0"), (0, "active", "0.0")):
            with self.subTest(seconds):
                r = self.one(event(1, timestamp=AT - seconds + 60))
                self.assertEqual((r["state"], r["seconds"], r["hours"], r["hot_wallet"] is not None), (state, seconds, hours, state == "slow"))

    def test_the_clock_starts_with_the_block_of_the_deposit_and_not_with_the_list(self):
        e = event(1, timestamp=AT - 3 * H + 60)
        self.assertEqual((self.one(e)["state"], self.one(e, lost=[1])["state"]), ("slow", "active"))

    def test_a_deposit_that_was_not_read_is_labelled(self):
        r = self.one(event(1, 5), lost=[1])
        self.assertEqual((r["deposit"]["from_chain"], r["deposit"]["source"], r["deposit"]["time"]), (False, "deposit time from Rosen's list, chain not read", r["deposit"]["listed"]))
        self.assertIn("the deposit was not read from its chain: x.test: down", r["note"])
        self.assertIn("deposit time from Rosen's list, chain not read", "\n".join(late.lines(self.make([event(1, 5)], lost=[1]))))
        r = self.one(event(1, 5))
        self.assertEqual((r["deposit"]["from_chain"], r["deposit"]["source"]), (True, "chain read, x.test"))
        self.assertNotEqual(r["deposit"]["time"], r["deposit"]["listed"])

    def test_paid(self):
        e = event(1, 10, state="COMPLETED")
        for rule in late.BY_ID:
            r = self.one(e, [match(e, 1.25, rule)])
            self.assertEqual((r["state"], r["hours"], r["payout"]["tx"], r["payout"]["rule"], r["hot_wallet"]), ("processed", "1.2", h(5001), rule, None))

    def test_a_deposit_that_its_chain_does_not_show(self):
        """The chain did answer, so the label must not say that it was not read."""
        file = step_file([event(1, 5)])
        file["deposits"][late.key_of(event(1, 5))] = {"error": late.NO_BLOCK}
        b = late.block(file, payout_file(), None, CUSTODY)
        self.assertEqual(status.transfer_faults(b), [])
        r = b["transfers"][0]
        self.assertEqual((r["deposit"]["from_chain"], r["deposit"]["source"], r["deposit"]["time"]),
                         (False, "deposit time from Rosen's list, the chain shows no block for it", r["deposit"]["listed"]))
        self.assertIn("the chain shows no block for the deposit", r["note"])
        self.assertNotIn("not read", r["note"])
        self.assertNotIn("chain not read", "\n".join(late.lines(b)))

    def test_a_weak_match_and_an_unconfirmed_payout_are_not_paid(self):
        e = event(1, 5)
        for row, said in ((weak_match(e, 1), "a payment that may be this one was seen"), (match(e, 1, time="unconfirmed"), "a payout of it was seen that is not confirmed yet")):
            with self.subTest(said):
                r = self.one(e, [row])
                self.assertEqual((r["state"], r["payout"], r["maybe_paid"]), ("slow", None, True))
                self.assertIn(said, r["note"])
                self.assertEqual((r["hot_wallet"]["finding"], r["hot_wallet"]["wallet_was_read"], r["hot_wallet"]["note"]), ("not read", True, late.MAY_HAVE_LEFT))     # its own payout may have left the wallet
        self.assertIs(self.one(e)["maybe_paid"], False)
        self.assertIs(self.one(e, [match(e, 1), weak_match(e, 2)])["maybe_paid"], False)      # paid by its id: nothing is open

    def test_a_payout_that_fits_a_paid_transfer_too_is_not_called_paid(self):
        """Before and after the payout check raises its alarm: the list says the same."""
        paid, waits = event(1, 30, state="COMPLETED", paymentTxId=h(5001)), event(2, 9)
        old, new = weak_match(paid, 2), weak_match(waits, 8)
        due = P.Due(waits, BOOK)
        lock = next(a for c, role, a in BOOK.wallets if (c, role) == ("ergo", "lock"))
        put = lambda address: {"address": address, "amount": P.MINIMUM["ergo"], "tokens": [{"token": due.token, "amount": due.main}]}
        txs = [{"txid": r["txid"], "time": R.seconds(r["time"].replace(" ", "T") + "Z"), "height": 1, "confirmed": True, "fee": 1000, "failed": False, "inputs": [put(lock)], "outputs": [put("b")]}
               for r in (old, new)]
        for as_of, alarms in ((AT, []), (AT + 2 * H, ["AMBIGUOUS PAYMENT"])):
            rows = P.classify("ergo", txs, [paid, waits], BOOK, as_of=as_of)["rows"]
            self.assertEqual((rows[1]["event"]["id"], rows[1]["alarms"], "held" in rows[1]), (2, alarms, not alarms))
            b = self.make([paid, waits], rows)
            r = {r["event"]: r for r in b["transfers"]}
            self.assertEqual((r[1]["state"], r[2]["state"], r[2]["payout"], r[2]["maybe_paid"]), ("processed", "slow", None, True))
            self.assertIn(late.WEAK, r[2]["note"])

    def test_the_words_of_the_list_alone_do_not_make_it_paid(self):
        """The list can be read after the payouts. Then it knows of a payment that the payout file does not have: not paid for us, and not said to be unpaid either."""
        r = self.one(event(1, 5, state="COMPLETED", paymentTxId=h(7)))
        self.assertEqual((r["state"], r["maybe_paid"]), ("slow", True))
        self.assertIn("Rosen's list names a payment, and our own check found no confirmed payout with its id", r["note"])
        self.assertEqual((r["hot_wallet"]["finding"], r["hot_wallet"]["wallet_was_read"], r["hot_wallet"]["note"]), ("not read", True, late.MAY_HAVE_LEFT))
        for more in ({"state": "COMPLETED"}, {"paymentTxId": h(7)}):
            r = self.one(event(1, 5, **more))
            self.assertEqual((r["state"], r["maybe_paid"], r["hot_wallet"]["finding"]), ("slow", True, "not read"), more)
        r = self.one(event(1, 5))
        self.assertEqual((r["maybe_paid"], r["hot_wallet"]["finding"] == "not read"), (False, False))

    def test_stopped(self):
        for state in ("REJECTED", {"status": "Seized", "severity": "error", "reason": "x"}):
            b = self.make([event(1, 5, state=state), event(2, 100, state=state)])
            self.assertEqual([(r["event"], r["state"], r["hours"]) for r in b["transfers"]], [(1, "stopped", None)])

    def test_the_receiving_history_was_not_read(self):
        b = self.make([event(1, 5)], unread=["ergo"])
        r, n = b["transfers"][0], b["counts"][0]
        self.assertEqual((r["state"], r["hours"], r["hot_wallet"]), ("not_read", None, None))
        self.assertIn("whether it was paid is not known", r["note"])
        self.assertEqual((n["chain"], n["payouts_checked"], n["to"]["not_read"], n["to"]["slow"]), ("ergo", False, 1, 0))

    def test_older_than_the_payouts_that_were_read(self):
        self.assertEqual(self.one(event(1, 24 * 40))["state"], "slow")
        self.assertEqual(self.one(event(1, 24 * 40, paymentTxId=h(7)))["state"], "not_read")

    def test_the_trigger(self):
        e = event(1, 1)
        self.assertIsNone(self.one(e)["trigger"])       # none yet: it is in the list all the same
        t = {"event": e["eventId"], "tx": h(70), "box": h(71), "height": 5, "time": AT - 1800}
        later = t | {"tx": h(80), "box": h(81), "height": 6}
        r = self.one(e, scan={"table": {"triggers": {x["box"]: x for x in (later, t)}}})
        self.assertEqual((r["trigger"]["tx"], r["trigger"]["time"]), (h(70), R.stamp(AT - 1800)))
        r = self.one(event(1, 1, triggerTxId=h(72)))
        self.assertEqual(r["trigger"], {"tx": h(72), "time": None, "source": "Rosen's list, not in our own table"})

    def test_whether_the_triggers_were_read(self):
        """No trigger in the block is one thing when the table was read and another when there was none, or one that ends too long before the payouts were read."""
        table = lambda **meta: {"table": {"triggers": {}, "meta": meta}}
        for scan, want in ((None, False), (table(scanned_to_time=AT - 1200), True), (table(scanned_to_time=AT + 60), True), (table(scanned_to_time=AT - 7200), True), (table(scanned_to_time=AT - 7201), False),
                           (table(scanned_to_time=AT - 9 * H), False), (table(), False), ({"table": {"triggers": {}}}, False)):
            b = self.make([event(1, 1)], scan=scan)
            self.assertIs(b["triggers_read"], want)
            self.assertIsNone(b["transfers"][0]["trigger"])
        self.assertIsNone(late.not_read("x")["triggers_read"])

    def test_the_window_and_the_counts(self):
        """72 hours to the second, and each older one that is not paid. Counted once for the chain it left and once for the chain it goes to.
        An older one that was paid within the 72 hours is in the list and in no count."""
        inside, outside = event(1, 72), event(2, timestamp=AT - 72 * H + 59)
        lately, before = event(6, 100, state="COMPLETED"), event(7, 101, state="COMPLETED")
        events = [inside, outside, event(3, 1), event(4, 200), event(5, 4, to="binance")]
        b = self.make([*events, lately, before], [match(inside, 1), match(outside, 1), match(lately, 28), match(before, 29 - 1 / H)])
        self.assertEqual([(r["event"], r["state"]) for r in b["transfers"]], [(3, "active"), (5, "slow"), (1, "processed"), (2, "processed"), (6, "processed"), (4, "slow")])
        self.assertEqual(b["counts"], self.make(events, [match(inside, 1), match(outside, 1)])["counts"])
        n = {c["chain"]: c for c in b["counts"]}
        self.assertEqual([n["ergo"]["to"][k] for k in ("active", "slow", "processed", "slow_older")], [1, 0, 1, 1])
        self.assertEqual([n["cardano"]["from"][k] for k in ("active", "slow", "processed", "slow_older")], [1, 1, 1, 1])
        self.assertEqual([n["binance"]["to"]["slow"], len(n)], [1, 9])

    def test_both_directions(self):
        """Firo to Ethereum is in the `from` of firo and in the `to` of ethereum, and nowhere else."""
        none = dict.fromkeys(status.TRANSFER_COUNTS, 0)
        e = event(1, 20, "ethereum", "firo", "FIRO", state="COMPLETED")
        for rows, hours, want in (([], 1, {"active": 1}), ([], 5, {"slow": 1}), ([], 100, {"slow_older": 1}), ([match(e, 2)], 20, {"processed": 1}), ([match(e, 3)], 20, {"processed": 1}),
                                  ([match(e, 3 + 1 / H)], 20, {"processed": 1, "processed_late": 1})):
            with self.subTest(want, hours=hours):
                b = self.make([e | {"timestamp": int(AT - hours * H) + 60}], rows)
                self.assertEqual({(c["chain"], way): c[way] for c in b["counts"] for way in status.WAYS if c[way] != none}, {("firo", "from"): none | want, ("ethereum", "to"): none | want})
        b = self.make([event(1, 5, "ethereum", "firo", "FIRO", state="REJECTED")])
        self.assertTrue(all(c[way] == none for c in b["counts"] for way in status.WAYS))       # stopped: in the list, in no set
        self.assertIn("1 stopped", late.lines(b)[0])
        text = "\n".join(late.lines(self.make([e, event(2, 1, "firo", "ergo", "rsFIRO")], [match(e, 5)])))
        self.assertIn("    firo: sent from it 0 active, 0 slow, 1 processed (1 slow); to be received on it 1 active, 0 slow, 0 processed\n", text)
        self.assertIn("    ethereum: to be received on it 0 active, 0 slow, 1 processed (1 slow)\n", text)

    def test_amounts_in_the_units_of_each_chain(self):
        """DOGE has 8 decimals at home and 6 elsewhere. The list has it in 6."""
        r = self.one(event(1, 1, "ergo", "doge", "DOGE", 100_000_000))
        self.assertEqual((r["token"], r["amount"]["raw"], r["amount"]["decimals"], r["amount"]["text"]), ({"from": "DOGE", "to": "rsDOGE"}, "10000000000", 8, "100.00000000"))
        self.assertEqual((r["due"]["raw"], r["due"]["decimals"]), ("70000000", 6))
        r = self.one(event(1, 1, "doge", "ergo", "rsDOGE", 100_000_000))
        self.assertEqual((r["amount"]["raw"], r["due"]["raw"]), ("100000000", str(70_000_000 * 100 + P.MINIMUM["doge"])))

    def test_one_bad_row_does_not_cost_the_others(self):
        b = self.make([event(1, 1, toChain="moon"), event(2, 1), event(3, 1, amount="x"), event(4, 1, lockToken={"chain": "ergo", "id": "none"})])
        self.assertEqual([x["event"] for x in b["left_out"]], [1])
        self.assertEqual({r["event"]: r["due"] is None for r in b["transfers"]}, {2: False, 3: True, 4: True})
        self.assertIn("left out: event 1: ", "\n".join(late.lines(b)))

    def test_an_odd_row_of_the_list_does_not_cost_the_list(self):
        good = event(1, 1)
        for odd, why in (({"sourceTxId": None}, "no deposit transaction"), ({"sourceTxId": ""}, "no deposit transaction"), ({"eventId": None}, "no event id"), ({"eventId": " "}, "no event id"),
                         ({"triggerTxId": 5}, "trigger"), ({"timestamp": AT * 1000}, "its time in the list"), ({"timestamp": 10 ** 20}, "an unexpected error"), ({"id": 1}, "more than once"), ({"id": "2"}, "event number"), ({"id": True}, "event number")):
            with self.subTest(odd):
                b = self.make([good, event(2, 5) | odd])
                self.assertEqual([r["event"] for r in b["transfers"]], [1])
                self.assertEqual([x["event"] for x in b["left_out"]], [odd.get("id", 2)])
                self.assertIn(why, b["left_out"][0]["why"])
        for old in (5, 300):
            bare = event(2, old)
            del bare["id"]
            self.assertEqual(late.candidates([bare], payout_file(), AT), [bare])      # the step does not stop at it
            b = self.make([good, bare])
            self.assertEqual(([r["event"] for r in b["transfers"]], b["left_out"]), ([1], [{"event": None, "why": "its event number is no whole number"}]))
            self.assertIn("left out: event without a number: its event number", "\n".join(late.lines(b)))
        self.assertEqual([len(self.make([good, event(2, 5, triggerTxId=x)])["transfers"]) for x in (None, "", h(5))], [2, 2, 2])

    def test_the_older_unpaid_ones_are_read_at_all(self):
        """The choice of the rows for the step."""
        doc = payout_file([match(event(7, 200), 1), match(event(9, 100), 99.9), match(event(10, 100), 28), match(event(11, 100), 27.9)])
        kept = late.candidates([event(1, 77), event(2, 200), event(3, 200, state="COMPLETED"), event(4, 200, state="REJECTED"), event(5, 24 * 40, state="COMPLETED"),
                                event(6, 24 * 40), event(7, 200), event(8, 77, state="COMPLETED"), event(9, 100, state="COMPLETED"), event(10, 100), event(11, 100)], doc, AT)
        self.assertEqual([e["id"] for e in kept], [1, 2, 3, 6, 8, 9, 10])
        self.assertEqual([e["id"] for e in late.candidates([event(1, 1), event(3, 200, state="COMPLETED")], None, AT)], [1])


class HotWallet(Blocks):
    ADA = 970_000_000       # what is due to event(): the amount less both fees

    def finding(self, *args, **more):
        return self.one(*args, **more)["hot_wallet"]

    def test_enough_and_one_unit_less(self):
        for raw, want in ((self.ADA, "enough"), (self.ADA - 1, "not enough")):
            w = self.finding(event(1, 5), [fee_row("ergo", 1_500_000)], wallets=with_hot("ergo", cardano_ADA=raw))
            self.assertEqual((w["finding"], w["token"]["holds"]["raw"], w["token"]["needs"]["raw"]), (want, str(raw), str(self.ADA)))
        self.assertIn("a payout made between the two reads", w["note"])
        self.assertEqual((w["payouts_read"], w["wallet_read"], w["address"]), (R.stamp(AT), CUSTODY["chains"]["ergo"]["read_window"], CUSTODY["chains"]["ergo"]["wallets"]["lock"][0]["address"]))

    def test_the_coin_for_the_fee(self):
        rows = [fee_row("ergo", 1_500_000), fee_row("ergo", 2_000_000, event=None, **{"class": "internal"})]
        for coin, want in ((2_000_000 + P.MINIMUM["ergo"], "enough"), (1_999_999 + P.MINIMUM["ergo"], "not enough")):
            w = self.finding(event(1, 5), rows, wallets=with_hot("ergo", coin, cardano_ADA=self.ADA))
            self.assertEqual((w["finding"], w["fee"]["needs"]["raw"], w["fee"]["with_payouts"]["raw"], w["fee"]["on_top"]), (want, "2000000", str(P.MINIMUM["ergo"]), False))

    def test_the_coin_that_goes_with_a_payout_of_a_token(self):
        """RSN to Cardano: the recipient also gets 3 ADA. The fee alone is not enough."""
        rows, e = [fee_row("cardano", 400_000)], event(1, 5, "cardano", "ergo", "RSN", 100_000_000)
        for coin, want in ((3_400_000, "enough"), (3_399_999, "not enough"), (400_000, "not enough")):
            b = self.make([e], rows, wallets=with_hot("cardano", coin, ergo_RSN=70_000_000))
            w = b["transfers"][0]["hot_wallet"]
            self.assertEqual((w["finding"], w["token"]["enough"], w["fee"]["enough"], w["fee"]["needs"]["raw"], w["fee"]["with_payouts"]["raw"]), (want, True, want == "enough", "400000", "3000000"))
        self.assertIn("it holds 0.4000 ADA, needs 0.4000 for the chain fee plus 3.0000 that goes out with the payouts", "\n".join(late.lines(b)))

    def test_the_coin_for_the_older_unpaid_ones(self):
        """Each older one in any token carries coin too, and an older one in the coin itself takes what is due to it. A paid, a stopped and a later one take nothing.
        A payout of a token on Ethereum carries no coin, so there only the one in the coin is named."""
        for chain, source, name, named in (("ethereum", "cardano", "rsETH", [2]), ("cardano", "ergo", "rsADA", [1, 2, 6])):
            old, coin, now = event(1, 7, chain, "ergo", "RSN", 100_000_000), event(2, 6, chain, source, name, 100_000_000), event(3, 5, chain, "ergo", "RSN", 100_000_000)
            other = event(6, 8, chain, "ergo", "rsDOGE", 100_000_000)
            due = P.Due(coin, BOOK).main
            more = 3 * P.MINIMUM[chain] + due
            for have, want in ((more + 7, "enough"), (more + 6, "not enough")):
                with self.subTest(chain, want=want):
                    b = self.make([old, coin, now, other, event(4, 4, chain, "ergo", "RSN", 100_000_000), coin | {"id": 5, "status": "REJECTED"}], [fee_row(chain, 7)], wallets=with_hot(chain, have, ergo_RSN=10 ** 12))
                    w = next(r["hot_wallet"] for r in b["transfers"] if r["event"] == 3)
                    self.assertEqual((w["finding"], w["older_unpaid"], w["fee"]["with_payouts"]["raw"], w["fee"]["enough"]), (want, [1], str(more), want == "enough"))
                    self.assertEqual(sorted(w["fee"]["older_unpaid"]), named)

    def test_the_coin_that_older_tokens_take_from_a_payout_in_the_coin(self):
        """An older payout of RSN takes 3 ADA of the wallet that the ADA is paid from. The figures of the finding still add up."""
        old, now = event(1, 7, "cardano", "ergo", "RSN", 100_000_000), event(2, 5, "cardano", "ergo", "rsADA", 100_000_000)
        due = P.Due(now, BOOK).main
        for spare, want in ((0, "enough"), (-1, "not enough")):
            coin = due + P.MINIMUM["cardano"] + 400_000 + spare
            doc = with_hot("cardano", coin)
            next(w for a in doc["chains"]["cardano"]["native_assets"] if a["key"] == "cardano:ADA" for w in a["custody"]["by_wallet"] if w["role"] == "lock")["raw"] = coin
            b = self.make([old, now], [fee_row("cardano", 400_000)], wallets=doc)
            w = next(r["hot_wallet"] for r in b["transfers"] if r["event"] == 2)
            self.assertEqual((w["finding"], w["token"]["needs"]["raw"], w["older_unpaid"], w["fee"]["older_unpaid"], w["fee"]["with_payouts"], w["fee"]["on_top"]),
                             (want, str(due + P.MINIMUM["cardano"]), [], [1], None, True))
            self.assertIn("with 1 older unpaid", "\n".join(late.lines(b)))

    def test_an_older_one_that_may_already_be_paid_is_left_out(self):
        """The wallet has what the slow one needs. An older one with a weak or an unconfirmed payout does not take it, and the note names it."""
        done = event(1, 7, state="COMPLETED")
        for old, rows, want, older in ((done, [weak_match(done, 1)], "enough", []), (done, [match(done, 1, time="unconfirmed")], "enough", []), (done, [], "enough", []), (event(1, 7), [], "not enough", [1])):
            w = {r["event"]: r["hot_wallet"] for r in self.make([old, event(2, 5)], [fee_row("ergo", 5), *rows], wallets=with_hot("ergo", cardano_ADA=self.ADA))["transfers"]}
            self.assertEqual((w[2]["finding"], w[2]["older_unpaid"]), (want, older))
            self.assertEqual("older transfer 1 may already be paid and is left out of what it needs" in (w[2]["note"] or ""), not older)
            self.assertNotIn("left out", w[1]["note"] or "")
        for chain, named in (("ergo", True), ("binance", False)):      # in another token: it takes coin on Ergo, and nothing of this one on Binance
            other = event(3, 7, chain, "doge", "DOGE", state="COMPLETED")
            w = {r["event"]: r["hot_wallet"] for r in self.make([other, event(2, 5, chain)], [fee_row(chain, 5), weak_match(other, 1)], wallets=with_hot(chain, 10 ** 18, cardano_ADA=10 ** 18))["transfers"]}
            self.assertEqual((w[2]["finding"], w[2]["fee"]["older_unpaid"]), ("enough", []))
            self.assertEqual("older transfer 3 may already be paid" in (w[2]["note"] or ""), named)

    def test_no_payout_on_the_chain_and_the_fee_is_not_known(self):
        b = self.make([event(1, 5)], wallets=with_hot("ergo", cardano_ADA=self.ADA))
        w = b["transfers"][0]["hot_wallet"]
        self.assertEqual((w["finding"], w["fee"]["needs"], w["fee"]["enough"]), ("fee not known", None, None))
        self.assertIn("needs an amount that is not known", "\n".join(late.lines(b)))
        self.assertEqual(self.finding(event(1, 5), wallets=with_hot("ergo", cardano_ADA=0))["finding"], "not enough")       # that much is known

    def test_not_read_is_never_a_figure(self):
        lost, gone, unread = copy.deepcopy(CUSTODY), copy.deepcopy(CUSTODY), copy.deepcopy(CUSTODY)
        lost["chains"]["ergo"]["read_error"] = "down"
        next(a for a in gone["chains"]["cardano"]["native_assets"] if a["key"] == "cardano:ADA")["status"] = R.NOT_READ
        del next(a for a in unread["chains"]["cardano"]["native_assets"] if a["key"] == "cardano:ADA")["circulating"]["by_chain"]["ergo"]["hot_wallet"]     # an old saved run
        for doc in (None, lost, gone, unread, with_hot("ergo", cardano_ADA=None)):
            w = self.finding(event(1, 5), [fee_row("ergo", 5)], wallets=doc)
            self.assertEqual((w["finding"], w["token"], w["fee"], bool(w["note"])), ("not read", None, None, True))
            self.assertIs(w["wallet_was_read"], doc not in (None, lost))        # the others lack one figure, the wallet was read
        w = self.finding(event(1, 5, amount="x"), [fee_row("ergo", 5)])
        self.assertEqual((w["finding"], w["wallet_was_read"]), ("not read", True))
        self.assertIn("the amount due is not known", w["note"])

    def test_the_older_unpaid_ones_are_in_what_it_needs(self):
        """In the same token to the same chain, not paid and not stopped, deposited before."""
        old, paid, stopped = event(1, 200), event(2, 7), event(3, 7, state="REJECTED")
        others = [event(4, 7, "binance"), event(5, 7, "ergo", "doge", "DOGE"), event(6, 4), event(7, 1)]
        rows = [match(paid, 1), fee_row("ergo", 5)]
        for raw, want in ((2 * self.ADA, "enough"), (2 * self.ADA - 1, "not enough")):
            b = self.make([old, paid, stopped, event(8, 5), *others], rows, wallets=with_hot("ergo", cardano_ADA=raw))
            w = {r["event"]: r["hot_wallet"] for r in b["transfers"]}
            self.assertEqual((w[8]["finding"], w[8]["older_unpaid"], w[8]["token"]["needs"]["raw"]), (want, [1], str(2 * self.ADA)))
            self.assertEqual((w[6]["older_unpaid"], w[1]["older_unpaid"], w[7], w[2]), ([1, 8], [], None, None))
        self.assertIn("with 1 older unpaid", "\n".join(late.lines(b)))

    def test_an_older_one_with_an_amount_that_is_not_known(self):
        w = {r["event"]: r["hot_wallet"] for r in self.make([event(1, 7, amount="x"), event(2, 5)], [fee_row("ergo", 5)])["transfers"]}
        self.assertEqual((w[2]["finding"], w[2]["wallet_was_read"]), ("not read", True))
        self.assertIn("older transfer 1", w[2]["note"])

    def test_bitcoin_and_runes_have_a_wallet_each(self):
        """BTC is paid from the lock wallet of bitcoin, a rune from that of bitcoin-runes, whose own BTC pays the fee."""
        locks = {c: CUSTODY["chains"][c]["wallets"]["lock"][0] for c in ("bitcoin", "bitcoin-runes")}
        self.assertNotEqual(*(x["address"] for x in locks.values()))
        rows = [fee_row("bitcoin", 700), fee_row("bitcoin-runes", 900)]
        w = self.finding(event(1, 5, "bitcoin", "ergo", "rsBTC", 100_000_000), rows)
        self.assertEqual((w["address"], w["token"]["name"], w["token"]["holds"]["raw"], w["fee"]["needs"]["raw"], w["fee"]["on_top"]),
                         (locks["bitcoin"]["address"], "BTC", str(locks["bitcoin"]["native_coin"]["raw"]), "700", True))
        w = self.finding(event(1, 5, "bitcoin-runes", "ergo", "RSN", 100_000_000), rows, wallets=with_hot("bitcoin-runes", ergo_RSN=70_000_000))
        self.assertEqual((w["finding"], w["address"], w["fee"]["holds"]["raw"], w["fee"]["needs"]["raw"], w["fee"]["name"]),
                         ("enough", locks["bitcoin-runes"]["address"], str(locks["bitcoin-runes"]["native_coin"]["raw"]), "900", "BTC"))

    def test_the_fee_comes_on_top_of_a_payout_in_the_coin(self):
        due = 70_000_000 + P.MINIMUM["bitcoin"]
        for coin, want in ((due + 700, "enough"), (due + 699, "not enough")):
            doc = with_hot("bitcoin", coin)
            next(w for a in doc["chains"]["bitcoin"]["native_assets"] for w in a["custody"]["by_wallet"] if w["role"] == "lock")["raw"] = coin
            self.assertEqual(self.finding(event(1, 5, "bitcoin", "ergo", "rsBTC", 100_000_000), [fee_row("bitcoin", 700)], wallets=doc)["finding"], want)

    def test_only_the_hot_wallet_counts(self):
        """The cold wallet of Ergo has most of the RSN. It is not in the figure."""
        a = next(a for a in CUSTODY["chains"]["ergo"]["native_assets"] if a["key"] == "ergo:RSN")
        lock = next(w for w in a["custody"]["by_wallet"] if w["role"] == "lock")
        w = self.finding(event(1, 5, "ergo", "cardano", "RSN", lock["raw"] + 30_000_001), [fee_row("ergo", 5)])
        self.assertEqual((w["finding"], w["token"]["holds"]["raw"]), ("not enough", str(lock["raw"])))

    def test_the_reserve_check_writes_what_the_hot_wallet_holds(self):
        for a in (a for c in CUSTODY["chains"].values() for a in c["native_assets"]):
            for c, x in a["circulating"]["by_chain"].items():
                if x["hot_wallet"]:
                    self.assertEqual(x["hot_wallet"]["address"], CUSTODY["chains"][c]["wallets"]["lock"][0]["address"])
                    self.assertLessEqual(x["hot_wallet"]["raw"], x["bridge_held"]["raw"])


class Step(unittest.TestCase):
    """The program that reads the times."""

    def setUp(self):
        self.asked = []
        for name, value in (("now", lambda: AT), ("clock", lambda: 0.0)):
            p = mock.patch.object(late, name, value)
            p.start()
            self.addCleanup(p.stop)

    def read(self, events, known=None, answer=None):
        def block_time(chain, txid, ergo):
            self.asked.append((chain, int(txid, 16)))
            return answer(chain, txid) if answer else {"time": AT - 7000, "source": "x.test"}
        with mock.patch.object(deposits, "block_time", block_time):
            return late.read_times(events, known or {}, None)

    def test_a_time_is_kept_when_its_block_is_old_enough(self):
        old, young = {"time": AT - 3 * H, "source": "y.test"}, {"time": AT - 3 * H + 1, "source": "y.test"}
        e = [event(1), event(2), event(3), event(4)]
        got = self.read(e, {late.key_of(e[0]): old, late.key_of(e[1]): young, late.key_of(e[2]): {"time": "x", "source": "y"}, late.key_of(e[3]): "?"})
        self.assertEqual(got[late.key_of(e[0])], old)
        self.assertEqual(sorted(n for _, n in self.asked), [2, 3, 4])

    def test_those_not_finished_come_first_then_the_newest(self):
        self.read([event(1, 1, state="COMPLETED"), event(2, 9), event(3, 2)])
        self.assertEqual([n for _, n in self.asked], [3, 2, 1])

    def test_a_source_without_an_answer_is_asked_once(self):
        def down(chain, txid):
            if chain == "cardano":
                raise SourceError("x.test: timed out")
            return {"time": AT - 9, "source": "z"}
        got = self.read([event(1), event(2, 2), event(3, 3, "cardano", "ergo", "RSN")], answer=down)
        self.assertEqual(self.asked, [("cardano", 1), ("ergo", 3)])
        self.assertEqual([("time" in x) for x in got.values()], [False, False, True])

    def test_a_refused_request_and_a_bad_reply_do_not_silence_a_source(self):
        for error in (SourceError("x.test: HTTP 400: b''"), BadReply("x.test: no time"), KeyError("x")):
            self.asked.clear()

            def fail(chain, txid):
                raise error
            self.read([event(1), event(2, 2)], answer=fail)
            self.assertEqual(len(self.asked), 2, error)
        self.asked.clear()

        def busy(chain, txid):
            raise SourceError("x.test: HTTP 429: b''")
        self.read([event(1), event(2, 2)], answer=busy)
        self.assertEqual(len(self.asked), 1)

    def test_no_block_and_a_time_that_cannot_be(self):
        for got in (None, {"time": AT + 3 * H, "source": "x"}, {"time": 0, "source": "x"}):
            x, = self.read([event(1)], answer=lambda c, t: got).values()
            self.assertEqual(list(x), ["error"])

    def test_the_time_for_the_reads_ends(self):
        ticks = iter([0, 0, late.READ_FOR + 1, late.READ_FOR + 2])
        with mock.patch.object(late, "clock", lambda: next(ticks)):
            got = self.read([event(1), event(2, 2), event(3, 3)])
        self.assertEqual((len(self.asked), sum("used up" in x.get("error", "") for x in got.values())), (1, 2))

    def test_a_slow_source_does_not_use_up_the_step(self):
        """One Bitcoin source sends its reply too slowly, the other one does not know the deposit."""
        at = [0.0]

        def transport(url, *_):
            at[0] += _http.TOTAL_LIMIT if "mempool.space" in url else 0.3
            if "mempool.space" in url:
                raise _http.TooSlow("no whole reply")
            return 404, b"no"

        def sleep(seconds):
            at[0] += seconds
        clock = lambda: at[0]
        with mock.patch.multiple(_http, TRIES=late.TRIES, TIMEOUT=late.TIMEOUT, TOTAL_LIMIT=late.TOTAL_LIMIT, _transport=transport, _sleep=sleep, _clock=clock, _timer=clock), \
                mock.patch.object(late, "clock", clock):
            x, = late.read_times([event(1, chain="bitcoin", name="BTC")], {}, None).values()
        self.assertEqual(x, {"error": "mempool.space: no usable answer; blockstream.info: HTTP 404: b'no'"})
        self.assertLess(at[0], 100)
        self.assertLess(at[0], next(s.minutes for s in run.steps(pathlib.Path("x")) if s.name == run.LATE) * 60 / 2)

    def test_the_file_it_leaves(self):
        with tempfile.TemporaryDirectory() as d:
            d, limits = pathlib.Path(d), []
            (d / "all.json").write_text("{}")
            patches = (mock.patch.object(late, "ROOT", d), mock.patch.object(late, "CACHE", d / "late/times.json"), mock.patch.object(late.event_list, "CACHE", d / "all.json"),
                       mock.patch.object(late.event_list, "read_window", lambda: step_file([])["events_read"]), mock.patch.object(late.event_list, "load_events", lambda **_: [event(1, 5), event(2, 300, state="COMPLETED")]),
                       mock.patch.object(_http, "TRIES", _http.TRIES), mock.patch.object(_http, "TIMEOUT", _http.TIMEOUT), mock.patch.object(_http, "TOTAL_LIMIT", _http.TOTAL_LIMIT),
                       mock.patch.object(deposits, "block_time", lambda *a: limits.append((_http.TRIES, _http.TIMEOUT, _http.TOTAL_LIMIT)) or {"time": AT - 5 * H, "source": "x.test"}))
            with contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()) as out:
                for p in patches:
                    stack.enter_context(p)
                self.assertEqual(late.main(["--save", str(d / "late.json")]), 0)
                self.assertEqual(late.main(["--save", str(d / "late.json")]), 0)
            self.assertEqual(limits, [(2, 15, 20)])        # of one request, while the times are read
            doc = json.loads((d / "late.json").read_text())
            self.assertEqual([e["id"] for e in doc["events"]], [1])
            self.assertEqual(json.loads((d / "late/times.json").read_text()), doc["deposits"])
            self.assertIn("1 transfers, the deposit time of 1 of 1 read from the chain, 1 of them in an earlier run", out.getvalue())
            self.assertEqual(late.block(doc, payout_file(), None, CUSTODY)["transfers"][0]["hours"], "5.0")


class BlockTime(Stubbed):
    """readers/deposits.py: the time of the block on each chain."""
    TX, T = "ab" * 32, 1_798_000_000

    def test_the_chains_with_one_request(self):
        cases = {"bitcoin": ("/tx/", {"txid": self.TX, "status": {"confirmed": True, "block_height": 5, "block_time": self.T}}, {"status": {"confirmed": False}}),
                 "firo": ("insight", {"txid": self.TX, "blockheight": 5, "time": self.T}, {"blockheight": -1}),
                 "handshake": ("/tx/", {"hash": self.TX, "height": 5, "time": self.T, "mtime": self.T + 20}, {"height": -1}),
                 "doge": ("blockcypher", {"hash": self.TX, "block_height": 5, "confirmed": "2026-12-23T04:26:40Z"}, {"block_height": -1})}
        cases["bitcoin-runes"] = cases["bitcoin"]
        for chain, (part, tx, waiting) in cases.items():
            with self.subTest(chain):
                self.routes.clear()
                self.calls.clear()
                self.route(part, tx)
                got = deposits.block_time(chain, self.TX)
                self.assertEqual((got["time"], len(self.calls)), (R.seconds("2026-12-23T04:26:40Z") if chain == "doge" else self.T, 1))
                self.assertIn(got["source"], self.calls[0][0])
                self.routes.clear()
                self.route(part, tx | waiting)
                self.assertIsNone(deposits.block_time(chain, self.TX))
                for wrong in ({k: v for k, v in tx.items() if k not in ("time", "confirmed", "status")} | ({"status": {"confirmed": True}} if "status" in tx else {}),
                              tx | {"txid": "cd" * 32, "hash": "cd" * 32}):     # no time in it, another transaction
                    self.routes.clear()
                    self.route(part, wrong)
                    with self.assertRaises(BadReply):
                        deposits.block_time(chain, self.TX)

    def test_cardano(self):
        self.route("tx_info", [{"tx_hash": self.TX, "tx_timestamp": self.T}])
        self.assertEqual(deposits.block_time("cardano", self.TX), {"time": self.T, "source": "api.koios.rest"})
        self.routes.clear()
        self.route("tx_info", [])
        self.assertIsNone(deposits.block_time("cardano", self.TX))
        self.routes.clear()
        self.route("tx_info", [{"tx_hash": self.TX}])
        with self.assertRaises(BadReply):
            deposits.block_time("cardano", self.TX)

    def test_ergo(self):
        class Source:
            def tx(_, txid):
                return {"time": self.T}
        self.assertEqual(deposits.block_time("ergo", self.TX, Source()), {"time": self.T, "source": "api.ergoplatform.com"})
        Source.base = "http://127.0.0.1:9053"
        self.assertNotIn("127", deposits.block_time("ergo", self.TX, Source())["source"])

    def evm(self, tx, block):
        def reply(url, body):
            r = tx if "ByHash" in json.loads(body)["method"] else block(url)
            return r if isinstance(r, tuple) else {"jsonrpc": "2.0", "id": 1, "result": r}
        self.routes.clear()
        self.calls.clear()
        self.route("https://", reply)

    def test_ethereum_and_binance_need_the_block_too(self):
        txid = "0x" + self.TX
        tx, block = {"hash": txid, "blockNumber": "0x5", "blockHash": "0x" + "B5" * 32}, {"hash": "0x" + "b5" * 32, "timestamp": hex(self.T)}
        for chain in ("ethereum", "binance"):
            with self.subTest(chain):
                self.evm(tx, lambda url: block)
                self.assertEqual(deposits.block_time(chain, txid)["time"], self.T)
                self.assertEqual([json.loads(c[1])["method"] for c in self.calls], ["eth_getTransactionByHash", "eth_getBlockByNumber"])
                first = self.calls[0][0]
                self.evm(tx, lambda url: (403, b"archive") if url == first else block)      # the second source has the block
                got = deposits.block_time(chain, txid)
                self.assertEqual(got["time"], self.T)
                self.assertNotIn(got["source"], first)
                self.evm(tx, lambda url: block | {"hash": "0x" + "cc" * 32})      # another block at that height
                with self.assertRaises(BadReply):
                    deposits.block_time(chain, txid)
                self.evm(tx | {"blockNumber": None, "blockHash": None}, lambda url: block)
                self.assertIsNone(deposits.block_time(chain, txid))
                self.evm(None, lambda url: block)
                self.assertIsNone(deposits.block_time(chain, txid))

    def test_only_a_transaction_id_is_asked_for(self):
        for bad in ("../secret", "ab" * 31, None, 5):
            with self.assertRaises(BadReply):
                deposits.block_time("bitcoin", bad)
        with self.assertRaises(BadReply):
            deposits.block_time("moon", self.TX)
        self.assertEqual(self.calls, [])

    def test_unknown_to_every_source(self):
        self.route("insight", (404, b""))
        self.assertIsNone(deposits.block_time("firo", self.TX))


def commitments(*boxes, **folded):
    """A row of the commitments table. boxes: (watcher, what spent it or None)."""
    return {"contract": "3:cardano", "first": 41, "last": 47, "merged": [], "rewarded": [], "returned": [], "boxes": [[who, h(600 + i), 41 + i, spent] for i, (who, spent) in enumerate(boxes)]} | folded


def table(events, age=1200, triggers=()):
    return {"table": {"triggers": {t["box"]: t for t in triggers}, "events": events, "meta": {"scanned_to": 2000, "scanned_to_time": AT - age}}}


def agree(at=AT, **chains):
    """state/watchers.json with other numbers of watchers that must agree. None: the chain was not read."""
    doc = watchers_file(at=R.stamp(at))
    for c, n in chains.items():
        doc["chains"][c] |= {"must_agree": n, "read_error": "x.test: down" if n is None else None}
    return doc


class Reports(Blocks):
    """How many watchers reported a transfer that has no trigger, and how many the sending chain needs."""
    ME = event(1, 5)["eventId"]

    def count(self, row, **more):
        b = self.make([event(1, 5)], scan=table({self.ME: row, h(999): commitments((1, None), (2, None))}, **more))
        return b["transfers"][0]["reports"]["count"]

    def needs(self, watch, **more):
        return self.one(event(1, 5, **more), watch=watch)["reports"]["needed"]

    def test_reports_that_stand(self):
        self.assertEqual(self.count(commitments((8, None), (3, None), (21, None), (0, None))), 4)
        self.assertEqual(self.count(commitments((8, None))), 1)

    def test_when_one_was_taken_back_there_is_no_count(self):
        self.assertIsNone(self.count(commitments((8, None), (3, h(700)), (21, None))))
        self.assertIsNone(self.count(commitments((8, None), returned=[3, 4])))
        self.assertIsNone(self.count(commitments((8, h(700)))))
        self.assertIsNone(self.count(commitments(returned=[3])))
        self.assertIsNone(self.count(commitments()))

    def test_two_boxes_of_one_watcher_are_one_report(self):
        self.assertEqual(self.count(commitments((8, None), (3, None), (8, None))), 2)
        self.assertEqual(self.count(commitments((8, h(700)), (3, None), (8, None))), 2)     # took one back and reported again
        self.assertIsNone(self.count(commitments((3, None), (8, None), returned=[8])))      # the same, and the old box is no longer in the row

    def test_reports_after_the_last_block_are_not_counted(self):
        row = commitments((8, None), (3, None), (21, None))     # at heights 41, 42 and 43
        for top, want in ((43, 3), (42, 2), (41, 1), (40, 0), (None, None), ("43", None), (True, None)):
            scan = table({self.ME: row})
            scan["table"]["meta"]["scanned_to"] = top
            self.assertEqual(self.one(event(1, 5), scan=scan)["reports"]["count"], want, top)
        for top, want in ((42, None), (41, 1)):     # the one at height 42 was taken back
            scan = table({self.ME: commitments((8, None), (3, h(700)))})
            scan["table"]["meta"]["scanned_to"] = top
            self.assertEqual(self.one(event(1, 5), scan=scan)["reports"]["count"], want, top)

    def test_the_time_of_the_count_is_the_end_of_the_table(self):
        for age in (1200, 7200, -60):
            got = self.one(event(1, 5), scan=table({self.ME: commitments((8, None))}, age=age))["reports"]
            self.assertEqual(got, {"count": 1, "needed": None, "at": R.stamp(AT - age)})

    def test_an_end_that_is_no_time_costs_the_count_and_not_the_transfer(self):
        for age in (-10 ** 12, -10 ** 30, float("-inf")):
            got = self.one(event(1, 5), scan=table({self.ME: commitments((8, None))}, age=age))["reports"]
            self.assertEqual(got, {"count": None, "needed": None, "at": None})

    def test_merged_into_a_trigger_that_the_table_does_not_have(self):
        """The row contradicts the table. What stands is then not known, and it is not 0."""
        for row in (commitments(merged=[1, 2, 3]), commitments((8, None), merged=[1]), commitments(rewarded=[5])):
            self.assertIsNone(self.count(row))

    def test_no_row_is_nobody_only_in_a_table_that_was_read(self):
        e = event(1, 5)
        rows = {h(999): commitments((1, None))}
        none, old = table(rows), table({self.ME: commitments((1, None), (2, None))}, age=7201)
        no_events = {"table": {"triggers": {}, "meta": {"scanned_to_time": AT - 1200}}}
        for scan, want in ((none, 0), (table({}), 0), (table(rows, age=7200), 0), (table(rows, age=7201), None), (old, None), (None, None), (no_events, None), (table(None), None), (table([]), None), (table(rows) | {"table": table(rows)["table"] | {"meta": {}}}, None)):
            got = self.one(e, scan=scan)["reports"]
            self.assertEqual(got, {"count": want, "needed": None, "at": None if want is None else R.stamp(scan["table"]["meta"]["scanned_to_time"])})

    def test_a_row_that_cannot_be_used_is_not_read(self):
        good = commitments((8, None), (3, None))
        for bad in (None, [], {}, "x", 5, good | {"boxes": None}, good | {"boxes": {}}, good | {"boxes": [5]}, good | {"boxes": [[1, h(600), 41]]}, good | {"boxes": [["1", h(600), 41, None]]}, good | {"boxes": [[True, h(600), 41, None]]},
                    good | {"boxes": [*good["boxes"], [-1, h(600), 41, None]]}, good | {"boxes": [[1, h(600), 41, 5]]}, {k: v for k, v in good.items() if k != "merged"}):
            with self.subTest(bad):
                self.assertIsNone(self.count(bad))

    def test_beside_a_trigger_there_is_none(self):
        t = {"event": self.ME, "tx": h(70), "box": h(71), "height": 5, "time": AT - 1800}
        for scan, more in ((table({self.ME: commitments(merged=[1, 2])}, triggers=[t]), {}), (table({self.ME: commitments((1, None))}), {"triggerTxId": h(72)})):
            r = self.one(event(1, 5, **more), scan=scan, watch=agree())
            self.assertIsNotNone(r["trigger"])
            self.assertIsNone(r["reports"])

    def test_the_sending_chain_says_how_many_are_needed(self):
        watch = agree(cardano=23, ergo=17, firo=6)
        self.assertEqual(self.needs(watch), 23)
        self.assertEqual(self.one(event(1, 5, "cardano", "ergo", "RSN"), watch=watch)["reports"]["needed"], 17)
        self.assertEqual(self.one(event(1, 5, "ethereum", "firo", "FIRO"), watch=watch)["reports"]["needed"], 6)

    def test_needed_is_not_known(self):
        self.assertIsNone(self.needs(None))
        self.assertEqual((self.needs(agree(cardano=None)), self.needs(agree(ergo=None, cardano=23))), (None, 23))
        unknown = agree()
        del unknown["chains"]["cardano"]
        error = agree(cardano=23)
        error["chains"]["cardano"]["read_error"] = "x.test: down"
        for watch in (unknown, error, {}, [], "x", {"chains": None}, agree(cardano=23) | {"read_to": None}, agree(cardano=23) | {"read_to": "x"}, *(agree(cardano=n) for n in (0, -1, True, "23", 2.5))):
            self.assertIsNone(self.needs(watch))

    def test_figures_of_another_time_are_not_taken(self):
        for seconds, want in ((0, 23), (1500, 23), (7200, 23), (7201, None), (-7200, 23), (-7201, None), (-9 * H, None)):
            self.assertEqual(self.needs(agree(at=AT + seconds, cardano=23)), want, seconds)


class Contract(Blocks):
    def test_the_reports_of_a_transfer(self):
        t = {"event": event(2, 1)["eventId"], "tx": h(70), "box": h(71), "height": 5, "time": AT - 1800}
        good = self.make([event(1, 5), event(2, 1)], scan=table({event(1, 5)["eventId"]: commitments((8, None), (3, None))}, triggers=[t]), watch=agree(cardano=23))
        self.assertEqual({r["event"]: r["reports"] for r in good["transfers"]}, {1: {"count": 2, "needed": 23, "at": R.stamp(AT - 1200)}, 2: None})
        at = {"at": "2026-12-24T18:20:00Z"}

        def with_reports(n, x, **more):
            b = copy.deepcopy(good) | more
            next(r for r in b["transfers"] if r["event"] == n)["reports"] = x
            return status.transfer_faults(b)
        for x in ({"count": 0, "needed": 23}, {"count": 2, "needed": None}, {"count": None, "needed": None}, {"count": 1234, "needed": 1}):
            self.assertEqual(with_reports(1, x | {"at": None if x["count"] is None else at["at"]}), [])
        for x in (None, {}, [], 5, "x", {"count": 2} | at, {"count": 2, "needed": 23, "more": 1} | at, {"count": -1, "needed": 23} | at, {"count": True, "needed": 23} | at, {"count": "2", "needed": 23} | at, {"count": 2, "needed": 0} | at, {"count": 2, "needed": 2.5} | at):
            self.assertNotEqual(with_reports(1, x), [], x)
        for x in ({"count": 2, "needed": 23}, {"count": None, "needed": 23}, {"count": None, "needed": 23} | at, *({"count": n, "needed": 23, "at": t} for n in (0, 2) for t in (None, "", "18:20", "2026-12-24 18:20:00", AT, True, []))):
            self.assertNotEqual(with_reports(1, x), [], x)      # a count without its time, a time without a count, and a time that is none
        self.assertNotEqual(with_reports(2, {"count": 2, "needed": 23} | at), [])        # beside a trigger
        self.assertNotEqual(with_reports(1, {"count": 0, "needed": 23} | at, triggers_read=False), [])       # a number out of a table that was not read
        self.assertEqual(with_reports(1, {"count": None, "needed": 23, "at": None}, triggers_read=False), [])
        old = copy.deepcopy(good)
        del old["transfers"][0]["reports"]
        self.assertNotEqual(status.transfer_faults(old), [])        # in one and not in the other
        del old["transfers"][1]["reports"]
        self.assertEqual(status.transfer_faults(old), [])       # a file from before it

    def sample(self):
        a, b = event(1, 5), event(2, 6)
        return self.make([a, b, event(3, 1)], [match(b, 1), fee_row("ergo", 5)])

    def test_with_and_without_the_block(self):
        doc = status.build(CUSTODY, None, [], AT)
        self.assertEqual(status.faults(doc), [])
        for block in (self.sample(), late.not_read("down")):
            self.assertEqual(status.faults(doc | {"recent_transfers": block}), [])
        self.assertTrue(any("recent_transfers" in x for x in status.faults(doc | {"recent_transfers": {}})))
        self.assertTrue(status.faults(doc | {"recent": self.sample()}))     # any other new name is still a fault

    def test_what_contradicts_itself_is_a_fault(self):
        good = self.sample()
        slow, paid = (next(i for i, r in enumerate(good["transfers"]) if r["state"] == state) for state in ("slow", "processed"))

        def change(*path, to):
            b = copy.deepcopy(good)
            x = b
            for k in path[:-1]:
                x = x[k]
            x[path[-1]] = to
            return b
        for b in (change("transfers", slow, "state", to="active"), change("transfers", slow, "hot_wallet", to=None), change("transfers", slow, "hours", to="9.9"),
                  change("transfers", slow, "hot_wallet", "finding", to="not enough"), change("transfers", slow, "hot_wallet", "token", "holds", "raw", to="0"),
                  change("transfers", slow, "hot_wallet", "fee", "with_payouts", to=None), change("transfers", slow, "hot_wallet", "fee", "with_payouts", to=late.figure(10 ** 30, 9)),
                  change("transfers", slow, "hot_wallet", "fee", "on_top", to=True), change("transfers", slow, "deposit", "source", to=""),
                  change("transfers", slow, "due", "text", to="1"), change("counts", 0, "to", "slow", to=0), change("counts", 1, "from", "processed_late", to=1), change("read_error", to="x"), change("transfers", to=None), change("payouts_read", to="x"),
                  change("triggers_read", to=None), change("transfers", 0, "maybe_paid", to=None), change("transfers", paid, "maybe_paid", to=True),
                  change("transfers", slow, "hot_wallet", "wallet_was_read", to=False), change("transfers", slow, "hot_wallet", "wallet_was_read", to=None),
                  change("transfers", slow, "hot_wallet", "fee", "older_unpaid", to=None), change("transfers", slow, "hot_wallet", "fee", "older_unpaid", to=["2"]),
                  change("transfers", 0, to=good["transfers"][1]), change("left_out", to=[{"event": 1}])):
            self.assertNotEqual(status.transfer_faults(b), [])
        for path in (("triggers_read",), ("transfers", slow, "maybe_paid"), ("transfers", slow, "hot_wallet", "wallet_was_read"), ("transfers", slow, "hot_wallet", "fee", "older_unpaid")):
            b = copy.deepcopy(good)
            x = b
            for k in path[:-1]:
                x = x[k]
            del x[path[-1]]
            self.assertNotEqual(status.transfer_faults(b), [], path)
        for b in (None, [], {"read_error": "x"}, late.not_read("x") | {"read_error": ""}):
            self.assertNotEqual(status.transfer_faults(b), [])

    def test_the_file_has_a_line_for_each_transfer(self):
        doc = status.build(CUSTODY, None, [], AT) | {"recent_transfers": self.sample()}
        text = status.lay(doc)
        self.assertEqual(json.loads(text), doc)
        self.assertEqual(sum(line.strip().startswith('{"event":') for line in text.splitlines()), 3)
        self.assertEqual(json.loads(status.lay(doc | {"recent_transfers": late.not_read("x")}))["recent_transfers"]["read_error"], "x")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_page_lists_it_and_draws_the_rest_the_same(self):
        doc = status.build(CUSTODY, None, [], AT)
        with_it, without = on_page(doc | {"recent_transfers": self.sample()}, "2026-12-24T18:45:00Z"), on_page(doc, "2026-12-24T18:45:00Z")
        self.assertIn("Newest transfers", with_it["landing"])
        self.assertNotIn("Newest transfers", without["landing"])
        self.assertFalse(with_it["bad"])
        for part in ("top", "word", "cards", "chains", "bad"):      # the verdicts, the cards' states and every chain's own page
            self.assertEqual(with_it[part], without[part], part)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_page_of_the_transfers_draws_what_the_run_made(self):
        """A block as checks/late.py makes it: no trigger table, a deposit that was not read, a row that is left out. Nothing of a program's inside is on the page."""
        doc, odd = status.build(CUSTODY, None, [], AT), event(4, 2) | {"toChain": "moon"}
        b = self.make([event(1, 5), event(2, 6), event(3, 1), odd], [match(event(2, 6), 1), fee_row("ergo", 5)], lost=[1])
        self.assertEqual((b["triggers_read"], [x["event"] for x in b["left_out"]]), (False, [4]))
        drawn = on_page(doc | {"recent_transfers": b}, "2026-12-24T18:45:00Z")
        self.assertFalse(drawn["bad"])
        for words in ("Transfer", "deposit time from Rosen's list, chain not read", "Left out: transfer 4", "not read"):
            self.assertIn(words, drawn["transfers"])
        self.assertNotIn("none yet", drawn["transfers"])        # nobody looked for a trigger
        self.assertNotRegex(drawn["landing"] + drawn["transfers"], NOT_FOR_READERS)
        self.assertNotIn("transfers", on_page(doc, "2026-12-24T18:45:00Z"))


class InARun(test_run.Live):
    """The whole run with small programs in place of the checks. A slow transfer is in the block, and nothing else of the run knows of it."""

    def setUp(self):
        super().setUp()
        e = event(1, timestamp=self.at - 5 * H)
        self.docs["payouts"] = json.loads(json.dumps(test_run.payouts(at=self.at, chain="ergo")))
        self.docs["late"] |= {"events": [e], "deposits": {late.key_of(e): {"time": self.at - 5 * H, "source": "x.test"}}}

    def results(self, *args):
        code, text = self.go(*args)
        memory = json.loads(self.memory.read_text())["alarms"]
        page = self.page()
        self.assertEqual(status.faults(page), [])
        recent = page.pop("recent_transfers")
        self.memory.unlink()
        for d in ("state", "dashboard", ".cache"):      # the next one is a first run again
            shutil.rmtree(self.dir / d)
            (self.dir / d).mkdir()
        return code, text, memory, page, recent

    def test_slow_is_no_alarm(self):
        code, text, memory, page, recent = self.results()
        self.assertEqual((code, memory), (0, {}), text)
        self.assertIn("Transfers of the last 72 hours: 0 processed (0 took more than 3 hours), 0 active, 1 slow", text)
        self.assertIn("    slow: event 1, cardano to ergo, 1,000.0 ADA, deposit ", text)
        self.assertEqual([(r["event"], r["state"]) for r in recent["transfers"]], [(1, "slow")])
        self.assertEqual(page["alarms"], [])

    def test_the_reports_come_from_the_table_and_the_watchers_of_the_run(self):
        """And without the step of the watchers the number that is needed is not known: the file of an earlier run is still there."""
        self.docs["watchers"]["chains"]["ergo"] = watchers_file(World(5).read())["chains"]["ergo"]      # 5 must agree there, and 3 on the sending chain
        self.scan["table"]["events"][event(1)["eventId"]] = commitments((4, None), (5, None))
        code, text, _, _, recent = self.results()
        self.assertEqual((code, recent["transfers"][0]["reports"]), (0, {"count": 2, "needed": 3, "at": R.stamp(self.at - 300)}), text)
        self.instead = {"watchers": "raise SystemExit(1)"}
        (self.dir / "state/watchers.json").write_text(json.dumps(self.docs["watchers"]))
        code, text, _, _, recent = self.results()
        self.assertEqual((code, recent["transfers"][0]["reports"]), (3, {"count": 2, "needed": None, "at": R.stamp(self.at - 300)}), text)

    def test_a_step_that_hangs_takes_no_time_from_the_others(self):
        """With 32 minutes for all steps and slow checks. The run is the same as one that does not have the step."""
        takes = {"events": 0.5, "payouts": 2, "triggers": 14, "reserves": 12, "watchers": 0.6, "traffic": 1.5}
        real, steps, at = run.call, self.steps, [0.0]

        def call(step, folder, minutes):
            hangs = takes.get(step.name, 99) > minutes
            at[0] += 60 * (minutes if hangs else takes[step.name])
            return (None, "It was waiting for x") if hangs else real(step, folder, 1)

        def of_a_run():
            at[0] = 0.0
            with mock.patch.object(run, "call", call), mock.patch.object(run, "clock", lambda: at[0]):
                return self.results("--minutes", "32")
        hung = of_a_run()
        with mock.patch.object(run, "steps", lambda *a: tuple(s for s in steps(*a) if s.name != "late")):
            without = of_a_run()
        self.assertEqual((hung[0], hung[2], hung[3]), (without[0], without[2], without[3]), hung[1])
        self.assertEqual((hung[0], hung[2]), (0, {}), hung[1])
        self.assertIn("traffic: exit 0", hung[1])
        self.assertIn("late: stopped", hung[1])
        self.assertEqual(hung[4]["read_error"], "stopped after 1.4 minutes without an end")

    def clean(self, recent):
        self.assertTrue(recent["read_error"])
        self.assertNotRegex(json.dumps(recent), NOT_FOR_READERS)

    def test_whatever_goes_wrong_costs_the_list_and_nothing_else(self):
        good = self.results()
        ways = [lambda: self.instead.update(late="raise SystemExit(1)"), lambda: self.instead.update(late="import os; os.kill(os.getpid(), 9)"), lambda: self.instead.update(late="print('nothing written')"),
                lambda: self.codes.update(late=2), lambda: self.docs.update(late={}), lambda: self.docs.update(late=[]), lambda: self.docs.update(late=self.docs["late"] | {"events": None}),
                lambda: self.docs.update(late=self.docs["late"] | {"read_to": R.stamp(self.at - 90000)})]
        kept = self.docs["late"]
        for i, way in enumerate(ways):
            with self.subTest(i):
                self.instead, self.codes, self.docs["late"] = {}, {}, kept
                way()
                code, text, memory, page, recent = self.results()
                self.assertEqual((code, memory, page["alarms"], page["chains"]), (0, {}, good[3]["alarms"], good[3]["chains"]), text)
                self.clean(recent)
                self.assertIn(f"Transfers and how long they wait: not read, {recent['read_error']}\n", text)
        self.instead, self.codes, self.docs["late"] = {"late": "print('NOT READ: KeyError: x of ' + '/home/someone/x.json'); raise SystemExit(1)"}, {}, kept
        code, text, memory, page, recent = self.results()       # the error is in the summary and not on the page
        self.assertEqual(recent["read_error"], "its step ended without a result")
        self.assertIn("it ended with exit 1 and gave no result: NOT READ: KeyError: x of (path)", text)
        self.instead = {}
        for name in ("block", "lines"):
            real, calls = getattr(late, name), []

            def broken(*args):
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("a fault in the new code")
                return real(*args)
            with self.subTest(name), mock.patch.object(late, name, broken):
                code, text, memory, page, recent = self.results()
                self.assertEqual((code, memory, recent["read_error"]), (0, {}, "the list could not be made"), text)
                self.assertIn("  RuntimeError: a fault in the new code", text)

    def test_a_block_that_does_not_fit_is_not_published(self):
        with mock.patch.object(late, "block", lambda *a: {"transfers": []}):
            code, text, memory, page, recent = self.results()
        self.assertEqual((code, memory), (0, {}))
        self.assertEqual(recent["read_error"], "it would not fit the contract of status.json")
        self.assertIn("  recent_transfers: not the fields of the contract", text)

    def test_a_failed_step_cannot_be_reviewed(self):
        self.instead = {"late": "raise SystemExit(1)"}
        self.go()
        for key in ("run/late", "late/1"):
            self.assertEqual(self.command("--review", key, "--reason", "x")[0], 2)
        self.assertFalse((self.dir / "none.json").exists())


for name in [n for n in dir(test_run.Live) if n.startswith("test_")]:      # they run in test_run.py
    if name not in vars(InARun):
        setattr(InARun, name, None)


class InAReplay(test_run.Replay):
    def files(self):
        """A saved run with late.json beside the folder of the triggers, as a live run leaves it."""
        folder = self.saved()
        (folder / "p").write_text(json.dumps(payout_file()))
        (self.dir / "late.json").write_text(json.dumps(step_file([event(1, 5), event(2, 1)])))
        return ["--out", self.dir / "out", "--triggers", folder, "--payouts", folder / "p", "--traffic", folder / "t"]

    def written(self):
        return json.loads((self.dir / "out/status.json").read_text())["recent_transfers"]

    def test_the_same_block_again_without_a_request(self):
        args = self.files()
        with mock.patch("socket.socket", side_effect=AssertionError("a request")), mock.patch.object(run.subprocess, "Popen", side_effect=AssertionError("a program")):
            code, text = self.go(*args)
            first = self.written()
            self.assertEqual((self.go(*args)[0], self.written()), (code, first))
        scan = run.load_scan(self.dir / "saved")["scan"]
        self.assertEqual(first, late.block(step_file([event(1, 5), event(2, 1)]), payout_file(), scan, None))
        self.assertEqual([r["state"] for r in first["transfers"]], ["active", "slow"])
        (self.dir / "late.json").rename(self.dir / "elsewhere.json")
        self.go(*args, "--late", self.dir / "elsewhere.json")
        self.assertEqual(self.written(), first)

    def test_its_file_does_not_move_the_time_of_the_run(self):
        args, page = self.files(), lambda: json.loads((self.dir / "out/status.json").read_text())
        file = json.loads((self.dir / "late.json").read_text())

        def again(seconds):
            shutil.rmtree(self.dir / "out", ignore_errors=True)
            (self.dir / "late.json").write_text(json.dumps(file | {"read_to": R.stamp(AT + seconds)}))
            code, text = self.go(*args)
            return page(), code
        (self.dir / "late.json").rename(self.dir / "elsewhere.json")
        without, code = (lambda got: (page(), got[0]))(self.go(*args))
        for seconds, there in ((20, True), (40 * 60, True), (2 * H, True), (5 * H, False), (-H, False)):
            with self.subTest(seconds):
                doc, got = again(seconds)
                self.assertEqual((got, doc["generated"]), (code, without["generated"]))
                self.assertEqual({k: v for k, v in doc.items() if k != "recent_transfers"}, {k: v for k, v in without.items() if k != "recent_transfers"})
                self.assertEqual(doc["recent_transfers"]["read_error"] is None, there)
        self.assertIn("before the payouts, so it is not of the same run", doc["recent_transfers"]["read_error"])

    def test_an_old_saved_run_does_not_have_it(self):
        args = self.files()
        code, _ = self.go(*args)
        (self.dir / "late.json").unlink()
        shutil.rmtree(self.dir / "out")
        got, text = self.go(*args)
        self.assertEqual((got, self.written()["read_error"]), (code, "not part of this replay"))
        self.assertIn("Transfers and how long they wait: not read, not part of this replay", text)
        self.assertNotIn("?? [run] late", text)
        (self.dir / "late.json").write_text("{")
        shutil.rmtree(self.dir / "out")
        self.assertEqual(self.go(*args)[0], code)
        self.assertEqual(self.written()["read_error"], "the saved run cannot be used")


for name in [n for n in dir(test_run.Replay) if n.startswith("test_")]:
    if name not in vars(InAReplay):
        setattr(InAReplay, name, None)


class Words(Blocks):
    def test_no_class_name_and_no_path_in_a_block(self):
        """Every way in which something can go wrong for one transfer, made by the code itself, and the whole block looked through."""
        faults = [SourceError("x.test: down"), SourceError("x.test: TimeoutError: timed out"), SourceError("x.test: URLError: <urlopen error [Errno 2] /home/a/b>; y.test: HTTP 500"),
                  SourceError("x.test: RemoteDisconnected: closed"), SourceError("x.test: gaierror"), BadReply("x.test: unexpected shape (KeyError: 'time')"), BadReply("another transaction"),
                  KeyError("table"), OSError(2, "none", "/home/someone/x.json"), ValueError("Traceback (most recent call last)"), RuntimeError("x")]
        notes = []
        for x in faults:
            log = {}
            with mock.patch.object(deposits, "block_time", side_effect=x), mock.patch.object(late, "now", lambda: AT):
                times = late.read_times([event(1, 5)], {}, None, log)
            self.assertIn(type(x).__name__, log[late.key_of(event(1, 5))])       # the log of the step has it
            b = late.block(step_file([event(1, 5)]) | {"deposits": times}, payout_file(), None, CUSTODY)
            self.assertEqual(status.transfer_faults(b), [])
            notes.append(b["transfers"][0]["note"])
            self.assertNotRegex(json.dumps(b), NOT_FOR_READERS)
        begin = "the deposit was not read from its chain: "
        self.assertEqual([n.removeprefix(begin) for n in notes], ["x.test: down", "x.test: no usable answer", "x.test: no usable answer; y.test: HTTP 500", "x.test: no usable answer", "x.test: no usable answer",
                                                                  "x.test: no usable answer", "another transaction", *["an unexpected error"] * 4])
        odd = [event(2, 5, toChain="moon"), event(3, 5, amount="x"), event(4, 5, lockToken={"chain": "ergo", "id": "none"}), event(5, 5, lockToken="x"), event(6, 5, timestamp=10 ** 20), event(7, 5, sourceTxId=None),
               event(8, 5, "firo", "ergo", "RSN"), {k: v for k, v in event(9, 5).items() if k != "id"}, {k: v for k, v in event(10, 5).items() if k != "fromChain"}, event(11, 5, bridgeFee=None),
               event(12, 5, "ergo", "firo", "FIRO", lockToken=token("ergo", "RSN"))]
        lost = copy.deepcopy(CUSTODY)
        lost["chains"]["ergo"]["read_error"] = "KeyError: /home/someone/x"
        for wallets in (CUSTODY, lost, None):
            file = step_file(odd[:7] + odd[9:])
            file["events"] = odd
            b = late.block(file, payout_file(unread=["cardano"]), None, wallets)
            self.assertEqual(status.transfer_faults(b), [])
            self.assertNotRegex(json.dumps(b), NOT_FOR_READERS)
        notes = {r["event"]: r["note"] for r in b["transfers"]}
        for n, words in ((4, "the token is not known on the receiving chain"), (8, "the token is not known on the receiving chain"), (12, "the token is not known on the sending chain"), (3, "cannot be used as Rosen's list has them")):
            self.assertIn(f"the amount due is not known: {words}" if n != 3 else words, notes[n])
        self.assertEqual({x["event"]: x["why"] for x in b["left_out"]}, {2: "from or to a chain that this monitor does not know", 6: "an unexpected error", 7: "no deposit transaction or no event id",
                                                                       None: "its event number is no whole number", 10: "an unexpected error"})
        self.assertEqual(b["sources"]["transfers and amounts"], "Rosen's event list")

    def test_the_reason_shows_no_path_and_no_address(self):
        self.assertNotIn("/home/", late.not_read("FileNotFoundError: /home/someone/x.json")["read_error"])
        self.assertIn("<ip>", late.said(SourceError("x.test: HTTP 403: 192.0.2.7 is blocked")))

    def test_the_reason_why_a_source_is_out_of_its_turn_is_cut_whole(self):
        for why in ("3 failed tries (2 ConnectionRefusedError, 1 too slow)", "3 failed tries (URLError)", "3 failed tries (1 HTTP 503, 1 TimeoutError)", "3 tries too slow", "4 tries HTTP 429"):
            for words in ("x.test: not asked again in this step", "x.test not asked again", "x.test set aside"):
                for before, after, rest in (("", "", ""), ("y.test: HTTP 503; ", "", "y.test: HTTP 503; "), ("", "; y.test: TooSlow: no whole reply within 20 s", "; y.test: no usable answer")):
                    with self.subTest(why, words=words, after=after):
                        self.assertEqual(late.said(SourceError(f"{before}{words}: {why}{after}")), f"{before}{words}{rest if after else ''}")
        # the texts as the shared request code makes them
        for failed in ({"ConnectionRefusedError": 2, "too slow": 1}, {"too slow": 3}, {"URLError": 3}):
            why = _http._failed_tries(collections.Counter(failed))
            _http.set_memory({h: {"failed": failed, "set_aside": why, "not_asked": why, "slow": True} for h in ("a.test", "b.test")})
            with self.assertRaises(SourceError) as e:
                _http.fetch(["https://a.test/x", "https://b.test/x"], lambda d: d)
            self.assertEqual(late.said(e.exception), "a.test: not asked again in this step; b.test: not asked again in this step")


if __name__ == "__main__":
    unittest.main()
