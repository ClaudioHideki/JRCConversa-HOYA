class JrcHoyaTv::Journey
  def self.apply(cache, result)
    Time.use_zone('America/Sao_Paulo') do
      now = Time.current
      key = "journeys:#{now.to_date}"
      starts = cache.private_read(key)
      rows = result.dig('sources', 'users', 'ok') ? result.dig('raw', 'users', 'items') : []
      Array(rows).each do |row|
        user = row['userName'].to_s.strip
        next if user.blank? || row['LogonTime'].blank?

        begin
          login = Time.zone.parse(row['LogonTime'].to_s)
        rescue ArgumentError, TypeError
          next
        end
        next unless login && login.to_date == now.to_date && login <= now

        previous = starts[user] && Time.iso8601(starts[user])
        starts[user] = login.iso8601 if previous.nil? || login < previous
      end
      cache.private_write(key, starts)
      Array(result.dig('data', 'agents')).each do |agent|
        agent['journeyStartedAt'] = starts[agent['user'].to_s.strip]
        agent['journeyBasis'] = 'first_observed_login_today'
      end
    end
  end
end
