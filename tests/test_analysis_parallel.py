import argparse
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import analyze_games as ag


FAKE_ENGINE = """#!/usr/bin/env python3
import os
import sys

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calls.log")
state = {"side": "w"}


def log(message):
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(message + "\\n")


for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    if line == "uci":
        print("id name FakeStockfish", flush=True)
        print("option name Threads type spin default 1 min 1 max 512", flush=True)
        print("option name Hash type spin default 16 min 1 max 33554432", flush=True)
        print("uciok", flush=True)
    elif line == "isready":
        print("readyok", flush=True)
    elif line == "quit":
        break
    elif line == "ucinewgame" or line.startswith("setoption"):
        pass
    elif line.startswith("position"):
        parts = line.split()
        fen = "startpos"
        moves = []
        if "fen" in parts:
            start = parts.index("fen") + 1
            fen = " ".join(parts[start:start + 6])
        if "moves" in parts:
            start = parts.index("moves") + 1
            moves = parts[start:]
        if fen == "startpos":
            state["side"] = "w" if len(moves) % 2 == 0 else "b"
        else:
            fields = fen.split()
            state["side"] = fields[1] if len(fields) > 1 else "w"
    elif line.startswith("go"):
        parts = line.split()
        searchmoves = []
        if "searchmoves" in parts:
            start = parts.index("searchmoves") + 1
            searchmoves = parts[start:]
        if searchmoves:
            move = searchmoves[0]
            score = -25
        else:
            move = "e2e4" if state["side"] == "w" else "e7e5"
            score = 25
        log(state["side"] + " " + move)
        print("info depth 1 score cp %d pv %s" % (score, move), flush=True)
        print("bestmove " + move, flush=True)
"""


def make_task(game_id, ply, fen, played_uci, played_san="e4"):
    return {
        "order": 0,
        "game_id": game_id,
        "url": "https://example.test/game",
        "time_class": "blitz",
        "time_control": "180",
        "user_rating": 1000,
        "opponent_rating": 1000,
        "color": "white",
        "move_number": 1,
        "ply": ply,
        "fen": fen,
        "played_move": played_san,
        "played_uci": played_uci,
    }


def make_args(engine, output_dir, database, workers=2, suffix="_v3"):
    return argparse.Namespace(
        username="notbraveenough",
        engine=str(engine),
        depth=4,
        workers=workers,
        threads=1,
        hash=16,
        input=str(ROOT / "data" / "games.json"),
        database=str(database),
        output_dir=str(output_dir),
        output_suffix=suffix,
        fresh=False,
        from_legacy=None,
    )


class TaskConstructionTests(unittest.TestCase):
    def test_builds_one_task_per_user_move(self):
        games = ag.load_games(ROOT / "data" / "games.json", "notbraveenough")
        tasks = ag.build_move_tasks(games)

        self.assertEqual(len(games), 100)
        self.assertEqual(len(tasks), 2997)
        self.assertEqual(len({ag.task_key(task) for task in tasks}), 2997)
        self.assertEqual(
            tasks[0]["game_id"],
            "09bc0f75-fd95-11f1-85d9-c8405601000f",
        )
        self.assertEqual(tasks[0]["color"], "black")
        self.assertEqual(tasks[0]["played_uci"], "g7g6")

    def test_task_keys_are_unique_per_game_and_ply(self):
        games = ag.load_games(ROOT / "data" / "games.json", "notbraveenough")
        tasks = ag.build_move_tasks(games)
        keys = [ag.task_key(task) for task in tasks]

        self.assertEqual(len(keys), len(set(keys)))


class ParallelAnalysisTests(unittest.TestCase):
    START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
    AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp.name)
        self.engine = self.temp_path / "fake_engine.py"
        self.engine.write_text(FAKE_ENGINE, encoding="utf-8")
        self.engine.chmod(self.engine.stat().st_mode | stat.S_IEXEC)
        self.database = self.temp_path / "test.db"

    def tearDown(self):
        self.temp.cleanup()

    def test_parallel_workers_analyze_and_deduplicate_positions(self):
        tasks = [
            make_task("game-a", 1, self.START_FEN, "e2e4"),
            # Same FEN and move in another game: should reuse one engine run.
            make_task("game-b", 1, self.START_FEN, "e2e4"),
            make_task("game-a", 3, self.AFTER_E4_FEN, "e7e5"),
            # Played move differs from engine best: CPL is computed normally.
            make_task("game-c", 1, self.START_FEN, "d2d4", "d4"),
        ]
        checkpoint = self.temp_path / "analysis_v3.partial.jsonl"
        args = make_args(self.engine, self.temp_path, self.database, workers=2)

        completed = ag.analyze_with_engine(
            tasks,
            args,
            completed={},
            checkpoint_path=checkpoint,
        )

        self.assertEqual(len(completed), 4)
        self.assertEqual(
            set(completed),
            {ag.task_key(task) for task in tasks},
        )
        duplicate_a = completed[("game-a", 1)]
        duplicate_b = completed[("game-b", 1)]
        self.assertEqual(duplicate_a["best_move"], "e4")
        self.assertEqual(duplicate_a["played_eval_cp"], 25)
        self.assertEqual(duplicate_a["loss_type"], "cp")
        self.assertEqual(duplicate_a["cp_loss"], 0)
        self.assertEqual(duplicate_b["best_uci"], "e2e4")
        self.assertEqual(duplicate_a["best_eval_cp"], 25)

        # Played d4 (not best): fake engine returns -25 with searchmoves.
        played = completed[("game-c", 1)]
        self.assertEqual(played["best_uci"], "e2e4")
        self.assertEqual(played["best_eval_cp"], 25)
        self.assertEqual(played["played_eval_cp"], -25)
        self.assertEqual(played["cp_loss"], 50)
        self.assertEqual(played["classification"], "inaccuracy")
        self.assertIsNone(played["best_mate"])
        self.assertIsNone(played["played_mate"])

        lines = [
            json.loads(line)
            for line in checkpoint.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(lines), 4)
        self.assertEqual(
            len({(row["game_id"], row["ply"]) for row in lines}),
            4,
        )

        # Checkpoint results survive a reload without duplicates.
        loaded = ag.load_existing_results(
            [checkpoint],
            valid_keys={ag.task_key(task) for task in tasks},
        )
        self.assertEqual(len(loaded), 4)

    def test_resume_skips_completed_moves_without_duplicating(self):
        tasks = [
            make_task("game-a", 1, self.START_FEN, "e2e4"),
            make_task("game-b", 1, self.START_FEN, "e2e4"),
            make_task("game-a", 3, self.AFTER_E4_FEN, "e7e5"),
        ]
        existing_result = {
            **ag.normalize_result({}),
            "game_id": "game-a",
            "ply": 1,
            "fen": self.START_FEN,
            "played_uci": "e2e4",
            "classification": "good",
            "loss_type": "cp",
            "evaluation_type": "cp",
            "cp_loss": 0,
            "best_eval_cp": 25,
            "played_eval_cp": 25,
        }
        checkpoint = self.temp_path / "analysis_v3.partial.jsonl"
        args = make_args(self.engine, self.temp_path, self.database, workers=1)

        completed = ag.analyze_with_engine(
            tasks,
            args,
            completed={("game-a", 1): existing_result},
            checkpoint_path=checkpoint,
        )

        self.assertEqual(len(completed), 3)
        self.assertIs(completed[("game-a", 1)], existing_result)
        self.assertEqual(completed[("game-b", 1)]["best_uci"], "e2e4")
        self.assertEqual(completed[("game-a", 3)]["best_uci"], "e7e5")

        lines = [
            json.loads(line)
            for line in checkpoint.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(lines), 2)
        self.assertEqual(
            {(row["game_id"], row["ply"]) for row in lines},
            {("game-b", 1), ("game-a", 3)},
        )

    def test_truncated_checkpoint_line_is_ignored(self):
        checkpoint = self.temp_path / "analysis_v3.partial.jsonl"
        valid = {
            **ag.normalize_result({}),
            "game_id": "game-a",
            "ply": 1,
        }
        checkpoint.write_text(
            json.dumps(valid) + "\n{\"game_id\": \"broken",
            encoding="utf-8",
        )

        loaded = ag.load_existing_results([checkpoint])

        self.assertEqual(list(loaded), [("game-a", 1)])


class OutputSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_protected_suffixes_are_rejected(self):
        for suffix in ("", "_v1", "_v2"):
            with self.subTest(suffix=suffix):
                with self.assertRaises(ValueError):
                    ag.validate_suffix(suffix)
        self.assertEqual(ag.validate_suffix("_v3"), "_v3")

    def test_write_outputs_does_not_touch_v1_or_v2_files(self):
        protected = {
            "analysis.json": "v1-json",
            "mistakes.csv": "v1-csv",
            "analysis_v2.json": "v2-json",
            "mistakes_v2.csv": "v2-csv",
        }
        for name, content in protected.items():
            (self.temp_path / name).write_text(content, encoding="utf-8")

        database = self.temp_path / "test.db"
        args = make_args(
            self.temp_path / "unused-engine",
            self.temp_path,
            database,
            workers=1,
            suffix="_v3",
        )
        result = {
            **ag.normalize_result({}),
            "game_id": "game-a",
            "ply": 1,
            "classification": "good",
            "evaluation_type": "cp",
            "loss_type": "cp",
            "cp_loss": 0,
        }

        paths = ag.write_outputs([result], args)

        for name, content in protected.items():
            self.assertEqual(
                (self.temp_path / name).read_text(encoding="utf-8"),
                content,
            )
        self.assertTrue((self.temp_path / "analysis_v3.json").exists())
        self.assertTrue((self.temp_path / "analysis_v3_stats.json").exists())
        self.assertTrue((self.temp_path / "mistakes_v3.csv").exists())
        self.assertEqual(paths[4], "move_analysis_v3")


if __name__ == "__main__":
    unittest.main()
