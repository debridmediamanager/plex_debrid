#import modules
from base import *
from ui.ui_print import *

# (required) Name of the Debrid service
name = "All Debrid"
short = "AD"
# (required) Authentification of the Debrid service, can be oauth aswell. Create a setting for the required variables in the ui.settings_list. For an oauth example check the trakt authentification.
api_key = ""
# Define Variables
session = requests.Session()
api_url = 'https://api.alldebrid.com/v4.1/'

def setup(cls, new=False):
    from debrid.services import setup
    setup(cls,new)

# All API calls use form POSTs. Do not log response bodies or request URLs:
# authentication responses and unlocked links can contain secrets.
def post(url, data):
    headers = {
        'User-Agent': 'plex_debrid',
        'Content-Type': 'application/x-www-form-urlencoded',
        'Authorization': 'Bearer ' + api_key}
    try:
        response = session.post(url, headers=headers, data=data, timeout=30)
        time.sleep(1 / 12)
        if response.status_code != 200:
            ui_print("[alldebrid] error: HTTP " + str(response.status_code))
            return None
        response = json.loads(response.content, object_hook=lambda d: SimpleNamespace(**d))
    except (requests.RequestException, ValueError):
        ui_print("[alldebrid] error: request failed or invalid JSON")
        return None
    if getattr(response, 'status', None) != 'success':
        error = getattr(response, 'error', None)
        ui_print("[alldebrid] error: " + str(getattr(error, 'code', 'invalid response')))
        return None
    return response

def _magnets(response):
    magnets = getattr(getattr(response, 'data', None), 'magnets', None)
    if isinstance(magnets, SimpleNamespace):
        return [magnets]
    if isinstance(magnets, list):
        return magnets
    return None

def _upload(magnet):
    magnets = _magnets(post(api_url + 'magnet/upload', {'magnets[]': magnet}))
    if not magnets or getattr(magnets[0], 'error', None):
        return None
    if not getattr(magnets[0], 'id', None):
        return None
    return magnets[0]

def _held():
    # Failure is not an empty account: do not mutate without an ownership snapshot.
    magnets = _magnets(post(api_url + 'magnet/status', {}))
    if magnets is None or any(getattr(magnet, 'error', None) or not getattr(magnet, 'id', None) for magnet in magnets):
        return None
    return magnets

def _delete_probe(torrent_id, held):
    # Re-upload may return an existing id, even if its hash was absent from
    # the snapshot. Never delete an id that was already in the account.
    if torrent_id not in {str(item.id) for item in held}:
        post(api_url + 'magnet/delete', {'id': torrent_id})

def _probe(release, held):
    hash = release.hash.lower()
    if len(hash) != 40:
        return None
    for magnet in held:
        if str(getattr(magnet, 'hash', '')).lower() == hash:
            return magnet if getattr(magnet, 'statusCode', None) == 4 else None
    magnet = _upload(release.download[0])
    if magnet is None:
        return None
    torrent_id = str(magnet.id)
    if getattr(magnet, 'ready', None) is False:
        _delete_probe(torrent_id, held)
        return None
    statuses = _magnets(post(api_url + 'magnet/status', {'id': torrent_id}))
    if not statuses:
        return None
    status = statuses[0]
    if getattr(status, 'error', None) or str(getattr(status, 'id', '')) != torrent_id:
        return None
    if getattr(status, 'statusCode', None) != 4:
        _delete_probe(torrent_id, held)
        return None
    held.append(status)
    return status

def _links(nodes):
    links = []
    for node in nodes:
        if getattr(node, 'l', None):
            links.append(node.l)
        links.extend(_links(getattr(node, 'e', [])))
    return links

def _uncache(release):
    release.cached = [service for service in release.cached if service != short]

# (required) Download Function.
def download(element, stream=True, query='', force=False):
    if query == '':
        query = element.deviation()
    held = None
    for release in element.Releases[:]:
        if not (regex.match(r'(' + query + ')', release.title, regex.I) or force):
            continue
        if not stream:
            if _upload(release.download[0]) is not None:
                ui_print('[alldebrid] adding uncached release: ' + release.title)
                return True
            continue
        _uncache(release)
        if held is None:
            held = _held()
            if held is None:
                return False
        magnet = _probe(release, held)
        if magnet is None:
            continue
        magnets = _magnets(post(api_url + 'magnet/files', {'id[]': [str(magnet.id)]}))
        if not magnets:
            continue
        torrent_links = []
        for item in magnets:
            if str(getattr(item, 'id', '')) == str(magnet.id) and not getattr(item, 'error', None):
                torrent_links.extend(_links(getattr(item, 'files', [])))
        if not torrent_links:
            continue
        success = True
        for link in torrent_links:
            response = post(api_url + 'link/unlock', {'link': link})
            if not getattr(getattr(response, 'data', None), 'link', None):
                success = False
                break
        if success and post(api_url + 'user/links/save', {'links[]': torrent_links}) is not None:
            ui_print('[alldebrid] adding cached release: ' + release.title)
            return True
    return False

# (required) Check Function.
def check(element, force=False):
    for release in element.Releases[:]:
        _uncache(release)
        if len(release.hash) != 40:
            element.Releases.remove(release)
    if not element.Releases:
        return
    held = _held()
    if held is None:
        return
    for release in element.Releases:
        if _probe(release, held) is not None:
            release.cached += [short]