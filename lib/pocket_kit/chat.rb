require "json"
require "time"

module PocketKit
  # One app's messages as `pocket-relay` saved them, read-only. The relay
  # saves each message in <spool>/<app>/<id>.json and updates it as Infinitary
  # answers (see "Talk to your first mate in Infinitary" in the README).
  #
  #   chat = PocketKit::Chat.new(app: "draft")
  #   chat.messages   # oldest first
  #   chat.waiting?   # a message is on its way, or a say has no reply yet
  #
  # A file that is missing, half-written or from another version is skipped.
  class Chat
    VERSION = 1
    APP_FORMAT = /\A[A-Za-z0-9][A-Za-z0-9._:@+-]{0,127}\z/
    OPEN_STATES = %w[saved waiting sent].freeze

    # `kind` is "say" or "note". `state` is saved, waiting, sent, replied,
    # failed or no_reply. `reply` is nil, or a Reply; `cards` are the first
    # mate's cards shown since the reply, each with `id` and `title`.
    Message = Struct.new(:id, :kind, :words, :state, :reply, :cards, :error,
                         :saved_at, :sent_at, :replied_at, keyword_init: true)
    Reply = Struct.new(:words, :problem, :queued, keyword_init: true)
    Card = Struct.new(:id, :title, keyword_init: true)

    attr_reader :app, :spool

    def self.default_spool
      ENV["POCKET_RELAY_SPOOL"].presence || File.join(Dir.home, ".local", "share", "pocket-relay")
    end

    def initialize(app:, spool: nil)
      raise ArgumentError, "app is a plain name" unless app.to_s.match?(APP_FORMAT)

      @app = app.to_s
      @spool = (spool || self.class.default_spool).to_s
    end

    def messages
      records.sort_by { |record| [ record["saved_at"], record["id"].to_s ] }.map { |record| message(record) }
    end

    def waiting?
      messages.any? do |message|
        OPEN_STATES.include?(message.state) && (message.state != "sent" || message.kind == "say")
      end
    end

    private

    def records
      Dir.children(File.join(spool, app)).filter_map do |name|
        next if name.start_with?(".") || !name.end_with?(".json")

        record = read(File.join(spool, app, name))
        record if readable?(record)
      end
    rescue SystemCallError
      []
    end

    def read(path)
      JSON.parse(File.read(path))
    rescue SystemCallError, JSON::ParserError
      nil
    end

    def readable?(record)
      record.is_a?(Hash) && record["version"] == VERSION && record["app"] == app &&
        %w[say note].include?(record["kind"]) && record["words"].is_a?(String) &&
        parse_time(record["saved_at"])
    end

    def message(record)
      reply = record["reply"]
      Message.new(
        id: record["id"], kind: record["kind"], words: record["words"], state: record["state"],
        reply: reply.is_a?(Hash) ? Reply.new(words: reply["words"], problem: reply["problem"] == true, queued: reply["queued"] == true) : nil,
        cards: Array(record["cards"]).grep(Hash).map { |card| Card.new(id: card["id"], title: card["title"]) },
        error: record["error"], saved_at: parse_time(record["saved_at"]),
        sent_at: parse_time(record["sent_at"]), replied_at: parse_time(record["replied_at"])
      )
    end

    def parse_time(value)
      Time.iso8601(value) if value.is_a?(String)
    rescue ArgumentError
      nil
    end
  end
end
