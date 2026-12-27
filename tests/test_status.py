"""Offline tests of checks/status.py. No network.   python3 -m unittest tests.test_status"""
import copy
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import reserves as R, status  # noqa: E402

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
            self.assertEqual("The ADA balance is 48.500000 lower. That may be a payout in flight and is not checked." in page["verdict_line"], bool(paid))
            self.assertNotIn("a further", page["verdict_line"])
        # short by 7 as well: that is what the card says, and the payout beside it
        doc = custody(change(48_500_000, short - 7_000_000), base)
        self.assertEqual((coin(doc)["status"], coin(doc)["balance"]["raw"]), (R.SHORT, -55_500_000))
        self.assertIn("ADA is short by 7.000000. The cause is not established. ADA: a further 48.500000 may be a payout in flight and is not checked.",
                      status.verdict_line(doc["chains"]["cardano"]))

    def test_cause_and_verdict_line(self):
        c = custody()
        ada = next(a for a in c["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")
        self.assertEqual(ada["status"], "short")
        for known, says in ((None, "not established"), (False, "not established"), ("partly", "partly established")):
            ada["baseline"].update(cause_established=known, reason="why")
            self.assertEqual(status.asset(ada)["cause"], {"established": known or False, "text": "why", "chart": None})
            self.assertIn(f"ADA is short by {ada['balance']['text'][1:]}. The cause is {says}.", status.verdict_line(c["chains"]["cardano"]))
        ada["baseline"].update(cause_established=True)      # fallen below the baseline, or a deposit that it does not count
        line = status.verdict_line(c["chains"]["cardano"])
        self.assertIn(f"ADA is short by {ada['balance']['text'][1:]}. The cause on file may not explain all of it.", line)
        self.assertNotIn("established", line)
        self.assertEqual(status.asset(ada)["cause"]["established"], True)
        self.assertEqual(status.faults(status.build(c, None, [], AT)), [])
        ada.update(status="short, explained")
        self.assertIn(f"ADA is balanced once tx fees of {ada['balance']['text'][1:]} are counted.", status.verdict_line(c["chains"]["cardano"]))
        self.assertNotIn("short", status.verdict_line(c["chains"]["cardano"]).lower())
        ada.update(unexplained_rise={"raw": 1}, balance={"raw": 9, "text": "9"})
        ada["baseline"]["balance"] = {"raw": -4, "text": "-4"}
        self.assertIn("ADA is balanced once tx fees of 4 are counted.", status.verdict_line(c["chains"]["cardano"]))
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
                 "unresolved": amount("short 3 if event 7 is owed"), **NONE_HELD} for name, state, balance in coins]})
        a, b, fees = ("A", R.COVERED, "0"), ("B", R.COVERED, "0"), ("ADA", R.SHORT_EXPLAINED, "-5,605.636622")
        flying, tokens = [(name, R.IN_FLIGHT, "0") for name in "BC"], [(f"T{n:02}", R.COVERED, "0") for n in range(22)]
        for got, want in (
                (line(a), "Balanced."),
                (line(a, small=1), "Balanced. The 1 asset is balanced once tx fees are counted."),
                (line(a, b), "All 2 assets are balanced."),
                (line(a, b, small=1), "All 2 assets are balanced. Balanced once tx fees are counted: 1."),
                (line(a, b, fees, small=2), "ADA is balanced once tx fees of 5,605.636622 are counted. All 3 assets are balanced. "
                                            "Balanced once tx fees are counted: 3."),
                # Cardano, Bitcoin Runes and Doge as they were on 2026-12-27
                (line(*tokens, fees, small=13), "ADA is balanced once tx fees of 5,605.636622 are counted. All 23 assets are balanced. "
                                                "Balanced once tx fees are counted: 14."),
                (line(*tokens[:7], small=7), "All 7 assets are balanced. Balanced once tx fees are counted: 7."),
                (line(("DOGE", R.SHORT_EXPLAINED, "-0.00733140")), "DOGE is balanced once tx fees of 0.00733140 are counted."),
                # coins in flight are within dust, and not in the count of the balanced ones
                (line(*flying, a, small=2), "Balanced, with transfers in flight: B, C. 1 of 3 assets are balanced. Balanced once tx fees are counted: 2."),
                (line(flying[0], ("A", R.SHORT, "-9"), small=1), "A is short by 9. The cause is not established. Balanced, with transfers in flight: B. "
                                                                 "Balanced once tx fees are counted: 1."),
                (line(a, ("C", R.IN_FLIGHT, "0"), ("D", R.NOTHING, "0")), "Balanced, with transfers in flight: C. 1 of 3 assets are balanced. Nothing bridged: 1."),
                (line(("E", R.UNRESOLVED, "0")), "E is balanced on today's figures. E is short 3 if event 7 is owed."),
                (line(("E", R.UNRESOLVED, "0"), ("F", R.UNRESOLVED, "0"), ("B", R.NOT_READ, "0")),
                 "E, F are balanced on today's figures. E is short 3 if event 7 is owed. F is short 3 if event 7 is owed. Not read: B.")):
            self.assertEqual(got, want)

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
                 "BTC is short by 0.00212608. The cause is partly established. That is the figure of the baseline. "
                 "Today BTC is 0.00895612 above what is owed, after a rise that is not explained."),
                (line(R.SHORT, "-0.00212608", "-0.00100000", "0.00112608", False),
                 "BTC is short by 0.00212608. The cause is not established. That is the figure of the baseline. "
                 "Today BTC is 0.00100000 below what is owed, after a rise that is not explained."),
                (line(R.SHORT_EXPLAINED, "-0.00212608", "0.00895612", "0.01108220", True),
                 "BTC is balanced once tx fees of 0.00212608 are counted. That is the figure of the baseline. "
                 "Today BTC is 0.00895612 above what is owed, after a rise that is not explained."),
                # exactly what is owed today: no "above", and no long zero
                (line(R.SHORT, "-0.00212608", "0.00000000", "0.00212608", "partly"),
                 "BTC is short by 0.00212608. The cause is partly established. That is the figure of the baseline. "
                 "Today BTC is balanced, after a rise that is not explained."),
                (line(R.SHORT, "-0.00212608", "-0.00212608", None, "partly"), "BTC is short by 0.00212608. The cause is partly established.")):
            self.assertEqual(got, want)

    # what ERG had on 2026-12-27: (event, in_custody)
    ERG_HELD = ((5968, True), (5565, True))

    def erg(self, events=ERG_HELD, raw=20_002_000_000, state=R.SHORT_EXPLAINED, **change):
        """(field balance_if_owed of the page, line of the chain) of an ERG with these deposits, 93.171029582 below zero, dust 10."""
        c = custody()["chains"]["ergo"]
        a = next(a for a in c["native_assets"] if a["asset"] == "RSN")  # the fixture has no ERG
        a.update(asset="ERG", key="ergo:ERG", status=state, balance=R.amount(-93_171_029_582, 9), dust=R.amount(10, 9), unexplained_rise=None, fall_not_checked=None, unresolved=None)
        a["baseline"].update(cause_established=True, reason="why")
        a["taken_in_not_paid_out"] = {"amount": R.amount(raw, 9), "balance_if_owed": R.amount(-93_171_029_582 - raw, 9),
                                      "events": [{"id": i, "in_custody": there} for i, there in events]}
        a.update(change)
        alone = R.rollup_chain({"ERG": state}) | {"read_error": None, "native_assets": [a]}
        return status.asset(a)["balance_if_owed"], status.verdict_line(alone)

    def test_a_coin_balanced_once_fees_are_counted_says_what_it_is_short_if_deposits_are_owed(self):
        fees, owed = "ERG is balanced once tx fees of 93.171029582 are counted.", "ERG is 113.173029582 below what is owed: 20.002000000 beyond the tx fees."
        self.assertEqual(self.erg(), ({"text": "-113.173029582"}, f"{fees} If events 5565, 5968 are owed, {owed}"))
        for events in (((5565, True),), ((5565, None),), ((5968, False), (5565, True))):  # one, not reviewed, and beside one that never arrived
            self.assertEqual(self.erg(events), ({"text": "-113.173029582"}, f"{fees} If event 5565 is owed, {owed}"), events)
        self.assertEqual(self.erg(((10000, True), (9999, True)))[1], f"{fees} If events 9999, 10000 are owed, {owed}")

    def test_after_an_unexplained_rise_only_a_total_below_zero_is_said(self):
        """The baseline is -0.02, deposit 9 of 0.05 is counted by it, and the balance rose."""
        def risen(now, events=((9, True),)):
            return self.erg(events, balance=R.amount(now, 8), dust=R.amount(1_000, 8), unexplained_rise=R.amount(now + 2_000_000, 8),
                            baseline={"balance": R.amount(-2_000_000, 8), "cause_established": True, "reason": "why", "evidence": None},
                            taken_in_not_paid_out={"amount": R.amount(5_000_000, 8), "balance_if_owed": R.amount(now - 5_000_000, 8),
                                                   "events": [{"id": i, "in_custody": there} for i, there in events]})
        start = "ERG is balanced once tx fees of 0.02000000 are counted. That is the figure of the baseline. Today ERG is "
        rise = ", after a rise that is not explained."
        for now, today, field, more in (
                (3_000_000, "0.03000000 above what is owed", "-0.02000000", " If event 9 is owed, ERG is 0.02000000 below what is owed."),
                (0, "balanced", "-0.05000000", " If event 9 is owed, ERG is 0.05000000 below what is owed."),
                (4_999_999, "0.04999999 above what is owed", "-0.00000001", " If event 9 is owed, ERG is 0.00000001 below what is owed."),
                # the balance covers the deposit too: nothing to say, and the sheet keeps its figure
                (5_000_000, "0.05000000 above what is owed", "0.00000000", ""), (6_000_000, "0.06000000 above what is owed", "0.01000000", "")):
            self.assertEqual(risen(now), ({"text": field}, start + today + rise + more), now)
        self.assertEqual(risen(3_000_000, ((10, None), (9, True), (8, False)))[1],
                         f"{start}0.03000000 above what is owed{rise} If events 9, 10 are owed, ERG is 0.02000000 below what is owed.")

    def test_deposits_within_dust_or_of_another_status_add_nothing(self):
        fees = "ERG is balanced once tx fees of 93.171029582 are counted."
        self.assertEqual([self.erg(raw=raw) for raw in (0, 10)], [(None, fees)] * 2)
        self.assertEqual(self.erg(raw=11), ({"text": "-93.171029593"}, f"{fees} If events 5565, 5968 are owed, ERG is 93.171029593 below what is owed: 0.000000011 beyond the tx fees."))
        self.assertEqual(self.erg(state=R.SHORT), (None, "ERG is short by 93.171029582. The cause on file may not explain all of it."))
        for state in (R.COVERED, R.IN_FLIGHT, R.NOTHING):
            field, line = self.erg(state=state)
            self.assertIsNone(field, state)
            self.assertNotIn("owed", line, state)
        # the unresolved status has its own block and its own sentence
        own = {"text": "short 7 if event 5565 is owed", "balance_if_owed": R.amount(-7, 0)}
        self.assertEqual(self.erg(state=R.UNRESOLVED, unresolved=own),
                         ({"text": "-7"}, "ERG is balanced on today's figures. ERG is short 7 if event 5565 is owed."))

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
        self.assertEqual((mine["status"], mine["balance_if_owed"]), (R.SHORT_EXPLAINED, {"text": R.text(balance - 50_000_000, 6)}))
        self.assertIn(f" are counted. If event 50 is owed, ADA is {R.text(50_000_000 - balance, 6)} below what is owed: 50.000000 beyond the tx fees.", page["verdict_line"])
        self.assertEqual([a["key"] for x in built["chains"] for a in x["assets"] if a["balance_if_owed"]], ["cardano:ADA"])
        self.assertEqual(status.faults(built), [])


def priced(c, **usd):
    """The document with these prices by asset name, and no other asset priced."""
    for chain in c["chains"].values():
        for a in chain["native_assets"]:
            if a["status"] != R.NOT_READ:
                a["price"] = {"usd": usd.get(a["asset"]), "text": "x", "price_time": "2026-12-24T18:00:00Z"}
    return c


def wrapped(c, key, **on):
    """The document with these amounts (raw units) of one asset on the chains named, and none elsewhere."""
    a = next(a for chain in c["chains"].values() for a in chain["native_assets"] if a["key"] == key)
    a["circulating"]["by_chain"] = {chain: {"raw": raw, "decimals": 2, "text": "x"} for chain, raw in on.items()}
    a["circulating"]["ours"] = {"raw": sum(on.values()), "decimals": 2, "text": "x"}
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

    def test_the_watcher_count_is_never_a_number(self):
        doc = status.build(custody(), traffic(), [], AT)
        self.assertEqual({json.dumps(c["watchers"]) for c in doc["chains"]}, {'{"count": null, "source": "not read"}'})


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
        self.assertEqual(r, {"token": "RSN", "watchers": {"text": "7.000 RSN"}, "guards": {"text": "3.000 RSN"}, "watchers_percent": "70.000", "guards_percent": "30.000"})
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
        d["chains"][1]["verdict"] = "covered"
        d["bridge"]["chains_covered"] += 1
        d["bridge"]["chains_short"] -= 1
        self.assertEqual(status.faults(d), ["cardano.verdict: not the worst of its assets"])
        d = status.build(custody(), traffic(), [], AT)
        c, a = next((c, a) for c in d["chains"] for a in c["assets"] if a["status"] == "covered")
        a["status"], a["custody"]["text"] = R.NOTHING, "5"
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
  const p = await open({ reply: doc }), out = { top: top(p.html()), cards: cardStates(p.html()), landing: text(p.html()), chains: {} };
  let bad = BAD_WORD.test(text(p.html()));
  for (const c of doc.chains) { const h = p.go(c.key); out.chains[c.key] = text(h); bad = bad || BAD_WORD.test(text(h)); }
  out.bad = bad; console.log(JSON.stringify(out));
})();`)(require, process, doc);
"""


def on_page(doc, at):
    """What dashboard/index.html draws from the file, in the stand-in browser of dashboard/check.js."""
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
        self.assertIn("Watchers Not read", got["chains"]["ergo"])

    def test_the_page_calls_it_stale_in_time(self):
        doc = status.build(custody(), traffic(), [], AT)
        late = R.stamp(R.seconds(doc["valid_until"]) + 1)
        self.assertEqual(set(on_page(doc, late)["cards"]), {"not_read"})
        assets, _ = R.load_assets(SNAPSHOT["tokens"])
        failed = status.build(json.loads(json.dumps(R.failure_doc(assets, "down", "2026-12-24T18:40:00Z", None))), None, [ALARM], AT)
        self.assertEqual(set(on_page(failed, "2026-12-24T18:45:00Z")["cards"]), {"not_read"})


if __name__ == "__main__":
    unittest.main()
