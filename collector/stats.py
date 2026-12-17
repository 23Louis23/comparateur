"""Moyennes des 5 derniers matchs (ESPN, API publique du site espn.com).

- effectifs : site.api.espn.com/.../teams/{équipe}/roster → identifiant ESPN de chaque joueur
- journal   : site.web.api.espn.com/.../athletes/{id}/gamelog?season=AAAA → stats match par match
- scores    : site.api.espn.com/.../scoreboard?dates=AAAAMMJJ → dès qu'une équipe a fini un match, ses joueurs sont
              relus (sinon toutes les 6 h), et encore à chaque passage tant qu'ESPN n'a pas ajouté ce match au journal

Les 5 derniers matchs officiels (saison régulière + playoffs, sans la pré-saison) ; en début de
saison, complétés par la fin de la saison précédente."""
import json
from datetime import datetime, timedelta

from common import get, iso, norm_name, now

ROSTER = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/%s/roster"
GAMELOG = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/%s/gamelog?season=%d"
ESPN_TEAM = {"ATL": "atl", "BOS": "bos", "BKN": "bkn", "CHA": "cha", "CHI": "chi", "CLE": "cle", "DAL": "dal",
             "DEN": "den", "DET": "det", "GSW": "gs", "HOU": "hou", "IND": "ind", "LAC": "lac", "LAL": "lal",
             "MEM": "mem", "MIA": "mia", "MIL": "mil", "MIN": "min", "NOP": "no", "NYK": "ny", "OKC": "okc",
             "ORL": "orl", "PHI": "phi", "PHX": "phx", "POR": "por", "SAC": "sac", "SAS": "sa", "TOR": "tor",
             "UTA": "utah", "WAS": "wsh"}
COLS = ["pts", "reb", "ast", "3pt", "stl", "blk", "tov", "min", "fgm", "fga", "ftm", "fta", "3pa"]  # ordre des valeurs stockées par match
SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=%s"
ROSTER_HOURS = 24
PLAYER_HOURS = 6
WAIT_HOURS = 6  # après le coup d'envoi : tant qu'ESPN n'a pas mis le match dans le journal, on le relit à chaque passage
MAX_PER_RUN = 150  # journaux lus par passage (le reste au passage suivant)


def season_year(d=None):
    d = d or now()
    return d.year + 1 if d.month >= 9 else d.year  # saison 2026-27 → 2027 chez ESPN


def finished():
    """Dernier match terminé de chaque équipe, d'après les tableaux de scores ESPN d'hier et d'aujourd'hui (dates
    américaines) → {abbr: (id ESPN du match, coup d'envoi ISO UTC)}."""
    by_espn = {v.upper(): k for k, v in ESPN_TEAM.items()}
    us = now() - timedelta(hours=5)
    out = {}
    for day in (us - timedelta(days=1), us):
        for e in json.loads(get(SCOREBOARD % day.strftime("%Y%m%d"))).get("events") or []:
            c = (e.get("competitions") or [{}])[0]
            if not ((c.get("status") or {}).get("type") or {}).get("completed"):
                continue
            for t in c.get("competitors") or []:
                abbr = by_espn.get(((t.get("team") or {}).get("abbreviation") or "").upper())
                if abbr and e.get("date", "") > out.get(abbr, ("", ""))[1]:
                    out[abbr] = (e["id"], e["date"])
    return out


def roster(abbr):
    data = json.loads(get(ROSTER % ESPN_TEAM[abbr]))
    return [(a["id"], a.get("fullName") or a.get("displayName")) for a in data.get("athletes", []) if a.get("id")]


def gamelog(pid, season):
    """→ [(date ISO, label saison, [valeurs dans l'ordre de COLS])] du plus récent au plus ancien."""
    d = json.loads(get(GAMELOG % (pid, season)))
    names = d.get("names") or []
    idx = {n: i for i, n in enumerate(names)}
    events = d.get("events") or {}
    out = []
    for st in d.get("seasonTypes") or []:
        label = st.get("displayName") or ""
        if "Preseason" in label:
            continue
        for cat in st.get("categories") or []:
            for e in cat.get("events") or []:
                s = e.get("stats") or []
                try:
                    mins = float(s[idx["minutes"]])
                except (KeyError, ValueError, IndexError):
                    continue
                if mins <= 0:
                    continue  # n'a pas joué

                def num(name):
                    v = s[idx[name]]
                    return float(v.split("-")[0]) if "-" in v else float(v)
                row = [num("points"), num("totalRebounds"), num("assists"),
                       num("threePointFieldGoalsMade-threePointFieldGoalsAttempted"),
                       num("steals"), num("blocks"), num("turnovers"), mins,
                       *map(float, s[idx["fieldGoalsMade-fieldGoalsAttempted"]].split("-")),
                       *map(float, s[idx["freeThrowsMade-freeThrowsAttempted"]].split("-")),
                       float(s[idx["threePointFieldGoalsMade-threePointFieldGoalsAttempted"]].split("-")[1])]
                date = (events.get(e.get("eventId")) or {}).get("gameDate", "")
                out.append((date, label.split(" ")[0], row))
    return sorted(out, key=lambda x: x[0], reverse=True)


def last5(pid):
    cur = season_year()
    games = gamelog(pid, cur)
    played = len(games)  # rang du dernier match dans la saison : sert à retrouver ses xA (xa.py)
    if len(games) < 5:
        games += gamelog(pid, cur - 1)
    games = games[:5]
    label = "%d-%02d" % (cur - 1, cur % 100)  # « 2026-27 »
    return {"n": len(games), "sn": played, "prev": sum(1 for g in games if g[1] != label),
            "seasons": sorted({g[1] for g in games}), "dates": [g[0][:10] for g in games], "g": [g[2] for g in games]}


def run(published, cache):
    """published : dernier nba.json ; cache : dict persistant {rosters, players}. Met le cache à jour."""
    from teams import team
    rosters = cache.setdefault("rosters", {})
    players = cache.setdefault("players", {})
    wanted = {}  # nom normalisé → (abbr équipe candidate,)
    for g in published.get("games", []):
        start = datetime.fromisoformat(g["date"].replace("Z", "+00:00"))
        if start < now() - timedelta(hours=6):
            continue
        teams_ = [t[0] for t in (team(g["home"]), team(g["away"])) if t]
        for p in g.get("players", []):
            wanted.setdefault(p["id"], set()).update(teams_)
    abbrs = sorted({a for v in wanted.values() for a in v})
    for abbr in abbrs:  # effectifs : une fois par jour
        r = rosters.get(abbr)
        if not r or now() - datetime.fromisoformat(r["at"][:-1] + "+00:00") > timedelta(hours=ROSTER_HOURS):
            rosters[abbr] = {"at": iso(now()), "players": roster(abbr)}
    ids = {}
    for abbr in abbrs:
        for pid, name in rosters[abbr]["players"]:
            ids[norm_name(name)] = (pid, abbr, name)
    try:
        ended = finished()
    except Exception:  # noqa: BLE001 — sans tableau de scores, on garde le rythme normal (toutes les 6 h)
        ended = {}

    def after_game(key):
        """Son équipe a fini un match depuis la dernière lecture : il faut relire tout de suite."""
        game = ended.get(ids[key][1]) if key in ids else None
        return bool(game) and (players.get(key) or {}).get("seen") != game[0]

    done = 0
    for key in sorted(wanted, key=lambda k: (not after_game(k), players.get(k, {}).get("at", ""))):  # après match, puis les plus anciens
        if key not in ids or done >= MAX_PER_RUN:
            continue
        pid, abbr, name = ids[key]
        old = players.get(key)
        if old and old.get("id") == pid and not after_game(key) \
                and now() - datetime.fromisoformat(old["at"][:-1] + "+00:00") < timedelta(hours=PLAYER_HOURS):
            continue
        try:
            new = {"id": pid, "team": abbr, "name": name, "at": iso(now()), **last5(pid)}
            game = ended.get(abbr)
            seen = (old or {}).get("seen")
            if game:  # match noté comme lu s'il est dans le journal, ou si le joueur n'a sans doute pas joué
                kickoff = datetime.fromisoformat(game[1].replace("Z", "+00:00"))
                if new["dates"][:1] == [game[1][:10]] or now() - kickoff > timedelta(hours=WAIT_HOURS):
                    seen = game[0]
            players[key] = {**new, "seen": seen} if seen else new
        except Exception:  # noqa: BLE001 — un joueur raté sera repris au passage suivant
            pass
        done += 1
    return done
