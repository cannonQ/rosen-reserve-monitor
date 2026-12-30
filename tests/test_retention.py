"""Offline tests of checks/retention.py, on made-up folders. No network.   python3 -m unittest tests.test_retention"""
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import reserves as R, retention as K, run, transfer_history, triggers as T  # noqa: E402

AT = R.seconds("2031-06-30T12:00:00Z")
ACCEPTED = "2031-01-01T00:00:00Z"
DAY = 86400
ADA = "cardano:ADA"
utc = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t))


def h(n):
    return f"{n:064x}"


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.outside = pathlib.Path(t.name) / "outside"
        self.root = pathlib.Path(t.name) / "monitor"
        for d in (self.outside, *(self.root / x for x in ("state", "dashboard", "reference", ".cache/run", ".cache/ws3/runs"))):
            d.mkdir(parents=True)
        shutil.copy(ROOT / R.TOKEN_MAP, self.root / R.TOKEN_MAP)
        entry = {"balance": 0, "decimals": 6, "reason": "x", "accepted": ACCEPTED}
        self.baseline({"assets": {ADA: entry}, "reviewed_unpaid_events": {}, "history": [{"asset": ADA, "to": 0}]})
        self.memory, self.listed, self.table = {}, set(), {"triggers": {}}

    def baseline(self, doc):
        (self.root / "state/reserve-baseline.json").write_text(json.dumps(doc))

    def replies(self, t, content=("events.json.gz",)):
        p = self.root / ".cache/ws3/runs" / K.compact(t)
        p.mkdir()
        for name in content:
            (p / name).write_text("x")
        return p

    def report(self, t, finished=True):
        p = self.root / ".cache/run" / K.compact(t)
        (p / "triggers").mkdir(parents=True)
        for name in ("payouts.txt", "payouts.errors.txt", "triggers/inputs.json.gz", *(["summary.txt"] if finished else [])):
            (p / name).write_text("x")
        return p

    def reserve(self, t, rest=0, held=("w",), coins=(ADA,), alarms=(), costs=True):
        """A file of the reserve check in which the coin has this rest. costs=False: no mark rests on it."""
        n = lambda raw: {"raw": raw, "decimals": 6}
        a = {"key": ADA, "home_chain": "cardano", "asset": "ADA", "status": "short", "baseline": {"accepted": ACCEPTED, "balance": n(0)}, "balance": n(-rest), "dust": n(10),
             "custody": {"by_wallet": [{"address": w, "raw": 5} for w in held]},
             "running_costs": {"status": "measured", "rule": R.ALLOWANCE_RULE, "since": ACCEPTED, "allowed": n(0), "rest": n(rest), "fall": n(max(0, rest)), "not_explained": n(rest), "above_the_mark": n(0)}}
        if not costs:
            a |= {"running_costs": None, "custody": {"by_wallet": []}}
        p = self.root / f"state/reserves-{K.compact(t)}.json"
        p.write_text(json.dumps({"read_window": [R.stamp(t + 60), R.stamp(t + 120)], "alarms": list(alarms), "assets": {k: a for k in coins}}))
        return p

    def payout(self, t, rows=(), days=30, alarms=()):
        """rows: (number, time, event) of matched payouts."""
        c = {"covered": True, "payouts_checked": True, "not_covered": [], "alarms": list(alarms),
             "rows": [{"txid": h(n), "time": utc(at), "class": "matched", "event": {"id": n, "eventId": h(event)}} for n, at, event in rows]}
        p = self.root / f"state/payout-replay-{K.compact(t)}.json"
        p.write_text(json.dumps({"run": utc(t), "since": utc(t - days * DAY), "exit": 0, "chains": {"firo": c}}))
        return p

    def plan(self, at=AT):
        return {x.path: x.why for x in K.plan(self.root, at, self.memory, self.listed, run.keys_raised, self.table)}

    def gone(self, at=AT):
        return sorted(p.name for p, why in self.plan(at).items() if why is None)

    def clean_up(self, at=AT, block=None):
        report = self.root / "removed.txt"
        return K.clean_up(self.root, at, at if block is None else block, report, entries=self.memory, listed=self.listed, raised=run.keys_raised, table=self.table)

    def everything(self):
        return {p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if not p.is_dir() or p.is_symlink()}


class Rule(Case):
    def test_seven_days_then_one_a_day_then_none(self):
        make = {"reports": self.report, "replies": self.replies, "payouts": self.payout}
        for how, one in make.items():
            with self.subTest(how):
                self.setUp()
                one = {"reports": self.report, "replies": self.replies, "payouts": self.payout}[how]
                noon = lambda days: AT - days * DAY
                kept = [one(noon(0)), one(noon(6) - 3600), one(noon(6)), one(noon(7)), one(noon(8) + 60), one(noon(96) + 60), one(noon(97))]
                gone = [one(noon(7) - 1), one(noon(8)), one(noon(8) - 3600), one(noon(96)), one(noon(97) - 1), one(noon(98)), one(noon(200))]
                plan = self.plan()
                self.assertEqual({p.name for p, why in plan.items() if why is None}, {p.name for p in gone})
                self.assertEqual({p.name for p, why in plan.items() if why}, {p.name for p in kept})

    def test_the_day_is_the_utc_day_of_the_name(self):
        midnight = R.seconds("2031-06-01T00:00:00Z")
        a, b, c = self.payout(midnight - 1), self.payout(midnight), self.payout(midnight + 1)
        self.payout(AT)
        for p in (a, b, c):     # the times of the file system say nothing
            os.utime(p, (AT, AT))
        self.assertEqual(self.gone(), [b.name])

    def test_the_newest_is_never_removed(self):
        old = AT - 500 * DAY
        for p in (self.replies(old), self.report(old), self.reserve(old), self.payout(old)):
            self.assertIn(p, [q for q, why in self.plan().items() if why == "the newest"])
        self.assertEqual(self.gone(), [])

    def test_the_last_run_of_a_day_that_did_not_finish(self):
        t = AT - 20 * DAY
        self.replies(AT), self.report(AT), self.reserve(AT)
        first, good, broken = (self.replies(t + n) for n in range(3))
        self.reserve(t), self.reserve(t + 1)
        report, cut = self.report(t), self.report(t + 1, finished=False)
        plan = self.plan()
        self.assertEqual([bool(plan[p]) for p in (first, good, broken, report, cut)], [False, True, True, True, True])

    def test_a_run_of_the_future_is_left(self):
        self.payout(AT + 400 * DAY)
        self.payout(AT)
        self.payout(AT - 8 * DAY)
        self.assertEqual(self.gone(), [])

    def test_a_run_of_the_future_is_not_the_newest(self):
        """A clock was wrong once, and a check has failed since. Its last file stays."""
        self.payout(AT + 400 * DAY), self.reserve(AT + 400 * DAY, costs=False)
        real = [self.payout(AT - 200 * DAY), self.reserve(AT - 200 * DAY, costs=False)]
        self.assertEqual([self.plan()[p] for p in real], ["the newest"] * 2)
        q = self.reserve(AT - 300 * DAY, coins=(ADA, "ergo:RSN"), costs=False)
        for p, more in ((self.root / f"state/reserves-{K.compact(AT + 400 * DAY)}.json", None), (real[1], {"status": "not read"})):
            doc = json.loads(p.read_text())
            doc["assets"]["ergo:RSN"] = more or doc["assets"][ADA]
            p.write_text(json.dumps(doc))
        self.assertEqual(self.plan()[q], "the newest in which a coin was read")


class Needed(Case):
    def old(self, days=120):
        return AT - days * DAY

    def test_a_run_that_is_named_is_kept(self):
        names = ("README.md", "reference/a.md", "tests/test_x.py", "state/trigger-reviewed.json", "dashboard/history.json")
        self.replies(AT)
        for n, name in enumerate(names):
            p = self.replies(self.old() + n)
            self.assertIsNone(self.plan()[p])
            (self.root / name).parent.mkdir(exist_ok=True)
            (self.root / name).write_text(f"see .cache/ws3/runs/{p.name}, it is there")
            self.assertEqual(self.plan()[p], f"named in {name}")
        p = self.replies(self.old() - 60)
        (self.root / "README.md").write_text(f"the run of {R.stamp(self.old() - 60)}")
        self.assertEqual(self.plan()[p], "named in README.md")

    def test_the_reserve_file_that_a_named_run_compares_with(self):
        self.reserve(AT)
        a, b = self.reserve(self.old() - 50, costs=False), self.reserve(self.old() - 10, costs=False)
        self.assertIsNone(self.plan()[b])
        self.replies(AT)
        p = self.replies(self.old())
        (self.root / "README.md").write_text(p.name)
        plan = self.plan()
        self.assertEqual((plan[b], plan[a]), (f"a replay of {p.name} compares with it", None))

    def test_the_run_of_the_baseline(self):
        self.reserve(AT)
        p = self.reserve(R.seconds(ACCEPTED) - 120, costs=False)       # it was read to the time of the baseline
        self.assertEqual(self.plan()[p], "its read time is named in state/reserve-baseline.json")

    def test_the_run_behind_an_open_alarm(self):
        runs = []
        for t in (self.old(), self.old() + 3600, AT - 600):
            runs.append([self.report(t), self.payout(t + 60), self.replies(t + 120), self.reserve(t + 120, costs=False)])
        entry = {"state": "open", "last_seen": R.stamp(self.old() + 300), "text": "x"}
        self.memory = {"a": entry}
        plan = self.plan()
        self.assertEqual({plan[p] for p in runs[0]}, {"from the run that last raised an alarm that is still open"})
        self.assertEqual({plan[p] for p in runs[1]}, {None})
        self.memory = {"a": entry | {"state": "cleared"}}
        self.assertEqual({self.plan()[p] for p in runs[0]}, {None})

    def test_the_newest_file_that_raises_a_reviewed_alarm(self):
        alarm = {"kind": "UNMATCHED SPEND", "chain": "firo", "time": utc(self.old() - DAY), "txid": h(5), "event": None, "line": "UNMATCHED SPEND x"}
        a, b = self.payout(self.old(), alarms=[alarm]), self.payout(self.old() + 60, alarms=[alarm])
        self.payout(AT)
        self.assertEqual(self.gone(), [a.name, b.name])
        self.listed = {f"payouts/unmatched-spend/firo/{h(5)}"}
        self.assertEqual(self.gone(), [a.name])

    def marks(self):
        base = R.load_baseline(self.root / "state/reserve-baseline.json")
        got = R.read_marks(self.root / "state", "20991231T000000Z", base, run.token_assets()[0])
        return got["assets"][ADA]["raw"], got["held"]

    def test_the_marks_stay_the_same(self):
        """The mark is the lowest level that held for six hours. The files it rests on stay, and no lower one comes out of what is left."""
        cases = {"the lowest is old": [(120, 0, 50), (120, 7, 40), (60, 0, 90), (60, 7, 95)],
                 "a high rest between two low ones": [(60, 0, 5), (60, 3, 90), (60, 7, 5), (59, 0, 5), (59, 3, 80), (59, 9, 6), (58, 0, 90), (58, 9, 90)],
                 "a mark that is negative": [(100, 0, -7), (100, 8, -9), (99, 1, 0)]}
        for how, runs in cases.items():
            with self.subTest(how):
                self.setUp()
                for days, hours, rest in runs + [(1, 0, 100), (0, 0, 100)]:
                    self.reserve(AT - days * DAY + hours * 3600, rest)
                before, there = self.marks(), len(self.everything())
                self.clean_up()
                self.assertEqual(self.marks(), before)
                self.assertLess(len(self.everything()) - 1, there + (how != "the lowest is old"))

    def test_without_the_rule_for_the_marks_they_would_change(self):
        for days, hours, rest in ((120, 0, 50), (120, 7, 40), (1, 0, 100), (0, 0, 100)):
            self.reserve(AT - days * DAY + hours * 3600, rest)
        before = self.marks()
        with mock.patch.object(K, "for_the_marks"):
            self.clean_up()
        self.assertNotEqual(self.marks(), before)

    def test_the_newest_run_with_measured_costs_stays(self):
        """While the history of a chain cannot be read, a fall is compared with that run."""
        for days in (130, 120):
            self.reserve(AT - days * DAY)
        for days in (110, 0):
            p = self.reserve(AT - days * DAY)
            doc = json.loads(p.read_text())
            doc["assets"][ADA]["running_costs"]["status"] = "not read"
            p.write_text(json.dumps(doc))
        last = lambda: R.read_marks(self.root / "state", "20991231T000000Z", R.load_baseline(self.root / "state/reserve-baseline.json"), run.token_assets()[0])["assets"][ADA]["last"]
        before = last()
        self.assertEqual(before["file"], f"reserves-{K.compact(AT - 120 * DAY)}.json")
        self.clean_up()
        self.assertEqual(last(), before)

    def test_a_wallet_that_held_coin_stays_known(self):
        self.reserve(AT - 120 * DAY, held=("w", "cold"))
        for n in range(3):
            self.reserve(AT - n * DAY)
        before = self.marks()
        self.clean_up()
        self.assertEqual((self.marks(), before[1]), (before, {ADA: ["cold", "w"]}))

    def test_runs_whose_level_is_not_settled(self):
        """The monitor stood still for a long time. The runs of the last six hours before that are not settled until a new one is there."""
        t = AT - 30 * DAY
        rows = [self.reserve(t + n * 3600, 10 - n) for n in range(3)]
        self.assertEqual([bool(self.plan()[p]) for p in rows], [True] * 3)

    def test_a_reserve_file_that_cannot_be_used_stays(self):
        self.reserve(AT)
        p, q = self.reserve(self.old()), self.reserve(self.old() + 9)
        p.write_text("{")
        doc = json.loads(q.read_text())
        doc["assets"][ADA]["running_costs"]["rest"]["raw"] = 777
        q.write_text(json.dumps(doc))
        self.assertIn("cannot be read", self.plan()[p])
        self.assertIn("cannot use it", self.plan()[q])

    def test_the_newest_reading_of_a_coin(self):
        self.reserve(AT, coins=(ADA,))
        p, q = self.reserve(self.old(), coins=(ADA, "ergo:RSN"), costs=False), self.reserve(self.old() + 9, coins=(ADA, "ergo:RSN"), costs=False)
        doc = json.loads((self.root / f"state/reserves-{K.compact(AT)}.json").read_text())
        doc["assets"]["ergo:RSN"] = {"status": "not read"}
        (self.root / f"state/reserves-{K.compact(AT)}.json").write_text(json.dumps(doc))
        before = R.previous_balances(self.root / "state", "20991231T000000Z")
        plan = self.plan()
        self.assertEqual((plan[p], plan[q]), (None, "the newest in which a coin was read"))
        self.clean_up()
        self.assertEqual(R.previous_balances(self.root / "state", "20991231T000000Z"), before)

    def test_what_the_trigger_check_takes_from_the_payout_files(self):
        """A payout a day for 400 days, a run a day over 30 days. The rows stay the same, with about one old file a month."""
        paid = [(n, AT - n * DAY - 60, 1000 + n) for n in range(400)]
        for n in range(370):
            self.payout(AT - n * DAY, [x for x in paid if AT - (n + 30) * DAY <= x[1] <= AT - n * DAY])
        before = T.load_payouts(self.root / "state")["rows"]
        self.clean_up()
        self.assertEqual(T.load_payouts(self.root / "state")["rows"], before)
        left = [x for x in K.look(self.root) if x.time < AT - 97 * DAY]
        self.assertIn(len(left), range(8, 12))
        for later in range(1, 40):
            self.payout(AT + later * DAY)
            self.clean_up(AT + later * DAY)
            self.assertEqual(T.load_payouts(self.root / "state")["rows"], before)

    def test_a_payout_that_was_judged_otherwise_later(self):
        t = self.old()
        a, b = self.payout(t, [(1, t - 60, 7)]), self.payout(t + 60, [(1, t - 60, 8)])
        self.payout(AT)
        self.assertEqual(self.gone(), [a.name])
        (self.root / "README.md").write_text(a.name)
        self.assertEqual(self.gone(), [])

    def test_a_closed_trigger_without_a_payout_stays_covered(self):
        t = self.old()
        a, b = self.payout(t), self.payout(t + 60)
        self.payout(AT)
        self.assertEqual(self.gone(), [a.name, b.name])
        self.table = {"triggers": {"x": {"event": h(9), "to": "firo", "time": t - 9 * DAY, "spent": {"kind": "reward", "time": t - 8 * DAY}}}}
        self.assertEqual(self.gone(), [a.name])


class Removal(Case):
    def test_only_what_the_monitor_made(self):
        t = AT - 200 * DAY
        self.replies(AT), self.report(AT), self.payout(AT), self.reserve(AT)
        name = K.compact(t)
        strange = ["state/reserves.json", "state/custody-by-chain.json", f"state/reserves-{name}.json.bak", f"state/payout-replay-{name}.txt", "state/payout-replay-20319999T000000Z.json",
                   f"state/ergo-scan/reserves-{name}.json", f".cache/ergo-scan/run-{name}/inputs.json.gz", f".cache/run/{name}x/summary.txt", f".cache/run/{K.compact(t + 1)}", f".cache/{name}/a"]
        for x in strange:
            (self.root / x).parent.mkdir(parents=True, exist_ok=True)
            (self.root / x).write_text("{}")
        with_more, with_folder = self.replies(t + 2, ("events.json.gz", "my notes.txt")), self.report(t + 3)
        (with_folder / "triggers/more").mkdir()
        self.replies(t), self.report(t), self.payout(t)
        kept = self.everything() - {f".cache/ws3/runs/{name}/events.json.gz", f"state/payout-replay-{name}.json", *(f".cache/run/{name}/{x}" for x in (
            "payouts.txt", "payouts.errors.txt", "triggers/inputs.json.gz", "summary.txt"))}
        plan = self.plan()
        self.assertEqual(plan[with_more], "it holds my notes.txt, which is not a file of the monitor")
        self.assertEqual(plan[with_folder], "it holds triggers/more, which is not a file of the monitor")
        said, = self.clean_up()
        self.assertEqual(self.everything(), kept | {"removed.txt"})
        self.assertTrue(said.startswith("Old run files: 3 removed (1 report folder, 1 folder of saved replies, 1 payout file), 0.0 MB. The page keeps its history of those runs, "
                                        "but they can no longer be replayed. List: removed.txt"), said)
        self.assertIn(f"  state/payout-replay-{name}.json  0.0 MB  older than 97 days", (self.root / "removed.txt").read_text())

    def test_the_record_of_transfers_is_never_removed(self):
        """However old and large it is, and whatever times are in it, while other files go."""
        path, t = self.root / transfer_history.SHOWN, AT - 900 * DAY
        path.write_text(f'{{"event": 90001, "first_seen": "{R.stamp(t)}"}}\n' * 1000)
        os.utime(path, (t, t))
        raw = path.read_bytes()
        gone = [self.payout(t), self.reserve(t, costs=False)]
        self.payout(AT), self.reserve(AT)
        self.assertNotIn(path, self.plan())
        said = self.clean_up()
        self.assertEqual(([p.exists() for p in gone], path.read_bytes()), ([False] * 2, raw), said)
        for _, pattern, is_folder in K.GROUPS.values():
            self.assertTrue(is_folder or not re.fullmatch(pattern, path.name))

    def test_no_link_is_followed(self):
        t = AT - 200 * DAY
        self.replies(AT), self.payout(AT)
        real = self.replies(t)
        shutil.move(real, self.outside / "folder")
        real.symlink_to(self.outside / "folder")
        inside = self.replies(t + 1)
        (inside / "start.json.gz").symlink_to(self.outside / "folder/events.json.gz")
        file = self.root / f"state/payout-replay-{K.compact(t)}.json"
        (self.outside / "p").write_text("{}")
        file.symlink_to(self.outside / "p")
        before = self.everything()
        self.assertEqual(self.clean_up(), ["Old run files: none to remove"])
        self.assertEqual(self.everything(), before)
        self.assertTrue((self.outside / "folder/events.json.gz").exists())
        # the whole folder of runs is a link
        shutil.move(self.root / ".cache", self.outside / "cache")
        (self.root / ".cache").symlink_to(self.outside / "cache")
        (self.outside / "cache/ws3/runs" / K.compact(t + 5)).mkdir()
        self.assertEqual([x for x in K.look(self.root) if x.group != K.PAYOUTS], [])

    def test_a_link_that_comes_between_the_plan_and_the_removal(self):
        self.replies(AT), self.replies(AT - 200 * DAY)
        items = K.plan(self.root, AT, {}, set(), run.keys_raised, self.table)
        shutil.move(self.root / ".cache", self.outside / "cache")
        (self.root / ".cache").symlink_to(self.outside / "cache")
        gone, failed = K.remove(items, self.root)
        self.assertEqual((gone, len(failed)), ([], 1))

    def swapped(self, path):
        """A link in the place of this file or folder, to a copy of it outside."""
        out = self.outside / path.name
        shutil.move(path, out)
        path.symlink_to(out)
        return out

    LINK = "OSError: a part of the way to it is a link now"

    def test_a_run_folder_that_becomes_a_link_after_the_plan(self):
        self.report(AT), self.payout(AT)
        folder, file = self.report(AT - 200 * DAY), self.payout(AT - 200 * DAY)
        items = K.plan(self.root, AT, {}, set(), run.keys_raised, self.table)
        out, one = self.swapped(folder), self.swapped(file)
        before = sorted(self.outside.rglob("*"))
        gone, failed = K.remove(items, self.root)
        self.assertEqual((gone, sorted(x[1:] for x in failed)), ([], [(self.LINK, 0, 1), (self.LINK, 0, 4)]))
        self.assertEqual(sorted(self.outside.rglob("*")), before)
        self.assertTrue((out / "summary.txt").exists() and one.exists())
        self.assertTrue(folder.is_symlink() and file.is_symlink())      # the links are not the monitor's own either

    def test_an_inner_folder_that_becomes_a_link_after_the_plan(self):
        """Also when the link comes after the last look at the way, which the second round stands for."""
        self.report(AT)
        for check in (K.real_folder, lambda root, name: root / name):
            folder = self.report(AT - 200 * DAY)
            items = K.plan(self.root, AT, {}, set(), run.keys_raised, self.table)
            out = self.swapped(folder / "triggers")
            with mock.patch.object(K, "real_folder", check):
                gone, (failed,) = K.remove(items, self.root)
            self.assertEqual((gone, failed[1] == self.LINK, (out / "inputs.json.gz").exists()), ([], check is K.real_folder, True))
            shutil.rmtree(folder), shutil.rmtree(out)

    def test_the_plan_removes_nothing(self):
        self.payout(AT), self.payout(AT - 200 * DAY), self.payout(AT - 20 * DAY), self.payout(AT - 20 * DAY - 60)
        before = self.everything()
        items = K.plan(self.root, AT, {}, set(), run.keys_raised, self.table)
        text = "\n".join(K.lines_of(items, self.root, AT))
        self.assertEqual(self.everything(), before)
        for words in ("To remove: 2, 0.0 MB", "older than 97 days", f"older than 7 days, and not the last run of {K.day(AT - 20 * DAY)}", "Kept, although older than 7 days: 1",
                      f"the last run of {K.day(AT - 20 * DAY)}", "Kept, not older than 7 days: 1"):
            self.assertIn(words, text)

    def refused(self, name):
        """As if the file with this name could not be removed."""
        real = os.unlink

        def unlink(p, *more, **k):
            if p == name and k.get("dir_fd") is not None and os.readlink(f"/proc/self/fd/{k['dir_fd']}").startswith(os.path.realpath(self.root)):
                raise PermissionError(13, "Permission denied")
            real(p, *more, **k)
        return mock.patch.object(os, "unlink", unlink)

    def test_a_folder_that_is_removed_in_part(self):
        self.report(AT)
        p = self.report(AT - 200 * DAY)
        with self.refused("summary.txt"):
            said = self.clean_up()
        self.assertEqual(said, ["Old run files: none removed completely", f"  not removed completely: .cache/run/{p.name}, 2 of 4 files are gone, PermissionError: Permission denied"])
        self.assertTrue((p / "summary.txt").exists())
        self.assertIn("1 removed (1 report folder)", self.clean_up()[0])        # the next run ends it
        self.assertFalse(p.exists())

    def test_a_file_that_cannot_be_removed(self):
        self.payout(AT)
        a, b = self.payout(AT - 200 * DAY), self.payout(AT - 201 * DAY)
        with self.refused(a.name):
            said = self.clean_up()
        self.assertIn("1 removed (1 payout file)", said[0])
        self.assertEqual(said[1:], [f"  not removed: state/{a.name}, PermissionError: Permission denied"])
        self.assertEqual((a.exists(), b.exists()), (True, False))
        self.assertIn("1 removed", self.clean_up()[0])      # the next run

    def test_nothing_goes_when_it_is_not_known_what_is_needed(self):
        self.payout(AT), self.payout(AT - 200 * DAY)
        before = self.everything()
        for how, change in (("clock", lambda: None), ("baseline", lambda: (self.root / "state/reserve-baseline.json").write_text("{")),
                            ("payouts", lambda: (self.root / f"state/payout-replay-{K.compact(AT - 3 * DAY)}.json").write_text("{"))):
            with self.subTest(how):
                change()
                said, = self.clean_up(block=AT - 3 * DAY if how == "clock" else None)
                self.assertIn("none removed", said)
        self.assertLessEqual(before, self.everything())
        self.assertIn("does not confirm the clock", K.clean_up(self.root, AT, None, self.root / "x")[0])

    def test_a_list_that_cannot_be_written_stops_the_removal(self):
        self.payout(AT)
        p = self.payout(AT - 200 * DAY)
        said, = K.clean_up(self.root, AT, AT, self.root / "no/such/folder", entries={}, listed=set(), raised=run.keys_raised, table=self.table)
        self.assertIn("none removed", said)
        self.assertNotIn(str(self.root), said)
        self.assertTrue(p.exists())


class OfThisRepository(unittest.TestCase):
    def test_the_saved_run_of_the_test_of_the_run_command_is_named(self):
        """tests/test_run.py replays it, and skips the test when it is gone."""
        from tests import test_run
        t = K.time_of(test_run.Replay.RUNS[0].name)
        self.assertIn(t, K.times_named((ROOT / "tests/test_run.py").read_text()))
        self.assertTrue(any(ROOT / "tests/test_run.py" in ROOT.glob(x) for x in K.TEXTS))
        self.assertNotIn(test_run.Replay.RUNS[1].parent.relative_to(ROOT).as_posix(), [folder for folder, _, _ in K.GROUPS.values()])

    def test_the_patterns_fit_the_steps_of_a_run(self):
        for s in run.steps(pathlib.Path("x")):
            for name in (f"{s.name}.txt", f"{s.name}.errors.txt"):
                self.assertTrue(K.CONTENT[K.RUNS].fullmatch(name), name)


if __name__ == "__main__":
    unittest.main()
