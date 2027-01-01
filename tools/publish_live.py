"""What the hourly run on GitHub does around the monitor (.github/workflows/monitor.yml): take over the state of the last hourly run, and
publish the new one on the branch `live`. The monitor itself knows nothing of it.

    python3 -B -m tools.publish_live carry-in --live DIR            read the branch `live` into DIR and take its state into this folder
    python3 -B -m tools.publish_live fill --minutes N               read all reward transactions that are still missing, for at most N minutes
    python3 -B -m tools.publish_live prices --out FILE --minutes N  add the missing days to the price table, in at most N minutes. Exit 0 in any case:
                                                                    a reading does not wait for prices. What it did goes to the file
    python3 -B -m tools.publish_live run-monitor --minutes N --summary FILE --progress FILE --code FILE
                                                                    run checks.run for at most N minutes, its output into the files and its exit code
                                                                    into the last one, and end all that it left running. Exit 1 when that failed.
                                                                    Its steps get less time (STEP_MINUTES, PAYOUTS_MINUTES, TRIGGERS_MINUTES, END_MINUTES), so that it
                                                                    ends by itself
    python3 -B -m tools.publish_live trim-cache                     remove the saved replies of the reserve check from .cache, say how large .cache is.
                                                                    Exit 0 in any case: what is left there is looked through all the same
    python3 -B -m tools.publish_live stage --tree DIR --summary FILE --code N --since UNIX
                                                                    build in DIR what goes on `live`. Exit 1 when the run gave no reading. Then say which
                                                                    messages about slow transfers are due (tools/messages.py), and post them when a bot is
                                                                    set up (tools/telegram.py). A fault there costs the messages and nothing else
    python3 -B -m tools.publish_live sweep PATH ...                 look for the key of NODEREAL_API_KEY and the token of TELEGRAM_BOT_TOKEN in
                                                                    these files. Exit 1 when one is there
                                                                    or when a file or folder cannot be looked through
    python3 -B -m tools.publish_live report --summary FILE --progress FILE --prices FILE --stage FILE --cache FILE --code N
                                                 [--publish yes]
                                                                    print what the run said, also into the summary of the job
    python3 -B -m tools.publish_live publish --tree DIR --summary FILE
                                                                    commit DIR on `live` and push it. Never by force

Two branches. `main` has the code, the page and the two files of the operator. `live` has what the runs found, and only the hourly run writes it.

What a run takes over from `live` (INHERITED). It is all that a run writes in this repository and that a later run reads:
  state/alarms-seen.json          the alarm memory: since when each alarm is open. Without it every alarm would be new in every run
  state/event-status.json         the status of every event at the last run, to tell which ones the Rosen list has changed since
  state/reserves-TIME.json        the reserve check compares each balance with the newest one, and takes its mark for the running costs from all
  state/payout-replay-TIME.json   the trigger check compares each trigger with the payouts in all of them
  state/custody-by-chain.json     a reserve check that fails takes the time of the last good read from it
  state/traffic-by-chain.json     the traffic check compares the events it measured with those in it, and leaves it as it is until it has read all
  state/watchers.json             the watcher step remembers in it on which day it last looked for a new contract release, and which one was the newest
  state/transfer-messages.json    which messages about slow transfers were due, so that none is made twice. `stage` writes it into the new tree and not here
  state/transfers.jsonl           the record of all transfers that the list of recent transfers has shown, kept for good. Each run adds to it, and `stage` puts back
                                  what the run lost of it (keep_history)
  state/ergo-scan/*.jsonl, meta.json (and the same with .new)
                                  the monitor's table of the bridge's records on Ergo. A run reads only the blocks after it. The four files belong
                                  together. A .new file is a save that was cut off, and the next load finishes it
  state/ergo-scan/deposit-alarms.json
                                  the deposit alarms of earlier runs: their deposits may not be looked up again
  dashboard/history.json          the history of the page. Each run adds to it
  dashboard/status.json           the last reading. That it is there says that a missing alarm memory was lost
  dashboard/readings/TIME.json, index.json
                                  the readings the page can look back at, and their list. Each run adds one and removes old ones (checks/readings.py).
                                  `main` ignores this folder and never has it
  state/alarms-seen.damaged-TIME.json, state/event-status.damaged-TIME.json
                                  no run reads them. A run puts a memory aside under this name when it cannot use it, for a person to look at
  reference/prices-daily.json     the price table. A run adds days to it and never changes one, so the prices that past readings were valued with stay.
                                  This file alone has a condition: it is taken when its last day is the same as or later than that of the table on
                                  `main`. Else, or when it cannot be used, the one on `main` stays
All but the price table come from `live` as a whole. One that `live` does not have is not taken from `main` either: a run removed it, or it was
lost, and then the run says so.

What always stays as `main` has it, whatever `live` holds:
  state/reserve-baseline.json, state/trigger-reviewed.json    the operator's files
  state/ergo-scan/contracts.json                              which contracts are the bridge's. No run writes it
  state/reserves.json                                         of the first version of the monitor. No run uses it
One exception for the table on Ergo. If contracts.json on `main` is another one than the table on `live` was read with, or if the whole history was
read again and is on `main`, the table comes from `main`. Otherwise a table that needs a full read could never be replaced.
"""
import argparse
import base64
import calendar
import contextlib
import ctypes
import gzip
import hashlib
import html
import io
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
BRANCH, REMOTE = "live", "origin"
BEFORE = "refs/monitor/live-before"     # the commit of `live` that this run took its state from
TIME = r"\d{8}T\d{6}Z"
TABLE = re.compile(r"state/ergo-scan/((triggers|commitments|rejected)\.jsonl|meta\.json)(\.new)?")
READING = re.compile(rf"dashboard/readings/({TIME}|index)\.json")
INHERITED = re.compile(rf"state/((alarms-seen|event-status)(\.damaged-{TIME})?|reserves-{TIME}|payout-replay-{TIME}|custody-by-chain|traffic-by-chain|watchers|transfer-messages|"
                       rf"ergo-scan/deposit-alarms)\.json|state/transfers\.jsonl|{TABLE.pattern}|dashboard/(status|history)\.json|{READING.pattern}")
HISTORY = "state/transfers.jsonl"
MEMORY, STATUS, META = "state/alarms-seen.json", "dashboard/status.json", "state/ergo-scan/meta.json"
PRICES = "reference/prices-daily.json"
OWNERS = ("state/reserve-baseline.json", "state/trigger-reviewed.json")
FRESH_DATA = ("dashboard/status.json", "dashboard/history.json")
NOT_THE_PAGE = ("dashboard/check.js", "dashboard/sample-status.json")   # the checks of the page and their data
RESULT = (0, 2, 3)      # the exit codes of checks.run
KEY = "NODEREAL_API_KEY"
USABLE = re.compile(r"[0-9A-Za-z_-]{8,}")       # what readers/binance.py takes as a key. A test compares the two
BOT = "TELEGRAM_BOT_TOKEN"
BOT_TOKEN = re.compile(r"[0-9]+:([0-9A-Za-z_-]{8,})")       # what tools/telegram.py takes as a token. A test compares the two
REPLIES = ".cache/ws3/runs"     # one folder for each run of the reserve check. Only a replay by hand reads one, never a later run
CHUNK = 1 << 20
NAME, ADDRESS = "github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com"
PROJECT = "cannonq/rosen-reserve-monitor"
README = """# Results of the hourly run

This branch is written by the hourly run of the Rosen Reserve Monitor. Do not change it by hand.

The code is on the branch `main`.

The page: {page}

- `dashboard/` is the page and its two data files.
- `dashboard/readings/` has the earlier readings that the page can show: all of the last 7 days, then the last one of each day.
- `state/` is what the last runs found. `reserve-baseline.json` and `trigger-reviewed.json` in it are copies of the files on `main` that the reading was judged against.
- `state/transfers.jsonl` has one line for every transfer that the list of recent transfers has shown since this file was begun. It is never trimmed.
- `reference/prices-daily.json` is the table of daily prices that the dollar values rest on.
"""


class Stop(Exception):
    """The job must not go on, and why."""


def git(root, *args, env=None, ok=(0,)):
    """-> the finished program, with bytes. Stop when it ends with another code than these."""
    done = subprocess.run(["git", *args], cwd=root, env=os.environ | (env or {}), stdin=subprocess.DEVNULL, capture_output=True)
    if done.returncode not in ok:
        raise Stop(f"git {args[0]} ended with {done.returncode}: {done.stderr.decode(errors='replace').strip()[-600:]}")
    return done


def commit_before(root):
    done = git(root, "rev-parse", "--verify", "--quiet", BEFORE, ok=(0, 1))
    return done.stdout.decode().strip() or None


def files_in(folder, but=None):
    """{path below folder: file}, sorted. Stop at anything that is neither a file nor a folder. but: a name in the folder that is not looked at."""
    out = {}
    for p in sorted(pathlib.Path(folder).rglob("*")):
        if p.relative_to(folder).parts[0] == but:
            continue
        if p.is_symlink() or not (p.is_dir() or p.is_file()):
            raise Stop(f"{p.relative_to(folder).as_posix()} is not a file")
        if p.is_file():
            out[p.relative_to(folder).as_posix()] = p
    return out


def put(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def unpack(root, commit, folder, paths=()):
    """The files of a commit, or those of them at `paths`, into a folder."""
    raw = git(root, "archive", "--format=tar", commit, "--", *paths).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        tar.extractall(folder, filter="data")


# ---------------------------------------------------------------- the state of the last hourly run

def get_live(root, folder, remote=REMOTE):
    """Reads the branch `live` into the folder. -> its commit, or None when there is no such branch. Not being able to ask is not "no branch"."""
    git(root, "update-ref", "-d", BEFORE)
    ref = f"refs/heads/{BRANCH}"
    if git(root, "ls-remote", "--exit-code", remote, ref, ok=(0, 2)).returncode == 2:
        return None
    git(root, "fetch", "--quiet", "--no-tags", "--depth=1", remote, f"{ref}:{BEFORE}")
    unpack(root, BEFORE, folder)
    return commit_before(root)


def table_from_main(root, live):
    """Why the table on Ergo is taken from `main` and not from `live`, or None."""
    contracts = root / "state/ergo-scan/contracts.json"
    if not contracts.exists() or not (root / META).exists():
        return None
    ours, theirs = json.loads((root / META).read_text()), json.loads((live / META).read_text())
    now = hashlib.sha256(contracts.read_bytes()).hexdigest()
    if theirs.get("contracts_sha256") != now and ours.get("contracts_sha256") == now:
        return "the table on live was read with another contracts.json"
    full = lambda meta: (meta.get("full_read") or {}).get("read_to") or ""
    return "the whole history was read again on main" if full(ours) > full(theirs) else None


def last_day(path):
    """The last day of a price table, as the traffic check computes it. None when there is no table or it cannot be used."""
    from checks import flows
    from readers import BadReply
    try:
        return flows.freshness(flows.load_price_table(str(path)), None)["table_last_day"]
    except (OSError, BadReply):
        return None


def carry_prices(root, live):
    """Takes the price table of `live` if it goes as far as that of `main` or further. -> a line that says which one is used"""
    ours, theirs = last_day(root / PRICES), last_day(live / PRICES)
    if theirs and theirs >= (ours or ""):
        put(live / PRICES, root / PRICES)
        return f"The price table is the one on {BRANCH}, it ends {theirs}"
    return f"The price table is the one on main, it ends {ours}. That on {BRANCH} " + (f"ends {theirs}" if theirs else "is not there or cannot be used")


def carry_in(root, live):
    """Takes the state of the last hourly run into the checked out `main`. live: a folder with the branch `live`, or None when there is none: then
    everything stays as `main` has it, but for readings of the page, which are removed. -> (how many files were taken, not counting the price table;
    lines that say where the tables come from)"""
    root = pathlib.Path(root)
    if live is None:
        for name, p in files_in(root / "dashboard").items():
            if READING.fullmatch(f"dashboard/{name}"):
                p.unlink()
        return 0, []
    live = pathlib.Path(live)
    there = {name: p for name, p in files_in(live).items() if INHERITED.fullmatch(name)}
    lost = [name for name in (MEMORY, META) if name not in there]
    if lost:        # every publish has them
        raise Stop(f"the branch {BRANCH} is there and has no {' and no '.join(lost)}. It is not what a run left. Nothing was taken from it")
    why = table_from_main(root, live)
    left = lambda name: why and TABLE.fullmatch(name)
    for folder in ("state", "dashboard"):
        for name, p in files_in(root / folder).items():
            name = f"{folder}/{name}"
            if INHERITED.fullmatch(name) and not left(name):
                p.unlink()
    taken = [name for name in there if not left(name)]
    for name in taken:
        put(there[name], root / name)
    return len(taken), [carry_prices(root, live)] + ([f"The table of the bridge's records on Ergo is the one on main: {why}"] if why else [])


# ---------------------------------------------------------------- all reward transactions at once

def rewards_read():
    """(reward transactions read, all of them) by the event list on disk. The run counts them in the same way."""
    from checks import events, flows
    items = json.loads(events.CACHE.read_text())["items"]
    return flows.read_so_far(items, {r["id"] for r in flows.read_jsonl(flows.REWARDS)[0]})


def fill(minutes, call=subprocess.run, count=rewards_read, clock=time.monotonic, sleep=time.sleep, log=print):
    """Reads what is missing until nothing is, the time is over, or three tries in a row gave nothing. What was read is kept in any case.
    -> whether all are read"""
    end, before, idle, first = clock() + minutes * 60, 0, 0, True
    while (left := end - clock()) > 0:
        argv = [sys.executable, "-B", "-m", "checks.flows", *(["--refresh-events"] if first else []), "--fetch", "10000", "--backfill"]
        try:
            call(argv, cwd=ROOT, timeout=left)
        except subprocess.TimeoutExpired:
            log("the time for the fill is over")
        try:
            have, wanted = count()
        except (OSError, ValueError, KeyError) as e:
            have, wanted = 0, None
            log(f"the event list cannot be used, {type(e).__name__}")
        log(f"FILL: reward transactions read: {have} of {'an unknown number' if wanted is None else wanted}")
        if wanted and have == wanted:
            return True
        first, idle, before = wanted is None, 0 if have > before else idle + 1, max(have, before)
        if idle == 3:
            break
        sleep(min(120, max(0, end - clock())))     # the source may need a rest
    return False


# ---------------------------------------------------------------- the price table

NOT_TOPPED_UP = "The price table was not brought up to date in this run"


def top_up(minutes, call=subprocess.run, now=time.time):
    """Runs tools/price_history.py when the price table ends before yesterday, UTC. The table has a day when one of its feeds has: the traffic check
    judges by the same day, and most feeds of small coins ended long ago. Never raises. -> (one line, what the tool said)"""
    try:
        from checks import events, flows
        path = pathlib.Path(flows.PRICE_TABLE)
        yesterday, end = time.strftime("%Y-%m-%d", time.gmtime(now() - 86400)), last_day(path)
        if end and end >= yesterday:
            return f"The price table ends {end}. No price was asked for", ""
        if not events.CACHE.exists():
            return f"The price table ends {end}. It is not brought up to date in this run: the tool needs the event list, and the cache has none yet", ""
        try:
            done = call([sys.executable, "-B", "-m", "tools.price_history"], cwd=ROOT, timeout=minutes * 60, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except subprocess.TimeoutExpired as e:
            return f"{NOT_TOPPED_UP}: stopped after {minutes} minutes. It ends {end}", (e.stdout or b"").decode(errors="replace")
        said, new = done.stdout.decode(errors="replace"), last_day(path)
        if done.returncode:
            return f"{NOT_TOPPED_UP}: the tool ended with exit {done.returncode}. It ends {new}", said
        if not new or new < yesterday:
            return f"{NOT_TOPPED_UP}: the source has no price for {yesterday}. It ends {new}", said
        return f"The price table was brought up to date. It ended {end} and ends {new} now", said
    except Exception as e:      # whatever it was, the run goes on with the table as it is
        return f"{NOT_TOPPED_UP}: {type(e).__name__}", ""


# ---------------------------------------------------------------- the monitor, and what it leaves behind

SUBREAPER = 36      # PR_SET_CHILD_SUBREAPER of Linux
END_WITHIN = 30     # seconds
STEP_MINUTES = 15   # for each step without a limit of its own below. Longest known: reserves 13 minutes when it reads three times
PAYOUTS_MINUTES = 8     # the payouts step gets less: it hung twice on GitHub, and its longest good time there is about 2 minutes
TRIGGERS_MINUTES = 20   # more than the others: after a day without runs it has BLOCK_LIMIT blocks to read, 14 minutes as measured, and stopped it saves nothing
END_MINUTES = 3     # of the time of the run, kept free of steps: it has to judge and write what it found before it is stopped from outside


def below(pid):
    """The processes that this one started, and those that they started, from /proc."""
    parent = {}
    for p in pathlib.Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError):      # it has ended
            parent[int(p.parent.name)] = int(p.read_text(errors="replace").rpartition(")")[2].split()[1])
    out = [pid]
    for x in out:       # grows while it is read
        out += [k for k, v in parent.items() if v == x]
    return out[1:]


def end_all():
    """Ends every process below this one and waits until none is left. Stop when one stays. Only for a process that takes over the children of
    those that ended (run_monitor): when it has no child any more, there is none further below either."""
    end = time.monotonic() + END_WITHIN
    while True:
        for pid in below(os.getpid()):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:       # no child is left
            return
        if time.monotonic() > end:
            raise Stop("a process that the monitor started could not be ended")
        time.sleep(0.02)


def run_monitor(argv, summary, progress):
    """Runs the program and ends all that it left running, also what has a session of its own. -> its exit code, as a shell gives it.
    It does not get the settings of the bot: it has no use for them.
    A process whose parent has ended goes to this one and not to the first process of the machine. So all of them stay below this one."""
    if ctypes.CDLL(None, use_errno=True).prctl(SUBREAPER, 1, 0, 0, 0):
        raise Stop("what the monitor leaves running could not be followed, so it was not started")
    try:
        with open(summary, "w") as o, open(progress, "w") as e:
            code = subprocess.Popen(argv, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=o, stderr=e, start_new_session=True,
                                    env={k: v for k, v in os.environ.items() if not k.startswith("TELEGRAM_")}).wait()
    finally:
        end_all()
    return code if code >= 0 else 128 - code


def monitor_command(minutes):
    """checks.run with limits that let it end by itself. `timeout` is the last resort."""
    return ["timeout", "--kill-after=60", f"{minutes}m", sys.executable, "-B", "-m", "checks.run", "--keep-all-days", "1",
            "--step-minutes", str(STEP_MINUTES), "--step-minutes", f"payouts={PAYOUTS_MINUTES}", "--step-minutes", f"triggers={TRIGGERS_MINUTES}",
            "--minutes", str(max(1, minutes - END_MINUTES))]


def trim_cache(root):
    """Removes the saved replies of every run of the reserve check. Never raises. -> one line with the size of .cache after it, without any name"""
    line = ""
    try:
        folder = pathlib.Path(root) / REPLIES
        for p in folder.iterdir() if folder.is_dir() else ():
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
    except Exception as e:
        line = f"The saved replies of the reserve check could not all be removed, {type(e).__name__}. "
    try:
        size = sum(os.lstat(os.path.join(folder, name)).st_size for folder, _, names in os.walk(pathlib.Path(root) / ".cache") for name in names)
        return f"{line}The cache folder holds {size / 1e6:.0f} MB after this run."
    except Exception as e:
        return f"{line}The size of the cache folder is not known, {type(e).__name__}."


# ---------------------------------------------------------------- what goes on the branch

def seconds(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def time_of_reading(folder):
    """The time of the reading in a folder, or Stop when the page and the alarm memory are not of one run."""
    try:
        status, memory = (json.loads((folder / name).read_text()) for name in (STATUS, MEMORY))
        at = seconds(status["generated"])
        if memory["last_run"] != status["generated"]:
            raise Stop("the page and the alarm memory are not of the same run")
        return at
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Stop(f"{STATUS} or {MEMORY} cannot be used, {type(e).__name__}") from None


def outcome(text):
    """The counts of a run in one line, from its own summary. Stop when it has none."""
    found = re.search(r"^Alarms: (\d+) new, (\d+) standing, (\d+) cleared, (\d+) reviewed$", text, re.M)
    if not found:
        raise Stop("the summary of the run has no line with its alarms")
    unread = re.search(r"^NOT READ OR NOT CHECKED, [^:\n]*: (\d+)$", text, re.M)
    return f"{found[0].removeprefix('Alarms: ')}, {unread[1] if unread else 0} not checked"


def page_address(repository):
    owner, _, name = repository.partition("/")
    if name.lower() == f"{owner.lower()}.github.io":        # the owner's own site has the host for itself
        return f"https://{owner.lower()}.github.io/"
    return f"https://{owner.lower()}.github.io/{name}/"


def keep_history(root, tree):
    """Puts the record of transfers into the tree, with every line of the one on `live` that this run lost. Never raises, so that no publish waits for it.
    -> what there is to say about it, or None"""
    said, before, now = None, None, None
    try:
        if (root / HISTORY).is_file() and not (root / HISTORY).is_symlink():
            now = (root / HISTORY).read_bytes()
    except OSError:
        pass            # then the one on live is published again
    try:
        if commit_before(root) and git(root, "ls-tree", "--name-only", BEFORE, "--", HISTORY).stdout:
            before = git(root, "cat-file", "blob", f"{BEFORE}:{HISTORY}").stdout
    except Exception:
        said = f"The record of transfers could not be compared with the one on {BRANCH}"
    if before is not None and now is None:
        now, said = before, f"The record of transfers of this run is missing or cannot be read. The one on {BRANCH} stays"
    elif before is not None and now != before:
        try:
            from checks import transfer_history     # here, so that a fault in it stops nothing else
            now, n, taken = transfer_history.union(before, now)
            said = ". ".join([f"The record of transfers lacked {n} line{'s' * (n != 1)} that {BRANCH} has. They were put back"] * bool(n)
                             + [f"In {taken} line{'s' * (taken != 1)} of the record of transfers something was taken over from {BRANCH}"] * bool(taken)) or None
        except Exception:       # the transfers of this run are in the list of the next one too
            now, said = before, f"The record of transfers of this run could not be compared. The one on {BRANCH} stays"
    if now is not None:
        try:
            (tree / HISTORY).parent.mkdir(parents=True, exist_ok=True)
            (tree / HISTORY).write_bytes(now)
        except Exception:
            said = "The record of transfers could not be written into the new tree"
            with contextlib.suppress(Exception):        # no half of it is published. Then publish() keeps the one on live
                (tree / HISTORY).unlink(missing_ok=True)
    return said


def history_stays(tree, parent, place):
    """If the new index has no record of transfers and the last commit of `live` has one, that one goes into the index. Never raises, so that no publish waits for it.
    place: the environment with the index. -> what there is to say about it, or None"""
    try:
        if not parent or git(tree, "ls-files", "--", HISTORY, env=place).stdout:
            return None
        there = git(tree, "ls-tree", parent, "--", HISTORY, env=place).stdout.decode().split()      # mode, kind, id, path
        if not there:
            return None
        git(tree, "update-index", "--add", "--cacheinfo", f"100644,{there[2]},{HISTORY}", env=place)
        return "The new tree has no record of transfers. The record of the last run stays"
    except Exception:
        return f"It is not known whether the record of transfers is still on {BRANCH}"


def stage(root, tree, code, since, summary, repository=PROJECT):
    """Builds in the folder `tree` what goes on `live`. Stop when this run left no reading. since: when the run began."""
    root, tree = pathlib.Path(root), pathlib.Path(tree)
    if code not in RESULT:
        raise Stop(f"the run ended with exit {code}, which is no result")
    outcome(summary)
    if time_of_reading(root) < since:       # checks.run also ends with 3 when it was stopped or could not start
        raise Stop(f"the run ended with exit {code} and left no new reading")
    if json.loads((root / STATUS).read_text()).get("read_to") is None:      # then the page keeps the last reading and marks it as old in time
        raise Stop("the run read no chain, so there is no reading to publish")
    if tree.exists() and any(tree.iterdir()):
        raise Stop("the folder for the new tree is not empty")
    tree.mkdir(parents=True, exist_ok=True)
    of_main = git(root, "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", "index.html", "LICENSE", "dashboard", *OWNERS).stdout.decode().split("\0")
    of_main = [name for name in of_main if name and name not in FRESH_DATA + NOT_THE_PAGE and not name.startswith("dashboard/readings/")]
    for name, p in files_in(root / "state", but=pathlib.Path(HISTORY).name).items():
        if f"state/{name}" not in OWNERS and not name.endswith(".tmp"):     # what a step that was stopped left half written
            put(p, tree / "state" / name)
    if said := keep_history(root, tree):
        print(said)
    for name, p in files_in(root / "dashboard").items():        # git ignores them on `main`, so they are taken from the folder
        if READING.fullmatch(f"dashboard/{name}"):
            put(p, tree / "dashboard" / name)
    for name in (*FRESH_DATA, PRICES):
        put(root / name, tree / name)
    unpack(root, "HEAD", tree, of_main)
    (tree / "README.md").write_text(README.format(page=page_address(repository)))
    files_in(tree)      # no link
    return tree


def slow_transfers(tree, repository):
    """Posts the messages about slow transfers that are due, if a bot is set up, and puts their memory into the tree. -> lines for the log. Never raises. repository: OWNER/NAME, or None when it is not
    known: then the messages have no link to the page."""
    try:
        from tools import messages      # here, so that a fault in it stops nothing else
        page = page_address(repository) if re.fullmatch(r"[\w.-]+/[\w.-]+", repository or "") else None
        encoding = sys.stdout.encoding or "utf-8"
        return messages.run(tree, page, ROOT).encode(encoding, "backslashreplace").decode(encoding)
    except Exception as e:      # whatever it was, the reading is published
        return f"The messages about slow transfers were not made in this run: {type(e).__name__}"


def publish(root, tree, summary, remote=REMOTE):
    """Commits the folder on top of the commit that the state came from, and pushes. -> the commit, or None when nothing differs from it.
    Stop when the branch has moved since: nothing is tried again."""
    root, tree = pathlib.Path(root), pathlib.Path(tree)
    at = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time_of_reading(tree)))
    message = f"Reading of {at} UTC: {outcome(summary)}"
    parent = commit_before(root)
    with tempfile.TemporaryDirectory() as t:
        place = {"GIT_DIR": git(root, "rev-parse", "--absolute-git-dir").stdout.decode().strip(), "GIT_WORK_TREE": str(tree.resolve()), "GIT_INDEX_FILE": f"{t}/index"}
        git(tree, "-c", "core.autocrlf=false", "add", "--all", "--force", ".", env=place)
        if said := history_stays(tree, parent, place):
            print(said)
        new = git(tree, "write-tree", env=place).stdout.decode().strip()
    if parent and git(root, "rev-parse", f"{parent}^{{tree}}").stdout.decode().strip() == new:
        return None
    who = {f"GIT_{x}_{k}": v for x in ("AUTHOR", "COMMITTER") for k, v in (("NAME", NAME), ("EMAIL", ADDRESS))}
    commit = git(root, "commit-tree", new, *(["-p", parent] if parent else []), "-m", message, env=who).stdout.decode().strip()
    git(root, "push", "--quiet", remote, f"{commit}:refs/heads/{BRANCH}")
    return commit


# ---------------------------------------------------------------- the key

def in_base64(key):
    """What base64 makes of the key in the middle of a text: one form for each of the three places it can start at, without the characters at the
    ends that also hold a part of the text around it."""
    return [base64.b64encode(bytes(n) + key)[(n * 8 + 5) // 6:(n + len(key)) * 8 // 6] for n in range(3)]


def count_in(stream, key):
    """How often the key is in a stream of bytes, as it is or in base64. Upper and lower case count as the same, but not in base64."""
    plain, coded = key.lower(), in_base64(key)
    n, rest, longest = 0, b"", max(map(len, (plain, *coded)))
    while chunk := stream.read(CHUNK):
        text = rest + chunk
        new = lambda word: max(0, len(rest) - len(word) + 1)       # where a word can start that was not whole before
        n += text.lower().count(plain, new(plain)) + sum(text.count(word, new(word)) for word in coded)
        rest = text[-(longest - 1):]
    return n


def sweep(paths, key, others=()):
    """[(file, how often the key is in it or in its name)] for the files that have it. A .gz file is looked through as it is and unpacked.
    Stop when a file or a folder cannot be looked through: then nobody knows. A value that the reader does not take as a key is not looked for.
    others: more secrets. They are not looked for here, but no name that has one is shown."""
    if not USABLE.fullmatch(key.strip()):
        return []
    key, found = key.strip().encode(), []
    has = lambda name: count_in(io.BytesIO(os.fsencode(name)), key)

    def files(path):
        """The path itself, or all below it. No link is followed."""
        def failed(e):
            raise Stop(f"{shown(path, pathlib.Path(e.filename or path))} could not be looked through, {type(e).__name__}") from None
        return [path] if path.is_file() else sorted(pathlib.Path(folder) / name for folder, *names in os.walk(path, onerror=failed) for name in names[0] + names[1])

    def shown(path, p):
        name = p.name if p == path else p.relative_to(path).as_posix()
        if any(count_in(io.BytesIO(os.fsencode(name)), x.encode()) for x in others):
            return "(a file with a secret in its name)"
        return "(a file with the key in its name)" if has(name) else f"{path.name}/{name}" if p != path else name
    for path in map(pathlib.Path, paths):
        if not path.exists():
            raise Stop("a path to look through is not there")
        for p in files(path):
            n = has(p.name if p == path else p.relative_to(path).as_posix())
            try:
                if p.is_symlink():
                    n += has(os.readlink(p))
                elif p.is_file():
                    with open(p, "rb") as f:
                        n += count_in(f, key)
                    if p.suffix == ".gz":
                        with gzip.open(p) as f:
                            n += count_in(f, key)
            except (OSError, EOFError, zlib.error) as e:
                raise Stop(f"{shown(path, p)} could not be looked through, {type(e).__name__}") from None
            if n:
                found.append((shown(path, p), n))
    return found


# ---------------------------------------------------------------- what the run said

NOTHING = "The run gave no result. Nothing was published: the page keeps the reading before and marks it out of date after two hours."
UNREAD = "Something was not read or not checked in this run. The page and the summary below say what."


@contextlib.contextmanager
def no_commands(out=print):
    """What is printed inside holds text from outside: GitHub is told to take no command from it."""
    word = secrets.token_hex(16)
    out(f"::stop-commands::{word}")
    try:
        yield
    finally:
        out(f"\n::{word}::")


def report(summary, progress, code, published, prices="", out=print, job=None, stage="", cache=""):
    """Prints the output of the run. prices: what `prices` left, its own line first. job: the file of the job summary. stage: what `stage` said.
    cache: the line of `trim-cache`."""
    line = prices.partition("\n")[0] or f"{NOT_TOPPED_UP}: the step was cut off"
    first = "\n\n".join(x for x in (NOTHING if not published else UNREAD if code == 3 else "", line if line.startswith(NOT_TOPPED_UP) else "") if x)
    text = summary if published else f"{summary}\n{progress[-20_000:]}"
    with no_commands(out):
        out(f"{stage}{cache}{prices}\n{progress if published else ''}{text}")
    if first:
        out(first)
    if job:
        with open(job, "a") as f:
            f.write(f"{first}\n\n{html.escape(cache.strip())}\n\n<pre>{html.escape(text[:300_000])}</pre>\n")


# ---------------------------------------------------------------- the command line

def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m tools.publish_live", description="The steps around an hourly run on GitHub.")
    sub = ap.add_subparsers(dest="what", required=True)
    add = lambda name, *options: [p := sub.add_parser(name)] + [p.add_argument(x, required=True, **kw) for x, kw in options]
    folder, number = {"type": pathlib.Path}, {"type": int}
    add("carry-in", ("--live", folder))
    add("fill", ("--minutes", number))
    add("prices", ("--out", folder), ("--minutes", number))
    add("run-monitor", ("--minutes", number), ("--summary", folder), ("--progress", folder), ("--code", folder))
    sub.add_parser("trim-cache")
    add("stage", ("--tree", folder), ("--summary", folder), ("--code", number), ("--since", number))
    add("report", ("--summary", folder), ("--progress", folder), ("--prices", folder), ("--stage", folder), ("--cache", folder), ("--code", number))[0].add_argument("--publish", default="no")
    add("publish", ("--tree", folder), ("--summary", folder))
    sub.add_parser("sweep").add_argument("paths", nargs="+", type=pathlib.Path)
    args = ap.parse_args(argv)
    text = lambda p: p.read_text(errors="replace")
    try:
        if args.what == "carry-in":
            commit = get_live(ROOT, args.live)
            n, lines = carry_in(ROOT, args.live if commit else None)
            print(f"{n} files taken over from the branch {BRANCH}, commit {commit}" if commit else f"There is no branch {BRANCH} yet: this run starts from the state on main")
            for line in lines:
                print(line)
        elif args.what == "fill":
            say = lambda s: print(s, flush=True)
            with no_commands(say):
                whole = fill(args.minutes, log=say)
            if not whole:
                print("::warning::The fill of the traffic history is not complete. What was read is kept. Start the run by hand with `fill` again")
        elif args.what == "prices":
            line, said = top_up(args.minutes)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(f"{line}\n{said}")
        elif args.what == "run-monitor":
            args.code.write_text(f"{run_monitor(monitor_command(args.minutes), args.summary, args.progress)}\n")
        elif args.what == "trim-cache":
            print(trim_cache(ROOT))
        elif args.what == "stage":
            stage(ROOT, args.tree, args.code, args.since, text(args.summary), os.environ.get("GITHUB_REPOSITORY") or PROJECT)
            print("The tree for the branch is built", flush=True)
            print(slow_transfers(args.tree, os.environ.get("GITHUB_REPOSITORY")))
        elif args.what == "sweep":
            key, token = os.environ.get(KEY, ""), os.environ.get(BOT, "").strip()
            secret = (BOT_TOKEN.fullmatch(token) or ("", ""))[1]       # the part after the colon: it is also found where the colon is written in another way
            found = sweep(args.paths, key, [secret] if secret else [])
            for name, n in found:
                print(f"THE KEY IS IN {name}, {n} times")
            of_bot = sweep(args.paths, secret, [key.strip()] if USABLE.fullmatch(key.strip()) else []) if secret else []
            for name, _ in of_bot:
                print(f"The bot token is in {name}")
            if found or of_bot:
                raise Stop(f"the {' and the '.join(['key'] * bool(found) + ['bot token'] * bool(of_bot))} {'were' if found and of_bot else 'was'} found. Nothing is published and nothing is kept")
            print("No key is set, so there is none to look for" if not key.strip() else "The key is in none of the files" if USABLE.fullmatch(key.strip()) else
                  "The key set is not a usable NodeReal key. The reader does not use it, so it was not looked for")
            if token:
                print("The bot token is in none of the files" if secret else "The bot token set does not look like one. It is not used, so it was not looked for")
        elif args.what == "report":
            report(text(args.summary), text(args.progress), args.code, args.publish == "yes", text(args.prices) if args.prices.exists() else "",
                   job=os.environ.get("GITHUB_STEP_SUMMARY"), stage=text(args.stage), cache=text(args.cache))
            return 0 if args.publish == "yes" else 1
        else:
            commit = publish(ROOT, args.tree, text(args.summary))
            print(f"Pushed to {BRANCH}: {commit}" if commit else f"Nothing differs from the last commit on {BRANCH}: no commit was made")
    except Stop as e:
        print(f"STOPPED: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
