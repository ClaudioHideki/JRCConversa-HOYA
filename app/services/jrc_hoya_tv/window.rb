class JrcHoyaTv::Window
  attr_reader :selection

  def initialize(params = {})
    @selection = { 'mode' => params.fetch('mode', 'last_hour') }
    raise ArgumentError, 'invalid_window' unless %w[last_hour today fixed].include?(@selection['mode'])

    if @selection['mode'] == 'fixed'
      @selection.merge!(params.slice('start', 'end'))
      bounds
    end
  end

  def bounds
    Time.use_zone('America/Sao_Paulo') do
      finish = selection['mode'] == 'fixed' ? Time.zone.iso8601(selection.fetch('end')) : Time.current
      start = case selection['mode']
              when 'fixed' then Time.zone.iso8601(selection.fetch('start'))
              when 'today' then finish.beginning_of_day
              else finish - 1.hour
              end
      raise ArgumentError, 'invalid_window' unless finish > start && finish - start <= 7.days && finish <= Time.current + 1.minute

      [start.strftime('%Y-%m-%d %H:%M:%S'), finish.strftime('%Y-%m-%d %H:%M:%S')]
    end
  end

  def key
    Digest::SHA256.hexdigest(selection.to_json)[0, 24]
  end
end
