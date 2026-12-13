#!/usr/bin/env python3
"""Print the raw scoreboard and box score data ESPN returns for your league.

Needs ESPN_LEAGUE_ID (plus ESPN_S2/ESPN_SWID for private leagues).
Usage: python scripts/inspect_matchups.py [year]
"""

from espn_api.baseball import League
import datetime
import os
import sys

def inspect_matchups(year=None):
    """Show what matchup data we can pull from ESPN"""
    
    league_id = os.getenv('ESPN_LEAGUE_ID')
    if not league_id:
        print("Please set the ESPN_LEAGUE_ID environment variable.")
        return
    year = year or datetime.datetime.now().year
    
    try:
        # Connect to league
        league = League(league_id=int(league_id), year=year,
                        espn_s2=os.getenv('ESPN_S2'), swid=os.getenv('ESPN_SWID'))
        
        print(f"League: {league.settings.name}")
        print(f"Current week (raw): {league.current_week}")
        print(f"Year: {league.year}")
        print()
        
        # Test scoreboard method (uses matchupPeriod)
        print("Testing scoreboard method...")
        try:
            current_scoreboard = league.scoreboard()
            print(f"Current scoreboard: {len(current_scoreboard)} matchups")
            
            if current_scoreboard:
                first_matchup = current_scoreboard[0]
                print(f"First matchup type: {type(first_matchup).__name__}")
                
                # Check attributes
                attrs = [attr for attr in dir(first_matchup) if not attr.startswith('_')]
                print(f"Matchup attributes: {attrs}")
                
                # Try to access some common attributes
                for attr in ['matchup_period', 'scoring_period', 'data', 'home_team', 'away_team']:
                    try:
                        value = getattr(first_matchup, attr, 'NOT_FOUND')
                        print(f"  {attr}: {value}")
                    except Exception as e:
                        print(f"  {attr}: Error - {e}")
        except Exception as e:
            print(f"Scoreboard error: {e}")
        
        print()
        
        # Test box_scores method (uses matchup_period and scoring_period)
        print("Testing box_scores method...")
        try:
            current_box_scores = league.box_scores()
            print(f"Current box scores: {len(current_box_scores)} matchups")
            
            if current_box_scores:
                first_box = current_box_scores[0]
                print(f"First box score type: {type(first_box).__name__}")
                
                # Check attributes
                attrs = [attr for attr in dir(first_box) if not attr.startswith('_')]
                print(f"BoxScore attributes: {attrs}")
                
                # Try to access some common attributes
                for attr in ['matchup_period', 'scoring_period', 'data', 'home_team', 'away_team']:
                    try:
                        value = getattr(first_box, attr, 'NOT_FOUND')
                        print(f"  {attr}: {value}")
                    except Exception as e:
                        print(f"  {attr}: Error - {e}")
        except Exception as e:
            print(f"Box scores error: {e}")
        
        print()
        
        # Test specific weeks
        print("Testing specific matchup periods...")
        current = league.current_week or 1
        for period in range(max(1, current - 2), current + 1):
            try:
                scoreboard = league.scoreboard(matchupPeriod=period)
                box_scores = league.box_scores(matchup_period=period)
                print(f"Period {period}: {len(scoreboard)} scoreboard, {len(box_scores)} box scores")
                
                if scoreboard and hasattr(scoreboard[0], 'data'):
                    # Try to print raw data structure
                    print(f"  Sample data keys: {list(scoreboard[0].data.keys()) if hasattr(scoreboard[0], 'data') else 'No data attr'}")
                    
            except Exception as e:
                print(f"Period {period}: Error - {e}")
        
    except Exception as e:
        print(f"League connection error: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    inspect_matchups(int(sys.argv[1]) if len(sys.argv) > 1 else None)