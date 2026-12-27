# ESPN Fantasy Baseball MCP Server

[![Tests](https://github.com/amaisel/espn-fantasy-baseball-mcp/actions/workflows/test.yml/badge.svg)](https://github.com/amaisel/espn-fantasy-baseball-mcp/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

An MCP (Model Context Protocol) server that lets LLMs like Claude read your ESPN Fantasy Baseball league: rosters, standings, matchups, player stats and weekly category totals. Live testing covered one historical public points league. The server also accepts ESPN session cookies for private leagues.

## Example workflow

Ask your MCP client: *In league [league ID], how did [team name] perform this
matchup period, and which categories need attention?*

A client can:

1. Call `get_league_info` with the league ID to identify the scoring format,
   categories and the named team's ID.
2. Call `get_matchup_info` for head-to-head leagues or `get_league_standings`
   for rotisserie leagues. Call `get_team_roster` to inspect the current roster.
3. For a category league, call `get_accurate_weekly_stats` with the league ID
   and `week`. Supply both `start_date` and `end_date` from the ESPN league
   page when available to reconstruct the period's totals from daily active
   lineups and MLB game logs.
4. Summarize the returned category totals, missing players, unsupported
   categories and any approximate dates or lineup fallbacks. Missing data
   should remain visible.

This is an illustrative tool sequence. The category-league path is covered
by mocked tests and has not been verified against a live category league.
The client writes the explanation from returned data; the server exposes
read tools. For private leagues, configure cookies locally and keep them out
of the chat.

## Tools

The league tools take `league_id` as an argument; `year` defaults to the current season.

| Tool | What it does |
| --- | --- |
| `check_connection()` | Connects to the league in `ESPN_LEAGUE_ID` for the current season to confirm your setup works. Run this first. |
| `authenticate(espn_s2, swid)` | Stores ESPN cookies for this session, without checking them. The cookies pass through the chat, so prefer the config below. |
| `logout()` | Clears cookies stored with `authenticate`. Cookies from your config are still used. |
| `get_league_info(league_id, year)` | League name, teams and their IDs, scoring format, scoring categories and current week. |
| `get_team_roster(league_id, team_id, year)` | A team's players with position, MLB team, points and stats. |
| `get_team_info(league_id, team_id, year)` | Team record, standing, division and transaction counts. |
| `get_player_stats(league_id, player_name, year)` | Stats for a player on one of the league's teams. |
| `get_league_standings(league_id, year)` | Current standings, in ESPN's order. |
| `get_matchup_info(league_id, week, year)` | Matchups and scores for a week (default: current week). |
| `get_accurate_weekly_stats(league_id, week, year, start_date, end_date)` | Weekly totals per team for your league's scoring categories, built from MLB Stats API game logs. Default: current week. |

Notes on `get_accurate_weekly_stats`:
- A player counts only on the days ESPN has them in the team's active lineup (bench and IL excluded). Today and later days use the current lineup. If ESPN doesn't return a day's lineup, the closest day's is used and `lineup_fallback` lists the days affected.
- `players_counted` counts successfully processed active-lineup entries, grouped by player name, MLB team and batting or pitching role. A two-way player active in both roles can count twice.
- Totals can differ slightly from ESPN's: MLB's game logs include later scoring changes, and count a suspended game on the day it started.
- ESPN's data dates every scoring day, but may not say which days a matchup covers. When it doesn't, the tool counts Monday to Sunday weeks and labels the dates `APPROXIMATE`; they can be off by a week or more around a long opening or All-Star matchup. Pass `start_date` and `end_date` (`YYYY-MM-DD`) from your league's page to be exact.
- Categories come from your league's settings. It covers AB, H, AVG, 2B, 3B, HR, TB, SLG, BB, OBP, OPS, R, RBI, SB, CS, SB-CS and strikeouts for hitters, and outs, H, BB, HR, ER, W, L, SV, HLD, SVHD, QS, K, K/9, K/BB, ERA and WHIP for pitchers. Anything else is listed under `unsupported_categories`.
- Players whose stats can't be fetched are listed under `players_missing` instead of counting as zero. `n/a` means the data was missing, or there were no innings or at-bats to divide by.

League data, daily lineups and MLB's player list are cached for 5 minutes.

## Setup

Requires Python 3.12 or 3.13 and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/amaisel/espn-fantasy-baseball-mcp.git
cd espn-fantasy-baseball-mcp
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
| `FG_OUTPUT_DIR` | FanGraphs Excel export | Optional. Set it as an environment variable; `import_fg_projections.py` does not read the config files. Defaults to the current directory. |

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
      "args": ["--directory", "/absolute/path/to/espn-fantasy-baseball-mcp", "run", "espn_fantasy_server.py"]
    }
  }
}
```

## Scripts (experimental)

Standalone helpers in `scripts/`, not part of the MCP server. The ESPN ones read the same configuration as the server. The projection scripts need extra packages: `uv sync --extra projections`.

- `import_fg_projections.py`: pulls FanGraphs projections (Steamer, ZiPS, ATC, THE BAT, FanGraphs DC; preseason or rest of season) into pandas DataFrames, averages Steamer and ZiPS, and exports to CSV or Excel. It uses FanGraphs' unofficial JSON endpoint, which can change without notice; follow FanGraphs' terms of use.
- `espn_fbl_connect.py`: connects to your league and returns your team, roster, free agents and ATC projections.
- `inspect_matchups.py`: prints the scoreboard and box score data espn-api returns. Usage: `uv run python scripts/inspect_matchups.py [year]`.

## Tests

```bash
uv run pytest
```

The tests use mocked ESPN and MLB responses, written by hand rather than recorded, so they don't check that the live APIs still answer in that shape.

In December 2026 the league tools were also run against one real league: a public points league from 2021. Category leagues, private leagues and the current season haven't been checked on real data.

## Credits

- Based on [KBThree13/mcp_espn_ff](https://github.com/KBThree13/mcp_espn_ff) by Kyle Brogan (MIT License).
- Built on the [espn-api](https://github.com/cwendt94/espn-api) library.
- Weekly stats come from the [MLB Stats API](https://statsapi.mlb.com).
- Projections from [FanGraphs](https://www.fangraphs.com).

## License

MIT. See [LICENSE](LICENSE).
