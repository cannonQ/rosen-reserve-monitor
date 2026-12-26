"""Offline tests of checks/events.py. No network.   python3 -m unittest tests.test_events"""
import json
import pathlib
import tempfile
import unittest
import urllib.parse

from checks import events
from readers import BadReply
from tests.test_flows import HALTED, INVALID, SEIZED
from tests.test_readers_offline import Stubbed


def row(i, status="COMPLETED", **kw):
    return {"id": i, "status": status, "extra": {"kept": True}} | kw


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
        o = int(q["offset"][0])
        return {"total": str(self.total()), "items": self.rows[o:o + 100]}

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
                            (good[:9] + [row(10, "")], 10), (good[:9] + [row(10, {"x": 1})], 10), (good[:2][::-1], 2)):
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

    def test_recheck_refuses_a_list_that_shifted(self):
        old = events.load_events()
        self.rows = self.rows[:210] + [row(999)] + self.rows[211:]
        with self.assertRaises(BadReply):
            events.recheck(old)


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
