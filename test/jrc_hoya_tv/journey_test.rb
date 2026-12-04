require 'active_support/all'
require 'active_support/testing/time_helpers'
require 'minitest/autorun'

module JrcHoyaTv; end
require_relative '../../app/services/jrc_hoya_tv/journey'

class HoyaJourneyTest < Minitest::Test
  include ActiveSupport::Testing::TimeHelpers
  Cache = Struct.new(:store) do
    def private_read(key) = store.fetch(key, {}).deep_dup
    def private_write(key, value) = store[key] = value.deep_dup
  end

  def test_first_login_survives_reconnection_and_is_shared_by_endpoints
    Time.use_zone('America/Sao_Paulo') do
      travel_to(Time.zone.parse('2026-12-04 14:45:00')) do
        cache = Cache.new({})
        result = { 'sources' => { 'users' => { 'ok' => true } },
                   'raw' => { 'users' => { 'items' => [{ 'userName' => 'agent', 'LogonTime' => '2026-12-04T09:00:00-03:00' }] } },
                   'data' => { 'agents' => [{ 'user' => 'agent' }, { 'user' => 'agent' }] } }
        JrcHoyaTv::Journey.apply(cache, result)
        assert_equal ['2026-12-04T09:00:00-03:00'] * 2, result['data']['agents'].map { |a| a['journeyStartedAt'] }
        result['raw']['users']['items'][0]['LogonTime'] = '2026-12-04T14:00:00-03:00'
        JrcHoyaTv::Journey.apply(cache, result)
        assert_equal '2026-12-04T09:00:00-03:00', result['data']['agents'][0]['journeyStartedAt']
        result['sources']['users']['ok'] = false
        JrcHoyaTv::Journey.apply(cache, result)
        assert_equal '2026-12-04T09:00:00-03:00', result['data']['agents'][0]['journeyStartedAt']
        travel 1.day
        JrcHoyaTv::Journey.apply(cache, result)
        assert_nil result['data']['agents'][0]['journeyStartedAt']
      end
    end
  end
end
