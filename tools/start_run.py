"""Start the hourly run on GitHub from outside, for the hours that GitHub's own schedule skips. A timer on any machine runs this once
an hour. It asks the GitHub command line tool (gh) for the latest runs of the workflow, and starts one only when none is going and
none began in the last minutes. A run not finished after 8 hours is taken as stuck. The run itself happens on GitHub. gh has to be logged in. No token is read here.

    python3 -B tools/start_run.py --repo OWNER/NAME [--dry-run]

It says what it did in one line that begins with started, skipped, would start or failed. Exit 0, or 1 when it failed, or 2 for a
wrong command line. It needs nothing else from this project.
"""
import argparse
import datetime
import json
import re
import subprocess
import sys
import time

LINE, SAID = 300, 200           # the most characters of the one line, and of a message of gh in it
TIMEOUT = 60                    # seconds for one call of gh
NOT_LOGGED_IN = 4               # the exit code of gh when it needs a login
STUCK = datetime.timedelta(hours=8)     # longer than a run should take: a fill may take 350 minutes, and an hourly run may wait behind it
AHEAD = datetime.timedelta(minutes=10)  # more than this is a wrong clock, not a small difference


class Failed(Exception):
    """A call of gh that gave no usable answer. With `final`, another try cannot help."""

    def __init__(self, said, final=False):
        super().__init__(said)
        self.said, self.final = said, final


def run_gh(args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def clean(text, most=SAID):
    """The first line of a text, in printable ASCII, and not longer than `most`."""
    lines = str(text).strip().splitlines()
    first = lines[0] if lines else ""
    return "".join(c if " " <= c <= "~" else "?" for c in first)[:most].strip()


def call(run, args):
    """What one call of gh printed."""
    try:
        done = run(args)
    except subprocess.TimeoutExpired:
        raise Failed(f"no answer within {TIMEOUT} seconds") from None
    except FileNotFoundError:
        raise Failed("the program gh is not installed or not on the path", final=True) from None
    except OSError as e:
        raise Failed(f"the program gh could not be run: {clean(e)}", final=True) from None
    if done.returncode != 0:
        said = clean(done.stderr) or clean(done.stdout) or f"exit code {done.returncode}"
        raise Failed(said, final=done.returncode == NOT_LOGGED_IN or "gh auth login" in (done.stderr or ""))
    return done.stdout


def list_runs(o, run, sleep):
    args = ["gh", "run", "list", "-R", o.repo, "--workflow", o.workflow, "--limit", "20", "--json", "databaseId,status,conclusion,createdAt,event"]
    for attempt in range(1, o.tries + 1):
        try:
            text = call(run, args)
            try:
                rows = json.loads(text)
            except (ValueError, TypeError, RecursionError):
                rows = None
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                raise Failed("its answer is not a list of runs")
            return rows
        except Failed as e:
            if e.final:
                raise Failed(f"gh could not list the runs: {e.said}", final=True) from None
            if attempt == o.tries:
                raise Failed(f"gh could not list the runs after {tries(o.tries)}: {e.said}") from None
        sleep(o.wait)


def tries(n):
    return "1 try" if n == 1 else f"{n} tries"


def read_time(text):
    """The time of a run in UTC, or None when it cannot be read."""
    try:
        at = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return None if at.tzinfo is None or at.year < 2000 else at.astimezone(datetime.timezone.utc)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def name(row):
    return f"run {clean(row.get('databaseId', '?'), 24)}"


def clock(at, now):
    return f"{at:%H:%M} UTC" if at.date() == now.date() else f"{at:%Y-%m-%d %H:%M} UTC"


def minutes(span):
    n = int(span.total_seconds() // 60)
    return "1 minute" if n == 1 else f"{n} minutes"


def unfinished(row):
    return row.get("status") != "completed"         # also a status that is missing or not known here


def stuck_words(left_out, now):
    """The end of the line about the runs taken as stuck, the newest first in `left_out`. Empty when there are none."""
    if not left_out:
        return ""
    at, row = left_out[-1]
    more = f", the oldest of {len(left_out)}" if len(left_out) > 1 else ""
    return f"; {name(row)} has been {clean(row.get('status') or 'unfinished', 30)} since {clock(at, now)} and is taken as stuck{more}"


def decide(rows, now, min_gap):
    """(word, facts, stuck). The word is `start`, `skipped` or `failed`, and only `start` allows a start. `stuck` is empty, or the end
    of the line about the runs that were left out as stuck."""
    timed = [(read_time(r.get("createdAt")), r) for r in rows]
    for at, row in timed:
        if at is None:
            return "failed", f"the time of {name(row)} cannot be read, so nothing is started", ""
    timed.sort(key=lambda pair: pair[0], reverse=True)
    left_out = [(at, row) for at, row in timed if unfinished(row) and now - at > STUCK]
    timed = [(at, row) for at, row in timed if not (unfinished(row) and now - at > STUCK)]
    stuck = stuck_words(left_out, now)
    if timed and timed[0][0] - now > AHEAD:
        at, row = timed[0]
        return "failed", f"{name(row)} is dated {clock(at, now)}, later than this clock, so nothing is started: check the clock", stuck
    for at, row in timed:
        if unfinished(row):
            return "skipped", f"a run is going ({name(row)}, {clean(row.get('status'), 30)}, started {clock(at, now)})", stuck
    if not timed:
        return "start", "no run yet", stuck
    at, row = timed[0]
    age = now - at
    if age < datetime.timedelta(0):
        return "skipped", f"the last run is dated later than this clock ({name(row)} at {clock(at, now)})", stuck
    if age < datetime.timedelta(minutes=min_gap):
        return "skipped", f"the last run started {minutes(age)} ago ({name(row)}), under {min_gap}", stuck
    return "start", f"no run for {minutes(age)} (last was {name(row)} at {clock(at, now)})", stuck


def start_if_needed(o, run, now, sleep):
    """(word, facts) of what was done: `started`, `skipped`, `would start` or `failed`."""
    try:
        rows = list_runs(o, run, sleep)
    except Failed as e:
        return "failed", e.said
    word, facts, stuck = decide(rows, now(), o.min_gap)
    if word != "start":
        return word, facts + stuck
    if o.dry_run:
        return "would start", facts + stuck
    seen = [r.get("databaseId") for r in rows]
    for attempt in range(1, o.tries + 1):
        try:
            call(run, ["gh", "workflow", "run", o.workflow, "-R", o.repo, "--ref", o.ref])
            return "started", facts + stuck
        except Failed as e:
            said = e.said
            if e.final:
                return "failed", f"gh could not start the run: {said}{stuck}"
        if attempt == o.tries:
            return "failed", f"gh could not start the run after {tries(o.tries)}: {said}{stuck}"
        sleep(o.wait)
        # A start that looked failed may have gone through. So the list is read again, and a run that is new there, or any other
        # reason to skip, ends it. If GitHub lists the run later than that, a second start is still possible. The workflow's
        # concurrency group then lets it wait, so two never run at once. A third start replaces the one that waits.
        try:
            rows = list_runs(o, run, sleep)
        except Failed as e:
            return "failed", f"the start failed ({clean(said, 80)}) and was not tried again: {e.said}{stuck}"
        word, why, stuck = decide(rows, now(), o.min_gap)
        new = [r for r in rows if r.get("databaseId") not in seen]
        if word == "start" and new:
            word, why = "skipped", f"a new run is there ({name(new[0])})"
        if word != "start":
            return word, f"the start call failed, not tried again: {why}; gh said: {clean(said, 80)}{stuck}"


def command_line(argv):
    def repo(text):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", text):
            raise argparse.ArgumentTypeError("must be OWNER/NAME")
        return text

    def word(text):
        if not text or text.startswith("-"):
            raise argparse.ArgumentTypeError("must not be empty or begin with -")
        return text

    def at_least(least):
        def number(text):
            if not re.fullmatch(r"[0-9]{1,6}", text) or int(text) < least:
                raise argparse.ArgumentTypeError(f"must be a whole number from {least} to 999999")
            return int(text)
        return number

    p = argparse.ArgumentParser(prog="start_run.py", description="Start the workflow on GitHub when no run is going and none began lately.")
    p.add_argument("--repo", required=True, type=repo, metavar="OWNER/NAME", help="the repository on GitHub")
    p.add_argument("--workflow", default="monitor.yml", type=word, help="the workflow file (default %(default)s)")
    p.add_argument("--ref", default="main", type=word, help="the branch to run (default %(default)s)")
    p.add_argument("--min-gap", default=50, type=at_least(0), metavar="MINUTES", help="start nothing when a run began less than this long ago (default %(default)s)")
    p.add_argument("--tries", default=3, type=at_least(1), help="how often a call of gh is tried (default %(default)s)")
    p.add_argument("--wait", default=30, type=at_least(0), metavar="SECONDS", help="between two tries (default %(default)s)")
    p.add_argument("--dry-run", action="store_true", help="say what would be done and start nothing")
    return p.parse_args(argv)


def main(argv=None, run=run_gh, now=utc_now, sleep=time.sleep, out=None):
    o = command_line(argv)
    word, facts = start_if_needed(o, run, now, sleep)
    print(f"{word}: {facts}"[:LINE], file=out or sys.stdout, flush=True)
    return 1 if word == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
