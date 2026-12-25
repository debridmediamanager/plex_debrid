"""Real-Debrid, put.io and Premiumize when an answer never comes.

An add whose answer is lost may still have gone through. Real-Debrid and put.io make a second
copy when a magnet is added again (measured 2026-12-25 and 2026-11-15), Premiumize returns the
transfer it already has. The provider here is a real local server, so real requests time out.
"""
import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
import ui  # first: importing debrid directly is circular
import releases
from debrid.services import premiumize, putio, realdebrid

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/lost_answers.json').read_text())
SINTEL = FIXTURE['realdebrid']['torrent']['hash']
BUNNY = 'dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c'
ADDS = {realdebrid: '/torrents/addMagnet', putio: '/transfers/add', premiumize: '/transfer/create'}


class Provider:
    def __init__(self):
        self.calls = []
        self.forms = []
        self.silent = []  # path parts that are handled but never answered
        self.override = {}  # path part: (status, body)
        self.torrents = []
        self.done = threading.Event()

    def count(self, part):
        return len([call for call in self.calls if part in call])

    def answer(self, method, path):
        for part, reply in self.override.items():
            if part in path:
                return reply
        if path.endswith('/addMagnet'):
            self.torrents.append(FIXTURE['realdebrid']['torrent'])
            return 201, {'id': self.torrents[-1]['id'], 'uri': ''}
        if path.endswith('/rest/1.0/torrents'):
            return (200, self.torrents) if self.torrents else (204, None)
        if '/selectFiles/' in path or method == 'DELETE':
            return 204, None
        if path.endswith('/transfers/add'):
            self.torrents.append(BUNNY)
            return self.recorded('transfers-add-known')
        if path.endswith('/transfers/list'):
            return self.recorded('transfers-list-one' if self.torrents else 'transfers-list-empty')
        if path.endswith('/transfer/create'):
            return 200, FIXTURE['premiumize']['create']
        if path.endswith('/cache/check'):
            return 200, {'status': 'success', 'response': [True]}
        raise AssertionError(path)

    @staticmethod
    def recorded(name):
        return FIXTURE['putio'][name]['status'], FIXTURE['putio'][name]['body']


@pytest.fixture
def provider(monkeypatch):
    fake = Provider()

    class Handler(BaseHTTPRequestHandler):
        def handle_any(self):
            path = urlsplit(self.path).path
            fake.forms.append(parse_qs(self.rfile.read(int(self.headers.get('Content-Length') or 0)).decode()))
            fake.calls.append(self.command + ' ' + path)
            status, body = fake.answer(self.command, path)
            if any(part in path for part in fake.silent):
                fake.done.wait(20)
                return
            content = b'' if body is None else body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            if not status == 204:
                self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        do_GET = do_POST = do_DELETE = handle_any

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    server.block_on_close = False
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
    real_request = requests.Session.request

    def request(self, method, url, **kwargs):
        # realdebrid.delete used requests.delete, so reroute every session
        self.trust_env = False
        parts = urlsplit(url)
        return real_request(self, method, 'http://127.0.0.1:' + str(server.server_port) + parts.path + '?' + parts.query, **kwargs)
    monkeypatch.setattr(requests.Session, 'request', request)
    for service in ADDS:
        monkeypatch.setattr(service, 'session', requests.Session())
        monkeypatch.setattr(service, 'timeout', 0.3, raising=False)
        monkeypatch.setattr(service, 'parked_until', 0, raising=False)
        monkeypatch.setattr(service, 'unanswered', set(), raising=False)
    yield fake
    fake.done.set()
    server.shutdown()
    server.server_close()


def finish(call):
    # in a thread, so a request that never gives up fails the test instead of hanging it
    results = []

    def run():
        try:
            results.append(call())
        except Exception as e:
            results.append(e)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(2)
    assert results, 'still waiting for an answer that never comes'
    if isinstance(results[0], Exception):
        raise results[0]
    return results[0]


def element(service, *titles):
    hash = SINTEL if service is realdebrid else BUNNY
    return SimpleNamespace(deviation=lambda: '.*', files=lambda: [], Releases=[
        releases.release('[test]', 'torrent', title, [], 1, ['magnet:?xt=urn:btih:' + hash]) for title in titles or ['One']])


def add(service, *titles, stream=False):
    return finish(lambda: service.download(element(service, *titles), stream=stream))


@pytest.mark.parametrize('service', ADDS, ids=lambda s: s.short)
def test_requests_give_up_on_a_server_that_does_not_answer(provider, service):
    provider.silent = ['/torrents', '/transfers/', '/cache/']
    if not service is premiumize:
        assert finish(lambda: service.get('https://host/rest/1.0/torrents')) is None
    assert not hasattr(finish(lambda: service.post('https://host/api/cache/check', {})), 'id')
    if service is realdebrid:
        assert finish(lambda: service.delete('https://host/rest/1.0/torrents/delete/X')) is None


@pytest.mark.parametrize('service', ADDS, ids=lambda s: s.short)
@pytest.mark.parametrize('lost', ['timeout', 'bad gateway'])
def test_a_lost_add_is_not_followed_by_the_next_release(provider, service, lost):
    if lost == 'timeout':
        provider.silent = [ADDS[service]]
    else:
        provider.override = {ADDS[service]: (502, '<html>Bad Gateway</html>')}
    assert add(service, 'One', 'Two') is False
    assert add(service, 'Three') is False  # the dispatcher hands releases over one at a time
    assert provider.count(ADDS[service]) == 1
    assert service.parked_until > time.time()


@pytest.mark.parametrize('service', [realdebrid, putio], ids=lambda s: s.short)
def test_a_lost_add_that_went_through_is_found_and_not_added_again(provider, service, monkeypatch):
    provider.silent = [ADDS[service]]
    assert add(service) is False
    provider.silent = []
    monkeypatch.setattr(service, 'parked_until', 0)
    assert add(service) is True
    assert provider.count(ADDS[service]) == 1
    assert service.unanswered == set()


@pytest.mark.parametrize('service', [realdebrid, putio], ids=lambda s: s.short)
def test_a_lost_add_that_never_arrived_is_sent_again(provider, service, monkeypatch):
    provider.silent = [ADDS[service]]
    assert add(service) is False
    provider.silent, provider.torrents = [], []
    monkeypatch.setattr(service, 'parked_until', 0)
    assert add(service) is True
    assert provider.count(ADDS[service]) == 2


@pytest.mark.parametrize('service,listing', [(realdebrid, '/rest/1.0/torrents'), (putio, '/transfers/list')], ids=['RD', 'PUT'])
def test_nothing_is_added_while_the_account_cannot_be_read(provider, service, listing, monkeypatch):
    provider.silent = [ADDS[service]]
    assert add(service) is False
    provider.silent, provider.override = [], {listing: (503, 'unavailable')}
    monkeypatch.setattr(service, 'parked_until', 0)
    assert add(service) is False
    assert provider.count(ADDS[service]) == 1
    assert service.unanswered and service.parked_until > time.time()


def test_putio_searches_every_page_of_transfers(provider):
    provider.override = {'/transfers/list/continue': provider.recorded('transfers-list-continue'),
                         '/transfers/list': provider.recorded('transfers-list-four')}
    assert finish(lambda: putio.held('magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567')) is True
    assert provider.calls == ['GET /v2/transfers/list', 'POST /v2/transfers/list/continue']
    assert provider.forms[1] == {'cursor': [FIXTURE['putio']['transfers-list-four']['body']['cursor']]}


def test_putio_finds_a_transfer_that_has_no_hash_yet(provider):
    fresh = FIXTURE['putio']['transfers-add-known']['body']['transfer']
    assert fresh['hash'] is None
    provider.override = {'/transfers/list': (200, {'status': 'OK', 'transfers': [fresh]})}
    assert finish(lambda: putio.held('magnet:?xt=urn:btih:' + BUNNY)) is True
    # the account may keep the same magnet in base32
    base32 = base64.b32encode(bytes.fromhex(BUNNY)).decode()
    provider.override['/transfers/list'][1]['transfers'][0] = dict(fresh, source='magnet:?xt=urn:btih:' + base32)
    assert finish(lambda: putio.held('magnet:?xt=urn:btih:' + BUNNY)) is True


def test_putio_finds_a_lost_add_of_a_torrent_link(provider, monkeypatch):
    link = 'https://indexer.example/file.torrent?id=1&key=2'
    item = element(putio)
    item.Releases = [releases.release('[test]', 'torrent', 'One', [], 1, [link])]
    assert item.Releases[0].hash == ''
    provider.silent = ['/transfers/add']
    assert finish(lambda: putio.download(item)) is False
    assert provider.forms[0] == {'url': [link]}  # it was cut at the first &
    provider.silent = []
    fresh = dict(FIXTURE['putio']['transfers-add-known']['body']['transfer'], source=link)
    provider.override = {'/transfers/list': (200, {'status': 'OK', 'transfers': [fresh]})}
    monkeypatch.setattr(putio, 'parked_until', 0)
    assert finish(lambda: putio.download(item)) is True
    assert provider.count('/transfers/add') == 1


def test_putio_recognises_a_lost_add_offered_again_with_other_trackers(provider, monkeypatch):
    provider.silent = ['/transfers/add']
    assert add(putio) is False
    provider.silent = []
    monkeypatch.setattr(putio, 'parked_until', 0)
    item = element(putio)
    item.Releases[0].download = [item.Releases[0].download[0] + '&tr=udp%3A%2F%2Fother']
    assert finish(lambda: putio.download(item)) is True
    assert provider.count('/transfers/add') == 1


def test_a_lost_real_debrid_file_selection_is_repeated_on_the_same_torrent(provider, monkeypatch):
    provider.silent = ['/selectFiles/']
    assert add(realdebrid) is False
    provider.silent = []
    monkeypatch.setattr(realdebrid, 'parked_until', 0)
    assert add(realdebrid) is True
    assert provider.count('/addMagnet') == 1
    assert provider.count('/selectFiles/' + provider.torrents[0]['id']) == 2


def test_a_failed_real_debrid_torrent_does_not_count_as_added(provider):
    provider.torrents = [dict(FIXTURE['realdebrid']['torrent'], status='magnet_error')]
    assert finish(lambda: realdebrid.held(SINTEL)) is False


def cached_element():
    item = element(realdebrid)
    item.Releases[0].files = [SimpleNamespace(files=[SimpleNamespace(id='1')], wanted=1)]
    return item


def test_a_lost_info_answer_after_a_cached_add_does_not_crash_or_add_again(provider, monkeypatch):
    provider.silent = ['/torrents/info/']
    provider.override = {'/torrents/info/': (200, {})}
    assert finish(lambda: realdebrid.download(cached_element())) is False
    provider.silent = []
    provider.override = {'/torrents/info/': (200, {'links': ['l'], 'filename': 'Sintel', 'status': 'downloaded'}),
                         '/unrestrict/link': (200, {})}
    monkeypatch.setattr(realdebrid, 'parked_until', 0)
    assert finish(lambda: realdebrid.download(cached_element())) is True
    assert provider.count('/addMagnet') == 1


def test_a_torrent_found_in_the_account_is_never_deleted(provider):
    provider.torrents = [FIXTURE['realdebrid']['torrent']]
    provider.override = {'/torrents/info/': (200, {'links': [], 'status': 'downloaded'})}
    realdebrid.unanswered.add(SINTEL)
    item = cached_element()
    item.Releases[0].files *= 2  # a second file combination must not add it again either
    assert finish(lambda: realdebrid.download(item)) is False
    assert finish(lambda: realdebrid.download(item)) is False
    assert provider.count('DELETE') == 0 and provider.count('/addMagnet') == 0


REFUSED = {realdebrid: (403, {'error': 'permission_denied', 'error_code': 9}),
           putio: (400, FIXTURE['putio']['transfers-add-garbage']['body']),
           premiumize: (200, {'status': 'error', 'message': 'refused'})}


@pytest.mark.parametrize('service', ADDS, ids=lambda s: s.short)
def test_a_refused_add_still_moves_on_to_the_next_release(provider, service):
    provider.override = {ADDS[service]: REFUSED[service]}
    assert add(service, 'One', 'Two') is False
    assert provider.count(ADDS[service]) == 2
    assert service.parked_until == 0


def test_a_lost_premiumize_cache_check_stops_without_crashing(provider):
    provider.silent = ['/cache/check']
    assert add(premiumize, 'One', 'Two', stream=True) is False
    assert provider.count('/cache/check') == 1 and provider.count('/transfer/create') == 0


def test_a_premiumize_release_named_error_is_added(provider):
    # logerror read .message of any answer containing "error", which this one does not have
    provider.override = {'/transfer/create': (200, dict(FIXTURE['premiumize']['create'], name='Trial and error'))}
    assert add(premiumize) is True
