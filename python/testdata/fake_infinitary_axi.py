#!/usr/bin/env python3
"""A stand-in for `infinitary-axi`, used only by the pocket-relay tests.

It copies what Infinitary 0.8.17's command does for the verbs the relay uses:
flags, exit codes, the NO_CHANNEL error lines, and the --json shapes of `say`,
`note`, `watch`, `api inf:conversation:thread` and `api inf:cards:list`. State
lives in the folder named by FAKE_AXI_DIR:

  closed          present: every verb prints NO_CHANNEL and exits 1
  now             the stand-in's clock in seconds (else the real one)
  say.mode        ok (default), refuse, usage, hang_after_record, hang_before_record,
                  interrupted (records the say, then exit 1 with code FAILED)
  note.mode       ok (default), refuse, usage
  thread.json     the conversation's rounds; an accepted say appends its round
  cards.json      the open cards
  notes.json      request ids of the notes recorded
  calls.jsonl     one line per run: its arguments
"""

import json
import os
import sys
import time

directory = os.environ["FAKE_AXI_DIR"]


def path(name):
    return os.path.join(directory, name)


def read(name, default):
    try:
        with open(path(name)) as file:
            return json.load(file) if name.endswith(".json") else file.read().strip()
    except FileNotFoundError:
        return default


def write(name, value):
    with open(path(name), "w") as file:
        json.dump(value, file)


def now():
    value = read("now", None)
    return float(value) if value else time.time()


def emit(data, json_output):
    print(json.dumps(data, indent=2) if json_output else json.dumps(data))


def fail(code, message, status):
    print("error: %s\ncode: %s" % (message, code))
    sys.exit(status)


argv = sys.argv[1:]
with open(path("calls.jsonl"), "a") as file:
    file.write(json.dumps(argv) + "\n")

if os.path.exists(path("closed")):
    print("error: Infinitary is not open, so infinitary-axi cannot reach it\ncode: NO_CHANNEL\n"
          "help[1]: Open Infinitary, then run infinitary-axi again")
    sys.exit(1)

# The real command's parser refuses a flag in front of the verb.
if argv and argv[0].startswith("-"):
    fail("VALIDATION_ERROR", "Flags must come after the command", 2)
json_output = "--json" in argv
argv = [argument for argument in argv if argument != "--json"]
verb = argv[0] if argv else ""

if verb == "say":
    words = []
    project = None
    rest = argv[1:]
    while rest:
        token = rest.pop(0)
        if token == "--":
            words = rest
            break
        if token == "--project":
            project = rest.pop(0)
        else:
            fail("VALIDATION_ERROR", "unknown flag %s" % token, 2)
    text = " ".join(words).strip()
    if not text:
        fail("VALIDATION_ERROR", "say takes your words", 2)
    mode = read("say.mode", "ok")
    if mode == "usage":
        fail("VALIDATION_ERROR", "say refused", 2)
    if mode == "refuse" or project == "NOPE":
        fail("REFUSED", "No project %s" % project, 1)
    if mode != "hang_before_record":
        rounds = read("thread.json", [])
        rounds.append({"id": "ask-%d" % (len(rounds) + 1), "at": int(now() * 1000), "kind": "message",
                       "you": text, "reply": None, "through": "command"})
        write("thread.json", rounds)
    if mode.startswith("hang"):
        time.sleep(30)
    if mode == "interrupted":
        fail("FAILED", "The command did not answer in time.", 1)
    emit({"sent": "yes", "to": "your first mate"}, json_output)
elif verb == "note":
    rest = argv[1:]
    source = request_id = None
    words = []
    while rest:
        token = rest.pop(0)
        if token == "--":
            words = rest
            break
        if token == "--source":
            source = rest.pop(0)
        elif token == "--request-id":
            request_id = rest.pop(0)
        else:
            fail("VALIDATION_ERROR", "unknown flag %s" % token, 2)
    if not " ".join(words).strip():
        fail("VALIDATION_ERROR", "note takes your words", 2)
    mode = read("note.mode", "ok")
    if mode == "usage":
        fail("VALIDATION_ERROR", "note refused", 2)
    if mode == "refuse":
        fail("REFUSED", "The inbox is switched off", 1)
    seen = read("notes.json", [])
    fresh = request_id is None or request_id not in seen
    if request_id:
        write("notes.json", seen + ([request_id] if fresh else []))
    emit({"recorded": "yes" if fresh else "already", "source": source}, json_output)
elif verb == "api" and argv[1:2] == ["inf:conversation:thread"]:
    limit = json.loads(argv[2])["limit"]
    rounds = read("thread.json", [])
    emit({"channel": "inf:conversation:thread", "value": {"rounds": rounds[-limit:], "more": len(rounds) > limit}},
         json_output)
elif verb == "api" and argv[1:2] == ["inf:cards:list"]:
    emit({"channel": "inf:cards:list", "value": read("cards.json", [])}, json_output)
elif verb == "watch":
    time.sleep(float(os.environ.get("FAKE_AXI_WATCH_SLEEP", "0")))
    cursor = read("cursor.json", 0) + 1
    write("cursor.json", cursor)
    emit({"cursor": str(cursor), "changes": [], "count": "0 changes"}, json_output)
else:
    fail("VALIDATION_ERROR", "unknown ask %s" % " ".join(argv), 2)
