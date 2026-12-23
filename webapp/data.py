"""Read-only data access for the Chess Mentor web interface.

The web app only reads existing SQLite tables and stored analysis rows. It never
runs Stockfish or re-implements move classification logic.
"""

import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

DEFAULT_ANALYSIS_SUFFIX = "_v2"
STANDARD_START_FEN = (
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
)

DRAW_RESULTS = {
    "agreed",
    "draw",
    "repetition",
    "stalemate",
    "insufficient",
    "50move",
    "timevsinsufficient",
}

RESULT_LABELS = {
    "win": "Win",
    "checkmated": "Checkmated",
    "timeout": "Timeout",
    "resigned": "Resigned",
    "abandoned": "Abandoned",
    "agreed": "Agreed draw",
    "repetition": "Repetition",
    "stalemate": "Stalemate",
    "insufficient": "Insufficient material",
    "50move": "50-move rule",
    "timevsinsufficient": "Time vs insufficient",
    "draw": "Draw",
}

TIME_CLASS_ORDER = ("bullet", "blitz", "rapid")
TIME_CLASS_LABELS = {
    "bullet": "Bullet",
    "blitz": "Blitz",
    "rapid": "Rapid",
}


class DataUnavailable(RuntimeError):
    """Raised when the configured database or analysis table is missing."""


def validate_suffix(suffix):
    if not isinstance(suffix, str) or not re.fullmatch(r"[A-Za-z0-9_]*", suffix):
        raise ValueError(
            "Analysis suffix may only contain letters, digits, and underscores"
        )
    return suffix


def analysis_table_name(suffix):
    return f"move_analysis{validate_suffix(suffix)}"


def parse_filters(args):
    """Normalize history filter query parameters from a mapping."""
    filters = {}

    time_class = (args.get("time_class") or "").strip().lower()
    if time_class and time_class != "all":
        filters["time_class"] = time_class

    color = (args.get("color") or "").strip().lower()
    if color in ("white", "black"):
        filters["color"] = color

    for key in ("date_from", "date_to"):
        value = (args.get(key) or "").strip()
        if not value:
            continue
        try:
            date.fromisoformat(value)
        except ValueError:
            continue
        filters[key] = value

    if (
        filters.get("date_from")
        and filters.get("date_to")
        and filters["date_from"] > filters["date_to"]
    ):
        filters["date_from"], filters["date_to"] = (
            filters["date_to"],
            filters["date_from"],
        )

    return filters


def outcome_from_result(result):
    normalized = (result or "").strip().lower()
    if normalized == "win":
        return "win"
    if normalized in DRAW_RESULTS:
        return "draw"
    return "loss"


def result_label(result):
    normalized = (result or "").strip().lower()
    label = RESULT_LABELS.get(normalized)
    if label:
        return label
    if not normalized:
        return "Unknown"
    return normalized.replace("_", " ").title()


def format_time_control(value):
    raw = str(value or "").strip()
    if not raw:
        return "—"

    main, separator, increment = raw.partition("+")

    def format_base(part):
        try:
            seconds = int(part)
        except ValueError:
            return part
        if seconds >= 60 and seconds % 60 == 0:
            return f"{seconds // 60} min"
        if seconds > 60:
            return f"{seconds // 60}:{seconds % 60:02d}"
        return f"{seconds} sec"

    text = format_base(main)
    if separator and increment:
        text = f"{text} + {increment}s"
    return text


def _format_datetime(value):
    if not value:
        return "", ""
    raw = str(value)
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc)
        return parsed.strftime("%b %d, %Y %H:%M UTC"), parsed.strftime("%Y-%m-%d")
    except ValueError:
        return raw, raw[:10]


def summarize_analysis(rows):
    """Aggregate stored analysis rows for one game or a collection."""
    ordinary = [
        row
        for row in rows
        if row.get("loss_type") == "cp" and row.get("cp_loss") is not None
    ]

    classification_counts = Counter(
        row.get("classification") or "unknown" for row in rows
    )
    ordinary_counts = Counter(
        row.get("classification") or "unknown" for row in ordinary
    )
    loss_type_counts = Counter(
        row.get("loss_type") or "unknown" for row in rows
    )

    cp_loss_total = sum(row["cp_loss"] for row in ordinary)
    average_cpl = (
        round(cp_loss_total / len(ordinary), 2) if ordinary else None
    )

    return {
        "moves_analyzed": len(rows),
        "ordinary_moves": len(ordinary),
        "mate_related_moves": len(rows) - len(ordinary),
        "cp_loss_total": cp_loss_total,
        "average_cpl": average_cpl,
        "classification_counts": dict(classification_counts),
        "ordinary_classification_counts": dict(ordinary_counts),
        "loss_type_counts": dict(loss_type_counts),
        "good": ordinary_counts.get("good", 0),
        "inaccuracies": ordinary_counts.get("inaccuracy", 0),
        "mistakes": ordinary_counts.get("mistake", 0),
        "blunders": ordinary_counts.get("blunder", 0),
        "missed_mates": loss_type_counts.get("missed_mate", 0),
        "allows_mates": loss_type_counts.get("allows_mate", 0),
        "mate_comparisons": loss_type_counts.get("mate_comparison", 0),
    }


def _width_pct(value, maximum):
    if not maximum or value is None:
        return 0.0
    return round(value / maximum * 100, 1)


class ChessMentorRepository:
    """Query games, moves, and stored analysis for the web interface."""

    def __init__(self, db_path, suffix=DEFAULT_ANALYSIS_SUFFIX):
        self.db_path = str(db_path)
        self.suffix = validate_suffix(suffix)
        self.table = analysis_table_name(suffix)

    def _connect(self):
        path = Path(self.db_path)
        if not path.is_file():
            raise DataUnavailable(
                f"SQLite database not found at {path}. Run collect_games.py first."
            )
        try:
            connection = sqlite3.connect(
                f"{path.resolve().as_uri()}?mode=ro",
                uri=True,
            )
        except sqlite3.Error:
            connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def _ensure_tables(self, connection, *required):
        for table in required:
            row = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                (table,),
            ).fetchone()
            if row is None:
                if table == self.table:
                    raise DataUnavailable(
                        f"Analysis table '{self.table}' was not found in the "
                        "database. Run analyze_games.py with a matching "
                        "--output-suffix (default web suffix: _v2)."
                    )
                raise DataUnavailable(
                    f"Required table '{table}' was not found in the database."
                )

    def _fetch_analysis_map(self, connection, game_id=None):
        query = f"SELECT game_id, ply, data FROM {self.table}"
        params = ()
        if game_id is not None:
            query += " WHERE game_id = ?"
            params = (game_id,)
        query += " ORDER BY game_id, ply"

        collected = defaultdict(dict)
        for row in connection.execute(query, params):
            try:
                data = json.loads(row["data"])
            except (TypeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            data.setdefault("game_id", row["game_id"])
            data.setdefault("ply", row["ply"])
            collected[row["game_id"]][row["ply"]] = data
        return collected

    def _fetch_analyzed_games(self, connection, filters=None):
        filters = filters or {}
        query = f"""
            SELECT g.*
            FROM games AS g
            WHERE EXISTS (
                SELECT 1 FROM {self.table} AS a WHERE a.game_id = g.id
            )
        """
        params = []

        if filters.get("time_class"):
            query += " AND lower(g.time_class) = ?"
            params.append(filters["time_class"].lower())
        if filters.get("color"):
            query += " AND lower(g.user_color) = ?"
            params.append(filters["color"].lower())
        if filters.get("date_from"):
            query += " AND substr(g.played_at, 1, 10) >= ?"
            params.append(filters["date_from"])
        if filters.get("date_to"):
            query += " AND substr(g.played_at, 1, 10) <= ?"
            params.append(filters["date_to"])

        query += " ORDER BY g.played_at DESC, g.end_time DESC, g.id"
        return connection.execute(query, params).fetchall()

    def _base_game_dict(self, game_row):
        game = dict(game_row)
        display, date_iso = _format_datetime(game.get("played_at"))
        user_color = (game.get("user_color") or "").lower()
        is_white = user_color == "white"

        opponent = (
            game.get("black_username") if is_white else game.get("white_username")
        )
        opponent_rating = (
            game.get("black_rating") if is_white else game.get("white_rating")
        )
        user_rating = (
            game.get("white_rating") if is_white else game.get("black_rating")
        )

        outcome = outcome_from_result(game.get("user_result"))
        raw_result = game.get("user_result")

        game.update({
            "date": date_iso,
            "date_display": display,
            "user_color": user_color,
            "color_label": user_color.title() if user_color else "Unknown",
            "opponent": opponent or "Unknown",
            "opponent_rating": opponent_rating,
            "user_rating": user_rating,
            "outcome": outcome,
            "outcome_label": outcome.title(),
            "result_label": result_label(raw_result),
            "time_class_key": (game.get("time_class") or "unknown").lower(),
            "time_class_label": TIME_CLASS_LABELS.get(
                (game.get("time_class") or "").lower(),
                (game.get("time_class") or "Unknown").title(),
            ),
            "time_control_label": format_time_control(game.get("time_control")),
        })
        return game

    def _game_metadata(self, game_row, summary):
        game = self._base_game_dict(game_row)
        game.update({
            "summary": summary,
            "moves_analyzed": summary["moves_analyzed"],
            "ordinary_moves": summary["ordinary_moves"],
            "mate_related_moves": summary["mate_related_moves"],
            "average_cpl": summary["average_cpl"],
            "good": summary["good"],
            "inaccuracies": summary["inaccuracies"],
            "mistakes": summary["mistakes"],
            "blunders": summary["blunders"],
            "missed_mates": summary["missed_mates"],
            "allows_mates": summary["allows_mates"],
            "mate_comparisons": summary["mate_comparisons"],
        })
        return game

    def get_filter_options(self):
        with self._connection() as connection:
            self._ensure_tables(connection, "games", self.table)
            rows = connection.execute(f"""
                SELECT DISTINCT g.time_class
                FROM games AS g
                WHERE EXISTS (
                    SELECT 1 FROM {self.table} AS a WHERE a.game_id = g.id
                )
            """).fetchall()
            present = {
                (row["time_class"] or "").lower()
                for row in rows
                if row["time_class"]
            }
            time_classes = [
                key for key in TIME_CLASS_ORDER if key in present
            ] + sorted(present - set(TIME_CLASS_ORDER))

            bounds = connection.execute(f"""
                SELECT min(substr(g.played_at, 1, 10)),
                       max(substr(g.played_at, 1, 10))
                FROM games AS g
                WHERE EXISTS (
                    SELECT 1 FROM {self.table} AS a WHERE a.game_id = g.id
                )
            """).fetchone()

            return {
                "time_classes": time_classes,
                "date_min": bounds[0] if bounds else None,
                "date_max": bounds[1] if bounds else None,
            }

    def get_dashboard_stats(self):
        with self._connection() as connection:
            self._ensure_tables(connection, "games", self.table)
            games = self._fetch_analyzed_games(connection)
            analysis_by_game = self._fetch_analysis_map(connection)

        by_color = {
            "white": self._empty_bucket(),
            "black": self._empty_bucket(),
        }
        by_time_class = {}
        outcomes = Counter()
        classification_counts = Counter()
        ordinary_counts = Counter()
        loss_type_counts = Counter()
        total_moves = 0
        ordinary_moves = 0
        cp_loss_total = 0

        for game_row in games:
            game = self._base_game_dict(game_row)
            rows = list(analysis_by_game.get(game["id"], {}).values())
            summary = summarize_analysis(rows)

            total_moves += summary["moves_analyzed"]
            ordinary_moves += summary["ordinary_moves"]
            cp_loss_total += summary["cp_loss_total"]
            classification_counts.update(summary["classification_counts"])
            ordinary_counts.update(summary["ordinary_classification_counts"])
            loss_type_counts.update(summary["loss_type_counts"])

            outcome = game["outcome"]
            outcomes[outcome] += 1

            color_key = game["user_color"]
            if color_key not in by_color:
                color_key = "white" if color_key == "white" else "black"
            time_key = game["time_class_key"]
            time_bucket = by_time_class.setdefault(
                time_key, self._empty_bucket()
            )

            outcome_bucket = {
                "win": "wins",
                "draw": "draws",
                "loss": "losses",
            }[outcome]

            for bucket in (by_color[color_key], time_bucket):
                bucket["games"] += 1
                bucket[outcome_bucket] += 1
                bucket["moves"] += summary["moves_analyzed"]
                bucket["ordinary_moves"] += summary["ordinary_moves"]
                bucket["cp_loss_total"] += summary["cp_loss_total"]
                bucket["good"] += summary["good"]
                bucket["inaccuracies"] += summary["inaccuracies"]
                bucket["mistakes"] += summary["mistakes"]
                bucket["blunders"] += summary["blunders"]
                bucket["missed_mates"] += summary["missed_mates"]
                bucket["allows_mates"] += summary["allows_mates"]

        for mapping in (by_color, by_time_class):
            for bucket in mapping.values():
                self._finalize_bucket(bucket)

        ordered_time_classes = {}
        for key in TIME_CLASS_ORDER:
            if key in by_time_class:
                ordered_time_classes[key] = self._label_bucket(
                    key, by_time_class[key]
                )
        for key in sorted(by_time_class):
            if key not in ordered_time_classes:
                ordered_time_classes[key] = self._label_bucket(
                    key, by_time_class[key]
                )

        ordered_colors = {
            "white": self._label_bucket("white", by_color["white"]),
            "black": self._label_bucket("black", by_color["black"]),
        }

        max_color_cpl = max(
            (
                bucket["average_cpl"] or 0
                for bucket in ordered_colors.values()
            ),
            default=0,
        )
        for bucket in ordered_colors.values():
            bucket["cpl_width"] = _width_pct(
                bucket["average_cpl"], max_color_cpl
            )

        max_time_cpl = max(
            (
                bucket["average_cpl"] or 0
                for bucket in ordered_time_classes.values()
            ),
            default=0,
        )
        for bucket in ordered_time_classes.values():
            bucket["cpl_width"] = _width_pct(
                bucket["average_cpl"], max_time_cpl
            )

        classification_specs = (
            ("good", "Good", "good"),
            ("inaccuracy", "Inaccuracies", "inaccuracy"),
            ("mistake", "Mistakes", "mistake"),
            ("blunder", "Blunders", "blunder"),
        )
        max_class_count = max(
            (ordinary_counts.get(key, 0) for key, _, _ in classification_specs),
            default=0,
        )
        classification_bars = []
        for key, label, tone in classification_specs:
            count = ordinary_counts.get(key, 0)
            classification_bars.append({
                "key": key,
                "label": label,
                "tone": tone,
                "count": count,
                "pct": round(count / ordinary_moves * 100, 1)
                if ordinary_moves
                else 0.0,
                "width": _width_pct(count, max_class_count),
            })

        total_games = len(games)
        wins = outcomes.get("win", 0)
        draws = outcomes.get("draw", 0)
        losses = outcomes.get("loss", 0)
        average_cpl = (
            round(cp_loss_total / ordinary_moves, 2)
            if ordinary_moves
            else None
        )

        return {
            "total_games": total_games,
            "total_moves": total_moves,
            "ordinary_moves": ordinary_moves,
            "mate_related_moves": total_moves - ordinary_moves,
            "average_cpl": average_cpl,
            "classification_counts": dict(classification_counts),
            "ordinary_classification_counts": dict(ordinary_counts),
            "loss_type_counts": dict(loss_type_counts),
            "classification_bars": classification_bars,
            "good": ordinary_counts.get("good", 0),
            "inaccuracies": ordinary_counts.get("inaccuracy", 0),
            "mistakes": ordinary_counts.get("mistake", 0),
            "blunders": ordinary_counts.get("blunder", 0),
            "missed_mates": loss_type_counts.get("missed_mate", 0),
            "allows_mates": loss_type_counts.get("allows_mate", 0),
            "mate_comparisons": loss_type_counts.get("mate_comparison", 0),
            "outcomes": {
                "win": wins,
                "draw": draws,
                "loss": losses,
                "win_rate": round(wins / total_games * 100, 1)
                if total_games
                else 0.0,
                "draw_rate": round(draws / total_games * 100, 1)
                if total_games
                else 0.0,
                "loss_rate": round(losses / total_games * 100, 1)
                if total_games
                else 0.0,
            },
            "by_color": ordered_colors,
            "by_time_class": ordered_time_classes,
        }

    def list_games(self, filters=None):
        with self._connection() as connection:
            self._ensure_tables(connection, "games", self.table)
            game_rows = self._fetch_analyzed_games(connection, filters)
            analysis_by_game = self._fetch_analysis_map(connection)

        games = []
        for game_row in game_rows:
            game_id = game_row["id"]
            rows = list(analysis_by_game.get(game_id, {}).values())
            summary = summarize_analysis(rows)
            games.append(self._game_metadata(game_row, summary))
        return games

    def get_game(self, game_id):
        with self._connection() as connection:
            self._ensure_tables(connection, "games", "moves", self.table)
            game_row = connection.execute(
                "SELECT * FROM games WHERE id = ?", (game_id,)
            ).fetchone()
            if game_row is None:
                return None

            move_rows = connection.execute(
                """
                SELECT ply, move_number, side, san, uci,
                       fen_before, fen_after, comment
                FROM moves
                WHERE game_id = ?
                ORDER BY ply
                """,
                (game_id,),
            ).fetchall()
            analysis_by_game = self._fetch_analysis_map(
                connection, game_id=game_id
            )

        analysis_map = analysis_by_game.get(game_id, {})
        moves = []
        for move_row in move_rows:
            move = dict(move_row)
            move["analysis"] = analysis_map.get(move["ply"])
            moves.append(move)

        summary = summarize_analysis(list(analysis_map.values()))
        game = self._game_metadata(game_row, summary)
        initial_fen = moves[0]["fen_before"] if moves else STANDARD_START_FEN

        return {
            "game": game,
            "initial_fen": initial_fen,
            "moves": moves,
            "summary": summary,
        }

    @staticmethod
    def _empty_bucket():
        return {
            "games": 0,
            "wins": 0,
            "draws": 0,
            "losses": 0,
            "moves": 0,
            "ordinary_moves": 0,
            "cp_loss_total": 0,
            "good": 0,
            "inaccuracies": 0,
            "mistakes": 0,
            "blunders": 0,
            "missed_mates": 0,
            "allows_mates": 0,
        }

    @staticmethod
    def _finalize_bucket(bucket):
        games = bucket["games"]
        ordinary = bucket["ordinary_moves"]
        bucket["average_cpl"] = (
            round(bucket["cp_loss_total"] / ordinary, 2)
            if ordinary
            else None
        )
        bucket["win_rate"] = (
            round(bucket["wins"] / games * 100, 1) if games else 0.0
        )
        bucket["draw_rate"] = (
            round(bucket["draws"] / games * 100, 1) if games else 0.0
        )
        bucket["loss_rate"] = (
            round(bucket["losses"] / games * 100, 1) if games else 0.0
        )
        return bucket

    @staticmethod
    def _label_bucket(key, bucket):
        bucket = dict(bucket)
        bucket["key"] = key
        bucket["label"] = TIME_CLASS_LABELS.get(
            key, key.title() if key else "Unknown"
        )
        return bucket
