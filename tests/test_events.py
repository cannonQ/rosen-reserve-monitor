"""Offline tests of checks/events.py. No network.   python3 -m unittest tests.test_events"""
import gzip
import json
import pathlib
import tempfile
import unittest
import urllib.parse

from checks import events
from readers import BadReply, SourceError
from tests.test_flows import HALTED, INVALID, SEIZED
from tests.test_readers_offline import FIX, Stubbed


def row(i, status="COMPLETED", **kw):
    return {"id": i, "status": status, "timestamp": 1_700_000_000 + 60 * i, "extra": {"kept": True}} | kw


class Events(Stubbed):
    def setUp(self):
        super().setUp()
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        for name, value in (("CACHE", pathlib.Path(t.name) / "e/all.json"), ("now", lambda: self.time)):
            self.addCleanup(setattr, events, name, getattr(events, name))
            setattr(events, name, value)
        self.time = 1_800_000_000
        self.rows = [row(i) for i in range(1, 251)]
        self.total = lambda: len(self.rows)
        self.route("/events?", self.api)

    def api(self, url, body):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        self.assertEqual(q["limit"], ["100"])
        o, rows = int(q["offset"][0]), self.rows
        if "sorts" in q:
            self.assertEqual(q["sorts"], ["timestamp-ASC"])
            rows = sorted(rows, key=lambda e: e["timestamp"])
        return {"total": str(self.total()), "items": rows[o:o + 100]}

    def reads(self, *lists):
        """The API gives the first list in the first full read, the next one in the next, and stays with the last."""
        lists, starts = list(lists), []

        def api(url, body):
            if "offset=0&" in url and "sorts" not in url:
                starts.append(url)
                self.rows = lists.pop(0) if len(lists) > 1 else lists[0]
            return self.api(url, body)
        self.routes[:] = [("/events?", api)]
        return starts

    def test_all_pages_exact_rows_and_file_format(self):
        self.rows[3]["status"] = {"reason": "rejected", "status": "Invalid"}
        self.assertEqual(events.load_events(), self.rows)
        d = json.loads(events.CACHE.read_text())
        self.assertEqual(list(d), ["source", "read_from", "read_to", "total", "items"])
        self.assertEqual((d["total"], d["read_to"], d["items"]), ("250", "2027-01-15T08:00:00Z", self.rows))
        self.assertEqual(events.read_window()["read_from"], "2027-01-15T08:00:00Z")

    def test_cache_age_and_refresh(self):
        events.load_events()
        n = len(self.calls)
        self.time += 900
        events.load_events()
        self.assertEqual(len(self.calls), n)
        self.time += 1
        events.load_events()
        self.assertEqual(len(self.calls), 2 * n)
        events.load_events(refresh=True)
        self.assertEqual(len(self.calls), 3 * n)

    def test_bad_lists_raise_and_leave_the_cache_alone(self):
        events.load_events()
        before = events.CACHE.read_bytes()
        good = self.rows
        for rows, total in ((good[:200] + [row(5)], 201), (good, 251), ([], 0), (good[:9] + [row(10, None)], 10),
                            (good[:9] + [row(10, "")], 10), (good[:9] + [row(10, {"x": 1})], 10)):
            self.rows, self.total = rows, lambda t=total: t
            with self.assertRaises(BadReply):
                events.load_events(refresh=True)
            self.assertEqual(events.CACHE.read_bytes(), before)

    def test_recheck_reads_only_the_pages_that_can_change(self):
        self.rows[120] = row(121, "processing")
        old = events.load_events()
        self.calls.clear()
        self.rows = list(self.rows)
        self.rows[120] = row(121, paymentTxId="p")
        self.rows.append(row(251, "processing"))
        new, _ = events.recheck(old)
        self.assertEqual(new, self.rows)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(old[120]["status"], "processing")

    def test_only_completed_is_finished(self):
        self.assertTrue(events.finished(row(1)))
        for status in ("processing", "fraud", "timeout", {"reason": "rejected", "status": "Invalid"}):
            self.assertFalse(events.finished(row(1, status)))

    def test_a_list_in_any_order_is_returned_ascending(self):
        ascending = self.rows
        self.rows = ascending[7:120] + ascending[:7] + ascending[:119:-1]
        self.assertEqual(events.load_events(), ascending)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(json.loads(events.CACHE.read_text())["items"], ascending)
        self.assertEqual(events.load_events(), ascending)       # from the cache
        self.assertEqual(len(self.calls), 3)

    def test_the_list_of_2026_12_28(self):
        """Two real reads, 43 minutes apart, cut down. Four old events with a status of their own and the events in flight changed their places."""
        first, second = json.loads(gzip.decompress((FIX / "events-order-2026-12-28.json.gz").read_bytes())).values()
        ids = lambda rows: [e["id"] for e in rows]
        for rows in (first, second):
            self.assertNotEqual(ids(rows), sorted(ids(rows)))
        self.rows = first
        old = events.load_events()
        self.assertEqual(old, sorted(first, key=lambda e: e["id"]))
        self.rows = second
        self.calls.clear()
        new, _ = events.recheck(old)
        self.assertEqual(new, sorted(second, key=lambda e: e["id"]))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(set(ids(new)) - set(ids(old)), {6205})
        self.assertEqual(events.load_events(refresh=True), new)

    def test_a_list_that_moved_while_it_was_read_is_read_again(self):
        good = self.rows
        for moved in (good[:200] + [good[4]] + good[201:], good[:200] + good[201:]):     # an event twice and one missing; one missing
            with self.subTest(len(moved)):
                self.total = lambda: 250
                starts = self.reads(moved, good)
                self.calls.clear()
                self.assertEqual(events.load_events(refresh=True), good)
                self.assertEqual(len(starts), 2)

    def test_a_list_that_is_never_whole_is_given_up_after_three_reads(self):
        good = self.rows
        for rows, total, says in ((good, 251, "250 events read, total says 251"), (good, 249, "250 events read, total says 249"),
                                  (good[:200] + good[:50], 250, "50 duplicate event ids")):
            with self.subTest(says):
                self.total = lambda t=total: t
                starts = self.reads(rows)
                with self.assertRaisesRegex(BadReply, f"read 3 times and was never whole, the last time: {says}"):
                    events.load_events(refresh=True)
                self.assertEqual((len(starts), events.CACHE.exists()), (3, False))

    def test_recheck_of_a_list_in_another_order(self):
        self.rows[120] = row(121, "processing")
        old = events.load_events()
        now = [row(121, paymentTxId="p") if e["id"] == 121 else e for e in self.rows] + [row(251, "processing")]
        self.rows = now[200:] + now[120:121] + now[:120] + now[121:200]
        self.calls.clear()
        new, _ = events.recheck(old)
        self.assertEqual(new, now)
        self.assertEqual(len(self.calls), 2)

    def asked(self):
        """The requests made, as (offset, by time or not)."""
        return [(int(url.split("offset=")[1].split("&")[0]), "sorts=" in url) for url, *_ in self.calls]

    def test_recheck_reads_the_whole_list_when_a_page_does_not_fit(self):
        self.rows[120] = row(121, "processing")
        old = events.load_events()
        late = row(251, timestamp=self.rows[10]["timestamp"] + 1)       # a new event with an old time moves all that follow
        new = [row(121) if e["id"] == 121 else e for e in self.rows] + [late]
        for answer in (None, (400, {"detail": "The filter 'sorts' is not valid"}), {"total": "251", "items": new[:100]}):
            for plain, full_reads in ((new, 0), (new[::-1], 1)):        # the plain list by id, and in an order that does not fit either
                with self.subTest(f"{str(answer)[:60]}, {full_reads}"):    # the order by time is refused, or is not what is given
                    self.rows = plain
                    starts = self.reads(plain)
                    if answer:
                        self.routes.insert(0, ("sorts=", answer))
                    self.assertEqual((events.recheck(old)[0], len(starts)), (new, full_reads))

    def test_recheck_of_a_list_that_fits_neither_way_makes_one_full_read(self):
        self.rows[120] = row(121, "processing")
        old = events.load_events()
        new = self.rows + [row(251, timestamp=self.rows[10]["timestamp"] + 1)]
        self.rows = new[::-1]
        self.calls.clear()
        self.assertEqual(events.recheck(old)[0], new)
        self.assertEqual(self.asked(), [(100, True), (100, False), (0, False), (100, False), (200, False)])

    def test_recheck_works_with_only_the_pages_by_id(self):
        """A run saved before the list was asked for by time holds the replies to offset=N&limit=100, for the pages that were read then."""
        self.rows[120] = row(121, "processing")
        old = events.load_events()
        now = [row(121, paymentTxId="p") if e["id"] == 121 else e for e in self.rows] + [row(251, "processing")]
        saved = {events.SOURCE.replace("=N", f"={o}"): {"total": "251", "items": now[o:o + 100]} for o in (100, 200)}
        self.routes[:] = [("/events?", lambda url, body: saved.get(url) or SourceError(f"not in the saved run: {url}"))]
        self.calls.clear()
        self.assertEqual(events.recheck(old)[0], now)
        self.assertEqual({url for url, *_ in self.calls if "sorts=" not in url}, set(saved))
        self.assertNotIn((0, False), self.asked())      # no full read

    def test_recheck_fits_every_page_to_the_known_events(self):
        """A page with another event in place of a known one is not taken over, also where the ids are distinct and the count is right."""
        self.rows[120] = row(121, "processing")
        old = events.load_events()
        for k in (130, 210):
            with self.subTest(k):
                self.rows = old[:k] + [row(999, timestamp=old[k]["timestamp"])] + old[k + 1:]     # by time and by id, until the full read
                starts = self.reads(old)
                self.assertEqual((events.recheck(old)[0], len(starts)), (old, 1))

    def test_recheck_never_returns_a_repeated_event_or_a_wrong_count(self):
        old = events.load_events()
        for wrong in (old + [old[4]], old):
            with self.subTest(len(wrong)):
                self.rows = wrong       # by time and by id, until the full read
                starts = self.reads(old)
                self.total = lambda: 250 if starts else 251
                self.routes.insert(0, ("sorts=", lambda url, body: {"total": "251", "items": wrong[int(url.split("offset=")[1].split("&")[0]):][:100]}))
                self.assertEqual((events.recheck(old)[0], len(starts)), (old, 1))

    def test_recheck_of_rows_without_a_time_does_not_ask_by_time(self):
        for how in ("no timestamp", "timestamp None"):
            rows = [row(i) for i in range(1, 251)]
            if how == "no timestamp":
                del rows[4]["timestamp"]
            else:
                rows[4]["timestamp"] = None
            self.reads(rows)
            old = events.load_events(refresh=True)
            for plain, full_reads in ((rows, 0), (rows[::-1], 1)):
                with self.subTest(f"{how}, {full_reads}"):
                    self.rows = plain
                    starts = self.reads(plain)
                    self.calls.clear()
                    self.assertEqual((events.recheck(old)[0], len(starts)), (old, full_reads))
                    self.assertFalse(any(by_time for _, by_time in self.asked()))

    def test_recheck_reads_every_page_after_the_last_known_event(self):
        old = events.load_events()
        self.rows = old + [row(i, "processing") for i in range(251, 481)]
        self.calls.clear()
        self.assertEqual(events.recheck(old)[0], self.rows)
        self.assertEqual(self.asked(), [(200, True), (300, True), (400, True)])

    def test_recheck_gives_the_rows_ascending_by_id_when_the_times_are_not(self):
        for a in (10, 220):     # in a page that is not read again, and in one that is
            self.rows[a]["timestamp"], self.rows[a + 1]["timestamp"] = self.rows[a + 1]["timestamp"], self.rows[a]["timestamp"]
        old = events.load_events()
        self.calls.clear()
        self.assertEqual([e["id"] for e in events.recheck(old)[0]], list(range(1, 251)))
        self.assertEqual(self.asked(), [(200, True)])

    def test_the_window_starts_before_the_first_request(self):
        def slow(url, body):
            self.time += 1
            return self.api(url, body)
        self.routes[:] = [("/events?", slow)]
        start = self.time
        old = events.load_events()
        window = events.read_window()
        self.assertEqual((window["read_from"], window["read_to"]), (events.stamp(start), events.stamp(start + 3)))
        self.assertEqual(events.recheck(old)[1], {"read_from": events.stamp(start + 3), "read_to": events.stamp(start + 4)})

    def test_a_list_that_grows_while_it_is_read(self):
        whole, self.rows = self.rows[:201], self.rows[:200]

        def growing(url, body):
            reply = self.api(url, body)
            self.rows = whole       # the last event arrives after the first reply
            return reply
        self.routes[:] = [("/events?", growing)]
        self.assertEqual(events.load_events(), whole)
        self.assertEqual(self.asked(), [(0, False), (100, False), (200, False)])

    def test_recheck_refuses_a_list_without_a_known_event(self):
        old = events.load_events()
        for rows in (self.rows[:210] + [row(999)] + self.rows[211:], self.rows[:210] + self.rows[211:]):
            self.rows = rows
            with self.assertRaisesRegex(BadReply, "event 211 is no longer in the event list"):
                events.recheck(old)

    def test_the_cache_stays_strict(self):
        events.load_events()
        d = json.loads(events.CACHE.read_text())
        self.calls.clear()
        for items, says in ((d["items"][::-1], "not ascending"), (d["items"][:-1], "249 events read, total says 250"),
                            (d["items"][:-1] + d["items"][-2:-1], "1 duplicate event ids")):
            events.CACHE.write_text(json.dumps(d | {"items": items}))
            with self.subTest(says), self.assertRaisesRegex(BadReply, says):
                events.load_events()
        self.assertEqual(self.calls, [])


class OwnStatus(unittest.TestCase):
    def test_the_words_of_the_api_are_whole_and_marked(self):
        long = {"status": "Invalid", "severity": "error", "reason": "A bug.<br/>\n" + "very long " * 400 + "no funds were compromised or transferred."}
        text = events.status_in_full(row(1, long))
        self.assertTrue(text.startswith('the Rosen API gives it the status Invalid, in its words: "A bug.<br/> very long '))
        self.assertTrue(text.endswith('no funds were compromised or transferred."'))
        self.assertEqual(events.status_text(row(1, SEIZED)), "the Rosen API gives it the status Seized")
        self.assertIn(f'"{SEIZED["reason"]}"', events.status_in_full(row(1, SEIZED)))

    def test_parts_that_are_missing_or_unsafe(self):
        self.assertIsNone(events.own_status(row(1)))
        self.assertEqual(events.own_status(row(1, {"reason": "no"})), (None, "no"))
        self.assertEqual(events.status_in_full(row(1, {"reason": "no"})), 'the Rosen API gives it a status without a name, in its words: "no"')
        self.assertEqual(events.status_in_full(row(1, {"status": "Seized", "reason": None})), "the Rosen API gives it the status Seized, without a reason")
        self.assertEqual(events.own_status(row(1, {"status": "a\x1b[31m\u202eb", "reason": "x\ny"})), ("a?[31m?b", "x y"))


class Words(unittest.TestCase):
    """The status words that are plain strings, as the API's own filter accepted them on 2026-12-28, and "processing" from before."""
    FLYING = {"processing", "CREATED", "TRIGGERED", "PAYMENT_PENDING", "PAYMENT_SIGNING", "PAYMENT_SIGNED", "PAYMENT_SENT", "REWARD_PENDING", "REWARD_SIGNING",
              "REWARD_SIGNED", "REWARD_SENT"}
    STOPPED = {"REJECTED", "TIMEOUT", "REACHED_LIMIT", "FRAUD", "UNKNOWN"}

    def test_the_three_sets(self):
        self.assertEqual((set(events.IN_FLIGHT), events.FINISHED, set(events.STOPPED)), (self.FLYING, "COMPLETED", self.STOPPED))
        self.assertEqual((len(events.IN_FLIGHT), len(events.STOPPED)), (11, 5))

    def test_each_word_is_in_one_set(self):
        what = lambda s: (events.finished(row(1, s)), events.in_flight(row(1, s)), events.own_status(row(1, s)))
        self.assertEqual(what("COMPLETED"), (True, False, None))
        for word in self.FLYING:
            self.assertEqual(what(word), (False, True, None), word)
        for word in self.STOPPED:
            self.assertEqual(what(word), (False, False, (word, None)), word)
            self.assertEqual(events.status_in_full(row(1, word)), f"the Rosen API gives it the status {word}, without a reason")
        self.assertEqual(what("odd"), (False, False, None))
        self.assertEqual(what({"status": "CREATED", "reason": "x"}), (False, False, ("CREATED", "x")))


class Statuses(unittest.TestCase):
    """The memory of statuses between two runs."""
    WINDOW = {"read_from": "2026-12-25T18:23:55Z", "read_to": "2026-12-25T18:24:56Z", "total": "9"}

    def list(self, **change):
        rows = {i: "COMPLETED" for i in (1, 2, 3, 5, 6, 9)} | {7: "processing", 8: INVALID} | {int(k[1:]): v for k, v in change.items()}
        return [row(i, s, eventId=f"{i:064x}", fromChain="ethereum", toChain="firo") for i, s in sorted(rows.items()) if s is not None]

    def changes(self, **change):
        memory = json.loads(json.dumps(events.memory_of(self.list(), self.WINDOW, [])))
        return [(c["event"], c["was"], c["now"], c["own"]) for c in events.compare(memory, self.list(**change), self.WINDOW, 1_800_000_000)]

    def test_shape_and_size(self):
        m = events.memory_of(self.list(), self.WINDOW, [])
        self.assertEqual((m["completed"], m["other"], m["own"], m["changes"]), ([[1, 3], [5, 6], [9, 9]], {"processing": [7]}, {"Invalid": [8]}, []))
        many = events.memory_of([row(i) for i in range(1, 6001)], self.WINDOW, [])
        self.assertLess(len(json.dumps(many)), 1000)

    def test_what_counts_as_a_change(self):
        self.assertEqual(self.changes(), [])
        self.assertEqual(self.changes(e7="COMPLETED", e10="processing", e11=SEIZED), [])       # the usual way, and events that are new
        self.assertEqual(self.changes(e6=SEIZED), [(6, "COMPLETED", "Seized", True)])
        self.assertEqual(self.changes(e1="processing", e7=HALTED, e8="COMPLETED"),
                         [(1, "COMPLETED", "processing", False), (7, "processing", "Halted", True), (8, "Invalid", "COMPLETED", False)])
        self.assertEqual(self.changes(e8=SEIZED, e9=None), [(8, "Invalid", "Seized", True), (9, "COMPLETED", None, False)])

    def test_the_words_of_the_api_since_2026_12_28(self):
        for word in events.IN_FLIGHT:
            self.assertEqual(self.changes(e7=word), [])       # on its way before and now
        for word in events.STOPPED:
            self.assertEqual(self.changes(e6=word, e7=word), [(6, "COMPLETED", word, True), (7, "processing", word, True)])
        self.assertEqual(events.memory_of(self.list(e7="FRAUD"), self.WINDOW, [])["own"], {"FRAUD": [7], "Invalid": [8]})

    def test_a_stopped_word_that_an_older_memory_holds_under_other_is_no_change(self):
        for word in events.STOPPED:
            memory = events.memory_of(self.list(), self.WINDOW, [])
            memory["other"] = {word: [7]}
            self.assertEqual(events.compare(memory, self.list(e7=word), self.WINDOW, 1_800_000_000), [], word)

    def test_the_same_word_with_and_without_a_reason(self):
        own = lambda word: {"status": word, "reason": "x"}
        self.assertEqual(self.changes(e6=own("COMPLETED"), e7=own("processing")),
                         [(6, "COMPLETED", "COMPLETED (with a reason)", True), (7, "processing", "processing (with a reason)", True)])
        self.assertEqual(self.changes(e8="Invalid"), [(8, "Invalid (with a reason)", "Invalid", False)])

    def test_read_back(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "m.json"
            self.assertIsNone(events.load_memory(path))
            m = events.memory_of(self.list(), self.WINDOW, [])
            m["changes"] = events.compare(m, self.list(e6=SEIZED, e9=None), self.WINDOW, 1_800_000_000)
            path.write_text(json.dumps(m))
            self.assertEqual(events.load_memory(path), m)
            for bad in ("", "{", "[]", "{}", *(json.dumps(m | x) for x in ({"completed": [[3, 1]]}, {"completed": [[1, 10 ** 12]]}, {"completed": [[1, 5], [5, 6]]}, {"own": {"x": ["1"]}},
                                                                             {"other": []}, {"read_from": "x"}, {"changes": [{}]}))):
                path.write_text(bad)
                with self.subTest(bad[:60]), self.assertRaises(ValueError):
                    events.load_memory(path)

    def test_only_the_newest_changes_are_kept(self):
        self.assertEqual(events.memory_of([], self.WINDOW, list(range(900)))["changes"], list(range(400, 900)))


if __name__ == "__main__":
    unittest.main()
