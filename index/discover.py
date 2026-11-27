import argparse, io, json, pathlib, re, subprocess, sys, tempfile, time, urllib.request, zipfile

# find Casualties Unknown mods on github that arent in the index yet. goes through gh so it uses
# your login. never runs anything it downloads. release dlls only get read as bytes.
#
# the best signal is CasualtiesUnknown_Data in a csproj. every mod builds against the games own dlls
# and no other game has that folder name. game class names like PlayerCamera also show up in DREDGE
# and Megabonk so theyre never a search term. theyre only extra proof inside a release dll.
#
# nothing here goes straight into the index. candidates.json is a review list.

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # -I leaves the repo off the path
from c3ml import catalog, meta  # noqa: E402
OUT = HERE / "candidates.json"
REVIEWED = HERE / "reviewed.json"  # owner/repo to yes or no or a pin dict. filled in by hand

CODE_QUERIES = [
    "CasualtiesUnknown_Data extension:csproj",
    "CasualtiesUnknown_Data extension:props",
    "CasualtiesUnknown_Data extension:targets",
    "CasualtiesUnknown_Data",
    "net.cucorelib",
    '"Casualties Unknown Demo"',
]
REPO_QUERIES = [
    "casualties unknown mod",
    "casualtiesunknown",
    '"Casualties: Unknown" BepInEx',
    "CUCoreLib",
    "scavprototype",
    "topic:casualties-unknown",
    "topic:casualties-unknown-mod",
]

# patched by the most mods in the 2026-11 scan. two of these plus Assembly-CSharp means its C:U
GAME_TYPES = [
    "PlayerCamera", "ConsoleScript", "PreRunScript", "WorldGeneration", "GlobalDark",
    "FluidManager", "MoodleManager", "GunScript", "WoundView", "TutorialHandler",
    "TraderScript", "MinigameBase", "PauseHandler", "SoundCannon", "SpikeStabberScript",
]

MAX_ASSET = 30 * 1024 * 1024  # bigger than this is a modpack or a whole port and not worth pulling
# some authors drag the zip into the release notes instead of attaching it, so the release has no assets
NOTE_FILE = re.compile(r"https://github\.com/user-attachments/files/\d+/([^\s)\]]+\.(?:zip|dll))", re.I)


def note_files(rel):
    """name to url for each zip or dll linked in the release notes"""
    return {m.group(1): m.group(0) for m in NOTE_FILE.finditer((rel or {}).get("body") or "")}


def gh(*args, ok404=False):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if r.returncode != 0:
        if ok404 and "404" in (r.stdout + r.stderr):
            return None
        raise RuntimeError(f"gh {' '.join(args)}\n{r.stderr.strip()}")
    return json.loads(r.stdout) if r.stdout.strip() else None


def search(kind, q, gap):
    """every repo name a search hits. code search is 10 a minute so gap keeps it under that"""
    repos, page = set(), 1
    while True:
        res = gh("api", "-X", "GET", f"search/{kind}", "-f", f"q={q}", "-f", "per_page=100", "-f", f"page={page}")
        time.sleep(gap)
        items = res.get("items", [])
        for it in items:
            repos.add((it.get("repository") or it)["full_name"])
        if page == 1 and res.get("total_count", 0) > 1000:
            print(f"  {q} has {res['total_count']} hits and the api stops at 1000. split it up", file=sys.stderr)
        if len(items) < 100 or page == 10:
            return repos
        page += 1


def dll_facts(blob):
    """what a dll says about itself from its metadata. None for native dlls and junk"""
    try:
        d = meta.Dll(blob)
    except meta.BadImage:
        return None
    used = set(d.refs_into("Assembly-CSharp")[0])
    return {
        "assembly_csharp": "Assembly-CSharp" in d.refs,
        "game_types": [t for t in GAME_TYPES if t in used],
        "plugins": [{k: p[k] for k in ("guid", "name", "version")} for p in d.plugins()],
        "depends": [{k: x[k] for k in ("guid", "hard", "min_version")} for x in d.dependencies()],
        "incompatible": [x["guid"] for x in d.incompatibilities()],
        "processes": d.processes(),
    }


def dlls_in(path):
    """(member name, bytes) for each dll in a downloaded asset. zips are read in memory, never extracted"""
    data = path.read_bytes()
    if path.suffix.lower() == ".dll":
        return [(path.name, data)]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return [(i.filename, z.read(i)) for i in z.infolist()
                    if i.filename.lower().endswith(".dll") and i.file_size < MAX_ASSET]
    except zipfile.BadZipFile:
        return []


def fetch_note_file(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "C3ML"})
    try:
        with urllib.request.urlopen(req, context=catalog.TLS, timeout=30) as r:
            if int(r.headers.get("Content-Length") or 0) > MAX_ASSET:
                return
            dest.write_bytes(r.read(MAX_ASSET + 1))
    except OSError:
        pass


def check_release(repo, rel, tmp):
    """download the dll and zip assets of a release, or the ones linked in its notes, and read them"""
    found = []
    d = tmp / repo.replace("/", "_")
    d.mkdir(exist_ok=True)
    links = note_files(rel) if not rel.get("assets") else {}
    todo = [(a["name"], a["size"]) for a in rel.get("assets", [])] + [(n, 0) for n in links]
    for name, size in todo:
        if not name.lower().endswith((".dll", ".zip")) or size > MAX_ASSET:
            continue
        p = d / name
        if name in links:
            fetch_note_file(links[name], p)
        else:
            subprocess.run(["gh", "release", "download", rel["tag_name"], "-R", repo, "-p", name,
                            "-D", str(d), "--clobber"], capture_output=True)
        if not p.is_file() or p.stat().st_size > MAX_ASSET:
            continue
        for member, blob in dlls_in(p):
            f = dll_facts(blob)
            if f and (f["assembly_csharp"] or f["plugins"]):
                found.append({"asset": name, "dll": member, **f})
    return found


def verdict(c):
    dlls = c.get("dlls", [])
    # every query is C:U only so a plugin built on Assembly-CSharp is enough. small mods patch one class or none from the list
    if any(d["assembly_csharp"] and (d["plugins"] or len(d["game_types"]) >= 2) for d in dlls):
        return "mod"
    if c["assets"] and not any(n.lower().endswith((".dll", ".zip")) for n in c["assets"]):
        return "not a mod"  # exe/json/7z releases are tools and translations and modpacks
    if any(q.startswith("CasualtiesUnknown_Data") or q == "net.cucorelib" for q in c["signals"]):
        return "source only" if not c["assets"] else "check by hand"
    return "check by hand"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="dont download release dlls")
    args = ap.parse_args()

    signals = {}
    for kind, queries, gap in (("code", CODE_QUERIES, 6.5), ("repositories", REPO_QUERIES, 2.1)):
        for q in queries:
            hits = search(kind, q, gap)
            print(f"{len(hits):4}  {kind} {q}", file=sys.stderr)
            for r in hits:
                signals.setdefault(r, []).append(q)

    old = json.loads(OUT.read_text()) if OUT.exists() else {}
    reviewed = json.loads(REVIEWED.read_text()) if REVIEWED.exists() else {}
    today = time.strftime("%Y-%m-%d")
    out = {}

    with tempfile.TemporaryDirectory(prefix="c3ml-discover-") as t:
        tmp = pathlib.Path(t)
        for n, repo in enumerate(sorted(signals), 1):
            print(f"\r{n}/{len(signals)} {repo:60.60}", end="", file=sys.stderr)
            info = gh("api", f"repos/{repo}", ok404=True)
            if not info:
                continue  # deleted or private since the search
            rel = gh("api", f"repos/{repo}/releases/latest", ok404=True)
            c = {
                "description": info.get("description") or "",
                "pushed": info["pushed_at"][:10],
                "stars": info["stargazers_count"],
                "fork": info["fork"],
                "archived": info["archived"],
                "template": (info.get("template_repository") or {}).get("full_name"),
                "signals": signals[repo],
                "release": rel["tag_name"] if rel else None,
                "assets": [a["name"] for a in rel["assets"]] if rel else [],
                "links": {} if not rel or rel["assets"] else note_files(rel),
                "first_seen": old.get(repo, {}).get("first_seen", today),
                "reviewed": reviewed.get(repo),
            }
            c["assets"] = c["assets"] or list(c["links"])
            if not c["links"]:
                del c["links"]
            if rel and not args.quick:
                c["dlls"] = check_release(repo, rel, tmp)
            elif repo in old and old[repo].get("release") == c["release"]:
                c["dlls"] = old[repo].get("dlls", [])  # quick run keeps what the last full run read
            c["verdict"] = "blocked" if catalog.blocked(repo, c) else verdict(c)
            out[repo] = c
        print(file=sys.stderr)

    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")

    counts = {}
    for c in out.values():
        counts[c["verdict"]] = counts.get(c["verdict"], 0) + 1
    print(", ".join(f"{v} {k}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])))
    # catalog only offers yes so anything still unreviewed is invisible til someone looks
    waiting = [r for r, c in out.items() if not c["reviewed"] and c["verdict"] == "mod"]
    if waiting:
        print("waiting on reviewed.json")
        for r in waiting:
            guids = sorted({p["guid"] for d in out[r]["dlls"] for p in d["plugins"]})
            print(f"  {r}  {' '.join(guids)}")


# python3 -I index/discover.py does a full run and writes index/candidates.json.
# add --quick to skip downloading release dlls
if __name__ == "__main__":
    main()
