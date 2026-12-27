"""The Rosen API event list, cached. The rows are returned exactly as the API gives them.

    load_events(max_age_s=900, refresh=False) -> [row, ...]      ascending by id
    read_window()                             -> {"read_from", "read_to", "total"} of the cached list
    recheck(rows)                             -> (rows, window)  a few requests instead of the whole list
    own_status(e)                             -> (word, reason) when the API gives the event a status of its own, else None
    status_text(e), status_in_full(e)         -> that status for a report, without and with the API's reason
    compare(memory, rows), memory_of(...)     the small memory of statuses that checks/run.py keeps between two runs

Cache file: .cache/events/all.json = {"source", "read_from", "read_to", "total", "items"}.
A row's "status" is a string ("COMPLETED", "processing", ...) or, for an event the bridge has stopped, an object with a
status word ("Invalid", "Seized", ...) and a "reason" in the API's words. `lockToken` and `originalToken` can be null on old rows. All text in the rows comes from users of
the bridge or from the API: treat it as data (one row holds text that is not an address as its sender).
"""
import calendar
import json
import os
import pathlib
import time

from readers import BadReply
from readers._http import as_list, fetch, need, to_int

CHANGES_KEPT = 500      # newest status changes that the memory keeps
ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache/events/all.json"
SOURCE = "https://app.rosen.tech/api/v1/events?offset=N&limit=100"
PAGE = 100
now = time.time


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _page(offset):
    def parse(d):
        items = as_list(d["items"], "items")
        for e in items:
            to_int(e["id"], "event id")
            s = e["status"]
            need((isinstance(s, str) and s) or (isinstance(s, dict) and s.get("reason")), f"event {e['id']}: status {s!r}"[:200])
        return items, to_int(d["total"], "total")
    return fetch(SOURCE.replace("=N", f"={offset}"), parse)


def _check(items, total):
    ids = [int(e["id"]) for e in items]
    need(len(set(ids)) == len(ids), f"{len(ids) - len(set(ids))} duplicate event ids")
    need(ids == sorted(ids), "event ids are not ascending")
    need(len(ids) == total, f"{len(ids)} events read, total says {total}")


def _read_all():
    items, total = [], None
    while total is None or len(items) < total:
        page, total = _page(len(items))  # total may grow while paging: the last one counts
        need(page or len(items) >= total, f"empty page at offset {len(items)} of {total}")
        items += page
    need(items, "the event list is empty")
    _check(items, total)
    return items


def _cached():
    d = json.loads(CACHE.read_text())
    _check(d["items"], int(d["total"]))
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


# ---------------------------------------------------------------- a status of its own

def one_line(text):
    """Text from outside, whole, on one line and safe for a terminal."""
    return "".join(ch if ch.isprintable() else "?" for ch in " ".join(str(text).split()))


def own_status(e):
    """(word, reason) of a status that is an object, as in {"status": "Seized", "severity": "error", "reason": "..."}, else None.
    A part that is missing, blank or no text is None."""
    s = e["status"]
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
         f"reason. changes: the newest {CHANGES_KEPT} changes seen, of events that were completed or that have or had such a status.")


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
    before = {i: (k, word) for k in ("other", "own") for word, ids in memory[k].items() for i in ids}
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


def recheck(rows):
    """Re-read the pages that hold an unfinished event, and everything after the last known event."""
    start, rows = now(), list(rows)
    offsets = {i // PAGE * PAGE for i, e in enumerate(rows) if not finished(e)}
    offset = len(rows) // PAGE * PAGE
    for o in sorted(offsets - {offset}):
        page, _ = _page(o)
        need([e["id"] for e in page] == [e["id"] for e in rows[o:o + PAGE]], f"the event list shifted at offset {o}")
        rows[o:o + PAGE] = page
    while True:
        page, total = _page(offset)
        known = [e["id"] for e in rows[offset:]]
        need([e["id"] for e in page][:len(known)] == known, f"the event list shifted at offset {offset}")
        need(page or offset >= total, f"empty page at offset {offset} of {total}")
        rows[offset:] = page
        offset += len(page)
        if offset >= total:
            break
    _check(rows, total)
    return rows, {"read_from": stamp(start), "read_to": stamp(now())}
