"""The watchers of each chain: how many are registered, how many must agree, their permits, and what they have locked. Read from Ergo.

    python3 -B -m checks.watchers                 reads them now and writes state/watchers.json
    python3 -B -m checks.watchers --out FILE      the same into FILE

Read-only, public sources, about 22 requests. This check raises no alarm. A chain whose figures do not add up is not read, never zero.

Where it is (contract source: rosen-bridge/contract; the ids and addresses: reference/contracts-public-launch-7.2.0.json)
  repo box         one for each chain, with the token RWTRepoNFT and the chain's permit token RWT. R5 is the number of watchers (RwtRepo.es). A chain
                   is told by its RWT, not by the name in R4. The box also holds the RSN that was paid for permits, 1 RSN for 1 RWT
  collateral box   one for each watcher, with the chain's AwcNFT at its WatcherCollateral address. R4 is the watcher id, R5 all the RWT the watcher
                   has (Collateral.es). The box holds the RSN and the ERG that the watcher has locked
  config box       one for each chain, with its RepoConfigNFT. R4 is a list: RWT for one report, percent, offset, the most ever needed, and the
                   collateral asked for in ERG and in RSN (RepoConfig.es)

What is worked out
  must agree       min(most, offset + percent * watchers / 100, rounded down) + 1. Commitment.es asks for more commitments than that minimum
  reports allowed  (RWT - 0.001) / RWT for one report, rounded down. A report must leave some RWT in a permit box (Permit.es)

"Registered" says that a watcher has a permit and has not given it back. It does not say that its program runs.

A chain is taken only when all of this holds. Else it is read once more, and then it is not read, with the reason:
  * one repo box with its RWT is at its repo address, and R5 is a number of 0 or more
  * the lists came whole, and there are as many collateral boxes, each of another watcher, as R5 says
  * the RWT of all watchers and EXTRA are the RSN in the repo box. Each repo box holds that one smallest unit more, why is not known
  * the config box can be read
For all chains: the newest block moved by at most MOST_BLOCKS while they were read.

The public explorer is asked first. If a request to it fails, or it is not through its chains after MOST_SECONDS, everything is read once from a public
node, and nothing of the explorer is used. The node has as long: the chains it did not come to are not read.

A new contract release has other ids, and the boxes of the old ones go on answering. So once in a UTC day, with one request and no second try,
the newest release of the contracts is looked up. If it is not the one of the reference file, the run and the page say so.

state/watchers.json is written whole. Amounts in it are raw: RWT and RSN have 3 decimals, ERG has 9. A watcher is named by the first characters
of its id. Exit code: 0 every chain was read, 3 at least one was not.
"""
import argparse
import collections
import json
import pathlib
import re
import sys
import time

from checks.reserves import stamp, text, write_json
from readers import CHAINS, BadReply, ReaderError, SourceError
from readers._http import fetch, mask, need
from readers.ergo_watchers import Explorer, Node, NotWhole, longs, one_long, token_id

ROOT = pathlib.Path(__file__).resolve().parent.parent
FILE = ROOT / "state/watchers.json"
CONTRACTS = ROOT / "reference/contracts-public-launch-7.2.0.json"
RELEASES = "https://api.github.com/repos/rosen-bridge/contract/releases/latest"
SCHEMA = 1
EXTRA = 1               # raw RSN in each repo box beyond the permits
MOST_BLOCKS = 5
ID_LENGTH = 8           # characters of a watcher id that are shown
GIVE_UP = 2             # chains whose requests failed before the others are not asked for any more
MOST_SECONDS = 100      # after that no other chain is asked for from this source
SLOW = "too slow, "      # how the entry of a source that was left for that begins in `failed_sources`
RELEASE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,39}")     # the name of a release
FIGURES = ("watchers", "must_agree", "permits", "reports_allowed", "rsn_collateral", "erg_collateral", "rsn_for_permits")
ROW = ("id", "permits", "reports_allowed", "rsn_collateral", "erg_collateral")     # the columns of `list`
SETTINGS = ("batch", "percent", "offset", "most")
now = time.time
clock = time.monotonic


class Refused(Exception):
    """The figures of a chain cannot be taken, and why, in plain words."""


class TooSlow(SourceError):
    """A source that answered and was not through its chains after MOST_SECONDS."""


# ---------------------------------------------------------------- one chain, from its boxes. No request

def must_agree(watchers, settings):
    return min(settings["most"], settings["offset"] + settings["percent"] * watchers // 100) + 1


def reports_allowed(permits, batch):
    return max(0, (permits - 1) // batch)


def held(box, token):
    return sum(n for t, n in box["tokens"] if t == token)


def short_ids(ids):
    """The first characters of each id. Two that are alike there get both more, until they differ."""
    size = dict.fromkeys(ids, ID_LENGTH)
    while twice := [x for x, n in collections.Counter(i[:n] for i, n in size.items()).items() if n > 1]:
        for i, n in size.items():
            if i[:n] in twice:
                size[i] = n + 1
    return {i: i[:n] for i, n in size.items()}


def only_one(boxes, what):
    if len(boxes) != 1:
        raise Refused(f"{len(boxes)} {what[0]}es{what[1]} were found, not one" if boxes else f"no {what[0]}{what[1]} was found")
    return boxes[0]


def settings_of(ids, boxes):
    found = [b for b in boxes if held(b, ids["tokens"]["RepoConfigNFT"]) and b["address"] == ids["addresses"]["RepoConfig"]]
    box = only_one(found, ("config box", ""))
    try:
        got = dict(zip(SETTINGS, longs(box["regs"].get("R4")), strict=False))
        need(len(got) == len(SETTINGS) and got["batch"] > 0 and 0 <= got["percent"] <= 100 and got["offset"] >= 0 and got["most"] >= 0, "not the settings")
    except BadReply:
        raise Refused("the settings in the config box cannot be read") from None
    return got


def figures(ids, rsn, repo_boxes, collateral_boxes, config_boxes):
    """The figures of one chain, or Refused."""
    rwt = ids["tokens"]["RWTId"]
    repos = [b for b in repo_boxes if held(b, rwt) and b["address"] == ids["addresses"]["RWTRepo"]]
    repo = only_one(repos, ("repo box", " of the chain"))
    try:
        watchers = one_long(repo["regs"].get("R5"))
        need(watchers >= 0, "negative")
    except BadReply:
        raise Refused("the number of watchers in the repo box cannot be read") from None
    boxes = [b for b in collateral_boxes if held(b, ids["tokens"]["AwcNFT"]) and b["address"] == ids["addresses"]["WatcherCollateral"]]
    if len(boxes) != watchers:
        raise Refused(f"the repo box says {watchers} watchers, and {len(boxes)} collateral boxes were found")
    try:
        rows = [(token_id(b["regs"].get("R4")), one_long(b["regs"].get("R5")), held(b, rsn), b["erg"]) for b in boxes]
        need(all(permits >= 0 for _, permits, _, _ in rows), "negative")
    except BadReply:
        raise Refused("a collateral box cannot be read") from None
    if len({r[0] for r in rows}) != watchers:
        raise Refused("two collateral boxes name the same watcher")
    permits, paid = sum(r[1] for r in rows), held(repo, rsn)
    if permits + EXTRA != paid:
        raise Refused("the permits of the watchers do not fit the RSN in the repo box")
    settings = settings_of(ids, config_boxes)
    names = short_ids([r[0] for r in rows])
    rows = [[names[i], p, reports_allowed(p, settings["batch"]), r, e] for i, p, r, e in sorted(rows, key=lambda r: (-r[1], r[0]))]
    return {"read_error": None, "watchers": watchers, "must_agree": must_agree(watchers, settings), "permits": permits,
            "reports_allowed": sum(r[2] for r in rows), "rsn_collateral": sum(r[3] for r in rows), "erg_collateral": sum(r[4] for r in rows),
            "rsn_for_permits": permits, "settings": settings, "repo_box": {"id": repo["id"], "written_at": repo["height"]}, "list": rows}


def unread(why):
    return {"read_error": why} | dict.fromkeys((*FIGURES, "settings", "repo_box", "list"))


def unknown_repos(contracts, repo_boxes):
    """The RWT ids in repo boxes that the reference file does not have. A box without R5 is no repo box: spare tokens lie in one."""
    known = {contracts[c]["tokens"]["RWTId"] for c in CHAINS}
    return sorted({b["tokens"][1][0] for b in repo_boxes if "R5" in b["regs"] and len(b["tokens"]) > 1 and not known & {t for t, _ in b["tokens"]}})


# ---------------------------------------------------------------- the read

def why_failed(e):
    return f"the request failed, {' '.join(mask(e).split())[:140]}"


def read_chain(source, contracts, chain, repo_boxes):
    """The figures of one chain, or its reason after a second look. A request that fails raises."""
    ids, rsn = contracts[chain], contracts["tokens"]["RSN"]
    for again in (False, True):
        try:
            if again:       # a watcher may have come or gone between two requests
                repo_boxes = source.boxes(contracts["tokens"]["RWTRepoNFT"])
            return figures(ids, rsn, repo_boxes, source.boxes(ids["tokens"]["AwcNFT"]), source.boxes(ids["tokens"]["RepoConfigNFT"]))
        except NotWhole:
            why = "the list of its boxes did not come whole"
        except Refused as e:
            why = str(e)
    return unread(why)


def read_from(source, contracts, last):
    """Everything from one source. last: there is no other to ask, so a request that fails loses its chain only, and a slow source the chains
    it did not come to. But all chains are lost when the last source fails at the newest block, before or after them, or at the list of repo boxes."""
    started = clock()
    before = source.height()
    try:
        repo_boxes = source.boxes(contracts["tokens"]["RWTRepoNFT"])
    except NotWhole as e:
        raise BadReply(f"{source.name}: the list of repo boxes: {e}") from None
    chains, failed = {}, 0
    for chain in CHAINS:
        if failed == GIVE_UP:
            chains[chain] = unread("not asked for, the source had stopped answering")
            continue
        if clock() - started > MOST_SECONDS:
            if not last:
                raise TooSlow(source.name)
            chains[chain] = unread("not asked for, the source was too slow")
            continue
        try:
            chains[chain] = read_chain(source, contracts, chain, repo_boxes)
        except ReaderError as e:
            if not last:
                raise
            failed += 1
            chains[chain] = unread(why_failed(e))
    after = source.height()
    if abs(after - before) > MOST_BLOCKS:
        chains = {c: unread(f"the newest block went from {before} to {after} during the read") for c in CHAINS}
    return {"source": source.name, "blocks": [before, after], "chains": chains, "unknown_repo_boxes": unknown_repos(contracts, repo_boxes)}


def read(sources, contracts):
    """From the first source whose requests all work, else from the last one what it gives. Never raises for what a source does."""
    lost = []
    for n, source in enumerate(sources, 1):
        try:
            return read_from(source, contracts, n == len(sources)) | {"failed_sources": lost}
        except TooSlow as e:
            lost.append(f"{SLOW}{e}")
        except ReaderError as e:
            lost.append(why_failed(e))
    return {"source": None, "blocks": None, "chains": {c: unread(lost[-1]) for c in CHAINS}, "unknown_repo_boxes": [], "failed_sources": lost}


# ---------------------------------------------------------------- the newest release of the contracts

def look_up_release(old, day):
    """What is known of the newest release. old: that part of the last run's file, or None. At most one request in a UTC day, also when it fails."""
    old = old if isinstance(old, dict) else {}
    known = {k: old.get(k) for k in ("looked_on", "latest", "latest_on")}
    if known["latest"] is not None and not (isinstance(known["latest"], str) and RELEASE.fullmatch(known["latest"])):
        known = dict.fromkeys(known)
    if known["looked_on"] == day:
        return known | {"failed": None}

    def parse(d):
        need(isinstance(d["tag_name"], str) and RELEASE.fullmatch(d["tag_name"]), "no name of a release")
        return d["tag_name"]
    try:
        return {"looked_on": day, "latest": fetch(RELEASES, parse, tries=1), "latest_on": day, "failed": None}
    except ReaderError as e:
        return known | {"looked_on": day, "failed": why_failed(e)}


def release_note(doc):
    """The sentence for the run and the page when Rosen has published another release, else None."""
    latest = doc["release"]["latest"]
    return None if latest in (None, doc["contracts"]) else (
        f"Rosen published contract release {latest}; the watcher figures are read with the ids of {doc['contracts']} and may be out of date.")


# ---------------------------------------------------------------- the file

def check(doc):
    """The document, or ValueError when it is not one or does not add up. For a file on disk: nothing is asked for."""
    def fits(ok, what):
        if not ok:
            raise ValueError(f"the watcher file: {what}")
    whole = lambda n: type(n) is int and n >= 0
    try:
        fits(doc["schema"] == SCHEMA and set(doc["chains"]) == set(CHAINS) and doc["exit"] in (0, 3), "another form")
        stamps = [doc[k] for k in ("generated", "read_from", "read_to")]
        fits(all(isinstance(t, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", t) for t in stamps), "a time")
        fits(isinstance(doc["contracts"], str) and all(isinstance(doc["release"][k], str | None) for k in ("looked_on", "latest", "latest_on", "failed")), "the release")
        fits(all(isinstance(x, str) for k in ("unknown_repo_boxes", "failed_sources") for x in doc[k]), "its notes")
        fits(doc["exit"] == (3 if any(c["read_error"] is not None for c in doc["chains"].values()) else 0), "its exit code")
        for name, c in doc["chains"].items():
            if c["read_error"] is not None:
                fits(isinstance(c["read_error"], str) and c["read_error"].strip() and all(c[k] is None for k in (*FIGURES, "list")), f"{name}: figures of a chain that was not read")
                continue
            fits(isinstance(doc["source"], str) and len(doc["blocks"]) == 2 and all(whole(b) for b in doc["blocks"]), "no source or no block")
            rows, s = c["list"], c["settings"]
            fits(all(whole(c[k]) for k in FIGURES) and all(whole(s[k]) for k in SETTINGS) and s["batch"] > 0, f"{name}: a figure")
            fits(all(len(r) == len(ROW) and isinstance(r[0], str) and re.fullmatch(f"[0-9a-f]{{{ID_LENGTH},64}}", r[0]) and all(map(whole, r[1:])) for r in rows), f"{name}: the list")
            fits(len(rows) == c["watchers"] == len({r[0] for r in rows}), f"{name}: the list and the count")
            for i, k in enumerate(ROW[1:], 1):
                fits(sum(r[i] for r in rows) == c[k], f"{name}: {k} is not the sum of the list")
            fits(c["rsn_for_permits"] == c["permits"] and c["must_agree"] == must_agree(c["watchers"], s)
                 and all(r[2] == reports_allowed(r[1], s["batch"]) for r in rows), f"{name}: a figure that does not follow from the others")
            fits(rows == sorted(rows, key=lambda r: -r[1]), f"{name}: the order of the list")
    except (AttributeError, KeyError, TypeError) as e:
        raise ValueError(f"the watcher file is not one, {type(e).__name__}: {e}") from None
    return doc


def load(path):
    return check(json.loads(pathlib.Path(path).read_text()))


def notes(doc):
    """What there is to say beside the figures, a line each. None of it is an alarm."""
    note = release_note(doc)
    before = "was too slow" if doc["failed_sources"] and doc["failed_sources"][-1].startswith(SLOW) else "did not answer"
    return ([note] if note else []) + [
        f"A repo box on Ergo holds a permit token that the contract file of {doc['contracts']} does not know, {x[:ID_LENGTH]}: a chain may have been added." for x in doc["unknown_repo_boxes"]] + (
        [f"The watchers were read from {doc['source']}: the source before it {before}."] if doc["failed_sources"] and doc["source"] else []) + (
        ["The newest contract release of Rosen could not be looked up today."] if doc["release"]["failed"] else [])


def report(doc):
    n = [c for c in doc["chains"].values() if c["read_error"] is None]
    head = f"Watchers: {sum(c['watchers'] for c in n)} registered on {len(n)} of {len(CHAINS)} chains"
    L = [head + (f", {doc['source']}, blocks {doc['blocks'][0]} to {doc['blocks'][1]}" if doc["source"] else "")]
    for name, c in doc["chains"].items():
        L.append(f"  NOT READ {name}: {c['read_error']}" if c["read_error"] is not None else
                 f"  {name}: {c['watchers']} registered, {c['must_agree']} must agree, {c['reports_allowed']} reports allowed, RSN collateral {text(c['rsn_collateral'], 3)}, "
                 f"ERG collateral {text(c['erg_collateral'], 9)}, RSN for permits {text(c['rsn_for_permits'], 3)}")
    return L + notes(doc) + [f"exit {doc['exit']}"]


def last_release(path):
    try:
        return json.loads(path.read_text())["release"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def run(path=FILE, sources=None):
    """One read, written to the file. -> its document"""
    contracts = json.loads(CONTRACTS.read_text())
    started = now()
    got = read(sources or [Explorer(), Node()], contracts)
    ended = now()
    doc = {"schema": SCHEMA, "generated": None, "read_from": stamp(started), "read_to": stamp(ended), "contracts": contracts["version"],
           "exit": 3 if any(c["read_error"] is not None for c in got["chains"].values()) else 0,
           "release": look_up_release(last_release(path), time.strftime("%Y-%m-%d", time.gmtime(ended))),
           "units": "raw: RWT and RSN have 3 decimals, ERG has 9", "columns": list(ROW)} | got
    doc["generated"] = stamp(now())
    write_json(path, check(doc))
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m checks.watchers", description="Reads the registered watchers of each chain from Ergo.")
    ap.add_argument("--out", metavar="FILE", type=pathlib.Path, default=FILE, help="write here and not to state/watchers.json")
    doc = run(ap.parse_args(argv).out)
    print("\n".join(report(doc)))
    return doc["exit"]


if __name__ == "__main__":
    sys.exit(main())
