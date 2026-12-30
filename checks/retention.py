"""Which old run files the monitor removes, and which it must keep. checks/run.py calls this at the end of a live run.

    python3 -B -m checks.run --plan         lists what would be removed and what is kept although it is old, and why. Removes nothing

The rule: all files are kept for KEEP_ALL_DAYS days. After that the last run of each UTC day is kept for DAILY_DAYS days. After that none is.
If the last run of a day did not finish, the last one that did is kept too. The time of a run is the one in the name of its file or folder.

What is looked at (GROUPS), and nothing else:
  .cache/run/TIME/                 the reports of a run and the inputs of its trigger check
  .cache/ws3/runs/TIME/            the saved replies of the reserve check, for its --replay
  state/reserves-TIME.json         the figures of the reserve check
  state/payout-replay-TIME.json    the findings of the payout check
A name that does not fit is left alone. So is a link, and a folder with a link in it or with a file that the monitor does not write. No link is followed.

What is kept whatever its age, because something still needs it:
  newest      the newest of each kind
  named       a file whose time stands in the README, the reference texts, the program or its tests, the baseline, the list of reviewed alarms or
              the history of the page, and a reserve file whose read time the baseline or an open alarm names. For saved replies that are
              named, also the reserve file before them: a replay compares with it
  evidence    the files of the run that last raised an alarm that is still open, and the newest payout or reserve file that raises a reviewed
              alarm. The saved inputs of the trigger check are not kept for a reviewed alarm: the list has its text
  marks       checks/reserves.py takes the mark for the running costs from every earlier reserve file with the same baseline. The files that are left
              must give the same mark for every coin, or a loss could be hidden or a false one shown. So must the wallets that held coin,
              and the newest file with measured running costs
  balances    the newest reserve file in which each coin was read: the next run compares with it
  payouts     checks/triggers.py puts the rows of every payout file together, and its alarm keys hold the payouts of an event. The files that are
              left must give the same rows, and must cover every closed trigger without a payout that is covered now. In practice this keeps about
              one old payout file a month

If one of these cannot be worked out, nothing is removed and the summary says why. The same if the clock of this machine and the newest block of Ergo
are more than CLOCK_DAYS days apart. A file that cannot be removed is a line in the summary, and the next run tries again. A file with a time to
come is left alone, and it does not count as the newest.
"""
import collections
import dataclasses
import json
import os
import pathlib
import re
import stat
import tempfile
import time

from checks import reserves, triggers
from checks.reserves import plural, seconds, stamp

KEEP_ALL_DAYS, DAILY_DAYS = 7, 90
CLOCK_DAYS = 1
DAY = 86400
TIME = r"(\d{8}T\d{6}Z)"
RUNS, REPLIES, RESERVES, PAYOUTS = ".cache/run", ".cache/ws3/runs", "state/reserves", "state/payout-replay"
GROUPS = {RUNS: (".cache/run", TIME, True), REPLIES: (".cache/ws3/runs", TIME, True),
          RESERVES: ("state", rf"reserves-{TIME}\.json", False), PAYOUTS: ("state", rf"payout-replay-{TIME}\.json", False)}
# the files that the monitor writes into the folder of a run
CONTENT = {RUNS: re.compile(r"(events|payouts|triggers|reserves|late|traffic|watchers)(\.errors)?\.txt|late\.json|summary\.txt|removed\.txt|triggers|"
                            r"triggers/(inputs\.json\.gz|transfers-to-ergo-below-amount-less-fees\.txt)"),
           REPLIES: re.compile(r"([0-9a-f]{32}-\d+|spends-binance-0x[0-9a-f]{40}-\d+|start|events|costs|tries|marks|triggers|prices)\.json\.gz")}
TEXTS = ("README.md", "reference/*.md", "checks/*.py", "readers/*.py", "tools/*.py", "tests/*.py")
LISTS = ("state/reserve-baseline.json", "state/trigger-reviewed.json", "dashboard/history.json")


@dataclasses.dataclass
class Item:
    group: str
    path: pathlib.Path
    time: int
    why: str = None         # why it is kept, or None
    files: list = None      # what is in it, for a folder
    size: int = 0

    @property
    def stamp(self):
        return compact(self.time)


def compact(t):
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(t))


def day(t):
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def time_of(text):
    """Unix seconds of a time in a name, or None if there is no such day or hour."""
    try:
        t = seconds(f"{text[:4]}-{text[4:6]}-{text[6:11]}:{text[11:13]}:{text[13:]}")
    except ValueError:
        return None
    return t if compact(t) == text else None


def real_folder(root, name):
    """The folder below root, or None if it is not there or a part of the way to it is a link."""
    path = root
    for part in name.split("/"):
        path = path / part
        if path.is_symlink() or not path.is_dir():
            return None
    return path


def look(root):
    """[Item] of everything whose name fits, oldest first."""
    out = []
    for group, (name, pattern, is_folder) in GROUPS.items():
        folder = real_folder(root, name)
        for p in folder.iterdir() if folder else ():
            m = re.fullmatch(pattern, p.name)
            t = time_of(m[1]) if m else None
            if t is not None and not p.is_symlink() and (p.is_dir() if is_folder else p.is_file()):
                out.append(Item(group, p, t))
    return sorted(out, key=lambda x: (x.time, x.group))


def measure(item):
    """Fills item.files, deepest first, and item.size. -> why the item must be left alone, or None."""
    if item.group not in CONTENT:
        item.files, item.size = [item.path], item.path.lstat().st_size
        return None
    files, folders = [], [item.path]
    for folder in folders:      # grows while it is read
        for p in sorted(folder.iterdir()):
            name, mode = p.relative_to(item.path).as_posix(), p.lstat().st_mode
            if not CONTENT[item.group].fullmatch(name) or not (stat.S_ISDIR(mode) if name == "triggers" else stat.S_ISREG(mode)):
                return f"it holds {triggers.shown(name)}, which is not a file of the monitor"
            if stat.S_ISDIR(mode):
                folders.append(p)
            else:
                files.append(p)
                item.size += p.lstat().st_size
    item.files = files + folders[::-1]
    return None


# ---------------------------------------------------------------- what something still needs

def times_named(text):
    """The times in a text, as unix seconds, in the two forms the monitor writes them."""
    found = {time_of(x) for x in re.findall(r"(?<!\d)\d{8}T\d{6}Z", text)}
    return (found | {time_of(re.sub("[-:]", "", x)) for x in re.findall(r"(?<!\d)\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", text)}) - {None}


def by_rule(items, at):
    """Marks what the rule itself keeps."""
    old, end = at - KEEP_ALL_DAYS * DAY, at - (KEEP_ALL_DAYS + DAILY_DAYS) * DAY
    finished = {x.stamp for x in items if x.group == RESERVES}
    of = collections.defaultdict(list)
    for x in items:
        of[x.group].append(x)
    for group, rows in of.items():
        for x in [x for x in rows if x.time <= at][-1:]:
            x.why = "the newest"
        days = collections.defaultdict(list)
        for x in rows:
            days[day(x.time)].append(x)
            if x.time >= old:
                x.why = x.why or f"not older than {KEEP_ALL_DAYS} days"
        whole = {RUNS: lambda x: (x.path / "summary.txt").is_file(), REPLIES: lambda x: x.stamp in finished}.get(group, lambda x: True)
        for d, rows in days.items():
            for x in [rows[-1]] + [x for x in rows if whole(x)][-1:]:
                if x.time >= end:
                    x.why = x.why or f"the last run of {d}"


def named(items, root, runs, entries):
    """Marks what the texts and lists of the monitor name. runs: {name of a reserve file: its document}. entries: the alarm memory."""
    said = {}
    for pattern in TEXTS + LISTS:
        for p in sorted(root.glob(pattern)):
            text = p.read_text()
            # the history of the page has the time of every run it knows. Only a file it names by its own name counts
            for t in ({time_of(x) for x in re.findall(r"(?<!\d)\d{8}T\d{6}Z", text)} - {None}) if p.name == "history.json" else times_named(text):
                said.setdefault(t, p.relative_to(root).as_posix())
    reserve_items = [x for x in items if x.group == RESERVES]
    base = root / LISTS[0]
    accepted = times_named(base.read_text()) if base.exists() else set()
    compared = {t for k, e in entries.items() if e["state"] == "open" for t in times_named(f"{k} {e['text']}")}
    for x in items:
        if x.time in said:
            x.why = x.why or f"named in {said[x.time]}"
        read = {seconds(t) for t in runs[x.path.name]["read_window"]} if x.path.name in runs else set()
        if accepted & read:
            x.why = x.why or f"its read time is named in {LISTS[0]}"
        if compared & (read | {x.time}):
            x.why = x.why or "an alarm that is still open names it"
    for x in items:
        if x.group == REPLIES and x.time in said:
            before = [y for y in reserve_items if y.time < x.time]
            if before:
                before[-1].why = before[-1].why or f"a replay of {x.path.name} compares with it"


def evidence(items, entries, listed, raised, broken):
    """Marks the files of the run that last raised each open alarm, and the newest file that raises each reviewed one.
    entries: the alarm memory. listed: the keys on the list. raised: a function that gives the keys a file raises."""
    starts = [x.time for x in items if x.group == RUNS]
    for t in sorted({seconds(e["last_seen"]) for e in entries.values() if e["state"] == "open"}):
        start = max((s for s in starts if s <= t), default=None)
        for x in items:
            if start is not None and start <= x.time <= t:
                x.why = x.why or "from the run that last raised an alarm that is still open"
    for group, begins in ((PAYOUTS, "payouts/"), (RESERVES, "reserves/")):
        left = {k for k in listed if k.startswith(begins)}
        for x in reversed([x for x in items if x.group == group and x.path.name not in broken]):
            if not left:
                break
            found = left & raised(x.path)
            if found:
                x.why = x.why or "the newest that raises a reviewed alarm"
                left -= found


def for_the_marks(items, runs, broken, base, assets):
    """Keeps the reserve files that the marks of the running costs and the comparison with the run before rest on."""
    rows = {x.path.name: x for x in items if x.group == RESERVES}
    for name in broken:
        rows[name].why = rows[name].why or "it cannot be read, and the reserve check says so in every run"
    hold = reserves.MARK_HOLD_H * 3600
    newest = max((seconds(d["read_window"][1]) for d in runs.values()), default=0)
    coins = {k: b for k, b in base["assets"].items() if k in assets and assets[k]["coin"] and assets[k]["home"] in reserves.COST_LIMIT}
    measured = {}       # {coin: the newest file with measured running costs}: without the history of its chain, a fall is compared with that run
    of = {k: [] for k in coins}         # {coin: [{"file", "read_to", "rest"}]}, oldest first
    held = collections.defaultdict(list)        # {(coin, wallet): [file]}
    why = "the marks of the reserve check rest on it"
    for name in sorted(runs):
        d = runs[name]
        read_to = d["read_window"][1]
        if seconds(read_to) >= newest - hold:       # its level is not settled yet
            rows[name].why = rows[name].why or why
        try:
            found = {k: reserves.saved_figure(d["assets"][k], b, k) for k, b in coins.items() if k in d["assets"]}
        except Exception:       # as in reserves.read_marks: such a file gives no mark at all, and it alarms
            rows[name].why = rows[name].why or "the reserve check cannot use it, and says so in every run"
            continue
        for k, got in found.items():
            if got:
                if got[2] is True:
                    measured[k] = name
                of[k].append({"file": name, "read_to": read_to, "rest": got[0]})
                for wallet in got[1]:
                    held[k, wallet].append(name)
    for names in held.values():
        if not any(rows[n].why for n in names):
            rows[names[-1]].why = why
    for name in measured.values():
        rows[name].why = rows[name].why or "the newest in which the running costs of a coin were measured"
    level = lambda found: found and found["raw"]
    full = {k: reserves.held_level(x) for k, x in of.items()}
    again = True
    while again:        # a file kept for one coin counts for the others too
        again = False
        for k, all_ in of.items():
            if level(reserves.held_level([x for x in all_ if rows[x["file"]].why])) == level(full[k]):
                continue
            order = [x["file"] for x in sorted((x for x in all_ if x["rest"] is not None), key=lambda x: (seconds(x["read_to"]), x["file"]))]
            span = order[order.index(full[k]["from"]):order.index(full[k]["to"]) + 1]
            more = [n for n in span if not rows[n].why] or [n for n in order if not rows[n].why]
            for n in more:
                rows[n].why = why
            again = bool(more) or again


def for_the_balances(items, folder, at):
    rows = {x.path.name: x for x in items if x.group == RESERVES}
    for x in reserves.previous_balances(folder, compact(at + 1)).values():
        if x["file"] in rows:
            rows[x["file"]].why = rows[x["file"]].why or "the newest in which a coin was read"


def for_the_payouts(items, table):
    """Keeps the payout files that the trigger check needs: what it takes from all of them must stay the same."""
    files = [x for x in items if x.group == PAYOUTS]
    why, got = "the trigger check takes payouts from it that no newer file has", {}
    with tempfile.TemporaryDirectory() as t:
        for n, x in enumerate(files):       # each file alone, read by the trigger check's own function
            one = pathlib.Path(t) / str(n)
            one.mkdir()
            (one / x.path.name).symlink_to(x.path.resolve())
            got[n] = triggers.load_payouts(one)
    merged = lambda numbers: {k: r for n in numbers for k, r in got[n]["rows"].items()}
    everything = merged(range(len(files)))
    while True:
        there = merged([n for n, x in enumerate(files) if x.why])
        wrong = [k for k, r in everything.items() if there.get(k) != r]
        if not wrong:
            break
        # the oldest payout first, and for it the newest file that has it as it stands: such a file covers most of what comes after it
        k = min(wrong, key=lambda k: (everything[k]["time"] or 0, k))
        n = max((n for n, x in enumerate(files) if not x.why and got[n]["rows"].get(k) == everything[k]), default=None)
        for n in range(len(files)) if n is None else (n,):
            files[n].why = files[n].why or why
    paid = {r["event"] for r in everything.values() if r["class"] == "matched"}
    covers = lambda n, t: any(a <= t["time"] and t["spent"]["time"] <= b for a, b in got[n]["read"].get(t["to"], ()))
    for t in table["triggers"].values():
        if t["spent"] and t["spent"]["kind"] == "reward" and t["to"] != "ergo" and t["event"] not in paid and None not in (t["time"], t["spent"]["time"]):
            able = [n for n in range(len(files)) if covers(n, t)]
            if able and not any(files[n].why for n in able):
                files[able[-1]].why = "it covers a closed trigger without a payout"


# ---------------------------------------------------------------- the plan, and the removal

def plan(root, at, entries, listed, raised, table):
    """[Item], oldest first. `why` is None for what goes. Raises when it cannot be told what is still needed. Writes nothing."""
    root = pathlib.Path(root)
    items = look(root)
    by_rule(items, at)
    if all(x.why for x in items):
        return items
    runs, broken = {}, []
    for x in items:
        if x.group == RESERVES:
            try:
                doc = json.loads(x.path.read_text())
                [seconds(t) for t in doc["read_window"]], doc["assets"].items()
                runs[x.path.name] = doc
            except (AttributeError, KeyError, TypeError, ValueError):
                broken.append(x.path.name)
    named(items, root, runs, entries)
    evidence(items, entries, listed, raised, broken)
    base = reserves.load_baseline(root / LISTS[0])
    assets, _ = reserves.load_assets(json.loads((root / reserves.TOKEN_MAP).read_text())["tokens"])
    for_the_marks(items, runs, broken, base, assets)
    if real_folder(root, "state"):
        for_the_balances(items, root / "state", at)
    for_the_payouts(items, table)
    for x in items:
        if x.why is None:
            x.why = measure(x)
    return items


def age_words(item, at):
    return f"older than {KEEP_ALL_DAYS} days, and not the last run of {day(item.time)}" if item.time >= at - (KEEP_ALL_DAYS + DAILY_DAYS) * DAY else (
        f"older than {KEEP_ALL_DAYS + DAILY_DAYS} days")


def size_text(n):
    return f"{n / 1e6:,.1f} MB"


def lines_of(items, root, at):
    """The list for --plan and for the folder of the run."""
    name = lambda x: x.path.relative_to(root).as_posix()
    gone, old = [x for x in items if x.why is None], [x for x in items if x.why and x.time < at - KEEP_ALL_DAYS * DAY]
    return [f"To remove: {len(gone)}, {size_text(sum(x.size for x in gone))}"] + [f"  {name(x)}  {size_text(x.size)}  {age_words(x, at)}" for x in gone] + [
        f"Kept, although older than {KEEP_ALL_DAYS} days: {len(old)}"] + [f"  {name(x)}  {x.why}" for x in old] + [
        f"Kept, not older than {KEEP_ALL_DAYS} days: {len(items) - len(gone) - len(old)}"]


def remove_one(root, path):
    """Removes a file or an empty folder. The way to it is opened part by part from the root, and none of them may be a link. So a link that is
    put there at any moment ends in an error, and nothing outside is removed."""
    *way, name = path.relative_to(root).parts
    folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in way:
            inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = inner
        if stat.S_ISDIR(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode):
            os.rmdir(name, dir_fd=folder)
        else:
            os.unlink(name, dir_fd=folder)
    finally:
        os.close(folder)


def remove(items, root):
    """Removes what the plan lets go. -> ([Item] that are gone, [(name, why not, how many of its files are gone, of how many)])"""
    gone, failed = [], []
    for x in items:
        if x.why is not None:
            continue
        name, done = x.path.relative_to(root).as_posix(), 0
        try:
            if real_folder(root, GROUPS[x.group][0]) is None or x.path.is_symlink():
                raise OSError("a part of the way to it is a link now")
            for p in x.files:
                if real_folder(root, p.parent.relative_to(root).as_posix()) is None:
                    raise OSError("a part of the way to it is a link now")
                remove_one(root, p)
                done += 1
            gone.append(x)
        except Exception as e:      # the others can still go
            files = sum(p.name != "triggers" and p != x.path for p in x.files) or 1        # the folders come last
            failed.append((name, f"{type(e).__name__}: {getattr(e, 'strerror', None) or e}", min(done, files), files))
    return gone, failed


def clean_up(root, at, block_time, report, **needs):
    """The end of a live run. -> the lines for the summary. Never raises. report: where the list goes when something was to be removed."""
    head = "Old run files: "
    try:
        if block_time is None or abs(at - block_time) > CLOCK_DAYS * DAY:
            return [f"{head}none removed. The newest block of Ergo that was read does not confirm the clock of this machine"]
        root = pathlib.Path(root)
        items = plan(root, at, **needs)
        if all(x.why for x in items):
            return [f"{head}none to remove"]
        report.write_text("\n".join(lines_of(items, root, at)) + "\n")       # first: if it cannot be written, nothing goes
        gone, failed = remove(items, root)
    except Exception as e:
        return [f"{head}none removed, it could not be worked out what is still needed: {triggers.no_path(reserves.error_text(e))[:300]}"]
    n = collections.Counter(x.group for x in gone)
    kinds = [(RUNS, "report folder"), (REPLIES, "folder", " of saved replies"), (RESERVES, "reserve file"), (PAYOUTS, "payout file")]
    what = ", ".join(plural(n[g], w[0]) + "".join(w[1:]) for g, *w in kinds if n[g])
    out = [f"{head}{len(gone)} removed ({what}), {size_text(sum(x.size for x in gone))}" if gone else
           f"{head}none removed{' completely' if any(n for _, _, n, _ in failed) else ''}"]
    if gone:
        out[0] += (". The page keeps its history of those runs, but they can no longer be replayed" if n[REPLIES] or n[RESERVES] else "") + (
            f". List: {report.relative_to(root).as_posix()}")
    return out + [(f"  not removed completely: {name}, {done} of {files} files are gone, " if done else f"  not removed: {name}, ") + triggers.no_path(why)
                  for name, why, done, files in failed[:10]] + (
        [f"  and {len(failed) - 10} more that could not be removed"] if len(failed) > 10 else [])
