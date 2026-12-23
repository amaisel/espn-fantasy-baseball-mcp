# ESPN Fantasy Baseball MCP server.
# Derived from KBThree13/mcp_espn_ff (MIT, Copyright (c) 2025 Kyle Brogan). See LICENSE.
import datetime
import functools
import json
import logging
import os
import re
import sys
import time
import traceback
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, unquote

import requests
from espn_api.baseball import League as ESPNLeague
from espn_api.baseball.constant import POSITION_MAP, PRO_TEAM_MAP, STATS_MAP
from espn_api.requests.espn_requests import ESPNAccessDenied, ESPNInvalidLeague
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

logging.basicConfig(level=logging.INFO)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CURRENT_YEAR = datetime.datetime.now().year
SESSION_ID = "default_session"
LEAGUE_TTL_SECONDS = 300  # also used for MLB's player list
MAX_WORKERS = 8  # requests to ESPN or MLB at the same time

ACCESS_HELP = ("ESPN denied access to this league. If it is private, set ESPN_S2 and ESPN_SWID in your config "
               "(or use the authenticate tool). If they are already set, the cookies may have expired or belong "
               "to an account that is not in the league.")


# --- Keeping cookies out of output -------------------------------------------

_secrets = set()  # every cookie value seen, so redact() can remove it


def clean_cookie(value) -> str:
    """A cookie value without whitespace. Cookies never contain any, and a pasted line
    break would make the HTTP library quote the value in an escaped form redact() misses."""
    return re.sub(r'\s+', '', str(value or ''))


def remember_secret(value):
    """Register a cookie value, and the forms it may be printed in, for redaction."""
    value = clean_cookie(value)
    for form in (value, value.strip('{}')):
        if len(form) >= 8:  # shorter is not a real cookie, and would garble other text
            _secrets.update({form, quote(form, safe=''), unquote(form)})


def redact(text) -> str:
    """Replace any known cookie value in text."""
    text = str(text)
    for name in ('ESPN_S2', 'ESPN_SWID'):
        remember_secret(os.getenv(name))
    for secret in sorted(_secrets, key=len, reverse=True):
        text = re.sub(re.escape(secret), '[REDACTED]', text, flags=re.IGNORECASE)
    return text


def log_error(message):
    """Log to stderr, where Claude Desktop picks it up. stdout belongs to the MCP protocol."""
    print(redact(message), file=sys.stderr)


def tool_error(action: str, error: Exception) -> str:
    """Log an exception with cookies removed and return the message to show the user."""
    if isinstance(error, (ESPNAccessDenied, LeagueAccessError)):
        # older espn_api versions put both cookies in ESPNAccessDenied text, so it is never used
        log_error(f"Error {action}: ESPN denied access")
        return ACCESS_HELP
    log_error(f"Error {action}: {error}")
    if isinstance(error, LeagueNotFoundError):
        return redact(error)
    log_error(''.join(traceback.format_exception(error)))
    return redact(f"Error {action}: {error}")


class LeagueAccessError(Exception):
    """ESPN refused the request. Raised in place of ESPNAccessDenied, which can contain cookies."""


class LeagueNotFoundError(Exception):
    """ESPN has no such league for that season."""


# --- Configuration -----------------------------------------------------------

def load_secrets():
    """Load secrets.json, else .env, from the working directory or next to this file."""
    folders = [os.getcwd(), SCRIPT_DIR]

    for path in [os.path.join(folder, 'secrets.json') for folder in folders]:
        if not os.path.exists(path):
            continue
        try:
            with open(path, 'r') as f:
                values = {key: str(value) for key, value in json.load(f).items() if value is not None}
        except Exception as e:
            log_error(f"Error reading {path}: {type(e).__name__}")
            continue
        for key, value in values.items():
            os.environ.setdefault(key, value)
        log_error(f"Loaded {sorted(values)} from {path}")
        return

    for path in [os.path.join(folder, '.env') for folder in folders]:
        if not os.path.exists(path):
            continue
        try:
            with open(path, 'r') as f:
                lines = f.read().splitlines()
        except Exception as e:
            log_error(f"Error reading {path}: {type(e).__name__}")
            continue
        for line in lines:
            line = line.strip().removeprefix('export ')
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"\''))
        log_error(f"Loaded environment variables from {path}")
        return


# --- ESPN --------------------------------------------------------------------

class League(ESPNLeague):
    """espn_api League that keeps ESPN's raw response, which has fields the library drops."""

    raw: Dict[str, Any] = {}

    def _fetch_league(self):
        self.lineups = {}  # scoring period -> active_lineups() for that day
        self.raw = super()._fetch_league()
        return self.raw


class ESPNFantasyBaseballAPI:
    def __init__(self):
        self.leagues = {}  # cache key -> (time fetched, League)
        self.credentials = {}

    def get_league(self, session_id, league_id, year=CURRENT_YEAR):
        """Get a league, reusing one fetched in the last LEAGUE_TTL_SECONDS."""
        session = self.credentials.get(session_id, {})
        if not session and not (os.getenv('ESPN_S2') and os.getenv('ESPN_SWID')):
            load_secrets()  # the file may have been added since startup
        espn_s2 = clean_cookie(session.get('espn_s2') or os.getenv('ESPN_S2'))
        swid = clean_cookie(session.get('swid') or os.getenv('ESPN_SWID'))

        now = time.monotonic()
        self.leagues = {k: v for k, v in self.leagues.items() if now - v[0] < LEAGUE_TTL_SECONDS}
        cache_key = (league_id, year, espn_s2, swid)
        if cache_key not in self.leagues:
            log_error(f"Fetching league {league_id}, year {year}")
            denied = False
            try:
                league = League(league_id=league_id, year=year, espn_s2=espn_s2, swid=swid)
            except ESPNAccessDenied:
                denied = True
            except ESPNInvalidLeague:
                # ESPN gives the same answer for a wrong ID and for a league not renewed that season
                raise LeagueNotFoundError(
                    f"League {league_id} was not found for {year}. Check the league ID, or try an earlier year: "
                    "a league that has not been set up for a season is not found for it.") from None
            if denied:  # raised outside the except block so the original is not chained to it
                raise LeagueAccessError(ACCESS_HELP)
            self.leagues[cache_key] = (now, league)
        return self.leagues[cache_key][1]

    def store_credentials(self, session_id, espn_s2, swid):
        """Store credentials for a session"""
        remember_secret(espn_s2)
        remember_secret(swid)
        self.credentials[session_id] = {'espn_s2': espn_s2, 'swid': swid}

    def clear_credentials(self, session_id):
        """Clear credentials for a session, and any league data fetched with them"""
        self.credentials.pop(session_id, None)
        self.leagues.clear()


def find_team(league, team_id):
    """Find a team by its ESPN ID. IDs can have gaps, so they are not list positions."""
    return next((team for team in league.teams if team.team_id == team_id), None)


def unknown_team(league, team_id) -> str:
    ids = ', '.join(f"{team.team_id} ({team.team_name})" for team in league.teams)
    return f"No team with ID {team_id} in this league. Teams: {ids}"


def owner_names(team) -> List[str]:
    """Owner names only: ESPN's member IDs are the members' SWID cookie values."""
    return [f"{o.get('firstName', '')} {o.get('lastName', '')}".strip() or o.get('displayName', 'Unknown')
            for o in team.owners]


def last_matchup_period(league) -> int:
    """Highest matchup period in the league's settings or schedule."""
    periods = [int(p) for p in league.settings.matchup_periods or {}]
    periods += [m.get('matchupPeriodId') or 0 for m in league.raw.get('schedule', [])]
    return max(periods, default=league.settings.reg_season_count)


def is_category_league(league) -> bool:
    scoring_type = league.settings.scoring_type or ''
    return scoring_type == 'ROTO' or 'CATEGOR' in scoring_type


# --- Dates of a matchup ------------------------------------------------------

def scoring_period_calendar(league) -> Optional[Tuple[int, int]]:
    """Work out which date each ESPN scoring period is, from ESPN's own pro schedule.

    A baseball scoring period is one day. Each game in the schedule carries its scoring period
    and start time, so date ordinal minus period is constant. Returns that constant and the
    period of the main opening day (some seasons start with a few games abroad a week earlier).
    """
    offsets, games = Counter(), Counter()
    for team_schedule in league._get_all_pro_schedule().values():
        for period, period_games in team_schedule.items():
            for game in period_games:
                # US Eastern date: the season is played in daylight time, UTC-4
                start = datetime.datetime.fromtimestamp(game['date'] / 1000, datetime.timezone.utc)
                date = (start - datetime.timedelta(hours=4)).date()
                offsets[date.toordinal() - int(period)] += 1
                games[int(period)] += 1
    if not offsets:
        return None
    offset, count = offsets.most_common(1)[0]
    if count < 0.9 * sum(offsets.values()):
        return None
    opening = min(p for p, n in games.items() if n >= max(games.values()) / 2)
    return offset, opening


def matchup_dates(league, week: int) -> Optional[Tuple[datetime.date, datetime.date, str]]:
    """Start date, end date and where they came from, for a matchup period. None if unknown."""
    calendar = scoring_period_calendar(league)
    if calendar is None:
        return None
    offset, opening = calendar

    def to_date(period):
        return datetime.date.fromordinal(offset + period)

    # ESPN lists a matchup's scoring periods only under pointsByScoringPeriod, if at all
    periods = {int(period)
               for matchup in league.raw.get('schedule', []) if matchup.get('matchupPeriodId') == week
               for side in ('home', 'away')
               for period in (matchup.get(side) or {}).get('pointsByScoringPeriod') or {}}
    if periods:
        return to_date(min(periods)), to_date(max(periods)), "the scoring days ESPN lists for this matchup so far"

    # Otherwise count Monday-Sunday weeks. matchup_periods holds week numbers, not days:
    # {"22": [22], "23": [23, 24]} means matchup 23 lasts two weeks.
    def week_numbers(period):
        return (league.settings.matchup_periods or {}).get(str(period)) or [period]

    today = league.scoringPeriodId
    current_weeks = week_numbers(league.currentMatchupPeriod)
    if league.firstScoringPeriod <= today <= league.finalScoringPeriod and len(current_weeks) == 1:
        anchor, anchor_week = to_date(today), current_weeks[0]
    else:
        anchor, anchor_week = to_date(opening), 1
    monday = anchor - datetime.timedelta(days=anchor.weekday())

    first, last = min(week_numbers(week)), max(week_numbers(week))
    start = monday + datetime.timedelta(weeks=first - anchor_week)
    end = monday + datetime.timedelta(weeks=last - anchor_week, days=6)
    season_start = to_date(league.firstScoringPeriod)
    start = season_start if first == 1 else max(start, season_start)
    end = min(end, to_date(league.finalScoringPeriod))
    if end < start:
        return None
    return start, end, ("APPROXIMATE: counted in Monday-Sunday weeks because ESPN did not list this matchup's days. "
                        "Can be off by a week or more around a long opening or All-Star matchup. Check the dates on "
                        "ESPN and pass start_date and end_date if they differ")


# --- Lineups -----------------------------------------------------------------

def active_lineups(data: Dict) -> Dict[int, List[Tuple[str, Any, str]]]:
    """Team ID -> (name, MLB team, slot) of each player not on the bench or IL, from an ESPN roster response."""
    lineups = {}
    for team in data['teams']:
        lineups[team['id']] = lineup = []
        for entry in team['roster'].get('entries') or []:
            slot = POSITION_MAP.get(entry.get('lineupSlotId'), '')
            if slot not in ('BE', 'IL'):
                player = entry['playerPoolEntry']['player']
                pro_team = player.get('proTeamId')
                lineup.append((player['fullName'], PRO_TEAM_MAP.get(pro_team, pro_team), slot))
    return lineups


def fetch_lineups(league, period: int):
    """Put the lineups of one past day in league.lineups. On failure, log it and leave the day out."""
    try:
        data = league.espn_request.league_get(params={'view': 'mRoster', 'scoringPeriodId': period})
        if data.get('scoringPeriodId') != period:
            raise ValueError("ESPN answered for another day")
        league.lineups[period] = active_lineups(data)
    except Exception as e:  # only the type: ESPNAccessDenied text can hold cookies
        log_error(f"No lineups for scoring period {period}: {type(e).__name__}")


def daily_lineups(league, start: datetime.date, end: datetime.date) -> Tuple[Dict[datetime.date, Dict], Dict[str, str]]:
    """Each day's active_lineups(), and which days had to use another day's lineup: {day: lineup used}.

    Today and later days use the current lineup. A past day ESPN does not return uses the closest day it did.
    """
    dates = [start + datetime.timedelta(days=n) for n in range((end - start).days + 1)]
    current, today = active_lineups(league.raw), league.scoringPeriodId
    try:
        calendar = scoring_period_calendar(league)
    except Exception as e:
        log_error(f"No ESPN calendar: {type(e).__name__}")
        calendar = None
    if calendar is None:
        return dict.fromkeys(dates, current), {str(date): "latest lineup" for date in dates}

    periods = {date: date.toordinal() - calendar[0] for date in dates}
    past = [period for period in periods.values() if period < today]
    with ThreadPoolExecutor(MAX_WORKERS) as pool:
        list(pool.map(lambda period: fetch_lineups(league, period), [p for p in past if p not in league.lineups]))

    known = {period: league.lineups[period] for period in past if period in league.lineups}
    known[today] = current
    lineups, replaced = {}, {}
    for date, period in periods.items():
        used = min(known, key=lambda p: abs(p - period)) if period < today else today
        lineups[date] = known[used]
        if period < today and used != period:
            replaced[str(date)] = ("latest lineup" if used == today else
                                   f"lineup of {datetime.date.fromordinal(calendar[0] + used)}")
    return lineups, replaced


# --- Scoring categories ------------------------------------------------------

def _ratio(top, bottom):
    return top / bottom if bottom else None


def _obp(t):
    return _ratio(t['hits'] + t['baseOnBalls'] + t['hitByPitch'],
                  t['atBats'] + t['baseOnBalls'] + t['hitByPitch'] + t['sacFlies'])


def _total_bases(t):
    return t['hits'] + t['doubles'] + 2 * t['triples'] + 3 * t['homeRuns']


def _ops(t):
    obp, slg = _obp(t), _ratio(_total_bases(t), t['atBats'])
    return None if obp is None or slg is None else obp + slg


HIT, PIT = 'hitting', 'pitching'
OBP_FIELDS = ('hits', 'baseOnBalls', 'hitByPitch', 'atBats', 'sacFlies')
TB_FIELDS = ('hits', 'doubles', 'triples', 'homeRuns')

# ESPN stat ID -> (group, MLB game log fields it needs, function of the summed fields).
# None as the function means "the single field". Innings are summed as outs.
WEEKLY_STATS = {
    0: (HIT, ('atBats',), None),
    1: (HIT, ('hits',), None),
    2: (HIT, ('hits', 'atBats'), lambda t: _ratio(t['hits'], t['atBats'])),
    3: (HIT, ('doubles',), None),
    4: (HIT, ('triples',), None),
    5: (HIT, ('homeRuns',), None),
    8: (HIT, TB_FIELDS, _total_bases),
    9: (HIT, TB_FIELDS + ('atBats',), lambda t: _ratio(_total_bases(t), t['atBats'])),
    10: (HIT, ('baseOnBalls',), None),
    17: (HIT, OBP_FIELDS, _obp),
    18: (HIT, OBP_FIELDS + TB_FIELDS, _ops),
    20: (HIT, ('runs',), None),
    21: (HIT, ('rbi',), None),
    23: (HIT, ('stolenBases',), None),
    24: (HIT, ('caughtStealing',), None),
    25: (HIT, ('stolenBases', 'caughtStealing'), lambda t: t['stolenBases'] - t['caughtStealing']),
    27: (HIT, ('strikeOuts',), None),
    34: (PIT, ('outs',), None),
    37: (PIT, ('hits',), None),
    39: (PIT, ('baseOnBalls',), None),
    41: (PIT, ('hits', 'baseOnBalls', 'outs'), lambda t: _ratio(3 * (t['hits'] + t['baseOnBalls']), t['outs'])),
    45: (PIT, ('earnedRuns',), None),
    46: (PIT, ('homeRuns',), None),
    47: (PIT, ('earnedRuns', 'outs'), lambda t: _ratio(27 * t['earnedRuns'], t['outs'])),
    48: (PIT, ('strikeOuts',), None),
    49: (PIT, ('strikeOuts', 'outs'), lambda t: _ratio(27 * t['strikeOuts'], t['outs'])),
    53: (PIT, ('wins',), None),
    54: (PIT, ('losses',), None),
    57: (PIT, ('saves',), None),
    60: (PIT, ('holds',), None),
    63: (PIT, ('qualityStarts',), None),
    82: (PIT, ('strikeOuts', 'baseOnBalls'), lambda t: _ratio(t['strikeOuts'], t['baseOnBalls'])),
    83: (PIT, ('saves', 'holds'), lambda t: t['saves'] + t['holds']),
}
GAME_FIELDS = {group: {field for g, fields, _ in WEEKLY_STATS.values() if g == group for field in fields}
               for group in (HIT, PIT)}
DEFAULT_STATS = [20, 5, 21, 23, 17, 53, 57, 48, 47, 41]  # R HR RBI SB OBP W SV K ERA WHIP

SCORING_FORMATS = {
    'H2H_CATEGORY': "Head-to-Head Categories",
    'H2H_MOST_CATEGORIES': "Head-to-Head Most Categories",
    'H2H_POINTS': "Head-to-Head Points",
}


def stat_name(stat_id: int) -> str:
    """espn_api's name for an ESPN stat ID. It names 12 and 42 both HBP; 42 is the pitcher's."""
    return 'P_HBP' if stat_id == 42 else STATS_MAP.get(stat_id, f"stat {stat_id}")


def scoring_items(league) -> List[Dict]:
    """The stats this league scores, from its ESPN settings."""
    scoring = league.raw.get('settings', {}).get('scoringSettings', {})
    return [item for item in scoring.get('scoringItems') or [] if 'statId' in item]


# --- MLB Stats API -----------------------------------------------------------

# espn_api team abbreviation -> MLB Stats API team ID
MLB_TEAM_IDS = {
    'Ari': 109, 'Atl': 144, 'Bal': 110, 'Bos': 111, 'ChC': 112, 'ChW': 145, 'Cin': 113, 'Cle': 114, 'Col': 115,
    'Det': 116, 'Hou': 117, 'KC': 118, 'LAA': 108, 'LAD': 119, 'Mia': 146, 'Mil': 158, 'Min': 142, 'NYM': 121,
    'NYY': 147, 'Oak': 133, 'Phi': 143, 'Pit': 134, 'SD': 135, 'SF': 137, 'Sea': 136, 'StL': 138, 'TB': 139,
    'Tex': 140, 'Tor': 141, 'Wsh': 120,
}


def normalize_name(name: str) -> str:
    """Lowercase, without accents, punctuation or a Jr./Sr./II suffix."""
    name = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().lower()
    name = re.sub(r"[^a-z ]", '', name.replace('-', ' '))
    return ' '.join(re.sub(r' (jr|sr|ii|iii|iv)$', '', name.strip()).split())


class PlayerLookupError(Exception):
    """A player's stats could not be fetched, so they must not be counted as zero."""


class MLBStatsAPI:
    """MLB Stats API game logs"""

    def __init__(self):
        self.base_url = "https://statsapi.mlb.com/api/v1"
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': 'Fantasy Baseball MCP Server'})
        self.seasons = {}  # year -> (time fetched, season_players())

    def _get(self, path: str, params: Dict) -> Dict:
        try:
            response = self.session.get(f"{self.base_url}{path}", params=params, timeout=10)
        except requests.exceptions.RequestException as e:
            raise PlayerLookupError(f"MLB API request failed ({type(e).__name__})")
        if response.status_code != 200:
            raise PlayerLookupError(f"MLB API returned HTTP {response.status_code}")
        return response.json()

    def season_players(self, year: int) -> Dict[str, List[Dict]]:
        """Everyone on MLB's list for a season, by normalized name. currentTeam is their (last) team that season."""
        now = time.monotonic()
        if year not in self.seasons or now - self.seasons[year][0] >= LEAGUE_TTL_SECONDS:
            players = defaultdict(list)
            for person in self._get("/sports/1/players", {
                'season': year, 'fields': 'people,id,fullName,currentTeam,primaryPosition,type',
            }).get('people') or []:
                players[normalize_name(person.get('fullName', ''))].append(person)
            self.seasons[year] = (now, players)
        return self.seasons[year][1]

    def find_player(self, name: str, pro_team: str, group: str, year: int) -> int:
        """MLB ID for an ESPN player. Players who share a name are told apart by MLB team, then role."""
        people = self.season_players(year).get(normalize_name(name))
        if not people:
            # Not in the majors that season, or listed under another form of the name. The search only
            # knows today's team, which could point to the wrong player, so it is not asked for.
            people = self._get("/people/search", {'names': name}).get('people') or []
        exact = [p for p in people if normalize_name(p.get('fullName', '')) == normalize_name(name)]
        if not people:
            raise PlayerLookupError("not found in the MLB API")
        if not exact and len(people) > 1:
            raise PlayerLookupError("no exact name match in the MLB API")
        people = exact or people

        def is_pitcher(person):
            position = person.get('primaryPosition', {}).get('type')
            return None if position in (None, 'Two-Way Player') else position == 'Pitcher'

        for matches in (
            lambda p: p.get('currentTeam', {}).get('id') == MLB_TEAM_IDS.get(pro_team, -1),
            lambda p: is_pitcher(p) in (None, group == PIT),
            lambda p: p.get('active', True),  # only in search results
        ):
            if len(people) > 1:
                people = [p for p in people if matches(p)] or people
        if len(people) > 1:
            raise PlayerLookupError(f"{len(people)} MLB players match this name")
        return people[0]['id']

    def get_player_games(self, name: str, pro_team: str, group: str, start: datetime.date,
                         end: datetime.date) -> List[Tuple[str, Dict]]:
        """A player's regular season games between two dates, as (date, line), for 'hitting' or 'pitching'."""
        data = self._get(f"/people/{self.find_player(name, pro_team, group, start.year)}/stats", {
            'stats': 'gameLog',
            'group': group,
            'season': start.year,
            'startDate': start.isoformat(),
            'endDate': end.isoformat(),
            'gameType': 'R',
        })
        return [(split['date'], split['stat'])
                for block in data.get('stats') or []
                if block.get('group', {}).get('displayName', group) == group
                for split in block.get('splits') or []
                # Check the date here too, in case the API ignores the range
                if start.isoformat() <= split['date'] <= end.isoformat()]


def parse_outs(innings) -> int:
    """'6.1' innings is 6 and 1/3, or 19 outs."""
    whole, _, thirds = str(innings).partition('.')
    return 3 * int(whole or 0) + int(thirds or 0)


def add_games(totals: Counter, missing: set, games: List[Dict], group: str):
    """Add game lines to totals, noting in missing any field a game line does not have."""
    for game in games:
        line = dict(game)
        if 'inningsPitched' in line:
            line['outs'] = parse_outs(line['inningsPitched'])
        if {'gamesStarted', 'outs', 'earnedRuns'} <= line.keys():
            line['qualityStarts'] = int(int(line['gamesStarted']) == 1 and line['outs'] >= 18
                                        and int(line['earnedRuns']) <= 3)
        for field in GAME_FIELDS[group]:
            if field in line:
                totals[field] += int(line[field])
            else:
                missing.add(field)


def active_days(lineups: Dict[datetime.date, Dict], team_id: int) -> Tuple[Dict[Tuple, set], Dict[str, str]]:
    """The days each player was in a team's active lineup: {(name, MLB team, group): days}, and players left out."""
    days, failed = defaultdict(set), {}
    for date, teams in lineups.items():
        for name, pro_team, slot in teams.get(team_id, []):
            if slot:
                days[name, pro_team, PIT if slot in ('P', 'SP', 'RP') else HIT].add(date.isoformat())
            else:
                failed[name] = "in a lineup slot espn_api does not recognize"
    return days, failed


def league_weekly_stats(league, stat_ids: List[int], lineups: Dict[datetime.date, Dict]) -> List[Dict[str, Any]]:
    """team_weekly_stats() for every team, given each day's lineups."""
    start, end = min(lineups), max(lineups)
    mlb_api.season_players(start.year)  # once, before the workers need it; without it nobody can be looked up
    active = {team.team_id: active_days(lineups, team.team_id) for team in league.teams}
    with ThreadPoolExecutor(MAX_WORKERS) as pool:
        games = {player: pool.submit(mlb_api.get_player_games, *player, start, end)
                 for player in {player: None for days, _ in active.values() for player in days}}
    return [team_weekly_stats(team, stat_ids, *active[team.team_id], games) for team in league.teams]


def team_weekly_stats(team, stat_ids: List[int], days: Dict[Tuple, set], failed: Dict[str, str],
                      games: Dict[Tuple, Any]) -> Dict[str, Any]:
    """Sum batting lines for the days a player was an active hitter and pitching lines for days as a pitcher.

    days and failed come from active_days(); games has a finished Future of get_player_games() per player.
    """
    totals = {HIT: Counter(), PIT: Counter()}
    missing = {HIT: set(), PIT: set()}
    counted = Counter()
    failed_groups = set()

    for player, dates in days.items():
        name, _, group = player
        try:
            add_games(totals[group], missing[group],
                      [line for date, line in games[player].result() if date in dates], group)
            counted[group] += 1
        except Exception as e:
            log_error(f"No stats for {name}: {type(e).__name__}: {e}")
            failed[name] = str(e) if isinstance(e, PlayerLookupError) else "unexpected MLB API response"
            failed_groups.add(group)

    stats = {}
    for stat_id in stat_ids:
        group, fields, compute = WEEKLY_STATS[stat_id]
        if missing[group] & set(fields) or (group in failed_groups and not counted[group]):
            value = None
        else:
            value = compute(totals[group]) if compute else totals[group][fields[0]]
        stats[stat_name(stat_id)] = ("n/a" if value is None else
                                     f"{value:.3f}" if isinstance(value, float) else str(value))

    result = {
        "team_name": team.team_name.strip(),
        "players_counted": sum(counted.values()),
        "category_stats": stats,
    }
    if failed:
        result["incomplete"] = "Totals leave out players_missing"
        result["players_missing"] = failed
    return result


# --- MCP server --------------------------------------------------------------

class RedactingMCP(FastMCP):
    async def call_tool(self, name, arguments):
        """Argument validation errors quote the arguments, which for authenticate are cookies."""
        try:
            return await super().call_tool(name, arguments)
        except Exception as e:
            message = redact(e)
        if name == 'authenticate':
            message = "Invalid arguments: authenticate takes espn_s2 and swid, both text."
        raise ToolError(message)


load_secrets()
log_error(f"ESPN_S2 is {'SET' if os.getenv('ESPN_S2') else 'NOT_SET'}, "
          f"ESPN_SWID is {'SET' if os.getenv('ESPN_SWID') else 'NOT_SET'}")

mcp = RedactingMCP("espn-fantasy-baseball")
api = ESPNFantasyBaseballAPI()
mlb_api = MLBStatsAPI()


def espn_tool(action: str):
    """Register a tool that returns errors as text, with cookies removed from everything it returns."""
    def register(func):
        @mcp.tool()
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            try:
                return redact(await func(*args, **kwargs))
            except Exception as e:
                return tool_error(action, e)
        return wrapper
    return register


@espn_tool("connecting to ESPN")
async def check_connection() -> str:
    """Check if the MCP server can connect to the league in ESPN_LEAGUE_ID."""
    league_id = (os.getenv('ESPN_LEAGUE_ID') or '').strip()
    if not league_id:
        return ("ESPN_LEAGUE_ID is not set. Add it to your environment, .env or secrets.json "
                "(the number after leagueId= in your ESPN league URL).")
    if not league_id.isdigit():
        return "ESPN_LEAGUE_ID must be a number."
    league = api.get_league(SESSION_ID, int(league_id), CURRENT_YEAR)
    return f"Successfully connected to league: {league.settings.name} (ID: {league_id})."


@espn_tool("storing credentials")
async def authenticate(espn_s2: str, swid: str) -> str:
    """Store ESPN cookies for this session. They pass through the chat, so prefer ESPN_S2/ESPN_SWID in the config.

    Args:
        espn_s2: The espn_s2 cookie value from your ESPN account
        swid: The SWID cookie value from your ESPN account
    """
    if not espn_s2.strip() or not swid.strip():
        return "Both espn_s2 and swid are needed. Nothing was stored."
    api.store_credentials(SESSION_ID, espn_s2.strip(), swid.strip())
    return ("Cookies stored for this session. They have not been checked with ESPN yet; "
            "use check_connection or any league tool to test them.")


@espn_tool("retrieving league")
async def get_league_info(league_id: int, year: int = CURRENT_YEAR) -> str:
    """Get a league's name, teams, scoring format, scoring categories and current week.

    Args:
        league_id: The ESPN fantasy baseball league ID
        year: Optional year for historical data (defaults to current season)
    """
    league = api.get_league(SESSION_ID, league_id, year)
    scoring_type = league.settings.scoring_type
    info = {
        "name": league.settings.name,
        "year": league.year,
        "current_week": league.currentMatchupPeriod,
        "team_count": len(league.teams),
        "teams": [{"team_id": team.team_id, "team_name": team.team_name} for team in league.teams],
        "scoring_type": scoring_type,
        "league_format": SCORING_FORMATS.get(scoring_type, scoring_type),
    }
    items = scoring_items(league)
    if not items:
        info["categories"] = "ESPN did not return this league's scoring categories"
    elif is_category_league(league):
        info["categories"] = [stat_name(item['statId']) for item in items]
    else:
        info["scoring_stats"] = {stat_name(item['statId']): item.get('points') for item in items}
    return str(info)


@espn_tool("retrieving team roster")
async def get_team_roster(league_id: int, team_id: int, year: int = CURRENT_YEAR) -> str:
    """Get a team's current roster.

    Args:
        league_id: The ESPN fantasy baseball league ID
        team_id: The team's ESPN ID (get_league_info lists them; IDs can have gaps)
        year: Optional year for historical data (defaults to current season)
    """
    league = api.get_league(SESSION_ID, league_id, year)
    team = find_team(league, team_id)
    if not team:
        return unknown_team(league, team_id)
    return str({
        "team_name": team.team_name,
        "owner": owner_names(team),
        "wins": team.wins,
        "losses": team.losses,
        "ties": team.ties,
        "roster": [{
            "name": player.name,
            "position": player.position,
            "proTeam": player.proTeam,
            "points": player.total_points,
            "projected_points": player.projected_total_points,
            "stats": player.stats,
        } for player in team.roster],
    })


@espn_tool("retrieving team info")
async def get_team_info(league_id: int, team_id: int, year: int = CURRENT_YEAR) -> str:
    """Get a team's record, standing, division and transaction counts.

    Args:
        league_id: The ESPN fantasy baseball league ID
        team_id: The team's ESPN ID (get_league_info lists them; IDs can have gaps)
        year: Optional year for historical data (defaults to current season)
    """
    league = api.get_league(SESSION_ID, league_id, year)
    team = find_team(league, team_id)
    if not team:
        return unknown_team(league, team_id)
    raw_team = next((t for t in league.raw.get('teams', []) if t.get('id') == team_id), {})
    transactions = raw_team.get('transactionCounter') or {}
    return str({
        "team_name": team.team_name,
        "owner": owner_names(team),
        "division": team.division_name,
        "wins": team.wins,
        "losses": team.losses,
        "ties": team.ties,
        "standing": team.standing,
        "final_standing": team.final_standing or "not final",
        "acquisitions": transactions.get('acquisitions', "n/a"),
        "drops": transactions.get('drops', "n/a"),
        "trades": transactions.get('trades', "n/a"),
    })


@espn_tool("retrieving player stats")
async def get_player_stats(league_id: int, player_name: str, year: int = CURRENT_YEAR) -> str:
    """Get stats for a player on a team in the league.

    Args:
        league_id: The ESPN fantasy baseball league ID
        player_name: Name, or part of the name, of the player to search for
        year: Optional year for historical data (defaults to current season)
    """
    league = api.get_league(SESSION_ID, league_id, year)
    players = [(player, team) for team in league.teams for player in team.roster]
    matches = ([m for m in players if normalize_name(m[0].name) == normalize_name(player_name)]
               or [m for m in players if player_name.lower() in m[0].name.lower()])
    if not matches:
        return f"Player '{player_name}' is not on a roster in league {league_id}"
    results = [{
        "name": player.name,
        "fantasy_team": team.team_name,
        "position": player.position,
        "team": player.proTeam,
        "points": player.total_points,
        "projected_points": player.projected_total_points,
        "stats": player.stats,
        "injured": player.injured,
    } for player, team in matches]
    if len(results) == 1:
        return str(results[0])
    if len(results) <= 3:
        return f"{len(results)} players match '{player_name}': {results}"
    names = ', '.join(f"{r['name']} ({r['team']})" for r in results)
    return f"{len(results)} players match '{player_name}'. Use a fuller name: {names}"


@espn_tool("retrieving league standings")
async def get_league_standings(league_id: int, year: int = CURRENT_YEAR) -> str:
    """Get current standings for a league, in ESPN's order.

    Args:
        league_id: The ESPN fantasy baseball league ID
        year: Optional year for historical data (defaults to current season)
    """
    league = api.get_league(SESSION_ID, league_id, year)
    standings = []
    for rank, team in enumerate(league.standings(), 1):
        games = team.wins + team.losses + team.ties
        standings.append({
            "rank": rank,
            "team_name": team.team_name,
            "owner": owner_names(team),
            "wins": team.wins,
            "losses": team.losses,
            "ties": team.ties,
            "win_percentage": f"{(team.wins + team.ties / 2) / games:.3f}" if games else "0.000",
        })
    return str(standings)


@espn_tool("retrieving matchup information")
async def get_matchup_info(league_id: int, week: Optional[int] = None, year: int = CURRENT_YEAR) -> str:
    """Get matchups and scores for a week. Category scores count a tied category as half.

    Args:
        league_id: The ESPN fantasy baseball league ID
        week: The matchup week number (defaults to ESPN's current week)
        year: Optional year for historical data (defaults to current season)
    """
    league = api.get_league(SESSION_ID, league_id, year)
    if week is None:
        week = league.currentMatchupPeriod
    last_week = last_matchup_period(league)
    if not 1 <= week <= last_week:
        return f"Invalid week number. Must be between 1 and {last_week}"

    # Read the raw schedule: league.scoreboard() fails if any team has a bye that week
    schedule = league.espn_request.league_get(params={'view': 'mMatchup'}).get('schedule', [])
    schedule = [m for m in schedule if m.get('matchupPeriodId') == week]
    if not schedule:
        return f"No matchup data available for week {week}"
    if not any(m.get('home') or m.get('away') for m in schedule):
        return "This league has no head-to-head matchups. Use get_league_standings instead."

    def score(side):
        if not is_category_league(league):
            return side.get('totalPointsLive', side.get('totalPoints', 0))
        cumulative = side.get('cumulativeScore') or {}
        return cumulative.get('wins', 0) + cumulative.get('ties', 0) / 2

    matchups = []
    for number, matchup in enumerate(schedule, 1):
        result = {"matchup": number}
        names = {}
        for side in ('home', 'away'):
            data = matchup.get(side)
            if not data:
                result[f"{side}_team"] = "BYE"
                continue
            team = find_team(league, data['teamId'])
            names[side] = team.team_name if team else f"Team {data['teamId']}"
            result[f"{side}_team"] = names[side]
            result[f"{side}_score"] = score(data)
            if team:
                result[f"{side}_record"] = f"{team.wins}-{team.losses}-{team.ties}"
        winner = matchup.get('winner')
        if len(names) == 2:
            result["winner"] = {'HOME': names['home'], 'AWAY': names['away'], 'TIE': "Tie"}.get(winner, "TBD")
        matchups.append(result)

    return f"Week {week} Matchup Results: " + str({
        "week": week,
        "league_name": league.settings.name,
        "matchups": matchups,
    })


@espn_tool("retrieving accurate weekly stats")
async def get_accurate_weekly_stats(league_id: int, week: Optional[int] = None, year: int = CURRENT_YEAR,
                                    start_date: Optional[str] = None, end_date: Optional[str] = None) -> str:
    """Get each team's category totals for a week, summed from MLB Stats API game logs.

    Counts a player only on the days ESPN has them in the team's active lineup. If ESPN does not return
    a day's lineup, another day's is used and lineup_fallback says so. ESPN often does not say which days a
    week covers; the result then says its dates are approximate. Pass start_date and end_date (from the
    league's page on ESPN) for exact totals.

    Args:
        league_id: The ESPN fantasy baseball league ID
        week: The matchup week number (defaults to ESPN's current week)
        year: Optional year for historical data (defaults to current season)
        start_date: Optional first day to count, YYYY-MM-DD. Overrides the dates worked out from week
        end_date: Optional last day to count, YYYY-MM-DD
    """
    league = api.get_league(SESSION_ID, league_id, year)

    if start_date or end_date:
        try:
            start, end = (datetime.date.fromisoformat(d or '') for d in (start_date, end_date))
        except ValueError:
            return "start_date and end_date must both be given, as YYYY-MM-DD"
        if start > end or start.year != year or end.year != year:
            return f"start_date must not be after end_date, and both must be in {year}"
        label, source = "Custom Dates", "start_date and end_date"
        result = {}
    else:
        if week is None:
            week = league.currentMatchupPeriod
        last_week = last_matchup_period(league)
        if not 1 <= week <= last_week:
            return f"Invalid week number. Must be between 1 and {last_week}"
        dates = matchup_dates(league, week)
        if dates is None:
            return (f"Could not work out the dates of week {week} from ESPN's data. "
                    "Pass start_date and end_date from the league's page on ESPN.")
        start, end, source = dates
        label = f"Week {week}"
        result = {"week": week}

    stat_ids = [item['statId'] for item in scoring_items(league)]
    notes = []
    if not stat_ids:
        stat_ids = DEFAULT_STATS
        notes.append("ESPN did not return this league's categories; showing R, HR, RBI, SB, OBP, W, SV, K, ERA, WHIP")
    elif not is_category_league(league):
        notes.append("Not a category league: these are raw totals of the stats it scores, not fantasy points")
    unsupported = [stat_name(stat_id) for stat_id in stat_ids if stat_id not in WEEKLY_STATS]
    stat_ids = [stat_id for stat_id in stat_ids if stat_id in WEEKLY_STATS]

    lineups, replaced = daily_lineups(league, start, end)
    teams = league_weekly_stats(league, stat_ids, lineups)
    if not any(team["players_counted"] for team in teams) and any("players_missing" in team for team in teams):
        reasons = {reason for team in teams for reason in team.get("players_missing", {}).values()}
        return f"Error retrieving accurate weekly stats: no player's stats could be fetched ({'; '.join(sorted(reasons))})"

    result.update({
        "date_range": f"{start} to {end}",
        "dates_from": source,
        "league_name": league.settings.name,
        "data_source": "MLB Stats API",
        "teams": teams,
    })
    if replaced:
        result["lineup_fallback"] = {
            "warning": "ESPN's lineup could not be fetched for these days, so totals may be off",
            "lineup_used": replaced,
        }
    if unsupported:
        result["unsupported_categories"] = unsupported
    if notes:
        result["notes"] = notes
    return f"{label} Accurate Baseball Stats (MLB API): {result}"


@espn_tool("logging out")
async def logout() -> str:
    """Clear stored authentication credentials for this session."""
    api.clear_credentials(SESSION_ID)
    return ("Session credentials have been cleared. Note: ESPN_S2/ESPN_SWID from the environment, "
            ".env or secrets.json will still be used on the next request.")


if __name__ == "__main__":
    log_error("Starting MCP server...")
    mcp.run()
