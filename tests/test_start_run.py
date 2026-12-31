"""Offline tests of tools/start_run.py. gh, the clock and the waiting are stand-ins: nothing is started and nothing waits.
python3 -m unittest tests.test_start_run"""
import ast
import contextlib
import datetime
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools import start_run as S  # noqa: E402

SCRIPT = ROOT / "tools" / "start_run.py"
NOW = datetime.datetime(2031, 1, 1, 1, 47, tzinfo=datetime.timezone.utc)
REPO = "someone/some-repo"
LIST = ["gh", "run", "list", "-R", REPO, "--workflow", "monitor.yml", "--limit", "20", "--json", "databaseId,status,conclusion,createdAt,event"]
START = ["gh", "workflow", "run", "monitor.yml", "-R", REPO, "--ref", "main"]
NOT_FINISHED = ("queued", "in_progress", "waiting", "requested", "pending")


def ago(minutes=0, seconds=0):
    return (NOW - datetime.timedelta(minutes=minutes, seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def row(number, minutes, status="completed", conclusion="success", at=None):
    return {"databaseId": number, "status": status, "conclusion": conclusion, "createdAt": at or ago(minutes), "event": "schedule"}


def answer(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def runs(*rows):
    return answer(json.dumps(list(rows)))


def error(text="HTTP 502: Bad Gateway", code=1):
    return answer(stderr=text, code=code)


STARTED = answer()
OLD = row(111, 68)


class Case(unittest.TestCase):
    def go(self, answers, *extra):
        """Run the script with these answers of gh, in this order. Gives (exit code, the line, the calls, the waits)."""
        left, calls, waits, out, err = list(answers), [], [], io.StringIO(), io.StringIO()

        def run(args):
            calls.append(args)
            self.assertTrue(left, f"one call too many: {args}")
            a = left.pop(0)
            if isinstance(a, BaseException):
                raise a
            return a

        with contextlib.redirect_stderr(err):
            code = S.main(["--repo", REPO, *extra], run=run, now=lambda: NOW, sleep=waits.append, out=out)
        self.assertEqual(left, [], "answers that no call asked for")
        self.assertEqual(err.getvalue(), "")
        said = out.getvalue()
        self.assertEqual(said.count("\n"), 1, said)
        self.assertTrue(said.endswith("\n"))
        self.assertEqual(said.splitlines(), [said[:-1]])
        self.assertLessEqual(len(said) - 1, 300)
        self.assertRegex(said, r"^(started|skipped|would start|failed): ")
        for args in calls:
            self.assertIn(args, (LIST, START))
        return code, said[:-1], calls, waits


class SkipRule(Case):
    def test_each_status_that_is_not_finished_skips(self):
        for status in NOT_FINISHED + ("something_new", "", None):
            with self.subTest(status=status):
                code, line, calls, _ = self.go([runs(OLD, row(123456, 300, status, None))])
                self.assertEqual((code, calls), (0, [LIST]))
                self.assertTrue(line.startswith("skipped: a run is going (run 123456, "), line)

    def test_the_line_of_a_run_that_is_going(self):
        line = self.go([runs(row(123456, 46, "in_progress", ""))])[1]
        self.assertEqual(line, "skipped: a run is going (run 123456, in_progress, started 01:01 UTC)")

    def test_a_run_of_an_earlier_day_is_named_with_its_date(self):
        line = self.go([runs(row(123456, 5 * 60, "waiting", ""))])[1]
        self.assertIn("started 2030-12-31 20:47 UTC", line)

    def test_the_edge_of_the_gap(self):
        code, line, calls, _ = self.go([runs(row(123456, 0, at=ago(49, 59)))])
        self.assertEqual((code, calls), (0, [LIST]))
        self.assertEqual(line, "skipped: the last run started 49 minutes ago (run 123456), under 50")
        code, line, calls, _ = self.go([runs(row(123456, 50)), STARTED])
        self.assertEqual((code, calls), (0, [LIST, START]))
        self.assertEqual(line, "started: no run for 50 minutes (last was run 123456 at 00:57 UTC)")

    def test_another_gap(self):
        self.assertTrue(self.go([runs(row(1, 20)), STARTED], "--min-gap", "20")[1].startswith("started: "))
        self.assertTrue(self.go([runs(row(1, 19))], "--min-gap", "20")[1].endswith("under 20"))

    def test_a_time_ahead_of_the_clock_counts_as_recent(self):
        for gap in ("50", "0"):
            with self.subTest(gap=gap):
                code, line, calls, _ = self.go([runs(row(123456, -5))], "--min-gap", gap)
                self.assertEqual((code, calls), (0, [LIST]))
                self.assertTrue(line.startswith("skipped: the last run is dated later than this clock"), line)

    def test_a_time_that_cannot_be_read_stops_the_start(self):
        for at in ("yesterday", "2031-01-01T00:00:00", "0001-01-01T00:00:00+01:00", "0001-01-01T00:00:00Z", "1999-12-31T23:59:59Z", 17, None, ""):
            with self.subTest(at=at):
                bad = dict(row(123456, 0), createdAt=at)
                code, line, calls, _ = self.go([runs(OLD, bad)])
                self.assertEqual((code, calls), (1, [LIST]))
                self.assertEqual(line, "failed: the time of run 123456 cannot be read, so nothing is started")
        self.assertEqual(self.go([runs({"status": "completed"})])[0], 1)

    def test_an_unfinished_run_whose_time_cannot_be_read_is_never_stuck(self):
        for at in ("0001-01-01T00:00:00Z", "?", None):
            with self.subTest(at=at):
                code, line, calls, _ = self.go([runs(OLD, row(5, 600, "queued"), dict(row(6, 0, "queued"), createdAt=at))])
                self.assertEqual((code, line, calls), (1, "failed: the time of run 6 cannot be read, so nothing is started", [LIST]))

    def test_a_run_without_a_status_counts_as_going(self):
        bare = row(123456, 300)
        del bare["status"]
        code, line, calls, _ = self.go([runs(bare)])
        self.assertEqual((code, calls), (0, [LIST]))
        self.assertTrue(line.startswith("skipped: a run is going (run 123456, "), line)

    def test_the_edge_of_a_time_ahead_of_the_clock(self):
        for status in ("completed", "queued"):
            with self.subTest(status=status):
                code, line, calls, _ = self.go([runs(row(5, -10, status), OLD)])
                self.assertEqual((code, calls), (0, [LIST]))
                self.assertTrue(line.startswith("skipped: "), line)
                code, line, calls, _ = self.go([runs(OLD, row(5, 0, status, at=ago(-10, -1)))])
                self.assertEqual((code, calls), (1, [LIST]))
                self.assertEqual(line, "failed: run 5 is dated 01:57 UTC, later than this clock, so nothing is started: check the clock")

    def test_no_run_yet(self):
        code, line, calls, _ = self.go([runs(), STARTED])
        self.assertEqual((code, line, calls), (0, "started: no run yet", [LIST, START]))

    def test_how_the_last_run_ended_makes_no_difference(self):
        for conclusion in ("success", "failure", "cancelled", "timed_out", "skipped"):
            with self.subTest(conclusion=conclusion):
                self.assertTrue(self.go([runs(row(1, 10, conclusion=conclusion))])[1].startswith("skipped: "))
                self.assertTrue(self.go([runs(row(1, 68, conclusion=conclusion)), STARTED])[1].startswith("started: "))

    def test_the_runs_may_come_in_any_order(self):
        line = self.go([runs(row(1, 200), row(2, 5), row(3, 90))])[1]
        self.assertIn("5 minutes ago (run 2)", line)
        line = self.go([runs(row(1, 200), row(2, 70), row(3, 90)), STARTED])[1]
        self.assertIn("last was run 2 at 00:37 UTC", line)

    def test_a_dry_run_starts_nothing(self):
        code, line, calls, _ = self.go([runs(OLD)], "--dry-run")
        self.assertEqual((code, calls), (0, [LIST]))
        self.assertEqual(line, "would start: no run for 68 minutes (last was run 111 at 00:39 UTC)")
        self.assertTrue(self.go([runs(row(1, 5))], "--dry-run")[1].startswith("skipped: "))


class Stuck(Case):
    NOTE = "; run 5 has been queued since 2030-12-31 17:46 UTC and is taken as stuck"

    def stuck(self, number=5, status="queued", at=None):
        return row(number, 0, status, "", at or ago(480, 1))

    def test_the_edge_of_stuck(self):
        for status in NOT_FINISHED:
            with self.subTest(status=status):
                code, line, calls, _ = self.go([runs(OLD, row(5, 480, status, ""))])
                self.assertEqual((code, calls), (0, [LIST]))
                self.assertEqual(line, f"skipped: a run is going (run 5, {status}, started 2030-12-31 17:47 UTC)")
                code, line, calls, _ = self.go([runs(OLD, self.stuck(status=status)), STARTED])
                self.assertEqual((code, calls), (0, [LIST, START]))
                self.assertEqual(line, "started: no run for 68 minutes (last was run 111 at 00:39 UTC)" + self.NOTE.replace("queued", status))

    def test_an_old_run_without_a_known_status_is_stuck(self):
        bare = self.stuck()
        del bare["status"]
        for old, word in ((bare, "unfinished"), (self.stuck(status=None), "unfinished"), (self.stuck(status="something_new"), "something_new")):
            with self.subTest(word=word):
                line = self.go([runs(OLD, old), STARTED])[1]
                self.assertTrue(line.endswith(self.NOTE.replace("queued", word)), line)

    def test_an_old_finished_run_is_not_stuck(self):
        self.assertEqual(self.go([runs(row(5, 600)), STARTED])[1], "started: no run for 600 minutes (last was run 5 at 2030-12-31 15:47 UTC)")

    def test_a_young_run_still_blocks_beside_a_stuck_one(self):
        young = row(9, 30, "in_progress", "")
        for rows in ((self.stuck(), young), (young, self.stuck())):
            code, line, calls, _ = self.go([runs(*rows)])
            self.assertEqual((code, calls), (0, [LIST]))
            self.assertEqual(line, "skipped: a run is going (run 9, in_progress, started 01:17 UTC)" + self.NOTE)

    def test_the_other_rules_hold_for_the_rest(self):
        code, line, calls, _ = self.go([runs(self.stuck(), row(9, 12))])
        self.assertEqual((code, line, calls), (0, "skipped: the last run started 12 minutes ago (run 9), under 50" + self.NOTE, [LIST]))
        code, line, calls, _ = self.go([runs(self.stuck(), row(9, -11))])
        self.assertEqual((code, calls), (1, [LIST]))
        self.assertTrue(line.endswith("check the clock" + self.NOTE), line)
        code, line, calls, _ = self.go([runs(self.stuck()), STARTED])
        self.assertEqual((code, line, calls), (0, "started: no run yet" + self.NOTE, [LIST, START]))
        self.assertTrue(self.go([runs(self.stuck(), OLD)], "--dry-run")[1].endswith("at 00:39 UTC)" + self.NOTE))

    def test_several_stuck_runs(self):
        rows = [self.stuck(7, "waiting", ago(500)), self.stuck(5, at=ago(700)), self.stuck(6, at=ago(600)), OLD]
        line = self.go([runs(*rows), STARTED])[1]
        self.assertTrue(line.endswith("; run 5 has been queued since 2030-12-31 14:07 UTC and is taken as stuck, the oldest of 3"), line)

    def test_the_line_says_it_also_when_a_call_fails(self):
        rows = runs(self.stuck(), OLD)
        for answers in ([rows, error("no login", 4)], [rows, error(), rows, error(), rows, error()], [rows, error()] + [error()] * 3,
                        [rows, error(), runs(self.stuck(), OLD, row(222, 0, "queued"))]):
            line = self.go(answers)[1]
            self.assertTrue(line.endswith(self.NOTE), line)

    def test_the_usual_facts_survive_the_cut(self):
        long = {"databaseId": "9" * 500, "status": "s" * 500, "createdAt": ago(481)}
        line = self.go([runs(long, OLD), error("x" * 500), runs(long, OLD), error("x" * 500), runs(long, OLD), error("x" * 500)])[1]
        self.assertTrue(line.startswith("failed: gh could not start the run after 3 tries: " + "x" * 200 + "; run 999"), line)
        self.assertEqual(len(line), 300)

    def play(self, hours, holds):
        """Call the script once an hour while run 1, made at the first hour, never ends. Gives the hours of the starts, and the lines.
        With `holds`, run 1 holds the concurrency group: a new run waits, and a newer one takes its place. Else each new run ends."""
        rows, starts, lines = [row(1, 0, "queued", "")], [], []
        for hour in range(hours):
            now = NOW + datetime.timedelta(hours=hour)

            def run(args):
                if args == LIST:
                    return runs(*rows[:20])
                self.assertEqual(args, START)
                for r in rows[:-1]:
                    r["status"] = "completed"
                made = (now + datetime.timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
                rows.insert(0, row(len(rows) + 1, 0, "pending" if holds else "completed", "", made))
                starts.append(hour)
                return STARTED

            out = io.StringIO()
            self.assertEqual(S.main(["--repo", REPO], run=run, now=lambda: now, sleep=self.fail, out=out), 0)
            lines.append(out.getvalue())
        return starts, lines

    def test_a_stuck_run_that_holds_the_group_gives_at_most_one_start_in_8_hours(self):
        starts, lines = self.play(48, holds=True)
        self.assertEqual(starts, [9, 18, 27, 36, 45])
        for line in lines[9:]:
            self.assertIn("; run 1 has been queued since ", line)

    def test_a_stuck_run_that_is_only_listed_wrongly_does_not_stop_the_hourly_starts(self):
        starts, lines = self.play(24, holds=False)
        self.assertEqual(starts, list(range(9, 24)))
        for line in lines[9:]:
            self.assertIn("; run 1 has been queued since ", line)


class Tries(Case):
    def test_the_list_fails_twice_and_then_works(self):
        code, line, calls, waits = self.go([error(), subprocess.TimeoutExpired("gh", 60), runs(OLD), STARTED])
        self.assertEqual((code, calls, waits), (0, [LIST, LIST, LIST, START], [30, 30]))
        self.assertTrue(line.startswith("started: "))

    def test_an_answer_that_is_not_a_list_of_runs_is_tried_again(self):
        for text in ("", "<html>", "{}", "[1]", "null"):
            with self.subTest(text=text):
                code, _, calls, waits = self.go([answer(text), runs(row(1, 5))], "--wait", "7")
                self.assertEqual((code, calls, waits), (0, [LIST, LIST], [7]))

    def test_the_list_fails_every_time(self):
        code, line, calls, waits = self.go([error(), error(), error()])
        self.assertEqual((code, calls, waits), (1, [LIST] * 3, [30, 30]))
        self.assertEqual(line, "failed: gh could not list the runs after 3 tries: HTTP 502: Bad Gateway")
        line = self.go([subprocess.TimeoutExpired("gh", 60)], "--tries", "1")[1]
        self.assertEqual(line, "failed: gh could not list the runs after 1 try: no answer within 60 seconds")

    def test_a_start_that_failed_but_went_through_is_not_made_twice(self):
        for status in ("queued", "completed"):
            with self.subTest(status=status):
                new = row(222, 0, status)
                code, line, calls, waits = self.go([runs(OLD), subprocess.TimeoutExpired("gh", 60), runs(new, OLD)])
                self.assertEqual((code, calls, waits), (0, [LIST, START, LIST], [30]))
                self.assertTrue(line.startswith("skipped: the start call failed, not tried again: "), line)
                self.assertIn("run 222", line)

    def test_a_new_run_stops_a_second_start_also_when_its_time_would_not(self):
        code, line, calls, _ = self.go([runs(OLD), error(), runs(row(222, 55), OLD)])
        self.assertEqual((code, calls), (0, [LIST, START, LIST]))
        self.assertIn("a new run is there (run 222)", line)

    def test_a_failed_start_is_tried_again_after_a_new_look(self):
        code, line, calls, waits = self.go([runs(OLD), error(), runs(OLD), STARTED])
        self.assertEqual((code, calls, waits), (0, [LIST, START, LIST, START], [30]))
        self.assertTrue(line.startswith("started: "))

    def test_the_start_fails_every_time(self):
        code, line, calls, waits = self.go([runs(OLD), error(), runs(OLD), error(), runs(OLD), error()])
        self.assertEqual((code, calls, waits), (1, [LIST, START, LIST, START, LIST, START], [30, 30]))
        self.assertEqual(line, "failed: gh could not start the run after 3 tries: HTTP 502: Bad Gateway")

    def test_no_second_start_without_a_new_look(self):
        code, line, calls, _ = self.go([runs(OLD), error(), error(), error(), error()])
        self.assertEqual((code, calls), (1, [LIST, START, LIST, LIST, LIST]))
        self.assertTrue(line.startswith("failed: the start failed (HTTP 502: Bad Gateway) and was not tried again: "), line)

    def test_a_time_that_cannot_be_read_at_the_second_look(self):
        code, line, calls, _ = self.go([runs(OLD), error(), runs(dict(OLD, createdAt="?"))])
        self.assertEqual((code, calls), (1, [LIST, START, LIST]))
        self.assertTrue(line.startswith("failed: "), line)

    def test_gh_not_installed_is_not_tried_again(self):
        code, line, calls, waits = self.go([FileNotFoundError("gh")])
        self.assertEqual((code, calls, waits), (1, [LIST], []))
        self.assertEqual(line, "failed: gh could not list the runs: the program gh is not installed or not on the path")
        self.assertEqual(self.go([PermissionError("no")])[0], 1)

    def test_not_logged_in_is_not_tried_again(self):
        for said, code_of_gh in (("To get started with GitHub CLI, please run:  gh auth login\nmore", 4), ("HTTP 401: Bad credentials\nTry: gh auth login", 1)):
            with self.subTest(said=said):
                code, line, calls, waits = self.go([error(said, code_of_gh)])
                self.assertEqual((code, calls, waits), (1, [LIST], []))
                self.assertEqual(line, "failed: gh could not list the runs: " + said.splitlines()[0])
        code, line, calls, waits = self.go([runs(OLD), error("gh auth login", 4)])
        self.assertEqual((code, line, calls, waits), (1, "failed: gh could not start the run: gh auth login", [LIST, START], []))

    def test_the_exit_code_for_a_login_is_enough(self):
        code, line, calls, waits = self.go([error("no login", 4)])
        self.assertEqual((code, line, calls, waits), (1, "failed: gh could not list the runs: no login", [LIST], []))

    def test_a_message_on_standard_output_is_used_when_there_is_no_other(self):
        line = self.go([answer(stdout="told on stdout", code=1)] * 3)[1]
        self.assertEqual(line, "failed: gh could not list the runs after 3 tries: told on stdout")


class OneLine(Case):
    LONG = "\n\n  " + "x" * 500 + "\r\nsecond line\nthird line\n"

    def test_a_long_message_of_several_lines(self):
        line = self.go([error(self.LONG)] * 3)[1]
        self.assertEqual(line, "failed: gh could not list the runs after 3 tries: " + "x" * 200)
        line = self.go([runs(OLD), error(self.LONG), runs(OLD), error(self.LONG), runs(row(2, 0, "queued"))])[1]
        self.assertNotIn("second", line)
        line = self.go([runs(OLD), error(self.LONG), error(self.LONG), error(self.LONG), error(self.LONG)])[1]
        self.assertNotIn("second", line)

    def test_odd_characters_and_long_values_in_a_run(self):
        odd = {"databaseId": "9" * 500, "status": "a\nb\x1b" + "c" * 500, "createdAt": ago(1)}
        self.assertNotIn("\x1b", self.go([runs(odd)])[1])
        self.assertTrue(self.go([error("\x1b[31mbad \u2026")] * 3)[1].endswith(": ?[31mbad ?"))


class CommandLine(unittest.TestCase):
    def refused(self, *argv):
        def never(*a):
            self.fail("nothing may be called")
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as stop:
            S.main(list(argv), run=never, now=never, sleep=never)
        self.assertEqual(stop.exception.code, 2, argv)

    def test_a_bad_repo(self):
        for bad in ("", "some-repo", "someone/", "/some-repo", "a/b/c", "someone/some repo", "someone/some-repo\n", "someone/x;y", "https://example.invalid/a/b"):
            self.refused("--repo", bad)
        self.refused()

    def test_other_bad_values(self):
        for bad in (["--tries", "0"], ["--wait", "-1"], ["--min-gap", "x"], ["--workflow", ""], ["--ref=-x"], ["--unknown"]):
            self.refused("--repo", REPO, *bad)

    def test_the_workflow_and_the_branch_can_be_set(self):
        calls, answers = [], [runs(), STARTED]
        S.main(["--repo", REPO, "--workflow", "other.yml", "--ref", "trial"], run=lambda a: calls.append(a) or answers.pop(0), now=lambda: NOW, out=io.StringIO())
        self.assertEqual(calls, [LIST[:6] + ["other.yml"] + LIST[7:], ["gh", "workflow", "run", "other.yml", "-R", REPO, "--ref", "trial"]])

    def test_gh_is_run_without_a_shell_and_with_a_time_limit(self):
        with mock.patch.object(S.subprocess, "run", return_value=answer()) as made:
            S.run_gh(LIST)
        args, kwargs = made.call_args
        self.assertEqual((args, kwargs["timeout"], kwargs.get("shell", False), kwargs["stdin"]), ((LIST,), 60, False, subprocess.DEVNULL))
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["errors"], "replace")

    def test_the_clock_carries_a_time_zone(self):
        self.assertEqual(S.utc_now().utcoffset(), datetime.timedelta(0))


class Alone(unittest.TestCase):
    def test_it_imports_nothing_from_the_project(self):
        names = []
        for node in ast.walk(ast.parse(SCRIPT.read_text())):
            if isinstance(node, ast.Import):
                names += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                names.append(node.module)
        self.assertEqual(sorted(names), ["argparse", "datetime", "json", "re", "subprocess", "sys", "time"])

    def test_it_runs_as_a_file_from_another_folder(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--help"], cwd=elsewhere, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("--repo OWNER/NAME", done.stdout)

    def test_the_whole_script_with_a_stand_in_for_gh(self):
        """The only test with the real clock and a real program: a small gh of its own, alone on the path."""
        made = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with tempfile.TemporaryDirectory() as folder:
            gh = pathlib.Path(folder) / "gh"
            gh.write_text("#!/bin/sh\n[ \"$1 $2\" = \"run list\" ] || exit 9\nprintf '\\377' >&2\n"
                          f"printf '%s\\n' '{json.dumps([row(7, 0, at=made)])}'\n")
            gh.chmod(0o755)
            path = folder                           # nothing else, so that no other gh can ever be found
            done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--repo", REPO, "--dry-run"], cwd=folder, env=dict(os.environ, PATH=path),
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertRegex(done.stdout, r"\Awould start: no run for 18[0-9] minutes \(last was run 7 at [0-9: -]+ UTC\)\n\Z")
