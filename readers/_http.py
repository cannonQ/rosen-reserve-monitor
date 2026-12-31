"""Shared JSON GET/POST: retries, timeouts, per-host pacing, second-source fallback, strict parsing.

JSON numbers with a fraction are parsed as Decimal, so no amount is ever a float.

What the program waited for is counted for each host. A step that checks.run stops says it in one line (`what_it_waited_for`): names of hosts,
never an address, because one of them holds a key.

A source that is bad is remembered until the program ends (a step of checks.run is one program). This has an effect only on a request that has
another source: there the bad one costs its time once and not at every request, as long as another one answers.
    too slow     a failed try is too slow when no reply came in time: nothing for TIMEOUT seconds, or not the whole reply within TOTAL_LIMIT seconds.
                 So is any other failed try that counts and took TIMEOUT seconds or longer
    set aside    after SET_ASIDE_AFTER failed tries in a row, over all requests. A request with another source goes on to that one at once. Later
                 requests with another source ask this one last, and once. A good reply ends it, if no try in this program was too slow
    too many     a source that answers HTTP 429 to every try of a request that has another source is set aside too, though no failed try is counted
    not asked    a source set aside that is too slow once more in a request that has another source, with SET_ASIDE_AFTER failed tries or more by then.
                 Later requests with another source do not ask it. When this has come to all sources of a request, it fails without being sent
    once more    when every source of a question has failed, one that was left early in it, with tries still to go, and was never too slow in this
                 program is asked once more, as an only source. Not one that was given one try. `first_answer` has a rule of its own for this
    one source   a request without another source is always sent, with all its tries and pauses. So is each request of a question that needs the
                 answer of every source, once one source has said that there is nothing. What comes of it counts all the same, for the requests
                 that have another source
A good reply sets the count of a source that is not set aside back to zero. HTTP 429, another refusal below 500 and a reply that is rejected
neither count nor set the count back. Only requests made with `fetch` count and obey; the total limit holds for all.
"""
import collections
import contextlib
import functools
import http.client
import io
import json
import os
import re
import signal
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

from . import BadReply, ReaderError, SourceError

USER_AGENT = "rosen-reserve-monitor/0"
TIMEOUT = 45            # seconds without a byte
TOTAL_LIMIT = 60        # seconds for one whole exchange, from its start to the last byte. The name lookup is not cut short, but its time counts
TRIES = 4
SET_ASIDE_AFTER = 2     # failed tries in a row. None: no source is ever set aside
BACKOFF = (3, 8, 20, 40)
MIN_INTERVAL = 1.0
SLOW_HOSTS = {"open-api.unisat.io": 2.0, "api.blockcypher.com": 2.0}

NO_REDIRECT_HOSTS = set()    # hosts whose URL holds a key: a redirect would hand it on
LOCAL_HOSTS = {"127.0.0.1", "localhost"}     # a request to these never leaves this machine: no proxy, no redirect

_IPV4 = re.compile(r"(?<![0-9])(?<![0-9]\.)[0-9]{1,3}(?:\.[0-9]{1,3}){3}(?![0-9]|\.[0-9])")
# hex groups with colons, as a word of their own; \n, \r and \t may stand before it as two characters, in a text that was quoted
_COLONS = re.compile(r"(?:(?<![0-9A-Za-z_])|(?<=\\[nrt]))[0-9A-Fa-f]{0,4}(?:::?[0-9A-Fa-f]{1,4})+(?:::)?(?![0-9A-Za-z_])")

_last_call = {}
_sleep = time.sleep
_clock = time.monotonic

IN_A_STEP = "ROSEN_MONITOR_STEP"    # checks.run sets it for its steps, and only there a program says what it waited for when it is stopped
WAITED = "WAITED: "                 # the line that says it starts with this
_waited = {}                        # {host: _Waited}
_waiting = None                     # (host, since when, whether it is a pause between requests), or None
_timer = time.monotonic
_sources = {}                       # {host with its port: _Source}
ALONE, LAST, MORE = 0, 1, 2         # the other sources of a request: there is none; there are some, and none is left to take over; one is left


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


class TooSlow(SourceError):
    """The whole reply was not there within TOTAL_LIMIT seconds."""


class _Limit:
    """The time of one exchange. No wait on a socket is longer than `silence` seconds, nor than what is left of the total."""

    def __init__(self, silence):
        self.silence, self.ends = silence, _timer() + TOTAL_LIMIT

    def give(self, sock):
        left = self.ends - _timer()
        if left <= 0:
            raise self.over()
        sock.settimeout(min(self.silence, left))

    def over(self):
        return TooSlow(f"no whole reply within {TOTAL_LIMIT:g} s")

    @contextlib.contextmanager
    def watch(self):
        """A socket that timed out because the total was used up is TooSlow, one that was silent for too long stays a TimeoutError."""
        try:
            yield
        except TimeoutError:
            if self.ends - _timer() > 0.01:
                raise
            raise self.over() from None

    def connect(self, address, timeout, source_address=None):
        """As socket.create_connection, but all addresses of the host share one limit."""
        error = OSError("no address for this host")
        for family, kind, proto, _, to in socket.getaddrinfo(*address, 0, socket.SOCK_STREAM):
            sock = socket.socket(family, kind, proto)
            try:
                self.give(sock)
                with self.watch():
                    sock.connect(to)
                self.give(sock)
                return sock
            except BaseException as e:
                sock.close()
                if not isinstance(e, OSError):
                    raise
                error = e
        raise error


class _Raw(io.RawIOBase):
    """What a socket gives, each read with the time that is left."""

    def __init__(self, sock, limit):
        self.sock, self.limit, self.raw = sock, limit, sock.makefile("rb", buffering=0)

    def readable(self):
        return True

    def readinto(self, b):
        self.limit.give(self.sock)
        with self.limit.watch():
            return self.raw.readinto(b)

    def close(self):
        self.raw.close()
        super().close()


class _Reading:
    """Stands for the socket where http.client reads a reply, its headers too."""

    def __init__(self, sock, limit):
        self.sock, self.limit = sock, limit

    def makefile(self, mode):
        return io.BufferedReader(_Raw(self.sock, self.limit))


class _Limited:
    """A connection of http.client under a _Limit."""

    def __init__(self, *args, limit, **kw):
        super().__init__(*args, **kw)
        self.limit, self._create_connection = limit, limit.connect

    def connect(self):
        with self.limit.watch():        # the TLS handshake is in here
            super().connect()

    def _tunnel(self):
        super()._tunnel()
        self.limit.give(self.sock)      # the handshake comes next

    def send(self, data):
        if self.sock is None:
            self.connect()
        self.limit.give(self.sock)
        with self.limit.watch():
            super().send(data)

    def response_class(self, sock, *args, **kw):
        return http.client.HTTPResponse(_Reading(sock, self.limit), *args, **kw)


class _Plain(_Limited, http.client.HTTPConnection):
    pass


class _Secure(_Limited, http.client.HTTPSConnection):
    pass


class _Http(urllib.request.HTTPHandler):
    def __init__(self, limit):
        super().__init__()
        self.limit = limit

    def http_open(self, req):
        return self.do_open(_Plain, req, limit=self.limit)


class _Https(urllib.request.HTTPSHandler):
    def __init__(self, limit):
        super().__init__(context=_tls())
        self.limit = limit

    def https_open(self, req):
        return self.do_open(_Secure, req, limit=self.limit, context=self._context)


@functools.lru_cache(maxsize=None)
def _tls():
    """The usual TLS settings of urllib, made once: it takes some time to read the certificates."""
    return urllib.request.HTTPSHandler()._context


def _opener(host, limit):
    """What sends a request to this host. A redirect that is followed stays under the same limit."""
    rules = (urllib.request.ProxyHandler({}), _NoRedirect) if host in LOCAL_HOSTS else (_NoRedirect,) if host in NO_REDIRECT_HOSTS else ()
    return urllib.request.build_opener(_Http(limit), _Https(limit), *rules)       # proxies as usual, but for local hosts


class _Waited:
    def __init__(self):
        self.seconds, self.failed = 0.0, collections.Counter()      # failed: tries by what went wrong


def _of(host):
    """The count of a host, given as in an address. Only its name is kept: no port and no user."""
    name = urllib.parse.urlsplit(f"//{host}").hostname or "an unknown host"
    name = "this machine" if name in LOCAL_HOSTS else name
    return name, _waited.setdefault(name, _Waited())


class _Source:
    """What this program remembers of a source. The words of `set_aside` and `not_asked` say why, None: it is not."""

    def __init__(self, failed=(), set_aside=None, not_asked=None, answered=False, slow=False):
        self.failed = collections.Counter(dict(failed))     # by what went wrong: the tries since the last good reply that set the count back
        self.set_aside, self.not_asked, self.answered = set_aside, not_asked, answered
        self.slow = slow        # whether any try in this program was too slow

    def failure(self, what, slow, others):
        self.failed["too slow" if slow else what] += 1
        self.slow = self.slow or slow
        if not SET_ASIDE_AFTER or self.failed.total() < SET_ASIDE_AFTER:
            return
        if self.set_aside and slow and others != ALONE:
            self.not_asked = _failed_tries(self.failed)
        self.set_aside = _failed_tries(self.failed)

    def good(self):
        self.answered = True
        if self.set_aside is None or not self.slow:
            self.set_aside = None
            self.failed.clear()

    def state(self):
        """Why it is out of its turn, as text, or None."""
        return f"not asked again: {self.not_asked}" if self.not_asked else f"set aside: {self.set_aside}" if self.set_aside else None


def _source(url):
    """Two servers on two ports of one machine are two sources. The key is for this program only: a message names the host alone."""
    return _sources.setdefault(urllib.parse.urlsplit(url).netloc.rpartition("@")[2].lower(), _Source())


def source_state(host):
    """(whether this source gave a good reply in this program, why it is set aside or not asked again as text, or None)"""
    source = _sources.get(host, _Source())
    return source.answered, source.state()


def by_turn(urls, failed=None):
    """The sources in the order in which to ask them, those set aside last. Gives (url, ALONE, LAST or MORE).
    failed: {url: its error}, which the caller fills while it asks. Those that were left early and never too slow then come once more, as ALONE."""
    urls = list(urls)
    left = sorted(urls, key=lambda url: _source(url).set_aside is not None)
    while left:
        url = left.pop(0)
        yield url, ALONE if len(urls) == 1 else MORE if any(_source(x).not_asked is None for x in left) else LAST
    for url, e in list((failed or {}).items()):
        if getattr(e, "left_early", False) and not _source(url).slow:
            yield url, ALONE


def memory():
    """What is remembered of the sources, as plain data. For a saved run, whose replay has to ask in the same order."""
    return {k: {"failed": dict(x.failed), "set_aside": x.set_aside, "not_asked": x.not_asked, "answered": x.answered, "slow": x.slow} for k, x in _sources.items()}


def set_memory(saved):
    _sources.clear()
    _sources.update({k: _Source(**x) for k, x in saved.items()})


def forget():
    """The module as it was when it was loaded: no source remembered, no request made, nothing waited for. For tests, before each."""
    global _waiting
    _sources.clear()
    _waited.clear()
    _last_call.clear()
    _waiting = None


def went_wrong(e):
    """(what an exception of a request is called where failed tries are counted, whether it means that no reply came in time)"""
    if hasattr(e, "went_wrong"):    # one that is played back
        return e.went_wrong
    why = getattr(e, "reason", None)        # a URLError only wraps what went wrong
    why = why if isinstance(why, Exception) else e
    return "too slow" if isinstance(why, TooSlow) else type(why).__name__, isinstance(why, (TooSlow, TimeoutError))


def _failed_tries(failed):
    """Failed tries as text, from their count by what went wrong."""
    n, kinds = failed.total(), failed.most_common(2)
    tries = "try" if n == 1 else "tries"
    if list(failed) == ["too slow"]:
        return f"{n} {tries} too slow"
    return f"{n} failed {tries} ({kinds[0][0] if len(kinds) == 1 else ', '.join(f'{k} {kind}' for kind, k in kinds)})"


@contextlib.contextmanager
def _wait(host, pause=False):
    """Counts the time of what is done inside as waiting for this host."""
    global _waiting
    (name, count), start = _of(host), _timer()
    _waiting = name, start, pause
    try:
        yield count
    finally:
        _waiting = None
        count.seconds += _timer() - start


def _transport(url, body, headers, timeout):
    """One HTTP exchange -> (status, bytes), counted. Tests replace this."""
    with _wait(urllib.parse.urlsplit(url).netloc) as count:
        try:
            status, raw = _exchange(url, body, headers, timeout)
        except Exception as e:
            count.failed[went_wrong(e)[0]] += 1
            raise
        if status != 200:
            count.failed[f"HTTP {status}"] += 1
        return status, raw


def _exchange(url, body, headers, timeout):
    """timeout: seconds without a byte. The whole exchange has TOTAL_LIMIT seconds."""
    req = urllib.request.Request(url, data=body, headers=headers)
    opener = _opener(urllib.parse.urlsplit(url).hostname, _Limit(timeout))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _pace(host):
    gap = SLOW_HOSTS.get(host, MIN_INTERVAL)
    last = _last_call.get(host)
    if last is not None:
        wait = last + gap - _clock()
        if wait > 0:
            with _wait(host, pause=True):
                _sleep(wait)
    _last_call[host] = _clock()


def _long(seconds):
    return f"{seconds:.0f} s" if seconds < 60 else f"{seconds / 60:.1f} min"


def what_it_waited_for():
    """One line: the request in flight and for how long, then the three hosts that took the most time, with their failed tries.
    Then every source that is set aside or not asked again."""
    now, waiting = _timer(), _waiting
    took = {name: w.seconds for name, w in list(_waited.items())}
    if waiting:
        name, since, pause = waiting
        took[name] += now - since
        first = f"It was in a pause before a request to {name} for {_long(now - since)}" if pause else f"It was waiting for {name} for {_long(now - since)}"
    else:
        first = "It was not waiting for any host"

    def one(name):
        failed = _waited[name].failed.copy()
        return f"{name} {_long(took[name])}" + (f", {_failed_tries(failed)}" if failed else "")
    most = [one(name) for name in sorted(took, key=took.get, reverse=True)[:3]]
    out = [f"{_of(host)[0]} ({x.state()})" for host, x in list(_sources.items()) if x.state()]
    return mask(first + (f". Most time: {'; '.join(most)}" if most else "") + (f". Out of turn: {'; '.join(out)}" if out else ""))


def say_when_stopped():
    """From now on SIGTERM makes this program say what it waited for, and ends it at once, as SIGKILL would. A thread takes the signal: a handler
    has to wait until the main thread is back in Python, and a name lookup that hangs is not."""
    def take():
        signal.sigwait({signal.SIGTERM})
        try:
            os.write(2, f"\n{WAITED}{what_it_waited_for()}\n".encode())
        finally:
            os._exit(1)
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    threading.Thread(target=take, daemon=True).start()


def mask(text):
    """Text of a reply for an error message, with every IP address as <ip>: a refusal often quotes the caller's. Mask before
    cutting to a length, or half an address stays."""
    return _COLONS.sub(_mask_ipv6, _IPV4.sub("<ip>", str(text)))


def _mask_ipv6(m):
    groups = [g for g in m[0].split(":") if g]
    is_address = len(groups) >= 2 if "::" in m[0] else len(groups) == 8
    return "<ip>" if is_address else m[0]


def decode(raw):
    """Bytes -> JSON value, or BadReply for empty, HTML, non-JSON and null."""
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        raise BadReply("empty reply")
    if text.startswith("<"):
        raise BadReply("HTML reply")
    try:
        data = json.loads(text, parse_float=Decimal, parse_constant=_no_constant)
    except (ValueError, RecursionError) as e:       # RecursionError: nested too deeply
        raise BadReply(f"not JSON: {mask(text)[:80]!r}") from e
    if data is None:
        raise BadReply("null reply")
    if isinstance(data, dict) and data.get("error") not in (None, "", False):
        raise BadReply(f"error object: {mask(data.get('error'))[:200]}")
    return data


def _no_constant(name):
    raise ValueError(f"non-numeric JSON constant {name}")


def _request(url, body, parse, raw_lines, tries=None, others=ALONE):
    """One source with retries, TRIES in all unless `tries` says fewer. Returns parse(data). Raises SourceError or BadReply.
    others: what other sources the request has. With one, a source set aside gets one try, is left at once
    or is not asked (see the top of this file). With none (ALONE) nothing that is remembered changes the request.
    The error has `cut_short`: whether the source would have had more tries as an only source, and `left_early`: whether that is
    because it was left in the middle, and not because it was given one try."""
    host, source = urllib.parse.urlsplit(url).netloc, _source(url)
    name = urllib.parse.urlsplit(url).hostname
    if source.not_asked and others != ALONE:
        raise SourceError(f"{name}: not asked again in this step: {source.not_asked}")
    usual = tries or TRIES
    one_try = bool(source.set_aside) and others != ALONE
    tries = 1 if one_try else usual
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    last, limited = None, 0
    for attempt in range(tries):
        _pace(host)
        start = _clock()
        try:
            status, raw = _transport(url, body, headers, TIMEOUT)
        except Exception as e:  # network errors and timeouts are retried
            what, slow = went_wrong(e)
            source.failure(what, slow or _clock() - start >= TIMEOUT, others)
            last = SourceError(f"{name}: {type(e).__name__}: {mask(e)}")
        else:
            if status == 200:
                try:
                    if raw_lines:  # newline-delimited JSON stream; an empty stream is rejected by parse
                        data = [decode(line) for line in raw.split(b"\n") if line.strip()]
                    else:
                        data = decode(raw)
                    data = parse(data)
                    source.good()
                    return data
                except BadReply as e:
                    last = BadReply(f"{name}: {mask(e)}")
                except (KeyError, IndexError, TypeError, AttributeError, ValueError) as e:
                    last = BadReply(f"{name}: unexpected shape ({type(e).__name__}: {mask(e)})")
                _of(host)[1].failed["bad reply"] += 1
                if attempt >= 1:  # a rejected reply gets one retry only
                    break
            elif status == 429 or status >= 500:
                limited += status == 429
                if status != 429:
                    source.failure(f"HTTP {status}", _clock() - start >= TIMEOUT, others)
                last = SourceError(f"{name}: HTTP {status}")
            else:
                raise SourceError(f"{name}: HTTP {status}: {mask(raw.decode('latin-1')).encode('latin-1')[:150]!r}")
        if source.set_aside and others == MORE or source.not_asked and others != ALONE:
            break
        if attempt < tries - 1:
            with _wait(host, pause=True):
                _sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
    if limited == tries and others != ALONE and not source.set_aside and SET_ASIDE_AFTER:       # "too many requests": later it is asked last, and once
        source.set_aside = f"{tries} tries HTTP 429"
    last.cut_short = attempt + 1 < usual and not (isinstance(last, BadReply) and attempt)       # a rejected reply gets one retry only
    last.left_early = last.cut_short and not one_try
    raise last


def fetch(sources, parse, body=None, raw_lines=False, tries=None, others=ALONE):
    """Try each URL and return parse(data) from the first that works: in the order given, those set aside last. tries: requests per URL, for one that
    is not worth a retry. others: what the caller has besides, as by_turn gives it. With any, it is the caller who asks once more."""
    if isinstance(sources, str):
        sources = [sources]
    payload = None if body is None else json.dumps(body).encode()
    errors = {}
    for url, place in by_turn(sources, errors if others == ALONE else None):
        try:
            return _request(url, payload, parse, raw_lines, tries, max(others, place))
        except (SourceError, BadReply) as e:
            errors[url] = e
    raise _one_of(list(errors.values()))


def _one_of(errors):
    """The errors of all sources of a question as one."""
    if len(errors) == 1:
        return errors[0]
    cls = BadReply if all(isinstance(e, BadReply) for e in errors) else SourceError
    return cls("; ".join(str(e) for e in errors))


def first_answer(sources, ask, nothing):
    """For a question whose answer "there is nothing" needs the word of every source. Returns the first other answer, or None if all have nothing.
    ask(url, others): what one source says, or a ReaderError. nothing: whether what it returned, or raised, says that there is nothing.
    From the first source that has nothing on, none can take over for another: each is asked as an only source, and one that was set aside or
    not asked before that is asked again. Not one that just gave
    HTTP 429 to all its tries, if it had no failed try before."""
    said, short = {}, []        # short: had another source to take over, and gave no answer

    def answers(url, others):
        try:
            said[url] = ask(url, others)
        except ReaderError as e:
            said[url] = e
        return not nothing(said[url]) and not isinstance(said[url], ReaderError)

    def every():
        return any(nothing(x) for x in said.values())
    for url, others in by_turn(sources):
        others = ALONE if every() else others
        if answers(url, others):
            return said[url]
        if others != ALONE and not nothing(said[url]):
            short.append(url)
    for url in short if every() else ():
        if _source(url).set_aside and (_source(url).failed or getattr(said[url], "cut_short", False)) and answers(url, ALONE):
            return said[url]
    errors = [x for x in said.values() if isinstance(x, ReaderError)]
    if errors:
        raise _one_of(errors)
    return None


# ---------------------------------------------------------------- strict converters

def to_int(value, what="amount"):
    """An int, or a string/Decimal holding an exact integer. Anything else raises."""
    if isinstance(value, bool):
        raise BadReply(f"{what}: boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
        return int(value)
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        return int(value)
    raise BadReply(mask(f"{what}: not an integer: {value!r}")[:200])


def to_units(value, decimals, what="amount"):
    """A decimal coin amount ('12.5' or Decimal) -> int smallest units, exactly."""
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+(\.[0-9]+)?([eE]-?[0-9]+)?", value.strip()):
        value = value.strip()
    elif not isinstance(value, (int, Decimal)) or isinstance(value, bool):
        raise BadReply(mask(f"{what}: not a number: {value!r}")[:200])
    try:
        sign, digits, exp = Decimal(value).as_tuple()
    except (InvalidOperation, ValueError) as e:
        raise BadReply(mask(f"{what}: not a number: {value!r}")[:200]) from e
    n, shift = int("".join(map(str, digits))), exp + decimals
    if shift >= 0:
        n *= 10 ** shift
    else:
        n, rest = divmod(n, 10 ** -shift)
        if rest:
            raise BadReply(f"{what}: more than {decimals} decimals: {value}")
    return -n if sign else n


def need(condition, message):
    if not condition:
        raise BadReply(message)


def as_list(data, what="reply"):
    need(isinstance(data, list), f"{what}: expected a list")
    return data


def entry(address, amount, tokens=None):
    return {"address": address, "amount": amount, "tokens": [] if tokens is None else tokens}


def spend(txid, time_, height, fee, inputs, outputs, failed=False):
    return {"txid": txid, "time": time_, "height": height, "confirmed": time_ is not None,
            "fee": fee, "failed": failed, "inputs": inputs, "outputs": outputs}


def newest_first(spends):
    return sorted(spends, key=lambda s: (s["time"] is not None, -(s["time"] or 0), s["txid"]))


if os.environ.pop(IN_A_STEP, None):     # taken out, so that no program started from here has it
    say_when_stopped()
