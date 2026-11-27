import json, os, re, secrets, socket, threading, urllib.error, urllib.parse, urllib.request

from . import games

GAME = "scavprototype"
API = "https://api.nexusmods.com/v1"
PORT_FILE = games.config_dir() / "c3ml.port"
LINK = re.compile(r"^nxm://([^/]+)/mods/(\d+)/files/(\d+)/?(?:\?(.*))?$", re.I)
OPENS = (".zip", ".dll")


class Link:
    def __init__(self, url):
        m = LINK.match(url.strip())
        if not m:
            raise ValueError("thats not a Nexus download link")
        self.url = url.strip()
        self.game, self.mod, self.file = m.group(1).lower(), int(m.group(2)), int(m.group(3))
        q = urllib.parse.parse_qs(m.group(4) or "")
        self.key = (q.get("key") or [""])[0]
        self.expires = (q.get("expires") or [""])[0]

    @property
    def feed_url(self):
        # how the Metadata-generator feed writes the same file
        return f"nexus://{self.game}/{self.mod}/{self.file}"


def mod_of(page):
    """the Nexus mod id from a mod page url, None for anything else"""
    m = re.search(r"nexusmods\.com/[^/]+/mods/(\d+)", page or "", re.I)
    return int(m.group(1)) if m else None


def find(argv):
    return next((a for a in argv if a.lower().startswith("nxm://")), None)


def api_key(settings):
    return os.environ.get("NEXUS_API_KEY") or settings.get("nexus_key") or ""


class Refused(Exception):
    pass


def _get(path, apikey, params=None):
    from .catalog import TLS
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={
        "apikey": apikey, "Accept": "application/json", "User-Agent": "C3ML",
        "Application-Name": "C3ML", "Application-Version": "0.1"})
    try:
        with urllib.request.urlopen(req, context=TLS, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise Refused("Nexus didnt take the API key") from e
        if e.code in (403, 410):
            raise Refused("that download link ran out") from e
        if e.code == 404:
            raise Refused("Nexus doesnt have that file anymore") from e
        if e.code == 429:
            raise Refused("Nexus says too many downloads for now") from e
        raise


def file_info(link, apikey):
    return _get(f"/games/{link.game}/mods/{link.mod}/files/{link.file}.json", apikey)


# a free Nexus account cant ask the api for a download link
# but the nxm link the mod manager download button makes carries
# a key and an expiry that let the request through
def download_url(link, apikey):
    hosts = _get(f"/games/{link.game}/mods/{link.mod}/files/{link.file}/download_link.json", apikey,
                 {"key": link.key, "expires": link.expires})
    if not hosts:
        raise Refused("Nexus didnt give a download for that file")
    # the cdn hands back names with spaces in them sometimes
    return urllib.parse.quote(hosts[0]["URI"], safe=":/?&=%~+#@!$,;")


class Download:
    """one Nexus file shaped like catalog.Mod so catalog.install takes it"""

    def __init__(self, link, info, url, known):
        self.source = "nexus"
        self.asset = os.path.basename(info.get("file_name") or f"{link.mod}-{link.file}.zip")
        self.url = url
        self.ref = link.feed_url  # url is a cdn link that runs out, so state.json keeps this instead
        self.warn = None
        same = known and known.url == link.feed_url
        # a file the feed read gets its hash checked. any other file of the same mod still goes
        # under that mod so the two cant both be in
        self.repo = known.repo if known else f"nexus-{link.mod}"
        self.guid = known.guid if known else None
        self.name = known.name if known else (info.get("name") or self.asset)
        self.version = known.version if same else (info.get("version") or info.get("mod_version") or "")
        self.sha256 = known.sha256 if same else None


def match(link, mods):
    """the feed row for this file or failing that for the same Nexus mod"""
    nexus = [m for m in mods if m.source == "nexus"]
    return next((m for m in nexus if m.url == link.feed_url), None) or \
        next((m for m in nexus if m.repo == f"nexus-{link.mod}"), None)


def fetch(link, apikey, mods):
    if link.game != GAME:
        raise Refused("that link is for a different game")
    info = file_info(link, apikey)
    name = info.get("file_name") or ""
    if not name.lower().endswith(OPENS):
        raise Refused(f"{name or 'that file'} isnt a .zip or .dll so C3ML cant open it")
    return Download(link, info, download_url(link, apikey), match(link, mods))


# one C3ML at a time. the open one listens on localhost and writes its port and a token
# to the config folder. a second launch with a link hands it over and quits

def send(url):
    try:
        port, token = json.loads(PORT_FILE.read_text()).values()
        with socket.create_connection(("127.0.0.1", int(port)), timeout=3) as s:
            s.sendall(f"{token}\n{url}\n".encode())
            s.shutdown(socket.SHUT_WR)
            return s.recv(16).startswith(b"ok")
    except (OSError, ValueError, TypeError):
        return False


class Listener:
    def __init__(self, got):
        self.got = got
        self.token = secrets.token_hex(16)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(PORT_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"port": self.sock.getsockname()[1], "token": self.token}, f)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.settimeout(3)
                    data = b""
                    while chunk := conn.recv(4096):
                        data += chunk
                        if len(data) > 8192:
                            break
                    token, url = (data.decode(errors="replace").split("\n") + [""])[:2]
                    if secrets.compare_digest(token, self.token) and find([url]):
                        conn.sendall(b"ok")
                        self.got(url)
                except (OSError, ValueError):
                    pass

    def close(self):
        self.sock.close()
        try:
            if json.loads(PORT_FILE.read_text()).get("token") == self.token:
                PORT_FILE.unlink()
        except (OSError, ValueError):
            pass
