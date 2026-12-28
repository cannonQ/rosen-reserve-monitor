"""Offline tests of checks/plain.py: the short sentences, letters and transactions of the alarms.   python3 -m unittest tests.test_plain"""
import copy
import json
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import events, payouts as P, plain, reserves as R, run, status, triggers as T  # noqa: E402
from tests import test_payouts as TP, test_triggers as TT  # noqa: E402
from tests.test_run import AT, Case, api_event, coin, fell, h, paid_event, payout_alarm, payouts, scan, trigger, with_alarms  # noqa: E402
from tests.test_status import custody, traffic, unread  # noqa: E402

def sent_to(chain, n, **spent):
    """A transfer of ADA to a chain that has none: enough for what the sentences need."""
    t = trigger(n)
    return t | {"to": chain, "spent": t["spent"] | {"payment": h(n + 4000)} | spent}


BANNED = re.compile(r"trigger|commitment|lock wallet|guard|watcher|\butxo|\bbox|theft|attack|hack|exploit|stolen|proven|cleared|without the key|\u2014", re.I)
LONGEST = 180


def source(name):
    return (ROOT / f"checks/{name}.py").read_text()


def kinds_in(text, *patterns):
    return {k for p in patterns for k in re.findall(p, text)}


class Rules(unittest.TestCase):
    def fits(self, said, kind=None):
        """The sentence keeps the rules. -> the fields of the page"""
        got = plain.Letters().fill(said)
        words = got["plain"].replace("registered watchers", "") if kind == "watchers" else got["plain"]      # what these lines are about, under the name the page has for it
        self.assertNotRegex(words, BANNED, kind)
        self.assertNotRegex(got["plain"], r"[0-9a-fA-F]{16}|\bNone\b", kind)
        self.assertNotRegex(got["plain"], r"[\x00-\x1f]|\{|\}|  | [.,]", kind)
        self.assertRegex(got["plain"], r"^[A-Z0-9].*\.$", kind)
        self.assertNotRegex(got["plain"], "ransactions [A-Z]+\\b", kind)       # the page makes a link of "transaction A" alone
        self.assertEqual(len({x["label"] for x in got["txs"]}), len(got["txs"]), kind)
        self.assertLessEqual(len(got["plain"]), LONGEST, got["plain"])
        for x in got["txs"]:
            self.assertRegex(x["txid"], "^0x[0-9a-f]{64}$" if x["chain"] in ("ethereum", "binance") else "^[0-9a-f]{64}$")
            self.assertNotRegex(x["role"], BANNED)
        self.assertLessEqual(set(re.findall(r"ransaction ([A-Z]+)\b", got["plain"])), {x["label"] for x in got["txs"]})
        return got


class EveryKind(Rules):
    def test_every_kind_the_checks_can_raise_has_a_sentence(self):
        found = kinds_in(source("triggers"), r'F\.alarm\(\s*"([A-Z][A-Z ,]+)"', r'fault\(\s*"([A-Z][A-Z ,]+)"', r'bad = \("([A-Z][A-Z ,]+)"', r'keyless\(F, f"([A-Z][A-Z ,]+):')
        self.assertGreater(len(found), 25)
        self.assertEqual(set(plain.TRIGGERS), found | {"NOT READ"})
        found = kinds_in(source("payouts"), r'alarms\.append\(\("([A-Z][A-Z -]+)"', r'\[\("([A-Z][A-Z -]+)", f"', r'alarm\(.*?, "([A-Z][A-Z -]+)", ', r'"kind": "([A-Z][A-Z -]+)"')
        self.assertGreater(len(found), 11)
        self.assertEqual(set(plain.PAYOUTS), found | {"NOT READ"})
        found = kinds_in(source("reserves"), r'(?:add|alarm)\(f"([A-Z][A-Z ,-]+[A-Z])[ :]', r'line = f"(BALANCE FELL)') | {R.RISE, R.OPEN_PAYOUT}
        self.assertGreater(len(found), 17)
        self.assertEqual({k for k in plain.RESERVES}, found)
        self.assertLessEqual(set(run.OF_ASSET) | {run.COSTS}, set(plain.RESERVES))
        names = kinds_in(source("run"), r'found\.failed\("([a-z-]+)"')
        self.assertEqual(names, set(plain.RUN))
        self.assertEqual({s.name for s in run.steps(ROOT)}, set(plain.STEPS))

    def test_without_any_fact_each_says_less_and_names_no_transaction(self):
        for table in (plain.TRIGGERS, plain.PAYOUTS, plain.RESERVES):
            for kind in table:
                with self.subTest(kind):
                    got = self.fits(plain.say(table, kind, {}), kind)
                    self.assertEqual((got["event"], got["route"], got["txs"]), (None, None, []))
        for other in plain.OTHER:
            self.fits(plain.of_reserve("NOT READ", {}, other), other)
        for name in (*plain.STEPS, *plain.RUN, "something else"):
            self.fits(plain.of_run(name), name)
        for chain in (None, "doge", "\x1b[31m"):
            self.fits(plain.of_watchers(chain), "watchers")
        self.assertIn("watchers of every chain could", plain.of_watchers().text)
        self.fits(plain.no_sentence())

    def test_with_strange_facts_nothing_strange_is_shown(self):
        strange = {"n": None, "from": "birch", "to": "\x1b[31m", "coin": "ab" * 32, "closing": "no id", "deposit": "ff", "payout": ("birch", h(1)), "chain": "birch", "status": "<b>x</b>"}
        for table in (plain.TRIGGERS, plain.PAYOUTS, plain.RESERVES):
            for kind in table:
                with self.subTest(kind):
                    got = self.fits(plain.say(table, kind, strange), kind)
                    self.assertEqual((got["route"], got["txs"]), (None, []))


class OfTheTriggerCheck(Rules):
    def said(self, data, deposit=TT.GOOD):
        """{kind: [fields]} of all alarms of one run. The words made from the alarm memory must name the same transfer and transactions."""
        data = json.loads(json.dumps(data))
        F, facts = T.check(data)
        wanted = T.wanted_deposits(facts["triggers"], F.flagged, data["per_chain"])
        data["deposits"] = {T.deposit_key(t): deposit for t in wanted}
        T.report(data, F, facts, wanted, TT.BOOK)
        known, out = plain.Known(data), {}
        for a in F.alarms:
            kind = a.split(":")[0]
            out.setdefault(kind, []).append(self.fits(plain.of_trigger(a, known), kind))
            entry = {"kind": kind, "source": "triggers", "text": str(a), "chain": None, "asset": None, "txid": None}
            later = self.fits(plain.of_memory(a.key or "triggers/x/y", entry, known), kind)
            if kind in self.WHOLE_IN_MEMORY:
                self.assertEqual({k: later[k] for k in ("plain", "event", "route")}, {k: out[kind][-1][k] for k in ("plain", "event", "route")}, kind)
                self.assertEqual({x["txid"] for x in later["txs"]}, {x["txid"] for x in out[kind][-1]["txs"]}, kind)
        return out

    WHOLE_IN_MEMORY = ("TRIGGER SLASHED", "TRIGGER SPENT OTHERWISE", "TRIGGER SPENT, NO PAYOUT NAMED", "TRIGGER SPENT, PAYOUT NOT FOUND", "TRANSFER TO ERGO PAID NONE OF ITS TOKEN",
                       "PAYOUT WITH NO TRIGGER", "DEPOSIT NOT FOUND", "DEPOSIT FAILED", "DEPOSIT NOT CONFIRMED", "DEPOSIT NOT TO A LOCK WALLET", "DEPOSIT SMALLER THAN CLAIMED",
                       "DEPOSIT LARGER THAN CLAIMED", "DEPOSIT IS A TRANSACTION OF THE BRIDGE")

    def spent(self, **change):
        return TT.trigger()["spent"] | change

    def test_a_transfer_that_was_closed(self):
        none = TT.trigger(spent=self.spent(payment=""))
        got, = self.said(TT.inputs([none]))["TRIGGER SPENT, NO PAYOUT NAMED"]
        self.assertEqual(got, {"plain": "Transfer 1 (Cardano to Bitcoin) was closed on Ergo by transaction A, which names no payout. Normally it does.", "event": 1,
                               "route": {"from": "cardano", "to": "bitcoin"}, "txs": [{"label": "A", "chain": "ergo", "txid": none["spent"]["tx"], "role": "closed the transfer on Ergo"}]})
        home = TT.trigger(to="ergo", spent=self.spent(payment="", outputs_to_recipient=0))
        got, = self.said(TT.inputs([home]))["TRIGGER SPENT, NO PAYOUT NAMED"]
        self.assertIn("which paid the recipient nothing", got["plain"])
        other = TT.trigger(to="ergo", spent=self.spent(payment="", outputs_to_recipient=1, paid_to_recipient="0"))
        self.assertIn("none of the coin that was due", self.said(TT.inputs([other]))["TRANSFER TO ERGO PAID NONE OF ITS TOKEN"][0]["plain"])
        for kind, name in (("fraud", "TRIGGER SLASHED"), ("other", "TRIGGER SPENT OTHERWISE")):
            self.assertEqual(self.said(TT.inputs([TT.trigger(spent=self.spent(kind=kind))]))[name][0]["event"], 1)

    def test_a_payout_that_was_not_found(self):
        t = TT.trigger()
        got, = self.said(TT.inputs([t], payouts=[]))["TRIGGER SPENT, PAYOUT NOT FOUND"]
        self.assertEqual(got["plain"], "Transfer 1 (Cardano to Bitcoin) was closed on Ergo by transaction A, which names transaction B as the payout. "
                                       "This monitor could not match a payout on Bitcoin to the transfer.")
        self.assertEqual([(x["chain"], x["txid"]) for x in got["txs"]], [("ergo", t["spent"]["tx"]), ("bitcoin", t["spent"]["payment"])])
        none = self.fits(plain.say(plain.TRIGGERS, "TRIGGER SPENT, PAYOUT NOT FOUND", {"n": 1, "from": "cardano", "to": "bitcoin", "closing": h(1)}))
        self.assertEqual(none["plain"], "Transfer 1 (Cardano to Bitcoin) was closed on Ergo by transaction A. This monitor could not match a payout on Bitcoin to the transfer.")

    def test_payouts_and_records(self):
        t = TT.trigger()
        early = self.said(TT.inputs([t], payouts=[TT.payout(t, time=TT.T0 - 5)]))["PAID BEFORE THE TRIGGER"][0]
        self.assertEqual([(x["chain"], x["txid"]) for x in early["txs"]], [("bitcoin", t["spent"]["payment"]), ("ergo", t["tx"])])
        row = {"chain": "binance", "txid": "0x" + h(5), "time": TT.T0, "class": "alarm", "event": None, "named": ["cd" * 32]}
        got, = self.said(TT.inputs([t], payouts=[TT.payout(t), row]))["PAYOUT WITH NO TRIGGER"]
        self.assertEqual((got["plain"], got["event"], got["route"]), ("Transaction A on Binance names a transfer that has no record on Ergo. Every payout should have one.", None, None))
        self.assertEqual(got["txs"], [{"label": "A", "chain": "binance", "txid": "0x" + h(5), "role": "names the transfer"}])
        gone = TT.trigger("bb" * 32, 2)
        out = self.said(TT.inputs([t], events=[TT.api_event(t), TT.api_event(gone, 2)], payouts=[TT.payout(t), TT.payout(gone)]))
        self.assertIn("is matched to transfer 2 (Cardano to Bitcoin), which has no record on Ergo", out["PAYOUT WITH NO TRIGGER"][0]["plain"])
        self.assertEqual((out["API EVENT WITH NO TRIGGER"][0]["event"], len(out["API EVENT WITH NO TRIGGER"][0]["txs"])), (2, 3))

    def test_what_is_about_several_transfers_is_of_none(self):
        a, b = TT.trigger(), TT.trigger("bb" * 32, 2)
        b["spent"]["payment"] = a["spent"]["payment"]
        got, = self.said(TT.inputs([a, b]))["ONE PAYMENT FOR TWO EVENTS"]
        self.assertEqual((got["event"], got["route"], len(got["txs"])), (None, {"from": "cardano", "to": "bitcoin"}, 3))
        self.assertTrue(got["plain"].startswith("Transfers 1 and 2 were closed on Ergo with the same payout, transaction A."))
        twice = [TT.trigger(), TT.trigger(n=2)]
        got, = self.said(TT.inputs(twice, events=[TT.api_event(twice[0])]))["TWO TRIGGERS FOR ONE DEPOSIT"]
        self.assertEqual((got["event"], got["plain"][:33]), (1, "The bridge has 2 records on Ergo "))

    def test_two_records_of_one_transfer_with_the_payout_of_another_are_two_transfers(self):
        a, b = sent_to("bitcoin", 4, payment=h(5000)), sent_to("bitcoin", 5, payment=h(5000))
        again = a | {"box": h(1), "tx": h(2), "spent": a["spent"] | {"tx": h(3)}}
        for listed, who in (((a, b), "Transfers 7000 and 7001 were closed"), ((b,), "2 transfers were closed")):
            rows = {t["event"]: api_event(t, 7000 + (t is b)) for t in listed}
            F = T.Findings()
            T.outcomes([a, again, b], rows, AT, F)
            x, = (x for x in F.alarms if x.startswith("ONE PAYMENT FOR TWO EVENTS"))
            got = self.fits(plain.of_trigger(x, plain.Known({"events": list(rows.values()), "payouts": {"rows": {}}})))
            self.assertEqual(got["plain"], who + " on Ergo with the same payout, transaction A. Each should have its own.")
            self.assertEqual([x["txid"] for x in got["txs"]], [h(5000), h(3004), h(3), h(3005)])

    def test_the_deposit_of_the_list_is_on_the_chain_of_the_list(self):
        t = TT.trigger()
        got, = self.said(TT.inputs([t], events=[TT.api_event(t, fromChain="bitcoin", sourceTxId=h(999))]))["TRIGGER AND API DISAGREE"]
        self.assertEqual([(x["chain"], x["txid"], x["role"]) for x in got["txs"]],
                         [("cardano", t["source_tx"], "the deposit, by our own reading"), ("bitcoin", h(999), "the deposit, by Rosen's list")])
        got, = self.said(TT.inputs([t], events=[TT.api_event(t, sourceTxId=h(999))]))["TRIGGER AND API DISAGREE"]
        self.assertEqual([x["chain"] for x in got["txs"]], ["cardano", "cardano"])

    def test_against_the_list_of_rosen(self):
        t = TT.trigger()
        got = self.said(TT.inputs([t], events=[TT.api_event(t, amount="9", spendTxId=h(9))]))["TRIGGER AND API DISAGREE"][0]
        self.assertTrue(got["plain"].endswith("about the transaction that closed it and the amount."), got["plain"])
        self.assertEqual([x["txid"] for x in got["txs"]], [t["spent"]["tx"], h(9)])
        self.assertIn("Transaction A recorded a transfer from Cardano to Bitcoin", self.said(TT.inputs([t], events=[]))["TRIGGER NOT IN THE API LIST"][0]["plain"])
        got = self.said(TT.inputs([t], events=[TT.api_event(t, 1), TT.api_event(t, 2)]))["API LISTS ONE EVENT TWICE"][0]
        self.assertEqual((got["plain"], got["event"]), ("Rosen's list has one transfer 2 times, under the numbers 1 and 2. It should be there once.", None))

    def test_the_faults_of_a_deposit(self):
        bridge = TT.GOOD | {"inputs": [{"address": "addr_cold", "amount": 9, "tokens": []}]}
        size = lambda n: TT.GOOD | {"outputs": [{"address": "addr_lock", "amount": 0, "tokens": [{"token": "tok", "amount": n}]}]}
        for kind, deposit in (("NOT FOUND", {"found": False}), ("FAILED", TT.GOOD | {"failed": True}), ("NOT CONFIRMED", TT.GOOD | {"confirmed": False}),
                              ("IS A TRANSACTION OF THE BRIDGE", bridge), ("NOT TO A LOCK WALLET", TT.GOOD | {"outputs": []}), ("SMALLER THAN CLAIMED", size(1)), ("LARGER THAN CLAIMED", size(9999))):
            with self.subTest(kind):
                if "failed" not in deposit and deposit["found"] is False:
                    deposit = {"found": False}
                got, = self.said(TT.inputs([TT.trigger()]), deposit)[f"DEPOSIT {kind}"]
                self.assertTrue(got["plain"].startswith("The deposit of transfer 1 (Cardano to Bitcoin), transaction A, "))
                self.assertEqual([(x["chain"], x["role"]) for x in got["txs"]], [("cardano", "the deposit")])

    def test_transfers_that_wait(self):
        rows = [TT.trigger(f"{i:02x}" * 32, i, spent=None) for i in range(1, 5)]
        out = self.said(TT.inputs(rows))
        self.assertRegex(out["TRANSFERS WAITING UNPAID"][0]["plain"], r"^4 transfers recorded on Ergo were not closed within 12 hours\. The oldest has waited [0-9.]+ hours\.$")
        self.assertRegex(out["BRIDGE HAS GONE QUIET"][0]["plain"], "^4 transfers wait, and the bridge has closed none on Ergo")

    def test_a_quiet_bridge_from_the_alarm_memory(self):
        data = TT.quiet()
        F, _ = T.check(data)
        a, = (a for a in F.alarms if a.startswith("BRIDGE HAS GONE QUIET"))
        entry = lambda text: {"kind": "BRIDGE HAS GONE QUIET", "source": "triggers", "text": text, "chain": None, "asset": None, "txid": None}
        now = self.fits(plain.of_trigger(a, plain.Known(data)))
        self.assertRegex(now["plain"], r"^3 transfers wait, and the bridge has closed none on Ergo since 20[0-9-]{8} [0-9:]{5} UTC\. The oldest has waited [0-9.]+ hours\.$")
        self.assertEqual(self.fits(plain.of_memory(a.key, entry(str(a)), plain.Known(data))), now)
        text = ("BRIDGE HAS GONE QUIET: 7 transfers have a trigger on Ergo that is not spent, and no trigger was spent since 2026-12-24 05:29 UTC (transaction " + h(9)
                + "); the oldest has waited 34.4 hours up to the last block read, 2026-12-25 18:04 UTC.")
        got = self.fits(plain.of_memory("bridge-has-gone-quiet/x/y", entry(text), plain.Known()))
        self.assertEqual(got["plain"], "7 transfers wait, and the bridge has closed none on Ergo since 2026-12-24 05:29 UTC. The oldest has waited 34.4 hours.")
        self.assertEqual([(x["chain"], x["txid"]) for x in got["txs"]], [("ergo", h(9))])
        got = self.fits(plain.of_memory("bridge-has-gone-quiet/x/y", entry(text.replace(f"2026-12-24 05:29 UTC (transaction {h(9)})", "the table begins")), plain.Known()))
        self.assertEqual((got["plain"], got["txs"]), ("The bridge has closed no transfer on Ergo for some time.", []))


class OfThePayoutCheck(Rules):
    SCAN = scan([sent_to("bitcoin", 1)])        # its number in the list is 6000

    def one(self, kind, row=None, rows=(), txid=h(77), event="6000", chain="bitcoin", known=None):
        a = {"kind": kind, "chain": chain, "time": "2026-12-19 12:57:21", "txid": txid, "event": event, "line": kind}
        return self.fits(plain.of_payout(a, chain, [{"txid": txid} | (row or {}), *rows], known or plain.Known(self.SCAN)), kind)

    def test_a_second_payout(self):
        first = {"txid": h(4001), "class": "matched", "event": {"id": 6000}, "paid": "500"}
        got = self.one("DUPLICATE PAYOUT", {"paid": "500"}, [first])
        self.assertEqual(got["plain"], "Transfer 6000 (Cardano to Bitcoin) should be paid once. Transaction A and transaction B both paid its recipient on Bitcoin.")
        self.assertEqual([(x["txid"], x["role"]) for x in got["txs"]], [(h(4001), "the payout in Rosen's list"), (h(77), "the other payout")])
        self.assertTrue(self.one("DUPLICATE PAYOUT", {"paid": "500"})["plain"].endswith("Transaction A is on record as its payout, and transaction B on Bitcoin also paid its recipient."))
        self.assertTrue(self.one("DUPLICATE PAYOUT", {"paid": "0"})["plain"].endswith("Transaction A is on record as its payout, and transaction B on Bitcoin names it as well."))
        for row, rows in (({"paid": "0"}, [first]), ({"paid": "500"}, []), ({"paid": "500"}, [first | {"paid": None}])):
            self.assertNotIn("both paid", self.one("DUPLICATE PAYOUT", row, rows)["plain"])     # it is not known that both did
        self.assertIn("the payout matched to the transfer", [x["role"] for x in self.one("DUPLICATE PAYOUT", {"paid": "5"}, [first | {"txid": h(5)}])["txs"]])

    def test_a_spend_that_no_transfer_explains(self):
        got = self.one("UNMATCHED SPEND", event=None)
        self.assertEqual((got["plain"], got["event"]), ("Transaction A on Bitcoin spent from the bridge's wallet and is no known transfer's payout.", None))
        got = self.one("UNMATCHED SPEND", event=None, txid=h(3001), chain="ergo")
        self.assertTrue(got["plain"].endswith(" It closed transfer 6000 (Cardano to Bitcoin)."))
        self.assertEqual(got["event"], 6000)
        named = plain.Known(scan([trigger(1)], [{"chain": "binance", "txid": "0x" + h(77), "time": AT, "class": "alarm", "event": None, "named": [h(8)]}]))
        self.assertTrue(self.one("UNMATCHED SPEND", event=None, txid="0x" + h(77), chain="binance", known=named)["plain"].endswith("It names a transfer to Binance that is not in Rosen's list."))

    def test_amounts(self):
        less = {"difference": "-5000", "decimals": "8", "asset": "BTC"}
        self.assertIn("paid the recipient of transfer 6000 (Cardano to Bitcoin) 0.0001 BTC less than was due", self.one("UNDERPAID", less)["plain"])
        self.assertIn("0.0001 BTC more than was due", self.one("OVERPAID", less | {"difference": "5000"})["plain"])
        # too little for four decimals: said as such, and never as nothing
        self.assertIn("paid the recipient of transfer 6000 (Cardano to Bitcoin) less than was due, by less than 0.0001 BTC, and", self.one("UNDERPAID", less | {"difference": "-4999"})["plain"])
        self.assertIn("more than was due, by less than 0.0001 BTC.", self.one("OVERPAID", less | {"difference": "4999"})["plain"])
        self.assertIn("fees included", self.one("OVERPAID", less)["plain"])         # the payout itself was not too large
        self.assertIn("nothing is claimed", self.one("NOT CHECKED", less)["plain"])
        self.assertIn("could not be checked", self.one("NOT CHECKED")["plain"])
        for fee, said in (("10001", "0.00010001 BTC, above this monitor's limit of 0.0001 BTC"), ("14999", "0.00015 BTC, above this monitor's limit of 0.0001 BTC"), ("15000", "0.0002 BTC, above this monitor's limit of 0.0001 BTC")):
            with mock.patch.dict(P.FEE_LIMIT, bitcoin=10_000):
                self.assertIn(f"a network fee of {said}", self.one("FEE TOO HIGH", {"miner_fee": fee})["plain"])
        self.assertIn("a network fee of 0.0010 BTC, above this monitor's limit of 0.0001 BTC", self.one("FEE TOO HIGH", {"miner_fee": "100000"})["plain"])

    def test_wallets_that_were_not_read(self):
        self.assertIn("could not be read", self.fits(plain.of_wallet("ethereum", "cold", "NotAvailable: contract wallet"))["plain"])
        partly = self.fits(plain.of_wallet("ethereum", "lock", "12 spends read and checked, but the history is not proven complete: x"))["plain"]
        self.assertIn("may not be complete", partly)
        self.assertNotIn("could not be read", partly)


class FromThePayoutCheck(Rules):
    """The sentences for what checks/payouts.py itself says of a few transactions, and those made from the alarm memory later."""

    def said(self, chain, txs, events, **more):
        """{kind: (fields, fields from the memory)}"""
        doc = {"chains": {chain: dict(P.classify(chain, txs, events, TP.BOOK, **more), not_covered=[])}}
        known, out = plain.Known({"events": events, "payouts": {"rows": {}}}, doc), {}
        for a in run.payout_alarms(doc, known):
            entry = {"kind": a.kind, "source": "payouts", "text": a.text, "chain": a.chain, "asset": a.asset, "txid": a.txid}
            out[a.kind] = self.fits(a.said, a.kind), self.fits(plain.of_memory(a.key, entry, known), a.kind)
        return out

    def test_a_payout_that_went_to_somebody_else_is_there_and_is_not_said_to_be_missing(self):
        events, (_, recorded) = TP.incident()
        for o in recorded["outputs"]:
            if o["address"] == events[0]["toAddress"]:
                o["address"] = "bc1qsomebodyelse"
        chain = {"bitcoin": dict(P.classify("bitcoin", [recorded], events, TP.BOOK), not_covered=[], covered=True, payouts_checked=True)}
        e = events[0]
        t = sent_to("bitcoin", 1, payment=recorded["txid"]) | {"event": e["eventId"], "from": "ergo", "source_tx": e["sourceTxId"]}
        with tempfile.TemporaryDirectory() as folder:
            (pathlib.Path(folder) / "payout-replay-x.json").write_text(json.dumps({"since": "2020-01-01 00:00:00", "run": "2030-01-01 00:00:00", "chains": chain}))
            read = T.load_payouts(folder)
        F = T.Findings(T.payouts_of(read["rows"].values()))
        T.against_payouts([t], {t["event"]: [t]}, {t["event"]: e}, read, F)
        a, = F.alarms
        self.assertIn(f"payouts found for this event: bitcoin {recorded['txid']}", a)
        got = self.fits(plain.of_trigger(a, plain.Known({"events": events, "payouts": read})))
        self.assertEqual(got["plain"], "Transfer 6176 (Ergo to Bitcoin) was closed on Ergo by transaction A, which names transaction B as the payout. "
                                       "This monitor could not match a payout on Bitcoin to the transfer.")
        self.assertEqual(got["txs"][1]["txid"], recorded["txid"])

    def test_a_transaction_that_moved_nothing(self):
        still = TP.eth_tx("0x" + "aa" * 32, 0, inputs=[], outputs=[], input="0x0d582f13" + "00" * 32)
        for got in self.said("ethereum", [still], [])["UNMATCHED SPEND"]:
            self.assertEqual(got["plain"], "Transaction A on Ethereum was sent from the bridge's wallet, moved no coins, and belongs to no known transfer.")
            self.assertEqual([x["role"] for x in got["txs"]], ["a transaction that moved no coins"])

    def test_a_match_by_recipient_and_amount_alone(self):
        events, txs = TP.incident()
        for got in self.said("bitcoin", txs[1:], [events[0] | {"paymentTxId": ""}])["AMBIGUOUS PAYMENT"]:
            self.assertEqual(got["plain"], "Transaction A on Bitcoin was matched to transfer 6176 (Ergo to Bitcoin) only by the recipient and the amount, "
                                           "so it is not certain that it is this transfer's payout.")
            self.assertEqual([x["role"] for x in got["txs"]], ["matched by recipient and amount only"])

    def test_a_second_payment_that_no_id_ties_to_the_transfer(self):
        events, txs = TP.incident()
        now, later = self.said("bitcoin", txs[:1], events, history_from=events[0]["timestamp"] + 1)["DUPLICATE PAYOUT"]
        self.assertEqual(now["plain"], "Transfer 6176 (Ergo to Bitcoin) should be paid once. Transaction A is on record as its payout, and transaction B on Bitcoin also paid its recipient.")
        self.assertEqual(later["plain"], "Transfer 6176 (Ergo to Bitcoin) should be paid once. Transaction A on Bitcoin also paid its recipient, besides the payout already on record.")
        for text, does in ((": paid 0.000 BTC to x; y", "names it as well"), (": the event records payment x; the amount is not known", "names it as well"), (": paid 1,000.5 BTC to x; y", "also paid its recipient")):
            entry = {"kind": "DUPLICATE PAYOUT", "source": "payouts", "text": "DUPLICATE PAYOUT bitcoin t event 5" + text, "chain": "bitcoin", "asset": None, "txid": h(7)}
            self.assertIn(does, self.fits(plain.of_memory(f"payouts/duplicate-payout/bitcoin/{h(7)}/5", entry, plain.Known()))["plain"])

    def test_a_wrong_recipient_does_not_say_that_the_recipient_was_never_paid(self):
        events = [TP.eth_event(sourceTxId="ab" * 32)]
        txs = [TP.eth_tx("0x" + "aa" * 32, 880000), TP.eth_tx("0x" + "bb" * 32, 880000, to="0x" + "ef" * 20, when=300)]
        for got in self.said("ethereum", txs, events)["WRONG RECIPIENT"]:
            self.assertEqual(got["plain"], "Transaction A on Ethereum was sent for transfer 1 (Cardano to Ethereum), and it paid the recipient nothing of what was due.")


class PayoutIdsOfTheList(Rules):
    """On Ethereum and Binance the payout id in Rosen's list, and the one named on Ergo, is often no transaction id."""
    REAL, NONE = "0x" + "aa" * 32, "0x" + "cd" * 32

    def known(self, chain, payment, *seen):
        t = sent_to(chain, 1, payment=payment)
        return t, plain.Known(scan([t], [{"chain": chain, "txid": x, "time": AT, "class": "matched", "event": t["event"], "named": []} for x in seen]))

    def test_it_is_named_only_when_a_payout_that_was_read_has_it(self):
        for chain, payment, seen, there in (("binance", self.NONE, [self.REAL], False), ("ethereum", self.NONE, [], False), ("binance", self.REAL, [self.REAL], True),
                                            ("bitcoin", h(5), [], True)):
            with self.subTest(chain, there=there):
                t, known = self.known(chain, payment, *seen)
                cited = lambda said: payment in [x["txid"] for x in self.fits(said)["txs"]]
                e = api_event(t, 6000)
                listed = T.alarm("API EVENT WITH NO TRIGGER: x")
                listed.facts, listed.triggers, listed.more, listed.earlier, listed.about = {"API row": e}, (), None, False, t["event"]
                F = T.Findings()
                T.outcomes([t, t | {"event": h(8), "box": h(8)}], {t["event"]: e}, AT, F)
                one, = (a for a in F.alarms if a.startswith("ONE PAYMENT"))
                F = T.Findings()
                T.against_payouts([t], {t["event"]: [t]}, {t["event"]: e}, {"rows": {}, "read": {chain: [[0, AT]]}}, F)
                missing, = F.alarms
                entry = {"kind": "TRIGGER SPENT, PAYOUT NOT FOUND", "source": "triggers", "text": str(missing), "chain": chain, "asset": None, "txid": None}
                a = lambda kind, txid: {"kind": kind, "chain": chain, "time": "t", "txid": txid, "event": 6000, "line": kind}
                doc = {"asset": "ADA", "pending": {"events": [{"id": 6000, "from": "cardano", "to": chain, "source_tx": t["source_tx"], "payment_tx": payment, "since": R.stamp(AT), "amount": {"text": "5"}}]}}
                for name, said in {"stuck": plain.of_reserve("STUCK", plain.event_facts(6000, None, known)), "stuck, by its own row": plain.of_reserve("STUCK", plain.event_facts(6000, doc, known)),
                                   "unpaid": plain.of_reserve("UNPAID EVENT, NOT REVIEWED", plain.event_facts(6000, None, known)), "list only": plain.of_trigger(listed, known),
                                   "one payment": plain.of_trigger(one, known), "not found": plain.of_trigger(missing, known), "not found, from the memory": plain.of_memory(missing.key, entry, known),
                                   "no payout": plain.of_payout(a("NO PAYOUT FOUND", None), chain, [], known),
                                   "second": plain.of_payout(a("DUPLICATE PAYOUT", "0x" + h(77) if chain != "bitcoin" else h(77)), chain, [], known)}.items():
                    self.assertEqual(cited(said), there, name)

    def test_a_sentence_without_it_is_whole(self):
        t, known = self.known("binance", self.NONE)
        F = T.Findings()
        T.outcomes([t, t | {"event": h(8), "box": h(8)}], {t["event"]: api_event(t, 6000)}, AT, F)
        one, = (a for a in F.alarms if a.startswith("ONE PAYMENT"))
        self.assertEqual(self.fits(plain.of_trigger(one, known))["plain"], "2 transfers were closed on Ergo with the same payout. Each should have its own.")

    def test_the_payouts_of_this_run_count_as_read_too(self):
        t, _ = self.known("binance", self.REAL)
        doc = payouts(rows=[self.REAL], chain="binance")
        self.assertEqual(plain.Known(scan([t]), doc).facts(api_event(t, 6000))["recorded"], self.REAL)
        self.assertIsNone(plain.Known(scan([t])).facts(api_event(t, 6000))["recorded"])


class OfTheReserveCheck(Rules):
    def one(self, text, change=None):
        doc = custody()
        if change:
            change(coin(doc), doc)
        doc["alarms"] = [text]
        a, = run.reserve_alarms(doc, plain.Known(scan([trigger(1)])))
        self.assertIsNotNone(a.said)
        return self.fits(a.said, a.kind)

    def fall(self, down, left, gap=0, part=0, **more):
        def change(a, doc):
            figure = lambda raw: {"raw": raw, "decimals": 6, "text": R.text(raw, 6)}
            a["baseline"].update(accepted="2026-12-20T00:00:00Z", balance=figure(0))
            a["balance"] = figure(-down)
            a["running_costs"] = {"status": "measured", "not_explained": figure(left), "above_the_mark": figure(gap), "refused": figure(0), "refused_spends": [{"txid": h(5)}]} | more
            a["fall_not_checked"] = {"of_the_fall": figure(part), "amount": figure(part)} if part else None
        return self.one("BALANCE FELL cardano:ADA: x", change)

    def test_a_fall(self):
        who = "ADA held by the bridge, less what it owes, fell "
        got = self.fall(5_000_000, 1_100_000)
        self.assertEqual(got["plain"], who + "by 5.0000 since the baseline of 2026-12-20, and 1.1000 of that is not explained.")
        self.assertEqual([(x["chain"], x["txid"]) for x in got["txs"]], [("cardano", h(5))])
        for args, end in (((5_000_000, 5_000_000), "by 5.0000 since the baseline of 2026-12-20, and that is not explained."),
                          ((5_000_000, 0, 2_000_000), "since an earlier run by 2.0000 more than the bridge's running costs explain."),
                          ((5_000_000, 0), "by 5.0000 since the baseline of 2026-12-20. That is within what can be explained, but it takes the coin to a worse state."),
                          ((100_000_000, 40_000_000, 0, 40_000_000), "by 100.0 since the baseline of 2026-12-20. Part of that may be a payout on its way and was not checked."),
                          ((5_000_000, 4_000_000, 0, 1_000_000), "by 5.0000 since the baseline of 2026-12-20. 3.0000 of that is more than running costs and transfers on their way can explain.")):
            self.assertEqual(self.fall(*args)["plain"], who + end)
        # two amounts that differ never read alike, and a part of a fall is never said to be all of it
        for args, end in (((100_040_000, 100_000_000), "by 100.04 since the baseline of 2026-12-20, and 100.00 of that is not explained."),
                          ((5_000, 4_996), "by 0.0050 since the baseline of 2026-12-20, and 0.004996 of that is not explained."),
                          ((100_040_000, 100_040_000), "by 100.0 since the baseline of 2026-12-20, and that is not explained."),
                          ((100_040_000, 100_040_000, 0, 30_000), "by 100.04 since the baseline of 2026-12-20. 100.01 of that is more than running costs and transfers on their way can explain."),
                          ((100_040_000, 100_040_000, 0, 100_040_000), "by 100.0 since the baseline of 2026-12-20. Part of that may be a payout on its way and was not checked.")):
            self.assertEqual(self.fall(*args)["plain"], who + end, args)
        tiny = plain.of_reserve("BALANCE FELL", {"coin": "ADA", "why": "flight", "fall": "5.0000", "rest": plain.short(40, 6)}).text
        self.assertTrue(tiny.endswith(" since the baseline. Less than 0.0001 of that is more than running costs and transfers on their way can explain."), tiny)
        self.assertIn("could not be read", self.fall(5_000_000, 5_000_000, status="not read")["plain"])
        self.assertNotIn("baseline", self.fall(-1, 0, status="not read")["plain"])      # above the baseline and below an earlier run

    def test_the_amounts_of_the_other_lines_are_short(self):
        figure = lambda raw: {"raw": raw, "decimals": 6, "text": R.text(raw, 6)}
        rise = self.one("UNEXPLAINED RISE cardano:ADA: x", lambda a, doc: a.update(unexplained_rise=figure(11_082_249)))
        self.assertIn(" rose by 11.1 since ", rise["plain"])
        lower = self.one("IN-FLIGHT PAYOUT NOT CHECKED cardano:ADA: x", lambda a, doc: a.update(fall_not_checked={"amount": figure(5_123_456), "of_the_fall": figure(5_123_456)}))
        self.assertIn(" is 5.1235 lower. ", lower["plain"])

        def other(a, doc):
            a["custody"]["difference"], a["circulating"]["difference"] = figure(-1_234_567_891), figure(12)
        self.assertIn(": held differs by 1,234.6, out on other chains by less than 0.0001.", self.one("DIFFERS FROM ROSEN API cardano:ADA: x", other)["plain"])
        spent = self.one("SPEND NOT ALLOWED FOR cardano:ADA: x", lambda a, doc: a.update(running_costs={"status": "measured", "refused": figure(20_123_456), "refused_count": 2, "refused_spends": []}))
        self.assertIn(" took 20.1 ADA from ", spent["plain"])

    def test_lines_about_one_transfer(self):
        got = self.one("UNPAID EVENT, NOT REVIEWED: 6000 cardano:ADA 5: x")
        self.assertEqual((got["event"], got["route"], [x["role"] for x in got["txs"]]), (6000, {"from": "cardano", "to": "ergo"}, ["the deposit"]))
        held = lambda a, doc: a["pending"].update(events=[{"id": 6000, "from": "bitcoin", "to": "ergo", "source_tx": h(1), "payment_tx": None, "since": None, "amount": {"raw": 1_112_000, "decimals": 8, "text": "0.01112000"}}])
        self.assertIn("transfer 6000 (Bitcoin to Ergo), 0.0111 ADA, ", self.one("UNPAID EVENT, NOT REVIEWED: 6000 cardano:ADA 5: x", held)["plain"])
        got = self.one("STUCK cardano:ADA: event 6000, 5 cardano to ergo, in flight since x, more than 72 hours")
        self.assertEqual(got["plain"], "Transfer 6000 (Cardano to Ergo) has been on its way, for more than 72 hours.")
        got = self.one("UNATTRIBUTED EVENT 12 firo to ergo: the event names no token; it is in no asset's pending figure")
        self.assertEqual((got["event"], got["route"]), (12, {"from": "firo", "to": "ergo"}))
        marked = plain.Say(n=5, status="Seized", amount="7", coin="BTC", **{"from": "bitcoin", "to": "ergo"})
        self.assertEqual(plain.unpaid(marked), "Rosen's list marks transfer 5 (Bitcoin to Ergo), 7 BTC, as Seized, and no confirmed payout for it is known.")
        for word in events.STOPPED:
            self.assertIn(f"as {word}, and no confirmed payout", plain.unpaid(plain.Say(n=5, status=word, **{"from": "bitcoin", "to": "ergo"})))

    def test_the_other_lines(self):
        for text in ("NOT IN TOKEN MAP ergo token " + h(3) + ": the Rosen API lists it, the token map does not; it is in no figure of this run", "NO BASELINE cardano:ADA: balance 5, never reviewed",
                     "EARLIER RUN NOT USED state/x.json: y", "NOT READ: the Rosen API asset list, so no comparison was made (x)", "PREVIOUS RUN NOT READ: x", "BASELINE NOT CHANGED: x",
                     "FALL ACCEPTED AS BASELINE cardano:ADA: 5 -> 4; reason given: x", "RUNNING COSTS NOT MEASURED cardano:ADA: HTTP 503", "NOT READ cardano:ADA: x", "SPEND NOT ALLOWED FOR cardano:ADA: x"):
            with self.subTest(text):
                self.assertNotIn("no short sentence", self.one(text)["plain"])
        self.assertIn("no short sentence", self.one("A LINE NOBODY KNOWS: x")["plain"])


class Letters(Rules):
    def test_after_z_comes_aa(self):
        self.assertEqual([plain.letters(i) for i in (0, 1, 25, 26, 27, 51, 52, 701, 702)], ["A", "B", "Z", "AA", "AB", "AZ", "BA", "ZZ", "AAA"])
        L = plain.Letters()
        got = [L.fill(plain.Said("x", txs=[("ergo", h(i), "r")]))["txs"][0]["label"] for i in range(28)]
        self.assertEqual((got[0], got[25:]), ("A", ["Z", "AA", "AB"]))

    def test_one_transaction_has_one_letter_in_the_order_of_the_alarms(self):
        L = plain.Letters()
        s = plain.Say()
        first = L.fill(plain.Said(f"{s.tx('ergo', h(1), 'r', True)} and {s.tx('firo', h(2), 'r')}.", txs=s.txs))
        s = plain.Say()
        second = L.fill(plain.Said(f"{s.tx('ergo', h(3), 'r', True)} and {s.tx('firo', h(2), 'other')}, {s.tx('ergo', h(2), 'r')}.", txs=s.txs))
        self.assertEqual((first["plain"], second["plain"]), ("Transaction A and transaction B.", "Transaction C and transaction B, transaction D."))
        self.assertEqual([x["label"] for x in second["txs"]], ["C", "B", "D"])

    def test_a_transaction_with_two_roles_is_there_once(self):
        s = plain.Say(opening=h(1), closing=h(2), recorded=h(2), n=5, **{"from": "cardano", "to": "ergo"})
        got = self.fits(s.said(plain.list_only(s)))
        self.assertEqual([(x["label"], x["role"]) for x in got["txs"]], [("A", "recorded the transfer on Ergo, by Rosen's list"),
                                                                         ("B", "closed the transfer on Ergo, by Rosen's list and the payout, by Rosen's list")])
        one, two = (plain.Said("x.", txs=[("ergo", h(1), role)]) for role in ("the deposit", "the payout"))
        self.assertEqual(plain.together([one, two]).txs, [("ergo", h(1), "the deposit and the payout")])

    def test_ids_are_written_as_an_explorer_takes_them(self):
        self.assertEqual((plain.usual("binance", h(1)), plain.usual("ethereum", "0x" + h(1)), plain.usual("ergo", "0x" + h(10).upper())), ("0x" + h(1), "0x" + h(1), h(10)))
        self.assertEqual([plain.usual(*x) for x in (("birch", h(1)), ("ergo", "ab"), ("ergo", None))], [None] * 3)

    def test_two_alarms_with_one_key_are_one_sentence(self):
        a, b = plain.Say(), plain.Say()
        one = plain.Said(f"{a.tx('ergo', h(1), 'r', True)} x.", txs=a.txs)
        two = plain.Said(f"{b.tx('ergo', h(2), 'r', True)} y.", txs=b.txs)
        self.assertEqual(plain.Letters().fill(plain.together([one, two, one]))["plain"], "Transaction A x. Transaction B y.")
        self.assertEqual(plain.together([one, copy.deepcopy(one)]), one)


class OnThePage(Case, Rules):
    KEYS = ("kind", "chain", "asset", "since", "text", "plain", "event", "route", "txs", "reviewed")

    def alarms(self):
        for a in (rows := self.page()["alarms"]):
            self.assertEqual(tuple(a), self.KEYS)
            self.assertNotRegex(a["plain"], BANNED)
            self.assertNotRegex(a["plain"], "[0-9a-f]{16}")
        return rows

    def documents(self):
        return self.clean(scan_doc=scan([trigger(1), sent_to("firo", 2, payment="")]), payouts_doc=payouts([payout_alarm(event="6001")], not_covered=[("cold", "x", "down")]))

    def test_reviewed_is_there_only_for_a_reviewed_alarm(self):
        self.end(**self.documents())
        before = self.alarms()
        self.assertEqual({a["reviewed"] for a in before}, {None})
        key = next(k for k in json.loads(self.memory.read_text())["alarms"] if k.startswith("payouts/duplicate"))
        entry = {"key": key, "reviewed": "2026-12-24", "reason": "Seen  by me.", "alarm": "x"}
        self.end(**self.documents(), reviewed=json.dumps({"reviewed": [entry]}), at=AT + 60)
        after = {a["kind"]: a for a in self.alarms()}
        self.assertEqual({k: a["reviewed"] for k, a in after.items() if a["reviewed"]}, {"DUPLICATE PAYOUT": {"on": "2026-12-24", "reason": "Seen by me."}})
        self.assertEqual(after["DUPLICATE PAYOUT"]["plain"].count("Transfer 6001 (Cardano to Firo) should be paid once."), 1)

    def test_the_same_run_gives_the_same_letters_and_the_memory_has_none_of_it(self):
        self.end(**self.documents())
        first, memory = self.alarms(), json.loads(self.memory.read_text())["alarms"]
        self.forget()
        self.end(**self.documents())
        self.assertEqual(self.alarms(), first)
        seen = list(dict.fromkeys(x["label"] for a in first for x in a["txs"]))
        self.assertEqual(seen, [plain.letters(i) for i in range(len(seen))])
        self.assertEqual({k for e in memory.values() for k in e} & {"said", "plain", "txs", "event", "route"}, set())

    def test_an_alarm_that_was_not_looked_at_keeps_its_transfer_and_its_transactions(self):
        self.end(**self.documents())
        before = {a["kind"]: a for a in self.alarms()}
        self.end(**self.documents() | {"scan_doc": None, "payouts_doc": None}, at=AT + 60)
        after = {a["kind"]: a for a in self.alarms()}
        kind = "TRIGGER SPENT, NO PAYOUT NAMED"
        self.assertEqual(after[kind]["plain"].partition(" It was not looked at again")[0].replace("transaction B", "transaction A"), before[kind]["plain"].replace("transaction B", "transaction A"))
        self.assertEqual([after[kind][k] for k in ("event", "route")], [before[kind][k] for k in ("event", "route")])
        self.assertEqual(after[kind]["txs"][0]["txid"], before[kind]["txs"][0]["txid"])
        self.assertEqual((after["DUPLICATE PAYOUT"]["event"], after["DUPLICATE PAYOUT"]["txs"][0]["txid"]), (6001, h(77)))

    def test_a_fault_in_the_wording_costs_no_alarm(self):
        with mock.patch.object(plain, "coin_facts", side_effect=KeyError("x")):
            self.end(**self.clean(custody_doc=fell(-5)(with_alarms())))
        self.assertEqual([(a["kind"], a["plain"]) for a in self.alarms()], [("BALANCE FELL", "ADA held by the bridge, less what it owes, has fallen. The full text has what is known of the figures.")])

    def test_a_payout_of_this_run_can_be_named_for_a_transfer_to_binance(self):
        paid = "0x" + "aa" * 32
        for rows in ([paid], []):
            self.forget()
            self.end(**self.clean(custody_doc=with_alarms("STUCK cardano:ADA: event 6000, 1 a to b"), scan_doc=scan([sent_to("binance", 1, payment=paid)]), payouts_doc=payouts(rows=rows, chain="binance")))
            stuck, = (a for a in self.alarms() if a["kind"] == "STUCK")
            self.assertEqual([x["txid"] for x in stuck["txs"]], [h(1), *rows])

    def test_no_fault_in_the_wording_changes_an_alarm_or_loses_the_file(self):
        """Two runs: one with alarms of every check, a list of reviewed alarms that cannot be used and a step that failed, and one that could not look
        again, so that the sentences come from the alarm memory."""
        first = {"custody_doc": fell(-5)(with_alarms()), "scan_doc": scan([trigger(1)], [paid_event(5)]), "payouts_doc": payouts([payout_alarm()])}
        first["custody_doc"]["alarms"].append("STUCK cardano:ADA: event 7, 1 a to b")
        words = ("plain", "event", "route", "txs")

        def runs():
            self.forget()
            out = []
            for docs, at in ((first, AT), (first | {"scan_doc": None, "payouts_doc": None}, AT + 60)):
                code, summary, memory = self.end(**self.clean(**copy.deepcopy(docs)), at=at, reviewed="no list", problems=[("traffic", "it broke off")])
                page = self.page()
                self.assertTrue(all(a["plain"] for a in page["alarms"]))
                alarms = [{k: v for k, v in a.items() if k not in words} for a in page["alarms"]]
                out.append((code, summary, memory, page | {"alarms": alarms}, json.loads(self.status.with_name("history.json").read_text())))
            return out
        good = runs()
        self.assertEqual(([x[0] for x in good], [len(x[2]) for x in good]), ([2, 2], [6, 6]))
        self.assertLessEqual({"LIST OF REVIEWED ALARMS NOT USABLE", "NOT CHECKED"}, {a["kind"] for a in good[0][3]["alarms"]})
        for where, name in (*((plain, x) for x in ("of_payout", "of_trigger", "of_reserve", "of_memory", "together", "of_run", "say")), (plain.Letters, "fill")):
            for fault in (KeyError("x"), RuntimeError("x"), AssertionError("x")):
                with self.subTest(name, fault=type(fault).__name__), mock.patch.object(where, name, side_effect=fault) as made:
                    self.assertEqual(runs(), good)
                    self.assertTrue(made.called)
                    if name == "fill":
                        self.assertEqual([[a[k] for k in words] for a in self.page()["alarms"]], [[plain.no_sentence().text, None, None, []]] * 6)

    def test_an_alarm_whose_letters_cannot_be_given_takes_none_from_the_others(self):
        docs = self.clean(scan_doc=scan([trigger(1)], [paid_event(5)]), payouts_doc=payouts([payout_alarm(), payout_alarm("UNMATCHED SPEND", h(78), None)]))
        make = plain.of_payout

        def broken(a, *more):       # its sentence names a third transaction, and it has two
            return plain.Said(f"Transaction {plain.MARK}2{plain.MARK} x.", txs=[("firo", h(90), "r"), ("firo", h(91), "r")]) if a["txid"] == h(77) else make(a, *more)
        with mock.patch.object(plain, "of_payout", broken):
            self.end(**docs)
        got = {a["kind"]: a for a in self.alarms()}
        self.assertEqual([got["DUPLICATE PAYOUT"][k] for k in ("plain", "event", "route", "txs")], [plain.no_sentence().text, None, None, []])
        self.assertEqual([(x["label"], x["txid"]) for a in self.alarms() for x in a["txs"]], [("A", "0x" + h(5)), ("B", h(78))])
        self.assertIn("Transaction B on Firo", got["UNMATCHED SPEND"]["plain"])

    def test_a_chain_that_could_not_be_read_at_all(self):
        doc = custody(unread("cardano"))
        doc["alarms"] = [f"NOT READ {a['key']}: {'; '.join(a['problems'])}" for c in doc["chains"].values() for a in c["native_assets"] if a["status"] == R.NOT_READ]
        self.end(**self.clean(custody_doc=doc, payouts_doc=payouts(chain="cardano", covered=False, not_covered=[("lock", "x", "down")])))
        a, = self.alarms()
        self.assertRegex(a["plain"], r"^Cardano could not be read in full, so nothing is claimed about \d+ coins that need it\. Nor were the payouts from it read\.$")


class OwnCoin(unittest.TestCase):
    def test_it_is_the_coin_of_the_token_map(self):
        """The rule of checks/status.py finds the asset that checks/reserves.py calls the chain's coin, for every chain."""
        assets, _ = R.load_assets(json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"])
        for chain in status.CHAINS:
            mine = [a for a in assets.values() if a["home"] == chain]
            by_id = [a["name"] for a in mine if a["chains"][chain]["token"] == P.NATIVE[chain]]
            self.assertEqual(by_id, [a["name"] for a in mine if a["coin"]], chain)
            self.assertEqual(len(by_id), chain != "bitcoin-runes", chain)

    def test_it_is_the_custody_of_that_asset(self):
        c = custody()
        doc = status.build(c, traffic(), [], AT)
        by_key = {x["key"]: x for x in doc["chains"]}
        self.assertEqual(by_key["cardano"]["custody_coin"], {"name": "ADA"} | next(a["custody"] for a in by_key["cardano"]["assets"] if a["name"] == "ADA"))
        self.assertEqual(by_key["cardano"]["custody_coin"]["short"], "116,486.7")
        self.assertIsNone(by_key["bitcoin-runes"]["custody_coin"])
        self.assertEqual(status.faults(doc), [])

    def test_it_is_null_when_the_chain_was_not_read(self):
        for doc in (custody(unread("cardano")), run.nothing_read("down", AT)):
            made = status.build(doc, None, [], AT)
            self.assertIsNone(next(c for c in made["chains"] if c["key"] == "cardano")["custody_coin"])
            self.assertEqual(status.faults(made), [])


if __name__ == "__main__":
    unittest.main()
