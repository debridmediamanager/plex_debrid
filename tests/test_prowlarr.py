"""Prowlarr results, driven by a real search captured on 2026-12-21.

Prowlarr puts its own http download proxy in magnetUrl, never a magnet: every
magnetUrl in the capture is http://<prowlarr>/<id>/download?..., which answers a
301 to the real magnet. A few results only carry a downloadUrl that serves the
.torrent itself, and one proxy answered 500.
"""
import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import ui  # first: importing scraper directly is circular
import releases
import scraper.services
from scraper.services import prowlarr


FIXTURE = json.loads((Path(__file__).parent / 'fixtures/prowlarr_sintel.json').read_text())


class Response:
    def __init__(self, status=200, headers=None, content=b''):
        self.status_code = status
        self.headers = headers or {}
        self.content = content


class Prowlarr:
    def __init__(self):
        self.fetched = []

    def get(self, url, headers=None, timeout=None, allow_redirects=True):
        if '/api/v1/search' in url:
            return Response(content=json.dumps(FIXTURE['search']).encode())
        self.fetched.append(url)
        answer = FIXTURE['resolved'][url]
        headers = {}
        if answer['location']:
            headers['Location'] = answer['location']
        if answer['content_type']:
            headers['Content-Type'] = answer['content_type']
        body = base64.b64decode(answer['body_b64']) if answer['body_b64'] else b''
        return Response(answer['status'], headers, body)


@pytest.fixture
def api(monkeypatch):
    fake = Prowlarr()
    monkeypatch.setattr(prowlarr, 'session', fake)
    monkeypatch.setattr(prowlarr, 'base_url', 'http://127.0.0.1:19696')
    monkeypatch.setattr(prowlarr, 'ui_print', lambda *a, **k: None)
    monkeypatch.setattr(scraper.services, 'active', ['prowlarr'])
    return fake


def test_fixture_has_no_real_magnets_in_magnet_url():
    urls = [r['magnetUrl'] for r in FIXTURE['search'] if r.get('magnetUrl')]
    assert urls and not any(u.startswith('magnet:') for u in urls)


def normalized(title):
    title = title.replace(' ', '.').replace(':', '').replace("'", '')
    return releases.regex.sub(r'\.+', '.', title)


def wanted(altquery='Sintel'):
    return [r for r in FIXTURE['search'] if normalized(r['title']).lower().startswith(altquery.lower())]


def test_every_release_carries_a_magnet_and_its_hash(api):
    found = prowlarr.scrape('Sintel', 'Sintel')
    expected = [r for r in wanted() if FIXTURE['resolved'][r.get('magnetUrl') or r['downloadUrl']]['status'] != 500]
    assert len(expected) > 50
    assert len(found) == len(expected)
    for release in found:
        assert release.download[0].startswith('magnet:?xt=urn:btih:')
        assert len(release.hash) == 40


def test_hashes_match_what_prowlarr_reported(api):
    expected = {('[prowlarr: ' + r['indexer'] + ']', normalized(r['title']), r['size']): r['infoHash'].lower()
                for r in wanted() if r.get('infoHash')}
    found = prowlarr.scrape('Sintel', 'Sintel')
    checked = 0
    for release in found:
        key = (release.source, release.title, round(release.size * 1000000000))
        if key in expected:
            assert release.hash.lower() == expected[key]
            checked += 1
    assert checked > 30


def test_a_torrent_file_becomes_a_magnet(api, monkeypatch):
    torrent_urls = [u for u, a in FIXTURE['resolved'].items() if a['body_b64']]
    rows = [dict(r, magnetUrl=None) for r in FIXTURE['search'] if r.get('downloadUrl') in torrent_urls]
    monkeypatch.setitem(FIXTURE, 'search', rows)
    found = prowlarr.scrape('Sintel', 'Sintel')
    assert api.fetched and set(api.fetched) <= set(torrent_urls)
    assert [r.hash.lower() for r in found] == ['a779fa758f2229586eebc2e5960eb32fe5659596'] * len(rows)


def test_an_unrelated_title_is_not_resolved(api):
    assert prowlarr.scrape('Sintel', 'Big.Buck.Bunny') == []
    assert api.fetched == []


def test_the_download_url_is_tried_when_the_magnet_proxy_fails(api, monkeypatch):
    failed = next(a for a in FIXTURE['resolved'].values() if a['status'] == 500)
    row = next(r for r in FIXTURE['search'] if r.get('magnetUrl') and FIXTURE['resolved'].get(r.get('downloadUrl'), {}).get('body_b64'))
    monkeypatch.setitem(FIXTURE, 'search', [row])
    monkeypatch.setitem(FIXTURE['resolved'], row['magnetUrl'], failed)
    found = prowlarr.scrape('Sintel', 'Sintel')
    assert api.fetched == [row['magnetUrl'], row['downloadUrl']]
    assert [r.hash.lower() for r in found] == [row['infoHash'].lower()]


def test_a_magnet_without_a_hash_falls_back_to_the_download_url(api, monkeypatch):
    row = next(r for r in FIXTURE['search'] if r.get('magnetUrl') and FIXTURE['resolved'].get(r.get('downloadUrl'), {}).get('body_b64'))
    broken = dict(FIXTURE['resolved'][row['magnetUrl']], location='magnet:?xt=urn:btih:nothex&dn=Sintel')
    monkeypatch.setitem(FIXTURE, 'search', [row])
    monkeypatch.setitem(FIXTURE['resolved'], row['magnetUrl'], broken)
    found = prowlarr.scrape('Sintel', 'Sintel')
    assert [r.hash.lower() for r in found] == [row['infoHash'].lower()]


def test_an_http_link_that_names_a_hash_is_still_resolved(api, monkeypatch):
    row = next(r for r in FIXTURE['search'] if r.get('magnetUrl') and FIXTURE['resolved'].get(r.get('downloadUrl'), {}).get('body_b64'))
    disguised = row['magnetUrl'] + '&xt=urn:btih:' + '1' * 40
    monkeypatch.setitem(FIXTURE, 'search', [dict(row, magnetUrl=disguised)])
    monkeypatch.setitem(FIXTURE['resolved'], disguised, FIXTURE['resolved'][row['magnetUrl']])
    found = prowlarr.scrape('Sintel', 'Sintel')
    assert [r.download[0][:7] for r in found] == ['magnet:'] and api.fetched == [disguised]


def test_a_relative_hand_off_is_followed(api, monkeypatch):
    row = next(r for r in FIXTURE['search'] if r.get('magnetUrl') and FIXTURE['resolved'][r['magnetUrl']]['location'])
    hop = row['magnetUrl'].replace('/download?', '/indexer-download?')
    relative = '/' + hop.split('/', 3)[3]
    monkeypatch.setitem(FIXTURE, 'search', [dict(row, downloadUrl=None)])
    monkeypatch.setitem(FIXTURE['resolved'], hop, FIXTURE['resolved'][row['magnetUrl']])
    monkeypatch.setitem(FIXTURE['resolved'], row['magnetUrl'], dict(FIXTURE['resolved'][row['magnetUrl']], location=relative))
    found = prowlarr.scrape('Sintel', 'Sintel')
    assert api.fetched == [row['magnetUrl'], hop]
    assert [r.download[0] for r in found] == [FIXTURE['resolved'][hop]['location']]
