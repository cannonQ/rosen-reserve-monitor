"""checks/flows.py, offline. Fixtures: one Firo and one Bitcoin reward transaction, and the saved Bitcoin history of 2026-12-24."""
import copy
import csv
import gzip
import http.server
import io
import json
import os
import tempfile
import threading
import unittest
from decimal import Decimal
from fractions import Fraction
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from checks import events, flows, run
from readers import BadReply, SourceError, _http
from tools import price_history

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures/flows")
BTC_DIR = os.path.join(FIX, "bitcoin-history")
CTX = flows.load_context()
USER = "9" + "u" * 50
RECEIVER = "9" + "r" * 50
PERMIT = "P" * 200
TRIGGER = "T" * 200
LOCK = next(a for a in CTX["bridge"] if a.startswith("nB3L"))
COLD = next(a for a in CTX["bridge"] if a != LOCK)
BTC = CTX["assets"][("bitcoin", "btc")]["ergo_id"]
TABLE = flows.load_price_table(os.path.join(FIX, "prices-daily.json"))
INVALID = {"status": "Invalid", "reason": "x"}
# the status of event 6162 in the Rosen event list of 2026-12-25, as it is there
SEIZED = {"reason": "This event is for the attacker that exploited two bugs in the guard service by spamming the Firo chain with junk transactions, making the bridge "
                    "pay Firo double on <a href=\"https://app.rosen.tech/events/fb4a21f7d8f8f425490bb634ec575ea7a0446d4b4842bccbc8d4a6e6f6401b9b\">Event fb4a21f7</a>. "
                    "Thus, Guards manually halted this event and seized the assets.", "status": "Seized", "severity": "error"}
HALTED = {"reason": "a word nobody has seen yet", "status": "Halted", "severity": "error"}
META = {"generated_at": "", "sources": {"events": {"source": "", "read_from": "", "read_to": "", "events": 0}, "rewards": {"transactions_cached": 0}}}


def kinds(res):
    return [x["kind"] for x in res["exceptions"]]


def sums(block):
    return block["usd_cents"], block["events_exact"], block["events_carried"], block["events_unpriced"]


def report(res, table=None):
    lines = []
    flows.print_report(res, META, table, out=lines.append)
    return "\n".join(lines)


def erg_reward(user_box, wallet=5000, network=70):
    """An ERG event paid out on Ergo: the watchers get back exactly the ERG of the trigger box."""
    tx = reward("other", 0, extra=[box(USER, user_box)])
    tx["outputs"] = [box(PERMIT, 2000, *o["assets"]) if o["address"] == PERMIT else o for o in tx["outputs"]]
    tx["outputs"][2] = box(CTX["bridge_fee"], 300 + wallet)
    tx["outputs"][5] = box(CTX["network_fee"], 300 + network)
    return tx


def fixture(name):
    with open(os.path.join(FIX, name)) as f:
        d = json.load(f)
    return d["event"], d["tx"]


def token(chain, name):
    for (c, tid), a in CTX["assets"].items():
        if c == chain and a["name"] == name:
            return {"id": tid, "name": name, "chain": chain, "significantDecimal": a["decimals"],
                    "decimal": a["home_decimals"] if a["home"] == chain else a["decimals"]}
    raise KeyError(name)


def txid(n):
    """A made-up transaction id: 64 lowercase hex characters."""
    return f"c0de{n:060x}"


def event(n, frm, to, asset, amount, bridge=0, network=0, status="COMPLETED", spend=True, to_address="x"):
    home = next(a["home"] for a in CTX["assets"].values() if a["name"] == asset)
    return {"id": n, "eventId": f"{n:064x}", "fromChain": frm, "toChain": to, "amount": str(amount), "bridgeFee": str(bridge),
            "networkFee": str(network), "timestamp": 1700000000 + n * 86400, "status": status, "toAddress": to_address,
            "spendTxId": txid(n) if spend else None, "triggerTxId": "trig", "reports": 1,
            "lockToken": token(frm, asset), "originalToken": token(home, asset)}


def box(address, value=1000, *assets, from_tx=None):
    return {"address": address, "value": value, "assets": list(assets), "from_tx": from_tx}


def reward(tid, wallet, watchers=70, guards=30, network=0, extra=(), names=None):
    """A small reward transaction: one trigger box, one lock box, two watcher boxes, the fee boxes."""
    return {"id": "tx", "time": 0, "names": names or {},
            "inputs": [box(TRIGGER, 4000, ("rwt", 6), from_tx="trig"), box(LOCK, 10 ** 12, (tid, 10 ** 9), from_tx="other")],
            "outputs": [box(PERMIT, 2000, ("rwt", 3), (CTX["ersn"], watchers // 2)), box(PERMIT, 2000, ("rwt", 3), (CTX["ersn"], watchers - watchers // 2)),
                        box(CTX["bridge_fee"], 300, (tid, wallet)), *extra, box(CTX["guards"], 300, (CTX["ersn"], guards)),
                        box(CTX["network_fee"], 300, *([(tid, network)] if network else [])),
                        box(LOCK, 10 ** 12, (tid, 1)), box(flows.MINER_FEE, 1100)]}


class Grouping(unittest.TestCase):
    def test_firo_transaction(self):
        e, tx = fixture("firo_reward.json")
        firo = flows.asset_of(e, CTX["assets"])
        g = flows.group_reward(flows.expand(tx), e, CTX, firo["ergo_id"])
        self.assertEqual(g["fees"], {"bridge_fee_wallet": 1452889162, "fee_receivers": 2 * 181611145, "watchers": 0,
                                     "network_fee_wallet": int(e["networkFee"])})
        self.assertEqual(g["watcher_boxes"], 41)
        self.assertEqual((g["eRSN"]["guards"], g["RSN"]), (420018, {"watchers": 0, "guards": 0}))
        self.assertTrue(flows.in_band(g["eRSN"]["watchers"], g["eRSN"]["guards"]))
        self.assertEqual(g["unplaced"], [])
        self.assertIs(g["trigger_spent"], True)
        self.assertEqual(sum(g["fees"][k] for k in ("bridge_fee_wallet", "fee_receivers")), int(e["bridgeFee"]))

    def test_firo_split_is_80_20_in_the_report(self):
        e, tx = fixture("firo_reward.json")
        res = flows.build([e], {e["spendTxId"]: flows.expand(tx)}, CTX)
        self.assertEqual(list(res["chains"]["firo"]["earned_on_deposits"]["split_patterns"]), ["80/20/0"])
        self.assertEqual(res["exceptions"], [])

    def test_bitcoin_transaction_old_cache_format(self):
        e, tx = fixture("bitcoin_reward.json")
        g = flows.group_reward(flows.expand(tx), e, CTX, flows.asset_of(e, CTX["assets"])["ergo_id"])
        self.assertEqual((g["RSN"], g["watcher_boxes"]), ({"watchers": 3 * 2717, "guards": 33802}, 3))
        self.assertEqual((g["fees"]["bridge_fee_wallet"], g["fees"]["network_fee_wallet"], g["fees"]["fee_receivers"]), (14426, 321, 0))
        self.assertEqual(g["user"], int(e["amount"]) - 14426 - 321)  # payout sits in the same transaction, not income
        self.assertEqual(g["unplaced"], [])
        self.assertIsNone(g["trigger_spent"])  # that cache does not say where an input came from

    def test_erg_fee_is_box_value_less_the_minimum(self):
        e = event(1, "ergo", "cardano", "ERG", 10 ** 12, 5000, 70)
        tx = reward("other", 0, extra=[box(RECEIVER, 300 + 1000)])
        tx["outputs"][2] = box(CTX["bridge_fee"], 300 + 4000)
        tx["outputs"][5] = box(CTX["network_fee"], 300 + 70)
        ctx = CTX | {"receivers": {(RECEIVER, "erg")}}
        g = flows.group_reward(tx, e, ctx, "erg")
        self.assertEqual(g["fees"], {"bridge_fee_wallet": 4000, "fee_receivers": 1000, "watchers": 0, "network_fee_wallet": 70})
        tx["outputs"] = [o for o in tx["outputs"] if o["address"] != CTX["guards"]]
        self.assertTrue(flows.group_reward(tx, e, ctx, "erg")["unplaced"])  # no minimum known: listed, not guessed

    def test_user_payout_of_rsn_is_not_a_reward(self):
        e = event(1, "cardano", "ergo", "RSN", 1000, 10, 5, to_address="C" * 90)
        tx = reward(CTX["rsn"], 10, network=5, extra=[box("C" * 90, 1000, (CTX["rsn"], 985))])
        g = flows.group_reward(tx, e, CTX, CTX["rsn"])
        self.assertEqual((g["user"], g["RSN"]["watchers"], g["fees"]["fee_receivers"], g["unplaced"]), (985, 0, 0, []))

    def test_unknown_output_is_listed(self):
        e = event(1, "bitcoin", "cardano", "BTC", 1000, 10, 5)
        rs = CTX["assets"][("bitcoin", "btc")]["ergo_id"]
        res = flows.build([e], {txid(1): reward(rs, 10, network=5, extra=[box("Z" * 120, 1000, (rs, 7))])}, CTX)
        self.assertEqual([x["kind"] for x in res["exceptions"]], ["UNPLACED OUTPUT"])


class Aggregation(unittest.TestCase):
    BTC = CTX["assets"][("bitcoin", "btc")]["ergo_id"]

    def test_units_where_decimals_differ(self):
        """1,495.059177 DOGE: 1,495,059,177 in event units although DOGE has 8 decimals. ETH 18 against 9."""
        ev = [event(1, "doge", "ergo", "DOGE", 1495059177), event(2, "ethereum", "ergo", "ETH", 1500000000)]
        self.assertEqual((ev[0]["lockToken"]["decimal"], ev[0]["lockToken"]["significantDecimal"]), (8, 6))
        res = flows.build(ev, {}, CTX, TABLE)
        out = flows.to_json(res, META, TABLE)
        doge = out["chains"]["doge"]["deposits"]["by_asset"]["doge:doge"]
        self.assertEqual((doge["completed"]["amount"], doge["decimals"], doge["value_completed"]["usd_cents"]), (1495059177, 6, 299012))
        self.assertEqual(flows.units(1495059177, 6), "1,495.059177")
        self.assertEqual(out["chains"]["ethereum"]["deposits"]["value_completed"]["usd_cents"], 150000)
        bad = copy.deepcopy(ev[0])
        bad["lockToken"]["significantDecimal"] = 8
        with self.assertRaises(BadReply):
            flows.build([bad], {}, CTX)

    def test_states_have_their_own_columns(self):
        ev = [event(1, "bitcoin", "ergo", "BTC", 100), event(2, "bitcoin", "ergo", "BTC", 20, status="processing", spend=False),
              event(3, "bitcoin", "ergo", "BTC", 3, status={"status": "Invalid", "reason": "x"}, spend=False)]
        res = flows.build(ev, {}, CTX)
        for row in (res["chains"]["bitcoin"]["deposits"]["bitcoin:btc"], res["chains"]["ergo"]["withdrawals"]["bitcoin:btc"]):
            self.assertEqual([(row[s]["count"], row[s]["amount"]) for s in flows.STATES], [(1, 100), (1, 20), (1, 3), (0, 0)])
        e = res["total"]
        self.assertEqual((e["events_measured"], e["events_not_read"], e["events_without_reward_tx"], e["events_invalid"]), (0, 1, 1, 1))
        self.assertEqual([x["kind"] for x in res["exceptions"]], ["NO REWARD TRANSACTION"])
        with self.assertRaises(BadReply):
            flows.build([event(4, "bitcoin", "ergo", "BTC", 1, status="odd")], {}, CTX)

    def test_share_band_and_fee_exceptions(self):
        ev = [event(i, "bitcoin", "cardano", "BTC", 1000, 10, 5) for i in (1, 2, 3)]
        rew = {txid(1): reward(self.BTC, 10, network=5), txid(2): reward(self.BTC, 10, 60, 40, 5), txid(3): reward(self.BTC, 9, network=5)}
        res = flows.build(ev, rew, CTX)
        self.assertEqual([(x["kind"], x["id"]) for x in res["exceptions"]], [("SHARE OUTSIDE BAND", 2), ("FEE CHARGED NOT EQUAL TO FEE PAID", 3)])
        s = res["total"]["share"]
        self.assertEqual((s["watchers_percent_min"], s["watchers_percent_max"], s["watchers_percent"]), ("60.000", "70.000", "66.667"))
        self.assertTrue(flows.in_band(69, 31) and flows.in_band(71, 29))
        self.assertFalse(flows.in_band(6899, 3101) or flows.in_band(7101, 2899))

    def test_unread_events_are_counted_not_estimated(self):
        ev = [event(i, "bitcoin", "cardano", "BTC", 1000, 10, 5) for i in (1, 2)]
        b = flows.build(ev, {txid(1): reward(self.BTC, 10, network=5)}, CTX)["chains"]["bitcoin"]["earned_on_deposits"]
        self.assertEqual((b["events_measured"], b["events_not_read"], b["rewards"]["eRSN"]["watchers"]), (1, 1, 70))
        self.assertEqual(b["fees"]["bitcoin:btc"]["bridge_fee_charged"], 10)

    def test_unpriced_asset_is_not_zero(self):
        ev = [event(1, "bitcoin", "ergo", "BTC", 10 ** 8), event(2, "ergo", "cardano", "GIF", 500)]
        out = flows.to_json(flows.build(ev, {}, CTX, TABLE), META, TABLE)
        w = out["chains"]["cardano"]["withdrawals"]
        gif = next(iter(w["by_asset"].values()))
        for v in (gif["value_completed"], w["value_completed"], next(x for x in out["routes"] if x["name"] == "GIF")["value_completed"]):
            self.assertEqual((sums(v), v["unpriced_events_by_asset"], v["basis"]), ((None, 0, 0, 1), {"GIF": 1}, "at the price on the day of each transfer"))
        self.assertEqual(sums(out["chains"]["bitcoin"]["deposits"]["value_completed"]), (5000050, 1, 0, 0))
        self.assertEqual(sums(out["total"]["traffic"]["value_completed"]), (5000050, 1, 0, 1))
        self.assertEqual(sums(out["chains"]["firo"]["deposits"]["value_completed"]), (0, 0, 0, 0))  # no traffic: a true zero
        none = flows.to_json(flows.build(ev, {}, CTX), META, None)
        self.assertEqual(sums(none["chains"]["bitcoin"]["deposits"]["value_completed"]), (None, 0, 0, 1))

    def test_event_without_token_is_named_from_its_reward(self):
        e = event(1, "cardano", "ergo", "ADA", 1000, 10, 5, to_address=USER)
        e["lockToken"] = e["originalToken"] = None
        self.assertEqual(list(flows.build([e], {}, CTX)["assets"]), ["unidentified"])
        tx = reward("ab" * 32, 10, network=5, extra=[box(USER, 1000, ("ab" * 32, 985))], names={"ab" * 32: ("OLD", 2)})
        res = flows.build([e], {txid(1): tx}, CTX)
        self.assertEqual([(a["name"], a["decimals"]) for a in res["assets"].values()], [("OLD (not in release 7.2.0)", 2)])
        self.assertEqual(res["exceptions"], [])


    def test_fees_above_the_amount_are_listed_and_left_out(self):
        """Event 1506: 3,901.408 RSN with a listed fee of 9.3 million RSN."""
        ev = [event(1, "ergo", "cardano", "RSN", 3901408, 9310986965, 1657150838), event(2, "ergo", "cardano", "RSN", 1000, 10, 5)]
        res = flows.build(ev, {}, CTX)
        row = res["chains"]["ergo"]["deposits"]["ergo:" + CTX["rsn"]]
        self.assertEqual(row["completed"], {"count": 2, "amount": 3902408, "bridge_fee": 10, "network_fee": 5})
        self.assertEqual(row["fees_over_amount"]["completed"], {"count": 1, "bridge_fee": 9310986965, "network_fee": 1657150838})
        self.assertEqual([x["kind"] for x in res["exceptions"]], ["FEES ABOVE THE AMOUNT"])
        paid = flows.build(ev[:1], {txid(1): reward(CTX["rsn"], 10, network=5)}, CTX)["total"]["fees"]["ergo:" + CTX["rsn"]]
        self.assertEqual((paid["bridge_fee_charged"], paid["bridge_fee_wallet"]), (0, 10))

    def test_fee_paid_in_another_token_is_listed(self):
        ev = [event(1, "ergo", "cardano", "RSN", 1000, 10, 5)]
        kinds = [x["kind"] for x in flows.build(ev, {txid(1): reward("comet", 10, network=5)}, CTX)["exceptions"]]
        self.assertEqual(kinds, ["UNPLACED OUTPUT", "UNPLACED OUTPUT", "FEE CHARGED NOT EQUAL TO FEE PAID"])

    def test_user_payout_difference_is_listed(self):
        e = event(1, "bitcoin", "ergo", "BTC", 1000, 10, 5, to_address=USER)
        tx = reward(self.BTC, 10, network=5, extra=[box(USER, 1000, (self.BTC, 986))])
        x = flows.build([e], {txid(1): tx}, CTX)["exceptions"]
        self.assertEqual([(i["kind"], i["user_due"], i["user_paid"]) for i in x], [("USER PAYOUT NOT EQUAL TO AMOUNT LESS FEES PAID", 985, 986)])


class Findings(unittest.TestCase):
    """One test per fault found and fixed on 2026-12-24, and one per kind of exception."""

    def one(self, tx, **kw):
        e = event(1, *kw.pop("route", ("bitcoin", "ergo", "BTC")), kw.pop("amount", 1000), 10, 5, to_address=USER, **kw)
        return flows.build([e], {txid(1): tx}, CTX)

    def test_payout_to_another_address(self):
        res = self.one(reward(BTC, 10, network=5, extra=[box(RECEIVER, 1000, (BTC, 985))]))
        self.assertEqual(kinds(res), ["UNPLACED OUTPUT", "USER PAID LESS THAN AMOUNT LESS LISTED FEES", "USER PAYOUT NOT EQUAL TO AMOUNT LESS FEES PAID"])
        x = res["exceptions"][1]
        self.assertEqual((x["user_due"], x["user_paid"], x["shortfall"]), (985, 0, 985))
        self.assertEqual(res["total"]["fees"]["bitcoin:btc"]["fee_receivers"], 0)

    def test_user_short_by_what_the_fee_wallet_got(self):
        res = self.one(reward(BTC, 510, network=5, extra=[box(USER, 1000, (BTC, 485))]))
        self.assertEqual(kinds(res), ["FEE CHARGED NOT EQUAL TO FEE PAID", "USER PAID LESS THAN AMOUNT LESS LISTED FEES"])
        self.assertEqual(res["exceptions"][1]["shortfall"], 500)
        self.assertEqual({k: v for k, v in res["unit_proof"]["bitcoin:btc"].items() if "user" in k},
                         {"user_payouts": 1, "user_payouts_equal": 1, "user_payouts_short": 1})

    def test_erg_payout(self):
        def run(user_box):
            e = event(1, "cardano", "ergo", "ERG", 10 ** 12, 5000, 70, to_address=USER)
            return flows.build([e], {txid(1): erg_reward(user_box)}, CTX)
        due = 10 ** 12 - 5070
        short = run(301)
        self.assertEqual([(x["kind"], x["shortfall"]) for x in short["exceptions"]], [("USER PAID LESS THAN AMOUNT LESS LISTED FEES", due - 301)])
        self.assertEqual((short["erg_payouts"]["compared"], short["erg_payouts"]["short"]), (1, 1))
        self.assertEqual(kinds(run(due - 1)), ["USER PAID LESS THAN AMOUNT LESS LISTED FEES"])
        self.assertEqual(kinds(run(due)), [])
        over = run(due + 200300000)
        self.assertEqual((over["exceptions"], over["erg_payouts"]["box_less_due"]), ([], [{"nanoerg": 200300000, "events": 1}]))
        self.assertIsNone(over["unit_proof"]["ergo:erg"]["user_payouts_equal"])
        text = report(over)
        self.assertIn("1 payouts compared, 0 short, 0 not compared", text)
        self.assertIn("+0.200300000 ERG", text)
        self.assertEqual(kinds(run(None)), ["USER PAYOUT NOT COMPARED"])

    def test_unknown_key_address_is_not_income(self):
        res = self.one(reward(BTC, 8, network=5, extra=[box(RECEIVER, 1000, (BTC, 2))]), route=("bitcoin", "cardano", "BTC"))
        self.assertEqual(kinds(res), ["UNPLACED OUTPUT", "FEE CHARGED NOT EQUAL TO FEE PAID"])
        self.assertIn("unknown key address received the transferred token", res["exceptions"][0]["detail"])
        self.assertEqual((res["total"]["fees"]["bitcoin:btc"]["fee_receivers"], res["fee_receivers"]), (0, {}))
        # a listed receiver counts only for the asset it is listed for
        res = self.one(reward(BTC, 8, network=5, extra=[box(flows.FEE_RECEIVERS[0][0], 1000, (BTC, 2))]), route=("bitcoin", "cardano", "BTC"))
        self.assertEqual(kinds(res)[0], "UNPLACED OUTPUT")

    def test_receiver_summary_shows_a_replaced_receiver(self):
        firo = CTX["assets"][("firo", "firo")]["ergo_id"]
        a, b, c = (r[0] for r in flows.FEE_RECEIVERS[:3])
        ev = [event(i, "firo", "cardano", "FIRO", 1000, 10, 5) for i in (1, 2, 3)]
        pay = lambda *to: reward(firo, 8, network=5, extra=[box(x, 1000, (firo, 1)) for x in to])
        res = flows.build(ev, {txid(1): pay(a, b), txid(2): pay(a, b), txid(3): pay(a, c)}, CTX)
        self.assertEqual(res["exceptions"], [])
        s = flows.to_json(res, META, None)["fee_receivers"]["firo:firo"]
        self.assertEqual({k: (v["events"], v["first_event"], v["last_event"], v["amount"]) for k, v in s["receivers"].items()},
                         {flows.short(a): (3, 1, 3, 3), flows.short(b): (2, 1, 2, 2), flows.short(c): (1, 3, 3, 1)})
        self.assertEqual(sorted((v["first_event"], v["last_event"]) for v in s["sets"].values()), [(1, 2), (3, 3)])
        self.assertIn(f"receiver {flows.short(c)}: 1 events, 3 to 3", report(res))
        self.assertIn("controller not proven", s["receivers"][flows.short(c)]["status"])

    def test_not_read_per_asset(self):
        """BTC: one read, one not. DOGE: none read, so its figures are unknown, not zero."""
        ev = [event(1, "bitcoin", "cardano", "BTC", 1000, 10, 5), event(2, "bitcoin", "cardano", "BTC", 1000, 10, 5),
              event(3, "doge", "cardano", "DOGE", 1000, 10, 5)]
        res = flows.build(ev, {txid(1): reward(BTC, 10, network=5)}, CTX)
        for b in (res["total"], res["chains"]["cardano"]["earned_on_withdrawals"]):
            f = b["fees"]
            self.assertEqual([(f[k]["events"], f[k]["events_not_read"], f[k]["bridge_fee_wallet"]) for k in ("bitcoin:btc", "doge:doge")], [(1, 1, 10), (0, 1, None)])
            self.assertEqual({f["doge:doge"][k] for k in flows.FEE_FIGURES}, {None})
        self.assertEqual(res["chains"]["doge"]["earned_on_deposits"]["fees"]["doge:doge"]["events_not_read"], 1)
        text = report(res)
        self.assertIn("1 events measured, 2 not read", text)
        self.assertRegex(text, r"BTC +1 read, 1 not read  charged")
        self.assertRegex(text, r"DOGE +0 read, 1 not read  fees received unknown")

    def test_unplaced_amounts_are_shown(self):
        comet = next(a["ergo_id"] for a in CTX["assets"].values() if a["name"] == "COMET")
        res = self.one(reward(comet, 112588, network=20039), route=("ergo", "cardano", "RSN"))
        x = res["exceptions"][0]
        self.assertEqual([(t["token"], t["name"], t["amount"]) for t in x["tokens"]], [(comet, "COMET", 112588)])
        self.assertEqual(res["total"]["events_with_unplaced"], 1)
        self.assertIn(f"112,588 COMET ({comet[:8]}…)", report(res))
        tx = erg_reward(985)
        tx["outputs"].append(box(RECEIVER, 777))
        x = flows.build([event(1, "cardano", "ergo", "ERG", 1000, 10, 5, to_address=USER)], {txid(1): tx}, CTX)["exceptions"][0]
        self.assertEqual((x["kind"], x["nanoerg"], x["tokens"]), ("UNPLACED OUTPUT", 777, []))

    def test_continuing_address(self):
        route = ("bitcoin", "cardano", "BTC")
        tx = reward(BTC, 10, network=5, extra=[box(TRIGGER, 1000, ("rwt", 1))])
        self.assertEqual(kinds(self.one(tx, route=route)), [])
        tx["outputs"].append(box(TRIGGER, 1000, (BTC, 777), (CTX["ersn"], 500)))
        res = self.one(tx, route=route)
        self.assertEqual([(x["kind"], [t["amount"] for t in x["tokens"]]) for x in res["exceptions"]], [("UNPLACED OUTPUT", [777, 500])])

    def test_bridge_wallets_are_change(self):
        tx = reward(BTC, 10, network=5, extra=[box(COLD, 1000, (BTC, 500), (CTX["rsn"], 3)), box(LOCK, 1000, (CTX["rsn"], 3))])
        res = self.one(tx, route=("bitcoin", "cardano", "BTC"))
        self.assertEqual((res["exceptions"], res["total"]["rewards"]["RSN"]["events"]), ([], 0))

    def test_shared_reward_transaction_counts_once(self):
        ev = [event(i, "bitcoin", "cardano", "BTC", 1000, 10, 5) for i in (1, 2, 3)]
        ev[0]["status"] = INVALID  # the first event that is not invalid keeps the transaction
        for e in ev:
            e["spendTxId"] = txid(1)
        res = flows.build(ev, {txid(1): reward(BTC, 10, network=5)}, CTX)
        self.assertEqual([(x["kind"], x["id"]) for x in res["exceptions"]],
                         [("REWARD TRANSACTION SHARED", 1), ("INVALID EVENT PAID", 1), ("REWARD TRANSACTION SHARED", 3)])
        t = res["total"]
        self.assertEqual((t["rewards"]["eRSN"]["watchers"], t["rewards"]["eRSN"]["guards"], t["events_measured"], t["events_shared_tx"]), (70, 30, 1, 1))

    def test_trigger_check(self):
        tx = reward(BTC, 10, network=5)
        route = ("bitcoin", "cardano", "BTC")
        t = self.one(tx, route=route)["total"]
        self.assertEqual((t["trigger_checked"], t["trigger_failed"], t["trigger_not_checked"]), (1, 0, 0))
        self.assertIn("checked on 1, failed on 0, not checked on 0", report(self.one(tx, route=route)))
        tx["inputs"][0]["from_tx"] = "another"
        res = self.one(tx, route=route)
        t = res["total"]
        self.assertEqual(kinds(res), ["NOT THIS EVENT"])
        self.assertIn("the event's figures are still in the earned sums", res["exceptions"][0]["detail"])
        self.assertEqual((t["trigger_checked"], t["trigger_failed"], t["trigger_not_checked"], t["events_measured"], t["rewards"]["eRSN"]["watchers"]), (0, 1, 0, 1, 70))
        self.assertIn("checked on 0, failed on 1, not checked on 0", report(res))
        tx["inputs"][0]["from_tx"] = None
        res = self.one(tx, route=route)
        self.assertEqual((res["exceptions"], res["total"]["trigger_checked"], res["total"]["trigger_failed"], res["total"]["trigger_not_checked"]), ([], 0, 0, 1))
        self.assertIn("checked on 0, failed on 0, not checked on 1", report(res))

    def test_invalid_event(self):
        e = event(1, "bitcoin", "cardano", "BTC", 1000, 10, 5, status=INVALID)
        paid = flows.build([e], {txid(1): reward(BTC, 10, network=5)}, CTX)
        self.assertEqual((kinds(paid), paid["total"]["events_measured"], paid["total"]["invalid_not_read"]), (["INVALID EVENT PAID"], 0, 0))
        unread = flows.build([e], {}, CTX)
        self.assertEqual((unread["total"]["events_invalid"], unread["total"]["invalid_not_read"]), (1, 1))
        self.assertIn("1 invalid (1 of them not read)", report(unread))

    def test_a_seized_event_has_its_own_state(self):
        ev = [event(1, "bitcoin", "cardano", "BTC", 1000, 10, 5, status=SEIZED), event(2, "bitcoin", "cardano", "BTC", 500, 10, 5), event(3, "bitcoin", "cardano", "BTC", 7, status=INVALID, spend=False)]
        rewards = {txid(i): reward(BTC, 10, network=5) for i in (1, 2)}
        res = flows.build(ev, rewards, CTX, TABLE)
        alone = flows.build(ev[1:], rewards, CTX, TABLE)
        for row in (res["traffic"]["bitcoin:btc"], res["chains"]["bitcoin"]["deposits"]["bitcoin:btc"], res["routes"]["bitcoin:btc", "bitcoin", "cardano"]):
            self.assertEqual({s: (row[s]["count"], row[s]["amount"]) for s in flows.STATES}, {"completed": (1, 500), "in_flight": (0, 0), "invalid": (1, 7), "seized": (1, 1000)})
        self.assertEqual({k: v for k, v in res["total"].items() if k != "events_seized"}, {k: v for k, v in alone["total"].items() if k != "events_seized"})     # in no earned sum
        self.assertEqual((res["total"]["events_seized"], res["total"]["events_invalid"], [m["id"] for m in res["measured"]]), (1, 1, [2]))
        out = flows.to_json(res, META, TABLE)
        self.assertEqual((out["event_counts"], out["measured_events"]), ({"completed": 1, "invalid": 1, "seized": 1}, [[2, 2]]))
        self.assertEqual([(x["id"], x["status"], x["known_status"], x["reason"], x["from"], x["to"], x["asset"], x["amount"]) for x in out["events_with_own_status"]],
                         [(1, "Seized", True, SEIZED["reason"], "bitcoin", "cardano", "BTC", 1000), (3, "Invalid", True, "x", "bitcoin", "cardano", "BTC", 7)])
        self.assertEqual([(x["kind"], x["id"]) for x in res["exceptions"]], [("STOPPED EVENT PAID", 1)])
        text = report(res)
        self.assertIn(f'0.00001000 BTC: the Rosen API gives it the status Seized, in its words: "{SEIZED["reason"]}"\n', text)
        self.assertIn("  Seized: 1\n", text)
        self.assertIn("1 completed, 0 in flight, 1 invalid, 1 seized", text)
        self.assertNotIn("DOES NOT KNOW", text)
        unread = flows.build(ev[:1], {}, CTX)
        self.assertEqual((unread["total"]["seized_not_read"], unread["total"]["events_not_read"]), (1, 0))
        self.assertIn("1 seized (1 of them not read)", report(unread))

    def test_a_status_nobody_has_seen_gets_a_line_under_its_word(self):
        ev = [event(1, "bitcoin", "cardano", "BTC", 1000, 10, 2000, status=HALTED), event(2, "bitcoin", "cardano", "BTC", 500, 10, 5), event(3, "ergo", "cardano", "ERG", 5, status="processing", spend=False)]
        res = flows.build(ev, {txid(2): reward(BTC, 10, network=5)}, CTX, TABLE)
        out = flows.to_json(res, META, TABLE)
        t = out["total"]["traffic"]
        self.assertEqual(t["count"], {"completed": 1, "in_flight": 1, "invalid": 0, "seized": 0, "status Halted": 1})
        self.assertEqual(out["chains"]["ergo"]["deposits"]["count"], {"completed": 0, "in_flight": 1, "invalid": 0, "seized": 0})
        self.assertEqual(t["by_asset"]["bitcoin:btc"]["status Halted"]["amount"], 1000)
        self.assertEqual(out["total"]["earned"]["events_other_status"], {"Halted": {"events": 1, "not_read": 1}})
        self.assertFalse(out["events_with_own_status"][0]["known_status"])
        text = report(res)
        for words in ("Halted: 1. THIS MONITOR DOES NOT KNOW THIS STATUS", "1 completed, 1 in flight, 0 invalid, 0 seized, 1 status Halted",
                      'gives it the status Halted, in its words: "a word nobody has seen yet"', "1 status Halted (1 of them not read)"):
            self.assertIn(words, text)

    def test_every_word_for_a_transfer_on_its_way_is_in_flight(self):
        for word in events.IN_FLIGHT:
            with self.subTest(word):
                e = event(1, "bitcoin", "cardano", "BTC", 1000, 10, 5, status=word, spend=False)
                self.assertEqual(flows.event_state(e), "in_flight")
                res = flows.build([e], {}, CTX, TABLE)
                self.assertEqual((res["counts"], res["own_status"]), ({"in_flight": 1}, []))
                self.assertEqual(flows.taken_out(e), "the Rosen API shows it as not completed, without a reward transaction")

    def test_a_word_for_a_stopped_event_is_a_status_of_its_own(self):
        for word in events.STOPPED:
            with self.subTest(word):
                ev = [event(1, "bitcoin", "cardano", "BTC", 1000, 10, 5, status=word), event(2, "bitcoin", "cardano", "BTC", 500, 10, 5),
                      event(3, "bitcoin", "cardano", "BTC", 7, status="CREATED", spend=False)]
                self.assertEqual(flows.event_state(ev[0]), f"status {word}")
                res = flows.build(ev, {txid(i): reward(BTC, 10, network=5) for i in (1, 2)}, CTX, TABLE)
                out = flows.to_json(res, META, TABLE)
                row = out["total"]["traffic"]["by_asset"]["bitcoin:btc"]
                self.assertEqual({s: (row[s]["count"], row[s]["amount"]) for s in flows.STATES + [f"status {word}"]},
                                 {"completed": (1, 500), "in_flight": (1, 7), "invalid": (0, 0), "seized": (0, 0), f"status {word}": (1, 1000)})
                self.assertEqual(out["measured_events"], [[2, 2]])       # in no earned sum
                self.assertEqual([(x["id"], x["status"], x["known_status"], x["reason"]) for x in out["events_with_own_status"]], [(1, word, False, None)])
                self.assertEqual(out["total"]["earned"]["events_other_status"], {word: {"events": 1, "not_read": 0}})
                self.assertIn(f"BTC: the Rosen API gives it the status {word}, without a reason", report(res))
                self.assertEqual(flows.taken_out(ev[0]), f"the Rosen API gives it the status {word}")

    def test_rows_of_the_list_of_2026_12_28(self):
        """Two transfers on their way, as the API gave them at 14:03 UTC, the first day of the new words."""
        with open(os.path.join(FIX, "events-2026-12-28.json")) as f:
            rows = json.load(f)
        self.assertEqual([(e["id"], e["status"]) for e in rows], [(6203, "PAYMENT_SIGNING"), (6205, "CREATED")])
        res = flows.build(rows, {}, CTX)
        self.assertEqual((res["counts"], res["own_status"]), ({"in_flight": 2}, []))
        old = flows.build([e | {"status": "processing"} for e in rows], {}, CTX)
        self.assertEqual(flows.to_json(res, META, None), flows.to_json(old, META, None))
        rows[0]["status"] = "PAYMENT_LOST"
        with self.assertRaisesRegex(BadReply, "event 6203: unknown status PAYMENT_LOST"):
            flows.build(rows, {}, CTX)

    def test_a_word_from_outside_cannot_pass_for_a_known_state(self):
        state = lambda s: flows.event_state(event(1, "ergo", "cardano", "ERG", 1, status=s))
        self.assertEqual([state({"status": w, "reason": "x"}) for w in ("COMPLETED", "completed", "processing", "in_flight", "values", "first")],
                         ["status COMPLETED", "status completed", "status processing", "status in_flight", "status values", "status first"])
        self.assertEqual([flows.stopped(state(x)) for x in (INVALID, SEIZED, HALTED, "COMPLETED", "processing")], [True, True, True, False, False])
        for bad in ("Seized", "odd", "", None, 5, [], {}, {"reason": "x"}, {"status": "Seized"}, {"status": "", "reason": "x"}, {"status": "Seized", "reason": " "},
                    {"status": 5, "reason": "x"}, {"status": "Seized", "reason": ["x"]}):
            with self.subTest(bad), self.assertRaises(BadReply):
                state(bad)

    def test_several_watcher_contracts(self):
        tx = reward(BTC, 10, network=5, extra=[box("Q" * 200, 1, ("rwt", 1))])
        self.assertEqual(kinds(self.one(tx, route=("bitcoin", "cardano", "BTC"))), ["SEVERAL WATCHER CONTRACTS"])

    def test_no_reward_paid(self):
        self.assertEqual(kinds(self.one(reward(BTC, 10, 0, 0, 5), route=("bitcoin", "cardano", "BTC"))), ["NO REWARD PAID"])

    def test_erg_gain_of_watchers_is_a_fee_share(self):
        tx = erg_reward(985, wallet=8, network=5)
        tx["outputs"][0]["value"] += 2
        self.assertEqual(flows.group_reward(tx, event(1, "cardano", "ergo", "ERG", 1000, 10, 5, to_address=USER), CTX, "erg")["fees"],
                         {"bridge_fee_wallet": 8, "fee_receivers": 0, "watchers": 2, "network_fee_wallet": 5})

    def test_fees_equal_to_the_amount_are_not_above_it(self):
        self.assertFalse(flows.over_amount(event(1, "bitcoin", "cardano", "BTC", 15, 10, 5)))
        self.assertTrue(flows.over_amount(event(1, "bitcoin", "cardano", "BTC", 14, 10, 5)))

    def test_only_completed_events_have_a_value(self):
        ev = [event(1, "bitcoin", "ergo", "BTC", 10 ** 8), event(2, "bitcoin", "ergo", "BTC", 10 ** 8, status="processing", spend=False),
              event(3, "bitcoin", "ergo", "BTC", 10 ** 8, status=INVALID, spend=False)]
        out = flows.to_json(flows.build(ev, {}, CTX, TABLE), META, TABLE)
        for side in (out["chains"]["bitcoin"]["deposits"], out["total"]["traffic"]):
            self.assertEqual(sums(side["value_completed"]), (5000050, 1, 0, 0))

    def test_total_traffic_holds_each_event_once(self):
        ev = [event(1, "bitcoin", "ergo", "BTC", 100), event(2, "ergo", "bitcoin", "BTC", 20),
              event(3, "ergo", "cardano", "RSN", 1, 10, 5, status=INVALID, spend=False)]
        out = flows.to_json(flows.build(ev, {}, CTX), META, None)
        t = out["total"]["traffic"]
        self.assertEqual((t["count"], t["by_asset"]["bitcoin:btc"]["completed"]["amount"]), ({"completed": 2, "in_flight": 0, "invalid": 1, "seized": 0}, 120))
        self.assertEqual(t["by_asset"]["ergo:" + CTX["rsn"]]["fees_over_amount"]["invalid"]["count"], 1)
        self.assertTrue(any("(0 completed, 0 in flight, 1 invalid, 0 seized)" in line for line in out["read_me"]))

    def test_name_from_reward_needs_matching_amounts(self):
        e = event(1, "cardano", "bitcoin", "ADA", 1000, 10, 5)
        e["lockToken"] = e["originalToken"] = None
        junk = "cd" * 32
        res = flows.build([e], {txid(1): reward(junk, 11, network=5, names={junk: ("JUNK", 0)})}, CTX)
        self.assertEqual(list(res["assets"]), ["unidentified"])
        self.assertEqual(kinds(res), ["UNPLACED OUTPUT", "UNPLACED OUTPUT", "FEE CHARGED NOT EQUAL TO FEE PAID"])
        self.assertEqual(res["exceptions"][0]["tokens"][0]["amount"], 11)
        # the payout alone is enough: amount less the fees paid, as in event 1049
        e = e | {"toChain": "ergo", "toAddress": USER}
        res = flows.build([e], {txid(1): reward(junk, 11, network=5, extra=[box(USER, 1, (junk, 984))], names={junk: ("OLD", 0)})}, CTX)
        self.assertEqual([a["name"] for a in res["assets"].values()], ["OLD (not in release 7.2.0)"])


class Inputs(unittest.TestCase):
    def test_wallet_roles_do_not_depend_on_order(self):
        with open(os.path.join(flows.ROOT, "wallets.json")) as f:
            doc = json.load(f)
        with tempfile.TemporaryDirectory() as d:
            os.symlink(os.path.join(flows.ROOT, "reference"), os.path.join(d, "reference"))

            def load(wallets):
                with open(os.path.join(d, "wallets.json"), "w") as f:
                    json.dump({"wallets": wallets}, f)
                return flows.load_context(d)
            fee = [w for w in doc["wallets"] if w["role"] == "fee"]
            rest = [w for w in doc["wallets"] if w["role"] != "fee"]
            for rows in (fee, fee[::-1], fee[1:] + fee[:1]):
                c = load(rows + rest)
                self.assertEqual((c["bridge_fee"], c["guards"], c["network_fee"]),
                                 (flows.BRIDGE_FEE_WALLET, flows.GUARDS_WALLET, flows.NETWORK_FEE_WALLET))
            for rows in (fee[:2], fee[:2] + [fee[2] | {"address": RECEIVER}], fee + [fee[2] | {"address": RECEIVER}]):
                with self.assertRaisesRegex(BadReply, "fee wallets"):
                    load(rows + rest)
        # the fixture transaction pays each wallet what its role gets
        e, tx = fixture("firo_reward.json")
        pays = {o["address"]: o["assets"] for o in flows.expand(tx)["outputs"]}
        firo = CTX["assets"][("firo", "firo")]["ergo_id"]
        self.assertEqual(pays[flows.NETWORK_FEE_WALLET], [(firo, int(e["networkFee"]))])
        self.assertEqual([t for t, _ in pays[flows.GUARDS_WALLET]], [CTX["ersn"]])
        self.assertGreater(dict(pays[flows.BRIDGE_FEE_WALLET])[firo], int(e["bridgeFee"]) // 2)

    def test_repeated_event_id(self):
        ev = [event(1, "bitcoin", "ergo", "BTC", 1), event(2, "bitcoin", "ergo", "BTC", 1)]
        window = {"read_from": "", "read_to": "", "total": "2"}
        with mock.patch.object(flows.shared, "CACHE", __file__), mock.patch.object(flows.shared, "read_window", lambda: window), \
                mock.patch.object(flows.shared, "load_events", lambda **k: ev):
            self.assertEqual(flows.load_events()[1]["events"], 2)
            ev[1]["eventId"] = ev[0]["eventId"]
            with self.assertRaisesRegex(BadReply, "repeated event id"):
                flows.load_events()


def json_with(doc, spans):
    return doc | {"measured_events": spans}


class Main(unittest.TestCase):
    """The command itself, on two events, with every path in a temporary folder."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name
        self.out, self.csv = os.path.join(d.name, "out.json"), os.path.join(d.name, "events.csv")
        self.events = [event(1, "bitcoin", "cardano", "BTC", 1000, 10, 5), event(2, "bitcoin", "cardano", "BTC", 1000, 10, 5)]
        tx = reward(BTC, 10, network=5)
        records = [{"id": txid(i), "inputs": [b | {"assets": [list(x) for x in b["assets"]]} for b in tx["inputs"]],
                    "outputs": [b | {"assets": [list(x) for x in b["assets"]]} for b in tx["outputs"]]} for i in (1, 2)]
        self.rewards = os.path.join(d.name, "rewards.jsonl")
        self.write_rewards(records)
        self.records = records
        for name, value in (("REWARDS", self.rewards), ("PRICE_TABLE", os.path.join(FIX, "prices-daily.json")),
                            ("load_events", lambda refresh=False: (self.events, META["sources"]["events"])), ("check_bitcoin", lambda res: [("x", 1, 1)])):
            p = mock.patch.object(flows, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write_rewards(self, records):
        with open(self.rewards, "w") as f:
            f.writelines(json.dumps(r) + "\n" for r in records)

    def run_main(self, *args):
        with redirect_stdout(io.StringIO()) as text:
            code = flows.main(["--out", self.out, "--events-csv", self.csv, *args])
        return code, text.getvalue()

    def content(self):
        with open(self.out) as f:
            return json.load(f)

    def test_missing_reference_writes_nothing(self):
        ledger = ("--check", "--ada-ledger", os.path.join(self.dir, "no-such-file"))
        with open(self.out, "w") as f:
            f.write('{"old": 1}')
        code, text = self.run_main(*ledger)
        self.assertEqual((code, self.content(), os.path.exists(self.csv)), (1, {"old": 1}, False))
        self.assertIn("ada: reference file missing, NOT COMPARED", text)
        with mock.patch.object(flows, "check_ada", lambda res, path: (1, 1, [])):
            self.assertEqual(self.run_main(*ledger, "--allow-fewer")[0], 0)
        self.assertEqual(self.content()["total"]["earned"]["events_measured"], 2)

    def test_the_ada_ledger_is_compared_only_when_it_is_named(self):
        def refuse(*a):
            raise AssertionError("compared without a file")
        with mock.patch.object(flows, "check_ada", refuse):
            for args in (["--check"], []):
                code, text = self.run_main(*args)
                self.assertEqual(code, 0)
                self.assertNotRegex(text, r"(?m)^  ada:")
        self.assertIn("bitcoin ok", self.run_main("--check")[1])
        path = os.path.join(self.dir, "ledger.csv")
        with open(path, "w") as f:
            f.write("event_id\nnot-measured-here\n")
        code, text = self.run_main("--check", "--ada-ledger", path)
        self.assertEqual(code, 0)
        self.assertIn("  ada: 0 of 1 reference events measured here, 0 differences []", text)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()) as err:
            self.run_main("--ada-ledger", path)
        self.assertIn("--ada-ledger needs --check", err.getvalue())

    def test_fewer_measured_events_do_not_replace_the_file(self):
        self.assertEqual(self.run_main()[0], 0)
        self.write_rewards(self.records[:1])
        code, text = self.run_main()
        self.assertEqual((code, self.content()["total"]["earned"]["events_measured"]), (1, 2))
        self.assertIn("REFUSED: 1 events measured, the existing file has 2", text)
        self.assertEqual(self.run_main("--allow-fewer")[0], 0)
        self.assertEqual(self.content()["total"]["earned"]["events_measured"], 1)

    def test_a_fall_in_the_count_that_the_event_list_explains(self):
        self.assertEqual(self.run_main()[0], 0)
        self.events[0]["status"] = SEIZED
        code, text = self.run_main()
        self.assertEqual((code, self.content()["measured_events"]), (0, [[2, 2]]))
        self.assertIn("1 event of the existing file no longer measured, by the event list itself: event 1: the Rosen API gives it the status Seized", text)
        self.assertNotIn("REFUSED", text)
        self.assertNotIn("no longer measured", self.run_main()[1])      # told once

    def test_an_explained_event_does_not_cover_a_failed_read(self):
        self.assertEqual(self.run_main()[0], 0)
        before = self.content()
        self.events[0]["status"] = SEIZED
        self.write_rewards(self.records[:1])        # and the record of event 2 is lost
        code, text = self.run_main()
        self.assertEqual((code, self.content()), (1, before))
        self.assertIn("Not accounted for: event 2, its reward transaction is not read", text)
        self.assertTrue(text.splitlines()[-1].startswith("NOT READ IN FULL: reward transactions read: 1 of 2; "))
        # a new event makes the count whole again and hides nothing
        self.events[0]["status"] = "COMPLETED"
        self.events.append(event(3, "bitcoin", "cardano", "BTC", 1000, 10, 5))
        self.write_rewards([self.records[0], self.records[1] | {"id": txid(3)}])
        code, text = self.run_main()
        self.assertEqual((code, self.content()), (1, before))
        self.assertIn("Not accounted for: event 2, ", text)

    def test_what_accounts_for_a_missing_event(self):
        for change, code in (({"status": SEIZED}, 0), ({"status": INVALID}, 0), ({"status": HALTED, "spendTxId": None}, 0), ({"status": "processing", "spendTxId": None}, 0),
                             ({"status": "processing"}, 1), ({"spendTxId": None}, 1), ({"spendTxId": txid(9)}, 1), ({"spendTxId": txid(2)}, 1), (None, 1)):
            with self.subTest(change):
                self.events[:] = [event(i, "bitcoin", "cardano", "BTC", 1000, 10, 5) for i in (1, 2)]
                self.write_rewards(self.records)
                self.assertEqual(self.run_main("--allow-fewer")[0], 0)
                if change is None:
                    del self.events[0]
                elif "status" in change or change["spendTxId"] != txid(2):
                    self.events[0].update(change)
                else:
                    self.events[1].update(spendTxId=txid(1))        # counts for event 1 alone now
                if change == {"status": "processing"}:
                    self.write_rewards(self.records[1:])
                self.assertEqual(self.run_main()[0], code)

    def without_ids(self, **earned):
        """The existing file as the version before `measured_events` wrote it."""
        doc = self.content()
        for k in ("measured_events", "events_with_own_status"):
            del doc[k]
        doc["total"]["earned"].update(earned)
        for r in doc["routes"]:
            del r["seized"]
        with open(self.out, "w") as f:
            json.dump(doc, f)
        return doc

    def test_a_file_that_does_not_name_its_events(self):
        old = event(3, "bitcoin", "cardano", "BTC", 1000, 10, 5, status=INVALID)
        for n, (extra, seized, records, earned, code) in enumerate((
                ([], [0], self.records, {}, 0),                             # the one event stopped since then, on a route that had none
                ([], [0], self.records[:1], {}, 1),                         # and one record is lost
                ([], [], self.records[:1], {}, 1),
                ([], [0], self.records, {"events_measured": 3}, 1),         # two are missing, one is accounted for
                ([], [0], self.records, {"events_not_read": 1}, 1),         # the file was not whole itself
                ([old], [0], self.records, {}, 1))):                        # the route had a stopped event already: which one is new is not known
            with self.subTest(n):
                self.events[:] = [event(i, "bitcoin", "cardano", "BTC", 1000, 10, 5) for i in (1, 2)] + extra
                self.write_rewards(self.records + [self.records[0] | {"id": txid(3)}] * bool(extra))
                self.assertEqual(self.run_main("--allow-fewer")[0], 0)
                before = self.without_ids(**earned)
                for i in seized:
                    self.events[i]["status"] = SEIZED
                self.write_rewards(records + [self.records[0] | {"id": txid(3)}] * bool(extra))
                got, text = self.run_main()
                self.assertEqual(got, code, text)
                if code:
                    self.assertEqual(self.content(), before)
                    self.assertIn("REFUSED: ", text)
                else:
                    self.assertIn("event 1: the Rosen API gives it the status Seized", text)

    def test_new_events_do_not_hide_an_unread_one_from_a_file_without_ids(self):
        self.assertEqual(self.run_main()[0], 0)
        before = self.without_ids()
        more = [self.records[0] | {"id": txid(i)} for i in (3, 4)]
        self.events += [event(i, "bitcoin", "cardano", "BTC", 1000, 10, 5) for i in (3, 4)]
        self.write_rewards(self.records[1:] + more)         # the record of event 1 is lost, two new ones are read: more than before
        code, text = self.run_main()
        self.assertEqual((code, self.content()), (1, before))
        self.assertIn("Not accounted for: 1 reward transaction is not read, and the existing file, which had all, does not name its events", text)
        self.assertTrue(text.splitlines()[-1].startswith("NOT READ IN FULL: reward transactions read: 3 of 4; "))
        self.write_rewards(self.records + more)             # one good reading later
        self.assertEqual((self.run_main()[0], self.content()["measured_events"]), (0, [[1, 4]]))

    def test_a_file_without_ids_that_was_not_whole_goes_on(self):
        self.write_rewards(self.records[:1])
        self.assertEqual(self.run_main()[0], 0)
        self.without_ids()
        self.events.append(event(3, "bitcoin", "cardano", "BTC", 1000, 10, 5))
        self.write_rewards(self.records)
        self.assertEqual((self.run_main()[0], self.content()["measured_events"]), (0, [[1, 2]]))

    def in_the_summary(self, text):
        """What the summary of checks.run shows of a step that ended with exit 1."""
        return run.brief(f"traffic: it ended with exit 1 and gave no result: {run.last_words(text)}")

    def test_the_run_summary_names_a_status_that_cannot_be_used(self):
        for status, words in (("Halted", "NOT READ: event 1: unknown status Halted. Nothing written."),
                              ({"status": "Seized", "reason": " "}, "NOT READ: event 1: unknown status, the Rosen API gives it the status Seized, without a reason. Nothing written."),
                              ({"reason": "of the API"}, "NOT READ: event 1: unknown status, the Rosen API gives it a status without a name. Nothing written.")):
            with self.subTest(status):
                self.events[0]["status"] = status
                code, text = self.run_main()
                self.assertEqual((code, os.path.exists(self.out)), (1, False))
                self.assertTrue(self.in_the_summary(text).endswith(words), self.in_the_summary(text))

    def test_the_run_summary_names_an_event_that_left_the_list_and_the_way_out(self):
        command = "To accept: python3 -B -m checks.flows --allow-fewer"
        self.assertEqual(self.run_main()[0], 0)
        gone = self.events.pop(0)
        code, text = self.run_main()
        self.assertEqual(code, 1)
        self.assertTrue(self.in_the_summary(text).endswith(f"NOT READ, missing now: event 1, not in the event list. {command}"))
        self.assertEqual(self.run_main("--allow-fewer")[0], 0)
        # the longest reasons still leave room for the command
        self.events.insert(0, gone)
        self.assertEqual(self.run_main()[0], 0)
        self.events[1]["spendTxId"] = txid(1)       # event 2 now names the transaction of event 1
        self.assertIn(f"counts for another event. {command}", self.in_the_summary(self.run_main()[1]))
        self.without_ids(events_measured=9, events_not_read=1)
        self.assertTrue(self.in_the_summary(self.run_main()[1]).endswith(command))

    def test_a_damaged_file_is_named_and_not_replaced(self):
        self.assertEqual(self.run_main()[0], 0)
        with open(self.out) as f:
            whole = f.read()
        for bad in (whole[:1000], "", "[]", "{}", whole.replace('"events_measured": 2', '"events_measured": "2"')):
            with self.subTest(bad[:20]):
                with open(self.out, "w") as f:
                    f.write(bad)
                self.write_rewards(self.records[:1])
                code, text = self.run_main()
                with open(self.out) as f:
                    self.assertEqual((code, f.read()), (1, bad))
                self.assertIn("REFUSED: the existing file cannot be used", text)
                said = self.in_the_summary(text)
                self.assertIn("NOT READ: the existing traffic file ", said)
                self.assertIn("To replace it: python3 -B -m checks.flows --allow-fewer", said)
                self.assertEqual((self.run_main("--allow-fewer")[0], self.content()["measured_events"]), (0, [[1, 1]]))

    def test_a_list_of_measured_events_that_does_not_fit(self):
        for bad in ([[1, 1]], [[1]], "x", [["1", 2]], 5):
            self.assertEqual(self.run_main("--allow-fewer")[0], 0)
            with open(self.out, "w") as f:
                json.dump(json_with(self.out_doc(), bad), f)
            code, text = self.run_main()
            self.assertEqual(code, 1, bad)
            self.assertIn("does not fit its count", text)

    def out_doc(self):
        res = flows.build(self.events, {r["id"]: flows.expand(r) for r in self.records}, CTX)
        return flows.to_json(res, META, None)

    def catch_up(self, *args):
        """One reading run with a stand-in for the explorer. -> (exit code, text, ids asked)"""
        with open(os.path.join(FIX, "bitcoin_reward_node.json")) as f:
            t = flows.from_node(json.load(f)["reply"])
        asked = []

        def transport(url, *a):
            asked.append(url.rsplit("/", 1)[1])
            return 200, json.dumps(t | {"id": asked[-1]}).encode()
        with mock.patch.object(_http, "_transport", transport), mock.patch.object(_http, "_sleep", lambda s: None):
            return (*self.run_main("--backfill", *args), asked)

    def test_an_empty_cache_fills_up_over_a_number_of_runs(self):
        self.assertEqual(self.run_main()[0], 0)
        with open(self.out) as f:
            before = f.read()
        self.write_rewards([])
        code, text, asked = self.catch_up("--fetch", str(_http.TRIES))
        self.assertEqual((code, asked), (1, [txid(2)]))         # the newest first
        self.assertEqual(text.splitlines()[-1][:49], "NOT READ IN FULL: reward transactions read: 1 of ")
        with open(self.out) as f:
            self.assertEqual(f.read(), before)
        code, text, asked = self.catch_up("--fetch", str(_http.TRIES))
        self.assertEqual((code, asked), (0, [txid(1)]), text)
        self.assertIn("reward transactions read: 2 of 2", text)
        self.assertEqual(self.catch_up("--fetch", "50")[2], [])

    def test_what_was_read_is_kept_when_the_prices_are_behind(self):
        self.write_rewards([])
        self.events[:] = [event(1, "bitcoin", "cardano", "BTC", 1000, 10, 5), event(10, "bitcoin", "cardano", "BTC", 1000, 10, 5)]
        code, text, asked = self.catch_up("--fetch", str(_http.TRIES))
        self.assertEqual((code, asked, os.path.exists(self.out)), (1, [txid(10)], False))
        self.assertIn("TABLE BEHIND by 4 days", text)
        self.assertIn("Reward transactions read: 1 of 2", text)
        self.assertEqual(self.catch_up("--fetch", str(_http.TRIES))[2], [txid(1)])

    def test_no_event_snapshot(self):
        with mock.patch.object(flows, "load_events", REAL_LOAD_EVENTS), mock.patch.object(flows.shared, "CACHE", os.path.join(self.dir, "all.json")):
            code, text = self.run_main()
        self.assertEqual((code, os.path.exists(self.out)), (1, False))
        self.assertIn("no event snapshot", text)
        self.assertIn("run with --refresh-events. Nothing written", text)

    def test_price_history_without_the_event_list_names_a_command_that_exists(self):
        def refuse(*a):
            raise AssertionError("network call")
        with mock.patch.object(flows, "load_events", REAL_LOAD_EVENTS), mock.patch.object(flows.shared, "CACHE", os.path.join(self.dir, "all.json")), \
                mock.patch.object(_http, "_transport", refuse), redirect_stdout(io.StringIO()) as text:
            self.assertEqual(price_history.main(["--dry-run"]), 1)
        self.assertIn("run python3 -B -m checks.payouts first. Nothing written", text.getvalue())
        self.assertNotIn("--refresh-events", text.getvalue())

    def test_missing_or_broken_price_table(self):
        path = os.path.join(self.dir, "prices-daily.json")
        with mock.patch.object(flows, "PRICE_TABLE", path):
            for content, says in ((None, "no price table at"), ("{", "cannot be read"), ('{"prices": {}}', "cannot be read"),
                                  ('{"assets": {"a": {}}, "no_price": {}, "prices": {"a": {"2026-01-01": 1.5}}}', "price 1.5"),
                                  ('{"assets": {"a": {}}, "no_price": {}, "prices": {"a": {"2026-01-01": "0"}}}', "price '0'")):
                if content:
                    with open(path, "w") as f:
                        f.write(content)
                code, text = self.run_main()
                self.assertEqual((code, os.path.exists(self.out), os.path.exists(self.csv)), (1, False, False))
                self.assertIn(says, text)
                self.assertIn("Nothing written", text)
                self.assertNotIn("$", text)

    def test_price_table_behind(self):
        """The fixture table ends on 2023-11-20, event 1 is of 2023-11-15."""
        def run(n, *args):
            self.events[:] = [event(1, "bitcoin", "cardano", "BTC", 1000, 10, 5), event(n, "bitcoin", "cardano", "BTC", 1000, 10, 5)]
            code, text = self.run_main("--allow-fewer", *args)
            p = self.content()["prices"] if os.path.exists(self.out) else {}
            return code, text, [p.get(k) for k in ("table_last_day", "newest_event_day", "table_behind", "days_behind")]
        code, text, fields = run(10)
        self.assertEqual((code, os.path.exists(self.out), os.path.exists(self.csv)), (1, False, False))
        self.assertIn("Price table ends 2023-11-20; newest event 2023-11-24: TABLE BEHIND by 4 days, run python3 -B -m tools.price_history. Nothing written", text)
        self.assertNotIn("$", text)
        code, text, fields = run(10, "--allow-table-behind")
        self.assertEqual((code, fields), (0, ["2023-11-20", "2023-11-24", True, 4]))
        self.assertIn("TABLE BEHIND by 4 days", text)
        for n, behind in ((9, 3), (7, 1), (6, 0), (2, 0)):
            code, text, fields = run(n)
            self.assertEqual((code, fields[2:], "TABLE BEHIND" in text), (0, [behind > 0, behind], behind > 0))
            self.assertIn("Price table ends 2023-11-20; newest event ", text)
        self.assertEqual([(x["name"], x["last_day"]) for x in self.content()["prices"]["feeds_ended"]],
                         [("DOGE", "2023-11-15"), ("RSN", "2023-11-15"), ("ETH", "2023-11-16")])

    def test_no_network(self):
        def refuse(*a):
            raise AssertionError("network call")
        with mock.patch.object(_http, "_transport", refuse):
            self.assertEqual(self.run_main("--check")[0], 0)

    def test_node_option(self):
        """The node reads what is missing and what the trigger check lacks; the output says where the records came from."""
        with open(os.path.join(FIX, "bitcoin_reward_node.json")) as f:
            tx = json.load(f)["reply"]
        asked = []

        def transport(url, *a):
            asked.append(url)
            return 200, json.dumps(Node.INFO | Node.HEIGHTS if "byId" not in url else tx | {"id": url.rsplit("/", 1)[1]}).encode()
        self.write_rewards([self.records[0], flows.compact(flows.from_node(tx | {"id": txid(2)}), "2026-12-24T00:00:00Z")])
        with mock.patch.object(_http, "_transport", transport), mock.patch.object(_http, "_sleep", lambda s: None), mock.patch.dict(_http.SLOW_HOSTS):
            code, text = self.run_main("--node", "http://localhost:9053", "--fetch", "50", "--backfill")
        self.assertEqual((code, [u.rsplit("/", 1)[1] for u in asked]), (0, ["info", "indexedHeight", txid(1)]))  # event 1 lacks the origins, event 2 has them
        self.assertIn("2 read, 1 from the explorer, 1 from the node", text)
        self.assertIn("Ergo node 9.9.9, mainnet, indexed height 1000, full height 1000", text)
        r = self.content()["sources"]["rewards"]
        self.assertEqual((r["by_source"], [x["network"] for x in r["node_reads"]], "version" in r["node_reads"][0]), ({"explorer": 1, "node": 1}, ["mainnet"], False))
        self.assertEqual(self.content()["total"]["earned"]["trigger_not_checked"], 0)
        with open(self.out) as f:
            before = f.read()
        with mock.patch.object(_http, "_transport", lambda *a: (200, json.dumps(Node.INFO | Node.HEIGHTS | {"network": "testnet"}).encode())), \
                mock.patch.object(_http, "_sleep", lambda s: None), mock.patch.dict(_http.SLOW_HOSTS):
            code, text = self.run_main("--node", "http://localhost:9053", "--fetch", "50")
        with open(self.out) as f:
            self.assertEqual((code, f.read()), (1, before))
        self.assertIn("not mainnet. Nothing written", text)
        real = []

        def refuse(url, *a):
            real.append(url)
            raise AssertionError("network call")
        with mock.patch.object(_http, "_transport", refuse), mock.patch.object(_http, "_sleep", lambda s: None), mock.patch.dict(_http.SLOW_HOSTS):
            for args in (["--node", "http://10.0.0.1:9053", "--fetch", "5"], ["--node", "http://localhost:9053"]):
                with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                    self.run_main(*args)
        self.assertEqual(real, [])

    def test_record_without_a_source_came_from_the_explorer(self):
        self.assertFalse(any("source" in r for r in self.records))
        code, text = self.run_main()
        self.assertEqual((code, self.content()["sources"]["rewards"]["by_source"]), (0, {"explorer": 2}))
        self.assertIn("2 read, 2 from the explorer", text)

    def test_printed_paths_inside_the_repo_are_relative(self):
        self.assertEqual(flows.shown(flows.OUT), "state/traffic-by-chain.json")
        self.assertEqual(flows.shown("/elsewhere/out.json"), "/elsewhere/out.json")
        with mock.patch.object(flows, "ROOT", self.dir):
            code, text = self.run_main()
            self.assertEqual((code, text.splitlines()[-2:]), (0, ["written out.json", "written events.csv"]))
            self.write_rewards(self.records[:1])
            code, text = self.run_main()
        self.assertEqual((code, text.splitlines()[-2]), (1, "nothing written, out.json is as it was"))
        self.assertNotIn(self.dir, text)

    def test_event_files(self):
        self.events.append(event(3, "bitcoin", "cardano", "BTC", 1000, 10, 5, spend=False))
        every = os.path.join(self.dir, "all.csv")
        self.assertEqual(self.run_main("--all-events-csv", every)[0], 0)
        rows = {}
        for path in (self.csv, every):
            with open(path, newline="") as f:
                rows[path] = list(csv.DictReader(f))
        self.assertEqual((len(rows[self.csv]), len(rows[every])), (2, 3))
        pick = lambda r: (r["date"], r["amount"], r["price_usd"], r["price_day"], r["price_basis"], r["value_usd"])
        first = ("2023-11-15", "1000", "50000.5", "2023-11-15", "exact", "0.500005")
        self.assertEqual((pick(rows[self.csv][0]), pick(rows[every][0])), (first, first))
        self.assertEqual(pick(rows[every][2]), ("2023-11-17", "1000", "60000", "2023-11-16", "carried", "0.600000"))
        self.assertEqual((rows[every][0]["bridge_fee_usd"], rows[every][0]["network_fee_usd"]), ("0.005000", "0.002500"))


REAL_LOAD_EVENTS = flows.load_events


MIDNIGHT = 1700006400  # 2023-11-15 00:00:00 UTC


class Prices(unittest.TestCase):
    """Lookup in the daily table, and values from it."""

    def on(self, days, seconds=0, key="bitcoin:btc"):
        p = flows.price_on(TABLE, key, MIDNIGHT + days * 86400 + seconds)
        return p["price"], p["day"], p["basis"]

    def test_day_boundary(self):
        self.assertEqual(flows.iso(MIDNIGHT), "2023-11-15T00:00:00Z")
        self.assertEqual(self.on(0), ("50000.5", "2023-11-15", "exact"))
        self.assertEqual(self.on(0, 86399), ("50000.5", "2023-11-15", "exact"))
        self.assertEqual(self.on(1), ("60000", "2023-11-16", "exact"))

    def test_carry_and_its_limit(self):
        for days in (2, 3, 4):
            self.assertEqual(self.on(days), ("60000", "2023-11-16", "carried"))
        self.assertEqual(self.on(4, 86399)[2], "carried")
        self.assertEqual(self.on(5), ("0.1", "2023-11-20", "exact"))
        self.assertEqual(self.on(8, 86399)[2], "carried")
        self.assertEqual(self.on(9), (None, None, "unpriced"))

    def test_before_the_first_day_and_unknown_asset(self):
        none = (None, None, "unpriced")
        self.assertEqual(self.on(0, -1), none)  # a later price is never taken back
        self.assertEqual(self.on(0, key="ethereum:eth"), none)
        self.assertEqual(self.on(0, key="ergo:" + CTX["ersn"]), none)
        self.assertEqual(self.on(0, key="nobody:knows"), none)
        self.assertEqual(flows.price_on(None, "bitcoin:btc", MIDNIGHT)["basis"], "unpriced")

    def test_counts_and_sum(self):
        """Events on 15, 16, 17 (carried) and 24 November (unpriced); the event day decides, not one price for all."""
        ev = [event(i, "bitcoin", "ergo", "BTC", 10 ** 8, 10 ** 6, 10 ** 5, spend=False) for i in (1, 2, 3, 10)]
        res = flows.build(ev, {}, CTX, TABLE)
        t = flows.to_json(res, META, TABLE)["total"]["traffic"]
        self.assertEqual(sums(t["value_completed"]), (17000050, 2, 1, 1))
        self.assertEqual(t["value_completed"]["unpriced_events_by_asset"], {"BTC": 1})
        self.assertEqual(sums(t["bridge_fee_value_completed"]), (170001, 2, 1, 1))  # 1,700.005 dollars, half up
        self.assertEqual(sums(t["network_fee_value_completed"]), (17000, 2, 1, 1))
        self.assertIn("completed value at the price on the day of each transfer at least $170,000.50 (2 exact, 1 carried, 1 unpriced: BTC 1)", report(res, TABLE))

    def test_partial_sums_are_printed_as_at_least(self):
        """BTC has an unpriced event, RSN none, GIF no price at all: on the chain, route, asset, total and earned lines."""
        ev = ([event(i, "bitcoin", "cardano", "BTC", 10 ** 8, 10 ** 6, 10 ** 5) for i in (1, 10)]
              + [event(2, "ergo", "cardano", "RSN", 10 ** 6, 10 ** 4, 10 ** 3) | {"timestamp": MIDNIGHT}, event(3, "ergo", "cardano", "GIF", 500, 5, 2)])
        res = flows.build(ev, {txid(i): reward(BTC, 10 ** 6, network=10 ** 5) for i in (1, 10)}, CTX, TABLE)
        lines = [" ".join(x.split()) for x in report(res, TABLE).split("\n")]

        def line(start):
            return next(x for x in lines if x.startswith(start))
        self.assertIn(" at least $50,000.50 (1 exact, 0 carried, 1 unpriced)", line("* BTC"))
        self.assertIn(" at least $50,000.50 (1 exact, 0 carried, 1 unpriced)", line("BTC bitcoin -> cardano"))
        fees = lines[lines.index("=== fees charged per asset, completed events (Rosen event list)"):]
        btc, rsn, gif = (next(x for x in fees if x.startswith(name)) for name in ("BTC", "RSN", "GIF"))
        self.assertRegex(btc, r"bridge \S+ at least \$500\.01 .* network \S+ at least \$50\.00 ")
        self.assertIn("at least $500.01 (1 exact, 0 carried, 1 unpriced: BTC 1)", line("value bridge fee wallet:"))
        self.assertIn("at least $", line("bridge fees listed"))
        self.assertIn("$", rsn)
        self.assertNotIn("at least", rsn)
        self.assertNotIn("at least", line("* RSN") + line("RSN ergo -> cardano"))
        self.assertIn("not priced", gif)
        self.assertNotIn("at least", gif + line("* GIF"))

    def test_no_float_drift(self):
        """Ten times 0.1 dollars is one dollar; a value of 27 digits keeps every one."""
        ev = [event(6, "bitcoin", "ergo", "BTC", 10 ** 8, spend=False) | {"id": i, "eventId": str(i)} for i in range(10)]
        res = flows.build(ev, {}, CTX, TABLE)
        self.assertEqual(res["traffic"]["bitcoin:btc"]["values"]["amount"]["BTC"]["micros"], 1000000)
        amount, price = 123456789012345678901, "1234.567890123456789"
        self.assertEqual(flows.micros(amount, 9, price), int(Fraction(amount) * Fraction(price) / 1000 + Fraction(1, 2)))
        self.assertEqual([flows.micros(n, 6, "0.5") for n in (1, 2, 3)], [1, 1, 2])

    def test_earned_values(self):
        """Rewards and fees take the event day too. eRSN has no price and is not taken for RSN."""
        ersn = reward(BTC, 10 ** 6, network=10 ** 5)
        rsn = copy.deepcopy(ersn)
        for o in rsn["outputs"]:
            o["assets"] = [(CTX["rsn"] if t == CTX["ersn"] else t, n * 1000 if t == CTX["ersn"] else n) for t, n in o["assets"]]
        ev = [event(1, "bitcoin", "cardano", "BTC", 10 ** 8, 10 ** 6, 10 ** 5), event(2, "bitcoin", "cardano", "BTC", 10 ** 8, 10 ** 6, 10 ** 5)]
        t = flows.build(ev, {txid(1): rsn, txid(2): ersn}, CTX, TABLE)["total"]
        self.assertEqual(sums(t["rewards"]["RSN"]["value"]["watchers"]), (700, 1, 0, 0))  # 70 RSN at 0.1
        self.assertEqual(sums(t["rewards"]["eRSN"]["value"]["watchers"]), (None, 0, 0, 1))
        self.assertEqual((sums(t["value"]["rewards_guards"]), t["value"]["rewards_guards"]["unpriced_events_by_asset"]), ((300, 1, 0, 1), {"eRSN": 1}))
        self.assertEqual(sums(t["fees"]["bitcoin:btc"]["value"]["bridge_fee_wallet"]), (110001, 2, 0, 0))  # 500.005 + 600
        self.assertEqual(sums(t["value"]["network_fee_wallet"]), (11000, 2, 0, 0))
        unread = flows.build(ev, {}, CTX, TABLE)["total"]
        self.assertEqual((unread["value"], unread["fees"]["bitcoin:btc"]["value"]), (None, None))
        self.assertEqual(sums(t["fees"]["bitcoin:btc"]["value"]["bridge_fee_charged"]), (110001, 2, 0, 0))
        self.assertEqual(sums(t["value"]["network_fee_charged"]), (11000, 2, 0, 0))

    def test_earned_value_of_fee_receivers(self):
        """The Firo fixture: 2 x 1.81611145 FIRO to the receivers, 14.52889162 to the wallet, at a made-up 2 dollars."""
        e, tx = fixture("firo_reward.json")
        table = {"assets": {"firo:firo": {"name": "FIRO", "id": "coingecko:zcoin"}}, "no_price": {}, "prices": {"firo:firo": {flows.day(e["timestamp"]): "2"}}}
        t = flows.build([e], {e["spendTxId"]: flows.expand(tx)}, CTX, table)["total"]
        for v in (t["value"], t["fees"]["firo:firo"]["value"]):
            self.assertEqual((sums(v["fee_receivers"]), sums(v["bridge_fee_wallet"])), ((726, 1, 0, 0), (2906, 1, 0, 0)))

    def test_final_sum_is_integer_arithmetic(self):
        for micros, cents in ((4999, 0), (5000, 1), (90071992547409934999, 9007199254740993), (10 ** 40 + 4999, 10 ** 36), (10 ** 40 + 5000, 10 ** 36 + 1)):
            v = flows.value_block({"X": {"micros": micros, "exact": 1, "carried": 0, "unpriced": 0}})
            self.assertEqual(v["usd_cents"], cents)

    def test_minimum_and_what_the_reader_is_told(self):
        ev = [event(1, "bitcoin", "ergo", "BTC", 10 ** 8), event(2, "ergo", "cardano", "GIF", 500)]
        res = flows.build(ev, {}, CTX, TABLE)
        out = flows.to_json(res, META, TABLE)
        self.assertIs(out["total"]["traffic"]["value_completed"]["is_minimum"], True)
        self.assertNotIn("is_minimum", out["chains"]["bitcoin"]["deposits"]["value_completed"])
        text, told = report(res, TABLE), " ".join(out["read_me"])
        for where in (text, told):
            self.assertIn("The price is the source's point nearest 00:00 UTC at the START of that day, not a close and not an average.", where)
        for words in ("Traffic value is a minimum: events_unpriced are left out. Show the priced and unpriced counts beside it.", 'Show such a figure as "at least"',
                      "show no dollar figure as current", "not at what a sale of that size would have fetched", "up to about N/2 cents"):
            self.assertIn(words, told)
        self.assertNotIn("by a cent", told + flows.__doc__)
        self.assertIn("N/2 cents", flows.__doc__)

    def test_largest_events_and_price_sources(self):
        ev = [event(1, "bitcoin", "ergo", "BTC", 10 ** 7), event(2, "ergo", "cardano", "GIF", 500), event(3, "bitcoin", "ergo", "BTC", 10 ** 8, status=INVALID, spend=False),
              event(4, "ergo", "cardano", "RSN", 10 ** 9), event(5, "ergo", "cardano", "ERG", 10 ** 9), event(6, "handshake", "ergo", "HNS", 10 ** 6)]
        days = {flows.day(e["timestamp"]): "2" for e in ev}
        ids = {"bitcoin:btc": "coingecko:bitcoin", "ergo:" + CTX["rsn"]: "ergo:" + CTX["rsn"], "ergo:erg": "coingecko:ergo", "handshake:hns": "coingecko:handshake"}
        table = {"about": [], "assets": {k: {"name": k, "id": i} for k, i in ids.items()}, "no_price": {}, "prices": {k: days for k in ids}}
        res = flows.build(ev, {}, CTX, table)
        t = flows.to_json(res, META, table)["total"]["traffic"]
        self.assertEqual(list(t["usd_cents_by_price_source"].values()), [200, 20, 200, 200000000])
        self.assertEqual([(x["id"], x["asset"], x["amount"], x["usd_cents"], x["share_percent"]) for x in t["largest_events"]],
                         [(4, "RSN", "1,000,000.000", 200000000, "100.000"), (5, "ERG", "1.000000000", 200, "0.000"), (6, "HNS", "1.000000", 200, "0.000"),
                          (1, "BTC", "0.10000000", 20, "0.000")])
        self.assertEqual([x["price_source"] for x in t["largest_events"]], [flows.PRICE_GROUPS[i] for i in (3, 0, 2, 1)])
        self.assertIn("event 4 2023-11-18 1,000,000.000 RSN: $2,000,000.00, 100.000% of the total", report(res, table))
        many = flows.build([event(1, "bitcoin", "ergo", "BTC", i * 10 ** 7) | {"id": i, "eventId": str(i)} for i in range(1, 13)], {}, CTX, table)
        self.assertEqual(([x["id"] for x in flows.largest_events(many, table)], report(many, table).count("    event ")), (list(range(12, 2, -1)), 5))

    def test_fees_above_the_amount_have_no_value(self):
        res = flows.build([event(1, "bitcoin", "ergo", "BTC", 10 ** 8, 10 ** 9, spend=False)], {}, CTX, TABLE)
        t = flows.to_json(res, META, TABLE)["total"]["traffic"]
        self.assertEqual((sums(t["value_completed"]), sums(t["bridge_fee_value_completed"])), ((5000050, 1, 0, 0), (0, 0, 0, 0)))
        self.assertEqual((res["valued"][0]["value_usd"], res["valued"][0]["bridge_fee_usd"]), ("50000.500000", ""))


class PriceHistory(unittest.TestCase):
    """tools/price_history.py: the dump and the top-up."""
    BTC, D = "bitcoin:btc", 19676  # 2023-11-15
    WANTED = {"bitcoin:btc": ("BTC", 8, 19676)}

    def top_up(self, table, got, last=None, wanted=None, symbol="BTC", now="now", log=lambda s: None):
        asked = []

        def read(ident, first, last, decimals):
            asked.append((ident, first, last))
            return {d: (Decimal(p), 60) for d, p in got.items()}, symbol
        out = price_history.top_up(table, wanted or self.WANTED, last or self.D + 9, read, now, log=log)
        return (*out, asked)

    def test_dump_and_top_up_only_add(self):
        first, added, differ, asked = self.top_up(None, {self.D: "1.50", self.D + 2: "3E-9"})
        self.assertEqual((added, differ, asked), (2, [], [("coingecko:bitcoin", self.D - flows.CARRY_DAYS, self.D + 9)]))
        self.assertEqual(first["prices"][self.BTC], {"2023-11-15": "1.50", "2023-11-17": "0.000000003"})
        info = first["assets"][self.BTC]
        self.assertEqual((info["source"], info["id"], info["first_day"], info["last_day"], info["days_held"], info["days_missing_inside"], info["max_seconds_from_midnight"]),
                         ("defillama", "coingecko:bitcoin", "2023-11-15", "2023-11-17", 2, 1, 60))
        before = json.dumps(first)
        second, added, differ, _ = self.top_up(first, {self.D: "1.5", self.D + 1: "2", self.D + 2: "4", self.D + 3: "3"})
        self.assertEqual((added, differ), (2, [("BTC", "2023-11-17", "0.000000003", "4")]))  # 1.5 equals 1.50
        self.assertEqual(second["prices"][self.BTC], {"2023-11-15": "1.50", "2023-11-16": "2", "2023-11-17": "0.000000003", "2023-11-18": "3"})
        self.assertEqual(json.dumps(first), before)
        third, added, _, _ = self.top_up(second, {})  # the source went quiet: nothing is lost
        self.assertEqual((added, third["prices"]), (0, second["prices"]))

    def test_asset_without_a_price_is_named(self):
        table, added, _, _ = self.top_up(None, {})
        self.assertEqual((added, table["prices"], table["assets"], table["no_price"][self.BTC]["name"]), (0, {}, {}, "BTC"))
        table = self.top_up(table, {self.D: "1"})[0]
        self.assertEqual((table["no_price"], list(table["assets"])), ({}, [self.BTC]))

    def test_identifiers_are_not_mixed(self):
        table = self.top_up(None, {self.D: "1"})[0]
        table["assets"][self.BTC]["id"] = "coingecko:other"
        with self.assertRaisesRegex(BadReply, "not mixed"):
            self.top_up(table, {self.D + 1: "1"})

    def read(self, reply, first, last, decimals=8):
        calls = []

        def transport(url, body, headers, timeout):
            calls.append((url, headers))
            return 200, json.dumps(reply).encode()
        with mock.patch.object(_http, "_transport", transport), mock.patch.object(_http, "_sleep", lambda s: None):
            return price_history.read_days("coingecko:bitcoin", first, last, decimals), calls

    def test_points_go_to_the_nearest_midnight(self):
        points = [(-60, 1.25), (86400 + 21600, 2), (86400 + 7200, 3), (2 * 86400 + 21601, 4), (9 * 86400, 5)]
        reply = {"coins": {"coingecko:bitcoin": {"decimals": 8, "prices": [{"timestamp": MIDNIGHT + t, "price": p} for t, p in points]}}}
        got, calls = self.read(reply, self.D, self.D + 5)
        self.assertEqual(got, ({self.D: (Decimal("1.25"), 60), self.D + 1: (Decimal(3), 7200)}, None))  # the rest: too far, outside
        self.assertEqual(calls[0][1]["User-Agent"], "rosen-reserve-monitor/0")
        self.assertEqual(self.read({"coins": {}}, self.D, self.D)[0], ({}, None))
        self.assertEqual([("start=%d&span=%d&" % x) in c[0] for x, c in zip(((MIDNIGHT, 500), (MIDNIGHT + 500 * 86400, 1)), self.read({"coins": {}}, self.D, self.D + 500)[1])], [True, True])
        for bad in ({"decimals": 7}, {"prices": [{"timestamp": MIDNIGHT, "price": 0}]}, {"prices": [{"timestamp": MIDNIGHT, "price": -1}]}, {"symbol": 5}, {"prices": [{"timestamp": MIDNIGHT}]}):
            with self.assertRaises(BadReply):
                self.read({"coins": {"x": {"decimals": 8, "prices": [{"timestamp": MIDNIGHT, "price": 1}]} | bad}}, self.D, self.D)

    def days(self, *prices, start=0):
        return {self.D + start + i: str(p) for i, p in enumerate(prices)}

    def test_a_spike_is_suspect_and_never_stored(self):
        lines = []
        held = self.top_up(None, self.days(*[60000] * 5))[0]
        table, added, _, _ = self.top_up(held, self.days(*[60000] * 5, 6000000), log=lines.append)
        self.assertEqual((added, table["prices"], table["suspect"]), (0, held["prices"], {self.BTC: {"2023-11-20": {"price": "6000000", "median": "60000", "read_at": "now"}}}))
        self.assertTrue(any("SUSPECT 2023-11-20: 6000000" in x for x in lines))
        self.assertEqual(flows.price_on(table, self.BTC, MIDNIGHT + 5 * 86400), {"price": "60000", "day": "2023-11-19", "basis": "carried"})
        # later days at the old level: it stays suspect, with the time it was first read, and they are stored
        table, added, _, _ = self.top_up(table, self.days(*[60000] * 5, 6000000, 60000, 60000, 60000), now="later")
        self.assertEqual((added, list(table["suspect"][self.BTC]), table["suspect"][self.BTC]["2023-11-20"]["read_at"]), (3, ["2023-11-20"], "now"))
        self.assertNotIn("2023-11-20", table["prices"][self.BTC])
        for price, suspect in (("180000", False), ("180001", True), ("20000", False), ("19999", True)):  # three times is allowed
            self.assertEqual(bool(self.top_up(held, self.days(price, start=5))[0]["suspect"]), suspect, price)
        # two days around it are not enough to test
        self.assertEqual(self.top_up(None, self.days(1, 1, 100))[0]["suspect"], {})
        table["prices"][self.BTC]["2023-11-20"] = "1"
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "t.json"), "w") as f:
                json.dump(table, f)
            with self.assertRaisesRegex(BadReply, "suspect day is also held"):
                flows.load_price_table(os.path.join(d, "t.json"))

    def test_a_step_that_persists_is_stored_later(self):
        for old, new in ((1, 10), (10, 1), (7, 1)):
            series, table = [old] * 5, self.top_up(None, self.days(*[old] * 5))[0]
            for later in range(1, 5):   # the first day of the step passes once three days after it are known
                table = self.top_up(table, self.days(*series, *[new] * later))[0]
                self.assertIn("2023-11-20", table["prices"][self.BTC] if later == 4 else table["suspect"][self.BTC])
            for later in range(5, 8):
                table = self.top_up(table, self.days(*series, *[new] * later))[0]
            self.assertEqual((table["suspect"], len(table["prices"][self.BTC])), ({}, 12), (old, new))

    def test_history_of_another_coin_stops_the_run(self):
        held = self.top_up(None, self.days(*[60000] * 5))[0]
        with self.assertRaisesRegex(BadReply, "BTC: the source's history no longer matches the table"):
            self.top_up(held, self.days(*["0.05"] * 8))
        for prices, stops in (([72000] * 5, False), ([72001] * 5, True), ([1, 1, 60000, 60000], False), ([1, 1, 1, 60000, 60000], True), ([1, 1], False)):
            if stops:
                with self.assertRaises(BadReply):
                    self.top_up(held, self.days(*prices))
            else:
                self.assertEqual(self.top_up(held, self.days(*prices))[0]["prices"], held["prices"])

    def test_symbol_is_kept_and_may_not_change(self):
        held = self.top_up(None, self.days(1), symbol=None)[0]
        self.assertNotIn("symbol", held["assets"][self.BTC])
        held = self.top_up(held, self.days(1))[0]
        self.assertEqual(held["assets"][self.BTC]["symbol"], "BTC")
        self.assertEqual(self.top_up(held, {}, symbol=None)[0]["assets"][self.BTC]["symbol"], "BTC")
        with self.assertRaisesRegex(BadReply, "now calls coingecko:bitcoin OTHER, the table has BTC"):
            self.top_up(held, self.days(1, 1), symbol="OTHER")
        reply = {"coins": {"x": {"symbol": "BTC", "prices": [{"timestamp": MIDNIGHT, "price": 1}]}}}
        self.assertEqual(self.read(reply, self.D, self.D)[0][1], "BTC")

    def test_ended_feed_is_named(self):
        held = self.top_up(None, self.days(1, 1))[0]  # last day D + 1
        for last, ended in ((self.D + 4, False), (self.D + 5, True)):
            lines = []
            self.top_up(held, {}, last=last, log=lines.append)
            self.assertEqual(any("FEED ENDED 2023-11-16" in x for x in lines), ended)

    def test_main_takes_only_closed_days_writes_suspects_and_is_atomic(self):
        ev, asked = [event(1, "bitcoin", "ergo", "BTC", 5, spend=False)], []
        series = self.days(*[1] * 5)
        fail = {"at": None}

        def read(ident, first, last, decimals):
            asked.append(last)
            return ({d: (Decimal(p), 0) for d, p in series.items()}, "BTC") if ident == "coingecko:bitcoin" else ({}, None)
        with tempfile.TemporaryDirectory() as d:
            path, real, dump = os.path.join(d, "t.json"), price_history.top_up, json.dump

            def broken(obj, f, **k):
                if fail["at"]:
                    f.write('{"half')
                    raise OSError("disk full")
                dump(obj, f, **k)

            def run(now):
                asked.clear()
                with redirect_stdout(io.StringIO()) as text, mock.patch.object(flows, "clock", lambda: now):
                    code = price_history.main([])
                return code, text.getvalue()
            with mock.patch.object(flows, "PRICE_TABLE", path), mock.patch.object(flows, "load_events", lambda **k: (ev, {})), \
                    mock.patch.object(flows, "REWARDS", path + ".none"), \
                    mock.patch.object(price_history.json, "dump", broken), \
                    mock.patch.object(price_history, "top_up", lambda *a, **k: real(*a, read=read, log=lambda s: None, **k)):
                midnight = MIDNIGHT + 6 * 86400
                run(midnight + price_history.WIDTH - 1)     # that day's nearest point may still come
                self.assertEqual(set(asked), {self.D + 5})
                run(midnight + price_history.WIDTH)
                self.assertEqual(set(asked), {self.D + 6})
                series[self.D + 5] = "100"
                code, text = run(midnight + price_history.WIDTH)
                self.assertIn("1 suspect prices, not stored as prices\n  BTC 2023-11-20: 100, median around it 1, read 2023-11-21T06:00:00Z", text)
                self.assertEqual(list(flows.load_price_table(path)["suspect"][self.BTC]), ["2023-11-20"])  # written although no day was added
                self.assertIn("nothing new to store", run(midnight + price_history.WIDTH)[1])
                with open(path) as f:
                    before = f.read()
                series[self.D + 6], fail["at"] = "1", True
                with self.assertRaises(OSError):
                    run(midnight + price_history.WIDTH)
                with open(path) as f:
                    self.assertEqual(f.read(), before)

    def test_main_writes_once_and_nothing_on_failure(self):
        ev = [event(1, "bitcoin", "ergo", "BTC", 5, spend=False)]
        state = {"price": "7"}

        def read(ident, first, last, decimals):
            if state["price"] is None:
                raise SourceError("HTTP 429")
            return ({self.D: (Decimal(state["price"]), 0)}, "BTC") if ident == "coingecko:bitcoin" else ({}, None)
        with tempfile.TemporaryDirectory() as d:
            path, real = os.path.join(d, "t.json"), price_history.top_up

            def run():
                with redirect_stdout(io.StringIO()) as text:
                    code = price_history.main([])
                with open(path) as f:
                    return code, text.getvalue(), f.read()
            with mock.patch.object(flows, "PRICE_TABLE", path), mock.patch.object(flows, "load_events", lambda **k: (ev, {})), \
                    mock.patch.object(flows, "REWARDS", path + ".none"), \
                    mock.patch.object(price_history, "top_up", lambda *a, **k: real(*a, read=read, log=lambda s: None, **k)):
                code, text, first = run()
                self.assertEqual((code, json.loads(first)["prices"]), (0, {self.BTC: {"2023-11-15": "7"}}))
                self.assertIn("without: RSN, eRSN", text)
                state["price"] = "8"
                code, text, second = run()
                self.assertEqual((code, second), (0, first))
                self.assertIn("1 stored prices differ", text)
                self.assertIn("BTC 2023-11-15: stored 7, source now 8", text)
                state["price"] = None
                code, text, third = run()
                self.assertEqual((code, third), (1, first))
                self.assertIn("Nothing written", text)

    def test_committed_table(self):
        """The table in the repo loads, covers the first event, and every identifier is the one the tool would ask for."""
        table = flows.load_price_table(os.path.join(flows.ROOT, "reference/prices-daily.json"))
        self.assertEqual({k: v["id"] for k, v in table["assets"].items()}, {k: price_history.ident_of(k) for k in table["assets"]})
        self.assertEqual(flows.price_on(table, "ergo:erg", 1703154087)["basis"], "exact")
        self.assertIn("ergo:" + CTX["ersn"], table["no_price"])
        palm = next(k for k, a in table["assets"].items() if a["name"] == "PALM")
        self.assertIn("2026-04-14", table["suspect"][palm])
        self.assertEqual(flows.price_on(table, palm, price_history.number("2026-04-14") * 86400)["day"], "2026-04-13")
        self.assertTrue(any("Correction of 2026-12-24" in x and "PALM 2026-04-14" in x for x in table["about"]))


BAD_IDS = ["../../../wallet/status", "x?y=1#z", "a b\r\nX: y", "tx1", "A" * 64, "a" * 63, "a" * 65, "a" * 64 + "\n"]


class Cache(unittest.TestCase):
    def raw(self, tx):
        b = {"address": "A", "value": 5, "assets": [{"tokenId": "t", "amount": 7, "name": "T", "decimals": 1}]}
        return json.dumps({"id": tx, "timestamp": 1000000, "inclusionHeight": 9, "inputs": [b | {"outputTransactionId": "p"}], "outputs": [b]}).encode()

    def test_resume_limit_and_failures(self):
        calls = []

        def transport(url, *a):
            tx = url.rsplit("/", 1)[1]
            calls.append(tx)
            return (404, b"{}") if tx == bad else (200, b"") if tx == empty else (200, self.raw(tx))
        a, b, c, d_, bad, empty = map(txid, range(1, 7))
        with tempfile.TemporaryDirectory() as d, mock.patch.object(_http, "_transport", transport), mock.patch.object(_http, "_sleep", lambda s: None):
            path = os.path.join(d, "r.jsonl")
            r = flows.fetch_rewards([a, bad, empty, b], 100, path, log=lambda s: None)
            self.assertEqual((r["read"], sorted(r["failed"]), r["requests"]), (2, [bad, empty], len(calls)))
            with open(path, "ab") as f:
                f.write(b'{"id": "cut o')  # a crash in the middle of a line
            self.assertEqual([x["id"] for x in flows.read_jsonl(path)[0]], [a, b])
            flows.fetch_rewards([c], 100, path, log=lambda s: None)
            self.assertEqual([x["id"] for x in flows.read_jsonl(path)[0]], [a, b, c])
            self.assertEqual(flows.expand(flows.read_jsonl(path)[0][0])["inputs"][0], {"address": "A", "value": 5, "assets": [("t", 7)], "from_tx": "p"})
            self.assertEqual(flows.fetch_rewards([d_], _http.TRIES - 1, path, log=lambda s: None)["read"], 0)

    def test_five_failures_stop_the_reading_only_if_they_are_of_the_source(self):
        def failing(url, *a):
            raise TimeoutError("timed out")
        good = txid(9)
        for what, stops in ((lambda *a: (404, b"{}"), False), (lambda *a: (400, b"{}"), False), (lambda *a: (200, self.raw(txid(8))), False),
                            (lambda *a: (429, b""), True), (lambda *a: (503, b""), True), (lambda *a: (403, b""), True), (failing, True)):
            transport = lambda url, *a: (200, self.raw(good)) if url.endswith(good) else what(url, *a)
            with tempfile.TemporaryDirectory() as d, mock.patch.object(_http, "_transport", transport), mock.patch.object(_http, "_sleep", lambda s: None):
                r = flows.fetch_rewards([*map(txid, range(1, 7)), good], 100, os.path.join(d, "r.jsonl"), log=lambda s: None)
            with self.subTest(r["failed"][txid(1)]):
                self.assertEqual((r["read"], len(r["failed"]), r["stopped"]), (0, 5, "five failures in a row") if stops else (1, 6, None))

    def test_reply_for_another_transaction_is_rejected(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(_http, "_transport", lambda *a: (200, self.raw(txid(2)))), \
                mock.patch.object(_http, "_sleep", lambda s: None):
            path = os.path.join(d, "r.jsonl")
            r = flows.fetch_rewards([txid(1)], 100, path, log=lambda s: None)
            self.assertEqual((r["read"], list(r["failed"]), flows.read_jsonl(path)[0]), (0, [txid(1)], []))
            self.assertIn("transaction id mismatch", r["failed"][txid(1)])

    def test_malformed_id_is_never_requested(self):
        asked = []

        def transport(url, *a):
            asked.append(url)
            return 200, self.raw(url.rsplit("/", 1)[1])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(_http, "_transport", transport), mock.patch.object(_http, "_sleep", lambda s: None):
            r = flows.fetch_rewards([*BAD_IDS, txid(1)], 100, os.path.join(d, "r.jsonl"), log=lambda s: None)
        self.assertEqual((r["read"], r["requests"], r["failed"]), (1, 1, dict.fromkeys(BAD_IDS, "not a transaction id")))
        self.assertEqual(asked, [f"{flows.API}/transactions/{txid(1)}"])

    def test_plan_skips_cached_and_backfills_newest_first(self):
        ev = [event(i, "bitcoin", "ergo", "BTC", 1) for i in range(1, 101)]
        now = ev[-1]["timestamp"]
        plan = flows.reading_plan(ev, {txid(100): 1}, now, recent_days=2, per_chain=5)
        self.assertEqual(plan[:2], [txid(99), txid(98)])
        self.assertLess(len(plan), 12)
        full = flows.reading_plan(ev, {txid(100): 1}, now, recent_days=2, per_chain=5, backfill=True)
        self.assertEqual((full[:len(plan)], len(full)), (plan, 99))


class Node(unittest.TestCase):
    """The local node as a second source of reward transactions."""
    INFO = {"appVersion": "9.9.9", "network": "mainnet", "isExplorer": True, "fullHeight": 1000, "headersHeight": 1000}
    HEIGHTS = {"indexedHeight": 1000, "fullHeight": 1000}
    BASE = "http://127.0.0.1:9053"

    def reply(self, name):
        with open(os.path.join(FIX, name)) as f:
            return json.load(f)["reply"]

    def read(self, ids, replies, info=None, heights=None, base=BASE):
        """fetch_rewards against made-up answers -> (result, cached records, node facts written, paths asked)."""
        asked = []

        def transport(url, body, headers, timeout):
            self.assertIsNone(body)  # GET only
            self.assertEqual(sorted(headers), ["Accept", "User-Agent"])
            self.assertTrue(url.startswith(base), url)
            path = url[len(base):]
            asked.append(path)
            if path == "/info":
                return 200, json.dumps(self.INFO | (info or {})).encode()
            if path == "/blockchain/indexedHeight":
                return 200, json.dumps(self.HEIGHTS | (heights or {})).encode()
            t = replies.get(path.removeprefix("/blockchain/transaction/byId/"))
            return (404, b'{"error": 404, "reason": "not-found", "detail": null}') if t is None else (200, json.dumps(t).encode())
        with tempfile.TemporaryDirectory() as d, mock.patch.object(_http, "_transport", transport), mock.patch.object(_http, "_sleep", lambda s: None), \
                mock.patch.dict(_http.SLOW_HOSTS):
            path = os.path.join(d, "r.jsonl")
            r = flows.fetch_rewards(ids, 100, path, log=lambda s: None, node=base)
            return r, flows.read_jsonl(path)[0], flows.read_jsonl(os.path.join(d, flows.NODE_READS))[0], asked

    def test_same_record_as_the_explorer(self):
        e, theirs = fixture("firo_reward.json")
        r, (mine,), facts, asked = self.read([e["spendTxId"]], {e["spendTxId"]: self.reply("firo_reward_node.json")})
        self.assertEqual({k: v for k, v in mine.items() if k not in ("source", "read_at", "tok")},
                         {k: v for k, v in theirs.items() if k not in ("read_at", "tok")})
        self.assertEqual([t[0] for t in mine["tok"]], [t[0] for t in theirs["tok"]])
        self.assertEqual({tuple(t[1:]) for t in mine["tok"]}, {(None, None)})  # the node names no token
        a, b = flows.expand(mine), flows.expand(theirs)
        self.assertEqual((a["source"], b["source"]), ("node", "explorer"))
        self.assertRegex(mine["read_at"], r"^20..-..-..T..:..:..Z$")
        for k in ("id", "time", "inputs", "outputs"):
            self.assertEqual(a[k], b[k])
        run = lambda tx: flows.build([e], {e["spendTxId"]: tx}, CTX, TABLE)
        self.assertEqual(run(a), run(b))
        self.assertEqual([(x["version"], x["network"], x["indexed_height"], x["full_height"]) for x in facts], [("9.9.9", "mainnet", 1000, 1000)])
        self.assertEqual(asked, ["/info", "/blockchain/indexedHeight", "/blockchain/transaction/byId/" + e["spendTxId"]])
        self.assertEqual(r["requests"], 3)

    def test_node_record_allows_the_trigger_check(self):
        e, theirs = fixture("bitcoin_reward.json")
        mine = flows.compact(flows.from_node(self.reply("bitcoin_reward_node.json")), "", "node")
        self.assertEqual((flows.traceable(theirs), flows.traceable(mine)), (False, True))
        a, b = flows.expand(mine), flows.expand(theirs)
        self.assertEqual([(x["address"], x["assets"]) for x in a["inputs"]], [(x["address"], x["assets"]) for x in b["inputs"]])
        self.assertEqual(a["outputs"], b["outputs"])
        token = flows.asset_of(e, CTX["assets"])["ergo_id"]
        a, b = (flows.group_reward(x, e, CTX, token) for x in (a, b))
        self.assertEqual((a.pop("trigger_spent"), b.pop("trigger_spent")), (True, None))
        self.assertEqual(a, b)

    def test_name_of_an_unplaced_token_comes_from_the_token_map(self):
        comet = next(a["ergo_id"] for a in CTX["assets"].values() if a["name"] == "COMET")
        tx = reward(comet, 5, names={comet: (None, None), "ab" * 32: (None, None)}, extra=[box("Z" * 120, 1, ("ab" * 32, 7))])
        x = flows.build([event(1, "ergo", "cardano", "RSN", 1000, 0, 0)], {txid(1): tx}, CTX)["exceptions"]
        self.assertEqual([(t["name"], t["decimals"]) for u in x for t in u.get("tokens", ())], [("COMET", 0), (None, None)])

    def test_unfit_node_is_refused(self):
        for info, heights, says in (({"network": "testnet"}, {}, "not mainnet"), ({"isExplorer": False}, {}, "no transaction index"), ({"isExplorer": 1}, {}, "no transaction index"),
                                    ({"isExplorer": "true"}, {}, "no transaction index"),
                                    ({}, {"indexedHeight": 996}, "still indexing"), ({"headersHeight": 1004}, {}, "still syncing"),
                                    ({"network": None}, {}, "not mainnet"), ({}, {"indexedHeight": None}, "not an integer")):
            with self.assertRaisesRegex(BadReply, says):
                self.read([txid(1)], {}, info, heights)
        self.assertEqual(self.read([], {}, {}, {"indexedHeight": 997})[0]["read"], 0)  # a few blocks behind is allowed

    def test_only_this_machine(self):
        for url in ("http://192.168.1.5:9053", "http://example.com", "https://127.0.0.1:9053", "http://127.0.0.1:9053@example.com", "http://127.0.0.1.example.com",
                    "http://127.0.0.1:9053/wallet", "http://127.0.0.1:9053?x=1", "127.0.0.1:9053", "file:///etc/passwd",
                    "http://u:p@127.0.0.1:9053", "http://u@127.0.0.1:9053", "http://127.0.0.1:9053#x"):
            with self.assertRaises(ValueError, msg=url):
                flows.node_address(url)
        self.assertEqual([flows.node_address(u) for u in ("http://127.0.0.1:9053/", "http://localhost:9053")], [self.BASE, "http://localhost:9053"])
        self.assertEqual(flows.NODE_HOSTS, _http.LOCAL_HOSTS)  # every accepted address is read without proxy or redirect

    def test_redirect_is_refused_and_nothing_cached(self):
        """Real servers on this machine: the node answers a transaction with a redirect to a server that would give a good reply."""
        good = self.reply("bitcoin_reward_node.json")
        asked = []

        def serve(answer):
            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    asked.append((self.server.server_address[1], self.path))
                    status, headers, body = answer(self.path)
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *a):
                    pass
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return server.server_address[1]
        other = serve(lambda path: (200, {}, json.dumps(good).encode()))
        node = serve(lambda path: (302, {"Location": f"http://localhost:{other}/elsewhere/{good['id']}"}, b"") if "byId" in path
                     else (200, {}, json.dumps(self.INFO | self.HEIGHTS).encode()))
        with tempfile.TemporaryDirectory() as d, mock.patch.object(_http, "_sleep", lambda s: None), mock.patch.dict(_http.SLOW_HOSTS), mock.patch.dict(_http._last_call):
            path = os.path.join(d, "r.jsonl")
            r = flows.fetch_rewards([good["id"]], 100, path, log=lambda s: None, node=f"http://127.0.0.1:{node}")
            self.assertEqual((r["read"], list(r["failed"]), flows.read_jsonl(path)[0]), (0, [good["id"]], []))
        self.assertIn("HTTP 302", r["failed"][good["id"]])
        self.assertEqual(asked, [(node, "/info"), (node, "/blockchain/indexedHeight"), (node, "/blockchain/transaction/byId/" + good["id"])])

    def test_malformed_id_is_never_requested(self):
        r, cached, _, asked = self.read(BAD_IDS, {})
        self.assertEqual((r["read"], cached, r["failed"]), (0, [], dict.fromkeys(BAD_IDS, "not a transaction id")))
        self.assertEqual(asked, ["/info", "/blockchain/indexedHeight"])

    def test_one_missing_origin_is_not_traceable(self):
        r = flows.compact(flows.from_node(self.reply("bitcoin_reward_node.json")), "", "node")
        self.assertGreater(len(r["in"]), 1)
        self.assertTrue(flows.traceable(r))
        r["in"][0][3] = None
        self.assertFalse(flows.traceable(r))

    def test_token_the_node_does_not_name_is_an_exception(self):
        """The asset itself (known only from the reward) and an unplaced token; the explorer's record names both."""
        junk, other, kind = "cd" * 32, "ab" * 32, "TOKEN NOT NAMED BY THE NODE"
        e = event(1, "ergo", "cardano", "RSN", 1000, 10, 5) | {"lockToken": None}

        def rows(source, names):
            tx = reward(junk, 10, network=5, names=names, extra=[box("Z" * 120, 1, (other, 7), (CTX["rsn"], 1))]) | {"source": source}
            res = flows.build([e], {txid(1): tx}, CTX)
            return res, [x for x in res["exceptions"] if x["kind"] == kind]
        res, found = rows("node", {junk: (None, None), other: (None, None)})
        self.assertEqual([(x["id"], x["reward_tx"]) for x in found], [(1, txid(1))] * 2)
        for x, t in zip(found, (other, junk)):  # RSN is unplaced too, but the token map names it
            self.assertIn(f"token {t} in transaction {txid(1)}", x["detail"])
        self.assertIn(f"{kind}: event 1 ", report(res))
        self.assertEqual(rows("explorer", {junk: ("JUNK", 0), other: ("OTHER", 2)})[1], [])

    def test_bad_replies_are_not_cached(self):
        good = self.reply("bitcoin_reward_node.json")
        tx = good["id"]
        swapped = copy.deepcopy(good)
        swapped["outputs"].reverse()
        no_origin = copy.deepcopy(good)
        no_origin["inputs"][0]["transactionId"] = None
        no_block = {k: v for k, v in good.items() if k != "blockId"}
        for reply, says in ((good | {"id": "b" * 64}, "transaction id mismatch"), (good | {"numConfirmations": 0}, "not confirmed"), (good | {"numConfirmations": 9}, "not confirmed"),
                            (good | {"inclusionHeight": None}, "not an integer"), (no_block, "not confirmed"), (swapped, "out of order"), (no_origin, "without its origin"), (None, "HTTP 404")):
            r, cached, _, _ = self.read([tx], {tx: reply})
            self.assertEqual((r["read"], cached, list(r["failed"])), (0, [], [tx]))
            self.assertIn(says, r["failed"][tx])
        self.assertEqual(self.read([tx], {tx: good | {"numConfirmations": 10}})[0]["read"], 1)


class BitcoinTotals(unittest.TestCase):
    """A separate count of the Bitcoin traffic, made on 2026-12-24, against ours from the same event list and reward transactions."""

    def test_whole_history(self):
        with gzip.open(os.path.join(BTC_DIR, "events.json.gz")) as f:
            d = json.load(f)
        with gzip.open(os.path.join(BTC_DIR, "rewards.jsonl.gz")) as f:
            rewards = {r["id"]: flows.expand(r) for r in map(json.loads, f)}
        res = flows.build(d["fromChain"]["items"] + d["toChain"]["items"], rewards, CTX)
        for what, ours, ref in flows.check_bitcoin(res):
            with self.subTest(what):
                self.assertEqual(ours, ref)
        dep = res["chains"]["bitcoin"]["deposits"]["bitcoin:btc"]
        self.assertEqual(dep["completed"]["amount"] + dep["in_flight"]["amount"], 1028358357)
        self.assertEqual(res["chains"]["bitcoin"]["withdrawals"]["bitcoin:btc"]["completed"]["amount"], 838735703)
        s = res["total"]["share"]
        self.assertEqual((s["watchers_percent"], s["watchers_percent_min"], s["watchers_percent_max"]), ("69.997", "69.901", "70.000"))
        self.assertEqual(res["total"]["split_patterns"]["100/0/0"]["events"], 229)


if __name__ == "__main__":
    unittest.main()
