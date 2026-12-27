"""NetBet : pages rendues côté serveur (Nuxt) ; tous les paris d'un match sont dans le script #__NUXT_DATA__.
Lecture permise par robots.txt (« Allow: / »). Même fournisseur (Sportnco) que GenyBet, qui affiche les mêmes cotes :
inutile d'ajouter GenyBet. Sert à la NBA (fetch), au rugby (rugby.py) et au foot (sports.py)."""
import json
import re
import urllib.error
from datetime import datetime, timedelta, timezone

from common import Blocked, Game, get, iso, now, over_cut

NAME = "netbet"
BASE = "https://www.netbet.fr"
LIST_MIN = 10    # minutes : liste des matchs NBA
PAGE_MIN = 4     # minutes : une page de match NBA n'est pas relue plus souvent…
PAGES = 5        # … et au plus 5 pages par passage (toutes les 2 min), les plus anciennes d'abord
PAUSE_MIN = 30   # après un refus (403), on n'insiste pas : aucune demande NBA pendant ce temps
KEEP_MIN = 20    # au-delà, une page qu'on n'arrive plus à relire n'est plus publiée
STATS = [  # motif sur le titre du pari (le plus spécifique d'abord) → statistique
    (r"points \+ passes \+ rebonds|points \+ rebonds \+ passes", "pra"), (r"points \+ rebonds", "pr"),
    (r"points \+ passes", "pa"), (r"passes \+ rebonds|rebonds \+ passes", "ra"), (r"3 points", "3pt"),
    (r"rebonds", "reb"), (r"passes", "ast"), (r"contres", "blk"), (r"interceptions", "stl"), (r"points", "pts"),
]


# ------------------------------------------------------------------ lecture des pages
def data(raw):
    """Script de données de la page : liste où chaque objet désigne ses valeurs par leur position dans la liste."""
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', raw or "", re.S)
    return json.loads(m.group(1)) if m else []


def resolve(d, i, depth):
    v = d[i] if isinstance(i, int) and 0 <= i < len(d) else None
    if isinstance(v, dict):
        return {k: resolve(d, x, depth - 1) for k, x in v.items()} if depth else None
    if isinstance(v, list):
        if len(v) == 2 and v[0] in ("Reactive", "ShallowReactive", "Ref", "ShallowRef"):
            return resolve(d, v[1], depth)
        return [resolve(d, x, depth - 1) for x in v] if depth else None
    return v


def page(url):
    """Page d'un match ou d'un championnat ; une erreur passagère (5xx) ou une page retirée (404, 410) → None."""
    try:
        return get(url)
    except urllib.error.HTTPError as e:
        if e.code >= 500 or e.code in (404, 410):
            return None
        raise


def events(raw):
    """Matchs d'une page de liste → [{id, home, away, start, league, url}] (les paris « Vainqueur du championnat » sont écartés)."""
    d, out = data(raw), {}
    for i, v in enumerate(d):
        if not (isinstance(v, dict) and "start" in v and "url" in v and "competitionLabel" in v):
            continue
        e = resolve(d, i, 1)
        home, sep, away = (e.get("label") or "").partition(" / ")
        if sep and e.get("id") and e.get("start") and str(e.get("url")).startswith("/evenement/"):
            t = e["start"].replace("Z", "+00:00")
            start = datetime.fromisoformat(t[:19] + t[-6:]).astimezone(timezone.utc)
            out[str(e["id"])] = {"id": str(e["id"]), "home": home.strip(), "away": away.strip(), "start": start,
                                 "league": e.get("competitionLabel") or "", "cat": e.get("categoryLabel") or "", "url": BASE + e["url"]}
    return list(out.values())


def competitions(raw, sport):
    """Championnats du menu qui ont de vrais matchs : plus de paris que d'événements (sinon, seulement « Vainqueur »)."""
    d, out = data(raw), set()
    for i, v in enumerate(d):
        if isinstance(v, dict) and "events" in v and "bets" in v and "url" in v:
            c = resolve(d, i, 1)
            if re.match(r"^/%s/[^/]+/[^/]+$" % re.escape(sport), str(c.get("url"))) and (c.get("bets") or 0) > (c.get("events") or 0):
                out.add(c["url"])
    return sorted(out)


def bets(raw):
    """Paris d'une page de match → [(titre, [(libellé, cote)])] ; choix vides ou suspendus écartés."""
    d, out = data(raw), []
    for i, v in enumerate(d):
        if not (isinstance(v, dict) and "question" in v and "choices" in v):
            continue
        q = resolve(d, i, 4)
        title = (q["question"] or {}).get("label") if isinstance(q["question"], dict) else None
        outs = [((c.get("actor") or {}).get("label") or "", c.get("odd")) for c in q["choices"] or []
                if isinstance(c, dict) and isinstance(c.get("actor"), dict) and not c.get("status") and not c.get("isEmptyChoice")]
        outs = [(" ".join(lab.split()), o) for lab, o in outs if lab.strip() and isinstance(o, (int, float)) and o > 1]
        if title and outs:
            out.append((" ".join(title.split()), outs))
    return out


# ------------------------------------------------------------------ NBA (collect.py)
def props(g, raw):
    """« Joueur - Plus ou moins de rebonds ? (prolongations incluses) » : « Ausar Thompson - Plus de 7.5 »."""
    for title, outs in bets(raw):
        if not title.lower().startswith("joueur - ") or "plus ou moins" not in title.lower() or "prolongations incluses" not in title:
            continue
        stat = next((s for pat, s in STATS if re.search(pat, title, re.I)), None)
        for lab, odds in outs if stat else []:
            m = re.match(r"^(.*\S) - (Plus|Moins) de ([\d.,]+)$", lab)
            if m:
                g.add_line(m.group(1), stat, m.group(3), "over" if m.group(2) == "Plus" else "under", odds)
                if m.group(2) == "Plus":
                    g.add(m.group(1), stat, over_cut(m.group(3)), odds)


def when(s):
    return datetime.fromisoformat(s[:19] + "+00:00")


def fetch(memo, horizon_hours=48):
    """memo : liste des matchs et dernières pages lues, conservées d'un passage à l'autre par le collecteur."""
    if memo.get("refused") and now() - when(memo["refused"]) < timedelta(minutes=PAUSE_MIN):
        raise Blocked("refus à %s, pause de %d min" % (memo["refused"][11:16] + " UTC", PAUSE_MIN))
    memo.pop("refused", None)
    try:
        return read(memo, horizon_hours)
    except Blocked:
        memo["refused"] = iso(now())
        raise


def read(memo, horizon_hours):
    kept = memo.get("list") or {"at": "2000-01-01T00:00:00Z", "games": []}
    if now() - when(kept["at"]) > timedelta(minutes=LIST_MIN):
        raw = page(BASE + "/basketball/etats-unis/nba")
        if raw is not None:  # erreur passagère : on garde la liste précédente
            found = [e for e in events(raw) if e["league"] == "NBA"]
            kept = memo["list"] = {"at": iso(now()), "games": [{**e, "start": iso(e["start"])} for e in found]}
    soon = [e for e in kept["games"] if now() < when(e["start"]) < now() + timedelta(hours=horizon_hours)]
    pages = memo.setdefault("pages", {})
    for eid in [k for k in pages if k not in {e["id"] for e in soon}]:
        del pages[eid]
    due = [e for e in soon if e["id"] not in pages or now() - when(pages[e["id"]]["at"]) >= timedelta(minutes=PAGE_MIN)]
    for e in sorted(due, key=lambda e: (pages.get(e["id"], {}).get("at", ""), e["start"]))[:PAGES]:
        raw = page(e["url"])
        if raw is None:
            continue
        g = Game(when(e["start"]), e["home"], e["away"])
        props(g, raw)
        pages[e["id"]] = {"at": iso(now()), "sel": json.dumps([g.players, g.lines], ensure_ascii=False, separators=(",", ":"))}
    games = []
    for e in soon:
        p = pages.get(e["id"])
        if not p or now() - when(p["at"]) > timedelta(minutes=KEEP_MIN):
            continue
        g = Game(when(e["start"]), e["home"], e["away"])
        players, g.lines = json.loads(p["sel"])
        g.players = {n: {s: {int(c): o for c, o in cuts.items()} for s, cuts in st.items()} for n, st in players.items()}
        g.url, g.at = e["url"], p["at"]
        games.append(g)
    return games
