# ESPN Fantasy Baseball MCP server.
# Derived from KBThree13/mcp_espn_ff (MIT, Copyright (c) 2025 Kyle Brogan). See LICENSE.
from mcp.server.fastmcp import FastMCP
from espn_api.baseball import League
import os
import sys
import datetime
import logging
import traceback
import requests
import json
from typing import Dict, List, Any

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("espn-fantasy-baseball")

# Add stderr logging for Claude Desktop to see
def log_error(message):
    print(message, file=sys.stderr)

def load_secrets():
    """Load secrets from multiple sources (JSON, .env files, environment)"""
    import json
    
    log_error(f"Attempting to load secrets from current directory: {os.getcwd()}")
    
    # Try to load from secrets.json first
    secrets_locations = [
        'secrets.json',
        os.path.join(os.getcwd(), 'secrets.json'),
        os.path.join(os.path.dirname(__file__), 'secrets.json'),
    ]
    
    for secrets_path in secrets_locations:
        log_error(f"Checking for secrets at: {secrets_path}")
        if os.path.exists(secrets_path):
            try:
                with open(secrets_path, 'r') as f:
                    secrets = json.load(f)
                    loaded_keys = []
                    for key, value in secrets.items():
                        if key not in os.environ:
                            os.environ[key] = str(value)
                            loaded_keys.append(key)
                log_error(f"Successfully loaded secrets from: {secrets_path}")
                log_error(f"Loaded keys: {loaded_keys}")
                log_error(f"ESPN_S2 now {'SET' if os.getenv('ESPN_S2') else 'NOT_SET'}")
                log_error(f"ESPN_SWID now {'SET' if os.getenv('ESPN_SWID') else 'NOT_SET'}")
                return
            except Exception as e:
                log_error(f"Error reading {secrets_path}: {e}")
        else:
            log_error(f"File not found: {secrets_path}")
    
    # Fallback to .env files
    env_locations = [
        os.path.join(os.getcwd(), '.env'),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'),
    ]
    
    for env_path in env_locations:
        if os.path.exists(env_path):
            try:
                with open(env_path, 'r') as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith('#') and '=' in line:
                            # Handle both "export VAR=value" and "VAR=value" formats
                            if line.startswith('export '):
                                line = line[7:]  # Remove 'export '
                            
                            key, value = line.split('=', 1)
                            key = key.strip()
                            value = value.strip().strip('"\'')  # Remove quotes
                            
                            # Only set if not already in environment
                            if key not in os.environ:
                                os.environ[key] = value
                
                log_error(f"Loaded environment variables from: {env_path}")
                return
            except Exception as e:
                log_error(f"Error reading {env_path}: {e}")
    
    log_error("No secrets file found - will rely on system environment variables")

try:
    # Load secrets and environment variables
    load_secrets()
    
    # Initialize FastMCP server
    log_error("Initializing FastMCP server...")
    log_error(f"Working directory: {os.getcwd()}")
    log_error(f"Script directory: {os.path.dirname(os.path.abspath(__file__))}")
    log_error(f"Environment check - ESPN_S2: {'SET' if os.getenv('ESPN_S2') else 'NOT_SET'}")
    log_error(f"Environment check - ESPN_SWID: {'SET' if os.getenv('ESPN_SWID') else 'NOT_SET'}")
    
    mcp = FastMCP("espn-fantasy-baseball", dependencies=['espn-api'])

    # Constants
    CURRENT_YEAR = datetime.datetime.now().year
    # Baseball season typically starts in March/April, so use current year

    def season_week1_start(year):
        """Monday of fantasy week 1: the Monday on or before March 31.

        Approximate: ESPN leagues can set their own schedule. For 2025 this gives
        March 31, which matches ESPN's week boundaries.
        """
        march_31 = datetime.datetime(year, 3, 31)
        return march_31 - datetime.timedelta(days=march_31.weekday())

    def get_current_baseball_week(league=None):
        """Get current baseball week, preferring ESPN's scoreboard data when available"""
        
        # Try to get current week from ESPN scoreboard if league is provided
        if league:
            try:
                current_scoreboard = league.scoreboard()
                if current_scoreboard and hasattr(current_scoreboard[0], 'data'):
                    matchup_data = current_scoreboard[0].data
                    if 'matchupPeriodId' in matchup_data:
                        week = matchup_data['matchupPeriodId']
                        if 1 <= week <= 26:  # Validate reasonable week range
                            return week
                    elif hasattr(current_scoreboard[0], 'matchup_period'):
                        week = current_scoreboard[0].matchup_period
                        if 1 <= week <= 26:
                            return week
            except Exception as e:
                log_error(f"Error getting week from ESPN scoreboard: {e}")
        
        # Fallback: Calculate current baseball week using season start date
        current_date = datetime.datetime.now()
        
        year = current_date.year
        season_start = season_week1_start(year)
        
        # If we're before season start, use previous year
        if current_date < season_start:
            season_start = season_week1_start(year - 1)
        
        # Calculate weeks since season start
        days_elapsed = (current_date - season_start).days
        week = (days_elapsed // 7) + 1
        
        # Cap at reasonable baseball season length
        return min(max(week, 1), 26)

    log_error(f"Using baseball year: {CURRENT_YEAR}")
    log_error(f"Current baseball week: {get_current_baseball_week()}")

    class ESPNFantasyBaseballAPI:
        def __init__(self):
            self.leagues = {}  # Cache for league objects
            # Store credentials separately per-session rather than globally
            self.credentials = {}
        
        def get_league(self, session_id, league_id, year=CURRENT_YEAR):
            """Get a league instance with caching, using stored credentials if available"""
            key = f"{league_id}_{year}"
            
            # Check if we have credentials for this session
            espn_s2 = None
            swid = None
            if session_id in self.credentials:
                espn_s2 = self.credentials[session_id].get('espn_s2')
                swid = self.credentials[session_id].get('swid')
            
            # Fallback to environment variables if no session credentials
            if not espn_s2 or not swid:
                # Try to reload secrets if not available
                if not os.getenv('ESPN_S2') or not os.getenv('ESPN_SWID'):
                    log_error("Credentials not found, attempting to reload secrets...")
                    load_secrets()
                
                espn_s2 = espn_s2 or os.getenv('ESPN_S2')
                swid = swid or os.getenv('ESPN_SWID')
                
                # Last resort: try to load directly from secrets.json
                if not espn_s2 or not swid:
                    try:
                        script_dir = os.path.dirname(os.path.abspath(__file__))
                        secrets_path = os.path.join(script_dir, 'secrets.json')
                        if os.path.exists(secrets_path):
                            import json
                            with open(secrets_path, 'r') as f:
                                secrets = json.load(f)
                                espn_s2 = espn_s2 or secrets.get('ESPN_S2')
                                swid = swid or secrets.get('ESPN_SWID')
                                log_error("Loaded credentials directly from secrets.json")
                    except Exception as e:
                        log_error(f"Error loading secrets directly: {e}")
                
                log_error(f"DEBUG: Using credentials - ESPN_S2: {'SET' if espn_s2 else 'NOT_SET'}, ESPN_SWID: {'SET' if swid else 'NOT_SET'}")
            
            # Create league cache key including auth info
            cache_key = f"{key}_{espn_s2}_{swid}"
            
            if cache_key not in self.leagues:
                log_error(f"Creating new league instance for {league_id}, year {year}")
                try:
                    self.leagues[cache_key] = League(league_id=league_id, year=year, espn_s2=espn_s2, swid=swid)
                except Exception as e:
                    log_error(f"Error creating league: {str(e)}")
                    raise
            
            return self.leagues[cache_key]
        
        def store_credentials(self, session_id, espn_s2, swid):
            """Store credentials for a session"""
            self.credentials[session_id] = {
                'espn_s2': espn_s2,
                'swid': swid
            }
            log_error(f"Stored credentials for session {session_id}")
        
        def clear_credentials(self, session_id):
            """Clear credentials for a session"""
            if session_id in self.credentials:
                del self.credentials[session_id]
                log_error(f"Cleared credentials for session {session_id}")

    class MLBStatsAPI:
        """MLB Stats API integration for accurate weekly baseball statistics"""
        
        def __init__(self):
            self.base_url = "https://statsapi.mlb.com/api/v1"
            self.session = requests.Session()
            self.session.headers.update({'User-Agent': 'Fantasy Baseball MCP Server'})
        
        def get_player_stats_for_week(self, player_name: str, start_date: str, end_date: str) -> Dict[str, Any]:
            """Get player stats for a specific date range (week)"""
            try:
                # Search for player by name
                search_url = f"{self.base_url}/people/search"
                response = self.session.get(search_url, params={'names': player_name}, timeout=10)
                
                if response.status_code == 200:
                    data = response.json()
                    if data.get('people'):
                        player_id = data['people'][0]['id']
                        
                        # Get player stats for date range
                        stats_url = f"{self.base_url}/people/{player_id}/stats"
                        stats_response = self.session.get(stats_url, params={
                            'stats': 'gameLog',
                            'startDate': start_date,
                            'endDate': end_date,
                            'gameType': 'R'  # Regular season
                        }, timeout=10)
                        
                        if stats_response.status_code == 200:
                            stats_data = stats_response.json()
                            return self._aggregate_game_log_stats(stats_data)
                        else:
                            log_error(f"MLB API stats request failed for {player_name}: {stats_response.status_code}")
                else:
                    log_error(f"MLB API search failed for {player_name}: {response.status_code}")
                
                return {}
            except requests.exceptions.Timeout:
                log_error(f"MLB API timeout for player {player_name}")
                return {}
            except requests.exceptions.RequestException as e:
                log_error(f"MLB API request error for {player_name}: {e}")
                return {}
            except Exception as e:
                log_error(f"Error getting MLB stats for {player_name}: {e}")
                return {}
        
        def _aggregate_game_log_stats(self, stats_data: Dict) -> Dict[str, float]:
            """Aggregate individual game stats into weekly totals"""
            totals = {
                'R': 0, 'HR': 0, 'RBI': 0, 'SB': 0, 'H': 0, 'AB': 0,
                'W': 0, 'SV': 0, 'K': 0, 'IP': 0, 'ER': 0, 'BB': 0
            }
            
            if 'stats' in stats_data and stats_data['stats']:
                for stat_group in stats_data['stats']:
                    if 'splits' in stat_group:
                        for game in stat_group['splits']:
                            game_stats = game.get('stat', {})
                            
                            # Aggregate batting stats
                            totals['R'] += int(game_stats.get('runs', 0))
                            totals['HR'] += int(game_stats.get('homeRuns', 0))
                            totals['RBI'] += int(game_stats.get('rbi', 0))
                            totals['SB'] += int(game_stats.get('stolenBases', 0))
                            totals['H'] += int(game_stats.get('hits', 0))
                            totals['AB'] += int(game_stats.get('atBats', 0))
                            
                            # Aggregate pitching stats
                            totals['W'] += int(game_stats.get('wins', 0))
                            totals['SV'] += int(game_stats.get('saves', 0))
                            totals['K'] += int(game_stats.get('strikeOuts', 0))
                            
                            # Handle innings pitched (convert to float)
                            ip_str = game_stats.get('inningsPitched', '0')
                            if ip_str and ip_str != '0':
                                try:
                                    # Convert IP like "6.1" to 6.33 innings
                                    if '.' in ip_str:
                                        whole, third = ip_str.split('.')
                                        totals['IP'] += float(whole) + (float(third) / 3)
                                    else:
                                        totals['IP'] += float(ip_str)
                                except:
                                    pass
                            
                            totals['ER'] += int(game_stats.get('earnedRuns', 0))
                            totals['BB'] += int(game_stats.get('baseOnBalls', 0))
            
            # Calculate derived stats
            if totals['AB'] > 0:
                totals['OBP'] = (totals['H'] + totals['BB']) / (totals['AB'] + totals['BB'])
            else:
                totals['OBP'] = 0.0
            
            if totals['IP'] > 0:
                totals['ERA'] = (totals['ER'] * 9) / totals['IP']
                totals['WHIP'] = (totals['H'] + totals['BB']) / totals['IP']
            else:
                totals['ERA'] = 0.0
                totals['WHIP'] = 0.0
            
            return totals
        
        def get_week_dates(self, week_number: int, year: int) -> tuple:
            """Get start and end dates for a given week number (Monday-Sunday)"""
            week_1_start = season_week1_start(year)
            
            # Calculate the Monday of the requested week
            week_start = week_1_start + datetime.timedelta(weeks=week_number - 1)
            week_end = week_start + datetime.timedelta(days=6)  # Sunday
            
            return week_start.strftime('%Y-%m-%d'), week_end.strftime('%Y-%m-%d')

    # Create our API instances
    api = ESPNFantasyBaseballAPI()
    mlb_api = MLBStatsAPI()

    # Store a session map
    SESSION_ID = "default_session"
    
    # Auto-authenticate if credentials are available but not in environment
    def auto_load_credentials():
        """Try to automatically load and store credentials from secrets.json"""
        # Check if we already have session credentials
        if SESSION_ID in api.credentials:
            return True
            
        # Check environment variables first
        env_s2 = os.getenv('ESPN_S2')
        env_swid = os.getenv('ESPN_SWID')
        if env_s2 and env_swid:
            api.store_credentials(SESSION_ID, env_s2, env_swid)
            log_error("Using credentials from environment variables")
            return True
        
        # Try secrets.json as fallback
        script_dir = os.path.dirname(os.path.abspath(__file__))
        secrets_path = os.path.join(script_dir, 'secrets.json')
        if os.path.exists(secrets_path):
            try:
                import json
                with open(secrets_path, 'r') as f:
                    secrets = json.load(f)
                    if 'ESPN_S2' in secrets and 'ESPN_SWID' in secrets:
                        log_error("Auto-storing credentials from secrets.json...")
                        api.store_credentials(SESSION_ID, secrets['ESPN_S2'], secrets['ESPN_SWID'])
                        log_error("Credentials stored in session for automatic use")
                        return True
            except Exception as e:
                log_error(f"Error auto-storing credentials: {e}")
        
        log_error("No credentials found in environment or secrets.json")
        return False
    
    # Try to load credentials on startup
    auto_load_credentials()
    

    @mcp.tool()
    async def check_connection() -> str:
        """Check if the MCP server can connect to ESPN with stored credentials."""
        try:
            log_error("Testing ESPN connection...")
            league_id = os.getenv('ESPN_LEAGUE_ID')
            if not league_id:
                return ("ESPN_LEAGUE_ID is not set. Add it to your environment or secrets.json "
                        "(the number after leagueId= in your ESPN league URL).")
            # This will trigger credential loading if needed
            if not league_id.strip().isdigit():
                return f"ESPN_LEAGUE_ID must be a number (got {league_id!r})."
            league = api.get_league(SESSION_ID, int(league_id), CURRENT_YEAR)
            return f"Successfully connected to league: {league.settings.name} (ID: {league_id}). Credentials are working!"
        except Exception as e:
            log_error(f"Connection test failed: {str(e)}")
            return f"Connection failed: {str(e)}. Please use the authenticate tool with your ESPN_S2 and SWID cookies."

    @mcp.tool()
    async def authenticate(espn_s2: str, swid: str) -> str:
        """Store ESPN authentication credentials for this session.
        
        Args:
            espn_s2: The ESPN_S2 cookie value from your ESPN account
            swid: The SWID cookie value from your ESPN account
        """
        try:
            log_error("Authenticating...")
            # Store credentials for this session
            api.store_credentials(SESSION_ID, espn_s2, swid)
            
            return "Authentication successful. Your credentials are stored for this session only."
        except Exception as e:
            log_error(f"Authentication error: {str(e)}")
            traceback.print_exc(file=sys.stderr)
            return f"Authentication error: {str(e)}"

    @mcp.tool()
    async def get_league_info(league_id: int, year: int = CURRENT_YEAR) -> str:
        """Get basic information about a fantasy baseball league.
        
        Args:
            league_id: The ESPN fantasy baseball league ID
            year: Optional year for historical data (defaults to current season)
        """
        try:
            log_error(f"Getting league info for league {league_id}, year {year}")
            # Try auto-loading credentials if not already loaded
            if SESSION_ID not in api.credentials:
                log_error("No credentials found in session, attempting auto-load...")
                auto_load_credentials()
            
            # Get league using stored credentials
            league = api.get_league(SESSION_ID, league_id, year)
            
            # Get proper current week
            current_week = get_current_baseball_week(league)
            
            info = {
                "name": league.settings.name,
                "year": league.year,
                "current_week": current_week,
                "espn_current_week": league.current_week,  # Show ESPN's incorrect value for comparison
                "team_count": len(league.teams),
                "teams": [team.team_name for team in league.teams],
                "scoring_type": league.settings.scoring_type,
                "league_format": "Head-to-Head Most Categories" if league.settings.scoring_type == "H2H_MOST_CATEGORIES" else league.settings.scoring_type,
                "categories": "10 categories: R, HR, RBI, SB, OBP, W, SV, K, ERA, WHIP" if league.settings.scoring_type == "H2H_MOST_CATEGORIES" else "Points-based scoring"
            }
            
            return str(info)
        except Exception as e:
            log_error(f"Error retrieving league info: {str(e)}")
            traceback.print_exc(file=sys.stderr)
            if "401" in str(e) or "Private" in str(e):
                return ("This appears to be a private league. Please use the authenticate tool first with your "
                      "ESPN_S2 and SWID cookies to access private leagues.")
            return f"Error retrieving league: {str(e)}"

    @mcp.tool()
    async def get_team_roster(league_id: int, team_id: int, year: int = CURRENT_YEAR) -> str:
        """Get a team's current roster.
        
        Args:
            league_id: The ESPN fantasy baseball league ID
            team_id: The team ID in the league (usually 1-12)
            year: Optional year for historical data (defaults to current season)
        """
        try:
            log_error(f"Getting team roster for league {league_id}, team {team_id}, year {year}")
            # Get league using stored credentials
            league = api.get_league(SESSION_ID, league_id, year)
            
            # Team IDs in ESPN API are 1-based
            if team_id < 1 or team_id > len(league.teams):
                return f"Invalid team_id. Must be between 1 and {len(league.teams)}"
            
            team = league.teams[team_id - 1]
            
            roster_info = {
                "team_name": team.team_name,
                "owner": team.owners,
                "wins": team.wins,
                "losses": team.losses, 
                "roster": []
            }
            
            for player in team.roster:
                roster_info["roster"].append({
                    "name": player.name,
                    "position": player.position,
                    "proTeam": player.proTeam,
                    "points": player.total_points,
                    "projected_points": player.projected_total_points,
                    "stats": player.stats
                })
            
            return str(roster_info)
        except Exception as e:
            log_error(f"Error retrieving team roster: {str(e)}")
            traceback.print_exc(file=sys.stderr)
            if "401" in str(e) or "Private" in str(e):
                return ("This appears to be a private league. Please use the authenticate tool first with your "
                      "ESPN_S2 and SWID cookies to access private leagues.")
            return f"Error retrieving team roster: {str(e)}"
        
    @mcp.tool()
    async def get_team_info(league_id: int, team_id: int, year: int = CURRENT_YEAR) -> str:
        """Get a team's general information. Including points scored, transactions, etc.
        
        Args:
            league_id: The ESPN fantasy baseball league ID
            team_id: The team ID in the league (usually 1-12)
            year: Optional year for historical data (defaults to current season)
        """
        try:
            log_error(f"Getting team roster for league {league_id}, team {team_id}, year {year}")
            # Get league using stored credentials
            league = api.get_league(SESSION_ID, league_id, year)

            # Team IDs in ESPN API are 1-based
            if team_id < 1 or team_id > len(league.teams):
                return f"Invalid team_id. Must be between 1 and {len(league.teams)}"
            
            team = league.teams[team_id - 1]

            team_info = {
                "team_name": team.team_name,
                "owner": team.owners,
                "wins": team.wins,
                "losses": team.losses,
                "ties": team.ties,
                "points_for": team.points_for,
                "points_against": team.points_against,
                "acquisitions": team.acquisitions,
                "drops": team.drops,
                "trades": team.trades,
                "playoff_pct": team.playoff_pct,
                "final_standing": team.final_standing,
                "outcomes": team.outcomes
            }
            
            return str(team_info)

        except Exception as e:
            log_error(f"Error retrieving team results: {str(e)}")
            traceback.print_exc(file=sys.stderr)
            if "401" in str(e) or "Private" in str(e):
                return ("This appears to be a private league. Please use the authenticate tool first with your "
                      "ESPN_S2 and SWID cookies to access private leagues.")
            return f"Error retrieving team results: {str(e)}"

    @mcp.tool()
    async def get_player_stats(league_id: int, player_name: str, year: int = CURRENT_YEAR) -> str:
        """Get stats for a specific player.
        
        Args:
            league_id: The ESPN fantasy baseball league ID
            player_name: Name of the player to search for
            year: Optional year for historical data (defaults to current season)
        """
        try:
            log_error(f"Getting player stats for {player_name} in league {league_id}, year {year}")
            # Get league using stored credentials
            league = api.get_league(SESSION_ID, league_id, year)
            
            # Search for player by name
            player = None
            for team in league.teams:
                for roster_player in team.roster:
                    if player_name.lower() in roster_player.name.lower():
                        player = roster_player
                        break
                if player:
                    break
            
            if not player:
                return f"Player '{player_name}' not found in league {league_id}"
            
            # Get player stats
            stats = {
                "name": player.name,
                "position": player.position,
                "team": player.proTeam,
                "points": player.total_points,
                "projected_points": player.projected_total_points,
                "stats": player.stats,
                "injured": player.injured
            }
            
            return str(stats)
        except Exception as e:
            log_error(f"Error retrieving player stats: {str(e)}")
            traceback.print_exc(file=sys.stderr)
            if "401" in str(e) or "Private" in str(e):
                return ("This appears to be a private league. Please use the authenticate tool first with your "
                      "ESPN_S2 and SWID cookies to access private leagues.")
            return f"Error retrieving player stats: {str(e)}"

    @mcp.tool()
    async def get_league_standings(league_id: int, year: int = CURRENT_YEAR) -> str:
        """Get current standings for a league.
        
        Args:
            league_id: The ESPN fantasy baseball league ID
            year: Optional year for historical data (defaults to current season)
        """
        try:
            log_error(f"Getting league standings for league {league_id}, year {year}")
            # Get league using stored credentials
            league = api.get_league(SESSION_ID, league_id, year)
            
            # Sort teams by wins (descending), then by winning percentage
            sorted_teams = sorted(league.teams, 
                                key=lambda x: (x.wins, x.wins / (x.wins + x.losses) if (x.wins + x.losses) > 0 else 0),
                                reverse=True)
            
            standings = []
            for i, team in enumerate(sorted_teams):
                standings.append({
                    "rank": i + 1,
                    "team_name": team.team_name,
                    "owner": team.owners,
                    "wins": team.wins,
                    "losses": team.losses,
                    "win_percentage": f"{(team.wins / (team.wins + team.losses)):.3f}" if (team.wins + team.losses) > 0 else "0.000"
                })
            
            return str(standings)
        except Exception as e:
            log_error(f"Error retrieving league standings: {str(e)}")
            traceback.print_exc(file=sys.stderr)
            if "401" in str(e) or "Private" in str(e):
                return ("This appears to be a private league. Please use the authenticate tool first with your "
                      "ESPN_S2 and SWID cookies to access private leagues.")
            return f"Error retrieving league standings: {str(e)}"

    @mcp.tool()
    async def get_matchup_info(league_id: int, week: int = None, year: int = CURRENT_YEAR) -> str:
        """Get basic matchup information and scores for a specific week.
        
        Args:
            league_id: The ESPN fantasy baseball league ID
            week: The week number (if None, uses current week)
            year: Optional year for historical data (defaults to current season)
        """
        try:
            log_error(f"Getting matchup info for league {league_id}, week {week}, year {year}")
            
            # Try auto-loading credentials if not already loaded
            if SESSION_ID not in api.credentials:
                log_error("No credentials found in session, attempting auto-load...")
                auto_load_credentials()
            
            # Get league using stored credentials
            league = api.get_league(SESSION_ID, league_id, year)
            
            # If no week specified, use current week
            if week is None:
                week = get_current_baseball_week(league)
            
            if week < 1 or week > 26:
                return f"Invalid week number. Must be between 1 and 26"
            
            # Get matchup data from ESPN API
            try:
                # Try current scoreboard first (no week parameter = current)
                if week == get_current_baseball_week(league):
                    scoreboard = league.scoreboard()
                else:
                    # ESPN's matchupPeriodId is the fantasy week number
                    scoreboard = league.scoreboard(matchupPeriod=week)
                
                if not scoreboard:
                    return f"No matchup data available for week {week}"
                
                matchup_results = []
                for i, matchup in enumerate(scoreboard):
                    try:
                        # Get basic team info
                        home_team = matchup.home_team
                        away_team = matchup.away_team
                        
                        # Get scores - try different score attributes
                        home_score = getattr(matchup, 'home_score', 0)
                        away_score = getattr(matchup, 'away_score', 0)
                        
                        # Fallback to other score attributes if needed
                        if home_score == 0 and away_score == 0:
                            home_score = getattr(matchup, 'home_team_live_score', 0)
                            away_score = getattr(matchup, 'away_team_live_score', 0)
                        
                        # Determine winner
                        if home_score > away_score:
                            winner = home_team.team_name
                        elif away_score > home_score:
                            winner = away_team.team_name
                        else:
                            winner = "Tie" if home_score > 0 else "TBD"
                        
                        matchup_data = {
                            "matchup": i + 1,
                            "home_team": home_team.team_name,
                            "away_team": away_team.team_name,
                            "home_score": home_score,
                            "away_score": away_score,
                            "winner": winner,
                            "home_record": f"{home_team.wins}-{home_team.losses}",
                            "away_record": f"{away_team.wins}-{away_team.losses}"
                        }
                        
                        matchup_results.append(matchup_data)
                        
                    except Exception as e:
                        log_error(f"Error processing matchup {i+1}: {e}")
                        continue
                
                result = {
                    "week": week,
                    "league_name": league.settings.name,
                    "matchups": matchup_results
                }
                
                return f"Week {week} Matchup Results: {str(result)}"
                
            except Exception as e:
                log_error(f"Error getting scoreboard for week {week}: {e}")
                return f"Could not retrieve matchup data for week {week}: {str(e)}"
                
        except Exception as e:
            log_error(f"Error retrieving matchup information: {str(e)}")
            traceback.print_exc(file=sys.stderr)
            if "401" in str(e) or "Private" in str(e):
                return ("This appears to be a private league. Please use the authenticate tool first with your "
                      "ESPN_S2 and SWID cookies to access private leagues.")
            return f"Error retrieving matchup information: {str(e)}"

    @mcp.tool()
    async def get_accurate_weekly_stats(league_id: int, week: int = None, year: int = CURRENT_YEAR) -> str:
        """Get weekly category statistics using MLB Stats API game logs for Monday-Sunday totals.
        
        Uses each team's current lineup, so past weeks reflect today's active players.
        
        Args:
            league_id: The ESPN fantasy baseball league ID
            week: The week number (1-26, defaults to the current week)
            year: Optional year for historical data (defaults to current season)
        """
        try:
            log_error(f"Getting accurate weekly stats for league {league_id}, week {week}, year {year}")
            
            # Get league and team rosters from ESPN
            league = api.get_league(SESSION_ID, league_id, year)
            
            if week is None:
                week = get_current_baseball_week(league)
            
            if week < 1 or week > 26:
                return f"Invalid week number. Must be between 1 and 26"
            
            # Get the date range for this week (Monday-Sunday)
            start_date, end_date = mlb_api.get_week_dates(week, year)
            log_error(f"Week {week} date range: {start_date} to {end_date}")
            
            # Get matchups from ESPN to know which teams are playing
            try:
                # Try to get ESPN matchups, fallback to all teams if not available
                try:
                    matchups = league.scoreboard()
                except:
                    matchups = None
                
                weekly_results = {
                    "week": week,
                    "date_range": f"{start_date} to {end_date}",
                    "league_name": league.settings.name,
                    "data_source": "MLB Stats API (Official)",
                    "teams": []
                }
                
                # Process each team in the league
                for team in league.teams:
                    team_name = team.team_name.strip()
                    log_error(f"Processing team: {team_name}")
                    
                    team_totals = {
                        'R': 0, 'HR': 0, 'RBI': 0, 'SB': 0, 'OBP': 0,
                        'W': 0, 'SV': 0, 'K': 0, 'ERA': 0, 'WHIP': 0
                    }
                    
                    players_processed = 0
                    total_ab = 0
                    total_h = 0
                    total_bb = 0
                    total_ip = 0
                    total_er = 0
                    total_whip_numerator = 0
                    
                    # Get active batting lineup (exclude pitchers and bench/IL players)
                    active_batters = []
                    active_pitchers = []
                    
                    for player in team.roster:
                        lineup_slot = getattr(player, 'lineupSlot', 'BE')
                        
                        # Skip bench and IL players
                        if lineup_slot in ['BE', 'IL']:
                            continue
                            
                        # Separate batters from pitchers
                        if lineup_slot == 'P':
                            active_pitchers.append(player.name)
                        else:
                            # All non-pitcher active positions (C, 1B, 2B, 3B, SS, OF, UTIL, etc.)
                            active_batters.append(player.name)
                    
                    log_error(f"Processing {len(active_batters)} active batters and {len(active_pitchers)} active pitchers for {team_name}")
                    
                    # Get BATTING stats for each ACTIVE BATTER using MLB API
                    for player_name in active_batters:
                        try:
                            player_stats = mlb_api.get_player_stats_for_week(
                                player_name, start_date, end_date
                            )
                            
                            if player_stats:
                                players_processed += 1
                                
                                # Aggregate BATTING stats only
                                team_totals['R'] += player_stats.get('R', 0)
                                team_totals['HR'] += player_stats.get('HR', 0)
                                team_totals['RBI'] += player_stats.get('RBI', 0)
                                team_totals['SB'] += player_stats.get('SB', 0)
                                
                                # Collect data for OBP calculation
                                player_ab = player_stats.get('AB', 0)
                                player_h = player_stats.get('H', 0)
                                player_bb = player_stats.get('BB', 0)
                                
                                if player_ab > 0 or player_bb > 0:
                                    total_ab += player_ab
                                    total_h += player_h
                                    total_bb += player_bb
                                
                        except Exception as e:
                            log_error(f"Error processing batter {player_name}: {e}")
                            continue
                    
                    # Get PITCHING stats for each ACTIVE PITCHER using MLB API
                    for player_name in active_pitchers:
                        try:
                            player_stats = mlb_api.get_player_stats_for_week(
                                player_name, start_date, end_date
                            )
                            
                            if player_stats:
                                players_processed += 1
                                
                                # Aggregate PITCHING stats only
                                team_totals['W'] += player_stats.get('W', 0)
                                team_totals['SV'] += player_stats.get('SV', 0)
                                team_totals['K'] += player_stats.get('K', 0)
                                
                                # Collect data for pitching rate stats (ERA, WHIP)
                                player_ip = player_stats.get('IP', 0)
                                player_er = player_stats.get('ER', 0)
                                player_h = player_stats.get('H', 0)  # Hits allowed
                                player_bb = player_stats.get('BB', 0)  # Walks allowed
                                
                                if player_ip > 0:
                                    total_ip += player_ip
                                    total_er += player_er
                                    total_whip_numerator += player_h + player_bb
                                
                        except Exception as e:
                            log_error(f"Error processing pitcher {player_name}: {e}")
                            continue
                    
                    # Calculate team rate stats
                    if total_ab > 0 or total_bb > 0:
                        # OBP = (H + BB + HBP) / (AB + BB + HBP + SF)
                        # Simplified: OBP ≈ (H + BB) / (AB + BB) when HBP and SF data is limited
                        obp_numerator = total_h + total_bb
                        obp_denominator = total_ab + total_bb
                        if obp_denominator > 0:
                            team_totals['OBP'] = obp_numerator / obp_denominator
                        else:
                            team_totals['OBP'] = 0
                    
                    if total_ip > 0:
                        team_totals['ERA'] = (total_er * 9) / total_ip
                        team_totals['WHIP'] = total_whip_numerator / total_ip
                    
                    # Format stats for display
                    formatted_stats = {}
                    for stat, value in team_totals.items():
                        if stat in ['OBP', 'ERA', 'WHIP']:
                            formatted_stats[stat] = f"{value:.3f}"
                        else:
                            formatted_stats[stat] = str(int(value))
                    
                    team_data = {
                        "team_name": team_name,
                        "players_processed": players_processed,
                        "category_stats": formatted_stats
                    }
                    
                    weekly_results["teams"].append(team_data)
                    
                    log_error(f"Completed {team_name}: {len(active_batters)} batters, {len(active_pitchers)} pitchers, R={formatted_stats['R']}, HR={formatted_stats['HR']}")
                
                return f"Week {week} Accurate Baseball Stats (MLB API): {str(weekly_results)}"
                
            except Exception as e:
                log_error(f"Error processing weekly stats: {e}")
                traceback.print_exc(file=sys.stderr)
                return f"Error retrieving accurate weekly stats: {str(e)}"
                
        except Exception as e:
            log_error(f"Error retrieving accurate weekly stats: {str(e)}")
            traceback.print_exc(file=sys.stderr)
            if "401" in str(e) or "Private" in str(e):
                return ("This appears to be a private league. Please use the authenticate tool first with your "
                      "ESPN_S2 and SWID cookies to access private leagues.")
            return f"Error retrieving accurate weekly stats: {str(e)}"

    @mcp.tool()
    async def logout() -> str:
        """Clear stored authentication credentials for this session."""
        try:
            log_error("Logging out...")
            # Clear credentials for this session
            api.clear_credentials(SESSION_ID)
            
            return ("Session credentials have been cleared. Note: ESPN_S2/ESPN_SWID from the environment, "
                    ".env or secrets.json will still be used on the next request.")
        except Exception as e:
            log_error(f"Error logging out: {str(e)}")
            traceback.print_exc(file=sys.stderr)
            return f"Error logging out: {str(e)}"

    if __name__ == "__main__":
        # Run the server
        log_error("Starting MCP server...")
        mcp.run()
except Exception as e:
    # Log any exception that might occur during server initialization
    log_error(f"ERROR DURING SERVER INITIALIZATION: {str(e)}")
    traceback.print_exc(file=sys.stderr)
    # Keep the process running to see logs
    log_error("Server failed to start, but kept running for logging. Press Ctrl+C to exit.")
    # Wait indefinitely to keep the process alive for logs
    import time
    while True:
        time.sleep(10)