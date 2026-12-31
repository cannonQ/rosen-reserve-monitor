"""Offline tests of readers/: the HTTP layer is stubbed with saved replies. No network.

    python3 -m unittest tests.test_readers_offline      (from the repository root)
"""
import copy
import http.server
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import traceback
import unittest
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import readers  # noqa: E402
from readers import (BadReply, NotAvailable, SourceError, TokensNotSupported, _evm, _http, batch, bitcoin_runes, doge, ethereum, get_reader,
                     handshake)  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
INC = FIX / "double-payout-2026-12-23"
WALLETS = json.loads((ROOT / "wallets.json").read_text())["wallets"]
LOCK = {w["chain"]: w["address"] for w in WALLETS if w["role"] == "lock"}
PAY1 = "aac88311cc012f8bdbca8fa654750f02392dce54fd7fe220975cac9ce67debe6"
PAY2 = "9bcc6dd72692d3e1ff1810244749fa3d387bd298f5522cdc5e3529e7b5b51f87"
RSBTC_ERGO = "7a51950e5f548549ec1aa63ffdc38279505b11e7e803d01bcf8347e0123c88b0"


def load(name):
    return json.loads((FIX / name).read_text())


def btc_stats(count, mempool=0):
    """Route handler for the mempool.space / blockstream address statistics."""
    return lambda url, body: {"address": url.rsplit("/", 1)[1], "mempool_stats": {"tx_count": mempool},
                              "chain_stats": {"funded_txo_sum": 0, "spent_txo_sum": 0, "tx_count": count}}


def q(url, name):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)[name][0]


class Waited(unittest.TestCase):
    """What a step that is stopped says. The clock moves only while something waits."""
    KEYED = "https://user:SECRET@{}/v1/SECRET?key=SECRET"

    def setUp(self):
        self.at, self.replies, self.line = 0.0, [], None
        for p in (mock.patch.multiple(_http, _timer=lambda: self.at, _clock=lambda: self.at, _sleep=self.wait, _exchange=self.exchange, _waiting=None),
                  mock.patch.dict(_http._waited, clear=True), mock.patch.dict(_http._last_call, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def wait(self, seconds):
        self.at += seconds

    def exchange(self, url, body, headers, timeout):
        took, reply = self.replies.pop(0)
        self.at += took
        self.line = _http.what_it_waited_for()      # as if it was stopped here
        if isinstance(reply, Exception):
            raise reply
        return reply

    def ask(self, host, *replies, tries=None):
        self.replies = list(replies)
        try:
            return _http.fetch(self.KEYED.format(host), lambda d: d, tries=tries)
        except (SourceError, BadReply) as e:
            self.assertNotIn("SECRET", _http.what_it_waited_for())
            return e

    def test_the_request_in_flight_and_the_tries_before_it(self):
        self.ask("a.example", (2, (429, b"")), (5, urllib.error.URLError(TimeoutError("x"))), (0, (429, b"")), (30, (200, b"[]")))
        # 3, 8 and 20 seconds between the tries count too
        self.assertEqual(self.line, "It was waiting for a.example for 30 s. Most time: a.example 1.1 min, 3 failed tries (2 HTTP 429, 1 TimeoutError)")
        self.assertEqual(_http.what_it_waited_for(), "It was not waiting for any host. Most time: a.example 1.1 min, 3 failed tries (2 HTTP 429, 1 TimeoutError)")

    def test_the_hosts_that_took_the_most_time(self):
        for host, took in (("a.example", 5), ("b.example:8443", 90), ("c.example", 7), ("127.0.0.1:9053", 40)):
            self.ask(host, (took, (200, b"[]")))
        self.assertEqual(self.line, "It was waiting for this machine for 40 s. Most time: b.example 1.5 min; this machine 40 s; c.example 7 s")
        self.ask("10.1.2.3", (200, (500, b"")), tries=1)
        self.assertIn("Most time: <ip> 3.3 min, 1 failed try (HTTP 500); ", _http.what_it_waited_for())

    def test_a_reply_that_is_rejected_and_a_pause(self):
        lines = []
        with mock.patch.object(_http, "_sleep", lambda s: (self.wait(s), lines.append(_http.what_it_waited_for()))):
            self.assertIsInstance(self.ask("a.example", (1, (200, b"<html>")), (1, (200, b"<html>"))), BadReply)
        self.assertEqual(lines[0], "It was in a pause before a request to a.example for 3 s. Most time: a.example 4 s, 1 failed try (bad reply)")

    def test_nothing_was_asked(self):
        self.assertEqual(_http.what_it_waited_for(), "It was not waiting for any host")


class Stubbed(unittest.TestCase):
    """routes: list of (url substring, reply); first match wins. A reply is bytes, a JSON value,
    (status, reply), an Exception, a callable(url, body), or a list of replies used in turn."""

    def setUp(self):
        self.routes, self.calls, self.sleeps = [], [], []
        saved = _http._transport, _http._sleep, dict(_http._last_call)
        _http._transport, _http._sleep = self.transport, self.sleeps.append

        def restore():
            _http._transport, _http._sleep = saved[0], saved[1]
            _http._last_call.clear()
            _http._last_call.update(saved[2])
        self.addCleanup(restore)

    def route(self, part, reply):
        self.routes.append((part, reply))

    def transport(self, url, body, headers, timeout):
        self.calls.append((url, body, headers, timeout))
        for part, reply in self.routes:
            if part in url:
                if isinstance(reply, list) and reply and isinstance(reply[0], tuple):
                    reply = reply.pop(0)
                if callable(reply):
                    reply = reply(url, body)
                status = 200
                if isinstance(reply, tuple):
                    status, reply = reply
                if isinstance(reply, Exception):
                    raise reply
                return status, reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        raise AssertionError(f"unexpected request {url}")


class HttpLayer(Stubbed):
    def test_user_agent_and_timeout(self):
        self.route("example", {"x": 1})
        _http.fetch("https://example.org/a", lambda d: d)
        self.assertEqual(self.calls[0][2]["User-Agent"], "rosen-reserve-monitor/0")
        self.assertGreater(self.calls[0][3], 0)

    def test_retries_on_429_and_5xx_with_growing_sleeps(self):
        self.route("example", [(429, b"slow down"), (503, b""), (200, {"x": 1})])
        self.assertEqual(_http.fetch("https://example.org/a", lambda d: d["x"]), 1)
        backoffs = [s for s in self.sleeps if s >= _http.BACKOFF[0]]
        self.assertEqual(backoffs, list(_http.BACKOFF[:2]))

    def test_network_error_retried_then_raises(self):
        self.route("example", TimeoutError("timed out"))
        with self.assertRaises(SourceError):
            _http.fetch("https://example.org/a", lambda d: d)
        self.assertEqual(len(self.calls), _http.TRIES)

    def test_404_not_retried_and_second_source_used(self):
        self.route("one.example", (404, b"no"))
        self.route("two.example", {"x": 2})
        got = _http.fetch(["https://one.example/a", "https://two.example/a"], lambda d: d["x"])
        self.assertEqual((got, len(self.calls)), (2, 2))

    def test_bad_reply_falls_back(self):
        self.route("one.example", b"<html>blocked</html>")
        self.route("two.example", {"x": 3})
        self.assertEqual(_http.fetch(["https://one.example/", "https://two.example/"], lambda d: d["x"]), 3)

    def test_every_bad_reply_raises(self):
        for raw in (b"", b"   ", b"null", b"<html></html>", b"Service unavailable",
                    b'{"error":"nope"}', b'{"error":{"code":-32000}}', b"NaN"):
            with self.subTest(raw=raw):
                self.routes, self.calls = [("example", raw)], []
                with self.assertRaises(BadReply):
                    _http.fetch("https://example.org/", lambda d: d)

    UNTOUCHED = ("06:52:33", "2026-12-24T06:52:33Z", "2026-12-24 06:52:33.123", PAY1, "0x" + PAY1, "aa:bb:cc", "aa:bb:cc:dd:ee:ff", "6.1.7",
                 "1.2.3.4.5", "1234.1.1.1", "262451.32566290", "std::add", "a::", "::1", ":".join(PAY1[i:i + 2] for i in range(0, 64, 2)))

    def test_mask_hides_addresses_and_nothing_else(self):
        for text in self.UNTOUCHED:
            with self.subTest(text):
                self.assertEqual(_http.mask(f"at {text}, end"), f"at {text}, end")
        for ip in ("203.0.113.77", "2001:db8::1", "2001:DB8:0:0:8:800:200c:417a", "2001:db8::", "fe80::1:2"):
            for before, after in (("client ", " is limited"), ("ip:", "."), ("node:", ","), ("'", "'"), ("[", "]:443"), ("line\\n", "\\n"), ("", "")):
                with self.subTest(ip=ip, before=before):
                    self.assertEqual(_http.mask(before + ip + after), before + "<ip>" + after)
        self.assertEqual(_http.mask("::ffff:203.0.113.77"), "::ffff:<ip>")

    def error_of(self, reply, parse=lambda d: d):
        self.routes = [("example", reply)]
        with self.assertRaises(readers.ReaderError) as e:
            _http.fetch("https://example.org/", parse)
        return str(e.exception)

    def test_an_error_text_never_holds_the_address_of_the_caller(self):
        self.assertEqual(self.error_of((403, b"client 203.0.113.77 is rate limited")), "example.org: HTTP 403: b'client <ip> is rate limited'")
        self.assertEqual(self.error_of((403, b"client 2001:db8::77 is rate limited")), "example.org: HTTP 403: b'client <ip> is rate limited'")
        for ip in ("203.0.113.77", "2001:db8:1:2:3:4:5:77"):
            said = {"error": {"code": 1, "message": f"slow down\n{ip}"}}
            for reply, parse in ((said, None), (f"refused {ip}".encode(), None), (OSError(f"refused {ip}"), None), ({"x": ip}, lambda d: _http.to_int(d["x"])),
                                 ({"x": ip}, lambda d: _http.to_units(d["x"], 8)), ({"x": ip}, lambda d: {}[d["x"]]),
                                 ({"x": ip}, lambda d: _http.need(False, f"code 1: {d['x']}")), ({"x": ip}, lambda d: _evm.word(d["x"]))):
                with self.subTest(ip=ip, reply=reply):
                    text = self.error_of(reply, parse or (lambda d: d))
                    self.assertIn("<ip>", text)
                    self.assertNotIn(ip, text)
            # an address that stands where the text is cut leaves no part of itself
            for n in range(60, 201):
                for reply in ((403, ("x" * (n - 1) + " " + ip).encode()), ("x" * (n - 1) + " " + ip).encode(), {"error": "x" * (n - 1) + " " + ip}):
                    text = self.error_of(reply)
                    self.assertNotIn(ip[:4], text)

    def test_error_texts_outside_the_http_layer_are_masked_too(self):
        ip = "203.0.113.77"
        with self.assertRaisesRegex(BadReply, "^bad time '<ip>'$"):
            doge._time(ip)
        with self.assertRaisesRegex(BadReply, "^unexpected continuation link 'http://<ip>/x'$"):
            doge._complete({"hash": "h", "inputs": [], "vin_sz": 1, "next_inputs": f"http://{ip}/x"})
        self.routes = [("publicnode", [(200, [{"id": 1, "error": {"code": 1, "message": ip}}])] * 2)]
        with self.assertRaisesRegex(BadReply, "JSON-RPC batch: .*<ip>"):
            batch._rpc_batch(ethereum._rpc, [("m", [], int)])
        with mock.patch.object(bitcoin_runes.bitcoin, "spends", return_value=[{"txid": "t", "height": 1, "confirmed": True, "prevouts": [], "inputs": [], "outputs": []}]), \
                mock.patch.object(bitcoin_runes, "_events", return_value=[{"txid": "t", "amount": 1, "type": ip}]), \
                self.assertRaisesRegex(BadReply, "^unknown rune event type '<ip>' in t$"):
            bitcoin_runes.spends("a", 0)
        with mock.patch.object(handshake, "_coins", side_effect=KeyError(ip)), self.assertRaisesRegex(BadReply, "KeyError: '<ip>'"):
            handshake._balance("a", ("https://one.example",))

    def test_strict_numbers(self):
        for bad in ("", " ", None, "12.5", "1_000", "abc", True, 1.0, Decimal("1.5"), [], {}):
            with self.subTest(bad=bad), self.assertRaises(BadReply):
                _http.to_int(bad)
        self.assertEqual(_http.to_int("2100000000000000"), 2100000000000000)
        self.assertEqual(_http.to_units("262451.32566290", 8), 26245132566290)
        self.assertEqual(_http.to_units(Decimal("3.74E-6"), 8), 374)
        self.assertEqual(_http.to_units(0, 8), 0)
        for bad in ("", None, "0.000000001", "1,5", 1.5, True):
            with self.subTest(bad=bad), self.assertRaises(BadReply):
                _http.to_units(bad, 8)

    def test_json_fractions_are_never_floats(self):
        self.assertIsInstance(_http.decode(b'{"a":0.1}')["a"], Decimal)

    def test_pacing_per_host(self):
        self.route("unisat", {})
        for _ in range(2):
            _http.fetch("https://open-api.unisat.io/x", lambda d: d)
        self.assertTrue(1.5 < self.sleeps[-1] <= 2.0)


class LocalAddress(unittest.TestCase):
    """The real transport, against servers of this test on 127.0.0.1: a request to this machine stays on it."""

    def serve(self, status, body, headers=()):
        asked = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server.server_address[1], asked

    def test_redirect_is_refused(self):
        other, asked = self.serve(200, b"{}")
        for host in ("127.0.0.1", "localhost"):
            for status in (301, 302, 303, 307, 308):
                port, first = self.serve(status, b"", [("Location", f"http://127.0.0.1:{other}/x")])
                self.assertEqual(_http._transport(f"http://{host}:{port}/a", None, {}, 5), (status, b""))
                self.assertEqual((first, asked), (["/a"], []))

    def test_a_host_with_a_key_is_not_redirected_and_keeps_the_proxy(self):
        other, asked = self.serve(200, b"{}")
        port, first = self.serve(302, b"", [("Location", f"http://127.0.0.1:{other}/x")])
        url = f"http://127.0.0.1:{port}/v1/k"
        with mock.patch.object(_http, "LOCAL_HOSTS", set()), mock.patch.object(_http, "NO_REDIRECT_HOSTS", {"127.0.0.1"}):
            self.assertEqual((_http._transport(url, None, {}, 5), first, asked), ((302, b""), ["/v1/k"], []))
        with mock.patch.object(_http, "LOCAL_HOSTS", set()), mock.patch.object(urllib.request, "_opener", None):    # any other host as before
            self.assertEqual((_http._transport(url, None, {}, 5), asked), ((200, b"{}"), ["/x"]))
        code = ("from readers import _http; _http.NO_REDIRECT_HOSTS.add('example.invalid'); "
                "print(_http._transport('http://example.invalid/b', None, {}, 5))")
        env = {"http_proxy": f"http://127.0.0.1:{other}", "no_proxy": "", "NO_PROXY": ""}
        done = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=os.environ | env, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout, asked[1:]), ("(200, b'{}')\n", ["http://example.invalid/b"]), done.stderr)

    def test_proxy_variable_is_not_used(self):
        port, asked = self.serve(200, b"direct")
        proxy, proxied = self.serve(200, b"proxied")
        env = {"http_proxy": f"http://127.0.0.1:{proxy}", "HTTP_PROXY": f"http://127.0.0.1:{proxy}", "no_proxy": "", "NO_PROXY": ""}
        with mock.patch.dict(os.environ, env), mock.patch.object(urllib.request, "_opener", None):
            for host in ("127.0.0.1", "localhost", "LOCALHOST"):
                self.assertEqual(_http._transport(f"http://{host}:{port}/a", None, {}, 5), (200, b"direct"))
            self.assertEqual((asked, proxied), (["/a"] * 3, []))
            # any other host goes through the proxy as before (the proxy is this test's own server)
            self.assertEqual(_http._transport("http://example.invalid/b", None, {}, 5), (200, b"proxied"))
        self.assertEqual(proxied, ["http://example.invalid/b"])
        # and with the variable set before the program starts
        code = f"from readers import _http; print(_http._transport('http://127.0.0.1:{port}/c', None, {{}}, 5))"
        done = subprocess.run([sys.executable, "-B", "-c", code], cwd=pathlib.Path(__file__).resolve().parent.parent, env=os.environ | env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout, proxied[1:]), ("(200, b'direct')\n", []), done.stderr)

    def test_other_hosts_use_the_default_opener(self):
        reply = mock.MagicMock()
        reply.__enter__.return_value = mock.Mock(status=200, read=lambda: b"x")
        with mock.patch.object(urllib.request, "build_opener", return_value=mock.Mock(open=mock.Mock(return_value=reply))) as built:
            for url in ("https://example.org/a", "http://127.0.0.1.example.org/a", "http://localhost@example.org/a"):
                self.assertEqual(_http._transport(url, None, {}, 5), (200, b"x"))
        # the usual opener of urllib: only its two connections are replaced, for the total limit. No rule about a proxy or a redirect is added
        self.assertEqual([[type(x) for x in call.args] for call in built.call_args_list], [[_http._Http, _http._Https]] * 3)


class Interface(unittest.TestCase):
    def test_every_chain_has_the_four_functions(self):
        for chain in readers.CHAINS:
            module = get_reader(chain)
            for name in ("native_balance", "token_balance", "token_supply", "spends"):
                self.assertTrue(callable(getattr(module, name)), f"{chain}.{name}")
        self.assertEqual(get_reader("bitcoin-runes").__name__, "readers.bitcoin_runes")
        with self.assertRaises(readers.ReaderError):
            get_reader("solana")

    def test_chains_without_tokens_raise_a_typed_error(self):
        for chain in ("bitcoin", "doge", "firo", "handshake"):
            with self.assertRaises(TokensNotSupported):
                get_reader(chain).token_balance("a", "t")
            with self.assertRaises(TokensNotSupported):
                get_reader(chain).token_supply("t")

    def test_binance_spends_not_available(self):
        binance = get_reader("binance")
        with mock.patch.dict(os.environ, {"NODEREAL_API_KEY": ""}), mock.patch.object(binance, "ENV_FILE", ROOT / "no-such-file"), \
                mock.patch.object(_http, "_transport", side_effect=AssertionError("network")), \
                self.assertRaisesRegex(NotAvailable, "NODEREAL_API_KEY.*README.md"):
            binance.spends("0x" + "0" * 40, 0)


class Ergo(Stubbed):
    def test_balances_and_supply(self):
        raw = load("ergo_balance.json")
        self.route("/balance/confirmed", raw)
        self.route(f"/tokens/{RSBTC_ERGO}", load("ergo_token.json"))
        r = get_reader("ergo")
        self.assertEqual(r.native_balance(LOCK["ergo"]), raw["nanoErgs"])
        first = raw["tokens"][0]
        self.assertEqual(r.token_balance(LOCK["ergo"], first["tokenId"]), first["amount"])
        self.assertEqual(r.token_balance(LOCK["ergo"], "00" * 32), 0)
        self.assertEqual(r.token_supply(RSBTC_ERGO), 2100000000000000)

    def test_error_object_is_not_zero(self):
        self.route("/balance/confirmed", {"error": 400, "reason": "bad"})
        with self.assertRaises(BadReply):
            get_reader("ergo").native_balance(LOCK["ergo"])

    def test_spends(self):
        raw = load("ergo_txs.json")
        tx = raw["items"][0]
        addr = tx["inputs"][0]["address"]
        self.route("/transactions?", raw)
        got = get_reader("ergo").spends(addr, 0)
        self.assertEqual([s["txid"] for s in got], [tx["id"]])
        self.assertEqual(got[0]["time"], tx["timestamp"] // 1000)
        self.assertEqual(len(got[0]["outputs"]), len(tx["outputs"]))
        self.assertTrue(all(i["address"] == addr for i in got[0]["inputs"]))
        self.assertGreater(got[0]["fee"], 0)
        paid = next(o["address"] for o in tx["outputs"] if o["address"] not in {i["address"] for i in tx["inputs"]})
        self.assertEqual(get_reader("ergo").spends(paid, 0), [])  # receiving is not spending

    def pages(self, total, sizes, inputs_of="9me"):
        """`total` transactions newest first, times total..1; the n-th request returns sizes[n] of them."""
        def tx(n):
            return {"id": f"tx{n}", "timestamp": n * 1000, "inclusionHeight": n,
                    "inputs": [{"address": inputs_of, "value": 5, "assets": []}],
                    "outputs": [{"address": "9you", "value": 5, "assets": [], "ergoTree": "00"}]}
        everything, sizes = [tx(n) for n in range(total, 0, -1)], list(sizes)

        def reply(url, body):
            off, size = int(q(url, "offset")), sizes.pop(0)
            return {"total": total, "items": everything[off:off + size]}
        self.route("/transactions?", reply)

    def test_all_pages_are_read(self):
        self.pages(120, [50, 50, 20])
        self.assertEqual(len(get_reader("ergo").spends("9me", 0)), 120)

    def test_short_page_skips_nothing(self):
        self.pages(120, [30, 50, 40])
        self.assertEqual(len(get_reader("ergo").spends("9me", 0)), 120)

    def test_empty_page_before_the_end_raises(self):
        self.pages(120, [50, 0, 0, 0, 0])
        with self.assertRaises(BadReply):
            get_reader("ergo").spends("9me", 0)

    def test_repeated_rows_up_to_total_raise(self):
        def tx(n):
            return {"id": f"tx{n}", "timestamp": 1000, "inclusionHeight": 1, "inputs": [], "outputs": []}
        self.route("/transactions?", lambda u, b: {"total": 100, "items": [tx(n) for n in range(50)]})
        with self.assertRaises(BadReply):
            get_reader("ergo").spends("9me", 0)

    def test_total_zero_raises(self):
        self.route("/transactions?", {"total": 0, "items": []})
        with self.assertRaises(BadReply):
            get_reader("ergo").spends("9me", 0)

    def test_since_boundary(self):
        self.pages(5, [5])
        self.assertEqual([s["txid"] for s in get_reader("ergo").spends("9me", 4)], ["tx5", "tx4"])


class Cardano(Stubbed):
    def test_balances(self):
        raw = load("koios_address_info.json")
        self.route("address_info", raw)
        r = get_reader("cardano")
        self.assertEqual(r.native_balance(LOCK["cardano"]), int(raw[0]["balance"]))
        a = raw[0]["utxo_set"][0]["asset_list"][0]
        token = f'{a["policy_id"]}.{a["asset_name"]}'
        self.assertEqual(r.token_balance(LOCK["cardano"], token),
                         sum(int(x["quantity"]) for u in raw[0]["utxo_set"] for x in u["asset_list"]
                             if x["policy_id"] == a["policy_id"] and x["asset_name"] == a["asset_name"]))

    def test_empty_row_list_and_cut_utxo_set_raise(self):
        self.route("address_info", [])
        with self.assertRaises(BadReply):
            get_reader("cardano").native_balance(LOCK["cardano"])
        cut = load("koios_address_info.json")
        cut[0]["utxo_set"].pop()
        self.routes = [("address_info", cut)]
        with self.assertRaises(BadReply):
            get_reader("cardano").native_balance(LOCK["cardano"])

    def test_supply(self):
        self.route("asset_info", load("koios_asset_info.json"))
        token = "2dbc49f682ad21f6d18705cf446f9f7a277731ab70ae21a454f888b2.7273425443"
        self.assertEqual(get_reader("cardano").token_supply(token), 2100000000000000)

    def test_spends(self):
        info = load("koios_tx_info.json")
        self.route("address_txs", load("koios_address_txs.json"))
        self.route("tx_info", info)
        got = get_reader("cardano").spends(LOCK["cardano"], 0)
        self.assertEqual(got[0]["fee"], 400000)
        self.assertEqual(got[0]["inputs"][0]["amount"], 116438531899)
        self.assertEqual([o["amount"] for o in got[0]["outputs"]], [3000000, 116435131899])
        self.assertTrue(json.loads(self.calls[-1][1])["_inputs"])

    def history(self, count, page, sender=None):
        """`count` transactions of LOCK, newest first, times count..1, served `page` rows at a time."""
        module, me = get_reader("cardano"), sender or LOCK["cardano"]
        saved, module.PAGE = module.PAGE, page
        self.addCleanup(setattr, module, "PAGE", saved)
        rows = [{"tx_hash": f"h{n}", "block_time": n} for n in range(count, 0, -1)]

        def box(address):
            return {"payment_addr": {"bech32": address}, "value": "1", "asset_list": []}

        def info(url, body):
            return [{"tx_hash": h, "tx_timestamp": int(h[1:]), "block_height": int(h[1:]), "fee": "1",
                     "inputs": [box(me)], "outputs": [box(LOCK["cardano"])]} for h in json.loads(body)["_tx_hashes"]]
        self.route("address_txs", lambda u, b: rows[int(q(u, "offset")):int(q(u, "offset")) + page])
        self.route("tx_info", info)

    def test_all_pages_are_read(self):
        self.history(5, 2)
        self.assertEqual(len(get_reader("cardano").spends(LOCK["cardano"], 0)), 5)

    def test_since_boundary(self):
        self.history(5, 10)
        self.assertEqual([s["txid"] for s in get_reader("cardano").spends(LOCK["cardano"], 4)], ["h5", "h4"])

    def test_receiving_is_not_spending(self):
        self.history(2, 10, sender="addr1someoneelse")
        self.assertEqual(get_reader("cardano").spends(LOCK["cardano"], 0), [])

    def test_spends_refuses_a_reply_without_inputs(self):
        info = load("koios_tx_info.json")
        info[0]["inputs"] = []
        self.route("address_txs", load("koios_address_txs.json"))
        self.route("tx_info", info)
        with self.assertRaises(BadReply):
            get_reader("cardano").spends(LOCK["cardano"], 0)


class BitcoinIncident(Stubbed):
    def setUp(self):
        super().setUp()
        self.txs = [json.loads((INC / f"mempool-tx-{t}.json").read_text()) for t in (PAY1, PAY2)]
        self.event = json.loads((INC / "rosen-event-0d15d878.json").read_text())[0]
        self.route("/txs/chain/", [])
        self.route("/txs", self.txs)
        self.route("/address/", btc_stats(2))

    def test_both_payouts_returned(self):
        got = {s["txid"]: s for s in get_reader("bitcoin").spends(LOCK["bitcoin"], 1797984000)}
        self.assertEqual(set(got), {PAY1, PAY2})
        self.assertEqual(self.event["paymentTxId"], PAY1)
        for s in got.values():
            paid = [o["amount"] for o in s["outputs"] if o["address"] == self.event["toAddress"]]
            self.assertEqual(paid, [100546])
            self.assertEqual((s["height"], s["fee"], s["confirmed"]), (981315, 151, True))
        self.assertEqual(got[PAY1]["inputs"][0]["amount"], 3880004)
        self.assertEqual(got[PAY2]["inputs"][0]["amount"], 120000)

    def test_since_after_the_block_gives_nothing(self):
        self.assertEqual(get_reader("bitcoin").spends(LOCK["bitcoin"], 1798036128), [])

    def test_receiving_is_not_spending(self):
        self.assertEqual(get_reader("bitcoin").spends("bc1qza9df6nslp6346860x0x24gd2w78rq04zeuf4s", 0), [])

    def test_empty_history_of_a_used_address_raises(self):
        addr = LOCK["bitcoin"]
        self.routes = [("/txs", []), (addr, btc_stats(1))]
        with self.assertRaises(BadReply):
            get_reader("bitcoin").spends(addr, 0)

    def test_balance_falls_back_to_blockstream(self):
        addr = LOCK["bitcoin"]
        self.routes = [("mempool.space", (503, b"")), ("blockstream.info", {
            "address": addr, "chain_stats": {"funded_txo_sum": 300, "spent_txo_sum": 100, "tx_count": 2},
            "mempool_stats": {"tx_count": 0}})]
        self.assertEqual(get_reader("bitcoin").native_balance(addr), 200)


class BitcoinPaging(Stubbed):
    ME = "bc1qme"

    def tx(self, n, confirmed=True, sender=None):
        status = {"confirmed": True, "block_height": n, "block_time": n} if confirmed else {"confirmed": False}
        return {"txid": f"t{n}", "fee": 1, "status": status,
                "vin": [{"txid": f"p{n}", "vout": 0,
                         "prevout": {"scriptpubkey_address": sender or self.ME, "value": 9}}],
                "vout": [{"scriptpubkey_address": "bc1qyou", "value": 8}]}

    def server(self, first, chain):
        """A source: `first` is its /txs page, `chain` its confirmed history, newest first."""
        def reply(url, body):
            if "/txs" not in url:
                return btc_stats(len(chain))(url, body)
            if url.endswith("/txs"):
                return first
            after = url.rsplit("/", 1)[1]
            ids = [t["txid"] for t in chain]
            start = 0 if after == "chain" else ids.index(after) + 1
            return chain[start:start + 25]
        return reply

    def test_all_pages_are_read(self):
        chain = [self.tx(n) for n in range(60, 0, -1)]
        self.route("mempool.space", self.server(chain[:25], chain))
        self.assertEqual(len(get_reader("bitcoin").spends(self.ME, 0)), 60)

    def test_since_boundary(self):
        chain = [self.tx(n) for n in range(60, 0, -1)]
        self.route("mempool.space", self.server(chain[:25], chain))
        got = get_reader("bitcoin").spends(self.ME, 31)
        self.assertEqual([s["txid"] for s in got], [f"t{n}" for n in range(60, 30, -1)])

    def test_first_page_of_mempool_transactions_only(self):
        chain = [self.tx(n) for n in range(30, 0, -1)]
        first = [self.tx(n, confirmed=False) for n in range(101, 104)]
        self.route("mempool.space", self.server(first, chain))
        got = get_reader("bitcoin").spends(self.ME, 0)
        self.assertEqual((len(got), sum(s["confirmed"] for s in got)), (33, 30))

    def lagging(self, chain):
        """Answers [] for a page anchor it does not know, as both real sources do."""
        def reply(url, body):
            if "/chain" in url:
                return []
            return self.server(chain[:25], chain)(url, body)
        return reply

    def test_a_lagging_second_source_does_not_end_the_history(self):
        chain = [self.tx(n) for n in range(60, 0, -1)]
        self.route("mempool.space/api/address/bc1qme/txs/chain/", (503, b""))
        self.route("mempool.space", self.server(chain[:25], chain))
        self.route("blockstream.info", self.lagging(chain))
        with self.assertRaises(SourceError):
            get_reader("bitcoin").spends(self.ME, 0)

    def test_walk_restarts_on_the_second_source(self):
        chain = [self.tx(n) for n in range(60, 0, -1)]
        self.route("mempool.space", self.lagging(chain))
        self.route("blockstream.info", self.server(chain[:25], chain))
        self.assertEqual(len(get_reader("bitcoin").spends(self.ME, 0)), 60)
        walked = [c[0] for c in self.calls if "blockstream" in c[0]]
        self.assertTrue(walked[1].endswith("/address/bc1qme/txs"), walked)


class Runes(Stubbed):
    R = "bc1q77detc8daahhpndkdphq86zajccea63hc4aeak"

    def mempool(self, txs):
        self.route("/txs/chain/", [])
        self.route("/txs", txs)
        self.route("mempool.space", btc_stats(len(txs)))

    def test_balance_list_pages_are_all_read(self):
        def reply(url, body):
            start = int(q(url, "start"))
            rows = [{"runeid": "1:1", "amount": "2"}] * min(100, 130 - start)
            return {"code": 0, "data": {"total": 130, "detail": rows}}
        self.route("balance-list", reply)
        self.assertEqual(get_reader("bitcoin-runes").token_balance(self.R, "1:1"), 260)

    def test_burn_event_goes_to_the_op_return(self):
        cold = "bc1pzqctqtrxjqmcz4mflsn22taum324uc5caxtm5slg52mjqscue2aq7vq82n"
        txs = load("runes_burn_tx.json")
        self.mempool(txs)
        self.route("runes/event", load("unisat_events_f831a71b.json"))
        s, = get_reader("bitcoin-runes").spends(cold, 0)
        burned = [{"token": "924747:1668", "amount": 10 ** 18}]
        self.assertEqual(s["inputs"][0]["tokens"], burned)
        self.assertEqual([(o["address"], o["tokens"]) for o in s["outputs"]], [(cold, []), (None, burned)])

    def test_burn_without_an_op_return_adds_an_output(self):
        cold = "bc1pzqctqtrxjqmcz4mflsn22taum324uc5caxtm5slg52mjqscue2aq7vq82n"
        txs = load("runes_burn_tx.json")
        txs[0]["vout"] = txs[0]["vout"][:1]
        self.mempool(txs)
        self.route("runes/event", load("unisat_events_f831a71b.json"))
        s, = get_reader("bitcoin-runes").spends(cold, 0)
        self.assertEqual(s["outputs"][-1], {"address": None, "amount": 0,
                                            "tokens": [{"token": "924747:1668", "amount": 10 ** 18}]})

    def test_unknown_event_type_raises(self):
        events = load("unisat_events_82bedea7.json")
        events["data"]["detail"][0]["type"] = "mint-or-something"
        self.mempool(load("runes_tx.json"))
        self.route("runes/event", events)
        with self.assertRaisesRegex(BadReply, "unknown rune event type"):
            get_reader("bitcoin-runes").spends(self.R, 0)

    def test_balance_and_supply(self):
        listing = load("unisat_balance_list.json")
        self.route("balance-list", listing)
        self.route("/info", load("unisat_info.json"))
        r = get_reader("bitcoin-runes")
        rows = {x["runeid"]: int(x["amount"]) for x in listing["data"]["detail"]}
        for rune, amount in list(rows.items())[:3]:
            self.assertEqual(r.token_balance(self.R, rune), amount)
        self.assertEqual(r.token_balance(self.R, "1:999999"), 0)
        self.assertEqual(r.token_supply("923462:1745"), 45000000000000000)

    def test_null_data_is_not_zero(self):
        self.route("balance-list", {"code": 0, "data": None})
        with self.assertRaises(BadReply):
            get_reader("bitcoin-runes").token_balance(self.R, "923462:1745")

    def test_spends_carry_rune_amounts(self):
        self.mempool(load("runes_tx.json"))
        self.route("runes/event", load("unisat_events_82bedea7.json"))
        s, = get_reader("bitcoin-runes").spends(self.R, 0)
        self.assertEqual(s["inputs"][0]["tokens"], [{"token": "975972:1441", "amount": 80000000000000}])
        self.assertEqual(s["outputs"][0]["tokens"], [{"token": "975972:1441", "amount": 79979039189786}])
        self.assertEqual(s["outputs"][2]["tokens"], [{"token": "975972:1441", "amount": 20960810214}])
        self.assertNotIn("prevouts", s)

    def test_lagging_indexer_raises(self):
        events = load("unisat_events_82bedea7.json")
        events["data"].update(height=1, detail=[], total=0)
        self.mempool(load("runes_tx.json"))
        self.route("runes/event", events)
        with self.assertRaises(BadReply):
            get_reader("bitcoin-runes").spends(self.R, 0)


class Doge(Stubbed):
    def test_balance_and_spends(self):
        full = load("doge_full.json")
        self.route("/balance", {"address": LOCK["doge"], "balance": 149505917660})
        self.route("/full", full)
        r = get_reader("doge")
        self.assertEqual(r.native_balance(LOCK["doge"]), 149505917660)
        s, = r.spends(LOCK["doge"], 0)
        self.assertEqual([i["amount"] for i in s["inputs"]], [55000000000, 83300000000])
        self.assertEqual([o["amount"] for o in s["outputs"]], [66691502800, 71608130680])
        self.assertEqual((s["fee"], s["time"]), (366520, 1776177786))

    def test_cut_input_list_is_followed_or_raises(self):
        full = load("doge_full.json")
        tx = full["txs"][0]
        rest = tx["inputs"].pop()
        tx["next_inputs"] = f'https://api.blockcypher.com/v1/doge/main/txs/{tx["hash"]}?instart=1'
        self.route("instart=1", {"inputs": [rest]})
        self.route("/full", full)
        self.assertEqual(len(get_reader("doge").spends(LOCK["doge"], 0)[0]["inputs"]), 2)
        del tx["next_inputs"]
        with self.assertRaises(BadReply):
            get_reader("doge").spends(LOCK["doge"], 0)


class DogeHistory(Stubbed):
    ME = "Dme"

    def server(self, count, page, sender=None):
        """`count` transactions, heights and seconds count..1, served `page` at a time below `before`."""
        def tx(n):
            return {"hash": f"t{n}", "block_height": n, "confirmed": f"1970-01-01T00:00:{n:02d}Z", "fees": 1,
                    "vin_sz": 1, "vout_sz": 1, "inputs": [{"addresses": [sender or self.ME], "output_value": 9}],
                    "outputs": [{"addresses": [self.ME if sender else "Dyou"], "value": 8}]}
        everything = [tx(n) for n in range(count, 0, -1)]

        def reply(url, body):
            before = int(q(url, "before")) if "before=" in url else count + 1
            older = [t for t in everything if t["block_height"] < before]
            # `before` is one above the lowest block already read, so that block comes again
            return {"address": self.ME, "n_tx": count, "txs": older[:page], "hasMore": len(older) > page}
        self.route("/full", reply)

    def test_all_pages_are_read(self):
        self.server(7, 3)
        self.assertEqual(len(get_reader("doge").spends(self.ME, 0)), 7)

    def test_since_boundary(self):
        self.server(5, 10)
        self.assertEqual([s["txid"] for s in get_reader("doge").spends(self.ME, 4)], ["t5", "t4"])

    def test_receiving_is_not_spending(self):
        self.server(3, 10, sender="Dother")
        self.assertEqual(get_reader("doge").spends(self.ME, 0), [])

    def test_balance_is_the_confirmed_one(self):
        self.route("/balance", {"address": self.ME, "balance": 100, "unconfirmed_balance": -40,
                                "final_balance": 60})
        self.assertEqual(get_reader("doge").native_balance(self.ME), 100)


class Firo(Stubbed):
    def test_balance_and_fallback(self):
        self.route("insight", (502, b""))
        self.route("chainz", b"262451.3256629")
        self.assertEqual(get_reader("firo").native_balance(LOCK["firo"]), 26245132566290)

    def test_empty_balance_raises(self):
        self.route("insight", b"")
        self.route("chainz", b"")
        with self.assertRaises(BadReply):
            get_reader("firo").native_balance(LOCK["firo"])

    def test_spends(self):
        raw = load("firo_txs.json")
        tx = raw["txs"][0]
        self.route("/txs?", raw)
        s, = get_reader("firo").spends(LOCK["firo"], 0)
        self.assertEqual(s["txid"], tx["txid"])
        self.assertEqual(sum(i["amount"] for i in s["inputs"]),
                         sum(v["valueSat"] for v in tx["vin"] if v.get("addr") == LOCK["firo"]))
        self.assertEqual([o["amount"] for o in s["outputs"]],
                         [int(Decimal(o["value"]) * 10**8) for o in tx["vout"]])


class FiroHistory(Stubbed):
    ME = "aMe"

    def server(self, count, page, sender=None):
        def tx(n):
            return {"txid": f"t{n}", "blockheight": n, "time": n, "vin": [{"addr": sender or self.ME, "valueSat": 9}],
                    "vout": [{"value": "0.00000008", "scriptPubKey": {"addresses": [self.ME if sender else "aYou"]}}]}
        everything = [tx(n) for n in range(count, 0, -1)]

        def reply(url, body):
            n = int(q(url, "pageNum"))
            return {"pagesTotal": -(-count // page), "txs": everything[n * page:(n + 1) * page]}
        self.route("/txs?", reply)

    def test_all_pages_are_read(self):
        self.server(25, 10)
        self.assertEqual(len(get_reader("firo").spends(self.ME, 0)), 25)

    def test_since_boundary(self):
        self.server(5, 10)
        self.assertEqual([s["txid"] for s in get_reader("firo").spends(self.ME, 4)], ["t5", "t4"])

    def test_receiving_is_not_spending(self):
        self.server(3, 10, sender="aOther")
        self.assertEqual(get_reader("firo").spends(self.ME, 0), [])


class HandshakeHistory(Stubbed):
    """Pending replies have the shape read from hsd.hns.au on 2026-12-24: height -1, time 0, block
    null, each input with its coin; the coin list no longer shows the coin being spent."""
    ME = "hs1qme"

    def tx(self, name, inputs, outputs, height):
        return {"hash": name, "height": height, "time": max(height, 0), "block": None, "fee": 1,
                "inputs": [{"prevout": {"hash": h, "index": i}, "coin": {"address": self.ME, "value": v}}
                           for h, i, v in inputs],
                "outputs": [{"address": a, "value": v} for a, v in outputs]}

    def coin(self, name, index, value, height):
        return {"address": self.ME, "hash": name, "index": index, "value": value, "height": height}

    def chain(self):
        return [self.tx("a", [], [(self.ME, 1000)], 1),
                self.tx("b", [("a", 0, 1000)], [("hs1qx", 100), (self.ME, 899)], 2),
                self.tx("c", [("b", 1, 899)], [("hs1qy", 50), (self.ME, 848)], 3)]

    def serve(self, coins, txs):
        self.route("/coin/address/", coins)
        self.route("/tx/address/", txs)

    def test_pending_spend_does_not_lower_the_confirmed_balance(self):
        pending = self.tx("d", [("c", 1, 848)], [("hs1qz", 800), (self.ME, 47)], -1)
        self.serve([self.coin("d", 1, 47, -1)], self.chain() + [pending])
        self.assertEqual(get_reader("handshake").native_balance(self.ME), 848)

    def test_pending_spend_of_the_only_coin(self):
        pending = self.tx("d", [("c", 1, 848)], [("hs1qz", 848)], -1)
        self.serve([], self.chain() + [pending])
        self.assertEqual(get_reader("handshake").native_balance(self.ME), 848)

    def test_coin_still_listed_while_pending_is_counted_once(self):
        pending = self.tx("d", [("c", 1, 848)], [("hs1qz", 848)], -1)
        self.serve([self.coin("c", 1, 848, 3)], self.chain() + [pending])
        self.assertEqual(get_reader("handshake").native_balance(self.ME), 848)

    def test_mempool_coins_are_not_confirmed_balance(self):
        first = self.tx("d", [("c", 1, 848)], [(self.ME, 847)], -1)
        second = self.tx("e", [("d", 0, 847)], [(self.ME, 846)], -1)
        self.serve([self.coin("e", 0, 846, -1)], self.chain() + [first, second])
        self.assertEqual(get_reader("handshake").native_balance(self.ME), 848)

    def test_block_between_the_two_reads_raises(self):
        self.serve([self.coin("c", 1, 848, -1)], self.chain())
        with self.assertRaises(BadReply):
            get_reader("handshake").native_balance(self.ME)

    def test_address_without_any_history_is_zero(self):
        self.serve([], [])
        self.assertEqual(get_reader("handshake").native_balance(self.ME), 0)

    def test_coins_without_history_raise(self):
        self.serve([self.coin("c", 1, 848, 3)], [])
        with self.assertRaises(BadReply):
            get_reader("handshake").native_balance(self.ME)

    def test_cut_history_raises(self):
        self.route("/coin/address/", [self.coin("c", 1, 848, 3)])
        self.route("/tx/address/", self.chain()[2:])
        with self.assertRaisesRegex(BadReply, "never received"):
            get_reader("handshake").spends(self.ME, 0)

    def test_receiving_is_not_spending_and_since_boundary(self):
        self.route("/coin/address/", [self.coin("c", 1, 848, 3)])
        self.route("/tx/address/", self.chain())
        r = get_reader("handshake")
        self.assertEqual([s["txid"] for s in r.spends(self.ME, 0)], ["c", "b"])
        self.assertEqual([s["txid"] for s in r.spends(self.ME, 3)], ["c"])


class HandshakeShape(Stubbed):
    def test_history_of_the_wrong_shape_is_a_bad_reply(self):
        self.route("/coin/address/", [])
        self.route("/tx/address/", [{"height": 1}])
        with self.assertRaises(BadReply):
            get_reader("handshake").native_balance("hs1qme")


class Handshake(Stubbed):
    def test_balance_and_spends(self):
        coins, txs = load("hsd_coins.json"), load("hsd_txs.json")
        self.route("/coin/address/", coins)
        self.route("/tx/address/", txs)
        r = get_reader("handshake")
        self.assertEqual(r.native_balance(LOCK["handshake"]), sum(c["value"] for c in coins))
        got = r.spends(LOCK["handshake"], 0)
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0]["inputs"] and got[0]["outputs"])

    def test_history_that_does_not_add_up_raises(self):
        coins = load("hsd_coins.json")
        coins[0]["value"] += 1
        self.route("/coin/address/", coins)
        self.route("/tx/address/", load("hsd_txs.json"))
        with self.assertRaises(BadReply):
            get_reader("handshake").spends(LOCK["handshake"], 0)

    def test_empty_coin_list_needs_both_sources(self):
        self.route("ergexplorer", [])
        self.route("hns.au/api/v1/tx/", load("hsd_txs.json"))
        self.route("hns.au", load("hsd_coins.json"))
        self.assertGreater(get_reader("handshake").native_balance(LOCK["handshake"]), 0)


class Evm(Stubbed):
    L = "0x451698faa07fc68301af622a3ad42205f13c6e4b"
    TOKEN = "0x00ea2a20351793c754f1d3f33ef6459642fd78d7"

    def rpc(self, result, code="0x"):
        self.route("publicnode", lambda u, b: {"jsonrpc": "2.0", "id": 1,
                                               "result": code if b"eth_getCode" in b else result})

    def test_balances(self):
        for chain, coin in (("ethereum", "eth"), ("binance", "bnb")):
            self.routes = []
            self.rpc(hex(2267634005531180444))
            r = get_reader(chain)
            self.assertEqual(r.native_balance(self.L), 2267634005531180444)
            self.assertEqual(r.token_balance(self.L, coin), 2267634005531180444)
            self.routes = []
            self.rpc("0x" + format(45000000000000000, "064x"))
            self.assertEqual(r.token_supply(self.TOKEN), 45000000000000000)
            self.assertEqual(r.token_balance(self.L, self.TOKEN), 45000000000000000)
            sent = json.loads(self.calls[-1][1])["params"][0]["data"]
            self.assertEqual(sent, "0x70a08231" + "0" * 24 + self.L[2:])

    def test_call_to_an_address_without_code_is_not_zero(self):
        self.rpc("0x")
        with self.assertRaises(BadReply):
            get_reader("ethereum").token_balance(self.L, self.TOKEN)
        self.routes = []
        self.route("publicnode", {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "x"}})
        with self.assertRaises(BadReply):
            get_reader("ethereum").native_balance(self.L)

    SINCE = 1797756000  # after the oldest (incoming) row of the fixture, before its two sent ones

    def history(self, sent, moved, nonce, code="0x"):
        self.rpc(hex(nonce), code)
        self.route("action=txlist", {"status": "1", "message": "OK", "result": sent})
        self.route("action=tokentx", {"status": "1", "message": "OK", "result": moved})

    def rows(self):
        """(txlist rows, the node's nonce) of the fixture."""
        rows = load("routescan_txlist.json")["result"]
        return rows, max(int(r["nonce"]) for r in rows if r["from"].lower() == self.L) + 1

    def test_spends(self):
        sent, nonce = self.rows()
        moved = load("routescan_tokentx.json")["result"]
        self.history(sent, moved, nonce)
        got = {s["txid"]: s for s in get_reader("ethereum").spends(self.L, self.SINCE)}
        out = next(r for r in moved if r["from"].lower() == self.L)
        s = got[out["hash"]]
        amount = int(out["value"])
        self.assertEqual(s["outputs"], [{"address": out["to"].lower(), "amount": 0, "tokens": [
            {"token": out["contractAddress"].lower(), "amount": amount}]}])
        self.assertTrue(s["input"].startswith("0xa9059cbb"))
        self.assertNotIn(next(r["hash"] for r in moved if r["to"].lower() == self.L), got)
        self.assertEqual(len(got), 2)
        self.assertTrue(all(s["sent_by_addr"] is True for s in got.values()))

    def test_history_behind_the_node_raises(self):
        sent, nonce = self.rows()
        self.history(sent, load("routescan_tokentx.json")["result"], nonce + 1)
        with self.assertRaisesRegex(BadReply, "the node counts"):
            get_reader("ethereum").spends(self.L, self.SINCE)

    TO = "0x" + "ab" * 20
    UNMAPPED = "0x" + "cd" * 20

    def sent(self, nonce, when=None, value="5", input_="0x", to=None, error="0"):
        return {"hash": f"0x{nonce:02x}", "nonce": str(nonce), "from": self.L, "to": to or self.TO, "value": value,
                "input": input_, "isError": error, "timeStamp": str(when or 100 + nonce),
                "blockNumber": str(100 + nonce), "gasUsed": "1", "gasPrice": "1"}

    def token(self, txid, value, contract=None, when=200, to=None):
        return {"hash": txid, "from": self.L, "to": to or self.TO, "value": str(value),
                "contractAddress": contract or self.TOKEN, "timeStamp": str(when), "blockNumber": str(when)}

    def call(self, amount):
        return "0xa9059cbb" + self.TO[2:].rjust(64, "0") + format(amount, "064x")

    def spends(self, sent, moved, nonce, since=0, code="0x"):
        self.history(sent, moved, nonce, code)
        return get_reader("ethereum").spends(self.L, since)

    def test_forged_and_zero_value_logs_are_not_spends(self):
        forged = load("routescan_tokentx_forged.json")["result"]
        self.assertEqual(self.spends([self.sent(0)], forged, 1), self.spends([self.sent(0)], [], 1))
        self.assertEqual(len(self.spends([self.sent(0)], [], 1)), 1)

    def test_mapped_token_moved_by_someone_else_is_kept_and_marked(self):
        got = {s["txid"]: s for s in self.spends([self.sent(0)], [self.token("0xaa", 7),
                                                  self.token("0xaa", 9, self.UNMAPPED)], 1)}
        self.assertEqual((got["0xaa"]["sent_by_addr"], got["0xaa"]["fee"]), (False, None))
        self.assertEqual(got["0xaa"]["inputs"][0]["tokens"], [{"token": self.TOKEN, "amount": 7}])

    def test_unmapped_token_in_an_own_transaction_is_kept(self):
        s, = self.spends([self.sent(0, value="0")], [self.token("0x00", 9, self.UNMAPPED, when=100)], 1)
        self.assertEqual(s["inputs"][0]["tokens"], [{"token": self.UNMAPPED, "amount": 9}])

    def test_transfer_without_its_exact_tokentx_row_raises(self):
        sent = [self.sent(0, value="0", input_=self.call(7), to=self.TOKEN)]
        good = self.token("0x00", 7, when=100)
        self.assertEqual(len(self.spends(sent, [good], 1)), 1)
        for name, row in (("none", None), ("hash", dict(good, hash="0x99")), ("amount", dict(good, value="8")),
                          ("recipient", dict(good, to="0x" + "ee" * 20)),
                          ("contract", dict(good, contractAddress=self.UNMAPPED))):
            with self.subTest(name):
                self.routes = []
                with self.assertRaisesRegex(BadReply, "no row for the transfer"):
                    self.spends(sent, [row] if row else [], 1)

    def test_identical_transfers_in_one_transaction_are_both_counted(self):
        row = self.token("0x00", 7, when=100)
        s, = self.spends([self.sent(0, value="0")], [row, dict(row)], 1)
        self.assertEqual(s["inputs"][0]["tokens"], [{"token": self.TOKEN, "amount": 14}])
        self.assertEqual(len(s["outputs"]), 2)

    def test_list_that_does_not_reach_since_raises(self):
        sent = [self.sent(287), self.sent(288)]
        with self.assertRaisesRegex(BadReply, "does not reach back"):
            self.spends(sent, [], 289)
        self.routes = []
        self.assertEqual(len(self.spends(sent, [], 289, since=388)), 1)

    def test_nonce_gap_in_the_middle_raises(self):
        with self.assertRaisesRegex(BadReply, "gap"):
            self.spends([self.sent(0), self.sent(1), self.sent(3)], [], 4)

    def test_reverted_transaction_moves_nothing(self):
        s, = self.spends([self.sent(0, error="1", input_=self.call(7))], [], 1)
        self.assertEqual((s["failed"], s["outputs"], s["inputs"][0]["amount"], s["fee"]), (True, [], 0, 1))

    def test_receiving_is_not_spending(self):
        incoming = dict(self.sent(0), **{"from": self.TO, "to": self.L})
        self.assertEqual(self.spends([incoming], [dict(self.token("0x00", 7), **{"from": self.TO, "to": self.L})], 0), [])

    def test_since_boundary(self):
        got = self.spends([self.sent(n) for n in range(4)], [], 4, since=102)
        self.assertEqual([s["txid"] for s in got], ["0x03", "0x02"])

    def test_all_pages_are_read(self):
        module = get_reader("ethereum")
        saved, module.PAGE = module.PAGE, 2
        self.addCleanup(setattr, module, "PAGE", saved)
        everything = [self.sent(n) for n in range(4, -1, -1)]

        def reply(url, body):
            end = int(q(url, "endblock")) if "endblock=" in url else 10 ** 9
            rows = [r for r in everything if int(r["blockNumber"]) <= end][:2]
            return {"status": "1", "message": "OK", "result": rows}
        self.rpc(hex(5))
        self.route("action=txlist", reply)
        self.route("action=tokentx", load("routescan_empty.json"))
        self.assertEqual(len(module.spends(self.L, 0)), 5)

    def test_contract_wallet_is_refused(self):
        self.history([], [], 1, code="0x6080")
        with self.assertRaisesRegex(NotAvailable, "contract wallet, history not supported"):
            get_reader("ethereum").spends(self.L, 0)

    def test_history_api_error_is_not_an_empty_list(self):
        self.rpc("0x0")
        self.route("routescan", {"status": "0", "message": "NOTOK", "result": []})
        with self.assertRaises(BadReply):
            get_reader("ethereum").spends(self.L, 0)

    def test_no_records_found_is_accepted(self):
        self.rpc("0x0")
        self.route("routescan", load("routescan_empty.json"))
        self.assertEqual(get_reader("ethereum").spends(self.L, 0), [])


class Binance(Stubbed):
    L = LOCK["binance"]
    SAFE = "0xc7ffbc04430945a9a71b894b02faeedd1043aaec"
    KEY = "TestKey0123456789abcdefTESTKEY00"    # invented
    TOKEN = "0xc8c652bcc20048f27c0fa8d96324e8bab8be5599"    # rsADA
    UNMAPPED = "0x" + "cd" * 20
    TO = "0x" + "ab" * 20
    TIP = 41_000_000

    def setUp(self):
        super().setUp()
        self.b = get_reader("binance")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp, self.now = pathlib.Path(tmp.name), 1_800_000_000
        self.twist = {}    # by source of call data: the reply to a whole batch, or a callable(place in the batch, transaction) for one of it
        for patch in (mock.patch.object(self.b, "CACHE", self.tmp / "cache"), mock.patch.object(self.b, "ENV_FILE", self.tmp / ".env"),
                      mock.patch.object(self.b, "_now", lambda: self.now), mock.patch.dict(os.environ, {"NODEREAL_API_KEY": self.KEY})):
            patch.start()
            self.addCleanup(patch.stop)

    # ---- a stand-in for the sources

    def serve(self, rows, count, to=(), tip=None, code="0x", modules=0, page=1000, cut=None):
        """rows/to: what the source holds from and to the address. count: the node's transaction count or Safe nonce. cut: characters of
        call data that NodeReal lists; the nodes always give it whole."""
        self.routes, self.asked, self.looked, tip = [], [], [], tip or self.TIP
        real = {r["hash"]: {"hash": r["hash"], "blockNumber": r["blockNum"], "from": r["from"], "to": r["to"], "input": r["input"]}
                for r in [*rows, *to] if r["category"] == "external"}
        counts = list(count) if isinstance(count, tuple) else [count]

        def one(source, n, hash_):
            twist = self.twist.get(source, lambda n, t: {"result": t})
            return {"jsonrpc": "2.0", "id": n, **twist(n, copy.deepcopy(real.get(hash_)))}

        def batch_of(source, q):
            self.looked.append((source, [x["params"][0] for x in q]))
            assert {x["method"] for x in q} == {"eth_getTransactionByHash"}
            if source in self.twist and not callable(self.twist[source]):
                return self.twist[source]
            return [one(source, x["id"], x["params"][0]) for x in q][::-1]    # a batch may be answered in any order

        def node(url, body):
            q = json.loads(body)
            if isinstance(q, list):
                return batch_of("publicnode", q)
            if q["method"] == "eth_getCode":
                return {"jsonrpc": "2.0", "id": 1, "result": code}
            if q["method"] == "eth_call" and q["params"][0]["data"].startswith("0xcc2f8452") and modules is not None:
                return {"jsonrpc": "2.0", "id": 1, "result": "0x" + "".join(format(n, "064x") for n in (64, 1, modules))}
            n = None if q["method"] == "eth_call" and q["params"][0]["data"] != "0xaffed0e0" else counts.pop(0) if len(counts) > 1 else counts[0]
            if n is None:
                return {"jsonrpc": "2.0", "id": 1, "error": {"code": 3, "message": "execution reverted"}}
            return {"jsonrpc": "2.0", "id": 1, "result": "0x" + format(n, "064x") if q["method"] == "eth_call" else hex(n)}

        def keyed(url, body):
            q = json.loads(body)
            self.asked.append(q)
            if q["method"] == "eth_blockNumber":
                return {"jsonrpc": "2.0", "id": 1, "result": hex(tip)}
            if q["method"] == "eth_getTransactionByHash":
                twist = self.twist.get("nodereal")
                return twist if twist is not None and not callable(twist) else one("nodereal", 1, q["params"][0])
            p, = q["params"]
            low, high = int(p["fromBlock"], 16), int(p["toBlock"], 16)    # "latest" would fail here, as it does at the source
            assert 0 <= high - low < 2_000_000, "Block range must be less than 2000000"
            held = [r for r in (rows if "fromAddress" in p else to) if low <= int(r["blockNum"], 16) <= high and r["category"] in p["category"]]
            if "contractAddresses" in p:
                held = [r for r in held if r["contractAddress"] == p["contractAddresses"][-1]]    # as the source: only the last counts
            held = [dict(r, input=r["input"][:cut]) if r["category"] == "external" and cut else r for r in held]
            at, size = int(p.get("pageKey", "0")), min(page, int(p["maxCount"], 16))
            more = str(at + size) if at + size < len(held) else ""
            return {"jsonrpc": "2.0", "id": 1, "result": {"pageKey": more, "transfers": held[at:at + size]}}
        self.route("publicnode", node)
        self.route("nodereal", keyed)
        self.route("bnbchain", lambda url, body: batch_of("bnbchain", json.loads(body)))

    def windows(self):
        return [q["params"][0] for q in self.asked if q["method"] == "nr_getAssetTransfers"]

    def row(self, n, category="external", block=None, **more):
        r = {"category": category, "blockNum": hex(block or 40_000_100 + n), "blockTimeStamp": 1_750_000_000 + n, "hash": f"0x{n:064x}",
             "from": self.L, "to": self.TO, "value": "0x5", "asset": "BNB", "gasUsed": 21000, "receiptsStatus": 1, "logIndex": 0, "traceIndex": 0}
        r.update({"external": {"input": "0x", "gasPrice": 2}, "internal": {"type": "call"}, "20": {"contractAddress": self.TOKEN}}[category])
        r.update(more)
        return r

    def call(self, amount):
        return "0xa9059cbb" + self.TO[2:].rjust(64, "0") + format(amount, "064x")

    def spends(self, rows, count, since=0, **more):
        self.serve(rows, count, **more)
        return self.b.spends(self.L, since)

    # ---- saved replies

    def test_saved_replies_of_the_lock_wallet(self):
        rows = load("binance/lock.json")["transfers"]
        got = self.spends(rows, 3, tip=141_345_012)
        self.assertEqual([len(got), got.unproven, len(self.windows())], [3, None, 51])
        token, payout, first = got
        self.assertEqual(token["outputs"], [{"address": "0xf756753b31eb316aeae70c7b8203c683f6d22afa", "amount": 0, "tokens": [
            {"token": "0x034ab5561e64194b583aa2d3b0a0382c7d3ebf8a", "amount": 0x10eb7235e8}]}])
        self.assertEqual((token["fee"], token["time"], token["sent_by_addr"], token["failed"]), (50000000 * 52710, 1798012655, True, False))
        self.assertTrue(token["input"].endswith("a521c213bf4bb5fa351c40067b9f62532d4bf60271281818c55403d722f2ad43"))
        self.assertEqual(payout["input"], "0x394d11e9ce6ba4beb1558a3872502e6d01ea9f77e3f1a94583710ef0395dd08f")
        self.assertEqual((first["outputs"], first["inputs"][0]["amount"]),
                         ([{"address": "0x5f64a7a5fdaa1cf64e4507e7ca5be164e59efbbf", "amount": 0x670758aa7c8000, "tokens": []}], 0x670758aa7c8000))
        self.assertIn("1 of a contract not in the token map, 1 of amount zero", " ".join(got.notes))

    def test_saved_replies_of_the_contract_wallet(self):
        rows, calls = (load(f"binance/safe-{side}.json")["transfers"] for side in ("from", "to"))
        self.serve(rows, 2, to=calls, tip=67_000_000, code="0x6080")
        got = self.b.spends(self.SAFE, 0)
        owners, paid = got
        self.assertEqual(paid["outputs"], [{"address": "0x153cf7ab447c9758c26b1fbd99b4f9f866ed7799", "amount": 9926973200000000, "tokens": []}])
        self.assertEqual((paid["sent_by_addr"], paid["fee"], paid["input"], got.unproven), (False, None, None, None))
        self.assertEqual((owners["txid"][:10], owners["outputs"], owners["sent_by_addr"], owners["fee"]), ("0x458f523b", [], True, None))
        self.assertRegex(owners["input"], "^0x0d582f130{24}224e5ef8.*6$")    # the inner call: an owner added, threshold 6
        self.assertIn("2 executions found", " ".join(got.notes))
        for name, change in (("counts 3 executions", {"count": 3}), ("modules", {"modules": 1}), ("no such row", {"rows": []}),
                             ("does not answer nonce", {"count": None})):
            with self.subTest(name):
                self.serve(**{"rows": rows, "count": 2, "to": calls, "tip": 67_000_000, "code": "0x6080", "modules": 0, **change})
                self.now += 90_000
                got = self.b.spends(self.SAFE, 0)
                self.assertRegex(got.unproven, name)
                self.assertEqual(len(got), {"no such row": 1, "does not answer nonce": 1}.get(name, 2))

    # ---- windows, paging, the saved table

    def test_windows_are_numeric_and_leave_no_block_out(self):
        self.spends([self.row(0)], 1, tip=47_000_000)
        seen = [(int(w["fromBlock"], 16), int(w["toBlock"], 16)) for w in self.windows()]
        self.assertEqual((seen[0][0], seen[-1][1]), (self.b.START, 47_000_000))
        self.assertTrue(all(b[0] == a[1] + 1 for a, b in zip(seen, seen[1:])))
        self.assertTrue(all(high - low < 2_000_000 for low, high in seen))

    def test_all_pages_are_read(self):
        self.assertEqual(len(self.spends([self.row(n) for n in range(5)], 5, page=2)), 5)
        asked = [(",".join(w["category"]), w.get("pageKey"), w.get("contractAddresses")) for w in self.windows()]
        self.assertEqual(asked[:5], [("external,internal,20", None, None), ("external", None, None), ("external", "2", None),
                                     ("external", "4", None), ("internal", None, None)])
        self.assertEqual(asked[5:], [("20", None, [t]) for t in self.b.TOKENS])    # one by one: of a list only the last counts
        self.assertEqual((len(self.b.TOKENS), "bnb" in self.b.TOKENS), (56, False))

    def test_paging_that_does_not_advance_raises(self):
        self.serve([], 0)
        self.routes.insert(0, ("nodereal", lambda u, b: {"id": 1, "result": hex(self.TIP) if b"eth_blockNumber" in b else {"pageKey": "x", "transfers": []}}))
        with self.assertRaisesRegex(BadReply, "did not advance"):
            self.b.spends(self.L, 0)

    def test_second_read_uses_the_table_and_a_later_one_reads_only_the_end(self):
        rows = [self.row(0), self.row(1, block=46_900_000)]
        self.spends(rows, 2, tip=47_000_000)
        self.now += 80_000
        got = self.spends(rows, 2, tip=47_100_000)
        self.assertEqual((len(got), self.asked), (2, []))
        self.assertIn("the saved table was used", " ".join(got.notes))
        self.now += 10_000    # a day is over: read, though the count stands still, and see a transferFrom
        got = self.spends(rows + [self.row(7, "20", block=47_050_000)], 2, tip=47_100_000)
        self.assertEqual((len(got), len(self.windows()), int(self.windows()[0]["fromBlock"], 16)), (3, 1, 46_000_001))
        got = self.spends(rows + [self.row(2, block=47_200_000)], 3, tip=47_300_000)    # the count moved
        self.assertEqual((len(got), len(self.windows())), (3, 1))    # and the row that is gone from the overlap is dropped

    def test_a_broken_read_goes_on_where_it_stopped(self):
        self.serve([self.row(0)], 1, tip=47_000_000)
        real, n = self.routes[1][1], []

        def breaks(url, body):
            n.append(1)
            return (500, b"busy") if len(n) == 4 else real(url, body)
        self.routes[1] = ("nodereal", breaks)
        with self.assertRaisesRegex(SourceError, "HTTP 500"):
            self.b.spends(self.L, 0)
        self.assertEqual(len(n), 4)    # not sent again
        self.assertEqual(len(self.spends([self.row(0)], 1, tip=47_000_000)), 1)
        self.assertEqual(int(self.windows()[0]["fromBlock"], 16), 40_000_000 + 2 * self.b.SPAN - self.b.OVERLAP)

    def test_since_filters_the_checked_whole(self):
        rows = [self.row(n) for n in range(4)]
        self.assertEqual([s["time"] for s in self.spends(rows, 4, since=1_750_000_002)], [1_750_000_003, 1_750_000_002])
        self.b._file(self.L, "from").unlink()
        with self.assertRaisesRegex(BadReply, "the node counts 4"):
            self.spends(rows[1:], 4, since=1_750_000_002)

    # ---- completeness

    def test_missing_or_surplus_sent_transaction_raises(self):
        for rows, count in (([self.row(0)], 2), ([], 1), ([self.row(0), self.row(1)], 1)):
            with self.subTest(count=count), self.assertRaisesRegex(BadReply, "the node counts"):
                self.spends(rows, count)
            with self.assertRaises(BadReply):    # and still the next time: a failed check is not saved as good
                self.b.spends(self.L, 0)

    def test_transaction_sent_during_the_read_is_accepted(self):
        self.assertEqual(len(self.spends([self.row(0), self.row(1)], (1, 2))), 2)
        self.b._file(self.L, "from").unlink()
        self.assertEqual(len(self.spends([self.row(0)], (1, 2))), 1)

    def test_transfer_without_its_exact_token_row_raises(self):
        sent = self.row(0, to=self.TOKEN, value="0x0", input=self.call(7))
        good = self.row(0, "20", value="0x7")
        s, = self.spends([sent, good], 1)
        self.assertEqual(s["inputs"][0]["tokens"], [{"token": self.TOKEN, "amount": 7}])
        for name, token in (("none", None), ("hash", dict(good, hash="0x" + "9" * 64)), ("amount", dict(good, value="0x8")),
                            ("recipient", dict(good, to="0x" + "ee" * 20)), ("contract", dict(good, contractAddress=self.UNMAPPED))):
            with self.subTest(name), self.assertRaisesRegex(BadReply, "no token row for the transfer"):
                self.now += 90_000
                self.spends([sent] + ([token] if token else []), 1)

    def test_a_row_listed_twice_raises(self):
        with self.assertRaisesRegex(BadReply, "listed twice"):
            self.spends([self.row(0), self.row(0)], 1)

    def test_rows_that_do_not_belong_raise(self):
        for change in ({"from": self.TO}, {"receiptsStatus": None}, {"value": "5"}, {"hash": "0x1"}, {"category": "external", "input": None}):
            with self.subTest(change), self.assertRaises(BadReply):
                self.spends([self.row(0, **change)], 1)
        with self.assertRaisesRegex(BadReply, "unknown internal call type"):
            self.spends([self.row(0, "internal", type="jump")], 0)

    # ---- what counts as a spend

    def test_stray_token_rows(self):
        got = self.spends([self.row(0), self.row(1, "20", value="0x0"), self.row(2, "20", contractAddress=self.UNMAPPED),
                           self.row(3, "20", value="0x7"), self.row(4, "20", value="0x9", logIndex=1), self.row(4, "20", contractAddress=self.UNMAPPED)], 1)
        got = {int(s["txid"], 16): s for s in got}
        self.assertEqual(sorted(got), [0, 3, 4])    # a mapped token really moved by someone else is kept
        self.assertEqual((got[3]["sent_by_addr"], got[3]["fee"], got[3]["input"]), (False, None, None))
        self.assertEqual(got[4]["inputs"][0]["tokens"], [{"token": self.TOKEN, "amount": 9}])
        self.b._file(self.L, "from").unlink()
        s, = self.spends([self.row(0, value="0x0"), self.row(0, "20", contractAddress=self.UNMAPPED)], 1)    # its own transaction
        self.assertEqual(s["inputs"][0]["tokens"], [{"token": self.UNMAPPED, "amount": 5}])

    def test_failed_transaction_moves_nothing(self):
        s, = self.spends([self.row(0, receiptsStatus=0, input=self.call(7)), self.row(0, "internal")], 1)
        self.assertEqual((s["failed"], s["outputs"], s["inputs"][0]["amount"], s["fee"]), (True, [], 0, 42000))

    def test_internal_frames(self):
        got = self.spends([self.row(0, "internal"), self.row(1, "internal", type="delegatecall"), self.row(2, "internal", value="0x0")], 0)
        self.assertEqual([(int(s["txid"], 16), s["outputs"][0]["amount"], s["sent_by_addr"]) for s in got], [(0, 5, False)])

    def test_dropped_tokens_are_named(self):
        got = self.spends([self.row(n, "20", contractAddress=self.UNMAPPED, value=hex(100 + n)) for n in range(7)], 0)
        note, = [n for n in got.notes if "newest" in n]
        self.assertIn("the newest 5 of 7: 106 units of " + self.UNMAPPED + f" in 0x{6:064x}; 105 units", note)
        self.assertNotIn("101 units", note)

    # ---- a window with more rows than one reply holds

    def flood(self, fake, **more):
        """36 sent transactions and `fake` logs of an unmapped token. When several categories are asked for, the external list
        starts again after a page that held token rows only, as the source does."""
        rows = [self.row(n, **more) for n in range(36)]
        rows += [self.row(99, "20", contractAddress=self.UNMAPPED, logIndex=i) for i in range(fake)] + [self.row(50, "20", value="0x9")]
        self.serve(rows, 36)
        plain = self.routes[1][1]

        def keyed(url, body):
            q = json.loads(body)
            if q["method"] == "eth_blockNumber" or len(q["params"][0]["category"]) == 1:
                return plain(url, body)
            self.asked.append(q)
            sent, tokens = rows[:36], rows[36:]
            a, b = json.loads(q["params"][0].get("pageKey", "[0, 0]"))
            page = sent[a:a + 1000]
            token = tokens[b:b + 1000 - len(page)]
            b += len(token)
            return {"id": 1, "result": {"transfers": page + token,
                                        "pageKey": json.dumps([a + len(page) if page else 0, b]) if b < len(tokens) else ""}}
        self.routes[1] = ("nodereal", keyed)

    def test_a_flood_of_foreign_token_logs_does_not_stop_the_read(self):
        for fake in (900, 1_900, 1_965, 3_000, 30_000):
            with self.subTest(fake):
                self.now += 90_000
                self.b._file(self.L, "from").unlink(missing_ok=True)
                self.flood(fake)
                got = self.b.spends(self.L, 0)
                self.assertEqual((len(got), got.unproven), (37, None))
                said = f"blocks {self.b.START} to {self.TIP} hold more transfers than one reply: tokens outside the token map were not looked at"
                self.assertEqual(said in " ".join(got.notes), fake > 963)
                self.assertEqual(len(self.windows()), 1 if fake < 963 else 59)
        self.flood(30_000)
        self.assertIn(said, " ".join(self.b.spends(self.L, 0).notes))    # the saved table says so as well
        self.assertEqual(self.asked, [])

    def test_the_note_covers_only_blocks_read_that_way(self):
        d = {"mapped_only": [[10, 20], [30, 40]]}
        self.assertEqual([self.b._cut(d, low) for low in (10, 15, 30, 50)], [[], [[10, 14]], [[10, 20]], [[10, 20], [30, 40]]])

    def test_a_transfer_of_a_foreign_token_in_a_flooded_window_is_a_spend_that_moved_nothing(self):
        self.flood(3_000, to=self.UNMAPPED, value="0x0", input=self.call(7))
        got = self.b.spends(self.L, 0)
        self.assertEqual((len(got), got[-1]["outputs"], got[-1]["input"]), (37, [], self.call(7)))
        self.now += 90_000
        self.flood(3_000, to=self.TOKEN, value="0x0", input=self.call(7))    # a mapped one was asked for: its row must be there
        with self.assertRaisesRegex(BadReply, "no token row for the transfer"):
            self.b.spends(self.L, 0)

    def test_rows_not_asked_for_raise(self):
        for left_out in ("contractAddresses", "category"):    # the source ignores one part of the question
            self.now += 90_000
            self.flood(3_000)
            plain = self.routes[1][1]

            def ignores(url, body):
                q = json.loads(body)
                if left_out == "contractAddresses" and "contractAddresses" in body.decode():
                    del q["params"][0]["contractAddresses"]
                elif left_out == "category" and q["params"] and q["params"][0]["category"] == ["external"]:
                    return {"id": 1, "result": {"transfers": [self.row(50, "20")], "pageKey": ""}}
                return plain(url, json.dumps(q))
            self.routes[1] = ("nodereal", ignores)
            with self.subTest(left_out), self.assertRaisesRegex(BadReply, "category or token not asked for"):
                self.b.spends(self.L, 0)

    def test_page_cap_raises_and_is_not_paid_for_again_within_the_hour(self):
        def endless(url, body):
            q = json.loads(body)
            self.asked.append(q)
            n = int(q["params"][0].get("pageKey", "0")) if q["params"] else 0
            return {"id": 1, "result": hex(self.TIP) if q["method"] == "eth_blockNumber" else {"transfers": [], "pageKey": str(n + 1)}}
        self.serve([], 0)
        self.routes[1] = ("nodereal", endless)
        for wait, calls in ((0, 1 + self.b.MAX_PAGES), (3_599, 0), (1, 1 + self.b.MAX_PAGES)):
            self.now += wait
            self.asked.clear()
            with self.assertRaisesRegex(BadReply, "more than 20 pages in blocks"):
                self.b.spends(self.L, 0)
            self.assertEqual(len(self.windows()), calls)

    def test_a_row_outside_the_asked_blocks_raises(self):
        for block in (self.b.START - 1, self.TIP + 1):
            self.serve([], 1)
            self.routes[1] = ("nodereal", lambda u, b: {"id": 1, "result": hex(self.TIP) if b"eth_blockNumber" in b else
                                                       {"transfers": [self.row(0, block=block)], "pageKey": ""}})
            self.now += 90_000
            with self.assertRaisesRegex(BadReply, "is outside"):
                self.b.spends(self.L, 0)

    def test_calls_to_the_keyed_source_are_two_seconds_apart(self):
        self.spends([self.row(0)], 1, tip=43_000_000)    # one block number, two windows
        self.assertEqual(len([s for s in self.sleeps if 1.5 < s <= 2.0]), 2)

    # ---- failed and unproven checks

    def test_a_failed_check_stands_for_an_hour_while_the_count_stands_still(self):
        def asked(count, wait=0):
            self.now += wait
            with self.assertRaises(BadReply) as e:
                self.spends([self.row(0)], count)
            return len(self.asked), str(e.exception)
        first, again = asked(2), asked(2, 3_599)
        self.assertEqual((first[0], again[0]), (2, 0))
        self.assertTrue(again[1].startswith(first[1]))
        self.assertIn("not asked again before", again[1])
        self.assertEqual(asked(2, 1)[0], 2)    # the hour is over
        self.assertEqual(asked(3)[0], 2)       # the count moved
        self.assertEqual(len(self.spends([self.row(0), self.row(1), self.row(2), self.row(3)], 4)), 4)
        self.spends([], 4)
        self.assertEqual(self.asked, [])       # good again, and used as such

    def test_an_unproven_check_stands_for_an_hour_and_is_never_saved_as_good(self):
        exec_ = self.executed(0, self.TOKEN, 0, "0x095ea7b3" + "0" * 128)
        for wait, count, calls in ((0, 2, 3), (3_599, 2, 0), (1, 2, 3), (0, 1, 3), (3_600, 1, 0)):
            self.now += wait
            got = self.safe([exec_], [], count)
            self.assertEqual((len(self.asked), len(got)), (calls, 1), (wait, count))
            self.assertEqual(got.unproven, "the Safe counts 2 executions, 1 direct execTransaction calls were found" if count == 2 else None)

    def test_a_call_without_an_answer_is_not_a_failed_check(self):
        for reply in ((500, b"busy"), {"id": 1, "error": {"code": -32005, "message": "m"}}):
            self.serve([], 0)
            self.routes.insert(0, ("nodereal", reply))
            for _ in range(2):
                self.calls.clear()
                with self.assertRaises(readers.ReaderError):
                    self.b.spends(self.L, 0)
                self.assertEqual(sum("nodereal" in c[0] for c in self.calls), 1)

    def test_a_reused_table_says_what_it_can_miss(self):
        text = f"tokens moved by someone else's transaction after {self.b._utc(self.now)} are not seen"
        self.assertNotIn(text, self.spends([self.row(0)], 1).notes)
        self.now += 80_000
        self.assertIn(text, self.spends([self.row(0)], 1).notes)

    def test_a_delegated_wallet_is_unproven_and_not_refused(self):
        code = "0xef0100" + "11" * 20
        for count in (1, 2, 2):
            got = self.spends([self.row(0)], count, code=code)
            self.assertEqual((len(got), got.unproven), (1, "delegated wallet: its nonce also counts authorizations"))
            self.assertNotIn("delete", " ".join(got.notes))
            self.assertNotIn("as many as", " ".join(got.notes))
        self.assertEqual(self.asked, [])    # it stands for an hour as well
        self.now += 90_000
        with self.assertRaisesRegex(BadReply, "no token row") as e:
            self.spends([self.row(0, to=self.TOKEN, value="0x0", input=self.call(7))], 1, code=code)
        self.assertNotIn("delete", str(e.exception))

    # ---- a Safe

    def executed(self, n, to, value, data, operation=0, **more):
        """A transaction of an outsider that calls execTransaction on the Safe."""
        data, size = data[2:], len(data) // 2 - 1
        data += "0" * (-len(data) % 64)
        words = [int(to, 16), value, 320, operation, 0, 0, 0, 0, 0, 352 + len(data) // 2, size]
        call = "0x6a761202" + "".join(format(w, "064x") for w in words) + data + "0" * 64
        return self.row(n, **{"from": self.TO, "to": self.SAFE, "value": "0x0", "input": call, **more})

    def safe(self, calls, rows, count, **more):
        self.serve([dict(r, **{"from": self.SAFE}) for r in rows], count, to=calls, code="0x6080", **more)
        return self.b.spends(self.SAFE, 0)

    def test_executions_of_a_safe_that_are_no_payment_are_spends(self):
        approve, owner = "0x095ea7b3" + self.call(1)[10:], "0x0d582f13" + self.call(1)[10:]
        for to, data in ((self.TOKEN, approve), (self.SAFE, owner)):
            self.now += 90_000
            got = self.safe([self.executed(0, to, 0, data)], [], 1)
            self.assertEqual([(s["input"], s["sent_by_addr"], s["outputs"], s["fee"]) for s in got], [(data, True, [], None)])
            self.assertIsNone(got.unproven)
            self.assertIn("1 of them made some other call", " ".join(got.notes))
        self.now += 90_000
        foreign = self.row(0, "20", contractAddress=self.UNMAPPED, value="0x7")
        s, = self.safe([self.executed(0, self.UNMAPPED, 0, self.call(7))], [foreign], 1)
        self.assertEqual((s["input"], s["sent_by_addr"], s["outputs"][0]["tokens"]), (self.call(7), True, [{"token": self.UNMAPPED, "amount": 7}]))
        self.now += 90_000    # rows of a plain payment's own transaction are kept as well
        s, = self.safe([self.executed(0, self.TO, 5, "0x")], [self.row(0, "internal"), foreign], 1)
        self.assertEqual((s["sent_by_addr"], len(s["outputs"])), (False, 2))

    def test_what_makes_a_safe_unproven(self):
        swap = "0x610b5925" + "0" * 24 + "ee" * 20
        pay = [self.executed(n, self.TO, 5, "0x") for n in range(2)]
        paid = [self.row(n, "internal") for n in range(2)]
        for calls, rows, count, more, want in (
                ([self.executed(0, self.SAFE, 0, swap)], [], 1, {}, "enables a module"),
                ([self.executed(0, self.TO, 0, "0x8d80ff0a", 1)], [], 1, {}, "delegatecall"),
                ([self.executed(0, self.TOKEN, 0, self.call(7))], [], 1, {}, "should transfer a token"),
                ([self.executed(0, self.TOKEN, 0, self.call(7))], [self.row(0, "20", value="0x8")], 1, {}, "should transfer a token"),
                (pay, paid, 1, {}, "counts 1 executions, 2 direct"),
                ([pay[0], dict(pay[1], receiptsStatus=0)], paid[:1], 2, {}, "counts 2 executions, 1 direct"),
                (pay, paid, 2, {"modules": None}, "could not be read"), (pay, paid, 2, {}, None),
                ([self.executed(0, self.TOKEN, 0, self.call(7))], [self.row(0, "20", value="0x7")], 1, {}, None),
                ([self.executed(0, self.TO, 0, swap)], [], 1, {}, None)):    # another contract's enableModule is no module of this Safe
            with self.subTest(want):
                self.now += 90_000
                got = self.safe(calls, rows, count, **more)
                self.assertRegex(got.unproven, want) if want else self.assertIsNone(got.unproven)

    # ---- the call data, from the chain's own nodes

    A, B, CUT = "bsc-rpc.publicnode.com", "bsc-dataseed.bnbchain.org", 22

    def paid(self, n, **more):
        """A token payout with bytes after the transfer(), as the bridge writes them, and its token row."""
        return [self.row(n, to=self.TOKEN, value="0x0", input=self.call(7 + n) + f"{n:064x}", **more), self.row(n, "20", value=hex(7 + n), **more)]

    def stand_ins(self):
        return [q["params"][0] for q in self.asked if q["method"] == "eth_getTransactionByHash"]

    def saved(self, side="from", addr=None):
        return json.loads(self.b._file(addr or self.L, side).read_text())

    def marks(self, **more):
        return [r.get("confirmed") for r in self.saved(**more)["rows"] if r["kind"] == "external"]

    def before_the_change(self, read):
        """What `read` gave and saved while the call data was taken from NodeReal as it stood there."""
        with mock.patch.object(self.b, "_fill", lambda key, tables, used: ""):
            return read()

    def cut_table(self):
        """The saved table as the failed runs left it: the older payout whole, the newer one cut, no mark, and the note."""
        old, new = self.paid(0), self.paid(1, block=46_900_000)
        self.before_the_change(lambda: self.spends(old, 1, tip=45_000_000))
        with self.assertRaisesRegex(BadReply, "short transfer") as e:
            self.before_the_change(lambda: self.spends(old + new, 2, tip=47_000_000, cut=self.CUT))
        d = self.saved()
        self.assertEqual([len(r["input"]) for r in d["rows"] if r["kind"] == "external"], [202, self.CUT])
        self.assertEqual((self.marks(), d["failed"]["raised"], d["failed"]["count"], d["failed"]["why"]), ([None, None], True, 2, str(e.exception)))
        return old + new

    def test_the_first_read_of_a_cut_table_needs_no_new_history(self):
        for wait in (0, 1_800, 3_600, 80_000):    # the note still stands, or no longer does
            with self.subTest(wait):
                self.b._file(self.L, "from").unlink(missing_ok=True)
                rows = self.cut_table()
                self.now += wait
                got = self.spends(rows, 2, tip=47_100_000, cut=self.CUT)
                self.assertEqual(self.asked, [])
                self.assertEqual(self.looked, [(h, [rows[0]["hash"], rows[2]["hash"]]) for h in ("publicnode", "bnbchain")])
                self.assertEqual([s["outputs"] for s in got], [[{"address": self.TO, "amount": 0, "tokens": [{"token": self.TOKEN, "amount": n}]}] for n in (8, 7)])
                self.assertEqual([s["input"] for s in got], [rows[2]["input"], rows[0]["input"]])
                self.assertEqual(self.marks(), [True, True])
                self.assertEqual([r["input"] for r in self.saved()["rows"] if r["kind"] == "external"], [rows[0]["input"], rows[2]["input"]])
                self.assertEqual((self.saved()["checked"], "failed" in self.saved()), (2, False))
                self.assertIn(f"call data: 2 transactions looked up in this read, on {self.A} and {self.B}, which must agree; "
                              f"0 taken from the saved table; {self.b.HOST} did not stand in", got.notes)
                again = self.spends(rows, 2, tip=47_100_000, cut=self.CUT)
                self.assertEqual((self.asked, self.looked, again), ([], [], got))
                self.assertIn("call data: none looked up in this read, 2 taken from the saved table", again.notes)

    def test_a_cut_table_whose_count_moved_is_read_as_usual(self):
        rows = self.cut_table() + self.paid(2, block=47_050_000)
        got = self.spends(rows, 3, tip=47_100_000, cut=self.CUT)
        self.assertEqual((len(got), len(self.windows()), self.marks()), (3, 1, [True] * 3))

    def test_a_cut_table_older_than_a_day_is_read_as_usual(self):
        rows = self.cut_table()
        self.now += 86_400
        self.assertEqual((len(self.spends(rows, 2, tip=47_100_000, cut=self.CUT)), len(self.windows())), (2, 1))

    def test_a_hold_for_another_reason_stands_though_call_data_is_missing(self):
        rows = self.paid(0)
        with self.assertRaisesRegex(BadReply, "the node counts 2") as first:
            self.before_the_change(lambda: self.spends(rows, 2))
        self.now += 3_599
        with self.assertRaises(BadReply) as e:
            self.spends(rows, 2)
        self.assertTrue(str(e.exception).startswith(str(first.exception)))
        self.assertIn("not asked again before", str(e.exception))
        self.assertEqual((self.asked, self.looked), ([], []))
        self.now += 1
        with self.assertRaisesRegex(BadReply, "the node counts 2"):
            self.spends(rows, 2)
        self.assertEqual(len(self.asked), 2)

    def test_a_transfer_that_is_really_short_is_held_like_any_failed_check(self):
        rows = [self.row(0, to=self.TOKEN, input="0xa9059cbb" + "00" * 6)]
        for wait, calls, looked in ((0, 2, 2), (3_599, 0, 0), (1, 2, 0)):
            self.now += wait
            with self.assertRaisesRegex(BadReply, "short transfer"):
                self.spends(rows, 1)
            self.assertEqual((len(self.asked), len(self.looked)), (calls, looked))

    def test_two_nodes_that_differ(self):
        rows = self.paid(0) + self.paid(1)
        self.twist["bnbchain"] = lambda n, t: {"result": dict(t, input=t["input"][:-1] + "f") if t["hash"] == rows[2]["hash"] else t}
        want = f"^{rows[2]['hash']}: {self.A} and {self.B} give different call data"
        with self.assertRaisesRegex(BadReply, want):
            self.spends(rows, 2, cut=self.CUT)
        self.assertEqual((self.marks(), len(self.windows()), self.stand_ins()), ([True, None], 1, []))
        self.assertEqual([len(r["input"]) for r in self.saved()["rows"] if r["kind"] == "external"], [202, self.CUT])
        with self.assertRaisesRegex(BadReply, want):    # looked up again at once, and no new history is paid for
            self.spends(rows, 2, cut=self.CUT)
        self.assertEqual((self.asked, [h for _, h in self.looked]), ([], [[rows[2]["hash"]]] * 2))
        self.twist.clear()
        self.assertEqual((len(self.spends(rows, 2, cut=self.CUT)), self.asked), (2, []))

    def test_one_bad_transaction_does_not_cost_the_others_their_call_data(self):
        rows = [self.row(n) for n in range(3)]
        self.before_the_change(lambda: self.spends(rows, 3))
        self.twist["bnbchain"] = lambda n, t: {"result": dict(t, input="0x12") if t["hash"] == rows[0]["hash"] else t}
        for looked in (3, 1):    # no paid read here: the table is still good for its list of transactions
            with self.assertRaisesRegex(BadReply, "give different call data"):
                self.spends(rows, 3)
            self.assertEqual((self.asked, [len(h) for _, h in self.looked], self.marks()), ([], [looked] * 2, [None, True, True]))

    def test_a_check_that_fails_after_the_cut_table_was_filled_is_held(self):
        rows = self.cut_table()
        d = self.saved()
        d["rows"] = [r for r in d["rows"] if r["kind"] == "external"]
        self.b._save(d)
        self.now += 1_800
        for held in (False, True):
            with self.assertRaisesRegex(BadReply, "no token row for the transfer") as e:
                self.spends(rows, 2, cut=self.CUT)
            self.assertEqual("not asked again before " + self.b._utc(self.now + 3_600) in str(e.exception), held)
            self.assertEqual(self.asked, [])

    def test_upper_case_is_the_same_call_data(self):
        self.twist["bnbchain"] = lambda n, t: {"result": dict(t, input="0x" + t["input"][2:].upper(), **{"from": "0x" + t["from"][2:].upper()})}
        self.assertEqual(self.spends(self.paid(0), 1, cut=self.CUT)[0]["input"], self.paid(0)[0]["input"])

    def test_nodereal_stands_in_for_one_node(self):
        rows = self.paid(0) + self.paid(1)
        whole = [rows[0]["hash"], rows[2]["hash"]]
        archive = {"error": {"code": -32000, "message": "Archive requests require a personal token"}}
        for node, host in (("publicnode", self.A), ("bnbchain", self.B)):
            for name, twist, asked, tries in (
                    ("HTTP 503", (503, b"busy"), whole, 2), ("HTTP 403", (403, b"no"), whole, 1), ("timeout", TimeoutError("t"), whole, 2),
                    ("one error object", {"error": {"code": 1}}, whole, 2), ("a short batch", [{"id": 1, "result": None}], whole, 2),
                    ("a reply too many", [{"id": n, "result": None} for n in (1, 2, 2)], whole, 2),
                    ("an error beside a result", lambda n, t: {"result": t} | (archive if n == 2 else {}), whole[1:], 1),
                    ("an error for one", lambda n, t: archive if n == 2 else {"result": t}, whole[1:], 1),
                    ("null for one", lambda n, t: {"result": None if n == 2 else t}, whole[1:], 1),
                    ("not mined there", lambda n, t: {"result": dict(t, blockNumber=None) if n == 1 else t}, whole[:1], 1)):
                with self.subTest(name, node=node):
                    self.b._file(self.L, "from").unlink(missing_ok=True)
                    self.twist = {node: twist}
                    got = self.spends(rows, 2, cut=self.CUT)
                    self.assertEqual(([s["input"] for s in got], self.marks()), ([rows[2]["input"], rows[0]["input"]], [True, True]))
                    self.assertEqual((self.stand_ins(), sum(h == node for h, _ in self.looked)), (asked, tries))
                    self.assertIn(f"{self.b.HOST} stood in for {host} for {len(asked)} of them", " ".join(got.notes))
                    self.assertIn(self.b.CALLS + f"1 eth_blockNumber, {len(asked)} eth_getTransactionByHash, 1 nr_getAssetTransfers "
                                  f"({255 + 15 * len(asked)} units)", got.notes)

    def test_the_stand_in_must_agree_too(self):
        rows = self.paid(0)
        for name, twist, want in (("other data", lambda n, t: {"result": dict(t, input=t["input"] + "00")}, "give different call data"),
                                  ("cut", lambda n, t: {"result": dict(t, input=t["input"][:22])}, "give different call data"),
                                  ("other block", lambda n, t: {"result": dict(t, blockNumber="0x1")}, "it is in block 1"),
                                  ("not mined", lambda n, t: {"result": dict(t, blockNumber=None)}, "not in a block"),
                                  ("unknown", lambda n, t: {"result": None}, "no result, asked for")):
            with self.subTest(name):
                self.now += 90_000
                self.twist = {"publicnode": (503, b"busy"), "nodereal": twist}
                with self.assertRaisesRegex(BadReply, want) as e:
                    self.spends(rows, 1, cut=self.CUT)
                self.assertIn(rows[0]["hash"], str(e.exception))
                self.assertEqual(self.marks(), [None])

    def test_a_stand_in_without_an_answer_is_tried_again_without_a_new_history(self):
        self.twist = {"publicnode": (503, b"busy"), "nodereal": (500, b"busy")}
        with self.assertRaisesRegex(SourceError, "eth_getTransactionByHash: HTTP 500$"):    # the words that checks/reserves.py tries again for
            self.spends(self.paid(0), 1, cut=self.CUT)
        self.assertEqual(len(self.windows()), 1)
        self.twist.pop("nodereal")
        got = self.spends(self.paid(0), 1, cut=self.CUT)
        self.assertEqual(len(got), 1)
        self.assertIn(f"tokens moved by someone else's transaction after {self.b._utc(self.now)} are not seen", got.notes)
        self.assertEqual((len(self.windows()), len(self.stand_ins())), (0, 1))

    def test_both_nodes_down(self):
        self.twist = {"publicnode": (503, b"SECRET"), "bnbchain": TimeoutError("SECRET 192.0.2.7")}
        with self.assertRaises(BadReply) as e:
            self.spends(self.paid(0), 1, cut=self.CUT)
        self.assertEqual(str(e.exception), f"neither {self.A} nor {self.B} gave the call data of 1 transactions, the first "
                         f"{0:#066x}; {self.A}: HTTP 503; {self.B}: no answer")
        self.assertEqual((self.stand_ins(), self.marks()), ([], [None]))

    def test_a_list_that_is_not_the_beginning_of_the_call_data(self):
        rows = self.paid(0)
        self.twist = {h: lambda n, t: {"result": dict(t, input="0x1234" + t["input"][6:])} for h in ("publicnode", "bnbchain")}
        with self.assertRaisesRegex(BadReply, f"^{rows[0]['hash']}: the call data {self.b.HOST} lists is not the beginning"):
            self.spends(rows, 1, cut=self.CUT)
        self.assertEqual(self.marks(), [None])

    def test_a_node_that_gives_something_else_than_the_transaction(self):
        rows = self.paid(0)
        for change, want in (({"hash": f"0x{9:064x}"}, "another transaction"), ({"blockNumber": "0x1"}, "it is in block 1"), ({"from": self.TO}, "is not the wallet"),
                             ({"input": "SECRET"}, "not a transaction with call data"), ({"input": "0x123"}, "not a transaction with call data"),
                             ({"blockNumber": "SECRET"}, "not a transaction with call data"), ({"input": None}, "not a transaction with call data"),
                             ({"blockNumber": "0x" + "f" * 5000}, "not a transaction with call data")):    # more digits than Python prints
            for node, host in (("publicnode", self.A), ("bnbchain", self.B)):
                with self.subTest(change, node=node):
                    self.now += 90_000
                    self.twist = {node: lambda n, t: {"result": dict(t, **change)}}
                    with self.assertRaisesRegex(BadReply, want) as e:
                        self.spends(rows, 1, cut=self.CUT)
                    self.assertTrue(str(e.exception).startswith(f"{host}: eth_getTransactionByHash of {rows[0]['hash']}: "))
                    self.assertNotRegex(str(e.exception) + repr(e.exception.__context__), "SECRET|Error")
                    self.assertLess(len(str(e.exception)), 300)
                    self.assertEqual((self.marks(), self.stand_ins()), ([None], []))
                    with self.assertRaisesRegex(BadReply, want):    # and no new history is paid for
                        self.spends(rows, 1, cut=self.CUT)
                    self.assertEqual(self.asked, [])

    def wrong_in_one_list(self, bad, true, want):
        """NodeReal lists `bad` in one read and the truth in every later one; the nodes give `true` for it all the time."""
        rows, real = self.paid(0), {h: lambda n, t: {"result": dict(t, **true) if t["hash"] == bad[0]["hash"] else t} for h in ("publicnode", "bnbchain")}
        # the nodes see it in the paid read, or only in a later one; the last time nothing is read before the hour is over
        for down, waits in ((False, (1_800, 1_799)), (True, (1_800, 1_799)), (False, ())):
            with self.subTest(down=down, waits=waits):
                self.b._file(self.L, "from").unlink(missing_ok=True)
                self.twist = dict.fromkeys(real, (503, b"busy")) if down else real
                with self.assertRaisesRegex(BadReply, "^neither" if down else want):
                    self.spends(bad, 1, cut=self.CUT)
                self.assertEqual(len(self.windows()), 1)
                self.twist = real
                for wait in waits:    # tried again for nothing
                    self.now += wait
                    with self.assertRaisesRegex(BadReply, want):
                        self.spends(bad, 1, cut=self.CUT)
                    self.assertEqual((self.asked, len(self.looked)), ([], 2))
                    self.assertEqual(self.saved()["failed"]["list_differs"], int(bad[0]["blockNum"], 16))
                self.now += 3_600 - sum(waits)    # the hour is over: the list is paid for once more
                got = self.spends(rows, 1, cut=self.CUT)
                self.assertEqual(([s["input"] for s in got], len(self.windows()), self.marks()), ([rows[0]["input"]], 1, [True]))
                self.assertNotIn("failed", self.saved())

    def test_a_list_with_a_wrong_block_is_read_again_after_an_hour(self):
        rows = self.paid(0)
        self.wrong_in_one_list([dict(r, blockNum=hex(40_000_099)) for r in rows], {"blockNumber": rows[0]["blockNum"]},
                               f"it is in block 40000100, {self.b.HOST} lists it in block 40000099$")

    def test_a_list_with_wrong_call_data_is_read_again_after_an_hour(self):
        rows = self.paid(0)
        self.wrong_in_one_list([dict(rows[0], input="0xdeadbeef"), rows[1]], {"input": rows[0]["input"]}, "is not the beginning")

    def test_a_list_with_a_transaction_of_another_wallet_is_read_again_after_an_hour(self):
        self.wrong_in_one_list([dict(r, hash=f"0x{9:064x}") for r in self.paid(0)], {"from": self.TO}, 'its "from" is not the wallet')

    def one_wrong_row(self, block):
        """(the true list, the list with the second of three payouts one block too low). The nodes give the true block."""
        rows = self.paid(0) + self.paid(1, block=block + 1) + self.paid(2, block=46_900_000)
        bad = [dict(r, blockNum=hex(block)) if r["hash"] == rows[2]["hash"] else r for r in rows]
        real = lambda n, t: {"result": dict(t, blockNumber=hex(block + 1)) if t["hash"] == rows[2]["hash"] else t}
        self.b._file(self.L, "from").unlink(missing_ok=True)
        self.twist = {h: real for h in ("publicnode", "bnbchain")}
        return rows, bad

    def reads(self, rows, hours, count=3):
        """{hour: (first block asked for, windows)} of the paid reads among hourly ones that all fail for the wrong row."""
        paid = {}
        for hour in hours:
            with self.assertRaisesRegex(BadReply, "lists it in block"):
                self.spends(rows, count, tip=47_000_000, cut=self.CUT)
            if self.asked:
                paid[hour] = (int(self.windows()[0]["fromBlock"], 16), len(self.windows()))
            self.now += 3_600
        return paid

    def test_an_old_wrong_row_is_read_again_after_a_day(self):
        rows, bad = self.one_wrong_row(43_999_999)
        self.assertEqual(self.reads(bad, [0]), {0: (40_000_000, 4)})
        self.assertEqual(self.reads(rows, range(1, 24)), {})    # tried again for nothing
        self.assertEqual((self.marks(), self.saved()["failed"]["list_differs"]), ([True, None, True], 43_999_999))
        got = self.spends(rows, 3, tip=47_000_000, cut=self.CUT)
        self.assertEqual((int(self.windows()[0]["fromBlock"], 16), len(self.windows())), (42_999_999, 3))    # back to the row, less the overlap
        self.assertEqual(([s["height"] for s in got], self.marks()), ([46_900_000, 44_000_000, 40_000_100], [True] * 3))
        self.assertEqual([h for _, h in self.looked], [[rows[2]["hash"]]] * 2)    # the others keep their call data
        self.assertNotIn("failed", self.saved())

    def test_an_old_row_that_stays_wrong_is_paid_for_once_a_day(self):
        _, bad = self.one_wrong_row(43_999_999)
        self.assertEqual(self.reads(bad, range(60)), {0: (40_000_000, 4), 24: (42_999_999, 3), 48: (42_999_999, 3)})

    def test_the_hour_is_for_a_row_that_a_top_up_reads_again(self):
        for block, hour in ((46_000_001, 1), (46_000_000, 24)):
            with self.subTest(block):
                rows, bad = self.one_wrong_row(block)
                self.reads(bad, [0])
                self.assertEqual(self.reads(rows, range(1, hour)), {})
                self.assertEqual(len(self.spends(rows, 3, tip=47_000_000, cut=self.CUT)), 3)
                self.assertEqual((int(self.windows()[0]["fromBlock"], 16), len(self.windows())), (block - 1_000_000, 2))

    def test_a_note_of_another_count_goes_back_too(self):
        _, bad = self.one_wrong_row(43_999_999)
        self.reads(bad, [0])
        self.assertEqual(self.reads(bad + self.paid(3, block=46_950_000), [1], count=4), {1: (42_999_999, 3)})

    def test_a_busy_wallet_is_read_when_the_count_moves(self):
        rows, bad = self.one_wrong_row(43_999_999)
        self.reads(bad, [0])
        self.assertEqual(self.reads(rows, range(1, 20)), {})
        self.assertEqual(len(self.spends(rows + self.paid(3, block=46_950_000), 4, tip=47_000_000, cut=self.CUT)), 4)
        self.assertEqual((int(self.windows()[0]["fromBlock"], 16), len(self.windows())), (42_999_999, 3))
        self.assertNotIn("failed", self.saved())

    def test_a_busy_wallet_goes_far_back_once_a_day(self):
        _, bad = self.one_wrong_row(43_999_999)
        paid = {}
        for hour in range(80):    # the count moves every 5 hours
            new = [r for n in range(hour // 5) for r in self.paid(3 + n, block=46_950_000 + n)]
            paid.update(self.reads(bad + new, [hour], count=3 + hour // 5))
        self.assertEqual(paid, {0: (40_000_000, 4)} | {h: (42_999_999, 3) if h in (5, 30, 55) else (46_000_001, 1) for h in range(5, 80, 5)})

    def test_the_time_of_going_back_counts_for_the_same_block_only(self):
        for free in (True, False):    # the note about the other block is written in a free read, or in a paid one
            with self.subTest(free=free):
                _, bad = self.one_wrong_row(43_999_999)
                self.reads(bad, [0])
                bad, count, started = bad + self.paid(3, block=46_950_000), 4, self.now
                real = {h: lambda n, t: {"result": dict(t, blockNumber=hex(int(t["blockNumber"], 16) + (t["hash"] in wrong)))} for h in self.twist}
                self.twist, wrong = real, {bad[2]["hash"], bad[6]["hash"]}
                self.assertEqual(self.reads(bad, [1], count), {1: (42_999_999, 3)})
                note = self.saved()["failed"]
                self.assertEqual((note["list_differs"], note["went_back"]), (43_999_999, started))
                self.assertEqual(self.reads(bad, [2], count), {})    # the same block in a free read
                self.assertEqual(self.saved()["failed"]["went_back"], started)
                wrong.remove(bad[2]["hash"])
                if not free:
                    bad, count = bad + self.paid(4, block=46_960_000), 5
                self.assertEqual(self.reads(bad, [3], count), {} if free else {3: (46_000_001, 1)})
                self.assertEqual((self.saved()["failed"]["list_differs"], self.saved()["failed"]["went_back"]), (46_950_000, 0))
                self.assertEqual(self.reads(bad, [4], count), {4: (45_950_000, 1)})    # so this one goes back, to the other block

    def test_a_read_that_breaks_off_after_going_back_goes_on_and_not_back_again(self):
        _, bad = self.one_wrong_row(43_999_999)
        self.reads(bad, [0])
        bad, started = bad + self.paid(3, block=46_950_000), self.now
        for got in ([], [42_999_999], [43_999_998]):    # no answer to the first window, then each time one window further
            self.serve(bad, 4, tip=47_000_000, cut=self.CUT)
            real = self.routes[1][1]
            self.routes[1] = ("nodereal", lambda url, body: (500, b"busy") if len(self.windows()) == len(got) and b"nr_get" in body else real(url, body))
            with self.assertRaisesRegex(SourceError, "HTTP 500"):
                self.b.spends(self.L, 0)
            self.assertEqual([int(w["fromBlock"], 16) for w in self.windows()], got)
            self.assertEqual(self.saved()["failed"]["went_back"], started)
            self.now += 3_600
        self.assertEqual(self.reads(bad, [4], count=4), {4: (44_999_997, 2)})
        self.assertEqual(self.saved()["failed"]["went_back"], started)
        self.assertEqual(self.reads(bad + self.paid(4, block=46_960_000), [5], count=5), {5: (46_000_001, 1)})

    def test_the_lowest_block_that_does_not_fit_is_raised_and_noted(self):
        rows = [self.row(0), self.row(5), self.row(3)]
        self.before_the_change(lambda: self.spends(rows, 3))
        self.twist = {"bnbchain": lambda n, t: {"result": dict(t, input="0x12") if t["hash"] == rows[0]["hash"] else dict(t, blockNumber="0x1")}}
        for first in (False, True):    # in a free read there is no note to put it in; in a paid one there is
            if first:
                self.b._file(self.L, "from").unlink()
            with self.assertRaisesRegex(BadReply, f"of {rows[2]['hash']}: it is in block 1, .* in block 40000103$"):
                self.spends(rows, 3)
        self.assertEqual(self.saved()["failed"]["list_differs"], 40_000_103)

    def test_a_half_read_table_is_read_on_and_not_checked(self):
        """The wrong row is in the last OVERLAP blocks at the first tip, no longer at the second: a note with its real count
        would then let the next read do without the list. The later execution is dropped by the first window and comes with the second."""
        approve = "0x095ea7b3" + self.call(1)[10:]
        good = [self.executed(0, self.TOKEN, 0, approve, block=46_000_002), self.executed(1, self.TOKEN, 0, approve, block=47_000_000)]
        bad = [dict(good[0], blockNum=hex(46_000_001)), good[1]]
        self.twist = {h: lambda n, t: {"result": dict(t, blockNumber=good[0]["blockNum"]) if t["hash"] == good[0]["hash"] else t}
                      for h in ("publicnode", "bnbchain")}
        with self.assertRaisesRegex(BadReply, "lists it in block 46000001$"):
            self.safe(bad, [], 2, tip=47_000_000, cut=self.CUT)
        self.now += 3_600
        self.serve([], 2, to=good, code="0x6080", tip=47_100_000, cut=self.CUT)
        real, asked = self.routes[1][1], []

        def breaks(url, body):
            asked.extend([1] if b"toAddress" in body else [])
            return (500, b"busy") if len(asked) == 2 else real(url, body)
        self.routes[1] = ("nodereal", breaks)
        with self.assertRaisesRegex(SourceError, "HTTP 500"):
            self.b.spends(self.SAFE, 0)
        half = self.saved("to", self.SAFE)
        self.assertEqual((half["read_to"], [r["hash"] for r in half["rows"]]), (46_999_999, [good[0]["hash"]]))
        got = self.safe(good, [], 2, tip=47_100_000, cut=self.CUT)
        self.assertEqual(([s["height"] for s in got], got.unproven), ([47_000_000, 46_000_002], None))
        self.assertEqual([int(w["fromBlock"], 16) for w in self.windows()], [46_100_001, 46_000_000])    # both tables, the second from where it broke off

    def test_going_back_never_goes_forward_or_before_the_start(self):
        for read_to, block, want in ((45_000_000, 44_000_000, 43_999_999), (45_000_000, 46_000_000, 45_000_000), (45_000_000, 5, 39_999_999)):
            d = dict(self.b._load(self.L, "from"), read_to=read_to)
            self.b._go_back([d], block)
            self.assertEqual((d["read_to"], self.saved()["read_to"]), (want, want))

    def test_a_safe_goes_back_in_both_tables_though_the_read_breaks_off(self):
        good = [self.executed(0, self.TO, 5, "0x", block=44_000_000)]
        bad, rows = [dict(good[0], blockNum=hex(43_999_999))], [self.row(0, "internal", block=44_000_000)]
        self.twist = {h: lambda n, t: {"result": dict(t, blockNumber=hex(44_000_000))} for h in ("publicnode", "bnbchain")}
        with self.assertRaisesRegex(BadReply, "lists it in block 43999999$"):
            self.safe(bad, rows, 1, tip=47_000_000, cut=self.CUT)
        self.now += 86_400
        self.serve([dict(r, **{"from": self.SAFE}) for r in rows], 1, to=good, code="0x6080", tip=47_000_000, cut=self.CUT)
        real = self.routes[1][1]
        self.routes[1] = ("nodereal", lambda url, body: (500, b"busy") if b"toAddress" in body else real(url, body))
        with self.assertRaisesRegex(SourceError, "HTTP 500"):
            self.b.spends(self.SAFE, 0)
        self.assertEqual(int(self.windows()[0]["fromBlock"], 16), 42_999_999)
        got = self.safe(good, rows, 1, tip=47_000_000, cut=self.CUT)
        self.assertEqual([int(w["fromBlock"], 16) for w in self.windows() if "toAddress" in w][0], 42_999_999)
        self.assertEqual((len(got), got.unproven), (1, None))

    def test_a_short_call_stays_what_it_is(self):
        rows = [self.row(0), self.row(1, input="0x12345678"), self.row(2, input="0x" + "ab" * 10)]
        for cut in (None, self.CUT):
            self.now += 90_000
            self.b._file(self.L, "from").unlink(missing_ok=True)
            got = self.spends(rows, 3, cut=cut)
            self.assertEqual([s["input"] for s in got], ["0x" + "ab" * 10, "0x12345678", "0x"])
            self.assertEqual(self.marks(), [True] * 3)

    def test_a_row_without_the_mark_is_looked_up_whatever_it_holds(self):
        rows = [self.row(0), self.row(1, input="0x" + "12" * 10), self.row(2, input="0x" + "ab" * 300)]    # 22 characters, and far more
        self.before_the_change(lambda: self.spends(rows, 3))
        self.assertEqual((self.marks(), self.saved()["checked"]), ([None] * 3, 3))
        self.spends(rows, 3)    # a good table that needs no paid read is filled and saved too
        self.assertEqual((self.asked, [len(h) for _, h in self.looked], self.marks()), ([], [3, 3], [True] * 3))
        self.spends(rows, 3)
        self.assertEqual((self.asked, self.looked), ([], []))

    def test_a_lost_table_is_read_in_batches(self):
        rows = [r for n in range(120) for r in self.paid(n)]
        self.assertEqual(len(self.spends(rows, 120, cut=self.CUT)), 120)
        for node in ("publicnode", "bnbchain"):
            asked = [h for source, h in self.looked if source == node]
            self.assertEqual([len(h) for h in asked], [50, 50, 20])
            self.assertEqual(sum(asked, []), [f"0x{n:064x}" for n in range(120)])
        self.assertEqual(self.stand_ins(), [])

    def test_nodereal_stands_in_for_at_most_60(self):
        for n, fails in ((60, False), (61, True)):
            with self.subTest(n):
                self.b._file(self.L, "from").unlink(missing_ok=True)
                self.twist = {"bnbchain": (503, b"busy")}
                rows = [self.row(i) for i in range(n)]
                if fails:
                    with self.assertRaisesRegex(BadReply, f"the public node {self.B} could not be read for 61 transactions, the first {rows[0]['hash']}"):
                        self.spends(rows, n)
                    self.assertEqual((len(self.stand_ins()), self.marks()), (60, [True] * 60 + [None]))    # what it gave is saved
                else:
                    self.assertEqual((len(self.spends(rows, n)), len(self.stand_ins())), (60, 60))
                self.assertEqual([len(h) for source, h in self.looked if source == "bnbchain"], [50, 50])    # tried twice, then left alone
        self.assertEqual((len(self.spends(rows, 61)), self.windows(), self.stand_ins()), (61, [], [rows[60]["hash"]]))    # the next read goes on
        self.assertEqual(self.marks(), [True] * 61)

    def test_a_node_that_fails_in_a_later_batch(self):
        rows = [self.row(n) for n in range(60)]
        self.serve(rows, 60)
        real, sizes = self.routes[2][1], []

        def breaks(url, body):
            sizes.append(len(json.loads(body)))
            return (503, b"busy") if len(sizes) > 1 else real(url, body)
        self.routes[2] = ("bnbchain", breaks)
        got = self.b.spends(self.L, 0)
        self.assertEqual((len(got), sizes, self.marks()), (60, [50, 10, 10], [True] * 60))
        self.assertEqual(self.stand_ins(), [r["hash"] for r in rows[50:]])    # what the node gave before is used
        self.assertIn(f"{self.b.HOST} stood in for {self.B} for 10 of them", " ".join(got.notes))

    def test_what_was_filled_is_saved_though_a_later_check_fails(self):
        rows = self.paid(0) + self.paid(1)
        with self.assertRaisesRegex(BadReply, "no token row for the transfer"):
            self.spends(rows[:3], 2, cut=self.CUT)
        self.assertEqual(self.marks(), [True, True])
        self.now += 3_600
        self.assertEqual((len(self.spends(rows, 2, cut=self.CUT)), self.looked), (2, []))
        self.b._file(self.L, "from").unlink()
        self.before_the_change(lambda: self.spends(rows, 2))    # and without a paid read
        d = self.saved()
        d["rows"] = [r for r in d["rows"] if r["kind"] == "external"]
        self.b._save(d)
        for looked in (2, 0):
            with self.assertRaisesRegex(BadReply, "no token row for the transfer"):
                self.spends(rows, 2)
            self.assertEqual((self.marks(), self.asked, len(self.looked)), ([True, True], [], looked))

    def test_a_top_up_keeps_confirmed_call_data(self):
        rows = self.paid(0) + self.paid(1)
        self.spends(rows, 2, cut=self.CUT)
        got = self.spends(rows + self.paid(2), 3, cut=self.CUT)    # NodeReal lists all three again, cut
        self.assertEqual((len(self.windows()), [h for _, h in self.looked]), (1, [[f"0x{2:064x}"]] * 2))
        self.assertEqual(([s["input"] for s in got], self.marks()), ([r["input"] for r in self.paid(2)[:1] + rows[2:3] + rows[:1]], [True] * 3))
        self.assertIn("2 taken from the saved table", " ".join(got.notes))
        self.now += 90_000
        d = self.saved()    # what is saved does not fit what NodeReal lists now
        d["rows"][0]["input"] = "0x12" + d["rows"][0]["input"][4:]
        self.b._save(d)
        got = self.spends(rows + self.paid(2), 3, cut=self.CUT)
        self.assertEqual([h for _, h in self.looked], [[rows[0]["hash"]]] * 2)
        self.assertEqual(got[-1]["input"], rows[0]["input"])

    def test_a_transaction_listed_in_another_block_is_looked_up_again(self):
        rows = self.paid(0)
        self.spends(rows, 1, cut=self.CUT)
        self.now += 90_000
        moved = [dict(r, blockNum=hex(40_000_107)) for r in rows]
        self.twist = {h: lambda n, t: {"result": dict(t, blockNumber=rows[0]["blockNum"])} for h in ("publicnode", "bnbchain")}
        with self.assertRaisesRegex(BadReply, f"it is in block 40000100, {self.b.HOST} lists it in block 40000107$"):
            self.spends(moved, 1, cut=self.CUT)
        self.assertEqual((len(self.windows()), self.marks()), (1, [None]))
        self.twist.clear()    # now the nodes have it there too
        got = self.spends(moved, 1, cut=self.CUT)
        self.assertEqual(([(s["height"], s["input"]) for s in got], self.asked, self.marks()), ([(40_000_107, rows[0]["input"])], [], [True]))

    def test_a_safe_with_cut_call_data(self):
        approve = "0x095ea7b3" + self.call(1)[10:]
        calls = [self.executed(0, self.TOKEN, 0, approve), self.executed(1, self.TO, 5, "0x"), self.row(3, **{"from": self.TO, "to": self.SAFE})]
        rows = [self.row(1, "internal")]
        old = self.before_the_change(lambda: self.safe(calls, rows, 2, cut=self.CUT))
        self.assertRegex(old.unproven, "^the execTransaction call data of .* cannot be read$")
        got = self.safe(calls, rows, 2, cut=self.CUT)    # in the same hour
        self.assertEqual((self.asked, [len(h) for _, h in self.looked], got.unproven), ([], [3, 3], None))
        self.assertEqual({s["input"] for s in got}, {approve, None})
        self.assertEqual(self.marks(side="to", addr=self.SAFE), [True] * 3)
        got = self.safe(calls, rows, 2, cut=self.CUT)
        self.assertEqual((self.asked, self.looked, got.unproven, len(got)), ([], [], None, 2))
        self.now += 90_000
        self.twist = {"publicnode": lambda n, t: {"result": dict(t, to=self.TO)}}    # a new row, sent to somebody else as this node says
        with self.assertRaisesRegex(BadReply, 'its "to" is not the wallet'):
            self.safe(calls + [self.executed(4, self.TO, 5, "0x")], rows, 3, cut=self.CUT)

    def test_a_safe_whose_check_gets_no_answer_is_checked_again_without_a_new_history(self):
        calls, rows = [self.executed(0, self.TO, 5, "0x")], [self.row(0, "internal")]
        self.before_the_change(lambda: self.safe(calls, rows, 1, cut=self.CUT))
        with mock.patch.object(self.b, "_modules", side_effect=SourceError("no answer")), self.assertRaises(SourceError):
            self.safe(calls, rows, 1, cut=self.CUT)
        self.assertEqual(self.marks(side="to", addr=self.SAFE), [True])
        got = self.safe(calls, rows, 1, cut=self.CUT)
        self.assertEqual((self.asked, self.looked, got.unproven, len(got)), ([], [], None, 1))

    def test_the_first_fill_of_a_safe_that_fails_needs_no_new_history(self):
        calls, rows = [self.executed(0, self.TO, 5, "0x")], [self.row(0, "internal")]
        self.twist = {"publicnode": (503, b"busy"), "bnbchain": (503, b"busy")}
        with self.assertRaisesRegex(BadReply, "neither"):
            self.safe(calls, rows, 1, cut=self.CUT)
        self.twist.clear()
        got = self.safe(calls, rows, 1, cut=self.CUT)
        self.assertEqual((self.asked, got.unproven, len(got)), ([], None, 1))

    def test_a_transaction_sent_while_the_call_data_was_not_there_is_read(self):
        self.twist = {"publicnode": (503, b"busy"), "bnbchain": (503, b"busy")}
        with self.assertRaisesRegex(BadReply, "neither"):
            self.spends(self.paid(0), (1, 2), cut=self.CUT)
        self.twist.clear()
        self.assertEqual((len(self.spends(self.paid(0) + self.paid(1), 2, cut=self.CUT)), len(self.windows())), (2, 1))

    def test_the_public_nodes_get_no_key(self):
        self.spends(self.paid(0), 1, cut=self.CUT)
        for url, body, headers, _ in self.calls:
            if "nodereal" not in url:
                self.assertNotIn(self.KEY, url + body.decode() + str(headers))
                self.assertEqual(headers["User-Agent"], "rosen-reserve-monitor/0")

    # ---- the key

    def test_a_redirect_is_an_error_and_nothing_follows_it(self):
        self.assertIn(self.b.HOST, _http.NO_REDIRECT_HOSTS)
        self.serve([], 0)
        self.routes.insert(0, ("nodereal", (302, b"")))
        with self.assertRaisesRegex(SourceError, "HTTP 302"):
            self.b.spends(self.L, 0)
        self.assertEqual(sum("nodereal" in c[0] for c in self.calls), 1)

    def test_messages_hold_no_text_of_the_source(self):
        escaped = b'{"id":1,"error":"' + "".join(f"\\u{ord(c):04x}" for c in self.KEY).encode() + b'"}'
        percent = "".join(f"%{ord(c):02X}" for c in self.KEY)
        for want, reply in (("error without a code", escaped), ("HTTP 403$", (403, (self.KEY[:16] + "\n" + self.KEY[16:]).encode())),
                            ("HTTP 403$", (403, (self.KEY[:20] + "...").encode())), ("HTTP 403$", (403, percent.encode())),
                            ("nr|eth_blockNumber: OSError$", OSError("\udcff " + self.KEY)), ("not JSON", b"refused " + self.KEY[:20].encode()),
                            ("HTTP 400, JSON-RPC error -32000$", (400, {"id": 1, "error": {"code": -32000, "message": "refused"}})),
                            ("HTTP 200, JSON-RPC error -32000$", {"id": 1, "error": {"code": -32000, "message": "refused"}}),
                            ("error without a code", {"id": 1, "error": {"code": self.KEY[:20]}}),
                            ("bad eth_blockNumber", {"id": 1, "result": "refused " + self.KEY[:20]})):
            with self.subTest(want):
                self.now += 90_000
                self.serve([], 0)
                self.routes.insert(0, ("nodereal", (reply[0], json.dumps(reply[1]).encode()) if isinstance(reply, tuple) and isinstance(reply[1], dict) else reply))
                with self.assertRaisesRegex(readers.ReaderError, want) as e:
                    self.b.spends(self.L, 0)
                said = "".join(traceback.format_exception(e.exception)) + repr(e.exception.__context__)
                for part in (self.KEY, self.KEY[:16], self.KEY[16:], percent, "refused"):
                    self.assertNotIn(part, said)
        for field in ("category", "hash", "from", "to", "blockNum", "blockTimeStamp", "value", "receiptsStatus", "gasUsed", "gasPrice", "input"):
            with self.subTest(field):
                with self.assertRaises(BadReply) as e:
                    self.b._row(dict(self.row(0), **{field: "refused"}), self.L, "from", self.b.START, self.TIP)
                self.assertNotIn("refused", str(e.exception) + repr(e.exception.__context__))

    def test_key_from_the_file_and_not_used_when_malformed(self):
        with mock.patch.dict(os.environ, {"NODEREAL_API_KEY": ""}):
            (self.tmp / ".env").write_text(f"OTHER=1\n# NODEREAL_API_KEY=no\nexport NODEREAL_API_KEY = '{self.KEY}'\n")
            self.assertEqual(self.b._key(), self.KEY)
            (self.tmp / ".env").write_text("OTHER=1\n")
            with self.assertRaisesRegex(NotAvailable, "NODEREAL_API_KEY"):
                self.b._key()
        with mock.patch.dict(os.environ, {"NODEREAL_API_KEY": "bad key/" + self.KEY}), self.assertRaises(NotAvailable) as e:
            self.b._key()
        self.assertNotIn(self.KEY, str(e.exception))

    def test_key_is_in_no_message_and_a_failed_call_is_not_repeated(self):
        url = f"https://bsc-mainnet.nodereal.io/v1/{self.KEY}"
        half = b"x" * (150 - len(self.KEY) // 2) + self.KEY.encode()    # the 150-byte cut would fall inside the key
        for name, reply in (("HTTP failure", (403, f"refused: {url}".encode())), ("cut in the key", (500, half)),
                            ("JSON-RPC error", {"id": 1, "error": {"code": -32000, "message": "y" * 160 + url}}),
                            ("lower case", {"id": 1, "error": url.lower()}), ("not JSON", b"z" * 70 + self.KEY.encode()),
                            ("timeout", TimeoutError(f"timed out: {url}")), ("bad URL", ValueError(url)), ("no result", {"id": 1})):
            with self.subTest(name):
                self.serve([], 0)
                self.calls.clear()
                self.routes.insert(0, ("nodereal", reply))
                try:
                    self.b.spends(self.L, 0)
                except readers.ReaderError as e:
                    said = "".join(traceback.format_exception(e)) + repr(e) + repr(e.__context__)
                else:
                    self.fail("no error")
                for part in (self.KEY, self.KEY[:8], self.KEY[-8:]):
                    self.assertNotIn(part.lower(), said.lower())
                self.assertIn("nodereal.io", said)
                self.assertEqual(sum("nodereal" in c[0] for c in self.calls), 1)

    def test_key_is_not_in_the_saved_table(self):
        self.spends([self.row(0)], 1)
        files = list((self.tmp / "cache").iterdir())
        self.assertEqual(len(files), 1)
        self.assertNotIn(self.KEY.lower(), (files[0].name + files[0].read_text()).lower())


if __name__ == "__main__":
    unittest.main()
