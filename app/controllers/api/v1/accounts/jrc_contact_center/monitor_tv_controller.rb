class Api::V1::Accounts::JrcContactCenter::MonitorTvController < Api::V1::Accounts::JrcContactCenter::BaseController
  before_action -> { authorize_contact_center!(:access?) }

  def show
    response.headers['Cache-Control'] = 'no-store'
    connection = JrcHoyaTv::Connection.find_by(account: Current.account)
    return render json: base_payload.merge(configured: false) unless connection

    window = JrcHoyaTv::Window.new(params.permit(:mode, :start, :end).to_h)
    cache = JrcHoyaTv::Cache.new(connection, window)
    cache.touch!
    render json: base_payload.merge(configured: true, snapshot: cache.payload)
  rescue ArgumentError, KeyError
    render json: base_payload.merge(error: 'invalid_window'), status: :unprocessable_entity
  end

  def document
    response.headers['Cache-Control'] = 'no-store'
    root = Rails.root.join('services/hoya-tv/frontend')
    html = File.read(root.join('layout.html')).sub('__HOYA_INLINE_CSS__') { File.read(root.join('painel.css')) }
    html = html.sub('__HOYA_INLINE_JS__') { File.read(root.join('painel.js')) }
    html = html.sub('__HOYA_DATA_JSON__', '{}')
    render json: base_payload.merge(html: html)
  end
end
