class JrcHoyaTv::Connection < ApplicationRecord
  self.table_name = 'jrc_hoya_tv_connections'

  belongs_to :account
  encrypts :credentials
  self.filter_attributes += [:credentials]
  validates :credentials, presence: true
  validates :account_id, uniqueness: true

  def configuration
    JSON.parse(credentials)
  end

  def interval(group)
    settings.fetch(group == 'live' ? 'live_interval' : 'history_interval', group == 'live' ? 5 : 120).to_i.clamp(
      group == 'live' ? 5 : 60, group == 'live' ? 300 : 900
    )
  end

  def stale_after(group)
    [settings.fetch("#{group}_stale_after", interval(group) * 3).to_i, interval(group) * 2].max
  end

  def cache_version
    Digest::SHA256.hexdigest("#{id}:#{updated_at.to_f}:#{credentials}")[0, 20]
  end
end
