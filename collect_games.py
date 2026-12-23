from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import chess
import chess.pgn
import requests

USERNAME = "notbraveenough"
GAME_LIMIT = 100
BASE_URL = "https://api.chess.com/pub"
USER_AGENT = "ChessMentor/0.1 (personal chess analysis)"
DATA_DIR = Path("data")
DB_PATH = DATA_DIR / "chess_mentor.db"
JSON_PATH = DATA_DIR / "games.json"
PGN_PATH = DATA_DIR / "games.pgn"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("chess-mentor")


def get_json(session: requests.Session, url: str) -> dict[str, Any]:
    response = session.get(url, timeout=30)
    if response.status_code == 429:
        raise RuntimeError("Chess.com rate-limited the request (HTTP 429). Wait a little and retry.")
    if response.status_code == 404:
        raise RuntimeError(f"Chess.com returned 404 for {url}. Check the username and archive URL.")
    response.raise_for_status()
    return response.json()


def collect_games(username: str, limit: int) -> list[dict[str, Any]]:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

    archive_url = f"{BASE_URL}/player/{username.lower()}/games/archives"
    log.info("Requesting archive list for %s", username)
    archive_data = get_json(session, archive_url)
    archives = archive_data.get("archives", [])

    if not archives:
        log.warning("No public game archives found.")
        return []

    collected: dict[str, dict[str, Any]] = {}

    for archive_url in reversed(archives):
        log.info("Fetching %s", archive_url.rsplit("/", 2)[-2:])
        archive = get_json(session, archive_url)

        for game in archive.get("games", []):
            if game.get("rules", "chess") != "chess":
                continue
            if not game.get("pgn"):
                continue

            identity = game.get("uuid") or game.get("url")
            if not identity:
                identity = f'{game.get("end_time")}:{game["pgn"][:100]}'
            collected[identity] = game

        ordered = sorted(
            collected.values(),
            key=lambda item: int(item.get("end_time", 0)),
            reverse=True,
        )
        log.info("Found %d eligible games so far", len(ordered))

        if len(ordered) >= limit:
            break

        time.sleep(0.25)

    games = sorted(
        collected.values(),
        key=lambda item: int(item.get("end_time", 0)),
        reverse=True,
    )[:limit]

    return games


def iso_time(timestamp: int | None) -> str | None:
    if not timestamp:
        return None
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def player_side(game: dict[str, Any], username: str) -> str | None:
    username = username.casefold()
    if game.get("white", {}).get("username", "").casefold() == username:
        return "white"
    if game.get("black", {}).get("username", "").casefold() == username:
        return "black"
    return None


def parse_pgn(pgn_text: str) -> tuple[dict[str, str], list[dict[str, Any]]]:
    import io

    parsed = chess.pgn.read_game(io.StringIO(pgn_text))
    if parsed is None:
        raise ValueError("PGN could not be parsed.")

    if parsed.errors:
        messages = "; ".join(str(error) for error in parsed.errors)
        raise ValueError(f"PGN contains parsing errors: {messages}")

    board = parsed.board()
    moves: list[dict[str, Any]] = []

    for ply, node in enumerate(parsed.mainline(), start=1):
        move = node.move
        fen_before = board.fen()
        san = board.san(move)
        uci = move.uci()
        mover = "white" if board.turn == chess.WHITE else "black"
        move_number = board.fullmove_number
        board.push(move)

        moves.append({
            "ply": ply,
            "move_number": move_number,
            "side": mover,
            "san": san,
            "uci": uci,
            "comment": node.comment,
            "fen_before": fen_before,
            "fen_after": board.fen(),
        })

    headers = {str(key): str(value) for key, value in parsed.headers.items()}
    return headers, moves


def initialize_database(connection: sqlite3.Connection) -> None:
    connection.executescript("""
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS games (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            played_at TEXT,
            end_time INTEGER,
            white_username TEXT,
            black_username TEXT,
            white_rating INTEGER,
            black_rating INTEGER,
            white_result TEXT,
            black_result TEXT,
            user_color TEXT,
            user_result TEXT,
            time_control TEXT,
            time_class TEXT,
            rated INTEGER,
            rules TEXT,
            opening_url TEXT,
            game_url TEXT,
            pgn TEXT NOT NULL,
            headers_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS moves (
            game_id TEXT NOT NULL,
            ply INTEGER NOT NULL,
            move_number INTEGER NOT NULL,
            side TEXT NOT NULL,
            san TEXT NOT NULL,
            uci TEXT NOT NULL,
            fen_before TEXT NOT NULL,
            fen_after TEXT NOT NULL,
            comment TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (game_id, ply),
            FOREIGN KEY (game_id) REFERENCES games(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_games_end_time ON games(end_time DESC);
        CREATE INDEX IF NOT EXISTS idx_moves_game_ply ON moves(game_id, ply);
    """)
    connection.commit()


def save_results(username: str, games: list[dict[str, Any]]) -> dict[str, int]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    JSON_PATH.write_text(
        json.dumps(games, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    PGN_PATH.write_text(
        "\n\n".join(game["pgn"].strip() for game in games) + ("\n" if games else ""),
        encoding="utf-8",
    )

    connection = sqlite3.connect(DB_PATH)
    initialize_database(connection)

    parsed_count = 0
    failed_count = 0

    with connection:
        for index, game in enumerate(games, start=1):
            game_id = str(game.get("uuid") or game.get("url") or f"game-{index}")
            white = game.get("white", {})
            black = game.get("black", {})
            side = player_side(game, username)
            user_result = game.get(side, {}).get("result") if side else None

            try:
                headers, moves = parse_pgn(game["pgn"])
            except Exception as error:
                failed_count += 1
                log.warning("Skipping unparseable game %s: %s", game_id, error)
                continue

            connection.execute("""
                INSERT OR REPLACE INTO games (
                    id, username, played_at, end_time,
                    white_username, black_username,
                    white_rating, black_rating,
                    white_result, black_result,
                    user_color, user_result,
                    time_control, time_class, rated, rules,
                    opening_url, game_url, pgn, headers_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                game_id,
                username,
                iso_time(game.get("end_time")),
                game.get("end_time"),
                white.get("username"),
                black.get("username"),
                white.get("rating"),
                black.get("rating"),
                white.get("result"),
                black.get("result"),
                side,
                user_result,
                game.get("time_control"),
                game.get("time_class"),
                int(bool(game.get("rated"))),
                game.get("rules"),
                game.get("eco"),
                game.get("url"),
                game["pgn"],
                json.dumps(headers, ensure_ascii=False),
            ))

            connection.execute("DELETE FROM moves WHERE game_id = ?", (game_id,))
            connection.executemany("""
                INSERT INTO moves (
                    game_id, ply, move_number, side, san, uci,
                    fen_before, fen_after, comment
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (
                    game_id,
                    move["ply"],
                    move["move_number"],
                    move["side"],
                    move["san"],
                    move["uci"],
                    move["fen_before"],
                    move["fen_after"],
                    move["comment"],
                )
                for move in moves
            ])
            parsed_count += 1

    connection.close()
    return {"downloaded": len(games), "parsed": parsed_count, "failed": failed_count}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download and parse a player's latest Chess.com games."
    )
    parser.add_argument("--username", default=USERNAME)
    parser.add_argument("--limit", type=int, default=GAME_LIMIT)
    args = parser.parse_args()

    if args.limit < 1:
        parser.error("--limit must be at least 1")

    try:
        games = collect_games(args.username, args.limit)
        summary = save_results(args.username, games)
    except requests.RequestException as error:
        log.error("Network/API request failed: %s", error)
        return 1
    except (RuntimeError, ValueError) as error:
        log.error("%s", error)
        return 1

    print("\nCollection complete")
    print(f"Downloaded: {summary['downloaded']}")
    print(f"Parsed:     {summary['parsed']}")
    print(f"Failed:     {summary['failed']}")
    print(f"PGN file:   {PGN_PATH.resolve()}")
    print(f"JSON file:  {JSON_PATH.resolve()}")
    print(f"SQLite DB:  {DB_PATH.resolve()}")

    if summary["downloaded"] < args.limit:
        print(f"\nNote: only {summary['downloaded']} eligible public games were available.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
