#import modules
from base import *
from ui.ui_print import *
import releases
# (required) Name of the Debrid service
name = "Debrid Link"
short = "DL"
# (required) Authentification of the Debrid service, can be oauth aswell. Create a setting for the required variables in the ui.settings_list. For an oauth example check the trakt authentification.
api_key = ""
client_id = "0KLCzpbPTCsWZtQ9Ad0aZA"
# Define Variables
session = requests.Session()
# seconds to wait for debrid-link before giving up on a request
timeout = 30

def setup(cls, new=False):
    from debrid.services import setup
    setup(cls,new)

# Error Log
def logerror(response):
    if not response.status_code == 200:
        ui_print("[debridlink] error "+str(response.status_code)+": " + str(response.content), debug=ui_settings.debug)
    if 'error' in str(response.content): 
        try:
            response2 = json.loads(response.content, object_hook=lambda d: SimpleNamespace(**d))
            # notAddTorrent is the cache miss of a bare-hash add, expected for most releases
            if not response2.error in ['authorization_pending', 'notAddTorrent']:
                ui_print("[debridlink] error "+str(response.status_code)+": " + response2.error)
        except:
            if not response.status_code == 200:
                ui_print("[debridlink] error "+str(response.status_code)+": unknown error")
    if response.status_code == 401:
        ui_print("[debridlink] error 401: debridlink api key does not seem to work. check your debridlink settings.")

# Get Function
def get(url):
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_11_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/50.0.2661.102 Safari/537.36',
        'Content-Type': 'application/x-www-form-urlencoded',
        'Authorization': 'Bearer ' + api_key}
    try:
        response = session.get(url, headers=headers, timeout=timeout)
        logerror(response)
        response = json.loads(response.content, object_hook=lambda d: SimpleNamespace(**d))
    except Exception as e:
        ui_print("debridlink error: (json exception): " + str(e), debug=ui_settings.debug)
        response = None
    return response

# Post Function
def post(url, data):
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_11_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/50.0.2661.102 Safari/537.36',
        'Content-Type': 'application/x-www-form-urlencoded',
        'Authorization': 'Bearer ' + api_key}
    try:
        response = session.post(url, headers=headers, data=data, timeout=timeout)
        logerror(response)
        response = json.loads(response.content, object_hook=lambda d: SimpleNamespace(**d))
    except Exception as e:
        ui_print("debridlink error: (json exception): " + str(e), debug=ui_settings.debug)
        response = None
    return response

# Oauth Method
def oauth(code=""):
    if code == "":
        response = post('https://debrid-link.fr/api/oauth/device/code','client_id=' + client_id)
        return response.device_code, response.user_code
    else:
        response = None
        while response == None:
            response = post('https://debrid-link.fr/api/oauth/token','client_id=' + client_id + '&code=' + code + '&grant_type=http%3A%2F%2Foauth.net%2Fgrant_type%2Fdevice%2F1.0')
            if hasattr(response, 'error'):
                response = None
            time.sleep(1)
        return response.access_token

# Debrid-Link answers floodDetected for an hour, and it then refuses cached adds too
parked_until = 0
# probe answers by hash: (cached, time), so repeated checks of an item do not add again
probed = {}
probe_limit = 100

def park(seconds, reason):
    global parked_until
    parked_until = time.time() + seconds
    ui_print('[debridlink] error: ' + reason + ', no adds for ' + str(seconds // 60) + ' minutes')

def add(url):
    response = post('https://debrid-link.fr/api/v2/seedbox/add', {'url': url, 'async': 'true'})
    if getattr(response, 'error', None) == 'floodDetected':
        park(3600, 'debrid-link rate limit reached')
    return response

def held():
    # every torrent id in the account and the newest created time among them, or None when
    # the list cannot be read
    known = {'ids': set(), 'since': 0}
    page = 0
    while True:
        response = get('https://debrid-link.fr/api/v2/seedbox/list?perPage=100&page=' + str(page))
        if not getattr(response, 'success', False):
            return None
        for torrent in response.value:
            known['ids'].add(torrent.id)
            created = getattr(torrent, 'created', None)
            if isinstance(created, int):
                known['since'] = max(known['since'], created)
        page = getattr(response.pagination, 'next', -1)
        if page in [-1, None]:
            return known

def recent(known):
    # Adds what other clients put in the account since it was read. Not covered: another
    # client deleting a torrent while a page is read shifts the next one onto a page already
    # read, so that one can be missed; the list has no total or cursor to notice it by. The list is newest first
    # and every add, a duplicate one too, gives its torrent a fresh created time, so whatever
    # was added since is listed above the first torrent created before the last read. Reads
    # from the top until it reaches one. False when the list cannot be read.
    newest = known['since']
    page = 0
    while True:
        response = get('https://debrid-link.fr/api/v2/seedbox/list?perPage=20&page=' + str(page))
        if not getattr(response, 'success', False):
            return False
        older = False
        for torrent in response.value:
            created = getattr(torrent, 'created', None)
            if not isinstance(created, int):
                # nothing to tell new from old by: read everything
                everything = held()
                if everything is None:
                    return False
                known['ids'].update(everything['ids'])
                known['since'] = max(known['since'], everything['since'])
                return True
            known['ids'].add(torrent.id)
            newest = max(newest, created)
            older = older or created < known['since']
        page = getattr(response.pagination, 'next', -1)
        if older or page in [-1, None]:
            known['since'] = newest
            return True

def remove(torrent_id):
    # the delete answers success for any id, so only a fresh listing shows it is gone
    headers = {'Authorization': 'Bearer ' + api_key}
    try:
        session.delete('https://debrid-link.fr/api/v2/seedbox/' + torrent_id + '/remove', headers=headers, timeout=timeout)
    except Exception as e:
        ui_print("debridlink error: could not remove probe " + torrent_id + ": " + str(e), debug=ui_settings.debug)
    response = get('https://debrid-link.fr/api/v2/seedbox/list?ids=' + torrent_id)
    return getattr(response, 'success', False) and len(response.value) == 0

def probe(hash, ids):
    # /seedbox/cached is disabled. A bare hash is only added when debrid-link has the torrent
    # cached (a miss is notAddTorrent and costs nothing), so the add is the cache check.
    # Returns True or False, or None when the answer is unknown. Removes what it added.
    response = add(hash)
    if getattr(response, 'error', None) == 'notAddTorrent':
        return False
    value = getattr(response, 'value', None)
    if not getattr(response, 'success', False) or value is None:
        return None
    if not value.id in ids and not remove(value.id):
        park(1800, 'could not remove the cache probe ' + value.id + ' from the account')
        return None
    return getattr(value, 'downloadPercent', 0) >= 100

def known(hash):
    # a hit is remembered for 6 hours, a miss for 30 minutes
    if hash in probed:
        result, at = probed[hash]
        if time.time() - at < (21600 if result else 1800):
            return result
    return None

# (required) Download Function.
def download(element, stream=True, query='', force=False):
    if query == '':
        query = element.deviation()
    for release in element.Releases[:]:
        if not (regex.match(r'(' + query + ')', release.title, regex.I) or force):
            continue
        if time.time() < parked_until:
            return False
        if stream:
            # a magnet would be accepted uncached and spend a daily add and an active slot
            if len(release.hash) != 40 or known(release.hash.lower()) is False:
                continue
            response = add(release.hash)
        else:
            response = add(release.download[0])
        if getattr(response, 'success', False):
            ui_print('[debridlink] adding ' + ('cached' if stream else 'uncached') + ' release: ' + release.title)
            return True
        if stream and getattr(response, 'error', None) == 'notAddTorrent':
            probed[release.hash.lower()] = (False, time.time())
        # only a refused torrent moves on. Anything else may have been added anyway, and the
        # caller would go on to the next release, so stop adding for a while.
        if not getattr(response, 'error', None) in ['notAddTorrent', 'badTorrentFile']:
            if time.time() >= parked_until:
                park(300, 'unexpected answer to an add')
            return False
    return False

# (required) Check Function
def check(element, force=False):
    hashes = []
    for release in element.Releases[:]:
        release.cached = [service for service in release.cached if service != short]
        if len(release.hash) != 40:
            element.Releases.remove(release)
        elif not release.hash.lower() in hashes:
            hashes += [release.hash.lower()]
    cached = set(hash for hash in hashes if known(hash))
    unknown = [hash for hash in hashes if known(hash) is None]
    if len(unknown) > 0 and time.time() >= parked_until:
        library = held()
        if library is not None:
            for hash in unknown[:probe_limit]:
                if time.time() < parked_until:
                    break
                # a probe removes what it added, so a torrent another client added since the
                # library was read must be known first. Only an add by another client in the
                # moment between this read and the probe can still be taken for the probe's.
                if not recent(library):
                    break
                result = probe(hash, library['ids'])
                if result is None:
                    break
                probed[hash] = (result, time.time())
                if result:
                    cached.add(hash)
    for release in element.Releases:
        if release.hash.lower() in cached:
            release.cached += [short]
