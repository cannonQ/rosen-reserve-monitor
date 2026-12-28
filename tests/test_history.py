"""Offline tests of checks/history.py. No network. Every figure here is invented.   python3 -m unittest tests.test_history"""
import contextlib
import copy
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import flows, history as H, reserves as R, status, triggers as T  # noqa: E402
from tests.test_status import EMPTY, custody, unread  # noqa: E402
from tests.test_watchers import World, document  # noqa: E402

DAY = R.seconds("2026-03-10T00:00:00Z")
HOUR = 3600
KEY = "ergo:ERG"
ASSETS = H.load_assets()
PRICES = {"assets": {}, "no_price": {}, "prices": {"cardano:ada": {"2026-03-10": "0.5", "2026-03-11": "2"}, "ergo:erg": {"2026-03-05": "1", "2026-03-08": "3"}}}


def at(day, hour=12, minute=0):
    return R.stamp(R.seconds(f"{day}T00:00:00Z") + hour * HOUR + minute * 60)


def run_at(when, state="covered", held=None, owed="10", diff="0", key=KEY, judged=True, **others):
    held = format(R.Decimal(owed) + R.Decimal(diff), "f") if held is None and diff is not None else held
    readings = {key: (state, held, owed, diff)} | {k.replace("_", ":"): v for k, v in others.items()}
    return {"time": when, "judged": judged, "readings": readings, "coins": {k: {"key": k, "name": k.split(":")[1], "chain": k.split(":")[0]} for k in readings}}


def trigger(n, made, spent=None, a="cardano", z="ergo", token="ada", amount="5000000", fees=("100000", "20000"), kind="reward", **more):
    s = None if spent is None else {"tx": f"{n + 500:064x}", "height": 2, "time": spent, "kind": kind, "payment": None if z == "ergo" else "aa", "outputs_to_recipient": 1 if z == "ergo" else None}
    return {"box": f"{n:064x}", "tx": f"{n + 900:064x}", "height": 1, "time": made, "contract": "3:" + a, "event": f"{n + 100:064x}", "from": a, "to": z, "amount": amount,
            "bridge_fee": fees[0], "network_fee": fees[1], "source_token": token, "target_token": "x", "spent": s} | more


def table(*rows, end=DAY + 5 * 86400, read=None):
    return {"triggers": {t["box"]: t for t in rows}, "meta": {"scanned_to": 77, "scanned_to_time": end, "read_to": read or R.stamp(end + 60)}}


def entry(first, state="open", cleared=None, last=None, **more):
    return {"source": "triggers", "kind": "STUCK", "chain": "ergo", "asset": "ERG", "text": "SECRET TEXT", "level": "alarm", "state": state, "first_seen": first, "last_seen": last or first,
            "new_at": first, "reviewed": None, "not_looked_at": None, "cleared_at": cleared, "note": "SECRET NOTE"} | more


def memory(last, **entries):
    return {"last_run": last, "alarms": {k.replace("_", "/"): e for k, e in entries.items()}}


def rows_of(block, key=KEY, which="days"):
    return next(c for c in block["coins"] if c["key"] == key)[which]


def kept_file(doc):
    """What the reserve check keeps of a run in state/reserves-TIME.json."""
    return {"replayed_from": None, "read_window": [doc["bridge"]["read_from"], doc["bridge"]["read_to"]], "assets": {a["key"]: a for c in doc["chains"].values() for a in c["native_assets"]}}


def with_baseline(key, balance, decimals, cause=None):
    return EMPTY | {"assets": {key: {"balance": balance, "decimals": decimals, "accepted": "2026-12-24T00:00:00Z", "reason": "r", "evidence": "e", "cause_established": cause}}}


def moved(chain, raw):
    """A change of the fixture: so many units more in the first wallet of a chain that holds its coin."""
    def change(snapshot):
        wallets = snapshot["chains"][chain]["native"]
        wallets[max(wallets, key=wallets.get)] += raw
    return change


def block_of(*runs):
    r = H.Reserves()
    r.add(list(runs))
    return r.block()


def traffic(*rows, prices=PRICES):
    return H.traffic_of(table(*rows), prices, ASSETS)


class Amounts(unittest.TestCase):
    def test_exact_text(self):
        for raw, dec, want in ((0, 9, "0"), (-1, 6, "-0.000001"), (1500, 3, "1.5"), (12, 0, "12"), (-1200, 0, "-1200"), (123456789012345678901, 18, "123.456789012345678901"), (100, 2, "1"), (5, 1, "0.5")):
            self.assertEqual(H.plain(raw, dec), want)


class Thinning(unittest.TestCase):
    def test_a_closed_day_keeps_the_last_reading_the_lowest_and_the_worst(self):
        b = block_of(run_at(at("2026-03-01", 1)), run_at(at("2026-03-01", 5), "short", "7", "10", "-3"), run_at(at("2026-03-01", 6), "short", "8", "10", "-2"),
                     run_at(at("2026-03-01", 23), "in_flight", "12", "11", "1"), run_at(at("2026-03-04")))
        self.assertEqual(rows_of(b), [["2026-03-01", "in_flight", "12", "11", "1", "-3", at("2026-03-01", 5), "short"]])
        self.assertEqual(b["days"], [["2026-03-01", at("2026-03-01", 23), 4]])
        self.assertEqual(b["runs"], [at("2026-03-04")])

    def test_the_lowest_is_by_value_and_the_first_of_equals(self):
        runs = [run_at(at("2026-03-01", h), "covered", "1", "1", d) for h, d in ((1, "10"), (2, "9.5"), (3, "9.50001"), (4, "9.5"), (5, "100"))]
        self.assertEqual(rows_of(block_of(*runs, run_at(at("2026-03-09"))))[0][5:7], ["9.5", at("2026-03-01", 2)])

    def test_the_newest_day_and_two_before_stay_whole(self):
        runs = [run_at(at(f"2026-03-0{d}", h), diff=str(d * 100 + h)) for d in range(1, 6) for h in (0, 23)]
        b = block_of(*runs)
        self.assertEqual([d[0] for d in b["days"]], ["2026-03-01", "2026-03-02"])
        self.assertEqual(b["runs"], [r["time"] for r in runs[4:]])
        self.assertGreaterEqual(R.seconds(b["runs"][-1]) - R.seconds(b["runs"][0]), 48 * HOUR)

    def test_every_state_of_a_day_against_each_other(self):
        for i, bad in enumerate(R.WORST_FIRST):
            for good in R.WORST_FIRST[i:]:
                for pair in ((bad, good), (good, bad)):
                    b = block_of(*[run_at(at("2026-03-01", h), *((s, None, None, None) if s == "not_read" else (s,))) for h, s in enumerate(pair)], run_at(at("2026-03-09")))
                    self.assertEqual(rows_of(b)[0][7], bad, pair)

    def test_a_run_that_was_not_read_is_marked_and_the_last_reading_stays(self):
        b = block_of(run_at(at("2026-03-01", 1), "covered", "5", "4", "1"), run_at(at("2026-03-01", 2), *H.UNREAD), run_at(at("2026-03-02"), *H.UNREAD), run_at(at("2026-03-09")))
        self.assertEqual(rows_of(b), [["2026-03-01", "covered", "5", "4", "1", None, None, "not_read"], ["2026-03-02", "not_read", None, None, None, None, None, "not_read"]])

    def test_rows_stand_only_where_something_changed_and_unfold_again(self):
        runs = [run_at(at(f"2026-03-0{d}", h), held=str(10 + (d > 2)), owed="10", diff=str(int(d > 2))) for d in range(1, 9) for h in (1, 2)]
        b = block_of(*runs)
        self.assertEqual([r[0] for r in rows_of(b)], ["2026-03-01", "2026-03-03"])
        self.assertEqual(len(rows_of(b, which="runs")), 1)
        back = H.Reserves(b)
        self.assertEqual(back.runs[at("2026-03-08", 2)][KEY], ("covered", "11", "10", "1"))
        self.assertEqual(back.days["2026-03-05"], (at("2026-03-05", 2), 2, {KEY: ("covered", "11", "10", "1", "1", None, "covered")}))
        self.assertEqual(back.block(), b)

    def test_the_same_run_twice_and_a_late_run_change_nothing(self):
        r = H.Reserves()
        first = [run_at(at(f"2026-03-0{d}", h), diff=str(h)) for d in (1, 5) for h in (3, 4)]
        self.assertEqual(r.add(first), [])
        b = r.block()
        again = H.Reserves(b)
        self.assertEqual(again.add([copy.deepcopy(first[-1])]), [])
        self.assertEqual(again.add([run_at(first[-1]["time"], diff="77")]), [])
        self.assertEqual(again.add([run_at(at("2026-03-01", 20), "short", "1", "9", "-8")]), [at("2026-03-01", 20)])
        self.assertEqual(again.block(), b)

    def test_one_by_one_equals_all_at_once(self):
        runs = [run_at(at(f"2026-03-{d:02}", h), "short" if d == 4 and h == 2 else "covered", diff=str((d * 7 + h * 5) % 11 - 4)) for d in range(1, 12) for h in (1, 2, 9)]
        b = None
        for x in runs:
            r = H.Reserves(b)
            r.add([x])
            b = json.loads(json.dumps(r.block()))
        self.assertEqual(b, block_of(*runs))

    def test_a_coin_that_is_missing_from_a_run_was_not_read_and_a_new_one_has_no_past(self):
        b = block_of(run_at(at("2026-03-08", 1)), run_at(at("2026-03-08", 2), key="ergo:NEW"))
        self.assertEqual(rows_of(b, which="runs")[-1], [at("2026-03-08", 2), *H.UNREAD])
        self.assertEqual(rows_of(b, "ergo:NEW", "runs"), [[at("2026-03-08", 2), "covered", "10", "10", "0"]])
        r = H.Reserves(block_of(run_at(at("2026-03-01")), run_at(at("2026-03-05"), ergo_GONE=("covered", "1", "1", "0"))))
        r.add([run_at(at("2026-03-09"), key="ergo:OTHER")])
        self.assertEqual(rows_of(r.block(), KEY, "runs")[-1][1], "not_read")

    def test_a_run_ahead_of_the_clock_is_refused(self):
        with self.assertRaisesRegex(ValueError, "ahead of the clock"):
            H.build(None, [run_at(at("2027-01-01"))], at=DAY)
        H.build(None, [run_at(R.stamp(DAY + H.AHEAD))], at=DAY)


class FromTheCheck(unittest.TestCase):
    def test_a_fall_that_was_not_checked_is_not_charted(self):
        """The balance may have a payout in flight counted twice. It would stay the lowest of its day for good."""
        doc = custody()
        coin = next(a for c in doc["chains"].values() for a in c["native_assets"] if a["key"] == "cardano:ADA")
        self.assertNotEqual(H.reading(coin), H.UNREAD)
        coin["fall_not_checked"] = {"amount": {"raw": 5, "decimals": 9, "text": "0.000000005"}}
        self.assertEqual((H.reading(coin), H.run_of_custody(doc)["readings"]["cardano:ADA"]), (H.UNREAD, H.UNREAD))

    def test_the_figures_of_the_reserve_check(self):
        doc = custody()
        run = H.run_of_custody(doc)
        self.assertEqual(run["time"], doc["bridge"]["read_to"])
        coins = [a for c in doc["chains"].values() for a in c["native_assets"]]
        self.assertEqual(len(run["readings"]), len(coins))
        for a in coins:
            state, held, owed, diff = run["readings"][a["key"]]
            D = 10 ** a["decimals"]
            self.assertEqual((state, R.Decimal(held) * D, R.Decimal(diff) * D), (R.VERDICTS[a["status"]], a["custody"]["ours"]["raw"], a["balance"]["raw"]))
            self.assertEqual(R.Decimal(owed) * D, a["circulating"]["ours"]["raw"] + a["pending"]["amount"]["raw"])
        self.assertTrue(any(a["pending"]["amount"]["raw"] for a in coins), "the fixture has nothing pending")

    def test_an_unread_chain_and_a_failed_run(self):
        run = H.run_of_custody(custody(unread("doge")))
        self.assertEqual(run["readings"]["doge:DOGE"], H.UNREAD)
        assets = R.load_assets(json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"])[0]
        failed = H.run_of_custody(R.failure_doc(assets, "x", "2026-03-10T00:00:00Z", None))
        self.assertEqual(failed["time"], "2026-03-10T00:00:00Z")
        self.assertEqual(set(failed["readings"]), set(assets))
        self.assertEqual(set(failed["readings"].values()), {H.UNREAD})

    def test_a_kept_file_gives_the_same_run_as_the_document(self):
        doc = custody()
        kept = kept_file(doc)
        self.assertEqual(H.run_of_file(kept), H.run_of_custody(doc))
        with self.assertRaisesRegex(ValueError, "replay"):
            H.run_of_file(kept | {"replayed_from": "x"})

    def test_a_run_from_before_the_dust_rule_gives_amounts_and_no_state(self):
        def short_by_dust(doc):
            next(a for a in doc["chains"]["cardano"]["native_assets"] if a["key"] == "cardano:ADA")["status"] = R.SHORT
        for spoil in (lambda doc: doc["chains"]["ergo"]["native_assets"][0].pop("within_dust"), short_by_dust):
            doc = custody(moved("cardano", 5595436622 - 10))    # ADA is short by exactly its dust, 10 units
            self.assertTrue(H.run_of_file(kept_file(doc))["judged"])
            spoil(doc)
            run = H.run_of_file(kept_file(doc))
            self.assertFalse(run["judged"])
            self.assertEqual({r[0] for r in run["readings"].values()}, {None})
            r = H.Reserves()
            r.add([run])
            self.assertEqual(r.block()["runs_without_state"], [run["time"]])
            self.assertTrue(H.run_of_custody(doc)["judged"], "the run command hands over what the code of today made")
        b = block_of(run_at(at("2026-03-01", 1), None, judged=False), run_at(at("2026-03-01", 2), "covered"), run_at(at("2026-03-01", 3), None, judged=False), run_at(at("2026-03-09")))
        self.assertEqual((rows_of(b)[0][1], rows_of(b)[0][7]), (None, "covered"))
        self.assertIsNone(rows_of(block_of(run_at(at("2026-03-01"), None, judged=False), run_at(at("2026-03-09"))))[0][7])

    def states(self, doc):
        """The states both ways give, which must agree for a run made by the code of today."""
        kept, live = H.run_of_file(kept_file(doc)), H.run_of_custody(doc)
        self.assertEqual(kept, live)
        self.assertTrue(live["judged"])
        return {k: r[0] for k, r in live["readings"].items()}

    def test_an_unexplained_rise_of_one_coin_leaves_every_state(self):
        doc = custody(base=with_baseline("ergo:RSN", -1, 3))
        rsn = next(a for a in doc["chains"]["ergo"]["native_assets"] if a["key"] == "ergo:RSN")
        self.assertTrue(rsn["within_dust"] and rsn["unexplained_rise"] and rsn["balance"]["raw"] > 0, "the fixture has no rise over a baseline short by dust")
        states = self.states(doc)
        self.assertEqual((states["ergo:RSN"], states["cardano:ADA"]), ("covered", "short"))
        below = custody(moved("cardano", 5595436622 + 500), with_baseline("cardano:ADA", -11, 6))    # short by more than dust, then a rise
        self.assertEqual(self.states(below)["cardano:ADA"], "short")

    def test_a_coin_short_by_dust_with_an_unpaid_deposit_leaves_every_state(self):
        eth = next(a for a in custody()["chains"]["ethereum"]["native_assets"] if a["key"] == "ethereum:ETH")
        states = self.states(custody(moved("ethereum", -eth["balance"]["raw"] - 1)))
        self.assertEqual((states["ethereum:ETH"], states["cardano:ADA"]), ("unresolved", "short"))

    def test_one_unit_more_than_dust_is_short_by_the_rule_of_today(self):
        self.assertEqual(self.states(custody(moved("cardano", 5595436622 - 11)))["cardano:ADA"], "short")

    def test_a_short_coin_that_today_is_explained_shows_an_older_rule(self):
        ada = lambda doc: next(a for a in doc["chains"]["cardano"]["native_assets"] if a["key"] == "cardano:ADA")
        doc = custody(base=with_baseline("cardano:ADA", -5595436622, 6, True))
        self.assertEqual(self.states(doc)["cardano:ADA"], "short_explained")
        ada(doc)["status"] = R.SHORT
        run = H.run_of_file(kept_file(doc))
        self.assertEqual((run["judged"], run["readings"]["cardano:ADA"][0], run["readings"]["cardano:ADA"][3]), (False, None, "-5595.436622"))
        # short by the rule of today, although a cause is written down
        for name, change in (("deposits not paid out", lambda a: a["taken_in_not_paid_out"]["amount"].update(raw=11)), ("a fall since an earlier run", lambda a: a.update(running_costs={"used": {"raw": 0}, "above_the_mark": {"raw": 11}})),
                             ("a cause that is partly known", lambda a: a["baseline"].update(cause_established="partly")), ("a fall since the baseline", lambda a: a["baseline"]["balance"].update(raw=-5595436622 + 11)),
                             ("no baseline", lambda a: a["baseline"].update(balance=None))):
            other = copy.deepcopy(doc)
            change(ada(other))
            self.assertTrue(H.run_of_file(kept_file(other))["judged"], name)
        paid = copy.deepcopy(doc)       # the running costs explain the fall, so today's rule says "short, explained"
        ada(paid)["baseline"]["balance"]["raw"] += 500
        ada(paid)["running_costs"] = {"used": {"raw": 500}, "above_the_mark": {"raw": 10}}
        self.assertFalse(H.run_of_file(kept_file(paid))["judged"])

    def test_a_real_short_state_outlives_its_day_beside_a_rise(self):
        run = H.run_of_custody(custody(base=with_baseline("ergo:RSN", -1, 3)))
        day = int(run["time"][8:10])
        later = [run_at(run["time"][:8] + f"{day + n}T10:00:00Z", key="cardano:ADA") for n in range(1, 5)]
        b = block_of(run, *later)
        self.assertEqual((rows_of(b, "cardano:ADA")[0][1], rows_of(b, "cardano:ADA")[0][7], b["runs_without_state"]), ("short", "short", []))

    def test_figures_that_do_not_add_up_are_refused(self):
        doc = custody()
        doc["chains"]["ergo"]["native_assets"][0]["balance"]["raw"] += 10 ** 9
        with self.assertRaisesRegex(ValueError, "held less owed"):
            H.run_of_custody(doc)


class Traffic(unittest.TestCase):
    def test_one_row_for_a_day_a_route_and_a_coin_at_the_price_of_that_day(self):
        t = traffic(trigger(1, DAY + 5, DAY + 90000), trigger(2, DAY + 86399, DAY + 90000, amount="1000001"), trigger(3, DAY + 86400, DAY + 90000), trigger(4, DAY + 9, DAY + 90000, z="firo"))
        r = {tuple(x[:3]): x for x in t["rows"]}
        ada, ergo, firo = (t["chains"].index(c) for c in ("cardano", "ergo", "firo"))
        self.assertEqual(r["2026-03-10", ada, ergo][4:], [2, "6.000001", "0.2", "0.04", "exact", 3000001, 100000, 20000, 0])
        self.assertEqual(r["2026-03-11", ada, ergo][4:], [1, "5", "0.1", "0.02", "exact", 10000000, 200000, 40000, 0])
        self.assertEqual(r["2026-03-10", ada, firo][4], 1)
        self.assertEqual([len(x) for x in t["rows"]], [len(H.COLUMNS)] * 3)
        self.assertEqual((t["transfers_counted"], t["transfers_in_table"], t["prices_to"]), (4, 4, "2026-03-11"))
        self.assertEqual(t["coins"], [{"key": "cardano:ada", "name": "ADA", "chain": "cardano", "decimals": 6}])

    def test_no_price_is_null_and_never_zero(self):
        t = traffic(trigger(1, DAY - 5 * 86400, DAY), trigger(2, DAY + 86400 * 4, DAY + 86400 * 4 + 9), trigger(3, DAY + 86400 * 4 + 86399, DAY + 86400 * 5))
        self.assertEqual([r[8:12] for r in t["rows"]], [["unpriced", None, None, None], ["carried", 20000000, 400000, 80000]])
        self.assertEqual([r[8:12] for r in traffic(trigger(1, DAY, DAY + 1), prices=PRICES | {"prices": {}})["rows"]], [["unpriced", None, None, None]])

    def test_fees_above_the_amount_are_left_out_and_counted(self):
        t = traffic(trigger(1, DAY, DAY + 9, amount="110000"), trigger(2, DAY, DAY + 9, z="doge", amount="1"), trigger(3, DAY, DAY + 9, z="doge"))
        self.assertEqual({tuple(r[4:]) for r in t["rows"]}, {(1, "0.11", None, None, "exact", 55000, None, None, 1), (2, "5.000001", "0.1", "0.02", "exact", 2500001, 50000, 10000, 1)})

    def test_what_is_not_counted_is_named(self):
        t = traffic(trigger(1, DAY), trigger(2, DAY, DAY + 9, kind="fraud"), trigger(3, None, DAY + 9), trigger(4, DAY, DAY + 9),
                    self.spent(5, outputs_to_recipient=0), self.spent(6, z="doge", payment=None), self.spent(7, z="doge", payment=""),
                    self.spent(8, z="doge", payment=None) | {"contract": "1:cardano"}, self.spent(9, z="doge", payment="") | {"contract": "1:cardano"})
        self.assertEqual({x["why"]: x["transfers"] for x in t["left_out"]}, {"still open": 1, "whose trigger was spent, but not by a reward transaction": 1, "whose trigger has no known time": 1,
                                                                            "whose trigger was spent with no payout named": 4})
        self.assertEqual(t["transfers_counted"], 2)

    @staticmethod
    def spent(n, z="ergo", **more):
        t = trigger(n, DAY, DAY + 9, z=z)
        t["spent"] |= more
        return t

    def test_a_token_that_is_in_no_map_has_no_unit_and_no_price(self):
        t = traffic(trigger(1, DAY, DAY + 9, token="zz"))
        self.assertEqual(t["rows"][0][4:], [1, None, None, None, "unpriced", None, None, None, 0])
        self.assertIn("not in the token map", t["coins"][0]["name"])

    def test_the_token_ids_of_earlier_releases_are_the_coin_of_today(self):
        entry = json.loads(T.EARLIER_MAPS.read_text())["maps"][0]["tokens"][0]
        for chain, x in entry.items():
            self.assertEqual(ASSETS[chain, x["tokenId"].lower()]["key"], "ergo:" + entry["ergo"]["tokenId"])
        self.assertIs(ASSETS["cardano", entry["cardano"]["tokenId"]], ASSETS["ergo", entry["ergo"]["tokenId"]])


class Speed(unittest.TestCase):
    def test_waits_by_the_day_of_closing_and_open_at_the_end_of_each_day(self):
        s = H.speed_of(table(trigger(1, DAY, DAY + 100), trigger(2, DAY + 50, DAY + 86400), trigger(3, DAY + 86399), trigger(4, DAY + 3 * 86400 + 7, DAY + 3 * 86400 + 8, kind="fraud"),
                             end=DAY + 3 * 86400 + 7))
        self.assertEqual(s["waits"], [["2026-03-10", [100]], ["2026-03-11", [86350]]])
        self.assertEqual((s["first_day"], s["open"], s["to_time"]), ("2026-03-10", [2, 1, 1, 2], R.stamp(DAY + 3 * 86400 + 7)))

    def test_a_spend_in_the_last_second_of_a_day_is_not_open_at_its_end(self):
        self.assertEqual(H.speed_of(table(trigger(1, DAY, DAY + 86399), end=DAY + 86400))["open"], [0, 0])

    def test_a_spend_in_the_second_the_alarm_would_start_is_no_quiet_time(self):
        rows = lambda spend: H.speed_of(table(trigger(1, DAY, spend), trigger(2, DAY + 1), trigger(3, DAY + 2), end=spend))["quiet"]
        self.assertEqual(rows(DAY + T.QUIET_HOURS * HOUR), [])
        self.assertEqual(len(rows(DAY + T.QUIET_HOURS * HOUR + 1)), 1)

    def test_an_empty_table_and_unknown_times(self):
        self.assertEqual(H.speed_of(table(end=DAY))["open"], [])
        self.assertIsNone(H.speed_of(table(end=None, read="2026-03-10T00:00:00Z")))
        self.assertEqual(H.speed_of(table(trigger(1, None), trigger(2, DAY, DAY + 4)))["times_not_known"], 1)

    def test_a_quiet_time_starts_and_ends_as_the_alarm_does(self):
        rows = [trigger(1, DAY - 9, DAY), trigger(2, DAY + 10), trigger(3, DAY + 20), trigger(4, DAY + 30, DAY + 20 * HOUR), trigger(5, DAY + 21 * HOUR), trigger(6, DAY + 22 * HOUR), trigger(7, DAY + 40 * HOUR)]
        q = H.speed_of(table(*rows))["quiet"]
        self.assertEqual(q, [{"from": R.stamp(DAY + 10 + 12 * HOUR), "to": R.stamp(DAY + 20 * HOUR), "last_spend": R.stamp(DAY), "oldest_trigger": R.stamp(DAY + 10), "waiting": 3},
                             {"from": R.stamp(DAY + 40 * HOUR), "to": None, "last_spend": R.stamp(DAY + 20 * HOUR), "oldest_trigger": R.stamp(DAY + 21 * HOUR), "waiting": 3}])

    def alarm_at(self, rows, when):
        """What the trigger check itself says at a moment, on the table as it was then."""
        then = [t | {"spent": t["spent"] if t["spent"] and t["spent"]["time"] <= when else None} for t in rows if t["time"] <= when]
        F = T.Findings()
        T.gone_quiet(then, {}, {"scanned_to_time": when}, when, F)
        return bool(F.alarms)

    def test_the_episodes_agree_with_the_check_at_every_hour(self):
        import random
        for seed in range(6):
            dice, rows, t = random.Random(seed), [], DAY
            for n in range(60):
                t += dice.choice((1, HOUR, 5 * HOUR, 9 * HOUR))
                rows.append(trigger(n, t, t + dice.choice((HOUR, 30 * HOUR, 60 * HOUR)) if dice.random() < .8 else None))
            end = t + 20 * HOUR
            quiet = H.speed_of(table(*rows, end=end))["quiet"]
            self.assertTrue(quiet)
            stands = lambda x: any(R.seconds(q["from"]) <= x and (q["to"] is None or x < R.seconds(q["to"])) for q in quiet)
            edges = [R.seconds(q[k]) + d for q in quiet for k in ("from", "to") if q[k] for d in (-1, 0, 1)]
            for x in [*range(DAY, end, HOUR), *(e for e in edges if e <= end)]:
                self.assertEqual(stands(x), self.alarm_at(rows, x), (seed, R.stamp(x)))

    def test_the_rule_is_taken_from_the_trigger_check(self):
        rows = [trigger(n, DAY + n) for n in range(4)]
        for name, value in (("QUIET_TRIGGERS", 5), ("QUIET_HOURS", 999)):
            with mock.patch.object(T, name, value):
                s = H.speed_of(table(*rows))
                self.assertEqual((s["quiet"], value in s["quiet_rule"].values()), ([], True))


class AlarmLog(unittest.TestCase):
    T1, T2, T3 = at("2026-03-01"), at("2026-03-02"), at("2026-03-03")

    def test_first_seen_cleared_reviewed_and_no_text(self):
        log = H.alarm_log(None, memory(self.T1, a_b_c=entry(self.T1)))
        log = H.alarm_log(log, memory(self.T2, a_b_c=entry(self.T1, "cleared", self.T2), d_e_f=entry(self.T2, reviewed="2026-03-02", not_looked_at="SECRET WHY")))
        self.assertEqual([(r["key"], r["about"], r["state"], r["first_seen"], r["cleared"], r["reviewed"], r["looked_at"]) for r in log["rows"]],
                         [("d/e/f", "e", "open", self.T2, None, "2026-03-02", False), ("a/b/c", "b", "cleared", self.T1, self.T2, None, True)])
        self.assertNotIn("SECRET", json.dumps(log))

    def test_an_alarm_that_comes_back_is_a_second_row(self):
        log = H.alarm_log(None, memory(self.T1, a=entry(self.T1)))
        log = H.alarm_log(log, memory(self.T3, a=entry(self.T3)))
        self.assertEqual([(r["first_seen"], r["state"], r["cleared"]) for r in log["rows"]], [(self.T3, "open", None), (self.T1, "not followed", None)])

    def test_the_same_or_an_older_memory_changes_nothing(self):
        m = memory(self.T2, a=entry(self.T1), b=entry(self.T1, "cleared", self.T2))
        log = H.alarm_log(None, m)
        self.assertEqual(H.alarm_log(log, m), log)
        self.assertEqual(H.alarm_log(log, memory(self.T1)), log)

    def test_the_log_is_bounded_and_says_so(self):
        with mock.patch.object(H, "CLEARED_KEPT", 2):
            times = [at("2026-03-01", h) for h in range(6)]
            m = memory(at("2026-03-02"), old=entry(times[0]), **{f"k{h}": entry(times[0], "cleared", times[h]) for h in range(1, 6)})
            log = H.alarm_log(None, m)
            self.assertEqual({r["key"] for r in log["rows"]}, {"old", "k4", "k5"})
            self.assertEqual(log["log_from"], times[3])
            self.assertEqual(H.alarm_log(log, m), log)

    def test_alarms_that_cleared_in_the_same_second_stay_together(self):
        with mock.patch.object(H, "CLEARED_KEPT", 2):
            alone = memory(self.T3, **{f"k{n}": entry(self.T1, "cleared", self.T2) for n in range(3)})
            log = H.alarm_log(None, alone)
            self.assertEqual((len(log["rows"]), log["log_from"]), (3, None))
            self.assertEqual(H.alarm_log(log, alone), log)
            older = memory(self.T3, new=entry(self.T1, "cleared", self.T3), old=entry(self.T1, "cleared", self.T1), **{f"k{n}": entry(self.T1, "cleared", self.T2) for n in range(3)})
            log = H.alarm_log(None, older)
            self.assertEqual(({r["key"] for r in log["rows"]}, log["log_from"]), ({"new", "k0", "k1", "k2"}, self.T1))
            self.assertEqual(H.alarm_log(log, older), log)

    def test_501_alarms_that_clear_in_one_run_are_all_kept(self):
        log = H.alarm_log(None, memory(self.T3, **{f"k{n}": entry(self.T1, "cleared", self.T2) for n in range(H.CLEARED_KEPT + 1)}))
        self.assertEqual((len(log["rows"]), log["log_from"]), (H.CLEARED_KEPT + 1, None))

    def test_nothing_from_before_the_log_is_whole_comes_back(self):
        block = {"read_to": self.T2, "log_from": self.T2, "rows": []}
        m = memory(self.T3, a=entry(self.T1, "cleared", self.T1), b=entry(self.T1, "cleared", self.T2), c=entry(self.T1, "cleared", self.T3))
        self.assertEqual([r["key"] for r in H.alarm_log(block, m)["rows"]], ["c"])

    def test_what_an_alarm_is_about(self):
        self.assertEqual([H.about("triggers", "kind/EVENT/hash"), H.about("reserves", "reserves/stuck/ergo:ERG/6164"), H.about("payouts", "payouts/dup/firo/tx/6148"), H.about("run", "run/reserves")],
                         ["EVENT", "ergo:ERG/6164", "firo/tx/6148", ""])


class File(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = self.dir / "history.json"
        for name, value in (("load_price_table", PRICES),):
            patch = mock.patch.object(flows, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        self.custody = custody()
        self.at = R.seconds(self.custody["bridge"]["read_to"]) + 60
        self.table = table(trigger(1, DAY, DAY + 9), trigger(2, DAY + 9))

    def update(self, custody_=None, table_=None, alarms=None, at_=None, watchers=None):
        """watchers: False for a run that did not read them."""
        watchers = None if watchers is False else watchers or document(at=R.stamp(self.at))
        return H.update(self.path, custody_ or self.custody, self.table if table_ is None else table_ or None, {"a": entry(R.stamp(self.at))} if alarms is None else alarms, at_ or self.at, watchers)

    def test_the_same_run_twice_gives_the_same_bytes_and_leaves_nothing_behind(self):
        self.assertTrue(self.update())
        before, node = self.path.read_bytes(), self.path.stat().st_mtime_ns
        self.assertFalse(self.update())
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), (before, node))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["history.json"])
        doc = H.load(self.path)
        self.assertEqual(doc["read_to"], R.stamp(self.at))
        for name in H.BLOCKS:
            self.assertTrue(doc[name]["source"] and doc[name]["read_to"], name)
            self.assertIsNone(doc[name]["missed"], name)

    def test_a_table_that_was_not_read_is_marked_and_nothing_is_lost(self):
        self.update()
        old = H.load(self.path)
        self.update(table_=False, at_=self.at + 600)
        new = H.load(self.path)
        for name in ("traffic", "speed"):
            self.assertEqual(new[name], old[name] | {"missed": R.stamp(self.at + 600)})
        self.update(at_=self.at + 900)
        self.assertIsNone(H.load(self.path)["traffic"]["missed"])

    def test_an_alarm_memory_that_was_not_read_is_marked(self):
        self.update()
        old = H.load(self.path)
        self.assertEqual(H.build(old, table=self.table, at=self.at + 60)[0]["alarms"], old["alarms"] | {"missed": R.stamp(self.at + 60)})

    def watched(self, when, n=3, without=()):
        w = World(n)
        for c in without:
            w.repo(c)["regs"]["R5"] = "0e00"
        return document(w.read(), at=R.stamp(when))

    def of_doge(self):
        return H.load(self.path)["watchers"]["chains"]["doge"]

    def test_the_watchers_stand_from_the_first_run_and_only_changes_add_a_row(self):
        self.update()
        row = [R.stamp(self.at), 3, 3, "108000.003", "2400"]        # 90,000 RSN of collateral and 18,000.003 for permits
        b = H.load(self.path)["watchers"]
        self.assertEqual((b["columns"], b["chains"]), (H.WATCHER_COLUMNS, {c: [row] for c in status.CHAINS}))
        self.update(at_=self.at + 600, watchers=self.watched(self.at + 600))
        self.assertEqual((self.of_doge(), H.load(self.path)["watchers"]["read_to"]), ([row], R.stamp(self.at + 600)))
        self.update(at_=self.at + 900, watchers=self.watched(self.at + 900, n=4))
        self.assertEqual([r[1] for r in self.of_doge()], [3, 4])

    def test_watchers_that_were_not_read_are_null_and_never_zero(self):
        self.update()
        self.update(at_=self.at + 600, watchers=self.watched(self.at + 600, without=("doge",)))
        b = H.load(self.path)["watchers"]
        self.assertEqual((b["chains"]["doge"][-1], len(b["chains"]["ergo"]), b["missed"]), ([R.stamp(self.at + 600), *[None] * 4], 1, None))
        self.update(at_=self.at + 900, watchers=False)
        b = H.load(self.path)["watchers"]
        self.assertEqual((b["read_to"], b["missed"], b["chains"]["ergo"][-1]), (R.stamp(self.at + 600), R.stamp(self.at + 900), [R.stamp(self.at + 900), *[None] * 4]))
        self.assertEqual(len(b["chains"]["doge"]), 2)

    def test_watchers_never_read_are_null_and_an_older_file_is_taken(self):
        self.update(watchers=False)
        self.assertIsNone(H.load(self.path)["watchers"])
        doc = json.loads(self.path.read_text())
        del doc["watchers"]             # a file from before them
        self.path.write_text(json.dumps(doc))
        self.update(at_=self.at + 60, watchers=self.watched(self.at + 60))
        self.assertEqual(len(self.of_doge()), 1)

    def test_watchers_beside_no_reading_of_the_reserves_are_not_stored(self):
        from checks import run
        nothing = run.nothing_read("x", self.at)
        self.update(nothing)
        self.assertIsNone(H.load(self.path)["watchers"])
        self.update(at_=self.at + 60, watchers=self.watched(self.at + 60))
        self.update(nothing, at_=self.at + 600, watchers=self.watched(self.at + 600, n=4))
        b = H.load(self.path)["watchers"]
        self.assertEqual((b["missed"], [r[1] for r in b["chains"]["doge"]]), (R.stamp(self.at + 600), [3, None]))

    def test_watchers_ahead_of_the_clock_are_refused(self):
        with self.assertRaisesRegex(ValueError, "the watchers of .* are ahead of the clock"):
            self.update(watchers=self.watched(self.at + H.AHEAD + 1))
        self.assertFalse(self.path.exists())

    def test_a_backfill_leaves_the_watchers(self):
        self.update()
        old = H.load(self.path)
        self.assertEqual(H.build(old, table=self.table, at=self.at + 60)[0]["watchers"], old["watchers"])

    def test_of_a_closed_day_the_last_reading_of_the_watchers_stays(self):
        b, day = None, 86400
        some = lambda n: {"doge": (n, 3, "1.5", "2")}
        for when, x in ((0, some(3)), (60, some(4)), (120, some(5)), (180, {"doge": H.NOBODY}), (day, some(5)), (2 * day, some(6)), (30 * day, some(6))):
            b = H.watcher_block(b, R.stamp(DAY + when), x)
            H.watchers_fit(b)
        self.assertEqual([r[:2] for r in b["chains"]["doge"]], [[R.stamp(DAY + 120), 5], [R.stamp(DAY + 2 * day), 6]])

    def test_a_table_never_read_is_null(self):
        self.update(table_=False)
        doc = H.load(self.path)
        self.assertEqual((doc["traffic"], doc["speed"]), (None, None))

    def test_an_older_table_does_not_replace_a_newer_one(self):
        self.update()
        old = H.load(self.path)["traffic"]
        self.update(table_=table(end=DAY))
        self.assertEqual(H.load(self.path)["traffic"], old)

    def test_a_damaged_file_is_refused_and_left_as_it_is(self):
        self.update()
        good = json.loads(self.path.read_text())
        spoiled = [b"", b"{", b"[]", b"\xff", json.dumps(good | {"schema": 2}).encode(), json.dumps(good | {"sample": True}).encode(), json.dumps({k: v for k, v in good.items() if k != "alarms"}).encode()]
        for change in (lambda d: d["reserves"]["coins"][0]["runs"][0].pop(), lambda d: d["reserves"]["runs"].append("x"), lambda d: d["reserves"]["coins"][0]["runs"][0].__setitem__(1, "fine"),
                       lambda d: d["reserves"]["coins"][0]["runs"][0].__setitem__(2, "ten"), lambda d: d["traffic"].pop("read_to"), lambda d: d["alarms"]["rows"][0].pop("state"),
                       lambda d: d["reserves"]["coins"][0]["runs"][0].append(None), lambda d: d["reserves"]["coins"][0]["runs"][0].extend([None] * 3),
                       lambda d: d["reserves"]["coins"][0]["runs"].append(["2030-01-01T00:00:00Z", *H.UNREAD]), lambda d: d["reserves"]["runs"].append(d["reserves"]["runs"][0]),
                       lambda d: d["reserves"].update(days=[["2026-03-01", at("2026-03-01"), 1]] * 2), lambda d: d["reserves"].update(read_to=at("2026-03-01")),
                       lambda d: d["watchers"].update(columns=["time"]), lambda d: d["watchers"]["chains"]["doge"][0].pop(), lambda d: d["watchers"]["chains"]["doge"][0].__setitem__(1, "3"),
                       lambda d: d["watchers"]["chains"]["doge"][0].__setitem__(3, "1,5"), lambda d: d["watchers"]["chains"]["doge"][0].__setitem__(1, None), lambda d: d["watchers"].pop("read_to"),
                       lambda d: d["watchers"]["chains"]["doge"].append(d["watchers"]["chains"]["doge"][0])):
            doc = copy.deepcopy(good)
            change(doc)
            spoiled.append(json.dumps(doc).encode())
        for raw in spoiled:
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError, msg=raw[:60]):
                self.update()
            self.assertEqual(self.path.read_bytes(), raw)

    def test_a_write_that_breaks_off_leaves_the_file_whole(self):
        self.update()
        before = self.path.read_bytes()
        with mock.patch.object(os, "replace", side_effect=OSError("full")), self.assertRaises(OSError):
            self.update(at_=self.at + 60, table_=False)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["history.json"])
        seen = []
        real = os.replace
        with mock.patch.object(os, "replace", side_effect=lambda a, b: (seen.append(json.loads(pathlib.Path(a).read_text())), real(a, b))):
            self.update(at_=self.at + 60, table_=False)
        self.assertEqual(seen[0], json.loads(self.path.read_text()))

    def failed(self, when):
        assets = R.load_assets(json.loads((ROOT / R.TOKEN_MAP).read_text())["tokens"])[0]
        return R.failure_doc(assets, "x", R.stamp(when), None)

    def test_a_failed_reserve_check_is_kept_as_not_read(self):
        self.update()
        read_to = self.custody["bridge"]["read_to"]
        for n in (600, 1200):
            self.update(custody_=self.failed(self.at + n), at_=self.at + n)
            b = H.load(self.path)["reserves"]
            self.assertEqual((b["read_to"], b["missed"]), (read_to, R.stamp(self.at + n)))
            self.assertTrue(all(c["runs"][-1][1:] == list(H.UNREAD) for c in b["coins"]))
        later = copy.deepcopy(self.custody)
        later["bridge"]["read_to"] = R.stamp(self.at + 1800)
        self.update(custody_=later, at_=self.at + 1800)
        b = H.load(self.path)["reserves"]
        self.assertEqual((b["read_to"], b["missed"]), (R.stamp(self.at + 1800), None))

    def test_a_check_that_failed_for_days_is_read_up_to_its_last_good_run(self):
        self.update()
        for n in range(1, 6):
            self.update(custody_=self.failed(self.at + n * 86400), at_=self.at + n * 86400)
        b = H.load(self.path)["reserves"]
        self.assertTrue(b["days"] and all(t > b["days"][0][1] for t in b["runs"]), "the good run is not in a closed day")
        self.assertEqual((b["read_to"], b["missed"]), (self.custody["bridge"]["read_to"], R.stamp(self.at + 5 * 86400)))

    def test_a_check_that_was_never_read_is_null(self):
        self.update(custody_=self.failed(self.at))
        self.assertIsNone(H.load(self.path)["reserves"])

    def test_the_day_of_a_good_and_then_a_failed_run_ends_with_the_good_one(self):
        b = block_of(run_at(at("2026-03-01", 10)), run_at(at("2026-03-01", 15), *H.UNREAD), run_at(at("2026-03-09"), *H.UNREAD))
        self.assertEqual((b["days"], b["read_to"], b["missed"]), ([["2026-03-01", at("2026-03-01", 10), 2]], at("2026-03-01", 10), at("2026-03-09")))
        self.assertEqual(H.Reserves(b).block(), b)

    def refused(self, words, **what):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, words):
            self.update(**what)
        self.assertEqual(self.path.read_bytes(), before)

    def read_at(self, when):
        doc = copy.deepcopy(self.custody)
        doc["bridge"]["read_to"] = R.stamp(when)
        return doc

    def test_a_run_whose_day_is_closed_is_named_and_nothing_is_written(self):
        for n in (0, 4):
            self.update(custody_=self.read_at(self.at + n * 86400), at_=self.at + n * 86400)
        late = self.at + 600
        self.refused(f"the run of {R.stamp(late)} is not added, its day is closed", custody_=self.read_at(late), at_=self.at + 4 * 86400 + 60)

    def test_a_run_of_the_future_in_the_file_is_named_and_nothing_is_written(self):
        self.update()
        ahead = self.at + 365 * 86400
        self.update(custody_=self.read_at(ahead), at_=ahead)
        self.refused(f"the history holds a run of the future, {R.stamp(ahead)}", custody_=self.read_at(self.at + 3600), at_=self.at + 3600)

    def test_every_time_in_the_file_is_looked_at(self):
        self.update()
        good, ahead = H.load(self.path), R.stamp(self.at + H.AHEAD + 1)
        H.build(good | {"alarms": good["alarms"] | {"read_to": R.stamp(self.at + H.AHEAD)}}, at=self.at)
        spoiled = [good | {k: good[k] | {"read_to": ahead}} for k in H.BLOCKS]
        spoiled += [good | {"reserves": good["reserves"] | {k: [*good["reserves"][k], x]}} for k, x in (("runs", ahead), ("days", ["2026-03-01", ahead, 1]))]
        for doc in spoiled:
            with self.assertRaisesRegex(ValueError, f"a run of the future, {ahead}"):
                H.build(doc, at=self.at)

    def test_other_words_in_the_code_leave_the_file_usable(self):
        self.update()
        doc = json.loads(self.path.read_text())
        doc["reserves"] |= {"source": "other words", "rule": "other words", "run_columns": ["x"]}
        self.path.write_text(json.dumps(doc))
        with mock.patch.object(H, "KEEP_DAYS", 3):
            self.assertTrue(self.update(at_=self.at + 60))
            self.assertIn("the 3 days before it", H.load(self.path)["reserves"]["rule"])

    def test_figures_of_another_form_are_refused(self):
        self.update()
        good = json.loads(self.path.read_text())
        first = lambda d: next(c for c in d["reserves"]["coins"] if c["runs"][0][2] is not None)["runs"][0]
        for column, value in ((4, "-Infinity"), (4, -5), (4, "-1e400"), (4, "999"), (4, "NaN"), (4, None), (2, None), (2, "1,5"), (3, "5."), (3, "\u0665"), (3, True)):
            doc = copy.deepcopy(good)
            first(doc)[column] = value
            self.path.write_text(json.dumps(doc))
            with self.assertRaises(ValueError, msg=value):
                H.load(self.path)
        for low in ("-Infinity", -5, "1e3"):
            with self.assertRaises(ValueError, msg=low):
                H.Reserves(self.with_low(low))
        H.Reserves(self.with_low("-3"))

    @staticmethod
    def with_low(low):
        b = json.loads(json.dumps(block_of(run_at(at("2026-03-01")), run_at(at("2026-03-09")))))
        rows_of(b)[0][5:7] = [low, at("2026-03-01")]
        return b

    def test_amounts_longer_than_a_decimal_context_are_compared_exactly(self):
        long = "123456789012345678901234567890.000000000000000001"
        row = lambda diff: H.Reserves(block_of(run_at(at("2026-03-01"), held=long, owed="0", diff=diff)))
        row(long)
        with self.assertRaisesRegex(ValueError, "held less owed"):
            row(long[:-1] + "2")


class Backfill(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.state = self.dir / "state"
        self.state.mkdir()
        for obj, name, value in ((R, "load_table", table(trigger(1, DAY, DAY + 9))), (flows, "load_price_table", PRICES)):
            patch = mock.patch.object(obj, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        self.kept = kept_file(custody())
        (self.state / "reserves-20260101T000000Z.json").write_text(json.dumps(self.kept))

    def fill(self):
        said = []
        return H.backfill(self.dir / "history.json", self.state, said.append), "\n".join(said), (self.dir / "history.json").read_bytes()

    def test_twice_is_the_same(self):
        a, b = self.fill(), self.fill()
        self.assertEqual((a[0], b[0], a[2]), (0, 0, b[2]))
        self.assertIn("unchanged", b[1])
        doc = json.loads(a[2])
        self.assertIsNone(doc["alarms"])
        self.assertEqual((doc["traffic"]["transfers_counted"], len(doc["reserves"]["runs"])), (1, 1))

    def test_the_report_counts_one_as_one_and_takes_the_middle_wait(self):
        rows = lambda n: table(*[trigger(k, DAY, DAY + (k + 1) * HOUR, amount="1") for k in range(n)])
        for n, words, middle in ((1, "1 transfer whose fees", "1.00"), (2, "2 transfers whose fees", "1.00"), (3, "3 transfers whose fees", "2.00"), (10, "10 transfers whose fees", "5.00")):
            with mock.patch.object(R, "load_table", return_value=rows(n)):
                said = self.fill()[1]
            self.assertIn(words, said)
            self.assertIn(f"middle wait {middle} hours", said)

    def test_a_late_run_is_named(self):
        for day in ("20260102", "20260109"):
            doc = copy.deepcopy(self.kept)
            doc["read_window"][1] = f"{day[:4]}-{day[4:6]}-{day[6:]}T00:00:00Z"
            (self.state / f"reserves-{day}T000000Z.json").write_text(json.dumps(doc))
        (self.state / "reserves-20260101T000000Z.json").unlink()
        self.fill()
        doc["read_window"][1] = "2026-01-02T05:00:00Z"
        (self.state / "reserves-20260102T050000Z.json").write_text(json.dumps(doc))
        self.assertIn("not added, its day is closed: 2026-01-02T05:00:00Z", self.fill()[1])

    def test_a_file_that_cannot_be_used_is_named_and_the_rest_is_taken(self):
        (self.state / "reserves-20260102T000000Z.json").write_text("{")
        (self.state / "reserves-20260103T000000Z.json").write_text(json.dumps(self.kept | {"replayed_from": "x"}))
        (self.state / "reserves-baseline-copy.json").write_text("{}")
        code, said, raw = self.fill()
        self.assertEqual((code, said.count("LEFT OUT"), len(json.loads(raw)["reserves"]["runs"])), (3, 3, 1))

    def test_a_table_that_cannot_be_read_is_not_read(self):
        with mock.patch.object(R, "load_table", side_effect=ValueError("broken")):
            code, said, raw = self.fill()
        self.assertEqual((code, json.loads(raw)["traffic"]), (3, None))
        self.assertIn("NOT READ the trigger table", said)

    def test_without_a_memory_the_log_of_the_file_stays(self):
        (self.state / "alarms-seen.json").write_text(json.dumps(memory(at("2026-01-01"), a=entry(at("2026-01-01")))))
        self.fill()
        (self.state / "alarms-seen.json").unlink()
        doc = json.loads(self.fill()[2])
        self.assertEqual((len(doc["alarms"]["rows"]), doc["alarms"]["missed"]), (1, None))

    def test_the_command_writes_only_where_it_is_told(self):
        with mock.patch.object(H, "STATE", self.state), mock.patch.object(H, "FILE", self.dir / "page/history.json"), contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(H.backfill, "__defaults__", (self.state, print)):
            self.assertEqual(H.main(["--out", str(self.dir / "look")]), 0)
        self.assertTrue((self.dir / "look/history.json").exists())
        self.assertFalse((self.dir / "page").exists())
        self.assertNotIn(str(self.dir), out.getvalue())


@unittest.skipUnless((ROOT / "state/ergo-scan/triggers.jsonl").exists(), "needs the trigger table")
class OurTable(unittest.TestCase):
    def test_every_transfer_is_counted_once_or_named(self):
        rows = [json.loads(x) for x in (ROOT / "state/ergo-scan/triggers.jsonl").read_text().splitlines()]
        prices = flows.load_price_table()
        t = H.traffic_of(table(*rows), prices, ASSETS)
        self.assertEqual(t["transfers_counted"] + sum(x["transfers"] for x in t["left_out"]), len(rows))
        self.assertTrue(set(t["chains"]) == set(status.CHAINS))
        self.assertTrue(all((r[9] is None) == (r[8] == "unpriced") for r in t["rows"]))
        self.assertTrue(all(c["decimals"] is not None for c in t["coins"]))


if __name__ == "__main__":
    unittest.main()
