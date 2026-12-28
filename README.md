# pocket-kit

Small shared pieces for self-hosted phone web apps: apps that run on your own
machine and that you reach from your phone over a VPN such as Tailscale.

pocket-kit has a framework-free reporting core with adapters on top. That core
is one plain JavaScript file for the page and one JSON report handed to a local
command you choose. The Rails engine (this Ruby gem) and a small Python helper
are the adapters. Each piece is separate and optional. Today it has:

- **Feedback button**: a small button that opens a dialog; the note typed into
  it goes to a local command you choose, along with the screen it was sent from
  and what the device reports about itself.
- **Errors**: uncaught page errors, unhandled request exceptions and Active Job
  exceptions go to a local command you choose. Repeats are grouped, so a burst
  runs the command once.
- **Session replay** (opt-in): the page keeps the last ~30 seconds of activity
  in memory, recorded with a vendored copy of [rrweb](https://github.com/rrweb-io/rrweb),
  and sends it along with a feedback note or a page error. The app saves it as
  a file, the report names the file, and a local viewer plays it back.
- **Pinned viewport** (opt-in): keeps the header, and a bottom composer if the
  page has one, in the iPhone's visible area, including while the on-screen
  keyboard is open.
- **Relay to Infinitary**: `pocket-relay`, one Python file that takes
  an app's feedback notes and error reports on the command line, saves them, and
  hands them to your first mate in Infinitary, following
  its replies. See "Talk to your first mate in Infinitary".

Nothing leaves the machine: the page posts only to the app's own paths, and the
app hands reports only to the local command. There is no third-party service,
telemetry, or CDN.

The repo also documents the pattern these apps follow (localhost only, the
VPN's https address in front, a start script and service, settings outside the
repo, a home-screen icon, and a deploy checklist): see
[docs/local-app-pattern.md](docs/local-app-pattern.md) and the
[templates](templates/).

## Install

```ruby
# Gemfile
gem "pocket_kit", github: "calebl/pocket-kit", tag: "v0.5.0"
```

```ruby
# config/routes.rb
mount PocketKit::Engine, at: "/pocket-kit"
```

pocket-kit needs Rails 8, turbo-rails, importmap-rails, and stimulus-rails.
The reporting JavaScript is the browser core, `pocket_kit.js`, pinned as
`pocket_kit`, with a Stimulus controller over it, served through importmap-rails
and Propshaft. If the host app has not initialized Importmap and Stimulus, run:

```sh
bin/rails importmap:install
bin/rails stimulus:install
```

## Feedback button

### Configure

```ruby
# config/initializers/pocket_kit.rb
PocketKit.configure do |config|
  # The environment variable holding the command. Unset, blank, or malformed
  # values hide the button and turn the endpoint into a 404.
  config.feedback.command_env = "FEEDBACK_COMMAND"

  # First line of every note: "My app feedback (screen: notes#show)".
  config.feedback.heading = "My app feedback"

  # The command gets `--request-id my-app-feedback-<uuid> --json -`.
  config.feedback.request_id_prefix = "my-app-feedback"

  # Exit statuses that count as sent (default [0, 3]; 3 = saved, not yet announced).
  config.feedback.sent_exit_codes = [ 0, 3 ]

  # What goes on stdin: :text, the message below (default), or :json, the
  # shared report (see "The report format").
  config.feedback.format = :text

  # Who sees the button. Called with the controller.
  config.feedback.enabled = ->(controller) { controller.request.local? || Current.user&.admin? }

  # Extra hidden fields the form carries, and lines built from them under the heading.
  config.feedback.hidden_fields = [ :note_id ]
  config.feedback.context_lines = lambda do |controller|
    note = Note.find_by(id: controller.params[:note_id])
    note ? [ "Note: #{note.id}" ] : []
  end

  # The endpoint's parent class, so your sign-in filters apply (default "ApplicationController").
  config.feedback.parent_controller = "ApplicationController"
end
```

### The command

The variable is split into arguments like a shell would, but no shell runs it.
pocket-kit appends `--request-id <prefix>-<uuid> --json -` and writes the note
to the command's stdin. The command has 10 seconds to finish. Its output is
discarded; on timeout, pocket-kit terminates its process group and reports the
note as not sent.

```
My app feedback (screen: notes#show)
Note: 42

The save button is hard to find

Device:
Browser: Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) …
Screen: 390x844
Viewport: 390x664
Visual viewport: 390x400
Pixel ratio: 3
Home screen app: true
Color scheme: dark
```

Each device value is checked against a pattern and dropped if it does not
match. Notes are capped at 2000 characters and five a minute. The
screen must be a `controller#action` the app routes to, so the page cannot put
anything else in the message.

```sh
FEEDBACK_COMMAND="/usr/local/bin/file-note --to inbox"
```

### Show it

```erb
<%# app/views/layouts/application.html.erb %>
<head>
  <%= stylesheet_link_tag "pocket_kit/feedback" %>
  <%= javascript_importmap_tags %>
</head>
<body>
  <header>
    <h1>My app</h1>
    <%= pocket_kit_feedback %>
  </header>
```

Pass `screen:` to name the screen yourself and `fields:` for the hidden fields:

```erb
<%= pocket_kit_feedback(fields: { note_id: @note.id }) %>
```

The Stimulus controller is pinned as `controllers/pocket_kit/feedback_controller`,
so the standard `eagerLoadControllersFrom("controllers", application)` registers
it as `pocket-kit--feedback`. If you register controllers by hand:

```js
import FeedbackController from "controllers/pocket_kit/feedback_controller"
application.register("pocket-kit--feedback", FeedbackController)
```

After a send, "Sent" appears beside the button; a failure keeps the dialog open
with the text in it and says so inside the dialog. Nothing from the app's
layout or flash is needed.

### Style it

The stylesheet is plain CSS with custom properties. Set them in your own CSS:

```css
.pk-feedback {
  --pk-feedback-color: #1d1d1f;
  --pk-feedback-background: #fff;
  --pk-feedback-muted: #8a8a8e;
  --pk-feedback-border: #d2d2d7;
  --pk-feedback-radius: 8px;
  --pk-feedback-backdrop: rgba(0, 0, 0, 0.3);
  --pk-feedback-failed: #c0392b;
}
```

To change the markup, copy `app/views/pocket_kit/feedback/_feedback.html.erb`
into your app at the same path; Rails uses yours instead. Keep the ids, the
`data-` attributes and the field names. The text comes from I18n keys under
`pocket_kit.feedback` (see `config/locales/en.yml`), which your own locale
files can override.

## Errors

Off until you name the command's environment variable.

### Configure

```ruby
# config/initializers/pocket_kit.rb
PocketKit.configure do |config|
  # The environment variable holding the command. Not set here, or unset,
  # blank, or malformed in the environment: nothing is reported.
  config.errors.command_env = "ERRORS_COMMAND"

  # First in every report's text: "My app error (source: request)".
  config.errors.heading = "My app"

  # The command gets `--request-id my-app-errors-<uuid> --json -`.
  config.errors.request_id_prefix = "my-app-errors"

  # Exit statuses that count as sent (default [0, 3]).
  config.errors.sent_exit_codes = [ 0, 3 ]

  # Seconds a repeat is only counted after its error was sent (default 600).
  config.errors.group_window = 600

  # Which errors are reported (all default to true).
  config.errors.requests = true  # unhandled exceptions in requests
  config.errors.jobs = true      # exceptions that escape an Active Job
  config.errors.browser = true   # errors posted by the page

  # Who may post page errors. Called with the controller.
  config.errors.enabled = ->(controller) { true }

  # The page-error endpoint's parent class (default "ApplicationController").
  config.errors.parent_controller = "ApplicationController"
end
```

The command is run the same way as the feedback command (no shell,
`--request-id <prefix>-<uuid> --json -` appended, 10 seconds), with the JSON
report on stdin. It runs on a background thread, so a failing request or job
is not held up by it. Rails queues at most 100 reports; if that queue is full,
the report remains eligible for a later attempt.

What is reported:

- **Requests**: exceptions Rails reports as unhandled from a request (the ones
  that end in a 500). Exceptions the app rescues are not reported.
- **Jobs**: exceptions that escape a job's `perform_now`, after its own
  `retry_on`, `discard_on` and `rescue_from` handlers. The report's context has
  `Job: <class>`.
- **Page errors**: uncaught errors and unhandled promise rejections, caught by
  the browser core and posted to the engine's `errors` endpoint. Each value is
  checked and capped (class name, 1000-character message, 20 stack lines, a
  path for the page, a routed `controller#action` for the screen); anything
  else is dropped. The endpoint takes 30 errors a minute.

### Show it

Put the tag in `<head>` and load the browser core before anything else that
could fail:

```erb
<head>
  <%= pocket_kit_errors_tag %>
  <%= javascript_importmap_tags %>
</head>
```

```js
// app/javascript/application.js
import "pocket_kit"
```

The tag names the endpoint and the screen; the page posts nothing without it.
The page posts each distinct error once, and at most 10 per page load. If the
local command fails, the same error on that page is not re-sent until the page
reloads.

### Grouping

Repeat errors are grouped by fingerprint: the first 16 hex characters of the
SHA-256 of `<class>\n<message>\n<top frame>`, where every `0x…` hex number and
every run of digits in the message counts as `N`, so "Note 4 not found" and
"Note 52 not found" are the same error.

- The first occurrence of a fingerprint runs the command at once.
- Repeats within `group_window` seconds of that are only counted.
- The next occurrence after the window runs the command, with `group.count`
  covering the repeats held back since the last send.

A burst that stops inside the window is reported once; its count comes with
the next occurrence, if there is one. Each process keeps its own groups in
memory and remembers at most 500 inactive fingerprints.

## Session replay

Off by default. When an app turns it on, each page records what happens on it
with rrweb (the open-source recorder Sentry's replays are built on) and keeps
about the last 30 seconds in memory: never in localStorage, IndexedDB, cookies,
or the network. When a feedback note or a page error is posted, that recording
goes with it, to the same endpoint on the app's own origin. With replay off,
the recorder is never loaded and reports are exactly as before.

### Turn it on

```ruby
# config/initializers/pocket_kit.rb
PocketKit.configure do |config|
  # true, or false (the default), for the whole app.
  config.replay.enabled = true

  # Show user-editable text in replays (default false: masked).
  config.replay.show_typed_text = false

  # Where replays are saved (default tmp/pocket_kit/replays in the app).
  config.replay.directory = Rails.root.join("storage/replays")

  # Largest replay accepted, in bytes of JSON (default 1_000_000), and the
  # retention target once files are old enough to prune (default 100).
  config.replay.max_bytes = 1_000_000
  config.replay.keep = 100

  # How long a replay is kept, in seconds or a Duration (default 7 days).
  config.replay.max_age = 3.days

  # An additional restriction on who may open replay pages. Requests must
  # always be local; this callback can only narrow access.
  config.replay.viewer = ->(controller) { controller.current_user&.admin? }

  # The replay pages' parent class (default "ApplicationController").
  config.replay.parent_controller = "ApplicationController"
end
```

Then put the tag in `<head>`, next to the others:

```erb
<head>
  <%= pocket_kit_errors_tag %>
  <%= pocket_kit_replay_tag %>
  <%= javascript_importmap_tags %>
</head>
```

The tag renders only when replay is on and the page could send a report (the
feedback button or page errors are on). The browser core then
loads the recorder from the app's own assets and starts recording.

### Privacy

- **Typed text is masked.** Everything typed into inputs, textareas, selects,
  and `contenteditable` elements is recorded as `*` unless `show_typed_text`
  is true. Passwords are always masked.
- **Hide more with rrweb's classes.** Other text on the page is recorded as
  shown. For anything else private, such as the displayed text of a note, add
  one of rrweb's classes:
  - `rr-block`: the element is not recorded at all; the replay shows an empty
    box of the same size.
  - `rr-mask`: the element's text, and its children's, is replaced with `*`.
  - `rr-ignore`: input events in the element are not recorded.
- The recording lives only in the page's memory and is dropped when the page
  is closed. It is sent only with a report, only to the app's own endpoint.
- The page caps what it sends at `max_bytes`, dropping its oldest seconds
  first; the server refuses anything bigger, or anything that is not rrweb
  events with a full snapshot. A refused replay, or one that fails to record or
  save, is left out and the report is still sent.
- `replay` is added to the app's `filter_parameters`, so replays stay out of
  the log.
- Playback blocks resources recorded from other origins, so watching a replay
  does not contact those sites. The in-app viewer may load the app's own
  same-origin resources.

### Where replays go

The server saves each accepted replay as `<uuid>.json` (a JSON array of rrweb
events) in the replay directory, readable only by the app's user, and the
report names it instead of carrying it. The text format gets a last line:

```
Replay: /srv/my-app/tmp/pocket_kit/replays/5f0c…json
```

and the JSON report gets a `replay` field (see "The report format"). A replay
is deleted when its report is not delivered, and a repeat error held back by
grouping saves no replay. Retention pruning keeps the newest `keep` files once
they are older than the delivery grace period, so recent or in-flight reports
can temporarily leave more files than that target.

Replays expire: a replay older than `max_age` (default 7 days) is never shown.
It is deleted at the next report, app start, replay save, or replay view after
that age (replay views apply to Rails). Rails startup cleanup still runs if
replay recording has since been disabled. Python cleanup requires
`replay_dir` to remain set. A replay inside the delivery grace period is never
deleted, so a `max_age` shorter than that grace acts as the grace. Change it
per app with `config.replay.max_age` (Rails) or `replay_max_age` in seconds
(Python).

### Watch one

- **In the app**: open the report's `replay.viewer` path, e.g.
  `/pocket-kit/replays/<uuid>`, on the app's own address. It plays the replay
  with the vendored rrweb player. The replay pages are for this machine only:
  they answer a request only when it connects from a loopback address and each
  forwarding header (`X-Forwarded-For`, `Forwarded`, `X-Real-IP` and the like)
  is absent or validly names only loopback clients. Malformed forwarding
  metadata, or a request through `tailscale serve` or another proxy from the
  tailnet or anywhere else, gets a 404; open the app's local
  address (e.g. `http://127.0.0.1:<port>`) on the machine itself.
  `config.replay.viewer` may add a further restriction but cannot allow a
  non-local request.
- **With no server**: open `viewer/replay.html` from a pocket-kit checkout (or
  the installed gem's directory, `bundle exec gem contents pocket_kit | grep
  viewer`) in a browser and pick the replay file. It loads only the vendored
  files beside it.

rrweb is vendored, pinned to 2.1.7 (`@rrweb/record` and `rrweb-player`), with
its MIT licence, in `app/assets/javascripts/pocket_kit/vendor/`; see the README
there.

## Pinned viewport

iPhone Safari shrinks the visible area when the on-screen keyboard opens
without shrinking the page, so a `position: sticky` header can scroll out of
view and a composer at the bottom can end up under the keyboard. The pinned
viewport fixes the body to exactly the visible area: the header stays at the
top, the composer sits just above the keyboard, and the content between them
scrolls in its own element.

It is two plain files with no dependencies:
`app/assets/javascripts/pocket_kit/viewport.js` and
`app/assets/stylesheets/pocket_kit/viewport.css`. In Rails, the script is
pinned as `pocket_kit/viewport`:

```erb
<%= stylesheet_link_tag "pocket_kit/viewport" %>
```

```js
// app/javascript/application.js
import "pocket_kit/viewport"
```

Any other app can copy both files and load them with
`<link rel="stylesheet" href="/static/viewport.css">` and
`<script src="/static/viewport.js"></script>`.

Opt in on the body and mark the part that scrolls; every other direct child
of the body (the header, the composer) keeps its own height:

```html
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">

<body data-pk-viewport>
  <header>...</header>
  <main data-pk-scroll>...</main>
  <form class="composer">...</form>
</body>
```

The script keeps `--pk-visible-top` and `--pk-visible-height` on `<html>` in
step with `window.visualViewport` (on resize and scroll, and again after each
Turbo visit). It also stops iOS from panning the whole page: the first tap into
an empty text field focuses it without scrolling, and one-finger drags outside
`[data-pk-scroll]` are cancelled (pinches, drags over a text field that
scrolls, and drags while text is selected are left alone). Without
`visualViewport`, or on a page without `data-pk-viewport`, it does nothing and
the CSS fills the layout viewport.

Use it for screens with a text field near the bottom, such as a chat or a
quick-add form, where the keyboard is open while the page is in use. A page
that only scrolls a document, with no text field that brings up the keyboard,
is fine with the plain `position: sticky` header in
[docs/local-app-pattern.md](docs/local-app-pattern.md).

## Talk to your first mate in Infinitary

`python/pocket_relay.py` is a standard-library-only program that sits between
your apps and Infinitary's `infinitary-axi` command, so an app's feedback note
reaches your first mate and the reply can come back. It runs as your own user,
because Infinitary's command refuses programs Infinitary started itself.

An app runs it the way pocket-kit runs any command, with the words on stdin:

```
pocket-relay say|note [--app A] [--source S] [--project KEY] --request-id ID --json -
```

It saves the message as `<spool>/<app>/<id>.json` (the spool is
`~/.local/share/pocket-relay`, or `POCKET_RELAY_SPOOL`) and exits 3, which
pocket-kit already counts as sent, so nothing is lost while Infinitary is
closed. A second run with the same id changes nothing. It exits 1 only when it
cannot save and 2 for a malformed line. If stdin is a pocket-kit JSON report
(`config.feedback.format = :json`, or any error report), the report's `text`
is the message.

**Whose words they are.** `say` sends your words to your first mate as you,
with the same authority as typing in Infinitary's window. `note` records a
line that your first mate reads as information and that gets no reply. The
service lets an app `say` only if its `--app` name is listed in
`POCKET_RELAY_SAY_APPS` in the service's own environment (the unit), comma
separated, exact names; the calling app sets nothing. A `say` from any other
app is sent as a note, and error reports always are. List only apps that
serve you alone: a single-person app with no sign-in, or a game nobody else was
invited to.

### Install

```sh
install -m 755 python/pocket_relay.py ~/.local/bin/pocket-relay
cp templates/pocket-relay.service ~/.config/systemd/user/pocket-relay.service
# edit POCKET_RELAY_SAY_APPS in the unit
systemctl --user daemon-reload
systemctl --user enable --now pocket-relay
```

The service (`pocket-relay serve`) sends what is saved, oldest first:

- `infinitary-axi say [--project KEY] -- <words>`, with no `--wait`, for a say;
- `infinitary-axi note --source S --request-id ID -- <words>` for a note, whose
  request id makes a resend record once.

When Infinitary is closed the launcher answers `NO_CHANNEL`; the relay keeps the
message and tries again every 15 seconds, and no younger message passes it.
Any other refusal, such as the inbox being switched off, is recorded on the
message with its words and retried every 5 minutes. Exit 2 means the line was
wrong: the message is marked failed and not retried. A say has no id, so the
relay resends one only after `NO_CHANNEL`; after a timeout or a crash it reads
the conversation first and counts a matching message as sent.

### Replies

Your first mate's reply often takes longer than `say --wait`'s 50 seconds, so
the relay follows each say itself. It long-polls
`infinitary-axi watch --channel inf:event,inf:cards`, reads the conversation,
and finds the say's round: the earliest message sent through the command, with
the same words, no earlier than 5 seconds before the relay sent it. It keeps
the reply's words, whether it reports a problem, and the first mate's cards
shown or revised since the say. A queued reply is kept and followed until the
real one comes. After 6 hours with no reply the record's state becomes
`no_reply` and the relay stops following it; the reply, if one comes, is in
Infinitary. Reading the conversation again is always safe, so a restart of
either program loses nothing.

Each record holds its `state`: `saved`, `waiting` (for Infinitary to open),
`sent`, `replied`, `failed` or `no_reply`; its `reply` (`words`, `problem`,
`queued`), `cards` (`id`, `title`), `error`, and `saved_at`, `sent_at` and
`replied_at`. The relay is the only writer after the first save.

### Read the records from an app

```ruby
chat = PocketKit::Chat.new(app: "draft")   # spool: defaults to POCKET_RELAY_SPOOL
chat.messages   # oldest first: id, kind, words, state, reply, cards, error, times
chat.waiting?   # a message is on its way, or a say has no reply yet
```

```python
from pocket_kit import Chat

chat = Chat("draft")          # spool= defaults to POCKET_RELAY_SPOOL
chat.messages()               # the same fields, as dicts
chat.waiting()
```

Both read one app's folder, never write, and skip a file that is truncated or
from a newer version. pocket-kit's feedback button does not show replies; it
stays one-way, and replies appear in Infinitary.

### Switch an app

Point the app's commands at the relay, in its service's environment:

```sh
FEEDBACK_COMMAND="/home/you/.local/bin/pocket-relay say --app my-app --project KEY"
ERRORS_COMMAND="/home/you/.local/bin/pocket-relay note --app my-app --source my-app"
```

`--project` names an Infinitary project by key, so your first mate looks at it.
To switch back, restore the old command lines and restart the app.

## The report format

Both pieces can hand the command the same JSON object, one line on stdin.
Errors always use it; feedback uses it with `config.feedback.format = :json`.
The Python helper sends the same object.

```json
{
  "version": 1,
  "kind": "error",
  "app": "My app",
  "source": "request",
  "occurred_at": "2026-10-28T13:45:01.123Z",
  "screen": "notes#show",
  "page": "/notes/7",
  "text": "My app error (source: request)\n\nNoMethodError: undefined method 'title' for nil\n  app/controllers/notes_controller.rb:12:in 'show'\n",
  "context": [],
  "error": {
    "class": "NoMethodError",
    "message": "undefined method 'title' for nil",
    "backtrace": [ "app/controllers/notes_controller.rb:12:in 'show'" ]
  },
  "group": {
    "fingerprint": "3f9a0c2e9b11d4a6",
    "count": 3,
    "first_seen": "2026-10-28T13:35:00.512Z",
    "last_seen": "2026-10-28T13:45:01.123Z"
  }
}
```

| Field | |
| --- | --- |
| `version` | `1`. A change that breaks a reader gets a new number. |
| `kind` | `"error"` or `"feedback"`. |
| `app` | The configured heading. |
| `source` | `"browser"`, `"request"`, or `"job"` (or what the Python helper is given). |
| `occurred_at` | When the report was made, UTC. |
| `screen` | `controller#action`, when known. |
| `page` | The page's path, for page errors. Omitted otherwise. |
| `text` | A plain-text message for a human; a command that only forwards text can use this alone. For feedback it is the text format's message. |
| `context` | Extra lines from the app, e.g. `"Note: 42"` or `"Job: ImportJob"`. |
| `note` | Feedback only: the note as typed. |
| `device` | Feedback only: the checked device fields, keyed as in the form. |
| `error` | Errors only: `class`, `message`, and up to 20 `backtrace` lines. |
| `group` | Errors only: `fingerprint`, `count` (occurrences this report stands for), `first_seen`, `last_seen`. |
| `replay` | Only with session replay on and a replay accepted: `path` (the saved file), `events` (how many), and, from Rails, `viewer` (the path that plays it). |

## The browser core

`app/assets/javascripts/pocket_kit/pocket_kit.js` is one plain file with no
dependencies and no build step. Rails apps get it through importmap as
`pocket_kit`; any other app can copy it and load it with
`<script src="/static/pocket_kit.js"></script>`. It sets `window.PocketKit`
and starts on its own:

- With `<meta name="pocket-kit-errors" content="/path">` in the page, it posts
  uncaught errors and unhandled promise rejections to that path as
  `{"kind": "error", "class", "message", "stack", "page", "screen"}`. The
  optional `<meta name="pocket-kit-screen" content="notes#show">` names the
  screen. `PocketKit.reportError(error)` posts one by hand.
- Each element with `data-pk-feedback="/path"` becomes a feedback button. The
  note is posted to that path as
  `{"kind": "feedback", "text", "screen", "request_id", "device"}`:

```html
<div data-pk-feedback="/pocket-kit/report" data-pk-screen="notes#show">
  <button type="button" data-pk-open aria-label="Send feedback">Feedback</button>
  <span data-pk-sent role="status">Sent</span>
  <dialog aria-label="Send feedback">
    <form>
      <textarea name="text" maxlength="2000" required></textarea>
      <p data-pk-failed role="status">Couldn't send. Your note is still here.</p>
      <button type="button" data-pk-close>Cancel</button>
      <button>Send</button>
    </form>
  </dialog>
</div>
```

- With `<meta name="pocket-kit-replay" content="/path/rrweb-record-2.1.7.min.js">`
  in the page, it loads that same-origin recorder and keeps the last ~30
  seconds in memory, adding them as `"replay"` (a JSON string of rrweb events)
  to each error and note it posts. `data-show-typed-text="true"` on the tag
  stops masking user-editable text, and `data-max-bytes` caps the replay
  (default 1000000). `PocketKit.replayEvents()` returns the current recording.

The core posts only to paths on the page's own origin, sends the page's
`csrf-token` meta tag as `X-CSRF-Token` when there is one, and treats any 2xx
answer as sent.

## Python apps

`python/pocket_kit.py` is a standard-library-only module: copy it into the
app. It sends errors and feedback through the same kind of command, in the same
report, grouped by the same rule.

```python
from pocket_kit import Reporter

kit = Reporter(command_env="ERRORS_COMMAND", app="My app", request_id_prefix="my-app")

# Where the app handles a request:
try:
    response = handle(request)
except Exception as error:
    kit.report_error(error, source="request", context=["Path: " + request.path])
    raise

# The path the page's pocket_kit.js posts to (both errors and feedback):
status = kit.handle_browser_report(request_body_bytes)
```

`Reporter` also takes `sent_exit_codes` (default `(0, 3)`), `group_window`
(default 600 seconds), and `screens`, the set of screen names a page may
claim. For session replay, pass `replay_dir` (off without it), and optionally
`max_replay_bytes` (default 1000000), `replay_keep` (default 100, reached
once files are old enough to prune) and `replay_max_age` (seconds, default 7
days; while `replay_dir` is set, expired replays are deleted when the
`Reporter` is created, on every report and save, and by `expire_replays()`). If
you turn replay off by omitting `replay_dir`, delete the old replay directory
yourself or keep `replay_dir` set until it empties. Serve
`rrweb-record-2.1.7.min.js` from `app/assets/javascripts/pocket_kit/vendor/`
next to `pocket_kit.js` and add the `pocket-kit-replay` meta tag (see "The
browser core"). If you change `max_replay_bytes`, put the same value in the
meta tag's `data-max-bytes`. Replays are viewed with `viewer/replay.html`.
`report_feedback(text, screen=None, context=None, device=None,
request_id=None, replay=None)` sends a note directly. The command runs in the calling thread
and has 10 seconds.
`handle_browser_report` checks and caps every field the same way the Rails
engine does and returns the HTTP status to answer with: 202 or 200 when
accepted, 404 when no command is configured, 400, 413 or 422 for a bad post,
429 past 30 a minute.

## Adding a piece

Each piece keeps to its own files, so adding one does not change the others:

1. `lib/pocket_kit/<piece>.rb`: a `PocketKit::<Piece>` module, its settings as
   `PocketKit.<piece>`, and any initializer it needs (reopen `PocketKit::Engine`).
   Require it from `lib/pocket_kit.rb`.
2. `app/controllers/pocket_kit/`, `app/views/pocket_kit/<piece>/`: endpoints and
   partials, if it has any. Add its routes to `config/routes.rb`.
3. `app/assets/javascripts/pocket_kit/<piece>_controller.js` and
   `app/assets/stylesheets/pocket_kit/<piece>.css`; pin the controller in
   `config/importmap.rb` under `controllers/pocket_kit/`.
4. Text under `pocket_kit.<piece>` in `config/locales/en.yml`.
5. Tests in `test/<piece>/`, using the dummy app in `test/dummy`; show the
   piece in the dummy app's layout.
6. A section in this README.

## Development

```sh
bundle install
bundle exec rake test         # unit and integration tests
bundle exec rake test:system  # browser tests; needs Chrome or Chromium
(cd python && python3 -m unittest)  # the Python helper and pocket-relay
```

## License

MIT. See [LICENSE](LICENSE).
