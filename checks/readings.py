"""The kept readings of the page: what a reader can look back at. checks/run.py calls this in a live run, never in a replay, a review or a plan.

  dashboard/readings/TIME.json    the status.json of one run, byte for byte. TIME is the time of its reading, the one the page shows
  dashboard/readings/index.json   the list the page offers, newest first: {"schema": 1, "readings": [{"time", "file", "verdict", "alarms"}]}.
                                  verdict is the word of the bridge's stamp on the page, alarms the number of open alarms

The rule: every reading of the last KEEP_ALL_DAYS days, then the last reading of each UTC day, for good. The option --keep-all-days of checks.run
is for the run files (checks/retention.py) and does not change it.

The list is made anew from the files each time, so a file it did not name comes back into it, and an entry without its file goes. A file that is not
a reading, or not the one its name says, is not listed, and it never counts as the last of its day. After the 7 days it goes, but only when its day
has a reading that can be used. A file that could not be read is not listed and stays. A name that does not fit is left alone. So is a link. A
reading with a time to come is neither listed nor removed.
"""
import dataclasses
import json
import os
import pathlib
import re

from checks import reserves, retention, triggers
from checks.reserves import plural, seconds

KEEP_ALL_DAYS = 7       # its own number, not that of checks/retention.py
FOLDER, INDEX = "readings", "index.json"
IN_REPO = f"dashboard/{FOLDER}"
NAME = re.compile(rf"{retention.TIME}\.json")
AHEAD = 300             # seconds a reading may be ahead of the clock, as in checks/run.py and on the page
# The words of the page for each verdict (VERDICT_META in dashboard/index.html), in small letters. A test compares the two
WORDS = {"short": "short", "unresolved": "unresolved", "not_read": "not read", "short_explained": "balanced, tx fees", "in_flight": "in flight", "covered": "balanced"}
HEAD = "Kept readings of the page: "


@dataclasses.dataclass
class Reading:
    path: pathlib.Path
    time: int
    entry: dict = None      # its line in the list, or None when it cannot be used
    size: int = 0
    readable: bool = True   # False when the file could not be read. That says nothing about what is in it


def stamp_word(doc):
    """The word on the bridge's stamp, as judge() of the page finds it: the worst of the bridge and its chains, and what is balanced only once tx fees
    are counted says so."""
    verdict = reserves.worst([doc["bridge"]["verdict"], *(c["verdict"] for c in doc["chains"])])
    fees = any((x["assets_within_dust"] or 0) > 0 for x in (doc["bridge"], *doc["chains"]))
    return WORDS["short_explained" if verdict == "covered" and fees else verdict]


def entry_of(raw, name):
    """The line of a reading in the list, or None when the file is not the reading its name says."""
    try:
        doc = json.loads(raw)
        if doc["schema"] != 1 or f"{retention.compact(seconds(doc['read_to']))}.json" != name:
            return None
        return {"time": doc["read_to"], "file": name, "verdict": stamp_word(doc), "alarms": len(doc["alarms"])}
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return None


def look(page, at):
    """[Reading] in the folder beside the page, oldest first, without those of a time to come. page: the folder with status.json."""
    out, folder = [], retention.real_folder(page, FOLDER)
    for p in folder.iterdir() if folder else ():
        m = NAME.fullmatch(p.name)
        t = retention.time_of(m[1]) if m else None
        if t is None or t > at + AHEAD or p.is_symlink() or not p.is_file():
            continue
        try:
            out.append(Reading(p, t, entry_of(p.read_bytes(), p.name), p.stat().st_size))
        except OSError:
            out.append(Reading(p, t, readable=False))
    return sorted(out, key=lambda x: x.time)


def to_remove(rows, at):
    """Those that the rule lets go, oldest first. A day without a usable reading loses nothing: a later version may know how to use one."""
    last = {retention.day(x.time): x for x in rows if x.entry}      # oldest first, so the last one of a day stays in it
    return [x for x in rows if x.readable and x.time < at - KEEP_ALL_DAYS * retention.DAY and retention.day(x.time) in last and last[retention.day(x.time)] is not x]


def write_whole(path, raw):
    """Whole or not at all."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_index(folder, rows):
    entries = [x.entry for x in reversed(rows) if x.entry]
    write_whole(folder / INDEX, (json.dumps({"schema": 1, "readings": entries}, indent=1) + "\n").encode())


def reason(e):
    return triggers.no_path(reserves.error_text(e))[:300]


def keep(status_path, at):
    """Keeps the reading that was just written. -> lines for the summary, only when something is wrong. Never raises."""
    try:
        page, raw = status_path.parent, status_path.read_bytes()
        read_to = json.loads(raw)["read_to"]
        if read_to is None:
            return [f"{HEAD}this run has no time of a reading, so it is not kept as one"]
        (page / FOLDER).mkdir(exist_ok=True)
        folder = retention.real_folder(page, FOLDER)
        if folder is None:
            raise OSError("the folder is a link")
        write_whole(folder / f"{retention.compact(seconds(read_to))}.json", raw)
        write_index(folder, look(page, at))
        return []
    except Exception as e:
        return [f"{HEAD}this one was not kept, or not put on the list: {reason(e)}"]


def clean_up(root, at, block_time):
    """The end of a live run: removes what the rule lets go. -> lines for the summary. Never raises. block_time: the newest block of Ergo, which has to
    confirm the clock as it does for the run files."""
    try:
        page = pathlib.Path(root) / "dashboard"
        rows = look(page, at)
        old = to_remove(rows, at)
        if not old:
            return []
        if block_time is None or abs(at - block_time) > retention.CLOCK_DAYS * retention.DAY:
            return [f"{HEAD}none removed. The newest block of Ergo that was read does not confirm the clock of this machine"]
        gone = {x.path.name for x in old}
        write_index(page / FOLDER, [x for x in rows if x.path.name not in gone])       # first: the page never offers one that is gone
        failed = []
        for x in old:
            try:
                retention.remove_one(pathlib.Path(root), x.path)
            except OSError as e:
                failed.append(f"  not removed: {IN_REPO}/{x.path.name}, {reason(e)}")
    except Exception as e:
        return [f"{HEAD}none removed: {reason(e)}"]
    return [f"{HEAD}{len(old) - len(failed)} removed, {len(rows) - len(old) + len(failed)} left"] + failed[:10]


def plan_lines(root, at):
    """What the next live run would remove, for --plan. Removes and writes nothing."""
    rows = look(pathlib.Path(root) / "dashboard", at)
    old = to_remove(rows, at)
    why = lambda x: "not usable" if x.entry is None else f"not the last reading of {retention.day(x.time)}"
    return [f"{HEAD}{plural(len(old), 'file')} to remove, {retention.size_text(sum(x.size for x in old))}, {len(rows) - len(old)} to keep"] + [
        f"  {IN_REPO}/{x.path.name}  {retention.size_text(x.size)}  older than {KEEP_ALL_DAYS} days, and {why(x)}" for x in old]
