#import modules
from base import *
from ui.ui_print import *
import releases

# (required) Name of the Debrid service
name = "PUT.io"
short = "PUT"
# (required) Authentification of the Debrid service, can be oauth aswell. Create a setting for the required variables in the ui.settings_list. For an oauth example check the trakt authentification.
api_key = ""
client_id = "5843"
# Define Variables
session = requests.Session()
# seconds to wait for put.io before giving up on a request
timeout = 30
# no adds until then, after an add that got no usable answer
parked_until = 0
# hashes, or links without one, of adds that got no usable answer
unanswered = set()

def setup(cls, new=False):
    from debrid.services import setup
    setup(cls,new)

# Error Log
def logerror(response):
    if not response.status_code == 200:
        ui_print("[put.io] error: " + str(response.content), debug=ui_settings.debug)
    if 'error' in str(response.content) and not response.status_code == 200:
        try:
            response2 = json.loads(response.content, object_hook=lambda d: SimpleNamespace(**d))
            ui_print("[put.io] error: " + response2.error_message)
        except:
            ui_print("[put.io] error: unknown error")
    if response.status_code == 401:
        ui_print(
            "[put.io] error: (401 unauthorized): put.io api key does not seem to work. check your put.io settings.")

# Get Function
def get(url):
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_11_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/50.0.2661.102 Safari/537.36',
        'Content-Type': 'application/x-www-form-urlencoded', 'Authorization': 'Bearer ' + api_key}
    try:
        response = session.get(url, headers=headers, timeout=timeout)
        logerror(response)
        response = json.loads(response.content, object_hook=lambda d: SimpleNamespace(**d))
    except Exception as e:
        ui_print("[put.io] error: (json exception): " + str(e), debug=ui_settings.debug)
        response = None
    return response

# Post Function
def post(url, data):
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_11_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/50.0.2661.102 Safari/537.36',
        'Content-Type': 'application/x-www-form-urlencoded', 'Authorization': 'Bearer ' + api_key}
    try:
        response = session.post(url, headers=headers, data=data, timeout=timeout)
        logerror(response)
        response = json.loads(response.content, object_hook=lambda d: SimpleNamespace(**d))
    except Exception as e:
        ui_print("[put.io] error: (json exception): " + str(e), debug=ui_settings.debug)
        response = None
    return response

# Oauth Method
def oauth(code=""):
    # I used the swaggerhub oauth redirection url for creating a put.io app, as putio doesnt provide a general redirection url :)
    if code == "":
        response = get('https://api.put.io/v2/oauth2/oob/code?app_id=' + client_id)
        return response.code, response.code
    else:
        response = None
        while response == None:
            response = get('https://api.put.io/v2/oauth2/oob/code/' + code)
            if not hasattr(response, 'oauth_token'):
                response = None
            elif response.oauth_token == None:
                response = None
            time.sleep(1)
        return response.oauth_token

def park(reason):
    # the add may have gone through, and the caller would go on to the next release
    global parked_until
    parked_until = time.time() + 300
    ui_print('[put.io] error: ' + reason + ', no adds for 5 minutes')

def held(link):
    # whether the account has a transfer for the magnet or torrent link, or None when the list cannot be read
    hash = releases.info_hash(link).lower()
    response = get('https://api.put.io/v2/transfers/list?per_page=1000')
    while True:
        if not hasattr(response, 'transfers'):
            return None
        for transfer in response.transfers:
            # a new transfer has no hash yet, only the link it was made from
            source = str(getattr(transfer, 'source', ''))
            found = source == link or (hash and hash in [str(getattr(transfer, 'hash', '')).lower(), releases.info_hash(source).lower()])
            if found and not getattr(transfer, 'status', '') == 'ERROR':
                return True
        if not getattr(response, 'cursor', None) or len(response.transfers) == 0:
            return False
        response = post('https://api.put.io/v2/transfers/list/continue?per_page=1000', {'cursor': response.cursor})

def add(release):
    # put.io makes a second transfer and folder when a magnet is added again, so after an add
    # without an answer the account is searched before it is sent once more
    link = str(release.download[0])
    key = release.hash.lower() or link
    if key in unanswered:
        found = held(link)
        if found is None:
            park('could not check whether an earlier add went through')
            return False
        unanswered.discard(key)
        if found:
            return True
    response = post('https://api.put.io/v2/transfers/add', {'url': link})  # a dict, so a link's & survives
    if hasattr(response, 'transfer'):
        return True
    # a refusal carries an error, anything else may have been added
    if not hasattr(response, 'error_type') and not hasattr(response, 'error_message'):
        unanswered.add(key)
        park('no usable answer to an add')
    return False

# (required) Download Function.
def download(element, stream=True, query='', force=False):
    cached = element.Releases
    if query == '':
        query = element.deviation()
    for release in cached[:]:
        if time.time() < parked_until:
            return False
        # if release matches query
        if regex.match(r'(' + query + ')', release.title,
                        regex.I) or force:
            # put.io takes cached and uncached releases the same way
            if add(release):
                ui_print('[put.io] adding release: ' + release.title)
                return True
    return False
    # (required) Check Function

def check(element, force=False):
    # there is no official check method for putio.
    force