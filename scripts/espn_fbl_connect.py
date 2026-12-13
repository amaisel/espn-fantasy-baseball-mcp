"""Connect to your ESPN league and pair your roster and free agents with FanGraphs projections.

Needs ESPN_LEAGUE_ID and ESPN_TEAM_NAME (plus ESPN_S2/ESPN_SWID for private leagues),
and the optional projections dependencies: uv sync --extra projections
"""
import datetime
import os

from espn_api.baseball import League


def league_connect(year=None):
    """Connect to the ESPN fantasy baseball league in ESPN_LEAGUE_ID for a given year."""
    league_id = os.getenv('ESPN_LEAGUE_ID')
    if not league_id:
        raise ValueError("ESPN_LEAGUE_ID not found in environment variables")
    year = year or datetime.datetime.now().year
    # Cookies are only needed for private leagues
    return League(league_id=int(league_id), year=year,
                  espn_s2=os.getenv('ESPN_S2'), swid=os.getenv('ESPN_SWID'))


def get_team_rosters(league):
    """Get all team rosters from the league"""
    return {team.team_name: team.roster for team in league.teams}


def get_free_agents(league, size=1500):
    """Get list of free agents"""
    return league.free_agents(size=size)


def fg_league_connect(is_offszn=False, year=None):
    """Return league, your team, your roster, free agents and ATC projections."""
    from import_fg_projections import pull_projections

    team_name = os.getenv('ESPN_TEAM_NAME')
    if not team_name:
        raise ValueError("ESPN_TEAM_NAME not found in environment variables")

    projections = pull_projections(is_offszn=is_offszn)
    atc_key = 'atc' if is_offszn else 'ratcdc'
    bat_proj = projections[f'{atc_key}_bat']
    pitch_proj = projections[f'{atc_key}_pit']

    my_league = league_connect(year)
    matches = [team for team in my_league.teams if team.team_name.strip() == team_name.strip()]
    if not matches:
        names = ', '.join(team.team_name for team in my_league.teams)
        raise ValueError(f"No team named {team_name!r} in this league. Teams: {names}")
    my_team = matches[0]
    my_roster = my_team.roster
    free_agents = get_free_agents(my_league)

    return my_league, my_team, my_roster, free_agents, bat_proj, pitch_proj
