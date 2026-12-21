"""Plex movie and show details with more than one account, driven by responses captured
from metadata.provider.plex.tv on 2026-12-22 (tests/fixtures/plex_metadata.json).

A dead or revoked token answers 401 {"Error": {"message": "Invalid token"}} there, so the
details must come from the next account instead of failing or retrying forever. The
watch state (includeUserState) belongs to the account whose token asked, so another
account's state must never stand in for the preferred one's.
"""
import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import ui  # first: importing content directly is circular
from content import classes
from content.services import plex


FIXTURE = json.loads((Path(__file__).parent / 'fixtures/plex_metadata.json').read_text())['responses']
SHOW = FIXTURE['show']['body']['MediaContainer']['Metadata'][0]
SEASONS = {s['ratingKey']: s for s in FIXTURE['show_children']['body']['MediaContainer']['Metadata']}
EPISODES = {
    s['ratingKey']: FIXTURE[name]
    for name in ('season_children', 'season2_children')
    for s in [SEASONS[FIXTURE[name]['body']['MediaContainer']['Metadata'][0]['parentRatingKey']]]
}
GOOD, DEAD = 'good-token', 'dead-token'
USER_STATE = ('viewCount', 'viewedLeafCount', 'lastViewedAt', 'viewOffset', 'viewState', 'userRating')


class Response:
    def __init__(self, captured, url):
        self.status_code = captured['status']
        self.content = json.dumps(captured['body']).encode()
        self.url = url


class MetadataProvider:
    """metadata.provider.plex.tv, where only the tokens in `valid` work."""

    def __init__(self, valid=(GOOD,)):
        self.valid = set(valid)
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append(url)
        if len(self.calls) > 500:
            # the old season loop asked a dead token again and again without sleeping
            raise RuntimeError('more than 500 metadata requests')
        parts = urlsplit(url)
        assert parts.netloc == 'metadata.provider.plex.tv', url
        token = parse_qs(parts.query).get('X-Plex-Token', [''])[0]
        if token not in self.valid:
            return Response(FIXTURE['show_bad_token' if token else 'show_no_token'], url)
        path = parts.path.split('/')
        key = path[3]
        if len(path) == 4 and key == SHOW['ratingKey']:
            return Response(FIXTURE['show'], url)
        if path[-1] == 'children' and key == SHOW['ratingKey']:
            return Response(FIXTURE['show_children'], url)
        if path[-1] == 'children' and key in EPISODES:
            return Response(EPISODES[key], url)
        raise AssertionError(url)


@pytest.fixture
def provider(monkeypatch):
    def make(users, valid=(GOOD,), ignore_user=None):
        api = MetadataProvider(valid)
        monkeypatch.setattr(plex, 'session', api)
        monkeypatch.setattr(plex, 'users', users)
        monkeypatch.setattr(plex, 'ui_print', lambda *a, **k: None)
        monkeypatch.setattr(classes.ignore, 'active', [plex.library.ignore.name] if ignore_user else [])
        monkeypatch.setattr(plex.library.ignore, 'user', ignore_user or '')
        sleeps = []

        def sleep(seconds):
            # the old loops retried a dead token forever; fail instead of hanging
            sleeps.append(seconds)
            if len(sleeps) > 20:
                raise RuntimeError('still retrying after 20 sleeps')
        monkeypatch.setattr(plex.time, 'sleep', sleep)
        return api
    return make


def tokens_used(api):
    return [parse_qs(urlsplit(u).query)['X-Plex-Token'][0] for u in api.calls]


def test_fixture_records_a_dead_token():
    assert FIXTURE['show_bad_token']['status'] == 401
    assert FIXTURE['show_bad_token']['body']['Error']['message'] == 'Invalid token'
    assert FIXTURE['show']['status'] == 200
    # the account has watched these, so the watch state in the capture is real
    assert all(e['viewCount'] > 0 for e in FIXTURE['season_children']['body']['MediaContainer']['Metadata'])


def test_movie_details_fall_back_to_the_next_account(provider):
    # a movie entry here is any metadata item; the show capture stands in for one
    api = provider([['first', DEAD], ['second', GOOD]])
    item = plex.movie(SHOW['ratingKey'])
    assert item.title == SHOW['title']
    assert tokens_used(api) == [DEAD, GOOD]


def test_show_details_fall_back_to_the_next_account(provider):
    api = provider([['first', DEAD], ['second', GOOD]])
    item = plex.show(SHOW['ratingKey'])
    assert item.title == SHOW['title']
    assert [s.index for s in item.Seasons] == [1, 2, 3]
    assert [len(s.Episodes) for s in item.Seasons] == [9, 10, 0]
    assert item.leafCount == 19


def test_a_working_first_token_is_the_only_one_asked(provider):
    api = provider([['first', GOOD], ['second', DEAD]], valid=(GOOD,))
    plex.show(SHOW['ratingKey'])
    assert set(tokens_used(api)) == {GOOD}


def test_the_owner_of_a_watchlist_entry_is_asked_first(provider):
    api = provider([['first', DEAD], ['owner', GOOD]])
    entry = plex.show.__new__(plex.show)
    entry.ratingKey = SHOW['ratingKey']
    entry.user = [['owner', GOOD]]
    plex.show(entry)
    assert set(tokens_used(api)) == {GOOD}


def test_another_accounts_watch_state_is_not_used(provider):
    # the ignore service reads the ignore user's watch state; if that token is dead the
    # details still load, but without someone else's viewCount marking them watched
    provider([['ignore me', DEAD], ['other', GOOD]], ignore_user='ignore me')
    item = plex.show(SHOW['ratingKey'])
    assert item.title == SHOW['title']
    for media in [item] + item.Seasons + [e for s in item.Seasons for e in s.Episodes]:
        assert not any(hasattr(media, key) for key in USER_STATE if key != 'viewedLeafCount'), media.title
    # counted from the episodes, none of which carries a watch state now
    assert item.viewedLeafCount == 0 and [s.viewedLeafCount for s in item.Seasons] == [0, 0, 0]
    assert not plex.library.ignore.check(item)


def test_the_preferred_accounts_watch_state_is_kept(provider):
    provider([['ignore me', GOOD], ['other', DEAD]], ignore_user='ignore me')
    item = plex.show(SHOW['ratingKey'])
    assert item.Seasons[0].Episodes[0].viewCount == 1
    assert item.Seasons[0].viewedLeafCount == 9


def test_every_token_dead_raises_instead_of_hanging(provider):
    provider([['first', DEAD], ['second', DEAD]])
    with pytest.raises(Exception):
        plex.show(SHOW['ratingKey'])
    with pytest.raises(Exception):
        plex.movie(SHOW['ratingKey'])
