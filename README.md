# Chess Mentor — v0.1 Game Collector

Downloads the newest public Chess.com games for a username, keeps the newest N standard-chess games with PGNs, parses the move history, and stores the result in PGN, JSON, and SQLite formats.

## Requirements

- Python 3.10+
- Internet access
- A public Chess.com profile/game archive

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows PowerShell activation:

```powershell
.venv\\Scripts\\Activate.ps1
```

## Run

```bash
python collect_games.py
```

Defaults to `notbraveenough` and the latest 100 eligible games.

Override either value:

```bash
python collect_games.py --username notbraveenough --limit 100
```

## Output

- `data/games.pgn` — multi-game PGN file.
- `data/games.json` — raw Chess.com API game objects.
- `data/chess_mentor.db` — SQLite database with `games` and `moves` tables.

Each parsed move stores SAN, UCI, move number, side to move, FEN before/after the move, and PGN comments (including clock annotations when Chess.com supplies them).

## Notes

- Uses Chess.com's public, read-only API. No password or API token is needed.
- The API exposes monthly archives, so the script fetches newest months first.
- Only standard chess games with PGN records are included.
- Chess.com may rate-limit requests. The script makes requests serially and waits briefly between archive requests.
- This stage only collects and parses games. It does not run Stockfish analysis yet.
