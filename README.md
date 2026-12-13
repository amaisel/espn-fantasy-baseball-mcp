# ESPN Fantasy Baseball MCP Server

An MCP (Model Context Protocol) server that lets LLMs like Claude read your ESPN Fantasy Baseball league: rosters, standings, matchups, player stats and weekly category totals. Works with public and private leagues.

## Tools

Every tool except `check_connection` takes `league_id` as an argument. `year` defaults to the current season.

| Tool | What it does |
| --- | --- |
| `check_connection()` | Connects to the league in `ESPN_LEAGUE_ID` for the current season to confirm your setup works. Run this first. |
| `authenticate(espn_s2, swid)` | Stores ESPN cookies for this session, if they are not in your config. |
| `logout()` | Clears cookies stored with `authenticate`. Cookies from your config are still used. |
| `get_league_info(league_id, year)` | League name, teams, scoring format, categories and current week. |
| `get_team_roster(league_id, team_id, year)` | A team's players with position, MLB team, points and stats. |
| `get_team_info(league_id, team_id, year)` | Team record, transaction counts and standing. |
| `get_player_stats(league_id, player_name, year)` | Stats for a single player. |
| `get_league_standings(league_id, year)` | Current standings. |
| `get_matchup_info(league_id, week, year)` | Matchups and scores for a week (default: current week). |
| `get_accurate_weekly_stats(league_id, week, year)` | Weekly category totals (R, HR, RBI, SB, OBP, W, SV, K, ERA, WHIP) per team, built from MLB Stats API game logs. Default: current week. |

Notes on `get_accurate_weekly_stats`:
- It counts each team's current active lineup (bench and IL excluded), so for past weeks it reflects today's lineup, not the one that was set that week.
- Weeks run Monday to Sunday, with week 1 starting the Monday on or before March 31. This matches ESPN's default schedule but may differ for leagues with a custom one.

## Setup

Requires Python 3.12 or 3.13 and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
```

### Configuration

Set these as environment variables, in a `.env` file, or in a `secrets.json`. Both files go next to `espn_fantasy_server.py` (or in the directory you run it from) and are gitignored.

| Variable | Used by | Notes |
| --- | --- | --- |
| `ESPN_S2` | Private leagues | Copy the `espn_s2` cookie from your browser while signed in to ESPN. |
| `ESPN_SWID` | Private leagues | Copy the `SWID` cookie, including the braces. |
| `ESPN_LEAGUE_ID` | `check_connection`, scripts | The number after `leagueId=` in your league URL. |
| `ESPN_TEAM_NAME` | `scripts/espn_fbl_connect.py` | Your team's name as shown in ESPN. |
| `FG_OUTPUT_DIR` | FanGraphs Excel export | Optional. Defaults to the current directory. |

```json
{
  "ESPN_S2": "your-espn-s2-cookie",
  "ESPN_SWID": "{YOUR-SWID-COOKIE}",
  "ESPN_LEAGUE_ID": "12345678",
  "ESPN_TEAM_NAME": "Your Team Name"
}
```

### Claude Desktop

Add to `claude_desktop_config.json` (macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "espn-fantasy-baseball": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/mcp_espn_bsbl", "run", "espn_fantasy_server.py"]
    }
  }
}
```

## Scripts (experimental)

Standalone helpers in `scripts/`, not part of the MCP server. The projection scripts need extra packages: `uv sync --extra projections`.

- `import_fg_projections.py`: pulls FanGraphs projections (Steamer, ZiPS, ATC, THE BAT, FanGraphs DC; preseason or rest of season) into pandas DataFrames, averages Steamer and ZiPS, and exports to CSV or Excel. It uses FanGraphs' unofficial JSON endpoint, which can change without notice; follow FanGraphs' terms of use.
- `espn_fbl_connect.py`: connects to your league and returns your team, roster, free agents and ATC projections.
- `inspect_matchups.py`: prints the raw scoreboard and box score data ESPN returns. Usage: `uv run python scripts/inspect_matchups.py [year]`.

## Credits

- Based on [KBThree13/mcp_espn_ff](https://github.com/KBThree13/mcp_espn_ff) by Kyle Brogan (MIT License).
- Built on the [espn-api](https://github.com/cwendt94/espn-api) library.
- Weekly stats come from the [MLB Stats API](https://statsapi.mlb.com).
- Projections from [FanGraphs](https://www.fangraphs.com).

## License

MIT. See [LICENSE](LICENSE).
