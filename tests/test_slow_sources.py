"""The total limit of a request, and what is remembered of a bad source (readers/_http.py). Real servers of this test on 127.0.0.1; the limits are
fractions of a second here."""
import collections
import contextlib
import http.server
import io
import json
import os
import pathlib
import random
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from checks import reserves as R  # noqa: E402
from readers import BadReply, SourceError, _http, batch, binance, bitcoin, deposits, firo, handshake  # noqa: E402

LIMIT = 0.3         # stands for the 60 seconds of a whole exchange
GIVES_UP = 1        # seconds after which a bad server of this test ends the connection itself, so that no fault here can hang for long
REAL, SILENCE = _http.TOTAL_LIMIT, _http.TIMEOUT
ADDRESS = "an-invented-address"
OK = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n"


class Server:
    """Answers each connection with answer(connection, path, number of the request). `asked` has the paths."""

    def __init__(self, answer):
        self.answer, self.asked, self.over = answer, [], threading.Event()
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            threading.Thread(target=self.one, args=(connection,), daemon=True).start()

    def one(self, connection):
        with connection, contextlib.suppress(OSError):
            connection.settimeout(10)
            head = b""
            while b"\r\n\r\n" not in head:
                got = connection.recv(4096)
                if not got:
                    return
                head += got
            self.asked.append(head.split()[1].decode())
            self.answer(self, connection, self.asked[-1], len(self.asked))

    def close(self):
        self.over.set()
        with contextlib.suppress(OSError):
            self.socket.shutdown(socket.SHUT_RDWR)
        self.socket.close()

    def rest(self, seconds):
        """Waits, but not longer than the test. False: the test is over."""
        return not self.over.wait(seconds)


def good(doc):
    """doc: what is sent as JSON, or a function of the path that gives it."""
    def answer(server, connection, path, n):
        body = json.dumps(doc(path) if callable(doc) else doc).encode()
        connection.sendall(OK % len(body) + body)
    return answer


def status(code, body=b"no"):
    return lambda server, connection, path, n: connection.sendall(b"HTTP/1.1 %d X\r\nContent-Length: %d\r\n\r\n" % (code, len(body)) + body)


def trickles(server, connection, path, n):
    """The reply comes a byte at a time and does not end within the limit."""
    connection.sendall(OK % 100000)
    for _ in range(int(GIVES_UP / LIMIT * 12)):
        if not server.rest(LIMIT / 12):
            return
        connection.sendall(b" ")


def trickles_headers(server, connection, path, n):
    connection.sendall(b"HTTP/1.1 200 OK\r\nX: ")
    for _ in range(int(GIVES_UP / LIMIT * 12)):
        if not server.rest(LIMIT / 12):
            return
        connection.sendall(b"x")


def hangs(server, connection, path, n):
    server.rest(GIVES_UP)


def stalls(server, connection, path, n):
    """Half of the body late in the limit, then nothing."""
    connection.sendall(OK % 10)
    server.rest(LIMIT * 0.7)
    connection.sendall(b"[1, 2")
    server.rest(GIVES_UP)


def by_turns(*answers):
    """answers in turn, the last one for ever."""
    return lambda server, connection, path, n: answers[min(n, len(answers)) - 1](server, connection, path, n)


class Case(unittest.TestCase):
    def setUp(self):
        self.names, self.clock = {}, time.monotonic()
        real = socket.getaddrinfo

        def look_up(host, port, *more, **kw):
            """The hosts of self.names are servers of this test. No other name is looked up."""
            if host in self.names:
                return real("127.0.0.1", self.names[host], *more, **kw)
            if host != "127.0.0.1":
                raise socket.gaierror(-2, "Name or service not known")
            return real(host, port, *more, **kw)
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        for p in (mock.patch.multiple(_http, TOTAL_LIMIT=LIMIT, TIMEOUT=5 * LIMIT, MIN_INTERVAL=0, BACKOFF=(0.005,)), mock.patch.object(socket, "getaddrinfo", look_up),
                  mock.patch.dict(_http.SLOW_HOSTS, clear=True), mock.patch.dict(os.environ, env, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def server(self, answer, name=None):
        server = Server(answer)
        self.addCleanup(server.close)
        if name:
            self.names[name] = server.port
        server.url = f"http://{name or f'127.0.0.1:{server.port}'}"
        return server

    def refusing(self, name=None):
        """A port where nobody listens."""
        with socket.create_server(("127.0.0.1", 0)) as s:
            port = s.getsockname()[1]
        if name:
            self.names[name] = port
        return f"http://{name or f'127.0.0.1:{port}'}"

    def ask(self, *urls, **kw):
        """The reply, or the text of the error."""
        try:
            return _http.fetch(list(urls), lambda d: d, **kw)
        except (SourceError, BadReply) as e:
            return f"{type(e).__name__}: {e}"

    def limits(self, start, times=1.0):
        """It took so many times the limit, and not much more."""
        took = (time.monotonic() - start) / LIMIT
        self.assertTrue(times * 0.95 <= took < times + 0.35, f"{took:.2f} times the limit, not {times}")


class Limit(Case):
    """The total limit of one try. A silent source has five times the total limit here: what ends a request is the total limit alone."""

    def test_the_real_limits(self):
        self.assertEqual((REAL, SILENCE, _http.SET_ASIDE_AFTER), (60, 45, 2))

    def test_no_reply_is_waited_for_longer_than_the_limit(self):
        for answer in (trickles, trickles_headers, hangs, stalls):
            with self.subTest(answer.__name__):
                _http.forget()
                server, start = self.server(answer), time.monotonic()
                with self.assertRaisesRegex(_http.TooSlow, f"^no whole reply within {LIMIT} s$"):
                    _http._transport(server.url + "/secret?key=SECRET", None, {}, _http.TIMEOUT)
                self.limits(start)
                self.assertEqual(dict(_http._waited["this machine"].failed), {"too slow": 1})
                self.assertRegex(_http.what_it_waited_for(), r"^It was not waiting for any host\. Most time: this machine 0 s, 1 try too slow$")
                self.assertEqual(server.asked, ["/secret?key=SECRET"])

    def test_the_body_of_an_error_and_a_connection_that_is_not_taken(self):
        def slow_error(server, connection, path, n):
            connection.sendall(b"HTTP/1.1 503 X\r\nContent-Length: 10\r\n\r\nbusy")
            server.rest(GIVES_UP)
        full = socket.create_server(("127.0.0.1", 0), backlog=0)
        self.addCleanup(full.close)
        waiting = [socket.socket() for _ in range(3)]       # they fill the queue, so that the next one gets no answer
        for s in waiting:
            self.addCleanup(s.close)
            s.setblocking(False)
            s.connect_ex(full.getsockname())
        for url in (self.server(slow_error).url, f"http://127.0.0.1:{full.getsockname()[1]}"):
            start = time.monotonic()
            with self.assertRaises(_http.TooSlow):
                _http._transport(url, None, {}, _http.TIMEOUT)
            self.limits(start)

    def test_a_redirect_does_not_start_the_time_again(self):
        def passes_on(server, connection, path, n):
            server.rest(LIMIT * 0.6)
            connection.sendall(b"HTTP/1.1 302 X\r\nLocation: http://b.example/x\r\nContent-Length: 0\r\n\r\n")
        a, b = self.server(passes_on, "a.example"), self.server(hangs, "b.example")
        start = time.monotonic()
        with self.assertRaises(_http.TooSlow):
            _http._transport(a.url, None, {}, _http.TIMEOUT)
        self.limits(start)
        self.assertEqual(len(b.asked), 1)

    def test_a_request_that_the_server_does_not_read(self):
        """The time of sending is under the limit too: `hangs` takes the headers and leaves the rest."""
        start = time.monotonic()
        with self.assertRaisesRegex(_http.TooSlow, "^no whole reply within"):
            _http._transport(self.server(hangs).url, b"x" * 30_000_000, {}, _http.TIMEOUT)
        self.limits(start)

    def test_the_next_address_of_a_host_is_tried(self):
        dead, there = int(self.refusing().rpartition(":")[2]), self.server(good([1]))

        def two(host, port, *more, **kw):
            self.assertEqual(host, "two.example")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", p)) for p in (dead, there.port)]
        with mock.patch.object(socket, "getaddrinfo", two):
            self.assertEqual(self.ask("http://two.example/x", tries=1), [1])
        self.assertEqual(there.asked, ["/x"])

    def test_a_silent_source_still_ends_after_the_shorter_time(self):
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            _http._transport(self.server(hangs).url, None, {}, LIMIT / 3)
        self.limits(start, 1 / 3)
        self.assertEqual(dict(_http._waited["this machine"].failed), {"TimeoutError": 1})

    def test_a_reply_within_the_limit_is_whole(self):
        def in_parts(server, connection, path, n):
            body = json.dumps(list(range(20000))).encode()
            connection.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
            for i in range(0, len(body), 30000):
                part = body[i:i + 30000]
                connection.sendall(b"%x\r\n" % len(part) + part + b"\r\n")
                server.rest(LIMIT / 20)
            connection.sendall(b"0\r\n\r\n")
        self.assertEqual(self.ask(self.server(in_parts).url), list(range(20000)))
        self.assertEqual(self.ask(self.server(good([1])).url, body={"x": "y" * 100000}), [1])

    def test_the_binance_key_is_in_no_message_of_a_slow_request(self):
        """NodeReal and the further sources of a receipt do not go through `fetch`. The limit holds there too; here it ends a TLS handshake."""
        self.server(hangs, binance.HOST)
        start = time.monotonic()
        with self.assertRaises(SourceError) as e:
            binance._ask("SECRETKEY", "eth_blockNumber", [], collections.Counter())
        self.limits(start)
        self.assertEqual(str(e.exception), f"{binance.HOST}: eth_blockNumber: TooSlow")
        self.assertTrue(R.unanswered(e.exception))       # checks/reserves.py reads that history again, as after any call without an answer
        self.assertNotIn("SECRET", _http.what_it_waited_for())
        self.assertIsNone(_http.source_state(binance.HOST)[1])

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
    def test_https(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cert, key = f"{folder.name}/cert", f"{folder.name}/key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
                        "-subj", "/CN=a.example", "-addext", "subjectAltName=DNS:a.example"], check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)

        def over_tls(answer):
            class Tls(Server):
                def one(self, connection):
                    with contextlib.suppress(OSError):
                        super().one(tls.wrap_socket(connection, server_side=True))
            server = Tls(answer)
            self.addCleanup(server.close)
            return server
        tunnels = []

        def proxy(server, connection, path, n):
            """CONNECT: the first one is passed on, the second one gets its answer a byte at a time."""
            tunnels.append(path)
            if n > 1:
                return trickles_headers(server, connection, path, n)
            with socket.create_connection(("127.0.0.1", self.names["a.example"])) as far:
                connection.sendall(b"HTTP/1.1 200 OK\r\n\r\n")

                def pump(a, b):
                    with contextlib.suppress(OSError):
                        while data := a.recv(4096):
                            b.sendall(data)
                        b.shutdown(socket.SHUT_WR)
                back = threading.Thread(target=pump, args=(far, connection), daemon=True)
                back.start()
                pump(connection, far)
                back.join(5)
        self.addCleanup(_http._tls.cache_clear)
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": cert}):
            _http._tls.cache_clear()
            self.names["a.example"] = over_tls(good({"x": 1})).port
            self.assertEqual(self.ask("https://a.example/a"), {"x": 1})
            self.names["b.example"] = self.names["a.example"]       # a trusted certificate of another name
            self.assertIn("CERTIFICATE_VERIFY_FAILED", self.ask("https://b.example/a", tries=1))
            with mock.patch.dict(os.environ, {"https_proxy": self.server(proxy).url}):
                self.assertEqual(self.ask("https://a.example/a"), {"x": 1})
                start = time.monotonic()
                self.assertIn("a.example: TooSlow: no whole reply within", self.ask("https://a.example/a", tries=1))
                self.limits(start)
            self.assertEqual(tunnels, ["a.example:443"] * 2)
            self.names["a.example"], start = over_tls(trickles).port, time.monotonic()
            self.assertIn("TooSlow", self.ask("https://a.example/a", tries=1))
            self.limits(start)
            # a certificate that is not trusted is still refused
            _http.forget()
        _http._tls.cache_clear()
        self.names["a.example"] = over_tls(good({"x": 1})).port
        self.assertIn("CERTIFICATE_VERIFY_FAILED", self.ask("https://a.example/a", tries=1))


class Remembered(unittest.TestCase):
    """What is remembered of a source. Each request takes the next answer of its host: an exception, a status, or the text of a reply."""

    def setUp(self):
        self.answers, self.asked = collections.defaultdict(list), []
        for p in (mock.patch.object(_http, "_transport", self.transport), mock.patch.object(_http, "_sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)

    def transport(self, url, body, headers, timeout):
        host = urllib.parse.urlsplit(url).netloc.rpartition("@")[2]
        self.asked.append(host)
        x = self.answers[host].pop(0) if self.answers[host] else "1"
        if isinstance(x, Exception):
            raise x
        return (x, b"no") if isinstance(x, int) else (200, x.encode())

    def ask(self, *hosts, **kw):
        """(what came of it, the hosts that were asked)"""
        self.asked = []
        try:
            got = _http.fetch([f"https://user:SECRET@{h}/v1/SECRET?key=SECRET" for h in hosts], lambda d: _http.to_int(d), **kw)
        except (SourceError, BadReply) as e:
            got = f"{type(e).__name__}: {e}"
            self.assertNotIn("SECRET", got)
        self.assertNotIn("SECRET", _http.what_it_waited_for())
        return got, " ".join(self.asked)

    SLOW, DOWN, BAD = TimeoutError("timed out"), ConnectionRefusedError("refused"), "<html>"

    def test_the_request_in_hand_goes_on_and_the_later_ones_begin_elsewhere(self):
        self.answers["a"] = [self.SLOW, self.DOWN]
        self.assertEqual(self.ask("a", "b"), (1, "a a b"))
        self.assertEqual(_http.source_state("a"), (False, "set aside: 2 failed tries (1 too slow, 1 ConnectionRefusedError)"))
        self.assertEqual(self.ask("a", "b"), (1, "b"))
        self.answers["b"] = [503] * 2
        self.assertEqual(self.ask("a", "b"), (1, "b b a"))
        self.assertEqual(self.ask("a", "b"), (1, "a"))       # both are set aside now: in the order given

    def test_a_source_set_aside_gets_one_try_where_there_is_another(self):
        for x, said in ((self.DOWN, "SourceError: a: ConnectionRefusedError: refused"), (503, "SourceError: a: HTTP 503"), (429, "SourceError: a: HTTP 429"), (self.BAD, "BadReply: a: HTML reply")):
            with self.subTest(x):
                _http.forget()
                self.answers["a"], self.answers["b"] = [500, self.DOWN], []
                self.ask("a", "b")
                self.answers["a"], self.answers["b"] = [x] * 10, [404] * 2
                for _ in range(2):      # fast failures never end it, and it is not asked once more when b has failed too
                    got, asked = self.ask("a", "b")
                    self.assertEqual((got.rpartition("; ")[2], asked), (said.partition(": ")[2], "b a"))

    def test_a_stumble_heals(self):
        self.answers["a"], self.answers["b"] = [500, self.DOWN], [404]
        self.assertEqual(self.ask("a", "b"), (1, "a a b a"))        # b failed too: a is asked once more, and is good again
        self.assertEqual(_http.source_state("a"), (True, None))
        self.answers["a"], self.answers["b"] = [500, self.DOWN], ["1", 404]
        self.assertEqual(self.ask("a", "b"), (1, "a a b"))
        self.assertEqual(_http.source_state("a")[1], "set aside: 2 failed tries (1 HTTP 500, 1 ConnectionRefusedError)")
        self.assertEqual(self.ask("a", "b"), (1, "b a"))
        self.assertEqual(_http.source_state("a"), (True, None))
        self.answers["a"] = [500]
        self.assertEqual(self.ask("a", "b"), (1, "a a"))             # its place, its tries and a count from zero

    def test_a_source_that_was_too_slow_does_not_heal(self):
        for first in ([self.SLOW, self.DOWN], [self.SLOW, "1", 503, 503]):      # also when that was earlier in the step
            with self.subTest(first):
                _http.forget()
                self.answers["a"] = list(first)
                while self.answers["a"]:
                    self.ask("a", "b")
                self.answers["b"] = [404]
                self.assertEqual(self.ask("a", "b"), (1, "b a"))
                self.assertRegex(_http.source_state("a")[1], "^set aside: 2 ")
                self.assertEqual(self.ask("a", "b"), (1, "b"))

    def test_too_slow_once_more_and_it_is_not_asked_where_there_is_another(self):
        for first in ([self.SLOW] * 2, [503, self.DOWN], [_http.TooSlow("x"), urllib.error.URLError(self.SLOW)]):
            with self.subTest(first):
                _http.forget()
                self.answers["a"], self.answers["b"] = [*first, self.SLOW], ["1", 404, 404]
                self.assertEqual([self.ask("a", "b")[1] for _ in range(2)], ["a a b", "b a"])      # too slow now, so not once more
                said, asked = self.ask("a", "b")
                self.assertRegex(said, r"; a: not asked again in this step: 3 (tries too slow|failed tries \(1 HTTP 503, 1 ConnectionRefusedError\))$")
                self.assertEqual(asked, "b")
                self.answers["b"] = [self.DOWN] * 2          # a source that is not asked is none that can take over
                self.assertEqual(self.ask("b", "a"), (1, "b b b"))
                self.assertEqual(self.ask("a"), (1, "a"))    # a question that has no other source is still asked

    def test_a_source_that_was_left_early_is_asked_once_more_when_all_have_failed(self):
        for bad in (404, 429, self.BAD, self.DOWN):
            with self.subTest(bad):
                _http.forget()
                self.answers["a"], self.answers["b"] = [503, 503], [bad] * 4
                got, asked = self.ask("a", "b")
                self.assertEqual((got, asked.replace(" b", "")), (1, "a a a"))
        # with all its tries, and only once in a question. One error for each source, the last one
        _http.forget()
        self.answers["a"], self.answers["b"] = [503] * 5 + [self.DOWN], [404]
        self.assertEqual(self.ask("a", "b"), ("SourceError: a: ConnectionRefusedError: refused; b: HTTP 404: b'no'", "a a b a a a a"))
        # not one that was given one try, though it is set aside only for fast failures
        self.answers["a"], self.answers["b"] = [503] * 5, [404]
        self.assertEqual(self.ask("a", "b"), ("SourceError: b: HTTP 404: b'no'; a: HTTP 503", "b a"))
        # not one that had all its tries, or was refused, or was ever too slow
        for first, asked in (([503, "1", 503, 429, 429, 429], "a a a a b"), ([404], "a b"), ([self.BAD] * 2, "a a b"), ([503, self.BAD, "1", 503, self.BAD], "a a b"),
                             ([self.SLOW, 503], "a a b"), ([self.SLOW, "1", 503, 503], "a a b")):
            with self.subTest(first):
                _http.forget()
                self.answers["a"], self.answers["b"] = list(first), []
                while "1" in self.answers["a"]:
                    self.ask("a", "b")
                self.answers["b"] = [404]
                self.assertEqual(self.ask("a", "b")[1], asked)
        # and not where the caller has other sources: it asks once more itself
        _http.forget()
        self.answers["a"] = [503] * 2
        self.assertEqual(self.ask("a", others=_http.MORE), ("SourceError: a: HTTP 503", "a a"))

    def test_a_source_that_only_answers_429_is_asked_last_and_once(self):
        self.answers["a"], self.answers["b"] = [self.SLOW, 503], [429] * 6
        self.assertEqual(self.ask("a", "b"), ("SourceError: a: HTTP 503; b: HTTP 429", "a a b b b b"))
        self.assertEqual(_http.source_state("b"), (False, "set aside: 4 tries HTTP 429"))
        self.assertEqual([self.ask("a", "b") for _ in range(3)], [(1, "a")] * 3)       # not b first, with four tries for each question
        self.assertEqual(self.ask("b", "c"), (1, "c"))
        self.answers["c"] = [404] * 3
        self.assertEqual([self.ask("c", "b") for _ in range(3)], [("SourceError: c: HTTP 404: b'no'; b: HTTP 429", "c b")] * 2 + [(1, "c b")])      # one try, and good at last
        self.assertEqual(_http.source_state("b"), (True, None))
        # not after another failure among them, not where there is no other source, and not where no source is ever set aside
        for tries, hosts, after in (([429, 503, 429, 429], "ab", 2), ([429] * 4, "a", 2), ([429] * 4, "ab", None)):
            _http.forget()
            self.answers["a"] = list(tries)
            with mock.patch.object(_http, "SET_ASIDE_AFTER", after):
                self.assertEqual(self.ask(*hosts)[1][:7], "a a a a")
            self.assertIsNone(_http.source_state("a")[1])

    def test_the_only_source_is_always_asked(self):
        """With all its tries and pauses, whatever is remembered of it."""
        usual = [mock.call(s) for s in _http.BACKOFF[:3]]
        for state in ({}, {"set_aside": "x"}, {"set_aside": "x", "slow": True}, {"set_aside": "x", "slow": True, "not_asked": "x"}):
            for bad in (self.SLOW, self.DOWN, 503, 429):
                with self.subTest(bad, **state):
                    _http.forget()
                    _http.set_memory({"a": state})
                    self.answers["a"] = [bad] * 7
                    with mock.patch.object(_http, "_sleep") as slept, mock.patch.object(_http, "_pace"):
                        self.assertRegex(self.ask("a")[0], "^SourceError: a: (TimeoutError|ConnectionRefusedError|HTTP 503|HTTP 429)")
                        self.assertEqual((self.asked, slept.mock_calls), (["a"] * 4, usual))
                        self.assertEqual(self.ask("a"), (1, "a a a a"))
                        self.assertEqual(slept.mock_calls, usual * 2)

    def test_one_source_for_two_kinds_of_question(self):
        """What it fails at alone does not leave it out where there is another, before it is too slow there too; and the other way round."""
        self.answers["a"] = [self.SLOW] * 12
        self.assertEqual([self.ask("a")[1] for _ in range(3)], ["a a a a"] * 3)
        self.assertEqual(_http.source_state("a"), (False, "set aside: 12 tries too slow"))
        self.answers["b"], self.answers["a"] = [404] * 3, [self.SLOW]
        self.assertEqual([self.ask("a", "b")[1] for _ in range(2)], ["b a", "b"])
        self.assertEqual(self.ask("a"), (1, "a"))
        self.assertEqual(self.ask("a", "b")[1], "b")

    def test_a_try_that_took_long_is_too_slow_whatever_ended_it(self):
        at = [0.0]

        def takes(seconds, x):
            def transport(*a):
                at[0] += seconds
                return self.transport(*a)
            self.answers["a"] = [x]
            with mock.patch.object(_http, "_clock", lambda: at[0]), mock.patch.object(_http, "_transport", transport):
                self.ask("a", tries=1)
        for x in (504, ConnectionResetError("reset")):
            for seconds, words in ((_http.TIMEOUT, "2 tries too slow"), (_http.TIMEOUT - 1, "2 failed tries (" + ("HTTP 504" if x == 504 else "ConnectionResetError") + ")")):
                with self.subTest(x, seconds=seconds):
                    _http.forget()
                    takes(seconds, x), takes(seconds, x)
                    self.assertEqual(_http.source_state("a")[1], f"set aside: {words}")
        _http.forget()
        for x in (429, 404, self.BAD):
            takes(_http.TIMEOUT, x), takes(_http.TIMEOUT, x)
        self.assertEqual(_http.source_state("a"), (False, None))

    def test_the_only_source_fails_three_tries_in_ten(self):
        """200 requests, with the same answers under the rule and without it."""
        def lost(after, bad):
            _http.forget()
            chance, failed = random.Random(7), 0
            self.answers["a"] = [bad if chance.random() < 0.3 else "1" for _ in range(900)]
            with mock.patch.object(_http, "SET_ASIDE_AFTER", after):
                for _ in range(200):
                    failed += self.ask("a")[0] != 1
            return failed
        for bad in (503, self.SLOW):
            new, plain = lost(2, bad), lost(None, bad)
            if os.environ.get("SHOW_COSTS"):
                print(f"\ng: {bad!r}: {new} of 200 requests fail, {plain} with {_http.TRIES} plain tries", file=sys.stderr)
            self.assertEqual((new, plain), (6, 6))

    def test_what_does_not_count(self):
        for x in (429, self.BAD, "{}", 404):
            with self.subTest(x):
                _http.forget()
                self.answers["a"] = [x] * 40
                for _ in range(8):
                    self.ask("a")
                self.assertEqual(_http.source_state("a"), (False, None))
        # between two failures it does not set the count back either
        for x in (429, self.BAD):
            _http.forget()
            self.answers["a"] = [self.DOWN, x, self.DOWN]
            self.ask("a", tries=1), self.ask("a", tries=1), self.ask("a", tries=1)
            self.assertEqual(_http.source_state("a")[1], "set aside: 2 failed tries (ConnectionRefusedError)")

    def test_a_good_reply_sets_the_count_back(self):
        self.answers["a"] = [self.SLOW, "1"] * 40
        self.assertEqual({self.ask("a") for _ in range(40)}, {(1, "a a")})
        self.assertEqual(_http.source_state("a"), (True, None))

    def test_two_ports_of_one_host_are_two_sources(self):
        one, two = "127.0.0.1:1001", "127.0.0.1:1002"
        self.answers[one] = [self.SLOW] * 3
        self.assertEqual([self.ask(one, two) for _ in range(2)], [(1, f"{one} {one} {two}"), (1, two)])
        self.answers[two] = [404] * 2
        self.ask(one, two)
        said, asked = self.ask(one, two)
        self.assertEqual((said, asked), ("SourceError: 127.0.0.1: HTTP 404: b'no'; 127.0.0.1: not asked again in this step: 3 tries too slow", two))
        self.assertNotIn("100", _http.what_it_waited_for())
        self.answers["127.0.0.1:1002"] = [503] * 4
        self.assertEqual(self.ask("127.0.0.1:1002")[0], "SourceError: 127.0.0.1: HTTP 503")

    def test_what_a_step_that_is_stopped_says_of_them(self):
        self.answers["a.example:8443"], self.answers["b.example"] = [self.SLOW] * 2, [self.SLOW] * 3
        self.answers["c"] = [404] * 2
        self.ask("a.example:8443"), self.ask("b.example", "c"), self.ask("b.example", "c")
        self.assertRegex(_http.what_it_waited_for(), r"\. Out of turn: a\.example \(set aside: 2 tries too slow\); b\.example \(not asked again: 3 tries too slow\)$")
        _http.forget()
        self.assertEqual(_http.what_it_waited_for(), "It was not waiting for any host")

    def test_what_is_remembered_can_be_saved(self):
        self.answers["a"], self.answers["b"] = [self.SLOW] * 2, [self.DOWN]
        self.ask("a"), self.ask("b", tries=1)
        saved = json.loads(json.dumps(_http.memory()))
        _http.forget()
        _http.set_memory(saved)
        self.assertEqual(_http.memory(), saved)
        self.answers["b"] = [self.DOWN]
        self.assertEqual(self.ask("a", "b", "c"), (1, "b c"))        # its second in a row

    def test_a_test_begins_with_nothing_remembered(self):
        inner = type(self)("ask")
        self.answers["a"] = [self.SLOW] * 3
        self.ask("a")
        inner._testMethodName = "assertTrue"
        inner.assertTrue = lambda: self.assertEqual((_http.memory(), _http._waited, _http._last_call), ({}, {}, {}))
        result = unittest.TestResult()
        inner.run(result)
        self.assertEqual((result.testsRun, result.errors, result.failures), (1, [], []))


def transactions(path):
    """The answers of a Bitcoin source about an address without transactions."""
    return [] if "/txs" in path else {"address": path.rsplit("/", 1)[1], "chain_stats": {"funded_txo_sum": 5, "spent_txo_sum": 2, "tx_count": 0}, "mempool_stats": {"tx_count": 0}}


class Steps(Case):
    """A whole step with each kind of bad source: what is asked, and how much time it costs, in limits of one request (a minute at the real limit)."""
    ROUNDS = 3

    def bitcoin_step(self, first, second):
        """Histories and balances of two wallets, read ROUNDS times -> (results, times the limit it took)."""
        api = lambda x: (x if isinstance(x, str) else x.url) + "/api"
        out, start = [], time.monotonic()
        with mock.patch.object(bitcoin, "APIS", (api(first), api(second))):
            for _ in range(self.ROUNDS):
                for read in (lambda a: bitcoin.spends(a, 0), bitcoin.native_balance):
                    for wallet in ("one", "two"):
                        try:
                            out.append(read(wallet))
                        except SourceError as e:
                            out.append(str(e))
        return out, (time.monotonic() - start) / LIMIT

    def cost(self, name, requests, took):
        if os.environ.get("SHOW_COSTS"):
            print(f"\n{name}: {requests}, {took:.2f} limits, {took * REAL:.0f} s at the real limit", file=sys.stderr)

    GOOD = [[], [], 3, 3] * ROUNDS

    def test_the_first_trickles_and_the_second_is_good(self):
        first, second = self.server(trickles, "mempool.space"), self.server(good(transactions), "blockstream.info")
        got, took = self.bitcoin_step(first, second)
        self.cost("a", (len(first.asked), len(second.asked)), took)
        self.assertEqual((got, len(first.asked), len(second.asked)), (self.GOOD, 2, self.ROUNDS * 2 * 4))      # three requests a history, one a balance
        self.assertTrue(1.9 < took < 3, took)
        self.assertEqual(R.chain_sources()["bitcoin"], "blockstream.info (mempool.space set aside: 2 tries too slow)")

    def test_the_first_refuses_and_the_second_is_good(self):
        first, second = self.refusing("mempool.space"), self.server(good(transactions), "blockstream.info")
        got, took = self.bitcoin_step(first, second)
        tries = _http._waited["mempool.space"].failed.total()
        self.cost("b", (tries, len(second.asked)), took)
        self.assertEqual((got, tries, len(second.asked)), (self.GOOD, 2, self.ROUNDS * 2 * 4))
        self.assertLess(took, 1)
        self.assertEqual(R.chain_sources()["bitcoin"], "blockstream.info (mempool.space set aside: 2 failed tries (ConnectionRefusedError))")

    def test_both_trickle(self):
        first, second = self.server(trickles, "mempool.space"), self.server(trickles, "blockstream.info")
        got, took = self.bitcoin_step(first, second)
        self.cost("c", (len(first.asked), len(second.asked)), took)
        self.assertEqual((len(first.asked), len(second.asked)), (3, 3))
        self.assertTrue(5.7 < took < 8, took)
        self.assertEqual(got[-1], "mempool.space: not asked again in this step: 3 tries too slow; blockstream.info: not asked again in this step: 3 tries too slow")
        self.assertEqual(R.chain_sources()["bitcoin"], "mempool.space or blockstream.info, none answered (mempool.space not asked again: 3 tries too slow; "
                                                       "blockstream.info not asked again: 3 tries too slow)")

    def test_the_only_source_trickles(self):
        limit = LIMIT / 6
        with mock.patch.object(_http, "TOTAL_LIMIT", limit):
            server, start = self.server(trickles), time.monotonic()
            got = [self.ask(server.url) for _ in range(20)]
            took = (time.monotonic() - start) / limit
        self.cost("d", len(server.asked), took)
        self.assertEqual((len(server.asked), set(got)), (80, {f"SourceError: 127.0.0.1: TooSlow: no whole reply within {limit:g} s"}))
        self.assertTrue(79 < took < 95, took)

    def test_the_only_source_fails_twice_and_is_good_again(self):
        server, start = self.server(by_turns(status(503), status(503), good([1]))), time.monotonic()
        got = [self.ask(server.url) for _ in range(20)]
        took = (time.monotonic() - start) / LIMIT
        self.cost("e", len(server.asked), took)
        self.assertEqual((got, len(server.asked)), ([[1]] * 20, 22))
        self.assertLess(took, 1)
        self.assertEqual(_http.source_state(f"127.0.0.1:{server.port}"), (True, None))      # it stumbled, and has its usual tries again

    def test_every_other_reply_is_good(self):
        for bad in (status(503), lambda server, connection, path, n: server.rest(0.001)):      # the second one hangs up
            server, other = self.server(lambda s, c, p, n: (bad if n % 2 else good([1]))(s, c, p, n)), self.server(good([2]))
            start = time.monotonic()
            got = [self.ask(server.url, other.url) for _ in range(40)]
            self.cost("f", len(server.asked), (time.monotonic() - start) / LIMIT)
            self.assertEqual((got, len(server.asked), other.asked), ([[1]] * 40, 80, []))
            self.assertIsNone(_http.source_state(f"127.0.0.1:{server.port}")[1])

    def test_the_other_readers_with_two_sources(self):
        balance = lambda path: "7" if "/addr/" in path else 0.00000007
        a, b = self.server(trickles, "explorer.firo.org"), self.server(good(balance), "chainz.cryptoid.info")
        with mock.patch.multiple(firo, INSIGHT=a.url, CHAINZ=b.url):
            self.assertEqual([firo.native_balance("x") for _ in range(4)], [7] * 4)
            self.assertEqual((len(a.asked), len(b.asked)), (2, 4))
            _http._source(a.url).not_asked = "x"        # left out for the balance, still asked for the history, which only it has
            self.assertEqual(firo.native_balance("x"), 7)
            with self.assertRaisesRegex(SourceError, "TooSlow"):
                firo.spends("x", 0)
            self.assertEqual((len(a.asked), len(b.asked)), (6, 5))
            _http._source(a.url).not_asked = None

        def coins(path):
            coin = {"hash": "h", "index": 0, "value": 7, "height": 5, "address": "x"}
            return [coin] if "/coin/" in path else [{"hash": "h", "height": 5, "time": 9, "fee": 0, "inputs": [], "outputs": [{"address": "x", "value": 7}]}]
        a, b = self.server(trickles, "hsd.ergexplorer.com"), self.server(good(coins), "hsd.hns.au")
        apis = a.url, b.url
        with mock.patch.object(handshake, "APIS", apis), mock.patch.object(handshake._coins, "__defaults__", (apis, False)), \
                mock.patch.object(handshake._history, "__defaults__", (apis, False, False)):
            self.assertEqual([(handshake.native_balance("x"), handshake.spends("x", 0)) for _ in range(4)], [(7, [])] * 4)
        self.assertEqual((len(a.asked), len(b.asked)), (2, 16))
        self.assertEqual({k: v for k, v in R.chain_sources().items() if k in ("firo", "handshake", "bitcoin", "doge")}, {
            "firo": "chainz.cryptoid.info (explorer.firo.org set aside: 6 tries too slow)", "handshake": "hsd.hns.au (hsd.ergexplorer.com set aside: 2 tries too slow)",
            "bitcoin": "mempool.space or blockstream.info, none answered", "doge": "api.blockcypher.com"})

    def test_a_binance_node_that_is_too_slow_is_still_asked(self):
        """The first public node also gives the balances, and nobody else does. A look-up has its own two tries, and NodeReal stands in there."""
        node = self.server(trickles, "bsc-rpc.publicnode.com")
        rpc = binance.Rpc("binance", node.url, "bnb")
        self.assertEqual(binance._look_up(rpc, ["0x1"]), ({}, "no answer"))
        self.assertEqual(len(node.asked), 2)
        with self.assertRaises(SourceError):
            batch._evm_balances(rpc, ["0x" + "1" * 40], [])
        self.assertEqual((len(node.asked), binance._look_up(rpc, ["0x1"]), len(node.asked)), (6, ({}, "no answer"), 8))

    def handshake_of(self, a, b):
        p = mock.patch.object(handshake, "APIS", (a.url, b.url))
        q = mock.patch.object(handshake._coins, "__defaults__", ((a.url, b.url), 0))
        r = mock.patch.object(handshake._history, "__defaults__", ((a.url, b.url), False, 0))
        for x in (p, q, r):
            x.start()
            self.addCleanup(x.stop)

    LEFT_OUT = {"failed": {"too slow": 3}, "set_aside": "3 tries too slow", "not_asked": "3 tries too slow", "slow": True}

    def test_that_an_address_is_empty_needs_every_source(self):
        """Neither source can take over for the other there, so one that was left out is asked all the same."""
        good_again = by_turns(status(503), status(503), status(503), good([]))
        for first, want, asked in ((good([]), 0, 2), (good_again, 0, 5), (status(503), "HTTP 503", 4)):
            for left_out in (0, 1):         # the first source or the second one
                with self.subTest(want=want, asked=asked, left_out=left_out):
                    a, b = self.server(first), self.server(good([]))
                    self.handshake_of(*((a, b) if not left_out else (b, a)))
                    _http.set_memory({a.url.split("/")[2]: self.LEFT_OUT})
                    if want == 0:
                        self.assertEqual(handshake.native_balance("x"), 0)
                    else:
                        with self.assertRaisesRegex(SourceError, want):
                            handshake.native_balance("x")
                    self.assertEqual((len(a.asked), len(b.asked)), (asked, 2))
                    a.close(), b.close()

    def test_a_source_that_is_cut_short_in_the_question_itself_is_asked_again(self):
        a, b = self.server(by_turns(*[status(503)] * 4, good([]))), self.server(good([]))
        self.handshake_of(a, b)
        self.assertEqual(handshake.native_balance("x"), 0)
        self.assertEqual((len(a.asked), len(b.asked)), (6, 2))     # two tries, then all it needs
        # what is no failure of the source is not asked for once more
        for x, tries in ((status(404), 1), (status(429), 4)):
            _http.forget()
            a = self.server(x)
            self.handshake_of(a, b)
            with self.assertRaises(SourceError):
                handshake.native_balance("x")
            self.assertEqual(len(a.asked), tries)
        # one that was set aside is asked with all its tries at once, and not again after them
        a = self.server(status(503))
        self.handshake_of(a, b)
        _http.set_memory({a.url.split("/")[2]: self.LEFT_OUT | {"not_asked": None}})
        with self.assertRaises(SourceError):
            handshake.native_balance("x")
        self.assertEqual(len(a.asked), 4)
        # neither source says that there is nothing: nobody is asked again
        _http.forget()
        a, b = self.server(status(503)), self.server(status(503))
        self.handshake_of(a, b)
        with self.assertRaises(SourceError):
            handshake.native_balance("x")
        self.assertEqual((len(a.asked), len(b.asked)), (2, 4))

    def test_a_history_that_fails_goes_on_to_the_other_source_at_once(self):
        coin = {"hash": "h", "index": 0, "value": 7, "height": 5, "address": "x"}
        there = good(lambda path: [coin] if "/coin/" in path else [{"hash": "h", "height": 5, "inputs": [], "outputs": [coin]}])
        a, b = self.server(by_turns(there, status(503))), self.server(there)
        self.handshake_of(a, b)
        self.assertEqual(handshake.native_balance("x"), 7)
        self.assertEqual((len(a.asked), len(b.asked)), (3, 2))

    def test_the_spends_of_an_address_that_holds_nothing_need_every_source(self):
        def spent(path):
            coin = {"value": 7, "address": "x"}
            return [] if "/coin/" in path else [
                {"hash": "h", "height": 5, "time": 9, "fee": 0, "inputs": [], "outputs": [coin]},
                {"hash": "i", "height": 6, "time": 10, "fee": 0, "inputs": [{"coin": coin, "prevout": {"hash": "h", "index": 0}}], "outputs": [{"value": 7, "address": "y"}]}]
        a, b = self.server(by_turns(*[status(503)] * 3, good(spent))), self.server(good(spent))
        self.handshake_of(a, b)
        _http.set_memory({a.url.split("/")[2]: self.LEFT_OUT})
        self.assertEqual([x["txid"] for x in handshake.spends("x", 0)], ["i"])
        self.assertEqual((set(a.asked), len(a.asked), len(b.asked)), ({"/coin/address/x"}, 4, 3))

    def test_that_a_transaction_is_not_known_needs_every_source(self):
        """HTTP 404 from the one source, and the other one was left out: it is asked all the same, for the transaction and for the time of its block."""
        txid = "ab" * 32
        found = {"txid": txid, "hash": txid, "height": 5, "time": 9, "inputs": [], "outputs": [], "vin": [], "vout": [],
                 "status": {"confirmed": True, "block_height": 5, "block_time": 9}}
        for reader, chain in ((bitcoin, "bitcoin"), (handshake, "handshake")):
            for read, there in ((deposits.outputs, {"confirmed": True, "failed": False, "inputs": [], "outputs": []}),
                                (deposits.block_time, {"time": 9, "source": None})):
                for answer, want, asked in ((status(404), None, 1), (by_turns(status(503), good(found)), there, 2), (status(503), SourceError, 4)):
                    with self.subTest(chain, read=read.__name__, asked=asked):
                        a, b = self.server(answer), self.server(status(404))
                        host = a.url.split("/")[2]
                        _http.set_memory({host: self.LEFT_OUT})
                        with mock.patch.object(reader, "APIS", (a.url, b.url)):
                            if want is SourceError:
                                with self.assertRaisesRegex(SourceError, "HTTP 503"):
                                    read(chain, txid)
                            else:
                                got = read(chain, txid)
                                got and got.pop("height", None)
                                self.assertEqual(got, want | {"source": host} if want and "time" in want else want)
                        self.assertEqual((len(a.asked), len(b.asked)), (asked, 1))
                        a.close(), b.close()
                # it is there at the second source: the first one is left out
                a, b = self.server(trickles), self.server(good(found))
                with mock.patch.object(reader, "APIS", (a.url, b.url)):
                    self.assertEqual([bool(read(chain, txid)) for _ in range(3)], [True] * 3)
                self.assertEqual((len(a.asked), len(b.asked)), (2, 3))
                a.close(), b.close()

    def test_the_line_of_a_step_that_is_stopped_while_a_request_is_in_flight(self):
        first, second = self.server(trickles, "mempool.space"), self.server(by_turns(good([1]), hangs), "blockstream.info")
        self.ask(first.url, second.url)
        thread = threading.Thread(target=self.ask, args=(second.url,), kwargs={"tries": 1})
        thread.start()
        while len(second.asked) < 2 and thread.is_alive():
            time.sleep(0.005)
        said = _http.what_it_waited_for()
        thread.join()
        self.assertRegex(said, r"^It was waiting for blockstream\.info for 0 s\. Most time: mempool\.space 1 s, 2 tries too slow; blockstream\.info 0 s\. "
                               r"Out of turn: mempool\.space \(set aside: 2 tries too slow\)$")


class OnAClock(unittest.TestCase):
    """Many questions at the real limits, on a clock of the test. self.answer(host, path) gives a status of 400 or more, a reply, or "slow"."""
    FIRST, SECOND = "mempool.space", "blockstream.info"

    def setUp(self):
        self.at, self.asked = 0.0, []

        def transport(url, body, headers, timeout):
            parts = urllib.parse.urlsplit(url)
            self.asked.append((parts.netloc, parts.path))
            x = self.answer(parts.netloc, parts.path)
            if x == "slow":
                self.at += _http.TOTAL_LIMIT
                raise _http.TooSlow("no whole reply")
            self.at += 0.3
            return (x, b"no") if type(x) is int and x >= 400 else (200, json.dumps(x).encode())

        def sleep(seconds):
            self.at += seconds
        p = mock.patch.multiple(_http, _transport=transport, _sleep=sleep, _clock=lambda: self.at, _timer=lambda: self.at)
        p.start()
        self.addCleanup(p.stop)

    def begin(self, answer):
        _http.forget()
        self.at, self.answer = 0.0, answer
        self.asked.clear()

    def count(self, host):
        return sum(h == host for h, _ in self.asked)

    def lost(self, reads):
        out = []
        for read in reads:
            try:
                read()
            except SourceError as e:
                out.append(str(e))
        return out

    def test_a_second_source_that_limits_us_does_not_cost_its_tries_in_every_question(self):
        reads = [lambda f=f, a=a: f(a) for _ in range(3) for f in (lambda a: bitcoin.spends(a, 0), bitcoin.native_balance) for a in ("one", "two", "three")]
        for start, lost, limit in (([503, 503], 0, 80), (["slow", 503], 1, 135)):
            with self.subTest(start):
                first = list(start)
                self.begin(lambda host, path: 429 if host == self.SECOND else first.pop(0) if first else transactions(path))
                got = self.lost(reads)
                self.assertEqual((len(got), self.count(self.SECOND)), (lost, 4))
                self.assertLess(self.at, limit)

    def test_the_first_fails_three_tries_in_ten_and_the_second_always(self):
        """200 questions, with the same answers under the rule and with plain tries."""
        def run(second, after):
            chance = random.Random(3)
            self.begin(lambda host, path: second if host == self.SECOND else 503 if chance.random() < 0.3 else 1)
            with mock.patch.object(_http, "SET_ASIDE_AFTER", after):
                return len(self.lost([lambda: _http.fetch([f"https://{h}/x" for h in (self.FIRST, self.SECOND)], lambda d: d)] * 200)), self.at
        for second in (503, 429, 404, "slow"):
            with self.subTest(second):
                (new, took), (plain, plain_took) = run(second, 2), run(second, None)
                if os.environ.get("SHOW_COSTS"):
                    print(f"\nh: {second}: {new} of 200 lost in {took:.0f} s, {plain} in {plain_took:.0f} s with plain tries", file=sys.stderr)
                self.assertEqual((new, plain), (2 if second == "slow" else 0, 1))
                self.assertLess(took, 780)

    def test_two_sources_that_both_fail_do_not_cost_all_their_tries_in_every_question(self):
        reads = [lambda f=f, a=a: f(a) for _ in range(3) for f in (lambda a: bitcoin.spends(a, 0), bitcoin.native_balance) for a in ("one", "two", "three")]
        self.begin(lambda host, path: 503)
        self.assertEqual(len(self.lost(reads)), 18)
        self.assertLess(self.at, 100)
        slow = ["slow"] * 3     # the first one is dropped, and would be good again
        self.begin(lambda host, path: 503 if host == self.SECOND else slow.pop() if slow else transactions(path))
        self.assertEqual((len(self.lost(reads)), self.count(self.FIRST)), (18, 3))
        self.assertLess(self.at, 250)

    def test_that_an_address_is_empty_is_asked_again_of_a_source_that_was_set_aside_for_429(self):
        """Both sources are set aside, so the first one gets one try. It answers 429 once more and would then be good; the other one has nothing."""
        first, second = "hsd.ergexplorer.com", "hsd.hns.au"
        for limited, lost, asked in ((1, [], 3), (9, ["hsd.ergexplorer.com: HTTP 429"], 5)):
            with self.subTest(limited):
                left = [429] * limited
                self.begin(lambda host, path: left.pop() if host == first and left else [])
                _http.set_memory({first: {"set_aside": "4 tries HTTP 429"}, second: {"failed": {"HTTP 503": 2}, "set_aside": "2 failed tries (HTTP 503)"}})
                got = []
                self.assertEqual(self.lost([lambda: got.append(handshake.native_balance("x"))]), lost)
                self.assertEqual((got, self.count(first)), ([] if lost else [0], asked))

    def test_a_walk_starts_once_more_on_a_source_that_was_left_early(self):
        first = [transactions("/address/one"), 503, 503]        # the walk breaks off at its second request
        self.begin(lambda host, path: 404 if host == self.SECOND else first.pop(0) if first else transactions(path))
        self.assertEqual(bitcoin.spends("one", 0), [])
        stats, page, chain = "/api/address/one", "/api/address/one/txs", "/api/address/one/txs/chain"
        self.assertEqual(self.asked, [(self.FIRST, stats), (self.FIRST, page), (self.FIRST, page), (self.SECOND, stats), (self.FIRST, stats), (self.FIRST, page), (self.FIRST, chain)])
        # it fails again: one error for each source
        self.begin(lambda host, path: 404 if host == self.SECOND else 503)
        self.assertEqual(self.lost([lambda: bitcoin.spends("one", 0)]), ["mempool.space: HTTP 503; blockstream.info: HTTP 404: b'no'"])
        self.assertEqual(self.count(self.FIRST), 6)
        # one that was too slow is not asked again
        self.begin(lambda host, path: 404 if host == self.SECOND else "slow")
        self.assertEqual(len(self.lost([lambda: bitcoin.spends("one", 0)])), 1)
        self.assertEqual((self.count(self.FIRST), self.count(self.SECOND)), (2, 1))

    def test_a_walk_that_gets_slow_on_a_later_page_goes_on_to_the_other_source(self):
        pages = [[{"txid": f"t{p}", "status": {"confirmed": True, "block_time": 100 - p, "block_height": 5}, "vin": [], "vout": [], "fee": 0}] for p in range(3)]

        def of(path):
            if "/txs" not in path:
                return transactions(path) | {"chain_stats": {"tx_count": 3}}
            return pages[int(path[-1]) + 1] if path[-2:] in ("t0", "t1") else [] if path.endswith("t2") else pages[0]
        self.begin(lambda host, path: "slow" if host == self.FIRST and path.endswith("/t1") else of(path))
        self.assertEqual(bitcoin.spends("one", 0), [])
        self.assertEqual([p.rpartition("/")[2] for h, p in self.asked if h == self.FIRST], ["one", "txs", "t0", "t1", "t1"])      # two tries, not four
        self.assertEqual(self.count(self.SECOND), 5)

    def test_firo(self):
        first, second = "explorer.firo.org", "chainz.cryptoid.info"
        start = [503, 503]
        self.begin(lambda host, path: 404 if host == second else start.pop(0) if start else 7)
        self.assertEqual((firo.native_balance("x"), self.count(first), self.count(second)), (7, 3, 1))      # left early, and asked once more
        # the second source knows that there is another: two tries. And the error names both
        self.begin(lambda host, path: 404 if host == first else "slow")
        _http.set_memory({first: {"failed": {"HTTP 503": 2}, "set_aside": "2 failed tries (HTTP 503)"}})
        self.assertEqual(self.lost([lambda: firo.native_balance("x")]), ["chainz.cryptoid.info: TooSlow: no whole reply; explorer.firo.org: HTTP 404: b'no'"])
        self.assertEqual((self.count(first), self.count(second)), (1, 2))


class Report(unittest.TestCase):
    """The report names the source that answered."""

    def test_a_chain_that_was_not_read_is_not_said_to_come_from_a_source(self):
        chains = {c: {"error": "SourceError: x" if c in ("bitcoin", "firo", "ergo") else None} for c in R.CHAIN_SOURCE}
        _http.set_memory({"mempool.space": {"failed": {"HTTP 503": 2}, "set_aside": "2 failed tries (HTTP 503)", "answered": True}, "hsd.hns.au": {"answered": True}})
        got = R.chain_sources(chains)
        self.assertEqual(R.sources_line({"sources": got}), "chain sources: bitcoin not read (mempool.space set aside: 2 failed tries (HTTP 503)); firo not read; handshake from hsd.hns.au")
        self.assertEqual((got["bitcoin"], got["ergo"]), ("not read (mempool.space set aside: 2 failed tries (HTTP 503))", R.CHAIN_SOURCE["ergo"]))

    def test_the_report_and_the_files_name_the_source_that_answered(self):
        _http.set_memory({"mempool.space": {"failed": {"too slow": 2}, "set_aside": "2 tries too slow", "not_asked": None, "answered": False},
                          "blockstream.info": {"failed": {}, "set_aside": None, "not_asked": None, "answered": True},
                          "explorer.firo.org": {"failed": {}, "set_aside": None, "not_asked": None, "answered": True},
                          "chainz.cryptoid.info": {"failed": {}, "set_aside": None, "not_asked": None, "answered": True}})
        got = R.chain_sources()
        self.assertEqual(R.sources_line({"sources": got}), "chain sources: bitcoin from blockstream.info (mempool.space set aside: 2 tries too slow); "
                                                           "firo from explorer.firo.org and chainz.cryptoid.info; handshake from hsd.ergexplorer.com or hsd.hns.au, none answered")
        self.assertEqual({c for c in got if got[c] != R.CHAIN_SOURCE[c]}, {"bitcoin", "firo", "handshake"})


class Saved(unittest.TestCase):
    """A replay asks in the same order as its run."""

    def run_of(self, folder, replay, reader, ask):
        tape = R.Tape(folder, replay)
        if not replay:
            tape.save("events.json.gz", [])
            tape.save("start.json.gz", {"t": 1})
            tape.save_rule()
        tape.live = self.live
        with mock.patch.object(R.binance, "spends", reader), mock.patch.multiple(_http, _sleep=lambda s: None, _pace=lambda host: None), tape:
            return ask(), R.chain_sources(), tape.tried

    def test_the_memory_of_a_run_is_played_back(self):
        asked = []

        def live(url, *_):
            asked.append(url)
            host = urllib.parse.urlsplit(url).hostname
            if host == "mempool.space":
                raise urllib.error.URLError(TimeoutError("timed out") if len(asked) % 2 else ConnectionRefusedError("refused"))
            if host == "bsc-rpc.publicnode.com":
                raise _http.TooSlow("no whole reply")
            return 200, b"5"
        self.live = live

        def reader(addr, since):        # stands for the Binance history, whose requests are not saved
            binance._look_up(binance._rpc, ["0x1"])
            return R._evm.History([])

        def ask():
            out = []
            for f in (lambda: R.get_reader("binance").spends("0xAB", 0), lambda: _http.fetch(["https://mempool.space/x", "https://blockstream.info/x"], lambda d: d),
                      lambda: _http.fetch(["https://mempool.space/y", "https://blockstream.info/y"], lambda d: d), lambda: binance._rpc.native_balance("0x" + "1" * 40),
                      lambda: binance._rpc.native_balance("0x" + "1" * 40)):
                try:
                    out.append(f())
                except SourceError as e:
                    out.append(str(e))
            return out
        _http.set_memory({"mempool.space": {"failed": {}, "set_aside": None, "not_asked": None, "answered": True}})     # as after the event list
        with tempfile.TemporaryDirectory() as d:
            was = self.run_of(d, False, reader, ask)
            self.assertEqual([urllib.parse.urlsplit(u).hostname for u in asked], ["bsc-rpc.publicnode.com"] * 2 + ["mempool.space"] * 2 + ["blockstream.info"] * 2 + ["bsc-rpc.publicnode.com"] * 8)
            self.assertEqual(was[1]["bitcoin"], "mempool.space and blockstream.info (mempool.space set aside: 2 failed tries (1 too slow, 1 ConnectionRefusedError))")
            self.assertEqual(was[0][-1], "bsc-rpc.publicnode.com: TooSlow: no whole reply")
            _http.forget()
            _http.set_memory({"x": {"failed": {}, "set_aside": "of today", "not_asked": None, "answered": False}})
            before, self.live = _http.memory(), None
            self.assertEqual(self.run_of(d, True, None, ask), was)
            self.assertEqual((_http.memory(), _http.SET_ASIDE_AFTER), (before, 2))

    def test_what_was_remembered_before_the_run_is_played_back(self):
        """The event list is read before the replies are saved: a try that failed there counts in the run, and so it must in its replay."""
        def live(url, *_):
            if "mempool.space" in url:
                raise TimeoutError("timed out")
            return 200, b"5"
        self.live = live
        ask = lambda: _http.fetch(["https://mempool.space/x", "https://blockstream.info/x"], lambda d: d)
        _http.set_memory({"mempool.space": {"failed": {"HTTP 503": 1}, "set_aside": None, "not_asked": None, "answered": False}})
        with tempfile.TemporaryDirectory() as d:
            was = self.run_of(d, False, None, ask)
            self.assertEqual((was[0], len(was[2])), (5, 2))
            self.assertEqual(was[1]["bitcoin"], "blockstream.info (mempool.space set aside: 2 failed tries (1 HTTP 503, 1 too slow))")
            _http.forget()
            self.live = None
            self.assertEqual(self.run_of(d, True, None, ask), was)

    def test_a_try_that_took_long_is_too_slow_in_the_replay_too(self):
        at = [0.0]

        def live(url, *_):
            if "mempool.space" in url:
                at[0] += _http.TIMEOUT
                return 504, b""
            return 200, b"5"
        self.live = live
        ask = lambda: _http.fetch(["https://mempool.space/x", "https://blockstream.info/x"], lambda d: d)
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(_http, "_clock", lambda: at[0]):
                was = self.run_of(d, False, None, ask)
            self.assertEqual(was[1]["bitcoin"], "blockstream.info (mempool.space set aside: 2 tries too slow)")
            _http.forget()
            clock, self.live = _http._clock, None
            self.assertEqual(self.run_of(d, True, None, ask), was)
            self.assertIs(_http._clock, clock)

    def test_a_run_from_before_the_rule_is_replayed_without_it(self):
        def live(url, *_):
            raise TimeoutError("timed out")
        self.live = live
        ask = lambda: [self.error(lambda: _http.fetch(["https://mempool.space/x", "https://blockstream.info/x"], lambda d: d)) for _ in range(2)]
        for rule in ("old", "none"):
            with tempfile.TemporaryDirectory() as d:
                with mock.patch.object(_http, "SET_ASIDE_AFTER", None):
                    was = self.run_of(d, False, None, ask)
                self.assertEqual(len(was[2]), 16)
                name = pathlib.Path(d, "tries.json.gz")
                doc = json.loads(R.gzip.decompress(name.read_bytes()))
                name.write_bytes(R.gzip.compress(json.dumps({k: doc[k] for k in ("tries", "pause", "once_per_run")}).encode()))
                if rule == "none":
                    name.unlink()
                _http.forget()
                self.assertEqual(self.run_of(d, True, None, ask)[::2], was[::2])

    def error(self, f):
        with self.assertRaises(SourceError) as e:
            f()
        return str(e.exception)


if __name__ == "__main__":
    unittest.main()
