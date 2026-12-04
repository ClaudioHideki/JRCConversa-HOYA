require 'open3'
require 'timeout'

class JrcHoyaTv::CollectJob < ApplicationJob
  queue_as { arguments[2] == 'history' ? :low : :default }

  def perform(connection_id, selection, group, token)
    connection = JrcHoyaTv::Connection.find(connection_id)
    return unless connection.account.active? && connection.account.feature_enabled?('jrc_contact_center')

    cache = JrcHoyaTv::Cache.new(connection, JrcHoyaTv::Window.new(selection))
    gate = cache.key("gate:#{cache.scope(group)}")
    return unless Redis::Alfred.get(gate) == token

    unless cache.active?(group)
      Redis::Alfred.delete_if_equals(gate, token)
      return
    end

    lock = cache.key("session-lock:#{group}")
    unless Redis::Alfred.set(lock, token, nx: true, ex: group == 'live' ? 110 : 230)
      Redis::Alfred.delete_if_equals(gate, token)
      return
    end

    begin
      execute_collection(cache, group, token, gate)
    ensure
      Redis::Alfred.delete_if_equals(lock, token)
      Redis::Alfred.delete_if_equals(gate, token)
    end
    cache.kick(group)
  end

  private

  def execute_collection(cache, group, token, gate)
    previous = cache.private_read("private:#{cache.scope(group)}")
    session = cache.private_read("session:#{group}")
    start, finish = cache.window.bounds
    request = { config: cache.connection.configuration, cookies: session.fetch('cookies', []), group: group,
                start: start, end: finish, previous: previous.fetch('raw', {}),
                peer: cache.private_read('private:live').fetch('raw', {}) }
    result = run_bridge(request, group)
    return unless Redis::Alfred.get(gate) == token

    state = cache.read(cache.scope(group))
    if result['error']
      state['error'] = result['error']
      state['failures'] = state.fetch('failures', 0) + 1
    else
      JrcHoyaTv::Journey.apply(cache, result) if group == 'live'
      merge_result(state, result)
      cache.private_write("private:#{cache.scope(group)}", result.slice('raw'))
      cache.private_write("session:#{group}", result.slice('cookies'))
    end
    interval = cache.connection.interval(group)
    delay = [interval * (2**[state.fetch('failures', 0), 4].min), group == 'live' ? 120 : 900].min
    delay = [delay - result.fetch('latency_ms', 0).to_f / 1000, 0.25].max if state.fetch('failures', 0).zero?
    state.merge!('next_at' => Time.now.to_f + delay, 'completed_at' => Time.current.iso8601,
                 'version' => SecureRandom.hex(12), 'latency_ms' => result['latency_ms'])
    cache.write(cache.scope(group), state)
  end

  def merge_result(state, result)
    statuses = state['sources'] ||= {}
    result.fetch('sources').each do |name, source|
      previous = statuses.fetch(name, {})
      if previous['last_success_at'] && source['last_success_at']
        source['observed_interval_seconds'] = Time.iso8601(source['last_success_at']) - Time.iso8601(previous['last_success_at'])
      end
      statuses[name] = previous.merge(source)
    end
    failures = result['sources'].values.any? { |source| source['ok'] == false }
    state.merge!('data' => result['data'], 'failures' => failures ? state.fetch('failures', 0) + 1 : 0,
                 'error' => failures ? 'source_failed' : nil, 'requests' => result['requests'], 'logins' => result['logins'])
  end

  def run_bridge(request, group)
    output = nil
    Open3.popen2(ENV.fetch('HOYA_TV_PYTHON', 'python3'), '-B', Rails.root.join('services/hoya-tv/bridge.py').to_s,
                pgroup: true, err: File::NULL) do |input, reader, process|
      begin
        Timeout.timeout(group == 'live' ? 90 : 210) do
          input.write(request.to_json)
          input.close
          output = reader.read
          raise IOError unless process.value.success?
        end
      rescue Timeout::Error
        Process.kill('KILL', -process.pid)
        process.value
        return { 'error' => 'collector_timeout' }
      end
    end
    JSON.parse(output)
  rescue Errno::ENOENT, IOError, JSON::ParserError
    { 'error' => 'collector_unavailable' }
  end
end
