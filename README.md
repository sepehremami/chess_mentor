# Chess Mentor

Collects public Chess.com games for a player, runs mate-aware Stockfish analysis,
stores the results in JSON/CSV/SQLite, and serves a local Flask web interface for
dashboard statistics and game review.

## Requirements

- Python 3.10+
- Internet access (collector only)
- A public Chess.com profile/game archive
- Stockfish for engine analysis (e.g. `/usr/games/stockfish` on Linux)

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows PowerShell activation:

```powershell
.venv\Scripts\Activate.ps1
```

## Collect games

```bash
python collect_games.py
```

Defaults to `notbraveenough` and the latest 100 eligible games.

Override either value:

```bash
python collect_games.py --username notbraveenough --limit 100
```

Output:

- `data/games.pgn` — multi-game PGN file.
- `data/games.json` — raw Chess.com API game objects.
- `data/chess_mentor.db` — SQLite database with `games` and `moves` tables.

Each parsed move stores SAN, UCI, move number, side to move, FEN before/after
the move, and PGN comments (including clock annotations when Chess.com
supplies them).

## Analysis (mate-aware, parallel, resumable)

`analyze_games.py` classifies moves from the player's point of view and keeps
mate scores separate from centipawn scores. Mate scores are never converted
into artificial centipawn values.

### Parallel analysis

```bash
python analyze_games.py --input data/games.json --workers 4 --depth 16
```

- `--workers N` starts `N` worker processes, each with its own Stockfish
  engine process. Default: `min(4, CPU count)`.
- `--threads` and `--hash` configure each engine (defaults: `1` thread,
  `256` MB hash). Options are only sent when the engine advertises them.
- `--depth` sets the search depth (default: `16`).
- Positions are deduplicated by `(FEN, played_uci)` before search, so repeated
  positions are only analyzed once.
- Progress is written to a JSONL checkpoint as moves finish. If the run is
  interrupted, rerun the same command to resume without repeating completed
  moves. The checkpoint is removed after the final outputs are written.
- `--fresh` ignores existing results/checkpoints and re-analyzes from scratch.
- `--engine PATH` overrides the Stockfish binary (default:
  `/usr/games/stockfish`).

### Outputs and version safety

The analyzer defaults to `--output-suffix _v3`, so existing v1 and v2 files are
never overwritten:

- `data/analysis_v3.json` — per-move analysis records.
- `data/mistakes_v3.csv` — same records as CSV.
- `data/analysis_v3_stats.json` — separate ordinary and mate statistics.
- SQLite table `move_analysis_v3` in `data/chess_mentor.db`.

Use `--output-suffix _v4` (or another name containing only letters, digits, and
underscores) to create a new version. Empty, `_v1`, and `_v2` suffixes are
rejected to protect the original outputs (`data/analysis.json`,
`data/mistakes.csv`, `move_analysis`) and v2 outputs (`data/analysis_v2.json`,
`data/mistakes_v2.csv`, `data/analysis_v2_stats.json`, `move_analysis_v2`).

To rebuild analysis outputs from an existing v1 analysis without running
Stockfish (recovers mate distances from the legacy `mate_score=100000`
encoding):

```bash
python analyze_games.py --from-legacy data/analysis.json
```

### Evaluation fields

For both the best move and the played move, the engine evaluation is stored
from the moving player's perspective:

| Field | Meaning |
|-------|---------|
| `best_eval_cp` / `played_eval_cp` | Centipawn score, or `null` when the evaluation is a forced mate. |
| `best_mate` / `played_mate` | Mate distance in moves, or `null` when the evaluation is ordinary centipawns. Positive means the player delivers mate; negative means the player is being mated. |
| `cp_loss` | Centipawn loss, only for ordinary centipawn comparisons; `null` for mate-related records. |
| `evaluation_type` | `cp`, `mate`, `mixed`, or `unknown`. |
| `loss_type` | `cp`, `missed_mate`, `allows_mate`, `mate_comparison`, `mate_avoided`, `mate_found`, or `unknown`. |
| `classification` | Ordinary: `good`, `inaccuracy`, `mistake`, `blunder`. Mate-related: `missed_mate`, `allows_mate`, `mate_improved`, `mate_maintained`, `mate_worse`, `mate_terminal`, `mate_avoided`, `mate_found`, `unknown`. |
| `mate_change` | For `mate_comparison` records: `improved`, `maintained`, or `worse`; otherwise `null`. |

Mate-aware classification rules:

- Best move forces mate, played move does not → `missed_mate`.
- Played move allows a forced mate against the player → `allows_mate`.
- Both evaluations are centipawns → existing CPL thresholds
  (`<50` good, `<100` inaccuracy, `<200` mistake, otherwise blunder).
- Both evaluations are mate scores → compared by outcome and mate distance
  without centipawns, recorded as `mate_improved` / `mate_maintained` /
  `mate_worse`.

`average_cpl` in the stats file is computed only from ordinary centipawn
comparisons; mate-related records are excluded and reported separately
(`missed_forced_mates`, `moves_allowing_forced_mate`, `mate_comparison_moves`).

## Web interface

A lightweight local Flask app reads the SQLite database and existing analysis
rows. It does not run Stockfish or re-implement move classification; it only
aggregates and displays stored analysis.

```bash
python app.py
# Open http://127.0.0.1:5000
```

The web app defaults to the existing `move_analysis_v2` table. To view
analysis produced by the analyzer's new default `_v3` suffix:

```bash
python app.py --suffix _v3
```

Options and environment variables:

- `--database PATH` / `CHESS_MENTOR_DB` — SQLite database path (default:
  `data/chess_mentor.db`).
- `--suffix SUFFIX` / `CHESS_MENTOR_ANALYSIS_SUFFIX` — analysis table suffix
  (default: `_v2`).
- `--host`, `--port`, `--debug` — Flask server options (default:
  `127.0.0.1:5000`).

Features:

- **Dashboard**: analyzed games and moves, average CPL (ordinary moves only),
  good/inaccuracy/mistake/blunder bars, missed mates and moves allowing mate,
  White vs Black performance, and Bullet/Blitz/Rapid performance.
- **Game history**: analyzed games with date, opponent, color, result, time
  control, mistakes, blunders, mate errors, and average CPL. Filters for time
  class, color, and from/to date; clicking Review opens the game.
- **Game review**: interactive move navigation (buttons, move list, arrow keys),
  board orientation by player color, played move and Stockfish best-move
  arrows/highlights, classification badges, CPL or mate-distance details
  (never converting mate scores to CPL), and best/played principal variations.
- **JSON API**: `GET /api/games/<game_id>` returns the game, moves, attached
  analysis, and summary used by the review page.

## Tests

```bash
python -m unittest discover -s tests -v
```

The test suite covers the original mate-aware analysis logic, parallel worker
execution/deduplication/resume behavior, output protection, and the web app
data layer, routes, filters, review data/API, and error handling.

## Notes

- Uses Chess.com's public, read-only API. No password or API token is needed.
- The API exposes monthly archives, so the collector fetches newest months
  first.
- Only standard chess games with PGN records are included.
- Chess.com may rate-limit requests. The collector makes requests serially and
  waits briefly between archive requests.
- The web interface is read-only, has no authentication, and is intended for
  local use.
- Stockfish must be installed separately for engine analysis; tests use a fake
  UCI engine so they do not require a real engine binary.
