# Usage: bundle exec rails runner script/import_hoya_tv.rb ACCOUNT_ID /private/acesso_api.json
account = Account.find(Integer(ARGV.fetch(0)))
configuration = JSON.parse(File.read(ARGV.fetch(1), encoding: 'UTF-8'))
origin = URI.parse(configuration.fetch('base_url'))
unless origin.is_a?(URI::HTTPS) && origin.host.present? && origin.userinfo.nil? && origin.query.nil? && origin.fragment.nil? &&
       ['', '/'].include?(origin.path) && %w[username password].all? { |key| configuration.fetch(key).is_a?(String) && configuration[key].present? }
  raise ArgumentError, 'Configuração HOYA inválida; use uma origem HTTPS e os acessos fornecidos.'
end
configuration = configuration.slice('base_url', 'username', 'password', 'whatsapp_campaigns')
connection = JrcHoyaTv::Connection.find_or_initialize_by(account: account)
connection.credentials = configuration.to_json
connection.save!
puts({ account_id: account.id, configured: true, live_seconds: connection.interval('live'),
       history_seconds: connection.interval('history') }.to_json)
