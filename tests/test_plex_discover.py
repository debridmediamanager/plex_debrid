"""Plex watchlist endpoints, driven by responses captured from plex.tv on 2026-12-21.

Live measurements behind the fake account (tests/fixtures/plex_discover.json):
- metadata.provider.plex.tv answers 404 for the watchlist, addToWatchlist,
  removeFromWatchlist and library/search; discover.provider.plex.tv serves them.
- discover refuses X-Plex-Container-Size above 100 with 400.
- with no size it returns 20 items (measured with 120 on the list), size=100 returns 100.
- library/metadata stays on metadata.provider (discover drops seasons there).
"""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import ui  # first: importing content directly is circular
from content.services import plex


FIXTURE = json.loads((Path(__file__).parent / 'fixtures/plex_discover.json').read_text())['responses']
MOVIE = FIXTURE['metadata_movie']['body']['MediaContainer']['Metadata'][0]
TOKEN = 'test-token'
DEFAULT_PAGE = 20
MAX_PAGE = 100


class Response:
    def __init__(self, captured, url):
        self.status_code = captured['status']
        body = captured['body']
        self.content = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.url = url


def movie_metadata(n):
    item = copy.deepcopy(MOVIE)
    key = '%024x' % n
    item.update(ratingKey=key, key='/library/metadata/' + key, guid='plex://movie/' + key,
                title='Movie %d' % n, Guid=[{'id': 'imdb://tt%07d' % n}])
    return item


class Account:
    """A plex.tv account whose watchlist only discover.provider serves."""

    def __init__(self, size):
        self.metadata = {m['ratingKey']: m for m in map(movie_metadata, range(1, size + 1))}
        self.watchlist = list(self.metadata)
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append(('GET', url))
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        host = parts.netloc.split('.')[0]
        if parts.path == '/library/sections/watchlist/all':
            if host != 'discover':
                return Response(FIXTURE['metadata_watchlist'], url)
            size = int(query.get('X-Plex-Container-Size', DEFAULT_PAGE))
            if size > MAX_PAGE:
                return Response(FIXTURE['discover_watchlist_size_200'], url)
            start = int(query.get('X-Plex-Container-Start', 0))
            page = copy.deepcopy(FIXTURE['discover_watchlist_size_100'])
            container = page['body']['MediaContainer']
            entries = [self.entry(k) for k in self.watchlist[start:start + size]]
            container.update(offset=start, size=len(entries), totalSize=len(self.watchlist))
            if entries:
                container['Metadata'] = entries
            return Response(page, url)
        if parts.path.startswith('/library/metadata/') and host == 'metadata':
            page = copy.deepcopy(FIXTURE['metadata_movie'])
            page['body']['MediaContainer']['Metadata'] = [self.metadata[parts.path.split('/')[-1]]]
            return Response(page, url)
        if parts.path == '/library/search':
            if host != 'discover':
                return Response(FIXTURE['metadata_search'], url)
            if 'searchProviders' not in query:
                return Response(FIXTURE['discover_search_no_provider'], url)
            return Response(FIXTURE['discover_search'], url)
        raise AssertionError(url)

    def put(self, url, data=None, headers=None):
        self.calls.append(('PUT', url))
        parts = urlsplit(url)
        host = parts.netloc.split('.')[0]
        action = parts.path.rsplit('/', 1)[-1]
        if host != 'discover':
            return Response(FIXTURE['metadata_' + action.replace('ToWatchlist', '').replace('FromWatchlist', '')], url)
        key = parse_qs(parts.query)['ratingKey'][0]
        if action == 'addToWatchlist' and key not in self.watchlist:
            self.watchlist.insert(0, key)
        if action == 'removeFromWatchlist' and key in self.watchlist:
            self.watchlist.remove(key)
        return Response(FIXTURE['discover_' + action.replace('ToWatchlist', '').replace('FromWatchlist', '')], url)

    def entry(self, key):
        m = self.metadata[key]
        return {k: m[k] for k in ('ratingKey', 'key', 'guid', 'type', 'title', 'year', 'thumb', 'addedAt')}


@pytest.fixture
def account(monkeypatch):
    def make(size):
        api = Account(size)
        monkeypatch.setattr(plex, 'session', api)
        monkeypatch.setattr(plex, 'users', [['tester', TOKEN]])
        monkeypatch.setattr(plex, 'remembered', [], raising=False)
        monkeypatch.setattr(plex, 'ui_print', lambda *a, **k: None)
        return api
    return make


def test_fixture_records_the_live_host_split():
    assert FIXTURE['metadata_watchlist']['status'] == 404
    assert FIXTURE['metadata_add']['status'] == 404
    assert FIXTURE['metadata_remove']['status'] == 404
    assert FIXTURE['discover_watchlist_size_200']['status'] == 400
    assert FIXTURE['discover_watchlist_size_100']['status'] == 200


@pytest.mark.parametrize('size', [0, 1, 20, 21, 100, 101, 120, 250])
def test_initial_load_reads_every_page(account, size):
    account(size)
    assert len(plex.watchlist().data) == size


@pytest.mark.parametrize('size', [21, 120, 250])
def test_update_keeps_items_past_the_first_page(account, size):
    account(size)
    wl = plex.watchlist()
    assert wl.update() is False
    assert len(wl.data) == size


def test_update_sees_new_items_and_drops_removed_ones(account):
    api = account(130)
    wl = plex.watchlist()
    removed = api.watchlist.pop(125)
    api.watchlist.append('%024x' % 1)  # already present: no duplicate
    api.metadata['%024x' % 999] = movie_metadata(999)
    api.watchlist.append('%024x' % 999)
    assert wl.update() is True
    keys = {m.ratingKey for m in wl.data}
    assert len(wl.data) == 130
    assert removed not in keys and '%024x' % 999 in keys


def test_add_and_remove_change_the_list(account):
    api = account(0)
    wl = plex.watchlist()
    api.metadata['%024x' % 7] = movie_metadata(7)
    item = plex.movie('%024x' % 7)
    item.user = ['tester', TOKEN]
    wl.add(item, ['tester', TOKEN])
    assert api.watchlist == ['%024x' % 7]
    wl.remove(item)
    assert api.watchlist == []
    puts = [url for method, url in api.calls if method == 'PUT']
    assert puts and all(urlsplit(u).netloc == 'discover.provider.plex.tv' for u in puts)


def test_metadata_stays_on_the_metadata_provider(account):
    api = account(3)
    plex.watchlist()
    hosts = {urlsplit(u).netloc for m, u in api.calls if '/library/metadata/' in u}
    assert hosts == {'metadata.provider.plex.tv'}


def test_search_reads_discover_results(account):
    account(0)
    results = plex.search('nosferatu')
    titles = [r.Metadata.title for r in results]
    assert len(results) == 20 and 'Nosferatu' in titles


def test_update_keeps_the_list_when_a_page_fails(account):
    api = account(130)
    wl = plex.watchlist()
    real_get = api.get

    def failing(url, **kwargs):
        if 'X-Plex-Container-Start=100' in url:
            return Response(FIXTURE['discover_watchlist_size_200'], url)
        return real_get(url, **kwargs)
    api.get = failing
    assert wl.update() is False
    assert len(wl.data) == 130


def test_short_pages_do_not_loop_forever(account):
    api = account(30)
    real_get = api.get

    def short(url, **kwargs):
        response = real_get(url, **kwargs)
        if '/watchlist/' in url and response.status_code == 200:
            body = json.loads(response.content)
            body['MediaContainer']['totalSize'] = 500  # claims more than it ever sends
            if 'X-Plex-Container-Start=0' not in url:
                body['MediaContainer']['size'] = 0
                body['MediaContainer'].pop('Metadata', None)
            response.content = json.dumps(body).encode()
        return response
    api.get = short
    wl = plex.watchlist()
    assert len(wl.data) == 30
    wl.update()
    assert len(wl.data) == 30


def test_update_keeps_the_list_when_a_later_page_comes_back_empty(account):
    api = account(130)
    wl = plex.watchlist()
    real_get = api.get

    def empty_second_page(url, **kwargs):
        response = real_get(url, **kwargs)
        if 'X-Plex-Container-Start=100' in url:
            body = json.loads(response.content)
            body['MediaContainer']['size'] = 0
            body['MediaContainer'].pop('Metadata', None)
            response.content = json.dumps(body).encode()
        return response
    api.get = empty_second_page
    wl.update()
    assert len(wl.data) == 130


def test_one_unreadable_account_does_not_hide_the_others(account, monkeypatch):
    api = account(5)
    monkeypatch.setattr(plex, 'users', [['broken', 'bad-token'], ['tester', TOKEN]])
    real_get = api.get

    def broken_first(url, **kwargs):
        if 'bad-token' in url and '/watchlist/' in url:
            return Response(FIXTURE['metadata_watchlist'], url)
        return real_get(url, **kwargs)
    api.get = broken_first
    wl = plex.watchlist()
    assert len(wl.data) == 5
    api.metadata['%024x' % 999] = movie_metadata(999)
    api.watchlist.append('%024x' % 999)
    assert wl.update() is True
    assert len(wl.data) == 6


def test_an_added_item_survives_the_next_update(account):
    api = account(0)
    wl = plex.watchlist()
    api.metadata['%024x' % 7] = movie_metadata(7)
    wl.add(plex.movie('%024x' % 7), ['tester', TOKEN])
    assert wl.data[0].user == [['tester', TOKEN]]  # update() and remove() read it
    assert wl.update() is False
    assert [m.ratingKey for m in wl.data] == ['%024x' % 7]


def test_search_encodes_the_query(account):
    api = account(0)
    plex.search('Fast & Furious #1')
    url = [u for m, u in api.calls if '/library/search' in u][0]
    query = parse_qs(urlsplit(url).query)
    assert query['query'] == ['Fast & Furious #1'] and query['searchProviders'] == ['discover']


@pytest.mark.parametrize('change', ['total'])
def test_an_inconsistent_second_page_keeps_the_list(account, change):
    api = account(130)
    wl = plex.watchlist()
    real_get = api.get

    def inconsistent(url, **kwargs):
        if 'X-Plex-Container-Start=100' in url and change == 'offset':
            url = url.replace('X-Plex-Container-Start=100', 'X-Plex-Container-Start=0')
        response = real_get(url, **kwargs)
        if 'X-Plex-Container-Start=100' in url and change == 'total':
            body = json.loads(response.content)
            body['MediaContainer']['totalSize'] = 0
            response.content = json.dumps(body).encode()
        return response
    api.get = inconsistent
    wl.update()
    assert len(wl.data) == 130


def test_a_healthy_account_still_loses_removed_items(account, monkeypatch):
    api = account(5)
    monkeypatch.setattr(plex, 'users', [['tester', TOKEN], ['broken', 'bad-token']])
    real_get = api.get

    def broken_second(url, **kwargs):
        if 'bad-token' in url and '/watchlist/' in url:
            return Response(FIXTURE['metadata_watchlist'], url)
        return real_get(url, **kwargs)
    api.get = broken_second
    wl = plex.watchlist()
    api.watchlist.pop(0)
    wl.update()
    assert len(wl.data) == 4


class Household(Account):
    """Several plex.tv accounts with their own watchlists; `unreadable` tokens answer 404."""

    def __init__(self, lists):
        super().__init__(max(k for keys in lists.values() for k in keys))
        self.lists = {token: ['%024x' % n for n in keys] for token, keys in lists.items()}
        self.unreadable = set()

    def get(self, url, headers=None, timeout=None):
        if '/watchlist/' in url:
            token = parse_qs(urlsplit(url).query)['X-Plex-Token'][0]
            if token in self.unreadable:
                self.calls.append(('GET', url))
                return Response(FIXTURE['metadata_watchlist'], url)
            self.watchlist = self.lists[token]
        return super().get(url, headers=headers, timeout=timeout)


A, B = ['anna', 'token-a'], ['ben', 'token-b']
HOLD = getattr(plex.watchlist, 'shared_hold', 1800)  # 30 minutes, the full reload interval


@pytest.fixture
def household(monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(plex.time, 'time', lambda: clock[0])

    def make(lists):
        api = Household(lists)
        monkeypatch.setattr(plex, 'session', api)
        monkeypatch.setattr(plex, 'users', [A, B])
        monkeypatch.setattr(plex, 'remembered', [], raising=False)
        monkeypatch.setattr(plex, 'ui_print', lambda *a, **k: None)
        return api, clock
    return make


def keys(wl):
    return sorted(int(m.ratingKey, 16) for m in wl.data)


def owner_names(wl, n):
    return [u[0] for u in next(m for m in wl.data if int(m.ratingKey, 16) == n).user]


def test_an_owner_who_removes_a_shared_title_stops_owning_it(household):
    api, clock = household({'token-a': [1, 2], 'token-b': [2, 3]})
    wl = plex.watchlist()
    assert owner_names(wl, 2) == ['anna', 'ben']
    api.lists['token-b'].remove('%024x' % 2)
    wl.update()
    assert owner_names(wl, 2) == ['anna']
    # ben's list failing later must not keep a title only anna still had
    api.unreadable.add('token-b')
    api.lists['token-a'].remove('%024x' % 2)
    wl.update()
    assert keys(wl) == [1, 3]


def test_a_shared_title_is_held_while_the_co_owners_list_is_unreadable(household):
    api, clock = household({'token-a': [1, 2], 'token-b': [2, 3]})
    wl = plex.watchlist()
    api.unreadable.add('token-b')
    api.lists['token-a'].remove('%024x' % 2)
    wl.update()
    assert keys(wl) == [1, 2, 3]  # ben may still have it
    assert owner_names(wl, 2) == ['ben']
    clock[0] += HOLD - 1
    wl.update()
    assert keys(wl) == [1, 2, 3]
    clock[0] += 1
    wl.update()
    assert keys(wl) == [1, 3]  # not forever: ben's list stayed unreadable for the whole hold


def test_a_held_title_stays_when_the_co_owners_list_comes_back_with_it(household):
    api, clock = household({'token-a': [1, 2], 'token-b': [2, 3]})
    wl = plex.watchlist()
    api.unreadable.add('token-b')
    api.lists['token-a'].remove('%024x' % 2)
    wl.update()
    api.unreadable.clear()
    clock[0] += HOLD * 2
    wl.update()
    assert keys(wl) == [1, 2, 3] and owner_names(wl, 2) == ['ben']
    # and a fresh hold starts from scratch next time
    api.unreadable.add('token-b')
    wl.update()
    assert keys(wl) == [1, 2, 3]


def test_a_held_title_goes_when_the_co_owners_list_comes_back_without_it(household):
    api, clock = household({'token-a': [1, 2], 'token-b': [2, 3]})
    wl = plex.watchlist()
    api.unreadable.add('token-b')
    api.lists['token-a'].remove('%024x' % 2)
    wl.update()
    api.unreadable.clear()
    api.lists['token-b'].remove('%024x' % 2)
    wl.update()
    assert keys(wl) == [1, 3]


def test_an_unreadable_list_alone_never_drops_its_titles(household):
    api, clock = household({'token-a': [1], 'token-b': [2, 3]})
    wl = plex.watchlist()
    api.unreadable.add('token-b')
    for _ in range(3):
        clock[0] += HOLD
        wl.update()
    assert keys(wl) == [1, 2, 3]


def test_a_title_whose_details_fail_is_skipped_and_retried(household, monkeypatch):
    api, clock = household({'token-a': [1, 2], 'token-b': [3]})
    broken = '%024x' % 2
    real_get = api.get

    def details_fail(url, **kwargs):
        if broken in url and '/library/metadata/' in url:
            return Response(FIXTURE['metadata_watchlist'], url)
        return real_get(url, **kwargs)
    api.get = details_fail
    monkeypatch.setattr(plex.time, 'sleep', lambda s: None)
    wl = plex.watchlist()
    assert keys(wl) == [1, 3]  # one bad title does not hide the rest
    api.get = real_get
    assert wl.update() is True
    assert keys(wl) == [1, 2, 3]


def test_owner_changes_keep_the_shared_owner_list(household):
    # seasons and episodes hold their show's owner list, so it must change in place
    api, clock = household({'token-a': [1, 2], 'token-b': [2, 3]})
    wl = plex.watchlist()
    element = next(m for m in wl.data if int(m.ratingKey, 16) == 2)
    shared = element.user
    api.lists['token-b'].remove('%024x' % 2)
    wl.update()
    assert element.user is shared and owner_names(wl, 2) == ['anna']
    api.lists['token-b'].append('%024x' % 2)
    wl.update()
    assert element.user is shared and owner_names(wl, 2) == ['anna', 'ben']


def test_a_partly_read_list_that_still_shows_the_title_keeps_it(household):
    api, clock = household({'token-a': [1, 2], 'token-b': [2] + list(range(100, 230))})
    wl = plex.watchlist()
    real_get = api.get

    def second_page_fails(url, **kwargs):
        if 'token-b' in url and 'X-Plex-Container-Start=100' in url:
            return Response(FIXTURE['discover_watchlist_size_200'], url)
        return real_get(url, **kwargs)
    api.get = second_page_fails
    api.lists['token-a'].remove('%024x' % 2)
    for _ in range(3):
        assert wl.update() is False  # never dropped, so never found again either
        assert 2 in keys(wl) and owner_names(wl, 2) == ['ben']
        clock[0] += HOLD


def test_a_full_reload_keeps_what_an_unreadable_list_had(household):
    api, clock = household({'token-a': [1, 2], 'token-b': [2, 3]})
    plex.watchlist()
    api.unreadable.add('token-b')
    wl = plex.watchlist()  # the run loop builds a new one every 30 minutes
    assert keys(wl) == [1, 2, 3]
    assert owner_names(wl, 2) == ['anna', 'ben'] and owner_names(wl, 3) == ['ben']


def test_a_full_reload_does_not_restart_the_hold(household):
    api, clock = household({'token-a': [1, 2], 'token-b': [2, 3]})
    wl = plex.watchlist()
    api.unreadable.add('token-b')
    api.lists['token-a'].remove('%024x' % 2)
    wl.update()
    clock[0] += HOLD - 1
    wl = plex.watchlist()
    assert keys(wl) == [1, 2, 3]
    clock[0] += 1
    wl.update()
    assert keys(wl) == [1, 3]
