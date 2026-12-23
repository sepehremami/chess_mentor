
import argparse
import csv
import io
import json
import logging
import sqlite3
from pathlib import Path

import chess
import chess.engine
import chess.pgn


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)

DEFAULT_USERNAME = "notbraveenough"
DEFAULT_ENGINE = "/opt/homebrew/bin/stockfish"


def classify_loss(cp_loss):
    if cp_loss < 50:
        return "good"
    if cp_loss < 100:
        return "inaccuracy"
    if cp_loss < 200:
        return "mistake"
    return "blunder"


def score_cp(info, turn):
    return info["score"].pov(turn).score(mate_score=100000)


def variation_san(board, moves):
    position = board.copy()
    result = []

    for move in moves:
        if move not in position.legal_moves:
            break

        result.append(position.san(move))
        position.push(move)

    return result


def analyze_move(engine, board, played_move, depth):
    limit = chess.engine.Limit(depth=depth)

    best_info = engine.analyse(board, limit)
    best_move = best_info["pv"][0]
    best_eval = score_cp(best_info, board.turn)

    if played_move == best_move:
        played_info = best_info
    else:
        played_info = engine.analyse(
            board,
            limit,
            root_moves=[played_move],
        )

    played_eval = score_cp(played_info, board.turn)
    cp_loss = max(0, best_eval - played_eval)

    return {
        "best_move": best_move,
        "best_eval_cp": best_eval,
        "played_eval_cp": played_eval,
        "cp_loss": cp_loss,
        "classification": classify_loss(cp_loss),
        "best_line": variation_san(board, best_info.get("pv", [])),
        "played_line": variation_san(board, played_info.get("pv", [])),
    }


def load_games(path, username):
    with open(path, encoding="utf-8") as file:
        data = json.load(file)

    games = []

    for item in data:
        pgn_text = item.get("pgn")
        if not pgn_text:
            continue

        game = chess.pgn.read_game(io.StringIO(pgn_text))

        if game is None:
            continue

        headers = game.headers
        white = headers.get("White", "")
        black = headers.get("Black", "")

        if white.casefold() == username.casefold():
            user_color = chess.WHITE
        elif black.casefold() == username.casefold():
            user_color = chess.BLACK
        else:
            continue

        games.append({
            "game": game,
            "user_color": user_color,
            "game_id": item.get("uuid") or item.get("url") or str(len(games)),
            "url": item.get("url", ""),
            "time_class": item.get("time_class", ""),
            "time_control": item.get("time_control", ""),
            "user_rating": (
                item.get("white", {}).get("rating")
                if user_color == chess.WHITE
                else item.get("black", {}).get("rating")
            ),
            "opponent_rating": (
                item.get("black", {}).get("rating")
                if user_color == chess.WHITE
                else item.get("white", {}).get("rating")
            ),
        })

    return games


def analyze_games(args):
    input_path = Path(args.input)
    output_path = Path("data")
    output_path.mkdir(exist_ok=True)

    games = load_games(input_path, args.username)

    if not games:
        raise RuntimeError(
            f"No games found for username: {args.username}"
        )

    total_moves = sum(
        sum(
            1 for move in game_data["game"].mainline_moves()
            if game_data["game"].board().turn == game_data["user_color"]
        )
        for game_data in []
    )

    logging.info("Loaded %s games", len(games))
    logging.info("Starting Stockfish at depth %s", args.depth)

    results = []

    with chess.engine.SimpleEngine.popen_uci(args.engine) as engine:
        engine.configure({
            "Threads": args.threads,
            "Hash": args.hash,
        })

        for game_number, game_data in enumerate(games, start=1):
            game = game_data["game"]
            board = game.board()
            user_color = game_data["user_color"]

            logging.info(
                "Game %s/%s | %s",
                game_number,
                len(games),
                game_data["game_id"],
            )

            for ply, played_move in enumerate(
                game.mainline_moves(),
                start=1,
            ):
                if board.turn == user_color:
                    move_number = board.fullmove_number
                    color = "white" if board.turn else "black"
                    played_san = board.san(played_move)
                    fen = board.fen()

                    analysis = analyze_move(
                        engine,
                        board,
                        played_move,
                        args.depth,
                    )

                    best_san = board.san(analysis["best_move"])

                    result = {
                        "game_id": game_data["game_id"],
                        "url": game_data["url"],
                        "time_class": game_data["time_class"],
                        "time_control": game_data["time_control"],
                        "user_rating": game_data["user_rating"],
                        "opponent_rating": game_data["opponent_rating"],
                        "color": color,
                        "move_number": move_number,
                        "ply": ply,
                        "fen": fen,
                        "played_move": played_san,
                        "played_uci": played_move.uci(),
                        "best_move": best_san,
                        "best_uci": analysis["best_move"].uci(),
                        "best_eval_cp": analysis["best_eval_cp"],
                        "played_eval_cp": analysis["played_eval_cp"],
                        "cp_loss": analysis["cp_loss"],
                        "classification": analysis["classification"],
                        "best_line": analysis["best_line"],
                        "played_line": analysis["played_line"],
                    }

                    results.append(result)

                    if result["classification"] != "good":
                        logging.info(
                            "  %s%d %s -> %s | loss: %d cp | %s",
                            color[0].upper(),
                            move_number,
                            played_san,
                            best_san,
                            result["cp_loss"],
                            result["classification"],
                        )

                board.push(played_move)

    json_path = output_path / "analysis.json"
    csv_path = output_path / "mistakes.csv"
    db_path = Path(args.database)

    with open(json_path, "w", encoding="utf-8") as file:
        json.dump(results, file, indent=2, ensure_ascii=False)

    if results:
        with open(csv_path, "w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(
                file,
                fieldnames=results[0].keys(),
            )
            writer.writeheader()
            writer.writerows(results)

    with sqlite3.connect(db_path) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS move_analysis (
                game_id TEXT NOT NULL,
                ply INTEGER NOT NULL,
                data TEXT NOT NULL,
                PRIMARY KEY (game_id, ply)
            )
        """)

        connection.executemany(
            """
            INSERT OR REPLACE INTO move_analysis
            (game_id, ply, data)
            VALUES (?, ?, ?)
            """,
            [
                (
                    result["game_id"],
                    result["ply"],
                    json.dumps(result, ensure_ascii=False),
                )
                for result in results
            ],
        )

    counts = {}

    for result in results:
        category = result["classification"]
        counts[category] = counts.get(category, 0) + 1

    logging.info("Analysis complete")
    logging.info("Games analyzed: %s", len(games))
    logging.info("Your moves analyzed: %s", len(results))
    logging.info("Classification summary: %s", counts)
    logging.info("JSON: %s", json_path)
    logging.info("CSV: %s", csv_path)
    logging.info("SQLite: %s", db_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()

    parser.add_argument("--username", default=DEFAULT_USERNAME)
    parser.add_argument("--engine", default=DEFAULT_ENGINE)
    parser.add_argument("--depth", type=int, default=16)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--hash", type=int, default=512)
    parser.add_argument("--input", default="data/games.json")
    parser.add_argument("--database", default="data/chess_mentor.db")

    analyze_games(parser.parse_args())

