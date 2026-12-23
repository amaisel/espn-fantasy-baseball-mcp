# CLAUDE.md

Guidance for Claude Code when working in this repository. User-facing docs are in README.md.

## Overview

MCP server for ESPN Fantasy Baseball, built on FastMCP and `espn_api.baseball`. `espn_fantasy_server.py` is the whole server; `scripts/` holds standalone helpers that are not imported by it; the ESPN ones import its config loading and `api`. `tests/` runs against mocked HTTP.

## Commands

```bash
uv sync                                  # install
uv sync --extra projections              # plus pandas/bs4/openpyxl for scripts/
uv run espn_fantasy_server.py            # run the server (stdio)
uv run python -m py_compile espn_fantasy_server.py scripts/*.py
uv run pytest                            # mocked ESPN and MLB responses
```

## Configuration

Read from the environment, a `.env` or a `secrets.json` in the working directory or next to the server (both gitignored; never commit them):
- `ESPN_S2`, `ESPN_SWID`: cookies, private leagues only
- `ESPN_LEAGUE_ID`: used by `check_connection` and the scripts; other tools take `league_id` as an argument
- `ESPN_TEAM_NAME`: used by `scripts/espn_fbl_connect.py`
- `FG_OUTPUT_DIR`: optional output folder for the FanGraphs Excel export

Do not hardcode league IDs, team names, credentials or personal paths.

## Architecture

- `ESPNFantasyBaseballAPI` caches `League` objects per league/year/credentials for 5 minutes. `League` subclasses espn_api's to keep the raw response (`league.raw`). Credentials come from `authenticate()` for the session, else the environment.
- `MLBStatsAPI` looks up players on statsapi.mlb.com and returns game logs for a date range. Players are matched on MLB's player list for that season, never on today's team. `get_accurate_weekly_stats` sums batting stats from active hitters and pitching stats from active pitchers (P, SP and RP slots; bench and IL excluded), for the days each was active.
- `daily_lineups()` gets each past day's lineup from ESPN (`view=mRoster` with `scoringPeriodId`), cached on the `League`; today and later use the current one. A day ESPN does not return uses the closest day's and is reported in `lineup_fallback`. Lineups and game logs are fetched by up to `MAX_WORKERS` threads.
- `WEEKLY_STATS` maps ESPN stat IDs to MLB fields; the league's `scoringItems` pick which are shown. Unfetched players and unsupported categories are reported, never counted as zero.
- Week numbers: ESPN's `matchupPeriodId` is the fantasy week and `currentMatchupPeriod` the current one. An ESPN scoring period is a day; `scoring_period_calendar()` gets its date from the pro schedule. `matchup_dates()` uses a matchup's `pointsByScoringPeriod` days when present, else counts Monday-Sunday weeks and labels the result approximate. `matchup_periods` holds week numbers, not days.
- Team IDs can have gaps: use `find_team()`, not list positions.
- Register tools with `@espn_tool`: it returns errors as strings and redacts cookies. Log with `log_error`, which redacts too. ESPNAccessDenied text and league members' `id` (their SWID) can hold cookie values, so never output them.
