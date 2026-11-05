"""Offline transport regression: python3 -m unittest discover -s tests -p 'test_*.py'."""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ui  # importing debrid directly is circular
from debrid.services import premiumize
import requests
from requests.adapters import BaseAdapter


class ProviderAdapter(BaseAdapter):
    """Inspect requests' actual encoding; reproduce the measured 8 KiB GET ceiling."""
    def __init__(self):
        self.calls = []

    def send(self, request, **kwargs):
        self.calls.append(request)
        response = requests.Response()
        response.request = request
        response.status_code = 200
        params = parse_qs(request.body or '') if request.method == 'POST' else parse_qs(urlsplit(request.url).query)
        if len(request.url) > 8192:
            response.status_code = 414
            response._content = b'<html>414 Request-URI Too Large</html>'
        elif urlsplit(request.url).path.endswith('/cache/check'):
            response._content = json.dumps({'status': 'success', 'response': [i % 2 == 0 for i, _ in enumerate(params.get('items[]', []))]}).encode()
        else:
            response._content = b'{"status":"success"}'
        return response

    def close(self):
        pass


def element(count=1):
    # No private provider input: the defect is in request construction, not a response.
    return SimpleNamespace(Releases=[SimpleNamespace(hash=format(i, '040x'), cached=[], title='Synthetic release', download=['magnet:?xt=urn:btih:' + format(i, '040x') + '&dn=A+B &tr=https%3A%2F%2Fexample.invalid%2Fa']) for i in range(count)], files=lambda: [], deviation=lambda: '.*')


class PremiumizeTransportTests(unittest.TestCase):
    def setUp(self):
        self.old_session, self.old_key = premiumize.session, premiumize.api_key
        self.adapter = ProviderAdapter()
        premiumize.session = requests.Session()
        premiumize.session.mount('https://www.premiumize.me/', self.adapter)
        premiumize.api_key = 'synthetic-test-key'

    def tearDown(self):
        premiumize.session.close()
        premiumize.session, premiumize.api_key = self.old_session, self.old_key

    def assert_secure_form(self, request):
        self.assertEqual(request.method, 'POST')
        self.assertEqual(urlsplit(request.url).query, '')
        self.assertNotIn('synthetic-test-key', request.url)
        self.assertEqual(request.headers['Authorization'], 'Bearer synthetic-test-key')
        self.assertEqual(request.headers['Content-Type'], 'application/x-www-form-urlencoded')

    def test_200_hash_cache_check_preserves_order_without_long_url(self):
        item = element(200)
        premiumize.check(item)
        self.assertEqual([r.cached for r in item.Releases], [['PM'] if i % 2 == 0 else [] for i in range(200)])
        self.assertEqual(len(self.adapter.calls), 1)
        request = self.adapter.calls[0]
        self.assert_secure_form(request)
        self.assertEqual(parse_qs(request.body)['items[]'], [r.hash for r in item.Releases])

    def test_cached_download_posts_complete_magnet_and_auth_header(self):
        item = element()
        self.assertTrue(premiumize.download(item))
        self.assertEqual(len(self.adapter.calls), 2)
        for request in self.adapter.calls:
            self.assert_secure_form(request)
        self.assertEqual(parse_qs(self.adapter.calls[0].body)['items[]'], item.Releases[0].download)
        self.assertEqual(parse_qs(self.adapter.calls[1].body)['src'], item.Releases[0].download)

    def test_uncached_download_posts_complete_magnet_and_auth_header(self):
        item = element()
        self.assertTrue(premiumize.download(item, stream=False))
        self.assertEqual(len(self.adapter.calls), 1)
        self.assert_secure_form(self.adapter.calls[0])
        self.assertEqual(parse_qs(self.adapter.calls[0].body)['src'], item.Releases[0].download)


if __name__ == '__main__':
    unittest.main()
