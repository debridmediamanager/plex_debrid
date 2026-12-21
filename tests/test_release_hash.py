import base64
import json
from pathlib import Path

import pytest
import ui  # first: importing releases directly is circular
import releases


PROWLARR = json.loads((Path(__file__).parent / 'fixtures/prowlarr_sintel.json').read_text())
SINTEL = '08ada5a7a6183aae1e09d831df6748d566095a10'


def release(link):
    return releases.release('[test]', 'torrent', 'Sintel.2010', [], 1, [link])


def test_magnets_from_prowlarr_keep_their_hash():
    magnets = [a['location'] for a in PROWLARR['resolved'].values() if a['location']]
    assert len(magnets) > 50
    for magnet in magnets:
        assert len(release(magnet).hash) == 40


@pytest.mark.parametrize('link', [
    'magnet:?xt=urn:btih:' + SINTEL,  # hash is the last parameter
    'magnet:?xt=urn:btih:' + SINTEL.upper() + '&dn=Sintel',
    'magnet:?dn=Sintel&xt=urn:btih:' + SINTEL,
    'magnet:?xt=urn:btih:' + base64.b32encode(bytes.fromhex(SINTEL)).decode() + '&dn=Sintel',  # base32 form
    'magnet:?dn=btih:' + '1' * 40 + '&xt=urn:btih:' + SINTEL,  # only xt names the torrent
    'magnet:?xt=urn%3Abtih%3A' + SINTEL + '&dn=Sintel',  # percent-encoded
    'magnet:?dn=a%26xt%3Durn%3Abtih%3A' + '1' * 40 + '&xt=urn:btih:' + SINTEL,  # an encoded xt inside dn
])
def test_hash_is_read_from_every_magnet_form(link):
    assert release(link).hash.lower() == SINTEL


@pytest.mark.parametrize('link', ['magnet:?xt=urn:btih:nothex&dn=x', 'https://example.com/a.torrent', ''])
def test_links_without_a_valid_hash_have_none(link):
    assert release(link).hash == ''
