#!/usr/bin/env python3
"""
Basket européen — alertes et page « Écarts » : écart de cote ≥ 50 % entre deux bookmakers sur une même
sélection, écart de ligne sur un même joueur ; sur les handicaps et les totaux (match, équipe), seulement les
surebets (≥ 1 % de gain garanti) et les énormes erreurs (cote au moins 2 fois plus haute qu'ailleurs). La NBA passe aussi ici, mais seulement pour
le handicap (ses props sont suivies par collect.py). Euroligue, Eurocoupe, Betclic Élite, Grèce A1, Turquie BSL,
ligue Adriatique, Allemagne BBL, Espagne ACB, Italie Lega A, BCL… (compétitions féminines,
NBA, WNBA, NCAA et Australie exclues).

Bookmakers : PMU (flux Kambi), Winamax, Unibet, Betclic (pages rendues côté serveur).
Sélections comparées (clés normalisées, côté « home »/« away » de chaque bookmaker) :
  win|home                 vainqueur (prolongations incluses)
  tot|160.5|over           total de points
  hcp|home|-8.5            handicap de l'équipe
  tt|home|80.5|over        points d'une équipe
  p|<joueur>|pts|25        palier joueur (25+) ; pl|<joueur>|pts|24.5|over : ligne joueur

Usage : python3 collector/europe.py [--dry]   (--dry : affiche les alertes sans les envoyer)
"""
import html as htmllib
import json
import re
import statistics
import sys
import traceback
import unicodedata
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "books"))

import alerts  # noqa: E402
import betclic  # noqa: E402
import pmu  # noqa: E402
import unibet  # noqa: E402
import winamax  # noqa: E402
from common import get, iso, norm_name, now, over_cut, price  # noqa: E402

EDGE = 1.50          # meilleure cote ≥ autre cote × 1,50
REL_EDGE = 1.40      # joueurs, avec Betclic : alerte si l'écart dépasse aussi de 40 % l'écart habituel entre les deux sites dans ce match
MAX_ODDS = 6.0       # au-delà, les écarts entre bookmakers sont normaux
HCP_FAV = 1.60       # favori net (cote moyenne au vainqueur), pour --diag
HORIZON_H = 48
STATE = HERE / "build" / "europe-state.json"
PAGE = HERE / "build" / "gaps-europe.json"  # écarts en cours, publiés sur le site par collect.py
EXCLUDE = re.compile(r"\bNBA\b|WNBA|NCAA|\bNBL\b|Australie|Chine|Japon|Cor[ée]e|Philippines|\(F\)|F[ée]minin|Femmes|Women|LFB|"
                     r"Cotes des S[ée]ries|March Madness|\sF\.(?:\s|$)", re.I)
STAT_FR = {"pts": "points", "reb": "rebonds", "ast": "passes", "3pt": "paniers à 3 pts", "pra": "pts+reb+pas",
           "pr": "pts+reb", "pa": "pts+pas", "ra": "reb+pas", "stl": "interceptions", "blk": "contres",
           "sb": "int+contres", "tov": "balles perdues", "dd": "double-double", "td": "triple-double"}
BOOK_NAMES = {"pmu": "PMU", "winamax": "Winamax", "unibet": "Unibet", "betclic": "Betclic"}


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), "[europe]", *a, flush=True)


def page(url):
    """Page d'un match ; une erreur passagère du site (5xx) ou un match retiré (404 ou 410, au coup d'envoi) fait sauter
    ce match, pas tout le bookmaker."""
    try:
        return get(url)
    except urllib.error.HTTPError as e:
        if e.code >= 500 or e.code in (404, 410):
            log("page ignorée (%s) : %s" % (e.code, url.split("/")[2]))
            return None
        raise


def num(s):
    return float(str(s).replace(",", ".").replace("+", ""))


def key_line(x):
    return "%g" % num(x)


class EGame:
    def __init__(self, book, start, home, away, league, url, nba=False):
        self.book, self.start, self.home, self.away, self.league, self.url = book, start, home, away, league, url
        self.nba = nba
        self.sel = {}

    def add(self, key, odds):
        o = price(odds)
        if o:
            self.sel[key] = max(o, self.sel.get(key, 0))

    def side(self, team):
        """Nom d'équipe tel qu'écrit dans un marché → « home » / « away » (ou None)."""
        t = tokens(team)
        h, a = len(t & tokens(self.home)), len(t & tokens(self.away))
        if h == a:  # départage par abréviation
            h, a = int(close(t, tokens(self.home))), int(close(t, tokens(self.away)))
        return "home" if h > a else "away" if a > h else None


# ------------------------------------------------------------------ rapprochement des équipes
GENERIC = {"bc", "kk", "sk", "ks", "bk", "kb", "cb", "ab", "as", "ao", "pao", "fc", "cd", "ud", "sl", "club", "basket",
           "basketball", "baloncesto", "pallacanestro", "the", "de", "la", "le", "les", "di", "del", "city", "men", "team"}
ALIAS = {"athenes": "athens", "piree": "piraeus", "olympiakos": "olympiacos", "belgrade": "beograd", "munich": "munchen",
         "crvena": "zvezda", "etoile": "zvezda", "saragosse": "zaragoza", "murcie": "murcia", "andorre": "andorra",
         "grenade": "granada", "groningue": "groningen", "prometheus": "promitheas", "barcelone": "barcelona",
         "seville": "sevilla", "valence": "valencia", "malaga": "malaga", "majorque": "mallorca", "lisbonne": "lisboa",
         "bourgenbresse": "bourg", "mitteldeutscher": "mbc", "venise": "venezia", "milan": "milano", "naples": "napoli",
         "turin": "torino", "trente": "trento", "florence": "firenze", "bologne": "bologna", "cologne": "koln",
         "vienne": "vienna", "wien": "vienna", "prague": "praha", "varsovie": "warszawa", "anvers": "antwerp"}


def tokens(name):
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    out = set()
    for w in re.findall(r"[a-z0-9]+", s):
        w = ALIAS.get(w, w)
        if w not in GENERIC and len(w) > 1:
            out.add(w)
    return out


def close(x, y):
    """Un mot en commun, abréviations comprises (« subo » ↔ « subotica », « spar » ↔ « spartak »)."""
    return bool(x & y) or any(len(u) >= 4 and len(v) >= 4 and (u.startswith(v) or v.startswith(u)) for u in x for v in y)


def same_game(a, b):
    """→ (même match ?, orientation inversée ?)."""
    if abs((a.start - b.start).total_seconds()) > 2.5 * 3600:
        return False, False
    ah, aa, bh, ba = tokens(a.home), tokens(a.away), tokens(b.home), tokens(b.away)
    if close(ah, bh) and close(aa, ba):
        return True, False
    if close(ah, ba) and close(aa, bh):
        return True, True
    return False, False


def name_parts(name):
    """« a j lawson » → [« aj », « lawson »] : les initiales séparées n'en font qu'une."""
    out, initials = [], ""
    for w in name.split():
        if len(w) == 1:
            initials += w
            continue
        out += [initials] * bool(initials) + [w]
        initials = ""
    return out + [initials] * bool(initials)


def same_player(a, b):
    """Même joueur écrit autrement, dans un même match : « lawson a j » / « aj lawson », « vince hunter » / « vincent
    hunter », « d funderburk » / « derek funderburk ». Il faut le même nom de famille et un début de prénom commun."""
    x, y = name_parts(a), name_parts(b)
    if sorted(x) == sorted(y):
        return True
    if len(x) < 2 or len(y) < 2 or x[-1] != y[-1] or len(x[-1]) < 3:
        return False
    f, g = sorted((x[0], y[0]), key=len)
    return g.startswith(f) or len(f) >= 3 and f[:3] == g[:3]


def unify_players(members):
    """Donne à chaque joueur le même nom chez tous les bookmakers d'un match (celui du premier qui le propose)."""
    known = []  # noms retenus
    for g, _ in members.values():
        names = {k.split("|")[1] for k in g.sel if k.startswith(("p|", "pl|"))}
        ren = {}
        for n in sorted(names - set(known)):
            c = [k for k in known if k not in names and same_player(k, n)]
            if len(c) == 1 and sum(same_player(c[0], o) for o in names) == 1:  # aucun doute possible (frères, homonymes)
                ren[n] = c[0]
        if ren:
            sel = {}
            for k, o in g.sel.items():
                w = k.split("|")
                if w[0] in ("p", "pl") and w[1] in ren:
                    w[1] = ren[w[1]]
                sel["|".join(w)] = o
            g.sel = sel
        known += sorted({ren.get(n, n) for n in names} - set(known))


def usual_ratio(members, b1, b2, prefix):
    """Écart habituel entre deux bookmakers dans ce match : médiane de cote(b1) / cote(b2) sur les paris communs."""
    x, y = members[b1][0].sel, members[b2][0].sel
    r = [o / y[k] for k, o in x.items() if k.startswith(prefix) and k in y]
    return statistics.median(r) if len(r) >= 5 else 1.0


def swap(key):
    return key.replace("|home|", "|@@|").replace("|away|", "|home|").replace("|@@|", "|away|") \
        .replace("win|home", "win|@@").replace("win|away", "win|home").replace("win|@@", "win|away")


# ------------------------------------------------------------------ PMU (Kambi)
def fetch_pmu():
    data = json.loads(get("%s/listView/basketball/all/all/all/matches.json?%s&useCombined=true" % (pmu.API, pmu.PARAMS)))
    games = []
    for item in data.get("events", []):
        ev = item["event"]
        league = " / ".join(p.get("name", "") for p in ev.get("path", [])[1:])
        start = datetime.fromisoformat(ev["start"].replace("Z", "+00:00"))
        nba = league == "NBA"
        if (EXCLUDE.search(league) and not nba) or ev.get("state") != "NOT_STARTED" or not now() < start < now() + timedelta(hours=HORIZON_H):
            continue
        g = EGame("pmu", start, ev.get("homeName"), ev.get("awayName"), league, "https://www.pmu.fr/sport/event/%s" % ev["id"], nba)
        raw = page("%s/betoffer/event/%s.json?%s" % (pmu.API, ev["id"], pmu.PARAMS))
        if raw is None:
            continue
        offer = json.loads(raw)
        for b in offer.get("betOffers", []):
            label = b["criterion"]["label"]
            if "Prolongations incluses" not in label:
                continue
            outs = [o for o in b.get("outcomes", []) if o.get("status") == "OPEN"]
            if label.startswith("Cotes du match"):
                for o in outs:
                    g.add("win|%s" % {"OT_ONE": "home", "OT_TWO": "away"}.get(o.get("type"), "?"), o["odds"] / 1000)
            elif label.startswith("Total de points"):
                for o in outs:
                    if o.get("type") in ("OT_OVER", "OT_UNDER"):
                        g.add("tot|%s|%s" % (key_line(o["line"] / 1000), "over" if o["type"] == "OT_OVER" else "under"), o["odds"] / 1000)
            elif label.startswith("Handicap"):
                for o in outs:
                    s = {"OT_ONE": "home", "OT_TWO": "away"}.get(o.get("type"))
                    if s and o.get("line") is not None:
                        g.add("hcp|%s|%s" % (s, key_line(o["line"] / 1000)), o["odds"] / 1000)
            elif label.startswith("Nombre total de points de "):
                s = g.side(label[len("Nombre total de points de "):].split(" - ")[0])
                for o in outs:
                    if s and o.get("type") in ("OT_OVER", "OT_UNDER"):
                        g.add("tt|%s|%s|%s" % (s, key_line(o["line"] / 1000), "over" if o["type"] == "OT_OVER" else "under"), o["odds"] / 1000)
            elif "joueur" in label:
                stat = next((st for pat, st in pmu.STATS if re.search(pat, label, re.I)), None)
                mile = re.match(r"^(\d+)\+", label)
                for o in outs:
                    if not stat or not o.get("participant"):
                        continue
                    who = norm_name(o["participant"])
                    if o.get("type") in ("OT_OVER", "OT_UNDER") and o.get("line") is not None:
                        g.add("pl|%s|%s|%s|%s" % (who, stat, key_line(o["line"] / 1000), "over" if o["type"] == "OT_OVER" else "under"), o["odds"] / 1000)
                    elif o.get("type") == "OT_YES" and mile:
                        g.add("p|%s|%s|%s" % (who, stat, mile.group(1)), o["odds"] / 1000)
        games.append(g)
    return games


# ------------------------------------------------------------------ Winamax
def fetch_winamax():
    st = winamax.state(get(winamax.BASE + "/sports/2"))
    tours = st.get("tournaments", {})
    games = []
    for mt in st.get("matches", {}).values():
        if mt.get("sportId") != 2 or mt.get("status") != "PREMATCH":
            continue
        league = (tours.get(str(mt.get("tournamentId"))) or {}).get("tournamentName", "")
        start = datetime.fromtimestamp(mt["matchStart"], timezone.utc)
        nba = mt.get("tournamentId") == 177
        if (EXCLUDE.search(league) and not nba) or not now() < start < now() + timedelta(hours=HORIZON_H):
            continue
        g = EGame("winamax", start, mt["competitor1Name"], mt["competitor2Name"], league, "%s/match/%s" % (winamax.BASE, mt["matchId"]), nba)
        raw = page("%s/match/%s" % (winamax.BASE, mt["matchId"]))
        if raw is None:
            continue
        ms = winamax.state(raw)
        outcomes, odds = ms.get("outcomes", {}), ms.get("odds", {})
        for b in ms.get("bets", {}).values():
            if b.get("matchId") != mt["matchId"] or not b.get("available"):
                continue
            title = b.get("betTitle") or ""
            outs = [(outcomes.get(str(o)) or {}, odds.get(str(o))) for o in b.get("outcomes") or []]
            outs = [(o, x) for o, x in outs if o.get("available", True)]
            if title == "Vainqueur":
                for o, x in outs:
                    s = {"1": "home", "2": "away"}.get(str(o.get("code"))) or g.side(o.get("label"))
                    if s:
                        g.add("win|" + s, x)
            elif title == "Écart de points (handicap)":
                for o, x in outs:
                    m = re.match(r"^(.*\S)\s+([+-][\d.,]+)$", o.get("label") or "")
                    s = m and g.side(m.group(1))
                    if s:
                        g.add("hcp|%s|%s" % (s, key_line(m.group(2))), x)
            elif title == "Nombre de points" or title.startswith("Nombre de points de "):
                s = g.side(title[len("Nombre de points de "):]) if title != "Nombre de points" else None
                for o, x in outs:
                    m = re.match(r"^(Plus|Moins) de ([\d.,]+)$", o.get("label") or "")
                    if m and (title == "Nombre de points" or s):
                        side = "over" if m.group(1) == "Plus" else "under"
                        g.add(("tot|%s|%s" % (key_line(m.group(2)), side)) if title == "Nombre de points"
                              else ("tt|%s|%s|%s" % (s, key_line(m.group(2)), side)), x)
            else:
                stat = next((s2 for prefix, s2 in winamax.STATS if title.startswith(prefix)), None)
                player = norm_name(title.rsplit(" - ", 1)[-1]) if stat and " - " in title else None
                for o, x in outs:
                    m = re.match(r"^(Plus|Moins) de ([\d.,]+)$", o.get("label") or "")
                    if player and m:
                        if "(paliers)" in title and m.group(1) == "Plus":
                            g.add("p|%s|%s|%d" % (player, stat, over_cut(m.group(2))), x)
                        elif "(paliers)" not in title:
                            g.add("pl|%s|%s|%s|%s" % (player, stat, key_line(m.group(2)), "over" if m.group(1) == "Plus" else "under"), x)
        games.append(g)
    return games


# ------------------------------------------------------------------ Unibet
def fetch_unibet():
    home_page = get(unibet.BASE + "/paris-basketball")
    leagues = sorted(set(re.findall(r'href="/paris-basketball/([a-z0-9-]+/[a-z0-9-]+)/\d+/', home_page)))
    links = set(re.findall(r'href="(/paris-basketball/[a-z0-9-]+/[a-z0-9-]+/(\d+)/[a-z0-9-]+-vs-[a-z0-9-]+)"', home_page))
    for lg in leagues:
        if lg.startswith(("usa/", "cotes-boostees")) or EXCLUDE.search(lg.replace("-", " ")) or lg.endswith("-f") or "femmes" in lg:
            continue
        links |= set(re.findall(r'href="(/paris-basketball/%s/(\d+)/[a-z0-9-]+-vs-[a-z0-9-]+)"' % re.escape(lg), page(unibet.BASE + "/paris-basketball/" + lg) or ""))
    links |= set(re.findall(r'href="(/paris-basketball/usa/nba/(\d+)/[a-z0-9-]+-vs-[a-z0-9-]+)"', get(unibet.BASE + "/paris-basketball/usa/nba")))
    games = []
    for path, eid in sorted(links):
        lg = path.split("/")[2] + "/" + path.split("/")[3]
        nba = lg == "usa/nba"
        if lg.startswith("cotes-boostees") or not nba and (lg.startswith("usa/") or lg.endswith("-f") or "femmes" in lg or EXCLUDE.search(lg.replace("-", " ").replace("/", " "))):
            continue
        raw = page(unibet.BASE + path)
        m = raw and re.search(r'<script[^>]*id="serverApp-state"[^>]*>(.*?)</script>', raw, re.S)
        evs = (json.loads(m.group(1)).get("EventsDetail", {}).get("events") or []) if m else []
        if not evs:
            continue
        ev = evs[0]
        start = datetime.fromisoformat(ev["parsedStart"].replace("Z", "+00:00"))
        if not now() < start < now() + timedelta(hours=HORIZON_H):
            continue
        a, _, b = (ev.get("description") or "").partition(" vs ")
        g = EGame("unibet", start, a, b, lg, unibet.BASE + path, nba)
        regular = {}  # handicap « temps réglementaire » : seulement si celui du match (prolongations incluses) manque (NBA)
        for group in ev.get("groupedMarkets") or []:
            kind, stat = unibet.classify(group)
            for market in group.get("markets") or []:
                gd = unibet.full_title(group, market)
                md = market.get("description") or ""
                for o in market.get("outcomes") or []:
                    if o.get("suspended") or o.get("hidden") or str(o.get("eventId", eid)) != str(eid):
                        continue
                    d = (o.get("description") or "").strip()
                    if gd == "Face à Face - Match":
                        s = g.side(d)
                        if s:
                            g.add("win|" + s, o.get("price"))
                    elif gd == "Plus / Moins Points - Match":
                        side = "over" if d.startswith("Plus") else "under" if d.startswith("Moins") else None
                        if side and o.get("spread") is not None:
                            g.add("tot|%s|%s" % (key_line(o["spread"]), side), o.get("price"))
                    elif gd == "Plus / Moins Points - Equipe - Match":
                        tm = re.match(r"^Plus / Moins Point\(s\) - (.*\S)\s+[\d.,]+$", md)
                        s = tm and g.side(tm.group(1))
                        side = "over" if d.startswith("Plus") else "under" if d.startswith("Moins") else None
                        if s and side and o.get("spread") is not None:
                            g.add("tt|%s|%s|%s" % (s, key_line(o["spread"]), side), o.get("price"))
                    elif re.match(r"^Face à Face Handicap Points - (Match|TR|Temps réglementaire)$", gd):
                        s = g.side(d.split(" [")[0])
                        if s and o.get("spread") is not None:
                            key = "hcp|%s|%s" % (s, key_line(o["spread"]))
                            if gd.endswith("Match"):
                                g.add(key, o.get("price"))
                            else:
                                regular[key] = o.get("price")
                    elif kind == "milestone":
                        mm = re.match(r"^(.*\S)\s+(\d+)\+$", d)
                        if mm:
                            g.add("p|%s|%s|%s" % (norm_name(mm.group(1)), stat, mm.group(2)), o.get("price"))
                    elif kind == "combo":
                        mm = re.match(r"^(.*\S)\s+([+-])\s*de\s+([\d.,]+)$", d)
                        if mm:
                            g.add("pl|%s|%s|%s|%s" % (norm_name(mm.group(1)), stat, key_line(mm.group(3)), "over" if mm.group(2) == "+" else "under"), o.get("price"))
                    elif kind == "ou" and d.startswith(("Plus", "Moins")):
                        g.add("pl|%s|%s|%s|%s" % (norm_name(md.rsplit(" - ", 1)[-1]), stat, key_line(o.get("spread")), "over" if d.startswith("Plus") else "under"), o.get("price"))
        if not any(k.startswith("hcp|") for k in g.sel):
            for key, o in regular.items():
                g.add(key, o)
        games.append(g)
    return games


# ------------------------------------------------------------------ Betclic (onglet « Le Top » rendu côté serveur)
def bc_state(html):
    m = re.search(r'<script[^>]*id="ng-state"[^>]*>(.*?)</script>', html, re.S)
    st = json.loads(m.group(1)) if m else {}
    for v in st.values():
        if isinstance(v, dict) and isinstance(v.get("response"), dict) and isinstance(v["response"].get("payload"), dict):
            yield v["response"]["payload"]


def bc_sels(mk, main=True):
    """Sélections ouvertes d'un marché Betclic → [(nom, cote)]. Selon le marché, elles sont rangées dans selectionMatrix,
    mainSelections (résultat, vainqueur) ou splitCardGroups (buteurs, marqueurs d'essai)."""
    sels = [s for row in mk.get("selectionMatrix") or [] for s in row.get("selections") or []]
    sels += [s for grp in mk.get("splitCardGroups") or [] for s in grp.get("selections") or []]
    sels += (mk.get("mainSelections") or []) if main else []
    sels = [(s.get("selectionOneof") or {}).get("selection") or s for s in sels]
    return [((s.get("name") or "").strip(), s.get("odds")) for s in sels if s.get("status") == 1 and s.get("odds")]


def fetch_betclic():
    base = "https://www.betclic.fr"
    top = get(base + "/basketball-sbasketball")
    links = {mid: path for path, mid in re.findall(r'href="(/basketball-sbasketball/[a-z0-9-]+-c\d+/[a-z0-9-]+-m(\d+))"', top)}
    comps = {re.match(r"(/basketball-sbasketball/[a-z0-9-]+-c\d+)/", p).group(1) for p in links.values()}
    comps.add("/basketball-sbasketball/nba-c13")  # absente de la page d'accueil basket
    matches = {m["matchId"]: m for p in bc_state(top) for m in p.get("matches") or []}
    for c in comps:
        if "wnba" in c:
            continue
        cp = get(base + c)
        links.update({mid: path for path, mid in re.findall(r'href="(/basketball-sbasketball/[a-z0-9-]+-c\d+/[a-z0-9-]+-m(\d+))"', cp)})
        matches.update({m["matchId"]: m for p in bc_state(cp) for m in p.get("matches") or []})
    games = []
    for mid, mt in matches.items():
        league = (mt.get("competition") or {}).get("name", "")
        start = datetime.fromisoformat(mt["matchDateUtc"][:19] + "+00:00")
        nba = mid in links and "/nba-c13/" in links[mid]
        if mid not in links or (EXCLUDE.search(league) and not nba) or not now() < start < now() + timedelta(hours=HORIZON_H):
            continue
        home, _, away = mt["name"].partition(" - ")
        g = EGame("betclic", start, home, away, league, base + links[mid], nba)
        raw = page(base + links[mid])
        if raw is None:
            continue
        for p in bc_state(raw):
            for sc in (p.get("match") or {}).get("subCategories") or []:
                for mk in sc.get("markets") or []:
                    name = mk.get("name") or ""
                    stat = None if betclic.NOT_SINGLE.search(name) or "joueur" not in name else \
                        next((st for pat, st in betclic.STATS if re.search(pat, name, re.I)), None)
                    for sl in (mk.get("sliders") or []) if stat and "(paliers)" in name else []:  # un curseur par joueur
                        for v in sl.get("sliderValues") or []:
                            for lab, odds in bc_sels({"mainSelections": v.get("selections")}):
                                m = re.match(r"^\+ de ([\d.,]+)$", lab)
                                if m and sl.get("name") and "&" not in sl["name"]:
                                    g.add("p|%s|%s|%d" % (norm_name(sl["name"]), stat, over_cut(m.group(1))), odds)
                    for lab, odds in bc_sels(mk):
                        m = re.match(r"^(.*\S) ([+-]) de ([\d.,]+)$", lab) if stat and "(+/-)" in name else None
                        if m:
                            g.add("pl|%s|%s|%s|%s" % (norm_name(m.group(1)), stat, key_line(m.group(3)), "over" if m.group(2) == "+" else "under"), odds)
                        elif name == "Vainqueur du match":
                            side = g.side(lab)
                            if side:
                                g.add("win|" + side, odds)
                        elif name == "Nombre total de points":
                            m = re.match(r"^([+-]) de ([\d.,]+)$", lab)
                            if m:
                                g.add("tot|%s|%s" % (key_line(m.group(2)), "over" if m.group(1) == "+" else "under"), odds)
                        elif name.startswith("Nombre total de points - "):
                            side = g.side(name[len("Nombre total de points - "):])
                            m = re.match(r"^([+-]) de ([\d.,]+)$", lab)
                            if side and m:
                                g.add("tt|%s|%s|%s" % (side, key_line(m.group(2)), "over" if m.group(1) == "+" else "under"), odds)
                        elif name == "Écart de points entre les équipes":
                            m1 = re.match(r"^(.*\S) gagne de (\d+) ou \+$", lab)
                            m2 = re.match(r"^(.*\S) ne perd pas ou perd de (\d+) ou -$", lab)
                            if m1 and g.side(m1.group(1)):
                                g.add("hcp|%s|%s" % (g.side(m1.group(1)), key_line(-(int(m1.group(2)) - 0.5))), odds)
                            elif m2 and g.side(m2.group(1)):
                                g.add("hcp|%s|%s" % (g.side(m2.group(1)), key_line(int(m2.group(2)) + 0.5)), odds)
        games.append(g)
    return games


# ------------------------------------------------------------------ comparaison et alertes
FETCHERS = {"pmu": fetch_pmu, "winamax": fetch_winamax, "unibet": fetch_unibet, "betclic": fetch_betclic}


def when(d):
    return "%s %s" % (("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")[d.astimezone().weekday()], d.astimezone().strftime("%d/%m %H:%M"))


def describe(key, home, away):
    k = key.split("|")
    team = lambda s: home if s == "home" else away
    ou = lambda s: "Plus" if s == "over" else "Moins"
    if k[0] == "win":
        return "Vainqueur : %s" % team(k[1])
    if k[0] == "tot":
        return "Total de points : %s de %s" % (ou(k[2]), k[1].replace(".", ","))
    if k[0] == "hcp":
        return "Handicap : %s %s%s" % (team(k[1]), "+" if num(k[2]) > 0 else "", k[2].replace(".", ","))
    if k[0] == "tt":
        return "Points de %s : %s de %s" % (team(k[1]), ou(k[3]), k[2].replace(".", ","))
    if k[0] == "p":
        return "%s : %s+ %s" % (k[1].title(), k[3], STAT_FR.get(k[2], k[2]))
    if k[0] == "pl":
        return "%s : %s de %s %s" % (k[1].title(), ou(k[4]), k[3].replace(".", ","), STAT_FR.get(k[2], k[2]))
    return key


def hcp_main(sel):
    """Handicap principal d'un bookmaker (vu de « home ») → (ligne juste, ligne la plus équilibrée, cote home,
    cote away) ou None. Ligne juste : interpolée entre deux lignes voisines quand aucune n'est pile à l'équilibre."""
    rows = []
    for key, o in sel.items():
        k = key.split("|")
        if k[0] == "hcp" and k[1] == "home":
            u = sel.get("hcp|away|" + key_line(0.0 - num(k[2])))
            if u:
                rows.append((num(k[2]), o, u))
    best = min(rows, key=lambda r: abs(r[1] - r[2])) if rows else None
    if not best or abs(best[1] - best[2]) > alerts.GAP_BALANCE:
        return None
    fair = best[0]
    rows.sort()
    for (l1, o1, u1), (l2, o2, u2) in zip(rows, rows[1:]):  # la cote de « home » baisse quand il reçoit plus de points
        if o1 - u1 >= 0 >= o2 - u2 and o1 - u1 > o2 - u2 and l2 - l1 <= 2:
            fair = l1 + (l2 - l1) * (o1 - u1) / ((o1 - u1) - (o2 - u2))
            break
    return (fair,) + best


def favourite(books):
    """Favori net au vainqueur (cote moyenne des bookmakers ≤ HCP_FAV) → (« home »/« away », cote) ou None."""
    avg = {}
    for side in ("home", "away"):
        v = [sel["win|" + side] for sel in books.values() if "win|" + side in sel]
        if v:
            avg[side] = sum(v) / len(v)
    side = min(avg, key=avg.get) if avg else None
    return (side, avg[side]) if side and avg[side] <= HCP_FAV else None


def leg(key):
    """Handicaps et totaux (match, équipe), pour alerts.surebets ; le marché d'un total d'équipe garde l'équipe."""
    k = key.split("|")
    if k[0] == "hcp":
        return ("hcp", k[1], num(k[2]), 2)
    if k[0] == "tot":
        return alerts.total_leg("tot", num(k[1]), k[2])
    return alerts.total_leg("tt|" + k[1], num(k[2]), k[3]) if k[0] == "tt" else None


def market_name(ref, key):
    return describe(key, ref.home, ref.away).partition(" : ")[0]


def leg_text(ref):
    return lambda key: describe(key, ref.home, ref.away).partition(" : ")[2]


def page_gaps(gaps, sures, found):
    """Écarts en cours pour la page « Écarts » du site : écarts de ligne avec toutes les lignes de chaque bookmaker
    ({ligne: [cote Plus, cote Moins]}), cotes anormales sur les joueurs et les marchés du match (cote de chaque
    bookmaker sur la sélection), et surebets sur les handicaps et les totaux (les paris à faire et leur mise)."""
    out = []
    for ref, members, key, bb, best, by in found:
        k = key.split("|")
        if k[0] in ("p", "pl"):
            name, stat, cat = k[1].title(), k[2], STAT_FR.get(k[2], k[2]).capitalize()
            sel = "%s+" % k[3] if k[0] == "p" else "%s %s" % ("Plus" if k[4] == "over" else "Moins", k[3].replace(".", ","))
        else:  # vainqueur, total, handicap, points d'une équipe
            (name, _, cat), stat, sel = describe(key, ref.home, ref.away).partition(" : "), k[0], ""
        out.append({"id": "%s|%s|%s|%s" % (ref.home, ref.away, ref.start.date(), key), "sport": "nba" if ref.nba else "europe",
                    "kind": "odds", "name": name, "stat": stat, "cat": cat, "sel": sel,
                    "start": iso(ref.start), "home": ref.home, "away": ref.away, "league": "NBA" if ref.nba else ref.league,
                    "best": bb, "books": {b: {"odds": o, "url": members[b][0].url} for b, o in by.items()}})
    for ref, members, player, stat, lo_b, hi_b, bal, books in gaps:
        out.append({"id": "%s|%s|%s|%s|%s" % (ref.home, ref.away, ref.start.date(), player, stat), "sport": "europe",
                    "kind": "prop", "name": player.title(), "stat": stat, "cat": STAT_FR.get(stat, stat).capitalize(),
                    "start": iso(ref.start), "home": ref.home, "away": ref.away, "league": ref.league,
                    "gap": bal[hi_b][0] - bal[lo_b][0], "lo": lo_b, "hi": hi_b,
                    "books": {b: {"main": key_line(bal[b][0]) if b in bal else None, "url": members[b][0].url,
                                  "lines": {l: [v.get("over"), v.get("under")] for l, v in lines.items()}}
                              for b, lines in books.items()}})
    for ref, members, market, gain, legs, odds in sures:
        x = {"id": "%s|%s|%s|sure|%s" % (ref.home, ref.away, ref.start.date(), market), "sport": "nba" if ref.nba else "europe",
             "name": market_name(ref, legs[0][0]), "start": iso(ref.start), "home": ref.home, "away": ref.away,
             "league": "NBA" if ref.nba else ref.league}
        x.update(alerts.sure_entry(gain, legs, leg_text(ref), lambda b: members[b][0].url, odds))
        out.append(x)
    return out


def main():
    dry = "--dry" in sys.argv
    per_book = {}
    with ThreadPoolExecutor(max_workers=len(FETCHERS)) as pool:
        futs = {pool.submit(f): b for b, f in FETCHERS.items()}
        for fut, b in futs.items():
            try:
                per_book[b] = fut.result()
                log("%s : %d matchs, %d cotes" % (b, len(per_book[b]), sum(len(g.sel) for g in per_book[b])))
            except Exception as e:  # noqa: BLE001
                log("%s : erreur %s" % (b, type(e).__name__))
                traceback.print_exc()
    for games in per_book.values():  # NBA : vainqueur et handicap seulement (les props sont suivies par collect.py)
        for g in games:
            if g.nba:
                g.sel = {k: o for k, o in g.sel.items() if k.startswith(("win|", "hcp|"))}

    # regroupement des matchs entre bookmakers (orientation du premier qui l'a vu)
    groups = []  # [(référence, {book: (EGame, inversé)})]
    for b, games in per_book.items():
        for g in games:
            for ref, members in groups:
                ok, inv = same_game(ref, g)
                if ok and b not in members:
                    members[b] = (g, inv)
                    break
            else:
                groups.append((g, {b: (g, False)}))
    for _, members in groups:
        unify_players(members)

    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    sent = state.setdefault("sent", {})
    for k in [k for k, v in sent.items() if datetime.fromisoformat(v["t"]) < now() - timedelta(days=2)]:
        del sent[k]
    recent = alerts.recent_subjects(sent, alerts.subject_eu)
    found = []
    for ref, members in groups:
        if len(members) < 2:
            continue
        odds = {}
        for b, (g, inv) in members.items():
            for key, o in g.sel.items():
                odds.setdefault(swap(key) if inv else key, {})[b] = o
        for key, by in odds.items():
            if len(by) < 2 or (ref.nba and not key.startswith("hcp|")):
                continue
            (bb, best), = sorted(by.items(), key=lambda kv: -kv[1])[:1]
            low_b, low = min(by.items(), key=lambda kv: kv[1])
            second = sorted(by.values(), reverse=True)[1]
            if leg(key) and not (best <= alerts.HUGE_MAX and best >= second * alerts.HUGE):
                continue  # handicap, total : énorme erreur seulement (les surebets sont cherchés à part)
            if alerts.big_error(best, second) or (best <= MAX_ODDS and best >= second * EDGE):
                found.append((ref, members, key, bb, best, by))
    if "--diag" in sys.argv:  # contrôle du rapprochement : matchs communs, sélections comparées, plus gros écarts
        import collections
        print("matchs par nombre de bookmakers :", collections.Counter(len(m) for _, m in groups))
        ratios = []
        for ref, members in groups:
            odds = {}
            for b, (g, inv) in members.items():
                for key, o in g.sel.items():
                    odds.setdefault(swap(key) if inv else key, {})[b] = o
            for key, by in odds.items():
                if len(by) >= 2:
                    v = sorted(by.values(), reverse=True)
                    ratios.append((v[0] / v[1], key.split("|")[0], ref.home, ref.away, key, by))
        print("sélections comparées :", len(ratios), collections.Counter(r[1] for r in ratios))
        for r in sorted(ratios, reverse=True)[:12]:
            print("  %.2f  %s – %s  %s  %s" % (r[0], r[2], r[3], r[4], r[5]))
        print("handicaps principaux (ligne de l'équipe à domicile) :")
        for ref, members in groups:
            books = {b: {swap(k) if inv else k: o for k, o in g.sel.items()} for b, (g, inv) in members.items()}
            bal = {b: v for b, v in ((b, hcp_main(sel)) for b, sel in books.items()) if v}
            if bal:
                print("  %s%s – %s  %s  favori %s" % ("[NBA] " if ref.nba else "", ref.home, ref.away,
                      " · ".join("%s %+g [%+.1f] (%s/%s)" % (b, v[1], v[0], v[2], v[3]) for b, v in bal.items()), favourite(books)))
        unmatched = [(b, g.home, g.away, g.league) for ref, m in groups if len(m) == 1 for b, (g, _) in m.items()]
        print("matchs vus par un seul bookmaker :", len(unmatched))
        for u in unmatched[:25]:
            print("  ", u)
    # écarts de ligne sur un même joueur (lignes équilibrées chez chaque bookmaker)
    gaps = []
    for ref, members in groups:
        if len(members) < 2:
            continue
        per = {}  # (joueur, stat) → {book: {ligne: {over, under}}}
        for b, (g, inv) in members.items():
            for key, o in g.sel.items():
                k = key.split("|")
                if k[0] == "pl":
                    per.setdefault((k[1], k[2]), {}).setdefault(b, {}).setdefault(k[3], {})[k[4]] = o
        for (player, stat), books in per.items():
            if stat not in alerts.GAP_MIN:
                continue
            bal = {}
            for b, lines in books.items():
                cands = [(abs(v["over"] - v["under"]), float(l), v["over"], v["under"]) for l, v in lines.items() if "over" in v and "under" in v]
                if cands and min(cands)[0] <= alerts.GAP_BALANCE:
                    bal[b] = min(cands)[1:]
            if len(bal) >= 2:
                lo_b, hi_b = min(bal, key=lambda b: bal[b][0]), max(bal, key=lambda b: bal[b][0])
                if bal[hi_b][0] - bal[lo_b][0] >= alerts.GAP_MIN[stat]:
                    gaps.append((ref, members, player, stat, lo_b, hi_b, bal, books))
    # surebets sur les handicaps et les totaux ; une énorme erreur qui en crée un n'est signalée qu'une fois, comme surebet
    sures = []
    for ref, members in groups:
        if len(members) < 2:
            continue
        odds = {}
        for b, (g, inv) in members.items():
            for key, o in g.sel.items():
                odds.setdefault(swap(key) if inv else key, {})[b] = o
        sures += [(ref, members, market, gain, legs, odds) for market, (gain, legs) in alerts.surebets(odds, leg).items()]
    covered = {(id(ref), market) for ref, _, market, _, _, _ in sures}
    found = [f for f in found if (id(f[0]), (leg(f[2]) or ("",))[0]) not in covered]
    PAGE.parent.mkdir(exist_ok=True)
    PAGE.write_text(json.dumps({"at": iso(now()), "gaps": page_gaps(gaps, sures, found)}, ensure_ascii=False))
    todo = []
    for ref, members, player, stat, lo_b, hi_b, bal, _ in gaps:
        k = "%s|%s|%s|gap|%s|%s" % (ref.home, ref.away, ref.start.date(), player, stat)
        gap = bal[hi_b][0] - bal[lo_b][0]
        if k in recent:
            continue
        ln = lambda x: ("%g" % x).replace(".", ",")
        title = "📏 %s · %s · écart de ligne %s" % (player.title(), STAT_FR.get(stat, stat), ln(gap))
        msg = "Plus de %s chez %s : %s\nMoins de %s chez %s : %s\nToutes les lignes : %s\n%s – %s · %s" % (
            ln(bal[lo_b][0]), BOOK_NAMES[lo_b], alerts.odds_fr(bal[lo_b][1]), ln(bal[hi_b][0]), BOOK_NAMES[hi_b],
            alerts.odds_fr(bal[hi_b][2]), " · ".join("%s %s" % (BOOK_NAMES[b], ln(v[0])) for b, v in sorted(bal.items(), key=lambda kv: kv[1][0])),
            ref.home, ref.away, when(ref.start))
        todo.append((title, msg, members[lo_b][0].url, k, gap))
    for ref, members, market, gain, legs, _ in sures:
        k = "%s|%s|%s|sure|%s" % (ref.home, ref.away, ref.start.date(), market)
        if k in recent:
            continue
        title = "💰 Surebet +%s %% · %s · %s – %s" % (("%.1f" % (gain * 100)).replace(".", ","), market_name(ref, legs[0][0]),
                                                     ref.home, ref.away)
        rows = alerts.sure_lines(legs, leg_text(ref), BOOK_NAMES) + ["%s · %s" % ("NBA" if ref.nba else ref.league, when(ref.start))]
        todo.append((title, "\n".join(rows), members[legs[0][1]][0].url, k, gain))
    for ref, members, key, bb, best, by in found:
        k = alerts.subject_eu("%s|%s|%s|%s" % (ref.home, ref.away, ref.start.date(), key))
        if k in recent:
            continue
        second_b = sorted(by, key=lambda b: -by[b])[1]
        if key.startswith("p|") and "betclic" in (bb, second_b) and not alerts.big_error(best, by[second_b]) \
                and best < by[second_b] * usual_ratio(members, bb, second_b, "p|") * REL_EDGE:
            continue  # Betclic est plus haut (ou plus bas) sur presque tous les joueurs du match : sur le site, sans alerte
        what = describe(key, ref.home, ref.away)
        league = members.get(bb, (ref, False))[0].league or ref.league
        rest = " · ".join("%s %s" % (BOOK_NAMES[b], alerts.odds_fr(o)) for b, o in sorted(by.items(), key=lambda kv: -kv[1]) if b != bb)
        title = "🏀 %s · %s – %s" % (BOOK_NAMES[bb], ref.home, ref.away)
        msg = "%s\n%s : %s\nAutres bookmakers : %s\n%s · %s" % (
            what, BOOK_NAMES[bb], alerts.odds_fr(best), rest, league, when(ref.start))
        todo.append((title, msg, members[bb][0].url, k, best))
    if dry:
        for t in todo:
            print("---\n" + t[0] + "\n" + t[1])
        log("%d alerte(s) (essai à blanc, rien envoyé)" % len(todo))
        return
    for title, msg, url, k, best in todo[:10]:
        alerts.push(title, msg, "basketball")
        sent[k] = {"v": best, "t": now().isoformat()}
    if len(todo) > 10:
        alerts.push("%d autres écarts en basket européen" % (len(todo) - 10),
                    "\n".join("• " + t[0][2:] + " — " + t[1].split("\n")[0] for t in todo[10:30]), "basketball")
        for t in todo[10:]:
            sent[t[3]] = {"v": t[4], "t": now().isoformat()}
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False))
    log("%d matchs comparés (2+ bookmakers), %d alerte(s) envoyée(s)" % (sum(1 for _, m in groups if len(m) >= 2), len(todo)))


if __name__ == "__main__":
    main()
