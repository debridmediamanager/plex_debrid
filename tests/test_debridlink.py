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
HIT = FIXTURE['add_hash_hit']['body']['value']
SINTEL = HIT['hashString']
UNCACHED = FIXTURE['add_hash_miss']['form']['url']
FLOOD = {'status': 503, 'body': {'success': False, 'error': 'floodDetected',
                                 'error_description': 'API rate limits reached. Please wait 1 hour.'}}


class Response:
    def __init__(self, captured):
        self.status_code = captured['status']
        self.content = json.dumps(captured['body']).encode()


class API:
    def __init__(self, flood=False, held=False, broken=False, sticky=False):
        self.sticky = sticky  # answers the delete but keeps the torrent
        self.adds = []
        self.removed = []
        self.flood = flood
        self.broken = broken
        self.library = [t['id'] for t in FIXTURE['list_page']['body']['value']] + ([HIT['id']] if held else [])

    def get(self, url, headers=None, **kwargs):
        path = urlsplit(url).path
        if path.endswith('/seedbox/cached'):
            return Response(FIXTURE['cached_endpoint'])
        if path.endswith('/seedbox/list'):
            page = copy.deepcopy(FIXTURE['list_page'])
            wanted = parse_qs(urlsplit(url).query).get('ids')
            page['body']['value'] = [{'id': i} for i in self.library if not wanted or i in wanted[0].split(',')]
            return Response(page)
        raise AssertionError(url)

    def post(self, url, headers=None, data=None, **kwargs):
        assert urlsplit(url).path.endswith('/seedbox/add'), url
        assert isinstance(data, dict)  # form-encoded by requests, so a magnet's & survives
        self.adds.append(data['url'])
        if self.flood:
            return Response(FLOOD)
        if self.broken:
            return Response({'status': 500, 'body': 'Bad Gateway'})
        if data['url'].lower() == SINTEL:
            if HIT['id'] not in self.library:
                self.library.append(HIT['id'])
            return Response(FIXTURE['add_hash_hit'])
        if data['url'].startswith('magnet:'):
            return Response(FIXTURE['add_magnet_uncached'])
        if len(data['url']) == 40:
            return Response(FIXTURE['add_hash_miss'])
        return Response(FIXTURE['add_bad_hash'])

    def delete(self, url, headers=None, **kwargs):
        torrent_id = urlsplit(url).path.split('/')[-2]
        self.removed.append(torrent_id)
        if torrent_id in self.library and not self.sticky:
            self.library.remove(torrent_id)
        return Response({'status': 200, 'body': {'success': True, 'value': [torrent_id]}})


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
        monkeypatch.setattr(debridlink, 'probed', {}, raising=False)
        monkeypatch.setattr(debridlink, 'ui_print', lambda *a, **k: None)
        return fake
    return make


def test_fixture_records_the_disabled_cache_endpoint():
    assert FIXTURE['cached_endpoint']['body']['error'] == 'endpointDisabled'
    assert FIXTURE['add_hash_miss']['body']['error'] == 'notAddTorrent'
    assert FIXTURE['add_hash_hit']['body']['value']['downloadPercent'] == 100


def test_check_marks_only_what_debrid_link_has_cached(api):
    fake = api()
    library = list(fake.library)
    item = element(release(UNCACHED), release(SINTEL), release(SINTEL.upper(), title='Sintel.2010.copy'),
                   releases.release('[test]', 'torrent', 'x', [], 1, ['http://x']))
    debridlink.check(item)
    assert [r.cached for r in item.Releases] == [[], ['DL'], ['DL']]
    assert fake.adds == [UNCACHED, SINTEL]  # bare hashes, each once: a magnet would be added uncached
    assert fake.removed == [HIT['id']] and fake.library == library  # the probe is taken back out


def test_check_leaves_a_torrent_the_account_already_held(api):
    fake = api(held=True)
    item = element(release(SINTEL))
    debridlink.check(item)
    assert item.Releases[0].cached == ['DL'] and fake.removed == []


def test_check_remembers_answers(api):
    fake = api()
    debridlink.check(element(release(UNCACHED), release(SINTEL)))
    debridlink.check(element(release(UNCACHED), release(SINTEL)))
    assert fake.adds == [UNCACHED, SINTEL]


def test_check_stops_on_an_unknown_answer(api):
    fake = api(broken=True)
    item = element(release(UNCACHED), release(SINTEL))
    debridlink.check(item)
    assert fake.adds == [UNCACHED] and all(r.cached == [] for r in item.Releases)


def test_uncached_releases_still_reach_the_uncached_download(api):
    fake = api()
    item = element(release(UNCACHED))
    debridlink.check(item)
    assert item.Releases[0].cached == []  # so content.classes falls through to stream=False
    assert debridlink.download(item, stream=False) is True
    assert fake.adds[-1] == item.Releases[0].download[0]
    assert FIXTURE['add_magnet_uncached']['body']['value']['name'] == 'pd test'  # dn after the & arrived


def test_cached_download_adds_the_bare_hash(api):
    fake = api()
    item = element(release(UNCACHED), release(SINTEL.upper()))
    assert debridlink.download(item, stream=True) is True
    assert fake.adds == [UNCACHED, SINTEL.upper()]


def test_download_stops_on_an_unknown_answer(api):
    fake = api(broken=True)
    assert debridlink.download(element(release(UNCACHED), release(SINTEL)), stream=True) is False
    assert fake.adds == [UNCACHED]


def test_flood_parks_every_add_for_an_hour(api):
    fake = api(flood=True)
    assert debridlink.download(element(release(UNCACHED), release(SINTEL)), stream=True) is False
    assert fake.adds == [UNCACHED]
    item = element(release(SINTEL))
    debridlink.check(item)
    assert debridlink.download(item, stream=True) is False
    assert fake.adds == [UNCACHED]


def test_a_probe_that_cannot_be_removed_stops_the_check(api):
    fake = api(sticky=True)
    item = element(release(SINTEL), release('1' * 40))
    debridlink.check(item)
    assert fake.adds == [SINTEL] and fake.removed == [HIT['id']]
    assert all(r.cached == [] for r in item.Releases)
    debridlink.check(element(release('2' * 40)))  # the next item does not probe either
    assert fake.adds == [SINTEL]


def test_an_unknown_answer_parks_the_next_releases_too(api):
    fake = api(broken=True)
    assert debridlink.download(element(release(UNCACHED)), stream=True) is False
    fake.broken = False
    # content.classes and debrid.download call once per release
    assert debridlink.download(element(release(SINTEL)), stream=True) is False
    assert debridlink.download(element(release(SINTEL)), stream=False) is False
    assert fake.adds == [UNCACHED]


def test_a_refused_hash_is_not_sent_twice(api):
    fake = api()
    assert debridlink.download(element(release(UNCACHED)), stream=True) is False
    assert debridlink.download(element(release(UNCACHED.upper(), title='Sintel.2010.other')), stream=True) is False
    assert fake.adds == [UNCACHED]
