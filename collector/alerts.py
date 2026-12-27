"""Alertes : cote anormale (un bookmaker nettement au-dessus des autres) et surebet sur une
ligne Plus/Moins, envoyées sur le téléphone via ntfy (https://ntfy.sh).

Le nom du canal ntfy est secret (quiconque le connaît reçoit les alertes) : il est rangé dans
~/Library/Application Support/CoteRadar/config.json, jamais dans le dépôt public."""
import json
import re
import secrets
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from common import iso, now

CONFIG = Path.home() / "Library/Application Support/CoteRadar/config.json"
SITE = "https://23louis23.github.io/comparateur/"
EDGE = 1.30          # meilleure cote ≥ 2e meilleure × 1,30 (elle sort seule du lot)
MIN_BOOKS = 3        # au moins 3 bookmakers sur la même sélection
MAX_ODDS = 4.0       # au-delà, les écarts entre bookmakers sont normaux
BIG = 2.5            # énorme erreur (tous sports) : au moins 2,5 fois la cote des autres, sans plafond et dès 2 bookmakers…
BIG_REF = 6.0        # … si ailleurs la cote ne dépasse pas 6 (entre 15 et 40 sur un outsider, l'écart est normal)
FRESH_MIN = 20       # seules les cotes lues en direct depuis moins de 20 min comptent (Betclic : relu toutes les 15 min)
REPEAT_HOURS = 24    # une même alerte part au plus une fois par 24 h, même si la ligne ou la cote bouge entre-temps
MAX_PUSH = 5         # au-delà, un seul message récapitulatif
BOOK_NAMES = {"unibet": "Unibet", "winamax": "Winamax", "pmu": "PMU", "betclic": "Betclic", "pokerstars": "PokerStars", "bet365": "bet365",
              "netbet": "NetBet"}


def config():
    cfg = {}
    try:
        cfg = json.loads(CONFIG.read_text("utf-8"))
    except (OSError, ValueError):
        pass
    if not cfg.get("ntfy_topic"):
        cfg["ntfy_topic"] = "coteradar-" + secrets.token_hex(8)
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps(cfg, indent=1))
    return cfg


def push(title, message, tags="basketball", priority=4):
    body = {"topic": config()["ntfy_topic"], "title": title, "message": message,
            "tags": [tags], "priority": priority, "click": SITE}
    req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15):
        pass


def subject(key):
    """NBA (« match|joueur|catégorie|sorte+ligne ») : clé sans la ligne ni le palier, car « Plus 22,5 » puis
    « Plus 23,5 » sur le même joueur, c'est la même alerte."""
    *head, kind = key.split("|")
    return "|".join(head + [kind if kind in ("l5", "gap") else kind.rstrip("0123456789.")])


def subject_eu(key):
    """Europe et rugby (« domicile|extérieur|date|sélection ») : sélection sans ses nombres (ligne, palier)."""
    parts = key.split("|")
    return "|".join(parts[:3] + [p for p in parts[3:] if not re.fullmatch(r"[-+]?\d+(\.\d+)?", p)])


def recent_subjects(sent, subj):
    """Range la mémoire des envois par alerte (clé sans ligne, en gardant l'envoi le plus récent).
    → alertes déjà parties depuis moins de REPEAT_HOURS : on ne les renvoie pas."""
    for k in list(sent):
        s = subj(k)
        if s != k:
            v = sent.pop(k)
            if s not in sent or sent[s]["t"] < v["t"]:
                sent[s] = v
    limit = now() - timedelta(hours=REPEAT_HOURS)
    return {k for k, v in sent.items() if datetime.fromisoformat(v["t"].replace("Z", "+00:00")) > limit}


def fresh_books(g, local):
    limit = now() - timedelta(minutes=FRESH_MIN)
    return {b for b, t in (g.get("updated") or {}).items()
            if b in local and datetime.fromisoformat(t[:-1] + "+00:00") > limit}


def big_error(best, second, edge=BIG, ref=BIG_REF):
    """Énorme erreur : marqueur d'essai à 20 chez l'un, 2,25 chez les autres (Hulleu, Winamax, 27/12/2026)."""
    return second <= ref and best >= second * edge


def outlier(odds):
    """{book: cote} → (book, cote, 2e meilleure cote) si un bookmaker sort nettement du lot."""
    if len(odds) < 2:
        return None
    book, best = max(odds.items(), key=lambda kv: kv[1])
    second = max(o for b, o in odds.items() if b != book)
    if big_error(best, second) or (len(odds) >= MIN_BOOKS and best <= MAX_ODDS and best >= second * EDGE):
        return book, best, second
    return None


def odds_fr(x):
    return ("%.2f" % x).replace(".", ",")


def find(games, labels, local):
    """Liste de dicts : kind, key, player, cat (catégorie), short (« 6+ »), long (détail), hit, odds, match."""
    found = []
    for g in games:
        start = datetime.fromisoformat(g["date"][:-1] + "+00:00")
        if start < now():
            continue
        ok = fresh_books(g, local)
        match = "%s @ %s, %s" % (g["away"].split()[-1], g["home"].split()[-1], start.astimezone().strftime("%H:%M"))
        for p in g["players"]:
            for stat, cuts in (p.get("stats") or {}).items():
                cat = labels.get(stat, stat)
                for cut, cell in cuts.items():
                    odds = {b: o for b, o in cell["o"].items() if b in ok and b not in cell.get("f", [])}
                    hit = outlier(odds)
                    if hit:
                        yes = stat in ("dd", "td")
                        found.append(dict(kind="cote", key=(g["id"], p["id"], stat, "c" + cut), player=p["name"], cat=cat,
                                          short="Oui" if yes else cut + "+",
                                          long="réalise un %s" % cat.lower() if yes else "palier %s ou plus" % cut,
                                          hit=hit, odds=odds, all=cell["o"], match=match, g=g, p=p))
            for stat, lines in (p.get("lines") or {}).items():
                cat = labels.get(stat, stat)
                for line, sides in lines.items():
                    over = {b: o for b, o in sides.get("over", {}).items() if b in ok}
                    under = {b: o for b, o in sides.get("under", {}).items() if b in ok}
                    for side, odds, word in (("over", over, "Plus"), ("under", under, "Moins")):
                        hit = outlier(odds)
                        if hit:
                            found.append(dict(kind="cote", key=(g["id"], p["id"], stat, side + line), player=p["name"], cat=cat,
                                              short="%s %s" % (word, line.replace(".", ",")),
                                              long="ligne %s de %s" % (word, line.replace(".", ",")),
                                              hit=hit, odds=odds, all=sides.get(side, {}), match=match, g=g, p=p))
                    if over and under:
                        bo, o = max(over.items(), key=lambda kv: kv[1])
                        bu, u = max(under.items(), key=lambda kv: kv[1])
                        if bo != bu and 1 / o + 1 / u < 1:
                            gain = (1 / (1 / o + 1 / u) - 1) * 100
                            found.append(dict(kind="surebet", key=(g["id"], p["id"], stat, "sb" + line), player=p["name"], cat=cat,
                                              short=line.replace(".", ","), long="ligne %s" % line.replace(".", ","),
                                              hit=(bo, o, bu, u, gain), odds=None, match=match))
    return found


# Écart ligne / moyenne des 5 derniers matchs
L5_REL = 0.30                     # moyenne ≥ 30 % au-dessus ou en dessous de la ligne…
L5_ABS = {"pts": 5, "reb": 2.5, "ast": 2.5, "3pt": 1.5, "pra": 6, "pr": 5, "pa": 5, "ra": 3}  # …et au moins cet écart
L5_MIN_GAMES = 3
L5_MAX_PREV = 2   # au moins 3 des 5 matchs doivent venir de la saison en cours (rôles qui changent d'une saison à l'autre)
L5_IDX = {"pts": [0], "reb": [1], "ast": [2], "3pt": [3], "pra": [0, 1, 2], "pr": [0, 1], "pa": [0, 2], "ra": [1, 2]}


def l5_values(l5, stat):
    return [sum(row[i] for i in L5_IDX[stat]) for row in l5["g"]]


def find_l5(games, labels, local):
    found = []
    for g in games:
        start = datetime.fromisoformat(g["date"][:-1] + "+00:00")
        if start < now():
            continue
        ok = fresh_books(g, local)
        match = "%s @ %s, %s" % (g["away"].split()[-1], g["home"].split()[-1], start.astimezone().strftime("%H:%M"))
        for p in g["players"]:
            l5 = p.get("l5")
            if not l5 or l5.get("n", 0) < L5_MIN_GAMES or l5.get("prev", 0) > L5_MAX_PREV or p.get("inj") in ("Out", "OFS", "Doubt"):
                continue
            for stat, lines in (p.get("lines") or {}).items():
                if stat not in L5_ABS:
                    continue
                # ligne principale : celle proposée par le plus de bookmakers frais
                def books(l):
                    return {b for side in ("over", "under") for b in lines[l].get(side, {}) if b in ok}
                cands = [l for l in lines if books(l)]
                if not cands:
                    continue
                line = max(cands, key=lambda l: (len(books(l)), -abs(float(l) - sum(l5_values(l5, stat)) / l5["n"])))
                vals = l5_values(l5, stat)
                avg, ln = sum(vals) / len(vals), float(line)
                if abs(avg - ln) >= L5_ABS[stat] and abs(avg - ln) >= L5_REL * ln:
                    over = {b: o for b, o in lines[line].get("over", {}).items() if b in ok}
                    under = {b: o for b, o in lines[line].get("under", {}).items() if b in ok}
                    found.append(dict(kind="l5", key=(g["id"], p["id"], stat, "l5"), player=p["name"],
                                      cat=labels.get(stat, stat), line=line, avg=avg, vals=vals, prev=l5.get("prev", 0),
                                      over=max(over.items(), key=lambda kv: kv[1]) if over else None,
                                      under=max(under.items(), key=lambda kv: kv[1]) if under else None, match=match))
    return found


def fmt1(x):
    return ("%.1f" % x).replace(".", ",").replace(",0", "")


# Écart de ligne entre bookmakers sur un même joueur
GAP_BALANCE = 0.35  # une ligne ne compte que si Plus et Moins sont proches chez ce bookmaker (ex. 1,75 / 1,95)
GAP_MIN = {"pts": 3, "pra": 3, "pa": 3, "pr": 3, "reb": 2, "ast": 2, "ra": 2, "3pt": 2, "stl": 2, "blk": 1, "sb": 1, "tov": 1}


def balanced_by_book(lines, ok):
    """{bookmaker: (ligne, cote Plus, cote Moins)} : pour chacun, la ligne où Plus et Moins sont les plus proches."""
    out = {}
    for line, sides in lines.items():
        for b, o in sides.get("over", {}).items():
            u = sides.get("under", {}).get(b)
            if b not in ok or u is None:
                continue
            if b not in out or abs(o - u) < abs(out[b][1] - out[b][2]):
                out[b] = (float(line), o, u)
    return {b: v for b, v in out.items() if abs(v[1] - v[2]) <= GAP_BALANCE}


def find_line_gaps(games, labels, local):
    found = []
    for g in games:
        start = datetime.fromisoformat(g["date"][:-1] + "+00:00")
        if start < now():
            continue
        ok = fresh_books(g, local)
        match = "%s @ %s, %s" % (g["away"].split()[-1], g["home"].split()[-1], start.astimezone().strftime("%H:%M"))
        for p in g["players"]:
            if p.get("inj") in ("Out", "OFS", "Doubt"):
                continue
            for stat, lines in (p.get("lines") or {}).items():
                if stat not in GAP_MIN:
                    continue
                bb = balanced_by_book(lines, ok)
                if len(bb) < 2:
                    continue
                lo_b = min(bb, key=lambda b: bb[b][0])
                hi_b = max(bb, key=lambda b: bb[b][0])
                gap = bb[hi_b][0] - bb[lo_b][0]
                if gap >= GAP_MIN[stat]:
                    found.append(dict(key=(g["id"], p["id"], stat, "gap"), player=p["name"], cat=labels.get(stat, stat),
                                      gap=gap, lo=(lo_b,) + bb[lo_b], hi=(hi_b,) + bb[hi_b], all=bb, match=match, g=g, p=p, ok=ok))
    return found


def gap_entries(games, labels, local):
    """Écarts de ligne en cours, pour la page « Écarts » du site : toutes les lignes de chaque bookmaker qui propose
    la stat ({ligne: [cote Plus, cote Moins]}), sa ligne à l'équilibre (« main ») et le lien vers le match. Les
    bookmakers qui n'ont pas servi à la comparaison (cotes lues il y a plus de FRESH_MIN min) sont marqués « old »."""
    out = []
    for f in find_line_gaps(games, labels, local):
        g, p, stat = f["g"], f["p"], f["key"][2]
        books = {}
        for line, sides in p["lines"][stat].items():
            for b in set(sides.get("over", {})) | set(sides.get("under", {})):
                books.setdefault(b, {"lines": {}, "url": (g.get("links") or {}).get(b)})["lines"][line] = \
                    [sides.get("over", {}).get(b), sides.get("under", {}).get(b)]
        every = set(books)
        for b, (line, _, _) in {**balanced_by_book(p["lines"][stat], every), **f["all"]}.items():
            books[b]["main"] = next(l for l in books[b]["lines"] if float(l) == line)
        for b in every - f["ok"]:
            books[b]["old"] = True
        out.append({"id": "|".join(f["key"]), "kind": "prop", "game": g["id"], "player": p["id"], "name": p["name"],
                    "stat": stat, "cat": f["cat"], "start": g["date"], "home": g["home"], "away": g["away"],
                    "gap": f["gap"], "lo": f["lo"][0], "hi": f["hi"][0], "books": books})
    return out


def odds_entries(games, labels, local):
    """Cotes anormales en cours sur les joueurs (un bookmaker nettement au-dessus des autres), pour la page
    « Écarts » du site : la cote de chaque bookmaker qui propose la sélection, et le lien vers le match. Celles qui
    n'ont pas servi à la comparaison (lues il y a plus de FRESH_MIN min, ou anciennes cotes OddsPapi) sont « old »."""
    out = []
    for f in find(games, labels, local):
        if f["kind"] != "cote":
            continue
        g, p = f["g"], f["p"]
        out.append({"id": "|".join(f["key"]), "kind": "odds", "game": g["id"], "player": p["id"], "name": p["name"],
                    "stat": f["key"][2], "cat": f["cat"], "sel": f["short"], "start": g["date"], "home": g["home"], "away": g["away"],
                    "best": f["hit"][0], "books": {b: dict({"odds": o, "url": (g.get("links") or {}).get(b)}, **({} if b in f["odds"] else {"old": True}))
                                                   for b, o in f["all"].items()}})
    return out


def run(games, labels, local, st):
    """Détecte, déduplique et envoie. st : état persistant (dict)."""
    sent = st.setdefault("alerts", {})
    limit = now() - timedelta(days=2)
    for k in [k for k, v in sent.items() if datetime.fromisoformat(v["t"][:-1] + "+00:00") < limit]:
        del sent[k]
    recent = recent_subjects(sent, subject)
    todo = []
    for f in find_l5(games, labels, local):  # écart ligne / moyenne des 5 derniers matchs
        k = subject("|".join(f["key"]))
        if k in recent:
            continue
        sent[k] = {"v": float(f["line"]), "t": iso(now())}
        line = f["line"].replace(".", ",")
        side = "au-dessus" if f["avg"] > float(f["line"]) else "en dessous"
        best = lambda x: "%s %s" % (BOOK_NAMES.get(x[0], x[0]), odds_fr(x[1])) if x else "–"
        title = "📊 %s · %s %s · moyenne %s" % (f["player"], f["cat"], line, fmt1(f["avg"]))
        msg = "Ligne : %s · Moyenne 5 derniers matchs : %s (%s de la ligne)\n5 derniers : %s%s\nMeilleur Plus : %s · Meilleur Moins : %s\nMatch : %s" % (
            line, fmt1(f["avg"]), side, " · ".join(fmt1(v) for v in f["vals"]),
            " (dont %d de la saison passée)" % f["prev"] if f["prev"] else "", best(f["over"]), best(f["under"]), f["match"])
        todo.append((title, msg, "bar_chart", "%s · %s %s : moyenne %s" % (f["player"], f["cat"], line, fmt1(f["avg"]))))
    for f in find_line_gaps(games, labels, local):  # écart de ligne entre bookmakers
        k = subject("|".join(f["key"]))
        if k in recent:
            continue
        sent[k] = {"v": f["gap"], "t": iso(now())}
        lo_b, lo, lo_o, lo_u = f["lo"]
        hi_b, hi, hi_o, hi_u = f["hi"]
        name = lambda b: BOOK_NAMES.get(b, b)
        ln = lambda x: ("%g" % x).replace(".", ",")
        title = "📏 %s · %s · écart de ligne %s" % (f["player"], f["cat"], ln(f["gap"]))
        msg = "Plus de %s chez %s : %s\nMoins de %s chez %s : %s\nToutes les lignes : %s\nMatch : %s" % (
            ln(lo), name(lo_b), odds_fr(lo_o), ln(hi), name(hi_b), odds_fr(hi_u),
            " · ".join("%s %s" % (name(b), ln(v[0])) for b, v in sorted(f["all"].items(), key=lambda kv: kv[1][0])), f["match"])
        todo.append((title, msg, "straight_ruler", "%s · %s : %s %s / %s %s" % (f["player"], f["cat"], name(lo_b), ln(lo), name(hi_b), ln(hi))))
    for f in find(games, labels, local):
        k = subject("|".join(f["key"]))
        if k in recent:
            continue
        sent[k] = {"v": f["hit"][1] if f["kind"] == "cote" else f["hit"][4], "t": iso(now())}
        if f["kind"] == "cote":
            book, best, second = f["hit"]
            name = BOOK_NAMES.get(book, book)
            rest = " · ".join("%s %s" % (BOOK_NAMES.get(b, b), odds_fr(o)) for b, o in sorted(f["odds"].items(), key=lambda kv: -kv[1]) if b != book)
            title = "⚠️ %s · %s · %s %s" % (name, f["player"], f["cat"], f["short"])
            msg = "%s : %s\nCatégorie : %s, %s\nAutres bookmakers : %s\nMatch : %s" % (
                name, odds_fr(best), f["cat"], f["long"], rest, f["match"])
            line = "%s · %s · %s %s : %s" % (name, f["player"], f["cat"], f["short"], odds_fr(best))
            todo.append((title, msg, "rotating_light", line))
        else:
            bo, o, bu, u, gain = f["hit"]
            title = "💰 Surebet +%s %% · %s · %s %s" % (("%.1f" % gain).replace(".", ","), f["player"], f["cat"], f["short"])
            msg = "Plus de %s chez %s : %s\nMoins de %s chez %s : %s\nCatégorie : %s, %s\nMatch : %s" % (
                f["short"], BOOK_NAMES.get(bo, bo), odds_fr(o), f["short"], BOOK_NAMES.get(bu, bu), odds_fr(u), f["cat"], f["long"], f["match"])
            line = "Surebet · %s · %s %s : Plus %s %s / Moins %s %s" % (
                f["player"], f["cat"], f["short"], BOOK_NAMES.get(bo, bo), odds_fr(o), BOOK_NAMES.get(bu, bu), odds_fr(u))
            todo.append((title, msg, "moneybag", line))
    if not todo:
        return 0
    if len(todo) > MAX_PUSH:
        push("%d alertes CoteRadar" % len(todo), "\n".join("• " + line for _, _, _, line in todo[:20]), "rotating_light")
    else:
        for title, msg, tag, _ in todo:
            push(title, msg, tag)
    return len(todo)


# ------------------------------------------------------------------ handicaps et totaux : surebets et énormes erreurs
SURE_MIN = 0.01   # surebet : au moins 1 % de gain garanti, quel que soit le score
HUGE = 2.0        # hors surebet, un handicap ou un total n'alerte que si un site paie au moins 2 fois la cote des autres…
HUGE_MAX = 6.0    # …sur une cote jusqu'à 6


def total_leg(market, line, side):
    """Un total vu comme un handicap : « Plus de L » gagne si le total dépasse L, comme « home » à -L sur l'écart
    total - 0 ; « Moins de L » comme « away » à +L. Plus de L1 et Moins de L2 couvrent tout si L2 > L1."""
    return (market, "home", 0.0 - line, 2) if side == "over" else (market, "away", line, 2)


def surebets(odds, leg):
    """Surebets sur les handicaps et les totaux d'un match, entre bookmakers différents.
    odds : {clé: {bookmaker: cote}}, clés vues du même côté chez tous les bookmakers ;
    leg(clé) → (marché, côté « home »/« away », ligne de ce côté, 2) pour un handicap à 2 issues,
               (marché, issue « home »/« draw »/« away », ligne de « home », 3) pour un handicap à 3 issues, sinon None.
    À 2 issues, « home » à h1 chez un site et « away » à h2 chez un autre couvrent tous les scores si h1 + h2 > 0
    (ou = 0 avec des demi-points : pas de remboursement possible) ; à 3 issues, il faut les 3 issues à la même ligne.
    → {marché: (gain, [(clé, bookmaker, cote), …])} : la meilleure combinaison de chaque marché (gain ≥ SURE_MIN)."""
    two, three = {}, {}
    for key, by in odds.items():
        x = leg(key)
        if not x:
            continue
        market, side, line, ways = x
        if (line * 2) % 1:  # quarts de point (handicap asiatique partagé) : pas pris en compte
            continue
        for b, o in by.items():
            if o and o > 1:
                if ways == 2:
                    two.setdefault(market, {}).setdefault(side, []).append((line, b, o, key))
                else:
                    three.setdefault(market, {}).setdefault(line, {}).setdefault(side, []).append((o, b, key))
    best = {}

    def keep(market, legs):
        gain = 1 / sum(1 / o for _, _, o in legs) - 1
        if gain >= SURE_MIN and (market not in best or gain > best[market][0]):
            best[market] = (gain, legs)

    for market, sides in two.items():
        for h1, b1, o1, k1 in sides.get("home", []):
            for h2, b2, o2, k2 in sides.get("away", []):
                if b1 != b2 and (h1 + h2 > 0 or (h1 + h2 == 0 and h2 % 1)):
                    keep(market, [(k1, b1, o1), (k2, b2, o2)])
    for market, lines in three.items():
        for line, outs in lines.items():
            if len(outs) == 3:
                legs = [(k, b, o) for o, b, k in (max(v) for v in outs.values())]
                if len({b for _, b, _ in legs}) > 1:
                    keep(market, legs)
    return best


def stakes(legs, total=100):
    """Répartition de « total » euros entre les paris d'un surebet (mise ∝ 1 / cote, au centime)
    → ([mise de chaque pari], somme récupérée au minimum)."""
    inv = [1 / o for _, _, o in legs]
    bets = [round(total * x / sum(inv), 2) for x in inv]
    return bets, min(m * o for m, (_, _, o) in zip(bets, legs))


def leg3(side, line, ref):
    """Issue d'un handicap à 3 issues (ligne de « home ») : « Lyon -1 », « Nul (Lyon -1) », « Lens +1 »."""
    sg = lambda x: ("+" if x > 0 else "") + ("%g" % x).replace(".", ",")
    if side == "draw":
        return "Nul (%s %s)" % (ref.home, sg(line))
    return "%s %s" % (ref.home, sg(line)) if side == "home" else "%s %s" % (ref.away, sg(0.0 - line))


def sure_lines(legs, what, names):
    """Message d'un surebet : un pari par ligne (sélection, site, cote, mise), puis ce qui revient au minimum."""
    bets, back = stakes(legs)
    rows = ["%s chez %s : %s → mise %s €" % (what(k), names[b], odds_fr(o), odds_fr(m)) for (k, b, o), m in zip(legs, bets)]
    rows.append("Pour %s € misés : au moins %s € récupérés, quel que soit le score" % (odds_fr(sum(bets)), odds_fr(back)))
    return rows


def sure_entry(gain, legs, what, url, odds=None):
    """Champs d'un surebet pour la page « Écarts » (url(bookmaker) → page du match chez lui). odds : {clé: {bookmaker:
    cote}} du match, pour montrer sous chaque pari la cote des autres bookmakers qui le proposent."""
    bets, back = stakes(legs)
    others = lambda k, b: [{"book": x, "odds": o, "url": url(x)} for x, o in sorted((odds or {}).get(k, {}).items(), key=lambda kv: -kv[1]) if x != b]
    return {"kind": "sure", "cat": "Surebet", "gain": round(gain * 100, 1), "gap": round(gain * 100, 1),
            "stake": round(sum(bets), 2), "back": round(back, 2),
            "legs": [{"book": b, "sel": what(k), "odds": o, "stake": m, "url": url(b), "others": others(k, b)}
                     for (k, b, o), m in zip(legs, bets)]}
