#!/usr/bin/env python3
"""
scripts/pipeline/extractors/sportsApiClient.py
─────────────────────────────────────────────────────────────
Client HTTP haute performance, résilient et multithreadé pour
l'ingestion des flux sportifs (FotMob primaire + ESPN Public API fallback).

Fonctionnalités clés :
- Token Bucket Rate Limiter (adaptatif, max 8-10 req/s)
- Détection rapide des blocages 403/Turnstile sur FotMob et bascule automatique
  vers l'API publique ESPN Soccer (zéro CAPTCHA, 8 compétitions 2026-2027)
- Conversion transparente des payloads ESPN vers le schéma canonique FotMob
  en préservant 100% des identifiants FOT_<id> existants
- Cache local déterministe (Data Lake Raw JSON) avec préservation des matchs finis
"""

import os
import sys
import re
import time
import json
import random
import threading
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

RAW_DATA_DIR = os.path.join(ROOT_DIR, "data", "raw")

# Configuration des 8 Compétitions Officielles
COMPETITIONS_CONFIG = {
    'FRA-L1': {'name': 'Ligue 1', 'id': 53, 'espn_slug': 'fra.1', 'country': 'FRA', 'flag': '🇫🇷'},
    'ENG-PL': {'name': 'Premier League', 'id': 47, 'espn_slug': 'eng.1', 'country': 'ENG', 'flag': '🇬🇧'},
    'ESP-LL': {'name': 'La Liga', 'id': 87, 'espn_slug': 'esp.1', 'country': 'ESP', 'flag': '🇪🇸'},
    'ITA-SA': {'name': 'Serie A', 'id': 55, 'espn_slug': 'ita.1', 'country': 'ITA', 'flag': '🇮🇹'},
    'GER-BL': {'name': 'Bundesliga', 'id': 54, 'espn_slug': 'ger.1', 'country': 'GER', 'flag': '🇩🇪'},
    'EUR-CL': {'name': 'Champions League', 'id': 42, 'espn_slug': 'uefa.champions', 'country': 'EUR', 'flag': '🇪🇺'},
    'EUR-EL': {'name': 'Europa League', 'id': 73, 'espn_slug': 'uefa.europa', 'country': 'EUR', 'flag': '🇪🇺'},
    'EUR-ECL': {'name': 'Conference League', 'id': 10216, 'espn_slug': 'uefa.europa.conf', 'country': 'EUR', 'flag': '🇪🇺'},
}

USER_AGENTS = [
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0',
]

ESPN_TEAM_ALIASES = {
    'paris saint germain': 'psg',
    'afc bournemouth': 'bournemouth',
    'brighton hove albion': 'brighton',
    'brighton and hove albion': 'brighton',
    'wolverhampton wanderers': 'wolverhampton',
    'tottenham hotspur': 'tottenham',
    'newcastle united': 'newcastle',
    'west ham united': 'west ham',
    'leeds united': 'leeds',
    'ipswich town': 'ipswich',
    'coventry city': 'coventry city',
    'hull city': 'hull city',
    'leicester city': 'leicester city',
    'internazionale': 'inter milan',
    'inter': 'inter milan',
    'milan': 'ac milan',
    'ac milan': 'ac milan',
    'as roma': 'as roma',
    'roma': 'as roma',
    'ss lazio': 'lazio',
    'ssc napoli': 'napoli',
    'acf fiorentina': 'fiorentina',
    'us lecce': 'lecce',
    'us sassuolo': 'sassuolo',
    'parma calcio 1913': 'parma',
    'como 1907': 'como',
    'genoa cfc': 'genoa',
    'torino fc': 'torino',
    'cagliari calcio': 'cagliari',
    'udinese calcio': 'udinese',
    'bologna fc 1909': 'bologna',
    '1 fc heidenheim 1846': 'heidenheim',
    '1 fc heidenheim': 'heidenheim',
    'heidenheim': 'heidenheim',
    'tsg hoffenheim': 'hoffenheim',
    'tsg 1899 hoffenheim': 'hoffenheim',
    '1 fsv mainz 05': 'mainz',
    'mainz 05': 'mainz',
    'borussia monchengladbach': 'monchengladbach',
    'b monchengladbach': 'monchengladbach',
    'sv werder bremen': 'werder bremen',
    'sc freiburg': 'freiburg',
    'vfb stuttgart': 'stuttgart',
    'fc st pauli': 'st pauli',
    'st pauli': 'st pauli',
    '1 fc union berlin': 'union berlin',
    '1 fc koln': 'koln',
    'fc koln': 'koln',
    'cologne': 'koln',
    'fc augsburg': 'augsburg',
    'fc bayern munchen': 'bayern munich',
    'bayern munich': 'bayern munich',
    'bayern munchen': 'bayern munich',
    'bayer 04 leverkusen': 'bayer leverkusen',
    'sv elversberg': 'elversberg',
    'sc paderborn 07': 'paderborn',
    'sc paderborn': 'paderborn',
    'fc schalke 04': 'schalke 04',
    'hamburger sv': 'hambourg sv',
    'hamburg sv': 'hambourg sv',
    'hambourg sv': 'hambourg sv',
    'f c kobenhavn': 'copenhagen',
    'fc kobenhavn': 'copenhagen',
    'inter d escaldes': 'inter club escaldes',
    'inter club d escaldes': 'inter club escaldes',
    'inter club escaldes': 'inter club escaldes',
    'sint truidense': 'saint truiden',
    'sint truiden': 'saint truiden',
    'st truiden': 'saint truiden',
    'saint truiden': 'saint truiden',
    'athletic club': 'athletic club',
    'athletic bilbao': 'athletic club',
    'atletico madrid': 'atletico madrid',
    'atletico de madrid': 'atletico madrid',
    'barcelona': 'fc barcelona',
    'fc barcelona': 'fc barcelona',
    'celta vigo': 'celta vigo',
    'rc celta': 'celta vigo',
    'deportivo alaves': 'alaves',
    'real betis': 'betis',
    'rcd mallorca': 'mallorca',
    'ca osasuna': 'osasuna',
    'sevilla fc': 'sevilla',
    'valencia cf': 'valencia',
    'villarreal cf': 'villarreal',
    'getafe cf': 'getafe',
    'girona fc': 'girona',
    'rcd espanyol': 'espanyol',
    'elche cf': 'elche',
    'levante ud': 'levante',
    'malaga cf': 'malaga',
    'deportivo la coruna': 'deportivo a coruna',
    'deportivo a coruna': 'deportivo a coruna',
    'racing santander': 'racing santander',
    'real racing club': 'racing santander',
    'olympique de marseille': 'marseille',
    'olympique lyonnais': 'lyon',
    'as monaco': 'monaco',
    'losc lille': 'lille',
    'rc lens': 'lens',
    'stade rennais': 'rennes',
    'ogc nice': 'nice',
    'rc strasbourg alsace': 'strasbourg',
    'rc strasbourg': 'strasbourg',
    'stade brestois 29': 'brest',
    'stade brestois': 'brest',
    'toulouse fc': 'toulouse',
    'aj auxerre': 'auxerre',
    'angers sco': 'angers',
    'le havre ac': 'le havre',
    'fc lorient': 'lorient',
    'estac troyes': 'troyes',
    'le mans fc': 'le mans',
    'paris fc': 'paris fc',
    'ajax amsterdam': 'ajax',
    'psv eindhoven': 'psv',
    'feyenoord rotterdam': 'feyenoord',
    'sporting cp': 'sporting cp',
    'sporting lisbon': 'sporting cp',
    'sl benfica': 'benfica',
    'fc porto': 'porto',
    'club brugge kv': 'club brugge',
    'royale union saint gilloise': 'union saint gilloise',
    'union st gilloise': 'union saint gilloise',
    'fc red bull salzburg': 'salzburg',
    'rb salzburg': 'salzburg',
    'crvena zvezda': 'red star belgrade',
    'fk crvena zvezda': 'red star belgrade',
    'red star belgrade': 'red star belgrade',
    'fc copenhagen': 'copenhagen',
    'fc kobenhavn': 'copenhagen',
    'bodo glimt': 'bodo glimt',
    'fk bodo glimt': 'bodo glimt',
    'olympiacos piraeus': 'olympiacos',
    'olympiakos': 'olympiacos',
    'shakhtar donetsk': 'shakhtar donetsk',
    'dinamo zagreb': 'dinamo zagreb',
    'slavia prague': 'slavia prague',
    'sk slavia praha': 'slavia prague',
    'sparta prague': 'sparta prague',
    'ac sparta praha': 'sparta prague',
    'ferencvaros': 'ferencvaros',
    'ferencvarosi tc': 'ferencvaros',
    'viktoria plzen': 'viktoria plzen',
    'fc viktoria plzen': 'viktoria plzen',
    'besiktas jk': 'besiktas',
    'galatasaray sk': 'galatasaray',
    'fenerbahce sk': 'fenerbahce',
    'celtic fc': 'celtic',
    'rangers fc': 'rangers',
    'rsc anderlecht': 'anderlecht',
    'kaa gent': 'gent',
    'az alkmaar': 'az alkmaar',
    'fc twente': 'twente',
    'fc midtjylland': 'midtjylland',
    'aek athens': 'aek athens',
    'paok salonika': 'paok',
    'paok thessaloniki': 'paok',
    'panathinaikos': 'panathinaikos',
    'young boys': 'young boys',
    'bsc young boys': 'young boys',
    'fc basel': 'basel',
    'sturm graz': 'sturm graz',
    'sk sturm graz': 'sturm graz',
    'lask linz': 'lask',
    'slovan bratislava': 'slovan bratislava',
    'lech poznan': 'lech poznan',
    'legia warsaw': 'legia warsaw',
    'jagiellonia bialystok': 'jagiellonia bialystok',
    'nk celje': 'nk celje',
    'pafos fc': 'pafos',
    'omonia nicosia': 'omonia nicosia',
    'apoel nicosia': 'apoel',
    'heart of midlothian': 'heart of midlothian',
    'hearts': 'heart of midlothian',
    'sc braga': 'braga',
    'vitoria guimaraes': 'vitoria guimaraes',
    'ararat armenia': 'ararat armenia',
    'fc ararat armenia': 'ararat armenia',
}


def _norm_team_key(raw: str) -> str:
    if not raw:
        return ""
    replacements = {
        'ø': 'o', 'Ø': 'o', 'æ': 'ae', 'Æ': 'ae', 'œ': 'oe', 'Œ': 'oe',
        'ß': 'ss', 'ð': 'd', 'Ð': 'd', 'þ': 'th', 'Þ': 'th', 'ł': 'l', 'Ł': 'l',
    }
    s = str(raw)
    for k, v in replacements.items():
        s = s.replace(k, v)
    s = unicodedata.normalize('NFKD', s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-zA-Z0-9\s]", " ", s.lower())
    s = re.sub(r"\bst\b", "saint", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in ESPN_TEAM_ALIASES:
        return ESPN_TEAM_ALIASES[s]
    s_strip = re.sub(r"^(fc|cf|sc|rc|ac|as|sk|fk|sv|us|ss|afc|rcd|ca|vfb|vfl|tsg|fsv|rsc|kaa|bsc|nk|kf|ogc|aj)\s+", "", s)
    s_strip = re.sub(r"\s+(fc|cf|sc|rc|ac|as|sk|fk|tc|jk|kv|ud|sco|aif|cfc|04|05|07|29|1846|1899|1907|1909|1913)$", "", s_strip).strip()
    if s_strip in ESPN_TEAM_ALIASES:
        return ESPN_TEAM_ALIASES[s_strip]
    return s_strip or s


def _teams_match(name_a: str, name_b: str) -> bool:
    ka = _norm_team_key(name_a)
    kb = _norm_team_key(name_b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    if len(ka) >= 4 and len(kb) >= 4 and (ka in kb or kb in ka):
        return True
    ta = set(w for w in ka.split() if len(w) >= 3)
    tb = set(w for w in kb.split() if len(w) >= 3)
    if ta and tb and (ta == tb or (len(ta) == 1 and ta.issubset(tb)) or (len(tb) == 1 and tb.issubset(ta))):
        return True
    return False


def _parse_espn_clock(clock_str: str) -> tuple[int, int]:
    """Convertit '90'+3'' ou '45'+2'' ou '67'' en (minute, overloadTime)."""
    if not clock_str:
        return (0, 0)
    s = str(clock_str).replace("'", "").strip()
    if "+" in s:
        parts = s.split("+", 1)
        try:
            return (int(re.sub(r"[^\d]", "", parts[0]) or 0), int(re.sub(r"[^\d]", "", parts[1]) or 0))
        except Exception:
            return (0, 0)
    try:
        return (int(re.sub(r"[^\d]", "", s) or 0), 0)
    except Exception:
        return (0, 0)


def _espn_pos_to_fotmob_usual_pos(pos_abbr: str) -> int:
    p = (pos_abbr or "").upper()
    if p in ("G", "GK"):
        return 0
    if any(k in p for k in ("D", "B", "CB", "LB", "RB", "WB", "SW")):
        return 1
    if any(k in p for k in ("F", "FW", "ST", "CF", "LW", "RW", "W", "A")):
        return 3
    return 2


def _convert_espn_summary_to_fotmob(summary: dict, fotmob_id: str, existing_cached: dict = None) -> dict:
    """Convertit un payload ESPN /summary en payload compatible FotMob matchDetails."""
    header_comp = (summary.get("header") or {}).get("competitions", [{}])[0]
    competitors = header_comp.get("competitors") or []
    home_comp = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0] if competitors else {})
    away_comp = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1] if len(competitors) > 1 else {})

    home_team_id_espn = str((home_comp.get("team") or {}).get("id") or "")
    away_team_id_espn = str((away_comp.get("team") or {}).get("id") or "")
    home_name = (home_comp.get("team") or {}).get("displayName") or ""
    away_name = (away_comp.get("team") or {}).get("displayName") or ""

    status_type = (header_comp.get("status") or {}).get("type") or {}
    is_finished = bool(status_type.get("completed", False)) or status_type.get("name") in ("STATUS_FULL_TIME", "STATUS_FINAL_AET", "STATUS_FINAL_PEN")
    is_cancelled = status_type.get("name") in ("STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_ABANDONED")
    is_started = is_finished or status_type.get("state") == "in"

    utc_time = header_comp.get("date") or ""
    if utc_time and len(utc_time) == 17 and utc_time.endswith("Z"):
        utc_time = utc_time[:-1] + ":00Z"

    try:
        h_score = int(home_comp.get("score")) if home_comp.get("score") not in (None, "") else None
    except Exception:
        h_score = None
    try:
        a_score = int(away_comp.get("score")) if away_comp.get("score") not in (None, "") else None
    except Exception:
        a_score = None

    score_str = f"{h_score} - {a_score}" if (h_score is not None and a_score is not None and is_started) else ""

    # GameInfo (Stadium & Referee)
    game_info = summary.get("gameInfo") or {}
    venue = game_info.get("venue") or {}
    stadium_name = venue.get("fullName") or venue.get("shortName") or ""
    officials = game_info.get("officials") or []
    referee_name = officials[0].get("displayName") or officials[0].get("fullName") or "" if officials else ""

    # Events (Goals, Cards, Substitutions)
    fotmob_events = []
    for ke in (summary.get("keyEvents") or []):
        ev_type_obj = ke.get("type") or {}
        ev_type_str = str(ev_type_obj.get("type") or ev_type_obj.get("text") or "").lower()
        minute, overload = _parse_espn_clock((ke.get("clock") or {}).get("displayValue") or "")
        ev_team_id = str((ke.get("team") or {}).get("id") or "")
        ev_team_name = (ke.get("team") or {}).get("displayName") or ""
        is_home_ev = (ev_team_id == home_team_id_espn) if (ev_team_id and home_team_id_espn) else _teams_match(ev_team_name, home_name)
        participants = ke.get("participants") or []

        if ke.get("scoringPlay") and "disallowed" not in ev_type_str and "cancelled" not in ev_type_str and "no-goal" not in ev_type_str:
            scorer = (participants[0].get("athlete") or {}) if len(participants) >= 1 else {}
            assister = (participants[1].get("athlete") or {}) if len(participants) >= 2 else {}
            is_og = bool(ke.get("ownGoal")) or "own-goal" in ev_type_str or "own goal" in ev_type_str
            is_pen = bool(ke.get("penaltyKick")) or "penalty" in ev_type_str
            # Sur ESPN, pour un own-goal, ke['team'] est l'équipe qui bénéficie du but
            suffix = "OG" if is_og else ("Pen" if is_pen else "")
            fotmob_events.append({
                "type": "Goal",
                "time": minute,
                "overloadTime": overload if overload else None,
                "isHome": is_home_ev,
                "player": {"id": scorer.get("id") or "", "name": scorer.get("displayName") or scorer.get("fullName") or "Buteur"},
                "nameStr": scorer.get("displayName") or "Buteur",
                "assistInput": assister.get("displayName") or None,
                "assistPlayerId": assister.get("id") or None,
                "ownGoal": is_og,
                "suffix": suffix,
            })
        elif "yellow-card" in ev_type_str or "red-card" in ev_type_str or "card" in ev_type_str:
            player = (participants[0].get("athlete") or {}) if participants else {}
            is_red = "red" in ev_type_str or bool(ke.get("redCard"))
            fotmob_events.append({
                "type": "Card",
                "time": minute,
                "overloadTime": overload if overload else None,
                "isHome": is_home_ev,
                "player": {"id": player.get("id") or "", "name": player.get("displayName") or player.get("fullName") or "Joueur"},
                "nameStr": player.get("displayName") or "Joueur",
                "card": "Red" if is_red else "Yellow",
            })
        elif "substitution" in ev_type_str:
            p_in = (participants[0].get("athlete") or {}) if len(participants) >= 1 else {}
            p_out = (participants[1].get("athlete") or {}) if len(participants) >= 2 else {}
            if p_in or p_out:
                fotmob_events.append({
                    "type": "Substitution",
                    "time": minute,
                    "overloadTime": overload if overload else None,
                    "isHome": is_home_ev,
                    "swap": [
                        {"id": p_in.get("id") or "", "name": p_in.get("displayName") or "Remplaçant"},
                        {"id": p_out.get("id") or "", "name": p_out.get("displayName") or "Sortant"},
                    ],
                })

    # Boxscore Stats
    box_teams = (summary.get("boxscore") or {}).get("teams") or []
    home_box = next((t for t in box_teams if str((t.get("team") or {}).get("id")) == home_team_id_espn), box_teams[0] if box_teams else {})
    away_box = next((t for t in box_teams if str((t.get("team") or {}).get("id")) == away_team_id_espn), box_teams[1] if len(box_teams) > 1 else {})

    def _stat_dict(box_t):
        return {st.get("name"): st.get("displayValue") for st in (box_t.get("statistics") or []) if st.get("name")}

    hs = _stat_dict(home_box)
    aws = _stat_dict(away_box)

    stats_items = []
    if hs or aws:
        def _add_stat(title, espn_key, default="0"):
            if espn_key in hs or espn_key in aws:
                stats_items.append({"title": title, "stats": [hs.get(espn_key, default), aws.get(espn_key, default)]})

        _add_stat("Ball possession", "possessionPct", "50")
        _add_stat("Expected goals (xG)", "expectedGoals", None)
        _add_stat("Total shots", "totalShots", "0")
        _add_stat("Shots on target", "shotsOnTarget", "0")
        _add_stat("Blocked shots", "blockedShots", "0")
        _add_stat("Corners", "wonCorners", "0")
        _add_stat("Fouls committed", "foulsCommitted", "0")
        _add_stat("Offsides", "offsides", "0")
        _add_stat("Yellow cards", "yellowCards", "0")
        _add_stat("Red cards", "redCards", "0")
        _add_stat("Passes", "totalPasses", "0")
        if "accuratePasses" in hs or "accuratePasses" in aws:
            h_acc = hs.get("accuratePasses", "0")
            a_acc = aws.get("accuratePasses", "0")
            h_pct = hs.get("passPct")
            a_pct = aws.get("passPct")
            try:
                h_pct_str = f" ({int(round(float(h_pct) * 100))}%)" if h_pct is not None and float(h_pct) <= 1.0 else (f" ({h_pct}%)" if h_pct else "")
            except Exception:
                h_pct_str = ""
            try:
                a_pct_str = f" ({int(round(float(a_pct) * 100))}%)" if a_pct is not None and float(a_pct) <= 1.0 else (f" ({a_pct}%)" if a_pct else "")
            except Exception:
                a_pct_str = ""
            stats_items.append({"title": "Accurate passes", "stats": [f"{h_acc}{h_pct_str}", f"{a_acc}{a_pct_str}"]})

    # Rosters / Lineups
    existing_lu = ((existing_cached or {}).get("content") or {}).get("lineup") or {}
    rosters = summary.get("rosters") or []

    def _build_side_lineup(side_key: str, team_id_espn: str, team_name: str):
        r_obj = next((r for r in rosters if str((r.get("team") or {}).get("id")) == team_id_espn), None)
        if not r_obj:
            r_obj = next((r for r in rosters if r.get("homeAway") == ("home" if side_key == "homeTeam" else "away")), {})
        starters = []
        subs = []
        for p in (r_obj.get("roster") or []):
            ath = p.get("athlete") or {}
            p_name = ath.get("displayName") or ath.get("fullName") or ""
            pos_abbr = (p.get("position") or {}).get("abbreviation") or ""
            usual_pos = _espn_pos_to_fotmob_usual_pos(pos_abbr)
            sub_in_min = None
            if p.get("subbedIn"):
                # Try matching sub in minute from fotmob_events
                for ev in fotmob_events:
                    if ev.get("type") == "Substitution" and ev.get("swap"):
                        if ev["swap"][0].get("name") == p_name:
                            sub_in_min = ev.get("time")
                            break
            p_entry = {
                "id": ath.get("id") or "",
                "name": p_name,
                "firstName": ath.get("firstName") or "",
                "lastName": ath.get("lastName") or "",
                "shirtNumber": p.get("jersey") or "",
                "usualPlayingPositionId": usual_pos,
                "positionId": 11 if usual_pos == 0 else None,
                "isCaptain": bool(p.get("captain", False)),
                "performance": {
                    "substitutionEvents": [{"time": sub_in_min}] if sub_in_min is not None else []
                },
            }
            if p.get("starter"):
                starters.append(p_entry)
            else:
                subs.append(p_entry)

        prev_side = existing_lu.get(side_key) or {}
        out = {
            "teamName": team_name,
            "formation": r_obj.get("formation") or prev_side.get("formation") or "4-3-3",
            "starters": starters,
            "subs": subs,
        }
        if prev_side.get("coach"):
            out["coach"] = prev_side["coach"]
        return out

    home_lu = _build_side_lineup("homeTeam", home_team_id_espn, home_name)
    away_lu = _build_side_lineup("awayTeam", away_team_id_espn, away_name)

    return {
        "general": {
            "matchId": str(fotmob_id),
            "matchTimeUTC": utc_time,
            "matchTimeUTCDate": utc_time,
            "matchState": "finished" if is_finished else ("cancelled" if is_cancelled else ("live" if is_started else "scheduled")),
            "homeTeam": {"name": home_name},
            "awayTeam": {"name": away_name},
            "source": "ESPN_PUBLIC_API",
        },
        "header": {
            "teams": [
                {"name": home_name, "score": h_score},
                {"name": away_name, "score": a_score},
            ],
            "status": {
                "utcTime": utc_time,
                "finished": is_finished,
                "started": is_started,
                "cancelled": is_cancelled,
                "scoreStr": score_str,
            },
        },
        "content": {
            "matchFacts": {
                "infoBox": {
                    "Stadium": {"name": stadium_name} if stadium_name else {},
                    "Referee": {"text": referee_name} if referee_name else {},
                },
                "events": {
                    "events": fotmob_events,
                },
            },
            "stats": {
                "Periods": {
                    "All": {
                        "stats": [{"title": "Top stats", "stats": stats_items}] if stats_items else []
                    }
                }
            },
            "lineup": {
                "homeTeam": home_lu,
                "awayTeam": away_lu,
            },
        },
    }


class TokenBucketRateLimiter:
    """Thread-safe Token Bucket Rate Limiter."""
    def __init__(self, rate: float = 8.0, capacity: float = 12.0):
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.last_check = time.time()
        self.lock = threading.Lock()

    def acquire(self):
        with self.lock:
            while True:
                now = time.time()
                elapsed = now - self.last_check
                self.last_check = now
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                sleep_time = (1.0 - self.tokens) / self.rate
                time.sleep(max(0.01, sleep_time))


class SportsApiClient:
    """Client API pour l'ingestion sportive avec fallback automatique ESPN Public API."""
    def __init__(self, raw_dir: str = RAW_DATA_DIR, rate_limit: float = 8.0):
        self.raw_dir = raw_dir
        self.rate_limiter = TokenBucketRateLimiter(rate=rate_limit)
        self.session = requests.Session()
        self._fotmob_blocked = False
        self._espn_id_map = {}  # (comp_code, season, str(fotmob_id)) -> espn_event_id

        retries = Retry(
            total=3,
            backoff_factor=0.8,
            status_forcelist=[429, 500, 502, 503, 504],
            raise_on_status=False
        )
        adapter = HTTPAdapter(max_retries=retries, pool_connections=20, pool_maxsize=20)
        self.session.mount('https://', adapter)
        self.session.mount('http://', adapter)

    def _get_headers(self, referer: str = 'https://www.fotmob.com/'):
        return {
            'User-Agent': random.choice(USER_AGENTS),
            'Accept': 'application/json, text/plain, */*',
            'Accept-Language': 'fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7',
            'Referer': referer,
        }

    def _request_with_backoff(self, url: str, params: dict = None, max_attempts: int = 3, is_fotmob: bool = True) -> dict:
        """Effectue une requête GET avec rate limiting, backoff et détection Turnstile."""
        if is_fotmob and self._fotmob_blocked:
            return None

        for attempt in range(1, max_attempts + 1):
            self.rate_limiter.acquire()
            try:
                referer = 'https://www.fotmob.com/' if is_fotmob else 'https://www.espn.com/'
                resp = self.session.get(url, params=params, headers=self._get_headers(referer), timeout=12)
                if resp.status_code == 200:
                    return resp.json()
                elif resp.status_code == 403 and is_fotmob:
                    body_snippet = resp.text[:120]
                    print(f"⚠️ [FotMob:403] Accès bloqué ({body_snippet}) — bascule automatique vers ESPN Public API.")
                    self._fotmob_blocked = True
                    return None
                elif resp.status_code == 429:
                    sleep_dur = (2 ** attempt) + random.uniform(0.3, 1.2)
                    print(f"⚠️ [RateLimit:429] Pause de {sleep_dur:.2f}s avant réessai...")
                    time.sleep(sleep_dur)
                elif resp.status_code in (400, 404):
                    return None
                else:
                    print(f"⚠️ [HTTP {resp.status_code}] URL: {url} (Tentative {attempt}/{max_attempts})")
                    time.sleep(1.0 * attempt)
            except Exception as e:
                print(f"⚠️ [RequestError] {e} (Tentative {attempt}/{max_attempts})")
                time.sleep(1.0 * attempt)
        return None

    def _refresh_fixtures_via_espn(self, competition_id: str, season: str, cached_fixtures: list) -> list:
        """Met à jour le calendrier FotMob local en utilisant l'API publique ESPN Soccer."""
        cfg = COMPETITIONS_CONFIG[competition_id]
        espn_slug = cfg.get('espn_slug')
        if not espn_slug or not cached_fixtures:
            return cached_fixtures

        base_url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{espn_slug}/scoreboard"
        initial = self._request_with_backoff(base_url, is_fotmob=False)
        if not initial:
            print(f"   ⚠️ [ESPN] Impossible de contacter le scoreboard {espn_slug}")
            return cached_fixtures

        calendar_raw = (initial.get('leagues') or [{}])[0].get('calendar') or []
        cal_dates = sorted(set(d[:10] for d in calendar_raw if isinstance(d, str) and len(d) >= 10))

        # Déterminer la fenêtre de dates à rafraîchir :
        # du plus ancien match non-fini (ou IN_PLAY) - 2 jours jusqu'à aujourd'hui + 25 jours
        now_utc = datetime.now(timezone.utc)
        today_str = now_utc.strftime('%Y-%m-%d')
        end_window = (now_utc + timedelta(days=25)).strftime('%Y-%m-%d')

        unfinished_dates = []
        for fix in cached_fixtures:
            st = fix.get('status') or {}
            utc_t = (st.get('utcTime') or '')[:10]
            if utc_t and (not st.get('finished', False)) and (not st.get('cancelled', False)):
                unfinished_dates.append(utc_t)

        if unfinished_dates:
            earliest_unfin = min(unfinished_dates)
            try:
                start_dt = datetime.strptime(earliest_unfin, '%Y-%m-%d') - timedelta(days=2)
                start_window = start_dt.strftime('%Y-%m-%d')
            except Exception:
                start_window = (now_utc - timedelta(days=30)).strftime('%Y-%m-%d')
        else:
            start_window = (now_utc - timedelta(days=7)).strftime('%Y-%m-%d')

        dates_to_query = [d for d in cal_dates if start_window <= d <= end_window]
        # S'assurer d'inclure les dates exactes des matchs en retard même si hors calendrier ESPN
        for d in sorted(set(unfinished_dates)):
            if d <= today_str and d not in dates_to_query:
                dates_to_query.append(d)
        dates_to_query = sorted(set(dates_to_query))

        print(f"   🔄 [ESPN:{espn_slug}] Synchronisation de {len(dates_to_query)} journées ({start_window} -> {end_window})...")

        espn_events = []
        seen_espn_ids = set()

        def _fetch_day(day_iso):
            ymd = day_iso.replace('-', '')
            resp = self._request_with_backoff(f"{base_url}?dates={ymd}", is_fotmob=False)
            return resp.get('events', []) if resp else []

        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(_fetch_day, d) for d in dates_to_query]
            for fut in as_completed(futs):
                for ev in fut.result():
                    eid = str(ev.get('id') or '')
                    if eid and eid not in seen_espn_ids:
                        seen_espn_ids.add(eid)
                        espn_events.append(ev)

        updated_count = 0
        matched_count = 0

        for ev in espn_events:
            eid = str(ev.get('id') or '')
            comps = ev.get('competitions') or []
            if not comps:
                continue
            comp = comps[0]
            competitors = comp.get('competitors') or []
            if len(competitors) < 2:
                continue
            h_c = next((c for c in competitors if c.get('homeAway') == 'home'), competitors[0])
            a_c = next((c for c in competitors if c.get('homeAway') == 'away'), competitors[1])
            e_home = (h_c.get('team') or {}).get('displayName') or ''
            e_away = (a_c.get('team') or {}).get('displayName') or ''
            e_date = (comp.get('date') or ev.get('date') or '')[:10]

            # Chercher le fixture correspondant dans cached_fixtures
            target_fix = None
            best_day_diff = 999
            for fix in cached_fixtures:
                f_home = (fix.get('home') or {}).get('name', '') if isinstance(fix.get('home'), dict) else str(fix.get('home') or '')
                f_away = (fix.get('away') or {}).get('name', '') if isinstance(fix.get('away'), dict) else str(fix.get('away') or '')
                if _teams_match(e_home, f_home) and _teams_match(e_away, f_away):
                    f_date = ((fix.get('status') or {}).get('utcTime') or '')[:10]
                    try:
                        diff = abs((datetime.strptime(e_date, '%Y-%m-%d') - datetime.strptime(f_date, '%Y-%m-%d')).days) if (e_date and f_date) else 0
                    except Exception:
                        diff = 0
                    if diff < best_day_diff:
                        best_day_diff = diff
                        target_fix = fix

            if not target_fix:
                continue

            matched_count += 1
            fotmob_id = str(target_fix.get('id'))
            self._espn_id_map[(competition_id, season, fotmob_id)] = eid

            st_type = (comp.get('status') or {}).get('type') or {}
            is_fin = bool(st_type.get('completed', False)) or st_type.get('name') in ('STATUS_FULL_TIME', 'STATUS_FINAL_AET', 'STATUS_FINAL_PEN')
            is_canc = st_type.get('name') in ('STATUS_POSTPONED', 'STATUS_CANCELED', 'STATUS_ABANDONED')
            is_start = is_fin or st_type.get('state') == 'in'

            utc_iso = comp.get('date') or ev.get('date') or (target_fix.get('status') or {}).get('utcTime') or ''
            if utc_iso and len(utc_iso) == 17 and utc_iso.endswith('Z'):
                utc_iso = utc_iso[:-1] + ':00Z'

            st_dict = target_fix.setdefault('status', {})
            was_fin = bool(st_dict.get('finished', False))
            st_dict['utcTime'] = utc_iso
            st_dict['finished'] = is_fin
            st_dict['started'] = is_start
            st_dict['cancelled'] = is_canc

            if is_start and h_c.get('score') not in (None, '') and a_c.get('score') not in (None, ''):
                st_dict['scoreStr'] = f"{h_c['score']} - {a_c['score']}"
                if isinstance(target_fix.get('home'), dict):
                    try:
                        target_fix['home']['score'] = int(h_c['score'])
                    except Exception:
                        pass
                if isinstance(target_fix.get('away'), dict):
                    try:
                        target_fix['away']['score'] = int(a_c['score'])
                    except Exception:
                        pass
                if is_fin:
                    st_dict['reason'] = {'short': 'FT', 'long': 'Full-Time'}

            if (is_fin and not was_fin) or (is_fin != was_fin):
                updated_count += 1

        print(f"   ✅ [ESPN:{espn_slug}] {matched_count} matchs appariés, {updated_count} nouveaux résultats synchronisés.")
        return cached_fixtures

    def get_league_fixtures(self, competition_id: str, season: str = '2024-2025', force_refresh: bool = False) -> list:
        """
        Récupère l'intégralité du calendrier et des matchs d'une ligue pour une saison donnée.
        Bascule automatiquement vers ESPN Public API si FotMob renvoie 403/Turnstile.
        """
        if competition_id not in COMPETITIONS_CONFIG:
            raise ValueError(f"Compétition inconnue: {competition_id}")

        cfg = COMPETITIONS_CONFIG[competition_id]
        fotmob_id = cfg['id']
        fotmob_season = season.replace('-', '/')

        season_dir = os.path.join(self.raw_dir, season, competition_id)
        os.makedirs(season_dir, exist_ok=True)
        cache_file = os.path.join(season_dir, "fixtures_calendar.json")

        cached_fixtures = []
        if os.path.exists(cache_file):
            try:
                with open(cache_file, 'r', encoding='utf-8') as f:
                    cached_fixtures = json.load(f)
            except Exception:
                cached_fixtures = []

        if not force_refresh and cached_fixtures:
            return cached_fixtures

        # 1. Tentative FotMob (si non bloqué)
        url = f"https://www.fotmob.com/api/data/leagues?id={fotmob_id}&season={quote(fotmob_season)}"
        data = self._request_with_backoff(url, is_fotmob=True)
        if data:
            all_matches = data.get('fixtures', {}).get('allMatches', [])
            if all_matches:
                with open(cache_file, 'w', encoding='utf-8') as f:
                    json.dump(all_matches, f, ensure_ascii=False, indent=2)
                return all_matches

        # 2. Fallback ESPN Public API (uniquement si on a un calendrier local à enrichir)
        if cached_fixtures:
            updated_fixtures = self._refresh_fixtures_via_espn(competition_id, season, cached_fixtures)
            with open(cache_file, 'w', encoding='utf-8') as f:
                json.dump(updated_fixtures, f, ensure_ascii=False, indent=2)
            return updated_fixtures

        print(f"❌ Impossible de charger les fixtures pour {competition_id} ({season})")
        return []

    def get_match_details(self, match_id: int | str, competition_id: str, season: str, force_refresh: bool = False) -> dict:
        """
        Récupère les détails exhaustifs d'un match (stats, xG, compo, événements, arbitre).
        Préserve les matchs déjà terminés en cache et bascule sur ESPN Summary si FotMob est bloqué.
        """
        season_dir = os.path.join(self.raw_dir, season, competition_id, "matches")
        os.makedirs(season_dir, exist_ok=True)
        cache_file = os.path.join(season_dir, f"{match_id}.json")

        cached = None
        if os.path.exists(cache_file):
            try:
                with open(cache_file, 'r', encoding='utf-8') as f:
                    cached = json.load(f)
            except Exception:
                cached = None

        # Si le match en cache est déjà FINI avec des données complètes, inutile de le retélécharger !
        if cached and cached.get('content'):
            cached_finished = bool(((cached.get('header') or {}).get('status') or {}).get('finished')) or (cached.get('general') or {}).get('matchState') == 'finished'
            if (not force_refresh) or cached_finished:
                return cached

        # 1. Tentative FotMob si disponible
        if not self._fotmob_blocked:
            url = f"https://www.fotmob.com/api/data/matchDetails?matchId={match_id}"
            data = self._request_with_backoff(url, is_fotmob=True)
            if data:
                with open(cache_file, 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                return data

        # 2. Fallback ESPN Summary si on a mappé cet événement lors du refresh calendrier
        espn_eid = self._espn_id_map.get((competition_id, season, str(match_id)))
        if espn_eid:
            espn_slug = COMPETITIONS_CONFIG[competition_id]['espn_slug']
            url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{espn_slug}/summary?event={espn_eid}"
            summary = self._request_with_backoff(url, is_fotmob=False)
            if summary:
                converted = _convert_espn_summary_to_fotmob(summary, str(match_id), existing_cached=cached)
                with open(cache_file, 'w', encoding='utf-8') as f:
                    json.dump(converted, f, ensure_ascii=False, indent=2)
                return converted

        return cached


if __name__ == "__main__":
    client = SportsApiClient()
    print("🚀 Test SportsApiClient sur Ligue 1 2026-2027 (force_refresh=True)...")
    matches = client.get_league_fixtures('FRA-L1', '2026-2027', force_refresh=True)
    fin = [m for m in matches if (m.get('status') or {}).get('finished')]
    print(f"✅ {len(matches)} matchs au calendrier, {len(fin)} terminés pour FRA-L1 2026-2027.")
