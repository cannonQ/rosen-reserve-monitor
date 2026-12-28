"""The registered watchers. No request is made. Real replies, cut to the fields that are read:

tests/fixtures/watchers/explorer.json.gz   the public explorer, 2026-12-28: its newest block, the nine repo boxes, every collateral box of Ergo (two pages) and of
                                           Dogecoin, the nine config boxes
tests/fixtures/watchers/node.json.gz       the same of Dogecoin from a public node. Its newest header is from an hour later, 21 blocks on
tests/fixtures/watchers/research.json.gz   an earlier read of the same boxes with other code, through another node: per watcher its box, RWT, reports, RSN and ERG
"""
import contextlib
import copy
import gzip
import io
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from checks import status
from checks import watchers as W
from readers import CHAINS, SourceError, _http
from readers import ergo_watchers as E

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONTRACTS = json.loads(W.CONTRACTS.read_text())
RSN = CONTRACTS["tokens"]["RSN"]
REPO = CONTRACTS["tokens"]["RWTRepoNFT"]
NOTHING_OPENS = mock.patch.object(_http, "_transport", side_effect=AssertionError("a request"))


def fixture(name):
    return json.loads(gzip.decompress((ROOT / f"tests/fixtures/watchers/{name}.json.gz").read_bytes()))


def h(n):
    return f"{n:064x}"


def vlq(n):
    out = b""
    while n > 127:
        out += bytes([n & 127 | 128])
        n >>= 7
    return out + bytes([n])


zigzag = lambda n: vlq(n << 1 if n >= 0 else (-n << 1) - 1)
a_long = lambda n: (b"\x05" + zigzag(n)).hex()
some_longs = lambda *n: (b"\x11" + vlq(len(n)) + b"".join(map(zigzag, n))).hex()
an_id = lambda text: "0e20" + text


class World:
    """Invented boxes of nine chains, and a source that serves them. n: watchers of each chain."""
    name = "a.source"

    def __init__(self, n=3):
        self.heights, self.asked, self.lists, self.change = [100, 100], [], {}, {}
        repo = []
        for at, c in enumerate(CHAINS, 1):
            ids, wids = CONTRACTS[c], [f"{at * 1000 + i:08x}" + "0" * 56 for i in range(n)]
            permits = [3_000_000 * (i + 1) + 1 for i in range(n)]
            repo.append(self.box(ids["addresses"]["RWTRepo"], [(REPO, 1), (ids["tokens"]["RWTId"], 5), (RSN, sum(permits) + 1)], R4="0e00", R5=a_long(n)))
            self.lists[ids["tokens"]["AwcNFT"]] = [
                self.box(ids["addresses"]["WatcherCollateral"], [(ids["tokens"]["AwcNFT"], 1), (RSN, 30_000_000)], erg=800 * 10**9, R4=an_id(w), R5=a_long(p)) for w, p in zip(wids, permits, strict=True)]
            self.lists[ids["tokens"]["RepoConfigNFT"]] = [self.box(ids["addresses"]["RepoConfig"], [(ids["tokens"]["RepoConfigNFT"], 1)], R4=some_longs(3_000_000, 60, 1, 100, 8, 9))]
        self.lists[REPO] = repo

    made = 0

    def box(self, address, tokens, erg=1_000_000, **regs):
        World.made += 1
        return {"id": h(World.made), "height": 90, "address": address, "erg": erg, "tokens": tokens, "regs": regs}

    def height(self):
        return self.heights.pop(0)

    def boxes(self, token):
        """change: {token: [what to do at the first request for it, at the second, ...]}"""
        self.asked.append(token)
        found = copy.deepcopy(self.lists[token])
        if self.change.get(token):
            found = self.change[token].pop(0)(found)
        return found

    def of(self, chain, name):
        return self.lists[CONTRACTS[chain]["tokens"][name]]

    def repo(self, chain):
        return next(b for b in self.lists[REPO] if W.held(b, CONTRACTS[chain]["tokens"]["RWTId"]))

    def read(self):
        return W.read([self], CONTRACTS)


def document(got=None, at="2026-12-28T13:00:00Z", latest="7.2.0"):
    """state/watchers.json of a read."""
    got = got or World().read()
    return W.check({"schema": 1, "generated": at, "read_from": at, "read_to": at, "contracts": "7.2.0", "exit": 3 if any(c["read_error"] for c in got["chains"].values()) else 0,
                    "release": {"looked_on": at[:10], "latest": latest, "latest_on": at[:10], "failed": None}} | got)


class Registers(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual([E.one_long(x) for x in ("0500", "0566", "0501", "05808001")], [0, 51, -1, 8192])
        for n in (0, 1, -1, 63, 64, -64, 10**12, 2**63 - 1, -2**63):
            self.assertEqual(E.one_long(a_long(n)), n)
        self.assertEqual(E.longs(some_longs(3_000_000, 60, 1, 100, -5)), [3_000_000, 60, 1, 100, -5])
        self.assertEqual(E.token_id(an_id(h(7))), h(7))

    def test_what_is_no_number_is_refused(self):
        for bad in (None, 5, "", "05", "0580", "056600", "0466", "05zz", "056", "0566 ", "05" + "ff" * 12 + "01", "05ffffffffffffffffff7f"):
            with self.subTest(bad), self.assertRaises(E.ReaderError):
                E.one_long(bad)
        for bad in (None, "1102", "110102ff", "11ffffff7f", "0566"):
            with self.subTest(bad), self.assertRaises(E.ReaderError):
                E.longs(bad)
        for bad in (None, "0e20" + "00" * 31, "0e1f" + "00" * 32, "0520" + "00" * 32):
            with self.subTest(bad), self.assertRaises(E.ReaderError):
                E.token_id(bad)


class Sums(unittest.TestCase):
    def test_must_agree_of_the_nine_chains(self):
        settings = {"batch": 3_000_000, "percent": 60, "offset": 1, "most": 100}
        table = {51: 32, 48: 30, 11: 8, 10: 8, 29: 19, 19: 13, 43: 27, 16: 11}
        self.assertEqual({n: W.must_agree(n, settings) for n in table}, table)
        self.assertEqual(W.must_agree(400, settings), 101)       # never more than the most, and one

    def test_reports_allowed(self):
        for permits, want in ((30_000_000, 9), (30_000_001, 10), (29_999_999, 9), (3_000_000, 0), (3_000_001, 1), (1, 0), (0, 0)):
            self.assertEqual(W.reports_allowed(permits, 3_000_000), want, permits)

    def test_short_ids_that_are_alike_get_longer(self):
        a, b, c = "12345678" + "a" * 56, "12345678" + "ab" * 28, "87654321" + "0" * 56
        self.assertEqual(W.short_ids([a, b, c]), {a: "12345678aa", b: "12345678ab", c: "87654321"})
        w = World()
        for i, x in enumerate((a, b, c)):
            w.of("doge", "AwcNFT")[i]["regs"]["R4"] = an_id(x)
        doc = document(w.read())
        self.assertEqual(sorted(r[0] for r in doc["chains"]["doge"]["list"]), ["12345678aa", "12345678ab", "87654321"])


class Rules(unittest.TestCase):
    """Each rule broken alone: that chain is not read and never zero, and the eight others stand."""

    def only(self, w, chain="doge", says=""):
        got = document(w.read())["chains"]
        self.assertEqual([c for c in CHAINS if got[c]["read_error"] is not None], [chain])
        self.assertRegex(got[chain]["read_error"], says)
        self.assertEqual({got[chain][k] for k in W.FIGURES}, {None})
        self.assertIsNone(got[chain]["list"])
        self.assertEqual({got[c]["watchers"] for c in CHAINS if c != chain}, {3})
        return got

    def test_all_chains_read(self):
        doc = document()
        self.assertEqual((doc["exit"], doc["blocks"], doc["unknown_repo_boxes"]), (0, [100, 100], []))
        c = doc["chains"]["doge"]
        self.assertEqual((c["watchers"], c["must_agree"], c["permits"], c["reports_allowed"], c["rsn_collateral"], c["erg_collateral"], c["rsn_for_permits"]),
                         (3, 3, 18_000_003, 6, 90_000_000, 2400 * 10**9, 18_000_003))
        self.assertEqual([r[1] for r in c["list"]], [9_000_001, 6_000_001, 3_000_001])

    def test_nobody_registered_is_zero_and_read(self):
        c = document(World(0).read())["chains"]["doge"]
        self.assertEqual((c["read_error"], c["watchers"], c["permits"], c["list"]), (None, 0, 0, []))

    def test_no_repo_box(self):
        w = World()
        w.lists[REPO].remove(w.repo("doge"))
        self.only(w, says="^no repo box of the chain")

    def test_two_repo_boxes(self):
        w = World()
        w.lists[REPO].append(w.repo("doge") | {"id": h(10**9)})
        self.only(w, says="^2 repo boxes")

    def test_a_repo_box_at_another_address(self):
        w = World()
        w.repo("doge")["address"] = "9elsewhere"
        self.only(w, says="^no repo box")

    def test_the_number_in_the_repo_box(self):
        for bad in (a_long(-1), "0e00", None):
            with self.subTest(bad):
                w = World()
                w.repo("doge")["regs"]["R5"] = bad
                self.only(w, says="number of watchers in the repo box cannot be read")

    def test_one_collateral_box_too_few_or_too_many(self):
        for n in (a_long(2), a_long(4)):
            w = World()
            w.repo("doge")["regs"]["R5"] = n
            self.only(w, says="and 3 collateral boxes were found")

    def test_a_collateral_box_at_another_address(self):
        w = World()
        w.of("doge", "AwcNFT")[0]["address"] = "9elsewhere"
        self.only(w, says="says 3 watchers, and 2 collateral")

    def test_the_same_watcher_twice(self):
        w = World()
        a, b, _ = w.of("doge", "AwcNFT")
        a["regs"]["R4"] = b["regs"]["R4"]
        self.only(w, says="the same watcher")

    def test_a_collateral_box_that_cannot_be_read(self):
        for register, bad in (("R4", "0e00"), ("R5", "0e00"), ("R5", a_long(-3))):
            w = World()
            w.of("doge", "AwcNFT")[0]["regs"][register] = bad
            self.only(w, says="a collateral box cannot be read")

    def test_permits_that_do_not_fit_the_repo_box(self):
        for more in (1, -1):
            w = World()
            repo = w.repo("doge")
            repo["tokens"] = [(t, n + more * (t == RSN)) for t, n in repo["tokens"]]
            self.only(w, says="do not fit the RSN in the repo box")

    def test_the_config_box(self):
        for change, says in ((lambda b: b.clear(), "no config box"), (lambda b: b.append(b[0] | {"id": h(10**9)}), "2 config boxes"),
                             (lambda b: b[0].update(address="9elsewhere"), "no config box"), (lambda b: b[0]["regs"].update(R4=some_longs(0, 60, 1, 100)), "settings"),
                             (lambda b: b[0]["regs"].update(R4=some_longs(3, 60, 1)), "settings"), (lambda b: b[0]["regs"].clear(), "settings"),
                             (lambda b: b[0]["regs"].update(R4=some_longs(3, 101, 1, 100)), "settings")):
            w = World()
            change(w.of("doge", "RepoConfigNFT"))
            self.only(w, says=says)

    def test_boxes_of_strangers_are_left_out(self):
        """Spare tokens lie in a box that is no repo box, and a box with other tokens at a watcher address is nobody's collateral."""
        w = World()
        w.of("doge", "AwcNFT").append(w.box(CONTRACTS["doge"]["addresses"]["WatcherCollateral"], [("cd" * 32, 1), (RSN, 5)], R4=an_id(h(1)), R5=a_long(3_000_001)))
        w.lists[REPO].append(w.box("9spare", [(REPO, 4)]))
        w.of("doge", "AwcNFT").append(w.box("9spare", [(CONTRACTS["doge"]["tokens"]["AwcNFT"], 90)]))
        doc = document(w.read())
        self.assertEqual((doc["exit"], doc["unknown_repo_boxes"], doc["chains"]["doge"]["watchers"]), (0, [], 3))

    def test_a_repo_box_with_an_unknown_permit_token_is_said(self):
        w = World()
        w.lists[REPO].append(w.box("9new", [(REPO, 1), ("ab" * 32, 5)], R5=a_long(4)))
        doc = document(w.read())
        self.assertEqual((doc["exit"], doc["unknown_repo_boxes"]), (0, ["ab" * 32]))
        self.assertIn("does not know, abababab: a chain may have been added.", W.notes(doc)[0])


class Reading(unittest.TestCase):
    def test_a_second_look_when_a_watcher_came_between_two_requests(self):
        w = World()
        token = CONTRACTS["doge"]["tokens"]["AwcNFT"]
        w.change[token] = [lambda b: b[:2]]
        got = w.read()
        self.assertIsNone(got["chains"]["doge"]["read_error"])
        self.assertEqual((w.asked.count(REPO), w.asked.count(token), len(w.asked)), (2, 2, 1 + 18 + 3))
        w = World()
        w.change[token] = [lambda b: b[:2]] * 2
        self.assertIn("2 collateral boxes", w.read()["chains"]["doge"]["read_error"])
        self.assertEqual(w.asked.count(token), 2)       # and not a third

    def test_a_list_that_did_not_come_whole(self):
        def cut(_):
            raise E.NotWhole("x")
        w = World()
        w.change[CONTRACTS["doge"]["tokens"]["AwcNFT"]] = [cut, cut]
        got = w.read()["chains"]
        self.assertEqual([c for c in CHAINS if got[c]["read_error"]], ["doge"])
        self.assertIn("did not come whole", got["doge"]["read_error"])

    def test_a_list_of_repo_boxes_that_did_not_come_whole_sends_everything_to_the_next_source(self):
        def cut(_):
            raise E.NotWhole("x")
        first, second = World(2), World(3)
        first.change[REPO], second.name = [cut], "b.source"
        doc = document(W.read([first, second], CONTRACTS))
        self.assertEqual((doc["source"], doc["exit"], {c["watchers"] for c in doc["chains"].values()}, first.asked), ("b.source", 0, {3}, [REPO]))
        self.assertIn("the list of repo boxes", doc["failed_sources"][0])

    def slow(self, w, seconds):
        """Every reply of this source takes that long, by a clock of the test."""
        if not hasattr(self, "time"):
            self.time = 0
            clock = mock.patch.object(W, "clock", lambda: self.time)
            clock.start()
            self.addCleanup(clock.stop)
        boxes, height = w.boxes, w.height

        def late(real):
            def answer(*a):
                self.time += seconds
                return real(*a)
            return answer
        w.boxes, w.height = late(boxes), late(height)
        return w

    def test_a_slow_source_is_left_for_the_next_one(self):
        first, second = self.slow(World(2), 30), self.slow(World(3), 1)
        first.name, second.name = "a.slow", "b.source"
        doc = document(W.read([first, second], CONTRACTS))
        self.assertEqual((doc["source"], doc["exit"], {c["watchers"] for c in doc["chains"].values()}), ("b.source", 0, {3}))
        self.assertEqual(doc["failed_sources"], ["too slow, a.slow"])
        self.assertEqual(W.notes(doc), ["The watchers were read from b.source: the source before it was too slow."])
        self.assertEqual((len(first.asked), self.time), (3, 4 * 30 + 21))      # the repo boxes and one chain: 120 seconds, and then the next source
        second = self.slow(World(3), 1)
        self.assertEqual(W.read([self.slow(World(2), 4), second], CONTRACTS)["source"], "a.source")
        self.assertEqual(second.asked, [])          # 80 seconds are not too slow

    def test_a_slow_last_source_gives_the_chains_it_came_to(self):
        w = self.slow(World(), 30)
        doc = document(w.read())
        self.assertEqual([c for c, x in doc["chains"].items() if x["read_error"] is None], [CHAINS[0]])
        self.assertEqual({x["read_error"] for c, x in doc["chains"].items() if c != CHAINS[0]}, {"not asked for, the source was too slow"})
        self.assertEqual((doc["exit"], doc["source"], len(w.asked)), (3, "a.source", 3))

    def test_the_last_source_fails_at_the_closing_height(self):
        """Then nobody knows whether the newest block moved, so all is lost."""
        class Ends(World):
            def height(self):
                if len(self.heights) == 1:
                    raise SourceError("no answer")
                return super().height()
        doc = document(Ends().read())
        self.assertEqual((doc["exit"], doc["source"], {c["watchers"] for c in doc["chains"].values()}), (3, None, {None}))

    def test_heights_apart(self):
        for after, read in ((105, 9), (106, 0), (94, 0)):
            w = World()
            w.heights = [100, after]
            got = w.read()["chains"]
            self.assertEqual(sum(c["read_error"] is None for c in got.values()), read, after)

    @staticmethod
    def broken(w, *chains):
        def fail(_):
            raise SourceError("HTTP 503 from 10.0.0.7")
        for c in chains:
            w.change[CONTRACTS[c]["tokens"]["AwcNFT"]] = [fail]
        return w

    def test_a_failed_request_sends_everything_to_the_next_source(self):
        first, second = self.broken(World(2), "firo"), World(3)
        second.name = "b.source"
        doc = document(W.read([first, second], CONTRACTS))
        self.assertEqual((doc["source"], doc["exit"], {c["watchers"] for c in doc["chains"].values()}), ("b.source", 0, {3}))
        self.assertEqual(len(doc["failed_sources"]), 1)
        self.assertNotIn("10.0.0.7", doc["failed_sources"][0])
        self.assertIn("The watchers were read from b.source: the source before it did not answer.", W.notes(doc))

    def test_the_last_source(self):
        doc = document(self.broken(World(), "doge").read())
        self.assertEqual([c for c, x in doc["chains"].items() if x["read_error"]], ["doge"])
        doc = document(self.broken(World(), "bitcoin", "ethereum").read())      # after two it is not asked any more
        lost = [c for c, x in doc["chains"].items() if x["read_error"]]
        self.assertEqual(lost, ["bitcoin", *CHAINS[CHAINS.index("ethereum"):]])
        self.assertIn("stopped answering", doc["chains"]["handshake"]["read_error"])

    def test_no_source_at_all(self):
        class Gone(World):
            def height(self):
                raise SourceError("no answer")
        doc = document(W.read([Gone(), Gone()], CONTRACTS))
        self.assertEqual((doc["exit"], doc["source"], {c["watchers"] for c in doc["chains"].values()}, len(doc["failed_sources"])), (3, None, {None}, 2))


class Served(unittest.TestCase):
    """The two sources on real replies, through the reader every other check uses."""

    def setUp(self):
        self.replies = {E.EXPLORER + k: v for k, v in fixture("explorer").items()} | {E.NODE + k: v for k, v in fixture("node").items()}
        self.asked = []
        clock = mock.patch.object(E.time, "time", lambda: self.replies[f"{E.EXPLORER}/blocks?limit=1"]["items"][0]["timestamp"] / 1000 + 60)
        sent = mock.patch.object(_http, "_transport", self.send)
        for p in (clock, sent, mock.patch.object(_http, "_sleep")):
            p.start()
            self.addCleanup(p.stop)

    def send(self, url, body, headers, timeout):
        self.asked.append(url)
        self.assertIsNone(body)
        self.assertIn(url, self.replies)
        return 200, json.dumps(self.replies[url]).encode()

    def one(self, source, chain):
        return W.read_chain(source, CONTRACTS, chain, source.boxes(REPO))

    def test_against_an_earlier_read_with_other_code(self):
        """Dogecoin and Ergo: every collateral box is the same one as then, so every figure must be."""
        research = fixture("research")["watchers"]
        for chain, counts in (("ergo", (51, 32, 393)), ("doge", (10, 8, 50))):
            boxes = [b for b in E.Explorer().boxes(CONTRACTS[chain]["tokens"]["AwcNFT"]) if b["address"] == CONTRACTS[chain]["addresses"]["WatcherCollateral"]]
            self.assertEqual({E.token_id(b["regs"]["R4"]): b["id"] for b in boxes}, {w: x[0] for w, x in research[chain].items()})
            c = self.one(E.Explorer(), chain)
            self.assertEqual((c["watchers"], c["must_agree"], c["reports_allowed"]), counts)
            self.assertEqual(sorted(c["list"]), sorted([w[:8], *x[1:]] for w, x in research[chain].items()))

    def test_the_counts_of_the_nine_repo_boxes(self):
        repos, then = E.Explorer().boxes(REPO), fixture("research")["counts"]
        got = {}
        for c in CHAINS:
            box, = [b for b in repos if W.held(b, CONTRACTS[c]["tokens"]["RWTId"])]
            settings = W.settings_of(CONTRACTS[c], E.Explorer().boxes(CONTRACTS[c]["tokens"]["RepoConfigNFT"]))
            got[c] = (n := E.one_long(box["regs"]["R5"]), W.must_agree(n, settings))
        self.assertEqual(got, {"ergo": (51, 32), "cardano": (47, 30), "bitcoin": (11, 8), "bitcoin-runes": (10, 8), "ethereum": (29, 19), "binance": (19, 13), "doge": (10, 8),
                               "firo": (43, 27), "handshake": (16, 11)})
        self.assertEqual({c for c in CHAINS if got[c][0] != then[c]}, {"cardano"})        # one gave its permit back between the two reads

    def test_a_list_of_two_pages(self):
        self.assertEqual(len(E.Explorer().boxes(CONTRACTS["ergo"]["tokens"]["AwcNFT"])), 51 + 1)      # and the box with the spare tokens
        self.assertEqual([u.partition("&")[2] for u in self.asked], ["offset=0", "offset=50"])

    def test_both_sources_say_the_same(self):
        self.assertEqual(self.one(E.Explorer(), "doge"), self.one(E.Node(), "doge"))

    def test_pages_that_do_not_fit(self):
        url = f"{E.EXPLORER}/boxes/unspent/byTokenId/{CONTRACTS['ergo']['tokens']['AwcNFT']}?limit=50&offset="
        first, second = copy.deepcopy(self.replies[url + "0"]), copy.deepcopy(self.replies[url + "50"])
        for name, page in (("another total", second | {"total": first["total"] + 1}), ("an empty page", second | {"items": []}), ("a box twice", second | {"items": first["items"][:1] * len(second["items"])})):
            with self.subTest(name), self.assertRaises(E.NotWhole):
                self.replies[url + "50"] = page
                E.Explorer().boxes(CONTRACTS["ergo"]["tokens"]["AwcNFT"])

    def test_a_node_list_of_more_than_one_page(self):
        token, box = "ab" * 32, self.replies[next(k for k in self.replies if E.NODE in k and "byTokenId" in k)][0]
        for n, asked in ((0, 1), (99, 1), (100, 2), (230, 3)):
            many = [box | {"boxId": h(i)} for i in range(n)]
            self.asked.clear()
            self.replies |= {f"{E.NODE}/blockchain/box/unspent/byTokenId/{token}?limit=100&offset={i}": many[i:i + 100] for i in range(0, n + 1, 100)}
            self.assertEqual((len(E.Node().boxes(token)), len(self.asked)), (n, asked))

    def test_a_list_without_an_end_is_not_read_to_its_end(self):
        token = CONTRACTS["ergo"]["tokens"]["AwcNFT"]
        first = f"{E.EXPLORER}/boxes/unspent/byTokenId/{token}?limit=50&offset=0"
        self.replies[first] = self.replies[first] | {"total": E.MOST + 1}
        with self.assertRaises(E.NotWhole):
            E.Explorer().boxes(token)
        self.assertEqual(self.asked, [first])

    def test_a_box_that_is_none(self):
        box = self.replies[f"{E.EXPLORER}/boxes/unspent/byTokenId/{REPO}?limit=50&offset=0"]["items"][0]
        E._box(box, 1)
        less = [box["assets"][0] | {"amount": -1}, *box["assets"][1:]]
        for change, says in (({"value": -1}, "negative"), ({"assets": less}, "negative"), ({"spentTransactionId": h(1)}, "not an unspent box")):
            with self.subTest(change), self.assertRaisesRegex(E.ReaderError, says):
                E._box(box | change, 1)

    def test_a_page_is_asked_for_twice_and_no_more(self):
        def dead(url, body, headers, timeout):
            self.asked.append(url)
            raise TimeoutError("timed out")
        with mock.patch.object(_http, "_transport", dead):
            for ask in (E.Explorer().height, E.Node().height, lambda: E.Explorer().boxes(REPO), lambda: E.Node().boxes(REPO)):
                self.asked.clear()
                with self.assertRaises(SourceError):
                    ask()
                self.assertEqual((len(self.asked), len(set(self.asked))), (2, 1))
        self.asked.clear()

        def no_index(url, body, headers, timeout):
            if "indexedHeight" in url:
                return dead(url, body, headers, timeout)
            return 200, json.dumps(self.replies[url]).encode()
        with mock.patch.object(_http, "_transport", no_index), self.assertRaises(SourceError):
            E.Node().height()
        self.assertEqual(len(self.asked), 2)

    def test_a_node_that_is_stuck(self):
        """Its index is not behind its own chain, and that chain has stopped."""
        self.replies[f"{E.NODE}/blockchain/indexedHeight"] = {"indexedHeight": 1200000, "fullHeight": 1200000}
        self.assertEqual(E.Node().height(), 1200000)
        header = self.replies[f"{E.NODE}/blocks/lastHeaders/1"][0]
        with mock.patch.object(E.time, "time", lambda: header["timestamp"] / 1000 + E.MOST_AGE + 1), self.assertRaisesRegex(E.ReaderError, "hours old"):
            E.Node().height()
        self.replies[f"{E.NODE}/blocks/lastHeaders/1"] = []
        with self.assertRaises(E.ReaderError):
            E.Node().height()

    def test_a_source_that_has_stopped(self):
        with mock.patch.object(E.time, "time", lambda: self.replies[f"{E.EXPLORER}/blocks?limit=1"]["items"][0]["timestamp"] / 1000 + E.MOST_AGE + 1), self.assertRaisesRegex(E.ReaderError, "hours old"):
            E.Explorer().height()
        self.assertGreater(E.Node().height(), 1_948_000)
        self.replies[f"{E.NODE}/blockchain/indexedHeight"] = {"indexedHeight": 100, "fullHeight": 106}
        with self.assertRaisesRegex(E.ReaderError, "behind"):
            E.Node().height()


class Release(unittest.TestCase):
    def look(self, old, day="2026-12-28", reply=b'{"tag_name": "7.2.0"}', status_=200):
        asked = []

        def send(url, body, headers, timeout):
            asked.append((url, headers["User-Agent"]))
            if status_ is None:
                raise OSError("no way")
            return status_, reply
        with mock.patch.object(_http, "_transport", send), mock.patch.object(_http, "_sleep"):
            return W.look_up_release(old, day), asked

    def test_at_most_once_a_day_also_when_it_fails(self):
        got, asked = self.look(None)
        self.assertEqual((got["latest"], got["failed"], asked), ("7.2.0", None, [(W.RELEASES, "rosen-reserve-monitor/0")]))
        self.assertEqual(self.look(got)[1], [])
        self.assertEqual(len(self.look(got, "2026-12-29")[1]), 1)
        for how in ({"status_": 403}, {"status_": None}, {"reply": b"<html>"}, {"reply": b'{"tag_name": 7}'}, {"reply": b'{"tag_name": "a b <c>"}'}, {"reply": b"[]"}):
            with self.subTest(how):
                lost, asked = self.look(got, "2026-12-29", **how)
                self.assertEqual((lost["latest"], lost["looked_on"], len(asked)), ("7.2.0", "2026-12-29", 1))     # one request, no second try
                self.assertTrue(lost["failed"])
                self.assertEqual(self.look(lost, "2026-12-29")[1], [])

    def test_a_name_kept_from_the_last_run_is_looked_at_again(self):
        good, _ = self.look(None)
        for bad in (7, "", "<b>7.3.0</b>", "7.3.0\n", "7" * 41, ["7.3.0"]):
            with self.subTest(bad):
                got, asked = self.look(good | {"latest": bad})
                self.assertEqual((got, len(asked)), (good, 1))          # as if nothing were known: asked again on the same day
                lost, _ = self.look(good | {"latest": bad}, status_=403)
                self.assertEqual((lost["latest"], lost["latest_on"], lost["looked_on"]), (None, None, "2026-12-28"))
        self.assertEqual(self.look(good | {"latest": None})[1], [])     # a look that failed today is not made again

    def test_the_sentence(self):
        self.assertEqual(W.notes(document()), [])
        doc = document(latest="7.3.0")
        said = "Rosen published contract release 7.3.0; the watcher figures are read with the ids of 7.2.0 and may be out of date."
        self.assertEqual((W.notes(doc), doc["exit"]), ([said], 0))
        built = status.build(custody_of(), None, [], AT, doc)
        self.assertEqual({c["watchers"]["release_note"] for c in built["chains"]} | {built["bridge"]["watchers"]["release_note"]}, {said})
        self.assertEqual(status.faults(built), [])

    def test_a_failed_look_is_one_quiet_line(self):
        doc = document()
        doc["release"] |= {"failed": "the request failed, HTTP 403"}
        self.assertEqual((W.notes(doc), doc["exit"]), (["The newest contract release of Rosen could not be looked up today."], 0))
        doc["release"]["latest"] = None      # it was never known
        self.assertIsNone(W.release_note(doc))


class File(unittest.TestCase):
    def setUp(self):
        self.path = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / "watchers.json"

    def test_it_is_written_and_read_again(self):
        with mock.patch.object(_http, "_transport", return_value=(200, b'{"tag_name": "7.2.0"}')) as sent:
            W.run(self.path, [World()])
            doc = W.run(self.path, [World()])
        self.assertEqual(sent.call_count, 1)        # the day of the look is in the file
        with NOTHING_OPENS:
            self.assertEqual(W.load(self.path)["chains"], json.loads(json.dumps(doc["chains"])))

    def test_figures_that_do_not_add_up_are_never_written(self):
        real = W.figures
        with mock.patch.object(W, "figures", lambda *a: real(*a) | {"erg_collateral": 1}), mock.patch.object(_http, "_transport", return_value=(200, b'{"tag_name": "7.2.0"}')), \
                self.assertRaises(ValueError):
            W.run(self.path, [World()])
        self.assertFalse(self.path.exists())

    def test_the_program_says_what_it_read(self):
        out = io.StringIO()
        with mock.patch.object(_http, "_transport", return_value=(200, b'{"tag_name": "7.2.0"}')), mock.patch.object(W, "Explorer", World), contextlib.redirect_stdout(out):
            self.assertEqual(W.main(["--out", str(self.path)]), 0)
        self.assertIn("Watchers: 27 registered on 9 of 9 chains, a.source, blocks 100 to 100", out.getvalue())
        self.assertIn("  doge: 3 registered, 3 must agree, 6 reports allowed, RSN collateral 90,000.000", out.getvalue())

    def test_a_file_that_does_not_add_up_is_refused(self):
        good = document(World(3).read())
        W.check(copy.deepcopy(good))
        c = lambda d: d["chains"]["doge"]

        def swap(d):
            c(d)["list"][0], c(d)["list"][1] = c(d)["list"][1], c(d)["list"][0]
        changes = (lambda d: c(d).update(watchers=4), lambda d: c(d).update(watchers=True), lambda d: c(d).update(permits=1), lambda d: c(d).update(must_agree=9), lambda d: c(d).update(rsn_collateral=1),
                   lambda d: c(d).update(erg_collateral=1), lambda d: c(d).update(reports_allowed=1),
                   lambda d: c(d).update(rsn_for_permits=0), lambda d: c(d)["list"].pop(), swap, lambda d: c(d)["list"][0].__setitem__(4, -1), lambda d: c(d)["list"][0].__setitem__(0, "<b>x</b>"),
                   lambda d: c(d)["list"][0].__setitem__(2, 7), lambda d: c(d).update(read_error="x"), lambda d: d.update(exit=3), lambda d: d.update(schema=2), lambda d: d.update(blocks=None),
                   lambda d: d["chains"].pop("doge"), lambda d: d.pop("release"), lambda d: d.update(read_to="now"), lambda d: d.update(chains=[]))
        for n, change in enumerate(changes):
            doc = copy.deepcopy(good)
            change(doc)
            with self.subTest(n), self.assertRaises(ValueError):
                W.check(doc)


def custody_of():
    from tests.test_status import custody
    return custody()


AT = 1798137600
