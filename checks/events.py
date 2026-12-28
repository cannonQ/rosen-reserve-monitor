"""The Rosen API event list, cached. The rows are returned exactly as the API gives them.

    load_events(max_age_s=900, refresh=False) -> [row, ...]      ascending by id
    read_window()                             -> {"read_from", "read_to", "total"} of the cached list
    recheck(rows)                             -> (rows, window)  ascending by id; a few requests, or the whole list when they do not fit
    own_status(e)                             -> (word, reason) when the API gives the event a status of its own, else None
    status_text(e), status_in_full(e)         -> that status for a report, without and with the API's reason
    compare(memory, rows), memory_of(...)     the small memory of statuses that checks/run.py keeps between two runs

The API gives the list in no order that can be relied on: an event can stand at another place in the next reply. So a full read takes the rows
in any order and sorts them here, and a list with a repeated event or a wrong count is read again from the start.

Cache file: .cache/events/all.json = {"source", "read_from", "read_to", "total", "items"}, the items ascending by id.
A row's "status" is a string (one of the words in IN_FLIGHT, FINISHED and STOPPED) or, for an event the bridge has stopped, an object with a
status word ("Invalid", "Seized", ...) and a "reason" in the API's words. `lockToken` and `originalToken` can be null on old rows. All text in the rows comes from users of
the bridge or from the API: treat it as data (one row holds text that is not an address as its sender).
"""
import calendar
import json
import os
import pathlib
import time

from readers import BadReply, SourceError
from readers._http import as_list, fetch, need, to_int

CHANGES_KEPT = 500      # newest status changes that the memory keeps
ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache/events/all.json"
SOURCE = "https://app.rosen.tech/api/v1/events?offset=N&limit=100"
BY_TIME = SOURCE + "&sorts=timestamp-ASC"    # the time of an event stays, so here an event keeps its place when its status changes
PAGE = 100
FULL_READS = 3          # so often the whole list is read before it is given up
now = time.time

# The status words of the API that are plain strings. On 2026-12-28 the status filter of its event list accepted the 16 words in capitals and refused
# "processing", which it had given to every transfer in flight until that day. "processing" stays: saved runs and stored lists hold it.
IN_FLIGHT = ("processing", "CREATED", "TRIGGERED", "PAYMENT_PENDING", "PAYMENT_SIGNING", "PAYMENT_SIGNED", "PAYMENT_SENT",
             "REWARD_PENDING", "REWARD_SIGNING", "REWARD_SIGNED", "REWARD_SENT")
FINISHED = "COMPLETED"
STOPPED = ("REJECTED", "TIMEOUT", "REACHED_LIMIT", "FRAUD", "UNKNOWN")      # never in flight and never paid: each is a status of its own


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _page(offset, source=SOURCE):
    def parse(d):
        items = as_list(d["items"], "items")
        for e in items:
            to_int(e["id"], "event id")
            s = e["status"]
            need((isinstance(s, str) and s) or (isinstance(s, dict) and s.get("reason")), f"event {e['id']}: status {s!r}"[:200])
        return items, to_int(d["total"], "total")
    return fetch(source.replace("=N", f"={offset}"), parse)


def _ids(items):
    return [int(e["id"]) for e in items]


def _fault(items, total):
    """What is wrong with a list that was read, or None: every id is there once, and as many as the total says."""
    twice = len(items) - len(set(_ids(items)))
    if twice:
        return f"{twice} duplicate event ids"
    return None if len(items) == total else f"{len(items)} events read, total says {total}"


def _read_all():
    """The whole list, ascending by id. Its order can change between two pages, and then a page repeats an event or misses one: the list
    is read again from the start, never put together from two reads."""
    for _ in range(FULL_READS):
        items, total = [], None
        while total is None or len(items) < total:
            page, total = _page(len(items))  # total may grow while paging: the last one counts
            if not page:
                break
            items += page
        need(items, "the event list is empty")
        fault = _fault(items, total)
        if not fault:
            return sorted(items, key=lambda e: int(e["id"]))
    raise BadReply(f"the event list was read {FULL_READS} times and was never whole, the last time: {fault}")


def _cached():
    """Our own file: written in ascending order, so anything else is a damaged file."""
    d = json.loads(CACHE.read_text())
    fault = _fault(d["items"], int(d["total"]))
    need(not fault, f"event cache: {fault}")
    need(_ids(d["items"]) == sorted(_ids(d["items"])), "event cache: event ids are not ascending")
    return d


def load_events(max_age_s=900, refresh=False):
    if not refresh and CACHE.exists():
        d = _cached()
        age = now() - calendar.timegm(time.strptime(d["read_to"], "%Y-%m-%dT%H:%M:%SZ"))
        if age <= max_age_s:
            return d["items"]
    start = now()
    items = _read_all()
    doc = {"source": SOURCE, "read_from": stamp(start), "read_to": stamp(now()), "total": str(len(items)), "items": items}
    try:
        text = json.dumps(doc)
    except TypeError as e:
        raise BadReply(f"event list holds a value that cannot be stored exactly: {e}") from e
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_name(f"all.json.{os.getpid()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, CACHE)  # readers of the file never see half of it
    return items


def read_window():
    d = json.loads(CACHE.read_text())
    return {k: d[k] for k in ("read_from", "read_to", "total")}


def finished(e):
    return e["status"] == "COMPLETED"


def in_flight(e):
    return e["status"] in IN_FLIGHT


# ---------------------------------------------------------------- a status of its own

def one_line(text):
    """Text from outside, whole, on one line and safe for a terminal."""
    return "".join(ch if ch.isprintable() else "?" for ch in " ".join(str(text).split()))


def own_status(e):
    """(word, reason) of a status that is an object, as in {"status": "Seized", "severity": "error", "reason": "..."}, or one of the words in STOPPED,
    which comes without a reason, else None. A part that is missing, blank or no text is None."""
    s = e["status"]
    if s in STOPPED:
        return s, None
    if not isinstance(s, dict):
        return None
    return tuple(one_line(s[k]) if isinstance(s.get(k), str) and s[k].strip() else None for k in ("status", "reason"))


def status_text(e):
    """The status without the reason, for alarms and other texts of one line."""
    word, _ = own_status(e)
    return f"the Rosen API gives it the status {word}" if word else "the Rosen API gives it a status without a name"


def status_in_full(e):
    """The status with the API's reason: whole, in quotation marks, and marked as the API's words."""
    _, reason = own_status(e)
    return status_text(e) + (f', in its words: "{reason}"' if reason else ", without a reason")


# ---------------------------------------------------------------- the memory of statuses

ABOUT = ("The status of every event in the Rosen event list at the last run of checks.run, so that the next run can say what changed. completed: ranges "
         "of event ids, first and last. other: the events with another status that is a word. own: the events for which the API gives a status with a "
         f"reason, or a word for a stopped event. changes: the newest {CHANGES_KEPT} changes seen, of events that were completed or that have or had such a status.")


def ranges(ids):
    """[[first, last], ...] of ids that follow each other."""
    out = []
    for i in sorted(ids):
        if out and out[-1][1] == i - 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


def _of(e):
    """("completed" | "other" | "own", the word)"""
    if finished(e):
        return "completed", "COMPLETED"
    own = own_status(e)
    return ("own", own[0] or "without a name") if own else ("other", one_line(e["status"]))


def memory_of(rows, window, changes):
    """What a run leaves for the next one."""
    ids = {"completed": [], "other": {}, "own": {}}
    for e in rows:
        kind, word = _of(e)
        (ids[kind] if kind == "completed" else ids[kind].setdefault(word, [])).append(int(e["id"]))
    return {"about": ABOUT, "read_from": window["read_from"], "read_to": window["read_to"], **ids, "completed": ranges(ids["completed"]), "changes": changes[-CHANGES_KEPT:]}


def load_memory(path):
    """The memory, or None when there is no file. ValueError when the file is there and is not a memory."""
    try:
        doc = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as e:
        raise ValueError(f"cannot be read, {type(e).__name__}") from None
    whole = lambda x: type(x) is int and x >= 0
    try:
        for k in ("read_from", "read_to"):
            time.strptime(doc[k], "%Y-%m-%dT%H:%M:%SZ")
        good = (all(whole(a) and whole(z) and a <= z < 10 ** 8 for a, z in doc["completed"]) and all(b[0] > a[1] for a, b in zip(doc["completed"], doc["completed"][1:]))
                and all(whole(i) for k in ("other", "own") for ids in doc[k].values() for i in ids)
                and all(whole(c["event"]) and isinstance(c["was"], str) and isinstance(c["now"], str | None) and type(c["own"]) is bool and all(
                    isinstance(c[k], str | None) for k in ("event_id", "from", "to")) for c in doc["changes"]))
        for c in doc["changes"]:
            for k in ("list_read", "seen"):
                time.strptime(c[k], "%Y-%m-%dT%H:%M:%SZ")
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        good = False
    if not good:
        raise ValueError("is not a memory of event statuses")
    return doc


def compare(memory, rows, window, seen):
    """The changes since the memory was written, by event id. An event counts when it was COMPLETED, or when the API gave or gives it a status
    of its own, or when it is no longer in the list. processing to COMPLETED is the usual way and is left out.
    A status of its own whose word is the one of the plain status before or after it is written with "(with a reason)".
    `now` is None for an event that is no longer in the list. own: whether the API gives it a status of its own now."""
    before = {i: ("own" if word in STOPPED else k, word) for k in ("other", "own") for word, ids in memory[k].items() for i in ids}
    today, out = {int(e["id"]): e for e in rows}, []

    def one(i, was):
        e = today.get(i)
        kind, word = _of(e) if e else (None, None)
        if was != (kind, word) and (e is None or was[0] != "other" or kind == "own"):
            then = was[1]
            if then == word:        # one of the two is a status of its own with the same word
                then, word = (f"{w} (with a reason)" if k == "own" else w for k, w in (was, (kind, word)))
            out.append({"event": i, "event_id": e and one_line(e["eventId"]), "from": e and one_line(e["fromChain"]), "to": e and one_line(e["toChain"]), "was": then,
                        "now": word, "own": kind == "own", "list_read": window["read_from"], "seen": stamp(seen)})
    for i, was in before.items():
        one(i, was)
    for a, z in memory["completed"]:
        for i in range(a, z + 1):
            one(i, ("completed", "COMPLETED"))
    return sorted(out, key=lambda c: c["event"])


def _reread(rows, source, place):
    """The rows with the pages read again that hold an unfinished event, and everything after the last known event. `source` is the list to ask
    for, and `place` gives where an event stands in it. BadReply when a page that is read does not hold the events that stand there by our rows,
    or when an event is repeated or the count is wrong. An event that vanished and a new one that stands in the same unread pages are not seen
    until the next full read."""
    rows = sorted(rows, key=place)
    offset = len(rows) // PAGE * PAGE
    for o in sorted({i // PAGE * PAGE for i, e in enumerate(rows) if not finished(e)} - {offset}):
        page, _ = _page(o, source)
        need(sorted(_ids(page)) == sorted(_ids(rows[o:o + PAGE])), f"other events than expected at offset {o}")
        rows[o:o + PAGE] = page
    last, rows, total = rows[offset:], rows[:offset], None
    while total is None or len(rows) < total:
        page, total = _page(len(rows), source)
        if not page:
            break
        rows += page
    need(set(_ids(last)) <= set(_ids(rows[offset:])), f"other events than expected after offset {offset}")
    fault = _fault(rows, total)
    need(not fault, fault)
    return sorted(rows, key=lambda e: int(e["id"]))


def recheck(rows):
    """The list as it is now: the pages that can have changed, or the whole list when those do not fit what we know or cannot be read.
    The pages are asked for by time, then by id with the plain URL, the way a saved run holds the replies."""
    start = now()
    for source, place in ((BY_TIME, lambda e: (e["timestamp"], int(e["id"]))), (SOURCE, lambda e: int(e["id"]))):
        try:
            new = _reread(rows, source, place)
            break
        except (BadReply, SourceError, KeyError, TypeError):    # the last two: a row without a usable time
            continue
    else:
        new = _read_all()
    gone = sorted(set(_ids(rows)) - set(_ids(new)))
    need(not gone, f"event {gone[0] if gone else None} is no longer in the event list")
    return new, {"read_from": stamp(start), "read_to": stamp(now())}
