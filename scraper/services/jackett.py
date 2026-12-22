#import modules
from base import *
from ui.ui_print import *
import releases
from concurrent.futures import ThreadPoolExecutor

base_url = "http://127.0.0.1:9117"
api_key = ""
name = "jackett"
resolver_timeout = '1'
filter = "!status:failing,test:passed"
session = requests.Session()

def setup(cls, new=False):
    from settings import settings_list
    from scraper.services import active
    settings = []
    for category, allsettings in settings_list:
        for setting in allsettings:
            if setting.cls == cls:
                settings += [setting]
    if settings == []:
        if not cls.name in active:
            active += [cls.name]
    back = False
    if not new:
        while not back:
            print("0) Back")
            indices = []
            for index, setting in enumerate(settings):
                print(str(index + 1) + ') ' + setting.name)
                indices += [str(index + 1)]
            print()
            if settings == []:
                print("Nothing to edit!")
                print()
                time.sleep(3)
                return
            choice = input("Choose an action: ")
            if choice in indices:
                settings[int(choice) - 1].input()
                if not cls.name in active:
                    active += [cls.name]
                back = True
            elif choice == '0':
                back = True
    else:
        print()
        indices = []
        for setting in settings:
            if setting.name == "Jackett API Key" or setting.name == "Jackett Base URL":
                setting.setup()
                if not cls.name in active:
                    active += [cls.name]

def scrape(query, altquery):
    from scraper.services import active
    global base_url
    scraped_releases = []
    if 'jackett' in active:
        if base_url.endswith('/'):
            base_url = base_url[:-1]
        url = base_url + '/api/v2.0/indexers/' + filter + '/results?apikey=' + api_key + '&Query=' + query
        try:
            response = session.get(url, timeout=60)
        except requests.exceptions.Timeout:
            ui_print('[jackett] error: jackett request timed out. Reduce the number of jackett indexers, make sure your indexers are healthy and enable the jackett setting "CORS".')
            return []
        except :
            ui_print('[jackett] error: jackett couldnt be reached. Make sure your jackett base url is correctly formatted (default: http://localhost:9117).')
            return []
        if not response.status_code == 200:
            if response.status_code in [401,403]:
                ui_print('[jackett] error '+str(response.status_code)+': it seems your api key is not working.')
            else:
                ui_print('[jackett] error '+str(response.status_code)+': it seems jackett is reachable, but jackett returned an internal error.')
            return []
        try:
            response = json.loads(response.content, object_hook=lambda d: SimpleNamespace(**d))
        except:
            ui_print('[jackett] error: jackett didnt return any data.')
            return []
        to_resolve = []
        for result in response.Results:
            result.Title = result.Title.replace(' ', '.')
            result.Title = result.Title.replace(':', '').replace("'", '')
            result.Title = regex.sub(r'\.+', ".", result.Title)
            if not regex.match(r'(' + altquery.replace('.', r'\.').replace(r"\.*", ".*") + ')', result.Title,regex.I):
                continue
            magnet = getattr(result, 'MagnetUri', None)
            if isinstance(magnet, str) and magnet.lower().startswith('magnet:') and releases.info_hash(magnet):
                scraped_releases += [make_release(result, magnet)]
                continue
            link = getattr(result, 'Link', None)
            if isinstance(link, str) and link.lower().startswith(('http://', 'https://')):
                to_resolve += [result]
        # resolve the rest through jackett's download proxy, a few at a time
        with ThreadPoolExecutor(max_workers=10) as pool:
            for found in pool.map(resolve, to_resolve[:200]):
                scraped_releases += found
    return scraped_releases

def make_release(result, download):
    source = '[jackett: ' + str(result.Tracker) + ']' if getattr(result, 'Tracker', None) is not None else '[jackett: unnamed]'
    size = float(result.Size) / 1000000000 if getattr(result, 'Size', None) is not None else 1
    seeders = getattr(result, 'Seeders', 0) or 0
    return releases.release(source, 'torrent', result.Title, [], size, [download], seeders=seeders)

def resolve(result):
    try:
        link = session.get(result.Link, allow_redirects=False, timeout=float(resolver_timeout))
        location = link.headers.get('Location', '')
        if location and not location.lower().startswith('magnet:'):
            # a relative redirect is relative to the link that sent it
            location = requests.compat.urljoin(result.Link, location)
        # the proxy can hand off to the indexer's own download link first
        if location.lower().startswith(('http://', 'https://')):
            link = session.get(location, allow_redirects=False, timeout=float(resolver_timeout))
            location = link.headers.get('Location', '')
        if location.lower().startswith('magnet:') and releases.info_hash(location):
            return [make_release(result, location)]
        if link.status_code == 200 and 'application/x-bittorrent' in link.headers.get('Content-Type', '').lower():
            return [make_release(result, releases.torrent2magnet(link.content))]
    except:
        pass
    ui_print("[jackett] error: resolver couldnt get magnet/torrent for release: " + result.Title,ui_settings.debug)
    return []

# Multiprocessing watchlist method
def multi_init(cls, obj, result, index):
    result[index] = cls(obj)
