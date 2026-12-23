"""Tests against mocked HTTP. The responses are written by hand from what espn_api parses;
they are not recordings of ESPN or MLB."""
import asyncio
import copy
import datetime
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import pytest
import requests
from espn_api.requests.espn_requests import ESPNAccessDenied

import espn_fantasy_server as server

ROOT = Path(__file__).parent.parent
S2, SWID = 'SECRET%2Fs2+VALUE', '{SECRET-SWID-1234}'
OPENING = datetime.date(2025, 3, 27)  # a Thursday, scoring period 1


class Response:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return copy.deepcopy(self.body)


def player(name, slot, position=8, pro_team=10):
    return {'lineupSlotId': slot, 'playerPoolEntry': {'player': {
        'fullName': name, 'id': 1, 'defaultPositionId': position, 'eligibleSlots': [slot], 'proTeamId': pro_team,
        'stats': []}}}


def team(team_id, wins, ties, seed, roster=()):
    record = {'wins': wins, 'losses': 3, 'ties': ties, 'pointsFor': 0, 'pointsAgainst': 0,
              'streakLength': 0, 'streakType': 'NONE'}
    return {'id': team_id, 'abbrev': f'T{team_id}', 'name': f'Team {team_id}', 'divisionId': 0,
            'record': dict.fromkeys(('overall', 'home', 'away', 'division'), record), 'playoffSeed': seed,
            'rankCalculatedFinal': 0, 'owners': [SWID] if team_id == 1 else [],
            'transactionCounter': {'acquisitions': 7, 'drops': 6, 'trades': 1}, 'roster': {'entries': list(roster)}}


def side(team_id, wins, ties=1):
    return {'teamId': team_id, 'totalPoints': 100.5 + team_id,
            'cumulativeScore': {'wins': wins, 'losses': 0, 'ties': ties, 'scoreByStat': {'5': {'score': 3}}}}


def game(date, **stats):
    return {'date': date, 'stat': stats}


BAT = dict(runs=1, homeRuns=1, rbi=2, stolenBases=0, hits=2, atBats=7, baseOnBalls=1, hitByPitch=1, sacFlies=1,
           doubles=0, triples=0, caughtStealing=0, strikeOuts=3)
PITCH = dict(wins=1, losses=0, saves=0, holds=0, strikeOuts=7, inningsPitched='5.1', earnedRuns=2, hits=4,
             baseOnBalls=2, homeRuns=0, gamesStarted=1)


class World:
    """Mocked ESPN and MLB state that a test can change before calling a tool."""

    def __init__(self):
        self.espn_status = self.mlb_status = 200
        self.requests = []
        self.lineups = {}  # scoring period -> roster entries by team ID; other days have the current rosters
        self.failed_periods = set()  # days whose lineups ESPN does not return
        self.league = {
            'id': 1, 'seasonId': 2025, 'scoringPeriodId': 40, 'draftDetail': {'drafted': False},
            'status': {'currentMatchupPeriod': 6, 'firstScoringPeriod': 1, 'finalScoringPeriod': 186,
                       'previousSeasons': []},
            'members': [{'id': SWID, 'firstName': 'Pat', 'lastName': 'Owner', 'displayName': 'pat'}],
            'teams': [team(1, 9, 0, 3, [player('Hit One', 5), player('Pitch One', 13, 1), player('Bench Guy', 16)]),
                      team(2, 8, 4, 1, [player('Hit Two', 5)]),
                      team(4, 5, 0, 2), team(5, 1, 0, 4)],
            'schedule': [{'matchupPeriodId': w, 'winner': 'UNDECIDED', 'home': side(1, 6), 'away': side(2, 3)}
                         for w in (3, 6, 23)],
            'settings': {
                'name': 'Mock League', 'size': 4,
                'scheduleSettings': {'matchupPeriodCount': 22, 'playoffTeamCount': 4, 'playoffSeedingRule': 'X',
                                     'matchupPeriods': {**{str(w): [w] for w in range(1, 23)}, '23': [23, 24]}},
                'tradeSettings': {'vetoVotesRequired': 4}, 'draftSettings': {'keeperCount': 0},
                'scoringSettings': {'scoringType': 'H2H_CATEGORY', 'matchupTieRule': 'N',
                                    'playoffMatchupTieRule': 'N',
                                    'scoringItems': [{'statId': i, 'points': 1.0} for i in server.DEFAULT_STATS]},
                'acquisitionSettings': {'isUsingAcquisitionBudget': False}}}
        # Two games a day at 7:10pm and 10:10pm Eastern; the second is already the next day in UTC
        def start(period, hour):
            day = datetime.datetime.combine(OPENING, datetime.time(), datetime.timezone.utc)
            return int((day + datetime.timedelta(days=period - 1, hours=hour + 4, minutes=10)).timestamp() * 1000)
        self.pro_schedule = {'settings': {'proTeams': [
            {'id': t, 'proGamesByScoringPeriod': {str(p): [{'date': start(p, hour)}] for p in range(1, 187)}}
            for t, hour in ((1, 19), (2, 22))]}}
        self.search_only = {}  # name -> people the search finds who are not on the season's player list
        self.people = {name: [{'id': i, 'fullName': name}]
                       for i, name in enumerate(('Hit One', 'Pitch One', 'Hit Two'), 1)}
        self.games = {1: [game('2025-04-28', **BAT)], 2: [game('2025-04-28', **PITCH)], 3: []}

    def get(self, url, params=None, **kwargs):
        self.requests.append((url, params))
        if 'statsapi.mlb.com' in url:
            if self.mlb_status != 200:
                return Response({}, self.mlb_status)
            if url.endswith('/sports/1/players'):
                return Response({'people': [person for people in self.people.values() for person in people]})
            if 'search' in url:
                return Response({'people': self.search_only.get(params['names'], [])})
            return Response({'stats': [{'splits': self.games[int(re.search(r'people/(\d+)/', url)[1])]}]})
        if self.espn_status != 200:
            return Response({}, self.espn_status)
        if url.endswith('/players'):
            return Response([])
        if (params or {}).get('view') == 'proTeamSchedules_wl':
            return Response(self.pro_schedule)
        if (params or {}).get('view') == 'mRoster':
            period = params['scoringPeriodId']
            if period in self.failed_periods:
                return Response({}, 500)
            changed = self.lineups.get(period, {})
            return Response({'scoringPeriodId': period, 'teams': [
                {'id': t['id'], 'roster': {'entries': changed.get(t['id'], t['roster']['entries'])}}
                for t in self.league['teams']]})
        return Response(self.league)

    def search_params(self, path):
        return next(params for url, params in self.requests if path in url)


@pytest.fixture
def world(monkeypatch, tmp_path):
    mock = World()
    monkeypatch.setattr(requests, 'get', mock.get)
    monkeypatch.setattr(requests.Session, 'get', lambda self, url, **kwargs: mock.get(url, **kwargs))
    monkeypatch.setattr(server, 'api', server.ESPNFantasyBaseballAPI())
    monkeypatch.setattr(server, 'mlb_api', server.MLBStatsAPI())
    monkeypatch.setattr(server, 'load_secrets', lambda: None)
    monkeypatch.setenv('ESPN_S2', S2)
    monkeypatch.setenv('ESPN_SWID', SWID)
    monkeypatch.setenv('ESPN_LEAGUE_ID', '1')
    return mock


def call(tool, **args):
    """Call a tool through FastMCP, as a client would."""
    if tool not in ('check_connection', 'authenticate', 'logout'):
        args = {'league_id': 1, 'year': 2025, **args}
    result = asyncio.run(server.mcp.call_tool(tool, args))
    content = result[0] if isinstance(result, tuple) else result
    return content[0].text


def weekly(**args):
    """The result dict of get_accurate_weekly_stats."""
    text = call('get_accurate_weekly_stats', **args)
    assert '(MLB API): ' in text, text
    return eval(text.split('(MLB API): ', 1)[1])


def stats(result, index=0):
    return result['teams'][index]['category_stats']


# --- Cookies ---

LEAGUE_TOOLS = [('get_league_info', {}), ('get_team_roster', {'team_id': 1}), ('get_team_info', {'team_id': 1}),
                ('get_player_stats', {'player_name': 'x'}), ('get_league_standings', {}), ('get_matchup_info', {}),
                ('get_accurate_weekly_stats', {}), ('check_connection', {})]


def assert_no_cookies(*texts):
    for text in texts:
        for secret in (S2, 'SECRET/s2+VALUE', SWID.strip('{}')):
            assert secret.lower() not in text.lower()


@pytest.mark.parametrize('tool,args', LEAGUE_TOOLS)
@pytest.mark.parametrize('error', [ESPNAccessDenied, ValueError])
def test_cookies_in_exceptions_stay_out_of_output_and_logs(world, monkeypatch, capsys, caplog, tool, args, error):
    def fail(*_, **__):
        try:
            raise KeyError(f"inner {SWID}")
        except KeyError as inner:
            raise error(f"League 1 cannot be accessed with espn_s2={S2} and swid={SWID}") from inner
    monkeypatch.setattr('espn_api.requests.espn_requests.EspnFantasyRequests.checkRequestStatus', fail)
    text = call(tool, **args)
    captured = capsys.readouterr()
    assert_no_cookies(text, captured.out, captured.err, caplog.text)
    if error is ESPNAccessDenied:
        assert text == server.ACCESS_HELP


def test_access_error_carries_no_cookie_in_its_chain(world, monkeypatch):
    def fail(*_, **__):
        raise ESPNAccessDenied(f"{S2} {SWID}")
    monkeypatch.setattr('espn_api.requests.espn_requests.EspnFantasyRequests.checkRequestStatus', fail)
    with pytest.raises(server.LeagueAccessError) as caught:
        server.api.get_league('s', 1, 2025)
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert_no_cookies(''.join(traceback.format_exception(caught.value)))


def test_line_breaks_in_cookies_are_removed_before_use(world, monkeypatch):
    """http.client quotes a header with a line break in escaped form, which redact() would miss."""
    seen = {}

    def league(**kwargs):
        seen.update(kwargs)
        raise ValueError('stop')
    monkeypatch.setattr(server, 'League', league)
    call('authenticate', espn_s2='AEBfirsthalf\nSECONDhalf%2Fz', swid='{SECRET-\nSWID-1234}')
    call('get_league_info')
    assert (seen['espn_s2'], seen['swid']) == ('AEBfirsthalfSECONDhalf%2Fz', SWID)


def test_roto_is_a_category_league(world):
    world.league['settings']['scoringSettings']['scoringType'] = 'ROTO'
    assert "'categories'" in call('get_league_info')


def test_member_ids_are_not_returned_as_owners(world):
    # ESPN identifies league members by SWID, so the signed-in user's owner entry holds their cookie
    world.league['teams'][1]['owners'] = ['{OTHER-SWID}']
    world.league['members'].append({'id': '{OTHER-SWID}', 'displayName': 'sam'})
    for text in (call('get_team_roster', team_id=2), call('get_team_info', team_id=2), call('get_league_standings')):
        assert 'OTHER-SWID' not in text
        assert 'sam' in text
    assert 'Pat Owner' in call('get_team_info', team_id=1)


@pytest.mark.parametrize('args', [{'espn_s2': 'ONLYCOOKIE'}, {'espn_s2': ['ONLYCOOKIE'], 'swid': 'x'}])
def test_authenticate_argument_errors_do_not_echo_cookies(world, capsys, args):
    with pytest.raises(Exception) as caught:
        call('authenticate', **args)
    captured = capsys.readouterr()
    assert 'ONLYCOOKIE' not in ''.join(traceback.format_exception(caught.value)) + captured.out + captured.err


def test_authenticate_does_not_claim_success(world):
    text = call('authenticate', espn_s2='new-s2', swid='{new-swid}')
    assert 'successful' not in text and 'not been checked' in text
    assert server.api.credentials[server.SESSION_ID]['espn_s2'] == 'new-s2'
    assert 'Nothing was stored' in call('authenticate', espn_s2='', swid='{x}')


def test_private_league_without_cookies(world, monkeypatch):
    monkeypatch.delenv('ESPN_S2')
    monkeypatch.delenv('ESPN_SWID')
    world.espn_status = 401
    assert call('get_league_info') == server.ACCESS_HELP


# --- Leagues and teams ---

def test_league_not_found_suggests_an_earlier_year(world):
    world.espn_status = 404
    text = call('get_league_info', year=2026)
    assert text.startswith('League 1 was not found for 2026.') and 'try an earlier year' in text
    assert 'does not exist' not in text
    assert 'was not found for' in call('check_connection')


def test_check_connection(world):
    assert 'Successfully connected to league: Mock League' in call('check_connection')


def test_team_info(world):
    info = eval(call('get_team_info', team_id=2))
    assert (info['wins'], info['losses'], info['ties'], info['standing']) == (8, 3, 4, 1)
    assert (info['acquisitions'], info['drops'], info['trades']) == (7, 6, 1)


@pytest.mark.parametrize('tool', ['get_team_roster', 'get_team_info'])
def test_team_ids_can_have_gaps(world, tool):
    assert "'team_name': 'Team 5'" in call(tool, team_id=5)
    assert 'No team with ID 3' in call(tool, team_id=3)


def test_standings_use_espn_order_and_count_ties(world):
    standings = eval(call('get_league_standings'))
    assert [t['team_name'] for t in standings] == ['Team 2', 'Team 4', 'Team 1', 'Team 5']
    assert (standings[0]['ties'], standings[0]['win_percentage']) == (4, '0.667')


def test_league_cache_expires(world, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(server.time, 'monotonic', lambda: now[0])
    call('get_league_info')
    world.league['settings']['name'] = 'Renamed'
    assert 'Mock League' in call('get_league_info')
    now[0] += server.LEAGUE_TTL_SECONDS + 1
    assert 'Renamed' in call('get_league_info')


def test_league_info_reads_espn_week_and_categories(world):
    scoring = world.league['settings']['scoringSettings']
    scoring['scoringItems'] = [{'statId': i} for i in (20, 63, 42, 999)]
    info = eval(call('get_league_info'))
    assert info['current_week'] == 6
    assert info['categories'] == ['R', 'QS', 'P_HBP', 'stat 999']
    scoring.update(scoringType='H2H_POINTS', scoringItems=[{'statId': 5, 'points': 4.0}])
    server.api.leagues.clear()
    info = eval(call('get_league_info'))
    assert info['league_format'] == 'Head-to-Head Points' and info['scoring_stats'] == {'HR': 4.0}


def test_player_search_reports_every_match(world):
    assert "'name': 'Hit One'" in call('get_player_stats', player_name='hit one')
    both = call('get_player_stats', player_name='hit')
    assert 'Hit One' in both and 'Hit Two' in both


# --- Matchups ---

def matchups(**args):
    return eval(call('get_matchup_info', **args).split('Results: ', 1)[1])


def test_matchup_defaults_to_espn_current_week(world):
    result = matchups()
    assert result['week'] == 6
    assert (result['matchups'][0]['home_score'], result['matchups'][0]['away_score']) == (6.5, 3.5)
    assert result['matchups'][0]['winner'] == 'TBD'


def test_matchup_with_a_bye(world):
    world.league['schedule'].append({'matchupPeriodId': 3, 'winner': 'HOME', 'home': side(4, 6)})
    result = matchups(week=3)['matchups']
    assert len(result) == 2 and result[1]['away_team'] == 'BYE'


def test_points_league_scores(world):
    world.league['settings']['scoringSettings']['scoringType'] = 'H2H_POINTS'
    for matchup in world.league['schedule']:
        matchup['winner'] = 'AWAY'
        for name in ('home', 'away'):
            del matchup[name]['cumulativeScore']
    result = matchups(week=3)['matchups'][0]
    assert (result['home_score'], result['away_score'], result['winner']) == (101.5, 102.5, 'Team 2')


def test_week_must_be_in_the_league_schedule(world):
    assert 'between 1 and 23' in call('get_matchup_info', week=24)


# --- Dates ---

def dates(week):
    start, end, source = server.matchup_dates(server.api.get_league('s', 1, 2025), week)
    return start.isoformat(), end.isoformat(), source.startswith('APPROXIMATE')


def test_scoring_periods_are_eastern_days(world):
    league = server.api.get_league('s', 1, 2025)
    assert server.scoring_period_calendar(league) == (OPENING.toordinal() - 1, 1)


def test_dates_from_espn_scoring_days(world):
    # An opening matchup of 11 days, which a Monday-Sunday calendar gets wrong
    world.league['schedule'].append({'matchupPeriodId': 1, 'home': {
        **side(1, 1), 'pointsByScoringPeriod': {str(p): 1.0 for p in range(1, 12)}}})
    assert dates(1) == ('2025-03-27', '2025-04-06', False)


def test_dates_are_labelled_approximate_when_espn_lists_no_days(world):
    # Scoring period 40 is Monday, May 5, in matchup 6
    assert dates(6) == ('2025-05-05', '2025-05-11', True)
    assert dates(5) == ('2025-04-28', '2025-05-04', True)
    assert dates(1)[0] == '2025-03-27'
    assert dates(23) == ('2025-09-01', '2025-09-14', True)
    assert 'APPROXIMATE' in weekly(week=5)['dates_from']


def test_finished_season_counts_weeks_from_main_opening_day(world):
    world.league['scoringPeriodId'] = 200
    for period in ('1', '2'):  # two early games abroad
        del world.pro_schedule['settings']['proTeams'][0]['proGamesByScoringPeriod'][period]
        world.pro_schedule['settings']['proTeams'][1]['proGamesByScoringPeriod'][period] = []
    world.pro_schedule['settings']['proTeams'][0]['proGamesByScoringPeriod']['3'] *= 4
    assert dates(1) == ('2025-03-27', '2025-03-30', True)
    assert dates(2) == ('2025-03-31', '2025-04-06', True)


def test_no_dates_asks_for_them(world):
    world.pro_schedule = {'settings': {'proTeams': []}}
    assert 'Pass start_date and end_date' in call('get_accurate_weekly_stats', week=3)
    result = weekly(start_date='2025-04-28', end_date='2025-05-04')
    assert result['date_range'] == '2025-04-28 to 2025-05-04'
    assert len(result['lineup_fallback']['lineup_used']) == 7  # scoring days unknown, so lineups are too
    assert 'must both be given' in call('get_accurate_weekly_stats', start_date='2025-04-28')
    assert 'must be in 2025' in call('get_accurate_weekly_stats', start_date='2024-04-28', end_date='2024-05-04')


# --- Weekly stats ---

def test_weekly_totals(world):
    world.games[2].append(game('2025-05-01', **{**PITCH, 'wins': 0, 'saves': 1, 'strikeOuts': 1, 'hits': 1,
                                               'inningsPitched': '0.2', 'earnedRuns': 0, 'baseOnBalls': 0}))
    world.games[1].append(game('2025-05-05', **BAT))  # the next week, in case MLB ignores the date range
    result = weekly(week=5)
    # OBP = (2 H + 1 BB + 1 HBP) / (7 AB + 1 BB + 1 HBP + 1 SF); ERA and WHIP over 6.0 innings
    assert stats(result) == {'R': '1', 'HR': '1', 'RBI': '2', 'SB': '0', 'OBP': '0.400',
                             'W': '1', 'SV': '1', 'K': '8', 'ERA': '3.000', 'WHIP': '1.167'}
    assert result['teams'][0]['players_counted'] == 2  # not the bench player
    assert 'incomplete' not in result['teams'][0]


@pytest.mark.parametrize('slot', [13, 14, 15])
def test_every_pitcher_slot_counts_as_pitching(world, slot):
    world.league['teams'][0]['roster']['entries'][1]['lineupSlotId'] = slot
    result = stats(weekly(week=5))
    assert (result['W'], result['K'], result['ERA'], result['OBP']) == ('1', '7', '3.375', '0.400')


def test_runs_allowed_without_an_out_still_count(world):
    world.league['teams'][0]['roster']['entries'].append(player('Hit Two', 15, 11))
    world.games[3] = [game('2025-04-29', **{**PITCH, 'inningsPitched': '0.0', 'earnedRuns': 3})]
    assert stats(weekly(week=5))['ERA'] == f"{5 * 27 / 16:.3f}"


def test_no_innings_is_not_a_zero_era(world):
    world.games[2] = []
    result = stats(weekly(week=5))
    assert (result['W'], result['ERA'], result['WHIP']) == ('0', 'n/a', 'n/a')


def test_mlb_outage_is_an_error(world):
    world.mlb_status = 503
    text = call('get_accurate_weekly_stats', week=5)
    assert text.startswith('Error') and 'HTTP 503' in text


def test_missing_players_are_listed(world):
    world.people['Pitch One'] = []
    first = weekly(week=5)['teams'][0]
    assert first['players_missing'] == {'Pitch One': 'not found in the MLB API'}
    assert (first['category_stats']['R'], first['category_stats']['W']) == ('1', 'n/a')


def test_categories_come_from_league_settings(world):
    world.league['settings']['scoringSettings']['scoringItems'] = [{'statId': i} for i in (2, 63, 83, 72, 48)]
    world.games[2] = [game('2025-04-28', **{**PITCH, 'inningsPitched': '6.0', 'holds': 1})]
    result = weekly(week=5)
    assert stats(result) == {'AVG': '0.286', 'QS': '1', 'SVHD': '1', 'K': '7'}
    assert result['unsupported_categories'] == ['E']


def test_field_missing_from_mlb_is_not_counted_as_zero(world):
    world.games[1] = [game('2025-04-28', **{k: v for k, v in BAT.items() if k != 'sacFlies'})]
    result = stats(weekly(week=5))
    assert (result['OBP'], result['R']) == ('n/a', '1')


def test_mlb_request_names_season_and_group(world):
    weekly(week=5)
    params = world.search_params('/people/2/stats')
    assert (params['season'], params['group']) == (2025, 'pitching')


def test_players_sharing_a_name(world):
    # proTeamId 10 is the Yankees, MLB team 147
    world.people['Hit One'] = [{'id': 9, 'fullName': 'Hit One', 'currentTeam': {'id': 119}},
                               {'id': 1, 'fullName': 'Hít One Jr.', 'currentTeam': {'id': 147}}]
    assert stats(weekly(week=5))['R'] == '1'
    for person in world.people['Hit One']:
        del person['currentTeam']
    server.mlb_api.seasons.clear()
    assert weekly(week=5)['teams'][0]['players_missing'] == {'Hit One': '2 MLB players match this name'}


def test_same_name_player_traded_since(world):
    # Hit One was a Yankee (147) that season. Today's team, which only the search gives, is another one,
    # and his namesake is the Yankee now.
    world.people['Hit One'] = [{'id': 1, 'fullName': 'Hit One', 'currentTeam': {'id': 147}},
                               {'id': 9, 'fullName': 'Hit One', 'currentTeam': {'id': 119}}]
    world.search_only['Hit One'] = [{'id': 1, 'fullName': 'Hit One', 'currentTeam': {'id': 119}},
                                    {'id': 9, 'fullName': 'Hit One', 'currentTeam': {'id': 147}}]
    world.games[9] = [game('2025-04-28', **{**BAT, 'runs': 5})]
    result = weekly(week=5)
    assert stats(result)['R'] == '1' and 'players_missing' not in result['teams'][0]
    assert world.search_params('/sports/1/players')['season'] == 2025


def test_player_not_on_the_season_list_is_searched_without_todays_team(world):
    world.people['Hit One'] = []
    world.search_only['Hit One'] = [{'id': 1, 'fullName': 'Hitter One'}]
    assert stats(weekly(week=5))['R'] == '1'
    assert 'hydrate' not in world.search_params('/people/search')


def test_season_list_is_cached_and_expires(world, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(server.time, 'monotonic', lambda: now[0])

    def fetched():
        return sum(url.endswith('/sports/1/players') for url, _ in world.requests)
    weekly(week=5)
    weekly(week=5)
    assert fetched() == 1
    now[0] += server.LEAGUE_TTL_SECONDS + 1
    weekly(week=5)
    assert fetched() == 2


def test_players_are_fetched_at_the_same_time_up_to_a_limit(world, monkeypatch):
    names = [f"Batter {chr(97 + i)}" for i in range(20)]
    world.league['teams'][0]['roster']['entries'] = [player(name, 5) for name in names]
    world.people = {name: [{'id': i, 'fullName': name}] for i, name in enumerate(names)}
    world.games = {i: [game('2025-04-28', **BAT)] for i in range(20)}
    del world.games[7]  # one player's request fails
    lock, running, most = threading.Lock(), 0, 0
    plain_get = world.get

    def slow_get(url, **kwargs):
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.02)
        try:
            return plain_get(url, **kwargs)
        finally:
            with lock:
                running -= 1
    monkeypatch.setattr(requests.Session, 'get', lambda self, url, **kwargs: slow_get(url, **kwargs))
    result = weekly(week=5)
    assert 1 < most <= server.MAX_WORKERS
    assert stats(result)['R'] == '19'
    assert result['teams'][0]['players_missing'] == {'Batter h': 'unexpected MLB API response'}


# --- Daily lineups ---

def test_lineup_change_during_the_week(world):
    # April 28 to May 4 is scoring periods 33 to 39. Hit One moves to the bench on May 1 (period 36), and
    # Bench Guy, on the bench in the current lineup, bats that day.
    bench, bat = player('Hit One', 16), player('Bench Guy', 5)
    world.lineups = {period: {1: [bench, bat]} for period in range(36, 40)}
    world.people['Bench Guy'] = [{'id': 4, 'fullName': 'Bench Guy'}]
    world.games[1] = [game('2025-04-30', **BAT), game('2025-05-01', **{**BAT, 'runs': 10})]
    world.games[4] = [game('2025-04-30', **{**BAT, 'runs': 100}), game('2025-05-01', **{**BAT, 'runs': 3})]
    result = weekly(week=5)
    assert stats(result)['R'] == '4'
    assert result['teams'][0]['players_counted'] == 3 and 'lineup_fallback' not in result


def test_player_who_changes_fantasy_team_during_the_week(world):
    hit_one = world.league['teams'][0]['roster']['entries'].pop(0)
    world.league['teams'][1]['roster']['entries'].append(hit_one)
    world.lineups = {33: {1: [hit_one], 2: []}}
    world.games[1] = [game('2025-04-28', **BAT), game('2025-04-29', **{**BAT, 'runs': 2})]
    result = weekly(week=5)
    assert (stats(result, 0)['R'], stats(result, 1)['R']) == ('1', '2')
    assert sum('/people/1/stats' in url for url, _ in world.requests) == 1


def test_two_way_player_counts_in_the_role_he_was_active_in(world):
    world.lineups = {34: {1: [player('Hit One', 14)]}}
    world.league['teams'][0]['roster']['entries'].pop(1)
    line = {**PITCH, **BAT, 'strikeOuts': 6}
    world.games[1] = [game('2025-04-28', **line), game('2025-04-29', **line)]
    result = stats(weekly(week=5))
    assert (result['R'], result['K'], result['W']) == ('1', '6', '1')


def test_current_week_uses_the_current_lineup_without_fetching_days(world):
    world.games[1] = [game('2025-05-05', **BAT)]
    result = weekly(week=6)
    assert stats(result)['R'] == '1' and 'lineup_fallback' not in result
    assert not any((params or {}).get('view') == 'mRoster' for _, params in world.requests)


def test_day_without_a_lineup_uses_the_closest_day_and_says_so(world):
    world.lineups = {period: {1: [player('Hit One', 5)]} for period in range(33, 36)}
    world.league['teams'][0]['roster']['entries'][0]['lineupSlotId'] = 16
    world.failed_periods = {34}
    world.games[1] = [game('2025-04-29', **BAT)]
    result = weekly(week=5)
    assert stats(result)['R'] == '1'
    assert result['lineup_fallback']['lineup_used'] == {'2025-04-29': 'lineup of 2025-04-28'}
    assert 'could not be fetched' in result['lineup_fallback']['warning']
    world.failed_periods = set()  # a failure is not cached
    assert 'lineup_fallback' not in weekly(week=5)


def test_no_daily_lineups_uses_the_latest_and_says_so(world, monkeypatch, capsys):
    league = server.api.get_league(server.SESSION_ID, 1, 2025)

    def fail(params=None, **_):
        raise ESPNAccessDenied(f"{S2} {SWID}")
    monkeypatch.setattr(league.espn_request, 'league_get', fail)
    result = weekly(week=5)
    assert stats(result)['R'] == '1'
    assert set(result['lineup_fallback']['lineup_used'].values()) == {'latest lineup'}
    assert len(result['lineup_fallback']['lineup_used']) == 7
    assert_no_cookies(str(result), capsys.readouterr().err)


def test_answer_for_another_day_is_not_used(world, monkeypatch):
    league = server.api.get_league(server.SESSION_ID, 1, 2025)
    monkeypatch.setattr(league.espn_request, 'league_get', lambda params: {'scoringPeriodId': 40, 'teams': []})
    assert len(weekly(week=5)['lineup_fallback']['lineup_used']) == 7


# --- Processes ---

@pytest.mark.parametrize('filename', ['.env', 'secrets.json'])
def test_scripts_read_config_files(tmp_path, filename):
    # Not a number, so the script stops before any request
    values = {'ESPN_LEAGUE_ID': 'from-file'}
    (tmp_path / filename).write_text(json.dumps(values) if filename.endswith('json') else 'ESPN_LEAGUE_ID=from-file\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith('ESPN_')}
    result = subprocess.run([sys.executable, ROOT / 'scripts/inspect_matchups.py'], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=60)
    assert 'from-file' in result.stdout


def test_startup_failure_exits(tmp_path):
    code = ("import mcp.server.fastmcp as f, runpy\n"
            "def fail(*a, **k): raise RuntimeError('boom')\n"
            "f.FastMCP.run = fail\n"
            f"runpy.run_path({str(ROOT / 'espn_fantasy_server.py')!r}, run_name='__main__')")
    result = subprocess.run([sys.executable, '-c', code], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode != 0 and 'boom' in result.stderr
