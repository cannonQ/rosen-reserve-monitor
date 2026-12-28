"""Offline tests of checks/readings.py, on made-up folders. No network.   python3 -m unittest tests.test_readings"""
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import readings as X, reserves as R, retention as K  # noqa: E402

AT = R.seconds("2031-06-30T12:00:00Z")
DAY = 86400


def reading(t, verdict="covered", chain="covered", fees=0, alarms=0, **more):
    return {"schema": 1, "read_to": R.stamp(t), "generated": R.stamp(t + 9), "bridge": {"verdict": verdict, "assets_within_dust": 0},
            "alarms": [{}] * alarms, "chains": [{"verdict": chain, "assets_within_dust": fees}]} | more


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name) / "monitor"
        self.page = self.root / "dashboard"
        self.folder = self.page / "readings"
        self.folder.mkdir(parents=True)

    def put(self, t, text=None, **more):
        p = self.folder / f"{K.compact(t)}.json"
        p.write_text(json.dumps(reading(t, **more)) if text is None else text)
        return p

    def run_at(self, t, **more):
        """What a live run does: the page's file, the copy, the clean-up."""
        (self.page / "status.json").write_text(json.dumps(reading(t, **more), indent=3))
        return X.keep(self.page / "status.json", t + 9) + X.clean_up(self.root, t + 20, t)

    def listed(self):
        return json.loads((self.folder / "index.json").read_text())["readings"]

    def there(self):
        return {p.name for p in self.folder.iterdir()}


class Keep(Case):
    def test_the_copy_is_the_file_byte_for_byte_and_the_list_names_it(self):
        self.folder.rmdir()
        self.assertEqual(self.run_at(AT, verdict="short", alarms=4), [])
        name = "20310630T120000Z.json"
        self.assertEqual((self.folder / name).read_bytes(), (self.page / "status.json").read_bytes())
        self.assertEqual(json.loads((self.folder / "index.json").read_text()),
                         {"schema": 1, "readings": [{"time": "2031-06-30T12:00:00Z", "file": name, "verdict": "short", "alarms": 4}]})
        self.assertEqual(self.there(), {name, "index.json"})

    def test_newest_first(self):
        for t in (AT - 7200, AT, AT + 3600):
            self.run_at(t)
        self.assertEqual([x["time"][11:13] for x in self.listed()], ["13", "12", "10"])

    def test_a_run_without_a_reading_is_not_kept(self):
        said = X.keep(self.write_status(reading(AT) | {"read_to": None}), AT)
        self.assertEqual((len(said), self.there()), (1, set()), said)

    def write_status(self, doc):
        (self.page / "status.json").write_text(json.dumps(doc))
        return self.page / "status.json"

    def test_whole_or_not_at_all(self):
        """The last step fails: the files before stay as they were, and no half file is left."""
        self.run_at(AT)
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        real = os.replace
        for stop_at in ("20310630T130000Z.json", "index.json"):
            def replace(a, b, stop_at=stop_at):
                self.assertEqual(pathlib.Path(a).parent, self.folder)      # a rename inside one folder is whole
                if pathlib.Path(b).name == stop_at:
                    raise OSError(28, "No space left on device")
                real(a, b)
            with self.subTest(stop_at), mock.patch.object(os, "replace", replace):
                said, = X.keep(self.write_status(reading(AT + 3600)), AT + 3609)
                self.assertIn("No space left on device", said)
                self.assertNotIn(str(self.root), said)
                now = {p.name: p.read_bytes() for p in self.folder.iterdir()}
                self.assertEqual({k: now[k] for k in before}, before)
                self.assertFalse([k for k in now if k.endswith(".tmp")])
        self.assertEqual(self.run_at(AT + 7200), [])        # the next run puts the one that was not listed on the list
        self.assertEqual(len(self.listed()), 3)

    def test_the_word_is_that_of_the_stamp_of_the_page(self):
        page = (ROOT / "dashboard/index.html").read_text()
        labels = dict(re.findall(r'^  (\w+): +\{ symbol: "[^"]*", label: "([^"]*)"', page, re.M))
        self.assertEqual({k: v.lower() for k, v in labels.items()}, X.WORDS)
        for verdict, chain, fees, word in (("covered", "covered", 0, "balanced"), ("covered", "covered", 2, "balanced, tx fees"), ("short_explained", "covered", 0, "balanced, tx fees"),
                                           ("covered", "short", 0, "short"), ("not_read", "covered", 1, "not read"), ("in_flight", "covered", 1, "in flight"), ("covered", "unresolved", 0, "unresolved")):
            self.assertEqual(X.stamp_word(reading(AT, verdict, chain, fees)), word)
        self.assertEqual(X.stamp_word(json.loads((ROOT / "dashboard/status.json").read_text())) in X.WORDS.values(), True)


class Rule(Case):
    def test_seven_days_whole_then_the_last_of_each_day_for_good(self):
        line = AT - 7 * DAY
        kept = [self.put(t) for t in (AT, AT - 60, AT - 6 * DAY, AT - 6 * DAY - 60, line, line + 1, AT - 8 * DAY + 11 * 3600, AT - 97 * DAY, AT - 900 * DAY)]
        gone = [self.put(t) for t in (line - 1, line - 3600, AT - 8 * DAY, AT - 8 * DAY - 3600, AT - 97 * DAY - 1, AT - 900 * DAY - 1)]
        said = X.clean_up(self.root, AT, AT)
        self.assertEqual(self.there(), {p.name for p in kept} | {"index.json"})
        self.assertEqual({x["file"] for x in self.listed()}, {p.name for p in kept})
        self.assertEqual(said, [f"Kept readings of the page: {len(gone)} removed, {len(kept)} left"])

    def test_the_last_of_the_day_and_the_day_is_utc(self):
        midnight = R.seconds("2031-06-01T00:00:00Z")
        a, b, c, d = (self.put(midnight + x) for x in (-3600, -1, 0, DAY - 1))
        self.put(AT)
        for n, p in enumerate((d, c, b, a)):       # the times of the file system say nothing
            os.utime(p, (AT + n, AT + n))
        X.clean_up(self.root, AT, AT)
        self.assertEqual([p.exists() for p in (a, b, c, d)], [False, True, False, True])

    def test_hour_after_hour(self):
        """One run an hour for twelve days, as on GitHub. All of the last seven days are there and one for each day before. The clean-up of a run
        comes some seconds after its reading, so the one of exactly seven days ago is just over the line."""
        for n in range(12 * 24 + 1):
            self.run_at(AT + n * 3600)
        end = AT + 12 * DAY
        times = [R.seconds(x["time"]) for x in self.listed()]
        self.assertEqual([t for t in times if t >= end - 7 * DAY], [end - n * 3600 for n in range(7 * 24)])
        old = [t for t in times if t < end - 7 * DAY]
        self.assertEqual([K.day(t) for t in old], [K.day(end - n * DAY) for n in range(8, 13)])
        self.assertTrue(all(R.stamp(t).endswith("T23:00:00Z") for t in old), old)
        self.assertEqual(self.there(), {x["file"] for x in self.listed()} | {"index.json"})

    def test_the_shorter_time_for_run_files_does_not_change_it(self):
        with mock.patch.object(K, "KEEP_ALL_DAYS", 1):
            for t in (AT, AT - 60, AT - 5 * DAY, AT - 5 * DAY - 60):
                self.put(t)
            self.assertEqual(X.to_remove(X.look(self.page, AT), AT), [])
            self.assertEqual(X.KEEP_ALL_DAYS, 7)

    def test_a_clock_that_nothing_confirms_removes_nothing(self):
        old = [self.put(AT - 20 * DAY), self.put(AT - 20 * DAY - 60)]
        for block in (None, AT - 2 * DAY, AT + 2 * DAY):
            said, = X.clean_up(self.root, AT, block)
            self.assertIn("none removed. The newest block of Ergo", said)
        self.assertTrue(all(p.exists() for p in old))

    def test_the_plan_removes_nothing(self):
        old = [self.put(AT - 20 * DAY), self.put(AT - 20 * DAY - 60), self.put(AT - 30 * DAY, text="{"), self.put(AT - 20 * DAY - 120, text="{")]
        before = self.there()
        text = "\n".join(X.plan_lines(self.root, AT))
        self.assertEqual(self.there(), before)
        self.assertIn("Kept readings of the page: 2 files to remove, 0.0 MB, 2 to keep", text)
        self.assertIn(f"  dashboard/readings/{old[1].name}  0.0 MB  older than 7 days, and not the last reading of {K.day(AT - 20 * DAY)}", text)
        self.assertIn(f"  dashboard/readings/{old[3].name}  0.0 MB  older than 7 days, and not usable", text)
        self.assertNotIn(old[2].name, text)       # the only file of its day
        self.assertEqual(X.plan_lines(self.root / "nowhere", AT), ["Kept readings of the page: 0 files to remove, 0.0 MB, 0 to keep"])


class Odd(Case):
    def test_what_is_no_dated_reading_is_left_alone(self):
        outside = self.root / "outside.json"
        outside.write_text("mine")
        names = ("notes.txt", "20200101T000000Z.json.bak", "20200101T000000Z.json.77.tmp", "x20200101T000000Z.json", "20209999T000000Z.json", "status.json")
        for name in names:
            (self.folder / name).write_text("mine")
        (self.folder / "20200102T000000Z.json").mkdir()
        (self.folder / "20200103T000000Z.json").symlink_to(outside)
        self.put(AT - 30 * DAY), self.put(AT - 30 * DAY - 60)
        self.assertEqual(self.run_at(AT), ["Kept readings of the page: 1 removed, 2 left"])
        self.assertEqual(self.there(), {*names, "20200102T000000Z.json", "20200103T000000Z.json", "index.json", f"{K.compact(AT)}.json", f"{K.compact(AT - 30 * DAY)}.json"})
        self.assertEqual(len(self.listed()), 2)
        self.assertEqual(outside.read_text(), "mine")

    def test_a_file_the_list_does_not_name_and_a_line_without_its_file(self):
        self.put(AT - 3600)
        gone = {"time": R.stamp(AT - 7200), "file": f"{K.compact(AT - 7200)}.json", "verdict": "short", "alarms": 1}
        for index in (json.dumps({"schema": 1, "readings": [gone]}), "{", "[]", "null", ""):
            (self.folder / "index.json").write_text(index)
            self.assertEqual(self.run_at(AT), [])
            self.assertEqual([x["file"] for x in self.listed()], [f"{K.compact(t)}.json" for t in (AT, AT - 3600)])

    def test_a_damaged_reading_is_not_listed_and_does_not_count_as_the_last_of_its_day(self):
        other = json.dumps(reading(AT - 50 * DAY))
        for text in ("", "{", "[]", "null", '"x"', "{}", other, json.dumps(reading(AT - 20 * DAY) | {"schema": 2}), json.dumps(reading(AT - 20 * DAY, verdict="new word")), "[" * 100000):
            with self.subTest(text[:30]):
                young, good, bad = self.put(AT - DAY, text=text), self.put(AT - 20 * DAY - 60), self.put(AT - 20 * DAY, text=text)
                self.assertEqual(self.run_at(AT), ["Kept readings of the page: 1 removed, 3 left"])
                self.assertEqual((young.exists(), good.exists(), bad.exists()), (True, True, False))
                self.assertEqual({x["file"] for x in self.listed()}, {good.name, f"{K.compact(AT)}.json"})

    def test_a_file_that_could_not_be_read_stays(self):
        """One read error says nothing about the file. It is off the list of this run, and back on it in the next one."""
        first, last = self.put(AT - 20 * DAY - 60), self.put(AT - 20 * DAY)
        real = pathlib.Path.read_bytes
        for bad, listed in (({last}, {first}), ({first, last}, set())):     # beside a usable one of the same day, and the whole day
            def read(p, bad=bad):
                if p in bad:
                    raise OSError(5, "Input/output error")
                return real(p)
            with self.subTest(len(bad)), mock.patch.object(pathlib.Path, "read_bytes", read):
                self.assertEqual([x.readable for x in X.look(self.page, AT)][:2], [p not in bad for p in (first, last)])
                self.assertEqual(self.run_at(AT), [])
                self.assertEqual({x["file"] for x in self.listed()} - {f"{K.compact(AT)}.json"}, {p.name for p in listed})
                self.assertTrue(first.exists() and last.exists())
        self.assertEqual(self.run_at(AT), ["Kept readings of the page: 1 removed, 2 left"])     # read again: now the rule holds
        self.assertEqual((first.exists(), last.exists()), (False, True))

    def test_a_day_with_only_unusable_files_loses_none(self):
        """A later version that asks for more in a file finds none of the old ones usable. It must not empty the folder."""
        days = [self.put(AT - n * DAY) for n in range(1, 40)] + [self.put(AT - 20 * DAY - 60)]
        with mock.patch.object(X, "entry_of", return_value=None):
            self.assertEqual(X.clean_up(self.root, AT, AT), [])
        self.assertTrue(all(p.exists() for p in days))
        real, new = X.entry_of, f"{K.compact(AT)}.json"
        with mock.patch.object(X, "entry_of", lambda raw, name: real(raw, name) if name == new else None):     # only the new run is in the new form
            self.assertEqual(self.run_at(AT), [])
            self.assertEqual([x["file"] for x in self.listed()], [new])
        self.assertTrue(all(p.exists() for p in days))

    def test_a_reading_with_a_time_to_come_is_neither_listed_nor_removed(self):
        p = self.put(AT + DAY)
        self.run_at(AT)
        self.assertEqual((p.exists(), len(self.listed())), (True, 1))

    def test_a_folder_that_is_a_link_is_not_followed(self):
        self.folder.rmdir()
        other = self.root / "other"
        other.mkdir()
        old = [other / f"{K.compact(AT - 20 * DAY - x)}.json" for x in (0, 60)]
        for p, x in zip(old, (0, 60)):
            p.write_text(json.dumps(reading(AT - 20 * DAY - x)))
        self.folder.symlink_to(other)
        said, = self.run_at(AT)
        self.assertIn("this one was not kept", said)
        self.assertEqual({p.name for p in other.iterdir()}, {p.name for p in old})

    def test_a_file_that_cannot_be_removed_is_off_the_list_and_said(self):
        self.put(AT - 20 * DAY)
        stays = self.put(AT - 20 * DAY - 60)
        with mock.patch.object(K, "remove_one", side_effect=PermissionError(13, "Permission denied")):
            said = self.run_at(AT)
        self.assertEqual(said[0], "Kept readings of the page: 0 removed, 3 left")
        self.assertIn(f"  not removed: dashboard/readings/{stays.name}, ", said[1])
        self.assertNotIn(stays.name, [x["file"] for x in self.listed()])

    def test_no_file_goes_when_the_list_cannot_be_written(self):
        old = [self.put(AT - 20 * DAY), self.put(AT - 20 * DAY - 60)]
        with mock.patch.object(X, "write_index", side_effect=OSError(28, "No space left on device")):
            said, = X.clean_up(self.root, AT, AT)
        self.assertIn("none removed", said)
        self.assertTrue(all(p.exists() for p in old))


class NotOnMain(unittest.TestCase):
    def test_git_ignores_the_folder(self):
        with tempfile.TemporaryDirectory() as t:
            subprocess.run(["git", "init", "-q", t], check=True, capture_output=True)
            (pathlib.Path(t) / ".gitignore").write_text((ROOT / ".gitignore").read_text())
            asked = ["dashboard/readings/20310630T120000Z.json", "dashboard/readings/index.json", "dashboard/status.json", "dashboard/history.json", "dashboard/index.html"]
            said = subprocess.run(["git", "check-ignore", *asked], cwd=t, capture_output=True, text=True).stdout.split()
        self.assertEqual(said, asked[:2])


if __name__ == "__main__":
    unittest.main()
