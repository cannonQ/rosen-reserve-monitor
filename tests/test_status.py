"""Offline tests of checks/status.py. No network.   python3 -m unittest tests.test_status"""
import copy
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import readings, reserves as R, status  # noqa: E402

SNAPSHOT = json.loads((ROOT / "tests/fixtures/reserves/snapshot-2026-12-24.json").read_text())
WALLETS = json.loads((ROOT / "wallets.json").read_text())["wallets"]
EMPTY = {"assets": {}, "reviewed_unpaid_events": {}, "reviewed_stuck_events": {}, "history": []}


def custody(change=None, base=EMPTY, alarms=()):
    """The document of state/custody-by-chain.json, made by the reserve check from its own fixture."""
    s = copy.deepcopy(SNAPSHOT["snapshot"])
    s["rosen"], s["payout_seen"] = {}, {}
    if change:
        change(s)
    assets, by_token = R.load_assets(SNAPSHOT["tokens"])
    s["prices"] = {"error": None, "read_at": R.seconds(s["read_to"]), "found": {k: {
        "usd": R.Decimal("0.5"), "time": R.seconds(s["read_to"]), "id": "x", "checked": True} for k in ("ergo:RSN", "cardano:ADA", "bitcoin:BTC")}, "why": {}, "unmapped": []}
    result, unknown = R.compute(s, assets, by_token, WALLETS, base)
    doc = R.by_chain_doc(result, unknown, WALLETS, assets, base, s, [R.alarm(a) for a in alarms], [], {"generated": s["read_to"], "saved_replies": "x"})
    return json.loads(json.dumps(doc))


def block(cents, priced=1, **unpriced):
    lost = sum(unpriced.values())
    return {"usd_cents": cents, "basis": "at the price on the day of each transfer", "events_exact": priced, "events_carried": 0, "events_unpriced": lost,
            "unpriced_events_by_asset": unpriced} | ({"is_minimum": True} if lost else {})


def traffic(read="2026-12-24T18:20:00Z", **change):
    side = {"count": {"completed": 5, "in_flight": 1, "invalid": 0}, "value_completed": block(123456), "bridge_fee_value_completed": block(100),
            "network_fee_value_completed": block(None, 0, OADA=2)}
    zero = {"events": 0, "watchers": 0, "guards": 0}
    earned = {"events_measured": 4, "events_not_read": 0, "rewards": {"RSN": {"events": 1, "watchers": 7000, "guards": 3000}, "eRSN": zero}} | change
    nothing = {"events_measured": 0, "events_not_read": 0, "rewards": {"RSN": zero, "eRSN": zero}}
    chain = {"deposits": side, "withdrawals": side, "earned_on_deposits": earned, "earned_on_withdrawals": nothing}
    return {"generated_at": read, "sources": {"events": {"read_from": read}}, "chains": {c: chain for c in status.CHAINS}, "total": {"traffic": side, "earned": earned}}


AT = R.seconds("2026-12-24T18:40:00Z")
NONE_HELD = {"dust": {"raw": 10}, "taken_in_not_paid_out": {"amount": {"raw": 0, "text": "0"}, "events": []}}
ALARM = {"kind": "STUCK", "chain": "ergo", "asset": "ERG", "since": "2026-12-24T18:00:00Z", "text": "STUCK ergo:ERG",
         "plain": "Transfer 5 (Ergo to Cardano) has not been finished.", "event": 5, "route": {"from": "ergo", "to": "cardano"},
         "txs": [{"label": "A", "chain": "ergo", "txid": "ab" * 32, "role": "the deposit"}], "reviewed": None}


def unread(chain):
    def change(s):
        s["chains"][chain] = {"error": "SourceError: HTTP 503", "read_from": s["read_from"], "read_to": s["read_to"]}
    return change


class Shape(unittest.TestCase):
    def test_the_file_fits_the_contract(self):
        doc = status.build(custody(), traffic(), [ALARM], AT)
        self.assertEqual(status.faults(doc), [])
        self.assertEqual((doc["schema"], doc["sample"], doc["bridge"]["alarms_count"], [c["key"] for c in doc["chains"]]), (1, False, 1, list(R.CHAINS)))
        self.assertEqual(doc["read_to"], SNAPSHOT["snapshot"]["read_to"])
        self.assertEqual(R.seconds(doc["valid_until"]) - R.seconds(doc["read_to"]), status.VALID_H * 3600)
        json.dumps(doc, allow_nan=False)

    def test_an_alarm_of_no_single_chain_fits(self):
        doc = status.build(custody(), traffic(), [ALARM | {"chain": None, "asset": None, "text": "12 firo to ergo: no token"}], AT)
        self.assertEqual((status.faults(doc), doc["alarms"][0]["chain"]), ([], None))
        self.assertEqual(status.faults(status.build(custody(), traffic(), [ALARM | {"chain": "firo and ergo"}], AT)), ["alarm: a chain that is not in the file"])

    def test_the_fields_are_those_of_the_sample(self):
        sample = json.loads((ROOT / "dashboard/sample-status.json").read_text())
        doc = status.build(custody(), traffic(), [ALARM], AT)
        self.assertEqual(status.transfer_faults(sample.pop("recent_transfers")), [])       # checks/run.py puts this one in after build
        self.assertEqual(set(doc), set(sample))
        self.assertEqual(set(doc["bridge"]), set(sample["bridge"]))
        for part, there in ((doc["chains"][0], sample["chains"][0]), (doc["chains"][0]["assets"][0], sample["chains"][0]["assets"][0]), (doc["alarms"][0], sample["alarms"][0])):
            self.assertEqual(set(part), set(there))
        for k in ("traffic", "rewards", "watchers"):
            self.assertEqual(set(doc["chains"][0][k]), set(sample["chains"][0][k]), k)
        self.assertEqual(status.faults(doc), [])

    def test_amounts_are_copied(self):
        c = custody()
        doc = status.build(c, None, [], AT)
        for key, chain in c["chains"].items():
            mine = next(x for x in doc["chains"] if x["key"] == key)
            self.assertEqual(mine["verdict"], chain["verdict"])
            for a, b in zip(chain["native_assets"], mine["assets"], strict=True):
                self.assertEqual((b["custody"]["text"], b["circulating"]["total"]["text"], b["balance"]["text"], b["pending"]["count"], b["status"]),
                                 (a["custody"]["ours"]["text"], a["circulating"]["ours"]["text"], a["balance"]["text"], a["pending"]["count"], a["status"]))
                on = [float(x["percent"]) for x in b["circulating"]["by_chain"]]
                self.assertTrue(not on or abs(sum(on) - 100) < 0.05, on)

    def test_no_price_is_null_and_a_partial_total_says_so(self):
        doc = status.build(custody(), None, [], AT)
        coins = {a["key"]: a for c in doc["chains"] for a in c["assets"]}
        self.assertIsNone(coins["doge:DOGE"]["price"])
        self.assertIsNone(coins["doge:DOGE"]["custody_value"])
        self.assertEqual(coins["ergo:RSN"]["price"]["usd"], "0.5")
        chains = {c["key"]: c for c in doc["chains"]}
        self.assertIsNone(chains["doge"]["custody_value"])
        self.assertIsNone(chains["doge"]["custody_share"])
        self.assertFalse(doc["bridge"]["custody_value"]["complete"])
        self.assertEqual(chains["bitcoin"]["custody_share"]["percent"], status.percent(chains["bitcoin"]["custody_value"]["usd"], doc["bridge"]["custody_value"]["usd"]))
        self.assertEqual(status.value({"usd": "0.00", "text": "less than $0.01", "complete": False, "assets_unpriced": 1})["text"], "$0.00")
        self.assertEqual(status.value({"usd": "0.00", "text": "less than $0.01"})["text"], "less than $0.01")
        self.assertEqual(status.value({"usd": "-5.00", "text": "-$5.00", "complete": False, "assets_unpriced": 1})["text"], "-$5.00")

    def test_a_payout_in_flight_that_was_not_checked_makes_no_coin_short(self):
        """ADA was covered. 48.5 of it left with a payout that the event list does not name yet, and the history of its chain was not read."""
        ada = next(t["cardano"]["tokenId"] for t in SNAPSHOT["tokens"] if t.get("cardano", {}).get("name") == "ADA")
        event = {"id": 50, "eventId": "50" * 32, "fromChain": "ergo", "toChain": "cardano", "amount": "50000000", "bridgeFee": "1000000", "networkFee": "500000", "sourceTxId": "s",
                 "paymentTxId": None, "spendTxId": None, "triggerTxId": "t", "timestamp": R.seconds("2026-12-24T17:00:00Z"), "status": "processing", "toAddress": "x",
                 "lockToken": {"id": next(t["ergo"]["tokenId"] for t in SNAPSHOT["tokens"] if t.get("cardano", {}).get("tokenId") == ada), "chain": "ergo", "significantDecimal": 6}}
        lock = next(w["address"] for w in WALLETS if w["chain"] == "cardano" and w["role"] == "lock")

        def change(paid, reserve):
            def make(s):
                s["events"] = [event]
                s["chains"]["cardano"]["native"][lock] += reserve - paid
            return make
        coin = lambda doc: next(a for a in doc["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")
        short = -coin(custody(change(0, 0)))["balance"]["raw"]
        base = EMPTY | {"assets": {"cardano:ADA": {"balance": 0, "decimals": 6, "reason": "tie", "accepted": "2026-12-01T00:00:00Z"}}}
        for paid in (0, 48_500_000):
            doc = custody(change(paid, short), base)
            self.assertEqual((coin(doc)["balance"]["raw"], coin(doc)["status"]), (-paid, R.IN_FLIGHT))
            built = status.build(doc, None, [], AT)
            page = next(c for c in built["chains"] if c["key"] == "cardano")
            self.assertEqual((page["assets_short"], page["shortfall_value"]["usd"], status.faults(built)), (0, "0.00", []))
            self.assertNotIn("ADA is short", page["verdict_line"])
            self.assertEqual("The ADA balance is 48.5 lower. That may be a payout in flight and is not checked." in page["verdict_line"], bool(paid))
            self.assertNotIn("a further", page["verdict_line"])
        # short by 7 as well: that is what the card says, and the payout beside it
        doc = custody(change(48_500_000, short - 7_000_000), base)
        self.assertEqual((coin(doc)["status"], coin(doc)["balance"]["raw"]), (R.SHORT, -55_500_000))
        coin(doc)["fall_not_checked"]["amount"] = R.amount(5, 6)
        self.assertIn(" ADA: less than 0.0001 more may be a payout in flight and is not checked.", status.verdict_line(doc["chains"]["cardano"]))
        coin(doc)["fall_not_checked"]["amount"] = R.amount(48_500_000, 6)
        self.assertIn("ADA is short by 7.0000. The cause is not established. ADA: a further 48.5 may be a payout in flight and is not checked.",
                      status.verdict_line(doc["chains"]["cardano"]))

    def test_cause_and_verdict_line(self):
        c = custody()
        ada = next(a for a in c["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")
        self.assertEqual(ada["status"], "short")
        for known, says in ((None, "not established"), (False, "not established"), ("partly", "partly established")):
            ada["baseline"].update(cause_established=known, reason="why")
            self.assertEqual(status.asset(ada)["cause"], {"established": known or False, "text": "why", "chart": None})
            self.assertIn(f"ADA is short by 5,595.4. The cause is {says}.", status.verdict_line(c["chains"]["cardano"]))
        ada["baseline"].update(cause_established=True)      # fallen below the baseline, or a deposit that it does not count
        line = status.verdict_line(c["chains"]["cardano"])
        self.assertIn(f"ADA is short by 5,595.4. The cause on file may not explain all of it.", line)
        self.assertNotIn("established", line)
        self.assertEqual(status.asset(ada)["cause"]["established"], True)
        self.assertEqual(status.faults(status.build(c, None, [], AT)), [])
        ada.update(status="short, explained")
        self.assertIn(f"ADA is balanced once tx fees of 5,595.4 are counted.", status.verdict_line(c["chains"]["cardano"]))
        self.assertNotIn("short", status.verdict_line(c["chains"]["cardano"]).lower())
        ada.update(unexplained_rise={"raw": 1}, balance={"raw": 9, "text": "9"})
        ada["baseline"]["balance"] = {"raw": -4, "text": "-4"}
        self.assertIn("ADA is balanced once tx fees of 4.0000 are counted.", status.verdict_line(c["chains"]["cardano"]))
        covered = next(a for a in c["chains"]["ergo"]["native_assets"] if a["status"] == "covered")
        self.assertIsNone(status.asset(covered)["cause"])

    def test_the_chart_is_the_one_that_the_evidence_names(self):
        c = custody()
        ada = next(a for a in c["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")
        one, other = "reference/ada-tchart.md", "reference/eth-tchart.md"
        for evidence, want in (
                (f"roll-forward of the wallets, 2026-12-24 ({one}); own chain reads", one), (f"See {one}.", one), (f"{one}, and again {one}", one),
                ("roll-forward of the wallets", None), (None, None), ("", None), (f"{one} and {other}", None), (f"{one} and https://example.org/{other}", None),
                (f"https://example.org/{one}", None), (f"../{one}", None), (f"old-{one}", None), (f"{one}x", None), (f"{one}.html", None), (f"{one}/x", None),
                ("reference/../ada-tchart.md", None), ("reference/ADA-tchart.md", None), ("reference/ada-tchart", None), ("ada-tchart.md", None),
                ("reference/ada-tchartxmd", None), ("reference/payout-formula.md", None)):
            with self.subTest(evidence):
                ada["baseline"].update(evidence=evidence, reason=f"why, see {other}")
                self.assertEqual(status.asset(ada)["cause"], {"established": False, "text": f"why, see {other}", "chart": want})
                self.assertEqual(status.faults(status.build(c, None, [], AT)), [])

    def test_the_words_of_the_verdict_line(self):
        """The whole line, for every state of a coin whose books agree."""
        amount = lambda text: {"text": text}

        def line(*coins, small=0):
            """coins: (name, status, balance)."""
            c = R.rollup_chain({name: state for name, state, _ in coins}, None, [name for name, _, _ in coins][:small])
            return status.verdict_line(c | {"read_error": None, "native_assets": [
                {"asset": name, "status": state, "balance": amount(balance), "unexplained_rise": None, "baseline": {"cause_established": state == R.SHORT_EXPLAINED},
                 "unresolved": {"balance_if_owed": amount("-3"), "event_ids": [7]}, **NONE_HELD} for name, state, balance in coins]})
        a, b, fees = ("A", R.COVERED, "0"), ("B", R.COVERED, "0"), ("ADA", R.SHORT_EXPLAINED, "-5,605.636622")
        flying, tokens = [(name, R.IN_FLIGHT, "0") for name in "BC"], [(f"T{n:02}", R.COVERED, "0") for n in range(22)]
        for got, want in (
                (line(a), "Balanced."),
                (line(a, small=1), "Balanced. The 1 asset is balanced once tx fees are counted."),
                (line(a, b), "All 2 assets are balanced."),
                (line(a, b, small=1), "All 2 assets are balanced. Balanced once tx fees are counted: 1."),
                (line(a, b, fees, small=2), "ADA is balanced once tx fees of 5,605.6 are counted. All 3 assets are balanced. "
                                            "Balanced once tx fees are counted: 3."),
                # Cardano, Bitcoin Runes and Doge as they were on 2026-12-27
                (line(*tokens, fees, small=13), "ADA is balanced once tx fees of 5,605.6 are counted. All 23 assets are balanced. "
                                                "Balanced once tx fees are counted: 14."),
                (line(*tokens[:7], small=7), "All 7 assets are balanced. Balanced once tx fees are counted: 7."),
                (line(("DOGE", R.SHORT_EXPLAINED, "-0.00733140")), "DOGE is balanced once tx fees of 0.0073 are counted."),
                # coins in flight are within dust, and not in the count of the balanced ones
                (line(*flying, a, small=2), "Balanced, with transfers in flight: B, C. 1 of 3 assets are balanced. Balanced once tx fees are counted: 2."),
                (line(flying[0], ("A", R.SHORT, "-9"), small=1), "A is short by 9.0000. The cause is not established. Balanced, with transfers in flight: B. "
                                                                 "Balanced once tx fees are counted: 1."),
                (line(a, ("C", R.IN_FLIGHT, "0"), ("D", R.NOTHING, "0")), "Balanced, with transfers in flight: C. 1 of 3 assets are balanced. Nothing bridged: 1."),
                (line(("E", R.UNRESOLVED, "0")), "E is balanced on today's figures. E is short 3.0000 if event 7 is owed."),
                (line(("E", R.UNRESOLVED, "0"), ("F", R.UNRESOLVED, "0"), ("B", R.NOT_READ, "0")),
                 "E, F are balanced on today's figures. E is short 3.0000 if event 7 is owed. F is short 3.0000 if event 7 is owed. Not read: B.")):
            self.assertEqual(got, want)

    def chain(self, *coins, read_error=None, only=None):
        """A chain with these coins. One is (name, status, balance, {more}), and more can have was, cause, owed, held, fall."""
        L = []
        for name, state, balance, *more in coins:
            x = more[0] if more else {}
            ids = x.get("events", [7])
            L.append({"asset": name, "status": state, "balance": {"text": balance}, "unexplained_rise": {"text": "1"} if "was" in x else None,
                      "baseline": {"balance": {"text": x.get("was", "0")}, "cause_established": x.get("cause", False)}, "dust": {"raw": 10},
                      "unresolved": {"balance_if_owed": {"text": "-" + x.get("owed", "3")}, "event_ids": ids} if state == R.UNRESOLVED else None,
                      "taken_in_not_paid_out": {"amount": {"raw": 2000 if "held" in x else 0, "text": "2,000"}, "balance_if_owed": {"text": "-" + x.get("held", "0")},
                                                "events": [{"id": i, "in_custody": True} for i in ids]},
                      "fall_not_checked": {"amount": {"text": x["fall"]}, "status_balance": {"text": x.get("status_balance", balance)}} if "fall" in x else None})
        return R.rollup_chain({name: state for name, state, *_ in coins}, read_error) | {"read_error": read_error, "native_assets": L}

    def card(self, *coins, **more):
        c = self.chain(*coins, **more)
        line = status.card_line(c)
        self.assertLessEqual(len(line), status.CARD_MAX, line)
        self.assertEqual(status.card_fault(c | {"card_line": line, "verdict_line": status.verdict_line(c), "assets": [
            {"name": a["asset"], "status": a["status"]} for a in c["native_assets"]]}), None, line)
        self.assertNotIn("covered", line)
        return line

    FEES = ("ERG", R.SHORT_EXPLAINED, "-93.176629582", {"held": "113.178629582", "events": [5565, 5968]})

    def test_a_card_whose_stamp_says_balanced_says_nothing(self):
        a, small, fly, none = ("A", R.COVERED, "0"), ("B", R.COVERED, "-0.01"), ("C", R.IN_FLIGHT, "0"), ("D", R.NOTHING, "0")
        risen = ("BTC", R.SHORT_EXPLAINED, "0.5", {"was": "-0.25"})
        for coins in ((a,), (a, small, none), (fly,), (a, fly), (none,), (self.FEES,), (a, self.FEES, fly), (risen,)):
            self.assertEqual(self.card(*coins), "", coins)
            self.assertNotEqual(status.verdict_line(self.chain(*coins)), "")
        for state in (R.COVERED, R.IN_FLIGHT, R.NOTHING, R.SHORT_EXPLAINED):
            self.assertIn(self.chain(("A", state, "0"))["verdict"], status.BALANCED)

    def test_a_fall_that_was_not_checked_is_on_the_card_of_a_balanced_chain(self):
        fly, fees = ("ADA", R.IN_FLIGHT, "-48.5", {"fall": "48.500000"}), ("ADA", R.SHORT_EXPLAINED, "-50", {"fall": "0.00000500"})
        self.assertEqual(self.card(fly), "Not checked: 48.5 ADA lower, may be a payout.")
        self.assertEqual(self.card(fees), "Not checked: less than 0.0001 ADA further down, may be a payout.")
        self.assertEqual(self.card(("A" * 60, *fly[1:])), "Not checked: 1 asset. See the page.")
        # a coin that was not read makes the chain not read, so no balanced card has to say it
        for other in (R.COVERED, R.IN_FLIGHT, R.NOTHING, R.SHORT_EXPLAINED):
            self.assertEqual(self.chain(("A", other, "0"), ("B", R.NOT_READ, "0"))["verdict"], "not_read")

    def test_the_forms_of_a_card(self):
        a, fly, short, open_, lost = ("A", R.COVERED, "0"), ("C", R.IN_FLIGHT, "0"), ("S", R.SHORT, "-9"), ("E", R.UNRESOLVED, "0"), ("N", R.NOT_READ, "0")
        btc = lambda now: ("BTC", R.SHORT, now, {"was": "-0.00212608", "cause": "partly"})
        five = [("Pebble", R.SHORT, "-4,200.000000")] + [(n, R.SHORT, "-9") for n in "TUVW"]
        for coins, want in (
                ((five[0],), "Short 4,200.0 Pebble. Cause not established."),
                ((("S", R.SHORT, "-9", {"cause": "partly"}),), "Short 9.0000 S. Cause partly established."),
                ((("S", R.SHORT, "-9", {"cause": True}),), "Short 9.0000 S. Cause on file may not explain all."),
                # Bitcoin and Firo as they were on 2026-12-28
                ((btc("0.00895612"),), "Short 0.0021 BTC by the baseline. Today 0.0090 above what is owed."),
                ((btc("-0.00100000"),), "Short 0.0021 BTC by the baseline. Today 0.0010 below what is owed."),
                ((btc("0.00000000"),), "Short 0.0021 BTC by the baseline. Today balanced."),
                ((("FIRO", R.UNRESOLVED, "0", {"owed": "16,023.59310120", "events": [6162]}),), "Balanced today. Short 16,023.6 FIRO if event 6162 is owed."),
                ((("BTC", R.SHORT, "1", {"was": "-0.00000212"}),), "Short less than 0.0001 BTC by the baseline. See the page."),
                # what is left out is counted only when it is a thing of its own: not a cause, nor where the balance is today
                ((("A", R.SHORT, "-10"), ("B", R.SHORT, "-10")), "Short 10.0 A. Cause not established. Short 10.0 B. See the page."),
                ((("COMET", R.SHORT, "1", {"was": "-1,016,023.6"}),), "Short 1,016,023.6 COMET by the baseline. See the page."),
                ((("GIZMO\u2022IMAGINARY\u2022KITTEN", R.SHORT, "1", {"was": "-9,200"}),), "Short: 1 asset. See the page."),
                ((("GIZMO\u2022IMAGINARY\u2022CAT", R.SHORT, "1", {"was": "-9,200"}),), "Short 9,200.0 GIZMO\u2022IMAGINARY\u2022CAT by the baseline. See the page."),
                # several deposits: up to three by number, then their count, which also stands in when the numbers do not fit
                ((("E", R.UNRESOLVED, "0", {"events": [9, 7, 8]}),), "Balanced today. Short 3.0000 E if events 7, 8, 9 are owed."),
                ((("E", R.UNRESOLVED, "0", {"events": [1, 2, 3, 4]}),), "Balanced today. Short 3.0000 E if 4 deposits are owed."),
                ((("E", R.UNRESOLVED, "0", {"events": [1, 2, 3, 4, 5]}),), "Balanced today. Short 3.0000 E if 5 deposits are owed."),
                ((("FIRO", R.UNRESOLVED, "0", {"owed": "16,023.59310120", "events": [10162, 10163, 10164]}),), "Balanced today. Short 16,023.6 FIRO if 3 deposits are owed."),
                # "Balanced today." makes room for the figure that the stamp is about, and never the other way round
                ((("FIRO", R.UNRESOLVED, "0", {"owed": "16,023.59310120", "events": [6162]}), open_), "Short 16,023.6 FIRO if event 6162 is owed. 1 more, see the page."),
                # not read
                ((a, lost), "Not read: N."), ((lost, ("M", R.NOT_READ, "0")), "Not read: M, N."), ([(n, R.NOT_READ, "0") for n in "KLMN"], "Not read: 4 assets."),
                # more than one thing, worst first whatever the order of the coins. Coins balanced once tx fees are counted are not said
                ((self.FEES, open_, ("S", R.SHORT, "-99"), a, fly), "Short 99.0 S. Cause not established. 1 more, see the page."),
                ((lost, short, a), "Short 9.0000 S. Cause not established. Not read: N."),
                ((self.FEES, open_, short, a, fly), "Short 9.0000 S. Cause not established. 1 more, see the page."),
                ((a, open_, self.FEES), "Balanced today. Short 3.0000 E if event 7 is owed."),
                ((lost, open_), "Short 3.0000 E if event 7 is owed. Not read: N."),
                (five, "Short 4,200.0 Pebble. Cause not established. 4 more, see the page."),
                ((*five, lost, ("M", R.NOT_READ, "0")), "Short 4,200.0 Pebble. Cause not established. 6 more, see the page."),
                ((("ADA", R.SHORT, "-55.5", {"fall": "48.500000", "status_balance": "-7.000000"}),), "Short 7.0000 ADA. Cause not established. 1 more, see the page."),
                # names that leave no room: the state is said in any case
                ((("A" * 60, R.SHORT, "-9"),), "Short: 1 asset. See the page."), ((("A" * 60, R.UNRESOLVED, "0"), open_), "Short if deposits are owed: 2 assets. See the page."),
                # and what is in another state is counted there too
                ((("A" * 60, R.SHORT, "-9"), lost, ("M", R.NOT_READ, "0"), open_), "Short: 1 asset. 3 more. See the page."),
                ((("A" * 60, R.UNRESOLVED, "0"), ("F", R.IN_FLIGHT, "0", {"fall": "5"})), "Short if deposits are owed: 1 asset. 1 more. See the page."),
                # a name with a line break, also on a card that is cut, and a coin without a name
                ((("A\nB\u2028C", R.SHORT, "-4,200"), ("D", R.SHORT, "-4,200"), ("E", R.SHORT, "-4,200")), "Short 4,200.0 A B C. Cause not established. 2 more, see the page."),
                ((("Foo ", R.SHORT, "-9"),), "Short 9.0000 Foo. Cause not established."), ((("", R.SHORT, "-9"),), "Short 9.0000 a coin. Cause not established."),
                ((("", R.UNRESOLVED, "0"),), "Balanced today. Short 3.0000 a coin if event 7 is owed."), ((("", R.NOT_READ, "0"), ("B ", R.NOT_READ, "0")), "Not read: a coin, B."),
                ((("A" * 70, R.NOT_READ, "0"),), "Not read: 1 asset."), ((("A\nB\u2028C", R.SHORT, "-9"),), "Short 9.0000 A B C. Cause not established.")):
            with self.subTest(want):
                self.assertEqual(self.card(*coins), want)
        self.assertEqual(self.card(a, read_error="503"), "Not read. This chain could not be checked.")

    def test_no_card_is_longer_than_two_lines_or_better_than_its_stamp(self):
        names, sizes = ("O", "FIRO", "GIZMO\u2022IMAGINARY\u2022KITTEN", "W" * 45, "W" * 90), ("0.000000000000000001", "9.99995", "4,200.000000", "123,456,789,012,345,678.5")
        said = {"short": "Short", "unresolved": "Short", "not_read": "Not read"}
        n = 0
        for name in names:
            for x in sizes:
                kinds = [("S" + name, R.SHORT, "-" + x), ("R" + name, R.SHORT, x, {"was": "-" + x}), ("U" + name, R.UNRESOLVED, "0", {"owed": x, "events": [10001, 10002, 10003]}),
                         ("N" + name, R.NOT_READ, "0"), ("E" + name, R.SHORT_EXPLAINED, "-" + x, {"held": x}), ("F" + name, R.IN_FLIGHT, "0", {"fall": x}), ("C" + name, R.COVERED, "0")]
                for mask in range(1, 1 << len(kinds)):
                    coins = [k for i, k in enumerate(kinds) if mask >> i & 1]
                    line, verdict = self.card(*coins), self.chain(*coins)["verdict"]
                    self.assertIn(said.get(verdict, ""), line)
                    self.assertTrue(line == "" or line.endswith("."), line)
                    n += 1
        self.assertEqual(n, 5 * 4 * 127)

    def test_the_short_figure(self):
        for raw, dec, want in (
                (0, 0, "0.0"), (0, 18, "0.0"), (1, 0, "1.0000"), (3, 0, "3.0000"), (9, 0, "9.0000"), (10, 0, "10.0"), (12, 0, "12.0"), (1234567, 0, "1,234,567.0"),
                # both sides of 10, decided on the rounded figure
                (999994, 5, "9.9999"), (999995, 5, "10.0"), (99999499, 7, "9.9999"), (9999950, 6, "10.0"), (10, 0, "10.0"), (1004, 2, "10.0"), (1005, 2, "10.1"), (100499, 4, "10.0"),
                (9995, 3, "9.9950"), (995, 1, "99.5"), (9995, 2, "100.0"), (99995, 2, "1,000.0"),
                # half up at the fourth place, and across 1
                (212608, 8 + 0, "0.0021"), (895612, 8, "0.0090"), (122537, 6, "0.1225"), (12345, 5, "0.1235"), (12344, 5, "0.1234"), (99995, 5, "1.0000"), (99994, 5, "0.9999"),
                # a little that is not zero
                (1, 18, "less than 0.0001"), (4999, 8, "less than 0.0001"), (5000, 8, "0.0001"), (1, 4, "0.0001"),
                (2552799117687764250, 18, "2.5528"), (10 ** 40 + 5 * 10 ** 17, 18, "10,000,000,000,000,000,000,000.5"), (232953077402086726, 6, "232,953,077,402.1")):
            with self.subTest((raw, dec)):
                self.assertEqual(status.short_figure(R.amount(raw, dec)), want)
                self.assertEqual(status.short_figure(R.amount(-raw, dec)), want)
                self.assertEqual(status.short_text(R.amount(raw, dec)), want.replace("less than ", "<"))
                self.assertEqual(status.short_text(R.amount(-raw, dec)), ("-" if raw else "") + want.replace("less than ", "<"))
                self.assertEqual(status.printed(R.text(-raw, dec)), {"raw": -raw, "decimals": dec})
        self.assertEqual(status.short_words("at least 438,853.693 RSN + 0.000 eRSN"), "at least 438,853.7 RSN + 0.0 eRSN")

    def test_every_amount_has_its_short_form_beside_it(self):
        good = status.build(custody(), traffic(), [], AT)
        self.assertEqual(status.faults(good), [])
        found = []

        def walk(x, at):
            if isinstance(x, dict):
                if "text" in x and "usd" not in x and at[-1] != "cause":
                    found.append((at, x))
                for k, v in x.items():
                    walk(v, (*at, k))
            elif isinstance(x, list):
                for i, v in enumerate(x):
                    walk(v, (*at, i))
        walk(good["chains"], ())
        self.assertEqual({at[-1] for at, _ in found}, {"custody_coin", "watchers", "guards", "custody", "total", "amount", "balance", "balance_if_owed"})
        self.assertGreater(len(found), 60)
        self.assertEqual([at for at, x in found if x["short"] != status.short_words(x["text"])], [])
        for at, x in found:         # each one is looked at, for a wrong figure and for a missing one
            was = x["short"]
            x["short"] = was + "1"
            self.assertEqual(len([f for f in status.faults(good) if "short is not the short form" in f]), 1, at)
            del x["short"]
            self.assertIn("short: in some amounts of the file and not in others", status.faults(good), at)
            x["short"] = was
        for _, x in found:
            del x["short"]
        self.assertEqual(status.faults(good), [])       # a file from before the field

    def test_the_line_of_a_card_in_the_contract(self):
        good = status.build(custody(unread("doge")), traffic(), [], AT)
        cards = {c["key"]: (c["verdict"], c["card_line"]) for c in good["chains"]}
        self.assertEqual((status.faults(good), cards["doge"]), ([], ("not_read", "Not read. This chain could not be checked.")))
        self.assertEqual(cards["cardano"], ("short", "Short 5,595.4 ADA. Cause not established."))
        self.assertTrue(all((line == "") == (verdict in status.BALANCED) for verdict, line in cards.values()), cards)
        self.assertIn("covered", {verdict for verdict, _ in cards.values()})
        old = copy.deepcopy(good)
        for c in old["chains"]:
            del c["card_line"]
        self.assertEqual(status.faults(old), [])
        old["chains"][0]["card_line"] = ""
        self.assertIn("card_line: in some chains of the file and not in others", status.faults(old))
        said = "ADA is short by 9.0000. ERG is short 1,009.0 if event 5 is owed. ETH is short by less than 0.0001."
        fine = lambda c, line, verdict, whole=said, name="ADA", state=R.SHORT: status.card_fault({"card_line": line, "verdict": verdict, "verdict_line": whole, "assets_short": 1, "assets_unresolved": 2,
                                                                                                "assets": [{"name": name, "status": state}, {"name": "ERG", "status": R.COVERED}]})
        size, off, words = "not one line of at most 66 characters", "does not say what its verdict says", "words on a balanced chain"
        figure = "a figure that verdict_line does not have"
        full = "Short 9.0000 ADA. " + "x" * 48
        for line, want in ((None, size), (5, size), ([], size), (" ", size), (full, None), (full + "x", size), ("Short 9.0000 ADA.\nMore.", size), ("Short 9.0000 ADA.\u2028", size), ("Short 9.0000 ADA.\n", size),
                           ("", off), ("Balanced.", off), ("Tx fees: 9.0 ADA.", off), ("Short 9.0000 ERG.", off), ("Short 9.0000 ADA if event 5 is owed.", off), ("Not read: ADA.", off),
                           # a coin of the chain that is balanced, with a figure that is there
                           ("Short 1,009.0 ERG. Cause not established.", off),
                           # the figure and the count are those of the same file
                           ("Short 0.0001 ADA. All is well.", figure), ("Short 1.0000 ADA by the baseline. Today balanced.", figure), ("Short 9.0 ADA.", figure), ("Short 009.0 ADA.", figure),
                           ("Short less than 0.0001 ADA.", None), ("Short: 9 assets. See the page.", off), ("Short: 1 asset. See the page.", None), ("Short: 1 assets. See the page.", off), ("Short: 1 asset. 3 more. See the page.", None)):
            self.assertEqual(fine(None, line, "short"), want, line)
        for line, want in (("Balanced today. Short 9.0000 ADA if event 5 is owed.", None), ("Short less than 0.0001 ADA if 4 deposits are owed.", None), ("", off), ("Balanced today.", off), ("Short 9.0000 ADA. Cause not established.", off),
                           ("Short 1.0000 ADA if event 5 is owed.", figure), ("Short if deposits are owed: 2 assets. See the page.", None), ("Short if deposits are owed: 1 asset. See the page.", off)):
            self.assertEqual(fine(None, line, "unresolved", state=R.UNRESOLVED), want, line)
        for line, want in (("Not read: ADA.", None), ("Not read. This chain could not be checked.", None), ("", off), ("Balanced.", off), ("Not read. All balanced.", off), ("Not read. This chain could not be checked. Or so.", off)):
            self.assertEqual(fine(None, line, "not_read", state=R.NOT_READ), want, line)
        for verdict in status.BALANCED:
            for line, whole, want in (("", "x", None), ("Balanced.", "x", words), ("Not checked: 1 asset. See the page.", "x", words),
                                      ("", f"ADA is lower. That {status.NOT_CHECKED}", "does not say what was not checked"), ("Not checked: 5.0000 ADA lower, may be a payout.", f"The ADA balance is 5.0000 lower. That {status.NOT_CHECKED}", None),
                                      ("Not checked: 1 asset. See the page.", f"That {status.NOT_CHECKED}", None), ("Not checked: 6.0000 ADA lower, may be a payout.", f"The ADA balance is 5.0000 lower. That {status.NOT_CHECKED}", figure)):
                self.assertEqual(fine(None, line, verdict, whole, state=R.COVERED), want, (verdict, line))
        for i, line in ((1, ""), (6, ""), (1, None), (next(i for i, c in enumerate(good["chains"]) if c["verdict"] == "covered"), "Balanced.")):
            d = copy.deepcopy(good)
            d["chains"][i]["card_line"] = line
            self.assertEqual([f.split(":")[0] for f in status.faults(d)], [d["chains"][i]["key"] + ".card_line"])

    def test_a_file_with_an_odd_name_or_a_card_of_another_figure(self):
        def renamed(name):
            c = custody()
            next(a for a in c["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")["asset"] = name
            return status.build(c, None, [], AT)
        for name, says in (("Foo ", "Foo"), ("", "a coin"), (" \n", "a coin"), ("  Foo   Bar", "Foo Bar"), ("9.", "9."), ("A.*(", "A.*(")):
            d = renamed(name)
            self.assertEqual((d["chains"][1]["card_line"], status.faults(d)), (f"Short 5,595.4 {says}. Cause not established.", []), repr(name))
        d = renamed("ADA")
        for line in ("Short 0.0001 ADA. All is well.", "Short 1.0000 ADA by the baseline. Today balanced.", "Short: 9 assets. See the page.", "Short 595.4 ADA.",
                     "Short 5,595.4 ADA if event 5 is owed."):
            d["chains"][1]["card_line"] = line
            self.assertEqual([f.split(":")[0] for f in status.faults(d)], ["cardano.card_line"], line)

    def test_two_amounts_that_one_sentence_compares(self):
        for a, b, want in (
                ("100.04", "100.00", ("100.04", "100.00")), ("0.0001", "0.00008", ("0.0001", "0.00008")), ("0.00500000", "0.00499600", ("0.0050", "0.004996")),
                ("5.0000", "1.1", ("5.0000", "1.1000")), ("5", "5.000", ("5.0000", "5.0000")), ("-100.04", "100.00", ("100.04", "100.00")), ("-7.5", "7.5", ("7.5000", "7.5000")),
                ("0.00004", "0.000001", ("0.00004", "0.000001")), ("0.0000400", "0.0000300", ("0.00004", "0.00003")), ("0", "0.00000001", ("0.0", "less than 0.0001")),
                ("1,234.56", "1,234.6", ("1,234.56", "1,234.60")), ("1000.0400001", "1000.04", ("1,000.0400001", "1,000.0400")), ("9.99996", "10.01", ("10.00", "10.01")),
                ("0.000000000000000002", "0.000000000000000001", ("0.000000000000000002", "0.000000000000000001"))):
            with self.subTest((a, b)):
                self.assertEqual(status.short_pair({"text": a}, {"text": b}), want)
                self.assertEqual(status.short_pair({"text": b}, {"text": a}), want[::-1])

    def test_the_price_of_a_coin_is_short(self):
        for usd, want in (("0.1548753332995216", "$0.1549"), ("0.123629", "$0.1236"), ("95669.7054", "$95,669.71"), ("10", "$10.00"), ("9.99994", "$9.9999"), ("9.99995", "$10.00"), ("1.14", "$1.1400"), ("125.155", "$125.16"),
                          ("10.004999", "$10.00"), ("0.00005", "$0.0001"), ("0.0000499999", "less than $0.0001"), ("0.000000004700237067681696", "less than $0.0001"), ("0", "$0.0000"), ("1234567890123456789012345678901.005", "$1,234,567,890,123,456,789,012,345,678,901.01"),
                          (R.Decimal("0.12345"), "$0.1235"), (0.12345, "$0.1235")):
            self.assertEqual(status.short_price(usd), want, usd)
        good = status.build(custody(), None, [], AT)
        have = [a for c in good["chains"] for a in c["assets"] if a["price"]]
        self.assertEqual((len(have), have[0]["price"]), (3, {"usd": "0.5", "text": "$0.5", "price_time": have[0]["price"]["price_time"], "short": "$0.5000"}))
        key = have[0]["key"]
        for change, want in ((lambda p: p.update(short="$0.5"), f"{key}.price: short is not the short form of usd"), (lambda p: p.update(usd="x"), f"{key}.price: short is not the short form of usd"),
                             (lambda p: p.update(usd="NaN"), f"{key}.price: short is not the short form of usd"), (lambda p: p.pop("short"), "price: short in some prices of the file and not in others")):
            d = copy.deepcopy(good)
            change(next(a for c in d["chains"] for a in c["assets"] if a["price"])["price"])
            self.assertEqual(status.price_faults(d), [want])
            self.assertIn(want, status.faults(d))
        for a in have:
            del a["price"]["short"]
        self.assertEqual(status.faults(good), [])       # a file from before the field, with the amounts already short

    def test_the_verdict_line_after_a_rise_that_is_not_explained(self):
        """The status and its figure come from the baseline while the rise stands, so the line says where the balance is today."""
        amount = lambda text: {"text": text}

        def line(state, was, now, rise, cause):
            c = R.rollup_chain({"BTC": state}, None, [])
            return status.verdict_line(c | {"read_error": None, "native_assets": [
                {"asset": "BTC", "status": state, "balance": amount(now), "unexplained_rise": rise and amount(rise),
                 "baseline": {"balance": amount(was), "cause_established": cause}, **NONE_HELD}]})
        for got, want in (
                # Bitcoin as it was on 2026-12-27
                (line(R.SHORT, "-0.00212608", "0.00895612", "0.01108220", "partly"),
                 "BTC is short by 0.0021. The cause is partly established. That is the figure of the baseline. "
                 "Today BTC is 0.0090 above what is owed, after a rise that is not explained."),
                (line(R.SHORT, "-0.00212608", "-0.00100000", "0.00112608", False),
                 "BTC is short by 0.0021. The cause is not established. That is the figure of the baseline. "
                 "Today BTC is 0.0010 below what is owed, after a rise that is not explained."),
                (line(R.SHORT_EXPLAINED, "-0.00212608", "0.00895612", "0.01108220", True),
                 "BTC is balanced once tx fees of 0.0021 are counted. That is the figure of the baseline. "
                 "Today BTC is 0.0090 above what is owed, after a rise that is not explained."),
                # exactly what is owed today: no "above", and no long zero
                (line(R.SHORT, "-0.00212608", "0.00000000", "0.00212608", "partly"),
                 "BTC is short by 0.0021. The cause is partly established. That is the figure of the baseline. "
                 "Today BTC is balanced, after a rise that is not explained."),
                (line(R.SHORT, "-0.00212608", "-0.00212608", None, "partly"), "BTC is short by 0.0021. The cause is partly established.")):
            self.assertEqual(got, want)

    # what ERG had on 2026-12-27: (event, in_custody)
    ERG_HELD = ((5968, True), (5565, True))

    def erg_coin(self, events=ERG_HELD, raw=20_002_000_000, state=R.SHORT_EXPLAINED, **change):
        """An ERG with these deposits, 93.171029582 below zero, dust 10."""
        c = custody()["chains"]["ergo"]
        a = next(a for a in c["native_assets"] if a["asset"] == "RSN")  # the fixture has no ERG
        a.update(asset="ERG", key="ergo:ERG", status=state, balance=R.amount(-93_171_029_582, 9), dust=R.amount(10, 9), unexplained_rise=None, fall_not_checked=None, unresolved=None)
        a["baseline"].update(cause_established=True, reason="why")
        a["taken_in_not_paid_out"] = {"amount": R.amount(raw, 9), "balance_if_owed": R.amount(-93_171_029_582 - raw, 9),
                                      "events": [{"id": i, "in_custody": there} for i, there in events]}
        a.update(change)
        return a

    def erg(self, events=ERG_HELD, raw=20_002_000_000, state=R.SHORT_EXPLAINED, **change):
        """(field balance_if_owed of the page, line of the chain) of that ERG, alone on its chain."""
        a = self.erg_coin(events, raw, state, **change)
        alone = R.rollup_chain({"ERG": state}) | {"read_error": None, "native_assets": [a]}
        return status.asset(a)["balance_if_owed"], status.verdict_line(alone)

    def test_a_coin_balanced_once_fees_are_counted_says_what_it_is_short_if_deposits_are_owed(self):
        fees, owed = "ERG is balanced once tx fees of 93.2 are counted.", "ERG is 113.2 below what is owed: 20.0 beyond the tx fees."
        self.assertEqual(self.erg(), ({"text": "-113.173029582", "short": "-113.2"}, f"{fees} If events 5565, 5968 are owed, {owed}"))
        for events in (((5565, True),), ((5565, None),), ((5968, False), (5565, True))):  # one, not reviewed, and beside one that never arrived
            self.assertEqual(self.erg(events), ({"text": "-113.173029582", "short": "-113.2"}, f"{fees} If event 5565 is owed, {owed}"), events)
        self.assertEqual(self.erg(((10000, True), (9999, True)))[1], f"{fees} If events 9999, 10000 are owed, {owed}")

    def test_the_deposits_beyond_the_tx_fees_are_said_only_when_the_figures_add_up(self):
        def line(fees, part, dec=9):
            return self.erg(((5, True),), balance=R.amount(-fees, dec), dust=R.amount(0, dec), taken_in_not_paid_out={
                "amount": R.amount(part, dec), "balance_if_owed": R.amount(-fees - part, dec), "events": [{"id": 5, "in_custody": True}]})[1]
        for args, want in (
                ((93_240_000_000, 20_040_000_000), "tx fees of 93.2 are counted. If event 5 is owed, ERG is 113.3 below what is owed."),
                ((93_171_029_582, 20_002_000_000), "tx fees of 93.2 are counted. If event 5 is owed, ERG is 113.2 below what is owed: 20.0 beyond the tx fees."),
                ((5_000_000_000, 1_234_500_000), "tx fees of 5.0000 are counted. If event 5 is owed, ERG is 6.2345 below what is owed: 1.2345 beyond the tx fees."),
                # the total and the deposits differ by the fees and would read alike
                ((40_000, 100_000_000_000), "tx fees of less than 0.0001 are counted. If event 5 is owed, ERG is 100.00004 below what is owed: 100.0000 beyond the tx fees."),
                ((30_000, 50_000), "tx fees of less than 0.0001 are counted. If event 5 is owed, ERG is 0.00008 below what is owed: 0.00005 beyond the tx fees."),
                ((20_000, 20_000), "tx fees of less than 0.0001 are counted. If event 5 is owed, ERG is 0.00004 below what is owed: 0.00002 beyond the tx fees.")):
            self.assertEqual(line(*args), f"ERG is balanced once {want}", args)

    def test_after_an_unexplained_rise_only_a_total_below_zero_is_said(self):
        """The baseline is -0.02, deposit 9 of 0.05 is counted by it, and the balance rose."""
        def risen(now, events=((9, True),)):
            return self.erg(events, balance=R.amount(now, 8), dust=R.amount(1_000, 8), unexplained_rise=R.amount(now + 2_000_000, 8),
                            baseline={"balance": R.amount(-2_000_000, 8), "cause_established": True, "reason": "why", "evidence": None},
                            taken_in_not_paid_out={"amount": R.amount(5_000_000, 8), "balance_if_owed": R.amount(now - 5_000_000, 8),
                                                   "events": [{"id": i, "in_custody": there} for i, there in events]})
        start = "ERG is balanced once tx fees of 0.0200 are counted. That is the figure of the baseline. Today ERG is "
        rise = ", after a rise that is not explained."
        for now, today, field, more in (
                (3_000_000, "0.0300 above what is owed", ("-0.02000000", "-0.0200"), " If event 9 is owed, ERG is 0.0200 below what is owed."),
                (0, "balanced", ("-0.05000000", "-0.0500"), " If event 9 is owed, ERG is 0.0500 below what is owed."),
                (4_999_999, "0.0500 above what is owed", ("-0.00000001", "-<0.0001"), " If event 9 is owed, ERG is less than 0.0001 below what is owed."),
                # the balance covers the deposit too: nothing to say, and the sheet keeps its figure
                (5_000_000, "0.0500 above what is owed", ("0.00000000", "0.0"), ""), (6_000_000, "0.0600 above what is owed", ("0.01000000", "0.0100"), "")):
            self.assertEqual(risen(now), (dict(zip(("text", "short"), field)), start + today + rise + more), now)
        self.assertEqual(risen(3_000_000, ((10, None), (9, True), (8, False)))[1],
                         f"{start}0.0300 above what is owed{rise} If events 9, 10 are owed, ERG is 0.0200 below what is owed.")

    def test_deposits_within_dust_or_of_another_status_add_nothing(self):
        fees = "ERG is balanced once tx fees of 93.2 are counted."
        self.assertEqual([self.erg(raw=raw) for raw in (0, 10)], [(None, fees)] * 2)
        self.assertEqual(self.erg(raw=11), ({"text": "-93.171029593", "short": "-93.2"}, f"{fees} If events 5565, 5968 are owed, ERG is 93.2 below what is owed: less than 0.0001 beyond the tx fees."))
        self.assertEqual(self.erg(state=R.SHORT), (None, "ERG is short by 93.2. The cause on file may not explain all of it."))
        for state in (R.COVERED, R.IN_FLIGHT, R.NOTHING):
            field, line = self.erg(state=state)
            self.assertIsNone(field, state)
            self.assertNotIn("owed", line, state)
        # the unresolved status has its own block and its own sentence
        own = {"text": "short 7 if event 5565 is owed", "balance_if_owed": R.amount(-7, 0), "event_ids": [5565]}
        self.assertEqual(self.erg(state=R.UNRESOLVED, unresolved=own),
                         ({"text": "-7", "short": "-7.0000"}, "ERG is balanced on today's figures. ERG is short 7.0000 if event 5565 is owed."))

    def test_a_file_with_the_balance_if_owed_of_an_explained_coin_fits_the_contract(self):
        """From the reserve check itself: a deposit that the baseline counts."""
        c = custody()
        coin = lambda doc: next(a for a in doc["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")
        balance = coin(c)["balance"]["raw"]
        ada = next(t["cardano"]["tokenId"] for t in SNAPSHOT["tokens"] if t.get("cardano", {}).get("name") == "ADA")
        event = {"id": 50, "eventId": "50" * 32, "fromChain": "cardano", "toChain": "ergo", "amount": "50000000", "bridgeFee": "1000000", "networkFee": "500000",
                 "sourceTxId": "s", "paymentTxId": None, "spendTxId": None, "triggerTxId": "t", "timestamp": R.seconds("2026-12-24T17:00:00Z"),
                 "status": {"status": "Seized", "reason": "x"}, "toAddress": "x", "lockToken": {"id": ada, "chain": "cardano", "significantDecimal": 6}}
        base = EMPTY | {"assets": {"cardano:ADA": {"balance": balance, "decimals": 6, "reason": "fees", "accepted": "2026-12-24T18:00:00Z", "held_counted": [50],
                                                   "cause_established": True, "evidence": "file"}},
                        "reviewed_unpaid_events": {"50": {"in_custody": True, "finding": "f", "reviewed": "2026-12-24"}}}
        doc = custody(lambda s: s.update(events=[event]), base)
        built = status.build(doc, None, [], AT)
        page = next(x for x in built["chains"] if x["key"] == "cardano")
        mine = next(a for a in page["assets"] if a["name"] == "ADA")
        self.assertEqual((mine["status"], mine["balance_if_owed"]), (R.SHORT_EXPLAINED, {"text": "-5,645.436622", "short": "-5,645.4"}))
        self.assertIn(" are counted. If event 50 is owed, ADA is 5,645.4 below what is owed: 50.0 beyond the tx fees.", page["verdict_line"])
        self.assertEqual([a["key"] for x in built["chains"] for a in x["assets"] if a["balance_if_owed"]], ["cardano:ADA"])
        self.assertEqual([(a["key"], a["owed_events"]) for x in built["chains"] for a in x["assets"] if a["owed_events"] is not None], [("cardano:ADA", [50])])
        self.assertEqual(status.faults(built), [])

    def test_the_deposits_behind_a_balance_if_owed_are_those_of_the_sentence(self):
        def both(*args, **change):
            """(field owed_events, the numbers in the sentence)"""
            a = self.erg_coin(*args, **change)
            line = status.verdict_line(R.rollup_chain({"ERG": a["status"]}) | {"read_error": None, "native_assets": [a]})
            said = re.search(r"[Ii]f events? ([\d, ]+) (?:is|are) owed", line)
            return status.asset(a)["owed_events"], said and [int(i) for i in said[1].split(", ")]
        self.assertEqual(both(), ([5565, 5968],) * 2)
        self.assertEqual(both(((10000, True), (9999, None), (7, False))), ([9999, 10000],) * 2)
        own = {"text": "short 7 if events 5565, 5968 are owed", "balance_if_owed": R.amount(-7, 0), "event_ids": [5968, 5565]}
        self.assertEqual(both(state=R.UNRESOLVED, unresolved=own), ([5565, 5968],) * 2)
        for none in (both(raw=10), both(state=R.SHORT), both(state=R.COVERED)):
            self.assertEqual(none, (None, None))
        # after a rise that covers the deposit too the sentence goes, the figure stays, and so do its deposits
        self.assertEqual(both(((9, True),), balance=R.amount(6_000_000, 8), unexplained_rise=R.amount(8_000_000, 8), baseline={
            "balance": R.amount(-2_000_000, 8), "cause_established": True, "reason": "why", "evidence": None}, taken_in_not_paid_out={
            "amount": R.amount(5_000_000, 8), "balance_if_owed": R.amount(1_000_000, 8), "events": [{"id": 9, "in_custody": True}]}), ([9], None))

    def test_the_deposits_of_an_unresolved_coin_from_the_reserve_check_itself(self):
        """RSN is above zero in the fixture. Two deposits, which nobody reviewed, take it below; a third never arrived."""
        rsn = next(t["ergo"]["tokenId"] for t in SNAPSHOT["tokens"] if t.get("ergo", {}).get("name") == "RSN")
        event = lambda i: {"id": i, "eventId": f"{i:02d}" * 32, "fromChain": "ergo", "toChain": "cardano", "amount": "20000000", "bridgeFee": "1000", "networkFee": "500",
                           "sourceTxId": "s", "paymentTxId": None, "spendTxId": None, "triggerTxId": "t", "timestamp": R.seconds("2026-12-24T17:00:00Z"),
                           "status": {"status": "Seized", "reason": "x"}, "toAddress": "x", "lockToken": {"id": rsn, "chain": "ergo", "significantDecimal": 3}}
        base = EMPTY | {"reviewed_unpaid_events": {"52": {"in_custody": False, "finding": "f", "reviewed": "2026-12-24"}}}
        doc = custody(lambda s: s.update(events=[event(52), event(51), event(50)]), base)
        built = status.build(doc, None, [], AT)
        page = built["chains"][0]
        mine = next(a for a in page["assets"] if a["name"] == "RSN")
        self.assertEqual((mine["status"], mine["owed_events"], status.faults(built)), (R.UNRESOLVED, [50, 51], []))
        said = re.search(r"RSN is short [\d,.]+ if events ([\d, ]+) are owed", page["verdict_line"])[1]
        self.assertEqual(sorted(map(int, said.split(", "))), [50, 51])

    def test_the_deposits_in_the_contract(self):
        good = status.build(custody(), None, [], AT)
        coin = lambda d: d["chains"][1]["assets"][0]
        coin(good).update(balance_if_owed={"text": "-7", "short": "-7.0000"}, owed_events=[5, 6])
        self.assertEqual(status.faults(good), [])
        old = copy.deepcopy(good)
        for c in old["chains"]:
            for a in c["assets"]:
                del a["owed_events"]
        self.assertEqual(status.faults(old), [])
        coin(old)["owed_events"] = [5]
        self.assertEqual(status.faults(old), ["owed_events: in some assets of the file and not in others"])
        for figure, wrong in (*(({"text": "-7", "short": "-7.0000"}, x) for x in (None, [], "5", 5, ["5"], [5, None], [5.0], [True], {"5": 5})), (None, [5]), (None, [])):
            d = copy.deepcopy(good)
            coin(d).update(balance_if_owed=figure, owed_events=wrong)
            self.assertEqual(status.faults(d), [f"{coin(d)['key']}.owed_events: not the numbers of the deposits behind balance_if_owed"], (figure, wrong))


def priced(c, **usd):
    """The document with these prices by asset name, and no other asset priced."""
    for chain in c["chains"].values():
        for a in chain["native_assets"]:
            if a["status"] != R.NOT_READ:
                a["price"] = {"usd": usd.get(a["asset"]), "text": "1", "price_time": "2026-12-24T18:00:00Z"}
    return c


def wrapped(c, key, **on):
    """The document with these amounts (raw units) of one asset on the chains named, and none elsewhere."""
    a = next(a for chain in c["chains"].values() for a in chain["native_assets"] if a["key"] == key)
    a["circulating"]["by_chain"] = {chain: {"raw": raw, "decimals": 2, "text": "1"} for chain, raw in on.items()}
    a["circulating"]["ours"] = {"raw": sum(on.values()), "decimals": 2, "text": "1"}
    return c


def bare(change=None):
    """The document with nothing issued and no price, to put known figures into. Ergo gets two more assets, copies of RSN."""
    c = priced(custody(change))
    ergo = c["chains"]["ergo"]
    for name in ("ERG", "SigUSD"):
        ergo["native_assets"].append(copy.deepcopy(ergo["native_assets"][0]) | {"asset": name, "key": f"ergo:{name}", "token_id": name})
        for x in (ergo, c["bridge"]):
            x["assets_total"] += 1
            x["assets_covered"] += 1
    for chain in c["chains"].values():
        for a in chain["native_assets"]:
            if a["status"] != R.NOT_READ:
                wrapped(c, a["key"])
    return c


def known():
    """ERG: 300.00 on Cardano and 100.00 on Binance at $2. RSN: 50.00 on Cardano at $0.5. ADA: 25.00 on Ergo at $1. DOGE: no price."""
    c = priced(bare(), ERG="2", RSN="0.5", ADA="1")
    wrapped(c, "ergo:ERG", cardano=30000, binance=10000)
    wrapped(c, "ergo:RSN", cardano=5000, ethereum=0)
    wrapped(c, "cardano:ADA", ergo=2500)
    return wrapped(c, "doge:DOGE", ergo=700)


def dollars(usd, text=None, complete=True, unpriced=0):
    return {"usd": usd, "text": text or f"${usd}", "complete": complete, "assets_unpriced": unpriced}


def part(chain, usd, percent, **more):
    """more: `complete`, which only the entries of the bridge have."""
    return {"chain": chain, "value": {"usd": usd, "text": f"${usd}"}, "percent": percent} | more


class Sitting(unittest.TestCase):
    """Where the wrapped coins are, in dollars."""
    def build(self, c):
        doc = status.build(c, None, [], AT)
        self.assertEqual(status.faults(doc), [])
        return doc["bridge"]["sitting"], {c["key"]: c["sitting"] for c in doc["chains"]}

    def test_each_chain_is_split_by_where_its_coins_are(self):
        _, chains = self.build(known())
        self.assertEqual(chains["ergo"], {"value": dollars("825.00"), "by_chain": [part("cardano", "625.00", "75.76"), part("binance", "200.00", "24.24")]})
        self.assertEqual(chains["cardano"], {"value": dollars("25.00"), "by_chain": [part("ergo", "25.00", "100.00")]})

    def test_the_bridge_adds_the_chains_up_and_lists_every_one(self):
        whole, _ = self.build(known())
        self.assertEqual(whole["value"], dollars("850.00", complete=False, unpriced=1))
        there = {"ergo": ("25.00", "2.94"), "cardano": ("625.00", "73.53"), "binance": ("200.00", "23.53")}
        # wrapped DOGE is on Ergo and has no price, so only the figure of Ergo is not the whole
        self.assertEqual(whole["by_chain"], [part(k, *there.get(k, ("0.00", "0.00")), complete=k != "ergo") for k in status.CHAINS])

    def test_a_figure_of_the_bridge_says_whether_it_is_the_whole(self):
        complete = lambda c: {x["chain"] for x in self.build(c)[0]["by_chain"] if x["complete"]}
        every = set(status.CHAINS)
        self.assertEqual(complete(bare()), every)
        # no price at all: only the chains with wrapped coins on them are not known
        self.assertEqual(complete(priced(known())), every - {"ergo", "cardano", "binance"})
        # one asset that was not read could be on any chain
        self.assertEqual(complete(custody(unread("doge"))), set())
        # a chain that was not read, and no asset of the list needs it
        c = bare()
        c["chains"]["handshake"]["read_error"] = "down"
        self.assertEqual(complete(c), every - {"handshake"})

    def test_an_asset_without_a_price_is_left_out_and_counted(self):
        c = wrapped(known(), "ergo:SigUSD", cardano=999)
        _, chains = self.build(c)
        self.assertEqual(chains["ergo"]["value"], dollars("825.00", complete=False, unpriced=1))
        # nothing of it has a price: an amount of zero that says it is not the whole
        self.assertEqual(chains["doge"], {"value": dollars("0.00", complete=False, unpriced=1), "by_chain": []})

    def test_a_chain_with_nothing_issued(self):
        _, chains = self.build(known())
        self.assertEqual(chains["firo"], {"value": dollars("0.00"), "by_chain": []})        # FIRO is in the list, none of it is wrapped
        self.assertEqual(chains["handshake"], {"value": dollars("0.00"), "by_chain": []})   # no asset of this chain is in the fixture
        whole, _ = self.build(bare())
        self.assertEqual((whole["value"], {x["percent"] for x in whole["by_chain"]}, len(whole["by_chain"])), (dollars("0.00"), {"0.00"}, 9))

    def test_a_chain_that_was_not_read_is_null(self):
        whole, chains = self.build(custody(unread("doge")))
        self.assertIsNone(chains["doge"])
        self.assertFalse(whole["value"]["complete"])
        # nothing without a price is left, so the chain that was not read is all that is missing
        c = bare(unread("firo"))
        whole, chains = self.build(c)
        self.assertIsNone(chains["firo"])
        self.assertEqual(whole["value"], dollars("0.00", complete=False))
        self.assertEqual(chains["bitcoin"]["value"], dollars("0.00"))
        assets, _ = R.load_assets(SNAPSHOT["tokens"])
        whole, chains = self.build(json.loads(json.dumps(R.failure_doc(assets, "down", "2026-12-24T18:40:00Z", None))))
        self.assertEqual((whole, set(chains.values())), (None, {None}))

    def test_a_chain_read_in_part_is_not_complete(self):
        c = known()
        a = next(a for a in c["chains"]["ergo"]["native_assets"] if a["asset"] == "RSN")
        a["status"] = R.NOT_READ
        found = status.sitting([status.wrapped_worth(c["chains"]["ergo"])])
        self.assertEqual(found["value"], dollars("800.00", complete=False))

    def test_the_sum_is_exact_and_rounded_once(self):
        c = wrapped(priced(bare(), ERG="0.4"), "ergo:ERG", cardano=1, ethereum=1, binance=1)
        _, chains = self.build(c)
        tiny = lambda k: {"chain": k, "value": {"usd": "0.00", "text": "less than $0.01"}, "percent": "33.33"}
        self.assertEqual(chains["ergo"], {"value": dollars("0.01"), "by_chain": [tiny("cardano"), tiny("ethereum"), tiny("binance")]})

    def test_a_file_from_before_the_fields_is_valid(self):
        doc = status.build(known(), traffic(), [ALARM], AT)
        for x in (doc["bridge"], *doc["chains"]):
            del x["sitting"]
        self.assertEqual(status.faults(doc), [])
        doc["bridge"]["sitting"] = None
        self.assertEqual(status.faults(doc), ["sitting: in some blocks of the file and not in others"])

    def test_every_rule_finds_its_fault(self):
        good = status.build(known(), traffic(), [], AT)
        ergo, bridge = lambda d: d["chains"][0]["sitting"], lambda d: d["bridge"]["sitting"]
        fields, money, chain, adds, share, over = (
            "not the fields of the contract", "not a dollar amount", "a chain that is not in the file, or is there twice or out of order",
            "the chains do not add up to the value", "a percent that does not fit its figures", "not the sum over the chains")

        def both(d):    # the chain stays sound, so only the comparison with the bridge can see it
            ergo(d)["by_chain"][0]["chain"] = "bitcoin"

        def five_dollars(d):
            for x in (bridge(d)["value"], bridge(d)["by_chain"][0]["value"]):
                x.update(usd=f"{status.Decimal(x['usd']) + 5}", text=f"${status.Decimal(x['usd']) + 5}")

        def nothing_left_out(d):    # wrapped DOGE has no price, and no block says so
            for s in (d["chains"][6]["sitting"], bridge(d)):
                s["value"].update(complete=True, assets_unpriced=0)

        def one_too_many(d):    # not complete, as before, and the count is wrong in both blocks
            for s in (d["chains"][6]["sitting"], bridge(d)):
                s["value"].update(assets_unpriced=2)

        def one_not_read(d):
            d["chains"][0]["assets"][2].update(status=R.NOT_READ, circulating=None, price=None)

        def another_chain(d):
            d["chains"][0]["assets"][0]["circulating"]["by_chain"][0]["chain"] = "firo"
        left_out, there, on_chain = ("what is left out does not fit the assets", "not the chains that its assets with a price are on",
                                     "bridge.sitting: complete does not fit the assets on a chain")
        cases = [
            (nothing_left_out, f"doge.sitting: {left_out}"),
            (one_too_many, f"doge.sitting: {left_out}"),
            (one_not_read, f"ergo.sitting: {left_out}"),
            (lambda d: ergo(d)["value"].update(complete=False), f"ergo.sitting: {left_out}"),
            (another_chain, f"ergo.sitting: {there}"),
            (lambda d: d["chains"][6]["assets"][0].update(price={"usd": "1", "text": "$1", "price_time": "x"}), f"doge.sitting: {there}"),
            (lambda d: bridge(d)["by_chain"][0].update(complete=True), on_chain),
            (lambda d: bridge(d)["by_chain"][1].update(complete=False), on_chain),
            (lambda d: bridge(d)["by_chain"][1].update(complete=1), on_chain),
            (one_not_read, on_chain),
            (lambda d: d["chains"][7].update(read_error="down"), on_chain),
            (lambda d: bridge(d)["by_chain"][1].pop("complete"), f"bridge.sitting: {fields}"),
            (lambda d: ergo(d)["by_chain"][0].update(complete=True), f"ergo.sitting: {fields}"),
            (lambda d: ergo(d).update(more=1), f"ergo.sitting: {fields}"),
            (lambda d: ergo(d)["by_chain"][0].pop("percent"), f"ergo.sitting: {fields}"),
            (lambda d: ergo(d)["value"].pop("complete"), f"ergo.sitting: {fields}"),
            (lambda d: ergo(d)["value"].update(usd="825.0"), f"ergo.sitting: {money}"),
            (lambda d: ergo(d)["value"].update(usd="-825.00"), f"ergo.sitting: {money}"),
            (lambda d: ergo(d)["by_chain"][0]["value"].update(text="$1.00"), f"ergo.sitting: {money}"),
            (lambda d: ergo(d)["value"].update(assets_unpriced="0"), f"ergo.sitting: {money}"),
            (lambda d: ergo(d)["value"].update(assets_unpriced=1), "ergo.sitting: complete, and assets are left out"),
            (lambda d: ergo(d)["by_chain"][0].update(chain="birch"), f"ergo.sitting: {chain}"),
            (lambda d: ergo(d)["by_chain"][1].update(chain="cardano"), f"ergo.sitting: {chain}"),
            (lambda d: ergo(d)["by_chain"].reverse(), f"ergo.sitting: {chain}"),
            (lambda d: ergo(d)["value"].update(usd="825.02", text="$825.02"), f"ergo.sitting: {adds}"),
            (lambda d: ergo(d)["by_chain"].pop(), f"ergo.sitting: {adds}"),
            (lambda d: ergo(d)["by_chain"][0].update(percent="75.8"), f"ergo.sitting: {share}"),
            (lambda d: ergo(d)["by_chain"][0].update(percent=75.76), f"ergo.sitting: {share}"),
            (lambda d: ergo(d)["by_chain"][0].update(percent="75.77"), f"ergo.sitting: {share}"),
            (lambda d: ergo(d)["by_chain"][0].update(percent="75.75"), f"ergo.sitting: {share}"),
            (lambda d: ergo(d)["by_chain"].insert(1, part("ethereum", "0.00", "0.00")), "ergo.sitting: a chain with nothing on it"),
            (lambda d: d["chains"][0].update(sitting=None), "ergo.sitting: null and the reading of the assets do not fit"),
            (lambda d: d["bridge"].update(sitting=None), "bridge.sitting: null and the chains do not fit"),
            (lambda d: bridge(d)["by_chain"].pop(), "bridge.sitting: not every chain of the file"),
            (lambda d: bridge(d)["by_chain"][8].update(percent="0.01"), f"bridge.sitting: {share}"),
            (both, f"bridge.sitting: {over}"),
            (five_dollars, f"bridge.sitting: {over}"),
            (lambda d: bridge(d)["value"].update(assets_unpriced=2), "bridge.sitting: what is left out does not fit the chains"),
            (lambda d: bridge(d)["value"].update(complete=True, assets_unpriced=0), "bridge.sitting: what is left out does not fit the chains"),
            (lambda d: d["chains"][2].pop("sitting"), "sitting: in some blocks of the file and not in others")]
        for n, (change, says) in enumerate(cases):
            with self.subTest(n, says=says):
                d = copy.deepcopy(good)
                change(d)
                self.assertIn(says, status.faults(d))


class NotRead(unittest.TestCase):
    def test_a_chain_that_was_not_read(self):
        doc = status.build(custody(unread("doge")), None, [], AT)
        self.assertEqual(status.faults(doc), [])
        c = next(x for x in doc["chains"] if x["key"] == "doge")
        self.assertEqual((c["verdict"], c["custody_value"], c["custody_share"], c["verdict_line"]), ("not_read", None, None, "Not read. This chain could not be checked."))
        self.assertIn("503", c["read_error"])
        a = c["assets"][0]
        self.assertEqual((a["status"], a["custody"], a["circulating"], a["balance"], a["pending"]), ("not read", None, None, None, None))

    def test_a_run_that_failed(self):
        assets, _ = R.load_assets(SNAPSHOT["tokens"])
        doc = status.build(json.loads(json.dumps(R.failure_doc(assets, "down", "2026-12-24T18:40:00Z", None))), traffic(), [], AT)
        self.assertEqual(status.faults(doc), [])
        self.assertEqual((doc["bridge"]["verdict"], doc["bridge"]["chains_not_read"], doc["read_to"], doc["valid_until"]), ("not_read", 9, None, None))
        self.assertEqual({a["status"] for c in doc["chains"] for a in c["assets"]}, {"not read"})
        self.assertIsNone(doc["bridge"]["transfers_completed"])

    def test_old_traffic_is_not_read(self):
        end = R.seconds(SNAPSHOT["snapshot"]["read_to"])
        for behind, there in ((status.VALID_H * 3600, True), (status.VALID_H * 3600 + 1, False)):
            doc = status.build(custody(), traffic(R.stamp(end - behind)), [], AT)
            self.assertEqual(status.faults(doc), [])
            t = doc["chains"][0]["traffic"]
            self.assertEqual((t["deposits"]["count"], doc["bridge"]["transfers_completed"]), (5, 5) if there else (None, None))
            self.assertEqual(t["value_completed"] is not None, there)
            self.assertEqual(doc["chains"][0]["rewards"]["token"], "RSN" if there else None)

    def test_watchers_that_were_not_read_are_never_a_number(self):
        doc = status.build(custody(), traffic(), [], AT)
        nothing = {"count": None, "source": "not read"} | dict.fromkeys(status.WATCHER_NEW) | {"read_error": status.NOT_ASKED}
        self.assertEqual([c["watchers"] for c in doc["chains"]], [nothing] * 9)
        self.assertEqual({k: v for k, v in doc["bridge"]["watchers"].items() if k != "prices"},
                         {"registrations": None, "chains_read": 0, "chains_total": 9, "source": "not read", "rsn": None, "erg": None, "value": None, "value_whole": None, "release_note": None})
        self.assertEqual(status.faults(doc), [])

    def test_watchers_beside_no_reading_of_the_reserves_say_so(self):
        from checks import run
        from tests.test_watchers import document
        nothing = run.nothing_read("x", AT)
        doc = status.build(nothing, None, [], AT, document(latest="7.3.0"))
        self.assertEqual({(c["watchers"]["count"], c["watchers"]["read_error"]) for c in doc["chains"]}, {(None, "Not shown, because this run has no reading of the reserves.")})
        self.assertEqual((doc["bridge"]["watchers"]["registrations"], doc["bridge"]["watchers"]["chains_read"], status.faults(doc)), (None, 0, []))
        self.assertEqual({c["watchers"]["read_error"] for c in status.build(nothing, None, [], AT)["chains"]}, {status.NOT_ASKED})


class Watchers(unittest.TestCase):
    """The part of the file on the watchers. The prices are given here."""

    def built(self, watchers=None, erg="0.3", rsn="0.5"):
        from tests.test_watchers import document
        prices = {"ERG": erg, "RSN": rsn}
        with mock.patch.object(status, "coin_price", lambda _, key: prices[key.split(":")[1]]):
            return status.build(custody(), traffic(), [], AT, watchers or document())

    def test_the_figures_of_a_chain_and_of_the_bridge(self):
        doc = self.built()
        self.assertEqual(status.faults(doc), [])
        w = next(c["watchers"] for c in doc["chains"] if c["key"] == "doge")
        self.assertEqual((w["count"], w["must_agree"], w["reports_allowed"], w["source"]), (3, 3, 6, "Ergo, repo box of the chain, block 100"))
        self.assertEqual({k: w["locked"][k]["text"] for k in status.LOCKED}, {"rsn_collateral": "90,000.000", "erg_collateral": "2,400.000000000", "rsn_for_permits": "18,000.003"})
        self.assertEqual(w["locked"]["value"], {"usd": "54720.00", "text": "$54,720.00", "complete": True, "assets_unpriced": 0})
        self.assertEqual(w["list"][0][1:], ["9000.001", 3, "39000.001", "800", "19740.00"])
        b = doc["bridge"]["watchers"]
        self.assertEqual((b["registrations"], b["chains_read"], b["rsn"]["text"], b["value"]["usd"], b["value_whole"]), (27, 9, "972,000.027", "492480.01", "$492,480"))
        self.assertEqual([status.coin_price(custody(), f"ergo:{x}") for x in ("RSN", "ERG", "NONE")], ["0.5", None, None])     # the prices the reserve check read

    def test_without_a_price(self):
        doc = self.built(erg=None)
        self.assertEqual(status.faults(doc), [])
        w = doc["chains"][0]["watchers"]
        self.assertEqual((w["locked"]["value"]["usd"], w["locked"]["value"]["complete"], w["locked"]["value"]["assets_unpriced"], w["list"][0][5]), ("54000.00", False, 1, None))
        doc = self.built(erg=None, rsn=None)
        self.assertEqual((status.faults(doc), doc["chains"][0]["watchers"]["locked"]["value"], doc["bridge"]["watchers"]["value"], doc["bridge"]["watchers"]["value_whole"]), ([], None, None, None))

    def test_a_chain_that_was_not_read(self):
        from tests.test_watchers import World, document
        w = World()
        w.repo("doge")["regs"]["R5"] = "0e00"
        doc = self.built(document(w.read()))
        self.assertEqual(status.faults(doc), [])
        c = {x["key"]: x["watchers"] for x in doc["chains"]}
        self.assertEqual((c["doge"]["count"], c["doge"]["locked"], c["doge"]["list"], c["doge"]["read_error"]), (None, None, None, "The number of watchers in the repo box cannot be read."))
        self.assertEqual((doc["bridge"]["watchers"]["chains_read"], doc["bridge"]["watchers"]["registrations"]), (8, 24))

    def test_no_figure_of_the_reserves_has_any_of_it(self):
        from tests.test_watchers import World, document

        def rest(doc):
            doc = json.loads(json.dumps(doc))
            del doc["bridge"]["watchers"]
            for c in doc["chains"]:
                del c["watchers"]
            return doc
        self.assertEqual(rest(self.built()), rest(self.built(document(World(9).read()))))

    def test_a_file_from_before_them_fits(self):
        doc = self.built()
        del doc["bridge"]["watchers"]
        for c in doc["chains"]:
            c["watchers"] = {"count": None, "source": "not read"}
        self.assertEqual(status.faults(doc), [])
        doc["chains"][3]["watchers"]["count"] = 5
        self.assertEqual(len(status.faults(doc)), 1)

    def test_each_field_that_is_wrong_is_a_fault(self):
        good = self.built()
        one = lambda d: d["chains"][6]["watchers"]
        both = lambda d: d["bridge"]["watchers"]

        def swap(d):
            one(d)["list"][0], one(d)["list"][1] = one(d)["list"][1], one(d)["list"][0]
        changes = [
            lambda d: one(d).update(count=4), lambda d: one(d).update(count="3"), lambda d: one(d).update(count=None), lambda d: one(d).update(count=True), lambda d: one(d).update(must_agree=-1),
            lambda d: one(d).update(must_agree=None), lambda d: one(d).update(reports_allowed=7), lambda d: one(d).update(source=""), lambda d: one(d).update(read_error="x"),
            lambda d: one(d).update(release_note="x"), lambda d: one(d)["permits"].update(text="18,000.004"), lambda d: one(d)["permits"].update(short="1.0"),
            lambda d: one(d)["locked"].pop("value"), lambda d: one(d)["locked"]["value"].update(usd="1.00"), lambda d: one(d)["locked"].update(value=None),
            lambda d: one(d)["locked"]["erg_collateral"].update(text="1"), lambda d: one(d)["list"].pop(), swap, lambda d: one(d)["list"][0].__setitem__(0, "<b>"),
            lambda d: one(d)["list"][0].__setitem__(1, "9000.0010"), lambda d: one(d)["list"][0].__setitem__(2, 4), lambda d: one(d)["list"][0].__setitem__(5, "1.00"),
            lambda d: one(d)["list"][0].__setitem__(5, None), lambda d: one(d)["list"][0].pop(), lambda d: one(d)["list"][1].__setitem__(0, one(d)["list"][0][0]), lambda d: one(d).pop("list"),
            lambda d: one(d).update(more=1), lambda d: both(d).update(registrations=26), lambda d: both(d).update(chains_read=8), lambda d: both(d).update(chains_total=8),
            lambda d: both(d).update(value_whole="$1"), lambda d: both(d)["rsn"].update(text="1.000"), lambda d: both(d).update(erg=None), lambda d: both(d).update(source=None),
            lambda d: both(d)["prices"].update(RSN="1"), lambda d: both(d)["prices"].update(RSN="one"), lambda d: both(d).pop("value"), lambda d: d["bridge"].pop("watchers")]
        for n, change in enumerate(changes):
            doc = json.loads(json.dumps(good))
            change(doc)
            with self.subTest(n):
                self.assertTrue(status.faults(doc))

    def test_the_count_of_a_chain_is_that_of_its_list(self):
        doc = self.built()
        doc["chains"][6]["watchers"]["count"] += 1
        self.assertEqual(status.faults(doc), ["doge.watchers: the count is not the number of different watchers in the list"])
        doc["bridge"]["watchers"]["registrations"] += 1         # the sum over the chains fits, and the list still does not
        self.assertEqual(status.faults(doc), ["doge.watchers: the count is not the number of different watchers in the list"])

    def test_the_sentence_on_a_release_is_the_same_in_every_place(self):
        from tests.test_watchers import document
        doc = self.built(document(latest="7.3.0"))
        self.assertEqual(status.faults(doc), [])
        for wrong in (None, "x", ""):
            doc["bridge"]["watchers"]["release_note"] = wrong
            self.assertEqual(status.faults(doc), ["watchers: the sentence on the contract release is not one and the same"])
        del doc["bridge"]["watchers"]["release_note"]
        self.assertEqual(status.faults(doc), ["bridge.watchers: not the fields of the contract"])

    def test_the_text_of_the_file(self):
        doc = self.built()
        doc["chains"][0]["name"] = "\x000\x00"            # looks like the mark of a row
        for d in (self.built(), doc):
            self.assertEqual(json.loads(status.lay(d)), json.loads(json.dumps(d)))
        self.assertIn('     ["', status.lay(self.built()))

    def test_237_watchers_add_less_than_30_kilobytes(self):
        from tests.test_watchers import World, document
        many = self.built(document(World(27).read()))
        self.assertEqual((status.faults(many), many["bridge"]["watchers"]["registrations"]), ([], 243))
        size = len(status.lay(many).encode())
        none = json.loads(json.dumps(many))
        del none["bridge"]["watchers"]
        for c in none["chains"]:
            c["watchers"] = {"count": None, "source": "not read"}
        self.assertLess(size - len(status.lay(none).encode()), 30_000)


class Traffic(unittest.TestCase):
    def test_values(self):
        self.assertEqual(status.traffic_value(block(123456), block(44)), {"usd": "1235.00", "text": "$1,235.00", "complete": True, "assets_unpriced": 0})
        part = status.traffic_value(block(100), block(None, 0, OADA=2, MNT=1))
        self.assertEqual((part["usd"], part["complete"], part["assets_unpriced"], part["is_minimum"]), ("1.00", False, 2, True))
        self.assertIsNone(status.traffic_value(block(None, 0, OADA=2), block(None, 0, OADA=2)))
        self.assertIsNone(status.traffic_value(block(0, 0), block(None, 0, OADA=2)))
        self.assertEqual(status.traffic_value(block(0, 0), block(0, 0))["text"], "$0.00")

    def test_rewards(self):
        r = status.rewards_of("ergo", traffic())
        self.assertEqual(r, {"token": "RSN", "watchers": {"text": "7.000 RSN", "short": "7.0000 RSN"}, "guards": {"text": "3.000 RSN", "short": "3.0000 RSN"}, "watchers_percent": "70.000", "guards_percent": "30.000"})
        two = status.rewards_of("ergo", traffic(events_not_read=1, rewards={"RSN": {"events": 1, "watchers": 7000, "guards": 3000}, "eRSN": {"events": 1, "watchers": 1, "guards": 0}}))
        self.assertEqual((two["token"], two["watchers"]["text"]), ("RSN and eRSN", "at least 7.000 RSN + 0.001 eRSN"))
        self.assertIsNone(status.rewards_of("ergo", traffic(events_measured=0))["watchers"])


class Faults(unittest.TestCase):
    def test_a_file_that_contradicts_itself_is_found(self):
        good = status.build(custody(), traffic(), [ALARM], AT)

        def covered(d):
            next(a for c in d["chains"] for a in c["assets"] if a["status"] == "covered")["custody"] = None
        cases = [lambda d: d.pop("read_from"), lambda d: d["bridge"].pop("alarms_count"), lambda d: d["bridge"].update(verdict="covered"),
                 lambda d: d["bridge"].update(chains_covered=9), lambda d: d["bridge"].update(assets_covered=1), lambda d: d["alarms"].clear(),
                 lambda d: d["alarms"][0].update(chain="birch"), lambda d: d["alarms"][0].update(more=1), lambda d: d["alarms"][0].update(plain=""),
                 lambda d: d["alarms"][0].update(event="5"), lambda d: d["alarms"][0].update(route={"from": "ergo", "to": "birch"}), lambda d: d["alarms"][0].update(reviewed={"on": "2026-12-25"}),
                 lambda d: d["alarms"][0]["txs"][0].pop("role"), lambda d: d["alarms"][0]["txs"].append(d["alarms"][0]["txs"][0] | {"txid": "cd" * 32}),
                 lambda d: d["alarms"][0]["txs"].append(d["alarms"][0]["txs"][0] | {"label": "B"}), lambda d: d["chains"][1]["custody_coin"].update(text="1"), lambda d: d["chains"].reverse(),
                 lambda d: d["chains"][0].update(badge="ADA"), lambda d: d["chains"][0]["assets"].pop(), lambda d: d["chains"][1].update(verdict="covered"),
                 lambda d: d["chains"][0]["assets"][0].pop("price"), lambda d: d["chains"][0]["traffic"].update(value_completed={"usd": 1}),
                 lambda d: d.update(valid_until="2026-12-26T18:25:41Z"), lambda d: d.update(generated="today"), lambda d: d["bridge"].update(custody_value={"usd": 0}), covered]
        for n, change in enumerate(cases):
            with self.subTest(n):
                d = copy.deepcopy(good)
                change(d)
                self.assertNotEqual(status.faults(d), [])

    def test_the_chart_of_a_cause_is_a_path_of_this_repository_or_null(self):
        d = status.build(custody(), traffic(), [], AT)
        ada = next(a for a in d["chains"][1]["assets"] if a["name"] == "ADA")
        self.assertIn("chart", ada["cause"])
        for good in (None, "reference/ada-tchart.md", "reference/a-2-tchart.md"):
            ada["cause"]["chart"] = good
            self.assertEqual(status.faults(d), [], good)
        for wrong in (5, 0, False, True, "", ["reference/ada-tchart.md"], {}, "state/ada-tchart.md", "ada-tchart.md", "/reference/ada-tchart.md",
                      "https://example.org/reference/ada-tchart.md", "javascript:reference/ada-tchart.md", "reference/../ada-tchart.md", "../reference/ada-tchart.md",
                      "reference/x/ada-tchart.md", "reference/ada-tchart.md\n", "reference/ada-tchart.md#x", "reference/ADA-tchart.md", "reference/payout-formula.md"):
            with self.subTest(wrong):
                ada["cause"]["chart"] = wrong
                self.assertEqual(status.faults(d), ["cardano:ADA.cause.chart: not a T-chart of this repository"])
        del ada["cause"]["chart"]
        self.assertEqual(status.faults(d), [])

    def test_a_verdict_and_an_empty_coin_that_only_their_own_rule_finds(self):
        d = status.build(custody(), traffic(), [], AT)
        d["chains"][1].update(verdict="covered", card_line="")
        d["bridge"]["chains_covered"] += 1
        d["bridge"]["chains_short"] -= 1
        self.assertEqual(status.faults(d), ["cardano.verdict: not the worst of its assets"])
        d = status.build(custody(), traffic(), [], AT)
        c, a = next((c, a) for c in d["chains"] for a in c["assets"] if a["status"] == "covered")
        a["status"], a["custody"] = R.NOTHING, {"text": "5", "short": "5.0000"}
        for x in (c, d["bridge"]):
            x["assets_covered"] -= 1
            x["assets_nothing_bridged"] += 1
        self.assertEqual(status.faults(d), [f"{a['key']}: nothing bridged, and custody is not zero"])


PAGE = """
const fs = require("fs"), src = fs.readFileSync("dashboard/check.js", "utf8");
const doc = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
const head = src.slice(src.indexOf('"use strict"'), src.indexOf("const results = []"))
  .replace("process.argv[2] || path.join(__dirname", 'path.join("dashboard"').replace("path.join(__dirname", 'path.join("dashboard"')
  .replace(/const NOW = [^;]+;/, "const NOW = Date.parse(process.argv[2]);");
new Function("require", "process", "doc", head + `
(async () => {
  const p = await open({ reply: doc }), out = { top: top(p.html()), word: topWords(p.html()), cards: cardStates(p.html()), landing: text(p.html()), chains: {} };
  let bad = BAD_WORD.test(text(p.html()));
  for (const c of doc.chains) { const h = p.go(c.key); out.chains[c.key] = text(h); bad = bad || BAD_WORD.test(text(h)); }
  if (doc.recent_transfers) { const h = p.go("transfers"); out.transfers = text(h); bad = bad || BAD_WORD.test(out.transfers); }
  out.bad = bad; console.log(JSON.stringify(out));
})();`)(require, process, doc);
"""


def on_page(doc, at):
    """What dashboard/index.html draws from the file, in the stand-in browser of dashboard/check.js. `transfers` is the page of the transfers, where the file has them."""
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        json.dump(doc, f)
        f.flush()
        got = subprocess.run(["node", "-e", PAGE, f.name, at], cwd=ROOT, capture_output=True, text=True, timeout=60)
    if got.returncode or not got.stdout:
        raise AssertionError(got.stderr[-2000:])
    return json.loads(got.stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Page(unittest.TestCase):
    def test_the_page_draws_the_file(self):
        doc = status.build(custody(unread("doge")), traffic(), [ALARM], AT)
        got = on_page(doc, "2026-12-24T18:45:00Z")
        self.assertEqual((got["top"], got["cards"], got["bad"]), (doc["bridge"]["verdict"], [c["verdict"] for c in doc["chains"]], False))
        everything = got["landing"] + "".join(got["chains"].values())
        self.assertNotIn("disagrees", everything)
        self.assertNotIn("SAMPLE", everything)
        self.assertIn("1 open alarm", got["landing"])
        self.assertIn("Watchers registered Not read The watchers were not read in this run.", got["chains"]["ergo"])
        self.assertIn("Watcher registrations: not read.", got["landing"])

    def test_the_page_draws_the_watchers_of_the_file(self):
        from tests.test_watchers import document
        got = on_page(status.build(custody(), traffic(), [], AT, document()), "2026-12-24T18:45:00Z")
        self.assertIn("Watchers registered 3 3 must agree Ergo, repo box of the chain, block 100", got["chains"]["doge"])
        self.assertIn("Locked by watchers RSN collateral 90,000.0 ERG collateral 2,400.0 RSN for permits 18,000.0 In dollars at least $54,000.00 (1 unpriced) at today's prices", got["chains"]["doge"])
        self.assertIn("27 watcher registrations on 9 chains. At least $486,000 locked by watchers.", got["landing"])

    def test_the_list_of_kept_readings_has_the_word_of_the_stamp(self):
        """checks/readings.py works out the word on the bridge's stamp for the list. It is the one the page draws."""
        live = json.loads((ROOT / "dashboard/status.json").read_text())
        seen = set()
        for doc in (live, status.build(custody(), traffic(), [], AT), status.build(custody(unread("doge")), traffic(), [], AT)):
            for verdicts, exact in ((None, False), ("covered", False), ("covered", True), ("in_flight", False), ("not_read", False)):
                doc = copy.deepcopy(doc)
                doc["bridge"]["assets_within_dust"] *= not exact
                if verdicts:
                    doc["bridge"]["verdict"] = verdicts
                    for c in doc["chains"]:
                        c["verdict"] = verdicts
                        c["assets_within_dust"] *= not exact
                        one = {"status": "covered", "within_dust": False, "custody": {"text": "1"}, "balance": {"text": "0"}, "circulating": {"total": {"text": "1"}, "by_chain": []}}
                        c["assets"] = [a | one for a in c["assets"]] or [{"name": "A", "symbol": "A"} | one]     # a chain with no coin is not read, whatever it says
                        c["assets_total"] = len(c["assets"])
                got = on_page(doc, doc["read_to"])["word"]
                self.assertEqual(got[2:], readings.stamp_word(doc).upper())
                seen.add(got[2:])
        self.assertGreaterEqual(len(seen), 4, seen)

    def test_the_page_calls_it_old_in_time(self):
        doc = status.build(custody(), traffic(), [], AT)
        late = R.stamp(R.seconds(doc["valid_until"]) + 1)
        fresh, old = on_page(doc, doc["valid_until"]), on_page(doc, late)
        self.assertNotIn("old", fresh["cards"])
        self.assertEqual((set(old["cards"]), old["top"]), ({"old"}, "old"))         # no card and no stamp has the look of a live one
        self.assertRegex(old["landing"], r"^Last reading \d{4}-\d\d-\d\d \d\d:\d\d UTC, \d+ (hour|minute)s? ago\. There is no newer reading\.")
        self.assertRegex(old["word"], rf"^{re.escape(fresh['word'])} as of \d+ \w+ \d\d:\d\d UTC$")
        assets, _ = R.load_assets(SNAPSHOT["tokens"])
        failed = status.build(json.loads(json.dumps(R.failure_doc(assets, "down", "2026-12-24T18:40:00Z", None))), None, [ALARM], AT)
        self.assertIsNone(failed["read_to"])        # a run that read nothing has no time of a reading: the page says so and draws nothing of the file
        got = on_page(failed, "2026-12-24T18:45:00Z")
        said = "⊘ The last run could not read the chains. Nothing is shown. Independent Bridge Monitor This page tries again every 60 seconds."
        self.assertEqual((got["cards"], {got["landing"], *got["chains"].values()}), ([], {said}))


if __name__ == "__main__":
    unittest.main()
