"""Offline tests of tools/publish_live.py, against throwaway git repositories on this machine. No network.   python3 -m unittest tests.test_publish_live"""
import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import run, transfer_history  # noqa: E402
from readers import ergo_scan  # noqa: E402
from tools import publish_live as P  # noqa: E402
from tests import test_late  # noqa: E402

KEY = "Fake0Key1Fake2Key3Fake4Key5Fake6"
SAID = "Rosen Bridge monitor\n\nAlarms: 1 new, 2 standing, 3 cleared, 4 reviewed\nNOT READ OR NOT CHECKED, this is not a clean result for them: 5\n"
A, B, C = "2031-01-01T00:17:00Z", "2031-01-01T01:17:00Z", "2031-01-01T02:17:00Z"
file_of = lambda kind, at: f"state/{kind}-{at.replace('-', '').replace(':', '')}.json"
kept_of = lambda at: f"dashboard/readings/{at.replace('-', '').replace(':', '')}.json"
LIST = "dashboard/readings/index.json"
prices_to = lambda day, price="1": json.dumps({"prices": {"ergo:erg": {"2031-01-01": "2", day: price}, "ergo:ended": {"2030-01-01": "1"}},
                                              "assets": {"ergo:erg": {"name": "ERG"}, "ergo:ended": {"name": "x"}}, "no_price": {}})
QUIET = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)
        p = mock.patch.dict(os.environ, QUIET)
        p.start()
        self.addCleanup(p.stop)
        for name in [k for k in os.environ if k.startswith("TELEGRAM_")]:       # no test posts with the settings of the person who runs it
            del os.environ[name]
        self.origin, self.n = self.dir / "origin.git", 0
        self.git(self.dir, "init", "-q", "--bare", "-b", "main", "origin.git")
        self.main = self.dir / "main"
        self.git(self.dir, "clone", "-q", self.origin.as_uri(), "main")
        self.contracts = "contracts 1"
        for name, text in {"index.html": "forward", "LICENSE": "licence", "README.md": "the code", "monitor.py": "code", "checks/run.py": "code", "readers/x.py": "code",
                           "tests/x.py": "code", "tools/x.py": "code", ".github/workflows/monitor.yml": "code", ".gitignore": ".cache/\n*.md\n!/README.md\n",
                           "dashboard/index.html": "page 1", "dashboard/font.woff2": "font", "dashboard/check.js": "test", "dashboard/sample-status.json": "test",
                           "dashboard/history.json": "history of main", "state/reserve-baseline.json": "baseline 1", "state/trigger-reviewed.json": "reviewed 1",
                           "state/reserves.json": "old version", "state/custody-by-chain.json": "custody of main", "state/traffic-by-chain.json": "traffic of main",
                           "state/event-status.json": "statuses of main", "state/ergo-scan/contracts.json": self.contracts, "state/ergo-scan/triggers.jsonl": "table of main",
                           "state/ergo-scan/commitments.jsonl": "c", "state/ergo-scan/rejected.jsonl": "", "state/ergo-scan/deposit-alarms.json": "deposits of main",
                           P.PRICES: prices_to("2031-01-02"), "reference/other.json": "x", file_of("reserves", A): "seed", file_of("payout-replay", A): "seed"}.items():
            self.write(self.main, name, text)
        self.write(self.main, P.META, self.meta())
        self.reading(self.main, A, {"old": A})
        self.push_main()

    def git(self, folder, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=folder, check=True, capture_output=True, text=True).stdout

    def write(self, folder, name, text):
        p = folder / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def meta(self, full="2031-01-01T00:00:00Z", contracts=None):
        return json.dumps({"contracts_sha256": hashlib.sha256((contracts or self.contracts).encode()).hexdigest(), "full_read": {"read_to": full}})

    def reading(self, folder, at, alarms):
        self.write(folder, P.STATUS, json.dumps({"generated": at, "read_to": at}))
        self.write(folder, P.MEMORY, json.dumps({"last_run": at, "alarms": alarms}))

    def push_main(self):
        self.git(self.main, "add", "--all")
        self.git(self.main, "commit", "-q", "-m", "x")
        self.git(self.main, "push", "-q", "origin", "HEAD:main")

    def runner(self):
        """A new machine, as every job has: a shallow copy of main, with the state of live. -> its folder"""
        self.n += 1
        root = self.dir / f"runner-{self.n}"
        self.git(self.dir, "clone", "-q", "--depth=1", "--branch=main", self.origin.as_uri(), root.name)
        live = self.dir / f"before-{self.n}"
        P.carry_in(root, live if P.get_live(root, live) else None)
        return root

    def publish(self, root, at, code=2, said=SAID):
        tree = self.dir / f"tree-{root.name}-{len(list(self.dir.iterdir()))}"
        P.stage(root, tree, code, P.seconds(at), said)
        return P.publish(root, tree, said)

    def job(self, at, change=lambda root: None):
        root = self.runner()
        memory = json.loads((root / P.MEMORY).read_text())["alarms"]
        self.reading(root, at, memory | {at: at})
        self.write(root, file_of("reserves", at), "r")
        self.write(root, file_of("payout-replay", at), "p")
        change(root)
        return self.publish(root, at)

    def live(self):
        return set(self.git(self.origin, "ls-tree", "-r", "--name-only", "live").split())

    def show(self, name, branch="live"):
        return self.git(self.origin, "show", f"{branch}:{name}")


class CarryIn(Case):
    def test_without_live_everything_is_as_on_main(self):
        root = self.runner()
        self.assertEqual(self.git(root, "status", "--porcelain"), "")
        self.assertIsNone(P.commit_before(root))

    def test_the_next_run_has_the_alarm_memory_of_the_last(self):
        self.job(B)
        root = self.runner()
        self.assertEqual(json.loads((root / P.MEMORY).read_text()), {"last_run": B, "alarms": {"old": A, B: B}})
        self.job(C)
        self.assertEqual(json.loads(self.show(P.MEMORY))["alarms"], {"old": A, B: B, C: C})
        self.assertEqual(self.git(self.origin, "rev-list", "--count", "live").strip(), "2")

    def test_all_that_a_run_writes_comes_from_live(self):
        names = [P.STATUS, "dashboard/history.json", P.MEMORY, "state/event-status.json", "state/custody-by-chain.json", "state/traffic-by-chain.json", "state/watchers.json", "state/transfer-messages.json", "state/transfers.jsonl", file_of("reserves", B),
                 file_of("payout-replay", B), P.META, "state/ergo-scan/triggers.jsonl", "state/ergo-scan/commitments.jsonl", "state/ergo-scan/rejected.jsonl",
                 "state/ergo-scan/triggers.jsonl.new", "state/ergo-scan/meta.json.new", "state/ergo-scan/deposit-alarms.json", file_of("alarms-seen.damaged", B), file_of("event-status.damaged", B)]
        for name in names:
            self.assertTrue(P.INHERITED.fullmatch(name), name)

        def change(root):
            for name in names:
                if name not in (P.STATUS, P.MEMORY, P.META):
                    self.write(root, name, "of the run " + name)
        self.job(B, change)
        root = self.runner()
        for name in names:
            self.assertEqual((root / name).read_text(), self.show(name), name)
            if name not in (P.STATUS, P.MEMORY, P.META):
                self.assertEqual((root / name).read_text(), "of the run " + name)

    def test_the_files_of_the_operator_and_the_contracts_come_from_main(self):
        fixed = (*P.OWNERS, "state/ergo-scan/contracts.json", "state/reserves.json", "dashboard/index.html", "checks/run.py")
        self.job(B)
        other = self.dir / "other"
        self.git(self.dir, "clone", "-q", "--branch=live", self.origin.as_uri(), "other")
        for name in fixed:
            self.write(other, name, "changed on live")
        self.git(other, "add", "--all")
        self.git(other, "commit", "-q", "-m", "x")
        self.git(other, "push", "-q", "origin", "HEAD:live")
        root = self.runner()
        for name in fixed:
            self.assertEqual((root / name).read_text(), self.show(name, "main"), name)
        self.write(self.main, P.OWNERS[0], "baseline 2")
        self.push_main()
        self.job(C, lambda root: self.write(root, P.OWNERS[1], "changed by a run"))
        self.assertEqual([self.show(name) for name in P.OWNERS], ["baseline 2", "reviewed 1"])

    def test_a_file_that_is_gone_from_live_does_not_come_back_from_main(self):
        self.job(B, lambda root: (root / file_of("reserves", A)).unlink())
        root = self.runner()
        self.assertEqual([(root / file_of("reserves", at)).exists() for at in (A, B)], [False, True])

    def test_a_branch_that_cannot_be_asked_for_is_not_a_missing_one(self):
        self.job(B)
        root = self.runner()
        with self.assertRaisesRegex(P.Stop, "git ls-remote"):
            P.get_live(root, self.dir / "x", remote=(self.dir / "nowhere").as_uri())

    def test_a_branch_that_no_run_left_is_refused(self):
        self.job(B)
        root, live = self.runner(), self.dir / "bad"
        self.write(live, "state/event-status.json", "x")
        with self.assertRaisesRegex(P.Stop, "no state/alarms-seen.json and no state/ergo-scan/meta.json"):
            P.carry_in(root, live)
        self.assertEqual((root / "state/event-status.json").read_text(), "statuses of main")

    def test_the_table_on_ergo_comes_from_main_only_when_that_one_is_a_new_full_read(self):
        self.job(B, lambda root: self.write(root, "state/ergo-scan/triggers.jsonl", "table of live"))
        table = lambda: (self.runner() / "state/ergo-scan/triggers.jsonl").read_text()
        self.assertEqual(table(), "table of live")
        self.write(self.main, P.META, self.meta(full=C))        # read whole again
        self.push_main()
        self.assertEqual(table(), "table of main")
        self.write(self.main, P.META, self.meta())
        self.write(self.main, "state/ergo-scan/contracts.json", "contracts 2")      # another contract, and no table that fits: the run must say so
        self.push_main()
        self.assertEqual(table(), "table of live")
        self.write(self.main, P.META, self.meta(contracts="contracts 2"))
        self.write(self.main, "state/ergo-scan/deposit-alarms.json", "new on main")
        self.push_main()
        root = self.runner()
        self.assertEqual((root / "state/ergo-scan/triggers.jsonl").read_text(), "table of main")
        self.assertEqual((root / "state/ergo-scan/deposit-alarms.json").read_text(), "deposits of main")        # that of live, which began as this
        self.assertEqual(json.loads((root / P.MEMORY).read_text())["last_run"], B)

    def test_the_saved_table_of_this_repository_has_what_the_comparison_reads(self):
        meta = json.loads((ROOT / P.META).read_text())
        self.assertEqual(meta["contracts_sha256"], hashlib.sha256((ROOT / "state/ergo-scan/contracts.json").read_bytes()).hexdigest())
        P.seconds(meta["full_read"]["read_to"])

    def test_every_file_in_state_is_known(self):
        """A new kind of file in state/ needs a decision: does a run take it over, or is it as on main?"""
        fixed = {*P.OWNERS, "state/ergo-scan/contracts.json", "state/reserves.json"}
        there = {p.relative_to(ROOT).as_posix() for p in (ROOT / "state").rglob("*") if p.is_file()}
        self.assertEqual({x for x in there if not P.INHERITED.fullmatch(x)}, fixed & there)
        self.assertFalse([x for x in fixed if P.INHERITED.fullmatch(x)])
        for name in (*ergo_scan.TABLES, "meta.json"):
            self.assertTrue(P.TABLE.fullmatch(f"state/ergo-scan/{name}"), name)


class Readings(Case):
    """The readings the page can look back at: not on `main`, and from run to run on `live`."""

    def setUp(self):
        super().setUp()
        self.write(self.main, ".gitignore", (ROOT / ".gitignore").read_text())
        self.push_main()

    def add(self, at, unseen=True):
        """What the monitor leaves in the folder: the reading, its list and what is no part of it."""
        def change(root):
            self.write(root, kept_of(at), f"reading of {at}")
            self.write(root, LIST, " ".join(sorted(p.name for p in (root / "dashboard/readings").glob("2*.json"))))
            self.write(root, f"{kept_of(at)}.77.tmp", "half")
            self.write(root, "dashboard/readings/notes.txt", "mine")
            if unseen:
                self.assertEqual(self.git(root, "status", "--porcelain", "dashboard/readings"), "")       # git on `main` does not see them
        return change

    def readings(self):
        return {x for x in self.live() if x.startswith("dashboard/readings/")}

    def test_the_list_grows_from_run_to_run(self):
        self.job(B, self.add(B))
        self.assertEqual(self.readings(), {kept_of(B), LIST})
        self.job(C, self.add(C))
        self.assertEqual(self.readings(), {kept_of(B), kept_of(C), LIST})
        self.assertEqual(self.show(kept_of(B)), f"reading of {B}")
        self.assertEqual(self.show(LIST).split(), [kept_of(x).split("/")[-1] for x in (B, C)])

    def test_a_reading_the_run_removed_is_gone_from_live(self):
        self.job(B, self.add(B))
        self.job(C, lambda root: [(root / kept_of(B)).unlink(), self.add(C)(root)])
        self.assertEqual(self.readings(), {kept_of(C), LIST})

    def test_only_readings_and_their_list_are_taken_over(self):
        for name in (kept_of(B), LIST):
            self.assertTrue(P.INHERITED.fullmatch(name), name)
        for name in ("dashboard/readings/notes.txt", f"{kept_of(B)}.7.tmp", "dashboard/readings/x/index.json", "dashboard/readings/status.json", "dashboard/readingsXindex.json"):
            self.assertFalse(P.INHERITED.fullmatch(name), name)

    def test_what_main_has_in_that_folder_never_reaches_live(self):
        forced = "dashboard/readings/20310101T001700Z.json"
        for name in (LIST, forced, "dashboard/readings/notes.txt", "dashboard/readings/more/notes.txt"):
            self.write(self.main, name, "of main")
        self.git(self.main, "add", "--force", "dashboard/readings")
        self.push_main()
        for at, there in ((B, {kept_of(B)}), (C, {kept_of(B), kept_of(C)})):
            self.job(at, self.add(at, unseen=False))
            self.assertEqual(self.readings(), there | {LIST})
            self.assertNotIn("of main", self.show(LIST))
            self.assertNotIn(pathlib.Path(forced).name, self.show(LIST))        # nor does the list of the first run name it

    def test_the_first_run_without_any_reading_works(self):
        self.job(B)
        self.assertEqual(self.readings(), set())

    def test_the_monitor_writes_into_this_folder(self):
        from checks import readings
        self.assertEqual((f"{readings.IN_REPO}/{readings.INDEX}", readings.IN_REPO), (LIST, "dashboard/readings"))
        self.assertTrue(readings.NAME.fullmatch(pathlib.Path(kept_of(A)).name) and P.READING.fullmatch(kept_of(A)))


class Prices(Case):
    """Which price table a run works with, and that it is published."""

    def used(self):
        return (self.runner() / P.PRICES).read_text()

    def test_the_table_that_goes_further_wins(self):
        self.job(B, lambda root: self.write(root, P.PRICES, prices_to("2031-01-05", "5")))
        self.assertEqual(self.show(P.PRICES), prices_to("2031-01-05", "5"))
        for on_main, live_wins in (("2031-01-02", True), ("2031-01-05", True), ("2031-01-06", False)):
            with self.subTest(on_main):
                self.write(self.main, "x", on_main)
                self.write(self.main, P.PRICES, prices_to(on_main, "7"))
                self.push_main()
                self.assertEqual(self.used(), prices_to("2031-01-05", "5") if live_wins else prices_to(on_main, "7"))

    def test_a_table_of_live_that_is_missing_or_damaged_is_not_used(self):
        self.job(B)
        root, live = self.runner(), self.dir / "before-2"
        for damage in (lambda: (live / P.PRICES).write_text("{"), lambda: (live / P.PRICES).unlink()):
            damage()
            _, lines = P.carry_in(root, live)
            self.assertEqual((root / P.PRICES).read_text(), prices_to("2031-01-02"))
            self.assertIn("is the one on main, it ends 2031-01-02", lines[0])

    def test_the_table_of_this_repository_can_be_judged(self):
        self.assertGreater(P.last_day(ROOT / P.PRICES), "2026")


class TopUp(unittest.TestCase):
    """The clock stands at 2031-01-03 00:17 UTC: yesterday is 2031-01-02."""

    def go(self, end, events=True, code=0, after=None, error=None):
        from checks import events as event_list, flows
        self.calls = []

        def call(argv, **kw):
            self.calls.append((argv[1:], kw["timeout"]))
            if error:
                raise error
            if after:
                table.write_text(prices_to(after))
            return subprocess.CompletedProcess(argv, code, b"words of the tool")
        with tempfile.TemporaryDirectory() as t:
            t = pathlib.Path(t)
            table, cache = t / "prices", t / "all.json"
            table.write_text(prices_to(end) if end else "{")
            if events:
                cache.write_text("{}")
            with mock.patch.object(flows, "PRICE_TABLE", str(table)), mock.patch.object(event_list, "CACHE", cache):
                return P.top_up(4, call, lambda: P.seconds("2031-01-03T00:17:00Z"))

    def test_no_request_when_yesterday_is_there(self):
        for end in ("2031-01-02", "2031-01-03"):
            line, _ = self.go(end)
            self.assertEqual((self.calls, line), ([], f"The price table ends {end}. No price was asked for"))

    def test_the_tool_runs_when_yesterday_is_missing(self):
        line, said = self.go("2031-01-01", after="2031-01-02")
        self.assertEqual(self.calls, [(["-B", "-m", "tools.price_history"], 240)])
        self.assertEqual((line, said), ("The price table was brought up to date. It ended 2031-01-01 and ends 2031-01-02 now", "words of the tool"))

    def test_a_cold_cache_is_no_failure(self):
        line, _ = self.go("2030-06-01", events=False)
        self.assertEqual(self.calls, [])
        self.assertIn("the cache has none yet", line)
        self.assertFalse(line.startswith(P.NOT_TOPPED_UP))

    def test_a_failure_is_one_line_and_never_an_error(self):
        for why, line in (({"code": 1}, "the tool ended with exit 1. It ends 2031-01-01"), ({"code": 0}, "the source has no price for 2031-01-02. It ends 2031-01-01"),
                          ({"error": subprocess.TimeoutExpired("x", 240, b"half")}, "stopped after 4 minutes. It ends 2031-01-01"), ({"error": OSError("secret words")}, "OSError")):
            with self.subTest(line):
                self.assertEqual(self.go("2031-01-01", **why)[0], f"{P.NOT_TOPPED_UP}: {line}")
        self.assertEqual(self.go(None, code=1)[0], f"{P.NOT_TOPPED_UP}: the tool ended with exit 1. It ends None")

    def test_the_command_ends_with_0_and_prints_nothing(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(out), mock.patch.object(P, "top_up", lambda minutes: ("line", "words from outside")):
            self.assertEqual(P.main(["prices", "--out", f"{t}/said/prices.txt", "--minutes", "4"]), 0)
            self.assertEqual(pathlib.Path(t, "said/prices.txt").read_text(), "line\nwords from outside")
        self.assertEqual(out.getvalue(), "")


class Publish(Case):
    def test_what_is_on_live(self):
        def change(root):
            self.write(root, ".cache/run/x", "cache")
            self.write(root, "state/traffic-by-chain.json.tmp", "half")
            self.write(root, f"{P.STATUS}.77.tmp", "half")
        self.job(B, change)
        state = {x for x in self.git(self.main, "ls-files", "state").split()} | {file_of("reserves", B), file_of("payout-replay", B)}
        self.assertEqual(self.live(), {"index.html", "LICENSE", "README.md", "dashboard/index.html", "dashboard/font.woff2", "dashboard/status.json", "dashboard/history.json", "reference/prices-daily.json"} | state)
        self.assertIn("https://cannonq.github.io/rosen-reserve-monitor/", self.show("README.md"))
        self.assertIn("the code is on the branch `main`", self.show("README.md").lower())
        self.assertNotIn("\u2014", self.show("README.md"))

    def test_the_page_of_main_and_the_data_of_the_run(self):
        self.write(self.main, "dashboard/index.html", "page 2")
        self.push_main()
        self.job(B, lambda root: self.write(root, "dashboard/history.json", "history of the run"))
        self.assertEqual((self.show("dashboard/index.html"), self.show("dashboard/history.json")), ("page 2", "history of the run"))

    def test_a_file_the_run_removed_is_gone_from_live(self):
        self.job(B)
        self.assertIn(file_of("reserves", A), self.live())
        self.job(C, lambda root: (root / file_of("reserves", A)).unlink())
        self.assertNotIn(file_of("reserves", A), self.live())
        self.assertIn(file_of("reserves", B), self.live())

    def test_no_commit_when_nothing_changed(self):
        self.assertIsNotNone(self.job(B))
        before = self.git(self.origin, "rev-parse", "live")
        root = self.runner()
        self.assertIsNone(self.publish(root, B))
        self.assertEqual(self.git(self.origin, "rev-parse", "live"), before)

    def test_a_push_that_is_refused_fails_and_changes_nothing(self):
        for first in (True, False):     # the branch appears, or moves, while the run is at work
            with self.subTest(first=first):
                one, two = self.runner(), self.runner()
                at = B if first else C
                self.reading(one, at, {"one": at})
                self.reading(two, at, {"two": at})
                self.publish(one, at)
                there = self.git(self.origin, "rev-parse", "live")
                with self.assertRaisesRegex(P.Stop, "git push ended with 1"):
                    self.publish(two, at)
                self.assertEqual(self.git(self.origin, "rev-parse", "live"), there)

    def test_who_and_what_the_commit_says(self):
        self.job(B)
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%an|%ae|%cn|%ce|%B", "live").strip(),
                         "|".join(["github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com"] * 2)
                         + "|Reading of 2031-01-01 01:17:00 UTC: 1 new, 2 standing, 3 cleared, 4 reviewed, 5 not checked")

    def test_the_counts_are_those_of_the_real_summary(self):
        at = P.seconds(B)
        alarms = [run.Alarm("payouts", "OVERPAID", "x", "payouts/overpaid/firo/1"), run.Alarm("payouts", "OVERPAID", "Alarms: 9 new, 9 standing, 9 cleared, 9 reviewed", "payouts/overpaid/firo/2")]
        for unread in (0, 2):
            found = run.Found()
            entries, groups = run.remember({}, alarms + [run.problem(str(i), "y") for i in range(unread)], {}, found, at)
            text = "\n".join(run.summary(found, groups, at, "", entries)[0])
            self.assertEqual(P.outcome(text), f"2 new, 0 standing, 0 cleared, 0 reviewed, {unread} not checked")

    def test_no_reading_is_not_published(self):
        root = self.runner()
        tree = self.dir / "t"
        for name, code, since, said, why in (("a crash", 1, A, SAID, "exit 1, which is no result"), ("stopped by timeout", 124, A, SAID, "exit 124"),
                                             ("exit 3 of a run that could not start", 3, B, SAID, "left no new reading"), ("no summary", 3, A, "NOT DONE: x", "no line with its alarms")):
            with self.subTest(name), self.assertRaisesRegex(P.Stop, why):
                P.stage(root, tree, code, P.seconds(since), said)
            self.assertFalse(tree.exists())
        self.write(root, P.STATUS, json.dumps({"generated": B}))
        with self.assertRaisesRegex(P.Stop, "not of the same run"):
            P.stage(root, tree, 2, P.seconds(B), SAID)

    def test_a_run_that_read_no_chain_is_not_published(self):
        root, tree = self.runner(), self.dir / "t"
        for status in ({"generated": B, "read_to": None, "valid_until": None}, {"generated": B}):
            self.reading(root, B, {})
            self.write(root, P.STATUS, json.dumps(status))
            with self.subTest(status), self.assertRaisesRegex(P.Stop, "^the run read no chain, so there is no reading to publish$"):
                P.stage(root, tree, 3, P.seconds(B), SAID)
            self.assertFalse(tree.exists())
        self.reading(root, B, {})
        P.stage(root, tree, 3, P.seconds(B), SAID)
        self.assertEqual(json.loads((tree / P.STATUS).read_text())["read_to"], B)

    def test_a_link_is_not_published(self):
        root = self.runner()
        self.reading(root, B, {})
        (root / "state/link.json").symlink_to("/etc/hostname")
        with self.assertRaisesRegex(P.Stop, "link.json is not a file"):
            self.publish(root, B)

    def test_the_address_of_a_fork(self):
        self.assertEqual(P.page_address("Some-One/copy"), "https://some-one.github.io/copy/")
        for name in ("some-one.github.io", "Some-One.GitHub.io"):       # the owner's own site is at the root of the host
            self.assertEqual(P.page_address(f"Some-One/{name}"), "https://some-one.github.io/")
        self.assertEqual(P.page_address("Some-One/other.github.io"), "https://some-one.github.io/other.github.io/")


class History(Case):
    """The record of transfers: from run to run on `live`, and never shorter there than it was."""

    def setUp(self):
        super().setUp()
        self.said = []
        p = mock.patch.object(P, "print", self.said.append, create=True)
        p.start()
        self.addCleanup(p.stop)

    def text(self, at, *numbers, old=""):
        """The record after a reading, made by the module of the monitor from a block of the monitor."""
        b = test_late.Blocks().make([test_late.event(90000 + n, 5) for n in numbers])
        return transfer_history.joined(transfer_history.update(transfer_history.split(old.encode()), b, at)[0]).decode()

    def put(self, at, *numbers):
        """A run that keeps what is there and adds these."""
        return lambda root: self.write(root, P.HISTORY, self.text(at, *numbers, old=(root / P.HISTORY).read_text() if (root / P.HISTORY).exists() else ""))

    def numbers(self):
        return [json.loads(x)["event"] - 90000 for x in self.show(P.HISTORY).splitlines()]

    def test_it_is_the_file_of_the_monitor(self):
        self.assertEqual((P.HISTORY, transfer_history.SHOWN), ("state/transfers.jsonl",) * 2)
        self.assertIn(P.HISTORY, P.README)

    def test_it_grows_from_run_to_run(self):
        self.job(B, self.put(B, 1, 2))
        first = self.show(P.HISTORY)
        self.job(C, self.put(C, 3))
        self.assertEqual((self.numbers(), self.show(P.HISTORY).startswith(first), self.said), ([1, 2, 3], True, []))
        self.job("2031-01-01T03:17:00Z", self.put(C, 3))
        self.assertEqual((self.numbers(), self.said), ([1, 2, 3], []))

    def test_a_line_that_the_run_lost_comes_back(self):
        self.job(B, self.put(B, 1, 2, 4))
        first = self.show(P.HISTORY).splitlines()
        self.job(C, lambda root: self.write(root, P.HISTORY, first[1] + "\n" + self.text(C, 3)))
        self.assertEqual((self.numbers(), [self.show(P.HISTORY).splitlines()[n] for n in (0, 1, 3)]), ([1, 2, 3, 4], first))
        self.assertEqual(self.said, ["The record of transfers lacked 2 lines that live has. They were put back"])

    def test_a_record_that_was_begun_anew_does_not_replace_the_old_one(self):
        self.job(B, self.put(B, 1, 2))
        first = self.show(P.HISTORY)
        self.job(C, lambda root: self.write(root, P.HISTORY, self.text(C, 2, 3)))
        self.assertEqual((self.numbers(), self.show(P.HISTORY).startswith(first)), ([1, 2, 3], True))
        self.assertEqual(self.said, ["The record of transfers lacked 1 line that live has. They were put back. In 1 line of the record of transfers something was taken over from live"])

    def test_one_that_was_paid_since_stays_paid_after_the_record_was_begun_anew(self):
        e = test_late.event(90001, 5)
        text = lambda at, *rows: transfer_history.joined(transfer_history.update([], test_late.Blocks().make([e], rows), at)[0]).decode()
        self.job(B, lambda root: self.write(root, P.HISTORY, text(B)))
        slow = json.loads(self.show(P.HISTORY))
        self.job(C, lambda root: self.write(root, P.HISTORY, text(C, test_late.match(e, 4))))
        doc = json.loads(self.show(P.HISTORY))
        self.assertEqual((slow["state"], doc["state"], doc["first_seen"], doc["last_seen"], doc["slow"]), ("slow", "processed", B, C, slow["slow"]))
        self.assertEqual(self.said, ["In 1 line of the record of transfers something was taken over from live"])        # it lacked none

    def test_a_line_that_cannot_be_used_comes_back_too(self):
        self.job(B, lambda root: self.write(root, P.HISTORY, "{ damaged\n" + self.text(B, 1)))
        self.job(C, lambda root: self.write(root, P.HISTORY, self.text(C, 2, old=self.text(B, 1))))
        self.assertEqual(self.show(P.HISTORY).splitlines()[0], "{ damaged")
        self.assertEqual(len(self.show(P.HISTORY).splitlines()), 3)

    def test_nothing_about_it_stops_a_publish(self):
        self.job(B, self.put(B, 1, 2))
        first, n = self.show(P.HISTORY), 1
        path = lambda root: root / P.HISTORY

        def link(root):
            path(root).unlink()
            path(root).symlink_to("/etc/hostname")

        def folder(root):
            path(root).unlink()
            self.write(root, f"{P.HISTORY}/x", "x")
        ways = {"gone": lambda root: path(root).unlink(), "a link": link, "a folder": folder, "empty": lambda root: path(root).write_bytes(b"")}
        if os.geteuid():
            ways["closed"] = lambda root: path(root).chmod(0)
        for hour, (name, way) in enumerate(ways.items(), 2):
            with self.subTest(name):
                self.said.clear()
                self.job(f"2031-01-01T0{hour}:17:00Z", way)
                self.assertEqual((self.show(P.HISTORY), len(self.said)), (first, 1))
                self.assertRegex(self.said[0], r"^The record of transfers [\w ,.]+$")
                self.assertNotRegex(self.said[0], r"Error|Stop")
                self.assertEqual("is missing or cannot be read" in self.said[0], name in ("gone", "a link", "a folder", "closed"))
        self.said.clear()
        with mock.patch.object(transfer_history, "union", side_effect=RuntimeError("words")):
            self.job("2031-01-01T08:17:00Z", self.put(C, 3))
        self.assertEqual((self.show(P.HISTORY), self.said), (first, ["The record of transfers of this run could not be compared. The one on live stays"]))

    NOT_COMPARED, STAYS = "The record of transfers could not be compared with the one on live", "The new tree has no record of transfers. The record of the last run stays"

    def faulty(self, times):
        """git, which fails the first so many times that it is asked for the record."""
        real, left = P.git, [None] * times

        def git(root, *args, **more):
            if P.HISTORY in args[-1] and left:
                left.pop()
                raise P.Stop("git secret words")
            return real(root, *args, **more)
        return mock.patch.object(P, "git", git)

    def goes_on(self, first):
        """The record on live is still this one, and the next run starts from it."""
        self.assertEqual(self.show(P.HISTORY), first)
        self.said.clear()
        self.job("2031-01-01T05:17:00Z", self.put(C, 4))
        self.assertEqual((self.show(P.HISTORY).startswith(first), self.numbers()[-1], self.said), (True, 4, []))

    def test_a_record_of_live_that_cannot_be_asked_for(self):
        self.job(B, self.put(B, 1))
        with self.faulty(1):
            self.job(C, self.put(C, 2))
        self.assertEqual((self.numbers(), self.said), ([1, 2], [self.NOT_COMPARED]))
        first = self.show(P.HISTORY)
        with self.faulty(1):        # and the file of the run is gone
            self.job("2031-01-01T03:17:00Z", lambda root: (root / P.HISTORY).unlink())
        self.assertEqual(self.said[1:], [self.NOT_COMPARED, self.STAYS])
        self.goes_on(first)

    def test_a_record_that_cannot_be_written_into_the_new_tree(self):
        self.job(B, self.put(B, 1, 2))
        first, real = self.show(P.HISTORY), pathlib.Path.write_bytes

        def half(path, raw):
            real(path, raw[:len(raw) // 2])
            raise OSError(28, "secret")
        for hour, write in ((3, mock.Mock(side_effect=OSError(28, "secret"))), (4, half)):
            self.said.clear()
            with mock.patch.object(pathlib.Path, "write_bytes", write):
                self.assertIsNotNone(self.job(f"2031-01-01T0{hour}:17:00Z"))
            self.assertEqual(self.said, ["The record of transfers could not be written into the new tree", self.STAYS])
            self.assertEqual(self.show(P.HISTORY), first)
        self.goes_on(first)

    def test_a_publish_goes_on_when_the_record_cannot_be_kept(self):
        with mock.patch.object(pathlib.Path, "write_bytes", side_effect=OSError(28, "secret")):
            self.job(B)
        self.assertEqual(self.said, [])       # there was none yet
        self.job(C, self.put(C, 1))
        with self.faulty(9):
            self.assertIsNotNone(self.job("2031-01-01T03:17:00Z", lambda root: (root / P.HISTORY).unlink()))
        self.assertEqual(self.said, [self.NOT_COMPARED, "It is not known whether the record of transfers is still on live"])
        self.assertIn(file_of("reserves", "2031-01-01T03:17:00Z"), self.live())

    def test_a_line_with_bytes_that_are_not_utf_8_stays_and_the_others_go_on(self):
        self.job(B, lambda root: (root / P.HISTORY).write_bytes(b"\xff\n"))
        self.job(C, lambda root: self.write(root, P.HISTORY, self.text(C, 1)))
        self.assertEqual(subprocess.run(["git", "show", f"live:{P.HISTORY}"], cwd=self.origin, capture_output=True, check=True).stdout, b"\xff\n" + self.text(C, 1).encode())
        self.assertEqual(self.said, ["The record of transfers lacked 1 line that live has. They were put back"])


class Sweep(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        for name in [k for k in os.environ if k.startswith("TELEGRAM_")]:       # the person who runs it can have a bot
            del os.environ[name]
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)
        (self.dir / "tree/state").mkdir(parents=True)
        (self.dir / "tree/state/clean.json").write_text(KEY[:-1])
        (self.dir / "tree/state/clean.json.gz").write_bytes(gzip.compress(KEY[1:].encode()))
        self.summary = self.dir / "summary.txt"
        self.summary.write_text(SAID)

    def command(self, key):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), mock.patch.dict(os.environ, {P.KEY: key}):
            code = P.main(["sweep", str(self.dir / "tree"), str(self.summary)])
        self.assertNotIn(KEY.lower(), out.getvalue().lower())
        self.assertNotIn("secret line", out.getvalue())
        return code, out.getvalue()

    def test_clean(self):
        self.assertEqual(self.command(KEY), (0, "The key is in none of the files\n"))

    def test_in_a_file(self):
        (self.dir / "tree/state/a.json").write_text(f"secret line {KEY} and {KEY.lower()}")
        code, text = self.command(f" {KEY}\n")      # the reader strips it too
        self.assertEqual((code, "THE KEY IS IN tree/state/a.json, 2 times" in text), (1, True), text)

    def test_in_a_kept_reading(self):
        for name in (kept_of(B), LIST):
            with self.subTest(name):
                p = self.dir / "tree" / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(f"secret line {KEY}")
                code, text = self.command(KEY)
                self.assertEqual((code, f"THE KEY IS IN tree/{name}, 1 times" in text), (1, True), text)
                p.unlink()

    def test_in_the_record_of_transfers(self):
        (self.dir / "tree" / P.HISTORY).write_text(f"secret line {KEY}\n")
        code, text = self.command(KEY)
        self.assertEqual((code, f"THE KEY IS IN tree/{P.HISTORY}, 1 times" in text), (1, True), text)

    def test_in_a_packed_file(self):
        (self.dir / "tree/state/a.json.gz").write_bytes(gzip.compress(f"secret line {KEY}".encode()))
        code, text = self.command(KEY)
        self.assertEqual((code, "THE KEY IS IN tree/state/a.json.gz, 1 times" in text), (1, True), text)

    def test_in_the_summary(self):
        self.summary.write_text(f"{SAID}secret line https://bsc-mainnet.nodereal.io/v1/{KEY}")
        code, text = self.command(KEY)
        self.assertEqual((code, "THE KEY IS IN summary.txt, 1 times" in text), (1, True), text)

    def test_in_a_name(self):
        (self.dir / f"tree/{KEY}.json").write_text("")
        code, text = self.command(KEY)
        self.assertEqual((code, "a file with the key in its name" in text), (1, True), text)

    def test_across_the_pieces_of_a_large_file(self):
        with mock.patch.object(P, "CHUNK", 7):
            (self.dir / "tree/a").write_text(f"xx{KEY}yyy{KEY}")
            self.assertIn("THE KEY IS IN tree/a, 2 times", self.command(KEY)[1])

    def test_a_file_that_cannot_be_unpacked_stops_it(self):
        (self.dir / "tree/a.gz").write_bytes(gzip.compress(b"x" * 1000)[:-9])
        code, text = self.command(KEY)
        self.assertEqual((code, "tree/a.gz could not be looked through" in text), (1, True), text)

    def test_without_a_key(self):
        for key in ("", " \n"):
            self.assertEqual(self.command(key), (0, "No key is set, so there is none to look for\n"))

    def test_in_base64(self):
        for n in range(6):      # the key can start at each of three places
            for name, pack in (("a", bytes), ("a.gz", gzip.compress)):
                p = self.dir / "tree" / name
                p.write_bytes(pack(b"secret line " + base64.b64encode(b"x" * n + KEY.encode() + b" and more")))
                code, text = self.command(KEY)
                self.assertEqual((code, f"THE KEY IS IN tree/{name}, 1 times" in text), (1, True), (n, text))
                p.unlink()
        (self.dir / "tree/a").write_bytes(base64.b64encode(KEY.encode()).swapcase())        # another text
        self.assertEqual(self.command(KEY)[0], 0)
        with mock.patch.object(P, "CHUNK", 7):
            (self.dir / "tree/a").write_bytes(base64.b64encode(b"x" + KEY.encode() + b"yy" + KEY.encode()))
            self.assertIn("THE KEY IS IN tree/a, 2 times", self.command(KEY)[1])

    def test_in_the_target_of_a_link(self):
        (self.dir / "tree/link").symlink_to(f"/nowhere/{KEY}")
        code, text = self.command(KEY)
        self.assertEqual((code, "THE KEY IS IN tree/link, 1 times" in text), (1, True), text)

    @unittest.skipIf(os.geteuid() == 0, "root can open every folder")
    def test_a_folder_that_cannot_be_opened_stops_it(self):
        for name, said in (("sub", "tree/sub could not be looked through"), (KEY, "(a file with the key in its name) could not be looked through")):
            folder = self.dir / "tree" / name
            folder.mkdir()
            (folder / "a").write_text(KEY)
            folder.chmod(0)
            try:
                code, text = self.command(KEY)
            finally:
                folder.chmod(0o700)
            self.assertEqual((code, said in text), (1, True), text)
            (folder / "a").unlink()
            folder.rmdir()

    def test_a_value_that_is_no_key(self):
        self.summary.write_text(f"{SAID}none x changeme! zq7")
        for value in ("none", "x", "changeme!", "zq7"):
            code, text = self.command(value)
            self.assertEqual((code, text), (0, "The key set is not a usable NodeReal key. The reader does not use it, so it was not looked for\n"))
            if value != "x":        # a letter of the sentence itself
                self.assertNotIn(value, text)

    def test_the_pattern_is_that_of_the_reader(self):
        there = re.findall(r're\.fullmatch\(r"([^"]+)", key\)', (ROOT / "readers/binance.py").read_text())
        self.assertEqual(there, [P.USABLE.pattern])


class SweepForTheBot(unittest.TestCase):
    TOKEN = "1234567890:AAinvented_token-for-tests000000000"        # invented

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tree = pathlib.Path(t.name) / "tree"
        self.tree.mkdir()
        (self.tree / "clean").write_text(self.TOKEN[:25])

    def command(self, token, key=""):
        out, env = io.StringIO(), {P.KEY: key} | ({} if token is None else {P.BOT: token})
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            if token is None:
                os.environ.pop(P.BOT, None)
            code = P.main(["sweep", str(self.tree)])
        for secret in (self.TOKEN[:10], self.TOKEN[11:], KEY):
            self.assertNotIn(secret.lower(), out.getvalue().lower())
        return code, out.getvalue()

    def test_clean(self):
        self.assertEqual(self.command(f" {self.TOKEN}\n"), (0, "No key is set, so there is none to look for\nThe bot token is in none of the files\n"))
        self.assertEqual(self.command(self.TOKEN, KEY), (0, "The key is in none of the files\nThe bot token is in none of the files\n"))

    def test_without_a_token_it_is_as_before(self):
        (self.tree / "a").write_text(self.TOKEN)
        for token in (None, "", " \n"):
            self.assertEqual(self.command(token, KEY), (0, "The key is in none of the files\n"))

    def test_found_however_it_is_written(self):
        secret = self.TOKEN.encode()
        for name, raw in (("a", secret), ("a", f"https://api.telegram.org/bot{self.TOKEN}/sendMessage".encode()), ("a", secret.replace(b":", b"%3A")), ("a", secret.upper()), ("a.gz", gzip.compress(b"x" + secret)),
                          *(("a", base64.b64encode(b"x" * n + secret + b"y")) for n in range(3))):
            p = self.tree / name
            p.write_bytes(raw)
            for key in ("", KEY):
                code, text = self.command(self.TOKEN, key)
                self.assertEqual((code, text), (1, f"The bot token is in tree/{name}\nSTOPPED: the bot token was found. Nothing is published and nothing is kept\n"))
            p.unlink()

    def test_neither_secret_is_shown_in_a_name(self):
        for name, raw in ((self.TOKEN, KEY), (KEY, self.TOKEN)):
            p = self.tree / name
            p.write_text(raw)
            code, text = self.command(self.TOKEN, KEY)
            self.assertEqual((code, "THE KEY IS IN (a file with " in text, "The bot token is in (a file with " in text), (1, True, True), text)
            self.assertIn("STOPPED: the key and the bot token were found.", text)
            p.unlink()
        (self.tree / f"{self.TOKEN}.gz").write_bytes(b"not packed")
        for key in ("", KEY):
            self.assertIn("could not be looked through", self.command(self.TOKEN, key)[1])

    def test_a_value_that_is_no_token(self):
        (self.tree / "a").write_text("none")
        self.assertEqual(self.command("none"), (0, "No key is set, so there is none to look for\nThe bot token set does not look like one. It is not used, so it was not looked for\n"))


class Trim(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)

    def test_the_saved_replies_go_and_the_rest_stays(self):
        for name, size in ((".cache/ws3/runs/20310101T001700Z/a.json.gz", 9), (".cache/ws3/runs/20310101T011700Z/b.json.gz", 9), (".cache/run/20310101T001700Z/summary.txt", 1_200_000),
                           (".cache/events/all.json", 2_000_000), (".cache/run.lock", 0)):
            (self.dir / name).parent.mkdir(parents=True, exist_ok=True)
            (self.dir / name).write_bytes(b"x" * size)
        self.assertEqual(P.trim_cache(self.dir), "The cache folder holds 3 MB after this run.")
        self.assertEqual(sorted(p.relative_to(self.dir).as_posix() for p in self.dir.rglob("*") if p.is_file()),
                         [".cache/events/all.json", ".cache/run.lock", ".cache/run/20310101T001700Z/summary.txt"])
        self.assertEqual(list((self.dir / P.REPLIES).iterdir()), [])
        self.assertEqual(P.trim_cache(self.dir), "The cache folder holds 3 MB after this run.")

    def test_nothing_there(self):
        self.assertEqual(P.trim_cache(self.dir), "The cache folder holds 0 MB after this run.")

    def test_a_failure_is_said_without_a_name(self):
        (self.dir / P.REPLIES / KEY).mkdir(parents=True)
        with mock.patch.object(P.shutil, "rmtree", side_effect=PermissionError(13, "no", KEY)):
            self.assertEqual(P.trim_cache(self.dir), "The saved replies of the reserve check could not all be removed, PermissionError. The cache folder holds 0 MB after this run.")

    def test_it_is_the_folder_of_the_reserve_check(self):
        from checks import reserves
        self.assertEqual(reserves.RUNS, ROOT / P.REPLIES)


class RunMonitor(unittest.TestCase):
    """In a process of its own: run_monitor ends every child of the process that calls it."""

    def go(self, program):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)
        (self.dir / "program.py").write_text(program)
        call = f"import sys; from tools import publish_live as P; print(P.run_monitor([sys.executable, {str(self.dir / 'program.py')!r}, {t.name!r}], {t.name + '/out'!r}, {t.name + '/err'!r}))"
        done = subprocess.run([sys.executable, "-B", "-c", call], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stderr, "")
        return int(done.stdout)

    def test_the_exit_code_and_the_output(self):
        self.assertEqual(self.go("import sys; print('a'); print('b', file=sys.stderr); sys.exit(3)"), 3)
        self.assertEqual([(self.dir / x).read_text() for x in ("out", "err")], ["a\n", "b\n"])

    def test_the_steps_end_before_the_run_is_stopped(self):
        argv = P.monitor_command(35)
        self.assertEqual((argv[:3], argv[argv.index("checks.run") + 1:]), (["timeout", "--kill-after=60", "35m"],
                                                                         ["--keep-all-days", "1", "--step-minutes", "15", "--step-minutes", "payouts=8",
                                                                          "--step-minutes", "triggers=20", "--minutes", "32"]))
        # the reserve check takes 13 minutes when it reads three times, and without it nothing is published
        self.assertGreaterEqual(P.STEP_MINUTES, 15)
        # the trigger scan takes 14 minutes for BLOCK_LIMIT blocks, and more when the replies are slow. Stopped before its end it saves none of them
        self.assertGreaterEqual(P.TRIGGERS_MINUTES, 20)
        # and when it takes all of its limit, the events, the payouts and the reserves still have their usual 1, 2 and 3 minutes
        self.assertLessEqual(1 + 2 + P.TRIGGERS_MINUTES + 3, int(argv[argv.index("--minutes") + 1]))
        self.assertEqual(P.monitor_command(2)[-1], "1")

    def test_nothing_is_left_running(self):
        late = "import pathlib, sys, time; pathlib.Path(sys.argv[1], 'began' + sys.argv[2]).touch(); time.sleep(3); pathlib.Path(sys.argv[1], 'late').touch()"
        # a child with a session of its own, and a grandchild whose parent has ended, with a session of its own and an empty environment
        program = f"""import os, pathlib, signal, subprocess, sys, time
late = {late!r}
subprocess.Popen([sys.executable, "-c", late, sys.argv[1], "1"], start_new_session=True)
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        os.execve(sys.executable, [sys.executable, "-c", late, sys.argv[1], "2"], {{}})
    os._exit(0)
while not all(pathlib.Path(sys.argv[1], "began" + n).exists() for n in "12"):
    time.sleep(0.01)
os.kill(os.getpid(), signal.SIGKILL)
"""
        self.assertEqual(self.go(program), 137)
        time.sleep(3.5)
        self.assertFalse((self.dir / "late").exists())


class Fill(unittest.TestCase):
    def go(self, counts, minutes=100, each=600):
        self.calls, self.time, counts = [], 0, iter(counts)

        def call(argv, cwd, timeout):
            self.calls.append((argv[3:], timeout))
            self.time += min(each, timeout)
            if timeout < each:
                raise subprocess.TimeoutExpired(argv, timeout)

        def count():
            x = next(counts)
            if isinstance(x, Exception):
                raise x
            return x

        def sleep(s):
            self.time += s
        return P.fill(minutes, call, count, lambda: self.time, sleep, lambda s: None)

    def test_it_goes_on_until_all_are_read(self):
        self.assertTrue(self.go([(5, 9), (8, 9), (9, 9)]))
        self.assertEqual([a[1:] for a, _ in self.calls], [["--refresh-events", "--fetch", "10000", "--backfill"]] + [["--fetch", "10000", "--backfill"]] * 2)
        self.assertEqual(self.calls[0][0][0], "checks.flows")

    def test_it_ends_with_the_time(self):
        self.assertFalse(self.go([(n, 999) for n in range(1, 99)], minutes=25))
        self.assertEqual(self.time, 25 * 60)

    def test_it_ends_when_nothing_more_comes(self):
        self.assertFalse(self.go([(5, 9)] * 9))
        self.assertEqual(len(self.calls), 4)

    def test_no_event_list_is_not_complete(self):
        self.assertFalse(self.go([FileNotFoundError(), FileNotFoundError(), (0, 0)]))
        self.assertTrue(all("--refresh-events" in a for a, _ in self.calls))

    def test_the_count_is_that_of_the_run(self):
        from checks import events, flows
        with tempfile.TemporaryDirectory() as t:
            t = pathlib.Path(t)
            (t / "e").write_text(json.dumps({"items": [{"spendTxId": "a"}, {"spendTxId": "b"}, {"spendTxId": None}]}))
            (t / "r").write_text('{"id": "a"}\n{"id": "z"}\n{"id": "b')
            with mock.patch.object(events, "CACHE", t / "e"), mock.patch.object(flows, "REWARDS", str(t / "r")):
                self.assertEqual(P.rewards_read(), (1, 2))


    def test_what_the_fill_prints_is_no_command(self):
        out = io.StringIO()

        def noisy(minutes, log):
            log("::error::from outside")
            return True
        with contextlib.redirect_stdout(out), mock.patch.object(P, "fill", noisy):
            self.assertEqual(P.main(["fill", "--minutes", "1"]), 0)
        first, said, _, last = out.getvalue().splitlines()
        self.assertTrue(first.startswith("::stop-commands::") and len(first) > 40, first)
        self.assertEqual((said, last), ("::error::from outside", f"::{first.rpartition(':')[2]}::"))


class Report(unittest.TestCase):
    def go(self, *args, **more):
        lines = []
        with tempfile.TemporaryDirectory() as t:
            P.report(*args, out=lines.append, job=f"{t}/job", **more)
            return "\n".join(lines), pathlib.Path(t, "job").read_text()

    def test_prices_that_failed_get_a_line(self):
        for prices, line in (("The price table ends x\nwords", False), (f"{P.NOT_TOPPED_UP}: why\nwords", True), ("", True)):
            for published in (True, False):
                log, job = self.go("said", "", 0, published, prices)
                self.assertEqual((P.NOT_TOPPED_UP in job, "words" in log, "words" in job), (line, bool(prices), False))

    def test_not_checked_gets_a_line(self):
        for code in (0, 2, 3):
            log, job = self.go("said", "1 of 5\n", code, True)
            self.assertEqual((P.UNREAD in log, P.UNREAD in job, "said" in log, "said" in job), (code == 3, code == 3, True, True))

    def test_no_result(self):
        log, job = self.go("", "Traceback x", 1, False)
        for text in (log, job):
            self.assertIn("Nothing was published", text)
            self.assertIn("Traceback x", text)

    def test_text_from_outside_is_no_command_and_no_markup(self):
        log, job = self.go("::error::x <script> </pre>", "", 0, True, "The price table ends x")
        first, *_, last = log.splitlines()
        self.assertTrue(first.startswith("::stop-commands::") and last == f"::{first.rpartition(':')[2]}::")
        self.assertIn("&lt;script&gt; &lt;/pre&gt;", job)

    def test_what_the_steps_before_it_said(self):
        for published in (True, False):
            log, job = self.go("said", "", 0, published, "The price table ends x", stage="::error::STOPPED: why\n", cache="The cache folder holds 57 MB after this run.\n")
            inside = log.partition("\n")[2].partition(f"\n::{log.splitlines()[0].rpartition(':')[2]}::")[0]
            self.assertIn("::error::STOPPED: why\nThe cache folder holds 57 MB after this run.\nThe price table ends x", inside)
            self.assertIn("\n\nThe cache folder holds 57 MB after this run.\n\n<pre>", job)
            self.assertNotIn("STOPPED", job)


if __name__ == "__main__":
    unittest.main()
