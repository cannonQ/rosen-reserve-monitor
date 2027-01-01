"""Offline tests of tools/telegram.py. The connection is a stand-in: no request leaves this machine and nothing waits.   python3 -m unittest tests.test_telegram"""
import contextlib
import http.client
import io
import json
import pathlib
import socket
import ssl
import subprocess
import sys
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools import publish_live as P, telegram as T  # noqa: E402

TOKEN, CHAT = "1234567890:AAinvented_token-for-tests000000000", "-1009990001112"        # invented
ENV = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": CHAT}
GOOD = (200, {"ok": True, "result": {"message_id": 5}})
PATH = f"/bot{TOKEN}/sendMessage"


class After:
    """A fault that comes when the request was taken: an exception to raise in place of the answer, or something to call first."""

    def __init__(self, fault):
        self.fault = fault


class Connection:
    """Stands for http.client.HTTPSConnection. answers: for each request (status, a document or bytes), an exception to raise before the request is handed over, After(exception),
    or something to call first."""

    def __init__(self, answers):
        self.answers, self.asked, self.sock = list(answers), [], mock.Mock()

    def __call__(self, host, timeout):
        self.to = host, timeout
        return self

    def connect(self):
        self.answer = self.answers.pop(0)
        if callable(self.answer) and not isinstance(self.answer, type):
            self.answer = self.answer()
        if isinstance(self.answer, BaseException):
            raise self.answer

    def request(self, method, path, body, headers):
        self.asked.append((method, path, json.loads(body), headers))

    def getresponse(self):
        if isinstance(self.answer, After):
            raise self.answer.fault() if callable(self.answer.fault) else self.answer.fault
        status, doc = self.answer
        return mock.Mock(status=status, read=lambda n: doc if isinstance(doc, bytes) else json.dumps(doc).encode())

    def close(self):
        pass


class Case(unittest.TestCase):
    def setUp(self):
        self.slept = []
        for p in (mock.patch.object(T, "_sleep", self.slept.append), mock.patch.object(socket, "create_connection", side_effect=AssertionError), mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError)):
            p.start()
            self.addCleanup(p.stop)

    def clean(self, text):
        for i in range(len(TOKEN) - 7):
            self.assertNotIn(TOKEN[i:i + 8].lower(), text.lower())

    def call(self, what, *answers):
        """-> (what it returned, the connection, what was printed)"""
        wire, out = Connection(answers), io.StringIO()
        with mock.patch.object(http.client, "HTTPSConnection", wire), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            got = what()
        self.clean(out.getvalue())
        return got, wire, out.getvalue()

    def send(self, *answers, thread=None):
        reply, wire, printed = self.call(lambda: T.send(TOKEN, CHAT, "a <b>", thread), *answers)
        self.assertEqual(printed, "")
        self.clean(repr(reply))
        return reply, wire


class Send(Case):
    def test_the_request(self):
        reply, wire = self.send(GOOD)
        self.assertTrue(reply.ok)
        self.assertEqual((wire.to, len(wire.asked), self.slept), (("api.telegram.org", 20), 1, []))
        method, path, body, headers = wire.asked[0]
        self.assertEqual((method, path, headers["User-Agent"], headers["Content-Type"]), ("POST", PATH, "rosen-reserve-monitor/0", "application/json"))
        self.assertEqual(body, {"chat_id": CHAT, "text": "a <b>", "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}})
        self.assertEqual(self.send(GOOD, thread=7)[1].asked[0][2]["message_thread_id"], 7)

    def test_every_failure_names_the_host_and_a_reason_and_no_token(self):
        """Each exception and each reply has the address in it, as those of urllib and of a server can."""
        address, there = f"https://api.telegram.org{PATH}", ", it may be in the chat"
        for answer, why, tries in (
                (ConnectionRefusedError(111, address), "the connection failed, ConnectionRefusedError", 2), (TimeoutError(address), "no reply in 20 s", 2), (socket.gaierror(-2, address), "the connection failed, gaierror", 2),
                (ssl.SSLError(1, address), "the connection failed, SSLError", 2), (http.client.BadStatusLine(address), "the connection failed, BadStatusLine", 2), (ValueError(address), "an unexpected error, ValueError", 1),
                ((401, {"ok": False, "description": "Unauthorized"}), "HTTP 401, Unauthorized", 1), ((401, address.encode()), "HTTP 401", 1),
                ((403, {"ok": False, "description": f"Forbidden: {address} was kicked"}), "HTTP 403, Forbidden: https://api.telegram.org/bot(removed)/sendMessage was kicked", 1),
                ((429, b"slow down"), "HTTP 429", 1), ((500, address.encode()), f"HTTP 500{there}", 1), ((502, {"ok": False, "description": TOKEN}), f"HTTP 502, (removed){there}", 1),
                (After(TimeoutError(address)), f"no reply in 20 s{there}", 1), (After(ConnectionResetError(104, address)), f"the connection failed, ConnectionResetError{there}", 1),
                (After(http.client.RemoteDisconnected(address)), f"the connection failed, RemoteDisconnected{there}", 1), (After(ValueError(address)), f"an unexpected error, ValueError{there}", 1),
                ((302, address.encode()), "HTTP 302", 1), ((302, {"ok": True}), "HTTP 302", 1), ((200, address.encode()), f"not JSON{there}", 1), ((200, b""), f"not JSON{there}", 1), ((200, b"[" * 100_000), f"not JSON{there}", 1), ((200, b"\xff\xfe"), f"not JSON{there}", 1),
                ((200, [1]), f"not JSON{there}", 1), ((200, {"ok": False}), "the answer is not ok", 1), ((200, {"ok": "true"}), "the answer is not ok", 1), ((200, {"ok": 1}), "the answer is not ok", 1), ((200, {}), "the answer is not ok", 1),
                ((200, {"ok": False, "description": f"{TOKEN[:10]} and {TOKEN[11:].upper()}"}), "(removed) and (removed)", 1)):
            with self.subTest(why):
                reply, wire = self.send(*[answer] * 2)
                self.assertEqual((reply.ok, reply.why, 2 - len(wire.answers), reply.maybe), (False, f"api.telegram.org: {why}", tries, there in why))
                code, _, printed = self.call(lambda: T.main(["test-post"], ENV), *[answer] * 2)
                self.assertEqual((code, printed), (1, f"api.telegram.org: {why}\n"))

    def test_the_description_is_cut_after_the_token_is_taken_out(self):
        for n in range(150, 215):
            reply, _ = self.send((400, {"ok": False, "description": "x" * n + TOKEN + "y" * 300}))
            self.assertLessEqual(len(reply.why), len("api.telegram.org: HTTP 400, ") + 200)
        self.assertEqual(self.send((400, {"ok": False, "description": "a\n::b\x1b"}))[0].why, "api.telegram.org: HTTP 400, a ::b?")
        self.assertEqual(T.clean("İ" + TOKEN + "İ", TOKEN), "İ(removed)İ")

    def test_the_second_try(self):
        """Only when the request was not handed over: the name was not found, or there was no connection."""
        for first in (socket.gaierror(), TimeoutError(), ConnectionResetError(), ConnectionRefusedError(), ssl.SSLError()):
            reply, wire = self.send(first, GOOD)
            self.assertEqual((reply.ok, wire.answers, len(wire.asked)), (True, [], 1))
        self.assertEqual(self.slept, [2] * 5)

    def test_a_request_that_was_taken_is_not_sent_again(self):
        """Telegram may have the message when its answer is lost. So it gets there once in one run."""
        for lost in (After(TimeoutError()), After(ConnectionResetError()), After(http.client.RemoteDisconnected()), (500, b""), (503, {"ok": False}), (504, {"ok": False, "parameters": {"retry_after": 1}}), (200, b"<html>")):
            reply, wire = self.send(lost, GOOD)
            self.assertEqual((reply.ok, reply.maybe, reply.again, len(wire.asked), wire.answers, self.slept), (False, True, None, 1, [GOOD], []))
            self.assertTrue(reply.why.endswith(", it may be in the chat"), reply.why)
        reply, wire = self.send(ConnectionResetError(), After(ConnectionResetError()))       # the second try is the one that was taken
        self.assertEqual((reply.maybe, len(wire.asked)), (True, 1))
        for refused in ((400, {"ok": False}), (429, {"ok": False}), (429, b""), (403, b"<html>"), (200, {"ok": False}), TimeoutError()):
            self.assertIs(self.send(refused, refused)[0].maybe, False)

    def test_an_answer_that_never_comes(self):
        """The limit for the whole exchange ends the try, not an exception of the connection."""
        free = threading.Event()
        self.addCleanup(free.set)

        def hangs():
            free.wait(20)
            return TimeoutError()
        with mock.patch.object(T, "TIMEOUT", 0.3):
            reply, wire = self.send(After(hangs), GOOD)
        self.assertEqual((reply.why, reply.maybe, len(wire.asked), wire.answers), ("api.telegram.org: no reply in 0.3 s, it may be in the chat", True, 1, [GOOD]))

    def test_a_name_lookup_that_hangs_does_not_hold_the_program(self):
        """In a program of its own, which ends although the lookup does not."""
        program = ("import socket, time\nfrom tools import telegram as T\nsocket.getaddrinfo = lambda *a, **k: time.sleep(60)\nT.TIMEOUT, T.PAUSE = 0.3, 0\n"
                   f"print(T.send('{TOKEN}', '{CHAT}', 'x').why)")
        done = subprocess.run([sys.executable, "-B", "-c", program], cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "api.telegram.org: no reply in 0.3 s\n", ""))

    def test_when_telegram_asks_to_wait(self):
        asks = lambda n: (429, {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": n}})
        for n in (0, 3, 5):
            self.slept.clear()
            self.assertEqual((self.send(asks(n), GOOD)[0].ok, self.slept), (True, [n]))
        self.slept.clear()
        for n in (6, 3600, -1, True, "3", 2.5, None, 10 ** 30):
            reply, wire = self.send(asks(n), GOOD)
            self.assertEqual((reply.ok, reply.stop, len(wire.answers), self.slept, reply.why), (False, True, 1, [], "api.telegram.org: HTTP 429, Too Many Requests"))
        self.assertTrue(self.send(asks(1), asks(1))[0].stop)        # still so after the second try
        self.assertFalse(self.send((400, {"ok": False, "parameters": [1]}))[0].stop)

    def test_a_reply_that_does_not_end_is_left(self):
        """One that gives a byte now and then never times out on the socket. The limit holds for the whole exchange, and what connects too late sends nothing."""
        free = threading.Event()
        self.addCleanup(free.set)

        def hangs():
            free.wait(20)
            return GOOD
        with mock.patch.object(T, "TIMEOUT", 0.05):
            reply, wire = self.send(hangs, hangs)
        self.assertEqual((reply.ok, reply.why), (False, "api.telegram.org: no reply in 0.05 s"))
        self.assertEqual(wire.sock.shutdown.call_count, 2)
        free.set()
        for t in threading.enumerate():
            if t is not threading.current_thread() and t.daemon:
                t.join(5)
        self.assertEqual(wire.asked, [])

    def test_nothing_gets_out_of_it(self):
        with mock.patch.object(T, "_ask", side_effect=RuntimeError(TOKEN)):
            self.assertEqual(T.send(TOKEN, CHAT, "x").why, "api.telegram.org: an unexpected error, RuntimeError")
        with mock.patch.object(http.client, "HTTPSConnection", side_effect=OSError(TOKEN)):
            self.assertEqual(T.send(TOKEN, CHAT, "x").why, "api.telegram.org: the connection failed, OSError")


class Settings(Case):
    def test_what_counts_as_set(self):
        for env in ({}, {"TELEGRAM_BOT_TOKEN": TOKEN}, {"TELEGRAM_CHAT_ID": CHAT}, ENV | {"TELEGRAM_BOT_TOKEN": ""}, ENV | {"TELEGRAM_CHAT_ID": ""}, ENV | {"TELEGRAM_BOT_TOKEN": " \n"}, dict.fromkeys((*ENV, "TELEGRAM_THREAD_ID"), "")):
            self.assertEqual(T.from_environment(env), (None, "No bot is set up: the messages are only printed."))
        for thread, want in (("", None), (" 12\n", 12)):
            post, line = T.from_environment({"TELEGRAM_BOT_TOKEN": f" {TOKEN}\n", "TELEGRAM_CHAT_ID": f"{CHAT}\n", "TELEGRAM_THREAD_ID": thread})
            self.assertIsNone(line)
            self.clean(repr(post))
            reply, wire, _ = self.call(lambda: post("x"), GOOD)
            self.assertEqual((reply.ok, wire.asked[0][1], wire.asked[0][2]["chat_id"], wire.asked[0][2].get("message_thread_id")), (True, PATH, CHAT, want))

    def test_what_is_no_token(self):
        for bad in (TOKEN.replace(":", ""), f"bot{TOKEN}", f"{TOKEN}/x", TOKEN.replace("-", " "), f"{TOKEN}\n{TOKEN}", TOKEN.replace("_", "é"), "123:", "１２３:" + TOKEN[11:]):
            post, line = T.from_environment(ENV | {"TELEGRAM_BOT_TOKEN": bad})
            self.assertEqual((post, line), (None, f"TELEGRAM_BOT_TOKEN does not look like the token of a bot, so it counts as not set. {T.NO_BOT}"))

    def test_a_topic_that_is_no_number_posts_nothing(self):
        for bad in ("x", "-1", "1.5", "9" * 5000):
            post, line = T.from_environment(ENV | {"TELEGRAM_THREAD_ID": bad})
            self.assertEqual((post, line), (None, f"TELEGRAM_THREAD_ID is not the number of a topic, so nothing is posted. {T.NO_BOT}"))

    def test_the_sweep_looks_for_every_token_that_is_used(self):
        self.assertEqual(P.BOT_TOKEN.pattern.replace("(", "").replace(")", ""), T.TOKEN.pattern)
        self.assertTrue(P.USABLE.fullmatch(P.BOT_TOKEN.fullmatch(TOKEN)[1]))


class ByHand(Case):
    def test_test_post(self):
        code, wire, printed = self.call(lambda: T.main(["test-post"], ENV), GOOD)
        self.assertEqual((code, printed, wire.asked[0][1], wire.asked[0][2]["text"]), (0, "posted\n", PATH, "Test message from the Rosen reserve monitor."))
        code, _, printed = self.call(lambda: T.main(["test-post"], {}))
        self.assertEqual((code, printed), (1, f"{T.NO_BOT}\n"))

    def test_chats(self):
        group, channel = {"id": -1009990001112, "type": "supergroup", "title": "Group\nA"}, {"id": -1009990002223, "type": "channel", "title": "News"}
        updates = [{"message": {"text": "private words", "from": {"username": "somebody"}, "chat": group}}, {"channel_post": {"chat": channel}}, {"my_chat_member": {"chat": group}},
                   {"message": {"chat": {"id": 77, "type": "private", "first_name": "Somebody"}}}, {"edited_message": {"chat": {"id": 1}}}, None, {"message": None}, {"message": {"chat": {"id": "x"}}}]
        code, wire, printed = self.call(lambda: T.main(["chats"], ENV), (200, {"ok": True, "result": updates}))
        self.assertEqual((code, printed), (0, "-1009990001112 supergroup Group A\n-1009990002223 channel News\n77 private (no title)\n"))
        self.assertEqual([x[1:3] for x in wire.asked], [(f"/bot{TOKEN}/getUpdates", {})])
        code, _, printed = self.call(lambda: T.main(["chats"], ENV), (200, {"ok": True, "result": []}))
        self.assertEqual((code, printed.startswith("No chat was seen.")), (0, True))

    def test_chats_that_fail(self):
        for answer, why in (((401, {"ok": False, "description": f"Unauthorized {TOKEN}"}), "api.telegram.org: HTTP 401, Unauthorized (removed)"), (TimeoutError(PATH), "api.telegram.org: no reply in 20 s"),
                            ((200, {"ok": True, "result": 5}), "api.telegram.org: the answer does not have the right shape")):
            code, wire, printed = self.call(lambda: T.main(["chats"], ENV), answer)
            self.assertEqual((code, printed, wire.answers), (1, f"{why}\n", []))
        self.assertEqual(self.call(lambda: T.main(["chats"], {}))[::2], (1, "TELEGRAM_BOT_TOKEN is not set\n"))

    def test_a_token_on_the_command_line_is_not_taken_and_not_shown(self):
        for argv in ([], [TOKEN], ["test-post", TOKEN], ["chats", "--token", TOKEN], ["--help"]):
            code, _, printed = self.call(lambda: T.main(argv, ENV))
            self.assertEqual((code, printed), (2, f"{T.USAGE}\n"))

    def test_the_hourly_run_never_reads_the_chat(self):
        for name in ("tools/messages.py", "tools/publish_live.py", ".github/workflows/monitor.yml"):
            self.assertNotRegex((ROOT / name).read_text(), r"getUpdates|tools\.telegram|telegram\.(chats|main|_ask)")
        self.assertEqual((ROOT / "tools/telegram.py").read_text().count("getUpdates"), 1)


if __name__ == "__main__":
    unittest.main()
