import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from webapp import create_app
from webapp.data import (
    ChessMentorRepository,
    DataUnavailable,
    format_time_control,
    outcome_from_result,
    parse_filters,
    summarize_analysis,
    validate_suffix,
)


START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
FEN_AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
FEN_AFTER_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 1 2"
FEN_AFTER_D4 = "rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq - 0 1"
FEN_AFTER_D5 = "rnbqkbnr/ppp1pppp/8/3p4/3P4/8/PPP1PPPP/RNBQKBNR w KQkq - 1 2"
FEN_AFTER_NF3 = "rnbqkbnr/pppppppp/8/8/8/5N2/PPPPPPPP/RNBQKB1R b KQkq - 1 1"


def analysis_record(**overrides):
    record = {
        "game_id": "g1",
        "url": "https://example.test/g1",
        "time_class": "blitz",
        "time_control": "180",
        "user_rating": 1500,
        "opponent_rating": 1520,
        "color": "white",
        "move_number": 1,
        "ply": 1,
        "fen": START_FEN,
        "played_move": "e4",
        "played_uci": "e2e4",
        "best_move": "e4",
        "best_uci": "e2e4",
        "best_eval_cp": 30,
        "played_eval_cp": 30,
        "best_mate": None,
        "played_mate": None,
        "cp_loss": 0,
        "classification": "good",
        "evaluation_type": "cp",
        "loss_type": "cp",
        "mate_change": None,
        "best_line": ["e4", "e5"],
        "played_line": ["e4", "e5"],
    }
    record.update(overrides)
    return record


class WebappDataTests(unittest.TestCase):
    def test_format_time_control(self):
        self.assertEqual(format_time_control("60"), "1 min")
        self.assertEqual(format_time_control("180"), "3 min")
        self.assertEqual(format_time_control("90"), "1:30")
        self.assertEqual(format_time_control("180+2"), "3 min + 2s")
        self.assertEqual(format_time_control(""), "—")
        self.assertEqual(format_time_control("custom"), "custom")

    def test_outcome_mapping(self):
        self.assertEqual(outcome_from_result("win"), "win")
        for result in ("agreed", "repetition", "stalemate", "insufficient"):
            self.assertEqual(outcome_from_result(result), "draw")
        for result in ("timeout", "checkmated", "resigned", None):
            self.assertEqual(outcome_from_result(result), "loss")

    def test_parse_filters_normalizes_and_swaps_dates(self):
        filters = parse_filters({
            "time_class": " Blitz ",
            "color": "BLACK",
            "date_from": "2026-03-10",
            "date_to": "2026-01-01",
        })
        self.assertEqual(filters["time_class"], "blitz")
        self.assertEqual(filters["color"], "black")
        self.assertEqual(filters["date_from"], "2026-01-01")
        self.assertEqual(filters["date_to"], "2026-03-10")

        ignored = parse_filters({
            "time_class": "all",
            "color": "green",
            "date_from": "not-a-date",
        })
        self.assertEqual(ignored, {})

    def test_validate_suffix_rejects_injection(self):
        self.assertEqual(validate_suffix("_v2"), "_v2")
        with self.assertRaises(ValueError):
            validate_suffix("_v2; DROP TABLE games")

    def test_summarize_analysis_excludes_mate_from_cpl(self):
        rows = [
            analysis_record(cp_loss=100, classification="mistake"),
            analysis_record(
                cp_loss=None,
                classification="allows_mate",
                loss_type="allows_mate",
                evaluation_type="mixed",
                played_mate=-2,
            ),
        ]
        summary = summarize_analysis(rows)
        self.assertEqual(summary["moves_analyzed"], 2)
        self.assertEqual(summary["ordinary_moves"], 1)
        self.assertEqual(summary["mate_related_moves"], 1)
        self.assertEqual(summary["average_cpl"], 100)
        self.assertEqual(summary["allows_mates"], 1)
        self.assertEqual(summary["mistakes"], 1)


class WebappFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.temp_dir.name) / "test.db"
        cls._build_database(cls.db_path)
        cls.app = create_app({
            "DATABASE": str(cls.db_path),
            "ANALYSIS_SUFFIX": "_v2",
        })
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    @staticmethod
    def _build_database(db_path):
        import sqlite3

        connection = sqlite3.connect(db_path)
        connection.executescript(
            """
            CREATE TABLE games (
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
            CREATE TABLE moves (
                game_id TEXT NOT NULL,
                ply INTEGER NOT NULL,
                move_number INTEGER NOT NULL,
                side TEXT NOT NULL,
                san TEXT NOT NULL,
                uci TEXT NOT NULL,
                fen_before TEXT NOT NULL,
                fen_after TEXT NOT NULL,
                comment TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (game_id, ply)
            );
            CREATE TABLE move_analysis_v2 (
                game_id TEXT NOT NULL,
                ply INTEGER NOT NULL,
                data TEXT NOT NULL,
                PRIMARY KEY (game_id, ply)
            );
            CREATE TABLE move_analysis_v3 (
                game_id TEXT NOT NULL,
                ply INTEGER NOT NULL,
                data TEXT NOT NULL,
                PRIMARY KEY (game_id, ply)
            );
            """
        )

        games = [
            (
                "g1", "me", "2026-01-10T12:00:00+00:00", 1768046400,
                "me", "opp1", 1500, 1520, "win", "checkmated",
                "white", "win", "180", "blitz", 1, "chess",
                "", "https://example.test/game/g1", "1. e4 e5", "{}",
            ),
            (
                "g2", "me", "2026-02-15T12:00:00+00:00", 1771156800,
                "opp2", "me", 1510, 1500, "win", "timeout",
                "black", "timeout", "60", "bullet", 1, "chess",
                "", "https://example.test/game/g2", "1. d4 d5", "{}",
            ),
            (
                "g3", "me", "2026-03-05T12:00:00+00:00", 1772712000,
                "me", "opp3", 1500, 1500, "agreed", "agreed",
                "white", "agreed", "600", "rapid", 0, "chess",
                "", "https://example.test/game/g3", "1. Nf3 Nf6", "{}",
            ),
            (
                "g4", "me", "2026-04-01T12:00:00+00:00", 1775044800,
                "me", "unanalyzed", 1500, 1500, "win", "resigned",
                "white", "win", "600", "rapid", 0, "chess",
                "", "https://example.test/game/g4", "1. e4", "{}",
            ),
        ]
        connection.executemany(
            "INSERT INTO games VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            games,
        )

        moves = [
            ("g1", 1, 1, "white", "e4", "e2e4", START_FEN, FEN_AFTER_E4, ""),
            ("g1", 2, 1, "black", "e5", "e7e5", FEN_AFTER_E4, FEN_AFTER_E5, ""),
            ("g2", 1, 1, "white", "d4", "d2d4", START_FEN, FEN_AFTER_D4, ""),
            ("g2", 2, 1, "black", "d5", "d7d5", FEN_AFTER_D4, FEN_AFTER_D5, ""),
            ("g3", 1, 1, "white", "Nf3", "g1f3", START_FEN, FEN_AFTER_NF3, ""),
            ("g4", 1, 1, "white", "e4", "e2e4", START_FEN, FEN_AFTER_E4, ""),
        ]
        connection.executemany(
            "INSERT INTO moves VALUES (?,?,?,?,?,?,?,?,?)",
            moves,
        )

        v2_rows = [
            analysis_record(
                game_id="g1", ply=1, move_number=1, played_move="e4",
                played_uci="e2e4", best_move="e4", best_uci="e2e4",
                cp_loss=0, classification="good",
            ),
            analysis_record(
                game_id="g1", ply=3, move_number=2, side="white",
                played_move="Qh5", played_uci="d1h5",
                best_move="Nf3", best_uci="g1f3",
                best_eval_cp=25, played_eval_cp=-275,
                cp_loss=300, classification="blunder",
                best_line=["Nf3", "d5"], played_line=["Qh5", "Nc6"],
            ),
            analysis_record(
                game_id="g2", ply=2, move_number=1, color="black",
                time_class="bullet", time_control="60",
                played_move="d5", played_uci="d7d5",
                best_move="Nf6", best_uci="g8f6",
                best_eval_cp=100, played_eval_cp=None,
                best_mate=None, played_mate=-2, cp_loss=None,
                classification="allows_mate", evaluation_type="mixed",
                loss_type="allows_mate", best_line=["Nf6"],
                played_line=["d5", "c4"],
            ),
            analysis_record(
                game_id="g3", ply=1, move_number=1, color="white",
                time_class="rapid", time_control="600",
                played_move="Nf3", played_uci="g1f3",
                best_move="e4", best_uci="e2e4",
                best_eval_cp=40, played_eval_cp=-35,
                cp_loss=75, classification="inaccuracy",
                best_line=["e4", "e5"], played_line=["Nf3", "d5"],
            ),
        ]
        connection.executemany(
            "INSERT INTO move_analysis_v2 VALUES (?,?,?)",
            [
                (row["game_id"], row["ply"], json.dumps(row))
                for row in v2_rows
            ],
        )

        v3_record = analysis_record(
            game_id="g1", ply=1, cp_loss=10, classification="good",
        )
        connection.execute(
            "INSERT INTO move_analysis_v3 VALUES (?,?,?)",
            ("g1", 1, json.dumps(v3_record)),
        )

        connection.commit()
        connection.close()

    def test_dashboard_aggregates_saved_analysis(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Performance dashboard", html)

        stats = self.app.extensions["chess_mentor_repo"].get_dashboard_stats()
        self.assertEqual(stats["total_games"], 3)
        self.assertEqual(stats["total_moves"], 4)
        self.assertEqual(stats["ordinary_moves"], 3)
        self.assertEqual(stats["mate_related_moves"], 1)
        self.assertEqual(stats["average_cpl"], 125)
        self.assertEqual(stats["good"], 1)
        self.assertEqual(stats["inaccuracies"], 1)
        self.assertEqual(stats["mistakes"], 0)
        self.assertEqual(stats["blunders"], 1)
        self.assertEqual(stats["allows_mates"], 1)
        self.assertEqual(stats["missed_mates"], 0)
        self.assertEqual(stats["outcomes"]["win"], 1)
        self.assertEqual(stats["outcomes"]["draw"], 1)
        self.assertEqual(stats["outcomes"]["loss"], 1)

        white = stats["by_color"]["white"]
        black = stats["by_color"]["black"]
        self.assertEqual(white["games"], 2)
        self.assertEqual(white["average_cpl"], 125)
        self.assertEqual(black["games"], 1)
        self.assertIsNone(black["average_cpl"])

        blitz = stats["by_time_class"]["blitz"]
        bullet = stats["by_time_class"]["bullet"]
        rapid = stats["by_time_class"]["rapid"]
        self.assertEqual(blitz["average_cpl"], 150)
        self.assertIsNone(bullet["average_cpl"])
        self.assertEqual(rapid["average_cpl"], 75)

    def test_games_history_lists_only_analyzed_games_and_filters(self):
        response = self.client.get("/games")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("opp1", html)
        self.assertIn("opp2", html)
        self.assertIn("opp3", html)
        self.assertNotIn("unanalyzed", html)
        self.assertIn("Showing <strong>3</strong>", html)

        response = self.client.get("/games?time_class=blitz")
        html = response.get_data(as_text=True)
        self.assertIn("Showing <strong>1</strong>", html)
        self.assertIn("opp1", html)
        self.assertNotIn("opp2", html)

        response = self.client.get("/games?color=black")
        html = response.get_data(as_text=True)
        self.assertIn("opp2", html)
        self.assertNotIn("opp1", html)

        response = self.client.get(
            "/games?date_from=2026-02-01&date_to=2026-03-31"
        )
        html = response.get_data(as_text=True)
        self.assertIn("Showing <strong>2</strong>", html)
        self.assertIn("opp2", html)
        self.assertIn("opp3", html)
        self.assertNotIn("opp1", html)

        response = self.client.get(
            "/games?time_class=rapid&color=white"
        )
        html = response.get_data(as_text=True)
        self.assertIn("Showing <strong>1</strong>", html)
        self.assertIn("opp3", html)

        response = self.client.get(
            "/games?time_class=bullet&color=white&date_from=2026-03-01"
        )
        html = response.get_data(as_text=True)
        self.assertIn("Showing <strong>0</strong>", html)

    def test_game_review_page_and_api(self):
        response = self.client.get("/games/g1")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("vs opp1", html)
        self.assertIn('id="review-data"', html)
        self.assertIn('src="/static/js/review.js"', html)
        self.assertIn("review.js", html)

        api = self.client.get("/api/games/g1")
        self.assertEqual(api.status_code, 200)
        payload = api.get_json()
        self.assertEqual(payload["game"]["id"], "g1")
        self.assertEqual(payload["initial_fen"], START_FEN)
        self.assertEqual(len(payload["moves"]), 2)
        self.assertEqual(payload["moves"][0]["analysis"]["classification"], "good")
        self.assertIsNone(payload["moves"][1]["analysis"])
        self.assertEqual(payload["summary"]["average_cpl"], 150)

        mate_api = self.client.get("/api/games/g2")
        payload = mate_api.get_json()
        mate_move = next(
            move for move in payload["moves"] if move["ply"] == 2
        )
        self.assertIsNone(mate_move["analysis"]["cp_loss"])
        self.assertEqual(mate_move["analysis"]["played_mate"], -2)
        self.assertEqual(mate_move["analysis"]["classification"], "allows_mate")
        self.assertIsNone(payload["summary"]["average_cpl"])
        self.assertEqual(payload["summary"]["allows_mates"], 1)

    def test_not_found_and_missing_data_responses(self):
        self.assertEqual(self.client.get("/games/missing").status_code, 404)
        self.assertEqual(self.client.get("/api/games/missing").status_code, 404)
        self.assertEqual(self.client.get("/nonexistent").status_code, 404)

        missing_app = create_app({
            "DATABASE": str(Path(self.temp_dir.name) / "missing.db"),
            "ANALYSIS_SUFFIX": "_v2",
        })
        missing_client = missing_app.test_client()
        response = missing_client.get("/")
        self.assertEqual(response.status_code, 500)
        self.assertIn("Data unavailable", response.get_data(as_text=True))

        missing_table_app = create_app({
            "DATABASE": str(self.db_path),
            "ANALYSIS_SUFFIX": "_missing",
        })
        missing_table_client = missing_table_app.test_client()
        response = missing_table_client.get("/games")
        self.assertEqual(response.status_code, 500)
        self.assertIn(
            "move_analysis_missing", response.get_data(as_text=True)
        )

        with self.assertRaises(DataUnavailable):
            ChessMentorRepository(
                str(Path(self.temp_dir.name) / "missing.db")
            ).get_dashboard_stats()

    def test_analysis_suffix_and_static_assets(self):
        v3_app = create_app({
            "DATABASE": str(self.db_path),
            "ANALYSIS_SUFFIX": "_v3",
        })
        v3_client = v3_app.test_client()
        stats = v3_app.extensions["chess_mentor_repo"].get_dashboard_stats()
        self.assertEqual(stats["total_games"], 1)
        self.assertEqual(stats["total_moves"], 1)
        response = v3_client.get("/games/g1")
        self.assertEqual(response.status_code, 200)

        with self.client.get("/static/css/style.css") as response:
            self.assertEqual(response.status_code, 200)
        with self.client.get("/static/js/review.js") as response:
            self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
