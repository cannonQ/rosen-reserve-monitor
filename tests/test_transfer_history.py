"""Offline tests of checks/transfer_history.py: its rules on blocks that checks/late.py made, the file, and its place in a run. No network.   python3 -m unittest tests.test_transfer_history"""
import copy
import itertools
import json
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import late, reserves as R, run, status, transfer_history as T  # noqa: E402
from tests import test_late as L, test_run  # noqa: E402

A, B, C, D = (f"2031-01-05T{hour}:00:00Z" for hour in ("14", "15", "16", "17"))
NOT_PUBLIC = r"\w+(Error|Exception)\b|Traceback|Errno|/home|/tmp|\.cache|secret"
block = lambda *args, **more: L.Blocks().make(*args, **more)        # by late.block, and checked against the contract
event = lambda n, hours=5.0, **more: L.event(90000 + n, hours, **more)
docs = lambda lines: [json.loads(x) for x in lines]
bare = lambda row: {k: v for k, v in row.items() if k not in ("hot_wallet", "reports")}


class Rules(unittest.TestCase):
    def go(self, lines, b, at=A):
        """One reading. What it was given stays as it is, and the same reading once more changes nothing."""
        before, given = list(lines), copy.deepcopy(b)
        new, said = T.update(lines, b, at)
        self.assertEqual((lines, b), (before, given))
        again, more = T.update(new, b, at)
        self.assertEqual((again, more["new"], more["updated"]), (new, 0, 0))
        return new, said

    def test_a_line_has_the_row_and_the_lines_have_the_order_of_the_events(self):
        b = block([event(3), event(1, 1), event(2, 9), event(4, 8)], [L.match(event(2, 9), 1)])
        lines, said = self.go([], b)
        self.assertEqual((said["kept"], said["new"], said["updated"], [x["event"] for x in docs(lines)]), (4, 4, 0, [90001, 90002, 90003, 90004]))
        for doc in docs(lines):
            row = next(r for r in b["transfers"] if r["event"] == doc["event"])
            self.assertEqual({k: doc[k] for k in T.ROW}, bare(row))
            self.assertEqual((set(doc) - set(T.ROW), doc["first_seen"], doc["last_seen"], T.faults(doc)), (set(T.OWN), A, A, []))
        self.assertEqual(lines, [json.dumps(x, separators=(",", ":")) for x in docs(lines)])
        lines, said = self.go(lines, block([event(0, 1), event(3)]), B)
        self.assertEqual([(x["event"], x["first_seen"], x["last_seen"]) for x in docs(lines)], [(90000, B, B), (90001, A, A), (90002, A, A), (90003, A, B), (90004, A, A)])

    def test_the_row_is_that_of_the_contract(self):
        """A new field of the list needs a decision here: a line from before it does not have it, and must stay usable."""
        self.assertEqual(set(T.ROW), set(status.TRANSFER) - {"hot_wallet"})
        self.assertFalse(set(T.ROW) & status.ADDED_TRANSFER)        # how many watchers had reported it is of the moment of a reading
        self.assertFalse(set(T.ROW) & set(T.OWN))

    def test_a_list_that_was_not_read_changes_nothing(self):
        lines, _ = self.go([], block([event(1)]))
        new, said = self.go(["{ damaged", *lines], late.not_read("x"), B)
        self.assertEqual((new, said["kept"], said["new"], said["updated"]), (["{ damaged", *lines], 1, 0, 0))
        half = block([event(1, 9), event(2)]) | {"read_error": "x"}     # the reason counts, whatever else is there
        self.assertEqual(self.go(lines, half, B)[0], lines)

    def test_a_paid_transfer_is_final(self):
        """The state and the payout are. A reading that shows the same changes nothing either, not even the time of the last reading."""
        e = event(1, 9)
        paid, _ = self.go([], block([e], [L.match(e, 1)]))
        for b, against in ((block([e]), True), (block([e], unread=["ergo"]), False), (block([e], [L.match(e, 1, txid=L.h(77))]), True), (block([e], [L.match(e, 1)]), False), (block([]), False)):
            new, said = self.go(paid, b, B)
            self.assertEqual((new, said["against"], said["updated"], said["new"]), (paid, [90001] if against else [], 0, 0))

    def test_a_better_figure_of_a_paid_transfer_replaces_the_old_one(self):
        """The time in Rosen's list is 50 minutes off, once on each side. The wait was 3.2 hours."""
        for off, before in ((-50, ("4.0", True)), (50, ("2.3", False))):
            with self.subTest(off):
                e = event(1, 9)
                on_chain, paid = e["timestamp"] - 60, L.match(e, 3.2)
                listed = e | {"timestamp": on_chain + off * 60}
                file = L.step_file([listed])
                file["deposits"][late.key_of(listed)] = {"time": on_chain, "source": "x.test"}
                poor, good = block([listed], [paid], lost=[90001]), late.block(file, L.payout_file([paid]), None, L.CUSTODY)
                self.assertEqual(status.transfer_faults(good), [])
                lines, _ = self.go([], poor)
                doc, = docs(lines)
                self.assertEqual((doc["hours"], doc["was_slow"], doc["deposit"]["from_chain"]), (*before, False))
                lines, said = self.go(lines, good, B)
                doc, = docs(lines)
                self.assertEqual((said["updated"], said["against"]), (1, []))
                self.assertEqual((doc["hours"], doc["was_slow"], doc["slow"], doc["deposit"]["from_chain"], doc["note"], doc["first_seen"], doc["last_seen"]), ("3.2", True, None, True, None, A, B))
                self.assertEqual({k: doc[k] for k in T.ROW}, bare(good["transfers"][0]))
                new, said = self.go(lines, poor, C)     # the time of the chain is not given up again
                self.assertEqual((new, said["updated"], said["against"]), (lines, 0, []))

    def test_a_wrong_was_slow_of_a_paid_transfer_is_undone(self):
        e = event(1, 9)
        lines, _ = self.go([], block([e], [L.match(e, 4)]))
        self.assertEqual((docs(lines)[0]["was_slow"], docs(lines)[0]["slow"]), (True, None))
        lines, said = self.go(lines, block([e], [L.match(e, 2)]), B)        # the same payout, in another block now
        self.assertEqual((docs(lines)[0]["was_slow"], docs(lines)[0]["hours"], said["updated"], said["against"]), (False, "2.0", 1, []))
        lines, _ = self.go([], block([event(1, 5)]))        # a reading had this one slow
        for hours, at in ((4, B), (2, C)):
            lines, _ = self.go(lines, block([event(1, 5)], [L.match(event(1, 5), hours)]), at)
            self.assertEqual((docs(lines)[0]["was_slow"], docs(lines)[0]["hours"], docs(lines)[0]["slow"]["first"]["at"]), (True, f"{hours}.0", A))

    def test_a_known_figure_of_a_paid_transfer_is_not_lost(self):
        e = event(1, 9, triggerTxId=L.h(8))
        whole = block([e], [L.match(e, 1)])
        for k in ("amount", "due", "trigger"):
            with self.subTest(k):
                lacks = copy.deepcopy(whole)
                lacks["transfers"][0][k] = None
                lines, _ = self.go([], lacks)
                lines, said = self.go(lines, whole, B)
                self.assertEqual((docs(lines)[0][k], said["updated"], said["against"]), (whole["transfers"][0][k], 1, []))
                self.assertIsNotNone(docs(lines)[0][k])
                lacks["transfers"][0]["note"] = "other words"
                new, said = self.go(lines, lacks, C)
                self.assertEqual((new, said["updated"], said["against"]), (lines, 0, []))

    def test_the_time_of_the_trigger_of_a_paid_transfer_is_not_lost(self):
        """An hour in which our own table of Ergo gave nothing names the trigger from the list, without its time."""
        e = event(1, 9, triggerTxId=L.h(8))
        bare_one = block([e], [L.match(e, 1)])
        self.assertIsNone(bare_one["transfers"][0]["trigger"]["time"])
        timed = copy.deepcopy(bare_one)
        timed["transfers"][0]["trigger"]["time"] = "2031-01-05T06:40:00Z"
        lines, _ = self.go([], bare_one)
        lines, said = self.go(lines, timed, B)       # the time comes
        self.assertEqual((docs(lines)[0]["trigger"]["time"], said["updated"]), ("2031-01-05T06:40:00Z", 1))
        new, said = self.go(lines, bare_one, C)      # and stays
        self.assertEqual((new, said["updated"], said["against"]), (lines, 0, []))

    def test_more_fields_of_a_line_stay_when_it_is_brought_up_to_date(self):
        e, more = event(1, 9), {"later": {"x": [1, None]}, "word": "caf\u00e9"}
        for first, then in ((block([event(1)]), block([event(1, 6)])), (block([event(1)]), block([event(1)], [L.match(event(1), 4)])), (block([e], [L.match(e, 1)]), block([e], [L.match(e, 2)]))):
            lines, _ = self.go([], first)
            lines, said = self.go([json.dumps(docs(lines)[0] | more, ensure_ascii=False)], then, B)
            self.assertEqual((said["updated"], {k: docs(lines)[0].get(k) for k in more}), (1, more))

    def test_a_reading_that_could_not_tell_takes_no_known_state_away(self):
        e = event(1)
        unread = block([e], unread=["ergo"])
        self.assertEqual(unread["transfers"][0]["state"], "not_read")
        for known in (block([event(1, 1)]), block([e]), block([event(1, state="REJECTED")])):
            lines, _ = self.go([], known)
            new, said = self.go(lines, unread, B)
            self.assertEqual((new, said["updated"]), (lines, 0), known["transfers"][0]["state"])
        lines, said = self.go([], unread)
        self.assertEqual((said["new"], docs(lines)[0]["state"]), (1, "not_read"))
        lines, said = self.go(lines, block([e]), B)
        self.assertEqual((said["updated"], docs(lines)[0]["state"], docs(lines)[0]["first_seen"]), (1, "slow", A))

    def test_an_open_one_is_brought_up_to_date(self):
        lines, _ = self.go([], block([event(1, state="REJECTED")]))
        lines, said = self.go(lines, block([event(1, 5)]), B)
        self.assertEqual((docs(lines)[0]["state"], said["updated"]), ("slow", 1))
        lines, said = self.go(lines, block([event(1, 5)], [L.match(event(1, 5), 4)]), C)
        doc, = docs(lines)
        self.assertEqual((doc["state"], doc["payout"]["tx"], doc["first_seen"], doc["last_seen"], said["updated"]), ("processed", L.h(95001), A, C, 1))

    def test_one_that_is_no_longer_in_the_list_keeps_its_line(self):
        lines, _ = self.go([], block([event(1), event(2)]))
        new, said = self.go(lines, block([event(2)]), B)
        self.assertEqual((new[0], docs(new)[1]["last_seen"], said["kept"], said["updated"]), (lines[0], B, 2, 1))

    def test_a_line_that_cannot_be_used_stays_byte_for_byte(self):
        lines, _ = self.go([], block([event(1), event(5)]))
        lacks = json.dumps({k: v for k, v in json.loads(lines[1]).items() if k != "due"})
        strange = ["{", "", " \t", "a\u2028b\x85c\r", '"text"', "[" * 100_000, "null", lacks, lines[0] + " "]      # the last one is a second line of a transfer
        given = [strange[0], lines[0], *strange[1:], lines[1]]
        new, said = self.go(given, block([event(1), event(5), event(3), event(7)]), B)
        self.assertEqual((said["unusable"], said["kept"], said["new"], said["updated"]), (len(strange), 4, 2, 2))
        self.assertEqual(new[0], strange[0])
        self.assertEqual(new[2:2 + len(strange) - 1], strange[1:])
        self.assertEqual([x["event"] for x in docs([new[1], *new[1 + len(strange):]])], [90001, 90003, 90005, 90007])
        self.assertEqual(T.split(T.joined(new)), new)

    def test_a_line_with_bytes_that_are_not_utf_8_stays_byte_for_byte(self):
        lines, _ = self.go([], block([event(1), event(5)]))
        broken = json.dumps(docs(lines)[0] | {"note": "x-x"}).encode().replace(b"x-x", b"\xff \xed\xa0\x80")       # else it is a good line
        raw = b"\xfe\n" + broken + b"\n" + T.joined(lines[1:])
        self.assertEqual(T.joined(T.split(raw)), raw)
        new, said = self.go(T.split(raw), block([event(3)]), B)
        self.assertEqual((said["unusable"], said["kept"], said["new"]), (2, 2, 1))
        self.assertEqual(T.joined(new), b"\xfe\n" + broken + b"\n" + T.joined([new[2], lines[1]]))

    def test_what_is_kept_of_a_slow_one(self):
        poor, rich = L.with_hot("ergo", 10 ** 12, cardano_ADA=5), L.with_hot("ergo", 10 ** 12, cardano_ADA=10 ** 12)
        fee, e, lines, seen = L.fee_row("ergo", 5), event(1, 5), [], []
        for at, b in ((A, block([event(1, 1)], [fee])), (B, block([e], [fee], wallets=poor)), (C, block([e], [fee], wallets=L.with_hot("ergo", 10 ** 12, cardano_ADA=6))), (D, block([e], [fee], wallets=rich))):
            lines, _ = self.go(lines, b, at)
            doc, = docs(lines)
            self.assertNotIn("hot_wallet", doc)
            seen.append((doc, b["transfers"][0]["hot_wallet"]))
        self.assertEqual((seen[0][0]["was_slow"], seen[0][0]["slow"]), (False, None))
        self.assertEqual(seen[1][0]["slow"], {"first": {"at": B, "hot_wallet": seen[1][1]}, "last": {"at": B, "hot_wallet": seen[1][1]}, "findings": [[B, "not enough"]]})
        self.assertEqual(seen[2][0]["slow"], {"first": {"at": B, "hot_wallet": seen[1][1]}, "last": {"at": C, "hot_wallet": seen[2][1]}, "findings": [[B, "not enough"]]})
        self.assertNotEqual(seen[1][1], seen[2][1])
        whole = {"first": {"at": B, "hot_wallet": seen[1][1]}, "last": {"at": D, "hot_wallet": seen[3][1]}, "findings": [[B, "not enough"], [D, "enough"]]}
        self.assertEqual((seen[3][0]["slow"], seen[3][0]["was_slow"]), (whole, True))
        lines, _ = self.go(lines, block([event(1, 1)]), "2031-01-05T18:00:00Z")       # its deposit has another time now
        self.assertEqual((docs(lines)[0]["state"], docs(lines)[0]["was_slow"], docs(lines)[0]["slow"]), ("active", True, whole))
        lines, _ = self.go(lines, block([e], [L.match(e, 1)]), "2031-01-05T19:00:00Z")
        self.assertEqual((docs(lines)[0]["state"], docs(lines)[0]["was_slow"], docs(lines)[0]["slow"]), ("processed", True, whole))

    def test_a_paid_one_that_no_reading_had_slow(self):
        e = event(1, 9)
        for hours, slow in ((3, False), (3.001, True), (1, False)):
            doc, = docs(self.go([], block([e], [L.match(e, hours)]))[0])
            self.assertEqual((doc["was_slow"], doc["slow"]), (slow, None), hours)

    def test_two_numbers_with_one_id_are_two_lines(self):
        same = L.h(5)
        b = block([event(1, eventId=same), event(2, eventId=same)])
        lines, said = self.go([], b)
        self.assertEqual((said["new"], [(x["event"], x["event_id"]) for x in docs(lines)]), (2, [(90001, same), (90002, same)]))
        self.assertEqual(self.go(lines, b, B)[1]["updated"], 2)

    def test_a_row_whose_line_could_not_be_used_again_is_left_out(self):
        b = block([event(1), event(2)])
        b["transfers"][0]["note"] = ""
        lines, said = T.update([], b, A)
        self.assertEqual((said["refused"], said["new"], len(lines)), ([b["transfers"][0]["event"]], 1, 1))

    def test_the_shape_of_a_line(self):
        good, = docs(self.go([], block([event(1)]))[0])
        self.assertEqual((T.faults(good), T.faults(good | {"more": 1})), ([], []))
        for k in (*T.ROW, *T.OWN):
            self.assertTrue(T.faults({x: v for x, v in good.items() if x != k}), k)
            self.assertTrue(T.faults(good | {k: [1]}), k)
        for bad in ({"event": True}, {"event": "1"}, {"event_id": " "}, {"state": "late"}, {"seconds": -1}, {"first_seen": "2031-01-05"}, {"last_seen": None}, {"state": "processed"}, {"was_slow": False},
                    {"slow": None}, {"slow": good["slow"] | {"findings": []}}, {"slow": good["slow"] | {"findings": [[A]]}}, {"slow": good["slow"] | {"first": None}}, {"amount": {"raw": 1}}):
            self.assertTrue(T.faults(good | bad), bad)
        for x in (None, [], "x", 1):
            self.assertTrue(T.faults(x))


class Union(unittest.TestCase):
    """What tools/publish_live.py asks for. The tests there go through `stage`."""

    def test_only_what_is_missing_comes_back(self):
        first, _ = T.update([], block([event(1), event(2, 9)], [L.match(event(2, 9), 1)]), A)
        now, _ = T.update(first, block([event(1), event(3)]), B)
        raw = T.joined(["{", *now])
        self.assertEqual(T.union(T.joined(first), raw), (raw, 0, 0))
        self.assertEqual(T.union(raw, T.joined(now[1:])), (raw, 2, 0))
        self.assertEqual(T.union(raw, b""), (raw, 4, 0))
        self.assertEqual(T.union(T.joined(["{", "{"]), T.joined(["{", *now])), (T.joined(["{", "{", *now]), 1, 0))
        self.assertEqual(T.union(b"\xff\n" + raw, T.joined(now[1:])), (b"\xff\n" + raw, 3, 0))
        self.assertEqual(T.union(raw, b"\xff\n" + T.joined(now[1:])), (b"\xff\n" + raw, 2, 0))

    def test_a_line_that_was_begun_anew_does_not_take_the_place_of_the_old_one(self):
        first, _ = T.update([], block([event(1)]), A)
        anew, _ = T.update([], block([event(1), event(2)]), B)
        self.assertEqual(T.union(T.joined(first), T.joined(anew)), (T.joined([first[0], anew[1]]), 0, 1))

    def one(self, before, now):
        """The union of two files with one line each. It has the right shape, and once more after either of them it stays as it is."""
        before, now = T.joined(before), T.joined(now)
        raw, back, taken = T.union(before, now)
        for x in (before, now):
            self.assertEqual(T.union(x, raw), (raw, 0, 0))
        text, = T.split(raw)
        self.assertEqual((T.faults(json.loads(text)), back, taken), ([], 0, int(raw != now)))
        return text

    def test_a_paid_line_wins_and_takes_over_how_the_older_one_began(self):
        e = event(1, 9)
        paid, slow, active = block([e], [L.match(e, 1)]), block([e]), block([event(1, 1)])
        line = lambda b, at, old=(): T.update(old, b, at)[0]
        now = line(paid, C)
        for older in (slow, active):        # the run lost the file and began anew
            before = line(older, A)
            got, was = json.loads(self.one(before, now)), docs(before)[0]
            self.assertEqual(got, docs(now)[0] | {"first_seen": A, "was_slow": was["was_slow"], "slow": was["slow"]})
        self.assertEqual(self.one(line(paid, A), line(slow, A)), self.one(line(slow, A), line(paid, A)))
        self.assertEqual(json.loads(self.one(line(paid, A), line(slow, A)))["state"], "processed")
        self.assertEqual(self.one(line(paid, A), line(slow, B)), line(paid, A)[0])       # the paid one is the older one: byte for byte
        both = line(paid, D, line(slow, C, line(slow, B)))      # the newer one was slow in a reading too
        got, first = json.loads(self.one(line(slow, A), both)), docs(line(slow, A))[0]["slow"]["first"]
        self.assertEqual((got["slow"], got["first_seen"], got["last_seen"]), (docs(both)[0]["slow"] | {"first": first}, A, D))
        self.assertEqual(self.one(line(paid, A), now), line(paid, A)[0])     # both are paid: the older one, as with two that are not

    def test_a_paid_line_does_not_leave_its_place(self):
        """A second line of the same transfer comes after it, else that one would be used by the next run."""
        e = event(1, 9)
        before, (now, *_) = T.update([], block([e]), A)[0], T.update([], block([e], [L.match(e, 1)]), B)[0]
        raw, *_ = T.union(T.joined(before), T.joined([now, now + " "]))
        self.assertEqual([(x["first_seen"], x["state"]) for x in docs(T.split(raw))], [(A, "processed"), (B, "processed")])


class File(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = pathlib.Path(t.name) / "state/transfers.jsonl"
        self.path.parent.mkdir()

    def keep(self, b, at=A):
        said = T.keep(self.path, b, at)
        self.assertNotRegex("\n".join(said), NOT_PUBLIC)
        self.assertEqual([p.name for p in self.path.parent.glob("*.tmp")], [])
        return said

    def test_from_reading_to_reading(self):
        self.assertEqual(self.keep(block([event(1), event(2)])), ["Transfer history: 2 kept in state/transfers.jsonl, 2 new, 0 updated"])
        raw = self.path.read_bytes()
        self.assertEqual((raw.count(b"\n"), raw[-2:]), (2, b"}\n"))
        self.assertEqual(self.keep(block([event(1), event(2)])), ["Transfer history: 2 kept in state/transfers.jsonl, 0 new, 0 updated"])
        self.assertEqual(self.path.read_bytes(), raw)
        self.path.write_bytes(raw + "{ caf\u00e9".encode())
        self.assertEqual(self.keep(block([event(1), event(3)]), B), ["Transfer history: 3 kept in state/transfers.jsonl, 1 new, 1 updated", "  1 line of the file cannot be used and stays as it is"])
        self.assertIn("\n{ caf\u00e9\n".encode(), self.path.read_bytes())

    def test_a_list_that_was_not_read_writes_nothing(self):
        with mock.patch.object(T, "write", side_effect=AssertionError):
            self.assertEqual(self.keep(late.not_read("x")), ["Transfer history: 0 kept in state/transfers.jsonl, unchanged, because the list was not read"])
        self.assertFalse(self.path.exists())

    def test_what_a_reading_shows_otherwise_is_one_line(self):
        many = [event(n, 9) for n in range(1, 15)]
        self.keep(block(many, [L.match(e, 1) for e in many]))
        raw = self.path.read_bytes()
        said = self.keep(block(many), B)
        self.assertEqual((len(said), said[0]), (2, "Transfer history: 14 kept in state/transfers.jsonl, 0 new, 0 updated"))
        self.assertRegex(said[1], r"^  kept as paid, although this reading shows it otherwise: event 90\d\d\d(, 90\d\d\d){11} and 2 more$")
        self.assertEqual(self.path.read_bytes(), raw)

    def test_a_file_that_cannot_be_read_is_left_alone(self):
        words = ["Transfer history: state/transfers.jsonl cannot be read. It was left as it is, and nothing of this run was added"]
        self.path.write_bytes(b'{"a": "\xff"}\n')
        for e in (PermissionError(13, "secret"), MemoryError("secret")):
            with mock.patch.object(pathlib.Path, "read_bytes", side_effect=e):
                self.assertEqual(self.keep(block([event(1)])), words)
        self.assertEqual(self.path.read_bytes(), b'{"a": "\xff"}\n')
        self.path.unlink()
        self.path.mkdir()
        self.assertEqual((self.keep(block([event(1)])), self.path.is_dir()), (words, True))

    def test_one_bad_byte_does_not_stop_the_others(self):
        self.path.write_bytes(b'{"a": "\xff"}\n')
        self.assertEqual(self.keep(block([event(1)])), ["Transfer history: 1 kept in state/transfers.jsonl, 1 new, 0 updated", "  1 line of the file cannot be used and stays as it is"])
        first, second = self.path.read_bytes().splitlines()
        self.assertEqual((first, json.loads(second)["event"]), (b'{"a": "\xff"}', 90001))

    def test_whole_or_not_at_all(self):
        self.keep(block([event(1)]))
        raw = self.path.read_bytes()
        for name in ("fsync", "replace"):
            with mock.patch.object(T.os, name, side_effect=OSError(28, "secret")):
                self.assertEqual(self.keep(block([event(1), event(2)]), B), ["Transfer history: state/transfers.jsonl could not be written. Nothing of this run was added"])
            self.assertEqual(self.path.read_bytes(), raw)


class InARun(test_run.Live):
    """The whole run with small programs in place of the checks."""

    def setUp(self):
        super().setUp()
        self.events = [event(1, timestamp=self.at - 5 * L.H + 60), event(2, timestamp=self.at - 9 * L.H + 60)]
        self.record = self.memory.with_name("transfers.jsonl")
        self.paid(self.events[1])

    def paid(self, *events, unread=()):
        """The files of the payout check and of the step, as they are when these are paid one hour after the deposit."""
        file = L.payout_file([L.match(e, 1) for e in events], unread)
        self.docs["payouts"] = json.loads(json.dumps(file | {"run": L.P.utc(self.at), "since": L.P.utc(self.at - 30 * 86400), "exit": 0}))
        self.docs["late"] |= {"events": self.events, "deposits": {late.key_of(e): {"time": e["timestamp"] - 60, "source": "x.test"} for e in self.events}}

    def once(self, second=0):
        """A run that begins so many seconds after the first. -> (exit code, summary, the block of the page)"""
        for name in ("payout-replay-new.json", "reserves-new.json"):
            (self.dir / "state" / name).unlink(missing_ok=True)
        with mock.patch.object(run, "now", lambda: self.at + second):
            code, text = self.go()
        self.assertIsNone(self.page()["recent_transfers"]["read_error"] if "late" not in self.instead else None, text)
        return code, text, self.page()["recent_transfers"]

    def lines(self):
        return {x["event"]: x for x in docs(T.split(self.record.read_bytes()))}

    def test_from_run_to_run(self):
        code, text, b = self.once()
        self.assertEqual((code, {n: x["state"] for n, x in self.lines().items()}), (0, {90001: "slow", 90002: "processed"}), text)
        self.assertRegex(text, r"\n    slow: event 90001, [^\n]*\n      hot wallet[^\n]*\nTransfer history: 2 kept in state/transfers\.jsonl, 2 new, 0 updated\n\n")
        for r in b["transfers"]:
            self.assertEqual({k: self.lines()[r["event"]][k] for k in T.ROW}, bare(r))
        self.assertEqual(self.lines()[90001]["slow"]["first"], {"at": self.page()["generated"], "hot_wallet": b["transfers"][0]["hot_wallet"]})
        first = self.lines()
        self.paid(self.events[0])       # the other one is shown as not paid any more
        code, text, b = self.once(1)
        self.assertIn("Transfer history: 2 kept in state/transfers.jsonl, 0 new, 1 updated\n  kept as paid, although this reading shows it otherwise: event 90002\n", text)
        self.assertEqual({r["event"]: r["state"] for r in b["transfers"]}, {90001: "processed", 90002: "slow"})       # the page has what was read
        second = self.lines()
        self.assertEqual((second[90002], second[90001]["state"], second[90001]["slow"]), (first[90002], "processed", first[90001]["slow"]))
        self.assertEqual((second[90001]["first_seen"], second[90001]["last_seen"]), (R.stamp(self.at), R.stamp(self.at + 1)))
        self.events = self.events[:1]
        self.paid(self.events[0])
        self.once(2)
        self.assertEqual(self.lines(), second)      # one is gone from the list and the other is final
        self.instead["late"] = "raise SystemExit(1)"
        raw = self.record.read_bytes()
        code, text, b = self.once(3)
        self.assertEqual((bool(b["read_error"]), self.record.read_bytes()), (True, raw))
        self.assertIn("Transfer history: 2 kept in state/transfers.jsonl, unchanged, because the list was not read\n", text)

    def test_the_time_in_a_line_is_that_of_the_reading(self):
        """The clock goes on from the reading to the end of the run, one second each time it is asked."""
        clock = itertools.count(self.at)
        with mock.patch.object(run, "now", lambda: next(clock)):
            code, text = self.go()
        at = self.page()["generated"]
        self.assertGreater(next(clock), R.seconds(at) + 1, "the clock did not go on after the reading")
        self.assertEqual({(x["first_seen"], x["last_seen"]) for x in self.lines().values()}, {(at, at)}, text)
        self.assertEqual((self.lines()[90001]["slow"]["first"]["at"], self.lines()[90001]["slow"]["findings"][0][0]), (at, at))

    def test_a_history_that_was_not_read(self):
        self.paid(unread=["ergo"])
        self.assertEqual({r["state"] for r in self.once()[2]["transfers"]}, {"not_read"})
        self.assertEqual({x["state"] for x in self.lines().values()}, {"not_read"})
        self.paid(self.events[1])
        self.once(1)
        known = self.lines()
        self.assertEqual({n: x["state"] for n, x in known.items()}, {90001: "slow", 90002: "processed"})
        self.paid(unread=["ergo"])
        text = self.once(2)[1]
        self.assertEqual(self.lines(), known)
        self.assertIn("2 kept in state/transfers.jsonl, 0 new, 0 updated\n\n", text)

    def test_a_fault_in_it_costs_one_line_and_nothing_else(self):
        """The exit code, the alarm memory, the page and its history are byte for byte those of a run without the record."""
        def results():
            code, text, _ = self.once()
            files = {p.relative_to(self.dir).as_posix(): p.read_bytes() for p in (self.memory, self.status, *(self.dir / "dashboard").rglob("*.json"))}
            for p in (self.memory, self.memory.with_name(run.STATUSES), *(p for p in (self.dir / "dashboard").rglob("*") if p.is_file()), *(self.dir / "state").iterdir()):
                p.unlink(missing_ok=True)
            shutil.rmtree(self.dir / ".cache/run")
            return code, files, [x for x in text.splitlines() if not x.startswith(("Transfer history: ", "Steps: "))], text
        with mock.patch.object(T, "keep", lambda *a: []):
            without = results()
        self.assertFalse(self.record.exists())
        ways = [(name, e) for name in ("update", "write", "read", "made", "split", "plural") for e in (RuntimeError("secret words"), OSError(28, "secret"), KeyError("secret"), MemoryError())]
        for name, e in [(None, None), *ways]:
            self.record.write_bytes(b"{ damaged\n")
            with self.subTest(f"{name} {type(e).__name__}"), mock.patch.object(T, name or "NAME", side_effect=e) if name else mock.patch.object(T, "SHOW", 12):
                got = results()
                there = [x for x in got[2] if x not in without[2]]
                self.assertEqual((got[:2], len(got[2]) - len(there)), (without[:2], len(without[2])))
                self.assertEqual(got[3].count("Transfer history: "), 1)
                self.assertLessEqual(len(there), 1)
                self.assertNotRegex(got[3], r"secret|Traceback|RuntimeError|MemoryError|KeyError|OSError")
                if name:
                    self.assertEqual((self.record.read_bytes().startswith(b"{ damaged\n"), there), (True, []))

    def test_a_plan_and_a_review_leave_it_alone(self):
        self.once()
        raw = self.record.read_bytes()
        with mock.patch.object(T, "keep", side_effect=AssertionError):
            self.command("--plan")
            self.command("--review", "x", "--reason", "y")
        self.assertEqual(self.record.read_bytes(), raw)


class InAReplay(L.InAReplay):
    def test_a_replay_writes_no_record(self):
        args = self.files()
        with mock.patch.object(T, "keep", side_effect=AssertionError):
            code, text = self.go(*args)
        self.assertEqual([r["state"] for r in self.written()["transfers"]], ["active", "slow"])      # there was a list to keep
        self.assertNotIn("Transfer history", text)
        self.assertEqual(list(self.dir.rglob("transfers.jsonl*")), [])


for case, base in ((InARun, test_run.Live), (InAReplay, L.InAReplay)):      # the tests of the class below run in its own file
    for name in [n for n in dir(base) if n.startswith("test_")]:
        if name not in vars(case):
            setattr(case, name, None)
del case, base      # else they are found here once more

if __name__ == "__main__":
    unittest.main()
