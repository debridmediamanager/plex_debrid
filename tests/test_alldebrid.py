import copy
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import ui  # first: importing debrid directly is circular
import releases
from debrid.services import alldebrid


FIXTURES = json.loads((Path(__file__).parent / 'fixtures/alldebrid.json').read_text())
HASH = FIXTURES['ready_status']['data']['magnets']['hash']
ID = FIXTURES['ready_status']['data']['magnets']['id']
LINKS = ['https://alldebrid.com/f/' + letter * 43 for letter in 'AB']


class Response:
    def __init__(self, body=None, status=200):
        self.status_code = status
        self.content = b'' if body is None else json.dumps(body).encode()


class API:
    """Stateful fixture-backed account, including AD's same-id re-upload behavior."""
    def __init__(self, held=False, ready=True, failures=None, legacy=False):
        self.row = copy.deepcopy(FIXTURES['ready_status']['data']['magnets'])
        if not ready:
            self.row = copy.deepcopy(FIXTURES['ad_magnet_status_regressed']['body']['data']['magnets'])
        self.account = {ID: copy.deepcopy(self.row)} if held else {}
        self.ready = ready
        self.failures = failures or {}
        self.legacy = legacy
        self.deleted = []
        self.uploaded = []
        self.unlocked = []
        self.saved = []

    def get(self, url, **kwargs):
        # Only the throttle regression uses this historical prefix to reach the
        # old unlock path. All other scenarios reject the removed GET API.
        if not self.legacy:
            return Response({'status': 'error', 'error': {'code': 'DISCONTINUED'}})
        path = urlsplit(url).path
        if path.endswith('/magnet/instant'):
            return Response({'status': 'success', 'data': {'magnets': [{'instant': True}]}})
        if path.endswith('/magnet/upload'):
            return Response(FIXTURES['upload'])
        if path.endswith('/magnet/status'):
            return Response({'status': 'success', 'data': {'magnets': {'links': [{'link': link} for link in LINKS]}}})
        if path.endswith('/link/unlock'):
            return self.failures['link/unlock']
        raise AssertionError(url)

    def post(self, url, data=None, **kwargs):
        endpoint = urlsplit(url).path.split('/v4.1/')[-1]
        data = data or {}
        if endpoint in self.failures:
            return self.failures[endpoint]
        if endpoint == 'magnet/status':
            rows = list(self.account.values())
            if 'id' in data:
                rows = self.account[int(data['id'])]
            return Response({'status': 'success', 'data': {'magnets': rows}})
        if endpoint == 'magnet/upload':
            self.uploaded.append(data['magnets[]'])
            self.account[ID] = copy.deepcopy(self.row)
            body = copy.deepcopy(FIXTURES['upload'])
            body['data']['magnets'][0]['ready'] = self.ready
            return Response(body)
        if endpoint == 'magnet/delete':
            torrent_id = int(data['id'])
            self.deleted.append(torrent_id)
            self.account.pop(torrent_id, None)
            return Response(FIXTURES['deleted'])
        if endpoint == 'magnet/files':
            return Response(FIXTURES['files'] if self.ready else FIXTURES['ad_magnet_files_regressed']['body'])
        if endpoint == 'link/unlock':
            self.unlocked.append(data['link'])
            return Response(FIXTURES['unlock'])
        if endpoint == 'user/links/save':
            self.saved.extend(data['links[]'])
            return Response(FIXTURES['saved'])
        return Response({'status': 'error', 'error': {'code': '404'}}, 404)


def element(hash=HASH):
    release = releases.release('[test]', 'torrent', 'Example.1080p', [], 1,
                               ['magnet:?xt=urn:btih:' + hash + '&dn=Example'])
    return SimpleNamespace(Releases=[release], deviation=lambda: '.*', files=lambda: [])


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(alldebrid, 'ui_print', lambda *args, **kwargs: None)
    monkeypatch.setattr(alldebrid.time, 'sleep', lambda seconds: None)


def use(monkeypatch, **kwargs):
    api = API(**kwargs)
    monkeypatch.setattr(alldebrid, 'session', api)
    return api


def test_cached_download_saves_every_nested_locked_link(monkeypatch):
    api = use(monkeypatch)
    assert alldebrid.download(element()) is True
    assert api.unlocked == LINKS
    assert api.saved == LINKS
    assert ID in api.account
    assert not api.deleted


def test_check_probes_upload_and_marks_ready(monkeypatch):
    api = use(monkeypatch)
    item = element()
    alldebrid.check(item)
    assert item.Releases[0].cached == ['AD']
    assert ID in api.account
    assert not api.unlocked


def test_new_cache_miss_is_deleted(monkeypatch):
    api = use(monkeypatch, ready=False)
    item = element()
    alldebrid.check(item)
    assert api.uploaded
    assert api.deleted == [ID]
    assert not api.account
    assert item.Releases[0].cached == []


@pytest.mark.parametrize('operation', ['check', 'download'])
def test_held_regressed_magnet_is_never_deleted_or_reuploaded(monkeypatch, operation):
    api = use(monkeypatch, held=True, ready=False)
    item = element()
    item.Releases[0].cached = ['RD', 'AD']
    result = getattr(alldebrid, operation)(item)
    assert not result
    assert ID in api.account
    assert api.uploaded == []
    assert api.deleted == []
    assert item.Releases[0].cached == ['RD']
    assert not api.saved


def test_duplicate_hashes_share_one_probe_and_do_not_duplicate_cache_marker(monkeypatch):
    api = use(monkeypatch)
    item = element()
    item.Releases += element(HASH.upper()).Releases
    alldebrid.check(item)
    alldebrid.check(item)
    assert [release.cached for release in item.Releases] == [['AD'], ['AD']]
    assert len(api.uploaded) == 1


def test_ownership_snapshot_failure_never_uploads_or_deletes(monkeypatch):
    api = use(monkeypatch, failures={'magnet/status': Response(status=503)})
    assert alldebrid.download(element()) is False
    assert not api.uploaded
    assert not api.deleted


def test_snapshot_ids_protect_held_magnet_even_if_hash_does_not_match(monkeypatch):
    api = use(monkeypatch, held=True, ready=False)
    api.account[ID]['hash'] = 'f' * 40
    assert alldebrid.download(element()) is False
    assert ID in api.account
    assert api.deleted == []


def test_empty_503_at_unlock_returns_false_without_crashing(monkeypatch):
    api = use(monkeypatch, failures={'link/unlock': Response(status=503)}, legacy=True)
    assert alldebrid.download(element()) is False
    assert api.saved == []


@pytest.mark.parametrize('endpoint', ['magnet/upload', 'magnet/status', 'magnet/files', 'link/unlock', 'user/links/save'])
@pytest.mark.parametrize('code', ['AUTH_BLOCKED', 'NO_SERVER', 'MUST_BE_PREMIUM'])
def test_error_envelopes_never_report_download_success(monkeypatch, endpoint, code):
    api = use(monkeypatch, failures={endpoint: Response(FIXTURES['errors'][code])})
    assert alldebrid.download(element()) is False
    assert not api.saved


def test_dead_token_cannot_be_saved_as_playable(monkeypatch):
    api = use(monkeypatch, failures={'link/unlock': Response(FIXTURES['ad_unlock_dead_token']['body'])})
    assert alldebrid.download(element()) is False
    assert not api.saved


@pytest.mark.parametrize('endpoint,fixture', [('magnet/upload', 'upload_item_error'), ('magnet/files', 'files_item_error')])
def test_per_magnet_errors_never_report_success(monkeypatch, endpoint, fixture):
    api = use(monkeypatch, failures={endpoint: Response(FIXTURES[fixture])})
    assert alldebrid.download(element()) is False
    assert not api.saved


def test_ready_status_with_empty_files_does_not_succeed(monkeypatch):
    api = use(monkeypatch, failures={'magnet/files': Response(FIXTURES['ad_magnet_files_regressed']['body'])})
    assert alldebrid.download(element()) is False
    assert not api.saved


def test_uncached_download_requires_successful_upload(monkeypatch):
    use(monkeypatch, failures={'magnet/upload': Response(FIXTURES['upload_item_error'])})
    assert alldebrid.download(element(), stream=False) is False


def test_uncached_download_keeps_requested_download(monkeypatch):
    api = use(monkeypatch, ready=False)
    assert alldebrid.download(element(), stream=False) is True
    assert ID in api.account
    assert api.deleted == []


def test_stream_download_removes_new_uncached_probe(monkeypatch):
    api = use(monkeypatch, ready=False)
    assert alldebrid.download(element()) is False
    assert api.uploaded
    assert api.deleted == [ID]
    assert not api.account


def test_ready_upload_followed_by_regressed_status_is_not_cached(monkeypatch):
    api = use(monkeypatch)
    api.row = copy.deepcopy(FIXTURES['ad_magnet_status_regressed']['body']['data']['magnets'])
    item = element()
    alldebrid.check(item)
    assert item.Releases[0].cached == []
    assert api.deleted == [ID]
    assert not api.account


def test_uncached_probe_is_cleaned_without_another_status_read(monkeypatch):
    api = use(monkeypatch, ready=False)
    status = api.post

    def fail_after_snapshot(url, **kwargs):
        if url.endswith('/magnet/status') and kwargs.get('data', {}).get('id'):
            return Response(status=503)
        return status(url, **kwargs)

    monkeypatch.setattr(api, 'post', fail_after_snapshot)
    alldebrid.check(element())
    assert api.uploaded
    assert api.deleted == [ID]
    assert not api.account


@pytest.mark.parametrize('body', [None, [], {}, {'data': {}}, {'status': 'success', 'data': {'magnets': [{}]}}])
def test_invalid_ownership_response_cannot_trigger_upload(monkeypatch, body):
    api = use(monkeypatch, failures={'magnet/status': Response(body)})
    item = element()
    item.Releases[0].cached = ['AD']
    alldebrid.check(item)
    assert item.Releases[0].cached == []
    assert not api.uploaded
    assert not api.deleted
