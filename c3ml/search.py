"""the search box. plain words plus CKAN style filters

plain words match name and guid and author and typos are ok. wrap words in double
quotes to need the whole phrase. is: takes installed/notinstalled/enabled/disabled/upgradeable/new
and patcher and external for mods that didnt come in through C3ML
and broken/conflict/needs/partly/unchecked from the compat check. unrated is a Nexus mod
nobody has marked adult or not yet.
author: and by: and @name all look at the github owner. name: and guid: and desc: only look in
that one field. version: or v: takes a prefix like v:1 or a compare like v:>=1.2. a dash in front
flips any of them.

filter names and is: values get fixed when theyre a typo away so is:instaled works
"""
import difflib, re

KEYS = {"is": "is", "not": "not", "author": "author", "by": "author", "name": "name",
        "guid": "guid", "id": "guid", "desc": "desc", "version": "version", "v": "version"}
IS = {"installed": "installed", "notinstalled": "notinstalled", "uninstalled": "notinstalled",
      "enabled": "enabled", "on": "enabled", "disabled": "disabled", "off": "disabled",
      "upgradeable": "upgradeable", "outdated": "upgradeable", "update": "upgradeable",
      "new": "new", "broken": "broken", "conflict": "conflict", "conflicts": "conflict",
      "needs": "needs", "partly": "partly", "unchecked": "unchecked", "unknown": "unchecked",
      "patcher": "patcher", "patchers": "patcher", "preloader": "patcher",
      "external": "external", "manual": "external",
      "unrated": "unrated", "unflagged": "unrated"}

TOKEN = re.compile(r'(-?)(?:(@)(\S+)|([A-Za-z]+):("[^"]*"?|\S*)|("[^"]*"?)|(\S+))')


class Term:
    def __init__(self, neg, key, value, phrase=False):
        self.neg, self.key, self.value, self.phrase = neg, key, value, phrase

    def __repr__(self):
        return f"{'-' if self.neg else ''}{self.key or ''}:{self.value!r}"


def close(word, choices):
    """word itself if its known. otherwise the nearest one a typo away or None"""
    if word in choices:
        return word
    hit = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.7)
    return hit[0] if hit else None


def unquote(s):
    return s[1:].rstrip('"') if s.startswith('"') else s


def parse(q):
    terms = []
    for m in TOKEN.finditer(q):
        neg, at, who, key, kval, phrase, word = m.groups()
        neg = bool(neg)
        if at:
            terms.append(Term(neg, "author", who.lower()))
        elif key is not None:
            k = close(key.lower(), KEYS)
            if not k:
                # not a filter we know so its just a word with a colon in it like a guid
                terms.append(Term(neg, None, f"{key}:{kval}".lower()))
                continue
            k = KEYS[k]
            v = unquote(kval).lower()
            if not v:
                continue  # still typing
            if k in ("is", "not"):
                iv = close(v.replace("-", "").replace("_", ""), IS)
                if not iv:
                    continue
                terms.append(Term(neg != (k == "not"), "is", IS[iv]))
            else:
                terms.append(Term(neg, k, v, phrase=kval.startswith('"')))
        elif phrase:
            v = unquote(phrase).lower()
            if v:
                terms.append(Term(neg, None, v, phrase=True))
        elif word and word != "-":
            terms.append(Term(neg, None, word.lower()))
    return terms


def compact(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def words(s):
    # splits camel case too so CasualtiesNoSleep has a sleep in it
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    return [w for w in re.split(r"[^a-z0-9]+", s.lower()) if w]


def typos(a, b):
    """edit distance where swapping two letters counts as one"""
    if abs(len(a) - len(b)) > 2:
        return 3
    prev2, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            c = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if prev2 and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                c = min(c, prev2[j - 2] + 1)
            cur.append(c)
        prev2, prev = prev, cur
    return prev[-1]


def allowed(word):
    return 0 if len(word) <= 3 else 1 if len(word) <= 6 else 2


def text_score(word, field, phrase=False):
    """how well a word hits a field. 0 is a miss"""
    if not field:
        return 0
    low = field.lower()
    if len(word) <= 2:
        # no would hit the middle of every Unknown so short words only match a word start
        return 2 if any(w.startswith(word) for w in words(field)) else 0
    if word in low:
        return 3 if low.startswith(word) else 2
    if phrase:
        return 0
    if compact(word) and compact(word) in compact(field):
        return 2  # nosleep finds No Sleep
    n = allowed(word)
    if not n:
        return 0
    for w in words(field):
        # the prefix check is for half typed words so slep finds sleeping
        if typos(word, w) <= n or (len(w) > len(word) and typos(word, w[:len(word)]) <= n):
            return 1
    return 0


def vtuple(v):
    # padded so 1.0 and 1.0.0 come out equal
    n = [int(x) for x in re.findall(r"\d+", v)[:4]]
    return tuple(n + [0] * (4 - len(n)))


def version_ok(want, have):
    if not have:
        return False
    m = re.match(r"(>=|<=|>|<|=)?(.*)", want)
    op, v = m.group(1), m.group(2)
    if not op:
        return have.lower().startswith(v)
    a, b = vtuple(have), vtuple(v)
    return {"=": a == b, ">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]


def score(row, terms):
    """None when a row doesnt pass. otherwise higher is a better hit.
    row is a dict with name guids author desc version and the is: flags"""
    total = 0
    for t in terms:
        if t.key == "is":
            hit = bool(row.get(t.value))
            s = 1 if hit else 0
        elif t.key == "version":
            s = 1 if version_ok(t.value, row.get("version", "")) else 0
        elif t.key == "guid":
            s = max([text_score(t.value, g, True) for g in row.get("guids", ())] or [0])
        elif t.key in ("name", "author", "desc"):
            s = text_score(t.value, row.get(t.key, ""), t.phrase or t.key == "desc")
        else:
            # desc only counts on an exact hit cause fuzzy over whole sentences matches everything
            s = max([text_score(t.value, row.get("name", ""), t.phrase) * 2,
                     text_score(t.value, row.get("author", ""), t.phrase),
                     text_score(t.value, row.get("desc", ""), True) // 2]
                    + [text_score(t.value, g, True) for g in row.get("guids", ())])
        if t.neg:
            if s:
                return None
        elif not s:
            return None
        else:
            total += s
    return total


def apply(rows, query):
    terms = parse(query)
    if not terms:
        return rows
    hits = [(score(r, terms), i, r) for i, r in enumerate(rows)]
    hits = [h for h in hits if h[0] is not None]
    if any(t.key is None and not t.neg for t in terms):
        hits.sort(key=lambda h: (-h[0], h[1]))  # best match first when theres words to rank by
    return [r for _s, _i, r in hits]
