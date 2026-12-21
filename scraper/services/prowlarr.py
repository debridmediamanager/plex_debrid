#import modules
from base import *
from ui.ui_print import *
import releases

base_url = "http://127.0.0.1:9696"
api_key = ""
name = "prowlarr"
session = requests.Session()

def setup(cls, new=False):
    from scraper.services import setup
    setup(cls,new)

def make_release(result, download):
    source = '[prowlarr: ' + str(result.indexer) + ']' if getattr(result, 'indexer', None) is not None else '[prowlarr: unnamed]'
    size = float(result.size) / 1000000000 if getattr(result, 'size', None) is not None else 1
    seeders = getattr(result, 'seeders', 0) or 0
    return releases.release(source, 'torrent', result.title, [], size, [download], seeders=seeders)

def scrape(query, altquery):
    from scraper.services import active
    scraped_releases = []
    if 'prowlarr' in active:
        url = base_url + '/api/v1/search?query=' + query + '&type=search&limit=1000&offset=0'
        headers = {'X-Api-Key': api_key}
        try:
            response = session.get(url, headers=headers, timeout=60)
        except requests.exceptions.Timeout:
            ui_print('[prowlarr] error: prowlarr request timed out. Reduce the number of prowlarr indexers or make sure they are healthy.')
            return []
        except :
            ui_print('[prowlarr] error: prowlarr couldnt be reached. Make sure your prowlarr base url is correctly formatted (default: http://localhost:9696).')
            return []
        if response.status_code == 200:
            try:
                response = json.loads(response.content, object_hook=lambda d: SimpleNamespace(**d))
            except:
                ui_print('[prowlarr] error: prowlarr didnt return any data.')
                return []
            to_resolve = []
            for result in response:
                result.title = result.title.replace(' ', '.')
                result.title = result.title.replace(':', '').replace("'", '')
                result.title = regex.sub(r'\.+', ".", result.title)
                if not (regex.match(r'(' + altquery.replace('.', r'\.').replace(r"\.*", ".*") + ')', result.title,regex.I) and getattr(result, 'protocol', None) == 'torrent'):
                    continue
                magnet_url = getattr(result, 'magnetUrl', None)
                download_url = getattr(result, 'downloadUrl', None)
                if isinstance(magnet_url, str) and magnet_url.lower().startswith('magnet:'):
                    scraped_releases += [make_release(result, magnet_url)]
                # prowlarr puts its own http download proxy in magnetUrl, which redirects to the magnet
                elif isinstance(magnet_url, str) and magnet_url.lower().startswith(('http://', 'https://')):
                    to_resolve += [(result, magnet_url)]
                elif isinstance(download_url, str) and download_url.lower().startswith(('http://', 'https://')):
                    to_resolve += [(result, download_url)]
            # Multiprocess resolving of the remaining releases
            results = [None] * len(to_resolve)
            threads = []
            for index, item in enumerate(to_resolve):
                t = Thread(target=multi_init, args=(resolve, item, results, index))
                threads.append(t)
                t.start()
            for t in threads:
                t.join()
            for result in results:
                if result:
                    scraped_releases += result
    return scraped_releases

def resolve(item):
    result, url = item
    try:
        link = session.get(url, allow_redirects=False, timeout=15)
        location = link.headers.get('Location', '')
        # a proxy can hand off to the indexer's own download link first
        if location.lower().startswith(('http://', 'https://')):
            link = session.get(location, allow_redirects=False, timeout=15)
            location = link.headers.get('Location', '')
        if location.lower().startswith('magnet:'):
            return [make_release(result, location)]
        if 'application/x-bittorrent' in link.headers.get('Content-Type', '').lower():
            return [make_release(result, releases.torrent2magnet(link.content))]
        ui_print('[prowlarr] error: resolver couldnt get magnet/torrent for release: ' + result.title + ' (http ' + str(link.status_code) + ')', ui_settings.debug)
    except:
        ui_print("[prowlarr] error: resolver couldnt get magnet/torrent for release: " + result.title,ui_settings.debug)
    return []

# Multiprocessing watchlist method
def multi_init(cls, obj, result, index):
    result[index] = cls(obj)
