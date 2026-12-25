"""Debrid-Link, driven by responses captured from the API on 2026-12-21.

/seedbox/cached answers 503 endpointDisabled. A bare hash sent to /seedbox/add is only
added when Debrid-Link has the torrent cached (200, downloadPercent 100); an uncached one
answers 422 notAddTorrent and costs nothing. The same hash as a magnet would be accepted
uncached and spend a daily add (docs/providers/debrid-link.md, 2026-09-17).

/seedbox/list is newest first (read on 2026-12-22: created descending), and a duplicate add
returns the account's existing torrent with the same id, moved to the top. So a probe cannot
tell a torrent another client just added from its own; the library is reread before each probe.
"""
import copy
import json
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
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
        self.lists = []
        self.during_add = []  # what other clients do while an add is in flight
        self.flood = flood
        self.broken = broken
        self.library = [t['id'] for t in FIXTURE['list_page']['body']['value']] + ([HIT['id']] if held else [])
        # created times as the live list has them: newest first, one per second here
        self.clock = 1797000000
        self.created = {torrent_id: self.clock - n for n, torrent_id in enumerate(self.library)}

    def touch(self, torrent_id):
        # an add, a duplicate one too, gives the torrent a fresh created time (docs 2026-10-03)
        self.clock += 1
        self.created[torrent_id] = self.clock
        if torrent_id not in self.library:
            self.library.append(torrent_id)

    def get(self, url, headers=None, **kwargs):
        path = urlsplit(url).path
        if path.endswith('/seedbox/cached'):
            return Response(FIXTURE['cached_endpoint'])
        if path.endswith('/seedbox/list'):
            self.lists.append(url)
            page = copy.deepcopy(FIXTURE['list_page'])
            wanted = parse_qs(urlsplit(url).query).get('ids')
            newest_first = sorted(self.library, key=lambda i: -int(self.created[i]))
            rows = [{'id': i, 'created': self.created[i]} for i in newest_first if not wanted or i in wanted[0].split(',')]
            query = parse_qs(urlsplit(url).query)
            if not wanted:
                size, number = int(query.get('perPage', ['20'])[0]), int(query.get('page', ['0'])[0])
                more = len(rows) > (number + 1) * size
                rows = rows[number * size:(number + 1) * size]
                page['body']['pagination'].update(page=number, next=number + 1 if more else -1)
            page['body']['value'] = rows
            return Response(page)
        raise AssertionError(url)

    def post(self, url, headers=None, data=None, **kwargs):
        assert urlsplit(url).path.endswith('/seedbox/add'), url
        assert isinstance(data, dict)  # form-encoded by requests, so a magnet's & survives
        self.adds.append(data['url'])
        if self.during_add:
            self.during_add.pop(0)(self)
        if self.flood:
            return Response(FLOOD)
        if self.broken:
            return Response({'status': 500, 'body': 'Bad Gateway'})
        if data['url'].lower() == SINTEL:
            self.touch(HIT['id'])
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


def another_client_adds_sintel(fake):
    fake.touch(HIT['id'])


def test_fixture_list_is_newest_first():
    created = [t['created'] for t in FIXTURE['list_newest_first']['body']['value']]
    assert len(created) > 10 and created == sorted(created, reverse=True)


def test_a_torrent_another_client_adds_during_the_check_is_not_removed(api):
    fake = api()
    fake.during_add = [another_client_adds_sintel]  # while the first probe is out
    item = element(release(UNCACHED), release(SINTEL))
    debridlink.check(item)
    assert fake.adds == [UNCACHED, SINTEL]
    assert fake.removed == [] and HIT['id'] in fake.library  # the user's torrent stays
    assert item.Releases[1].cached == ['DL']


def test_the_library_is_reread_from_the_top_before_each_probe(api):
    fake = api()
    debridlink.check(element(release(UNCACHED), release(SINTEL)))
    full, *recent = [u for u in fake.lists if 'ids=' not in u]
    assert parse_qs(urlsplit(full).query)['perPage'] == ['100']
    # every probe rereads the top first, one short page while nothing new came in
    assert len(recent) == 2
    assert all(parse_qs(urlsplit(u).query)['page'] == ['0'] for u in recent)


def test_an_unreadable_library_stops_the_probes(api):
    fake = api()
    real_get = fake.get

    def list_fails_after_the_snapshot(url, **kwargs):
        if '/seedbox/list' in url and len(fake.lists) >= 1 and 'ids=' not in url:
            fake.lists.append(url)
            return Response({'status': 500, 'body': 'Bad Gateway'})
        return real_get(url, **kwargs)
    fake.get = list_fails_after_the_snapshot
    item = element(release(UNCACHED), release(SINTEL))
    debridlink.check(item)
    assert fake.adds == [] and all(r.cached == [] for r in item.Releases)


def test_a_burst_of_adds_by_another_client_rereads_the_whole_library(api):
    fake = api()

    def burst(fake):
        # more than a page of new torrents, with the user's own copy of Sintel below them
        another_client_adds_sintel(fake)
        for n in range(25):
            fake.touch('s9%022d' % n)
    fake.during_add = [burst]
    item = element(release(UNCACHED), release(SINTEL))
    debridlink.check(item)
    assert fake.removed == [] and HIT['id'] in fake.library


def test_a_duplicate_add_on_top_does_not_hide_new_torrents_below(api):
    # a page with one torrent already known (re-added, so on top) above 19 new ones and
    # the other client's Sintel 21st: the read goes on until it reaches an older torrent
    fake = api()

    def mixed(fake):
        another_client_adds_sintel(fake)
        for n in range(19):
            fake.touch('s9%022d' % n)
        fake.touch(fake.library[0])
    fake.during_add = [mixed]
    item = element(release(UNCACHED), release(SINTEL))
    debridlink.check(item)
    assert fake.removed == [] and HIT['id'] in fake.library


def test_a_torrent_added_while_the_library_is_read_is_not_removed(api):
    # the first probe rereads the top too, so an add during the full read is seen
    fake = api()
    real_get = fake.get

    def add_during_read(url, **kwargs):
        response = real_get(url, **kwargs)
        if len(fake.lists) == 1:
            another_client_adds_sintel(fake)
        return response
    fake.get = add_during_read
    item = element(release(SINTEL))
    debridlink.check(item)
    assert fake.removed == [] and item.Releases[0].cached == ['DL']


def test_created_times_that_are_not_numbers_fall_back_to_a_full_read(api):
    fake = api()
    fake.created = {i: str(c) for i, c in fake.created.items()}
    real_touch = fake.touch

    def touch(torrent_id):
        real_touch(torrent_id)
        fake.created = {i: str(c) for i, c in fake.created.items()}
    fake.touch = touch
    fake.during_add = [another_client_adds_sintel]
    item = element(release(UNCACHED), release(SINTEL))
    debridlink.check(item)
    assert fake.removed == [] and item.Releases[1].cached == ['DL']


class Stalled(requests.Session):
    # a real session whose requests all go to a server that accepts and never answers
    def __init__(self, port):
        super().__init__()
        self.trust_env = False
        self.port = port
        self.sent = []

    def request(self, method, url, **kwargs):
        self.sent.append(method.upper())
        return super().request(method, 'http://127.0.0.1:' + str(self.port) + urlsplit(url).path, **kwargs)


@pytest.fixture
def stalled(monkeypatch):
    server = socket.create_server(('127.0.0.1', 0))  # the backlog accepts, nothing answers
    session = Stalled(server.getsockname()[1])
    monkeypatch.setattr(debridlink, 'session', session)
    monkeypatch.setattr(debridlink, 'timeout', 0.2, raising=False)
    monkeypatch.setattr(debridlink, 'parked_until', 0)
    monkeypatch.setattr(debridlink, 'probed', {})
    yield session
    server.close()


def finish(call):
    # runs call in a thread, so a request that never gives up fails the test, not hangs it
    results = []
    thread = threading.Thread(target=lambda: results.append(call()), daemon=True)
    thread.start()
    thread.join(5)
    assert results, 'still waiting for a connection that never answers'
    return results[0]


@pytest.mark.parametrize('call', [
    lambda: debridlink.get('https://debrid-link.fr/api/v2/seedbox/list'),
    lambda: debridlink.post('https://debrid-link.fr/api/v2/seedbox/add', {'url': SINTEL}),
], ids=['get', 'post'])
def test_a_request_gives_up_on_a_stalled_connection(stalled, call):
    assert finish(call) is None


def test_a_stalled_probe_delete_gives_up_and_is_not_taken_as_removed(stalled):
    assert not finish(lambda: debridlink.remove(HIT['id']))
    assert stalled.sent == ['DELETE', 'GET']


def test_a_stalled_add_is_not_followed_by_the_next_release(stalled):
    # the add may have gone through, so another release must not be added as well
    item = element(release(SINTEL), release(UNCACHED))
    assert finish(lambda: debridlink.download(item, stream=True, query='Sintel')) is False
    assert stalled.sent == ['POST']
    assert debridlink.parked_until > time.time()
