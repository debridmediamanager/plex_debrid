"""Jackett results, driven by a real search captured on 2026-12-22 (tests/fixtures/jackett_sintel.json).

Results either carry a MagnetUri or only a Link to Jackett's /dl/ proxy, which answers a 302
to the magnet, serves the .torrent itself, or 404s. The magnets in the capture all have btih
before another parameter, which the old lookbehind needed; the variants below keep the real
hashes and only move or re-encode the xt parameter, as other indexers send it.
"""
import base64
import copy
import json
from pathlib import Path

import pytest
import ui  # first: importing scraper directly is circular
import releases
import scraper.services
from scraper.services import jackett


FIXTURE = json.loads((Path(__file__).parent / 'fixtures/jackett_sintel.json').read_text())
RESULTS = FIXTURE['search']['Results']


class Response:
    def __init__(self, status=200, headers=None, content=b''):
        self.status_code = status
        self.headers = headers or {}
        self.content = content


class Jackett:
    def __init__(self, results=None, resolved=None):
        self.results = RESULTS if results is None else results
        self.resolved = FIXTURE['resolved'] if resolved is None else resolved
        self.fetched = []

    def get(self, url, timeout=None, allow_redirects=True, headers=None):
        if '/results?' in url:
            return Response(content=json.dumps({'Results': self.results}).encode())
        self.fetched.append(url)
        answer = self.resolved[url]
        headers = {}
        if answer.get('location'):
            headers['Location'] = answer['location']
        if answer.get('content_type'):
            headers['Content-Type'] = answer['content_type']
        body = base64.b64decode(answer['body_b64']) if answer.get('body_b64') else b''
        return Response(answer['status'], headers, body)


@pytest.fixture
def api(monkeypatch):
    def make(**kwargs):
        fake = Jackett(**kwargs)
        monkeypatch.setattr(jackett, 'session', fake)
        monkeypatch.setattr(jackett, 'base_url', 'http://127.0.0.1:19117')
        monkeypatch.setattr(jackett, 'ui_print', lambda *a, **k: None)
        monkeypatch.setattr(scraper.services, 'active', ['jackett'])
        return fake
    return make


def link_only():
    # the results Jackett sent without a MagnetUri: LimeTorrents, whose Link 302s to the magnet
    return [r for r in RESULTS if not r['MagnetUri']]


def magnet_of(result):
    return FIXTURE['resolved'][result['Link']]['location']


def hashes(found):
    return sorted(r.hash.lower() for r in found)


def test_fixture_shapes():
    assert len(link_only()) == 29
    assert all(magnet_of(r).startswith('magnet:?xt=urn:btih:') for r in link_only())
    assert {a['status'] for a in FIXTURE['resolved'].values()} == {200, 302, 404}


def test_every_result_carries_a_magnet_and_its_hash(api):
    api()
    found = jackett.scrape('Sintel', 'Sintel')
    wanted = [r for r in RESULTS if r['Title'].lower().replace(' ', '.').startswith('sintel')]
    assert len(found) == len(wanted) > 100
    assert all(len(r.hash) == 40 and r.download[0].startswith('magnet:') for r in found)


def moved_to_the_end(magnet):
    head, query = magnet.split('?', 1)
    params = query.split('&')
    xt = [p for p in params if p.startswith('xt=')]
    return head + '?' + '&'.join([p for p in params if not p.startswith('xt=')] + xt)


def base32(magnet):
    head, query = magnet.split('?', 1)
    params = query.split('&')
    for i, p in enumerate(params):
        if p.startswith('xt=urn:btih:'):
            params[i] = 'xt=urn:btih:' + base64.b32encode(bytes.fromhex(p[12:])).decode()
    return head + '?' + '&'.join(params)


def expected_hashes():
    # the titles that do not start with the query (Cyrillic, fansub tags) are left out
    return sorted(releases.info_hash(magnet_of(r)).lower() for r in link_only() if r['Title'].lower().startswith('sintel'))


@pytest.mark.parametrize('shape', [moved_to_the_end, base32, lambda m: moved_to_the_end(base32(m)),
                                   lambda m: m.split('&')[0]])
def test_a_proxy_magnet_in_any_xt_shape_is_kept(api, shape):
    resolved = copy.deepcopy(FIXTURE['resolved'])
    for r in link_only():
        resolved[r['Link']]['location'] = shape(magnet_of(r))
    api(results=link_only(), resolved=resolved)
    found = jackett.scrape('Sintel', 'Sintel')
    assert hashes(found) == expected_hashes()


def test_a_proxy_that_hands_off_to_another_link_is_followed(api):
    resolved = copy.deepcopy(FIXTURE['resolved'])
    for r in link_only():
        hop = r['Link'].replace('/dl/', '/indexer-dl/')
        resolved[hop] = dict(resolved[r['Link']])
        resolved[r['Link']] = {'status': 302, 'location': hop, 'content_type': '', 'body_b64': ''}
    api(results=link_only(), resolved=resolved)
    assert hashes(jackett.scrape('Sintel', 'Sintel')) == expected_hashes()


def test_a_served_torrent_becomes_a_magnet(api):
    torrents = [r for r in RESULTS if FIXTURE['resolved'].get(r['Link'] or '', {}).get('body_b64')]
    assert torrents
    results = [dict(r, MagnetUri=None) for r in torrents]
    resolved = copy.deepcopy(FIXTURE['resolved'])
    for r in results:
        resolved[r['Link']]['content_type'] = 'application/x-bittorrent; charset=utf-8'
    api(results=results, resolved=resolved)
    found = jackett.scrape('Sintel', 'Sintel')
    assert len(found) == len(results)
    assert all(len(r.hash) == 40 for r in found)
    assert {r.hash.lower() for r in found} == {t['InfoHash'].lower() for t in torrents}


def test_a_dead_link_is_dropped(api):
    dead = [r for r in RESULTS if FIXTURE['resolved'].get(r['Link'] or '', {}).get('status') == 404]
    assert dead
    api(results=[dict(r, MagnetUri=None) for r in dead])
    assert jackett.scrape('Sintel', 'Sintel') == []


def test_a_magnet_uri_without_a_hash_falls_back_to_the_link(api):
    result = link_only()[0]
    fake = api(results=[dict(result, MagnetUri='magnet:?dn=Sintel')])
    found = jackett.scrape('Sintel', 'Sintel')
    assert [r.hash for r in found] == [releases.info_hash(magnet_of(result))]
    assert fake.fetched == [result['Link']]


def test_a_relative_hand_off_is_followed(api):
    resolved = copy.deepcopy(FIXTURE['resolved'])
    for r in link_only():
        hop = r['Link'].replace('/dl/', '/indexer-dl/')
        resolved[hop] = dict(resolved[r['Link']])
        relative = hop.split('127.0.0.1:19117', 1)[1]
        resolved[r['Link']] = {'status': 302, 'location': relative, 'content_type': '', 'body_b64': ''}
    api(results=link_only(), resolved=resolved)
    assert hashes(jackett.scrape('Sintel', 'Sintel')) == expected_hashes()
