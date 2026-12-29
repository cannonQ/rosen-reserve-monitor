"""Shared JSON GET/POST: retries, timeouts, per-host pacing, second-source fallback, strict parsing.

JSON numbers with a fraction are parsed as Decimal, so no amount is ever a float.

What the program waited for is counted for each host. A step that checks.run stops says it in one line (`what_it_waited_for`): names of hosts,
never an address, because one of them holds a key.
"""
import collections
import contextlib
import json
import os
import re
import signal
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

from . import BadReply, SourceError

USER_AGENT = "rosen-reserve-monitor/0"
TIMEOUT = 45
TRIES = 4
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_open_local = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect).open
_open_no_redirect = urllib.request.build_opener(_NoRedirect).open    # proxies as usual


class _Waited:
    def __init__(self):
        self.seconds, self.failed = 0.0, collections.Counter()      # failed: tries by what went wrong


def _of(host):
    """The count of a host, given as in an address. Only its name is kept: no port and no user."""
    name = urllib.parse.urlsplit(f"//{host}").hostname or "an unknown host"
    name = "this machine" if name in LOCAL_HOSTS else name
    return name, _waited.setdefault(name, _Waited())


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
            why = getattr(e, "reason", None)        # a URLError only wraps what went wrong
            count.failed[type(why if isinstance(why, Exception) else e).__name__] += 1
            raise
        if status != 200:
            count.failed[f"HTTP {status}"] += 1
        return status, raw


def _exchange(url, body, headers, timeout):
    req = urllib.request.Request(url, data=body, headers=headers)
    host = urllib.parse.urlsplit(url).hostname
    send = _open_local if host in LOCAL_HOSTS else _open_no_redirect if host in NO_REDIRECT_HOSTS else urllib.request.urlopen
    try:
        with send(req, timeout=timeout) as resp:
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
    """One line: the request in flight and for how long, then the three hosts that took the most time, with their failed tries."""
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
        n, kinds = failed.total(), failed.most_common(2)
        why = kinds[0][0] if len(kinds) == 1 else ", ".join(f"{k} {kind}" for kind, k in kinds)
        return f"{name} {_long(took[name])}" + (f", {n} failed {'try' if n == 1 else 'tries'} ({why})" if n else "")
    most = [one(name) for name in sorted(took, key=took.get, reverse=True)[:3]]
    return mask(first + (f". Most time: {'; '.join(most)}" if most else ""))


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


def _request(url, body, parse, raw_lines, tries=None):
    """One source with retries, TRIES in all unless `tries` says fewer. Returns parse(data). Raises SourceError or BadReply."""
    tries = tries or TRIES
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    host = urllib.parse.urlsplit(url).netloc
    last = None
    for attempt in range(tries):
        _pace(host)
        try:
            status, raw = _transport(url, body, headers, TIMEOUT)
        except Exception as e:  # network errors and timeouts are retried
            last = SourceError(f"{host}: {type(e).__name__}: {mask(e)}")
        else:
            if status == 200:
                try:
                    if raw_lines:  # newline-delimited JSON stream; an empty stream is rejected by parse
                        data = [decode(line) for line in raw.split(b"\n") if line.strip()]
                    else:
                        data = decode(raw)
                    return parse(data)
                except BadReply as e:
                    last = BadReply(f"{host}: {mask(e)}")
                except (KeyError, IndexError, TypeError, AttributeError, ValueError) as e:
                    last = BadReply(f"{host}: unexpected shape ({type(e).__name__}: {mask(e)})")
                _of(host)[1].failed["bad reply"] += 1
                if attempt >= 1:  # a rejected reply gets one retry only
                    break
            elif status == 429 or status >= 500:
                last = SourceError(f"{host}: HTTP {status}")
            else:
                raise SourceError(f"{host}: HTTP {status}: {mask(raw.decode('latin-1')).encode('latin-1')[:150]!r}")
        if attempt < tries - 1:
            with _wait(host, pause=True):
                _sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
    raise last


def fetch(sources, parse, body=None, raw_lines=False, tries=None):
    """Try each URL in order and return parse(data) from the first that works. tries: requests per URL, for one that is not worth a retry."""
    if isinstance(sources, str):
        sources = [sources]
    payload = None if body is None else json.dumps(body).encode()
    errors = []
    for url in sources:
        try:
            return _request(url, payload, parse, raw_lines, tries)
        except (SourceError, BadReply) as e:
            errors.append(e)
    if len(errors) == 1:
        raise errors[0]
    cls = BadReply if all(isinstance(e, BadReply) for e in errors) else SourceError
    raise cls("; ".join(str(e) for e in errors))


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
