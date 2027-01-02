"""Offline tests of checks/reserves.py. No network.   python3 -m unittest tests.test_reserves"""
import collections
import base64
import contextlib
import copy
import gzip
import hashlib
import inspect
import io
import json
import pathlib
import shutil
import sys
import tempfile
import types
import unittest
from decimal import Decimal
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import reserves as R  # noqa: E402
from readers import BadReply, CHAINS, SourceError, ergo_scan  # noqa: E402

FIX = json.loads((ROOT / "tests/fixtures/reserves/snapshot-2026-12-24.json").read_text())
WALLETS = json.loads((ROOT / "wallets.json").read_text())["wallets"]
RUN = ROOT / "tests/fixtures/reserves/run"
EMPTY = {"assets": {}, "reviewed_unpaid_events": {}, "history": []}
T0, T1 = "2026-12-24T18:00:00Z", "2026-12-24T18:02:00Z"

# a small bridge: COIN lives on doge (8 decimals), its wrapped token has 6 on ergo and on cardano
TOKENS = [{"doge": {"tokenId": "doge", "name": "COIN", "decimals": 8, "type": "native", "residency": "native"},
           "ergo": {"tokenId": "rsE", "name": "rsCOIN", "decimals": 6, "type": "EIP-004", "residency": "wrapped"},
           "cardano": {"tokenId": "rsC", "name": "rsCOIN", "decimals": 6, "type": "CIP26", "residency": "wrapped"}}]


def wallet(chain, address, role, held=True, notes=""):
    return {"chain": chain, "address": address, "role": role, "bridge_held": held, "notes": notes}


SMALL = [wallet("doge", "D", "lock"), wallet("ergo", "EL", "lock"), wallet("ergo", "EC", "cold"),
         wallet("ergo", "EN", "fee", False, "inferred to be the guards' networkFeeRepoAddress"),
         wallet("cardano", "CL", "lock"), wallet("cardano", "CR", "retired")]


def event(id_, src, dst, amt, status="processing", **kw):
    e = {"id": id_, "eventId": f"{id_:064x}", "fromChain": src, "toChain": dst, "amount": str(amt), "bridgeFee": "100",
         "networkFee": "20", "sourceTxId": "s", "paymentTxId": None, "spendTxId": None, "triggerTxId": "t",
         "timestamp": 1798096191, "status": status, "toAddress": "x",
         "lockToken": {"id": {"doge": "doge", "ergo": "rsE", "cardano": "rsC"}[src], "significantDecimal": 6}}
    return e | kw


def snap(custody=10_000_000, ergo_out=60_000, cardano_out=40_000, events=(), rosen=None, seen=None):
    """custody in 1e-8; the outstanding wrapped amounts in 1e-6."""
    ok = {"error": None, "read_from": T0, "read_to": T1, "at": {}}
    chains = {c: ok | {"native": {}, "tokens": {}, "supply": {}} for c in CHAINS}
    chains["doge"] = ok | {"native": {"D": custody}, "tokens": {"D": {}}, "supply": {}}
    chains["ergo"] = ok | {"native": {"EL": 0, "EC": 0, "EN": 0}, "supply": {"rsE": 1_000_000_000},
                           "tokens": {"EL": {"rsE": 1_000_000 - ergo_out}, "EC": {"rsE": 999_000_000}, "EN": {"rsE": 5_000}}}
    chains["cardano"] = ok | {"native": {"CL": 0, "CR": 0}, "supply": {"rsC": 1_000_000_000},
                              "tokens": {"CL": {"rsC": 400_000_000 - cardano_out}, "CR": {"rsC": 600_000_000}}}
    histories = {"doge": {"spends": [], "not_covered": [], "notes": [], "read": 1, "from": 0, "read_at": T0}}  # nothing was paid
    return {"chains": chains, "events": list(events), "events_window": {"read_from": T0, "read_to": T1}, "events_stable": True,
            "histories": histories, "triggers": R.trigger_table(scanned_to=1000, reach=R.seconds(T1)),
            "payout_seen": seen or {}, "rosen": rosen or {}, "rosen_error": None if rosen else "stub", "read_from": T0, "read_to": T1}


def small(s, wallets=SMALL, base=EMPTY):
    assets, by_token = R.load_assets(TOKENS)
    result, unknown = R.compute(s, assets, by_token, wallets, base)
    return result["doge:COIN"], unknown, result


def baseline(recorded, **kw):
    return {"assets": {"doge:COIN": {"balance": recorded, "decimals": 8, "reason": "tie", "accepted": "2026-12-01T00:00:00Z"} | kw},
            "reviewed_unpaid_events": {}, "history": [{"asset": "doge:COIN", "to": recorded}]}


def document(s, base=EMPTY):
    """The document of state/custody-by-chain.json for a snapshot, with the alarms it would carry."""
    assets, by_token = R.load_assets(TOKENS)
    result, unknown = R.compute(s, assets, by_token, SMALL, base)
    alarms, notes = R.judge(result, unknown, base, s, s["events"])
    return R.by_chain_doc(result, unknown, SMALL, assets, base, s, alarms, notes, {})


def real(change=None, wallets=WALLETS):
    s = copy.deepcopy(FIX["snapshot"])
    s["rosen"], s["payout_seen"] = {}, {}
    if change:
        change(s)
    assets, by_token = R.load_assets(FIX["tokens"])
    return R.compute(s, assets, by_token, wallets, EMPTY)[0]


class Amounts(unittest.TestCase):
    def test_scaling_is_exact_and_refuses_to_lose_digits(self):
        self.assertEqual(R.scale(1495059177, 6, 8), 149505917700)
        self.assertEqual(R.scale(123456789012345678901, 9, 18), 123456789012345678901 * 10 ** 9)
        with self.assertRaises(ValueError):
            R.scale(149505917660, 8, 6)

    def test_text(self):
        self.assertEqual(R.text(-212608, 8), "-0.00212608")
        self.assertEqual(R.text(12345678901234567890123, 9), "12,345,678,901,234.567890123")
        self.assertEqual(R.text(-1, 0), "-1")

    def test_decimals_differ_from_the_event_and_api_scale(self):
        # 0.1 COIN: 10,000,000 at 1e-8 is 100,000 at 1e-6
        r, _, _ = small(snap(rosen={("doge", "doge"): {"locked": 100_000, "bridged": 100_000, "sd": 6, "wallets": 1}}))
        self.assertEqual((r["custody"], r["circulating"], r["balance"]), (10_000_000, 10_000_000, 0))
        self.assertEqual((r["rosen"]["custody"], r["rosen"]["unit"]), (10_000_000, 100))
        self.assertEqual(R.ties(r), {"custody": True, "circulating": True})

    def test_api_rounding_is_agreement_a_whole_unit_is_not(self):
        rosen = {("doge", "doge"): {"locked": 100_000, "bridged": 100_000, "sd": 6, "wallets": 1}}
        self.assertTrue(R.ties(small(snap(custody=10_000_040, rosen=rosen))[0])["custody"])
        self.assertFalse(R.ties(small(snap(custody=10_000_100, rosen=rosen))[0])["custody"])


    def test_api_rounds_each_wallet_and_loses_digits_above_2_53(self):
        two = lambda n: {("doge", "doge"): {"locked": 100_000, "bridged": 100_000, "sd": 6, "wallets": n}}
        self.assertFalse(R.ties(small(snap(custody=9_999_880, rosen=two(1)))[0])["custody"])
        self.assertTrue(R.ties(small(snap(custody=9_999_880, rosen=two(2)))[0])["custody"])
        assets, by_token = R.load_assets(FIX["tokens"])
        for custody, wallets, want in ((116486691918, 2, True), (116486691917, 2, False)):  # no rounding: exact or nothing
            s = copy.deepcopy(FIX["snapshot"])
            s["payout_seen"], s["rosen"] = {}, {("cardano", "ada"): {"locked": custody, "bridged": 122082128540, "sd": 6, "wallets": wallets}}
            self.assertIs(R.ties(R.compute(s, assets, by_token, WALLETS, EMPTY)[0]["cardano:ADA"])["custody"], want)
        big = 232953077402086726
        s = snap(custody=big, rosen={("doge", "doge"): {"locked": 232953077402086720, "bridged": 0, "sd": 8, "wallets": 1}})
        tokens = copy.deepcopy(TOKENS)
        a, b = R.load_assets(tokens)
        self.assertTrue(R.ties(R.compute(s, a, b, SMALL, EMPTY)[0]["doge:COIN"])["custody"])


class Pending(unittest.TestCase):
    """Balance is 0 before each transfer starts, so it must be 0 in every state of it."""

    def test_deposit_waiting_for_release(self):
        r, _, _ = small(snap(custody=10_000_000 + 500_000, events=[event(1, "doge", "ergo", 5_000)]))
        self.assertEqual((r["pending_total"], r["balance"], r["status"]), (500_000, 0, R.IN_FLIGHT))
        self.assertEqual(r["pending"][0]["kind"], "deposit")

    def test_return_waiting_for_payout(self):
        r, _, _ = small(snap(ergo_out=55_000, events=[event(1, "ergo", "doge", 5_000)]))
        self.assertEqual((r["pending_total"], r["balance"], r["pending"][0]["kind"]), (500_000, 0, "return"))

    def test_move_between_two_wrapped_sides(self):
        r, _, _ = small(snap(ergo_out=55_000, events=[event(1, "ergo", "cardano", 5_000)]))
        self.assertEqual((r["pending_total"], r["balance"], r["pending"][0]["kind"]), (500_000, 0, "move"))

    def test_paid_out_but_fees_not_yet_handed_out(self):
        # return of 5,000: 4,880 paid on the home chain, 120 of fees still to come out as wrapped tokens
        e = event(1, "ergo", "doge", 5_000, paymentTxId="p")
        r, _, _ = small(snap(custody=10_000_000 - 488_000, ergo_out=55_000, events=[e], seen={1: True}))
        self.assertEqual((r["pending_total"], r["balance"]), (12_000, 0))

    def test_payout_that_our_reader_does_not_confirm_is_counted_in_full(self):
        e = event(1, "ergo", "doge", 5_000, paymentTxId="p")
        self.assertEqual(small(snap(ergo_out=55_000, events=[e], seen={1: False}))[0]["pending_total"], 500_000)

    def test_payout_on_a_chain_whose_history_cannot_be_read_is_not_read(self):
        e = event(1, "ergo", "cardano", 5_000, paymentTxId="p")
        for seen in ({1: None}, {}):
            s = snap(ergo_out=55_000, events=[e], seen=seen)
            r, unknown, result = small(s)
            self.assertEqual(r["status"], R.NOT_READ)
            self.assertIn("payout to cardano cannot be confirmed", R.judge(result, unknown, baseline(0), s, [])[0][1])

    def test_fees_already_handed_out_are_not_owed(self):
        e = event(1, "ergo", "doge", 5_000, paymentTxId="p", spendTxId="q")
        for fees, owed in ((True, 0), (False, 12_000), (None, 12_000)):
            s = snap(custody=10_000_000 - 488_000, ergo_out=55_000 if not fees else 55_120, events=[e], seen={1: True})
            s["fees_seen"] = {1: fees}
            self.assertEqual(small(s)[0]["pending_total"], owed)
        s = snap(events=[e], seen={1: False})
        s["fees_seen"] = {1: True}  # a fee hand-out does not prove the payout
        self.assertEqual(small(s)[0]["pending_total"], 500_000)

    def test_payout_on_ergo_includes_the_fees(self):
        e = event(1, "doge", "ergo", 5_000, paymentTxId="p")
        self.assertEqual(small(snap(events=[e], seen={1: True}))[0]["pending_total"], 0)

    def test_completed_is_not_pending(self):
        r, _, _ = small(snap(events=[event(1, "doge", "ergo", 5_000, "COMPLETED", paymentTxId="p")]))
        self.assertEqual((r["pending"], r["held_back"], r["status"]), ([], [], R.COVERED))

    def test_rejected_unreleasable_and_closed_unpaid_have_their_own_line(self):
        ev = [event(1, "doge", "ergo", 5_000, {"reason": "too small"}), event(2, "doge", "ergo", 110, triggerTxId=None),
              event(3, "ergo", "doge", 7_000, "COMPLETED", paymentTxId="")]
        r, _, _ = small(snap(events=ev))
        self.assertEqual(([x["id"] for x in r["held_back"]], r["held_back_total"]), ([1, 2, 3], 1_211_000))
        self.assertEqual((r["pending"], r["balance"], r["if_owed"], r["status"]), ([], 0, -1_211_000, R.UNRESOLVED))

    def test_the_words_of_the_api_are_whole_in_the_file_and_not_in_the_alarm(self):
        """The class stays "held"; the note has the status word and the whole reason, the alarm the word alone."""
        reason = "A bug in the Rosen watcher and guard service. " * 9 + "The issue has been fully mitigated, and no funds were compromised or transferred."
        for word in ("Invalid", "Seized", "Halted"):
            s = snap(events=[event(1, "doge", "ergo", 5_000, {"status": word, "severity": "error", "reason": reason})])
            r, unknown, result = small(s, base=baseline(0))
            self.assertEqual([(x["class"], x["note"]) for x in r["held_back"]],
                             [("held", f'the Rosen API gives it the status {word}, in its words: "{reason}"; the API names no payout transaction')])
            doc, = document(s, baseline(0))["chains"]["doge"]["native_assets"]
            self.assertEqual(doc["taken_in_not_paid_out"]["events"][0]["note"], r["held_back"][0]["note"])
            alarms = [a for a in R.judge(result, unknown, baseline(0), s, [])[0] if a.startswith("UNPAID EVENT")]
            self.assertEqual([a.split(": ", 2)[2] for a in alarms], [f"the Rosen API gives it the status {word}; the API names no payout transaction"])

    def test_the_plain_words_of_the_api(self):
        """On its way or stopped, the way "processing" and Seized are. A step from one word of the way to the next is no change."""
        from checks import events
        one = lambda word: [event(1, "doge", "ergo", 5_000, word)]
        for word in events.IN_FLIGHT:
            r, _, _ = small(snap(events=one(word)))
            self.assertEqual(([x["id"] for x in r["pending"]], r["held_back"]), ([1], []), word)
            self.assertEqual(R.changed_events(one("processing"), one(word), ({}, {}), ({}, {})), [], word)
        for word in events.STOPPED:
            r, _, _ = small(snap(events=one(word)))
            self.assertEqual((r["pending"], [x["note"] for x in r["held_back"]]),
                             ([], [f"the Rosen API gives it the status {word}, without a reason; the API names no payout transaction"]))
            self.assertEqual(R.changed_events(one("CREATED"), one(word), ({}, {}), ({}, {})), [1], word)
        self.assertEqual(R.changed_events(one("PAYMENT_SENT"), one("COMPLETED"), ({}, {}), ({}, {})), [1])

    def test_a_payment_that_appears_during_the_read_is_a_change(self):
        e = event(1, "doge", "ergo", 5_000, "PAYMENT_SENT", paymentTxId=None)
        self.assertEqual(R.changed_events([e], [e], ({}, {}), ({}, {})), [])
        self.assertEqual(R.changed_events([e], [e | {"paymentTxId": "aa"}], ({}, {}), ({}, {})), [1])

    STOPPED = {"status": "Seized", "severity": "error", "reason": "Guards manually halted this event."}

    SAID = 'the Rosen API gives it the status Seized, in its words: "Guards manually halted this event."; '

    def test_a_stopped_event_that_is_paid_in_full_is_in_no_figure(self):
        """The reserves tie without it, so any trace of it would show."""
        for route, spent, fees in (("doge-ergo", None, {}), ("ergo-doge", "q", {1: True})):
            with self.subTest(route):
                e = event(1, *route.split("-"), 5_000, self.STOPPED, paymentTxId="p", spendTxId=spent)
                s = snap(events=[e], seen={1: True}) | {"fees_seen": fees}
                assets, by_token = R.load_assets(TOKENS)
                x = R.classify(e, assets, by_token, {1: True}, fees)
                self.assertEqual((x["class"], x["owed"], x["note"]), ("paid", 0, self.SAID + "payout and fees confirmed on chain"))
                r, unknown, result = small(s, base=baseline(0))
                self.assertEqual((r["pending"], r["held_back"], r["pending_total"], r["held_back_total"], r["problems"], unknown), ([], [], 0, 0, [], []))
                self.assertEqual((r["status"], r["balance"], r["if_owed"]), (R.COVERED, 0, 0))
                late = R.judge(result, unknown, baseline(0), s | {"read_to": "2027-06-01T00:00:00Z"}, [])[0]
                self.assertEqual([a for a in late if a.startswith(("UNPAID EVENT", "STUCK", "UNATTRIBUTED"))], [])
                doc = document(s, baseline(0))
                self.assertEqual([doc["bridge"][k] for k in ("assets_with_pending", "pending_count", "assets_in_flight")], [0, 0, 0])
                coin, = doc["chains"]["doge"]["native_assets"]
                self.assertEqual((coin["pending"]["count"], coin["taken_in_not_paid_out"]["events"]), (0, []))

    def test_a_stopped_event_that_is_paid_and_whose_fees_are_owed_is_pending(self):
        e = event(1, "ergo", "doge", 5_000, self.STOPPED, paymentTxId="p")
        s = snap(custody=10_000_000 - 488_000, ergo_out=55_000, events=[e], seen={1: True})
        r, unknown, result = small(s, base=baseline(0))
        self.assertEqual(([x["note"] for x in r["pending"]], r["pending_total"], r["held_back"]), ([self.SAID + "payout confirmed on chain, fees not yet handed out"], 12_000, []))
        self.assertEqual((r["status"], r["balance"], r["if_owed"]), (R.IN_FLIGHT, 0, 0))
        late = R.judge(result, unknown, baseline(0), s | {"read_to": "2027-06-01T00:00:00Z"}, [])[0]
        self.assertEqual([a.split(" ")[0] for a in late if a.startswith(("UNPAID EVENT", "STUCK"))], ["STUCK"])

    def test_a_stopped_event_whose_payout_is_not_confirmed_stays_held(self):
        s = snap(events=[event(1, "doge", "ergo", 5_000, self.STOPPED, paymentTxId="p")], seen={1: False})
        r, unknown, result = small(s, base=baseline(0))
        self.assertEqual(([x["class"] for x in r["held_back"]], r["pending"], r["if_owed"]), (["held"], [], -500_000))
        self.assertTrue(r["held_back"][0]["note"].endswith('halted this event."; the API names a payout transaction, which is not confirmed on chain'))
        self.assertEqual([a.split(": ", 2)[2] for a in R.judge(result, unknown, baseline(0), s, [])[0] if a.startswith("UNPAID EVENT")],
                         ["the Rosen API gives it the status Seized; the API names a payout transaction, which is not confirmed on chain"])

    def test_a_stopped_event_whose_payout_could_not_be_looked_for_is_not_read(self):
        for seen in ({1: None}, {}):
            with self.subTest(seen):
                s = snap(events=[event(1, "doge", "ergo", 5_000, self.STOPPED, paymentTxId="p")], seen=seen)
                r, unknown, result = small(s, base=baseline(0))
                self.assertEqual((r["status"], r["held_back"]), (R.NOT_READ, []))
                alarms = [a for a in R.judge(result, unknown, baseline(0), s, [])[0] if "doge:COIN" in a or "UNPAID" in a]
                self.assertEqual(alarms, ["NOT READ doge:COIN: event 1: payout to ergo cannot be confirmed: that chain's history cannot be read"])

    def test_new_deposit_without_a_trigger_is_pending(self):
        self.assertEqual(len(small(snap(events=[event(1, "doge", "ergo", 5_000, triggerTxId=None)]))[0]["pending"]), 1)

    def test_event_in_another_scale_is_not_read(self):
        e = event(1, "doge", "ergo", 5_000)
        e["lockToken"]["significantDecimal"] = 8
        r, _, _ = small(snap(events=[e]))
        self.assertEqual(r["status"], R.NOT_READ)
        self.assertNotIn("balance", r)

    def test_event_without_a_known_token_alarms(self):
        s = snap(events=[event(7, "doge", "ergo", 5_000, lockToken=None)])
        r, unknown, result = small(s)
        self.assertTrue(any("UNATTRIBUTED EVENT 7" in a for a in R.judge(result, unknown, EMPTY, s, [])[0]))
        self.assertEqual(r["status"], R.NOT_READ)  # the event may be this asset's
        d = document(s)
        self.assertEqual((d["chains"]["doge"]["verdict"], d["bridge"]["verdict"]), ("not_read", "not_read"))
        s = snap(events=[event(7, "ergo", "cardano", 5_000, lockToken=None)])
        self.assertEqual(small(s)[0]["status"], R.COVERED)  # no asset is homed on either chain, only the bridge is in doubt
        assets, by_token = R.load_assets(TOKENS)
        chains = {"doge": R.rollup_chain({"COIN": R.COVERED})}
        self.assertEqual(R.rollup_bridge(chains, T0, T1)["verdict"], "covered")
        self.assertEqual(R.rollup_bridge(chains, T0, T1, doubt=True)["verdict"], "not_read")

    def test_only_completed_is_finished(self):
        """A status word nobody has seen yet, and a rejection, are not a payout."""
        for status, kind in (("fraud", "pending"), ("reached-limit", "pending"), ({"reason": "no"}, "held_back")):
            r, _, _ = small(snap(events=[event(1, "doge", "ergo", 5_000, status, paymentTxId=None)]))
            self.assertEqual([x["id"] for x in r[kind]], [1], status)


class Wallets(unittest.TestCase):
    def test_missing_bridge_wallet_inflates_circulating_and_is_named_as_the_likely_cause(self):
        base = baseline(0)
        s = snap()
        r, unknown, result = small(s, [w for w in SMALL if w["address"] != "EC"])
        self.assertEqual((r["circulating"], r["status"]), (10_000_000 + 99_900_000_000, R.SHORT))
        alarms, _ = R.judge(result, unknown, base, s, [])
        self.assertTrue(any("BALANCE FELL" in a and "missing from wallets.json" in a for a in alarms))

    def test_retired_wallet_that_holds_pre_minted_supply_counts_as_bridge_held(self):
        self.assertEqual(small(snap())[0]["circulating_by_chain"]["cardano"]["raw"], 40_000)
        r, _, _ = small(snap(), [w | {"bridge_held": False} if w["address"] == "CR" else w for w in SMALL])
        self.assertEqual(r["circulating_by_chain"]["cardano"]["raw"], 600_040_000)

    def test_fee_wallet_holding_stays_in_circulating_and_is_shown(self):
        r, _, _ = small(snap())
        self.assertEqual((r["circulating_by_chain"]["ergo"]["raw"], r["fee_wallets"]), (60_000, {"network_fee": 500_000}))

    def test_a_chain_without_a_lock_wallet_is_refused(self):
        assets, _ = R.load_assets(TOKENS)
        with self.assertRaises(ValueError):
            R.check_wallets([w for w in SMALL if w["address"] != "CL"], assets)
        with self.assertRaises(ValueError):
            R.check_wallets([w | {"bridge_held": False} if w["address"] == "EC" else w for w in SMALL], assets)

    def test_holding_more_than_the_supply_is_not_read(self):
        self.assertEqual(small(snap(ergo_out=-1))[0]["status"], R.NOT_READ)


class NotRead(unittest.TestCase):
    def read(self, error):
        assets, _ = R.load_assets(TOKENS)
        with mock.patch.object(R.batch, "balances", side_effect=error):
            return R.read_chain("ergo", SMALL, assets, lambda: 0)

    def test_a_reader_that_raises_is_an_error_not_a_number(self):
        for e in (SourceError("HTTP 503"), BadReply("empty reply")):
            got = self.read(e)
            self.assertIn(str(e), got["error"])
            self.assertNotIn("tokens", got)

    def test_one_unread_chain_makes_the_asset_not_read_and_alarms(self):
        s = snap()
        s["chains"]["ergo"] = self.read(BadReply("empty reply"))
        r, unknown, result = small(s)
        self.assertEqual(r["status"], R.NOT_READ)
        self.assertNotIn("balance", r)
        alarms, _ = R.judge(result, unknown, EMPTY, s, [])
        self.assertTrue(any(a.startswith("NOT READ doge:COIN") for a in alarms))
        with self.assertRaises(ValueError):
            R.accept_baseline(pathlib.Path("/nonexistent"), result, copy.deepcopy(EMPTY), ["doge:COIN"], "why", s, True)

    def test_unread_api_list_alarms(self):
        s = snap()
        _, unknown, result = small(s)
        self.assertTrue(any("NOT READ: the Rosen API" in a for a in R.judge(result, unknown, EMPTY, s, [])[0]))


class Baseline(unittest.TestCase):
    BASE = baseline(0)
    ROSEN = {("doge", "doge"): {"locked": 100_000, "bridged": 100_000, "sd": 6, "wallets": 1}}

    def judge(self, custody, base=None, previous=None, **kw):
        s = snap(custody=custody, rosen={("doge", "doge"): {"locked": (custody + 50) // 100, "bridged": 100_000, "sd": 6, "wallets": 1}}, **kw)
        self.r, unknown, result = small(s, base=base or self.BASE)
        return R.judge(result, unknown, base or self.BASE, s, s["events"], previous)

    def test_within_dust_is_quiet_beyond_dust_alarms(self):
        # dust is 10 units of 1e-6 = 1,000 units of 1e-8
        self.assertEqual(self.judge(10_000_000 - 1_000)[0], [])
        alarms, _ = self.judge(10_000_000 - 1_001)
        self.assertEqual(len(alarms), 1)
        self.assertIn("BALANCE FELL doge:COIN", alarms[0])

    def test_a_fall_inside_a_surplus_alarms(self):
        base = copy.deepcopy(self.BASE)
        base["assets"]["doge:COIN"]["balance"] = 5_000_000
        self.assertIn("BALANCE FELL", self.judge(14_000_000, base)[0][0])
        self.assertEqual(self.judge(15_000_000, base)[0], [])

    def test_a_known_shortfall_is_quiet_until_it_grows(self):
        base = copy.deepcopy(self.BASE)
        base["assets"]["doge:COIN"]["balance"] = -2_000_000
        self.assertEqual(self.judge(8_000_000, base)[0], [])
        self.assertEqual(len(self.judge(7_990_000, base)[0]), 1)

    def test_short_starts_one_unit_beyond_dust(self):
        for custody, status in ((10_000_000 - 1_000, R.COVERED), (10_000_000 - 1_001, R.SHORT)):
            self.assertEqual(small(snap(custody=custody))[0]["status"], status)

    def test_a_rise_beyond_dust_alarms_and_exits_3(self):
        self.assertEqual(self.judge(10_000_000 + 1_000)[0], [])
        alarms, _ = self.judge(10_000_000 + 1_001)
        self.assertIn("UNEXPLAINED RISE doge:COIN", alarms[0])
        self.assertEqual((len(alarms), R.exit_code(alarms)), (1, 3))
        self.assertEqual((R.exit_code([]), R.exit_code(alarms + ["BALANCE FELL x"]), R.exit_code(["NOT READ x"])), (0, 2, 2))

    def test_a_rise_does_not_turn_a_known_shortfall_into_covered(self):
        self.judge(11_000_000, baseline(-2_000_000))
        self.assertEqual((self.r["balance"], self.r["status_balance"], self.r["status"]), (1_000_000, -2_000_000, R.SHORT))
        ev = [event(9, "ergo", "doge", 5_000, "COMPLETED", paymentTxId="")]
        self.judge(10_600_000, events=ev)  # the rise would cover event 9
        self.assertEqual((self.r["if_owed"], self.r["status"]), (-500_000, R.UNRESOLVED))

    def test_a_rise_that_falls_again_is_reported(self):
        before = lambda raw, when=T0: {"doge:COIN": {"raw": raw, "decimals": 8, "read_to": when, "file": "f"}}
        alarms, _ = self.judge(10_000_000, previous=before(3_000_000))
        self.assertEqual(len(alarms), 1)
        self.assertIn("ROSE, THEN FELL doge:COIN", alarms[0])
        self.assertIn("down 0.03000000", alarms[0])
        self.assertEqual(R.exit_code(alarms), 2)
        self.assertEqual(self.judge(10_000_000, previous=before(1_000)), ([], []))
        self.assertEqual(self.judge(10_000_000, previous=before(3_000_000, "2026-11-01T00:00:00Z"))[0], [])  # older than the baseline
        self.assertEqual(len(self.judge(11_000_000, previous=before(0))[1]), 1)

    def test_previous_balances_come_from_the_newest_earlier_run_that_read_the_asset(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            for name, assets in (("20261201T000000Z", {"a": {"balance": {"raw": 1, "decimals": 0}}, "b": {"balance": {"raw": 2, "decimals": 0}}}),
                                 ("20261202T000000Z", {"a": {"balance": {"raw": 3, "decimals": 0}}, "b": {"status": "not read"}}),
                                 ("20261203T000000Z", {"a": {"balance": {"raw": 9, "decimals": 0}}})):
                (d / f"reserves-{name}.json").write_text(json.dumps({"read_window": [name, name], "assets": assets}))
            got = R.previous_balances(d, "20261203T000000Z")
        self.assertEqual({k: v["raw"] for k, v in got.items()}, {"a": 3, "b": 2})

    def test_a_fall_says_how_many_payouts_and_the_fall_per_payout(self):
        done = [event(i, "ergo", "doge", 5_000, "COMPLETED", paymentTxId="p") for i in (1, 2)]
        old = event(3, "ergo", "doge", 5_000, "COMPLETED", paymentTxId="p", timestamp=R.seconds("2026-11-30T00:00:00Z"))
        line = self.judge(9_990_000, events=done + [old])[0][0]
        self.assertIn("2 payouts of this asset since then, 0.00005000 each", line)
        self.assertIn("2 payouts of any asset on doge since then, 0.00005000 each", line)
        self.assertIn("0 payouts of this asset since then", self.judge(9_990_000)[0][0])

    def test_stuck_after_72_hours_unless_reviewed(self):
        at = R.seconds(T1) - 72 * 3600
        ev = lambda t: {"events": [event(9, "doge", "ergo", 5_000, timestamp=t)]}
        self.assertEqual(self.judge(10_500_000, **ev(at))[0], [])
        alarms, _ = self.judge(10_500_000, **ev(at - 1))
        self.assertEqual((len(alarms), alarms[0][:22], alarms[0].chains), (1, "STUCK doge:COIN: event", ("doge",)))
        base = baseline(0) | {"reviewed_stuck_events": {"9": {"reason": "declared pause", "reviewed": "2026-12-24"}}}
        self.assertEqual(self.judge(10_500_000, base, **ev(at - 1))[0], [])
        d = document(snap(custody=10_500_000, **ev(at - 1)), base)
        for block in (d["chains"]["doge"], d["bridge"]):
            self.assertEqual((block["pending_overdue"]["count"], block["pending_overdue"]["event_ids"]), (1, [9]))
        self.assertEqual(document(snap(custody=10_500_000, **ev(at)), base)["bridge"]["pending_overdue"]["count"], 0)

    def test_an_asset_the_token_map_does_not_know_alarms(self):
        s = snap(rosen=self.ROSEN | {("ergo", "f" * 64): {"locked": 10, "bridged": 10 ** 9, "sd": 0, "wallets": 1}})
        _, unknown, result = small(s, base=self.BASE)
        alarms, _ = R.judge(result, unknown, self.BASE, s, [])
        self.assertEqual((len(alarms), alarms[0][:22], alarms[0].chains), (1, "NOT IN TOKEN MAP ergo ", ("ergo",)))
        b = document(s, self.BASE)["bridge"]
        self.assertEqual((b["assets_unknown"], b["exit_code"]), (1, 2))
        base = copy.deepcopy(self.BASE)
        base["assets"]["ergo:GONE"] = base["assets"]["doge:COIN"]
        self.assertIn("NOT IN TOKEN MAP ergo:GONE", R.judge(result, unknown, base, snap(rosen=self.ROSEN), [])[0][0])

    def test_no_baseline_alarms(self):
        self.assertIn("NO BASELINE", self.judge(10_000_000, EMPTY)[0][0])

    def test_unreviewed_unpaid_event_alarms_once_reviewed_it_does_not(self):
        ev = [event(9, "ergo", "doge", 5_000, "COMPLETED", paymentTxId="")]
        self.assertIn("UNPAID EVENT, NOT REVIEWED: 9", self.judge(10_000_000, events=ev)[0][0])
        base = copy.deepcopy(self.BASE)
        base["reviewed_unpaid_events"]["9"] = {"in_custody": True, "finding": "f"}
        self.assertEqual(self.judge(10_000_000, base, events=ev)[0], [])

    def test_difference_from_the_api_alarms_unless_it_is_the_one_on_record(self):
        s = snap(rosen={("doge", "doge"): {"locked": 100_000, "bridged": 700_000, "sd": 6, "wallets": 1}})
        _, unknown, result = small(s)
        self.assertIn("DIFFERS FROM ROSEN API", R.judge(result, unknown, self.BASE, s, [])[0][0])
        base = copy.deepcopy(self.BASE)
        base["assets"]["doge:COIN"]["rosen_differs"] = {"custody": 0, "circulating": -60_000_000}
        self.assertEqual((R.judge(result, unknown, base, s, [])[0], R.suspects(result, base)), ([], []))
        base["assets"]["doge:COIN"]["rosen_differs"]["circulating"] += 100
        self.assertEqual((len(R.judge(result, unknown, base, s, [])[0]), R.suspects(result, base)), (1, ["doge:COIN"]))

    def test_a_coin_with_a_record_is_read_again_when_its_difference_is_another_one(self):
        base = copy.deepcopy(self.BASE)
        base["assets"]["doge:COIN"]["rosen_differs"] = {"custody": 0, "circulating": -60_000_000}
        for locked, want in ((100_000, []), (90_000, ["doge:COIN"])):       # 90,000: a transfer landed between our read and the API's
            s = snap(rosen={("doge", "doge"): {"locked": locked, "bridged": 700_000, "sd": 6, "wallets": 1}})
            _, unknown, result = small(s)
            self.assertEqual((R.suspects(result, base), len(R.judge(result, unknown, base, s, [])[0])), (want, len(want)))

    def test_a_bad_baseline_file_is_refused(self):
        good = baseline(5)
        good["assets"]["doge:COIN"]["accepted"] = T0
        bad = [baseline(5, reason=" "), baseline(5, balance=5.0), baseline(5, accepted="yesterday"), baseline(5, balance=6),
               baseline(5) | {"history": []}, baseline(5) | {"reviewed_stuck_events": {"9": {"reason": "", "reviewed": "2026-12-24"}}},
               baseline(5) | {"reviewed_stuck_events": {"9": {"reason": "pause"}}}]
        bad += [baseline(5, cause_established=v, evidence="file") for v in ("true", "yes", "Partly", 1, 0, "", [])]
        bad += [baseline(5, cause_established=True, **kw) for kw in ({}, {"evidence": None}, {"evidence": " "})]
        bad += [baseline(5, held_counted=v) for v in (None, 9, "9", {"9": 9}, ["9"], [9, "10"], [True], [9.0], [None])]
        bad.append(copy.deepcopy(good))
        del bad[-1]["assets"]["doge:COIN"]["accepted"]
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "b.json"
            p.write_text(json.dumps(good))
            self.assertEqual(R.load_baseline(p)["reviewed_stuck_events"], {})
            for b in bad:
                p.write_text(json.dumps(b))
                with self.assertRaises(ValueError):
                    R.load_baseline(p)
            for kw in ({"cause_established": True, "evidence": "file"}, {"cause_established": False}, {"cause_established": "partly"},
                       {"cause_established": None}, {}):
                p.write_text(json.dumps(baseline(5, **kw)))
                self.assertEqual(R.load_baseline(p)["assets"]["doge:COIN"].get("cause_established"), kw.get("cause_established"))
            for ids in ([], [9], [9, 10]):
                p.write_text(json.dumps(baseline(5, held_counted=ids)))
                self.assertEqual(R.load_baseline(p)["assets"]["doge:COIN"]["held_counted"], ids)
            for kw, words in (({"cause_established": "yes"}, "baseline of doge:COIN: cause_established is 'yes'"),
                              ({"cause_established": True}, "baseline of doge:COIN: cause_established is true, that needs written evidence"),
                              ({"held_counted": ["9"]}, r"baseline of doge:COIN: held_counted is \['9'\]; it needs a list of event numbers")):
                p.write_text(json.dumps(baseline(5, **kw)))
                with self.assertRaisesRegex(ValueError, words):
                    R.load_baseline(p)

    @unittest.skipUnless((ROOT / "state/reserve-baseline.json").is_file(), "state/reserve-baseline.json is not in this copy")
    def test_the_committed_baseline_loads(self):
        b = R.load_baseline(ROOT / "state/reserve-baseline.json")
        self.assertEqual(len(b["assets"]), 57)
        self.assertTrue(all(a["reason"] and a["evidence"] for a in b["assets"].values()))
        self.assertEqual({h["asset"] for h in b["history"]}, set(b["assets"]))
        self.assertIsNone(b["assets"]["ergo:RSN"]["caveat"])


class UnconfirmedPayout(unittest.TestCase):
    """The API can take a payout off custody when it is sent, our readers do when it is in a block. In between ours is the higher figure."""
    PAID, FEE = 2_500_000, 700
    LEFT = PAID + FEE
    ALARM = "DIFFERS FROM ROSEN API doge:COIN: ours less theirs, custody "
    IS_ONE = "0.02500700 above the Rosen API's figure; that is what 1 spend of the bridge wallets took out that was not yet in a block when the history was read (txid 00000001..), so no alarm"

    def spend(self, n=1, paid=PAID, wallet="D", **kw):
        """A spend of 6,000,000 units from a custody wallet that is not in a block: a payment, the fee, and the rest back to the wallet."""
        return {"txid": f"{n:08x}" + "c" * 56, "time": None, "height": None, "confirmed": False, "fee": self.FEE, "failed": False,
                "inputs": [{"address": wallet, "amount": 6_000_000, "tokens": []}],
                "outputs": [{"address": f"user {n}", "amount": paid, "tokens": []},
                            {"address": wallet, "amount": 6_000_000 - paid - self.FEE, "tokens": []}]} | kw

    def transfer(self, n=1, paid=PAID, **kw):
        """The transfer that spend(n, paid) pays: the payout is the amount less the fees, plus the 0.01 COIN sent on top of each payout."""
        e = event(n, "ergo", "doge", -(-(paid - 1_000_000) // 100) + 120, toAddress=f"user {n}")
        return e | {"lockToken": e["lockToken"] | {"chain": "ergo"}} | kw

    def shot(self, spends, over=LEFT, sd=8, owed=0, events=None, **history):
        """A snapshot in which our custody is `over` units above the API's, and our circulating `owed` units. Each spend pays a transfer of its
        own, unless the transfers are given."""
        unit = 10 ** (8 - sd)
        if events is None:
            events = list({t["txid"]: self.transfer(int(t["txid"][:8], 16), t["outputs"][0]["amount"]) for t in spends}.values())
        out = 100_000 - sum(int(e["amount"]) for e in events if e["status"] != "COMPLETED")     # the user has given these wrapped coins back
        s = snap(ergo_out=out - 40_000, events=events, rosen={("doge", "doge"): {
            "locked": (10_000_000 - over) // unit, "bridged": (out * 100 - owed) // unit, "sd": sd, "wallets": 1}})
        s["histories"]["doge"] |= {"spends": list(spends)} | history
        return s

    def look(self, s, record=None, wallets=SMALL):
        """(alarms, notes); with `record`, that difference is on record in the baseline."""
        base = baseline(0, **({"rosen_differs": record} if record else {}))
        _, unknown, result = small(s, wallets, base)
        return R.judge(result, unknown, base, s, [])

    def stands(self, s, over="0.02500700", **kw):
        alarms, notes = self.look(s, **kw)
        self.assertEqual(([a.split(", circulating ")[0] for a in alarms if a.startswith("DIFFERS")], notes), ([self.ALARM + over], []))

    def test_a_payout_that_is_the_whole_difference_is_a_note(self):
        self.assertEqual(self.look(self.shot([self.spend()])), ([], [
            f"doge:COIN: custody is {self.IS_ONE}"]))

    def test_one_unit_beyond_the_precision_of_the_comparison_alarms(self):
        for over, text in ((self.LEFT + 1, "0.02500701"), (self.LEFT - 1, "0.02500699")):
            self.stands(self.shot([self.spend()], over), text)
        # the API rounds to 100 of our units: 99 more is the same figure, 100 more is another one
        rounded = lambda left: self.shot([self.spend(paid=left - self.FEE)], 2_500_000, sd=6)
        self.assertEqual(self.look(rounded(2_500_000 - 99))[0], [])
        self.assertEqual(self.look(rounded(2_500_000 + 99))[0], [])
        self.stands(rounded(2_500_000 - 100), "0.02500000")
        self.stands(rounded(2_500_000 + 100), "0.02500000")

    def test_all_spends_together_are_the_difference(self):
        spends = [self.spend(n, 1_000_000 + 100_000 * n) for n in range(1, 6)]
        total = lambda n: sum(1_000_000 + 100_000 * i + self.FEE for i in range(1, n + 1))
        self.assertEqual(self.look(self.shot(spends[:2], total(2))), ([], [
            "doge:COIN: custody is 0.02301400 above the Rosen API's figure; that is what 2 spends of the bridge wallets took out that were not yet in a block when the history was read (txids 00000001.., 00000002..), so no alarm"]))
        alarms, (note,) = self.look(self.shot(spends, total(5)))
        self.assertEqual(alarms, [])
        self.assertIn("that is what 5 spends of the bridge wallets took out that were not yet in a block when the history was read (txids 00000001.., 00000002.., 00000003.. and 2 more)", note)

    def test_one_of_two_payouts_that_is_the_difference_is_not_enough(self):
        self.stands(self.shot([self.spend(1), self.spend(2, 1_100_000)]))
        self.stands(self.shot([self.spend(1, 1_100_000), self.spend(2)]))

    def test_a_spend_that_pays_no_transfer_alarms(self):
        """Money that leaves for nobody on the list is no payout, also when the API counts it already."""
        self.stands(self.shot([self.spend()], events=[]))
        whole = self.spend(inputs=[{"address": "D", "amount": 10_000_000, "tokens": []}], outputs=[{"address": "user 1", "amount": 9_999_300, "tokens": []}])
        self.stands(self.shot([whole], 10_000_000, events=[]), "0.10000000")
        change = self.spend(outputs=[{"address": "user 1", "amount": self.PAID, "tokens": []}, {"address": "thief", "amount": 3_499_300, "tokens": []}])
        self.stands(self.shot([change], 6_000_000, events=[self.transfer()]), "0.06000000")

    def test_a_second_payment_of_a_paid_transfer_alarms(self):
        first = self.spend(1, confirmed=True, time=1798100000, height=9)
        second = self.spend(2, outputs=self.spend(1)["outputs"])
        paid = self.transfer(status="COMPLETED", paymentTxId=first["txid"], spendTxId="q")
        self.stands(self.shot([first, second], events=[paid]))
        self.stands(self.shot([second], events=[paid]))     # the first one is older than the history
        # both on their way: the first is in order, the second is not
        self.stands(self.shot([self.spend(1), second], 2 * self.LEFT, events=[self.transfer()]), "0.05001400")

    def test_a_known_payout_beside_an_unknown_spend_alarms(self):
        for over, text in ((2 * self.LEFT, "0.05001400"), (self.LEFT, "0.02500700")):
            self.stands(self.shot([self.spend(1), self.spend(2)], over, events=[self.transfer(1)]), text)

    def test_a_payout_of_another_amount_than_is_due_alarms(self):
        for name, due in (("more than is due", self.PAID - 100), ("less than any fee explains", self.PAID + 2_000_000)):
            with self.subTest(name):
                self.stands(self.shot([self.spend()], events=[self.transfer(paid=due)]))
        named = self.transfer(paid=self.PAID - 100, paymentTxId=self.spend()["txid"])   # also when the API names the transaction
        self.stands(self.shot([self.spend()], events=[named]) | {"payout_seen": {1: False}})

    def test_a_miner_fee_above_the_limit_alarms(self):
        fee = R.payouts.FEE_LIMIT["doge"] + 1
        big = self.spend(fee=fee, inputs=[{"address": "D", "amount": self.PAID + fee, "tokens": []}], outputs=self.spend()["outputs"][:1])
        self.assertEqual(R.known_unconfirmed("doge", self.shot([big]), SMALL, R.load_assets(TOKENS)[0]), set())

    def test_without_the_event_list_no_spend_is_known(self):
        assets, s = R.load_assets(TOKENS)[0], self.shot([self.spend()])
        known = lambda s: R.known_unconfirmed("doge", s, SMALL, assets)
        self.assertEqual(known(s), {self.spend()["txid"]})
        r = small(s, base=baseline(0))[0]
        self.assertIn(self.IS_ONE, R.unconfirmed_line(r, None, s))
        missing = {k: v for k, v in s.items() if k != "events"}
        history = s["histories"]["doge"]
        for name, other in (("no list", missing), ("list not read", s | {"events": None}), ("empty list", s | {"events": []}), ("a broken event", s | {"events": [{}]}),
                            ("no histories", s | {"histories": {}}), ("no start", s | {"histories": {"doge": {k: v for k, v in history.items() if k != "from"}}}),
                            ("no spends", s | {"histories": {"doge": {k: v for k, v in history.items() if k != "spends"}}})):
            with self.subTest(name):
                self.assertEqual(known(other), set())
                self.assertIsNone(R.unconfirmed_line(r | {"unconfirmed_known": known(other)}, None, s))
        self.assertIsNone(R.unconfirmed_line({k: v for k, v in r.items() if k != "unconfirmed_known"}, None, s))
        for error in (OSError("no contracts file"), ValueError("not JSON"), AttributeError("a row of another shape")):
            with mock.patch.object(R, "book_of", side_effect=error):
                self.assertEqual(known(s), set())

    def test_an_output_address_that_is_no_text_alarms(self):
        """The run goes on: the figures are there, and so is the alarm."""
        good = self.spend()
        odd = good | {"outputs": [{"address": {"version": 0, "hash": "ab" * 20}, "amount": self.PAID, "tokens": []}, good["outputs"][1]]}
        self.stands(self.shot([odd], events=[self.transfer()]))

    def test_an_output_amount_that_is_no_number_alarms(self):
        good = self.spend()
        odd = good | {"outputs": [good["outputs"][0], good["outputs"][1] | {"amount": [1, 2]}]}
        self.stands(self.shot([odd], events=[self.transfer()]))

    def test_a_spend_without_its_inputs_alarms(self):
        odd = {k: v for k, v in self.spend().items() if k != "inputs"}
        self.stands(self.shot([odd]))

    def test_a_spend_whose_miner_fee_is_not_known_alarms(self):
        """No change comes back and no fee is given: 3,500,000 units went to the miner, and the payout check cannot say so."""
        s = self.shot([self.spend(fee=None, outputs=self.spend()["outputs"][:1])], 6_000_000)
        self.assertEqual(R.known_unconfirmed("doge", s, SMALL, R.load_assets(TOKENS)[0]), {self.spend()["txid"]})
        self.stands(s, "0.06000000")

    def test_only_spends_that_are_not_in_a_block_are_listed_as_known(self):
        s = self.shot([self.spend(1, confirmed=True, time=1798100000, height=9), self.spend(2)])
        self.assertEqual(R.known_unconfirmed("doge", s, SMALL, R.load_assets(TOKENS)[0]), {self.spend(2)["txid"]})

    def test_only_payouts_and_moves_inside_the_bridge_are_known(self):
        """A spend of any other class is no explanation, also when the payout check raises no alarm for it."""
        s, assets = self.shot([self.spend()]), R.load_assets(TOKENS)[0]
        for name, known in (("matched", True), ("internal", True), ("reward", False), ("trigger", False), ("no-value", False), ("forged", False), ("failed", False)):
            row = {"txid": "a", "time": "unconfirmed", "class": name, "alarms": []}
            with self.subTest(name), mock.patch.object(R.payouts, "run", return_value={"doge": {"rows": [row]}}):
                self.assertEqual(R.known_unconfirmed("doge", s, SMALL, assets), {"a"} if known else set())

    def test_a_payout_is_known_with_and_without_its_transaction_in_the_list(self):
        for name, txid in (("named by the API", self.spend()["txid"]), ("not named yet", None)):
            with self.subTest(name):
                s = self.shot([self.spend()], events=[self.transfer(paymentTxId=txid)]) | {"payout_seen": {1: False} if txid else {}}
                self.assertEqual(self.look(s), ([], [f"doge:COIN: custody is {self.IS_ONE}"]))

    def test_a_move_between_lock_and_cold_takes_out_the_fee(self):
        wallets = SMALL + [wallet("doge", "D2", "cold")]
        move = self.spend(outputs=[{"address": "D2", "amount": self.PAID, "tokens": []}, {"address": "D", "amount": 3_499_300, "tokens": []}])
        s = self.shot([move], self.FEE, events=[])
        s["chains"]["doge"]["native"]["D2"], s["chains"]["doge"]["tokens"]["D2"] = 0, {}
        self.assertEqual(self.look(s, wallets=wallets), ([], [
            "doge:COIN: custody is 0.00000700 above the Rosen API's figure; that is what 1 spend of the bridge wallets took out that was not yet in a block when the history was read "
            "(txid 00000001..), so no alarm"]))

    def test_a_run_without_an_unconfirmed_spend_does_not_ask_the_payout_check(self):
        s = self.shot([self.spend(confirmed=True, time=1798100000, height=9)])
        with mock.patch.object(R.payouts, "run", side_effect=AssertionError):
            self.assertEqual(R.known_unconfirmed("doge", s, SMALL, R.load_assets(TOKENS)[0]), set())

    def test_ours_lower_than_the_api_alarms(self):
        self.stands(self.shot([self.spend()], -self.LEFT), "-0.02500700")
        # also when the difference on record would leave exactly the payout
        self.stands(self.shot([self.spend()], -1_000), "-0.00001000", record={"custody": -1_000 - self.LEFT, "circulating": 0})

    def test_what_is_no_unconfirmed_spend_of_a_custody_wallet_alarms(self):
        mined = {"confirmed": True, "time": 1798100000, "height": 9}
        for name, spends in (("none", []), ("failed", [self.spend(failed=True)]), ("in a block", [self.spend(**mined)]),
                             ("in a block by the other row", [self.spend(), self.spend(**mined)]), ("another wallet", [self.spend(wallet="X")])):
            with self.subTest(name):
                self.stands(self.shot(spends))

    def test_a_history_that_was_not_read_alarms(self):
        s = self.shot([self.spend()], not_covered=[("lock", "D", "SourceError: HTTP 503")])
        for name, histories in (("failed", s["histories"]), ("another chain", {"firo": s["histories"]["doge"] | {"not_covered": []}}), ("none", {})):
            with self.subTest(name):
                alarms, notes = self.look(s | {"histories": histories})
                self.assertEqual(([a for a in alarms if a.startswith("DIFFERS")], notes), ([self.ALARM + "0.02500700, circulating 0.00000000; not the difference on record"], []))
        s.pop("histories")  # a saved run from before the histories were read
        self.assertEqual(len([a for a in self.look(s)[0] if a.startswith("DIFFERS")]), 1)

    def test_a_cold_wallet_counts_as_custody_and_must_be_read(self):
        """A payout from both wallets is in both histories, each with its own inputs."""
        wallets = SMALL + [wallet("doge", "D2", "cold")]
        one, two = self.spend(), self.spend(inputs=[{"address": "D2", "amount": 40_000, "tokens": []}])
        s = self.shot([one, two], self.LEFT + 40_000)
        s["chains"]["doge"]["native"]["D2"], s["chains"]["doge"]["tokens"]["D2"] = 0, {}
        alarms, (note,) = self.look(s, wallets=wallets)
        self.assertEqual((alarms, "that is what 1 spend of" in note), ([], True))
        s = self.shot([one], not_covered=[("cold", "D2", "SourceError: HTTP 503")])
        s["chains"]["doge"]["native"]["D2"], s["chains"]["doge"]["tokens"]["D2"] = 0, {}
        self.assertTrue(any(a.startswith(self.ALARM) for a in self.look(s, wallets=wallets)[0]))

    def test_a_difference_in_circulating_alarms_beside_a_payout(self):
        s = self.shot([self.spend()], owed=1)
        self.stands(s)
        self.assertIn("circulating 0.00000001; not", self.look(s)[0][0])

    def test_a_difference_on_record_and_a_payout(self):
        """Without the payout the difference must be the one on record, in custody and in circulating."""
        record = {"custody": 3_000, "circulating": -200}
        s = self.shot([self.spend()], self.LEFT + 3_000, owed=-200)
        self.assertEqual(self.look(s, record), ([], [
            "doge:COIN: custody is 0.02503700 above the Rosen API's figure; 0.00003000 is the difference on record, and the rest is what 1 spend of the bridge "
            "wallets took out that was not yet in a block when the history was read (txid 00000001..), so no alarm"]))
        self.stands(s, "0.02503700")
        self.stands(self.shot([self.spend()], self.LEFT + 3_001, owed=-200), "0.02503701", record=record)
        self.stands(self.shot([self.spend()], self.LEFT + 3_000), "0.02503700", record=record)
        self.assertEqual(self.look(self.shot([self.spend()], 3_000, owed=-200), record), ([], []))  # the one on record alone: as before, without a note

    def test_a_token_counts_by_its_token_amounts_only(self):
        """Asset with its home on Bitcoin Runes: its reader gives no token amounts for a spend that is not in a block."""
        held = lambda n, other: [{"token": "1:1", "amount": n}, {"token": "2:2", "amount": other}]
        for name, back, note in (("known", held(60, 4), True), ("not known", None, False)):
            t = self.spend(inputs=[{"address": "B", "amount": 546, "tokens": held(100, 9) if back else None}],
                           outputs=[{"address": "someone", "amount": 546, "tokens": held(40, 5) if back else None}, {"address": "B", "amount": 0, "tokens": back}])
            r = {"asset": "bitcoin-runes:T", "home": "bitcoin-runes", "coin": False, "token": "1:1", "D": 0, "status": R.COVERED, "custody": 100, "circulating": 0,
                 "unconfirmed_known": {t["txid"], "2" * 64}, "custody_by_wallet": [{"address": "B", "role": "lock", "raw": 100, "decimals": 0}],
                 "rosen": {"custody": 60, "circulating": 0, "custody_slack": 1, "unit": 1}}
            with self.subTest(name):
                s = {"histories": {"bitcoin-runes": {"spends": [t], "not_covered": []}}}
                self.assertEqual(bool(R.unconfirmed_line(r, None, s)), note)
                self.assertIsNone(R.unconfirmed_line(r | {"rosen": r["rosen"] | {"custody": 100 - 546}}, None, s))  # never the coin beside it
            if note:    # with a second spend that says nothing of its tokens, nobody knows the whole of what left
                unknown = t | {"txid": "2" * 64, "outputs": [{"address": "someone", "amount": 546, "tokens": None}], "inputs": [t["inputs"][0] | {"tokens": None}]}
                self.assertIsNone(R.unconfirmed_line(r, None, {"histories": {"bitcoin-runes": {"spends": [t, unknown], "not_covered": []}}}))

    def test_the_stamp_and_the_figures_are_those_without_a_difference(self):
        """Only the alarm is gone. The comparison itself still shows the API's figure as it was read."""
        docs = {name: document(s, baseline(0)) for name, s in (("same", self.shot([self.spend()], 0)), ("note", self.shot([self.spend()])), ("alarm", self.shot([self.spend()], self.LEFT + 1)))}
        self.assertEqual({k: (len(d["alarms"]), len(d["notes"]), d["bridge"]["exit_code"]) for k, d in docs.items()}, {"same": (0, 0, 0), "note": (0, 1, 0), "alarm": (1, 0, 2)})

        def coin(d):
            a, = d["chains"]["doge"]["native_assets"]
            return a | {"custody": a["custody"]["ours"]}
        self.assertEqual(coin(docs["same"])["status"], R.IN_FLIGHT)
        self.assertEqual(coin(docs["note"]), coin(docs["same"]))
        self.assertEqual(coin(docs["alarm"]), coin(docs["same"]))
        for part in (lambda d: d["bridge"], lambda d: {k: v for k, v in d["chains"]["doge"].items() if k != "native_assets"}):
            self.assertEqual(part(docs["note"]), part(docs["same"]))
        seen = docs["note"]["chains"]["doge"]["native_assets"][0]["custody"]
        self.assertEqual((seen["difference"]["raw"], seen["agree_at_api_precision"]), (self.LEFT, False))

    def test_the_asset_is_still_read_again(self):
        """The rule judges the last read only, so the reads of a run, and the replay of an older one, are those of before."""
        s = self.shot([self.spend()])
        self.assertEqual(R.suspects(small(s, base=baseline(0))[2], baseline(0)), ["doge:COIN"])


class Dust(unittest.TestCase):
    def test_short_by_dust_is_said(self):
        s = snap(custody=10_000_000 - 201)
        r, unknown, result = small(s)
        self.assertEqual((r["status"], r["within_dust"], R.label(r)), (R.COVERED, True, "balanced, tx fees: 3 units"))
        self.assertIn("[balanced, tx fees: 3 units]", "\n".join(R.report_lines(result, EMPTY, s, [], [], {})))
        d = document(s)
        a = d["chains"]["doge"]["native_assets"][0]
        self.assertEqual((a["within_dust"], a["dust"]["raw"], a["dust"]["text"]), (True, 1_000, "0.00001000"))
        self.assertEqual([d[k]["assets_within_dust"] for k in ("bridge",)] + [d["chains"]["doge"]["assets_within_dust"]], [1, 1])
        self.assertEqual(R.label(small(snap())[0]), "balanced")
        self.assertEqual(R.label(small(snap(custody=9_999_900))[0]), "balanced, tx fees: 1 unit")

    def test_the_words_shown_for_each_status(self):
        for state, words, with_dust in ((R.COVERED, "balanced", "balanced, tx fees"), (R.SHORT_EXPLAINED, "balanced, tx fees", None),
                                        (R.IN_FLIGHT, "balanced, transfers in flight", "balanced, transfers in flight"),
                                        (R.SHORT, "short", None), (R.UNRESOLVED, "short if unpaid deposits are owed", None),
                                        (R.NOTHING, "nothing bridged", None), (R.NOT_READ, "not read", None)):
            self.assertEqual(R.shown(state), words)
            if with_dust:
                self.assertEqual(R.shown(state, True), with_dust)
        # no number of units: it would read as the amount in flight
        self.assertEqual(R.label({"status": R.IN_FLIGHT, "within_dust": True, "status_balance": -201, "D": 8, "S": 6}), "balanced, transfers in flight")
        self.assertEqual((R.COVERED, R.IN_FLIGHT, R.SHORT_EXPLAINED), ("covered", "covered, pending in flight", "short, explained"))

    def test_no_custody_and_dust_owed_follows_the_operators_switch(self):
        """The operator turned the switch off on 2026-12-24: with nothing in custody, dust owed reads as dust."""
        self.assertIs(R.NO_CUSTODY_IS_SHORT, False)
        r, _, _ = small(snap(custody=0, ergo_out=1, cardano_out=0))
        self.assertEqual((r["balance"], r["status"], r["within_dust"], R.label(r)), (-100, R.COVERED, True, "balanced, tx fees: 1 unit"))
        r, _, _ = small(snap(custody=0, ergo_out=11, cardano_out=0))  # more than dust is short, switch or no switch
        self.assertEqual((r["status"], r["within_dust"]), (R.SHORT, False))
        with mock.patch.object(R, "NO_CUSTODY_IS_SHORT", True):
            r, _, _ = small(snap(custody=0, ergo_out=1, cardano_out=0))
            self.assertEqual((r["balance"], r["status"], r["within_dust"]), (-100, R.SHORT, False))
            r, _, _ = small(snap(custody=0, ergo_out=0, cardano_out=0, events=[event(1, "ergo", "doge", 1)]))
            self.assertEqual(r["status"], R.SHORT)  # nothing circulates, but one unit waits to be paid

    def test_nothing_bridged_is_counted_on_its_own(self):
        s = snap(custody=0, ergo_out=0, cardano_out=0)
        self.assertEqual(small(s)[0]["status"], "nothing bridged")
        d = document(s)
        for x in (d["chains"]["doge"], d["bridge"]):
            self.assertEqual((x["assets_nothing_bridged"], x["assets_covered"], x["assets_total"]), (1, 0, 1))
        self.assertEqual(d["chains"]["doge"]["verdict"], "covered")


class Unresolved(unittest.TestCase):
    """Money taken in and not paid out never makes an asset look better."""
    HELD = [event(9, "ergo", "doge", 5_000, "COMPLETED", paymentTxId="")]

    def test_it_is_in_the_poster_by_chain_and_bridge(self):
        s = snap(events=self.HELD)  # not reviewed: counted as if the money is in custody
        d = document(s)
        c, b = d["chains"]["doge"], d["bridge"]
        self.assertEqual((c["verdict"], c["assets_unresolved"], c["assets_unresolved_names"]), ("unresolved", 1, ["COIN"]))
        self.assertEqual((b["assets_unresolved"], b["assets_unresolved_names"], b["chains_unresolved"], b["chains_unresolved_names"]),
                         (1, ["doge:COIN"], 1, ["doge"]))
        self.assertEqual((b["verdict"], b["assets_covered"], b["assets_in_flight"]), ("unresolved", 0, 0))
        for x in (c["unresolved"][0], c["native_assets"][0]["unresolved"]):
            self.assertEqual((x["text"], x["event_ids"], x["balance_if_owed"]["raw"]), ("short 0.00500000 if event 9 is owed", [9], -500_000))

    def test_pending_does_not_hide_it_and_short_goes_before_it(self):
        s = snap(custody=10_500_000, events=self.HELD + [event(10, "doge", "ergo", 5_000)])
        self.assertEqual(small(s)[0]["status"], R.UNRESOLVED)
        self.assertEqual(small(snap(custody=9_000_000, events=self.HELD))[0]["status"], R.SHORT)

    def test_money_that_a_review_found_never_arrived_does_not_count(self):
        base = baseline(0) | {"reviewed_unpaid_events": {"9": {"in_custody": False, "finding": "nothing arrived"}}}
        self.assertEqual(small(snap(events=self.HELD), base=base)[0]["status"], R.COVERED)
        base["reviewed_unpaid_events"]["9"]["in_custody"] = True
        self.assertEqual(small(snap(events=self.HELD), base=base)[0]["status"], R.UNRESOLVED)

    def test_a_deposit_eaten_by_its_own_fees_does_not_cover_a_shortfall(self):
        ev = [event(9, "doge", "ergo", 50_000, bridgeFee="50000", networkFee="0", triggerTxId=None)]
        s = snap(custody=8_000_000 + 5_000_000, events=ev)  # 2,000,000 short, then a deposit of 5,000,000
        self.assertEqual(small(s, base=baseline(-2_000_000))[0]["status"], R.SHORT)
        self.assertEqual(small(s)[0]["status"], R.UNRESOLVED)


class Explained(unittest.TestCase):
    """A shortfall whose cause the baseline has as established does not read like one without."""
    BASE = baseline(-2_000_000, cause_established=True)  # custody of 8,000,000 gives this balance; dust is 1,000

    def look(self, custody=8_000_000, base=None, **kw):
        """(status, first words of the alarms on the balance)"""
        s, base = snap(custody=custody, **kw), base or self.BASE
        self.r, unknown, result = small(s, base=base)
        alarms, _ = R.judge(result, unknown, base, s, s["events"])
        return self.r["status"], [a[:12] for a in alarms if a.startswith(("BALANCE", "UNEXPLAINED", "NO BASELINE", "BASELINE"))]

    def test_only_true_explains(self):
        self.assertEqual(self.look(), ("short, explained", []))
        self.assertEqual(R.label(self.r), "balanced, tx fees")
        for value in ("partly", False, None, "true", 1):
            self.assertEqual(self.look(base=baseline(-2_000_000, cause_established=value)), (R.SHORT, []), value)
        self.assertEqual(self.look(base=baseline(-2_000_000)), (R.SHORT, []))  # the field is missing
        self.assertEqual(self.look(base=EMPTY), (R.SHORT, ["NO BASELINE "]))

    def test_a_baseline_in_other_decimals_does_not_explain(self):
        self.assertEqual(self.look(base=baseline(-2_000_000, cause_established=True, decimals=9)), (R.SHORT, ["BASELINE SCA"]))

    def test_a_fall_beyond_dust_is_not_explained(self):
        self.assertEqual(self.look(8_000_000 - 1_000), (R.SHORT_EXPLAINED, []))
        self.assertEqual(self.look(8_000_000 - 1_001), (R.SHORT, ["BALANCE FELL"]))
        self.assertEqual(self.look(8_000_000, baseline(5_000_000, cause_established=True)), (R.SHORT, ["BALANCE FELL"]))  # a surplus then

    def test_a_rise_that_leaves_it_short_is_still_explained(self):
        """Beyond dust the rise alarms, and the status and the shortfall are those of the baseline balance, which is explained:
        the rise makes the verdict neither better nor worse than it was."""
        self.assertEqual((self.look(8_000_000 + 1_000), self.r["status_balance"]), ((R.SHORT_EXPLAINED, []), -1_999_000))
        self.assertEqual((self.look(9_000_000), self.r["status_balance"]), ((R.SHORT_EXPLAINED, ["UNEXPLAINED "]), -2_000_000))
        self.assertEqual((self.look(11_000_000), self.r["status_balance"]), ((R.SHORT_EXPLAINED, ["UNEXPLAINED "]), -2_000_000))

    def test_a_baseline_within_dust_does_not_explain_a_shortfall_beyond_it(self):
        one = baseline(-100, cause_established=True)  # one unit short, dust is ten
        self.assertEqual(self.look(10_000_000 - 1_000, one), (R.COVERED, []))
        self.assertEqual(self.look(10_000_000 - 1_100, one), (R.SHORT, []))  # 11 units: the reason is about 1 of them
        self.assertEqual(self.look(10_000_000 - 1_100, baseline(-1_000, cause_established=True)), (R.SHORT, []))
        self.assertEqual(self.look(10_000_000 - 1_100, baseline(-1_001, cause_established=True)), (R.SHORT_EXPLAINED, []))

    def test_an_unpaid_deposit_in_custody_is_never_hidden(self):
        """It can hide a new loss: in the second case 5,000,000 is lost while a deposit of 5,000,000 waits."""
        reviewed = lambda there: self.BASE | {"reviewed_unpaid_events": {"9": {"in_custody": there, "finding": "f"}}}
        back = [event(9, "ergo", "doge", 280_000, "COMPLETED", paymentTxId="")]
        eaten = [event(9, "doge", "ergo", 50_000, bridgeFee="50000", networkFee="0", triggerTxId=None)]
        for events, if_owed in ((back, -30_000_000), (eaten, -7_000_000)):
            for base in (reviewed(True), self.BASE):  # reviewed, or not yet
                self.assertEqual((self.look(base=base, events=events), self.r["if_owed"]), ((R.SHORT, []), if_owed))
            self.assertEqual(self.look(base=reviewed(False), events=events)[0], R.SHORT_EXPLAINED)  # nothing arrived
        for amt, want in ((10, R.SHORT_EXPLAINED), (11, R.SHORT)):  # dust is ten units
            self.assertEqual(self.look(base=reviewed(True), events=[event(9, "ergo", "doge", amt, "COMPLETED", paymentTxId="")])[0], want)

    # event(9) was taken in at 2026-12-24T07:09:51Z; a deposit of the size of 5,000,000 that its own fees have eaten
    TAKEN_IN = event(9, "doge", "ergo", 50_000, bridgeFee="50000", networkFee="0", triggerTxId=None)

    def counted(self, accepted="2026-12-26T10:00:00Z", recorded=-2_000_000, more=None, entry=None, **review):
        """A baseline accepted at that time, with a review of event 9. entry: more fields of the baseline entry; without held_counted it is an older one."""
        return baseline(recorded, cause_established=True, accepted=accepted, **(entry or {})) | {"reviewed_unpaid_events": {
            "9": {"in_custody": True, "finding": "f", "reviewed": "2026-12-24"} | review} | (more or {})}

    def test_an_unpaid_deposit_that_the_baseline_counts_hides_nothing(self):
        deposit = [self.TAKEN_IN]
        self.assertEqual((self.look(base=self.counted(), events=deposit), self.r["if_owed"]), ((R.SHORT_EXPLAINED, []), -7_000_000))
        self.assertEqual(R.held_not_in_baseline(self.r, self.counted()), 0)
        # a loss after the baseline is a fall, whatever waits
        self.assertEqual(self.look(8_000_000 - 1_000, self.counted(), events=deposit), (R.SHORT_EXPLAINED, []))
        self.assertEqual(self.look(8_000_000 - 1_001, self.counted(), events=deposit), (R.SHORT, ["BALANCE FELL"]))

    def test_an_unpaid_deposit_reviewed_too_late_or_not_at_all_is_not_in_the_baseline(self):
        deposit = [self.TAKEN_IN]
        self.assertEqual(self.look(base=self.counted() | {"reviewed_unpaid_events": {}}, events=deposit)[0], R.SHORT)
        # one full day must lie between the review and the day of the acceptance, 2026-12-26
        for day, want in (("2026-12-24", R.SHORT_EXPLAINED), ("2026-12-25", R.SHORT), ("2026-12-26", R.SHORT), ("2026-12-27", R.SHORT),
                          # no day that can be compared
                          (None, R.SHORT), ("", R.SHORT), (20261224, R.SHORT), ("2026-12-4", R.SHORT), ("2026-02-31", R.SHORT), ("2026-12-24T00:00:00Z", R.SHORT)):
            self.assertEqual(self.look(base=self.counted(reviewed=day), events=deposit)[0], want, day)
        for there, want in ((True, R.SHORT_EXPLAINED), (None, R.SHORT), (1, R.SHORT), ("true", R.SHORT)):
            self.assertEqual(self.look(base=self.counted(in_custody=there), events=deposit)[0], want, there)
        # nothing arrived: the status is the one without the deposit, also when that review is later than the baseline
        for day in ("2026-12-24", "2026-12-27"):
            self.assertEqual((self.look(base=self.counted(in_custody=False, reviewed=day), events=deposit), self.r["if_owed"]),
                             (self.look(base=self.counted()), -2_000_000))

    def test_an_unpaid_deposit_taken_in_after_the_baseline_is_not_in_it(self):
        at = R.seconds("2026-12-26T10:00:00Z")
        for when, want in ((at - 1, R.SHORT_EXPLAINED), (at, R.SHORT), (at + 1, R.SHORT)):
            self.assertEqual(self.look(base=self.counted(), events=[self.TAKEN_IN | {"timestamp": when}])[0], want, when)
        # the chain was read before the acceptance: what came between the two is not in the balance
        read = {"counted_from": {"time": "2026-12-26T09:50:00Z", "block": None}}
        for when, want in ((at - 601, R.SHORT_EXPLAINED), (at - 600, R.SHORT), (at - 1, R.SHORT)):
            self.assertEqual(self.look(base=self.counted(entry=read), events=[self.TAKEN_IN | {"timestamp": when}])[0], want, when)
        self.look(base=self.counted(), events=[self.TAKEN_IN])
        for since in (None, "", "2026-12-24"):
            r = self.r | {"held_back": [self.r["held_back"][0] | {"since": since}]}
            self.assertEqual(R.held_not_in_baseline(r, self.counted()), 5_000_000, since)
        r = self.r | {"held_back": [{k: v for k, v in self.r["held_back"][0].items() if k != "since"}]}
        self.assertEqual(R.held_not_in_baseline(r, self.counted()), 5_000_000)

    def test_only_a_baseline_of_the_asset_in_its_decimals_counts_a_deposit(self):
        self.look(base=self.counted(), events=[self.TAKEN_IN])
        other = self.counted()
        other["assets"]["doge:COIN"]["decimals"] = 9
        for base in (other, self.counted() | {"assets": {}}):
            self.assertEqual(R.held_not_in_baseline(self.r, base), 5_000_000)

    def test_one_counted_deposit_does_not_cover_for_another(self):
        for amt, want in ((10, R.SHORT_EXPLAINED), (11, R.SHORT)):  # dust is ten units
            events = [self.TAKEN_IN, event(10, "ergo", "doge", amt, "COMPLETED", paymentTxId="")]
            self.assertEqual((self.look(base=self.counted(), events=events), self.r["if_owed"]), ((want, []), -7_000_000 - amt * 100))
        both = self.counted(more={"10": {"in_custody": True, "finding": "f", "reviewed": "2026-12-24"}})
        self.assertEqual(self.look(base=both, events=events)[0], R.SHORT_EXPLAINED)

    def test_a_baseline_that_names_the_deposits_it_counts_needs_no_date(self):
        look = lambda ids, when=self.TAKEN_IN["timestamp"], **review: self.look(
            base=self.counted(entry={"held_counted": ids}, **review), events=[self.TAKEN_IN | {"timestamp": when}])[0]
        for day in ("2026-12-20", "2026-12-26", "2026-12-28", None):  # the day of the review plays no part
            self.assertEqual((look([9], reviewed=day), look([8, 9, 10], reviewed=day)), (R.SHORT_EXPLAINED, R.SHORT_EXPLAINED), day)
            self.assertEqual((look([], reviewed=day), look([8, 90], reviewed=day)), (R.SHORT, R.SHORT), day)
        for ids in (None, 9, "9", {"9": 9}, {9}, ["9"], [9.0]):  # no list of numbers: nothing is counted, and the older rule does not step in
            self.assertEqual(look(ids), R.SHORT, ids)
        for there in (None, 1, "true"):
            self.assertEqual(look([9], in_custody=there), R.SHORT, there)
        base = self.counted(entry={"held_counted": [9]})
        self.assertEqual(self.look(base=base | {"reviewed_unpaid_events": {}}, events=[self.TAKEN_IN])[0], R.SHORT)
        # nothing arrived: not counted by the baseline, and not held either
        self.assertEqual((look([9], in_custody=False), self.r["if_owed"]), (R.SHORT_EXPLAINED, -2_000_000))
        self.look(base=base, events=[self.TAKEN_IN])
        self.assertEqual(R.held_not_in_baseline(self.r, base), 0)
        base["assets"]["doge:COIN"]["decimals"] = 9
        self.assertEqual(R.held_not_in_baseline(self.r, base), 5_000_000)
        # named, but taken in after the time the baseline counts from: the balance cannot hold it, and it hides a loss of 0.05
        at = R.seconds("2026-12-26T10:00:00Z")
        for when, want in ((at - 1, R.SHORT_EXPLAINED), (at, R.SHORT), (R.seconds("2026-12-26T12:00:00Z"), R.SHORT)):
            self.assertEqual((look([9], when=when), self.r["balance"]), (want, -2_000_000), when)
        read = {"held_counted": [9], "counted_from": {"time": "2026-12-26T09:50:00Z", "block": None}}  # the chain was read before the acceptance
        for when, want in ((at - 601, R.SHORT_EXPLAINED), (at - 600, R.SHORT)):
            self.assertEqual(self.look(base=self.counted(entry=read), events=[self.TAKEN_IN | {"timestamp": when}])[0], want, when)
        self.look(base=self.counted(), events=[self.TAKEN_IN])
        for x in ({"since": None}, {"since": ""}, {"since": "2026-12-24"}, {"since": "none"}):
            r = self.r | {"held_back": [self.r["held_back"][0] | x]}
            self.assertEqual(R.held_not_in_baseline(r, self.counted(entry={"held_counted": [9]})), 5_000_000, x)
        r = self.r | {"held_back": [{k: v for k, v in self.r["held_back"][0].items() if k != "since"}]}
        self.assertEqual(R.held_not_in_baseline(r, self.counted(entry={"held_counted": [9]})), 5_000_000)
        # event 1 is not the value true
        one = self.counted(entry={"held_counted": [True]}, more={"1": {"in_custody": True, "finding": "f", "reviewed": "2026-12-24"}})
        self.assertEqual(self.look(base=one, events=[self.TAKEN_IN | {"id": 1}])[0], R.SHORT)

    def accepted(self, base, **kw):
        """The baseline file after today's balance was accepted, read back."""
        s = snap(**kw)
        s["histories"]["ergo"] = s["histories"]["doge"]  # nothing was paid there either
        _, _, result = small(s, base=base)
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "b.json"
            R.accept_baseline(p, result, base, ["doge:COIN"], "why", s, accept_shortfall=True)
            return R.load_baseline(p)

    def test_accepting_writes_the_deposits_that_the_balance_counts(self):
        stopped = lambda i: event(i, "ergo", "doge", 5_000, "COMPLETED", paymentTxId="")
        base = baseline(-2_000_000, held_counted=[77]) | {"reviewed_unpaid_events": {
            "9": {"in_custody": True, "finding": "f"}, "11": {"in_custody": False, "finding": "nothing arrived"}}}
        # 10 and 100 were not reviewed yet, 11 never arrived, 12 is in flight
        b = self.accepted(base, events=[stopped(100), stopped(11), stopped(10), stopped(9), event(12, "ergo", "doge", 5_000)])
        self.assertEqual(b["assets"]["doge:COIN"]["held_counted"], [9, 10, 100])
        self.assertFalse(any("held_counted" in x for h in b["history"] for x in (h, h.get("replaced", {}))))
        self.assertEqual(self.accepted(b)["assets"]["doge:COIN"]["held_counted"], [])

    def test_a_deposit_in_flight_at_the_baseline_and_stopped_after_it_hides_nothing(self):
        """The baseline took it off the balance. Stopped, it lifts the balance by 5,000,000, and then a loss of 5,000,000 brings back the old balance."""
        there = {"reviewed_unpaid_events": {"9": {"in_custody": True, "finding": "f", "reviewed": "2026-12-22"}}}  # before the acceptance
        b = self.accepted(EMPTY | {"assets": {}, "history": []}, custody=13_000_000, events=[event(9, "doge", "ergo", 50_000)]) | there
        entry = b["assets"]["doge:COIN"]
        self.assertEqual((entry["balance"], entry["held_counted"]), (-2_000_000, []))
        entry.update(cause_established=True, evidence="file")
        seized = [event(9, "doge", "ergo", 50_000, {"status": "Seized", "reason": "x"})]
        self.assertEqual((self.look(13_000_000, b, events=seized), self.r["balance"]), ((R.SHORT, ["UNEXPLAINED "]), 3_000_000))
        self.assertEqual((self.look(8_000_000, b, events=seized), self.r["balance"]), ((R.SHORT, []), -2_000_000))
        self.assertEqual(R.held_not_in_baseline(self.r, b), 5_000_000)

    def test_a_counted_deposit_is_still_owed_if_it_is_owed(self):
        """A coin at or above zero: the baseline counts the deposit, and the coin is short all the same if it is owed."""
        for custody in (10_000_000, 11_000_000):
            base = self.counted(recorded=custody - 10_000_000)
            self.assertEqual((self.look(custody, base, events=[self.TAKEN_IN]), self.r["if_owed"]), ((R.UNRESOLVED, []), custody - 15_000_000))
            self.assertEqual(R.held_not_in_baseline(self.r, base), 0)
            self.assertEqual(R.if_owed_line(self.r, base), f"short {R.text(15_000_000 - custody, 8)} if event 9 is owed")

    def test_accepting_a_fall_clears_the_cause(self):
        s = snap(custody=7_000_000)
        base = baseline(-2_000_000, cause_established=True, evidence="file")
        _, _, result = small(s, base=base)
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "b.json"
            R.accept_baseline(p, result, base, ["doge:COIN"], "why", s, accept_shortfall=True)
            b = R.load_baseline(p)
        self.assertIsNone(b["assets"]["doge:COIN"]["cause_established"])
        self.assertIs(b["history"][-1]["replaced"]["cause_established"], True)
        self.assertEqual(self.look(7_000_000, b), (R.SHORT, []))

    def test_other_statuses_are_not_touched(self):
        base = baseline(0, cause_established=True)
        self.assertEqual(self.look(10_000_000, base)[0], R.COVERED)
        self.assertEqual((self.look(10_000_000 - 1_000, base)[0], self.r["within_dust"]), (R.COVERED, True))
        self.assertEqual(self.look(15_000_000, baseline(5_000_000, cause_established=True))[0], R.COVERED)
        self.assertEqual(self.look(10_000_000, base, events=Unresolved.HELD)[0], R.UNRESOLVED)
        self.assertEqual(self.look(0, base, ergo_out=0, cardano_out=0)[0], R.NOTHING)

    def test_verdicts_and_counts(self):
        chain = lambda *statuses: R.rollup_chain({f"A{i}": s for i, s in enumerate(statuses)})
        for statuses, want in (((R.SHORT_EXPLAINED, R.COVERED), "short_explained"), ((R.SHORT_EXPLAINED, R.IN_FLIGHT), "short_explained"),
                               ((R.SHORT_EXPLAINED, R.SHORT), "short"), ((R.SHORT_EXPLAINED, R.UNRESOLVED), "unresolved"),
                               ((R.SHORT_EXPLAINED, R.NOT_READ), "not_read")):
            self.assertEqual(chain(*statuses)["verdict"], want)
        c = chain(R.SHORT_EXPLAINED, R.SHORT)
        self.assertEqual((c["assets_short"], c["assets_short_names"], c["assets_short_explained"], c["assets_short_explained_names"]),
                         (1, ["A1"], 1, ["A0"]))
        every = chain(R.COVERED, R.IN_FLIGHT, R.SHORT, R.SHORT, R.SHORT_EXPLAINED, R.UNRESOLVED, R.NOT_READ, R.NOTHING)
        b = R.rollup_bridge({"a": every, "b": c, "c": chain(R.SHORT_EXPLAINED)}, T0, T1)
        for x in (every, c, b):
            self.assertEqual(sum(x[f"assets_{k}"] for k in ("covered", "nothing_bridged", "in_flight", "short", "short_explained", "unresolved",
                                                            "not_read")), x["assets_total"])
        self.assertEqual((b["verdict"], b["assets_short"], b["assets_short_explained"], b["chains_short"], b["chains_short_explained"]),
                         ("short", 3, 3, 2, 1))
        self.assertEqual(sum(b[f"chains_{v}"] for v in R.WORST_FIRST), b["chains_total"])
        self.assertEqual(R.rollup_bridge({"c": chain(R.SHORT_EXPLAINED), "d": chain(R.COVERED)}, T0, T1)["verdict"], "short_explained")

    def test_a_transfer_in_flight_does_not_hide_an_explained_shortfall(self):
        """One chain with an explained shortfall and a covered asset in flight, and a bridge with another chain in flight."""
        both = R.rollup_chain({"ADA": R.SHORT_EXPLAINED, "MIN": R.IN_FLIGHT, "OTHER": R.COVERED})
        self.assertEqual((both["verdict"], both["assets_short_explained_names"], both["assets_in_flight_names"]), ("short_explained", ["ADA"], ["MIN"]))
        flight = R.rollup_chain({"X": R.IN_FLIGHT})
        self.assertEqual(flight["verdict"], "in_flight")
        for chains in ({"a": both, "b": flight}, {"a": R.rollup_chain({"ADA": R.SHORT_EXPLAINED}), "b": flight}):
            self.assertEqual(R.rollup_bridge(chains, T0, T1)["verdict"], "short_explained")

    def test_after_a_rise_every_figure_is_that_of_the_baseline(self):
        prices = priced(doge__COIN="100")
        d = document(snap(custody=9_000_000) | {"prices": prices}, self.BASE)
        for x in (d["bridge"], d["chains"]["doge"]):
            self.assertEqual([x[k]["usd"] for k in ("shortfall_value", "shortfall_explained_value", "shortfall_unexplained_value")],
                             ["2.00", "2.00", "0.00"])
        d = document(snap(custody=9_000_000) | {"prices": prices}, baseline(-2_000_000))
        self.assertEqual([d["bridge"][k]["usd"] for k in ("shortfall_value", "shortfall_explained_value", "shortfall_unexplained_value")],
                         ["2.00", "0.00", "2.00"])
        self.look(9_000_000)
        self.assertEqual(self.r["balance"], -1_000_000)
        self.assertTrue(R.explained_line("doge:COIN", self.r, self.BASE["assets"]["doge:COIN"]).startswith(
            "BALANCED, TX FEES doge:COIN: 0.02000000, cause: tie (from "))

    def test_the_whole_reason_is_printed(self):
        self.look()
        reason = "Running costs of every payout. " * 12 + "This is not the whole cause."
        lines = R.explained_line("doge:COIN", self.r, {"reason": reason}).splitlines()
        self.assertGreater(len(lines), 3)
        self.assertTrue(all(len(x) <= R.REASON_WIDTH for x in lines) and all(x.startswith("    ") for x in lines[1:]))
        self.assertIn(reason, " ".join(x.strip() for x in lines))

    def test_the_chain_line_names_the_explained_part(self):
        self.look()
        for prices, short in ((priced(doge__COIN="100"), "$2.00"), (priced(), "not priced")):
            line = R.value_line("doge", R.total_values([self.r], prices))
            self.assertEqual(line.split("owed ", 1)[1].split(", ", 1)[1], f'below what is owed: {short}, of which "balanced, tx fees" {short}'
                             + ("" if short != "not priced" else "; left out, no price: COIN"))

    def test_the_poster_has_the_reason_and_the_split(self):
        s = snap(custody=8_000_000) | {"prices": priced(doge__COIN="100")}
        d = document(s, self.BASE)
        a = d["chains"]["doge"]["native_assets"][0]
        self.assertEqual((a["status"], a["baseline"]["reason"], a["baseline"]["cause_established"]), ("short, explained", "tie", True))
        self.assertEqual((a["shortfall_value"]["usd"], d["chains"]["doge"]["verdict"]), ("2.00", "short_explained"))
        fields = ("shortfall_value", "shortfall_explained_value", "shortfall_unexplained_value")
        for x in (d["bridge"], d["chains"]["doge"]):
            self.assertEqual([x[k]["usd"] for k in fields], ["2.00", "2.00", "0.00"])
        for x in (document(s, baseline(-2_000_000, cause_established="partly")),):
            self.assertEqual([x["bridge"][k]["usd"] for k in fields], ["2.00", "0.00", "2.00"])

    def test_the_split_follows_the_rules_for_unpriced_and_unread(self):
        self.look()
        known, lost = self.r, self.r | {"asset": "doge:LOST", "name": "LOST"}
        plain = self.r | {"asset": "doge:PLAIN", "name": "PLAIN", "status": R.SHORT}
        t = R.total_values([known, lost, plain], priced(doge__COIN="100"))
        self.assertEqual([t[k]["text"] for k in ("shortfall_value", "shortfall_explained_value", "shortfall_unexplained_value")],
                         ["$2.00", "$2.00", "not priced"])
        self.assertEqual((t["shortfall_explained_value"]["assets_unpriced_names"], t["shortfall_explained_value"]["complete"]), (["LOST"], False))
        lines = R.value_lines({r["asset"]: r for r in (known, lost, plain)}, priced(doge__COIN="100"))
        self.assertIn('of which "balanced, tx fees" (more than dust): $2.00; 1 such asset has no price and is not in it', lines)
        self.assertIn("of which short: not priced; 1 such asset has no price and is not in it", lines)
        t = R.total_values([known, lost | {"status": R.NOT_READ}], priced(doge__COIN="100"))
        self.assertEqual([t[k]["text"] for k in ("shortfall_explained_value", "shortfall_unexplained_value")], ["$2.00", "not read"])


def trigger_of(e, target=None, **kw):
    """The row our own table has for an event, in agreement with it and unspent."""
    lt = e["lockToken"]
    entry = next(t for t in json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"] if t.get(lt["chain"], {}).get("tokenId") == lt["id"]) if target is None else {}
    return {"box": f"box of {e['id']}", "tx": e["triggerTxId"], "height": 10, "time": e["timestamp"] + 60, "contract": "3:ergo",
            "event": ergo_scan.event_id(e["sourceTxId"]), "source_tx": e["sourceTxId"], "from": e["fromChain"], "to": e["toChain"],
            "from_address": "a", "to_address": e["toAddress"], "amount": e["amount"], "bridge_fee": e["bridgeFee"], "network_fee": e["networkFee"],
            "source_token": lt["id"], "target_token": target or entry[e["toChain"]]["tokenId"], "source_block": "b", "source_height": 1,
            "watchers": 5, "spent": None} | kw


def spent(tx, payment, kind="reward"):
    return {"tx": tx, "height": 11, "time": 0, "kind": kind, "payment": payment}


def handed_out(e, **kw):
    """The row of an event whose fees are handed out as the event list has it."""
    return trigger_of(e, spent=spent(e["spendTxId"], e["paymentTxId"]) if e["spendTxId"] else None, **kw)


def wallet_of(chain, role="lock"):
    return next(w["address"] for w in WALLETS if (w["chain"], w["role"]) == (chain, role))


def ada_wallet(role):
    return next(w["address"] for w in WALLETS if w["chain"] == "cardano" and w["role"] == role)


class CostCase(unittest.TestCase):
    """The real wallets, token map and chain figures of 2026-12-24: ADA is 5,595.436622 short with the cause established. Each test
    pays from the Cardano lock wallet after that baseline."""
    ACCEPTED, SHORT_BY = "2026-12-24T18:25:41Z", 5_595_436_622
    LOCK, COLD, USER = ada_wallet("lock"), ada_wallet("cold"), "addr1user"
    AT = R.seconds(ACCEPTED) + 3600
    assets, by_token = R.load_assets(FIX["tokens"])

    def token(self, key, chain):
        c = self.assets[key]["chains"][chain]
        return {"id": c["token"], "chain": chain, "significantDecimal": self.assets[key]["S"]}

    def event(self, n, key="ergo:RSN", src="ergo", dst="cardano", amt=100_000, **kw):
        t = self.token(key, src)
        return {"id": n, "eventId": ergo_scan.event_id(f"s{n}"), "fromChain": src, "toChain": dst, "amount": str(amt), "bridgeFee": "100", "networkFee": "20",
                "sourceTxId": f"s{n}", "paymentTxId": f"pay{n}", "spendTxId": f"spend{n}", "triggerTxId": f"t{n}", "timestamp": self.AT - 600,
                "status": "COMPLETED", "toAddress": self.USER, "lockToken": t, "originalToken": t} | kw

    def table(self, events, reach=None, rows=None, **kw):
        """Our own trigger table: a trigger for each event unless `rows` is given, read to a day after the baseline."""
        return R.trigger_table([handed_out(e) for e in events] if rows is None else rows, scanned_to=1000,
                               reach=self.AT + 86400 if reach is None else reach, **kw)

    def pay(self, n, ada=3_000_000, fee=400_000, to=None, tokens=99_880, txid=None, at=None, **kw):
        """A Cardano payout of the token of event(n), with `ada` beside it."""
        held = [{"token": self.assets["ergo:RSN"]["chains"]["cardano"]["token"], "amount": tokens}] if tokens else []
        when = self.AT + n if at is None else at
        return {"txid": txid or f"pay{n}", "time": when, "height": 1, "confirmed": True, "fee": fee, "failed": False,
                "inputs": [{"address": self.LOCK, "amount": 900_000_000, "tokens": []}],
                "outputs": [{"address": to or self.USER, "amount": ada, "tokens": held},
                            {"address": self.LOCK, "amount": 900_000_000 - ada - fee, "tokens": []}]} | kw

    def base(self, key="cardano:ADA", balance=-SHORT_BY, **kw):
        row = {"balance": balance, "decimals": self.assets[key]["D"], "reason": "payouts", "accepted": self.ACCEPTED, "cause_established": True,
               "evidence": "file"} | kw
        return {"assets": {key: row}, "reviewed_unpaid_events": {}, "history": []}

    def snap(self, fall, spends, events, chain="cardano", **history):
        s = copy.deepcopy(FIX["snapshot"])
        s["rosen"], s["payout_seen"], s["rosen_error"] = {}, {}, "stub"
        s["events"] = s["events"] + list(events)
        wallet = next(w["address"] for w in WALLETS if w["chain"] == chain and w["role"] == "lock")
        s["chains"][chain]["native"][wallet] -= fall
        s["histories"] = {chain: {"spends": list(spends), "not_covered": [], "notes": [], "read": 2, "from": self.AT - 8 * 86400,
                                  "read_at": self.ACCEPTED} | history}
        s["triggers"] = self.table(events)
        return s

    def look(self, fall, spends, events, base=None, key="cardano:ADA", triggers=None, **history):
        """(status, first words of the alarms of the asset)"""
        base = base or self.base(key)
        self.s = self.snap(fall, spends, events, self.assets[key]["home"], **history)
        self.s["triggers"] = triggers or self.s["triggers"]
        self.result, unknown = R.compute(self.s, self.assets, self.by_token, WALLETS, base)
        self.r = self.result[key]
        alarms, _ = R.judge(self.result, unknown, base, self.s, self.s["events"])
        self.alarms = [a for a in alarms if key in a and a.startswith(("BALANCE", "SPEND", "UNEXPLAINED"))]
        return self.r["status"], [a.split(" " + key)[0] for a in self.alarms]

    def ergo_handout(self):
        lock = next(w["address"] for w in WALLETS if w["chain"] == "ergo" and w["role"] == "lock")
        return {"txid": "spend1", "time": self.AT + 99, "height": 5, "confirmed": True, "fee": 1_100_000, "failed": False,
                "inputs": [{"address": lock, "amount": 10 ** 12, "tokens": []}],
                "outputs": [{"address": R.payouts.NETWORK_WALLET, "amount": 1_500_000, "tokens": []},
                            {"address": R.payouts.EMISSION_WALLET, "amount": 1_500_000, "tokens": []},
                            {"address": lock, "amount": 10 ** 12 - 4_100_000, "tokens": []}, {"address": R.payouts.MINER_FEE, "amount": 1_100_000, "tokens": []}]}


class RunningCosts(CostCase):
    """The allowance for what ordinary payouts cost."""

    def test_an_ordinary_payout_neither_alarms_nor_ends_the_explanation(self):
        self.assertEqual(self.look(3_400_000, [self.pay(1)], [self.event(1)]), (R.SHORT_EXPLAINED, []))
        self.assertEqual((self.r["fall"], self.r["fall_allowed"], self.r["fall_left"]), (3_400_000, 3_400_000, 0))
        lines = "\n".join(R.report_lines(self.result, self.base(), self.s, [], [], {}))
        self.assertIn("since then   fall 3.400000; running cost measured 3.400000: 1 payout 3.400000, 3.400000 each, ceiling 3.400000 each; "
                      "0 moves between own wallets 0.000000, ceiling 0.400000 each; sum of the ceilings 3.400000, no cap on the sum; "
                      "allowed 3.400000; not explained 0.000000\n", lines)
        self.assertIn("    mark         rest 0.000000 (baseline balance less balance less allowed); this run was saved without a mark", lines)
        self.assertIn(f"\nrunning costs: an event earns only if its trigger is in our own table, read from Ergo to height 1000, {R.stamp(self.AT + 86400)}; "
                      "no payout was allowed ahead of the trigger table\n", lines)
        self.assertIn("BALANCED, TX FEES cardano:ADA: 5,598.836622", lines)
        self.assertIn(f"Of it, 3.400000 is measured running cost of payouts since the baseline of {self.ACCEPTED}.",
                      " ".join(R.explained_line("cardano:ADA", self.r, self.base()["assets"]["cardano:ADA"]).split()))
        self.assertEqual(self.look(34_000_000, [self.pay(n) for n in range(1, 11)], [self.event(n) for n in range(1, 11)]), (R.SHORT_EXPLAINED, []))

    def test_a_payout_in_ada_costs_the_same(self):
        e = self.event(1, "cardano:ADA", amt=50_000_000, bridgeFee="1000000", networkFee="500000")
        tx = self.pay(1, ada=48_500_000 + 3_000_000, tokens=0)
        # 48.5 of the 50 leave with the payout, 1.5 stays owed as fees and has been handed out on Ergo; circulating fell by 48.5
        s = self.snap(51_900_000, [tx], [e])
        ergo = next(w["address"] for w in WALLETS if w["chain"] == "ergo" and w["role"] == "lock")
        s["chains"]["ergo"]["tokens"][ergo][self.assets["cardano:ADA"]["chains"]["ergo"]["token"]] += 48_500_000
        r = R.compute(s, self.assets, self.by_token, WALLETS, self.base())[0]["cardano:ADA"]
        self.assertEqual((r["fall"], r["costs"]["measured"], r["costs"]["allowed"], r["fall_left"], r["status"]), (3_400_000, 3_400_000, 3_400_000, 0, R.SHORT_EXPLAINED))

    def test_cost_above_the_ceiling_alarms_for_the_excess(self):
        self.assertEqual(self.look(4_400_000, [self.pay(1, fee=1_400_000)], [self.event(1)]), (R.SHORT, ["BALANCE FELL"]))
        self.assertEqual((self.r["costs"]["measured"], self.r["fall_allowed"], self.r["fall_left"]), (4_400_000, 3_400_000, 1_000_000))
        self.assertIn("not explained 1.000000", self.alarms[0])
        self.assertIn("pay1 1.000000 (payout cost more than the ceiling", self.alarms[0])
        self.assertEqual(self.look(5_400_000, [self.pay(1, ada=5_000_000)], [self.event(1)]), (R.SHORT, ["BALANCE FELL"]))
        self.assertEqual(self.r["fall_left"], 2_000_000)  # two ADA too much beside the tokens

    def test_what_was_paid_above_the_due_amount_is_not_a_cost_even_below_the_ceiling(self):
        """Bitcoin's ceiling leaves room above an ordinary cost; an overpayment may not hide in it."""
        lock = next(w["address"] for w in WALLETS if w["chain"] == "bitcoin" and w["role"] == "lock")
        e = self.event(1, "bitcoin:BTC", dst="bitcoin", amt=100_000)
        tx = {"txid": "pay1", "time": self.AT, "height": 9, "confirmed": True, "fee": 300, "failed": False,
              "inputs": [{"address": lock, "amount": 500_000, "tokens": []}],
              "outputs": [{"address": self.USER, "amount": 99_880 + 546 + 2_000, "tokens": []}, {"address": lock, "amount": 397_274, "tokens": []}]}
        self.look(0, [tx], [e], self.base("bitcoin:BTC", -212608), "bitcoin:BTC")
        self.assertEqual([self.r["costs"][k] for k in ("measured", "allowed", "refused_total")], [2_846, 846, 2_000])

    def test_a_fall_larger_than_the_costs_alarms_for_the_rest(self):
        self.assertEqual(self.look(13_400_000, [self.pay(1)], [self.event(1)]), (R.SHORT, ["BALANCE FELL"]))
        self.assertIn("allowed 3.400000; not explained 10.000000", self.alarms[0])
        d = R.dust(self.assets["cardano:ADA"])
        self.assertEqual(self.look(3_400_000 + d, [self.pay(1)], [self.event(1)]), (R.SHORT_EXPLAINED, []))
        self.assertEqual(self.look(3_400_000 + d + 1, [self.pay(1)], [self.event(1)]), (R.SHORT, ["BALANCE FELL"]))

    def test_costs_that_cannot_be_read_allow_nothing(self):
        lost = [("lock", self.LOCK, "SourceError: HTTP 503")]
        for kw in ({"not_covered": lost}, {"not_covered": lost, "read": 0}, {"from": self.AT}):
            self.assertEqual(self.look(3_400_000, [self.pay(1)], [self.event(1)], **kw), (R.SHORT, ["BALANCE FELL"]))
            self.assertIn("running costs could not be read, nothing is allowed for", self.alarms[0])
            doc = R.cost_doc(self.r)
            self.assertEqual((doc["status"], doc["measured"]["text"], doc["payouts"], doc["allowed"]["raw"]), ("not read", "not read", None, 0))
        for histories in ({}, {"cardano": {"spends": [{}], "not_covered": [], "read": 1, "from": 0, "read_at": T0}}):  # none, or a broken one
            s = self.s | {"histories": histories}
            r = R.compute(s, self.assets, self.by_token, WALLETS, self.base())[0]["cardano:ADA"]
            self.assertEqual((r["fall_allowed"], bool(r["costs"]["error"]), r["status"]), (0, True, R.SHORT))

    def test_an_unread_cold_wallet_that_holds_coin_stops_the_allowance(self):
        lost = {"not_covered": [("cold", self.COLD, "SourceError: HTTP 503")]}
        self.assertEqual(self.look(3_400_000, [self.pay(1)], [self.event(1)], **lost), (R.SHORT, ["BALANCE FELL"]))
        self.assertIn(f"nothing is allowed for (cold wallet {self.COLD} holds coin, or did at an earlier run", self.alarms[0])

        def empty(held, role="cold", native=0):
            s = self.snap(3_400_000, [self.pay(1)], [self.event(1)], not_covered=[(role, self.COLD, "HTTP 503")])
            coin = s["chains"]["cardano"]["native"]
            coin[self.LOCK] += coin[self.COLD] - native
            coin[self.COLD] = native
            s["marks"] = {"assets": {}, "held": {"cardano:ADA": held}, "used": [], "older": [], "unusable": []}
            self.result = R.compute(s, self.assets, self.by_token, WALLETS, self.base())[0]
            self.s, self.r = s, self.result["cardano:ADA"]
            return self.r["costs"]["allowed"]
        self.assertEqual(empty([]), 3_400_000)  # empty now and in the earlier runs: named, and the rest still earns
        self.assertIn("not read, so its spends earn nothing: cold wallet", "\n".join(R.report_lines(self.result, self.base(), self.s, [], [], {})))
        self.assertEqual(empty([self.COLD]), 0)  # emptied since
        self.assertEqual(empty([], native=1), 0)
        self.assertEqual(empty([], role="retired", native=1), 3_400_000)
        self.assertEqual(empty([], role="lock"), 0)  # the lock wallet must be read, also when it holds nothing

    def test_only_a_matched_payout_earns(self):
        doubt = {
            "no event": ([self.pay(1, txid="x", to="addr1thief")], []),
            "second payment": ([self.pay(1), self.pay(1, txid="again", at=self.AT + 9)], [self.event(1)]),
            "wrong recipient": ([self.pay(1, to="addr1thief")], [self.event(1)]),
            "event not payable": ([self.pay(1)], [self.event(1, status={"reason": "no"})]),
            "underpaid": ([self.pay(1, tokens=50_000)], [self.event(1)]),
            "matched by amount to a completed event": ([self.pay(1, txid="other")], [self.event(1)])}
        for name, (spends, events) in doubt.items():
            fall = 3_400_000 * len(spends)
            self.assertEqual(self.look(fall, spends, events), (R.SHORT, ["BALANCE FELL"]), name)
            self.assertEqual(self.r["fall_left"], 3_400_000, name)

    def test_only_payouts_after_the_baseline_earn(self):
        before = R.seconds(self.ACCEPTED) - 1
        self.assertEqual(self.look(3_400_000, [self.pay(1, at=before)], [self.event(1, timestamp=before - 600)]), (R.SHORT, ["BALANCE FELL"]))
        # the first payment came before the baseline, its repeat after: the repeat earns nothing
        spends = [self.pay(1, at=before), self.pay(1, txid="again")]
        self.assertEqual(self.look(3_400_000, spends, [self.event(1, timestamp=before - 600)]), (R.SHORT, ["BALANCE FELL"]))
        self.assertEqual(self.look(3_400_000, [self.pay(1, confirmed=False, time=None)], [self.event(1)])[1], ["BALANCE FELL"])

    def test_a_spend_that_earns_nothing_alarms_even_when_other_receipts_hide_it(self):
        """A payout and a theft of 10 ADA, while 10 ADA came in with deposits: the balance shows an ordinary cost."""
        theft = self.pay(2, ada=9_600_000, tokens=0, to="addr1thief", txid="theft")
        self.assertEqual(self.look(3_400_000, [self.pay(1), theft], [self.event(1)]), (R.SHORT_EXPLAINED, ["SPEND NOT ALLOWED FOR"]))
        self.assertIn("1 spend since 2026-12-24T18:25:41Z took 10.000000 that no allowance covers: theft 10.000000 (UNMATCHED SPEND)", self.alarms[0])
        self.assertEqual(self.look(0, [self.pay(1), theft], [self.event(1)])[1], ["SPEND NOT ALLOWED FOR"])

    def test_a_move_between_own_wallets_earns_its_fee_and_no_more_moves_than_payouts_plus_one(self):
        move = lambda i, fee=400_000: self.pay(i, ada=500_000_000, fee=fee, tokens=0, to=self.COLD, txid=f"move{i}")
        self.assertEqual(self.look(400_000, [move(1)], []), (R.SHORT_EXPLAINED, []))
        self.assertEqual(self.look(900_000, [move(1, 900_000)], [])[1], ["BALANCE FELL"])
        self.assertEqual(self.look(800_000, [move(1), move(2)], [])[1], ["BALANCE FELL"])
        self.assertEqual(self.look(4_200_000, [move(2), move(3), self.pay(1)], [self.event(1)]), (R.SHORT_EXPLAINED, []))
        self.assertEqual((self.r["costs"]["moves"], self.r["costs"]["move_cost"]), (2, 800_000))

    def test_many_small_payouts_show_their_number_and_sum(self):
        n = 200
        self.assertEqual(self.look(3_400_000 * n, [self.pay(i) for i in range(1, n + 1)], [self.event(i) for i in range(1, n + 1)])[1], [])
        self.assertIn("running cost measured 680.000000: 200 payouts 680.000000, 3.400000 each", R.cost_text(self.r))
        # the same number of spends, one event: one allowance
        self.look(3_400_000 * n, [self.pay(1, txid=f"p{i}" if i else "pay1", at=self.AT + i) for i in range(n)], [self.event(1)])
        self.assertEqual((self.r["fall_allowed"], self.alarms[0][:12]), (3_400_000, "BALANCE FELL"))

    def test_an_allowance_never_improves_a_status(self):
        """With and without it, the same status, except that an explained shortfall stays explained."""
        held = [self.event(90, "cardano:ADA", src="cardano", dst="ergo", amt=900_000_000, paymentTxId="", spendTxId=None)]
        flight = [self.event(91, "cardano:ADA", src="cardano", dst="ergo", amt=1, paymentTxId=None, spendTxId=None, status="processing")]
        surplus = -self.SHORT_BY - 100_000_000  # custody raised so that the baseline balance is +100
        for name, extra, raised, base, want in (
                ("covered", [], surplus, self.base(balance=100_000_000), R.COVERED), ("in flight", flight, surplus, self.base(balance=99_999_999), R.IN_FLIGHT),
                ("unresolved", held, surplus, self.base(balance=100_000_000), R.UNRESOLVED), ("short", [], 0, self.base(cause_established="partly"), R.SHORT),
                ("explained", [], 0, self.base(), R.SHORT_EXPLAINED), ("short, unpaid deposit", held, 0, self.base(), R.SHORT)):
            self.assertEqual(self.look(raised + 3_400_000, [self.pay(1)], [self.event(1)] + extra, base), (want, []), name)
            self.look(raised + 3_400_000, [], [self.event(1)] + extra, base)
            self.assertEqual(self.r["status"], R.SHORT if want == R.SHORT_EXPLAINED else want, name)
            self.assertEqual(len(self.alarms), 1, name)
        s = self.snap(3_400_000, [self.pay(1)], [self.event(1)])
        s["chains"]["ethereum"] = {"error": "HTTP 503", "read_from": T0, "read_to": T1}
        self.assertEqual(R.compute(s, self.assets, self.by_token, WALLETS, self.base())[0]["cardano:ADA"]["status"], R.NOT_READ)

    def test_costs_that_take_an_asset_from_covered_to_short_alarm(self):
        """Every unit is measured cost, and still the asset is worse than the baseline: that is not a clean run."""
        self.assertEqual(self.look(-self.SHORT_BY + 3_400_000, [self.pay(1)], [self.event(1)], self.base(balance=0)), (R.SHORT, ["BALANCE FELL"]))
        self.assertIn('the asset was "balanced" at the baseline and is "short" now', self.alarms[0])

    def test_a_rise_is_not_touched(self):
        self.assertEqual(self.look(-10_000_000, [self.pay(1)], [self.event(1)]), (R.SHORT_EXPLAINED, ["UNEXPLAINED RISE"]))
        self.assertEqual((self.r["rise"], self.r["fall_allowed"], self.r["status_balance"]), (10_000_000, 0, -self.SHORT_BY))

    def test_a_token_has_none(self):
        base = self.base("ergo:RSN", 0)
        self.look(0, [self.pay(1)], [self.event(1)], base, "ergo:RSN")
        self.assertIsNone(self.r["costs"])
        self.assertIsNone(R.asset_doc(self.r, base, self.s)["running_costs"])
        self.assertEqual(set(R.cost_windows(self.assets, {"assets": {k: {"accepted": T0} for k in self.assets}})), {"cardano", "bitcoin", "ethereum", "doge", "firo"})
        # the cost of a payout is the coin's, whichever asset was paid: the token's own fall stays a fall
        s = self.snap(3_400_000, [self.pay(1)], [self.event(1)])
        r = R.compute(s, self.assets, self.by_token, WALLETS, self.base("ergo:RSN", 10 ** 9))[0]["ergo:RSN"]
        self.assertEqual((r["fall_allowed"], r["fall_left"], r["fall"] > 0), (0, r["fall"], True))

    def test_a_coin_without_a_baseline_has_none(self):
        self.look(3_400_000, [self.pay(1)], [self.event(1)], EMPTY)
        self.assertIsNone(self.r["costs"])

    def test_a_fee_hand_out_on_ergo_is_shown_and_earns_only_with_the_switch_on(self):
        self.assertIs(R.FEE_HANDOUTS_EARN, True)
        assets, _ = R.load_assets(json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"])
        s = {"histories": {"ergo": {"spends": [self.ergo_handout()], "not_covered": [], "notes": [], "read": 1, "from": 0, "read_at": T0}},
             "events": [self.event(1)], "chains": {"ergo": {}}, "triggers": self.table([self.event(1)])}
        s["histories"]["cardano"] = s["histories"]["ergo"] | {"spends": [self.pay(1)]}
        look = lambda: R.running_costs(assets["ergo:ERG"], s, WALLETS, assets, {"accepted": self.ACCEPTED, "decimals": 9, "balance": 0})
        with mock.patch.object(R, "FEE_HANDOUTS_EARN", False):
            c = look()
            self.assertEqual((c["error"], c["handouts"], c["handout_cost"], c["measured"], c["allowed"], c["refused"]), (None, 1, 4_100_000, 0, 0, []))
            self.assertIn("1 fee hand-out on Ergo cost 0.004100000, ceiling 0.008600000 each, not in the allowance",
                          R.cost_text({"costs": c, "D": 9, "fall": 4_100_000, "fall_left": 4_100_000}))
        self.assertEqual([look()[k] for k in ("measured", "allowed")], [4_100_000] * 2)

    def test_a_block_newer_than_the_one_of_the_balances_does_not_count(self):
        s = self.snap(3_400_000, [self.pay(1, height=101)], [self.event(1)])
        for block, allowed in ((101, 3_400_000), (100, 0)):
            s["chains"]["cardano"]["at"] = {"block": block}
            self.assertEqual(R.compute(s, self.assets, self.by_token, WALLETS, self.base())[0]["cardano:ADA"]["fall_allowed"], allowed)

    def test_a_payout_that_confirms_between_the_reads_is_counted_once(self):
        """Run by run: (payouts in the history, fall of the balance) for each reading of the chains. The history is read before the
        balances, so a payout can be in the balance and not in the history. That is a fall, and everything is read again."""
        for shots, reads, want in (([(0, 1), (1, 1)], 2, []), ([(1, 1)], 1, []), ([(0, 0)], 1, []), ([(0, 1)] * 3, 3, ["BALANCE FELL"]),
                                   ([(1, 2), (2, 2)], 2, [])):
            left = [self.snap(3_400_000 * n, [self.pay(i + 1) for i in range(seen)], [self.event(i + 1) for i in range(n)]) for seen, n in shots]
            base, tape = self.base(), mock.MagicMock(replay=False)
            base["assets"] |= {k: {"balance": x["balance"], "decimals": x["D"], "reason": "r", "accepted": self.ACCEPTED} for k, x in R.compute(
                self.snap(0, [], []), self.assets, self.by_token, WALLETS, EMPTY)[0].items() if k != "cardano:ADA"}
            left_events = [self.event(i + 1) for i in range(shots[-1][1])]
            for x in left:  # the event list of a snapshot is read after its balances: it knows of every payout
                x["events"] = left[-1]["events"]
            with mock.patch.object(R, "snapshot", side_effect=lambda *a: left.pop(0)), mock.patch.object(R._http, "_sleep"), \
                    mock.patch.object(R, "read_prices", lambda assets, tape: R.no_prices("test")), \
                    mock.patch.object(R, "read_triggers", lambda: self.table(left_events)), \
                    mock.patch.multiple(R.events_mod, load_events=lambda: [], recheck=lambda rows: (rows, {})):
                s, result, unknown, rows, taken = R.run(WALLETS, self.assets, self.by_token, base, tape)
            alarms, _ = R.judge(result, unknown, base, s, rows)
            self.assertEqual(([a[:12] for a in alarms if "cardano:ADA" in a], len(taken)), (want, reads))

    def test_the_history_is_read_before_the_balances(self):
        order, book = [], lambda *a: order.append("history") or {}
        with mock.patch.multiple(R, read_histories=book, read_chain=lambda c, *a: order.append(c) or {"error": "x"}, read_rosen_assets=lambda: {}), \
                mock.patch.object(R.events_mod, "recheck", lambda rows: (rows, {"read_from": T0, "read_to": T1})):
            R.snapshot(WALLETS, self.assets, [], lambda: 0, {}, {"cardano": 0})
        self.assertEqual(order, ["history", *CHAINS])

    def test_the_poster_has_every_figure_as_text(self):
        base = self.base()
        self.look(3_400_000, [self.pay(1)], [self.event(1)], base)
        d = json.loads(json.dumps(R.asset_doc(self.r, base, self.s)))["running_costs"]
        self.assertEqual({k: d[k]["text"] for k in ("fall", "measured", "allowed", "used", "not_explained", "ceiling_per_payout", "highest_cost")},
                         {"fall": "3.400000", "measured": "3.400000", "allowed": "3.400000", "used": "3.400000", "not_explained": "0.000000",
                          "ceiling_per_payout": "3.400000", "highest_cost": "3.400000"})
        self.assertEqual((d["status"], d["payouts"], d["since"], d["refused_count"], d["reason"]), ("measured", 1, self.ACCEPTED, 0, None))
        self.assertIn("guard config", d["ceiling_per_payout"]["source"])

    def test_accepting_a_baseline_keeps_the_count_that_ends(self):
        base = self.base()
        self.look(3_400_000, [self.pay(1)], [self.event(1)], base)
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "b.json"
            with self.assertRaises(ValueError):
                R.accept_baseline(p, self.result, base, ["cardano:ADA"], "why", self.s)
            falls = R.accept_baseline(p, self.result, base, ["cardano:ADA"], "why", self.s, accept_shortfall=True)
            b = R.load_baseline(p)
        self.assertIn("running cost measured 3.400000: 1 payout", falls[0])
        self.assertIn("allowed 3.400000", b["history"][-1]["running_costs_until_then"])
        self.assertNotIn("running_costs_until_then", b["assets"]["cardano:ADA"])
        self.assertEqual(b["assets"]["cardano:ADA"]["counted_from"], {"time": self.s["chains"]["cardano"]["read_from"], "block": None})


ALL_ASSETS, ALL_BY_TOKEN = R.load_assets(json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"])


def lock_wallet(chain):
    return next(w["address"] for w in WALLETS if w["chain"] == chain and w["role"] == "lock")


class Allowance(CostCase):
    """What one spend earns, on every chain: running_costs() on histories made up for the case."""
    assets, by_token = ALL_ASSETS, ALL_BY_TOKEN

    def costs(self, key, spends, events, chains=None, base=None, triggers=None, **others):
        """The running costs of a coin; triggers: a table instead of the one that bears out every event; others: {chain: spends} of
        further histories."""
        home = self.assets[key]["home"]
        histories = {c: {"spends": x, "not_covered": [], "notes": [], "read": 1, "from": self.AT - 8 * 86400, "read_at": T0}
                     for c, x in ({home: spends} | others).items()}
        s = {"histories": histories, "events": events, "chains": {home: chains or {}}, "triggers": triggers or self.table(events)}
        b = {"accepted": self.ACCEPTED, "decimals": self.assets[key]["D"], "balance": 0} | (base or {})
        c = R.running_costs(self.assets[key], s, WALLETS, self.assets, b)
        self.assertIsNone(c["error"])
        return c

    def brief(self, *a, **kw):
        c = self.costs(*a, **kw)
        return [c[k] for k in ("measured", "allowed", "refused_total")], [x["why"] for x in c["refused"]]

    def tx(self, chain, txid, outputs, fee, tokens=(), **kw):
        """A spend of the lock wallet that has exactly enough coin in it. On the EVM chains the fee is beside the inputs."""
        evm = chain in R.payouts.EVM
        out = [{"address": to, "amount": n, "tokens": list(t)} for to, n, t in outputs]
        if chain == "ergo":
            out.append({"address": R.payouts.MINER_FEE, "amount": fee, "tokens": []})
        amount = sum(o["amount"] for o in out) + (0 if evm or chain == "ergo" else fee)
        return {"txid": txid, "time": self.AT, "height": 9, "confirmed": True, "fee": fee, "failed": False,
                "inputs": [{"address": lock_wallet(chain), "amount": amount, "tokens": list(tokens)}], "outputs": out} | (
                {"input": None, "sent_by_addr": True} if evm else {}) | kw

    def test_the_eight_ceilings(self):
        """Literal figures: (coin beside the payout, chain fee) in the smallest unit, and the cap on the sum for one payout."""
        self.assertEqual(R.COST_LIMIT, {
            "cardano": (3_000_000, 400_000), "ergo": (207_800_000, 1_100_000), "bitcoin": (546, 7_620), "ethereum": (0, 882_175_818_759_120),
            "binance": (0, 52_722_000_000_000), "doge": (1_000_000, 7_330_400), "firo": (500_000, 474_100), "handshake": (1_000, 280_220)})
        self.assertEqual((R.ERGO_FEE_BOXES, R.SUM_MULTIPLE), (7_500_000, 5))
        self.assertEqual({c: R.COST_LIMIT[c][0] + R.SUM_MULTIPLE * f for c, f in R.PAYOUT_FEE_HIGHEST.items()}, {
            "bitcoin": 2_451, "ethereum": 220_543_954_689_780, "binance": 13_180_500_000_000, "doge": 2_832_600, "firo": 618_525, "handshake": 71_055})
        self.assertEqual(set(R.LIMIT_SOURCE), set(R.COST_LIMIT))
        self.assertIn("whole history", R.LIMIT_SOURCE["doge"])
        self.assertIn("One of the two payouts is a weak match: event 4340", R.LIMIT_SOURCE["doge"])
        self.assertIn("only 7 of the 28", R.LIMIT_SOURCE["binance"])

    def eth(self, n, fee, **kw):
        token = self.assets["ergo:RSN"]["chains"]["ethereum"]["token"]
        held = [{"token": token, "amount": 99_880}]
        return self.tx("ethereum", f"pay{n}", [(self.USER, 0, held)], fee, held, **kw)

    def test_the_sum_is_capped_where_the_ceiling_is_a_multiple(self):
        n, one = 18, 5 * 44_108_790_937_956
        events = [self.event(i, dst="ethereum") for i in range(1, n + 1)]
        # each at the old ceiling, 20 times the fee of a move
        c = self.costs("ethereum:ETH", [self.eth(i, 1_811_274_755_772_160) for i in range(1, n + 1)], events)
        self.assertEqual((c["cap"], c["allowed"], c["ceilings"]), (n * one, n * one, n * 20 * 44_108_790_937_956))
        self.assertEqual(c["refused_total"], n * (1_811_274_755_772_160 - one))
        self.assertIn("payout: the sum of the costs is above its cap", {x["why"] for x in c["refused"]})
        line = R.cost_text({"costs": c, "D": 18, "fall": 0, "fall_left": 0})
        self.assertIn("sum of the ceilings 0.015879164737664160, capped at 0.003969791184416040; allowed 0.003969791184416040", line)
        # the ordinary fees of the month are far below, and one costly payout among cheap ones is not refused
        fees = [10_170_379_663_128] * (n - 1) + [20 * 44_108_790_937_956]
        c = self.costs("ethereum:ETH", [self.eth(i, f) for i, f in enumerate(fees, 1)], events)
        self.assertEqual((c["allowed"], c["refused"]), (sum(fees), []))
        # one move is allowed without a payout, under the same cap
        move = self.tx("ethereum", "m", [(next(w["address"] for w in WALLETS if w["chain"] == "ethereum" and w["role"] == "cold"), 5, [])], one + 7)
        self.assertEqual(self.brief("ethereum:ETH", [move], [])[0], [one + 7, one, 7])

    def test_an_evm_payout_pays_its_fee_only_if_the_wallet_sent_it(self):
        e = [self.event(1, dst="ethereum")]
        self.assertEqual(self.brief("ethereum:ETH", [self.eth(1, 1000)], e)[0], [1000, 1000, 0])
        c = self.costs("ethereum:ETH", [self.eth(1, 1000, sent_by_addr=False)], e)
        self.assertEqual((c["payouts"], c["measured"]), (1, 0))

    def test_a_payout_of_coin_on_ergo_takes_its_fees_with_it(self):
        e = self.event(1, "ergo:ERG", "cardano", "ergo", amt=10 ** 10, bridgeFee="100000000", networkFee="50000000", toAddress="9user", spendTxId="pay1")
        box, out = 1_500_000, 10 ** 10 - 150_000_000
        bridge = next(w["address"] for w in WALLETS if w["chain"] == "ergo" and w["role"] == "fee" and w["address"] not in (
            R.payouts.NETWORK_WALLET, R.payouts.EMISSION_WALLET))
        tx = self.tx("ergo", "pay1", [("9user", out + 200_300_000, []), (bridge, box + 100_000_000, []), (R.payouts.NETWORK_WALLET, box + 50_000_000, [])], 1_100_000)
        self.assertEqual(self.brief("ergo:ERG", [tx], [e]), ([200_300_000 + 2 * box + 1_100_000] * 2 + [0], []))

    def test_too_much_coin_beside_a_token_on_ergo_is_refused_below_the_ceiling(self):
        e = self.event(1, "cardano:ADA", "cardano", "ergo", toAddress="9user", spendTxId="pay1")
        ada = [{"token": self.assets["cardano:ADA"]["chains"]["ergo"]["token"], "amount": 99_880}]
        tx = self.tx("ergo", "pay1", [("9user", 200_300_000 + 5_000_000, ada)], 1_100_000, ada)
        self.assertEqual(self.brief("ergo:ERG", [tx], [e])[0], [206_400_000, 201_400_000, 5_000_000])

    def test_a_payout_with_an_extra_output_earns_nothing_and_no_move(self):
        extra = self.pay(1)
        extra["outputs"].append({"address": "addr1other", "amount": 100_000, "tokens": []})
        extra["inputs"][0]["amount"] += 100_000
        move = lambda i: self.pay(i, ada=500_000_000, tokens=0, to=self.COLD, txid=f"move{i}")
        self.assertEqual(self.brief("cardano:ADA", [extra], [self.event(1)]), ([0, 0, 3_500_000], ["EXTRA OUTPUT"]))
        c = self.costs("cardano:ADA", [extra, move(2), move(3)], [self.event(1)])
        self.assertEqual((c["moves"], c["allowed"], c["refused_total"]), (1, 400_000, 3_900_000))

    def btc(self, amount, fee=300, **kw):
        return self.tx("bitcoin", "pay1", [(self.USER, amount, [])], fee, **kw)

    def handout(self, network=(0, ()), **kw):
        """ergo_handout() with (coin, tokens) more in the box of the network fee."""
        x = self.ergo_handout()
        x["outputs"][0] |= {"amount": 1_500_000 + network[0], "tokens": list(network[1])}
        x["outputs"][2]["amount"] -= network[0]
        return x | kw

    def test_the_fees_really_taken_count_and_a_blocked_payout_is_refused_less_what_was_due(self):
        e = self.event(1, "bitcoin:BTC", dst="bitcoin", amt=100_000)
        reward = self.handout((0, [{"token": self.assets["bitcoin:BTC"]["chains"]["ergo"]["token"], "amount": 200}]))
        paid = self.btc(99_800 + 546)
        self.assertEqual(self.brief("bitcoin:BTC", [paid], [e], ergo=[reward]), ([846, 846, 0], []))
        # without the Ergo history it is not checked: only its cost, less what the event was due, is not covered
        self.assertEqual(self.brief("bitcoin:BTC", [paid], [e]), ([0, 0, 766], ["NOT CHECKED"]))
        # nothing was due to a rejected event, so all of it is not covered
        self.assertEqual(self.brief("bitcoin:BTC", [self.btc(99_880 + 546)], [e | {"status": {"reason": "no"}}])[0], [0, 0, 100_726])

    def test_a_payout_of_dust_earns_if_its_trigger_is_there(self):
        """The rule before this one refused it. Now a payout of any size needs its trigger, and one of dust needs nothing more."""
        e = [self.event(i, amt=1, bridgeFee="0", networkFee="0", spendTxId=None) for i in range(1, 11)]
        spends = [self.pay(i, tokens=1) for i in range(1, 11)]
        self.assertEqual(self.brief("cardano:ADA", spends, e), ([34_000_000, 34_000_000, 0], []))
        got = self.brief("cardano:ADA", spends, e, triggers=self.table([], rows=[]))
        self.assertEqual((got[0], set(got[1])), ([0, 0, 34_000_000], {"no trigger in our own table for this event, the table is read to height 1000"}))
        e, pay = self.event(1, amt=121), [self.pay(1, tokens=1)]
        self.assertEqual(self.brief("ergo:ERG", [self.handout()], [e], cardano=pay), ([4_100_000, 4_100_000, 0], []))
        self.assertEqual(self.brief("ergo:ERG", [self.handout()], [e], cardano=pay, triggers=self.table([], rows=[])),
                         ([0, 0, 4_100_000], ["fee hand-out: no trigger in our own table for this event, the table is read to height 1000"]))

    def test_a_hand_out_earns_only_with_a_payout_and_up_to_its_ceiling(self):
        e, pay = self.event(1), [self.pay(1)]
        self.assertEqual(self.brief("ergo:ERG", [self.handout()], [e], cardano=pay), ([4_100_000, 4_100_000, 0], []))
        none = ([0, 0, 4_100_000], ["fee hand-out of an event whose payout our readers did not find"])
        self.assertEqual(self.brief("ergo:ERG", [self.handout()], [e]), none)
        self.assertEqual(self.brief("ergo:ERG", [self.handout()], [e], cardano=[]), none)
        for status in ("processing", {"reason": "no"}):
            self.assertEqual(self.brief("ergo:ERG", [self.handout()], [e | {"paymentTxId": None, "status": status}], cardano=[]), none)
        self.assertEqual(self.brief("ergo:ERG", [self.handout()], [e | {"status": {"reason": "no"}}], cardano=pay), none)
        # six fee boxes' worth of coin in a contract box: the ceiling is five and the chain fee
        permit = self.handout()
        permit["outputs"].append({"address": R.book_of(WALLETS, self.assets).permit["ergo"], "amount": 6_000_000, "tokens": []})
        permit["outputs"][2]["amount"] -= 6_000_000
        self.assertEqual(self.brief("ergo:ERG", [permit], [e], cardano=pay)[0], [10_100_000, 8_600_000, 1_500_000])
        stranger = self.handout()
        stranger["outputs"].append({"address": "9other", "amount": 1_000, "tokens": []})
        stranger["outputs"][2]["amount"] -= 1_000
        self.assertEqual(self.brief("ergo:ERG", [stranger], [e], cardano=pay), ([0, 0, 4_101_000], ["EXTRA OUTPUT"]))
        self.assertEqual(self.brief("ergo:ERG", [self.handout(txid="t1")], [e], cardano=pay), ([0, 0, 4_100_000], ["not the payout of an event (trigger)"]))
        fee = [{"token": self.assets["ergo:RSN"]["chains"]["ergo"]["token"], "amount": 120}]
        self.assertEqual(self.brief("ergo:ERG", [self.handout((0, fee))], [e], cardano=pay)[0], [4_100_000, 4_100_000, 0])  # a token fee is no coin

    def test_a_hand_out_whose_payout_nobody_could_look_for_is_not_refused(self):
        """The history of Cardano was not read. The costs of ERG are then not measured, and that is not an alarm of its own."""
        def look(fall, unread=("cardano",), hands=None, mark=None, table=None):
            events = [self.event(1), self.event(2, dst="ethereum")]
            hands = [self.handout()] if hands is None else hands
            s = {"histories": {c: {"spends": x, "not_covered": [("lock", "w", "HTTP 503")] if c in unread else [], "notes": [], "read": c not in unread, "from": self.AT - 8 * 86400, "read_at": T0}
                               for c, x in (("ergo", hands), ("cardano", [] if "cardano" in unread else [self.pay(1)]), ("ethereum", []))},
                 "events": events, "chains": {"ergo": {}}, "triggers": table or self.table(events)}
            b = {"accepted": self.ACCEPTED, "decimals": 9, "balance": 0}
            r = {"balance": -fall, "D": 9, "dust": 10, "costs": R.running_costs(self.assets["ergo:ERG"], s, WALLETS, self.assets, b), "mark": mark}
            R.split_fall(r, b)
            return r
        r = look(4_100_000)
        c = r["costs"]
        self.assertEqual((c["error"], c["chain_not_read"], c["allowed"], c["refused"]),
                         ("the history of cardano was not read, so nobody looked for the payouts behind some fee hand-outs", True, 0, []))
        self.assertEqual([(R.fell(x), R.fall_not_checked(x), R.refused_beyond_dust(x)) for x in (r, look(4_100_010), look(4_100_011), look(10 ** 12))],
                         [(True, True, False), (True, True, False), (True, False, False), (True, False, False)])
        self.assertEqual([R.fall_not_checked(look(4_100_000, mark={"raw": x})) for x in (0, -11)], [True, False])
        # read, and not there: refused as before. The same for a chain that was read while another was not
        for unread in ((), ("ethereum",)):
            r = look(4_100_000, unread)
            self.assertEqual((r["costs"]["error"], r["costs"]["allowed"], R.fell(r)), (None, 4_100_000, False))
        gone = self.handout(txid="spend2")
        self.assertEqual(look(0, ("cardano",), [gone])["costs"]["refused_total"], 4_100_000)
        # a second hand-out of the same event is refused in any case, and a broken table is a cause of its own
        again = self.handout(txid="0xspend1", time=self.AT + 200)
        self.assertNotIn("chain_not_read", look(0, table=R.trigger_table(error="broken"))["costs"])
        rows = [{"txid": t, "class": "reward", "rule": "txid", "alarms": [], "event": {"id": 1, "eventId": self.event(1)["eventId"]}, "fees_taken": {"bridge": 0},
                 "fees_declared": {"bridge": 0}, "native_paid": 0} for t in ("spend1", "0xspend1")]
        c = R.add_up("ergo", rows, {"spend1": self.handout(), "0xspend1": again}, {1: self.event(1)}, R.book_of(WALLETS, self.assets), {}, lambda tx: True, {},
                     lambda *a: (R.EARNS, None), {"cardano"})
        self.assertEqual((c["not_looked_for"], c["refused_total"], c["chains_not_read"]), (4_100_000, 4_100_000, {"cardano"}))

    def test_erg_fees_above_what_the_event_leaves_for_them_are_refused(self):
        e = self.event(1, "ergo:ERG", amt=100_000_000, bridgeFee="0", networkFee="2000000")
        rs = self.assets["ergo:ERG"]["chains"]["cardano"]["token"]

        def pay(units):
            tx = self.pay(1, tokens=units)
            tx["outputs"][0]["tokens"][0]["token"] = rs
            return [tx]
        due = pay(98_000_000)
        self.assertEqual(self.brief("ergo:ERG", [self.handout((2_000_000, ()))], [e], cardano=due), ([4_100_000, 4_100_000, 0], []))
        self.assertEqual(self.brief("ergo:ERG", [self.handout((5_000_000, ()))], [e], cardano=due)[0], [7_100_000, 4_100_000, 3_000_000])
        # the guards may take more than was declared if they pay out less by as much
        self.assertEqual(self.brief("ergo:ERG", [self.handout((5_000_000, ()))], [e], cardano=pay(95_000_000))[0], [4_100_000, 4_100_000, 0])
        # more than the whole event is no ordinary cost at all, and without a payout only the declared fee is left out
        self.assertEqual(self.brief("ergo:ERG", [self.handout((100_000_001, ()))], [e], cardano=due), ([0, 0, 104_100_001], ["OVERPAID"]))
        self.assertEqual(self.brief("ergo:ERG", [self.handout((5_000_000, ()))], [e], cardano=[])[0], [0, 0, 7_100_000])

    def test_a_payout_of_an_event_already_paid_before_the_baseline_earns_nothing(self):
        before = R.seconds(self.ACCEPTED) - 3600
        first, again = self.pay(1, txid="first", at=before), self.pay(1)  # the recorded payment is the second one
        self.assertEqual(self.brief("cardano:ADA", [first, again], [self.event(1, timestamp=before - 600)]),
                         ([0, 0, 3_400_000], ["the event was already paid before the count starts"]))
        both_after = [self.pay(1, txid="first", at=self.AT - 9), again]
        self.assertEqual(self.brief("cardano:ADA", both_after, [self.event(1, timestamp=before)])[0], [3_400_000, 3_400_000, 3_400_000])

    def test_the_count_starts_where_the_baseline_balance_was_read(self):
        t = R.seconds(self.ACCEPTED)
        allowed = lambda at, height, start: self.costs("cardano:ADA", [self.pay(1, at=at, height=height)], [self.event(1, timestamp=t - 900)],
                                                       base={"counted_from": start} if start else {})["allowed"]
        early = {"time": R.stamp(t - 120), "block": None}
        for at, height, start, want in ((t - 60, 1, None, 0), (t - 60, 1, early, 3_400_000), (t - 121, 1, early, 0), (t - 120, 1, early, 3_400_000),
                                        (t + 300, 100, early | {"block": 100}, 0), (t - 200, 101, early | {"block": 100}, 3_400_000)):
            self.assertEqual(allowed(at, height, start), want, (at - t, height, start))

    def test_a_spend_that_is_not_confirmed_is_not_counted(self):
        for when in (None, self.AT):
            c = self.brief("cardano:ADA", [self.pay(1, confirmed=False, time=when)], [self.event(1)])  # costs() checks that nothing failed
            self.assertEqual(c, ([0, 0, 0], []))

    def test_which_histories_are_read_and_from_when(self):
        week = 7 * 86400
        base = lambda **when: {"assets": {k: {"accepted": R.stamp(t)} for k, t in when.items()}}
        day = R.seconds(self.ACCEPTED)
        name = {"ada": "cardano:ADA", "erg": "ergo:ERG", "rsn": "ergo:RSN"}
        look = lambda **when: R.cost_windows(self.assets, base(**{name[k]: t for k, t in when.items()}))
        self.assertEqual(look(ada=day, rsn=day), {"cardano": day - week})
        # the ERG baseline is newer: its history still starts with the earliest; it is older: the payouts it needs are read
        self.assertEqual(look(ada=day, erg=day + 100), {"cardano": day - week, "ergo": day - week, "bitcoin-runes": day + 100 - week})
        self.assertEqual(look(ada=day + 100, erg=day), {c: day - week for c in ("cardano", "ergo", "bitcoin-runes")})
        b = base(**{"cardano:ADA": day})
        b["assets"]["cardano:ADA"]["counted_from"] = {"time": R.stamp(day - 120), "block": 5}
        self.assertEqual(R.cost_windows(self.assets, b), {"cardano": day - 120 - week})

    def test_the_histories_are_read_again_with_the_chains(self):
        reads, lists = [], [[event(1, "doge", "ergo", 5)], [], []]
        with mock.patch.multiple(R, read_histories=lambda *a: reads.append(1) or {"n": len(reads)}, read_chain=lambda c, *a: {"error": "x"},
                                 read_rosen_assets=lambda: {}), \
                mock.patch.object(R.events_mod, "recheck", lambda rows: (lists.pop(0) if len(lists) > 1 else lists[0], {})):
            s = R.snapshot([], self.assets, [], lambda: 0, {}, {"cardano": 0})
        self.assertEqual((s["event_reads"], s["histories"]), (len(reads), {"n": len(reads)}))
        self.assertGreater(len(reads), 1)

    def test_a_baseline_in_other_decimals_has_no_allowance(self):
        b = {"accepted": self.ACCEPTED, "decimals": 7, "balance": 0}
        self.assertIsNone(R.running_costs(self.assets["cardano:ADA"], {"histories": {}}, WALLETS, self.assets, b))

    def test_the_hand_out_ceiling_and_the_cap_are_in_the_file(self):
        doc = lambda key, *a, **kw: R.cost_doc({"costs": self.costs(key, *a, **kw), "D": self.assets[key]["D"], "home": self.assets[key]["home"],
                                                "fall": 0, "fall_allowed": 0, "fall_left": 0, "rest": 0, "gap": 0, "mark": None})
        d = doc("ergo:ERG", [self.handout()], [self.event(1)], cardano=[self.pay(1)])
        self.assertEqual((d["ceiling_per_fee_hand_out"]["text"], d["sum_of_ceilings"]["text"], d["cap_on_the_sum"]), ("0.008600000", "0.008600000", None))
        d = doc("bitcoin:BTC", [self.btc(99_880 + 546)], [self.event(1, "bitcoin:BTC", dst="bitcoin", amt=100_000)])
        self.assertEqual((d["ceiling_per_fee_hand_out"], d["sum_of_ceilings"]["raw"], d["cap_on_the_sum"]["raw"]), (None, 8_166, 2_451))


def row_of(*values):
    return dict(zip(("id", "eventId", "fromChain", "toChain", "toAddress", "amount", "bridgeFee", "networkFee", "sourceTxId", "paymentTxId", "spendTxId",
                     "triggerTxId", "timestamp", "status"), values))


# (row of the event list, row of our own table), as they are, less the parts of each that no rule looks at
ONE_UNIT = [
    (row_of(2345, "bdfd3c6f885099961dce52650ba2f48280c6e65e2e55c84a53a85a7c492cd0ee", "bitcoin", "ergo", "9hwz32VmdawLgkupj19NJd8jnLyRY1PoV7m5CaoykyYFwwkAZ6o",
            "103988", "11018", "302", "032354317a65dbb631d39390fc6a94f7fa5a8169a9272d40ea87ea6c9a7a833e",
            "dfcb9ff955fbffeda16ae852ab65bb9d719b15a612b44a47eae5eae39ec16e81", "dfcb9ff955fbffeda16ae852ab65bb9d719b15a612b44a47eae5eae39ec16e81",
            "dc08f418da1dfd76204d14777a8e048383a8e66212b5fccdffe434b0a3f55f51", 1732113341, "COMPLETED"),
     {"box": "ee16190907096c2c541635caba7800ad6dc77831d18abc358f168e00143432cb", "height": 1399919, "time": 1732116215,
      "event": "bdfd3c6f885099961dce52650ba2f48280c6e65e2e55c84a53a85a7c492cd0ee",
      "source_tx": "032354317a65dbb631d39390fc6a94f7fa5a8169a9272d40ea87ea6c9a7a833e", "to": "ergo",
      "to_address": "9hwz32VmdawLgkupj19NJd8jnLyRY1PoV7m5CaoykyYFwwkAZ6o", "amount": "103989", "bridge_fee": "11018", "network_fee": "302",
      "target_token": "7a51950e5f548549ec1aa63ffdc38279505b11e7e803d01bcf8347e0123c88b0",
      "spent": {"tx": "dfcb9ff955fbffeda16ae852ab65bb9d719b15a612b44a47eae5eae39ec16e81", "height": 1399954, "time": 1732119301, "kind": "reward", "payment": "", "outputs_to_recipient": 1, "paid_to_recipient": "92669"}}),
    (row_of(2449, "4454c03e62137a1a30803e00ef4e7f4747b0eb4dbfd8b6690905ad3f8f66be36", "bitcoin", "cardano", "addr1q8uc34zxpgmp7n54xlxkh08pmk0fn5km609axtm55efrs5pgk6a39kre3x976tzdwl0v9ymmc7n0qjep8rt26yvr5t0qj7u49h",
            "100017249", "500086", "4409", "2075747f89b42b33820951d5f97f7d25a04c7441fc6781dfc22dbeeee72753e6",
            "bd7272b9a216097cbaa2ed1bedb5435335039245f1baede09f4628f43313dc8b", "aab25cf104aa104aba20bd69b2131abd63d8a21cdcb3416dfb1989e9376dfea1",
            "93da09784f8c6cff2673bca98b3e58c3e138c4f0aa24f36ec99ab525384d1467", 1732752897, "COMPLETED"),
     {"box": "1bf82fdbf1de62707d7a16653de645e492ac65b9a5b90f1b9908feaab1a731b8", "height": 1405206, "time": 1732754894,
      "event": "4454c03e62137a1a30803e00ef4e7f4747b0eb4dbfd8b6690905ad3f8f66be36",
      "source_tx": "2075747f89b42b33820951d5f97f7d25a04c7441fc6781dfc22dbeeee72753e6", "to": "cardano",
      "to_address": "addr1q8uc34zxpgmp7n54xlxkh08pmk0fn5km609axtm55efrs5pgk6a39kre3x976tzdwl0v9ymmc7n0qjep8rt26yvr5t0qj7u49h",
      "amount": "100017250", "bridge_fee": "500086", "network_fee": "4409",
      "target_token": "2dbc49f682ad21f6d18705cf446f9f7a277731ab70ae21a454f888b2.7273425443",
      "spent": {"tx": "aab25cf104aa104aba20bd69b2131abd63d8a21cdcb3416dfb1989e9376dfea1", "height": 1405877, "time": 1732836517, "kind": "reward", "payment": "bd7272b9a216097cbaa2ed1bedb5435335039245f1baede09f4628f43313dc8b"}}),
    (row_of(3080, "4b81a6d35d78f08525ccccef9f8349a4163aa79e9efc921d25d19a8f30831e3b", "bitcoin", "ergo", "9fUBHUXfduFkCvHcx1eMV799a8uUp3wxYh4WkNNLwhLtURmPMWh",
            "1660497", "9770", "360", "eed8b4e737672691d302585d0e77c287d51f1b7adcb4855bdbb71ee04b3eefad",
            "10ace019145890becf62ddca7afde878f22f7fe74e988e68bbd877f05c8216fb", "10ace019145890becf62ddca7afde878f22f7fe74e988e68bbd877f05c8216fb",
            "cf425673d7f7a8ddc096fdd4288d31384a665baa9047fd5242d16c3f98b4f036", 1735279347, "COMPLETED"),
     {"box": "e43f78ea4882e08d3c00052ea729aae6131945178a1c84a56a37764c033191a5", "height": 1426092, "time": 1735280995,
      "event": "4b81a6d35d78f08525ccccef9f8349a4163aa79e9efc921d25d19a8f30831e3b",
      "source_tx": "eed8b4e737672691d302585d0e77c287d51f1b7adcb4855bdbb71ee04b3eefad", "to": "ergo",
      "to_address": "9fUBHUXfduFkCvHcx1eMV799a8uUp3wxYh4WkNNLwhLtURmPMWh", "amount": "1660498", "bridge_fee": "9770", "network_fee": "360",
      "target_token": "7a51950e5f548549ec1aa63ffdc38279505b11e7e803d01bcf8347e0123c88b0",
      "spent": {"tx": "10ace019145890becf62ddca7afde878f22f7fe74e988e68bbd877f05c8216fb", "height": 1426160, "time": 1735287769, "kind": "reward", "payment": "", "outputs_to_recipient": 1, "paid_to_recipient": "1650368"}}),]


# the same of event 4928, whose reward names the id of the event list and not the one the payout has on chain
OTHER_ID = (
    row_of(4928, "208d7e918d321108ce474142d22e09e477eef956cf8142551c6bc4c9b7a98c05", "cardano", "binance", "0x534bbb774b98c6d836956af02f67e9bbfa0955db",
           "700000000000", "17346384754", "163316213", "ba5666cc0f7d9ad46efb7e416e2cb6129fe7b8da2c746c497794b0bb2ae2b652",
           "0x4b2e6a7055db56ba42d97b4bee48eb874f2bd6af55efd6913edc6536ca8e4993", "6bab27a1fa7449dc3770fbcd730f861e183ff8f1225539df3fba454d6637eaed",
           "89712a93cff6c2c0a546341903b4ab82c3599130bee79399f288183779003eb1", 1763136746, "COMPLETED"),
    {"box": "e8d7a494e88c77fe6f42078d99353cf1e09877ea64011b481034f7cfaf9a44eb", "height": 1656142, "time": 1763138145, "event":
     "208d7e918d321108ce474142d22e09e477eef956cf8142551c6bc4c9b7a98c05", "source_tx":
     "ba5666cc0f7d9ad46efb7e416e2cb6129fe7b8da2c746c497794b0bb2ae2b652", "to": "binance", "to_address": "0x534bbb774b98c6d836956af02f67e9bbfa0955db",
     "amount": "700000000000", "bridge_fee": "17346384754", "network_fee": "163316213", "target_token": "0xe0e8a04242f35b95dc64b07e0eae23a8e43a78e4",
     "spent": {"tx": "6bab27a1fa7449dc3770fbcd730f861e183ff8f1225539df3fba454d6637eaed", "height": 1656155, "time": 1763139527, "kind": "reward",
     "payment": "0x4b2e6a7055db56ba42d97b4bee48eb874f2bd6af55efd6913edc6536ca8e4993"}})


class OwnTrigger(CostCase):
    """An event earns an allowance only if its trigger is in our own table and agrees with the event list."""
    assets, by_token = ALL_ASSETS, ALL_BY_TOKEN
    NONE = "no trigger in our own table for this event, the table is read to height 1000"

    def allow(self, key, spends, events, triggers, **others):
        """(allowed, [reasons of the refusals], error) of a coin; others: {chain: spends} of further histories."""
        home = self.assets[key]["home"]
        histories = {c: {"spends": x, "not_covered": [], "notes": [], "read": 1, "from": 0, "read_at": T0} for c, x in ({home: spends} | others).items()}
        self.c = R.running_costs(self.assets[key], {"histories": histories, "events": events, "chains": {home: {}}, "triggers": triggers}, WALLETS, self.assets,
                                 {"accepted": self.ACCEPTED, "decimals": self.assets[key]["D"], "balance": 0} | self.since)
        return self.c["allowed"], [x["why"] for x in self.c.get("refused", ())], self.c["error"]
    since = {}

    def look(self, *a, **kw):
        """The whole computation, on the token map the saved chain figures go with."""
        with mock.patch.multiple(self, assets=CostCase.assets, by_token=CostCase.by_token):
            return super().look(*a, **kw)

    def one(self, **kw):
        """The Cardano payout of event 1, whose trigger has these fields."""
        e = self.event(1)
        return self.allow("cardano:ADA", [self.pay(1)], [e], self.table([], rows=[trigger_of(e, **kw)]))

    def test_an_event_that_is_only_in_the_list_earns_nothing(self):
        spends, events = [self.pay(1)], [self.event(1)]
        self.assertEqual(self.look(3_400_000, spends, events, triggers=self.table([], rows=[])), (R.SHORT, ["BALANCE FELL"]))
        self.assertIn(f"pay1 3.400000 ({self.NONE})", self.alarms[0])
        self.assertEqual(self.look(0, spends, events, triggers=self.table([], rows=[])), (R.SHORT_EXPLAINED, ["SPEND NOT ALLOWED FOR"]))  # receipts hide it
        self.assertIn(self.NONE, self.alarms[0])
        # another event's trigger does not help
        self.assertEqual(self.look(3_400_000, spends, events, triggers=self.table([self.event(2)]))[1], ["BALANCE FELL"])
        self.assertEqual(self.look(3_400_000, spends, events), (R.SHORT_EXPLAINED, []))

    def test_a_table_a_little_behind(self):
        """No trigger and the table read to N seconds before the payout: refused, allowed for one run, or not measured."""
        self.assertEqual(R.TRIGGER_WAIT_H, 1)
        paid = self.AT + 1
        at = lambda behind, rows=(), **kw: self.look(3_400_000, [self.pay(1)], [self.event(1)], triggers=self.table([], rows=rows, reach=paid - behind, **kw))
        for behind in (-1, 0):
            self.assertEqual(at(behind), (R.SHORT, ["BALANCE FELL"]))
            self.assertIn(self.NONE, self.alarms[0])
        for behind in (1, 3600):
            self.assertEqual(at(behind), (R.SHORT_EXPLAINED, []))
            self.assertEqual((self.r["costs"]["ahead"], self.r["costs"]["payouts"], self.r["costs"]["allowed"]), (1, 1, 3_400_000))
            self.assertIn("; 1 payout allowed ahead of the trigger table, judged again once the table is read further", R.cost_text(self.r))
            line = next(x for x in R.report_lines(self.result, self.base(), self.s, [], [], {}) if x.startswith("running costs: an event"))
            self.assertIn("to height 1000, " + R.stamp(paid - behind) + "; 1 payout allowed ahead of the trigger table, judged again once the table is read further", line)
            self.assertEqual(R.cost_doc(self.r)["payouts_allowed_ahead_of_the_trigger_table"], 1)
        self.assertEqual(at(3601), (R.SHORT, ["BALANCE FELL"]))
        self.assertIn("running costs could not be read, nothing is allowed for (payout pay1 of " + R.stamp(paid) + " has no trigger in our own table, "
                      f"read from Ergo to height 1000, {R.stamp(paid - 3601)}: run the trigger scan first (python3 -m checks.triggers))", self.alarms[0])
        self.assertEqual((self.r["costs"]["allowed"], R.cost_doc(self.r)["status"], R.cost_doc(self.r)["payouts_allowed_ahead_of_the_trigger_table"]), (0, "not read", None))
        # a trigger that is there counts however old the table is, for and against
        good, bad = trigger_of(self.event(1)), trigger_of(self.event(1), amount="99999")
        self.assertEqual(at(10 ** 6, [good])[1], [])
        self.assertEqual(self.r["costs"]["ahead"], 0)
        at(10 ** 6, [bad])
        self.assertEqual(self.r["costs"]["refused_total"], 3_400_000)
        self.assertEqual(at(7200, wait_h=2)[1], [])  # the wait of a saved run is the one it had

    def test_the_next_run_judges_a_payout_ahead_of_the_table_again(self):
        fake = lambda reach, rows: self.look(3_400_000, [self.pay(1)], [self.event(1)], triggers=self.table([], rows=rows, reach=reach))[1]
        self.assertEqual(fake(self.AT, []), [])
        self.assertEqual(fake(self.AT + 1800, []), ["BALANCE FELL"])
        self.assertEqual(fake(self.AT + 1800, [trigger_of(self.event(1))]), [])

    def test_a_coin_with_no_payout_is_measured_with_an_old_table(self):
        self.assertEqual(self.allow("cardano:ADA", [], [], self.table([], reach=5)), (0, [], None))

    def test_every_field_of_the_trigger_must_agree(self):
        for kw, what in (({"to": "ergo"}, "target chain: ergo on Ergo, cardano in the event list"), ({"to_address": "addr1thief"}, "recipient: addr1thief on Ergo, addr1user in"),
                         ({"amount": "100001"}, "amount: 100001 on Ergo, 100000 in"), ({"amount": "99999"}, "amount: 99999"), ({"bridge_fee": "99"}, "bridge fee: 99 on Ergo, 100 in"),
                         ({"network_fee": "21"}, "network fee: 21 on Ergo, 20 in"), ({"target": "aa.bb"}, "target token: aa.bb on Ergo")):
            allowed, why, error = self.one(**kw)
            self.assertEqual((allowed, len(why), error), (0, 1, None))
            self.assertIn("its trigger has another " + what, why[0])
        self.assertEqual(self.one(), (3_400_000, [], None))
        self.assertEqual(self.one(from_address="elsewhere", source_token="written otherwise")[0], 3_400_000)  # not compared, checks/triggers.py lists them
        _, why, _ = self.one(to_address="\x1b[31m" + "x" * 200)
        self.assertNotIn("\x1b", why[0])
        self.assertLess(len(why[0]), 200)

    def test_the_old_token_of_rsn_is_the_target_token_too(self):
        old = self.assets["ergo:RSN"]["chains"]["cardano"]["token"]
        self.assertEqual(self.one(target=R.payouts.LEGACY["cardano", old])[0], 3_400_000)

    def test_a_spent_trigger_must_name_this_payout_in_a_reward(self):
        self.assertEqual(self.one(spent=spent("spend1", "pay1"))[0], 3_400_000)
        for s, want in ((spent("spend1", "pay2"), "names another payment, pay2"), (spent("spend1", None), "names no payment"),
                        (spent("spend1", ""), "names another payment, spend1"), (spent("x", "pay1", "fraud"), "spent by x, which is no reward transaction (fraud)"),
                        (spent("x", "pay1", "other"), "no reward transaction (other)")):
            allowed, why, error = self.one(spent=s)
            self.assertEqual((allowed, len(why), error), (0, 1, None))
            self.assertIn(want, why[0])
        self.assertEqual(self.look(3_400_000, [self.pay(1)], [self.event(1)], triggers=self.table([], rows=[
            trigger_of(self.event(1), spent=spent("spend1", "pay2"))])), (R.SHORT, ["BALANCE FELL"]))
        # on the EVM chains the id is written with and without 0x
        e = self.event(1, dst="ethereum", paymentTxId="0xAB")
        held = [{"token": self.assets["ergo:RSN"]["chains"]["ethereum"]["token"], "amount": 99_880}]
        tx = {"txid": "0xAB", "time": self.AT, "height": 9, "confirmed": True, "fee": 1000, "failed": False, "input": None, "sent_by_addr": True,
              "inputs": [{"address": lock_wallet("ethereum"), "amount": 0, "tokens": held}], "outputs": [{"address": self.USER, "amount": 0, "tokens": held}]}
        self.assertEqual(self.allow("ethereum:ETH", [tx], [e], self.table([], rows=[trigger_of(e, spent=spent("spend1", "ab"))]))[0], 1000)

    def test_a_payout_on_ergo_is_the_reward_transaction_itself(self):
        e = self.event(1, "cardano:ADA", "cardano", "ergo", toAddress="9user", spendTxId="pay1")
        ada = [{"token": self.assets["cardano:ADA"]["chains"]["ergo"]["token"], "amount": 99_880}]
        tx = Allowance.tx(self, "ergo", "pay1", [("9user", 200_300_000, ada)], 1_100_000, ada)
        look = lambda s: self.allow("ergo:ERG", [tx], [e], self.table([], rows=[trigger_of(e, spent=s)]))
        for s in (spent("pay1", ""), spent("pay1", None), spent("pay1", "pay1")):
            self.assertEqual(look(s), (201_400_000, [], None))
        # not spent: right while the table does not reach the transaction, and one second later no more
        unspent = lambda reach: self.allow("ergo:ERG", [tx], [e], self.table([], rows=[trigger_of(e)], reach=reach))
        self.assertEqual(unspent(self.AT - 1), (201_400_000, [], None))
        for reach in (self.AT, self.AT + 86400):
            self.assertEqual(unspent(reach), (0, ["our table shows the trigger unspent after this transaction"], None))
        for s in (spent("other", ""), spent("other", None), spent("pay1", "other")):
            self.assertEqual(look(s), (0, ["the reward transaction of its trigger names another payment, other"], None))

    def test_a_fee_hand_out_needs_the_trigger_too(self):
        e, pay = self.event(1), [self.pay(1)]
        look = lambda rows, **kw: self.allow("ergo:ERG", [self.ergo_handout()], [e], self.table([], rows=rows, **kw), cardano=pay)
        self.assertEqual(look([trigger_of(e, spent=spent("spend1", "pay1"))]), (4_100_000, [], None))
        # not spent: it is the time of the hand-out that counts here
        self.assertEqual(look([trigger_of(e)], reach=self.AT + 98), (4_100_000, [], None))
        for reach in (self.AT + 99, self.AT + 86400):
            self.assertEqual(look([trigger_of(e)], reach=reach), (0, ["fee hand-out: our table shows the trigger unspent after this transaction"], None))
        self.assertEqual(look([]), (0, ["fee hand-out: " + self.NONE], None))
        self.assertEqual(look([trigger_of(e, spent=spent("another", "pay1"))]), (0, ["fee hand-out: its trigger was spent by another transaction, another"], None))
        self.assertEqual(look([trigger_of(e, spent=spent("spend1", "pay2"))])[0], 0)
        self.assertEqual(look([trigger_of(e, amount="1")])[0], 0)
        # the time that counts is that of the payout, which is earlier than the hand-out
        self.assertEqual(look([], reach=self.AT + 1), (0, ["fee hand-out: " + self.NONE], None))
        self.assertEqual(look([], reach=self.AT), (4_100_000, [], None))
        self.assertEqual((self.c["ahead"], self.c["ahead_handouts"]), (0, 1))
        self.assertEqual(R.ahead_text(0, 1), "1 fee hand-out allowed ahead of the trigger table, judged again once the table is read further")
        self.assertEqual(R.ahead_text(2, 1), "2 payouts and 1 fee hand-out allowed ahead of the trigger table, judged again once the table is read further")
        self.assertEqual(look([], reach=self.AT - 3600)[:2], (0, []))
        self.assertIn(f"payout pay1 of {R.stamp(self.AT + 1)} has no trigger in our own table", self.c["error"])

    def all_alarms(self, *a, base=None, **kw):
        """The alarms on ADA, each as its first words, with those about costs that were not measured."""
        self.look(*a, base=base, **kw)
        alarms, _ = R.judge(self.result, [], base or self.base(), self.s, self.s["events"])
        self.lines = [x for x in alarms if "cardano:ADA" in x and "NOT IN ROSEN" not in x]
        return [x.split(" cardano:ADA")[0] for x in self.lines]

    def test_what_is_refused_in_any_case_alarms_although_the_costs_are_not_measured(self):
        """10 ADA goes to a stranger with no event, and 10 ADA of other receipts hide it."""
        theft, late = self.pay(9, ada=9_600_000, tokens=0, to="addr1thief", txid="theft"), self.pay(2, at=self.AT + 7205)
        early = self.table([], rows=[], reach=self.AT + 60)
        for name, spends, events, table, want, why in (
                ("good table", [theft], [], self.table([], rows=[]), ["SPEND NOT ALLOWED FOR"], "theft 10.000000 (UNMATCHED SPEND)"),
                ("broken table", [theft], [], R.trigger_table(error="broken"), ["SPEND NOT ALLOWED FOR", "RUNNING COSTS NOT MEASURED"], "theft 10.000000 (UNMATCHED SPEND)"),
                ("one late payout", [theft, late], [self.event(2)], early, ["SPEND NOT ALLOWED FOR", "RUNNING COSTS NOT MEASURED"], "theft 10.000000 (UNMATCHED SPEND)"),
                ("a false event the table refutes, and a late payout", [self.pay(1), late], [self.event(1), self.event(2)], early,
                 ["SPEND NOT ALLOWED FOR", "RUNNING COSTS NOT MEASURED"], f"pay1 3.400000 ({self.NONE})"),
                ("a false event past the table", [late], [self.event(2)], early, ["RUNNING COSTS NOT MEASURED"], None),
                ("no theft", [self.pay(1)], [self.event(1)], None, [], None)):
            self.assertEqual(self.all_alarms(0, spends, events, triggers=table), want, name)
            c, doc = self.r["costs"], R.cost_doc(self.r)
            self.assertEqual((c["allowed"], bool(c["error"])), (0 if want else 3_400_000, "RUNNING COSTS NOT MEASURED" in want), name)
            if why:
                self.assertIn("1 spend since", self.lines[0])
                self.assertIn(why, self.lines[0])
                self.assertIn(why, R.cost_text(self.r), name)
                took = 3_400_000 if "pay1" in why else 10_000_000
                self.assertEqual((doc["refused"]["raw"], doc["refused_count"], [x["amount"]["raw"] for x in doc["refused_spends"]]), (took, 1, [took]), name)
        # with the balance down by it as well, the line of the fall names it
        self.assertEqual(self.all_alarms(10_000_000, [theft], [], triggers=R.trigger_table(error="broken")), ["BALANCE FELL", "RUNNING COSTS NOT MEASURED"])
        self.assertIn("nothing is allowed for (broken); not explained 10.000000; 1 spend since", self.lines[0])
        # a list that contradicts itself is refused without the table; of a payout the table says nothing about nothing is booked
        broken = R.trigger_table(error="broken")
        self.assertEqual(self.allow("cardano:ADA", [self.pay(1)], [self.event(1, eventId="ab" * 32)], broken),
                         (0, ["the event id in the list is not that of its source transaction"], "broken"))
        self.assertEqual(self.allow("cardano:ADA", [self.pay(1, fee=1_400_000)], [self.event(1)], broken), (0, [], "broken"))
        # without a history nothing was judged, and that is not zero
        self.assertEqual(self.all_alarms(0, [theft], [], not_covered=[("lock", self.LOCK, "HTTP 503")]), ["RUNNING COSTS NOT MEASURED"])
        doc = R.cost_doc(self.r)
        self.assertEqual((doc["refused"]["raw"], doc["refused_count"], doc["refused_spends"]), (None, None, None))

    def test_costs_that_are_not_measured_alarm_once_for_each_reason(self):
        for lost in ({"not_covered": [("lock", self.LOCK, "HTTP 503")]}, {"not_covered": [("cold", self.COLD, "HTTP 503")]}, {"from": self.AT}):
            self.assertEqual(self.all_alarms(0, [], [], **lost), ["RUNNING COSTS NOT MEASURED"])
            self.assertEqual((self.lines[0], self.lines[0].chains), (f"RUNNING COSTS NOT MEASURED cardano:ADA: {self.r['costs']['error']}", ("cardano",)))
            self.assertEqual(R.cost_doc(self.r)["chain_not_read"], "not_covered" in lost)      # the run command: not checked, or an alarm
            self.assertEqual(R.exit_code(self.lines), 2)
        base = self.base()
        base["assets"]["doge:DOGE"] = self.base("doge:DOGE", -733140)["assets"]["doge:DOGE"]
        for table, histories, want in ((R.trigger_table(error="broken"), True, ["doge:DOGE, cardano:ADA: broken"]),
                                       (None, True, []), (None, False, ["doge:DOGE: no payout history in this run"])):
            s = self.snap(0, [], [])
            s["triggers"] = table or s["triggers"]
            if histories:
                s["histories"]["doge"] = dict(s["histories"]["cardano"])
            result, _ = R.compute(s, CostCase.assets, CostCase.by_token, WALLETS, base)
            alarms = [a for a in R.judge(result, [], base, s, [])[0] if a.startswith("RUNNING")]
            self.assertEqual(alarms, ["RUNNING COSTS NOT MEASURED " + x for x in want])
            self.assertEqual([a.chains for a in alarms], [("doge", "cardano") if table else ("doge",)] * len(want))
        # none for a coin without a baseline, nor for an old table with nothing to judge
        self.assertEqual(self.all_alarms(0, [], [], base=EMPTY, not_covered=[("lock", self.LOCK, "HTTP 503")]), ["NO BASELINE"])
        self.assertEqual(self.all_alarms(0, [], [], triggers=self.table([], reach=5)), [])

    def test_a_baseline_set_by_this_run_needs_no_history(self):
        """The coin had none when the run began, so its history was not asked for. In the next run it is."""
        s = snap(rosen={("doge", "doge"): {"locked": 100_000, "bridged": 100_000, "sd": 6, "wallets": 1}})
        s["histories"] = {}
        for accepted, want in ((T1, []), (T0, ["RUNNING COSTS NOT MEASURED doge:COIN: no payout history in this run"])):
            base = baseline(0, accepted=accepted)
            _, _, result = small(s, base=base)
            self.assertEqual(R.judge(result, [], base, s, [])[0], want)
        s["histories"] = {"doge": {"spends": [], "not_covered": [("lock", "D", "HTTP 503")], "notes": [], "read": 1, "from": 0, "read_at": T0}}
        _, _, result = small(s, base=baseline(0, accepted=T1))  # one that was asked for and not read alarms
        self.assertEqual([a[:26] for a in R.judge(result, [], baseline(0, accepted=T1), s, [])[0]], ["RUNNING COSTS NOT MEASURED"])

    def test_unresolved_payouts_raise_the_limits_of_what_is_refused(self):
        """A second move is refused only if there are more moves than payouts in any case."""
        move = lambda i: self.pay(i, ada=500_000_000, tokens=0, to=self.COLD, txid=f"move{i}")
        for table in (R.trigger_table(error="broken"), self.table([], rows=[], reach=self.AT - 3600)):
            allowed, why, error = self.allow("cardano:ADA", [self.pay(1), move(2), move(3)], [self.event(1)], table)
            self.assertEqual((allowed, why, bool(error)), (0, [], True))
            self.assertEqual(self.allow("cardano:ADA", [self.pay(1), move(2), move(3), move(4)], [self.event(1)], table)[1], ["more moves than payouts"])
        e, held = self.event(1, dst="ethereum"), [{"token": self.assets["ergo:RSN"]["chains"]["ethereum"]["token"], "amount": 99_880}]
        pay = Allowance.tx(self, "ethereum", "pay1", [(self.USER, 0, held)], 1000, held)
        cold = next(w["address"] for w in WALLETS if w["chain"] == "ethereum" and w["role"] == "cold")
        costly = Allowance.tx(self, "ethereum", "m", [(cold, 5, [])], 6 * R.PAYOUT_FEE_HIGHEST["ethereum"])  # above the cap of one move alone
        self.assertEqual(self.allow("ethereum:ETH", [pay, costly], [e], R.trigger_table(error="broken"))[1], [])
        self.assertEqual(self.allow("ethereum:ETH", [costly], [], R.trigger_table(error="broken"))[1], ["move: the sum of the costs is above its cap"])

    def test_one_trigger_bears_out_one_payout(self):
        """Many rows of the event list with the event id of one real trigger."""
        for n in (2, 20):
            one = {"amount": "1", "bridgeFee": "0", "networkFee": "0", "spendTxId": None}
            rows = [self.event(1) | one | {"id": i, "paymentTxId": f"pay{i}"} for i in range(1, n + 1)]
            rows[1]["eventId"] = "0x" + rows[1]["eventId"].upper()  # written otherwise, the same event
            pays = [self.pay(i, tokens=1) for i in range(1, n + 1)]
            self.assertEqual(self.look(3_400_000 * n, pays, rows, triggers=self.table([], rows=[trigger_of(rows[0])])), (R.SHORT, ["BALANCE FELL"]))
            self.assertEqual((self.r["costs"]["allowed"], {x["why"] for x in self.r["costs"]["refused"]}), (0, {"the event list has this event id more than once"}))
        # a row for another chain has the same id: no payout of either earns, and no hand-out
        other = self.event(1) | {"id": 7, "toChain": "ethereum", "paymentTxId": None, "spendTxId": None}
        self.assertEqual(self.allow("ergo:ERG", [self.ergo_handout()], [self.event(1), other], self.table([self.event(1)]), cardano=[self.pay(1)]),
                         (0, ["fee hand-out: the event list has this event id more than once"], None))

    def add_up(self, chain, rows, txs, events, start=0, answer=lambda e, *more: (R.EARNS, None)):
        """add_up() on rows given as (txid, class, event), with a trigger for whatever is asked."""
        rows = [{"txid": t, "class": c, "rule": "txid", "alarms": [], "event": {"id": e["id"], "eventId": e["eventId"]}, "fees_taken": {"bridge": 0},
                 "fees_declared": {"bridge": 100, "network": 20}, "native_paid": 3_000_000} for t, c, e in rows]
        found = {e["id"]: (99_880, (e["paymentTxId"], self.AT, "txid")) for e in events}
        return R.add_up(chain, rows, {t["txid"]: t for t in txs}, {e["id"]: e for e in events}, R.book_of(WALLETS, self.assets), {},
                        lambda tx: tx["time"] >= start, found, answer)

    def test_a_second_payout_or_hand_out_of_a_trigger_is_refused_before_and_after_the_baseline(self):
        b = self.event(1) | {"id": 2, "paymentTxId": "pay2", "spendTxId": "spend2"}
        a = self.event(1) | {"eventId": "0x" + b["eventId"].upper()}  # written otherwise, the same event
        pays, start = [self.pay(1), self.pay(2)], self.AT + 2
        c = self.add_up("cardano", [("pay1", "matched", a), ("pay2", "matched", b)], pays, [a, b])
        self.assertEqual((c["payouts"], c["allowed"], [(x["txid"], x["why"]) for x in c["refused"]]),
                         (1, 3_400_000, [("pay2", "another payout of the same trigger was already counted")]))
        c = self.add_up("cardano", [("pay1", "matched", a), ("pay2", "matched", b)], pays, [a, b], start)
        self.assertEqual((c["payouts"], [x["why"] for x in c["refused"]]), (0, ["the event was already paid before the count starts"]))
        # one that earned nothing does not use the trigger up
        first = lambda e, payout, *more: (R.REFUSED, "no") if payout[0] == "pay1" else (R.EARNS, None)
        self.assertEqual(self.add_up("cardano", [("pay1", "matched", a), ("pay2", "matched", b)], pays, [a, b], answer=first)["payouts"], 1)
        hands, rows = [self.ergo_handout(), self.ergo_handout() | {"txid": "spend2", "time": self.AT + 200}], [("spend1", "reward", a), ("spend2", "reward", b)]
        twice = [("spend2", "fee hand-out: another fee hand-out of the same trigger was already counted")]
        c = self.add_up("ergo", rows, hands, [a, b])
        self.assertEqual((c["handouts"], c["allowed"], [(x["txid"], x["why"]) for x in c["refused"]]), (1, 4_100_000, twice))
        c = self.add_up("ergo", rows, hands, [a, b], self.AT + 200)
        self.assertEqual((c["handouts"], c["allowed"], [(x["txid"], x["why"]) for x in c["refused"]]), (0, 0, twice))

    def test_a_reward_that_names_the_id_of_the_event_list(self):
        """Event 4928 with its real rows. The payout has another id on chain; the lock wallet wrote the event id into its call data."""
        e, t = OTHER_ID
        token = {"id": "erg", "chain": "ergo", "significantDecimal": 9}
        e = e | {"lockToken": {"id": self.assets["ergo:ERG"]["chains"]["cardano"]["token"], "chain": "cardano", "significantDecimal": 9}, "originalToken": token}
        self.assertEqual((t["event"], t["spent"]["payment"]), (ergo_scan.event_id(e["sourceTxId"]), e["paymentTxId"]))
        paid, self.since = R.seconds("2025-11-14T16:49:14Z"), {"accepted": "2025-11-14T16:48:14Z"}
        held = [{"token": t["target_token"], "amount": 682_490_299_033}]
        tx = Allowance.tx(self, "binance", "0xc9bf9019de109f70a625884899cd375a6bbf286fa04daeeae7cfed643235ba4f", [(e["toAddress"], 0, held)], 2_635_500_000_000, held,
                          time=paid, input="0x" + e["eventId"])
        look = lambda t: self.allow("binance:BNB", [tx], [e], self.table([], rows=[t]))
        self.assertEqual(look(t), (2_635_500_000_000, [], None))
        for named, want in (("0x" + "ab" * 32, "another payment, 0xabab"), (None, "no payment"), ("", "another payment, 6bab27a1")):
            self.assertIn("the reward transaction of its trigger names " + want, look(t | {"spent": t["spent"] | {"payment": named}})[1][0])
        # and so its fee hand-out on Ergo
        hand = self.ergo_handout() | {"txid": e["spendTxId"], "time": t["spent"]["time"]}
        self.assertEqual(self.allow("ergo:ERG", [hand], [e], self.table([], rows=[t]), binance=[tx]), (4_100_000, [], None))
        # a payout that no call data ties to the event must be the one the reward names
        book, payout = R.book_of(WALLETS, self.assets), lambda rule: (tx["txid"], paid, rule)
        doubt = lambda rule: R.trigger_doubt(self.table([], rows=[t]), e, book, paid, payout(rule))[0]
        self.assertEqual([doubt(rule) for rule in ("call-data", "txid", "amount")], [R.EARNS, R.REFUSED, R.REFUSED])

    def test_a_table_that_says_itself_that_it_is_incomplete(self):
        """An event without a trigger is then in doubt, whatever the time; one with a trigger is judged as ever."""
        gap = "the trigger scan found 1 contract it does not know"
        for reach in (self.AT + 86400, self.AT, 5):
            self.assertEqual(self.allow("cardano:ADA", [self.pay(1)], [self.event(1)], self.table([], rows=[], gap=gap, reach=reach)), (0, [], gap))
        self.assertEqual(self.allow("cardano:ADA", [self.pay(1)], [self.event(1)], self.table([self.event(1)], gap=gap)), (3_400_000, [], None))
        table = self.table([self.event(1)], rows=[trigger_of(self.event(1), amount="1")], gap=gap)
        self.assertIn("another amount", self.allow("cardano:ADA", [self.pay(1)], [self.event(1)], table)[1][0])

    def test_a_block_time_a_little_before_the_end_of_the_table(self):
        """Where the miners write the time, a payout up to an hour before it can still be newer than the table."""
        self.assertEqual(R.CLOCK_LAG_H, dict.fromkeys(("bitcoin", "bitcoin-runes", "doge", "firo", "handshake"), 1))
        e = self.event(1, "bitcoin:BTC", dst="bitcoin", amt=100_000)
        tx = Allowance.tx(self, "bitcoin", "pay1", [(self.USER, 99_880 + 546, [])], 300)
        for before, allowed in ((0, 846), (900, 846), (3599, 846), (3600, 0)):
            got = self.allow("bitcoin:BTC", [tx], [e], self.table([], rows=[], reach=self.AT + before))
            self.assertEqual((got, self.c["ahead"]), ((allowed, [] if allowed else [self.NONE], None), int(allowed > 0)), before)
        for before in (0, 900):  # Cardano has no such lag
            self.assertEqual(self.allow("cardano:ADA", [self.pay(1, at=self.AT)], [self.event(1)], self.table([], rows=[], reach=self.AT + before))[1], [self.NONE])

    def test_a_run_long_after_the_table_allows_nothing_ahead_of_it(self):
        """Only the time of a block says how old the table is."""
        def at(late, **kw):
            s = self.snap(3_400_000, [self.pay(1)], [self.event(1)]) | {"read_to": R.stamp(self.AT + late), "triggers": self.table([], rows=[], reach=self.AT, **kw)}
            self.r = R.compute(s, CostCase.assets, CostCase.by_token, WALLETS, self.base())[0]["cardano:ADA"]
            return self.r["costs"]["allowed"], self.r["costs"]["error"]
        self.assertEqual(at(3600), (3_400_000, None))
        self.assertEqual(at(3601), (0, f"our own trigger table, read from Ergo to height 1000, {R.stamp(self.AT)}, is too old for this run, read to "
                                       f"{R.stamp(self.AT + 3601)}: run the trigger scan first (python3 -m checks.triggers)"))
        self.assertEqual(at(3601, wait_h=2), (3_400_000, None))
        self.assertEqual(at(30 * 86400, reach_is=R.NEWEST_TRIGGER), (3_400_000, None))

    def test_a_hand_out_ahead_of_the_table_is_counted_only_if_it_earns(self):
        look = lambda: self.allow("ergo:ERG", [self.ergo_handout()], [self.event(1)], self.table([], rows=[], reach=self.AT), cardano=[self.pay(1)])
        self.assertEqual((look()[0], self.c["ahead_handouts"]), (4_100_000, 1))
        with mock.patch.object(R, "FEE_HANDOUTS_EARN", False):
            self.assertEqual((look()[0], self.c["ahead_handouts"], self.c["handouts"]), (0, 0, 1))
            self.assertIn("no payout was allowed ahead of the trigger table", R.trigger_line(self.table([]), {"ergo:ERG": {"costs": self.c}}))

    def test_what_is_said_of_how_far_the_table_reaches(self):
        when = R.stamp(self.AT + 86400)
        for kind, line in ((R.BLOCK_TIME, f"read from Ergo to height 1000, {when}; "), (R.NEWEST_TRIGGER, f"newest trigger of {when}; ")):
            table = self.table([self.event(1)], reach_is=kind)
            self.look(3_400_000, [self.pay(1)], [self.event(1)], triggers=table)
            self.assertIn(f"only if its trigger is in our own table, {line}no payout", R.trigger_line(table, self.result))
            doc = R.cost_doc(self.r)
            self.assertEqual([doc["trigger_table_" + k] for k in ("height", "read_to", "read_to_is_the_time_of")], [1000, when, kind])
            late = self.allow("cardano:ADA", [self.pay(1)], [self.event(1)], self.table([], rows=[], reach=self.AT - 3600, reach_is=kind))[2]
            self.assertEqual("height" in late, kind == R.BLOCK_TIME)

    def test_a_saved_table_keeps_everything_the_answer_rests_on(self):
        table = self.table([], rows=[], reach=self.AT - 7000, wait_h=2, reach_is=R.NEWEST_TRIGGER, gap="g")
        doc = json.loads(json.dumps(R.table_doc(table)))
        again = R.saved_table(doc)
        self.assertEqual([again[k] for k in ("wait_h", "reach_is", "gap", "reach", "scanned_to")], [2, R.NEWEST_TRIGGER, "g", self.AT - 7000, 1000])
        del doc["reach_is"], doc["gap"]  # as saved before the two were kept
        self.assertEqual([R.saved_table(doc)[k] for k in ("reach_is", "gap")], [R.NEWEST_TRIGGER, None])

    def test_ids_and_tokens_are_compared_however_they_are_written(self):
        e = self.event(1, dst="ethereum")
        e["eventId"] = "0x" + e["eventId"].upper()
        token = self.assets["ergo:RSN"]["chains"]["ethereum"]["token"]
        held = [{"token": token, "amount": 99_880}]
        tx = Allowance.tx(self, "ethereum", "pay1", [(self.USER, 0, held)], 1000, held)
        mixed = "0x" + token[2:].upper()
        self.assertNotEqual(mixed, token)
        self.assertEqual(self.allow("ethereum:ETH", [tx], [e], self.table([], rows=[trigger_of(e, target=mixed)])), (1000, [], None))

    def test_the_event_id_must_be_that_of_the_source_transaction(self):
        for kw in ({"eventId": "ab" * 32}, {"sourceTxId": "s2"}, {"sourceTxId": None}):
            e = self.event(1) | kw
            got = self.allow("cardano:ADA", [self.pay(1)], [e], self.table([self.event(1), self.event(2)]))
            self.assertEqual(got, (0, ["the event id in the list is not that of its source transaction"], None))

    def test_two_triggers_of_one_event(self):
        """checks/triggers.py alarms for them. Here one that agrees is enough, for one payout."""
        e = self.event(1)
        good, bad = trigger_of(e, box="b1"), trigger_of(e, box="b2", to_address="addr1thief")
        for rows in ([good, bad], [bad, good]):
            self.assertEqual(self.allow("cardano:ADA", [self.pay(1)], [e], self.table([], rows=rows))[0], 3_400_000)

    def test_only_a_payout_that_earns_raises_the_cap_and_the_number_of_moves(self):
        events = [self.event(i, "bitcoin:BTC", dst="bitcoin", amt=100_000) for i in (1, 2)]
        pays = [Allowance.tx(self, "bitcoin", f"pay{i}", [(self.USER, 99_880 + 546, [])], 300) for i in (1, 2)]
        caps = lambda triggers: (self.allow("bitcoin:BTC", pays, events, triggers)[0], self.c["cap"], self.c["payouts"], self.c["ahead"])
        self.assertEqual(caps(self.table(events)), (1692, 4902, 2, 0))
        self.assertEqual(caps(self.table(events[:1])), (846, 2451, 1, 0))
        self.assertEqual(caps(self.table(events[:1], reach=self.AT - 1)), (1692, 4902, 2, 1))  # ahead of the table: it counts
        move = lambda i: self.pay(i, ada=500_000_000, tokens=0, to=self.COLD, txid=f"move{i}")
        for rows, moves in (([], 1), (None, 2)):
            self.allow("cardano:ADA", [self.pay(1), move(2), move(3)], [self.event(1)], self.table([self.event(1)], rows=rows))
            self.assertEqual(self.c["moves"], moves)

    def test_the_three_old_events_that_differ_by_one_unit(self):
        """The real rows of events 2345, 2449 and 3080: the trigger has one unit more than the list. Each is given the payout the list asks for."""
        btc = {"id": "btc", "chain": "bitcoin", "significantDecimal": 8}
        for e, t in ONE_UNIT:
            e = e | {"lockToken": btc, "originalToken": btc}
            self.assertEqual((int(t["amount"]) - int(e["amount"]), t["event"], ergo_scan.event_id(e["sourceTxId"])), (1, e["eventId"], e["eventId"]))
            self.since = {"accepted": R.stamp(e["timestamp"] - 60)}
            to, due = e["toChain"], int(e["amount"]) - int(e["bridgeFee"]) - int(e["networkFee"])
            held = [{"token": self.assets["bitcoin:BTC"]["chains"][to]["token"], "amount": due}]
            tx = Allowance.tx(self, to, e["paymentTxId"], [(e["toAddress"], R.payouts.MINIMUM[to], held)], {"ergo": 1_100_000, "cardano": 400_000}[to], held,
                              time=t["spent"]["time"])
            key = {"ergo": "ergo:ERG", "cardano": "cardano:ADA"}[to]
            allowed, why, error = self.allow(key, [tx], [e], self.table([], rows=[t], reach=t["spent"]["time"]))
            self.assertEqual((allowed, why, error), (0, [f"its trigger has another amount: {t['amount']} on Ergo, {e['amount']} in the event list"], None), e["id"])
            self.assertGreater(self.allow(key, [tx], [e], self.table([], rows=[t | {"amount": e["amount"]}]))[0], 0)

    def test_a_run_without_a_table_is_not_measured(self):
        self.assertEqual(self.look(3_400_000, [self.pay(1)], [self.event(1)], triggers=R.trigger_table(error="gone")), (R.SHORT, ["BALANCE FELL"]))
        self.assertIn("nothing is allowed for (gone)", self.alarms[0])
        self.assertIn("running costs: not measured, nothing is allowed for: gone", R.report_lines(self.result, self.base(), self.s, [], [], {}))
        self.assertIn("no trigger table", self.allow("cardano:ADA", [self.pay(1)], [self.event(1)], None)[2])
        self.assertIn("this run has no trigger table", R.trigger_line(None, {}))

    def test_a_saved_run_answers_only_for_the_events_it_looked_up(self):
        table = self.table([self.event(1), self.event(3)])
        spends, events = [self.pay(1), self.pay(2)], [self.event(1), self.event(2), self.event(3)]
        first = self.allow("cardano:ADA", spends, events, table)
        doc = json.loads(json.dumps(R.table_doc(table)))
        self.assertEqual((len(doc["asked"]), [t["source_tx"] for t in doc["rows"]]), (2, ["s1"]))
        self.assertEqual(self.allow("cardano:ADA", spends, events, R.saved_table(doc)), first)
        self.assertIn("does not say whether event 3 has a trigger", self.allow("cardano:ADA", [self.pay(3)], events, R.saved_table(doc))[2])


class HeldPayout(CostCase):
    """ERG goes to Cardano twice, to one recipient, in the same amount. Transfer 1 is paid and named. Transfer 2 is paid by `new`, and the event list does not
    name it yet. The baselines of ADA and ERG are those of the moment before that payout. The figures of ERG on the other chains are made up."""
    ENTRY = next(t for t in json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"] if t.get("ergo", {}).get("tokenId") == "erg")
    assets, by_token = R.load_assets(FIX["tokens"] + [ENTRY])
    AMOUNT = {"amt": 12_000_000_000, "bridgeFee": "60000000", "networkFee": "40000000"}
    ADA, ERG = "cardano:ADA", "ergo:ERG"

    def setUp(self):
        self.first = self.event(1, self.ERG, timestamp=self.AT - 90_000, **self.AMOUNT)
        self.second = self.event(2, self.ERG, status="processing", paymentTxId=None, spendTxId=None, **self.AMOUNT)
        self.due = R.payouts.Due(self.second, R.book_of(WALLETS, self.assets))
        self.old, self.new = self.paid("pay1", self.AT - 80_000), self.paid("new", self.AT)
        before = self.shot(3600, [self.old], gone=False)
        self.bases = {"assets": {}, "reviewed_unpaid_events": {}, "history": []}
        result, _ = R.compute(before, self.assets, self.by_token, WALLETS, self.bases)
        self.bases["assets"] = {k: self.base(k, balance=result[k]["balance"])["assets"][k] for k in (self.ADA, self.ERG)}
        self.known = self.judged(before)       # what the other transfers and coins of the day raise
        self.level = {k: self.result[k]["balance"] for k in self.bases["assets"]}

    def paid(self, txid, when, **kw):
        tx = self.pay(1, tokens=0, txid=txid, at=when, **kw)
        tx["outputs"][0]["tokens"] = [{"token": self.due.token, "amount": self.due.main}]
        return tx

    def shot(self, age, spends, gone=True, second=(), **more):
        """The snapshot of a run that had read everything so many seconds after the payout. gone: the payout has left the wallet."""
        s = self.snap(3_400_000 if gone else 0, spends, [self.first, self.second | dict(second)])
        for c, x in self.ENTRY.items():
            if c != "ergo":
                s["chains"][c]["supply"][x["tokenId"]] = 10 ** 15
                for address, held in s["chains"][c]["tokens"].items():
                    held[x["tokenId"]] = 10 ** 15 - 10 ** 12 if address == wallet_of(c) else 0
        s["chains"]["cardano"]["tokens"][self.LOCK][self.due.token] -= self.due.main if gone else 0
        s["histories"]["ergo"] = s["histories"]["cardano"] | {"spends": []}
        return s | {"read_to": R.stamp(self.AT + age)} | more

    def judged(self, s, previous=None):
        self.s = s
        self.result, unknown = R.compute(s, self.assets, self.by_token, WALLETS, self.bases)
        return R.judge(self.result, unknown, self.bases, s, s["events"], previous)[0]

    def look(self, *a, previous=None, **kw):
        """The first words and the coin of every alarm that was not there before the payout."""
        new = [a for a in self.judged(self.shot(*a, **kw), previous) if a not in self.known]
        return [a.split(":")[0] + ":" + a.split(":")[1].split()[0] for a in new]

    def test_while_it_is_held_nothing_is_raised_and_both_coins_hold(self):
        for age in (0, 60, 3600, 10799):
            with self.subTest(age):
                self.assertEqual(self.look(age, [self.old, self.new]), [])
                ada, erg = self.result[self.ADA], self.result[self.ERG]
                self.assertEqual((ada["fall"], ada["costs"]["measured"], ada["costs"]["allowed"], ada["fall_left"], ada["costs"]["refused"], ada["status"]),
                                 (3_400_000, 3_400_000, 3_400_000, 0, [], R.SHORT_EXPLAINED))
                x, = (x for x in erg["pending"] if x["id"] == 2)
                self.assertEqual((x["own_payout"], x["owed"], "unread" in x, erg["balance"], erg["not_checked"]), ("new", 100_000_000, False, self.level[self.ERG], 0))
                self.assertEqual(R.reading_time(self.s), self.AT + age)

    def test_at_three_hours_all_of_it_is_raised(self):
        for age in (10800, 10801, 90_000):
            with self.subTest(age):
                self.assertEqual(self.look(age, [self.old, self.new]), ["BALANCE FELL cardano:ADA", "IN-FLIGHT PAYOUT NOT CHECKED ergo:ERG"])
                ada, erg = self.result[self.ADA], self.result[self.ERG]
                self.assertEqual((ada["status"], ada["fall_left"], ada["costs"]["refused"][0]["why"]), (R.SHORT, 3_400_000, "AMBIGUOUS PAYMENT"))
                x, = (x for x in erg["pending"] if x["id"] == 2)
                self.assertEqual((x["unread"], x["owed"], erg["not_checked"], erg["balance"]),
                                 ("a payout on cardano fits this transfer and an earlier one", 12_000_000_000, 11_900_000_000, self.level[self.ERG] - 11_900_000_000))

    def test_named_by_the_list_it_is_clean_at_any_age(self):
        for age in (60, 10800, 90_000):
            self.assertEqual(self.look(age, [self.old, self.new], second={"paymentTxId": "new"}, payout_seen={2: True}), [])
            self.assertEqual((self.result[self.ERG]["balance"], self.result[self.ADA]["fall_left"]), (self.level[self.ERG], 0))

    def test_without_a_usable_time_it_is_as_after_three_hours(self):
        s = self.shot(60, [self.old, self.new])
        for odd in (None, "", "soon", 5):
            self.assertIsNone(R.reading_time(s | {"read_to": odd}))
        del s["read_to"]
        self.assertIsNone(R.reading_time(s))
        r = R.compute(s, self.assets, self.by_token, WALLETS, self.bases)[0]
        self.assertEqual((r[self.ADA]["status"], r[self.ERG]["not_checked"]), (R.SHORT, 11_900_000_000))
        # far ahead of the reading
        self.assertEqual(self.look(-7201, [self.old, self.new]), ["BALANCE FELL cardano:ADA", "IN-FLIGHT PAYOUT NOT CHECKED ergo:ERG"])

    def test_two_payments_and_one_transfer_that_waits(self):
        twin = self.paid("twin", self.AT + 60)
        s = self.shot(3600, [self.old, self.new, twin])
        s["chains"]["cardano"]["tokens"][self.LOCK][self.due.token] -= self.due.main
        s["chains"]["cardano"]["native"][self.LOCK] -= 3_400_000
        new = [a.split(":")[0] for a in self.judged(s) if a not in self.known]
        self.assertEqual(new, ["BALANCE FELL cardano", "BALANCE FELL ergo"])
        self.assertEqual([(x["txid"], x["why"]) for x in self.result[self.ADA]["costs"]["refused"]], [("twin", "DUPLICATE PAYOUT")])
        self.assertEqual(self.result[self.ERG]["balance"], self.level[self.ERG] - 11_900_000_000)

    def test_it_earns_only_what_its_trigger_bears_out(self):
        """As any other match by recipient and amount."""
        other = trigger_of(self.second, spent=spent("spend2", "another payment"))
        for rows, words in (([], "no trigger in our own table for this event"), ([other], "names another payment"), ([trigger_of(self.second, amount="1")], "its trigger has another amount")):
            self.assertEqual(self.look(60, [self.old, self.new], triggers=self.table([], rows=rows)), ["BALANCE FELL cardano:ADA"])
            self.assertIn(words, self.result[self.ADA]["costs"]["refused"][0]["why"])
        self.assertEqual(self.look(60, [self.old, self.new], triggers=self.table([], rows=[trigger_of(self.second, spent=spent("spend2", "new"))])), [])
        self.assertEqual(self.look(60, [self.old, self.new], triggers=self.table([], rows=[], reach=self.AT - 1)), [])      # ahead of the table
        self.assertEqual(self.result[self.ADA]["costs"]["ahead"], 1)

    def test_another_alarm_about_it_still_earns_nothing(self):
        other = self.paid("new", self.AT)
        other["outputs"].append({"address": "addr1stranger", "amount": 1_000_000, "tokens": []})
        self.assertEqual(self.look(60, [self.old, other]), ["BALANCE FELL cardano:ADA", "BALANCE FELL ergo:ERG"])
        self.assertEqual(self.result[self.ADA]["costs"]["refused"][0]["why"], "EXTRA OUTPUT")

    def test_every_use_of_the_payout_check_has_the_time_of_the_reading(self):
        """Also where it changes nothing today: a spend that is not in a block has no age."""
        waits, seen, real_run = self.paid("waits", self.AT, time=None, confirmed=False, height=None), {}, R.payouts.run
        names = {"own_payouts", "running_costs", "known_unconfirmed"}

        def watched(*a, **kw):
            seen.setdefault(next(f.function for f in inspect.stack() if f.function in names), set()).add(kw.get("as_of"))
            return real_run(*a, **kw)
        with mock.patch.object(R.payouts, "run", watched):
            self.look(60, [self.old, self.new, waits])
        self.assertEqual(seen, {n: {self.AT + 60} for n in names})

    def test_one_that_is_not_in_a_block_is_in_order_and_takes_nothing_off(self):
        waits = self.paid("waits", self.AT, time=None, confirmed=False, height=None)
        for age in (60, 90_000):
            self.assertEqual(self.look(age, [self.old, waits], gone=False), [])
            self.assertEqual(self.result[self.ADA]["unconfirmed_known"], {"waits"})
            x, = (x for x in self.result[self.ERG]["pending"] if x["id"] == 2)
            self.assertEqual((x["owed"], x["unread"]), (12_000_000_000, "a payout on cardano was not yet confirmed when its history was read"))

    def test_runs_in_which_it_was_held_do_not_hide_the_alarm(self):
        """Runs of every hour before and while it is held, then the one at three hours: against the mark and the last run as well."""
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)

            def run(hour, spends, **kw):
                name = lambda h: R.stamp(self.AT + h * 3600).replace("-", "").replace(":", "")
                s = self.shot(hour * 3600, spends, **kw)
                s["marks"], s["previous"] = R.read_marks(d, name(hour), self.bases, self.assets), R.previous_balances(d, name(hour))
                got = [a[:12] for a in self.judged(s, s["previous"]) if a not in self.known and "STUCK" not in a]
                (d / f"reserves-{name(hour)}.json").write_text(json.dumps({"read_window": [T0, s["read_to"]], "assets": {
                    k: R.asset_doc(self.result[k], self.bases, s) for k in self.bases["assets"]}}))
                return got
            for hour in range(-8, 0):
                self.assertEqual(run(hour, [self.old], gone=False), [])
            for hour in range(0, 3):
                self.assertEqual(run(hour, [self.old, self.new]), [], hour)
                self.assertEqual(self.result[self.ADA]["mark"]["raw"], 0)
            for hour in range(3, 12):
                self.assertEqual(run(hour, [self.old, self.new]), ["BALANCE FELL", "IN-FLIGHT PA"], hour)
            self.assertEqual(run(12, [self.old, self.new], second={"paymentTxId": "new"}, payout_seen={2: True}), [])


class TableOnDisk(unittest.TestCase):
    """read_triggers() from files, as the trigger scan writes them."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)
        self.folder = self.dir / "ergo-scan"
        for m in (mock.patch.object(R, "STATE", self.dir), mock.patch.object(ergo_scan, "LOCK_FILE", self.dir / "table.lock"),
                  mock.patch.object(R._http, "_sleep", self.wait)):
            m.start()
            self.addCleanup(m.stop)
        self.waits, self.busy = [], None

    def wait(self, s):
        self.waits.append(s)
        if self.busy and len(self.waits) == 2:
            self.busy.__exit__(None, None, None)

    def write(self, *rows, **meta):
        self.folder.mkdir(exist_ok=True)
        (self.folder / "contracts.json").write_text("{}")
        base = {"box": "b", "tx": "t", "event": "e", "time": 0, "height": 0}
        rows = {f"b{i}": base | {"box": f"b{i}", "height": h, "time": t} for i, (h, t) in enumerate(rows)}
        meta = {"scanned_to": 100, "read_to": "2026-12-25T07:36:23Z", "contracts_sha256": hashlib.sha256(b"{}").hexdigest()} | meta
        ergo_scan.save(ergo_scan.new_table() | {"triggers": rows, "meta": meta}, self.folder)
        return R.read_triggers()

    TOP = R.seconds("2026-12-25T07:36:23Z")

    def test_how_far_it_reaches(self):
        old = [(90, self.TOP - 900), (100, self.TOP - 500), (101, self.TOP - 100), (95, None)]
        t = self.write(*old)  # a table from before the time was saved: its newest trigger at or below the height
        self.assertEqual((t["error"], t["scanned_to"], t["reach"], t["wait_h"]), (None, 100, self.TOP - 500, R.TRIGGER_WAIT_H))
        self.assertEqual(self.write(*old, scanned_to_time=None)["reach"], self.TOP - 500)
        self.assertEqual(self.write(*old, scanned_to_time=self.TOP - 50)["reach"], self.TOP - 50)
        self.assertEqual([self.write(*old, scanned_to_time=x)["reach_is"] for x in (None, self.TOP - 50)], [R.NEWEST_TRIGGER, R.BLOCK_TIME])
        for after in (1, 3600):  # a block time after the read: what came after the read is not in the table
            t = self.write(*old, scanned_to_time=self.TOP + after)
            self.assertEqual((t["error"], t["reach"]), (None, self.TOP))
        for bad in (self.TOP * 1000, "soon", True, 0, self.TOP + 3601):
            self.assertIn("the time it is read to is", self.write(*old, scanned_to_time=bad)["error"], bad)
        self.assertIn("the time it is read to is None", self.write()["error"])
        self.assertIn("scanned_to is None", self.write(*old[:0], scanned_to=None)["error"])

    def test_what_the_scan_says_is_missing(self):
        self.assertIsNone(self.write((90, self.TOP), unknown_contracts={})["gap"])
        t = self.write((90, self.TOP), unknown_contracts={"2abc": {"boxes": 4, "first_seen": "f"}})
        self.assertEqual((t["error"], t["gap"]), (None, "the trigger scan found 1 contract it does not know, so an event without a trigger in our own table may still have one"))
        table = lambda **kw: {"meta": {}, "rejected": {"b": {"kind": "trigger", "readable": False} | kw}}
        self.assertIn("found 1 unreadable trigger, so", R.table_gap(table()))
        self.assertIsNone(R.table_gap(table(readable=True)))  # a box without the watcher token is no trigger
        self.assertIsNone(R.table_gap(table(kind="commitment")))
        both = table()
        both["meta"]["unknown_contracts"] = {"a": {}, "b": {}}
        self.assertIn("found 2 contracts it does not know and 1 unreadable trigger, so", R.table_gap(both))

    def test_a_missing_or_altered_table_is_an_error_that_names_the_height(self):
        got = R.read_triggers()
        self.assertIn("the trigger table (height not known) cannot be used, run the trigger scan first (python3 -m checks.triggers): FileNotFoundError", got["error"])
        self.write((90, self.TOP))
        with open(self.folder / "triggers.jsonl", "a") as f:
            f.write("{}\n")
        got = R.read_triggers()
        self.assertIn("(height 100) cannot be used", got["error"])
        self.assertIn("triggers.jsonl does not belong to meta.json", got["error"])
        self.assertNotIn(str(self.dir), got["error"])
        self.write((90, self.TOP))
        (self.folder / "contracts.json").write_text("{ }")
        self.assertIn("contracts changed", R.read_triggers()["error"])
        (self.folder / "meta.json").write_text("{bad")
        self.assertIn("(height not known) cannot be used", R.read_triggers()["error"])
        self.assertEqual(self.waits, [])  # only a table in use is asked for again

    def test_it_waits_for_another_run(self):
        self.write((90, self.TOP))
        self.busy = ergo_scan.lock()
        self.busy.__enter__()
        self.assertIsNone(R.read_triggers()["error"])
        self.assertEqual(self.waits, [R.TABLE_PAUSE] * 2)
        with ergo_scan.lock():  # the lock was given back
            self.busy, self.waits = None, []
            self.assertIn("(height 100) cannot be used", (got := R.read_triggers()["error"]))
            self.assertIn("another run is using the trigger table", got)
        self.assertEqual(len(self.waits), R.TABLE_TRIES - 1)


class Marks(CostCase):
    """The rest that the allowance leaves, against the lowest one of the earlier runs."""
    KEY, NOW = "cardano:ADA", "20261226T000000Z"
    PAYS = [CostCase.pay(CostCase(), i) for i in range(1, 11)]
    EVENTS = [CostCase.event(CostCase(), i) for i in range(1, 11)]

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)

    def judged(self, s, base=None):
        base = base or self.base()
        s["marks"] = R.read_marks(self.dir, self.NOW, base, self.assets)
        self.s, (self.result, unknown) = s, R.compute(s, self.assets, self.by_token, WALLETS, base)
        self.r = self.result[self.KEY]
        self.all = R.judge(self.result, unknown, base, s, s["events"])[0]
        self.alarms = [a for a in self.all if self.KEY in a and a.startswith(("BALANCE", "SPEND", "UNEXPLAINED"))]
        return self.r["status"], [a.split(" " + self.KEY)[0] for a in self.alarms]

    def run_of(self, fall, pays=None, events=None, base=None, **history):
        return self.judged(self.snap(fall, self.PAYS if pays is None else pays, self.EVENTS if events is None else events, **history), base)

    def save(self, name="20261225T010000Z", change=None, base=None, read_to="2026-12-25T01:02:00Z"):
        """Leave the file of the run just judged."""
        d = {"read_window": [T0, read_to], "assets": {self.KEY: R.asset_doc(self.r, base or self.base(), self.s)}}
        if change:
            change(d["assets"][self.KEY])
        (self.dir / f"reserves-{name}.json").write_text(json.dumps(d))

    def held(self, **kw):
        """Leave two files of the run just judged, exactly the hold apart: its rest has held."""
        self.save(**kw)
        self.save("20261225T070000Z", read_to="2026-12-25T07:02:00Z", **kw)

    def level(self, *runs):
        """held_level() of (hour, rest) pairs, the files named by their place."""
        x = R.held_level([{"file": f"f{i}", "read_to": R.stamp(R.seconds(T0) + round(h * 3600)), "rest": rest} for i, (h, rest) in enumerate(runs)])
        return x and (x["raw"], x["from"], x["to"])

    def test_a_rest_counts_once_it_has_held(self):
        self.assertEqual(R.MARK_HOLD_H, 6)
        self.assertIsNone(self.level())
        self.assertIsNone(self.level((0, -34)))
        self.assertIsNone(self.level((0, -34), (3, -34), (6 - 1 / 3600, -34)))
        self.assertEqual(self.level((0, -34), (6, -34)), (-34, "f0", "f1"))  # exactly the hold apart counts
        self.assertEqual(self.level((0, -39), (6, -34)), (-34, "f0", "f1"))  # the run that ends the window is in it
        self.assertEqual(self.level((0, -39), (2, -30), (6, -39)), (-30, "f0", "f2"))  # and so is every run inside it
        self.assertEqual(self.level((0, -39), (6, -39), (7, -30)), (-39, "f0", "f1"))  # but no run after its first end
        self.assertEqual(self.level((0, -20), (7, -34), (14, -34), (21, -10)), (-34, "f1", "f2"))  # the lowest of all levels stays
        self.assertEqual(self.level((0, 5), (6, 3)), (5, "f0", "f1"))
        self.assertEqual(self.level((7, -34), (0, -39)), (-34, "f1", "f0"))  # in the order of the read times

    def test_a_fall_while_the_history_is_not_read(self):
        """The last measured run had a fall of 34 ADA, all explained. One payout may cost 3.4 ADA, dust is 0.001."""
        d = R.dust(self.assets[self.KEY])
        for lost in ({"not_covered": [("lock", self.LOCK, "HTTP 503")]}, {"not_covered": [("cold", self.COLD, "HTTP 503")]}):
            self.run_of(34_000_000)
            self.held()
            for fall, want in ((34_000_000, []), (37_400_000 + d, []), (37_400_000 + d + 1, ["BALANCE FELL"]), (5_000_000_000, ["BALANCE FELL"])):
                self.assertEqual(self.run_of(fall, **lost)[1], want, (fall, lost))
                self.assertIn(f"RUNNING COSTS NOT MEASURED {self.KEY}", "".join(self.all))
            self.assertEqual(self.s["marks"]["assets"][self.KEY]["last"], {"file": "reserves-20261225T070000Z.json", "fall": 34_000_000, "fell": False})
            # an unread run in between does not move the size that counts
            self.run_of(37_400_000, **lost)
            self.save("20261225T080000Z", read_to="2026-12-25T08:02:00Z")
            self.assertEqual(self.run_of(37_500_000, **lost)[1], ["BALANCE FELL"])
            (self.dir / "reserves-20261225T080000Z.json").unlink()
        # the costs of nobody's chain, but of the table: as before
        s = self.snap(34_000_000, self.PAYS, self.EVENTS)
        s["triggers"] = R.trigger_table(error="broken")
        self.assertEqual(self.judged(s)[1], ["BALANCE FELL"])

    def test_a_loss_that_the_last_measured_run_found_stays_an_alarm(self):
        lost = {"not_covered": [("lock", self.LOCK, "HTTP 503")]}
        self.assertEqual(self.run_of(5_000_000_000)[1], ["BALANCE FELL"])
        self.held()
        self.assertEqual(self.run_of(5_000_000_000, **lost)[1], ["BALANCE FELL"])
        # and with no measured run at all
        for p in self.dir.glob("*.json"):
            p.unlink()
        self.assertEqual(self.run_of(34_000_000, **lost)[1], ["BALANCE FELL"])

    def test_a_fall_against_the_mark_while_the_history_is_not_read(self):
        """More came in than went out, so only the mark can show a fall."""
        lost = {"not_covered": [("lock", self.LOCK, "HTTP 503")]}
        self.run_of(-100_000_000, [], [])
        self.held()
        for fall, want in ((-97_000_000, []), (-50_000_000, ["BALANCE FELL"])):
            self.assertEqual([a for a in self.run_of(fall, [], [], **lost)[1] if a != "UNEXPLAINED RISE"], want)

    def test_a_run_without_a_measured_allowance_is_in_no_level(self):
        self.assertIsNone(self.level((0, -34), (6, None)))
        self.assertIsNone(self.level((0, None), (6, -34)))
        self.assertEqual(self.level((0, -34), (3, None), (6, -34)), (-34, "f0", "f2"))
        self.assertEqual(self.level((0, -34), (6, None), (12, -34)), (-34, "f0", "f2"))
        self.assertEqual(self.level((0, None), (1, -39), (7, None), (8, -34)), (-34, "f1", "f3"))  # the window goes on to the next readable run

    def test_an_unread_run_between_readable_ones(self):
        """For an unread lock history, and for an unread cold wallet that holds coin."""
        name = lambda day, hour: f"202612{day}T{hour}0000Z"
        for lost in ({"not_covered": [("lock", self.LOCK, "HTTP 503")]}, {"not_covered": [("cold", self.COLD, "HTTP 503")]}):
            for (day, hour), history in (((25, "01"), {}), ((25, "07"), lost)):
                self.run_of(0, **history)
                self.assertEqual(self.r["rest"], 0 if history else -34_000_000)  # with nothing allowed the figure is too high
                self.save(name(day, hour), read_to=f"2026-12-{day}T{hour}:02:00Z")
            self.assertEqual(self.judged(self.wrapped(0)), (R.SHORT_EXPLAINED, []))
            self.assertIsNone(self.r["mark"])
            self.assertIn("no level has held for 6 hours yet, so there is no mark to compare with; 2 earlier runs with this baseline looked at "
                          "(1 left out, the allowance was not measured there)", R.mark_text(self.r))
            self.save(name(25, "13"), read_to="2026-12-25T13:02:00Z")
            self.assertEqual(self.run_of(0), (R.SHORT_EXPLAINED, []))
            m = self.r["mark"]
            self.assertEqual((m["raw"], m["from"], m["to"], m["runs"], m["left_out"]),
                             (-34_000_000, "reserves-20261225T010000Z.json", "reserves-20261225T130000Z.json", 3, 1))
            self.assertIn("; 3 earlier runs looked at (1 left out, the allowance was not measured there), the oldest read 2026-12-25T01:02:00Z;", R.mark_text(self.r))
            self.assertEqual(R.cost_doc(self.r)["mark"]["earlier_runs_left_out"], 1)
            marks = self.s["marks"]
            self.assertEqual((marks["used"], marks["unread"], marks["older"], marks["unusable"]),
                             (["reserves-20261225T010000Z.json", "reserves-20261225T130000Z.json"], ["reserves-20261225T070000Z.json"], [], []))
            self.assertIn("; running costs not measured there, not used: reserves-20261225T070000Z.json", R.mark_lines(marks)[0])
            self.assertEqual(self.judged(self.wrapped(34_000_000)), (R.SHORT, ["BALANCE FELL"]))
            self.assertEqual(self.r["gap"], 34_000_000)
            for p in self.dir.glob("*.json"):
                p.unlink()

    def test_a_file_that_does_not_say_whether_it_measured_is_not_used(self):
        self.run_of(0)
        for change in (lambda a: a["running_costs"].pop("status"), lambda a: a["running_costs"].update(status="maybe")):
            self.held(change=change)
            self.run_of(0)
            self.assertEqual((self.r["mark"], len(self.s["marks"]["unusable"])), (None, 2))

    def test_a_rise_inside_the_hold_does_not_lower_the_mark(self):
        self.assertEqual(self.level((0, -34), (6, -34), (7, -39), (12, -39), (13, -34), (20, -34)), (-34, "f0", "f1"))
        self.assertEqual(self.level((0, -34), (6, -34), (7, -39), (12, -39), (13, -39)), (-39, "f2", "f4"))  # still there at the hold: it does

    def test_a_deposit_seen_before_its_event_leaves_no_alarm_behind(self):
        """One run with 5 ADA more in custody, then ordinary ones."""
        for times in (("25T01", "25T02", "25T03", "25T04", "25T12"), ("25T01", "26T01", "27T01", "28T01", "29T01"), ("25T01", "25T07", "25T13", "25T19", "26T01")):
            for p in self.dir.glob("*.json"):
                p.unlink()
            for i, t in enumerate(times):
                with mock.patch.object(self, "NOW", f"202612{t}0000Z", create=True):
                    status, alarms = self.run_of(-5_000_000 if i == 1 else 0)
                self.assertEqual((status, alarms), (R.SHORT_EXPLAINED, ["UNEXPLAINED RISE"] if i == 1 else []), (times, i))
                self.save(f"202612{t}0000Z", read_to=f"2026-12-{t[:2]}T{t[3:]}:02:00Z")
            with mock.patch.object(self, "NOW", "20261230T000000Z", create=True):
                self.assertEqual(self.run_of(0)[1], [])
            self.assertEqual(self.r["mark"] and self.r["mark"]["raw"], -34_000_000)

    def test_without_a_level_there_is_no_mark_and_the_output_says_so(self):
        for more in (None, "2026-12-25T07:01:59Z"):
            self.run_of(0)
            self.save()
            if more:
                self.save("20261225T070000Z", read_to=more)
            self.assertEqual(self.judged(self.wrapped(34_000_000)), (R.SHORT_EXPLAINED, []))  # the limit of the rule
            self.assertIsNone(self.r["mark"])
            line = (f"no level has held for 6 hours yet, so there is no mark to compare with; {'2 earlier runs' if more else '1 earlier run'} "
                    "with this baseline looked at")
            self.assertIn(line, R.mark_text(self.r))
            self.assertIn(line, "\n".join(R.report_lines(self.result, self.base(), self.s, [], [], {})))
            self.assertIsNone(R.cost_doc(self.r)["mark"])

    def test_the_line_of_a_gap_with_an_unmoved_balance(self):
        self.run_of(-5_000_000)
        self.held()
        self.assertEqual(self.run_of(0), (R.SHORT, ["BALANCE FELL"]))
        self.assertIn(f"BALANCE FELL cardano:ADA: -5,595.436622, no change since the baseline of {self.ACCEPTED}. Against the mark of the earlier runs "
                      "5.000000 is covered by no running cost", self.alarms[0])
        self.assertNotIn("up 0", self.alarms[0])
        self.assertNotIn("0.000000 each", self.alarms[0].split("Since then: ")[0])

    def wrapped(self, theft):
        """That much wrapped ADA leaves the Ergo lock wallet with no event."""
        s = self.snap(0, self.PAYS, self.EVENTS)
        s["chains"]["ergo"]["tokens"][lock_wallet("ergo")][self.assets[self.KEY]["chains"]["ergo"]["token"]] -= theft
        return s

    def test_unused_allowance_does_not_pay_for_a_later_loss(self):
        self.assertEqual(self.run_of(0), (R.SHORT_EXPLAINED, []))  # 34 ADA of costs, 34 received
        self.assertIn("rest -34.000000 (baseline balance less balance less allowed); no level has held for 6 hours yet, so there is no mark to compare with; "
                      "0 earlier runs with this baseline looked at",
                      R.mark_text(self.r))
        self.held()
        self.assertEqual(self.run_of(0), (R.SHORT_EXPLAINED, []))
        self.assertEqual(self.judged(self.wrapped(34_000_000)), (R.SHORT, ["BALANCE FELL"]))
        self.assertIn("Against the mark of the earlier runs 34.000000 is covered by no running cost: rest 0.000000", self.alarms[0])
        self.assertIn("the mark is -34.000000, the lowest level that held for 6 hours, from state/reserves-20261225T010000Z.json to "
                      "state/reserves-20261225T070000Z.json; 2 earlier runs looked at, the oldest read 2026-12-25T01:02:00Z; "
                      "34.000000 above the mark", self.alarms[0])
        self.assertIn(self.KEY, R.suspects(self.result, self.base()))
        self.assertEqual(self.run_of(34_000_000, not_covered=[("cold", self.COLD, "HTTP 503")]), (R.SHORT, ["BALANCE FELL"]))
        self.assertIn("is covered by no running cost that could be read", self.alarms[0])
        d = R.dust(self.assets[self.KEY])
        self.assertEqual(self.judged(self.wrapped(d)), (R.SHORT_EXPLAINED, []))
        self.assertEqual(self.judged(self.wrapped(d + 1)), (R.SHORT, ["BALANCE FELL"]))

    def test_ordinary_business_stays_quiet(self):
        self.run_of(0)
        self.held()
        self.assertEqual(self.run_of(3_400_000, self.PAYS + [self.pay(11)], self.EVENTS + [self.event(11)]), (R.SHORT_EXPLAINED, []))
        self.assertEqual(self.run_of(-5_000_000)[1], ["UNEXPLAINED RISE"])  # as before: above the baseline by 5 ADA
        self.assertEqual(self.r["gap"], 0)
        self.assertNotIn(self.KEY, R.suspects(self.result, self.base()))

    def test_the_lowest_of_all_earlier_runs_counts(self):
        names = []
        for hour, fall in ((1, 20_000_000), (3, 0), (9, 0), (15, 10_000_000)):
            self.run_of(fall)
            names.append(f"20261225T{hour:02}0000Z")
            self.save(names[-1], read_to=f"2026-12-25T{hour:02}:02:00Z")
        self.save("20261226T000000Z")  # not earlier than the run judged
        self.run_of(5_000_000)
        self.assertEqual(self.r["mark"], {"since": self.ACCEPTED, "raw": -34_000_000, "decimals": 6, "from": f"reserves-{names[1]}.json",
                                          "to": f"reserves-{names[2]}.json", "runs": 4, "left_out": 0, "old_rule": 0, "oldest": "2026-12-25T01:02:00Z",
                                          "last": {"file": f"reserves-{names[3]}.json", "fall": 10_000_000, "fell": True}})
        self.assertEqual((self.r["gap"], self.r["status"]), (5_000_000, R.SHORT))
        lines = R.report_lines(self.result, self.base(), self.s, [], [], {})
        self.assertIn("running costs: earlier run files used for the marks: " + ", ".join(f"reserves-{n}.json" for n in names), lines)
        doc = R.asset_doc(self.r, self.base(), self.s)["running_costs"]
        self.assertEqual((doc["rest"]["raw"], doc["above_the_mark"]["raw"], doc["mark"]["raw"], doc["mark"]["earlier_runs"]), (-29_000_000, 5_000_000, -34_000_000, 4))
        self.assertEqual((doc["mark"]["from_file"], doc["mark"]["to_file"]), tuple(f"reserves-{n}.json" for n in names[1:3]))

    def test_a_file_that_does_not_fit_is_named_and_gives_no_mark(self):
        def set_(*path, value):
            def change(a):
                for k in path[:-1]:
                    a = a[k]
                a[path[-1]] = value
            return change
        self.run_of(0)
        for change in (set_("running_costs", "rest", "raw", value=0), set_("running_costs", "allowed", "raw", value=99), set_("balance", "raw", value=7),
                       set_("balance", "raw", value="7"), set_("balance", "decimals", value=5), set_("baseline", "balance", "raw", value=1),
                       set_("running_costs", "since", value=T0), lambda a: a.pop("custody")):
            self.save("20261225T070000Z", read_to="2026-12-25T07:02:00Z")  # a good one: with the bad one before it no level has held
            self.save(change=change)
            self.run_of(0)
            self.assertIsNone(self.r["mark"])
            self.assertEqual([a.split(": ")[0] for a in self.all if a.startswith("EARLIER")], ["EARLIER RUN NOT USED state/reserves-20261225T010000Z.json"])
            (self.dir / "reserves-20261225T070000Z.json").unlink()
        self.assertIn("could not be used: reserves-20261225T010000Z.json", "\n".join(R.report_lines(self.result, self.base(), self.s, [], [], {})))

        def other_balance(a):  # fits in itself, with another balance than the baseline in force
            a["baseline"]["balance"]["raw"] -= 5
            a["running_costs"]["rest"]["raw"] -= 5
        self.save(change=other_balance)
        self.run_of(0)
        self.assertEqual((self.r["mark"], len(self.s["marks"]["unusable"])), (None, 1))
        (self.dir / "reserves-20261225T010000Z.json").write_text("{bad")
        self.run_of(0)
        self.assertEqual(self.s["marks"]["used"], [])
        self.assertEqual(self.s["marks"]["unusable"][0][0], "reserves-20261225T010000Z.json")
        self.assertNotIn(str(self.dir), json.dumps(self.s["marks"]))

    def test_other_baselines_and_older_files_give_no_mark(self):
        self.run_of(0)
        self.held()
        self.run_of(0)
        later = self.base(accepted="2026-12-24T18:30:00Z")  # accepted by this run: the marks it read belong to the old baseline
        r = R.compute(self.s, self.assets, self.by_token, WALLETS, later)[0][self.KEY]
        self.assertEqual((r["mark"], r["gap"]), (None, 0))
        self.held(base=self.base(accepted=T0))
        self.run_of(0)
        self.assertEqual((self.r["mark"], self.s["marks"]["unusable"], self.s["marks"]["used"], self.s["marks"]["held"]), (None, [], [], {}))
        self.held(change=lambda a: a.pop("running_costs"))  # from before running costs were measured
        self.run_of(0)
        self.assertEqual((self.r["mark"], self.s["marks"]["older"]), (None, ["reserves-20261225T010000Z.json", "reserves-20261225T070000Z.json"]))
        self.assertIn(self.COLD, self.s["marks"]["held"][self.KEY])  # it still shows which wallets held coin
        self.assertEqual((self.r["earlier_runs"], self.r["runs_left_out"]), (0, 0))  # and is not one of the runs looked at
        self.held(change=lambda a: a["running_costs"].pop("rest"))  # measured, but from before the rest was saved
        self.run_of(0)
        self.assertEqual(self.r["mark"]["raw"], -34_000_000)
        del self.s["marks"]["assets"][self.KEY]["left_out"], self.s["marks"]["unread"]  # marks saved before runs were left out still replay
        r = R.compute(self.s, self.assets, self.by_token, WALLETS, self.base())[0][self.KEY]
        self.assertEqual((r["mark"]["raw"], r["runs_left_out"]), (-34_000_000, 0))
        self.assertNotIn("not measured there", R.mark_lines(self.s["marks"])[0])

    def test_a_rest_under_the_earlier_rule_counts_only_where_the_rule_changed_nothing(self):
        """The earlier rule refused payouts of dust and allowed events without a trigger. A mark from it could hide a loss, or alarm for none."""
        def earlier(**kw):
            def change(a):
                del a["running_costs"]["rule"]
                a["running_costs"].update(kw)
            return change
        self.run_of(0)  # ten payouts
        self.held(change=earlier())
        self.assertEqual(self.run_of(0), (R.SHORT_EXPLAINED, []))
        self.assertIsNone(self.r["mark"])
        marks = self.s["marks"]
        self.assertEqual((marks["used"], marks["unread"], marks["unusable"], marks["other_rule"]),
                         ([], [], [], ["reserves-20261225T010000Z.json", "reserves-20261225T070000Z.json"]))
        self.assertIn(self.COLD, marks["held"][self.KEY])
        self.assertIn("2 earlier runs with this baseline looked at (2 left out, what was allowed there was decided by an earlier rule)", R.mark_text(self.r))
        self.assertNotIn("not measured there", R.mark_text(self.r))
        self.assertIn("; allowed by an earlier rule, not used: reserves-20261225T010000Z.json, reserves-20261225T070000Z.json", R.mark_lines(marks)[0])
        for what in ("payouts", "fee_hand_outs", "refused_count"):  # any one of them is enough
            self.held(change=earlier(**{"payouts": 0, "fee_hand_outs": 0, "refused_count": 0} | {what: 1}))
            self.run_of(0)
            self.assertEqual((self.r["mark"], self.r["runs_old_rule"], self.r["runs_left_out"]), (None, 2, 0), what)
        # nothing was paid yet: both rules give the same rest, so it stays a mark, and a loss since then alarms
        self.run_of(0, [], [])
        self.held(change=earlier())
        self.assertEqual(self.run_of(34_000_000), (R.SHORT_EXPLAINED, []))
        self.assertEqual((self.r["mark"]["raw"], self.r["mark"]["old_rule"], self.s["marks"]["other_rule"]), (0, 0, []))
        self.assertEqual(self.run_of(34_000_011)[1], ["BALANCE FELL"])
        self.assertEqual(self.r["gap"], 11)

    def test_an_early_payout_that_proves_false_alarms_and_a_true_one_does_not(self):
        """Allowed ahead of the table in the runs whose rest held; then the table reaches it."""
        def run(rows, reach):
            s = self.snap(3_400_000, [self.pay(1)], [self.event(1)])
            s["triggers"] = self.table([], rows=rows, reach=reach)
            return self.judged(s)
        self.assertEqual(run([], self.AT), (R.SHORT_EXPLAINED, []))
        self.held()
        self.assertEqual(run([trigger_of(self.event(1))], self.AT + 9000), (R.SHORT_EXPLAINED, []))
        self.assertEqual(run([], self.AT + 9000), (R.SHORT, ["BALANCE FELL"]))

    def test_accepting_a_loss_above_the_mark_or_a_refused_spend_needs_the_flag(self):
        accept = lambda **kw: R.accept_baseline(self.dir / "b.json", self.result, base, [self.KEY], "why", self.s, **kw)
        base = self.base(balance=100_000_000)
        lift = -self.SHORT_BY - 100_000_000
        theft = self.pay(20, ada=9_600_000, tokens=0, to="addr1thief", txid="theft")
        self.look(lift, [self.pay(1), theft], [self.event(1)], base)
        self.assertEqual((self.r["fall"], [a[:21] for a in self.alarms]), (0, ["SPEND NOT ALLOWED FOR"]))
        with self.assertRaisesRegex(ValueError, "hides spends: 1 spend since .* theft 10.000000 .*needs --accept-shortfall"):
            accept()
        self.assertFalse((self.dir / "b.json").exists())
        extra = accept(accept_shortfall=True)
        self.assertEqual([a.split(":")[0] for a in extra], ["REFUSED SPENDS ACCEPTED cardano"])
        self.assertIn("theft 10.000000", extra[0])
        # a loss of the unused allowance, with the balance where the baseline has it
        self.run_of(lift - 34_000_000, base=self.base(balance=100_000_000))
        self.held(base=self.base(balance=100_000_000))
        base = self.base(balance=100_000_000)
        self.run_of(lift, base=base)
        self.assertEqual((self.r["fall"], self.r["gap"], [a[:12] for a in self.alarms]), (0, 34_000_000, ["BALANCE FELL"]))
        with self.assertRaisesRegex(ValueError, "a fall from 100.000000"):
            accept()

    def test_a_refused_spend_is_read_a_second_time(self):
        self.look(0, [self.pay(1)], [])  # the event list does not show the payout yet, and receipts hide its cost
        self.assertEqual([a[:21] for a in self.alarms], ["SPEND NOT ALLOWED FOR"])
        self.assertIn(self.KEY, R.suspects(self.result, self.base()))

    def test_a_refused_spend_alarms_from_one_unit_above_dust(self):
        for fee, want in ((400_010, []), (400_011, ["SPEND NOT ALLOWED FOR"])):
            self.assertEqual(self.look(3_400_000, [self.pay(1, fee=fee)], [self.event(1)])[1], want)

    def test_counted_from_is_checked(self):
        row = self.base()["assets"][self.KEY]
        p = self.dir / "b.json"

        def load(**kw):
            p.write_text(json.dumps({"assets": {self.KEY: row | kw}, "reviewed_unpaid_events": {}, "history": [{"asset": self.KEY, "to": row["balance"]}]}))
            return R.load_baseline(p)
        for good in ({}, {"counted_from": {"time": T0, "block": None}}, {"counted_from": {"time": self.ACCEPTED, "block": 7}}):
            load(**good)
        for bad in ({"time": "2026-12-24T18:25:42Z"}, {"block": 7}, {"time": T0, "block": "7"}, {"time": T0, "block": True}, "soon"):
            with self.assertRaisesRegex(ValueError, "counted_from"):
                load(counted_from=bad)


class InFlight(unittest.TestCase):
    """The payout of transfer 1 is on chain, and the event list does not name it yet. 5,000 are in flight, 120 of them fees, so 4,880 are due."""
    KEY, DUE = "doge:COIN", 488_000

    def event(self, n=1, src="doge", dst="cardano", amt=5_000, **kw):
        token = {"id": {"doge": "doge", "ergo": "rsE"}[src], "chain": src, "significantDecimal": 6}
        return event(n, src, dst, amt, lockToken=token) | kw

    def pay(self, amt=4_880, txid="p1", to="x", extra=(), **kw):
        """A payout of the wrapped token on Cardano."""
        out = [{"address": to, "amount": 3_000_000, "tokens": [{"token": "rsC", "amount": amt}]}, *extra]
        return {"txid": txid, "time": 1798099791, "height": 5, "confirmed": True, "fee": 400_000, "failed": False,
                "inputs": [{"address": "CL", "amount": 900_000_000, "tokens": []}],
                "outputs": out + [{"address": "CL", "amount": 890_000_000, "tokens": []}]} | kw

    def look(self, paid, spends=None, events=None, recorded=0, previous=None, deposited=5_000, chain="cardano", change=None, **history):
        """`paid` of the wrapped token have left the lock wallet. spends None: the history was not read. change: made to the snapshot.
        -> the first words of the alarms of COIN"""
        events = [self.event()] if events is None else events
        self.s = s = snap(custody=10_000_000 + 100 * deposited, events=events, **{f"{chain}_out": {"cardano": 40_000, "ergo": 60_000}[chain] + paid})
        if spends is not None or history:
            s["histories"][chain] = {"spends": spends or [], "not_covered": [], "notes": [], "read": 1, "from": 0, "read_at": T0} | history
        s["previous"] = previous
        if change:
            change(s)
        self.base = baseline(recorded)
        self.r, unknown, self.result = small(s, base=self.base)
        self.all, self.notes = R.judge(self.result, unknown, self.base, s, s["events"], previous)
        self.lines = [a for a in self.all if self.KEY in a]
        return [a.split(" " + self.KEY)[0] for a in self.lines]

    def test_history_not_read_is_not_checked_and_no_fall(self):
        lost = {"not_covered": [("lock", "CL", "BadReply: history stops at 288")]}
        for history in ({}, lost | {"read": 0}, lost):
            self.assertEqual(self.look(4_880, **history), [R.OPEN_PAYOUT])
            self.assertEqual(self.lines, ["IN-FLIGHT PAYOUT NOT CHECKED doge:COIN: 0.00488000 of the fall since the baseline is not checked; the payout history of cardano was not read, and "
                                          "transfer 1 to cardano (0.00488000 due) is in flight. It may have been paid already"])
            self.assertEqual((self.r["status"], self.r["balance"], self.r["pending_total"], R.suspects(self.result, self.base)), (R.IN_FLIGHT, -self.DUE, 500_000, [self.KEY]))
        d = R.asset_doc(self.r, self.base, self.s)
        self.assertEqual({k: d["fall_not_checked"][k]["raw"] for k in ("amount", "of_the_fall", "due", "status_balance")},
                         {"amount": self.DUE, "of_the_fall": self.DUE, "due": self.DUE, "status_balance": 0})
        self.assertEqual((d["balance"]["raw"], d["fall_not_checked"]["event_ids"], d["fall_not_checked"]["chains"]), (-self.DUE, [1], ["cardano"]))
        self.assertIn("  of the fall, and the status is taken without it: the payout history", "\n".join(R.report_lines(self.result, self.base, self.s, [], [], {})))
        # not paid yet: nothing fell and nothing is said
        self.assertEqual(self.look(0), [])
        self.assertIsNone(R.asset_doc(self.r, self.base, self.s)["fall_not_checked"])

    def test_a_larger_fall_alarms_for_what_is_beyond_it(self):
        dust = R.dust({"D": 8, "S": 6})
        for more, want in ((0, [R.OPEN_PAYOUT]), (dust, [R.OPEN_PAYOUT]), (dust + 1, ["BALANCE FELL", R.OPEN_PAYOUT]), (700_000, ["BALANCE FELL", R.OPEN_PAYOUT])):
            self.assertEqual(self.look(4_880, recorded=more), want, more)
        self.assertEqual((self.r["status"], self.r["beyond"], self.r["status_balance"]), (R.IN_FLIGHT, 700_000, 0))
        self.assertTrue(self.lines[0].startswith("BALANCE FELL doge:COIN: 0.00700000 more than running costs and transfers in flight can explain. The balance: 0.00700000 -> "
                                                 "-0.00488000, down 0.01188000 since the baseline of 2026-12-01T00:00:00Z. Not checked: 0.00488000 of it, because the "
                                                 "payout history of cardano was not read, and transfer 1 to cardano (0.00488000 due) is in flight"), self.lines)
        # what is beyond it counts in the status: here 0.007 went out as well
        self.look(4_880, deposited=5_000 - 7_000)
        self.assertEqual((self.r["status"], self.r["status_balance"]), (R.SHORT, -700_000))

    def test_only_transfers_to_a_chain_that_was_not_read_count(self):
        self.assertEqual(self.look(4_880, []), ["BALANCE FELL"])       # read, and no payout there
        # the history of Ergo was not read, but the transfer goes to Cardano
        self.s["histories"].pop("ergo", None)
        self.assertEqual((self.r["room"], self.r["status"]), (0, R.SHORT))
        # one whose payout the list names and our reader confirms has only fees left
        e = self.event(paymentTxId="p1")
        s = snap(custody=10_500_000, cardano_out=44_880 + 5_000, events=[e], seen={1: True})
        r, unknown, result = small(s, base=baseline(0))
        self.assertEqual((r["room"], [a.split(" " + self.KEY)[0] for a in R.judge(result, unknown, baseline(0), s, [])[0] if self.KEY in a]), (0, ["BALANCE FELL"]))
        # nor does a stopped transfer: it is not in flight
        self.look(4_880, events=[self.event(status={"status": "Seized", "reason": "x"})])
        self.assertEqual(self.r["room"], 0)

    def test_several_transfers_are_one_line(self):
        events = [self.event(n) for n in range(1, 8)]
        self.assertEqual(self.look(4_880 * 2, events=events, deposited=35_000), [R.OPEN_PAYOUT])
        self.assertIn("transfers 1 to cardano (0.00488000 due), 2 to cardano (0.00488000 due), ", self.lines[0])
        self.assertIn("5 to cardano (0.00488000 due) and 2 more (0.00976000 due) are in flight. They may have been paid already", self.lines[0])

    def test_a_payout_our_own_reader_finds_counts_as_paid(self):
        self.assertEqual(self.look(4_880, [self.pay()]), [])
        self.assertEqual((self.r["balance"], self.r["pending_total"], self.r["status"], self.r["not_checked"]), (0, 12_000, R.IN_FLIGHT, 0))
        self.assertIs(R.asset_doc(self.r, self.base, self.s)["payouts_not_looked_for"], False)
        x, = R.asset_doc(self.r, self.base, self.s)["pending"]["events"]
        self.assertEqual((x["note"], x["payment_tx"], x["payout_found_by_our_own_reader"], x["still_owed"]["raw"]),
                         ("payout found on chain by our own reader (p1), Rosen's list names none yet; fees not yet handed out", None, "p1", 12_000))
        self.assertIn("event 1: payout found on chain by our own reader (p1), Rosen's list names none yet", "\n".join(R.report_lines(self.result, self.base, self.s, [], [], {})))
        # a loss beside it alarms as before
        self.assertEqual(self.look(4_880, [self.pay()], recorded=1_001), ["BALANCE FELL"])

    def test_a_payout_not_confirmed_when_the_history_was_read_is_not_known(self):
        self.assertEqual(self.look(4_880, [self.pay(time=None, height=None, confirmed=False)]), [R.OPEN_PAYOUT])
        self.assertIn("a payout on cardano was not yet confirmed when its history was read, and transfer 1", self.lines[0])
        self.assertEqual(self.look(0, [self.pay(time=None, height=None, confirmed=False)]), [])
        self.assertEqual(self.r["pending_total"], 500_000)

    def test_what_was_paid_too_much_or_too_little_stays_in_the_balance(self):
        # 10 more than due: only what is due is taken off, the rest is a fall
        self.assertEqual(self.look(4_900, [self.pay(4_900)]), ["BALANCE FELL"])
        self.assertEqual((self.r["pending_total"], self.r["balance"]), (12_000, -2_000))
        # 10 less: that is still owed, no surplus and no fall
        self.assertEqual(self.look(4_870, [self.pay(4_870)]), [])
        self.assertEqual((self.r["pending_total"], self.r["balance"]), (13_000, 0))
        self.assertIn("; it paid 0.00001000 less than is due, and that is still counted as owed", self.r["pending"][0]["note"])

    def test_a_second_payout_and_one_in_doubt_hide_nothing(self):
        self.assertEqual(self.look(2 * 4_880, [self.pay(), self.pay(txid="p2", time=1798099999)]), ["BALANCE FELL"])
        self.assertEqual((self.r["pending_total"], self.r["balance"]), (12_000, -self.DUE))
        # an alarm on the match: something else went out with it
        other = {"address": "stranger", "amount": 5_000_000, "tokens": []}
        self.assertEqual(self.look(4_880, [self.pay(extra=[other])]), ["BALANCE FELL"])
        self.assertEqual((self.r["pending_total"], self.r["room"]), (500_000, 0))

    def test_two_like_transfers_and_one_payout(self):
        self.assertEqual(self.look(4_880, [self.pay()], events=[self.event(1), self.event(2)], deposited=10_000), [])
        self.assertEqual((self.r["pending_total"], self.r["balance"]), (512_000, 0))

    def test_to_ergo_the_fees_leave_with_the_payout(self):
        e = self.event(dst="ergo")
        self.assertEqual(self.look(5_000, events=[e], chain="ergo"), [R.OPEN_PAYOUT])
        self.assertIn("0.00500000 of the fall since the baseline is not checked; the payout history of ergo was not read, and transfer 1 to ergo (0.00500000 due, fees included) is in flight", self.lines[0])
        box = lambda a, amt: {"address": a, "amount": 1_500_000, "tokens": [{"token": "rsE", "amount": amt}]}
        tx = self.pay() | {"inputs": [{"address": "EL", "amount": 900_000_000, "tokens": []}],
                           "outputs": [box("x", 4_880) | {"amount": 200_300_000}, box("EN", 120), {"address": "EL", "amount": 690_000_000, "tokens": []}]}
        self.assertEqual(self.look(5_000, [tx], events=[e], chain="ergo"), [])
        self.assertEqual((self.r["pending_total"], self.r["balance"]), (0, 0))
        self.assertTrue(self.r["pending"][0]["note"].endswith("names none yet; the same transaction hands out the fees"))

    def test_rose_then_fell_by_a_payout_in_flight(self):
        before = {self.KEY: {"raw": 900_000, "decimals": 8, "read_to": "2026-12-24T12:00:00Z", "file": "f"}}
        # 0.009 above the baseline at the run before, and 4,880 were paid since
        self.assertEqual(self.look(4_880, deposited=5_000 + 9_000, previous=before), [R.RISE, R.OPEN_PAYOUT])
        self.assertIn("0.00488000 lower than in the run read 2026-12-24T12:00:00Z; the payout history of cardano", self.lines[1])
        self.assertEqual(R.asset_doc(self.r, self.base, self.s)["fall_not_checked"]["of_the_fall"]["raw"], 0)
        self.assertEqual(self.look(4_880, deposited=5_000 + 7_000, previous=before), [R.RISE, "ROSE, THEN FELL"])
        self.assertIn("down 0.00688000 since that run. Not checked: 0.00488000 of it, because the payout history", self.lines[1])

    def test_such_a_run_is_not_the_one_the_next_is_compared_with(self):
        with tempfile.TemporaryDirectory() as t:
            t = pathlib.Path(t)
            for name, paid in (("20261224T010000Z", 0), ("20261224T020000Z", 4_880)):
                self.look(paid)
                (t / f"reserves-{name}.json").write_text(json.dumps({"read_window": [T0, T1], "assets": {self.KEY: R.asset_doc(self.r, self.base, self.s)}}))
            self.assertEqual({k: R.previous_balances(t, "20261224T030000Z")[self.KEY][k] for k in ("raw", "file")}, {"raw": 0, "file": "reserves-20261224T010000Z.json"})

    def test_it_cannot_become_a_baseline(self):
        self.look(4_880)
        with self.assertRaisesRegex(ValueError, "may be too low and cannot be a baseline: the payout history of cardano was not read"):
            R.accept_baseline(pathlib.Path("unused"), self.result, self.base, [self.KEY], "why", self.s, True)

    def test_a_history_that_breaks_the_check_is_not_read(self):
        self.assertEqual(self.look(4_880, [{"txid": "p1"}]), [R.OPEN_PAYOUT])

    def test_a_row_that_breaks_the_look_at_the_payouts_is_not_read_and_finds_nothing(self):
        """The payout check itself uses neither the height nor the word "confirmed"."""
        at = lambda s: s["chains"]["cardano"].update(at={"block": 9})
        for field in ("height", "confirmed"):
            row = {k: v for k, v in self.pay().items() if k != field}
            self.assertEqual(self.look(4_880, [row], change=at), [R.OPEN_PAYOUT], field)
            self.assertEqual((self.r["pending_total"], self.r["pending"][0]["unread"]), (500_000, "the payout history of cardano was not read"))
        # one good row before the bad one: that chain gives nothing
        two = [self.event(1), self.event(2, toAddress="y")]
        bad = {k: v for k, v in self.pay(txid="p2", to="y", time=1798099999).items() if k != "height"}
        self.look(4_880, [self.pay(), bad], events=two, deposited=10_000, change=at)
        self.assertEqual([x.get("own_payout") for x in self.r["pending"]], [None, None])

    def before(self, raw, read_to="2026-12-24T12:00:00Z", **kw):
        return {self.KEY: {"raw": raw, "decimals": 8, "read_to": read_to, "file": "f"} | kw}

    def test_a_fall_of_the_run_before_is_no_payout_in_flight(self):
        """A run that could look for every payout has called 0.003 a fall. The next one cannot look, and nothing else has changed."""
        self.assertEqual(self.look(0, [], deposited=2_000), ["BALANCE FELL"])
        one = self.r["balance"], self.r["status"], self.r["status_balance"]
        self.assertEqual(one, (-300_000, R.SHORT, -300_000))
        self.assertEqual(self.look(0, deposited=2_000, previous=self.before(-300_000)), ["BALANCE FELL"])
        self.assertEqual((self.r["balance"], self.r["status"], self.r["status_balance"]), one)
        self.assertNotIn("Not checked", self.lines[0])
        # a payout since then is taken off, the fall of before is not
        self.assertEqual(self.look(4_880, deposited=2_000, previous=self.before(-300_000)), ["BALANCE FELL", R.OPEN_PAYOUT])
        self.assertEqual((self.r["not_checked"], self.r["beyond"], self.r["status_balance"]), (self.DUE, 300_000, -300_000))
        # a run from before the baseline, or in another scale, says nothing: the baseline balance is what counts
        for p in (self.before(-300_000, "2026-11-30T23:59:59Z"), self.before(-300_000, decimals=6), None):
            self.assertEqual(self.look(0, deposited=2_000, previous=p), [R.OPEN_PAYOUT])
        self.assertEqual(self.look(0, deposited=2_000, previous=self.before(-300_000, "2026-12-01T00:00:00Z")), ["BALANCE FELL"])

    def test_a_named_payout_that_our_reader_did_not_find_is_not_open(self):
        for seen, want in ((False, ["BALANCE FELL"]), (True, ["BALANCE FELL"]), (None, ["NOT READ"])):
            self.assertEqual(self.look(4_880, events=[self.event(paymentTxId="pX")], change=lambda s: s.update(payout_seen={1: seen}), recorded=20_000), want)
            if seen is not None:
                self.assertEqual((self.r["room"], self.r["not_checked"]), (0, 0))

    def test_a_rest_within_dust_is_no_fall(self):
        """The baseline is short by 8 units, dust is 10, and 3 more are gone. With an open payout beside it, still nothing fell."""
        self.assertEqual(self.look(3, recorded=-800, deposited=4_992), [])
        self.assertEqual(self.look(4_883, recorded=-800, deposited=4_992), [R.OPEN_PAYOUT])
        self.assertTrue(self.r["status_worse"])
        self.assertEqual((self.r["beyond"], self.r["status"]), (300, R.SHORT))

    def test_running_costs_are_not_said_to_explain_what_was_not_checked(self):
        """Running costs of 20 units, all allowed, make the asset short, and a payout is open beside it."""
        self.look(4_880, recorded=-800, deposited=4_992 - 20)
        self.r["costs"]["allowed"] = 2_000
        alarms, _ = R.judge(self.result, [], self.base, self.s, self.s["events"])
        line, = (a for a in alarms if a.startswith("BALANCE FELL " + self.KEY))
        self.assertTrue(line.endswith('. The asset was "balanced, transfers in flight" at the baseline and is "short" now'), line)
        self.assertNotIn("Running costs explain", line)

    def test_a_payout_that_fits_an_earlier_transfer_too_is_not_checked(self):
        said = "a payout on cardano fits this transfer and an earlier one, and transfer 2 to cardano (0.00488000 due) is in flight. It may have been paid already"
        first = self.event(1, timestamp=1798099791 - 90_000, status="COMPLETED", paymentTxId="p0", spendTxId="z")
        old = self.pay(txid="p0", time=1798099791 - 80_000, height=4)
        self.assertEqual(self.look(4_880, [old, self.pay()], events=[first, self.event(2)]), [R.OPEN_PAYOUT])
        self.assertTrue(self.lines[0].endswith(said), self.lines)
        self.assertEqual((self.r["pending_total"], self.r["status_balance"]), (500_000, 0))
        # two like transfers in flight, both paid: the first is found, the second is not known
        self.assertEqual(self.look(9_760, [self.pay(time=1798099291), self.pay(txid="p2")], events=[self.event(1), self.event(2)], deposited=10_000), [R.OPEN_PAYOUT])
        self.assertTrue(self.lines[0].endswith(said), self.lines)
        self.assertEqual([x.get("own_payout") for x in self.r["pending"]], ["p1", None])
        # something else is wrong with the payout as well, or it is not in the balances yet: no room
        other = {"address": "stranger", "amount": 5_000_000, "tokens": []}
        for pay, at in ((self.pay(extra=[other]), {}), (self.pay(height=9), {"block": 8})):
            self.assertEqual(self.look(4_880, [old, pay], events=[first, self.event(2)], change=lambda s: s["chains"]["cardano"].update(at=at)), ["BALANCE FELL"])
            self.assertEqual(self.r["room"], 0)

    def test_a_payout_the_list_names_is_not_looked_for_again(self):
        """Our reader did not see the named payout at the balances, while the history of before has a payout for it that is not confirmed."""
        e = self.event(paymentTxId="p1")
        s = snap(custody=10_500_000, cardano_out=44_880, events=[e])
        s["histories"]["cardano"] = {"spends": [self.pay()], "not_covered": [], "notes": [], "read": 1, "from": 0, "read_at": T0}
        assets, _ = R.load_assets(TOKENS)
        self.assertEqual(R.own_payouts(s, SMALL, assets), ({}, {}))
        s["histories"]["cardano"]["spends"] = [self.pay(time=None, height=None, confirmed=False)]
        self.assertEqual(R.own_payouts(s, SMALL, assets), ({}, {}))

    def test_a_balance_that_may_be_counted_twice_is_no_baseline_without_a_fall_either(self):
        """The payout is hidden: by a rise, or because there is no baseline yet."""
        self.look(4_880, deposited=11_000)
        for base in (EMPTY | {"assets": {}, "history": []}, baseline(0)):
            r, _, result = small(self.s, base=base)
            self.assertEqual((r["balance"], r["not_checked"], r["room"]), (112_000, 0, self.DUE))
            self.assertIs(R.asset_doc(r, base, self.s)["payouts_not_looked_for"], True)
            with self.assertRaisesRegex(ValueError, "may be too low and cannot be a baseline"):
                R.accept_baseline(pathlib.Path("unused"), result, base, [self.KEY], "why", self.s, True)

    def test_the_line_names_running_costs_only_if_they_were_measured(self):
        for table, says in ((None, "more than running costs and transfers in flight can explain"), (R.trigger_table(error="broken"), "0.00700000 more than transfers in flight can explain")):
            self.look(4_880, recorded=700_000, change=lambda s: s.update(triggers=table or s["triggers"]))
            self.assertIn(says, self.lines[0])
            self.assertEqual(self.lines[0].startswith("BALANCE FELL"), True)

    def test_against_the_mark_the_lines_say_so(self):
        """0.00011 lower than the baseline, and 0.00491 above the mark, because other coin had come in before."""
        mark = {"assets": {self.KEY: {"raw": -480_000, "since": "2026-12-01T00:00:00Z", "decimals": 8, "runs": 2, "oldest": T0, "from": "a", "to": "b", "last": None}}, "held": {}, "unusable": [], "hold_h": 6}
        look = lambda paid: self.look(paid, recorded=0, deposited=9_800, change=lambda s: s.update(marks=mark), previous=self.before(480_000))
        self.assertEqual(look(4_880 + 30), ["BALANCE FELL", "ROSE, THEN FELL", R.OPEN_PAYOUT])
        self.assertEqual((self.r["gap"], self.r["fall_left"], self.r["not_checked"], self.r["beyond"]), (491_000, 11_000, self.DUE, 3_000))
        self.assertIn("down 0.00011000 since the baseline of 2026-12-01T00:00:00Z. Not checked: 0.00488000 against the mark of the earlier runs, because the payout history", self.lines[0])
        self.assertIn(": 0.00488000 lower against the mark of the earlier runs; the payout history", self.lines[2])

    def hand_out(self, rows=None, spent_by="hand", **tx):
        """The fees of transfer 1 were handed out on Ergo by `hand`: 120 more of the wrapped token are out. -> a change for look()"""
        def change(s):
            s["chains"]["ergo"]["tokens"]["EL"]["rsE"] -= 120
            row = {"txid": "hand", "time": 1798099900, "height": 6, "confirmed": True, "fee": 1_100_000, "failed": False,
                   "inputs": [{"address": "EL", "amount": 9 * 10 ** 8, "tokens": []}], "outputs": [{"address": "EN", "amount": 1_500_000, "tokens": [{"token": "rsE", "amount": 120}]}]} | tx
            s["histories"]["ergo"] = {"spends": [row], "not_covered": [], "notes": [], "read": 1, "from": 0, "read_at": T0}
            mine = [trigger_of(e, target="rsC", spent=spent(spent_by, None)) for e in s["events"] if e["id"] == 1] if rows is None else rows
            s["triggers"] = R.trigger_table(mine, scanned_to=1000, reach=R.seconds(T1))
        return change

    def known(self, n=1, **kw):
        """A transfer whose event id is that of its source transaction, as our table has it."""
        return self.event(n, sourceTxId=f"s{n}", eventId=ergo_scan.event_id(f"s{n}"), **kw)

    GONE = "fees handed out on Ergo (hand), Rosen's list names no hand-out yet"

    def test_fees_handed_out_before_the_list_says_so_are_not_owed(self):
        # the payout is found by our reader
        self.assertEqual(self.look(4_880, [self.pay()], events=[self.known()], change=self.hand_out()), [])
        self.assertEqual((self.r["balance"], self.r["pending_total"], self.r["pending"][0]["note"]),
                         (0, 0, "payout found on chain by our own reader (p1), Rosen's list names none yet; " + self.GONE))
        self.assertIn("event 1: payout found on chain", "\n".join(R.report_lines(self.result, self.base, self.s, [], [], {})))
        # the list names the payout, and our reader saw it
        self.assertEqual(self.look(4_880, [self.pay()], events=[self.known(paymentTxId="p1")],
                                   change=lambda s: (self.hand_out()(s), s.update(payout_seen={1: True}))), [])
        self.assertEqual((self.r["pending_total"], self.r["pending"][0]["note"]), (0, "payout confirmed on chain, " + self.GONE))
        # the history of the payout was not read: what is due stays owed, and has room as before
        self.assertEqual(self.look(4_880, events=[self.known()], change=self.hand_out()), [R.OPEN_PAYOUT])
        self.assertEqual((self.r["pending_total"], self.r["room"], self.r["status_balance"], self.r["pending"][0]["note"]), (self.DUE, self.DUE, 0, self.GONE))
        # a loss beside it alarms
        self.assertEqual(self.look(4_880, [self.pay()], events=[self.known()], recorded=1_001, change=self.hand_out()), ["BALANCE FELL"])

    def test_a_fee_hand_out_never_says_that_the_payout_was_made(self):
        for events, seen in (([self.known()], {}), ([self.known(paymentTxId="pX")], {1: False})):
            self.assertEqual(self.look(4_880, [], events=events, change=lambda s: (self.hand_out()(s), s.update(payout_seen=seen))), ["BALANCE FELL"])
            self.assertEqual((self.r["pending_total"], self.r["room"], self.r["balance"]), (self.DUE, 0, -self.DUE))
        self.assertEqual(self.r["pending"][0]["note"], "payout recorded, not confirmed on chain; counted without the fees; " + self.GONE)

    def test_only_a_confirmed_reward_transaction_of_its_own_trigger_takes_the_fees_off(self):
        t = lambda **kw: trigger_of(self.known(), target="rsC", spent=spent("hand", None), **kw)
        fell = lambda change, events=None: self.look(4_880, [self.pay()], events=events or [self.known()], change=change)
        for name, change in (("not confirmed", self.hand_out(confirmed=False)), ("failed", self.hand_out(failed=True)), ("not in the history", self.hand_out(spent_by="other")),
                             ("no trigger", self.hand_out([])), ("unspent", self.hand_out([t() | {"spent": None}])), ("fraud", self.hand_out([t() | {"spent": spent("hand", None, "fraud")}])),
                             ("another amount", self.hand_out([t() | {"amount": "1"}])),
                             ("above the balances", lambda s: (self.hand_out()(s), s["chains"]["ergo"].update(at={"block": 5}))),
                             ("no Ergo history", lambda s: (self.hand_out()(s), s["histories"].pop("ergo"))),
                             ("broken table", lambda s: (self.hand_out()(s), s.update(triggers=R.trigger_table(error="broken"))))):
            with self.subTest(name):
                self.assertEqual(fell(change)[0], "BALANCE FELL")
                self.assertEqual((self.r["pending_total"], self.r["balance"]), (12_000, -12_000))
        # one transaction, one event: not when another event names it, and not for two events at once
        self.assertEqual(fell(self.hand_out(), [self.known(), self.event(7, status="COMPLETED", paymentTxId="p7", spendTxId="hand", toAddress="y")]), ["BALANCE FELL"])
        two = [self.known(1), self.known(2)]
        s = snap(events=two)
        self.hand_out([trigger_of(e, target="rsC", spent=spent("hand", None)) for e in two])(s)
        assets, _ = R.load_assets(TOKENS)
        self.assertEqual(R.own_handouts(s, SMALL, assets), {})
        s["events"] = two[:1]
        self.assertEqual(R.own_handouts(s, SMALL, assets), {1: "hand"})
        # an event the list has twice, and one that breaks: the other is still judged
        s["events"] = [two[0], two[0] | {"id": 9}]
        self.assertEqual(R.own_handouts(s, SMALL, assets), {})
        s["events"] = [two[1] | {"sourceTxId": None}, two[0]]
        self.assertEqual(R.own_handouts(s, SMALL, assets), {1: "hand"})

    def test_a_replay_keeps_the_trigger_behind_a_fee_hand_out(self):
        def saved(s):
            self.hand_out()(s)
            R.own_handouts(s, SMALL, R.load_assets(TOKENS)[0])
            s["triggers"] = R.saved_table(json.loads(json.dumps(R.table_doc(s["triggers"]))))
        self.assertEqual(self.look(4_880, [self.pay()], events=[self.known()], change=saved), [])
        self.assertEqual(self.r["pending_total"], 0)

        def other(s):       # a run that did not look it up does not say
            self.hand_out()(s)
            s["triggers"]["only"] = set()
        self.assertEqual(self.look(4_880, [self.pay()], events=[self.known()], change=other), ["BALANCE FELL"])


class InFlightCoin(CostCase):
    """The same for a coin with an allowance: ADA, short with the cause established."""
    KEY, NOW, PAYS, EVENTS = Marks.KEY, Marks.NOW, Marks.PAYS, Marks.EVENTS
    setUp, judged, run_of, save, held = Marks.setUp, Marks.judged, Marks.run_of, Marks.save, Marks.held

    def ada(self, src="cardano", dst="ergo", n=50, **kw):
        return self.event(n, "cardano:ADA", src, dst, 50_000_000, bridgeFee="1000000", networkFee="500000", status="processing", paymentTxId=None, spendTxId=None, **kw)

    def at(self, fall, src, dst, **history):
        """ADA is `fall` lower than the baseline for an outsider who does not know that transfer 50 was paid."""
        e = self.ada(src, dst)
        s = self.snap(fall - 50_000_000, self.PAYS, self.EVENTS + [e], **history)
        got = self.judged(s)
        self.open = [a for a in self.all if a.startswith(R.OPEN_PAYOUT + " " + self.KEY)]
        return got

    def test_the_allowance_and_a_payout_are_both_taken_off(self):
        d = R.dust(self.assets[self.KEY])
        # the ten payouts cost 34 ADA; the transfer to Ergo takes 50 with its fees
        self.assertEqual(self.at(84_000_000, "cardano", "ergo"), (R.SHORT_EXPLAINED, []))
        self.assertIn("50.000000 of the fall since the baseline is not checked; the payout history of ergo was not read, and transfer 50 to ergo (50.000000 due, fees included)", self.open[0])
        self.assertIn("not explained 50.000000, of which 50.000000 may be a payout in flight and is not checked", R.cost_text(self.r))
        self.assertEqual(self.at(84_000_000 + d, "cardano", "ergo")[1], [])
        self.assertEqual(self.at(84_000_000 + d + 1, "cardano", "ergo")[1], ["BALANCE FELL"])
        self.assertEqual(self.at(34_000_000, "cardano", "ergo"), (R.SHORT_EXPLAINED, []))
        self.assertEqual(self.open, [])

    def test_the_run_gives_no_mark_and_no_last_measured_run(self):
        self.run_of(34_000_000)
        self.save()
        self.at(84_000_000, "cardano", "ergo")
        self.save("20261225T080000Z", read_to="2026-12-25T08:02:00Z")
        got = R.read_marks(self.dir, self.NOW, self.base(), self.assets)
        m = got["assets"][self.KEY]
        self.assertEqual((m["raw"], m["runs"], m["left_out"], m["in_flight"], m["last"]["file"]), (None, 2, 0, 1, "reserves-20261225T010000Z.json"))
        self.assertEqual((got["used"], got["unread"]), (["reserves-20261225T010000Z.json"], ["reserves-20261225T080000Z.json"]))
        self.run_of(34_000_000)
        self.assertIn("(1 left out, a payout in flight was not checked there)", R.mark_text(self.r))
        # the same run without the open transfer would have been a level
        self.run_of(84_000_000)
        self.save("20261225T080000Z", read_to="2026-12-25T08:02:00Z")
        self.assertEqual(R.read_marks(self.dir, self.NOW, self.base(), self.assets)["assets"][self.KEY]["raw"], 50_000_000)

    def test_a_payout_on_the_chain_of_the_coin_when_its_history_is_not_read(self):
        """Neither the payout nor the running costs are known. One more payout may cost 3.4 ADA."""
        d, lost = R.dust(self.assets[self.KEY]), {"not_covered": [("lock", self.LOCK, "HTTP 503")]}
        self.run_of(34_000_000)
        self.held()
        most = 48_500_000 + 37_400_000 + d
        for fall, want in ((most, []), (most + 1, ["BALANCE FELL"])):
            self.assertEqual(self.at(fall, "ergo", "cardano", **lost)[1], want)
            self.assertIn("48.500000 of the fall since the baseline is not checked; the payout history of cardano was not read, and transfer 50 to cardano (48.500000 due)", self.open[0])

    def test_against_the_mark_a_payout_in_flight_does_not_end_the_explanation(self):
        """The earlier runs had 30 ADA left that no cost explains, so the 50 of the payout are above the mark. The cause stays established."""
        self.run_of(34_000_000)
        self.held()
        self.assertEqual(self.at(84_000_000, "cardano", "ergo"), (R.SHORT_EXPLAINED, []))
        self.assertEqual((self.r["gap"], self.r["not_checked"]), (50_000_000, 50_000_000))
        d = R.dust(self.assets[self.KEY])
        self.assertEqual(self.at(84_000_000 + d + 1, "cardano", "ergo"), (R.SHORT, ["BALANCE FELL"]))

    def test_a_loss_of_before_is_not_explained_by_a_history_that_was_not_read(self):
        """The costs of the coin are not measured either. What the run before had as a fall is no payout in flight here too."""
        r = {"balance": -100, "D": 9, "dust": 10, "mark": None, "pending": [{"unread": "x", "leaves": 325}],
             "costs": {"allowed": 0, "error": "x", "chain_not_read": True, "allowed_if_paid": 8}}
        b = {"accepted": self.ACCEPTED, "decimals": 9, "balance": 0}
        own = {"allowed": 0, "error": "x", "chain_not_read": True, "limit": 1}      # the history of the coin's own chain is the one not read
        for costs in (r["costs"], own):
            for before, want in ((0, (0, False)), (-100, (100, True))):
                x = r | {"costs": costs, "last_measured": {"fall": 0, "fell": False}, "previous": {"raw": before, "decimals": 9, "read_to": "2026-12-25T00:00:00Z"}}
                R.split_fall(x, b)
                self.assertEqual((x["beyond"], R.fell(x) and not R.fall_not_checked(x)), want)

    def test_a_fee_hand_out_the_list_does_not_name_is_an_ordinary_cost(self):
        """Transfer 1 of RSN is paid on Cardano and its fees are handed out. The list says neither, and ERG paid for the hand-out."""
        e = self.event(1, status="processing", paymentTxId=None, spendTxId=None)
        s = self.snap(4_100_000, [self.ergo_handout()], [e], "ergo")
        s["events"] = [e]
        s["histories"]["cardano"] = {"spends": [self.pay(1)], "not_covered": [], "notes": [], "read": 2, "from": self.AT - 8 * 86400, "read_at": T0}
        s["triggers"] = self.table([], rows=[trigger_of(e, spent=spent("spend1", "pay1"))])
        assets = {k: ALL_ASSETS[k] for k in ("ergo:ERG", "ergo:RSN")}
        for c, v in assets["ergo:ERG"]["chains"].items():       # no wrapped ERG anywhere: the figures of the fixture have none
            if c != "ergo":
                s["chains"][c]["supply"][v["token"]] = 0
                for held in s["chains"][c]["tokens"].values():
                    held[v["token"]] = 0
        base = {"assets": {"ergo:ERG": {"balance": 0, "decimals": 9, "reason": "tie", "accepted": self.ACCEPTED}}, "reviewed_unpaid_events": {}, "history": []}
        for own, want in ((True, (4_100_000, [])), (False, (0, ["NON-RESERVE WALLET"]))):
            with mock.patch.object(R, "own_handouts", R.own_handouts if own else lambda *a: {}):
                c = R.compute(s, assets, ALL_BY_TOKEN, WALLETS, base)[0]["ergo:ERG"]["costs"]
            self.assertEqual((c["error"], (c["allowed"], [x["why"].split(":")[0] for x in c["refused"]])), (None, want))

    def test_a_refused_spend_still_alarms(self):
        self.assertEqual(self.judged(self.snap(30_000_000 - 50_000_000, [self.pay(1, to="stranger", tokens=0, ada=30_000_000)], [self.ada()]))[1], ["SPEND NOT ALLOWED FOR"])
        self.assertTrue(self.alarms[0].endswith("The balance is lower, and that is not checked"), self.alarms)

    def test_on_an_evm_chain_the_block_of_the_balances_decides(self):
        """A payout in a block above that of the balances is not in them yet, so the transfer is still owed in full."""
        e = self.event(50, dst="ethereum", status="processing", paymentTxId=None, spendTxId=None, toAddress="0x" + "12" * 20)
        rsn, lock = self.assets["ergo:RSN"], wallet_of("ethereum")
        token, unit = rsn["chains"]["ethereum"]["token"], 10 ** (rsn["chains"]["ethereum"]["decimals"] - rsn["S"])
        tx = {"txid": "0xpaid", "time": self.AT, "height": 100, "confirmed": True, "fee": 1, "failed": False, "sent_by_addr": True, "input": "0x" + "00" * 68 + e["eventId"],
              "inputs": [{"address": lock, "amount": 0, "tokens": []}],
              "outputs": [{"address": e["toAddress"], "amount": 0, "tokens": [{"token": token, "amount": 99_880 * unit}]}]}
        for block, owed in ((99, 100_000), (100, 120)):
            s = self.snap(0, [tx], [e], "ethereum")
            s["chains"]["ethereum"]["at"] = {"block": block}
            x, = [x for x in R.compute(s, self.assets, self.by_token, WALLETS, EMPTY)[0]["ergo:RSN"]["pending"] if x["id"] == 50]
            self.assertEqual((x["owed"], x.get("unread")), (owed * 10 ** (rsn["D"] - rsn["S"]), None))


class Poster(unittest.TestCase):
    def test_doubt_is_in_the_file(self):
        s = snap(custody=9_000_000, events=[event(1, "doge", "ergo", 5_000)])
        d = document(s, baseline(0))
        # the fall, and the part of it that may be the payout in flight: this fixture has no payout history of Ergo
        self.assertEqual((d["chains"]["doge"]["alarms_count"], d["chains"]["ergo"]["alarms_count"]), (2, 0))
        b = d["bridge"]
        self.assertEqual((b["alarms_count"], b["exit_code"], b["events_stable"]), (3, 2, True))  # these two, and no API list
        self.assertEqual((b["assets_with_pending"], b["pending_count"], b["assets_in_flight"]), (1, 1, 0))
        self.assertEqual((d["valid_until"], d["bridge"]["read_to"]), ("2026-12-25T18:02:00Z", T1))
        self.assertIn("must show every verdict and dollar value as not read", d["about"])
        self.assertIn("running_costs measures them from the payout transactions since the baseline", d["about"])

    def test_rise_and_notes_are_in_the_file(self):
        d = document(snap(custody=11_000_000), baseline(0))
        self.assertEqual(d["chains"]["doge"]["native_assets"][0]["unexplained_rise"]["raw"], 1_000_000)
        s = snap()
        s["events_stable"], s["events_changed"] = False, [3]
        self.assertIn("events kept changing", document(s)["notes"][0])

    def test_an_event_that_kept_changing_makes_its_asset_not_read(self):
        s = snap(events=[event(1, "doge", "ergo", 5_000, "COMPLETED", paymentTxId="p")])
        s["events_stable"], s["events_changed"] = False, [1]
        r, unknown, result = small(s)
        self.assertEqual(r["status"], R.NOT_READ)
        self.assertEqual(document(s)["bridge"]["events_stable"], False)

    def test_every_large_integer_has_a_text(self):
        def walk(x, path=""):
            if isinstance(x, dict):
                for k, v in x.items():
                    if type(v) is int and abs(v) > 2 ** 53 and not (k == "raw" and "text" in x):
                        bad.append(path + "/" + k)
                    walk(v, path + "/" + k)
            elif isinstance(x, list):
                for v in x:
                    walk(v, path)
        s, bad = snap(), []
        s["chains"]["ergo"]["supply"]["rsE"] = 10 ** 17
        s["chains"]["ergo"]["tokens"]["EC"]["rsE"] += 10 ** 17 - 10 ** 9
        d = document(s)
        walk(d)
        self.assertEqual(bad, [])
        self.assertEqual(d["chains"]["doge"]["native_assets"][0]["circulating"]["by_chain"]["ergo"]["supply"]["text"], "100,000,000,000.000000")

    def test_caveat_is_in_the_file(self):
        d = document(snap(), baseline(0, caveat="only if the wallet is the bridge's"))
        self.assertEqual(d["chains"]["doge"]["caveats"], [{"asset": "COIN", "text": "only if the wallet is the bridge's"}])


class Snapshot(unittest.TestCase):
    """snapshot() and run() with every source replaced by a list of answers."""

    def take(self, lists, spends=lambda chain, turn: []):
        """lists: the event list before the first read, then after each read of the chains."""
        assets, _ = R.load_assets(TOKENS)
        lists, self.turn, self.reads = list(lists), 0, 0
        rows = lists.pop(0)

        def read_chain(chain, *a):
            self.reads += chain == "ergo"
            return snap()["chains"][chain]

        def recheck(rows):
            self.turn += 1
            return (lists.pop(0) if len(lists) > 1 else lists[0]), {"read_from": T0, "read_to": T1}
        reader = lambda chain: types.SimpleNamespace(spends=lambda addr, since: spends(chain, self.turn))
        with mock.patch.multiple(R, read_chain=read_chain, get_reader=reader, read_rosen_assets=lambda: {}), \
                mock.patch.object(R.events_mod, "recheck", recheck):
            return R.snapshot(SMALL, assets, rows, lambda: R.seconds(T1), {})

    def test_quiet_list_is_read_once(self):
        s = self.take([[event(1, "doge", "ergo", 5_000)]] * 2)
        self.assertEqual((s["events_stable"], s["events_changed"], self.reads), (True, [], 1))

    def test_a_change_while_reading_means_reading_again(self):
        waiting, done = [event(1, "doge", "ergo", 5_000)], [event(1, "doge", "ergo", 5_000, "COMPLETED", paymentTxId="p")]
        s = self.take([waiting, done])
        self.assertEqual((s["events_stable"], s["event_reads"], self.reads, s["events"]), (True, 2, 2, done))
        s = self.take([[], waiting])  # a new event
        self.assertEqual((s["events_stable"], self.reads), (True, 2))

    def test_never_quiet(self):
        lists = [[event(1, "doge", "ergo", 5_000, triggerTxId="t", spendTxId=str(i))] for i in range(6)]
        s = self.take(lists)
        self.assertEqual((s["events_stable"], s["events_changed"], self.reads), (False, [1], 3))
        self.assertEqual(small(s)[0]["status"], R.NOT_READ)

    def test_a_payout_that_confirms_during_the_read_means_reading_again(self):
        e = [event(1, "ergo", "doge", 5_000, paymentTxId="0xAB")]
        paid = {"txid": "ab", "confirmed": True, "failed": False}
        s = self.take([e, e], lambda chain, turn: [paid] if chain == "doge" and turn else [])
        self.assertEqual((s["events_stable"], self.reads, s["payout_seen"]), (True, 2, {1: True}))

    def test_what_counts_as_a_payout_seen(self):
        e = event(1, "ergo", "doge", 5_000, paymentTxId="0xAB", spendTxId="cd")
        tx = lambda **kw: {"txid": "ab", "confirmed": True, "failed": False} | kw
        def unreadable(chain, turn):
            raise SourceError("HTTP 503")
        for spends, want in (([tx()], True), ([tx(txid="ff")], False), ([tx(confirmed=False)], False), ([tx(failed=True)], False),
                             ([], False), ([tx(txid="ff", input="0x" + "0" * 9 + e["eventId"])], True), (None, None)):
            s = self.take([[e]] * 2, unreadable if spends is None else lambda chain, turn: spends)
            self.assertIs(s["payout_seen"][1], want)
        for spends, want in (([tx(txid="cd")], True), ([tx()], False), ([tx(txid="cd", confirmed=False)], False),
                             ([tx(txid="cd", failed=True)], False), (None, None)):
            s = self.take([[e]] * 2, unreadable if spends is None else lambda chain, turn: spends)
            self.assertIs(s["fees_seen"][1], want)

    def test_the_payout_of_a_stopped_event_is_looked_up(self):
        e = event(1, "ergo", "doge", 5_000, {"status": "Seized", "reason": "x"}, paymentTxId="0xAB", spendTxId="cd")
        s = self.take([[e]] * 2, lambda chain, turn: [{"txid": "ab" if chain == "doge" else "cd", "confirmed": True, "failed": False}])
        self.assertEqual((s["payout_seen"], s["fees_seen"]), ({1: True}, {1: True}))
        s = self.take([[e | {"paymentTxId": None}]] * 2, lambda chain, turn: self.fail("nothing to look up"))
        self.assertEqual(s["payout_seen"], {})

    def test_a_suspect_is_read_a_second_time(self):
        assets, by_token = R.load_assets(TOKENS)
        shots = [snap(custody=9_000_000), snap()]
        tape = mock.MagicMock(replay=False)
        with mock.patch.object(R, "snapshot", side_effect=lambda *a: shots.pop(0)), mock.patch.object(R._http, "_sleep") as sleep, \
                mock.patch.object(R, "read_prices", lambda assets, tape: R.no_prices("test")), \
                mock.patch.multiple(R.events_mod, load_events=lambda: [], recheck=lambda rows: (rows, {})):
            _, result, _, _, reads = R.run(SMALL, assets, by_token, baseline(0), tape)
        self.assertEqual((result["doge:COIN"]["balance"], [x["read_again_for"] for x in reads]), (0, [["doge:COIN"], []]))
        sleep.assert_called_once_with(90)

    def test_every_page_of_the_api_list_is_kept(self):
        row = lambda i: {"chain": "ergo", "id": f"t{i}", "significantDecimals": 0, "lockedPerAddress": None, "bridged": "1"}
        rows = [row(i) for i in range(3)]
        def fetch(url, parse):
            o = int(url.split("offset=")[1].split("&")[0])
            return parse({"items": rows[o:o + 2], "total": 3})
        with mock.patch.object(R, "fetch", fetch):
            self.assertEqual(len(R.read_rosen_assets()), 3)


class Cli(unittest.TestCase):
    """main() with the chain reads replaced by a fixed snapshot; the real wallets and token map."""

    def go(self, args, custody=10_000_000, change=lambda s: None):
        assets, by_token = R.load_assets(TOKENS)
        s = snap(custody=custody, rosen={("doge", "doge"): {"locked": custody // 100, "bridged": 100_000, "sd": 6, "wallets": 1}})
        change(s)

        def fake_run(wallets, a, b, base, tape):
            return (s, *R.compute(s, assets, by_token, SMALL, base), s["events"], [])
        out = io.StringIO()
        with mock.patch.multiple(R, run=fake_run, STATE=self.dir, BASELINE=self.dir / "reserve-baseline.json", RUNS=self.dir / "runs",
                                 load_assets=lambda t: (assets, by_token), check_wallets=lambda w, a: None), \
                mock.patch.object(R.json, "loads", side_effect=self.loads), contextlib.redirect_stdout(out):
            code = R.main(args)
        return code, out.getvalue()

    def loads(self, text, *a, **kw):
        d = self.real_loads(text, *a, **kw)
        return {"wallets": SMALL} if isinstance(d, dict) and "wallets" in d else d

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir, self.real_loads = pathlib.Path(t.name), json.loads

    def test_normal_run_never_writes_the_baseline(self):
        code, _ = self.go([])
        self.assertEqual(code, 2)  # nothing on record yet
        self.assertFalse((self.dir / "reserve-baseline.json").exists())
        self.assertEqual(self.go(["--accept-baseline", "--reason", "first look"])[0], 0)
        before = (self.dir / "reserve-baseline.json").read_bytes()
        self.assertEqual(self.go([])[0], 0)
        code, out = self.go([], custody=9_000_000)
        self.assertEqual(code, 2)
        self.assertIn("BALANCE FELL doge:COIN", out)
        self.assertEqual((self.dir / "reserve-baseline.json").read_bytes(), before)

    def refused(self, *args, **kw):
        """Usage error: nothing runs."""
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.go(["--accept-baseline", *args], **kw)

    def test_accepting_needs_a_reason_and_leaves_a_trace(self):
        self.refused()
        self.assertEqual(self.go(["--accept-baseline", "--reason", "one"])[0], 0)
        before = (self.dir / "reserve-baseline.json").read_bytes()
        self.refused("--reason", "two", custody=9_000_000)  # a baseline exists: name the asset
        accept = ["--accept-baseline", "--reason", "two", "--asset", "doge:COIN"]
        code, out = self.go(accept, custody=9_000_000)
        self.assertEqual(code, 2)
        self.assertIn("BASELINE NOT CHANGED", out)
        self.assertEqual((self.dir / "reserve-baseline.json").read_bytes(), before)
        code, out = self.go(accept + ["--accept-shortfall"], custody=9_000_000)
        self.assertEqual(code, 2)
        self.assertIn("BALANCE FELL doge:COIN", out.split("Reserve tie-out")[0])  # judged against the old baseline first
        self.assertIn("FALL ACCEPTED AS BASELINE doge:COIN", out)
        b = json.loads((self.dir / "reserve-baseline.json").read_text())
        self.assertEqual([(h["from"], h["to"], h["reason"]) for h in b["history"]], [(None, 0, "one"), (0, -1_000_000, "two")])
        self.assertEqual(b["history"][1]["replaced"]["reason"], "one")
        self.assertEqual(json.loads((self.dir / "custody-by-chain.json").read_text())["bridge"]["exit_code"], 2)
        for p in self.dir.glob("reserves-*Z.json"):  # run files are named by the second: whether one is "earlier" is chance here
            p.unlink()
        code, out = self.go([], custody=9_000_000)
        self.assertEqual(code, 0)

    def test_a_first_shortfall_and_unstable_events_are_refused(self):
        first = ["--accept-baseline", "--reason", "one"]
        self.assertIn("BASELINE NOT CHANGED", self.go(first, custody=9_000_000)[1])
        def unstable(s): s["events_stable"], s["events_changed"] = False, []
        self.assertEqual(self.go(first, change=unstable)[0], 2)
        self.assertFalse((self.dir / "reserve-baseline.json").exists())

    def test_accepting_touches_only_the_named_asset(self):
        r, _, result = small(snap(custody=11_000_000))
        result["ergo:OTHER"] = r | {"asset": "ergo:OTHER"}
        base = baseline(0, evidence="file")
        base["assets"]["ergo:OTHER"] = {"balance": 5, "decimals": 8, "reason": "other", "accepted": T0}
        before = copy.deepcopy(base["assets"]["ergo:OTHER"])
        self.assertEqual(R.accept_baseline(self.dir / "b.json", result, base, ["doge:COIN"], "why", snap()), [])
        b = json.loads((self.dir / "b.json").read_text())
        self.assertEqual((b["assets"]["ergo:OTHER"], b["assets"]["doge:COIN"]["balance"]), (before, 1_000_000))
        self.assertEqual(b["history"][-1]["replaced"]["evidence"], "file")

    def test_a_failed_run_takes_the_old_verdict_off_the_poster(self):
        self.go(["--accept-baseline", "--reason", "one"])
        path = self.dir / "custody-by-chain.json"
        self.assertEqual(json.loads(path.read_text())["chains"]["doge"]["verdict"], "covered")
        for _ in range(2):  # the second failure still names the last good read
            code, out = self.fail_run(SourceError("HTTP 503"))
            self.assertEqual(code, 2)
            self.assertIn("ALARMS: 1", out)
            d = json.loads(path.read_text())
            self.assertEqual({d["bridge"]["verdict"]} | {c["verdict"] for c in d["chains"].values()}, {"not_read"})
            self.assertEqual((d["last_good_read_to"], d["bridge"]["exit_code"]), (T1, 2))
            self.assertIn("HTTP 503", d["error"])
            self.assertLessEqual(d["valid_until"], d["generated"])
        self.assertEqual([p.name for p in self.dir.glob("*.tmp")], [])

    def fail_run(self, error):
        out = io.StringIO()
        with mock.patch.multiple(R, STATE=self.dir, BASELINE=self.dir / "reserve-baseline.json", RUNS=self.dir / "runs",
                                 load_baseline=lambda p: copy.deepcopy(EMPTY)), \
                mock.patch.object(R.events_mod, "load_events", side_effect=error), contextlib.redirect_stdout(out):
            return R.main([]), out.getvalue()

    def test_a_corrupt_baseline_is_an_alarm_not_a_traceback(self):
        self.go([])
        for text in ("{bad", json.dumps({"assets": {"doge:COIN": {"balance": 0, "decimals": 8, "reason": "x"}}, "history": []})):
            (self.dir / "reserve-baseline.json").write_text(text)
            code, out = self.go([], custody=9_000_000)
            self.assertEqual(code, 2)
            self.assertIn("ALARMS: 1", out)
            self.assertEqual(json.loads((self.dir / "custody-by-chain.json").read_text())["bridge"]["verdict"], "not_read")

    def test_an_unreadable_earlier_run_alarms(self):
        self.go(["--accept-baseline", "--reason", "one"])
        (self.dir / "reserves-20200101T000000Z.json").write_text("{bad")
        for p in self.dir.glob("reserves-202[1-9]*.json"):
            p.unlink()
        code, out = self.go([])
        self.assertEqual(code, 2)
        self.assertIn("PREVIOUS RUN NOT READ", out)

    def test_state_file(self):
        self.go([])
        d = json.loads((self.dir / "custody-by-chain.json").read_text())
        self.assertEqual(set(d["chains"]), set(CHAINS))
        coin = d["chains"]["doge"]["native_assets"][0]
        self.assertEqual((coin["balance"]["raw"], coin["balance"]["decimals"], coin["status"]), (0, 8, "covered"))
        self.assertEqual((d["chains"]["doge"]["verdict"], d["chains"]["firo"]["verdict"], d["bridge"]["verdict"]),
                         ("covered", "not_read", "not_read"))
        self.assertEqual((d["bridge"]["chains_total"], d["bridge"]["assets_total"]), (9, 1))


class Rollup(unittest.TestCase):
    def test_worst_first(self):
        order = ["short", "unresolved", "not_read", "short_explained", "in_flight", "covered"]
        for i, v in enumerate(order):
            self.assertEqual(R.worst(reversed(order[i:])), v)
        self.assertEqual(R.worst([]), "not_read")
        with self.assertRaises(ValueError):
            R.worst(["covered", "fine"])

    def test_chain(self):
        c = R.rollup_chain({"A": R.COVERED, "B": R.IN_FLIGHT, "C": R.SHORT, "D": R.COVERED})
        self.assertEqual((c["verdict"], c["assets_total"], c["assets_covered"], c["assets_in_flight"], c["assets_short"]), ("short", 4, 2, 1, 1))
        self.assertEqual((c["assets_in_flight_names"], c["assets_short_names"]), (["B"], ["C"]))

    def test_nothing_read_is_never_covered(self):
        self.assertEqual(R.rollup_chain({})["verdict"], "not_read")
        self.assertEqual(R.rollup_chain({"A": R.NOT_READ})["verdict"], "not_read")
        self.assertEqual(R.rollup_chain({"A": R.COVERED}, read_error="HTTP 503")["verdict"], "not_read")

    def test_bridge(self):
        chains = {"a": R.rollup_chain({"A": R.COVERED}), "b": R.rollup_chain({"B": R.IN_FLIGHT, "C": R.COVERED})}
        b = R.rollup_bridge(chains, "t0", "t1")
        self.assertEqual((b["verdict"], b["chains_covered"], b["chains_in_flight"], b["assets_total"], b["assets_covered"], b["read_to"]),
                         ("in_flight", 1, 1, 3, 2, "t1"))


class Worked(unittest.TestCase):
    """Figures read from the chains on 2026-12-24 (fixture) against two worked examples of that day."""

    def test_ada(self):
        r = real()["cardano:ADA"]
        self.assertEqual({c: x["raw"] for c, x in r["circulating_by_chain"].items()},
                         {"ergo": 116813850614, "ethereum": 519621025, "binance": 4585960101, "bitcoin-runes": 162696800})
        self.assertEqual((r["custody"], r["circulating"], r["balance"], r["status"]), (116486691918, 122082128540, -5595436622, R.SHORT))

    def test_bitcoin(self):
        r = real()["bitcoin:BTC"]
        self.assertEqual((r["custody"], r["circulating"], r["pending_total"], r["balance"]), (194606709, 193711097, 1108220, -212608))
        self.assertEqual([x["id"] for x in r["pending"]], [6185])
        self.assertEqual([x["id"] for x in r["held_back"]], [5452, 5453, 5454, 5875])

    def test_doge_and_eth_scales(self):
        r = real()
        self.assertEqual((r["doge:DOGE"]["balance"], r["doge:DOGE"]["dust"], r["doge:DOGE"]["status"]), (-733140, 1000, R.SHORT))
        self.assertEqual((r["ethereum:ETH"]["D"], r["ethereum:ETH"]["dust"], r["ethereum:ETH"]["held_back_total"]), (18, 10 ** 10, 10 ** 13))

    def test_rsn_without_the_retired_wallet_is_946_million_over_issued(self):
        self.assertEqual(real()["ergo:RSN"]["balance"], 31796229)
        bad = real(wallets=[w | {"bridge_held": False} if w["role"] == "retired" else w for w in WALLETS])["ergo:RSN"]
        self.assertEqual(bad["balance"], 31796229 - 946600152177)

    def test_firo_event_closed_without_a_payout_is_shown(self):
        r = real()["firo:FIRO"]
        self.assertEqual(([x["id"] for x in r["held_back"]], r["held_back_total"], r["status"]), ([6162], 2800000000000, R.UNRESOLVED))
        self.assertEqual(r["if_owed"], -1602358309650)


def priced(**usd):
    """Prices as read_prices returns them, keyed HOME__NAME."""
    return {"read_at": R.seconds(T1), "error": None, "why": {}, "unmapped": [],
            "found": {k.replace("__", ":"): {"usd": Decimal(p), "time": R.seconds(T0), "id": "coingecko:x", "checked": True} for k, p in usd.items()}}


class Values(unittest.TestCase):
    def rows(self):
        """Three assets of one chain: 1 COIN short, 5 OTHER ahead, LOST with no price and short."""
        r = small(snap(custody=0, ergo_out=1_000_000, cardano_out=0))[0]
        other = small(snap(custody=500_000_000, ergo_out=0, cardano_out=0))[0] | {"asset": "doge:OTHER", "name": "OTHER"}
        lost = r | {"asset": "doge:LOST", "name": "LOST"}
        return [r, other, lost]

    def test_fields_of_a_priced_asset(self):
        s = snap(custody=9_000_000, events=[event(1, "doge", "ergo", 5_000)]) | {"prices": priced(doge__COIN="100")}
        d = document(s)
        a = d["chains"]["doge"]["native_assets"][0]
        self.assertEqual([a[k]["usd"] for k in ("custody_value", "owed_value", "balance_value", "shortfall_value")], ["9.00", "10.50", "-1.50", "1.50"])
        self.assertEqual((a["balance_value"]["text"], a["shortfall_value"]["text"]), ("-$1.50", "$1.50"))
        self.assertEqual(a["price"], {"usd": "100", "text": "$100", "price_time": T0, "read_at": T1, "source": R.PRICE_SOURCE, "id": "coingecko:x",
                                      "checked_against_history": True, "reason": None})
        for x in (d["bridge"], d["chains"]["doge"]):
            self.assertEqual([x[k]["usd"] for k in ("custody_value", "owed_value", "shortfall_value")], ["9.00", "10.50", "1.50"])
            self.assertEqual(x["value_basis"], f"at the price read at {T1} (oldest price from {T0})")
            self.assertEqual(x["oldest_price_time"], T0)
        self.assertIn(f"at the price read at {T1}", d["about"])
        self.assertIn("price on the day of each transfer", d["about"])
        self.assertIsNone(d["chains"]["ergo"]["custody_value"]["usd"])  # no asset lives there: nothing priced, not zero

    def test_totals_leave_out_and_name_and_do_not_net(self):
        t = R.total_values(self.rows(), priced(doge__COIN="3", doge__OTHER="7"))
        self.assertEqual([t[k]["usd"] for k in ("custody_value", "owed_value", "shortfall_value")], ["35.00", "3.00", "3.00"])
        for k in ("custody_value", "owed_value", "shortfall_value"):
            self.assertEqual((t[k]["assets_unpriced"], t[k]["assets_unpriced_names"]), (1, ["LOST"]))
        self.assertEqual((t["custody_value"]["assets_unpriced_nonzero_names"], t["owed_value"]["assets_unpriced_nonzero_names"]), ([], ["LOST"]))
        t = R.total_values(self.rows(), priced(doge__OTHER="7"))
        self.assertEqual((t["custody_value"]["usd"], t["shortfall_value"]["usd"], t["shortfall_value"]["text"]), ("35.00", None, "not priced"))
        t = R.total_values(self.rows()[1:2], priced(doge__OTHER="7"))
        self.assertEqual(t["shortfall_value"]["text"], "$0.00")  # priced, and nothing is short

    def test_an_asset_not_read_is_named_and_has_no_value(self):
        s = snap() | {"prices": priced(doge__COIN="100")}
        s["chains"]["ergo"] = {"error": "HTTP 503", "read_from": T0, "read_to": T1}
        d = document(s)
        self.assertEqual((d["bridge"]["custody_value"]["usd"], d["bridge"]["custody_value"]["assets_not_read_names"]), (None, ["doge:COIN"]))
        self.assertEqual(d["chains"]["doge"]["native_assets"][0]["custody_value"]["reason"], "the token amounts were not read")

    def test_a_total_that_was_not_read_is_neither_zero_nor_not_priced(self):
        rows = self.rows()  # COIN short, OTHER priced and covered, LOST
        lost = {"asset": "doge:LOST", "name": "LOST", "home": "doge", "status": R.NOT_READ}
        t = R.total_values([rows[1], lost], priced(doge__OTHER="7"))
        for k in ("shortfall_value", "unresolved_balance_if_owed_value"):
            self.assertEqual((t[k]["usd"], t[k]["text"], t[k]["complete"]), (None, "not read", False), k)
        self.assertEqual((t["custody_value"]["usd"], t["custody_value"]["complete"]), ("35.00", False))
        t = R.total_values([rows[1]], priced(doge__OTHER="7"))
        self.assertEqual((t["shortfall_value"]["text"], t["shortfall_value"]["complete"]), ("$0.00", True))
        t = R.total_values(rows, priced(doge__COIN="3", doge__OTHER="7"))  # LOST has no price: owes something, holds nothing
        self.assertEqual([t[k]["complete"] for k in ("custody_value", "owed_value", "shortfall_value")], [True, False, False])

    def test_tokens_in_a_bridge_held_retired_wallet_are_valued_beside_owed(self):
        s = snap() | {"prices": priced(doge__COIN="0.5")}  # CR holds 600 wrapped tokens on cardano
        d = document(s, baseline(0, caveat="only if the wallet is the bridge's"))
        for x in (d["bridge"], d["chains"]["doge"], d["chains"]["doge"]["native_assets"][0]):
            self.assertEqual((x["retired_wallet_owed_value"]["usd"], x["owed_value"]["usd"]), ("300.00", "0.05"))
        self.assertEqual(d["bridge"]["caveats"], [{"asset": "doge:COIN", "text": "only if the wallet is the bridge's"}])
        _, _, result = small(s)
        self.assertIn("not in owed or short: $300.00 of COIN held by the bridge's old Cardano wallet (pre-minted stock)",
                      R.value_lines(result, s["prices"]))
        not_held = [w | {"bridge_held": False} if w["address"] == "CR" else w for w in SMALL]
        self.assertEqual(small(s, not_held)[0]["retired_wrapped"], {})  # already in owed

    def test_fee_wallets_are_a_part_of_owed(self):
        d = document(snap() | {"prices": priced(doge__COIN="100")})  # EN holds 0.005
        self.assertEqual([x["fee_wallets_owed_value"]["usd"] for x in (d["bridge"], d["chains"]["doge"])], ["0.50", "0.50"])

    def test_the_largest_assets_and_the_oldest_price_are_named(self):
        rows = [small(snap(custody=n * 10 ** 8, ergo_out=0, cardano_out=0))[0] | {"asset": f"doge:{x}", "name": x} for n, x in enumerate("ABCDEFG")]
        prices = priced(**{f"doge__{x}": "1" for x in "ABCDEFG"})
        prices["found"]["doge:A"]["time"] -= 100  # nothing is held of it, so its price is in no figure
        prices["found"]["doge:D"]["time"] -= 60
        t = R.total_values(rows, prices)
        self.assertEqual([(x["asset"], x["custody_value"]["usd"], x["share_percent"]) for x in t["largest_priced"]],
                         [("G", "6.00", "28.6"), ("F", "5.00", "23.8"), ("E", "4.00", "19.0"), ("D", "3.00", "14.3"), ("C", "2.00", "9.5")])
        self.assertEqual({k: t["largest_priced"][0][k] for k in ("price", "price_time", "id")}, {"price": "$1", "price_time": T0, "id": "coingecko:x"})
        self.assertEqual((t["oldest_price_time"], t["oldest_price_asset"]), ("2026-12-24T17:59:00Z", "D"))
        self.assertEqual(R.prices_doc(rows, prices)["oldest_price_asset"], "doge:D")

    def test_unresolved_is_separate(self):
        d = document(snap(events=Unresolved.HELD) | {"prices": priced(doge__COIN="100")})
        for x in (d["bridge"], d["chains"]["doge"]):
            self.assertEqual((x["shortfall_value"]["usd"], x["unresolved_balance_if_owed_value"]["usd"]), ("0.00", "-0.50"))
        self.assertEqual(d["chains"]["doge"]["unresolved"][0]["balance_if_owed_value"]["text"], "-$0.50")
        _, _, result = small(snap(events=Unresolved.HELD))
        self.assertIn("not in the total below what is owed: doge:COIN, balance not priced if unpaid deposits are owed", R.value_lines(result, priced()))

    def test_a_shortfall_hidden_by_a_rise_is_valued_as_the_verdict_has_it(self):
        d = document(snap(custody=11_000_000) | {"prices": priced(doge__COIN="100")}, baseline(-2_000_000))
        a = d["chains"]["doge"]["native_assets"][0]
        self.assertEqual((a["status"], a["balance_value"]["usd"], a["shortfall_value"]["usd"]), (R.SHORT, "1.00", "2.00"))

    def test_rounding_is_half_up_once_and_exact(self):
        for x, usd, text in (("0.005", "0.01", "$0.01"), ("0.0049999999999999999999999999999999999", "0.00", "less than $0.01"),
                             ("-0.005", "-0.01", "-$0.01"), ("-0.001", "0.00", "less than $0.01 below zero"), ("0", "0.00", "$0.00"),
                             ("1234.565", "1234.57", "$1,234.57"), ("2.675", "2.68", "$2.68")):
            self.assertEqual(R.usd_doc(Decimal(x)), {"usd": usd, "text": text})
        self.assertEqual(R.usd_doc(R.worth(123456789012345678901234567890123, 18, Decimal("0.10000000000000001"))),
                         {"usd": "12345678901234.57", "text": "$12,345,678,901,234.57"})
        rows = [small(snap(custody=400_000, ergo_out=0, cardano_out=0))[0] | {"asset": f"doge:{n}", "name": n} for n in "ABC"]
        t = R.total_values(rows, priced(doge__A="1", doge__B="1", doge__C="1"))
        self.assertEqual(t["custody_value"]["usd"], "0.01")  # 3 x 0.004: the sum is rounded, not its parts

    def test_no_price_changes_no_verdict_alarm_or_exit_code(self):
        def decided(d):
            return (d["alarms"], d["bridge"]["exit_code"], d["bridge"]["verdict"], [c["verdict"] for c in d["chains"].values()])
        s = snap(custody=9_000_000)
        want = decided(document(s))
        for prices in (R.no_prices("HTTP 503"), priced(doge__COIN="100")):
            self.assertEqual(decided(document(s | {"prices": prices})), want)

    def test_a_failed_run_has_no_values(self):
        assets, _ = R.load_assets(TOKENS)
        d = R.failure_doc(assets, "HTTP 503", T1, None)
        for x in (d["bridge"], d["chains"]["doge"]):
            self.assertEqual((x["custody_value"]["usd"], x["shortfall_value"]["usd"], x["custody_value"]["assets_not_read"]), (None, None, 1))


class PriceRead(unittest.TestCase):
    TABLE = {"assets": {"doge:doge": {"name": "COIN", "source": "defillama", "id": "coingecko:dogecoin"}}, "no_price": {}}
    NOW = R.seconds(T1)

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)
        (self.dir / "reference").mkdir()
        self.assets, _ = R.load_assets(TOKENS)

    def read(self, coin=None, status=200, table=None, body=None):
        """A live read with the network replaced, then its replay with none."""
        (self.dir / R.PRICE_TABLE).write_text(json.dumps(table or self.TABLE))
        tape = R.Tape(self.dir / "run", False)
        self.sent = []

        def live(url, body_, headers, timeout):
            self.sent.append((url, headers["User-Agent"]))
            return status, (body or json.dumps({"coins": {"coingecko:dogecoin": coin} if coin else {}})).encode()
        tape.live = live
        tape.save("events.json.gz", [])
        tape.save("start.json.gz", {"t": self.NOW})
        with mock.patch.object(R, "ROOT", self.dir), mock.patch.object(R._http, "_sleep"), mock.patch.object(R.time, "time", lambda: self.NOW):
            with tape:
                got = R.read_prices(self.assets, tape)
            (self.dir / R.PRICE_TABLE).unlink()  # a replay must not need the table
            replay = R.Tape(self.dir / "run", True)
            with replay:
                again = R.read_prices(self.assets, replay)
        self.assertEqual((again["found"], again["why"], bool(again["error"])), (got["found"], got["why"], bool(got["error"])))
        return got

    def coin(self, **kw):
        return {"price": 0.1, "symbol": "DOGE", "timestamp": self.NOW - 60} | kw

    def test_one_request_with_a_plain_client_name(self):
        got = self.read(self.coin())
        self.assertEqual(self.sent, [("https://coins.llama.fi/prices/current/coingecko:dogecoin?searchWidth=6h", "rosen-reserve-monitor/0")])
        self.assertEqual(got["found"]["doge:COIN"], {"usd": Decimal("0.1"), "time": self.NOW - 60, "id": "coingecko:dogecoin", "checked": False})

    def history(self, *days, **more):
        """The price table with daily prices of the days up to today, newest first."""
        return self.TABLE | {"prices": {"doge:doge": {R.stamp(self.NOW - i * 86400)[:10]: p for i, p in enumerate(days) if p}}} | more

    def test_a_price_far_from_its_last_days_is_not_used(self):
        for price, usable in ((0.3, True), (0.30001, False), (0.034, True), (0.033, False), (0.1, True)):
            got = self.read(self.coin(price=price), table=self.history("0.1", "0.09", "0.11"))
            self.assertEqual("doge:COIN" in got["found"], usable, price)
            if usable:
                self.assertTrue(got["found"]["doge:COIN"]["checked"])
        got = self.read(self.coin(price=0.45), table=self.history("0.1", "0.09", "0.11"))
        self.assertEqual(got["why"]["doge:COIN"], "price suspect: 0.45 against a 7-day median of 0.1 (3 days held)")

    def test_too_few_days_of_history_is_said(self):
        old = [None] * 7 + ["0.1"] * 5  # held, but not in the last 7 days
        today = R.stamp(self.NOW)[:10]
        for table in (self.TABLE, self.history("0.1", "0.1"), self.history(*old),
                      self.history("0.1", "0.1", "0.1", suspect={"doge:doge": {today: {"price": "0.1", "median": "9"}}})):
            got = self.read(self.coin(price=0.9), table=table)
            self.assertIs(got["found"]["doge:COIN"]["checked"], False)
            _, _, result = small(snap())
            self.assertEqual(R.prices_doc(result.values(), got)["priced_without_history"], ["doge:COIN"])
            self.assertIn("priced, but with too few earlier prices to check against: doge:COIN", R.value_lines(result, got))
            self.assertIs(document(snap() | {"prices": got})["chains"]["doge"]["native_assets"][0]["price"]["checked_against_history"], False)

    def test_an_absurd_price_is_not_used_even_without_history(self):
        self.assertIn("doge:COIN", self.read(self.coin(price=10_000_000))["found"])
        for price in (10_000_001, 1e14):
            got = self.read(self.coin(price=price))
            self.assertEqual(got["found"], {})
            self.assertIn("above the limit of 10000000", got["why"]["doge:COIN"])

    def test_a_price_table_that_cannot_be_opened_shows_no_local_path(self):
        with mock.patch.object(R, "price_ids", side_effect=FileNotFoundError(2, "No such file or directory", str(self.dir / R.PRICE_TABLE))):
            self.assertEqual(self.read()["error"], f"FileNotFoundError: No such file or directory: {R.PRICE_TABLE}")
        with mock.patch.object(R, "fetch", side_effect=RuntimeError(f"bad {self.dir}/x")):
            self.assertEqual(self.read()["error"], "RuntimeError: bad x")

    def test_a_price_older_than_24_hours_is_not_used(self):
        self.assertIn("doge:COIN", self.read(self.coin(timestamp=self.NOW - 86400))["found"])
        got = self.read(self.coin(timestamp=self.NOW - 86401))
        self.assertEqual(got["found"], {})
        self.assertTrue(got["why"]["doge:COIN"].startswith("price stale"))

    def test_a_price_that_cannot_be_used_is_unpriced(self):
        for coin in (None, self.coin(price=0), self.coin(price=-1), self.coin(price="0.1"), self.coin(price=True), self.coin(decimals=6),
                     self.coin(timestamp=self.NOW + 7200), self.coin(price=1e30), {"price": 1}, {"timestamp": self.NOW}):
            got = self.read(coin)
            self.assertEqual((got["found"], list(got["why"]), got["error"]), ({}, ["doge:COIN"], None), coin)

    def test_a_failed_read_is_an_error_not_an_exception(self):
        for kw in ({"status": 503}, {"status": 404}, {"body": "<html>"}, {"body": "[]"}, {"body": '{"coins": []}'}):
            got = self.read(**kw)
            self.assertEqual((got["found"], bool(got["error"])), ({}, True), kw)

    def test_a_key_that_cannot_be_mapped_is_skipped_and_named(self):
        new = {"assets": self.TABLE["assets"] | {"ergo:abc": {"name": "ABC", "source": "defillama", "id": "ergo:abc"}}, "no_price": {}}
        got = self.read(self.coin(), table=new)
        self.assertEqual((list(got["found"]), got["unmapped"], got["error"]), (["doge:COIN"], ["ergo:abc"], None))
        self.assertNotIn("ergo:abc", self.sent[0][0])
        _, _, result = small(snap())
        self.assertEqual(R.prices_doc(result.values(), got)["unmapped_keys"], ["ergo:abc"])
        self.assertIn(f"skipped in {R.PRICE_TABLE}, no asset of the token map: ergo:abc", R.value_lines(result, got))
        ids, why, unmapped = R.price_ids({"assets": {"ergo:rsE": self.TABLE["assets"]["doge:doge"]}, "no_price": {}}, self.assets)
        self.assertEqual((ids, list(why), unmapped), ({}, ["doge:COIN"], ["ergo:rsE"]))  # a wrapped side is not the home asset

    def test_an_asset_listed_twice_or_a_bad_identifier_raises(self):
        with self.assertRaisesRegex(ValueError, "twice"):
            R.price_ids(self.TABLE | {"no_price": {"doge:doge": {"name": "COIN", "reason": "x"}}}, self.assets)
        with self.assertRaisesRegex(ValueError, "not one of DefiLlama"):
            R.price_ids({"assets": {"doge:doge": {"name": "COIN", "source": "defillama", "id": "a,b"}}, "no_price": {}}, self.assets)

    def test_the_committed_table_maps(self):
        assets, _ = R.load_assets(json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"])
        ids, why, unmapped = R.price_ids(json.loads((ROOT / R.PRICE_TABLE).read_text()), assets)
        self.assertEqual(unmapped, [])
        self.assertEqual((set(ids) | set(why), set(ids) & set(why)), (set(assets), set()))
        self.assertEqual((ids["cardano:ADA"], ids["firo:FIRO"]), ("coingecko:cardano", "coingecko:zcoin"))
        self.assertNotEqual(ids["ergo:RSN"].split(":")[1], next(iter(R.NOT_BRIDGED)).split(":")[1])


class Saved(unittest.TestCase):
    def test_replay_gives_the_recorded_replies_in_order_and_never_the_network(self):
        with tempfile.TemporaryDirectory() as d:
            t = R.Tape(d, False)
            replies = [b"1", b"2"]
            t.live = lambda *a: (200, replies.pop(0))
            for _ in range(2):
                t.exchange("https://x/y", None, {}, 1)
            t.save("events.json.gz", [])
            p = R.Tape(d, True)
            p.live = None
            self.assertEqual([p.exchange("https://x/y", None, {}, 1)[1] for _ in range(2)], [b"1", b"2"])
            with self.assertRaises(SourceError):
                p.exchange("https://x/y", None, {}, 1)


class SavedBinance(unittest.TestCase):
    """The Binance history has a secret in its URL: its result is saved, its replies are not."""

    def test_the_key_is_in_no_saved_file_and_the_replay_needs_none(self):
        row = {"txid": "0x1", "time": 50, "confirmed": True}

        def reader(addr, since):  # stands for binance.spends: one request with a key in the URL
            R._http._transport("https://bsc-mainnet.nodereal.io/v1/SECRETKEY", b"{}", {}, 1)
            if addr == "0xBAD":
                raise R.readers.NotAvailable("no key here")
            return R._evm.History([row], ["a note"], "not proven")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.binance, "spends", reader):
            t = R.Tape(d, False)
            t.live = lambda *a: (200, b"SECRETKEY")
            t.save("events.json.gz", [])
            t.save("start.json.gz", {"t": 1})

            def ask():
                got = R.get_reader("binance").spends("0xAB", 0)
                with self.assertRaisesRegex(R.readers.NotAvailable, "no key here"):
                    R.get_reader("binance").spends("0xBAD", 0)
                return list(got), got.notes, got.unproven
            with t:
                live = ask()
            self.assertEqual(live, ([row], ["a note"], "not proven"))
            self.assertIs(R.binance.spends, reader)
            files = sorted(pathlib.Path(d).iterdir())
            self.assertEqual(len(files), 4)
            self.assertFalse(any(b"SECRETKEY" in gzip.decompress(p.read_bytes()) or "SECRETKEY" in p.name for p in files))
            with mock.patch.object(R.binance, "spends", side_effect=AssertionError("asked in a replay")), R.Tape(d, True):
                self.assertEqual(ask(), live)
                with self.assertRaises(SourceError):
                    R.get_reader("binance").spends("0xAB", 0)  # asked once more than in the run


class Tries(CostCase):
    """A wallet history whose request gets no answer: how often it is asked for, what is said of it, and what a replay makes of it."""
    HOST = R.binance.HOST

    def history(self, chain, live, reader=None, wallets=None):
        """read_histories() of one chain in a run whose requests `live` answers, and in its replay -> (history, seconds slept, run folder)."""
        R._http.forget()
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        folder, slept, got = pathlib.Path(t.name), [], []
        wallets = wallets or [w for w in WALLETS if w["chain"] == chain and w["role"] == "lock"] + [w for w in WALLETS if w["chain"] == "ergo" and w["role"] == "lock"]
        for replay in (False, True):
            tape = R.Tape(folder, replay)
            if not replay:
                tape.save("events.json.gz", [])
                tape.save("start.json.gz", {"t": self.AT})
                tape.save_rule()
                before = None
            else:
                live = lambda *a: self.fail("asked in a replay")
                before = {p.name: p.read_bytes() for p in folder.iterdir()}
            tape.live, tape.sleep = live, R._http._sleep
            patch = {"spends": reader} if reader and not replay else {}
            with mock.patch.multiple(R.binance, **patch) if patch else contextlib.nullcontext(), mock.patch.object(R._http, "_pace", lambda host: None), \
                    mock.patch.object(R._http, "_sleep", slept.append), mock.patch.object(R.time, "time", lambda: self.AT), tape:
                got.append(R.read_histories({chain: 0}, wallets, self.assets, tape.now, tape)[chain])
            if replay:
                self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
        self.assertEqual(json.loads(json.dumps(got[0])), json.loads(json.dumps(got[1])))
        return got[0], slept, folder

    def doge(self, *answers):
        """Answers in turn for the first request of the Dogecoin history, the last for ever: an exception or (status, body)."""
        self.asked, left = [], list(answers)

        def live(url, body, headers, timeout):
            self.asked.append(url)
            x = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(x, Exception):
                raise x
            return x[0], json.dumps(x[1]).encode()
        return live
    DOGE = {"address": wallet_of("doge"), "txs": [], "n_tx": 0}

    def test_one_failed_request_is_asked_again_by_the_shared_code_only(self):
        for failure, why in ((TimeoutError("timed out"), "TimeoutError"), ((503, {}), "HTTP 503"), ((429, {}), "HTTP 429")):
            h, slept, _ = self.history("doge", self.doge(failure, (200, self.DOGE)))
            self.assertEqual((h["read"], h["not_covered"], len(self.asked), slept), (1, [], 2, [3]))
            self.assertEqual(h["tried"], [f"running costs: the history of doge wallet {wallet_of('doge')} was read after 1 failed try: api.blockcypher.com: {why} (once)"])
        h, _, _ = self.history("doge", self.doge((200, self.DOGE)))
        self.assertEqual((h["read"], h["tried"], len(self.asked)), (1, [], 1))

    def test_all_tries_failed_says_how_many_and_the_last_failure(self):
        h, slept, folder = self.history("doge", self.doge(OSError("first"), (503, {}), OSError("third"), TimeoutError("the last one")))
        self.assertEqual((h["read"], len(self.asked), slept, h["tried"]), (0, 4, [3, 8, 20], []))
        ((role, address, why),) = h["not_covered"]
        self.assertEqual(why, "SourceError: tried 4 times at api.blockcypher.com, last failure: api.blockcypher.com: TimeoutError: the last one")
        self.assertEqual(sum("failed" in json.loads(gzip.decompress(p.read_bytes())) for p in folder.iterdir() if "-" in p.name), 3)
        # a refusal is not asked again, as before
        h, slept, _ = self.history("doge", self.doge((403, {})))
        self.assertEqual((len(self.asked), slept), (1, []))
        self.assertIn("SourceError: tried once at api.blockcypher.com, last failure: api.blockcypher.com: HTTP 403", h["not_covered"][0][2])

    def test_two_sources_are_counted_each(self):
        h, _, _ = self.history("bitcoin", self.doge(OSError("down")))
        self.assertTrue(h["not_covered"][0][2].startswith("SourceError: tried 6 times at mempool.space, 4 times at blockstream.info, last failure: mempool.space: OSError: down"))
        # the second source answers: the history is read, and the tries at the first are named
        page = {"address": wallet_of("bitcoin"), "chain_stats": {"tx_count": 0}, "mempool_stats": {"tx_count": 0}}

        def live(url, *_):
            if "mempool.space" in url:
                raise OSError("down")
            return 200, json.dumps([] if "/txs" in url else page).encode()
        h, _, _ = self.history("bitcoin", live)
        self.assertEqual((h["read"], h["not_covered"]), (1, []))
        self.assertTrue(h["tried"][0].endswith("was read after 2 failed tries: mempool.space: OSError (2 times)"))

    def test_a_reply_that_is_refused_is_not_tried_into_acceptance(self):
        for bad in ({"address": "another", "txs": [], "n_tx": 0}, {"address": wallet_of("doge"), "txs": [], "n_tx": 5}, {"error": "limit"}, []):
            h, _, _ = self.history("doge", self.doge((200, bad), (200, bad), (200, self.DOGE)))
            self.assertEqual((h["read"], len(self.asked)), (0, 2))  # the shared code asks a refused reply once more, as before
            self.assertTrue(h["not_covered"][0][2].startswith("BadReply: api.blockcypher.com: "))

    def nodereal(self, *answers):
        """A Binance reader that makes one keyed call with the real code, and a list of what answers it."""
        self.asked, left = [], list(answers)

        def live(url, body, headers, timeout):
            self.asked.append(url)
            x = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(x, Exception):
                raise x
            return x[0], json.dumps(x[1]).encode()

        def reader(addr, since):
            R.binance._ask("SECRETKEY", "eth_blockNumber", [], collections.Counter())
            return R._evm.History([], ["a note"])
        return self.history("binance", live, reader)

    def test_the_binance_history_is_read_again_when_a_keyed_call_gets_no_answer(self):
        good = (200, {"id": 1, "result": "0x1"})
        for failure, why in ((TimeoutError("x"), "TimeoutError"), ((503, {}), "HTTP 503"), ((429, {"error": {"code": -32005}}), "HTTP 429, JSON-RPC error -32005")):
            h, slept, folder = self.nodereal(failure, good)
            self.assertEqual((h["read"], h["not_covered"], len(self.asked), slept), (1, [], 2, [R.HISTORY_PAUSE]))
            self.assertTrue(h["tried"][0].endswith(f"was read after 1 failed try: {self.HOST}: eth_blockNumber: {why} (once)"), h["tried"])
            self.assertFalse(any(b"SECRETKEY" in gzip.decompress(p.read_bytes()) or "SECRETKEY" in p.name for p in folder.iterdir()))
        h, slept, folder = self.nodereal(OSError("a"), OSError("b"), TimeoutError("c"), good)
        self.assertEqual((h["read"], len(self.asked), slept, h["tried"]), (0, 3, [20, 20], []))
        self.assertEqual(h["not_covered"][0][2], f"SourceError: tried 3 times, last failure: {self.HOST}: eth_blockNumber: TimeoutError")
        self.assertFalse(any(b"SECRETKEY" in gzip.decompress(p.read_bytes()) for p in folder.iterdir()))

    def test_an_answer_of_nodereal_that_is_refused_is_not_asked_for_again(self):
        good = (200, {"id": 1, "result": "0x1"})
        for bad, why in (((403, {}), "SourceError"), ((400, {}), "SourceError"), ((200, {"error": {"code": -32000}}), "BadReply"), ((200, {"id": 1, "result": None}), "BadReply"),
                         ((200, {"id": 2, "result": "0x1"}), "BadReply")):
            h, slept, _ = self.nodereal(bad, good)
            self.assertEqual((h["read"], len(self.asked), slept), (0, 1, []))
            self.assertTrue(h["not_covered"][0][2].startswith(why + ": bsc-mainnet"))

    def test_the_other_source_of_the_binance_reader_is_not_read_again_here(self):
        def live(*a):
            self.asked.append(a)
            raise OSError("down")
        self.asked = []
        h, slept, _ = self.history("binance", live, lambda addr, since: R.binance._rpc.code(addr))
        self.assertEqual((len(self.asked), slept), (4, [3, 8, 20]))
        self.assertEqual(h["not_covered"][0][2], "SourceError: tried 4 times at bsc-rpc.publicnode.com, last failure: bsc-rpc.publicnode.com: OSError: down")
        calls = []

        def once(*a):
            calls.append(a)
            if len(calls) == 1:
                raise OSError("down")
            return 200, json.dumps({"id": 1, "result": "0x"}).encode()

        def reader(addr, since):
            R.binance._rpc.code(addr)
            return R._evm.History([])
        h, _, _ = self.history("binance", once, reader)
        self.assertTrue(h["tried"][0].endswith("was read after 1 failed try: bsc-rpc.publicnode.com: OSError (once)"))

    def test_only_the_last_run_of_failures_of_a_request_counts(self):
        """The same request failed once, was answered, and was given up later."""
        calls = []

        def live(*a):
            calls.append(a)
            if len(calls) != 2:
                raise OSError("down")
            return 200, json.dumps({"id": 1, "result": "0x"}).encode()

        def reader(addr, since):
            for _ in range(2):
                R.binance._rpc.code(addr)
        h, _, _ = self.history("binance", live, reader)
        self.assertTrue(h["not_covered"][0][2].startswith("SourceError: tried 4 times at bsc-rpc.publicnode.com, last"), h)

    def test_the_tries_at_one_wallet_are_not_told_of_another(self):
        lock, cold = wallet_of("ergo"), wallet_of("ergo", "cold")
        for second_reads in (True, False):
            def live(url, *_):
                if lock in url or not second_reads:
                    raise OSError("down")
                return 200, json.dumps({"total": 1, "items": [{"id": "t", "timestamp": 1000, "inputs": []}]}).encode()
            wallets = [w for w in WALLETS if w["address"] in (lock, cold)]
            h, _, _ = self.history("ergo", live, wallets=wallets)
            self.assertEqual((h["read"], h["tried"]), (int(second_reads), []))
            self.assertEqual({why for _, _, why in h["not_covered"]}, {"SourceError: tried 4 times at api.ergoplatform.com, last failure: api.ergoplatform.com: OSError: down"})

    def test_the_tries_of_the_run_are_used_in_its_replay(self):
        with mock.patch.multiple(R, HISTORY_TRIES=2, HISTORY_PAUSE=7):
            h, slept, folder = self.nodereal(OSError("a"))
        self.assertEqual((h["read"], slept), (0, [7]))
        self.assertIn("tried 2 times", h["not_covered"][0][2])
        self.assertEqual((R.Tape(folder, True).tries, R.Tape(folder, True).pause), (2, 7))
        # a run from before the tries were kept: one read, and nothing said of tries
        (folder / "tries.json.gz").unlink()
        tape = R.Tape(folder, True)
        with tape:
            h = R.read_histories({"binance": 0}, WALLETS, self.assets, tape.now, tape)["binance"]
        self.assertEqual((h["not_covered"][0][2], h["tried"], tape.count[wallet_of("binance")]), (f"SourceError: {self.HOST}: eth_blockNumber: OSError", [], 1))

    def two_reads(self, live, reader, folder, replay=False):
        """The Binance history read twice in one run, as when the chains are read again -> (both, seconds slept)."""
        tape, slept = R.Tape(folder, replay), []
        if not replay:
            tape.save("events.json.gz", [])
            tape.save("start.json.gz", {"t": self.AT})
            tape.save_rule()
        tape.live = live
        with mock.patch.object(R.binance, "spends", reader), mock.patch.object(R._http, "_pace", lambda host: None), \
                mock.patch.object(R._http, "_sleep", slept.append), mock.patch.object(R.time, "time", lambda: self.AT), tape:
            return [R.read_histories({"binance": 0}, WALLETS, self.assets, tape.now, tape)["binance"] for _ in range(2)], slept

    def test_the_tries_at_nodereal_are_used_up_once_in_a_run(self):
        """Three wallets, read twice. The first uses up the tries, the others and the second read ask no more, but use what needs no call."""
        first, saved, last = (w["address"] for w in WALLETS if w["chain"] == "binance" and w["bridge_held"])
        down = f"{self.HOST}: eth_blockNumber: "
        for failure, why in ((TimeoutError("x"), "TimeoutError"), ((503, {}), "HTTP 503")):
            asked = []

            def live(url, *_):
                asked.append(url)
                if isinstance(failure, Exception):
                    raise failure
                return failure[0], json.dumps(failure[1]).encode()

            def reader(addr, since):
                if addr != saved:       # that one has a saved table that is still good
                    R.binance._ask("SECRETKEY", "eth_blockNumber", [], collections.Counter())
                return R._evm.History([])
            with self.subTest(why), tempfile.TemporaryDirectory() as d:
                got, slept = self.two_reads(live, reader, pathlib.Path(d))
                self.assertEqual((len(asked), slept), (3, [R.HISTORY_PAUSE] * 2))
                for h in got:
                    self.assertEqual((h["read"], h["tried"], [x[1:] for x in h["not_covered"]]),
                                     (1, [], [(a, f"SourceError: tried 3 times, last failure: {down}{why}") for a in (first, last)]))
                never = lambda *a: self.fail("asked in a replay")
                again, _ = self.two_reads(never, never, pathlib.Path(d), True)
                self.assertEqual(json.loads(json.dumps(again)), json.loads(json.dumps(got)))
        # a source that answers in time costs the others nothing
        asked, left = [], [OSError("a"), OSError("b")]

        def late(url, *_):
            asked.append(url)
            if left:
                raise left.pop()
            return 200, json.dumps({"id": 1, "result": "0x1"}).encode()
        with tempfile.TemporaryDirectory() as d:
            got, _ = self.two_reads(late, reader, pathlib.Path(d))
            self.assertEqual(([h["read"] for h in got], len(asked)), ([3, 3], 2 + 4))

    def test_a_run_saved_when_each_wallet_had_its_own_tries(self):
        asked = []

        def live(url, *_):
            asked.append(url)
            raise OSError(str(len(asked)))

        def reader(addr, since):
            R.binance._ask("SECRETKEY", "eth_blockNumber", [], collections.Counter())
        with tempfile.TemporaryDirectory() as d:
            real = R.Tape.__init__

            def as_then(tape, folder, replay):
                real(tape, folder, replay)
                tape.once = False
            with mock.patch.object(R.Tape, "__init__", as_then):
                got, _ = self.two_reads(live, reader, pathlib.Path(d))
            self.assertEqual(len(asked), 18)
            (pathlib.Path(d) / "tries.json.gz").write_bytes(gzip.compress(b'{"tries": 3, "pause": 20}'))      # what such a run holds
            tape = R.Tape(d, True)
            self.assertFalse(tape.once)
            with tape:
                again = [R.read_histories({"binance": 0}, WALLETS, self.assets, tape.now, tape)["binance"] for _ in range(2)]
            self.assertEqual({n for a, n in tape.count.items()}, {6})
            self.assertEqual(json.loads(json.dumps(again)), json.loads(json.dumps(got)))

    def test_the_coin_is_measured_and_the_note_says_why_it_took_longer(self):
        done = self.event(1)
        status, _ = self.look(3_400_000, [self.pay(1)], [done], tried=["running costs: the history was read after 1 failed try"])
        self.assertIsNone(self.r["costs"]["error"])
        _, notes = R.judge(self.result, [], self.base(), self.s, self.s["events"])
        self.assertIn("running costs: the history was read after 1 failed try", notes)


class Replay(unittest.TestCase):
    """main(["--replay", ...]) from the raw replies of the live run of 2026-12-24 18:26 UTC, trimmed:
    readers, tape, snapshot, figures, verdicts and exit code in one go."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)
        self.run_dir = self.dir / "run"
        self.run_dir.mkdir()
        for p in RUN.iterdir():
            # a run that reads an asset again finds the same answers again
            names = [p.name] if "-" not in p.name or "json.gz" not in p.name else [
                p.name] + [q for n in range(2, 9) if not (RUN / (q := p.name.replace("-1.json", f"-{n}.json"))).exists()]
            for name in dict.fromkeys(names):
                (self.run_dir / name).write_bytes(p.read_bytes())
        for name in ("wallets.json", "reserve-baseline.json"):
            (self.dir / name).write_bytes((RUN / name).read_bytes())
        self.rows = []
        self.keep_table()
        (self.dir / "reference").mkdir()
        (self.dir / R.TOKEN_MAP).write_bytes((ROOT / R.TOKEN_MAP).read_bytes())

    READ_TO = "2026-12-24T18:43:20Z"  # some minutes after the fixture's run

    def keep_table(self):
        """Give the run folder the part of the trigger table a run saves; the run of the fixture was made before there was one."""
        doc = R.table_doc(R.trigger_table(scanned_to=1000, reach=R.seconds(self.READ_TO)))
        doc |= {"asked": [t["event"] for t in self.rows], "rows": self.rows}
        (self.run_dir / "triggers.json.gz").write_bytes(gzip.compress(json.dumps(doc).encode()))

    def write_table(self, folder, **meta):
        """The trigger table on disk, as the scan saves it, with contracts nobody looks at here."""
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "contracts.json").write_text("{}")
        ergo_scan.save(ergo_scan.new_table() | {"triggers": {t["box"]: t for t in self.rows}, "meta": {
            "scanned_to": 1000, "scanned_to_time": R.seconds(self.READ_TO), "read_to": self.READ_TO,
            "contracts_sha256": hashlib.sha256(b"{}").hexdigest()} | meta}, folder)

    def replies(self):
        """The saved replies; the Binance histories are results of a reader and have no URL."""
        return [p for p in self.run_dir.glob("*-*.json.gz") if not p.name.startswith("spends-")]

    def alter(self, part, change):
        """Change the body of every saved reply whose URL contains `part`."""
        n = 0
        for p in self.replies():
            d = json.loads(gzip.decompress(p.read_bytes()))
            if part in d["url"]:
                body = json.loads(base64.b64decode(d["body"]))
                body = change(body) or body
                p.write_bytes(gzip.compress(json.dumps(d | {"body": base64.b64encode(json.dumps(body).encode()).decode()}).encode()))
                n += 1
        self.assertGreater(n, 0)

    def play(self):
        out, docs = io.StringIO(), []
        real_lines = R.report_lines

        def lines(result, *a):
            docs.append(result)
            return real_lines(result, *a)
        with mock.patch.multiple(R, ROOT=self.dir, STATE=self.dir / "state", BASELINE=self.dir / "reserve-baseline.json", report_lines=lines), \
                contextlib.redirect_stdout(out):
            code = R.main(["--replay", str(self.run_dir)])
        self.assertFalse((self.dir / "state").exists())  # a replay writes nothing
        return code, out.getvalue(), docs[0] if docs else None

    def test_the_run_as_it_was(self):
        code, out, result = self.play()
        self.assertEqual(code, 2)
        alarms = out.split("\nALARMS: ")[1].splitlines()
        self.assertEqual((alarms[0], [a[:32] for a in alarms[1:]]), ("3", [f"  !! STUCK ergo:ERG: event {i}," for i in (6164, 6165, 6166)]))
        by = {}
        for k, r in result.items():
            by.setdefault(r["status"], []).append(k)
        self.assertEqual({s: len(v) for s, v in by.items()}, {R.COVERED: 44, R.NOTHING: 7, R.SHORT: 2, R.SHORT_EXPLAINED: 3, R.UNRESOLVED: 1})
        self.assertEqual(sorted(by[R.SHORT]), ["bitcoin:BTC", "ergo:ERG"])  # cause "partly" established, and not at all
        self.assertEqual(sorted(by[R.SHORT_EXPLAINED]), ["cardano:ADA", "doge:DOGE", "handshake:HNS"])
        self.assertIn("cardano:ADA  [balanced, tx fees]", out)
        self.assertIn("firo:FIRO  [short if unpaid deposits are owed]", out)
        self.assertIn('\n57 assets: 44 balanced, 0 balanced with transfers in flight, 20 of these "balanced, tx fees"; 7 with nothing bridged, 2 short, '
                      '3 others "balanced, tx fees", 1 short if unpaid deposits are owed, 0 not read\n', out)
        last = [x for x in out.splitlines() if x.startswith(("SHORT", "BALANCED"))]
        self.assertEqual([x.split(", cause: ")[0] for x in last],
                         ["SHORT bitcoin:BTC: 0.00212608", "SHORT ergo:ERG: 92.292929623", "BALANCED, TX FEES cardano:ADA: 5,595.436622",
                          "BALANCED, TX FEES doge:DOGE: 0.00733140", "BALANCED, TX FEES handshake:HNS: 0.103287"])
        ada = " ".join(x.strip() for x in out[out.index("BALANCED, TX FEES cardano:ADA"):out.index("BALANCED, TX FEES doge:DOGE")].splitlines())
        reason = json.loads((RUN / "reserve-baseline.json").read_text())["assets"]["cardano:ADA"]["reason"]
        self.assertIn("two of them large and of unknown sender", reason)
        self.assertEqual(ada, f"BALANCED, TX FEES cardano:ADA: 5,595.436622, cause: {reason} (from reserve-baseline.json)")
        self.assertEqual(by[R.UNRESOLVED], ["firo:FIRO"])
        self.assertEqual({k: result[k]["balance"] for k in ("bitcoin:BTC", "cardano:ADA", "doge:DOGE", "ergo:ERG", "handshake:HNS", "firo:FIRO")},
                         {"bitcoin:BTC": -212608, "cardano:ADA": -5595436622, "doge:DOGE": -733140, "ergo:ERG": -92292929623,
                          "handshake:HNS": -103287, "firo:FIRO": 1197641690350})
        self.assertIn("UNRESOLVED firo:FIRO: short 16,023.58309650 if event 6162 is owed", out)
        self.assertEqual(sum(r["within_dust"] for r in result.values()), 20)  # 12, and 8 with nothing in custody

    def test_a_payout_that_is_not_in_a_block_in_the_replies_of_a_saved_run(self):
        """From the raw replies of the Handshake reader: the payout of a transfer in flight, sent and not in a block,
        which the API already counts. The event list names no transaction for it."""
        _, before, _ = self.play()
        self.assertNotIn("not yet in a block", before)
        e, = (e for e in json.loads(gzip.decompress((self.run_dir / "events.json.gz").read_bytes())) if e["toChain"] == "handshake")
        self.assertEqual((e["status"], e["paymentTxId"]), ("processing", None))
        paid = int(e["amount"]) - int(e["bridgeFee"]) - int(e["networkFee"]) + R.payouts.MINIMUM["handshake"]
        lock, txid, left = lock_wallet("handshake"), "12345678" + "d" * 56, paid + 4_300

        def less(d):
            for x in (x for a in d["items"] if a["chain"] == "handshake" for x in a["lockedPerAddress"] if x["address"] == lock):
                x["amount"] = int(x["amount"]) - left
        self.alter("/assets?", less)
        _, out, _ = self.play()
        line = "DIFFERS FROM ROSEN API handshake:HNS: ours less theirs, custody 30,950.650104, circulating 0.000000; not the difference on record"
        self.assertIn(line, out)
        spent = {}

        def coins(d):
            c = max((c for c in d if c["height"] >= 0), key=lambda c: c["value"])
            spent.update(c)
            return [x for x in d if x is not c] + [c | {"hash": txid, "index": 1, "height": -1, "value": c["value"] - left}]
        self.alter("/coin/address/", coins)
        self.alter("/tx/address/", lambda d: d + [{
            "hash": txid, "fee": 4_300, "height": -1, "time": 0, "inputs": [{"prevout": {"hash": spent["hash"], "index": spent["index"]}, "coin": spent}],
            "outputs": [{"address": e["toAddress"], "value": paid}, {"address": lock, "value": spent["value"] - left}]}])
        _, out, result = self.play()
        self.assertNotIn("DIFFERS FROM ROSEN API", out)
        self.assertIn("\nnote: handshake:HNS: custody is 30,950.650104 above the Rosen API's figure; that is what 1 spend of the bridge wallets "
                      "took out that was not yet in a block when the history was read (txid 12345678..), so no alarm\n", out)
        self.assertEqual((result["handshake:HNS"]["status"], result["handshake:HNS"]["balance"]), (R.SHORT_EXPLAINED, -103287))
        alarms = lambda t: t.split("\nALARMS: ")[1]
        self.assertEqual(alarms(out), alarms(before))

    def test_a_payout_the_list_does_not_name_yet_in_the_replies_of_a_saved_run(self):
        """From the raw replies: the transfer in flight to Handshake is paid during the run, and an older one that is paid had the same recipient and amount.
        The run is from long ago by the clock of this machine: what counts is when it was read."""
        _, before, _ = self.play()
        saved = json.loads(gzip.decompress((self.run_dir / "events.json.gz").read_bytes()))
        e, = (e for e in saved if e["toChain"] == "handshake")
        read = json.loads(gzip.decompress(next(p for p in self.replies() if "coins.llama.fi" in json.loads(gzip.decompress(p.read_bytes()))["url"]).read_bytes()))["t"]
        when, left = int(read) - 120, int(e["amount"]) - int(e["bridgeFee"]) - int(e["networkFee"]) + R.payouts.MINIMUM["handshake"] + 4_300
        self.assertGreater(when, R.seconds("2026-12-24T18:25:41Z"))     # the baseline: its cost counts
        lock, txid, spent = lock_wallet("handshake"), "12345678" + "d" * 56, {}

        def older(d):
            for x in (x for x in (d["items"] if isinstance(d, dict) else d) if x["id"] == 6182):
                x.update({k: e[k] for k in ("toChain", "toAddress", "amount", "bridgeFee", "networkFee", "lockToken", "fromChain")} | {"paymentTxId": "ab" * 32})
            return d

        def coins(d):
            c = max((c for c in d if c["height"] >= 0), key=lambda c: c["value"])
            spent.update(c)
            return [x for x in d if x is not c] + [c | {"hash": txid, "index": 1, "value": c["value"] - left}]
        (self.run_dir / "events.json.gz").write_bytes(gzip.compress(json.dumps(older(saved)).encode()))
        self.alter("/events?", older)
        self.alter("/coin/address/", coins)
        self.alter("/tx/address/", lambda d: d + [{
            "hash": txid, "fee": 4_300, "height": spent["height"], "time": when, "mtime": when, "inputs": [{"prevout": {"hash": spent["hash"], "index": spent["index"]}, "coin": spent}],
            "outputs": [{"address": e["toAddress"], "value": left - 4_300}, {"address": lock, "value": spent["value"] - left}]}])
        self.rows = [trigger_of(e)]
        self.keep_table()
        of_hns = lambda t: [a[5:50] for a in t.split("\nALARMS: ")[1].splitlines() if "handshake:HNS" in a and "ROSEN API" not in a]
        for _ in range(2):
            _, out, result = self.play()
            r = result["handshake:HNS"]
            self.assertEqual((of_hns(out), r["status"], r["costs"]["payouts"], r["costs"]["allowed"]), ([], R.SHORT_EXPLAINED, 1, 5_300), of_hns(out))
            self.assertEqual([x["own_payout"] for x in r["pending"]], [txid])
        with mock.patch.object(R.payouts, "HOLD_H", 100 / 3600):
            _, out, result = self.play()
        self.assertEqual([a.split(" handshake")[0] for a in of_hns(out)], ["BALANCE FELL", R.OPEN_PAYOUT])

    def test_the_run_before_reaches_the_figures_live_and_in_a_replay(self):
        """Only what fell since that run may be a payout in flight, so the figures need its balances, not only the alarms."""
        (self.dir / "earlier").mkdir()
        doc = {"read_window": [T0, "2026-12-24T10:02:00Z"], "assets": {"ergo:ERG": {"balance": {"raw": 5, "decimals": 9}}}}
        (self.dir / "earlier/reserves-20261224T100000Z.json").write_text(json.dumps(doc))
        real, want = R.previous_balances, {"raw": 5, "decimals": 9, "read_to": "2026-12-24T10:02:00Z", "file": "reserves-20261224T100000Z.json"}
        with mock.patch.object(R, "previous_balances", lambda folder, name: real(self.dir / "earlier", name)):
            self.assertEqual(self.play()[2]["ergo:ERG"]["previous"], want)
            seen, compute = [], R.compute
            with mock.patch.object(R, "compute", lambda snap, *a: seen.append(snap["previous"]) or compute(snap, *a)):
                self.live()
            self.assertEqual({json.dumps(x) for x in seen}, {json.dumps({"ergo:ERG": want})})

    def test_the_run_with_the_switch_on(self):
        """With NO_CUSTODY_IS_SHORT on, the eight assets one raw unit short with nothing in custody are short."""
        with mock.patch.object(R, "NO_CUSTODY_IS_SHORT", True):
            code, out, result = self.play()
        self.assertEqual(code, 2)
        by = collections.Counter(r["status"] for r in result.values())
        self.assertEqual(dict(by), {R.COVERED: 36, R.NOTHING: 7, R.SHORT: 2, R.SHORT_EXPLAINED: 11, R.UNRESOLVED: 1})
        self.assertEqual(sum(r["within_dust"] for r in result.values()), 12)
        self.assertIn("8 such assets have no price and are not in it", out)

    def test_the_saved_price_reply_gives_dollars(self):
        """The price reply of the fixture holds round test prices, not prices anybody quoted."""
        code, out, _ = self.play()
        self.assertEqual(code, 2)
        for line in ("= -$746.43", "= -$170.09", "= -$23.07", "value firo           in custody $", "balance -$8,011.79 if unpaid deposits are owed",
                     "price        not priced: price stale", "51 of 57 assets are in no dollar total: 0 not read, 51 unpriced;", "total below what is owed: $939.59, only assets below it by more than dust, no surplus set against it"):
            self.assertIn(line, out)
        self.assertNotIn("such assets have no price", out)  # the five assets below what is owed are all priced
        self.assertRegex(out, r'\nvalue cardano        in custody .*, below what is owed: \$746\.43, of which "balanced, tx fees" \$746\.43(;.*)?\n')
        for line in ('of which "balanced, tx fees" (more than dust): $746.43', "of which short: $193.16",
                     "not in the total below what is owed: firo:FIRO, balance -$8,011.79 if unpaid deposits are owed",
                     "    price        $0.5, the source's price of 2026-12-24T18:27:33Z, coingecko:zcoin",
                     "dollar values at the price read at 2026-12-24T18:28:33Z (oldest price from 2026-12-24T18:27:33Z)",
                     "of which in the fee wallets (ownership inferred): $3,876.27",
                     "not in owed or short: RSN (not priced) held by the bridge's old Cardano wallet (pre-minted stock)",
                     "largest in custody: ergo:ERG $677,629.08 (67.5%), bitcoin:BTC $155,685.37 (15.5%), firo:FIRO $131,225.66 (13.1%), "
                     "handshake:HNS $24,391.24 (2.4%), cardano:ADA $15,539.32 (1.5%); amounts times a quoted price, not what a sale would bring",
                     "priced, but with too few earlier prices to check against: handshake:HNS"):
            self.assertIn(line, out.splitlines())

    def remove(self, part):
        """Take the saved replies of one source away."""
        gone = [p for p in self.replies() if part in json.loads(gzip.decompress(p.read_bytes()))["url"]]
        self.assertTrue(gone)
        for p in gone:
            p.unlink()

    def test_a_chain_that_was_not_read_is_named_in_the_dollar_lines(self):
        self.remove("explorer.firo.org")
        code, out, _ = self.play()
        self.assertEqual(code, 2)
        for line in ("value firo           in custody not read, owed not read, short not read; left out, not read: FIRO",
                     "total value in custody: $873,394.52; 1 asset not read and not in it: firo:FIRO",
                     "total owed: $874,334.11; 1 asset not read and not in it: firo:FIRO"):
            self.assertIn(line, out.splitlines())
        self.assertRegex(out, r"total below what is owed: \$939.59, .*; 1 asset not read and not in it: firo:FIRO\n")
        self.assertIn("52 of 57 assets are in no dollar total: 1 not read, 51 unpriced;", out)

    def live(self, table=True, state=None, triggers=True):
        """main([]) as a live run in a repo of its own, the network replaced by the saved replies -> (code, output, the two files)."""
        for p in (self.dir / "state", self.dir / R.PRICE_TABLE):
            shutil.rmtree(p) if p.is_dir() else p.unlink(missing_ok=True)
        for name, content in (state or {}).items():
            (self.dir / "state").mkdir(exist_ok=True)
            (self.dir / "state" / name).write_text(content)
        if triggers:
            self.write_table(self.dir / "state/ergo-scan")
        if table:
            asked = json.loads(gzip.decompress((self.run_dir / "prices.json.gz").read_bytes()))
            assets, _ = R.load_assets(json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"])
            key = lambda k: f"{assets[k]['home']}:{assets[k]['chains'][assets[k]['home']]['token']}"
            (self.dir / R.PRICE_TABLE).write_text(json.dumps({
                "assets": {key(k): {"name": k, "source": "defillama", "id": i} for k, i in asked["ids"].items()}, "no_price": {},
                "prices": {key(k): {f"2026-12-{d}": m["median"] for d in range(18, 25)} for k, m in asked["medians"].items()}}))
        player, out = R.Tape(self.run_dir, True), io.StringIO()
        with mock.patch.multiple(R, ROOT=self.dir, STATE=self.dir / "state", BASELINE=self.dir / "reserve-baseline.json", RUNS=self.dir / ".cache/ws3/runs"), \
                mock.patch.multiple(R._http, _transport=player.exchange, _sleep=lambda s: None, _pace=lambda host: None), \
                mock.patch.object(R.binance, "spends", player.spends), \
                mock.patch.object(ergo_scan, "LOCK_FILE", self.dir / "table.lock"), \
                mock.patch.object(R.events_mod, "load_events", lambda: json.loads(player.load("events.json.gz"))), \
                mock.patch.object(R.time, "time", player.now), contextlib.redirect_stdout(out):
            code = R.main([])
        (run_file,) = (p for p in (self.dir / "state").glob("reserves-*.json") if p.name not in (state or {}))
        return code, out.getvalue(), ((self.dir / "state/custody-by-chain.json").read_text(), run_file.read_text())

    def cardano_payout(self, fall):
        """Put one ordinary payout, 3 ADA beside a token and 0.4 fee, after the baseline into the saved replies, and take `fall` out of the
        Cardano lock wallet."""
        baseline_time = R.seconds("2026-12-24T18:25:41Z")
        lock, user, paid = ada_wallet("lock"), "addr1user", "ab" * 32
        rsn = next(t for t in json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"] if t["ergo"]["name"] == "RSN")
        policy, name = rsn["cardano"]["tokenId"].split(".")
        token = {"id": rsn["ergo"]["tokenId"], "chain": "ergo", "significantDecimal": 3}
        side = lambda to, value, assets=(): {"payment_addr": {"bech32": to}, "value": str(value), "asset_list": list(assets)}
        tx = {"tx_hash": paid, "tx_timestamp": baseline_time + 20, "block_height": 1, "fee": "400000", "inputs": [side(lock, 50_000_000)],
              "outputs": [side(user, 3_000_000, [{"policy_id": policy, "asset_name": name, "quantity": "880"}]), side(lock, 46_600_000)]}
        done = {"id": 6189, "eventId": ergo_scan.event_id("s"), "fromChain": "ergo", "toChain": "cardano", "toAddress": user, "amount": "1000", "networkFee": "20",
                "bridgeFee": "100", "sourceTxId": "s", "paymentTxId": paid, "spendTxId": "ef" * 32, "triggerTxId": "t", "timestamp": baseline_time + 1,
                "status": "COMPLETED", "lockToken": token, "originalToken": token}

        self.rows = [trigger_of(done, spent=spent("ef" * 32, paid))]
        self.keep_table()

        def less(d):
            if d[0]["address"] == lock:
                d[0]["balance"] = str(int(d[0]["balance"]) - fall)
                big = max(d[0]["utxo_set"], key=lambda u: int(u["value"]))
                big["value"] = str(int(big["value"]) - fall)
        self.alter("/address_info", less)

        def api_less(d):  # the bridge's own list shows the same balance
            for x in (x for a in d["items"] if a["id"] == "ada" for x in a["lockedPerAddress"] if x["address"] == lock):
                x["amount"] = str(int(x["amount"]) - fall)
        self.alter("/assets?", api_less)
        self.alter("/address_txs", lambda d: [{"tx_hash": paid, "block_time": tx["tx_timestamp"], "block_height": 1}] + d)
        # the batch of transactions asked for has one more, so its reply has another name
        old = [p for p in self.replies() if json.loads(gzip.decompress(p.read_bytes())).get("url", "").endswith("/tx_info")]
        rows = {}
        for p in old:
            rows |= {t["tx_hash"]: t for t in json.loads(base64.b64decode(json.loads(gzip.decompress(p.read_bytes()))["body"]))}
        self.tx_info = rows | {paid: tx}
        self.alter("/events?", lambda d: d | {"items": d["items"] + [done], "total": str(len(d["items"]) + 1)})
        p = self.run_dir / "events.json.gz"
        p.write_bytes(gzip.compress(json.dumps(json.loads(gzip.decompress(p.read_bytes())) + [done]).encode()))

    def test_a_cardano_payout_after_the_baseline_and_the_replay_of_that_run(self):
        """From the raw replies: an ordinary payout does not alarm, and a replay says the same and writes nothing."""
        real_exchange = R.Tape.exchange

        def exchange(tape, url, body, headers, timeout):
            if tape.replay and tape.folder == self.run_dir and url.endswith("/tx_info"):
                asked = json.loads(body)["_tx_hashes"]
                return 200, json.dumps([self.tx_info[h] for h in asked if h in self.tx_info]).encode()
            return real_exchange(tape, url, body, headers, timeout)
        self.cardano_payout(3_400_000)
        with mock.patch.object(R.Tape, "exchange", exchange):
            code, out, files = self.live()
        alarms = out.split("\nALARMS: ")[1]
        self.assertEqual((code, alarms.splitlines()[0], alarms.count("STUCK ergo:ERG"), "BALANCE FELL" in out), (2, "3", 3, False))
        self.assertIn("cardano:ADA  [balanced, tx fees]", out)
        self.assertIn("since then   fall 3.400000; running cost measured 3.400000: 1 payout 3.400000", out)
        ada = next(a for a in json.loads(files[0])["chains"]["cardano"]["native_assets"] if a["asset"] == "ADA")
        self.assertEqual((ada["running_costs"]["used"]["text"], ada["running_costs"]["payouts"]), ("3.400000", 1))
        (self.run_dir,) = (self.dir / ".cache/ws3/runs").iterdir()
        shutil.rmtree(self.dir / "state")
        before = {p.name: p.read_bytes() for p in self.run_dir.iterdir()}
        again_code, again, _ = self.play()  # play() checks that no state file is written
        self.assertEqual({p.name: p.read_bytes() for p in self.run_dir.iterdir()}, before)
        same = lambda t: [x for x in t.split("\nwritten: ")[0].splitlines() if not x.startswith(("Reserve tie-out, ", "event list rechecked ")) and x]
        self.assertEqual((again_code, same(again)), (code, same(out)))

    def test_a_run_with_failed_tries_and_its_replay(self):
        """A whole run: the first requests for the Cardano history, or the NodeReal calls for the Binance one, get no answer."""
        real_exchange, real_spends, source = R.Tape.exchange, R.Tape.spends, self.run_dir
        same = lambda t: [x for x in t.split("\nwritten: ")[0].splitlines() if not x.startswith(("Reserve tie-out, ", "event list rechecked ")) and x]
        no_answer = SourceError(f"{R.binance.HOST}: eth_blockNumber: TimeoutError")
        for part, failures, measured, want in (
                ("/address_txs", 1, True, "note: running costs: the history of cardano wallet "), ("/address_txs", 99, False, "tried 4 times at api.koios.rest, last failure: api.koios.rest: TimeoutError: timed out"),
                ("binance", 2, True, "was read after 2 failed tries: bsc-mainnet.nodereal.io: eth_blockNumber: TimeoutError (2 times)"),
                ("binance", 99, False, "tried 3 times, last failure: bsc-mainnet.nodereal.io: eth_blockNumber: TimeoutError")):
            with self.subTest((part, failures)):
                self.run_dir, left = source, [failures]
                shutil.rmtree(self.dir / ".cache", ignore_errors=True)
                shutil.rmtree(self.dir / "state", ignore_errors=True)

                def fails(tape, here):
                    if here and tape.replay and tape.folder == source and left[0]:
                        left[0] -= 1
                        return True

                def exchange(tape, url, body, headers, timeout):
                    if fails(tape, part in url):
                        raise TimeoutError("timed out")
                    return real_exchange(tape, url, body, headers, timeout)

                def spends(tape, addr, since):
                    if fails(tape, part == "binance"):
                        raise no_answer
                    if tape.replay and tape.folder == source:
                        return R._evm.History([])
                    return real_spends(tape, addr, since)
                key = "cardano:ADA" if part == "/address_txs" else "binance:BNB"
                base = json.loads((RUN / "reserve-baseline.json").read_text())
                if key not in base["assets"]:
                    self.fail(f"no baseline for {key}")
                with mock.patch.object(R.Tape, "exchange", exchange), mock.patch.object(R.Tape, "spends", spends):
                    code, out, _ = self.live()
                    (self.run_dir,) = (self.dir / ".cache/ws3/runs").iterdir()
                    shutil.rmtree(self.dir / "state")
                    before = {p.name: p.read_bytes() for p in self.run_dir.iterdir()}
                    again_code, again, _ = self.play()
                self.assertIn(want, out)
                self.assertEqual(any(x.startswith("  !! RUNNING COSTS NOT MEASURED") and key in x and want in x for x in out.splitlines()), not measured, out[-3000:])
                self.assertEqual((again_code, same(again)), (code, same(out)))
                self.assertEqual({p.name: p.read_bytes() for p in self.run_dir.iterdir()}, before)

    def test_the_report_and_the_files_name_the_source_that_answered(self):
        """Bitcoin's first source gets no reply in time; the second one has the same replies. The saved run has no history of the wallet, so the first one
        is asked for it once more."""
        real_exchange, source = R.Tape.exchange, self.run_dir
        same = lambda t: [x for x in t.split("\nwritten: ")[0].splitlines() if not x.startswith(("Reserve tie-out, ", "event list rechecked ")) and x]

        def exchange(tape, url, body, headers, timeout):
            if tape.replay and tape.folder == source:
                if "mempool.space" in url:
                    raise TimeoutError("timed out")
                url = url.replace("blockstream.info", "mempool.space")
            return real_exchange(tape, url, body, headers, timeout)
        with mock.patch.object(R.Tape, "exchange", exchange):
            code, out, files = self.live()
            (self.run_dir,) = (self.dir / ".cache/ws3/runs").iterdir()
            shutil.rmtree(self.dir / "state")
            again_code, again, _ = self.play()
        self.assertEqual((again_code, same(again)), (code, same(out)))
        (line,) = (x for x in out.splitlines() if x.startswith("chain sources: "))
        self.assertIn("chain sources: bitcoin from blockstream.info (mempool.space not asked again: 3 tries too slow)", line)
        self.assertIn("; firo from explorer.firo.org; handshake from hsd.ergexplorer.com", line)
        doc = json.loads(files[0])
        named = doc["sources"]["chains"]
        self.assertTrue(named["bitcoin"].startswith("blockstream.info (mempool.space not asked again: 3 tries too slow)"), named)
        self.assertEqual((set(named), named["cardano"]), (set(R.CHAIN_SOURCE), R.CHAIN_SOURCE["cardano"]))
        chain = doc["chains"]["bitcoin"]
        said = {chain["wallets"]["lock"][0]["native_coin"]["source"], chain["native_assets"][0]["custody"]["ours"]["source"]}
        self.assertEqual(said, {f"chain read, {named['bitcoin']}"})

    def test_a_chain_that_was_not_read_has_no_source(self):
        """Bitcoin's first source gives one good reply and then no other, the second one none."""
        real_exchange, source, good = R.Tape.exchange, self.run_dir, []

        def exchange(tape, url, body, headers, timeout):
            if tape.replay and tape.folder == source and ("mempool.space" in url or "blockstream.info" in url):
                if good or "mempool.space" not in url:
                    return 503, b""
                good.append(url)
            return real_exchange(tape, url, body, headers, timeout)
        with mock.patch.object(R.Tape, "exchange", exchange):
            _, out, files = self.live()
        self.assertEqual(len(good), 1)
        (line,) = (x for x in out.splitlines() if x.startswith("chain sources: "))
        self.assertTrue(line.startswith("chain sources: bitcoin not read (mempool.space set aside: "), line)
        self.assertNotIn("bitcoin from", line)
        doc = json.loads(files[0])
        self.assertIn("HTTP 503", doc["chains"]["bitcoin"]["read_error"])
        self.assertTrue(doc["sources"]["chains"]["bitcoin"].startswith("not read (mempool.space set aside: "), doc["sources"]["chains"])

    def test_a_source_that_is_too_slow_for_one_question_is_still_asked_the_others(self):
        """The Cardano history gets no reply in time. Cardano has one source, so it is asked for the balances all the same: only the running costs are
        not measured, and the replay says the same."""
        real_exchange, source, asked = R.Tape.exchange, self.run_dir, []
        same = lambda t: [x for x in t.split("\nwritten: ")[0].splitlines() if not x.startswith(("Reserve tie-out, ", "event list rechecked ")) and x]

        def exchange(tape, url, body, headers, timeout):
            if tape.replay and tape.folder == source and "/address_txs" in url:
                asked.append(body)
                raise TimeoutError("timed out")
            return real_exchange(tape, url, body, headers, timeout)
        with mock.patch.object(R.Tape, "exchange", exchange):
            code, out, _ = self.live()
            (self.run_dir,) = (self.dir / ".cache/ws3/runs").iterdir()
            shutil.rmtree(self.dir / "state")
            again_code, again, _ = self.play()
        self.assertEqual([asked.count(x) for x in dict.fromkeys(asked)], [4, 4, 4])     # the usual tries for each wallet
        self.assertNotIn("not asked again", out)
        self.assertNotIn("NOT READ cardano", out)
        self.assertIn(", 0 not read\n", out)
        self.assertIn("tried 4 times at api.koios.rest, last failure: api.koios.rest: TimeoutError: timed out", out)
        self.assertEqual((again_code, same(again)), (code, same(out)))

    def test_a_source_that_is_down_does_not_take_the_time_of_the_run(self):
        """run() with the real Binance reader on a clock of its own: every reply takes half a second, NodeReal never answers. BNB is short of its
        baseline, so the chains are read three times."""
        start = json.loads(gzip.decompress((self.run_dir / "start.json.gz").read_bytes()))["t"]
        clock, asked, out = [start], [], self.dir / "slow"

        def sleep(s):
            clock[0] += s

        def live(url, body, headers, timeout):
            if R.binance.HOST in url:
                asked.append(url)
                clock[0] += timeout
                raise TimeoutError("timed out")
            clock[0] += 0.5
            for method, result in ((b"eth_getCode", "0x"), (b"eth_getTransactionCount", "0x5")):
                if "bsc-rpc" in url and method in (body or b""):
                    return 200, json.dumps({"id": 1, "result": result}).encode()
            saved = self.run_dir / (hashlib.sha256(url.encode() + b"\n" + (body or b"")).hexdigest()[:32] + "-1.json.gz")
            if not saved.exists():
                return 403, b""
            d = json.loads(gzip.decompress(saved.read_bytes()))
            return d["status"], base64.b64decode(d["body"])
        assets, by_token = R.load_assets(json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"])
        wallets, base = json.loads((RUN / "wallets.json").read_text())["wallets"], R.load_baseline(RUN / "reserve-baseline.json")
        base["assets"]["binance:BNB"]["balance"] += 10 ** 18
        got = []
        with mock.patch.dict("os.environ", {"NODEREAL_API_KEY": "SECRETKEY"}), mock.patch.multiple(R, ROOT=self.dir, STATE=self.dir / "state", read_triggers=lambda: R.trigger_table(error="none")), \
                mock.patch.multiple(R._http, _transport=live, _sleep=sleep, _clock=lambda: clock[0], _last_call={}), mock.patch.object(R.time, "time", lambda: clock[0]), \
                mock.patch.multiple(R.binance, CACHE=self.dir / "binance", ENV_FILE=self.dir / "none", _now=lambda: clock[0]), \
                mock.patch.object(R.events_mod, "load_events", lambda: json.loads(gzip.decompress((self.run_dir / "events.json.gz").read_bytes()))):
            for replay in (False, True):
                snap, result, unknown, rows, reads = R.run(wallets, assets, by_token, base, R.Tape(out, replay))
                got.append((R.judge(result, unknown, base, snap, rows), reads))
                took, start = clock[0] - start, clock[0]
                if not replay:
                    self.assertEqual((len(asked), [x["read_again_for"] for x in reads]), (R.HISTORY_TRIES, [["binance:BNB"]] * 3))
                    self.assertLess(took, 15 * 60)      # checks/run.py stops this step after 45 minutes
        self.assertEqual((len(asked), json.loads(json.dumps(got[0]))), (R.HISTORY_TRIES, json.loads(json.dumps(got[1]))))
        alarms = [a for a in got[0][0][0] if a.startswith("RUNNING COSTS NOT MEASURED binance:BNB")]
        self.assertEqual(alarms, ["RUNNING COSTS NOT MEASURED binance:BNB: SourceError: tried 3 times, last failure: bsc-mainnet.nodereal.io: eth_blockNumber: TimeoutError"])
        self.assertFalse(any(b"SECRETKEY" in gzip.decompress(p.read_bytes()) for p in out.iterdir()))

    @mock.patch.object(R._http, "SET_ASIDE_AFTER", None)       # the rule of the saved run: it has just as many replies as were asked for then
    def test_the_trigger_table_of_a_run_is_in_its_folder(self):
        """A live run with a payout; what it says of each table, and a replay that gives the same with no table on this machine."""
        real_exchange = R.Tape.exchange

        def exchange(tape, url, body, headers, timeout):
            if tape.replay and tape.folder == source and url.endswith("/tx_info"):
                return 200, json.dumps([self.tx_info[h] for h in json.loads(body)["_tx_hashes"] if h in self.tx_info]).encode()
            return real_exchange(tape, url, body, headers, timeout)
        self.cardano_payout(3_400_000)
        source, good = self.run_dir, self.rows
        same = lambda t: [x for x in t.split("\nwritten: ")[0].splitlines() if not x.startswith(("Reserve tie-out, ", "event list rechecked ")) and x]
        for rows, on_disk, want, fell in ((good, True, "1 payout 3.400000", False), ([], True, "no trigger in our own table for this event, the table is read to height 1000", True),
                                          ([good[0] | {"amount": "1001"}], True, "its trigger has another amount: 1001 on Ergo, 1000 in the event list", True),
                                          (good, False, "nothing is allowed for (the trigger table (height not known) cannot be used, run the trigger scan first", True)):
            self.rows, self.run_dir = rows, source
            shutil.rmtree(self.dir / ".cache", ignore_errors=True)
            with mock.patch.object(R.Tape, "exchange", exchange):
                code, out, files = self.live(triggers=on_disk)
            self.assertIn(want, out)
            self.assertEqual((code, "BALANCE FELL cardano:ADA" in out), (2, fell))
            for f in files:
                self.assertNotIn(str(self.dir), f)
            (self.run_dir,) = (self.dir / ".cache/ws3/runs").iterdir()
            shutil.rmtree(self.dir / "state")
            before = {p.name: p.read_bytes() for p in self.run_dir.iterdir()}
            with mock.patch.object(R, "read_triggers", side_effect=AssertionError("the table of today read in a replay")), mock.patch.object(R, "TRIGGER_WAIT_H", 0):
                again_code, again, _ = self.play()
            self.assertEqual({p.name: p.read_bytes() for p in self.run_dir.iterdir()}, before)
            self.assertEqual((again_code, same(again)), (code, same(out)))
        self.assertFalse((self.dir / "table.lock").read_bytes())

    def test_a_run_saved_before_the_table_was_part_of_it(self):
        (self.run_dir / "triggers.json.gz").unlink()
        with mock.patch.object(R, "read_triggers", side_effect=AssertionError("the table of today read in a replay")):
            code, out, result = self.play()
        alarms = out.split("\nALARMS: ")[1].splitlines()
        self.assertEqual((code, alarms[0], "BALANCE FELL" in out), (2, "4", False))  # nothing had been paid, so nothing fell
        (line,) = (a for a in alarms if "NOT MEASURED" in a)  # one cause, one line
        self.assertRegex(line, r"^  !! RUNNING COSTS NOT MEASURED (\w+:\w+, ){7}\w+:\w+: this run was saved before")
        self.assertIn("\nrunning costs: not measured, nothing is allowed for: this run was saved before the allowance used our own trigger table", out)
        self.assertEqual([r["costs"]["allowed"] for r in result.values() if r["costs"] and r["costs"]["error"]], [0] * len(R.COST_LIMIT))

    @mock.patch.object(R._http, "SET_ASIDE_AFTER", None)       # the rule of the saved run: it has just as many replies as were asked for then
    def test_a_replay_takes_the_mark_from_the_run_folder(self):
        def lower(a):  # as if that earlier run had 5 ADA of its allowance unused
            a["running_costs"]["allowed"]["raw"] += 5_000_000
            a["running_costs"]["rest"]["raw"] -= 5_000_000
        self.live()
        (first,) = (self.dir / "state").glob("reserves-*.json")
        d = json.loads(first.read_text())
        self.assertIsNone(d["assets"]["cardano:ADA"]["running_costs"]["mark"])  # nothing has held yet
        lower(d["assets"]["cardano:ADA"])
        shutil.rmtree(self.dir / ".cache")
        earlier = {f"reserves-20261224T{h}0000Z.json": json.dumps(d | {"read_window": [T0, f"2026-12-24T{h}:02:00Z"]}) for h in ("10", "16")}
        code, out, _ = self.live(state=earlier)
        self.assertIn("BALANCE FELL cardano:ADA: -5,595.436622, no change since", out)
        self.assertIn("from state/reserves-20261224T100000Z.json to state/reserves-20261224T160000Z.json; 2 earlier runs looked at, the oldest read "
                      "2026-12-24T10:02:00Z; 5.000000 above the mark", out)
        self.assertIn("cardano:ADA  [short]", out)
        (self.run_dir,) = (self.dir / ".cache/ws3/runs").iterdir()
        same = lambda t: [x for x in t.split("\nwritten: ")[0].splitlines() if not x.startswith(("Reserve tie-out, ", "event list rechecked ")) and x]
        shutil.rmtree(self.dir / "state")  # the earlier run file is gone when the run is played again
        before = {p.name: p.read_bytes() for p in self.run_dir.iterdir()}
        with mock.patch.object(R, "read_marks", side_effect=AssertionError("state files read in a replay")), \
                mock.patch.object(R, "MARK_HOLD_H", 7):  # the hold of the run is saved as well
            again_code, again, _ = self.play()
        self.assertEqual({p.name: p.read_bytes() for p in self.run_dir.iterdir()}, before)
        self.assertEqual((again_code, same(again)), (code, same(out)))
        # a run saved before a rest had to hold keeps the mark it used
        p = self.run_dir / "marks.json.gz"
        old = json.loads(gzip.decompress(p.read_bytes()))
        del old["hold_h"]
        for m in old["assets"].values():
            m["file"] = m.pop("from")
            del m["to"]
        p.write_bytes(gzip.compress(json.dumps(old).encode()))
        _, again, _ = self.play()
        self.assertIn("the lowest rest, in state/reserves-20261224T100000Z.json, taken by the rule before a rest had to hold; 2 earlier runs looked at", again)
        self.assertIn("5.000000 above the mark", again)

    def test_without_the_payout_history_the_same_fall_alarms(self):
        self.cardano_payout(3_400_000)
        (self.run_dir / "costs.json.gz").unlink()  # a run saved before running costs were read
        _, out, result = self.play()
        self.assertEqual(result["cardano:ADA"]["status"], R.SHORT)
        self.assertIn("BALANCE FELL cardano:ADA: -5,595.436622 -> -5,598.836622", out)
        self.assertIn("running costs could not be read, nothing is allowed for (no payout history in this run)", out)

    def test_the_fixture_holds_a_history_of_every_coin(self):
        _, out, result = self.play()
        costs = {k: r["costs"] for k, r in result.items() if r["costs"]}
        self.assertEqual({k.split(":")[0]: (c["error"], c["payouts"], c["allowed"]) for k, c in costs.items()}, {c: (None, 0, 0) for c in R.COST_LIMIT})
        self.assertEqual(out.count("not read, so its spends earn nothing"), 1)  # the contract cold wallet on ethereum

    def test_the_files_hold_no_local_path(self):
        for table in (True, False):  # without the price table, its error is all over both files
            code, _, files = self.live(table)
            self.assertEqual(code, 2)
            for f in files:
                self.assertNotIn(str(ROOT), f)
                self.assertNotIn(str(self.dir), f)
                self.assertRegex(json.loads(f)["saved_replies"], r"^\.cache/ws3/runs/\d{8}T\d{6}Z$")
            d = json.loads(files[0])
            self.assertEqual(d["prices"]["error"], None if table else f"FileNotFoundError: No such file or directory: {R.PRICE_TABLE}")
            self.assertEqual(d["bridge"]["custody_value"]["text"], "$1,004,620.18" if table else "not priced")
        self.assertEqual(R.shown_path("/elsewhere/run"), "run")
        self.assertEqual(R.error_text(FileNotFoundError(2, "No such file or directory", str(ROOT / "wallets.json"))),
                         "FileNotFoundError: No such file or directory: wallets.json")

    def test_the_poster_file_keeps_explained_shortfalls_apart(self):
        d = json.loads(self.live()[2][0])
        for x in (d["bridge"], *d["chains"].values()):
            self.assertEqual(sum(x[f"assets_{k}"] for k in R.ASSET_COUNTS if k not in ("total", "within_dust")), x["assets_total"])
        b = d["bridge"]
        self.assertEqual((b["verdict"], b["assets_short"], b["assets_short_explained"], b["chains_short"], b["chains_short_explained"]),
                         ("short", 2, 3, 2, 3))
        self.assertEqual({c for c, x in d["chains"].items() if x["verdict"] == "short_explained"}, {"cardano", "doge", "handshake"})
        self.assertEqual([b[k]["usd"] for k in ("shortfall_value", "shortfall_explained_value", "shortfall_unexplained_value")],
                         ["939.59", "746.43", "193.16"])
        self.assertEqual(d["chains"]["cardano"]["shortfall_explained_value"]["usd"], "746.43")

    def test_the_poster_file_when_a_chain_was_not_read(self):
        self.remove("mempool.space")
        code, _, files = self.live()
        d = json.loads(files[0])
        self.assertEqual((code, d["chains"]["bitcoin"]["verdict"]), (2, "not_read"))
        for x in (d["chains"]["ergo"], d["bridge"]):  # ERG, short in the full run, needs the bitcoin read
            self.assertEqual((x["shortfall_value"]["usd"] == "0.00", x["shortfall_value"]["complete"]), (False, False))
            self.assertGreater(x["custody_value"]["assets_not_read"], 0)
        self.assertEqual((d["chains"]["ergo"]["shortfall_value"]["usd"], d["chains"]["ergo"]["shortfall_value"]["text"]), (None, "not read"))
        self.assertIn("a page must say so when assets_not_read is not 0", d["about"])

    def test_a_run_without_a_price_reply_gives_the_same_verdicts_and_no_dollars(self):
        _, with_prices, before = self.play()
        (self.run_dir / "prices.json.gz").unlink()
        code, out, after = self.play()
        self.assertEqual((code, {k: r["status"] for k, r in after.items()}), (2, {k: r["status"] for k, r in before.items()}))
        self.assertEqual(out.split("\nALARMS: ")[1], with_prices.split("\nALARMS: ")[1])
        self.assertIn("total value in custody: not priced", out)
        self.assertIn("57 of 57 assets are in no dollar total: 0 not read, 57 unpriced;", out)
        self.assertNotIn("$", out)

    def test_reviewed_stuck_events_leave_a_clean_run(self):
        p = self.dir / "reserve-baseline.json"
        b = json.loads(p.read_text())
        b["reviewed_stuck_events"] = {str(i): {"reason": "test", "reviewed": "2026-12-24"} for i in (6164, 6165, 6166)}
        p.write_text(json.dumps(b))
        code, out, _ = self.play()
        self.assertEqual((code, out.count("!!")), (0, 0))
        self.alter("/addr/aEF6", lambda n: n + 10 ** 9)
        code, out, result = self.play()  # 10 FIRO nobody has explained, and the API list does not have them
        self.assertEqual((result["firo:FIRO"]["status"], code), (R.UNRESOLVED, 2))
        self.assertIn("UNEXPLAINED RISE firo:FIRO", out)

    def test_firo_missing(self):
        self.alter("/addr/aEF6", lambda n: n - 10 ** 12)
        code, out, _ = self.play()
        self.assertEqual(code, 2)
        self.assertIn("BALANCE FELL firo:FIRO: 11,976.41690350 -> 1,976.41690350", out)

    def test_a_dropped_event_does_not_cover_btc(self):
        def drop(d):
            d["items"] = [e for e in d["items"] if e["id"] != 6185]
            d["total"] = str(len(d["items"]))
        self.alter("/events?", drop)
        p = self.run_dir / "events.json.gz"
        p.write_bytes(gzip.compress(json.dumps([e for e in json.loads(gzip.decompress(p.read_bytes())) if e["id"] != 6185]).encode()))
        code, out, result = self.play()
        self.assertEqual((result["bitcoin:BTC"]["balance"], result["bitcoin:BTC"]["status"]), (895612, R.SHORT))
        self.assertIn("UNEXPLAINED RISE bitcoin:BTC", out)

    def test_a_supply_of_zero_is_not_read(self):
        def zero(d):
            for x in d:
                x["total_supply"] = "0"
        self.alter("asset_info", zero)
        code, _, result = self.play()
        self.assertEqual((code, result["firo:FIRO"]["status"]), (2, R.NOT_READ))

    def test_event_list_failure(self):
        self.alter("/events?", lambda d: {"total": "0", "items": []})
        code, out, result = self.play()
        self.assertEqual((code, result), (2, None))
        self.assertIn("NOT READ", out)


if __name__ == "__main__":
    unittest.main()
