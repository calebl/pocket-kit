require "test_helper"
require "open3"
require "tmpdir"

# Spec item 7 of the approved relay plan: PocketKit::Chat reads one app's records,
# read-only. The records come from the real pocket-relay program, so the reader
# is checked against what the relay writes.
class ChatTest < ActiveSupport::TestCase
  PYTHON_DIR = File.expand_path("../../python", __dir__)

  setup { @spool = Dir.mktmpdir }
  teardown { FileUtils.remove_entry(@spool) }

  def save(kind, id, words, app:)
    env = { "POCKET_RELAY_SPOOL" => @spool, "POCKET_RELAY_SAY_APPS" => "draft" }
    _out, err, status = Open3.capture3(env, "python3", File.join(PYTHON_DIR, "pocket_relay.py"), kind,
                                       "--app", app, "--request-id", id, "--json", "-", stdin_data: words)
    assert_equal 3, status.exitstatus, err
    sleep 0.01 # saved_at has millisecond resolution
  end

  # Applies fields to a saved record through the relay's own writer.
  def change(app, id, fields)
    script = "import json, sys, pocket_relay; pocket_relay.Relay(sys.argv[1]).update(sys.argv[2], **json.loads(sys.argv[3]))"
    _out, err, status = Open3.capture3({ "PYTHONPATH" => PYTHON_DIR }, "python3", "-c", script, @spool,
                                       File.join(@spool, app, "#{id}.json"), fields.to_json)
    assert status.success?, err
  end

  test "lists one app's messages oldest first with state, reply and cards" do
    save("say", "d-1", "Where is the save button?", app: "draft")
    save("note", "d-2", "an error", app: "draft")
    save("note", "m-1", "someone else's", app: "marked")
    change("draft", "d-1", state: "replied", replied_at: "2026-12-21T11:05:01.000Z",
                           reply: { words: "Top right", problem: false, queued: false },
                           cards: [ { id: "c-1", title: "Where it is" } ])

    messages = PocketKit::Chat.new(app: "draft", spool: @spool).messages

    assert_equal %w[d-1 d-2], messages.map(&:id)
    first = messages.first
    assert_equal [ "say", "Where is the save button?", "replied" ], [ first.kind, first.words, first.state ]
    assert_equal [ "Top right", false, false ], [ first.reply.words, first.reply.problem, first.reply.queued ]
    assert_equal [ [ "c-1", "Where it is" ] ], first.cards.map { |card| [ card.id, card.title ] }
    assert_equal Time.utc(2026, 12, 21, 11, 5, 1), first.replied_at
    assert_nil messages.last.reply
    assert_equal %w[m-1], PocketKit::Chat.new(app: "marked", spool: @spool).messages.map(&:id)
  end

  test "waits while a message is on its way or a say has no reply, not for a sent note" do
    chat = PocketKit::Chat.new(app: "draft", spool: @spool)
    assert_not chat.waiting?

    save("say", "d-1", "words", app: "draft")
    assert chat.waiting?
    change("draft", "d-1", state: "sent")
    assert chat.waiting?
    change("draft", "d-1", state: "replied")
    assert_not chat.waiting?

    save("note", "d-2", "words", app: "draft")
    change("draft", "d-2", state: "sent")
    assert_not chat.waiting?
  end

  test "skips a truncated file and one from another version" do
    save("note", "n-1", "words", app: "draft")
    File.write(File.join(@spool, "draft", "cut.json"), '{"version": 1, "kind": "no')
    future = JSON.parse(File.read(File.join(@spool, "draft", "n-1.json"))).merge("version" => 2)
    File.write(File.join(@spool, "draft", "future.json"), future.to_json)

    assert_equal %w[n-1], PocketKit::Chat.new(app: "draft", spool: @spool).messages.map(&:id)
  end

  test "a missing spool has no messages and reading creates nothing" do
    missing = File.join(@spool, "nothing")

    assert_empty PocketKit::Chat.new(app: "draft", spool: missing).messages
    assert_not File.exist?(missing)
  end

  test "the spool defaults to POCKET_RELAY_SPOOL" do
    save("note", "n-1", "words", app: "draft")
    previous = ENV.fetch("POCKET_RELAY_SPOOL", nil)
    ENV["POCKET_RELAY_SPOOL"] = @spool

    assert_equal 1, PocketKit::Chat.new(app: "draft").messages.size
  ensure
    ENV["POCKET_RELAY_SPOOL"] = previous
  end

  test "an app name cannot leave the spool" do
    assert_raises(ArgumentError) { PocketKit::Chat.new(app: "../draft", spool: @spool) }
  end
end
