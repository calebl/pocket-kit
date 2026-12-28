#!/usr/bin/env python3
"""pocket-relay: hands messages from pocket-kit apps to Infinitary's first mate.

Standard library only. Install it as one file:

    install -m 755 python/pocket_relay.py ~/.local/bin/pocket-relay

Apps run it as pocket-kit runs any command (see "Talk to your first mate in
Infinitary" in the README):

    pocket-relay say|note [--app A] [--source S] [--project KEY] --request-id ID --json -

with the words on stdin. The message is saved as <spool>/<app>/<id>.json
before the command exits 3 (which pocket-kit counts as sent), so nothing is
lost while Infinitary is closed. `pocket-relay serve` is the user service that
sends what is saved with `infinitary-axi` and follows each reply.
"""

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

VERSION = 1
SAVED_EXIT = 3
MAX_WORDS = 20000
MAX_STDIN = 1000000

NO_CHANNEL_RETRY = 15
REFUSED_RETRY = 5 * 60
FOLLOW_SECONDS = 50
GIVE_UP_AFTER = 6 * 60 * 60
# A round's time is the first mate's clock; the relay's own may run a little later.
ROUND_SKEW = 5
AXI_TIMEOUT = 60
THREAD_LIMIT = 30

SPOOL_ENV = "POCKET_RELAY_SPOOL"
SAY_APPS_ENV = "POCKET_RELAY_SAY_APPS"
AXI_ENV = "POCKET_RELAY_AXI"

ID_FORMAT = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:@+-]{0,127}\Z")
SOURCE_FORMAT = re.compile(r"\A[A-Za-z0-9._:@/+-]{1,128}\Z")
PROJECT_FORMAT = re.compile(r"\A[A-Za-z0-9._-]{1,32}\Z")
NO_CHANNEL = re.compile(r"\bNO_CHANNEL\b")
REFUSED_CODE = re.compile(r"""\bcode"?:\s*"?REFUSED\b""")

# saved and waiting still need sending; sent is followed until a reply (says only).
PENDING_STATES = ("saved", "waiting")

USAGE = ("usage: pocket-relay say|note [--app A] [--source S] [--project KEY] "
         "--request-id ID --json -\n       pocket-relay serve\n")


def default_spool(env=None):
    env = os.environ if env is None else env
    return env.get(SPOOL_ENV) or os.path.join(os.path.expanduser("~"), ".local", "share", "pocket-relay")


def timestamp(seconds):
    moment = datetime.fromtimestamp(seconds, timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (moment.microsecond // 1000)


def seconds_of(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()


# --- saving ---------------------------------------------------------------

def parse_arguments(argv):
    """The command's flags as a dict, or None when the line is malformed."""
    flags = {"app": "pocket-kit", "source": None, "project": None, "request_id": None}
    names = {"--app": "app", "--source": "source", "--project": "project", "--request-id": "request_id"}
    index = 0
    while index < len(argv):
        token = argv[index]
        index += 1
        if token == "--json":
            continue
        if token == "-":
            continue
        name, equals, value = token.partition("=")
        if name not in names:
            return None
        if not equals:
            if index >= len(argv):
                return None
            value = argv[index]
            index += 1
        flags[names[name]] = value
    return flags


def message_of(raw):
    """The words and whether they are an error report. A pocket-kit JSON report
    on stdin carries its words in `text`; anything else is the words itself."""
    text = raw.decode("utf-8", "replace").strip()
    is_error = False
    try:
        report = json.loads(text)
    except ValueError:
        report = None
    if isinstance(report, dict) and isinstance(report.get("text"), str) and "kind" in report:
        is_error = report.get("kind") == "error"
        text = report["text"].strip()
    if len(text) > MAX_WORDS:
        text = text[:MAX_WORDS - 1] + "…"
    return text, is_error


def say_apps(env):
    return {name for name in re.split(r"[\s,]+", env.get(SAY_APPS_ENV, "")) if name}


def write_new(directory, name, data):
    """Creates directory/name with data, whole or not at all. False when it
    already exists. The file is written aside and linked into place, so a
    reader or a second run never sees half of it and an existing one is never
    replaced."""
    os.makedirs(directory, mode=0o700, exist_ok=True)
    aside = os.path.join(directory, ".%s.%d.tmp" % (name, os.getpid()))
    descriptor = os.open(aside, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(aside, os.path.join(directory, name))
        except FileExistsError:
            return False
        return True
    finally:
        try:
            os.remove(aside)
        except OSError:
            pass


def enqueue(argv, raw, env=None, now=None):
    """Saves one message. Returns the exit status: 3 saved (or already saved),
    2 malformed, 1 could not save."""
    env = os.environ if env is None else env
    if not argv or argv[0] not in ("say", "note"):
        sys.stderr.write(USAGE)
        return 2
    flags = parse_arguments(argv[1:])
    if (flags is None or not flags["request_id"] or not ID_FORMAT.match(flags["request_id"])
            or not ID_FORMAT.match(flags["app"])
            or (flags["source"] is not None and not SOURCE_FORMAT.match(flags["source"]))
            or (flags["project"] is not None and not PROJECT_FORMAT.match(flags["project"]))):
        sys.stderr.write(USAGE)
        return 2
    words, is_error = message_of(raw)
    if not words:
        sys.stderr.write("pocket-relay: no words on stdin\n")
        return 2

    # The say list belongs to the service, not to the calling app's environment,
    # so the service decides at send time whether a say stays one. Error reports
    # are never the owner's words.
    app = flags["app"]
    kind = "say" if argv[0] == "say" and not is_error else "note"
    record = {
        "version": VERSION, "id": flags["request_id"], "app": app, "kind": kind, "requested": argv[0],
        "source": flags["source"] or app, "project": flags["project"], "words": words,
        "state": "saved", "saved_at": timestamp(time.time() if now is None else now),
        "attempts": 0, "next_attempt_at": None, "error": None, "unknown": False,
        "send_started_at": None, "sent_at": None, "round": None, "cards_seen": None,
        "reply": None, "cards": [], "replied_at": None,
    }
    data = (json.dumps(record, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    try:
        write_new(os.path.join(default_spool(env), app), flags["request_id"] + ".json", data)
    except OSError as error:
        sys.stderr.write("pocket-relay: could not save: %s\n" % error)
        return 1
    return SAVED_EXIT


# --- sending --------------------------------------------------------------

class Outcome:
    """What one infinitary-axi run came to."""
    OK, NO_CHANNEL, REFUSED, FAILED, UNKNOWN = "ok", "no_channel", "refused", "failed", "unknown"

    def __init__(self, kind, out="", words=""):
        self.kind = kind
        self.out = out
        self.words = words


def refusal_words(out):
    for line in out.splitlines():
        if line.startswith("error:"):
            return line[len("error:"):].strip()[:300]
    try:
        data = json.loads(out)
        if isinstance(data, dict) and isinstance(data.get("error"), str):
            return data["error"][:300]
    except ValueError:
        pass
    return out.strip()[:300] or "refused with no words"


class Relay:
    """Sends saved messages oldest first and follows each say's reply.

    `send_pass` and `follow_pass` do one round of each; `serve` runs them on
    two threads. Only this service changes a record after it is saved.
    """

    def __init__(self, spool, axi=("infinitary-axi",), clock=time.time, timeout=AXI_TIMEOUT, say_apps=()):
        self.spool = spool
        self.say_apps = set(say_apps)
        self.axi = list(axi)
        self.clock = clock
        self.timeout = timeout
        self.lock = threading.Lock()
        # Only this service changes a record after its first save, and a record
        # in a final state never changes again, so it is read once.
        self._final = {}
        self.stopping = threading.Event()

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        return cls(default_spool(env), shlex.split(env.get(AXI_ENV) or "infinitary-axi"),
                   say_apps=say_apps(env))

    # records

    def records(self):
        """Every saved record as (path, record), oldest first."""
        found = []
        try:
            apps = sorted(os.listdir(self.spool))
        except OSError:
            return found
        for app in apps:
            directory = os.path.join(self.spool, app)
            if app.startswith(".") or not os.path.isdir(directory):
                continue
            for name in os.listdir(directory):
                if name.startswith(".") or not name.endswith(".json"):
                    continue
                path = os.path.join(directory, name)
                record = self._final.get(path) or self._read(path)
                if record:
                    if self._is_final(record):
                        self._final[path] = record
                    found.append((path, record))
        found.sort(key=lambda item: (item[1].get("saved_at", ""), item[1].get("id", "")))
        return found

    @staticmethod
    def _is_final(record):
        return record.get("state") in ("replied", "failed", "no_reply") or (
            record["kind"] == "note" and record.get("state") == "sent")

    @staticmethod
    def _read(path):
        try:
            with open(path, encoding="utf-8") as file:
                record = json.load(file)
        except (OSError, ValueError):
            return None
        ok = (isinstance(record, dict) and record.get("version") == VERSION
              and record.get("kind") in ("say", "note") and isinstance(record.get("words"), str)
              and isinstance(record.get("saved_at"), str))
        return record if ok else None

    def update(self, path, **fields):
        """Rewrites a record with the fields changed, whole or not at all."""
        with self.lock:
            record = self._read(path)
            if record is None:
                return None
            record.update(fields)
            aside = "%s.%d.tmp" % (os.path.join(os.path.dirname(path), "." + os.path.basename(path)), os.getpid())
            with open(aside, "w", encoding="utf-8") as file:
                file.write(json.dumps(record, ensure_ascii=False, indent=1) + "\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(aside, path)
            return record

    # running infinitary-axi

    def run_axi(self, args, timeout=None):
        argv = self.axi + list(args)
        try:
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, start_new_session=True, text=True,
                                       errors="replace")
        except OSError as error:
            return Outcome(Outcome.UNKNOWN, words="could not run %s: %s" % (argv[0], error))
        try:
            out, err = process.communicate(timeout=timeout or self.timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            return Outcome(Outcome.UNKNOWN, words="timed out")
        combined = out + err
        if process.returncode == 0:
            return Outcome(Outcome.OK, out=out)
        if process.returncode == 1 and NO_CHANNEL.search(combined):
            return Outcome(Outcome.NO_CHANNEL, words="Infinitary is closed")
        if process.returncode == 1 and REFUSED_CODE.search(combined):
            return Outcome(Outcome.REFUSED, words=refusal_words(combined))
        if process.returncode == 1:
            # Exit 1 with another code (FAILED) is a command that did not answer
            # in time or stopped first: the app may still have acted.
            return Outcome(Outcome.UNKNOWN, words=refusal_words(combined))
        if process.returncode == 2:
            return Outcome(Outcome.FAILED, words=refusal_words(combined))
        return Outcome(Outcome.UNKNOWN, words="exited %s" % process.returncode)

    def read_api(self, channel, argument=None):
        """The value an api read answers, or the Outcome that stopped it."""
        # infinitary-axi takes its flags after the verb and refuses one before it.
        args = ["api", channel] + ([json.dumps(argument)] if argument is not None else []) + ["--json"]
        outcome = self.run_axi(args)
        if outcome.kind != Outcome.OK:
            return None, outcome
        try:
            return json.loads(outcome.out)["value"], outcome
        except (ValueError, KeyError, TypeError):
            return None, Outcome(Outcome.REFUSED, words="unreadable answer from api " + channel)

    def first_mate_cards(self):
        value, outcome = self.read_api("inf:cards:list")
        if value is None:
            return None, outcome
        cards = {}
        for card in value if isinstance(value, list) else []:
            if isinstance(card, dict) and card.get("author") == "firstmate" and isinstance(card.get("id"), str):
                cards[card["id"]] = card
        return cards, outcome

    # sending

    def send_pass(self):
        """Sends every message that is due, oldest first. Stops at the first
        NO_CHANNEL: every later one would meet the same closed door."""
        for path, record in self.records():
            if record.get("state") not in PENDING_STATES:
                continue
            due = record.get("next_attempt_at")
            if due and seconds_of(due) > self.clock():
                if record["state"] == "waiting":
                    return  # the door was closed on this one; younger ones must not pass it
                continue
            if record["kind"] == "say" and record.get("app") not in self.say_apps:
                # Only a listed app's own words are the owner's.
                record = self.update(path, kind="note") or record
            deliver = self._deliver_say if record["kind"] == "say" else self._deliver_note
            if deliver(path, record) == Outcome.NO_CHANNEL:
                return

    def _retry(self, path, record, outcome, delay):
        now = self.clock()
        state = "waiting" if outcome.kind == Outcome.NO_CHANNEL else record.get("state", "saved")
        error = None if outcome.kind == Outcome.NO_CHANNEL else outcome.words
        self.update(path, state=state, error=error, attempts=record.get("attempts", 0) + 1,
                    next_attempt_at=timestamp(now + delay))

    def _finish(self, path, record, outcome, unknown_retry=NO_CHANNEL_RETRY):
        if outcome.kind == Outcome.NO_CHANNEL:
            self._retry(path, record, outcome, NO_CHANNEL_RETRY)
        elif outcome.kind == Outcome.REFUSED:
            self._retry(path, record, outcome, REFUSED_RETRY)
        elif outcome.kind == Outcome.FAILED:
            self.update(path, state="failed", error=outcome.words, next_attempt_at=None,
                        attempts=record.get("attempts", 0) + 1)
        else:
            self._retry(path, record, outcome, unknown_retry)
        return outcome.kind

    def _deliver_note(self, path, record):
        args = ["note", "--source", record.get("source") or record["app"],
                "--request-id", record["id"], "--", record["words"]]
        outcome = self.run_axi(args)
        if outcome.kind == Outcome.OK:
            self.update(path, state="sent", sent_at=timestamp(self.clock()), error=None, next_attempt_at=None)
            return outcome.kind
        # A note's request id makes any resend record once, so every other
        # outcome is safe to retry.
        return self._finish(path, record, outcome, unknown_retry=REFUSED_RETRY)

    def _deliver_say(self, path, record):
        if record.get("unknown"):
            # A say has no id, so after an unknown outcome look for it first.
            rounds, outcome = self._thread()
            if rounds is None:
                return self._finish(path, record, outcome)
            claimed = self._claimed()
            match = self._match(record, rounds, claimed)
            if match:
                self.update(path, state="sent", unknown=False, error=None, next_attempt_at=None,
                            sent_at=record.get("send_started_at"), round=match["id"])
                return Outcome.OK
        cards, outcome = self.first_mate_cards()
        if cards is None:
            return self._finish(path, record, outcome)
        started = timestamp(self.clock())
        # Written before the call: a crash mid-send leaves this to be checked.
        record = self.update(path, unknown=True, send_started_at=started,
                             cards_seen={key: card.get("offerId") for key, card in cards.items()})
        args = ["say"] + (["--project", record["project"]] if record.get("project") else []) + ["--", record["words"]]
        outcome = self.run_axi(args)
        if outcome.kind == Outcome.OK:
            self.update(path, state="sent", unknown=False, error=None, next_attempt_at=None,
                        sent_at=timestamp(self.clock()))
            return outcome.kind
        if outcome.kind != Outcome.UNKNOWN:
            self.update(path, unknown=False)
        return self._finish(path, record, outcome)

    # following

    def _thread(self):
        value, outcome = self.read_api("inf:conversation:thread", {"limit": THREAD_LIMIT})
        if value is None:
            return None, outcome
        rounds = value.get("rounds") if isinstance(value, dict) else None
        return [one for one in rounds if isinstance(one, dict)] if isinstance(rounds, list) else [], outcome

    def _claimed(self):
        return {record["round"] for _path, record in self.records() if record.get("round")}

    @staticmethod
    def _match(record, rounds, claimed):
        """The earliest unclaimed round of this say: a message sent through the
        command with the same words, no earlier than just before the relay sent it."""
        started = seconds_of(record["send_started_at"]) - ROUND_SKEW if record.get("send_started_at") else 0
        ordered = sorted((one for one in rounds if isinstance(one.get("at"), (int, float))), key=lambda one: one["at"])
        for one in ordered:
            if (one.get("kind") == "message" and one.get("through") == "command" and not one.get("takenBack")
                    and isinstance(one.get("you"), str) and one["you"].strip() == record["words"].strip()
                    and one["at"] / 1000.0 >= started and one.get("id") not in claimed):
                return one
        return None

    def following(self):
        return [(path, record) for path, record in self.records()
                if record["kind"] == "say" and record.get("state") == "sent"]

    def follow_pass(self):
        """Reads the conversation once and moves each sent say along. Returns
        the Outcome that stopped it, or None."""
        sent = self.following()
        now = self.clock()
        waiting = []
        for path, record in sent:
            if now - seconds_of(record["sent_at"]) > GIVE_UP_AFTER:
                self.update(path, state="no_reply")
            else:
                waiting.append((path, record))
        if not waiting:
            return None
        rounds, outcome = self._thread()
        if rounds is None:
            return outcome
        claimed = self._claimed()
        by_id = {one.get("id"): one for one in rounds}
        cards = None
        for path, record in waiting:
            round_ = by_id.get(record.get("round")) if record.get("round") else self._match(record, rounds, claimed)
            if round_ is None:
                continue
            claimed.add(round_["id"])
            reply = round_.get("reply")
            if not isinstance(reply, dict) or reply.get("withdrawn"):
                self.update(path, round=round_["id"])
                continue
            words = reply.get("words") if isinstance(reply.get("words"), str) else reply.get("text")
            kept = {"words": words, "problem": bool(reply.get("problem")),
                    "queued": reply.get("eligibility") == "queued"}
            if cards is None:
                cards, outcome = self.first_mate_cards()
                if cards is None:
                    return outcome
            seen = record.get("cards_seen") or {}
            shown = [{"id": key, "title": card.get("title", "")} for key, card in cards.items()
                     if key not in seen or seen[key] != card.get("offerId")]
            # A queued reply is not the answer yet: keep it and keep following.
            self.update(path, round=round_["id"], reply=kept, cards=shown,
                        **({} if kept["queued"] else {"state": "replied", "replied_at": timestamp(self.clock())}))
        return None

    def watch(self, cursor, seconds):
        """Waits for a change in events or cards. Returns (cursor, outcome)."""
        args = ["watch", "--for", str(seconds)]
        if cursor is not None:
            args += ["--after", str(cursor)]
        args += ["--channel", "inf:event,inf:cards", "--json"]
        outcome = self.run_axi(args, timeout=seconds + 30)
        if outcome.kind != Outcome.OK:
            return cursor, outcome
        try:
            return json.loads(outcome.out)["cursor"], outcome
        except (ValueError, KeyError, TypeError):
            return None, outcome

    # service

    def serve(self):
        senders = threading.Thread(target=self._send_loop, name="send", daemon=True)
        senders.start()
        self._follow_loop()
        senders.join(5)

    def _send_loop(self):
        while not self.stopping.is_set():
            try:
                self.send_pass()
            except Exception as error:  # a bad record must not stop the service
                sys.stderr.write("pocket-relay: send pass failed: %r\n" % (error,))
            self.stopping.wait(1)

    def _follow_loop(self):
        cursor = None
        while not self.stopping.is_set():
            try:
                if not self.following():
                    cursor = None
                    self.stopping.wait(2)
                    continue
                stopped = self.follow_pass()
                if stopped is None:
                    cursor, stopped = self.watch(cursor, FOLLOW_SECONDS)
                if stopped is not None and stopped.kind != Outcome.OK:
                    self.stopping.wait(NO_CHANNEL_RETRY)
            except Exception as error:
                sys.stderr.write("pocket-relay: follow pass failed: %r\n" % (error,))
                self.stopping.wait(NO_CHANNEL_RETRY)


def serve(env=None):
    relay = Relay.from_env(env)
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: relay.stopping.set())
    relay.serve()
    return 0


def main(argv=None, stdin=None, env=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["serve"] and len(argv) == 1:
        return serve(env)
    raw = b""
    if argv[:1] in (["say"], ["note"]):
        raw = (sys.stdin.buffer if stdin is None else stdin).read(MAX_STDIN)
    return enqueue(argv, raw, env)


if __name__ == "__main__":
    sys.exit(main())
