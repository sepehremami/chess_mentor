import argparse
import csv
import io
import json
import logging
import multiprocessing
import os
import queue
import re
import sqlite3
from collections import Counter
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
DEFAULT_ENGINE = "/usr/games/stockfish"
DEFAULT_WORKERS = min(4, os.cpu_count() or 1)
DEFAULT_OUTPUT_SUFFIX = "_v3"

# v1 (empty suffix) and v2 outputs are treated as immutable.
PROTECTED_OUTPUT_SUFFIXES = {"", "_v1", "_v2"}

# Legacy analysis converted mate scores with mate_score=100000, so values
# beyond +/-50000 are guaranteed to be mate scores, never real centipawns.
LEGACY_MATE_THRESHOLD = 50000
LEGACY_MATE_BASE = 100000

EVALUATION_FIELDS = (
    "best_eval_cp",
    "played_eval_cp",
    "best_mate",
    "played_mate",
    "cp_loss",
    "classification",
    "evaluation_type",
    "loss_type",
    "mate_change",
)

RESULT_FIELDS = (
    "game_id",
    "url",
    "time_class",
    "time_control",
    "user_rating",
    "opponent_rating",
    "color",
    "move_number",
    "ply",
    "fen",
    "played_move",
    "played_uci",
    "best_move",
    "best_uci",
    "best_eval_cp",
    "played_eval_cp",
    "best_mate",
    "played_mate",
    "cp_loss",
    "classification",
    "evaluation_type",
    "loss_type",
    "mate_change",
    "best_line",
    "played_line",
)


def classify_loss(cp_loss):
    if cp_loss < 50:
        return "good"
    if cp_loss < 100:
        return "inaccuracy"
    if cp_loss < 200:
        return "mistake"
    return "blunder"


def extract_evaluation(info, turn):
    """Return (centipawns, mate) from the moving player's perspective.

    Exactly one of the two values is set for a known evaluation: centipawns
    when the engine reports an ordinary score, mate distance when it reports
    a forced mate. Both are None when the engine supplied no score.
    """
    pov_score = info.get("score") if info else None
    if pov_score is None:
        return None, None

    score = pov_score.pov(turn)
    if score.is_mate():
        return None, score.mate()

    return score.score(), None


def _compare_mate(best_mate, played_mate):
    """Compare two mate distances from the player's perspective."""
    if best_mate == played_mate:
        return "maintained"

    if best_mate > 0:
        if played_mate > 0:
            # Shorter mate is better for the player delivering it.
            return "improved" if played_mate < best_mate else "worse"
        return "worse"

    if best_mate < 0:
        if played_mate < 0:
            # More negative means the player delays being mated longer.
            return "improved" if played_mate < best_mate else "worse"
        return "improved"

    return "worse"


def classify_move(best_cp, best_mate, played_cp, played_mate):
    """Classify a move without ever turning mate scores into centipawns."""
    result = {
        "best_eval_cp": best_cp,
        "played_eval_cp": played_cp,
        "best_mate": best_mate,
        "played_mate": played_mate,
        "cp_loss": None,
        "classification": "unknown",
        "evaluation_type": "unknown",
        "loss_type": "unknown",
        "mate_change": None,
    }

    best_is_mate = best_mate is not None
    played_is_mate = played_mate is not None

    if not best_is_mate and not played_is_mate:
        if best_cp is None or played_cp is None:
            return result

        cp_loss = max(0, best_cp - played_cp)
        result.update({
            "cp_loss": cp_loss,
            "classification": classify_loss(cp_loss),
            "evaluation_type": "cp",
            "loss_type": "cp",
        })
        return result

    result["evaluation_type"] = (
        "mate" if best_is_mate and played_is_mate else "mixed"
    )

    # A: the played move allows a forced mate against the player, when the
    # best move did not already leave the player in a forced loss.
    if (
        played_mate is not None
        and played_mate < 0
        and (best_mate is None or best_mate > 0)
    ):
        result.update({
            "classification": "allows_mate",
            "loss_type": "allows_mate",
        })
        return result

    # B: the best move forces mate for the player, but the played move does
    # not keep a forced mate (it is an ordinary move or allows mate, which
    # was handled above).
    if (
        best_mate is not None
        and best_mate > 0
        and (played_mate is None or played_mate <= 0)
    ):
        result.update({
            "classification": "missed_mate",
            "loss_type": "missed_mate",
        })
        return result

    # C: both evaluations are mate scores. Compare outcomes and distances.
    if best_is_mate and played_is_mate:
        if best_mate == 0 or played_mate == 0:
            result.update({
                "classification": "mate_terminal",
                "loss_type": "mate_comparison",
                "mate_change": "maintained" if best_mate == played_mate else "worse",
            })
            return result

        change = _compare_mate(best_mate, played_mate)
        result.update({
            "classification": f"mate_{change}",
            "loss_type": "mate_comparison",
            "mate_change": change,
        })
        return result

    # D: the best move was a forced loss for the player, but the played
    # ordinary move avoids an immediate forced mate.
    if best_mate is not None and best_mate < 0 and played_mate is None:
        result.update({
            "classification": "mate_avoided",
            "loss_type": "mate_avoided",
        })
        return result

    # E: the played move finds a forced mate while the best line was ordinary.
    if best_mate is None and played_mate is not None and played_mate > 0:
        result.update({
            "classification": "mate_found",
            "loss_type": "mate_found",
        })
        return result

    if best_cp is None or played_cp is None:
        return result

    return result


def variation_san(board, moves):
    position = board.copy()
    result = []

    for move in moves:
        if move not in position.legal_moves:
            break

        result.append(position.san(move))
        position.push(move)

    return result


def analyze_move(engine, board, played_move, depth, cache=None):
    limit = chess.engine.Limit(depth=depth)
    fen = board.fen()

    if cache is not None:
        best_key = ("best", fen)
        best_info = cache.get(best_key)
        if best_info is None:
            best_info = engine.analyse(board, limit)
            cache[best_key] = best_info
    else:
        best_info = engine.analyse(board, limit)

    best_pv = best_info.get("pv") or []
    best_move = best_pv[0] if best_pv else played_move
    best_cp, best_mate = extract_evaluation(best_info, board.turn)

    if played_move == best_move:
        played_info = best_info
    elif cache is not None:
        played_key = ("played", fen, played_move.uci())
        played_info = cache.get(played_key)
        if played_info is None:
            played_info = engine.analyse(
                board,
                limit,
                root_moves=[played_move],
            )
            cache[played_key] = played_info
    else:
        played_info = engine.analyse(
            board,
            limit,
            root_moves=[played_move],
        )

    played_cp, played_mate = extract_evaluation(played_info, board.turn)
    classification = classify_move(best_cp, best_mate, played_cp, played_mate)

    return {
        "best_move": best_move,
        **classification,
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


def build_move_tasks(games):
    """Collect one analysis task per move played by the user."""
    tasks = []

    for game_data in games:
        game = game_data["game"]
        board = game.board()
        user_color = game_data["user_color"]

        for ply, played_move in enumerate(game.mainline_moves(), start=1):
            if board.turn == user_color:
                tasks.append({
                    "order": len(tasks),
                    "game_id": game_data["game_id"],
                    "url": game_data["url"],
                    "time_class": game_data["time_class"],
                    "time_control": game_data["time_control"],
                    "user_rating": game_data["user_rating"],
                    "opponent_rating": game_data["opponent_rating"],
                    "color": "white" if board.turn else "black",
                    "move_number": board.fullmove_number,
                    "ply": ply,
                    "fen": board.fen(),
                    "played_move": board.san(played_move),
                    "played_uci": played_move.uci(),
                })

            board.push(played_move)

    return tasks


def task_key(task):
    return task["game_id"], task["ply"]


def result_key(result):
    return result.get("game_id"), result.get("ply")


def convert_legacy_evaluation(cp):
    """Recover (cp, mate) from a legacy mate_score=100000 evaluation."""
    if cp is None:
        return None, None
    if cp > LEGACY_MATE_THRESHOLD:
        return None, LEGACY_MATE_BASE - cp
    if cp < -LEGACY_MATE_THRESHOLD:
        return None, -LEGACY_MATE_BASE - cp
    return cp, None


def normalize_result(result):
    return {field: result.get(field) for field in RESULT_FIELDS}


def rebuild_from_legacy(legacy_path):
    """Re-classify an existing analysis file without re-running Stockfish."""
    with open(legacy_path, encoding="utf-8") as file:
        legacy_results = json.load(file)

    results = []
    for row in legacy_results:
        row = dict(row)
        best_cp, best_mate = convert_legacy_evaluation(row.get("best_eval_cp"))
        played_cp, played_mate = convert_legacy_evaluation(row.get("played_eval_cp"))
        row.update(classify_move(best_cp, best_mate, played_cp, played_mate))
        results.append(normalize_result(row))

    return results


def load_existing_results(paths, valid_keys=None):
    """Load completed move results from final JSON and/or a JSONL checkpoint."""
    completed = {}

    def add_row(row):
        if not isinstance(row, dict):
            return
        row = normalize_result(row)
        key = result_key(row)
        if key[0] is None or key[1] is None:
            return
        if valid_keys is not None and key not in valid_keys:
            return
        completed[key] = row

    for path in paths:
        path = Path(path)
        if not path.exists():
            continue

        try:
            if path.suffix == ".jsonl":
                with open(path, encoding="utf-8") as file:
                    for line_number, line in enumerate(file, start=1):
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            add_row(json.loads(line))
                        except json.JSONDecodeError:
                            logging.warning(
                                "Ignoring incomplete checkpoint line %s in %s",
                                line_number,
                                path,
                            )
            else:
                with open(path, encoding="utf-8") as file:
                    rows = json.load(file)
                for row in rows:
                    add_row(row)
        except (OSError, ValueError) as error:
            logging.warning("Could not read existing results from %s: %s", path, error)

    return completed


def configure_engine(engine, threads, hash_size):
    """Apply UCI options the engine actually advertises."""
    available = {name.lower() for name in engine.options}
    options = {}
    if "threads" in available:
        options["Threads"] = threads
    if "hash" in available:
        options["Hash"] = hash_size
    if options:
        engine.configure(options)


def _shutdown_engine(engine):
    try:
        engine.quit()
    except Exception:
        try:
            engine.close()
        except Exception:
            pass


def _analyze_task_with_engine(engine, cache, task):
    board = chess.Board(task["fen"])
    played_move = chess.Move.from_uci(task["played_uci"])
    analysis = analyze_move(
        engine,
        board,
        played_move,
        task["depth"],
        cache=cache,
    )
    best_move = analysis.pop("best_move")
    analysis["best_uci"] = best_move.uci()
    analysis["best_san"] = board.san(best_move)
    return analysis


def _worker_main(task_queue, result_queue, engine_path, threads, hash_size):
    """Own one Stockfish process and analyze queued positions until sentinel."""
    engine = None
    try:
        engine = chess.engine.SimpleEngine.popen_uci(engine_path)
        configure_engine(engine, threads, hash_size)
        cache = {}
        while True:
            task = task_queue.get()
            if task is None:
                break
            try:
                analysis = _analyze_task_with_engine(engine, cache, task)
            except Exception as error:
                result_queue.put({
                    "task_id": task["task_id"],
                    "error": repr(error),
                })
                break
            result_queue.put({
                "task_id": task["task_id"],
                "analysis": analysis,
            })
    except Exception as error:
        result_queue.put({"worker_error": repr(error)})
    finally:
        if engine is not None:
            _shutdown_engine(engine)


def _materialize_result(task, analysis):
    result = {
        "game_id": task["game_id"],
        "url": task["url"],
        "time_class": task["time_class"],
        "time_control": task["time_control"],
        "user_rating": task["user_rating"],
        "opponent_rating": task["opponent_rating"],
        "color": task["color"],
        "move_number": task["move_number"],
        "ply": task["ply"],
        "fen": task["fen"],
        "played_move": task["played_move"],
        "played_uci": task["played_uci"],
        "best_move": analysis["best_san"],
        "best_uci": analysis["best_uci"],
        **{key: analysis[key] for key in EVALUATION_FIELDS},
        "best_line": analysis["best_line"],
        "played_line": analysis["played_line"],
    }
    return normalize_result(result)


def _write_checkpoint_line(file, result):
    if file is None:
        return
    file.write(json.dumps(result, ensure_ascii=False) + "\n")
    file.flush()


def _log_analysis_result(result):
    if result["loss_type"] == "cp":
        if result["classification"] != "good":
            logging.info(
                "  %s%d %s -> %s | loss: %d cp | %s",
                result["color"][0].upper(),
                result["move_number"],
                result["played_move"],
                result["best_move"],
                result["cp_loss"],
                result["classification"],
            )
    elif result["classification"] not in (
        "mate_maintained",
        "mate_improved",
    ):
        logging.info(
            "  %s%d %s -> %s | %s (best_mate=%s played_mate=%s)",
            result["color"][0].upper(),
            result["move_number"],
            result["played_move"],
            result["best_move"],
            result["classification"],
            result["best_mate"],
            result["played_mate"],
        )


def analyze_with_engine(tasks, args, completed=None, checkpoint_path=None):
    """Analyze pending tasks in parallel, resuming from completed results."""
    completed = dict(completed or {})
    pending = [task for task in tasks if task_key(task) not in completed]

    logging.info(
        "Moves: %s total | %s already complete | %s remaining",
        len(tasks),
        len(tasks) - len(pending),
        len(pending),
    )

    if not pending:
        return completed

    # Duplicate positions (same FEN and played move) only need one engine run.
    groups = {}
    id_to_analysis_key = {}
    unique_tasks = []
    for task in pending:
        analysis_key = (task["fen"], task["played_uci"])
        if analysis_key not in groups:
            groups[analysis_key] = []
            task_id = len(unique_tasks)
            id_to_analysis_key[task_id] = analysis_key
            unique_tasks.append({
                "task_id": task_id,
                "fen": task["fen"],
                "played_uci": task["played_uci"],
                "depth": args.depth,
            })
        groups[analysis_key].append(task)

    workers = max(1, int(args.workers))
    logging.info(
        "Analyzing %s unique positions across %s moves with %s worker(s) at depth %s",
        len(unique_tasks),
        len(pending),
        workers,
        args.depth,
    )

    checkpoint_file = None
    if checkpoint_path is not None:
        checkpoint_path = Path(checkpoint_path)
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        checkpoint_file = open(checkpoint_path, "a", encoding="utf-8")

    log_every = max(1, len(unique_tasks) // 20)
    finished_unique = 0

    def handle_result(task_id, analysis):
        nonlocal finished_unique
        analysis_key = id_to_analysis_key[task_id]
        for task in groups[analysis_key]:
            key = task_key(task)
            if key in completed:
                continue
            result = _materialize_result(task, analysis)
            completed[key] = result
            _write_checkpoint_line(checkpoint_file, result)

        finished_unique += 1
        if finished_unique % log_every == 0 or finished_unique == len(unique_tasks):
            logging.info(
                "Analyzed %s/%s unique positions (%s/%s moves)",
                finished_unique,
                len(unique_tasks),
                len(completed),
                len(tasks),
            )

    try:
        if workers == 1:
            with chess.engine.SimpleEngine.popen_uci(args.engine) as engine:
                configure_engine(engine, args.threads, args.hash)
                cache = {}
                for task in unique_tasks:
                    analysis = _analyze_task_with_engine(engine, cache, task)
                    handle_result(task["task_id"], analysis)
        else:
            context = multiprocessing.get_context("spawn")
            task_queue = context.Queue()
            result_queue = context.Queue()
            worker_count = min(workers, len(unique_tasks))
            processes = [
                context.Process(
                    target=_worker_main,
                    args=(
                        task_queue,
                        result_queue,
                        args.engine,
                        args.threads,
                        args.hash,
                    ),
                )
                for _ in range(worker_count)
            ]
            for process in processes:
                process.start()

            for task in unique_tasks:
                task_queue.put(task)
            for _ in processes:
                task_queue.put(None)

            remaining = {task["task_id"] for task in unique_tasks}
            errors = []
            try:
                while remaining:
                    try:
                        payload = result_queue.get(timeout=1.0)
                    except queue.Empty:
                        if not any(process.is_alive() for process in processes):
                            break
                        continue

                    if "worker_error" in payload:
                        errors.append(payload["worker_error"])
                        break
                    if "error" in payload:
                        errors.append(
                            f"Position {payload['task_id']}: {payload['error']}"
                        )
                        break

                    task_id = payload["task_id"]
                    if task_id in remaining:
                        remaining.remove(task_id)
                        handle_result(task_id, payload["analysis"])

                if not errors and remaining:
                    errors.append(
                        "Worker process(es) stopped before all positions were analyzed"
                    )
            finally:
                if errors or remaining:
                    for process in processes:
                        if process.is_alive():
                            process.terminate()
                for process in processes:
                    process.join(timeout=5)
                for process in processes:
                    if process.is_alive():
                        process.kill()
                        process.join(timeout=1)
                task_queue.cancel_join_thread()
                result_queue.cancel_join_thread()
                task_queue.close()
                result_queue.close()

            if errors:
                raise RuntimeError("; ".join(errors))
    finally:
        if checkpoint_file is not None:
            checkpoint_file.close()

    return completed


def build_statistics(results):
    ordinary = [
        result
        for result in results
        if result.get("loss_type") == "cp" and result.get("cp_loss") is not None
    ]
    mate_related = [
        result for result in results if result.get("loss_type") != "cp"
    ]

    classification_counts = dict(Counter(
        result.get("classification", "unknown") for result in results
    ))
    ordinary_counts = dict(Counter(
        result["classification"] for result in ordinary
    ))
    mate_counts = dict(Counter(
        result["classification"] for result in mate_related
    ))
    loss_type_counts = dict(Counter(
        result.get("loss_type", "unknown") for result in results
    ))

    average_cpl = (
        sum(result["cp_loss"] for result in ordinary) / len(ordinary)
        if ordinary
        else None
    )

    by_time_class = {}
    for result in ordinary:
        bucket = by_time_class.setdefault(
            result.get("time_class") or "unknown",
            {"moves": 0, "total_cp_loss": 0},
        )
        bucket["moves"] += 1
        bucket["total_cp_loss"] += result["cp_loss"]

    average_cpl_by_time_class = {
        time_class: {
            "moves": bucket["moves"],
            "average_cpl": round(bucket["total_cp_loss"] / bucket["moves"], 2),
        }
        for time_class, bucket in sorted(by_time_class.items())
    }

    return {
        "games_analyzed": len({result.get("game_id") for result in results}),
        "moves_analyzed": len(results),
        "ordinary_moves": len(ordinary),
        "mate_related_moves": len(mate_related),
        "average_cpl": round(average_cpl, 2) if average_cpl is not None else None,
        "average_cpl_by_time_class": average_cpl_by_time_class,
        "classification_counts": classification_counts,
        "ordinary_classification_counts": ordinary_counts,
        "mate_classification_counts": mate_counts,
        "loss_type_counts": loss_type_counts,
        "missed_forced_mates": loss_type_counts.get("missed_mate", 0),
        "moves_allowing_forced_mate": loss_type_counts.get("allows_mate", 0),
        "mate_comparison_moves": loss_type_counts.get("mate_comparison", 0),
        "other_mate_related_moves": (
            len(mate_related)
            - loss_type_counts.get("missed_mate", 0)
            - loss_type_counts.get("allows_mate", 0)
            - loss_type_counts.get("mate_comparison", 0)
        ),
    }


def validate_suffix(suffix):
    if not re.fullmatch(r"[A-Za-z0-9_]*", suffix):
        raise ValueError(
            "--output-suffix may only contain letters, digits, and underscores"
        )
    if suffix in PROTECTED_OUTPUT_SUFFIXES:
        raise ValueError(
            "Refusing to overwrite v1/v2 analysis files; "
            "choose a new suffix such as _v3 or _v4"
        )
    return suffix


def write_outputs(results, args):
    output_path = Path(args.output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    suffix = validate_suffix(args.output_suffix)
    json_path = output_path / f"analysis{suffix}.json"
    csv_path = output_path / f"mistakes{suffix}.csv"
    stats_path = output_path / f"analysis{suffix}_stats.json"
    db_path = Path(args.database)
    table_name = f"move_analysis{suffix}"

    results = [normalize_result(result) for result in results]

    with open(json_path, "w", encoding="utf-8") as file:
        json.dump(results, file, indent=2, ensure_ascii=False)

    if results:
        with open(csv_path, "w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=RESULT_FIELDS)
            writer.writeheader()
            writer.writerows(results)

    with sqlite3.connect(db_path) as connection:
        connection.execute(f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                game_id TEXT NOT NULL,
                ply INTEGER NOT NULL,
                data TEXT NOT NULL,
                PRIMARY KEY (game_id, ply)
            )
        """)

        connection.execute(f"DELETE FROM {table_name}")
        connection.executemany(
            f"""
            INSERT OR REPLACE INTO {table_name}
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

    stats = build_statistics(results)
    with open(stats_path, "w", encoding="utf-8") as file:
        json.dump(stats, file, indent=2, ensure_ascii=False)

    return json_path, csv_path, stats_path, db_path, table_name, stats


def analyze_games(args):
    if args.workers < 1:
        raise ValueError("--workers must be at least 1")
    if args.depth < 1:
        raise ValueError("--depth must be at least 1")

    suffix = validate_suffix(args.output_suffix)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_path = output_dir / f"analysis{suffix}.partial.jsonl"
    final_json_path = output_dir / f"analysis{suffix}.json"

    if args.from_legacy:
        logging.info("Rebuilding analysis from legacy file %s", args.from_legacy)
        results = rebuild_from_legacy(Path(args.from_legacy))
        games_count = len({result.get("game_id") for result in results})
    else:
        input_path = Path(args.input)
        games = load_games(input_path, args.username)

        if not games:
            raise RuntimeError(
                f"No games found for username: {args.username}"
            )

        tasks = build_move_tasks(games)
        logging.info(
            "Prepared %s moves to analyze across %s games",
            len(tasks),
            len(games),
        )

        if args.fresh and checkpoint_path.exists():
            checkpoint_path.unlink()

        completed = {}
        if not args.fresh:
            completed = load_existing_results(
                [final_json_path, checkpoint_path],
                valid_keys={task_key(task) for task in tasks},
            )
            if completed:
                logging.info(
                    "Resuming with %s already analyzed moves",
                    len(completed),
                )

        completed = analyze_with_engine(
            tasks,
            args,
            completed=completed,
            checkpoint_path=checkpoint_path,
        )

        missing = [
            task_key(task)
            for task in tasks
            if task_key(task) not in completed
        ]
        if missing:
            raise RuntimeError(
                f"Analysis incomplete: {len(missing)} moves are missing"
            )

        results = [completed[task_key(task)] for task in tasks]
        games_count = len(games)

    json_path, csv_path, stats_path, db_path, table_name, stats = write_outputs(
        results,
        args,
    )

    if checkpoint_path.exists():
        try:
            checkpoint_path.unlink()
        except OSError:
            pass

    logging.info("Analysis complete")
    logging.info("Games analyzed: %s", games_count)
    logging.info("Your moves analyzed: %s", len(results))
    logging.info("Ordinary moves: %s", stats["ordinary_moves"])
    logging.info("Mate-related moves: %s", stats["mate_related_moves"])
    logging.info("Classification summary: %s", stats["classification_counts"])
    logging.info("Average CPL (ordinary moves only): %s", stats["average_cpl"])
    logging.info("Missed forced mates: %s", stats["missed_forced_mates"])
    logging.info(
        "Moves allowing forced mate: %s",
        stats["moves_allowing_forced_mate"],
    )
    logging.info("JSON: %s", json_path)
    logging.info("CSV: %s", csv_path)
    logging.info("Stats: %s", stats_path)
    logging.info("SQLite: %s (%s)", db_path, table_name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()

    parser.add_argument("--username", default=DEFAULT_USERNAME)
    parser.add_argument("--engine", default=DEFAULT_ENGINE)
    parser.add_argument("--depth", type=int, default=16)
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=(
            "Number of parallel worker processes, each with its own "
            f"Stockfish instance (default: {DEFAULT_WORKERS})."
        ),
    )
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--hash", type=int, default=256)
    parser.add_argument("--input", default="data/games.json")
    parser.add_argument("--database", default="data/chess_mentor.db")
    parser.add_argument("--output-dir", default="data")
    parser.add_argument(
        "--output-suffix",
        default=DEFAULT_OUTPUT_SUFFIX,
        help=f"Suffix for versioned outputs (default: {DEFAULT_OUTPUT_SUFFIX}).",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Ignore existing results/checkpoints and analyze all moves again.",
    )
    parser.add_argument(
        "--from-legacy",
        default=None,
        help=(
            "Re-classify an existing analysis JSON (e.g. data/analysis.json) "
            "without running the engine."
        ),
    )

    analyze_games(parser.parse_args())
