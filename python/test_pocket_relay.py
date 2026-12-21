import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import pocket_relay
from pocket_kit import Chat
from pocket_relay import Relay

HERE = os.path.dirname(os.path.abspath(__file__))
RELAY = os.path.join(HERE, "pocket_relay.py")
FAKE_AXI = os.path.join(HERE, "testdata", "fake_infinitary_axi.py")
START = 1_800_000_000  # a fixed moment, seconds
FEEDBACK = "Draft feedback (screen: notes#show)\n\nThe save button is hard to find\n"
ERROR_REPORT = {"version": 1, "kind": "error", "app": "Draft", "source": "request",
                "text": "Draft error (source: request)\n\nNoMethodError: undefined method 'title'\n"}


class Clock:
    def __init__(self, directory):
        self.directory = directory
        self.set(START)

    def set(self, seconds):
        self.now = seconds
        with open(os.path.join(self.directory, "now"), "w") as file:
            file.write(str(seconds))

    def advance(self, seconds):
        self.set(self.now + seconds)

    def __call__(self):
        return self.now


class RelayCase(unittest.TestCase):
    """Runs the real program against a scratch spool and a stand-in infinitary-axi."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.spool = os.path.join(self.dir, "spool")
        self.axi_dir = os.path.join(self.dir, "axi")
        os.makedirs(self.axi_dir)
        self.clock = Clock(self.axi_dir)
        self.env = dict(os.environ, POCKET_RELAY_SPOOL=self.spool, POCKET_RELAY_SAY_APPS="draft,marked",
                        POCKET_RELAY_AXI="%s %s" % (sys.executable, FAKE_AXI), FAKE_AXI_DIR=self.axi_dir)
        os.environ["FAKE_AXI_DIR"] = self.axi_dir
        self.relay = Relay(self.spool, [sys.executable, FAKE_AXI], clock=self.clock, timeout=2)

    def tearDown(self):
        os.environ.pop("FAKE_AXI_DIR", None)
        os.chmod(self.dir, 0o700)
        shutil.rmtree(self.dir)

    def run_relay(self, *argv, stdin=FEEDBACK, env=None):
        return subprocess.run([sys.executable, RELAY, *argv], input=stdin.encode(), capture_output=True,
                              env=env or self.env)

    def save(self, kind, request_id, words=FEEDBACK, *flags):
        result = self.run_relay(kind, *flags, "--request-id", request_id, "--json", "-", stdin=words)
        self.assertEqual(3, result.returncode, result.stderr)

    def record(self, app, request_id):
        with open(os.path.join(self.spool, app, request_id + ".json")) as file:
            return json.load(file)

    def calls(self):
        try:
            with open(os.path.join(self.axi_dir, "calls.jsonl")) as file:
                return [json.loads(line) for line in file]
        except FileNotFoundError:
            return []

    def sends(self):
        return [call for call in self.calls() if call[0] in ("say", "note")]

    def set_file(self, name, value):
        with open(os.path.join(self.axi_dir, name), "w") as file:
            file.write(value if isinstance(value, str) else json.dumps(value))

    def thread(self):
        with open(os.path.join(self.axi_dir, "thread.json")) as file:
            return json.load(file)

    def reply_to(self, round_id, **reply):
        rounds = self.thread()
        for one in rounds:
            if one["id"] == round_id:
                one["reply"] = reply
        self.set_file("thread.json", rounds)


class EnqueueTest(RelayCase):
    """Spec items 2 and 3 of the approved relay plan: the command shape, the atomic
    save that exits 3, a repeated id changing nothing, exit 1 only when it cannot save."""

    def test_saves_a_listed_apps_say_and_exits_3(self):
        self.save("say", "draft-feedback-1", FEEDBACK, "--app", "draft", "--project", "DRFT")
        record = self.record("draft", "draft-feedback-1")
        self.assertEqual(("say", FEEDBACK.strip(), "DRFT", "saved"),
                         (record["kind"], record["words"], record["project"], record["state"]))
        self.assertEqual(["draft-feedback-1.json"], os.listdir(os.path.join(self.spool, "draft")))

    def test_say_from_an_unlisted_app_is_saved_as_a_note(self):
        self.save("say", "game-1", "A stranger's line", "--app", "stranger", "--source", "stranger-web")
        record = self.record("stranger", "game-1")
        self.assertEqual(("note", "say", "stranger-web"), (record["kind"], record["requested"], record["source"]))

    def test_an_error_report_is_a_note_even_from_a_listed_app(self):
        self.save("say", "draft-errors-1", json.dumps(ERROR_REPORT), "--app", "draft")
        record = self.record("draft", "draft-errors-1")
        self.assertEqual(("note", ERROR_REPORT["text"].strip()), (record["kind"], record["words"]))

    def test_an_app_name_must_match_exactly_to_say(self):
        self.save("say", "case-1", "words", "--app", "Draft")
        self.assertEqual("note", self.record("Draft", "case-1")["kind"])

    def test_without_an_app_the_note_is_from_pocket_kit(self):
        self.save("note", "n-1", "words")
        self.assertEqual(("note", "pocket-kit"), (self.record("pocket-kit", "n-1")["kind"],
                                                  self.record("pocket-kit", "n-1")["source"]))

    def test_a_repeated_id_changes_nothing(self):
        self.save("say", "draft-feedback-1", "first words", "--app", "draft")
        path = os.path.join(self.spool, "draft", "draft-feedback-1.json")
        with open(path, "rb") as file:
            before = file.read()
        self.save("say", "draft-feedback-1", "other words", "--app", "draft")
        with open(path, "rb") as file:
            self.assertEqual(before, file.read())

    def test_concurrent_runs_with_one_id_save_one_record(self):
        argv = [sys.executable, RELAY, "note", "--app", "draft", "--request-id", "same", "--json", "-"]
        runs = [subprocess.Popen(argv, stdin=subprocess.PIPE, env=self.env) for _ in range(8)]
        for number, run in enumerate(runs):
            run.communicate(("words %d" % number).encode())
        self.assertEqual([3] * 8, [run.returncode for run in runs])
        self.assertEqual(["same.json"], os.listdir(os.path.join(self.spool, "draft")))

    def test_malformed_lines_exit_2_and_save_nothing(self):
        for argv, stdin in [
            (["say", "--bogus", "x", "--request-id", "a", "--json", "-"], "words"),
            (["say", "--app", "draft", "--json", "-"], "words"),
            (["say", "--app", "draft", "--request-id", "../escape", "--json", "-"], "words"),
            (["say", "--app", "../draft", "--request-id", "a", "--json", "-"], "words"),
            (["say", "--app", "draft", "--request-id", "a", "--json", "-"], "  \n"),
            (["shout", "--request-id", "a"], "words"),
            ([], "words"),
        ]:
            result = self.run_relay(*argv, stdin=stdin)
            self.assertEqual(2, result.returncode, argv)
        self.assertFalse(os.path.exists(self.spool))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "escape.json")))

    def test_exits_1_when_it_cannot_save(self):
        os.makedirs(self.spool)
        os.chmod(self.spool, 0o500)
        try:
            if os.access(self.spool, os.W_OK):
                self.skipTest("this user can write anywhere")
            result = self.run_relay("say", "--app", "draft", "--request-id", "a", "--json", "-")
            self.assertEqual(1, result.returncode)
        finally:
            os.chmod(self.spool, 0o700)


class SendTest(RelayCase):
    """Spec items 4 and 5: what is sent, oldest first, and when it is retried."""

    def test_sends_oldest_first_with_the_commands_exact_arguments(self):
        self.save("say", "d-1", "first words", "--app", "draft", "--project", "DRFT")
        time.sleep(0.01)
        self.save("note", "d-2", "an error", "--app", "draft", "--source", "draft-web")
        self.relay.send_pass()
        self.assertEqual([["say", "--project", "DRFT", "--", "first words"],
                          ["note", "--source", "draft-web", "--request-id", "d-2", "--", "an error"]],
                         self.sends())
        self.assertEqual(["sent", "sent"], [self.record("draft", "d-1")["state"], self.record("draft", "d-2")["state"]])

    def test_oldest_first_across_apps_by_when_saved(self):
        for number, app in enumerate(["marked", "draft", "marked"]):
            time.sleep(0.01)  # saved_at is the program's own clock, to the millisecond
            self.save("note", "id-%d" % number, "words %d" % number, "--app", app)
        self.relay.send_pass()
        self.assertEqual(["words 0", "words 1", "words 2"], [call[-1] for call in self.sends()])

    def test_a_say_without_a_project_sends_none(self):
        self.save("say", "d-1", "words", "--app", "draft")
        self.relay.send_pass()
        self.assertEqual([["say", "--", "words"]], self.sends())

    def test_words_that_look_like_flags_go_after_the_separator(self):
        self.save("say", "d-1", "--project NOPE", "--app", "draft")
        self.relay.send_pass()
        self.assertEqual("sent", self.record("draft", "d-1")["state"])

    def test_no_channel_keeps_the_message_and_retries_every_15_seconds(self):
        self.set_file("closed", "")
        self.save("say", "d-1", "words", "--app", "draft")
        self.save("note", "d-2", "more", "--app", "draft")
        self.relay.send_pass()
        self.assertEqual(1, len(self.calls()), "the pass stops at the first closed door")
        record = self.record("draft", "d-1")
        self.assertEqual("waiting", record["state"])
        self.assertEqual(pocket_relay.timestamp(START + 15), record["next_attempt_at"])

        self.clock.advance(14)
        self.relay.send_pass()
        self.assertEqual(1, len(self.calls()), "not before the 15 seconds are up")

        os.remove(os.path.join(self.axi_dir, "closed"))
        self.clock.advance(1)
        self.relay.send_pass()
        self.assertEqual(["sent"], [self.record("draft", "d-1")["state"]])
        self.assertEqual(["say", "note"], [call[0] for call in self.sends()])

    def test_other_refusals_are_recorded_and_retried_every_5_minutes(self):
        self.set_file("note.mode", "refuse")
        self.save("note", "d-1", "words", "--app", "draft")
        self.relay.send_pass()
        record = self.record("draft", "d-1")
        self.assertEqual(("saved", "The inbox is switched off", pocket_relay.timestamp(START + 300)),
                         (record["state"], record["error"], record["next_attempt_at"]))
        self.clock.advance(299)
        self.relay.send_pass()
        self.assertEqual(1, len(self.sends()))
        self.set_file("note.mode", "ok")
        self.clock.advance(1)
        self.relay.send_pass()
        self.assertEqual(("sent", None), (self.record("draft", "d-1")["state"], self.record("draft", "d-1")["error"]))

    def test_a_refused_message_does_not_hold_up_later_ones(self):
        self.save("say", "d-1", "words", "--app", "draft", "--project", "NOPE")
        time.sleep(0.01)
        self.save("note", "d-2", "later", "--app", "draft")
        self.relay.send_pass()
        self.assertEqual(("saved", "sent"), (self.record("draft", "d-1")["state"], self.record("draft", "d-2")["state"]))
        self.assertIn("No project NOPE", self.record("draft", "d-1")["error"])

    def test_exit_2_fails_and_is_not_retried(self):
        self.set_file("note.mode", "usage")
        self.save("note", "d-1", "words", "--app", "draft")
        self.relay.send_pass()
        self.clock.advance(3600)
        self.relay.send_pass()
        self.assertEqual(1, len(self.sends()))
        self.assertEqual("failed", self.record("draft", "d-1")["state"])

    def test_a_say_that_timed_out_after_infinitary_took_it_is_not_sent_twice(self):
        self.set_file("say.mode", "hang_after_record")
        self.save("say", "d-1", "words", "--app", "draft")
        self.relay.send_pass()
        self.assertEqual(("saved", True), (self.record("draft", "d-1")["state"], self.record("draft", "d-1")["unknown"]))
        self.clock.advance(15)
        self.relay.send_pass()
        record = self.record("draft", "d-1")
        self.assertEqual(("sent", False, "ask-1"), (record["state"], record["unknown"], record["round"]))
        self.assertEqual(1, [call[0] for call in self.calls()].count("say"))

    def test_a_say_that_timed_out_before_infinitary_took_it_is_sent_again(self):
        self.set_file("say.mode", "hang_before_record")
        self.save("say", "d-1", "words", "--app", "draft")
        self.relay.send_pass()
        self.set_file("say.mode", "ok")
        self.clock.advance(15)
        self.relay.send_pass()
        self.assertEqual("sent", self.record("draft", "d-1")["state"])
        self.assertEqual(2, [call[0] for call in self.calls()].count("say"))

    def test_a_say_the_command_reports_as_failed_is_not_resent_blind(self):
        self.set_file("say.mode", "interrupted")
        self.save("say", "d-1", "words", "--app", "draft")
        self.relay.send_pass()
        self.assertTrue(self.record("draft", "d-1")["unknown"])
        self.clock.advance(15)
        self.relay.send_pass()
        self.assertEqual(("sent", "ask-1"), (self.record("draft", "d-1")["state"], self.record("draft", "d-1")["round"]))
        self.assertEqual(1, [call[0] for call in self.calls()].count("say"))

    def test_the_stand_in_refuses_a_flag_before_the_verb_like_the_real_command(self):
        result = subprocess.run([sys.executable, FAKE_AXI, "--json", "api", "inf:cards:list"],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual((2, True), (result.returncode, "Flags must come after the command" in result.stdout))

    def test_a_say_resent_after_no_channel_is_sent_once_when_it_opens(self):
        self.set_file("closed", "")
        self.save("say", "d-1", "words", "--app", "draft")
        for _ in range(3):
            self.relay.send_pass()
            self.clock.advance(15)
        os.remove(os.path.join(self.axi_dir, "closed"))
        self.relay.send_pass()
        self.assertEqual(1, len([call for call in self.sends() if call[0] == "say"]))
        self.assertEqual(1, len(self.thread()))


class FollowTest(RelayCase):
    """The reply rules: a say is followed past 50 seconds by reading the conversation."""

    CARDS = [
        {"id": "c-old", "author": "firstmate", "title": "Already open", "offerId": "o1"},
        {"id": "c-edited", "author": "firstmate", "title": "Plan card", "offerId": "o1"},
        {"id": "c-crew", "author": "crewmate", "title": "A crewmate's card", "offerId": "o1"},
    ]

    def send_say(self, request_id="d-1", words="words"):
        self.save("say", request_id, words, "--app", "draft")
        self.relay.send_pass()

    def test_a_reply_after_50_seconds_is_kept_with_new_and_revised_cards(self):
        self.set_file("cards.json", self.CARDS)
        self.send_say()
        self.assertEqual({"c-old": "o1", "c-edited": "o1"}, self.record("draft", "d-1")["cards_seen"])
        self.clock.advance(81)
        cards = [dict(self.CARDS[0]), dict(self.CARDS[1], offerId="o2", title="Plan card v2"), self.CARDS[2],
                 {"id": "c-new", "author": "firstmate", "title": "Answer", "offerId": "o1"}]
        self.set_file("cards.json", cards)
        self.reply_to("ask-1", text="Short line", words="Done: it is on a card", problem=True)

        self.relay = Relay(self.spool, [sys.executable, FAKE_AXI], clock=self.clock, timeout=2)  # a restart
        self.assertIsNone(self.relay.follow_pass())
        record = self.record("draft", "d-1")
        self.assertEqual("replied", record["state"])
        self.assertEqual({"words": "Done: it is on a card", "problem": True, "queued": False}, record["reply"])
        self.assertEqual([{"id": "c-edited", "title": "Plan card v2"}, {"id": "c-new", "title": "Answer"}],
                         record["cards"])
        self.assertEqual(pocket_relay.timestamp(START + 81), record["replied_at"])

    def test_the_reply_text_stands_in_when_there_are_no_words(self):
        self.send_say()
        self.reply_to("ask-1", text="Plain text")
        self.relay.follow_pass()
        self.assertEqual("Plain text", self.record("draft", "d-1")["reply"]["words"])

    def test_no_reply_yet_keeps_following(self):
        self.send_say()
        self.relay.follow_pass()
        self.assertEqual(("sent", None), (self.record("draft", "d-1")["state"], self.record("draft", "d-1")["reply"]))

    def test_a_queued_reply_is_kept_and_followed_until_it_completes(self):
        self.send_say()
        self.reply_to("ask-1", text="Queued line", eligibility="queued")
        self.relay.follow_pass()
        record = self.record("draft", "d-1")
        self.assertEqual(("sent", True, "Queued line"), (record["state"], record["reply"]["queued"], record["reply"]["words"]))
        self.reply_to("ask-1", text="Final line", eligibility="completed")
        self.relay.follow_pass()
        self.assertEqual(("replied", "Final line"), (self.record("draft", "d-1")["state"],
                                                     self.record("draft", "d-1")["reply"]["words"]))

    def test_two_says_with_the_same_words_claim_their_rounds_in_order(self):
        self.send_say("d-1", "same words")
        time.sleep(0.01)  # saved_at orders the two; the stand-in's clock stays put
        self.send_say("d-2", "same words")
        self.reply_to("ask-1", text="first")
        self.reply_to("ask-2", text="second")
        self.relay.follow_pass()
        self.assertEqual(("first", "second"), (self.record("draft", "d-1")["reply"]["words"],
                                               self.record("draft", "d-2")["reply"]["words"]))

    def test_rounds_that_are_older_or_not_from_the_command_are_not_the_message(self):
        self.send_say()
        rounds = [
            {"id": "old", "at": (START - 6) * 1000, "kind": "message", "you": "words", "through": "command",
             "reply": {"text": "answer to an earlier message"}},
            {"id": "typed", "at": START * 1000, "kind": "message", "you": "words",
             "reply": {"text": "answer to the window"}},
            {"id": "other", "at": START * 1000, "kind": "message", "you": "other words", "through": "command",
             "reply": {"text": "answer to other"}},
            {"id": "back", "at": START * 1000, "kind": "message", "you": "words", "through": "command",
             "takenBack": True, "reply": {"text": "taken back"}},
        ]
        self.set_file("thread.json", rounds + self.thread())
        self.reply_to("ask-1", text="the right answer")
        self.relay.follow_pass()
        record = self.record("draft", "d-1")
        self.assertEqual(("the right answer", "ask-1"), (record["reply"]["words"], record["round"]))

    def test_a_round_5_seconds_before_the_send_still_counts(self):
        self.save("say", "d-1", "words", "--app", "draft")
        self.set_file("thread.json", [{"id": "early", "at": (START - 5) * 1000, "kind": "message", "you": "words",
                                       "through": "command", "reply": {"text": "fine"}}])
        self.set_file("say.mode", "hang_before_record")
        self.relay.send_pass()  # unknown: the thread is read first and finds the early round
        self.clock.advance(15)
        self.relay.send_pass()
        self.relay.follow_pass()
        self.assertEqual(("replied", "early"), (self.record("draft", "d-1")["state"], self.record("draft", "d-1")["round"]))

    def test_no_reply_after_6_hours(self):
        self.send_say()
        self.clock.advance(6 * 3600)
        self.relay.follow_pass()
        self.assertEqual("sent", self.record("draft", "d-1")["state"])
        self.clock.advance(1)
        self.relay.follow_pass()
        self.assertEqual("no_reply", self.record("draft", "d-1")["state"])

    def test_a_record_in_a_final_state_is_not_read_again(self):
        self.send_say()
        self.reply_to("ask-1", text="done")
        self.relay.follow_pass()
        reads = []
        original = Relay.__dict__["_read"]
        self.addCleanup(setattr, Relay, "_read", original)
        Relay._read = staticmethod(lambda path: reads.append(path) or original.__func__(path))
        self.relay.records()
        self.relay.records()
        self.assertEqual(1, len(reads), "the replied record is read once; only the first call reads it")

    def test_notes_are_not_followed(self):
        self.save("note", "n-1", "words", "--app", "draft")
        self.relay.send_pass()
        self.assertEqual([], self.relay.following())

    def test_a_closed_infinitary_stops_the_follow_pass_and_keeps_the_say(self):
        self.send_say()
        self.set_file("closed", "")
        self.assertEqual("no_channel", self.relay.follow_pass().kind)
        self.assertEqual("sent", self.record("draft", "d-1")["state"])

    def test_watch_asks_for_events_and_cards_for_50_seconds_after_the_cursor(self):
        cursor, outcome = self.relay.watch(None, 50)
        self.assertEqual("1", cursor)
        cursor, _ = self.relay.watch(cursor, 50)
        self.assertEqual("2", cursor)
        self.assertEqual([["watch", "--for", "50", "--channel", "inf:event,inf:cards", "--json"],
                          ["watch", "--for", "50", "--after", "1", "--channel", "inf:event,inf:cards", "--json"]],
                         self.calls())

    def test_the_service_sends_and_follows_a_reply_on_its_own(self):
        os.environ["FAKE_AXI_WATCH_SLEEP"] = "0.1"
        self.addCleanup(os.environ.pop, "FAKE_AXI_WATCH_SLEEP", None)
        self.relay = Relay(self.spool, [sys.executable, FAKE_AXI], timeout=5)  # the real clock
        self.set_file("now", "")
        worker = threading.Thread(target=self.relay.serve)
        worker.start()
        try:
            self.save("say", "d-1", "hello", "--app", "draft")
            self.wait_for(lambda: os.path.exists(os.path.join(self.axi_dir, "thread.json")))
            self.reply_to("ask-1", text="hi back")
            self.wait_for(lambda: self.record("draft", "d-1")["state"] == "replied")
        finally:
            self.relay.stopping.set()
            worker.join(10)
        self.assertEqual("hi back", self.record("draft", "d-1")["reply"]["words"])

    def wait_for(self, check, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                if check():
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        self.fail("timed out waiting")


class SayRuleTest(unittest.TestCase):
    """Rule: words go to the first mate as the owner's only when the command is say,
    the app is named exactly in POCKET_RELAY_SAY_APPS, and the message is not an error
    report. Bounded check: every combination of the cases below, on the real enqueue."""

    LISTS = {  # the setting, and the apps it names (typed by hand)
        "": set(), "draft": {"draft"}, "draft,marked": {"draft", "marked"},
        " draft , marked ": {"draft", "marked"}, "draft marked": {"draft", "marked"},
        "marked": {"marked"}, "Draft": {"Draft"}, "draftx,xdraft": {"draftx", "xdraft"},
    }
    APPS = ["draft", "marked", "Draft", "draftx", "xdraft", "other", "pocket-kit"]
    BODIES = {
        "plain": ("A plain note", False),
        "feedback report": (json.dumps({"version": 1, "kind": "feedback", "text": "A note"}), False),
        "error report": (json.dumps({"version": 1, "kind": "error", "text": "Boom"}), True),
        "json without kind": (json.dumps({"text": "not a report"}), False),
    }

    def test_every_combination(self):
        checked = 0
        for setting, named in self.LISTS.items():
            for app in self.APPS:
                for command in ("say", "note"):
                    for label, (body, is_error) in self.BODIES.items():
                        spool = tempfile.mkdtemp()
                        try:
                            env = {"POCKET_RELAY_SPOOL": spool, "POCKET_RELAY_SAY_APPS": setting}
                            code = pocket_relay.enqueue([command, "--app", app, "--request-id", "id-1", "--json", "-"],
                                                        body.encode(), env)
                            with open(os.path.join(spool, app, "id-1.json")) as file:
                                kind = json.load(file)["kind"]
                        finally:
                            shutil.rmtree(spool)
                        expected = "say" if command == "say" and app in named and not is_error else "note"
                        self.assertEqual((3, expected), (code, kind), (setting, app, command, label))
                        checked += 1
        self.assertEqual(8 * 7 * 2 * 4, checked)


class ChatTest(RelayCase):
    """Spec item 7: Python Chat reads one app's records, read-only."""

    def test_lists_one_apps_messages_with_their_state_and_reply(self):
        self.save("say", "d-1", "first", "--app", "draft")
        time.sleep(0.01)
        self.save("note", "d-2", "second", "--app", "draft")
        self.save("note", "m-1", "marked's", "--app", "marked")
        self.relay.send_pass()
        self.reply_to("ask-1", text="the answer")
        self.relay.follow_pass()

        messages = Chat("draft", spool=self.spool).messages()
        self.assertEqual([("d-1", "say", "first", "replied"), ("d-2", "note", "second", "sent")],
                         [(m["id"], m["kind"], m["words"], m["state"]) for m in messages])
        self.assertEqual({"words": "the answer", "problem": False, "queued": False}, messages[0]["reply"])
        self.assertEqual(["m-1"], [m["id"] for m in Chat("marked", spool=self.spool).messages()])

    def test_waiting_while_a_message_is_on_its_way_or_a_say_has_no_reply(self):
        chat = Chat("draft", spool=self.spool)
        self.assertFalse(chat.waiting())
        self.save("say", "d-1", "words", "--app", "draft")
        self.assertTrue(chat.waiting())
        self.relay.send_pass()
        self.assertTrue(chat.waiting())
        self.reply_to("ask-1", text="done")
        self.relay.follow_pass()
        self.assertFalse(chat.waiting())

    def test_a_sent_note_is_not_waiting(self):
        self.save("note", "n-1", "words", "--app", "draft")
        self.relay.send_pass()
        self.assertFalse(Chat("draft", spool=self.spool).waiting())

    def test_skips_a_truncated_file_and_one_from_another_version(self):
        self.save("note", "n-1", "words", "--app", "draft")
        directory = os.path.join(self.spool, "draft")
        with open(os.path.join(directory, "cut.json"), "w") as file:
            file.write('{"version": 1, "kind": "no')
        with open(os.path.join(directory, "future.json"), "w") as file:
            json.dump(dict(self.record("draft", "n-1"), version=2), file)
        self.assertEqual(["n-1"], [m["id"] for m in Chat("draft", spool=self.spool).messages()])

    def test_a_missing_spool_has_no_messages_and_reading_changes_nothing(self):
        self.assertEqual([], Chat("draft", spool=self.spool).messages())
        self.assertFalse(os.path.exists(self.spool))

    def test_the_spool_defaults_to_the_environment(self):
        self.save("note", "n-1", "words", "--app", "draft")
        os.environ["POCKET_RELAY_SPOOL"] = self.spool
        self.addCleanup(os.environ.pop, "POCKET_RELAY_SPOOL")
        self.assertEqual(1, len(Chat("draft").messages()))

    def test_an_app_name_cannot_leave_the_spool(self):
        with self.assertRaises(ValueError):
            Chat("../draft", spool=self.spool)


if __name__ == "__main__":
    unittest.main()
