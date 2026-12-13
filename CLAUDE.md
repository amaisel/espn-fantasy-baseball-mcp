# CLAUDE.md

Guidance for Claude Code when working in this repository. User-facing docs are in README.md.

## Overview

MCP server for ESPN Fantasy Baseball, built on FastMCP and `espn_api.baseball`. `espn_fantasy_server.py` is the whole server; `scripts/` holds standalone helpers that are not imported by it.

## Commands

```bash
uv sync                                  # install
uv sync --extra projections              # plus pandas/bs4/openpyxl for scripts/
uv run espn_fantasy_server.py            # run the server (stdio)
python -m py_compile espn_fantasy_server.py scripts/*.py
```

## Configuration

Read from the environment, a `.env` or a `secrets.json` in the working directory or next to the server (both gitignored; never commit them):
- `ESPN_S2`, `ESPN_SWID`: cookies, private leagues only
- `ESPN_LEAGUE_ID`: used by `check_connection` and the scripts; other tools take `league_id` as an argument
- `ESPN_TEAM_NAME`: used by `scripts/espn_fbl_connect.py`
- `FG_OUTPUT_DIR`: optional output folder for the FanGraphs Excel export

Do not hardcode league IDs, team names, credentials or personal paths.

## Architecture

- `ESPNFantasyBaseballAPI` caches `League` objects per league/year/credentials. Credentials come from `authenticate()` for the session, else the environment.
- `MLBStatsAPI` looks up players on statsapi.mlb.com and sums game logs for a Monday-Sunday week. `get_accurate_weekly_stats` sums batting stats from active hitters and pitching stats from active pitchers (bench and IL excluded) and computes OBP, ERA and WHIP.
- Week numbers: ESPN's `matchupPeriodId` is the fantasy week. `season_week1_start()` (Monday on or before March 31) is used for date ranges and as the fallback current week.
- Tools return strings, never raise; errors are logged to stderr. Never log credential values.
