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
        response = session.get(url, headers=headers)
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
        response = session.post(url, headers=headers, data=data)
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

def add(url):
    global parked_until
    response = post('https://debrid-link.fr/api/v2/seedbox/add', {'url': url, 'async': 'true'})
    if getattr(response, 'error', None) == 'floodDetected':
        parked_until = time.time() + 3600
        ui_print('[debridlink] error: debrid-link rate limit reached, no adds for an hour')
    return response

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
            # The cache check: a bare hash is only added when debrid-link already has the torrent.
            # A magnet would be accepted uncached and spend a daily add and an active slot.
            if len(release.hash) != 40:
                continue
            response = add(release.hash)
            value = getattr(response, 'value', None)
            if getattr(response, 'success', False) and getattr(value, 'downloadPercent', 0) >= 100:
                ui_print('[debridlink] adding cached release: ' + release.title)
                return True
            if getattr(response, 'success', False):
                ui_print('[debridlink] release was added but is not ready yet: ' + release.title, ui_settings.debug)
        else:
            response = add(release.download[0])
            if getattr(response, 'success', False):
                ui_print('[debridlink] adding uncached release: ' + release.title)
                return True
    return False

# (required) Check Function
def check(element, force=False):
    # /seedbox/cached is disabled and debrid-link has no other cache check that leaves the
    # account alone, so every release with a hash stays a candidate; download() adds its bare
    # hash, which only succeeds when the torrent is cached.
    for release in element.Releases[:]:
        if len(release.hash) != 40:
            element.Releases.remove(release)
        elif short not in release.cached:
            release.cached += [short]
