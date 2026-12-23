#!/usr/bin/env python3
"""
scripts/pipeline/extractors/betclic_collector.py
─────────────────────────────────────────────────────────────
Orchestrateur Principal d'Ingestion des Cotes Réelles Betclic.
- Couverture certifiée des 5 grands championnats et Coupes d'Europe
- Résolution 2026-2027 prioritaire
- Normalisation exhaustive des équipes multi-langues et multi-caractères
"""

import os
import sys
import json
import re
import unicodedata
import sqlite3
import subprocess
import datetime
from typing import List, Dict, Any, Optional

sys.stdout.reconfigure(encoding='utf-8')

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.pipeline.validators.odds_quality_gate import validate_odds_record, calculate_margin_metrics
from scripts.db.init_odds_schema import init_odds_schema

DB_PATH = os.path.join(ROOT_DIR, 'predictor_v2.db')
APP_DATA_PATH = os.path.join(ROOT_DIR, 'src', 'data', 'app_data.json')

def clean_team_str(raw: str) -> str:
    if not raw:
        return ""
    replacements = {
        'ø': 'o', 'Ø': 'o',
        'æ': 'ae', 'Æ': 'ae',
        'œ': 'oe', 'Œ': 'oe',
        'ß': 'ss',
        'ð': 'd', 'Ð': 'd',
        'þ': 'th', 'Þ': 'th',
        'ł': 'l', 'Ł': 'l',
    }
    s = raw
    for k, v in replacements.items():
        s = s.replace(k, v)
    s = s.replace('\ufffd', '').replace('\xa0', ' ')
    nfkd = unicodedata.normalize('NFKD', s)
    stripped = "".join([c for c in nfkd if not unicodedata.combining(c)])
    cleaned = re.sub(r"[\'’\-\.\,\(\)\/\\\_]", " ", stripped.lower())
    cleaned = re.sub(r"[^a-z0-9\s]", "", cleaned)
    cleaned = re.sub(r"\bst\b", "saint", cleaned)
    cleaned = re.sub(r"^(fc|cf|sc|rc|ac|as|sk|fk)\s+", "", cleaned)
    cleaned = re.sub(r"\s+(fc|cf|sc|rc|ac|as|sk|fk|tc)$", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()

TEAM_CANONICAL_MAP = {
    # Ligue 1
    'psg': 'PSG', 'paris sg': 'PSG', 'paris saint germain': 'PSG', 'paris saint-germain': 'PSG',
    'marseille': 'Marseille', 'om': 'Marseille', 'olympique de marseille': 'Marseille',
    'lyon': 'Lyon', 'ol': 'Lyon', 'olympique lyonnais': 'Lyon',
    'monaco': 'Monaco', 'as monaco': 'Monaco',
    'lille': 'Lille', 'losc': 'Lille', 'losc lille': 'Lille',
    'lens': 'Lens', 'rc lens': 'Lens',
    'rennes': 'Rennes', 'stade rennais': 'Rennes',
    'nice': 'Nice', 'ogc nice': 'Nice',
    'strasbourg': 'Strasbourg', 'rc strasbourg': 'Strasbourg',
    'brest': 'Brest', 'stade brestois': 'Brest',
    'toulouse': 'Toulouse', 'toulouse fc': 'Toulouse',
    'auxerre': 'Auxerre', 'aj auxerre': 'Auxerre',
    'angers': 'Angers', 'angers sco': 'Angers',
    'le havre': 'Le Havre', 'hac': 'Le Havre',
    'lorient': 'Lorient', 'fc lorient': 'Lorient',
    'troyes': 'Troyes', 'estac': 'Troyes',
    'paris fc': 'Paris FC', 'pfc': 'Paris FC',
    'le mans': 'Le Mans', 'le mans fc': 'Le Mans',

    # Premier League
    'arsenal': 'Arsenal',
    'manchester city': 'Manchester City', 'man city': 'Manchester City', 'man. city': 'Manchester City',
    'liverpool': 'Liverpool',
    'chelsea': 'Chelsea',
    'manchester united': 'Manchester United', 'man united': 'Manchester United', 'man. united': 'Manchester United', 'manchester utd': 'Manchester United',
    'tottenham': 'Tottenham', 'tottenham hotspur': 'Tottenham', 'spurs': 'Tottenham',
    'newcastle': 'Newcastle', 'newcastle united': 'Newcastle',
    'brighton': 'Brighton', 'brighton and hove albion': 'Brighton',
    'wolverhampton': 'Wolverhampton', 'wolves': 'Wolverhampton',
    'west ham': 'West Ham', 'west ham united': 'West Ham',
    'brentford': 'Brentford',
    'everton': 'Everton',
    'bournemouth': 'Bournemouth', 'afc bournemouth': 'Bournemouth',
    'fulham': 'Fulham',
    'crystal palace': 'Crystal Palace',
    'nottingham forest': 'Nottingham Forest', 'nottingham': 'Nottingham Forest', 'nottingham fo': 'Nottingham Forest',
    'leicester': 'Leicester City', 'leicester city': 'Leicester City',
    'ipswich': 'Ipswich', 'ipswich town': 'Ipswich',
    'southampton': 'Southampton',
    'coventry': 'Coventry City', 'coventry city': 'Coventry City',
    'hull': 'Hull City', 'hull city': 'Hull City',
    'leeds': 'Leeds', 'leeds united': 'Leeds',
    'sunderland': 'Sunderland',
    'aston villa': 'Aston Villa',

    # La Liga
    'real madrid': 'Real Madrid',
    'barcelona': 'FC Barcelona', 'fc barcelona': 'FC Barcelona', 'barcelone': 'FC Barcelona', 'fc barcelone': 'FC Barcelona',
    'atletico madrid': 'Atlético Madrid', 'atlético madrid': 'Atlético Madrid', 'atletico': 'Atlético Madrid', 'atltico madrid': 'Atlético Madrid',
    'athletic club': 'Athletic Club', 'athletic bilbao': 'Athletic Club', 'bilbao': 'Athletic Club',
    'real sociedad': 'Real Sociedad',
    'villarreal': 'Villarreal', 'villarreal cf': 'Villarreal',
    'betis': 'Betis', 'real betis': 'Betis', 'betis seville': 'Betis',
    'sevilla': 'Sevilla', 'seville': 'Sevilla', 'séville': 'Sevilla', 'sevilla fc': 'Sevilla', 'séville fc': 'Sevilla',
    'girona': 'Girona', 'girone': 'Girona',
    'valencia': 'Valencia', 'valence': 'Valencia', 'valencia cf': 'Valencia',
    'celta vigo': 'Celta Vigo', 'celta': 'Celta Vigo',
    'mallorca': 'Mallorca', 'majorque': 'Mallorca',
    'osasuna': 'Osasuna', 'ca osasuna': 'Osasuna',
    'getafe': 'Getafe', 'getafe cf': 'Getafe',
    'alaves': 'Alavés', 'alavés': 'Alavés', 'deportivo alaves': 'Alavés',
    'rayo vallecano': 'Rayo Vallecano', 'rayo': 'Rayo Vallecano',
    'las palmas': 'Las Palmas',
    'espanyol': 'Espanyol', 'rcd espanyol': 'Espanyol', 'espanyol barcelone': 'Espanyol',
    'leganes': 'Leganés', 'leganés': 'Leganés',
    'valladolid': 'Real Valladolid', 'real valladolid': 'Real Valladolid',
    'levante': 'Levante', 'levante ud': 'Levante',
    'malaga': 'Málaga', 'málaga': 'Málaga', 'malaga cf': 'Málaga', 'málaga cf': 'Málaga',
    'deportivo': 'Deportivo A Coruña', 'deportivo a coruna': 'Deportivo A Coruña', 'deportivo a coruña': 'Deportivo A Coruña', 'deportivo la corogne': 'Deportivo A Coruña', 'la corogne': 'Deportivo A Coruña',
    'elche': 'Elche', 'elche cf': 'Elche',
    'racing santander': 'Racing Santander', 'racing de santander': 'Racing Santander',

    # Serie A
    'inter': 'Inter Milan', 'inter milan': 'Inter Milan', 'internazionale': 'Inter Milan',
    'milan': 'AC Milan', 'ac milan': 'AC Milan',
    'juventus': 'Juventus', 'juve': 'Juventus',
    'napoli': 'Napoli', 'naples': 'Napoli', 'ssc napoli': 'Napoli',
    'atalanta': 'Atalanta', 'atalanta bergamo': 'Atalanta', 'atalanta bergame': 'Atalanta',
    'roma': 'AS Roma', 'as roma': 'AS Roma', 'as rome': 'AS Roma', 'rome': 'AS Roma',
    'lazio': 'Lazio', 'lazio rome': 'Lazio', 'ss lazio': 'Lazio',
    'bologna': 'Bologna', 'bologne': 'Bologna', 'fc bologne': 'Bologna',
    'fiorentina': 'Fiorentina', 'acf fiorentina': 'Fiorentina',
    'torino': 'Torino', 'torino fc': 'Torino',
    'genoa': 'Genoa', 'genoa cfc': 'Genoa',
    'monza': 'Monza', 'ac monza': 'Monza',
    'como': 'Como', 'côme': 'Como', 'come': 'Como',
    'parma': 'Parma', 'parme': 'Parma',
    'udinese': 'Udinese', 'udinese calcio': 'Udinese',
    'cagliari': 'Cagliari', 'cagliari calcio': 'Cagliari',
    'empoli': 'Empoli',
    'verona': 'Hellas Verona', 'hellas verona': 'Hellas Verona',
    'lecce': 'Lecce', 'us lecce': 'Lecce',
    'venezia': 'Venezia', 'venise': 'Venezia',
    'frosinone': 'Frosinone', 'frosinone calcio': 'Frosinone',
    'sassuolo': 'Sassuolo', 'us sassuolo': 'Sassuolo',

    # Bundesliga
    'bayern': 'Bayern Munich', 'bayern munich': 'Bayern Munich', 'bayern munchen': 'Bayern Munich', 'fc bayern münchen': 'Bayern Munich',
    'dortmund': 'Borussia Dortmund', 'bvb': 'Borussia Dortmund', 'borussia dortmund': 'Borussia Dortmund',
    'leverkusen': 'Bayer Leverkusen', 'bayer leverkusen': 'Bayer Leverkusen', 'b. leverkusen': 'Bayer Leverkusen', 'b leverkusen': 'Bayer Leverkusen', 'bayer 04 leverkusen': 'Bayer Leverkusen',
    'leipzig': 'RB Leipzig', 'rb leipzig': 'RB Leipzig',
    'stuttgart': 'Stuttgart', 'vfb stuttgart': 'Stuttgart',
    'frankfurt': 'Eintracht Frankfurt', 'francfort': 'Eintracht Frankfurt', 'eintracht francfort': 'Eintracht Frankfurt', 'eintracht frankfurt': 'Eintracht Frankfurt',
    'wolfsburg': 'VfL Wolfsburg',
    'freiburg': 'Freiburg', 'sc freiburg': 'Freiburg', 'fribourg': 'Freiburg', 'sc fribourg': 'Freiburg',
    'heidenheim': '1. FC Heidenheim',
    'augsburg': 'Augsburg', 'fc augsburg': 'Augsburg', 'augsbourg': 'Augsburg', 'fc augsbourg': 'Augsburg',
    'monchengladbach': "B. Monchengladbach", "borussia m'gladbach": "B. Monchengladbach", "b. m'gladbach": "B. Monchengladbach", "b. monchengladbach": "B. Monchengladbach", "borussia monchengladbach": "B. Monchengladbach", "b m gladbach": "B. Monchengladbach",
    'union berlin': 'Union Berlin', '1. fc union berlin': 'Union Berlin', '1 fc union berlin': 'Union Berlin',
    'mainz': 'Mainz', 'mainz 05': 'Mainz', 'mayence': 'Mainz',
    'bochum': 'VfL Bochum',
    'st. pauli': 'FC St. Pauli', 'st pauli': 'FC St. Pauli',
    'holstein kiel': 'Holstein Kiel', 'kiel': 'Holstein Kiel',
    'hoffenheim': 'Hoffenheim', 'tsg hoffenheim': 'Hoffenheim', 'tsg 1899 hoffenheim': 'Hoffenheim',
    'cologne': 'FC Koln', 'koln': 'FC Koln', '1. fc koln': 'FC Koln', '1. fc köln': 'FC Koln', 'fc koln': 'FC Koln', '1 fc koln': 'FC Koln',
    'elversberg': 'Elversberg', 'sv elversberg': 'Elversberg',
    'hamburger sv': 'Hambourg SV', 'hambourg': 'Hambourg SV', 'hambourg sv': 'Hambourg SV', 'hamburger': 'Hambourg SV',
    'paderborn': 'Paderborn', 'sc paderborn': 'Paderborn',
    'schalke 04': 'Schalke 04', 'schalke': 'Schalke 04', 'fc schalke 04': 'Schalke 04',
    'werder breme': 'Werder Bremen', 'werder bremen': 'Werder Bremen', 'werder brême': 'Werder Bremen',

    # Coupes d'Europe & Variantes Betclic
    'salzburg': 'Salzburg', 'salzbourg': 'Salzburg', 'red bull salzburg': 'Salzburg', 'red bull salzbourg': 'Salzburg', 'rb salzburg': 'Salzburg', 'rb salzbourg': 'Salzburg',
    'nec nijmegen': 'NEC Nijmegen', 'nec nimegue': 'NEC Nijmegen', 'nijmegen': 'NEC Nijmegen', 'nimegue': 'NEC Nijmegen',
    'union saint gilloise': 'Union St.Gilloise', 'union saint-gilloise': 'Union St.Gilloise', 'union st gilloise': 'Union St.Gilloise', 'union st.gilloise': 'Union St.Gilloise', 'royale union saint-gilloise': 'Union St.Gilloise', 'saint gilloise': 'Union St.Gilloise',
    'viktoria plzen': 'Viktoria Plzeň', 'viktoria plzeň': 'Viktoria Plzeň', 'fc viktoria plzen': 'Viktoria Plzeň', 'plzen': 'Viktoria Plzeň',
    'ferencvaros': 'Ferencváros', 'ferencváros': 'Ferencváros', 'ferencvarosi': 'Ferencváros', 'ferencvárosi': 'Ferencváros', 'ferencvarosi tc': 'Ferencváros', 'ferencvárosi tc': 'Ferencváros',
    'lech poznan': 'Lech Poznań', 'lech poznań': 'Lech Poznań',
    'besiktas': 'Beşiktaş', 'beşiktaş': 'Beşiktaş', 'besiktas jk': 'Beşiktaş',
    'celtic': 'Celtic', 'celtic glasgow': 'Celtic', 'celtic fc': 'Celtic',
    'lillestrom': 'Lillestrøm', 'lillestrøm': 'Lillestrøm', 'lillestrom sk': 'Lillestrøm', 'lillestrøm sk': 'Lillestrøm',
    'ofi crete': 'OFI Crete', 'ofi crête': 'OFI Crete', 'ofi': 'OFI Crete',
    'torreense': 'Torreense', 'sc torreense': 'Torreense',
    'red star belgrade': 'FK Crvena Zvezda', 'crvena zvezda': 'FK Crvena Zvezda', 'etoile rouge': 'FK Crvena Zvezda', 'etoile rouge belgrade': 'FK Crvena Zvezda', 'fk crvena zvezda': 'FK Crvena Zvezda',
    'kauno zalgiris': 'FK Kauno Žalgiris', 'zalgiris kaunas': 'FK Kauno Žalgiris', 'fk kauno zalgiris': 'FK Kauno Žalgiris',
    'inter club d escaldes': "Inter Club d'Escaldes", "inter club d'escaldes": "Inter Club d'Escaldes", 'int club escaldes': "Inter Club d'Escaldes", 'inter club escaldes': "Inter Club d'Escaldes",
    'gent': 'Gent', 'la gantoise': 'Gent', 'kaa gent': 'Gent',
    'agf': 'AGF', 'agf aarhus': 'AGF', 'aarhus': 'AGF',
    'copenhagen': 'FC København', 'copenhague': 'FC København', 'fc kobenhavn': 'FC København', 'fc copenhague': 'FC København', 'fc copenhagen': 'FC København',
    'club bruges': 'Club Brugge', 'club brugge': 'Club Brugge', 'bruges': 'Club Brugge',
    'aek athenes': 'AEK Athens', 'aek athens': 'AEK Athens', 'aek': 'AEK Athens',
    'lask linz': 'LASK', 'lask': 'LASK',
    'porto': 'FC Porto', 'fc porto': 'FC Porto',
    'feyenoord': 'Feyenoord', 'feyenoord rotterdam': 'Feyenoord',
    'galatasaray': 'Galatasaray',
    'shakhtar': 'Shakhtar Donetsk', 'shakhtar donetsk': 'Shakhtar Donetsk', 'chakhtar': 'Shakhtar Donetsk',
    'sporting': 'Sporting CP', 'sporting cp': 'Sporting CP', 'sporting lisbonne': 'Sporting CP', 'sporting portugal': 'Sporting CP',
    'slavia prague': 'Slavia Prague', 'slavia': 'Slavia Prague', 'slavia praha': 'Slavia Prague',
    'bodø/glimt': 'Bodø/Glimt', 'bodo/glimt': 'Bodø/Glimt', 'bodo glimt': 'Bodø/Glimt', 'bod glimt': 'Bodø/Glimt',
    'fenerbahce': 'Fenerbahçe', 'fenerbahçe': 'Fenerbahçe', 'fenerbah e': 'Fenerbahçe',
    'slovan bratislava': 'Slovan Bratislava', 'slovan': 'Slovan Bratislava',
    'viking': 'Viking', 'viking fk': 'Viking',
    'sabah fk': 'Sabah FK', 'sabah': 'Sabah FK',
    'psv': 'PSV Eindhoven', 'psv eindhoven': 'PSV Eindhoven',
    'sturm graz': 'Sturm Graz',
    'dinamo zagreb': 'Dinamo Zagreb',
    'olympiakos': 'Olympiacos', 'olympiacos': 'Olympiacos', 'olympiacos le piree': 'Olympiacos',
    'sparta prague': 'Sparta Prague', 'sparta praha': 'Sparta Prague',
    'ararat-armenia': 'Ararat Armenia', 'ararat armenia': 'Ararat Armenia',
    'az': 'AZ Alkmaar', 'az alkmaar': 'AZ Alkmaar',
    'hapoel beer sheva': 'Hapoel Beer Sheva',
    'omonia nicosie': 'Omonia Nicosia', 'omonia nicosia': 'Omonia Nicosia',
    'cska sofia': 'CSKA Sofia',
    'jagiellonia bialystok': 'Jagiellonia Białystok', 'jagiellonia białystok': 'Jagiellonia Białystok',
    'nk celje': 'NK Celje', 'celje': 'NK Celje',
    'st truiden': 'St.Truiden', 'st.truiden': 'St.Truiden', 'sint truiden': 'St.Truiden', 'saint trond': 'St.Truiden',
    'pafos': 'Pafos FC', 'pafos fc': 'Pafos FC',
    'borac banja luka': 'Borac Banja Luka',
    'egnatia': 'Egnatia', 'kf egnatia': 'Egnatia', 'kf egnatia rrogozhine': 'Egnatia',
    'kups': 'KuPS', 'kups kuopio': 'KuPS', 'kuopio': 'KuPS',
    'mjallby': 'Mjällby', 'mjällby': 'Mjällby', 'mjallby aif': 'Mjällby',
    'thun': 'Thun', 'fc thun': 'Thun',
    'lugano': 'Lugano', 'fc lugano': 'Lugano',
    'heart of midlothian': 'Heart of Midlothian', 'hearts': 'Heart of Midlothian',
    'nordsjaelland': 'Nordsjælland', 'nordsjælland': 'Nordsjælland',
    'jablonec': 'Jablonec', 'fk jablonec': 'Jablonec',
    'brann': 'Brann', 'sk brann': 'Brann',
    'lincoln red imps': 'Lincoln Red Imps FC', 'lincoln red imps fc': 'Lincoln Red Imps FC',
    'iberia 1999': 'Iberia 1999',
    'universitatea craiova': 'Universitatea Craiova', 'craiova': 'Universitatea Craiova',
    'trabzonspor': 'Trabzonspor',
    'twente': 'FC Twente', 'fc twente': 'FC Twente',
    'midtjylland': 'FC Midtjylland', 'fc midtjylland': 'FC Midtjylland',
    'anderlecht': 'Anderlecht',
    'benfica': 'Benfica',
    'braga': 'Braga',
    'kairat almaty': 'Kairat Almaty', 'kairat': 'Kairat Almaty',
    'riga fc': 'Riga FC', 'riga': 'Riga FC',
}

CLEAN_CANONICAL_MAP = {clean_team_str(k): v for k, v in TEAM_CANONICAL_MAP.items()}

# Enrichissement dynamique depuis src/data/teams_master.json pour couvrir 100% des clubs et alias
TEAMS_MASTER_PATH = os.path.join(ROOT_DIR, 'src', 'data', 'teams_master.json')
if os.path.exists(TEAMS_MASTER_PATH):
    try:
        with open(TEAMS_MASTER_PATH, 'r', encoding='utf-8') as _tmf:
            _tm_data = json.load(_tmf)
            for _t in _tm_data.get('teams', []):
                _canon = _t.get('short_name') or _t.get('canonical_name')
                if not _canon:
                    continue
                for _alias in [_t.get('canonical_name'), _t.get('short_name'), _t.get('slug')] + (_t.get('aliases') or []):
                    if _alias:
                        _ck = clean_team_str(_alias)
                        if _ck and _ck not in CLEAN_CANONICAL_MAP:
                            CLEAN_CANONICAL_MAP[_ck] = _canon
    except Exception:
        pass

def normalize_team_name(raw_name: str) -> str:
    if not raw_name:
        return ""
    clean = clean_team_str(raw_name)
    if clean in CLEAN_CANONICAL_MAP:
        return CLEAN_CANONICAL_MAP[clean]
    return raw_name.strip()

def extract_betclic_ssr_http() -> List[Dict[str, Any]]:
    """
    Extracteur SSR HTTP ultra-rapide et sans navigateur :
    Lit directement le JSON hydraté <script id="ng-state"> des pages Betclic
    sur les 8 compétitions (Top 5 + 3 Coupes d'Europe).
    """
    import requests

    competitions = [
        ('EUR-CL', 'https://www.betclic.fr/football-sfootball/ligue-des-champions-c8'),
        ('EUR-EL', 'https://www.betclic.fr/football-sfootball/ligue-europa-c3453'),
        ('EUR-ECL', 'https://www.betclic.fr/football-sfootball/ligue-conference-c28946'),
        ('FRA-L1', 'https://www.betclic.fr/football-sfootball/ligue-1-mcdonald-s-c4'),
        ('ENG-PL', 'https://www.betclic.fr/football-sfootball/angl-premier-league-c3'),
        ('ESP-LL', 'https://www.betclic.fr/football-sfootball/espagne-laliga-c7'),
        ('ITA-SA', 'https://www.betclic.fr/football-sfootball/italie-serie-a-c6'),
        ('GER-BL', 'https://www.betclic.fr/football-sfootball/allemagne-bundesliga-c5'),
        ('TOP-EU', 'https://www.betclic.fr/football-sfootball/top-football-europeen-p0'),
    ]
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7',
    }

    results: List[Dict[str, Any]] = []
    seen_keys = set()

    for comp_code, url in competitions:
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            if resp.status_code != 200:
                continue
            m = re.search(r'<script[^>]+id=["\']ng-state["\'][^>]*>([\s\S]*?)</script>', resp.text)
            if not m:
                continue
            state = json.loads(m.group(1))
        except Exception as e:
            print(f"[BetclicCollector:SSR] Avertissement {comp_code}: {e}")
            continue

        def walk(node):
            if isinstance(node, list):
                for item in node:
                    walk(item)
                return
            if not isinstance(node, dict):
                return
            if node.get('matchId') and isinstance(node.get('contestants'), list) and len(node['contestants']) >= 2:
                home = str(node['contestants'][0].get('name') or '').strip()
                away = str(node['contestants'][1].get('name') or '').strip()
                selections = None
                if isinstance(node.get('market'), dict) and isinstance(node['market'].get('mainSelections'), list) and len(node['market']['mainSelections']) >= 3:
                    selections = node['market']['mainSelections']
                elif isinstance(node.get('markets'), list):
                    for mk in node['markets']:
                        if isinstance(mk, dict) and isinstance(mk.get('mainSelections'), list) and len(mk['mainSelections']) >= 3:
                            selections = mk['mainSelections']
                            break
                if home and away and home != away and selections:
                    try:
                        h_odd = float(selections[0].get('odds'))
                        d_odd = float(selections[1].get('odds'))
                        a_odd = float(selections[2].get('odds'))
                        if h_odd >= 1.015 and d_odd >= 1.015 and a_odd >= 1.015:
                            inv_sum = (1.0 / h_odd) + (1.0 / d_odd) + (1.0 / a_odd)
                            if 1.015 <= inv_sum <= 1.25:
                                dedup_key = f"{home}_vs_{away}"
                                if dedup_key not in seen_keys:
                                    seen_keys.add(dedup_key)
                                    results.append({
                                        'competition': comp_code,
                                        'homeTeam': home,
                                        'awayTeam': away,
                                        'matchDateUtc': node.get('matchDateUtc') or '',
                                        'odds': {'home': h_odd, 'draw': d_odd, 'away': a_odd},
                                    })
                    except (TypeError, ValueError):
                        pass
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)

        walk(state)

    print(f"[BetclicCollector:SSR] {len(results)} rencontres Betclic récupérées via HTTP ng-state.")
    return results


def extract_live_betclic_odds() -> List[Dict[str, Any]]:
    # 1. Extracteur SSR HTTP direct (rapide, fiable, sans dépendance Chrome)
    ssr_matches = extract_betclic_ssr_http()
    if len(ssr_matches) >= 15:
        return ssr_matches

    # 2. Fallback Puppeteer Stealth si SSR incomplet
    script_path = os.path.join(ROOT_DIR, 'scripts', 'pipeline', 'extractors', 'run_puppeteer_extractor.cjs')
    print(f"[BetclicCollector] Fallback Puppeteer multi-ligues ({len(ssr_matches)} matchs SSR)...")
    try:
        proc = subprocess.run(['node', script_path], capture_output=True, text=True, encoding='utf-8', timeout=300, check=True)
        raw_output = proc.stdout.strip()
        lines = raw_output.split('\n')
        json_line = None
        for l in reversed(lines):
            if l.startswith('[') and l.endswith(']'):
                json_line = l
                break
        if json_line:
            matches = json.loads(json_line)
            print(f"[BetclicCollector] {len(matches)} rencontres Betclic récupérées via Puppeteer.")
            # Fusionner avec SSR
            seen = {f"{m['homeTeam']}_vs_{m['awayTeam']}" for m in ssr_matches}
            for m in matches:
                k = f"{m['homeTeam']}_vs_{m['awayTeam']}"
                if k not in seen:
                    seen.add(k)
                    ssr_matches.append(m)
            return ssr_matches
        else:
            print(f"[BetclicCollector] Aucun JSON trouvé dans la sortie : {raw_output[:200]}")
            return ssr_matches
    except Exception as e:
        print(f"[BetclicCollector] Erreur d'exécution de l'extracteur Puppeteer : {e}")
        return ssr_matches

def ingest_betclic_odds_to_database_and_app_data():
    init_odds_schema()
    raw_matches = extract_live_betclic_odds()
    now_utc = datetime.datetime.utcnow().isoformat() + 'Z'
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    valid_odds_count = 0
    quarantine_count = 0
    updated_in_app = 0

    with open(APP_DATA_PATH, 'r', encoding='utf-8') as f:
        app_data = json.load(f)

    schedule = app_data.get('fullSchedule', [])
    
    master_odds_path = os.path.join(ROOT_DIR, 'src', 'data', 'compiled', 'closing_odds_master.json')
    master_odds = {'updatedAt': now_utc, 'odds': {}, 'byTeams': {}}
    if os.path.exists(master_odds_path):
        try:
            with open(master_odds_path, 'r', encoding='utf-8') as f_mo:
                loaded = json.load(f_mo)
                if isinstance(loaded, dict):
                    master_odds['odds'] = loaded.get('odds', {})
                    master_odds['byTeams'] = loaded.get('byTeams', {})
        except Exception:
            pass

    for rm in raw_matches:
        raw_home = rm['homeTeam']
        raw_away = rm['awayTeam']
        norm_home = normalize_team_name(raw_home)
        norm_away = normalize_team_name(raw_away)
        comp_code = rm['competition']
        odds = rm['odds']

        h_odd = float(odds['home'])
        d_odd = float(odds['draw'])
        a_odd = float(odds['away'])

        validation = validate_odds_record(norm_home, norm_away, h_odd, d_odd, a_odd)

        if not validation['is_valid']:
            quarantine_count += 1
            cursor.execute("""
                INSERT INTO sys_odds_quarantine (raw_match_name, competition_id, raw_odds_payload, rejection_reason)
                VALUES (?, ?, ?, ?)
            """, (f"{raw_home} vs {raw_away}", comp_code, json.dumps(odds), '; '.join(validation['anomalies'])))
            continue

        valid_odds_count += 1
        margin_pct = validation['margin_pct']
        payout_trj = validation['payout_rate_trj']

        clean_nh = clean_team_str(norm_home)
        clean_na = clean_team_str(norm_away)

        # 1. Recherche prioritaire dans app_data.json fullSchedule (priorité aux matchs dans les 14 jours)
        found_m = None
        candidates_schedule = []
        for m in schedule:
            m_h_norm = normalize_team_name(m.get('homeTeam', ''))
            m_a_norm = normalize_team_name(m.get('awayTeam', ''))
            m_h_clean = clean_team_str(m_h_norm)
            m_a_clean = clean_team_str(m_a_norm)
            
            h_ok = (m_h_clean == clean_nh or (len(clean_nh) >= 4 and clean_nh in m_h_clean) or (len(m_h_clean) >= 4 and m_h_clean in clean_nh))
            a_ok = (m_a_clean == clean_na or (len(clean_na) >= 4 and clean_na in m_a_clean) or (len(m_a_clean) >= 4 and m_a_clean in clean_na))
            
            # Éviter faux positif Lille vs Lillestrøm
            if ('lille' in [clean_nh, m_h_clean]) and ('lillestrom' in [clean_nh, m_h_clean]):
                h_ok = False
            if ('lille' in [clean_na, m_a_clean]) and ('lillestrom' in [clean_na, m_a_clean]):
                a_ok = False
                
            if h_ok and a_ok:
                candidates_schedule.append(m)

        if candidates_schedule:
            def date_dist(item):
                try:
                    d_str = (item.get('matchDate') or item.get('date') or datetime.date.today().strftime('%Y-%m-%d'))[:10]
                    target_dt = datetime.datetime.strptime(d_str, '%Y-%m-%d').date()
                    delta = (target_dt - datetime.date.today()).days
                    # Privilégier les matchs à venir entre -1 et 14 jours
                    if -1 <= delta <= 14:
                        return max(0, delta)
                    elif delta < -1:
                        return 100 + abs(delta)
                    else:
                        return 20 + delta
                except Exception:
                    return 999
            candidates_schedule.sort(key=date_dist)
            found_m = candidates_schedule[0]

        # 2. Recherche dans SQLite fact_matches
        cursor.execute("""
            SELECT match_id, competition_id, home_team_id, away_team_id, home_team_name, away_team_name, match_date 
            FROM fact_matches 
            WHERE season = '2026-2027'
            ORDER BY match_date ASC
        """)
        all_season_matches = cursor.fetchall()
        
        matched_row = None
        candidates_db = []
        for r in all_season_matches:
            r_mid, r_cid, r_hid, r_aid, r_hname, r_aname, r_mdate = r
            cr_h = clean_team_str(normalize_team_name(r_hname))
            cr_a = clean_team_str(normalize_team_name(r_aname))
            
            h_ok = (cr_h == clean_nh or (len(clean_nh) >= 4 and clean_nh in cr_h) or (len(cr_h) >= 4 and cr_h in clean_nh))
            a_ok = (cr_a == clean_na or (len(clean_na) >= 4 and clean_na in cr_a) or (len(cr_a) >= 4 and cr_a in clean_na))
            if ('lille' in [clean_nh, cr_h]) and ('lillestrom' in [clean_nh, cr_h]):
                h_ok = False
            if ('lille' in [clean_na, cr_a]) and ('lillestrom' in [clean_na, cr_a]):
                a_ok = False
                
            if h_ok and a_ok:
                candidates_db.append(r)

        if candidates_db:
            def db_dist(item):
                try:
                    d_str = (item[6] or datetime.date.today().strftime('%Y-%m-%d'))[:10]
                    target_dt = datetime.datetime.strptime(d_str, '%Y-%m-%d').date()
                    delta = (target_dt - datetime.date.today()).days
                    if -1 <= delta <= 14:
                        return max(0, delta)
                    elif delta < -1:
                        return 100 + abs(delta)
                    else:
                        return 20 + delta
                except Exception:
                    return 999
            candidates_db.sort(key=db_dist)
            matched_row = candidates_db[0]

        # Harmonisation de l'identifiant de match
        if found_m:
            match_id = found_m['id']
            comp_id = found_m.get('league') or comp_code
        elif matched_row:
            match_id = matched_row[0]
            comp_id = matched_row[1] or comp_code
        else:
            match_id = f"betclic_{clean_nh[:3].upper()}_{clean_na[:3].upper()}_{datetime.date.today().strftime('%Y%m%d')}"
            comp_id = comp_code

        h_id = matched_row[2] if matched_row else (found_m.get('homeTeamId') if found_m else f"CLUB_{norm_home.upper().replace(' ', '_')}")
        a_id = matched_row[3] if matched_row else (found_m.get('awayTeamId') if found_m else f"CLUB_{norm_away.upper().replace(' ', '_')}")
        db_home_name = matched_row[4] if matched_row else (found_m.get('homeTeam') if found_m else norm_home)
        db_away_name = matched_row[5] if matched_row else (found_m.get('awayTeam') if found_m else norm_away)

        if found_m or matched_row:
            cursor.execute("""
                DELETE FROM dim_match_closing_odds 
                WHERE match_id LIKE 'betclic_%' 
                AND home_team_name IN (?, ?, ?, ?) AND away_team_name IN (?, ?, ?, ?)
            """, (norm_home, raw_home, db_home_name, clean_nh, norm_away, raw_away, db_away_name, clean_na))

        snap_id = f"snap_{match_id}_{int(datetime.datetime.utcnow().timestamp())}"
        cursor.execute("""
            INSERT OR REPLACE INTO fact_odds_snapshots 
            (snapshot_id, match_id, competition_id, bookmaker, market_type, odd_home, odd_draw, odd_away, margin_pct, payout_rate_trj, phase, is_closing_line, is_valid, validation_note, captured_at_utc)
            VALUES (?, ?, ?, 'BETCLIC', '1N2', ?, ?, ?, ?, ?, 'PRE_MATCH_STEP', 0, 1, 'QUALITY_GATE_CERTIFIED', ?)
        """, (snap_id, match_id, comp_id, h_odd, d_odd, a_odd, margin_pct, payout_trj, now_utc))

        cursor.execute("""
            INSERT INTO dim_match_closing_odds 
            (match_id, competition_id, home_team_id, away_team_id, home_team_name, away_team_name, opening_odd_1, opening_odd_n, opening_odd_2, opening_timestamp_utc, closing_odd_1, closing_odd_n, closing_odd_2, closing_margin_pct, closing_timestamp_utc, odds_status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
            ON CONFLICT(match_id) DO UPDATE SET
                closing_odd_1 = excluded.closing_odd_1,
                closing_odd_n = excluded.closing_odd_n,
                closing_odd_2 = excluded.closing_odd_2,
                closing_margin_pct = excluded.closing_margin_pct,
                closing_timestamp_utc = excluded.closing_timestamp_utc,
                odds_status = 'ACTIVE',
                updated_at = excluded.updated_at
        """, (match_id, comp_id, h_id, a_id, db_home_name, db_away_name, h_odd, d_odd, a_odd, now_utc, h_odd, d_odd, a_odd, margin_pct, now_utc, now_utc))

        # Enregistrement persistant dans master_odds
        master_odds['odds'][match_id] = {
            'matchId': match_id,
            'competitionId': comp_id,
            'homeTeam': db_home_name,
            'awayTeam': db_away_name,
            'odds': {'home': h_odd, 'draw': d_odd, 'away': a_odd},
            'marginPct': margin_pct,
            'payoutTrj': payout_trj,
            'oddsStatus': 'ACTIVE',
            'updatedAt': now_utc
        }
        team_key = f"{clean_nh}__{clean_na}"
        master_odds['byTeams'][team_key] = master_odds['odds'][match_id]

        if found_m:
            odds_obj = { 'home': h_odd, 'draw': d_odd, 'away': a_odd }
            found_m['betclicOdds'] = odds_obj
            found_m['oddsStatus'] = 'ACTIVE'
            found_m['oddsMarginPct'] = margin_pct
            found_m['oddsTrjPct'] = payout_trj
            found_m['lastOddsRefresh'] = now_utc

            # Recalcul dynamique des Value Bets si probabilités présentes
            probs = found_m.get('probabilities')
            if probs and isinstance(probs, dict):
                def parse_prob(val):
                    if isinstance(val, (int, float)):
                        return float(val)
                    if isinstance(val, str):
                        return float(val.replace('%', '').strip())
                    return 0.0

                p_h = parse_prob(probs.get('home', 0))
                p_d = parse_prob(probs.get('draw', 0))
                p_a = parse_prob(probs.get('away', 0))

                v_bets = []
                for mkt, code, label, b_odd, m_prob, t_name in [
                    ('Résultat 1N2', '1', 'Victoire Domicile', h_odd, p_h, found_m.get('homeTeam', norm_home)),
                    ('Résultat 1N2', 'N', 'Match Nul', d_odd, p_d, 'Nul'),
                    ('Résultat 1N2', '2', 'Victoire Extérieur', a_odd, p_a, found_m.get('awayTeam', norm_away)),
                ]:
                    if b_odd > 1.0 and m_prob > 0:
                        implied = 1.0 / b_odd
                        model_dec = m_prob / 100.0
                        edge = ((model_dec - implied) / implied) * 100.0
                        if edge >= 2.0:
                            v_bets.append({
                                'market': mkt,
                                'selection': code,
                                'selection_label': label,
                                'side': f"{code} ({label})",
                                'team': t_name,
                                'bookmaker_odds': round(b_odd, 2),
                                'odd': round(b_odd, 2),
                                'betclic_odd': round(b_odd, 2),
                                'model_probability': f"{m_prob:.1f}%",
                                'model_prob': f"{m_prob:.1f}%",
                                'edge_percentage': f"+{edge:.1f}%",
                                'edge': f"+{edge:.1f}%",
                                'stake_recommendation': f"{(1.0 + edge * 0.25):.1f}%",
                                'is_value': True
                            })
                found_m['valueBets'] = v_bets

            updated_in_app += 1

    conn.commit()
    conn.close()

    # Synchroniser également nextMatches avec le fullSchedule fraîchement mis à jour
    today_str = datetime.date.today().strftime('%Y-%m-%d')
    upcoming_from_today = [m for m in schedule if (m.get('matchDate') or m.get('date') or '') >= today_str and m.get('status') in ['LIVE', 'SCHEDULED']]
    app_data['nextMatches'] = upcoming_from_today[:15] if upcoming_from_today else [m for m in schedule if m.get('status') in ['LIVE', 'SCHEDULED']][:15]

    with open(APP_DATA_PATH, 'w', encoding='utf-8') as f:
        json.dump(app_data, f, ensure_ascii=False, separators=(',', ':'))

    # Persistance de sécurité dans closing_odds_master.json
    master_odds['updatedAt'] = now_utc
    os.makedirs(os.path.dirname(master_odds_path), exist_ok=True)
    with open(master_odds_path, 'w', encoding='utf-8') as f_mo:
        json.dump(master_odds, f_mo, ensure_ascii=False, indent=2)

    print(f"\n=======================================================")
    print(f" [INGESTION REPORT] Synchronisation Cotes Betclic Réelles")
    print(f"   - Cotes certifiées et insérées en base : {valid_odds_count}")
    print(f"   - Cotes rejetées / mises en quarantaine : {quarantine_count}")
    print(f"   - Matchs mis à jour dans app_data.json   : {updated_in_app}")
    print(f"=======================================================\n")

    # 🛡️ Contrôle de qualité récolte : Règle des 5 jours (Horizon J0 à J+5)
    today_dt = datetime.date.today()
    horizon_dt = today_dt + datetime.timedelta(days=5)
    supported_codes = {'EUR-CL', 'EUR-EL', 'EUR-ECL', 'FRA-L1', 'ENG-PL', 'ESP-LL', 'ITA-SA', 'GER-BL'}
    
    print("-------------------------------------------------------")
    print(f" 🛡️  CONTRÔLE RÉCOLTE HORIZON 5 JOURS ({today_dt} au {horizon_dt})")
    print("-------------------------------------------------------")
    
    near_matches = []
    for m in schedule:
        if m.get('league') in supported_codes and m.get('status') == 'SCHEDULED':
            d_str = (m.get('matchDate') or m.get('date') or '')[:10]
            try:
                m_dt = datetime.datetime.strptime(d_str, '%Y-%m-%d').date()
                if today_dt <= m_dt <= horizon_dt:
                    near_matches.append((m_dt, m))
            except Exception:
                pass
    
    near_matches.sort(key=lambda x: (x[0], x[1].get('league', '')))
    
    has_odds = []
    missing_odds = []
    for m_dt, m in near_matches:
        h = m.get('homeTeam')
        a = m.get('awayTeam')
        l = m.get('league')
        odds = m.get('betclicOdds')
        if odds:
            has_odds.append(f"  [COTE ACTIVE] {m_dt} ({l}) {h} vs {a} -> {odds.get('home')} / {odds.get('draw')} / {odds.get('away')}")
        else:
            missing_odds.append(f"  [COTE ABSENTE] {m_dt} ({l}) {h} vs {a}")

    print(f"Total rencontres programmées sous 5 jours : {len(near_matches)}")
    print(f"  - Avec cotes Betclic certifiées : {len(has_odds)}")
    print(f"  - Sans cote Betclic disponible  : {len(missing_odds)}")

    print("\nÉchantillon des rencontres couvertes avec cotes réelles :")
    for l in has_odds[:15]:
        print(l)

    if missing_odds:
        print("\nRencontres sous 5 jours sans cote Betclic (hors offre bookmaker) :")
        for l in missing_odds[:10]:
            print(l)
    print("-------------------------------------------------------\n")

if __name__ == '__main__':
    ingest_betclic_odds_to_database_and_app_data()
