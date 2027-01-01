"""Offline tests of .github/workflows/monitor.yml: its text, and its own commands run in throwaway folders with a stand-in for the monitor.
No network.   python3 -m unittest tests.test_workflow"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests import test_late  # noqa: E402

FILE = ROOT / ".github/workflows/monitor.yml"
KEY = "Fake0Key1Fake2Key3Fake4Key5Fake6"
SECRET = "NODEREAL_API_KEY: ${{ secrets.NODEREAL_API_KEY }}"
BOT_NAMES = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_THREAD_ID")
BOT = ["%s: ${{ secrets.%s }}" % (name, name) for name in BOT_NAMES]
TOKEN, CHAT = "1234567890:AAinvented_token-for-tests000000000", "-1009990001112"        # invented
TEXT = FILE.read_text()
LINES = [x for x in TEXT.splitlines() if not x.lstrip().startswith("#")]      # what is active
ACTIVE = "\n".join(LINES)


def block(name, lines=LINES):
    """The lines below a top-level key, without the empty ones."""
    start = lines.index(f"{name}:") + 1
    end = next((i for i in range(start, len(lines)) if lines[i] and not lines[i].startswith(" ")), len(lines))
    return [x for x in lines[start:end] if x.strip()]


def steps():
    """[{"name", "text", "run"}] in order. run: the command, or None."""
    out = []
    for text in re.split(r"^      - name: ", ACTIVE, flags=re.M)[1:]:
        first, _, rest = text.partition("        run: ")
        how, _, body = rest.partition("\n")
        body = textwrap.dedent(body).strip("\n")
        out.append({"name": text.splitlines()[0], "text": text, "run": None if not rest else body if how == "|" else " ".join(body.split("\n")) if how == ">-" else how})
    return out


class Text(unittest.TestCase):
    def test_a_person_or_the_clock_starts_it_and_nothing_else(self):
        self.assertEqual([x for x in block("on") if re.match(r"  \S", x)], ["  workflow_dispatch:", "  schedule:"])
        self.assertEqual([x.strip() for x in block("on") if re.match(r"      \S", x)], ["fill:"])
        self.assertIn("        type: boolean\n        default: false", ACTIVE)
        for word in ("pull_request", "push:", "issue", "comment", "workflow_run", "workflow_call", "repository_dispatch", "fork", "discussion", "watch", "release"):
            self.assertNotIn(word, "\n".join(block("on")))
        self.assertNotIn("pull_request", TEXT)

    def test_the_clock_is_hourly(self):
        self.assertEqual(block("on")[-2:], ["  schedule:", '    - cron: "17 * * * *"'])
        self.assertEqual(ACTIVE.count("schedule"), 1)
        self.assertEqual(TEXT.count("cron"), 1)

    def test_what_it_may_do(self):
        self.assertEqual(block("permissions"), ["  contents: write"])
        self.assertEqual(TEXT.count("permissions"), 1)

    def test_one_run_at_a_time(self):
        self.assertEqual(block("concurrency"), ["  group: monitor-live", "  cancel-in-progress: false"])
        self.assertEqual(TEXT.count("concurrency"), 1)

    def test_the_time_limits(self):
        self.assertIn("\n    timeout-minutes: ${{ inputs.fill && 350 || 55 }}\n", ACTIVE)
        self.assertEqual(ACTIVE.count("runs-on:"), 1)
        self.assertIn("    runs-on: ubuntu-24.04\n", ACTIVE)
        fill = next(s for s in steps() if s["name"] == "Fill the traffic history")
        own, limit = int(re.search(r"--minutes (\d+)", fill["run"])[1]), int(re.search(r"timeout-minutes: (\d+)", fill["text"])[1])
        run = int(re.search(r" run-monitor --minutes (\d+) ", ACTIVE)[1])
        self.assertTrue(own < limit and limit + 55 < 350 and run == 35 and run + 8 < 55, (own, limit, run))
        prices = next(s for s in steps() if s["name"] == "Bring the price table up to date")
        own, limit = int(re.search(r"--minutes (\d+)", prices["run"])[1]), int(re.search(r"timeout-minutes: (\d+)", prices["text"])[1])
        self.assertTrue(2 <= own < limit and limit + run <= 40, (own, limit, run))

    def test_the_actions_are_pinned(self):
        used = re.findall(r"uses: *(.*)", TEXT)
        self.assertEqual({x.split("@")[0] for x in used}, {"actions/checkout", "actions/cache/restore", "actions/cache/save"})
        for x in used:
            self.assertRegex(x, r"^[a-z/]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")
        self.assertEqual({x.split("@")[1] for x in used}, {"3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1", "55cc8345863c7cc4c66a329aec7e433d2d1c52a9 # v6.1.0"})
        self.assertIn("          ref: main\n", ACTIVE)

    def test_the_key_is_in_one_env_and_in_no_command(self):
        self.assertEqual([x.strip() for x in LINES if "secrets" in x or "NODEREAL" in x or "TELEGRAM" in x], [SECRET, *BOT])
        holder, = (s for s in steps() if "secrets" in s["text"])
        self.assertIn("        env:\n" + "".join(f"          {x}\n" for x in (SECRET, *BOT)) + "        run: |", holder["text"])
        self.assertEqual([s["name"] for s in steps() if "TELEGRAM" in s["text"]], [holder["name"]])
        self.assertRegex(holder["run"], r"publish_live stage [^\0]*publish_live sweep ")      # the two that use them are in this step
        self.assertIn("checks.run", holder["run"])
        self.assertNotRegex(TEXT, r"secrets\.(?!NODEREAL_API_KEY|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID|TELEGRAM_THREAD_ID)|secrets\[|toJSON|github\.token")

    def test_the_commands(self):
        for s in steps():
            if s["run"]:
                with self.subTest(s["name"]):
                    self.assertNotRegex(s["run"], r"NODEREAL|TELEGRAM|secrets|printenv|\benv\b|\bset\b|xtrace|bash -|git |--force|(^|\s)-f\b|curl|wget|pip|apt")
                    self.assertFalse(set(re.findall(r"\$\{\{(.*?)\}\}", s["run"])) - {" steps.monitor.outputs.code ", " steps.monitor.outputs.publish "})
        self.assertNotIn("set -x", TEXT)
        self.assertEqual(block("defaults"), ["  run:", "    shell: bash"])       # GitHub then adds -eo pipefail
        self.assertEqual(ACTIVE.count("shell:"), 1)
        self.assertEqual(set(re.findall(r"\$\{\{(.*?)\}\}", ACTIVE)), {
            " inputs.fill && 350 || 55 ", " github.run_id ", " github.run_attempt ", " inputs.fill ", " always() && inputs.fill ", " secrets.NODEREAL_API_KEY ", *(f" secrets.{name} " for name in BOT_NAMES),
            " steps.monitor.outputs.code ", " steps.monitor.outputs.publish ", " always() && steps.monitor.outputs.swept == 'yes' "})
        self.assertEqual([s["name"] for s in steps() if "continue-on-error" in s["text"]], ["Bring the price table up to date"])      # a reading does not wait for prices
        push, = [x for x in (ROOT / "tools/publish_live.py").read_text().splitlines() if '"push"' in x]
        self.assertNotRegex(push, r'force|"-f"|"\+|--mirror|--delete')

    def test_the_order(self):
        self.assertEqual([s["name"] for s in steps()], [
            "Check out main", "Take over the state of the last run from live", "Restore the cache", "Fill the traffic history", "Save the cache after the fill",
            "Bring the price table up to date", "Run the monitor, build the new tree, look for the key", "Show what the run said", "Publish to live", "Save the cache"])
        run = steps()[6]["run"]
        self.assertTrue(run.index(" run-monitor ") < run.index(" trim-cache ") < run.index(" stage ") < run.index(" sweep "))
        self.assertEqual(run.splitlines()[-1], 'python3 -B -m tools.publish_live sweep "$out" "$tree" .cache state dashboard && echo "swept=$swept" >> "$GITHUB_OUTPUT"')
        self.assertEqual(run.count("swept=$swept"), 1)

    def test_the_messages_are_looked_through_and_then_shown_and_go_nowhere_else(self):
        run, show = steps()[6]["run"], steps()[7]["run"]
        self.assertIn('stage --tree "$tree" --summary "$out/summary.txt" --code "$code" --since "$since" > "$out/stage.txt" 2>&1; then\n', run)
        self.assertIn(' --stage "$RUNNER_TEMP/said/stage.txt" ', show)
        self.assertEqual((TEXT.count("tools.publish_live stage "), TEXT.count("stage.txt")), (1, 2))
        self.assertNotRegex("\n".join(x for x in LINES if x.strip() not in BOT), r"(?i)telegram|chat_id|tools\.messages|bot")

    def test_the_cache(self):
        by = {s["name"]: s["text"] for s in steps()}
        self.assertIn("          restore-keys: monitor-\n", by["Restore the cache"])
        for name in ("Restore the cache", "Save the cache", "Save the cache after the fill"):
            self.assertIn("          path: .cache\n", by[name])
            self.assertIn("          key: monitor-${{ github.run_id }}-", by[name])
        self.assertIn("if: ${{ always() && steps.monitor.outputs.swept == 'yes' }}", by["Save the cache"])        # never one that may hold the key
        self.assertIn("if: ${{ always() && inputs.fill }}", by["Save the cache after the fill"])
        self.assertNotIn("if:", by["Publish to live"] + by["Show what the run said"])      # only after all before went well


TOOL = '''"""Stands in for tools/price_history.py."""
import json, os, sys
assert not [k for k in os.environ if k.startswith(("NODEREAL_", "TELEGRAM_"))]
if "dear" in os.environ["DO"].split():
    sys.exit("words of the tool")
path = "reference/prices-daily.json"
table = json.load(open(path))
table["prices"]["ergo:erg"]["9999-01-01"] = "3"
json.dump(table, open(path, "w"))
'''
MONITOR = '''"""Stands in for the monitor."""
import json, os, pathlib, signal, subprocess, sys, time
do, key = os.environ["DO"].split(), os.environ.get("NODEREAL_API_KEY", "")
assert sys.argv[1:] == ["--keep-all-days", "1", "--step-minutes", "15", "--step-minutes", "payouts=8", "--step-minutes", "triggers=20", "--minutes", "32"], sys.argv
assert not [k for k in os.environ if k.startswith("TELEGRAM_")]
at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
if "nothing" not in do:
    doc = {"generated": at, "read_to": None if "unread" in do else at}
    if "slow" in do or "paid" in do:
        ago = lambda h: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - h * 3600))
        doc["recent_transfers"] = {"read_error": None, "window_hours": 72, "payouts_read": at, "left_out": [], "counts": [{"chain": "ethereum", "payouts_checked": True}], "transfers": [{
            "event": 7, "event_id": "ab", "from": "firo", "to": "ethereum", "state": "slow" if "slow" in do else "processed", "hours": "5.0", "amount": {"short": "50.0"},
            "token": {"from": key if "message" in do else "FIRO"}, "deposit": {"time": ago(5), "from_chain": True}, "maybe_paid": False,
            "hot_wallet": {"finding": "enough", "token": None, "fee": None}}]}
    pathlib.Path("dashboard/status.json").write_text(json.dumps(doc))
    pathlib.Path("state/alarms-seen.json").write_text(json.dumps({"last_run": at, "alarms": {}}))
    pathlib.Path("dashboard/history.json").write_text(str(time.time_ns()))
    kept = pathlib.Path("dashboard/readings", at.replace("-", "").replace(":", "") + ".json")
    kept.parent.mkdir(exist_ok=True)
    kept.write_text(key if "kept" in do else at)
    pathlib.Path("dashboard/readings/index.json").write_text(json.dumps(sorted(p.name for p in kept.parent.glob("2*.json"))))
if "unlisted" in do:
    pathlib.Path("dashboard/readings/notes.txt").write_text(key)
pathlib.Path(".cache/events").mkdir(exist_ok=True)
pathlib.Path(".cache/events/all.json").write_text("{}")
pathlib.Path(".cache/kept").write_text(key if "cache" in do else "x")
if "state" in do:
    pathlib.Path("state/event-status.json").write_text(key)
record = pathlib.Path("state/transfers.jsonl")
if "transfers" in do:
    record.write_text(key)
for x in do:
    if x.startswith("adds-"):
        record.write_text((record.read_text() if record.exists() and "forgets" not in do else "") + x + "\\n")
for x in do:
    if x.startswith("list="):       # the end of a real run, with the list in this file
        from checks import transfer_history
        if "forgets" in do:
            record.unlink()
        print("\\n".join(transfer_history.keep(record, **json.loads(pathlib.Path(x[5:]).read_text()))))
replies = pathlib.Path(".cache/ws3/runs", time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
replies.mkdir(parents=True)
(replies / "events.json.gz").write_bytes(b"not looked at: it is gone before the sweep")
pathlib.Path(".cache/run", replies.name).mkdir(parents=True)
pathlib.Path(".cache/run", replies.name, "summary.txt").write_text("x")
if "link" in do:
    pathlib.Path("state", key + ".json").symlink_to("nowhere")
if "locked" in do:
    pathlib.Path("state", key + ".json").touch(0)
print("1 of 5, events " + (key if "err" in do else ""), file=sys.stderr)
if "leaves" in do:
    late = "import pathlib, os, time; pathlib.Path('.cache/began').touch(); time.sleep(3); pathlib.Path('.cache/late').write_text(os.environ['NODEREAL_API_KEY'])"
    subprocess.Popen([sys.executable, "-c", late], start_new_session=True)
    while not pathlib.Path(".cache/began").exists():
        time.sleep(0.01)
    if "killed" in do:
        os.kill(os.getpid(), signal.SIGKILL)
print("Alarms: 0 new, 1 standing, 0 cleared, 2 reviewed\\n" + (key if "said" in do else ""))
sys.exit(int(do[0]))
'''


WIRE = '''

# In the tests there is no connection: what is sent goes to a file beside the repository
class Wire:
    def __init__(self, host, timeout):
        self.sock = None

    def connect(self):
        pass

    def request(self, method, path, body, headers):
        with open("../posted", "a") as f:
            f.write(json.dumps([path, json.loads(body)]) + "\\n")

    def getresponse(self):
        import types
        bad = "refuses" in os.environ["DO"].split()
        said = {"ok": not bad, "description": f"no {os.environ['TELEGRAM_BOT_TOKEN']}"}
        return types.SimpleNamespace(status=403 if bad else 200, read=lambda n: json.dumps(said).encode())

    def close(self):
        pass


http.client.HTTPSConnection = Wire
'''


class Commands(unittest.TestCase):
    """The commands of the file itself, one after the other as GitHub runs them."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name)
        self.env = {"PATH": os.environ["PATH"], "HOME": t.name, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        self.git(self.dir, "init", "-q", "--bare", "-b", "main", "origin.git")
        self.origin, main = self.dir / "origin.git", self.dir / "main"
        self.git(self.dir, "clone", "-q", self.origin.as_uri(), "main")
        table = '{"prices": {"ergo:erg": {"2020-01-01": "1"}}, "assets": {"ergo:erg": {"name": "ERG"}}, "no_price": {}}'
        real = [p.relative_to(ROOT).as_posix() for p in [*(ROOT / "readers").glob("*.py"), *(p for p in (ROOT / "checks").glob("*.py") if p.name != "run.py"), ROOT / "tools/messages.py", *(ROOT / "reference").glob("tokensMap-*.json")]]
        files = {name: (ROOT / name).read_text() for name in real} | {"tools/price_history.py": TOOL, "reference/prices-daily.json": table, "index.html": "x", "LICENSE": "x", "dashboard/index.html": "page", "dashboard/status.json": "{}", "dashboard/history.json": "{}", "checks/run.py": MONITOR,
                 "state/reserve-baseline.json": "{}", "state/trigger-reviewed.json": "{}", "state/alarms-seen.json": "{}", "state/ergo-scan/meta.json": "{}", ".gitignore": (ROOT / ".gitignore").read_text(),
                 "tools/publish_live.py": (ROOT / "tools/publish_live.py").read_text(), "tools/telegram.py": (ROOT / "tools/telegram.py").read_text() + WIRE}
        for name, text in files.items():
            (main / name).parent.mkdir(parents=True, exist_ok=True)
            (main / name).write_text(text)
        self.git(main, "add", *files)
        self.git(main, "commit", "-q", "-m", "x")
        self.git(main, "push", "-q", "origin", "HEAD:main")

    def git(self, folder, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=folder, env=self.env, capture_output=True, text=True, check=True).stdout

    def job(self, do, key=KEY, warm=False, token="", chat="", cache=None):
        """cache: the folder that the run before kept. -> (green, whether the cache is saved, the log, the job summary)"""
        n = len(list(self.dir.iterdir()))
        root, temp = self.dir / f"runner-{n}", self.dir / f"temp-{n}"
        temp.mkdir()
        self.git(self.dir, "clone", "-q", "--depth=1", self.origin.as_uri(), root.name)
        if warm:        # what a run before left in the cache
            (root / ".cache/events").mkdir(parents=True)
            (root / ".cache/events/all.json").write_text("{}")
            for name in (".cache/ws3/runs/20200101T000000Z", ".cache/run/20200101T000000Z"):
                (root / name).mkdir(parents=True)
                (root / name / "summary.txt").write_text("x")
        if cache:
            shutil.copytree(cache, root / ".cache", ignore=shutil.ignore_patterns("run"))      # the folders in it have the second of the run in their names
        self.root, output, page = root, temp / "output", temp / "page"
        output.touch()
        page.touch()
        log, outputs, green = "", {}, True
        for s in steps():
            if not s["run"] or "inputs.fill" in s["text"]:
                continue
            env = {"RUNNER_TEMP": str(temp), "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(page), "DO": do} | ({"NODEREAL_API_KEY": key} if SECRET in s["text"] else {})
            env |= {name: value for name, line, value in zip(BOT_NAMES, BOT, (token, chat, "")) if line in s["text"]}
            text = re.sub(r"\$\{\{ steps\.monitor\.outputs\.(\w+) \}\}", lambda m: outputs.get(m[1], ""), s["run"])
            done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", text], cwd=root, env=self.env | env, capture_output=True, text=True)
            log += done.stdout + done.stderr
            outputs = dict(x.split("=", 1) for x in output.read_text().splitlines())
            if done.returncode:
                green = False
                break
        return green, outputs.get("swept") == "yes", log, page.read_text()

    def commits(self):
        there = self.git(self.origin, "for-each-ref", "refs/heads/live")
        return self.git(self.origin, "log", "--format=%s", "live").splitlines() if there else []

    def test_the_three_results_are_green_and_published(self):
        for n, code in enumerate(("0", "2", "3"), 1):
            green, saved, log, page = self.job(code)
            self.assertEqual((green, saved, len(self.commits())), (True, True, n), log)
            self.assertRegex(self.commits()[0], r"^Reading of \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC: 0 new, 1 standing, 0 cleared, 2 reviewed, 0 not checked$")
            self.assertIn("Alarms: 0 new, 1 standing", page)
            self.assertEqual("Something was not read or not checked" in page, code == "3")

    def test_the_kept_readings_grow_on_live(self):
        for n in (1, 2):
            green, _, log, _ = self.job("0")
            self.assertTrue(green, log)
            names = [x for x in self.git(self.origin, "ls-tree", "-r", "--name-only", "live").split() if x.startswith("dashboard/readings/")]
            self.assertEqual(len(names), n + 1, names)
            self.assertEqual(json.loads(self.git(self.origin, "show", "live:dashboard/readings/index.json")), [x.split("/")[-1] for x in names[:-1]])
            time.sleep(1.1)     # the readings have the time in their names

    def test_the_price_table(self):
        table = lambda: self.git(self.origin, "show", "live:reference/prices-daily.json")
        for do, warm, topped_up, line, said in (("0", False, False, False, "the cache has none yet"), ("0 dear", True, False, True, "words of the tool"),
                                                ("0", True, True, False, "It ended 2020-01-01 and ends 9999-01-01 now"), ("0 dear", True, True, False, "No price was asked for")):
            green, saved, log, page = self.job(do, warm=warm)
            self.assertEqual((green, saved, "9999-01-01" in table(), "The price table was not brought up to date" in page), (True, True, topped_up, line), log)
            self.assertIn(said, log)
            self.assertNotIn("words of the tool", page)

    def test_a_crash_is_red_and_publishes_nothing(self):
        for do, why in (("1", "exit 1, which is no result"), ("124", "exit 124,"), ("137", "exit 137,"), ("3 nothing", "cannot be used"), ("2 nothing", "cannot be used")):
            green, saved, log, page = self.job(do)
            self.assertEqual((green, saved, self.commits()), (False, do not in ("124", "137"), []), log)       # a run that was cut off may have left half a file
            self.assertIn("Nothing was published", page)
            self.assertRegex(log, rf"::stop-commands::\w+\nSTOPPED: [^\n]*{why}")

    def test_a_run_that_read_no_chain_is_red_and_leaves_live_as_it_is(self):
        self.assertTrue(self.job("0")[0])
        before = self.git(self.origin, "rev-parse", "live")
        green, saved, log, page = self.job("3 unread")
        self.assertEqual((green, saved, self.git(self.origin, "rev-parse", "live")), (False, True, before), log)
        self.assertIn("STOPPED: the run read no chain, so there is no reading to publish", log)
        self.assertIn("Nothing was published", page)

    def test_nothing_of_the_run_goes_on_after_it(self):
        for do in ("2 leaves", "2 leaves killed"):
            killed = "killed" in do
            green, saved, log, _ = self.job(do)
            self.assertEqual((green, saved, len(self.commits())), (not killed, not killed, 1), log)
            self.assertIn(f"checks.run ended with exit {137 if killed else 2}\n", log)
            self.assertTrue((self.root / ".cache/began").exists())
            time.sleep(3.5)
            self.assertFalse((self.root / ".cache/late").exists())

    def test_the_saved_replies_are_not_carried(self):
        green, saved, log, page = self.job("0", warm=True)
        self.assertEqual((green, saved, list((self.root / ".cache/ws3/runs").iterdir())), (True, True, []), log)
        self.assertEqual(len(list((self.root / ".cache/run").glob("*/summary.txt"))), 2)
        for text in (log, page):
            self.assertRegex(text, r"\nThe cache folder holds \d+ MB after this run\.\n")

    def test_the_messages_are_in_the_log_and_their_memory_goes_with_live(self):
        memory = lambda: json.loads(self.git(self.origin, "show", "live:state/transfer-messages.json"))["transfers"]["ab"]
        for do, said in (("0 slow", "Transfer 7, 50.0 FIRO, Firo to Ethereum. Deposited "), ("0 slow", None), ("0 paid", "Transfer 7 was paid after 5.0 hours."), ("0 paid", None)):
            green, saved, log, page = self.job(do)
            self.assertEqual((green, saved), (True, True), log)
            self.assertIn("\nThe tree for the branch is built\n", log)
            self.assertIn(f"\nMessages that would be posted: {int(bool(said))}\n{said or 'The cache folder'}", log)
            self.assertNotIn("Transfer 7", page)
            self.assertNotIn("github.io", log)       # the name of the repository is not known here
        self.assertEqual((memory()["closed"]["why"], len(self.commits())), ("paid", 4))

    def posted(self):
        file = self.dir / "posted"
        return [json.loads(x) for x in file.read_text().splitlines()] if file.exists() else []

    def test_with_a_bot_each_message_is_posted_once(self):
        for do, n in (("0 slow", 1), ("0 slow", 1), ("0 paid", 2), ("0 paid", 2)):
            green, saved, log, page = self.job(do, token=TOKEN, chat=CHAT)
            self.assertEqual((green, saved, len(self.posted())), (True, True, n), log)
            self.assertNotIn(TOKEN[11:], log + page)
        self.assertEqual({x[0] for x in self.posted()}, {f"/bot{TOKEN}/sendMessage"})
        self.assertEqual([x[1]["chat_id"] for x in self.posted()], [CHAT, CHAT])

    def test_a_publish_that_is_refused_does_not_post_again(self):
        """Only the cache goes from run to run then."""
        hook, cache = self.origin / "hooks/pre-receive", None
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        for _ in range(3):
            green, saved, log, _ = self.job("0 slow", token=TOKEN, chat=CHAT, cache=cache)
            self.assertEqual((green, saved, len(self.posted()), self.commits()), (False, True, 1, []), log)
            cache = self.root / ".cache"
        noted = json.loads((cache / "telegram/sent.json").read_text())
        hook.unlink()
        for do, n in (("0 slow", 1), ("0 paid", 2)):
            green, _, log, _ = self.job(do, token=TOKEN, chat=CHAT, cache=cache)
            self.assertEqual((green, len(self.posted())), (True, n), log)
            cache = self.root / ".cache"
            self.assertEqual(json.loads(self.git(self.origin, "show", "live:state/transfer-messages.json"))["transfers"]["ab"]["slow"]["sent"], noted["ab"]["slow"])

    def test_a_bot_that_is_refused_costs_the_post_only(self):
        for n in (1, 2):
            green, saved, log, _ = self.job("0 slow refuses", token=TOKEN, chat=CHAT)
            self.assertEqual((green, saved, len(self.posted()), len(self.commits())), (True, True, n, n), log)
            self.assertIn("\nNot posted, api.telegram.org: HTTP 403, no (removed): Transfer 7, 50.0 FIRO", log)

    def test_settings_that_are_empty_post_nothing(self):
        for token, chat in (("", ""), (TOKEN, ""), ("", CHAT)):
            green, _, log, _ = self.job("0 slow", token=token, chat=chat)
            self.assertEqual((green, self.posted(), "\nNo bot is set up: the messages are only printed.\n" in log), (True, [], True), log)

    def test_without_the_part_that_posts_the_messages_are_printed(self):
        main = self.dir / "main"
        for text in ("def from_environment(", "raise RuntimeError('words')"):
            (main / "tools/telegram.py").write_text(text)
            self.git(main, "commit", "-q", "-a", "-m", "x")
            self.git(main, "push", "-q", "origin", "HEAD:main")
            green, saved, log, _ = self.job("0 slow", token=TOKEN, chat=CHAT)
            self.assertEqual((green, saved), (True, True), log)
            self.assertRegex(log, r"\nThe part that posts could not be used, \w+: the messages are only printed\.\nMessages that would be posted: ")

    def test_the_bot_token_anywhere_stops_it_and_is_not_shown(self):
        for do in ("2 said", "2 err", "2 state", "2 cache", "2 link", "1 said"):
            green, saved, log, page = self.job(do, key=TOKEN, token=TOKEN)       # the stand-in writes what it gets as the key
            self.assertEqual((green, saved, self.commits(), page), (False, False, [], ""), log)
            self.assertIn("The bot token is in ", log)
            self.assertNotIn(TOKEN[11:], log)

    def test_the_record_of_transfers_never_gets_shorter_on_live(self):
        back = "The record of transfers lacked 2 lines that live has. They were put back"
        for do, there in (("0 adds-a", ["a"]), ("0 adds-b", ["a", "b"]), ("0 adds-c forgets", ["a", "b", "c"])):
            green, saved, log, _ = self.job(do)
            self.assertEqual((green, saved, back in log), (True, True, "forgets" in do), log)
            self.assertEqual(sorted(self.git(self.origin, "show", "live:state/transfers.jsonl").split()), [f"adds-{x}" for x in there])

    def test_the_lines_of_the_record_go_from_run_to_run(self):
        """Lines that the monitor makes from a list, and not only words as above. In the second run the file is lost, and the slow transfer is paid."""
        a, b, c = (test_late.event(n, 5) for n in (90001, 90002, 90003))
        paid = lambda *events: [test_late.match(e, 4) for e in events]
        times, seen = [f"2031-01-05T1{n}:00:00Z" for n in range(3)], []
        for at, events, rows, more in ((times[0], [a, b], paid(b), ""), (times[1], [a, c], paid(a), " forgets"), (times[2], [a, c], paid(a, c), "")):
            file = self.dir / "list.json"
            file.write_text(json.dumps({"at": at, "block": test_late.Blocks().make(events, rows)}))
            green, saved, log, _ = self.job(f"0 list={file}{more}")
            self.assertEqual((green, saved), (True, True), log)
            self.assertEqual("\nThe record of transfers lacked 1 line that live has. They were put back. In 1 line of the record of transfers something was taken over from live\n" in log, bool(more), log)
            seen.append([json.loads(x) for x in self.git(self.origin, "show", "live:state/transfers.jsonl").splitlines()])
        first, second, third = seen
        self.assertEqual([[(x["event"], x["state"], x["first_seen"], x["last_seen"]) for x in lines] for lines in seen], [
            [(90001, "slow", times[0], times[0]), (90002, "processed", times[0], times[0])],
            [(90001, "processed", times[0], times[1]), (90002, "processed", times[0], times[0]), (90003, "slow", times[1], times[1])],
            [(90001, "processed", times[0], times[1]), (90002, "processed", times[0], times[0]), (90003, "processed", times[1], times[2])]])
        self.assertIsNotNone(first[0]["slow"])
        self.assertEqual((second[0]["slow"], second[1], third[:2]), (first[0]["slow"], first[1], second[:2]))

    def test_a_fault_in_the_messages_costs_only_the_messages(self):
        main = self.dir / "main"
        for text in ("raise RuntimeError('words')", "def run(", "def run(tree, page, root): return None", "", "def run(tree, page, root): raise MemoryError"):
            with self.subTest(text):
                (main / "tools/messages.py").write_text(text)
                self.git(main, "commit", "-q", "-a", "-m", "x")
                self.git(main, "push", "-q", "origin", "HEAD:main")
                n = len(self.commits())
                green, saved, log, page = self.job("2 slow")
                self.assertEqual((green, saved, len(self.commits())), (True, True, n + 1), log)
                self.assertRegex(log, r"\nThe tree for the branch is built\nThe messages about slow transfers were not made in this run: \w+\n")
                self.assertIn("Alarms: 0 new, 1 standing", page)
                self.assertNotIn("Traceback", log)

    def test_a_key_anywhere_stops_it_and_is_not_shown(self):
        for do in ("2 said", "2 err", "2 state", "2 cache", "2 kept", "2 unlisted", "2 link", "2 slow message", "2 transfers", "1 said", "1 err", "3 nothing cache"):
            green, saved, log, page = self.job(do)
            self.assertEqual((green, saved, self.commits(), page), (False, False, [], ""), log)
            self.assertIn("THE KEY IS IN", log)
            self.assertNotIn(KEY, log)

    @unittest.skipIf(os.geteuid() == 0, "root can open every file")
    def test_a_file_that_cannot_be_opened_stops_it_and_is_not_shown(self):
        green, saved, log, page = self.job("2 locked")
        self.assertEqual((green, saved, self.commits(), page), (False, False, [], ""), log)
        self.assertIn("(a file with the key in its name) could not be looked through", log)
        self.assertNotIn(KEY, log)
        self.assertNotIn("Traceback", log)

    def test_without_a_key_it_still_works(self):
        green, saved, log, _ = self.job("3", key="")
        self.assertEqual((green, saved, len(self.commits())), (True, True, 1), log)


if __name__ == "__main__":
    unittest.main()
