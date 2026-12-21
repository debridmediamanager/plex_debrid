"""Debrid-Link, driven by responses captured from the API on 2026-12-21.

/seedbox/cached answers 503 endpointDisabled. A bare hash sent to /seedbox/add is only
added when Debrid-Link has the torrent cached (200, downloadPercent 100); an uncached one
answers 422 notAddTorrent and costs nothing. The same hash as a magnet would be accepted
uncached and spend a daily add (docs/providers/debrid-link.md, 2026-09-17).
"""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import ui  # first: importing debrid directly is circular
import releases
from debrid.services import debridlink


FIXTURE = json.loads((Path(__file__).parent / 'fixtures/debridlink.json').read_text())['responses']
SINTEL = FIXTURE['add_hash_hit']['body']['value']['hashString']
UNCACHED = FIXTURE['add_hash_miss']['form']['url']
FLOOD = {'status': 503, 'body': {'success': False, 'error': 'floodDetected',
                                 'error_description': 'API rate limits reached. Please wait 1 hour.'}}


class Response:
    def __init__(self, captured):
        self.status_code = captured['status']
        self.content = json.dumps(captured['body']).encode()


class API:
    def __init__(self, flood=False):
        self.adds = []
        self.flood = flood

    def get(self, url, headers=None, **kwargs):
        if urlsplit(url).path.endswith('/seedbox/cached'):
            return Response(FIXTURE['cached_endpoint'])
        raise AssertionError(url)

    def post(self, url, headers=None, data=None, **kwargs):
        assert urlsplit(url).path.endswith('/seedbox/add'), url
        assert isinstance(data, dict)  # form-encoded by requests, so a magnet's & survives
        self.adds.append(data['url'])
        if self.flood:
            return Response(FLOOD)
        if data['url'].lower() == SINTEL:
            return Response(FIXTURE['add_hash_hit'])
        if data['url'].startswith('magnet:'):
            return Response({'status': 200, 'body': {'success': True, 'value': {'downloadPercent': 0}}})
        if len(data['url']) == 40:
            return Response(FIXTURE['add_hash_miss'])
        return Response(FIXTURE['add_bad_hash'])


def release(hash, title='Sintel.2010.1080p', tail='&dn=Sintel&tr=udp%3A%2F%2Ftracker'):
    return releases.release('[test]', 'torrent', title, [], 1, ['magnet:?xt=urn:btih:' + hash + tail])


def element(*items):
    return SimpleNamespace(Releases=list(items), deviation=lambda: 'Sintel')


@pytest.fixture
def api(monkeypatch):
    def make(**kwargs):
        fake = API(**kwargs)
        monkeypatch.setattr(debridlink, 'session', fake)
        monkeypatch.setattr(debridlink, 'parked_until', 0, raising=False)
        monkeypatch.setattr(debridlink, 'ui_print', lambda *a, **k: None)
        return fake
    return make


def test_fixture_records_the_disabled_cache_endpoint():
    assert FIXTURE['cached_endpoint']['body']['error'] == 'endpointDisabled'
    assert FIXTURE['add_hash_miss']['body']['error'] == 'notAddTorrent'
    assert FIXTURE['add_hash_hit']['body']['value']['downloadPercent'] == 100


def test_check_keeps_hashed_releases_as_candidates(api):
    api()
    item = element(release(UNCACHED), release(SINTEL), releases.release('[test]', 'torrent', 'x', [], 1, ['http://x']))
    debridlink.check(item)
    assert [r.hash.lower() for r in item.Releases] == [UNCACHED, SINTEL]
    assert all(r.cached == ['DL'] for r in item.Releases)


def test_cached_download_sends_bare_hashes_until_one_is_cached(api):
    fake = api()
    item = element(release(UNCACHED), release(SINTEL.upper()), release('1' * 40))
    assert debridlink.download(item, stream=True) is True
    assert fake.adds == [UNCACHED, SINTEL.upper()]  # never a magnet: that would add it uncached


def test_cached_download_fails_when_nothing_is_cached(api):
    fake = api()
    assert debridlink.download(element(release(UNCACHED)), stream=True) is False
    assert fake.adds == [UNCACHED]


def test_uncached_download_sends_the_whole_magnet(api):
    fake = api()
    item = element(release(UNCACHED))
    assert debridlink.download(item, stream=False) is True
    assert fake.adds == [item.Releases[0].download[0]]


def test_flood_parks_every_add_for_an_hour(api):
    fake = api(flood=True)
    item = element(release(UNCACHED), release(SINTEL))
    assert debridlink.download(item, stream=True) is False
    assert fake.adds == [UNCACHED]
    assert debridlink.download(element(release(SINTEL)), stream=True) is False
    assert fake.adds == [UNCACHED]
