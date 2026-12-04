class JrcHoyaTv::Cache
  attr_reader :connection, :window

  def initialize(connection, window)
    @connection = connection
    @window = window
  end

  def key(suffix)
    "jrc:hoya-tv:#{connection.account_id}:#{connection.cache_version}:#{suffix}"
  end

  def scope(group)
    group == 'live' ? group : "history:#{window.key}"
  end

  def read(suffix)
    value = Redis::Alfred.get(key(suffix))
    value ? JSON.parse(value) : {}
  end

  def write(suffix, payload)
    Redis::Alfred.setex(key(suffix), payload.to_json, 1.day)
  end

  def private_read(suffix)
    value = Redis::Alfred.get(key(suffix))
    value ? JSON.parse(encryptor.decrypt_and_verify(value)) : {}
  end

  def private_write(suffix, payload)
    Redis::Alfred.setex(key(suffix), encryptor.encrypt_and_sign(payload.to_json), 1.day)
  end

  def touch!
    Redis::Alfred.setex(key("active:#{window.key}"), '1', 60)
    Redis::Alfred.setex(key('active:live'), '1', 60)
    %w[live history].each { |group| kick(group) }
  end

  def active?(group)
    Redis::Alfred.get(key(group == 'live' ? 'active:live' : "active:#{window.key}")).present?
  end

  def kick(group)
    return unless active?(group)

    due = read(scope(group)).fetch('next_at', 0).to_f
    wait = [due - Time.now.to_f, 0].max
    token = SecureRandom.hex(20)
    ttl = wait.ceil + (group == 'live' ? 120 : 240)
    return unless Redis::Alfred.set(key("gate:#{scope(group)}"), token, nx: true, ex: ttl)

    JrcHoyaTv::CollectJob.set(wait: wait.seconds).perform_later(connection.id, window.selection, group, token)
  end

  def payload
    live = read('live')
    history = read(scope('history'))
    data = history.fetch('data', {}).deep_dup
    live_data = live.fetch('data', {})
    %w[agents queues].each { |name| data[name] = live_data.fetch(name, []) }
    meta = data['meta'] ||= {}
    %w[liveCoverage agentTimings captureStartedAt].each { |name| meta[name] = live_data.dig('meta', name) }
    meta['static'] = false
    # Historical completeness is independent of a later successful live refresh.
    meta['notes'] = Array(meta['notes']) + Array(live_data.dig('meta', 'notes')).select do |note|
      note.start_with?('Captura atual', 'Coleta contínua:', 'Alguns tempos de login')
    end
    meta['notes'].uniq!
    { data: data, version: "#{live['version']}:#{history['version']}",
      groups: { live: live.except('data'), history: history.except('data') },
      stale_after: { live: connection.stale_after('live'), history: connection.stale_after('history') },
      intervals: { live: connection.interval('live'), history: connection.interval('history') }, window: window.selection }
  end

  private

  def encryptor
    @encryptor ||= ActiveSupport::MessageEncryptor.new(
      Rails.application.key_generator.generate_key("hoya-tv:#{connection.account_id}", 32), cipher: 'aes-256-gcm'
    )
  end
end
