import datetime as dt
import http.cookiejar
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'services/hoya-tv'))
import bridge


def block(items):
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    return {'items': items, 'coverage': {'http': 200, 'complete': True, 'received': len(items), 'total': len(items)},
            'observation': {'requestStartedAt': now, 'responseReceivedAt': now}}


class FakeClient:
    def __init__(self, config, cookies):
        self.autenticado = True
        self.cookies = []
        self.requests = 0
        self.logins = 0


class BridgeTests(unittest.TestCase):
    def test_current_unavailable_reason_is_normalized_from_agent(self):
        raw = {'live': {'agents': block([{'agentName': 'endpoint', 'userName': 'reader',
                'currentState': 'LoggedInAndNotACDAvailable', 'freeReasonDescription': 'Reunião'}])}}
        result = bridge.normalize_snapshot(raw, '2026-12-04 09:00:00', '2026-12-04 10:00:00')
        self.assertEqual(result['agents'][0]['unavailableReason'], 'Reunião')

    def request(self, group='live'):
        return {'config': {'base_url': 'https://example.invalid', 'username': 'reader', 'password': 'local-test'},
                'group': group, 'start': '2026-12-03 09:00:00', 'end': '2026-12-03 10:00:00'}

    def test_live_failure_preserves_last_rows_and_marks_source(self):
        request = self.request()
        request['previous'] = {'queues': block([{'campaignName': 'A', 'queueName': 'Q', 'mediaType': 'Voice', 'waiting': {'cur': 7}}])}
        def collect(client, kind, fields):
            if kind == 'inboundqueue':
                return {'items': [], 'coverage': {'http': 503, 'reason': 'api_request_failed'}}
            return block([])
        with patch.object(bridge, 'SessionClient', FakeClient), patch.object(bridge, 'collect_live', collect):
            result = bridge.collect(request)
        self.assertEqual(result['data']['queues'][0]['waiting'], 7)
        self.assertFalse(result['sources']['queues']['ok'])
        self.assertNotIn('last_success_at', result['sources']['queues'])
        self.assertTrue(result['sources']['agents']['ok'])

    def test_history_replaces_results_without_collapsing_repeated_uuids(self):
        rows = [{'sessionUuid': 'same', 'sessionId': str(i), 'userName': 'person'} for i in range(2)]
        with patch.object(bridge, 'SessionClient', FakeClient), patch.object(bridge, 'collect_history', return_value=block(rows)):
            first = bridge.collect(self.request('history'))
            request = self.request('history')
            request['previous'] = first['raw']
            second = bridge.collect(request)
        self.assertEqual(len(second['data']['sessions']), 2)
        self.assertEqual(second['data']['meta']['sessionIdentity']['repeatedUuidGroups'], 1)

    def test_failed_pause_source_keeps_its_original_window(self):
        request = self.request('history')
        request['previous'] = {'states': {**block([]), 'query_window': ['2026-12-02 08:00:00', '2026-12-02 09:00:00']}}
        def collect(client, kind, *args, **kwargs):
            return block([]) if kind == 'sessionsummary' else {'items': [], 'coverage': {'http': 503}}
        with patch.object(bridge, 'SessionClient', FakeClient), patch.object(bridge, 'collect_history', collect):
            result = bridge.collect(request)
        self.assertIn('2026-12-02T08:00:00', result['data']['meta']['pausePeriodStart'])
        self.assertIn('2026-12-03T09:00:00', result['data']['meta']['periodStart'])

    def test_rate_limit_stops_further_sources(self):
        with patch.object(bridge, 'SessionClient', FakeClient), patch.object(bridge, 'collect_live',
                return_value={'items': [], 'coverage': {'http': 429}}) as fetch:
            result = bridge.collect(self.request())
        self.assertEqual(fetch.call_count, 1)
        self.assertTrue(all(not source['ok'] for source in result['sources'].values()))

    def test_session_cookie_roundtrip_and_single_renewal(self):
        cookie = http.cookiejar.Cookie(0, 'session', 'opaque-test-value', None, False,
            'example.invalid', True, False, '/', True, True, None, True, None, None, {}, False)
        client = bridge.SessionClient(self.request()['config'], [vars(cookie)])
        self.assertTrue(client.autenticado)
        with patch.object(bridge.ClienteHOYA, 'requisitar', side_effect=[bridge.FalhaAPI('expired', 401), ({'http': 200}, {})]), \
                patch.object(client, 'authenticate') as login:
            client.requisitar('/softdial/repserver/hoya/live')
        self.assertEqual(login.call_count, 1)
        self.assertTrue(client.renewed)

    def test_invalid_cached_cookie_400_is_renewed_once(self):
        client = bridge.SessionClient(self.request()['config'], [])
        with patch.object(bridge.ClienteHOYA, 'requisitar', side_effect=[bridge.FalhaAPI('invalid cookie', 400), ({'http': 200}, {})]), \
                patch.object(client, 'authenticate') as login:
            client.requisitar('/softdial/repserver/hoya/live')
        self.assertEqual(login.call_count, 1)
        self.assertTrue(client.renewed)


if __name__ == '__main__':
    unittest.main()
