"""Posts a text to a Telegram chat through a bot. It only sends: the hourly run never reads the chat.

    python3 -B -m tools.telegram test-post      send one test message. Prints "posted" or why not. Exit 0 or 1
    python3 -B -m tools.telegram chats          ask once which chats the bot has seen, and print the id, the type and the title of each. Exit 0 or 1
    send(token, chat, html_text, thread)        -> Reply. Never raises
    from_environment(env)                       -> (what posts one text, or None when no bot is set up; a line for the log, or None)

tools/messages.py uses the last one. The settings come from the environment and never from the command line:
  TELEGRAM_BOT_TOKEN    the token of the bot, digits:letters, digits, _ and -
  TELEGRAM_CHAT_ID      the chat
  TELEGRAM_THREAD_ID    the topic, for a chat with topics. Can be missing
An empty one counts as not set.

The token is part of the address of every request. So no exception leaves this module and none is quoted: an error names the host and a reason in words of
this file, the HTTP status, or the description that Telegram gave, without any piece of the token that stands in it. No redirect is followed.

One message has at most TRIES tries of TIMEOUT seconds each, from the name lookup to the last byte. There is a second one when there was no connection to hand the request
to, or when Telegram asks to wait RETRY_AFTER seconds or less. There is none when the request was handed over and no usable answer came: no reply in time, a connection
that was lost, a reply that is not JSON, or a fault of the server (HTTP 500 and above). Then the message may be in the chat, and `maybe` of the Reply says so.
"""
import collections
import http.client
import json
import os
import re
import socket
import sys
import threading
import time

HOST = "api.telegram.org"
USER_AGENT = "rosen-reserve-monitor/0"
TRIES, TIMEOUT = 2, 20      # seconds for one whole exchange
RETRY_AFTER = 5             # seconds that are waited for when Telegram asks for it
PAUSE = 2                   # seconds before the second try
MOST = 10_000_000           # bytes of a reply that are read
SAID = 200                  # characters of what Telegram says
PIECE = 8                   # so many characters of the token in a row are never shown
TOKEN = re.compile(r"[0-9]+:[0-9A-Za-z_-]{8,}")     # tools/publish_live.py looks for what fits this. A test compares the two
NO_BOT = "No bot is set up: the messages are only printed."
TEST = "Test message from the Rosen reserve monitor."
USAGE = "usage: python3 -B -m tools.telegram test-post | chats. The token and the chat come from TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID"

# why: the host and the reason, or None. again: seconds to wait before another try, or None when none can help. stop: Telegram wants no more posts for now.
# maybe: the request was handed over and no usable answer came, so nobody knows whether it was done
Reply = collections.namedtuple("Reply", "ok why again stop result maybe", defaults=(False,))
_sleep = time.sleep


def clean(text, token):
    """Text from outside on one line, without any piece of the token that is PIECE characters long or longer."""
    text = "".join(c if c.isprintable() else "?" for c in " ".join(str(text).split()))
    low, secret, hide = "".join(c.lower()[0] for c in text), token.lower(), set()       # one for one: a few letters become two in lower case
    for piece in {secret[i:i + PIECE] for i in range(len(secret) - PIECE + 1)}:
        at = low.find(piece)
        while at >= 0:
            hide.update(range(at, at + PIECE))
            at = low.find(piece, at + 1)
    return "".join("" if i in hide and i - 1 in hide else "(removed)" if i in hide else c for i, c in enumerate(text))


def _exchange(path, body):
    """One request -> (status, bytes), or an exception with `asked`: whether the request may have been handed over.
    It runs beside this program, so that nothing in it can take longer than TIMEOUT, not even the name lookup."""
    got, over = {}, threading.Event()
    conn = http.client.HTTPSConnection(HOST, timeout=TIMEOUT)

    def go():
        try:
            conn.connect()
            got["asked"] = True     # before the look at `over`, so that no request goes out after the other side found this missing
            if over.is_set():       # nobody waits for it any more, so it is not sent
                return
            conn.request("POST", path, body, {"User-Agent": USER_AGENT, "Accept": "application/json", "Content-Type": "application/json", "Connection": "close"})
            reply = conn.getresponse()
            got["reply"] = reply.status, reply.read(MOST)
        except BaseException as e:      # else the thread would print it
            got["error"] = e
        finally:
            conn.close()
    thread = threading.Thread(target=go, daemon=True)
    thread.start()
    thread.join(TIMEOUT)
    over.set()
    if "reply" in got:
        return got["reply"]
    error = got.get("error")
    if error is None:
        error = TimeoutError()
        try:
            conn.sock.shutdown(socket.SHUT_RDWR)
        except Exception:       # it has no connection yet, or none any more
            pass
    error.asked = "asked" in got
    raise error


def _ask(token, method, body):
    """One try. -> Reply"""
    def no(why, again=None, stop=False, maybe=False):
        return Reply(False, f"{HOST}: {why}{', it may be in the chat' if maybe and method == 'sendMessage' else ''}", None if maybe else again, stop, None, maybe)
    handed = lambda e: getattr(e, "asked", False)
    try:
        status, raw = _exchange(f"/bot{token}/{method}", json.dumps(body).encode())
    except TimeoutError as e:
        return no(f"no reply in {TIMEOUT} s", PAUSE, maybe=handed(e))
    except (OSError, http.client.HTTPException) as e:
        return no(f"the connection failed, {type(e).__name__}", PAUSE, maybe=handed(e))
    except Exception as e:
        return no(f"an unexpected error, {type(e).__name__}", maybe=handed(e))
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        doc = None
    if not isinstance(doc, dict):
        return no("not JSON" if status == 200 else f"HTTP {status}", stop=status == 429, maybe=status == 200 or status >= 500)
    if status == 200 and doc.get("ok") is True:
        return Reply(True, None, None, False, doc.get("result"))
    said = doc.get("description")
    words = [f"HTTP {status}"] * (status != 200) + [clean(said, token)[:SAID]] * isinstance(said, str)
    asked = doc["parameters"].get("retry_after") if isinstance(doc.get("parameters"), dict) else None
    if asked is not None or status == 429:
        return no(", ".join(words) or "asked to wait", asked if type(asked) is int and 0 <= asked <= RETRY_AFTER else None, True, status >= 500)
    return no(", ".join(words) or "the answer is not ok", maybe=status >= 500)


def send(token, chat, html_text, thread=None):
    """One message, in the HTML of Telegram. -> Reply. Never raises. `ok` only when Telegram says that it took the message."""
    body = {"chat_id": chat, "text": html_text, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}} | ({} if thread is None else {"message_thread_id": thread})
    for left in reversed(range(TRIES)):
        try:
            reply = _ask(token, "sendMessage", body)
        except Exception as e:
            return Reply(False, f"{HOST}: an unexpected error, {type(e).__name__}", None, False, None)
        if reply.ok or reply.again is None or not left:
            return reply
        _sleep(reply.again)


def token_of(env):
    """-> (the token, or None; what is wrong with it, or None)"""
    token = (env.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if token and not TOKEN.fullmatch(token):
        return None, "TELEGRAM_BOT_TOKEN does not look like the token of a bot, so it counts as not set."
    return token or None, None


def from_environment(env):
    token, wrong = token_of(env)
    chat, thread = ((env.get(name) or "").strip() for name in ("TELEGRAM_CHAT_ID", "TELEGRAM_THREAD_ID"))
    if token and chat and thread and not re.fullmatch(r"[0-9]{1,18}", thread):
        wrong = "TELEGRAM_THREAD_ID is not the number of a topic, so nothing is posted."
    if wrong or not token or not chat:
        return None, f"{wrong} {NO_BOT}" if wrong else NO_BOT
    return lambda html_text: send(token, chat, html_text, int(thread) if thread else None), None


# ---------------------------------------------------------------- by hand

def chats(token):
    """-> (the lines about the chats, or None; why there are none, or None)"""
    reply = _ask(token, "getUpdates", {})
    if not reply.ok:
        return None, reply.why
    if not isinstance(reply.result, list):
        return None, f"{HOST}: the answer does not have the right shape"
    seen = {}
    for update in reply.result:
        for kind in ("message", "channel_post", "my_chat_member"):
            part = update.get(kind) if isinstance(update, dict) else None
            chat = part.get("chat") if isinstance(part, dict) else None
            if isinstance(chat, dict) and type(chat.get("id")) is int:
                seen[chat["id"]] = f"{chat['id']} {clean(chat.get('type') or 'no type', token)} {clean(chat.get('title') or '(no title)', token)}"
    return list(seen.values()), None


def main(argv=None, env=None):
    argv, env = sys.argv[1:] if argv is None else argv, os.environ if env is None else env
    if argv not in (["test-post"], ["chats"]):
        print(USAGE)        # without what was given: it can be the token
        return 2
    if argv == ["chats"]:
        token, wrong = token_of(env)
        lines, why = chats(token) if token else (None, wrong or "TELEGRAM_BOT_TOKEN is not set")
        print("\n".join(lines or ["No chat was seen. Write to the bot, or add it to the chat, and ask again"]) if why is None else why)
        return int(why is not None)
    post, line = from_environment(env)
    reply = post(TEST) if post else Reply(False, line, None, False, None)
    print("posted" if reply.ok else reply.why)
    return int(not reply.ok)


if __name__ == "__main__":
    sys.exit(main())
