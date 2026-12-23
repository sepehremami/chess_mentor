import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chess
import chess.engine

import analyze_games as ag


def pov_mate(moves, color=chess.WHITE):
    return chess.engine.PovScore(chess.engine.Mate(moves), color)


def pov_cp(value, color=chess.WHITE):
    return chess.engine.PovScore(chess.engine.Cp(value), color)


class StubEngine:
    def __init__(self, best_info, played_info=None):
        self.best_info = best_info
        self.played_info = played_info if played_info is not None else best_info
        self.calls = []

    def analyse(self, board, limit, root_moves=None):
        self.calls.append(root_moves)
        if root_moves:
            return self.played_info
        return self.best_info


class OrdinaryCentipawnTests(unittest.TestCase):
    def test_ordinary_cp_loss(self):
        # Real FEN from data/analysis.json, Black to move: best e5 (+20 for
        # Black) vs played g6 (-6 for Black).
        result = ag.classify_move(20, None, -6, None)

        self.assertEqual(result["evaluation_type"], "cp")
        self.assertEqual(result["loss_type"], "cp")
        self.assertEqual(result["cp_loss"], 26)
        self.assertEqual(result["classification"], "good")
        self.assertIsNone(result["best_mate"])
        self.assertIsNone(result["played_mate"])
        self.assertIsNone(result["mate_change"])

    def test_existing_thresholds(self):
        cases = {
            49: "good",
            50: "inaccuracy",
            99: "inaccuracy",
            100: "mistake",
            199: "mistake",
            200: "blunder",
        }
        for cp_loss, expected in cases.items():
            result = ag.classify_move(cp_loss, None, 0, None)
            self.assertEqual(result["cp_loss"], cp_loss)
            self.assertEqual(result["classification"], expected)

    def test_cp_loss_is_not_negative_when_played_beats_best(self):
        result = ag.classify_move(-6, None, 20, None)
        self.assertEqual(result["cp_loss"], 0)
        self.assertEqual(result["classification"], "good")

    def test_analyze_move_uses_real_ordinary_fen(self):
        board = chess.Board(
            "rnbqkbnr/pppppppp/8/8/8/1P6/P1PPPPPP/RNBQKBNR b KQkq - 0 1"
        )
        best_move = board.parse_san("e5")
        played_move = board.parse_san("g6")
        engine = StubEngine(
            {"score": pov_cp(20, chess.BLACK), "pv": [best_move]},
            {"score": pov_cp(-6, chess.BLACK), "pv": [played_move]},
        )

        analysis = ag.analyze_move(engine, board, played_move, depth=16)

        self.assertEqual(analysis["best_move"], best_move)
        self.assertEqual(analysis["best_eval_cp"], 20)
        self.assertEqual(analysis["played_eval_cp"], -6)
        self.assertEqual(analysis["cp_loss"], 26)
        self.assertEqual(analysis["classification"], "good")
        self.assertEqual(analysis["loss_type"], "cp")
        self.assertIsNone(analysis["best_mate"])
        self.assertIsNone(analysis["played_mate"])
        self.assertEqual(engine.calls, [None, [played_move]])


class MissedMateTests(unittest.TestCase):
    def test_missed_immediate_checkmate(self):
        # Real FEN from data/analysis.json: White had Qxg8# (mate in 1) but
        # played Qh8.
        board = chess.Board(
            "r1bqk1r1/pp1pnp1Q/2p5/8/3P4/8/PPP2PPP/R1B1R1K1 w q - 2 18"
        )
        best_move = board.parse_san("Qxg8#")
        played_move = board.parse_san("Qh8")
        engine = StubEngine(
            {"score": pov_mate(1, chess.WHITE), "pv": [best_move]},
            {"score": pov_cp(-852, chess.WHITE), "pv": [played_move]},
        )

        analysis = ag.analyze_move(engine, board, played_move, depth=16)

        self.assertEqual(analysis["best_mate"], 1)
        self.assertIsNone(analysis["best_eval_cp"])
        self.assertIsNone(analysis["played_mate"])
        self.assertEqual(analysis["played_eval_cp"], -852)
        self.assertIsNone(analysis["cp_loss"])
        self.assertEqual(analysis["loss_type"], "missed_mate")
        self.assertEqual(analysis["classification"], "missed_mate")
        self.assertEqual(analysis["evaluation_type"], "mixed")

    def test_mate_score_is_never_converted_to_cp(self):
        result = ag.classify_move(None, 1, -50, None)
        self.assertIsNone(result["best_eval_cp"])
        self.assertIsNone(result["cp_loss"])
        self.assertEqual(result["best_mate"], 1)


class AllowedMateTests(unittest.TestCase):
    def test_played_move_allows_forced_mate(self):
        # Real FEN from data/analysis.json: Black to move, best Qe5 (-785 cp)
        # but Kf7 allows mate in 3.
        board = chess.Board("4k3/2p3bp/6p1/1P3p2/8/B2P2PB/P3QPKP/q7 b - - 1 31")
        best_move = board.parse_san("Qe5")
        played_move = board.parse_san("Kf7")
        engine = StubEngine(
            {"score": pov_cp(-785, chess.BLACK), "pv": [best_move]},
            {"score": pov_mate(-3, chess.BLACK), "pv": [played_move]},
        )

        analysis = ag.analyze_move(engine, board, played_move, depth=16)

        self.assertEqual(analysis["best_eval_cp"], -785)
        self.assertIsNone(analysis["best_mate"])
        self.assertIsNone(analysis["played_eval_cp"])
        self.assertEqual(analysis["played_mate"], -3)
        self.assertIsNone(analysis["cp_loss"])
        self.assertEqual(analysis["loss_type"], "allows_mate")
        self.assertEqual(analysis["classification"], "allows_mate")
        self.assertEqual(analysis["evaluation_type"], "mixed")

    def test_simple_allowed_mate(self):
        result = ag.classify_move(-20, None, None, -1)
        self.assertIsNone(result["cp_loss"])
        self.assertEqual(result["classification"], "allows_mate")


class BothMateTests(unittest.TestCase):
    def test_equal_mate_distance_is_maintained(self):
        result = ag.classify_move(None, -2, None, -2)
        self.assertEqual(result["evaluation_type"], "mate")
        self.assertEqual(result["loss_type"], "mate_comparison")
        self.assertEqual(result["mate_change"], "maintained")
        self.assertEqual(result["classification"], "mate_maintained")
        self.assertIsNone(result["cp_loss"])

    def test_longer_mate_to_deliver_is_worse(self):
        result = ag.classify_move(None, 3, None, 5)
        self.assertEqual(result["mate_change"], "worse")
        self.assertEqual(result["classification"], "mate_worse")
        self.assertIsNone(result["cp_loss"])

    def test_delaying_mate_is_improved(self):
        result = ag.classify_move(None, -1, None, -3)
        self.assertEqual(result["mate_change"], "improved")
        self.assertEqual(result["classification"], "mate_improved")
        self.assertIsNone(result["cp_loss"])

    def test_allowing_mate_sooner_is_worse(self):
        # Real FEN from data/analysis.json: best Ke1 (mate in 8 against
        # White) vs played Ke2 (mate in 7 against White).
        result = ag.classify_move(None, -8, None, -7)
        self.assertEqual(result["mate_change"], "worse")
        self.assertEqual(result["classification"], "mate_worse")
        self.assertIsNone(result["cp_loss"])

    def test_winning_mate_to_being_mated_allows_mate(self):
        result = ag.classify_move(None, 2, None, -1)
        self.assertEqual(result["classification"], "allows_mate")
        self.assertIsNone(result["cp_loss"])

    def test_analyze_move_with_both_mate_real_fen(self):
        board = chess.Board("8/2p1Qkbp/6p1/1P3p2/8/B2P2PB/P4PKP/q7 b - - 3 32")
        move = board.parse_san("Kg8")
        engine = StubEngine(
            {"score": pov_mate(-2, chess.BLACK), "pv": [move]},
        )

        analysis = ag.analyze_move(engine, board, move, depth=16)

        self.assertEqual(analysis["best_mate"], -2)
        self.assertEqual(analysis["played_mate"], -2)
        self.assertEqual(analysis["evaluation_type"], "mate")
        self.assertEqual(analysis["loss_type"], "mate_comparison")
        self.assertEqual(analysis["classification"], "mate_maintained")
        self.assertIsNone(analysis["best_eval_cp"])
        self.assertIsNone(analysis["played_eval_cp"])
        self.assertIsNone(analysis["cp_loss"])


class MissingScoreTests(unittest.TestCase):
    def test_missing_score_key_is_unknown(self):
        self.assertEqual(ag.extract_evaluation({}, chess.WHITE), (None, None))
        result = ag.classify_move(None, None, None, None)
        self.assertEqual(result["evaluation_type"], "unknown")
        self.assertEqual(result["loss_type"], "unknown")
        self.assertIsNone(result["cp_loss"])

    def test_score_none_is_unknown(self):
        self.assertEqual(
            ag.extract_evaluation({"score": None}, chess.BLACK),
            (None, None),
        )

    def test_missing_mate_on_played_side_is_missed_mate(self):
        result = ag.classify_move(None, 1, -50, None)
        self.assertEqual(result["classification"], "missed_mate")

    def test_missing_mate_on_best_side_is_allows_mate(self):
        result = ag.classify_move(-50, None, None, -1)
        self.assertEqual(result["classification"], "allows_mate")

    def test_best_forced_loss_avoided(self):
        result = ag.classify_move(None, -4, -100, None)
        self.assertEqual(result["loss_type"], "mate_avoided")
        self.assertIsNone(result["cp_loss"])

    def test_mate_found_when_best_was_cp(self):
        result = ag.classify_move(-100, None, None, 2)
        self.assertEqual(result["loss_type"], "mate_found")
        self.assertIsNone(result["cp_loss"])


class PerspectiveTests(unittest.TestCase):
    def test_mate_perspective_white_and_black(self):
        info_white = {"score": pov_mate(2, chess.WHITE)}
        self.assertEqual(ag.extract_evaluation(info_white, chess.WHITE), (None, 2))
        self.assertEqual(ag.extract_evaluation(info_white, chess.BLACK), (None, -2))

        info_black = {"score": pov_mate(-3, chess.BLACK)}
        self.assertEqual(ag.extract_evaluation(info_black, chess.BLACK), (None, -3))
        self.assertEqual(ag.extract_evaluation(info_black, chess.WHITE), (None, 3))

    def test_cp_perspective_white_and_black(self):
        info = {"score": pov_cp(120, chess.WHITE)}
        self.assertEqual(ag.extract_evaluation(info, chess.WHITE), (120, None))
        self.assertEqual(ag.extract_evaluation(info, chess.BLACK), (-120, None))

        info_black = {"score": pov_cp(35, chess.BLACK)}
        self.assertEqual(ag.extract_evaluation(info_black, chess.BLACK), (35, None))
        self.assertEqual(ag.extract_evaluation(info_black, chess.WHITE), (-35, None))

    def test_analyze_move_black_perspective(self):
        board = chess.Board(
            "4k3/2p3bp/6p1/1P3p2/8/B2P2PB/P3QPKP/q7 b - - 1 31"
        )
        best_move = board.parse_san("Qe5")
        played_move = board.parse_san("Kf7")
        # Engine reports scores from White's point of view; Black is the mover.
        engine = StubEngine(
            {"score": pov_cp(785, chess.WHITE), "pv": [best_move]},
            {"score": pov_mate(3, chess.WHITE), "pv": [played_move]},
        )

        analysis = ag.analyze_move(engine, board, played_move, depth=16)

        self.assertEqual(analysis["best_eval_cp"], -785)
        self.assertEqual(analysis["played_mate"], -3)
        self.assertEqual(analysis["classification"], "allows_mate")


class LegacyDatasetValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.legacy_path = ROOT / "data" / "analysis.json"
        with open(cls.legacy_path, encoding="utf-8") as file:
            cls.legacy = json.load(file)
        cls.results = ag.rebuild_from_legacy(cls.legacy_path)
        cls.stats = ag.build_statistics(cls.results)

    def test_move_count_matches_original_dataset(self):
        self.assertEqual(len(self.legacy), 2997)
        self.assertEqual(len(self.results), len(self.legacy))
        self.assertEqual(self.stats["games_analyzed"], 100)

    def test_no_mate_score_is_stored_as_cp(self):
        for result in self.results:
            if result["best_eval_cp"] is not None:
                self.assertLess(abs(result["best_eval_cp"]), 50000)
            if result["played_eval_cp"] is not None:
                self.assertLess(abs(result["played_eval_cp"]), 50000)
            self.assertTrue(
                (result["best_eval_cp"] is None)
                != (result["best_mate"] is None)
            )
            self.assertTrue(
                (result["played_eval_cp"] is None)
                != (result["played_mate"] is None)
            )

    def test_cp_loss_is_null_for_mate_related_records(self):
        mate_rows = 0
        for result in self.results:
            if result["evaluation_type"] in ("mate", "mixed"):
                mate_rows += 1
                self.assertIsNone(result["cp_loss"])
                self.assertNotEqual(result["loss_type"], "cp")
        self.assertEqual(mate_rows, 210)

    def test_ordinary_cp_calculations_remain_correct(self):
        for result in self.results:
            if result["loss_type"] != "cp":
                continue
            expected_loss = max(
                0,
                result["best_eval_cp"] - result["played_eval_cp"],
            )
            self.assertEqual(result["cp_loss"], expected_loss)
            self.assertEqual(
                result["classification"],
                ag.classify_loss(expected_loss),
            )

    def test_average_cpl_excludes_mate_records(self):
        ordinary = [
            result for result in self.results
            if result["loss_type"] == "cp"
        ]
        expected = sum(result["cp_loss"] for result in ordinary) / len(ordinary)
        self.assertEqual(self.stats["average_cpl"], round(expected, 2))
        self.assertEqual(self.stats["ordinary_moves"], len(ordinary))
        self.assertEqual(
            self.stats["ordinary_moves"] + self.stats["mate_related_moves"],
            len(self.results),
        )

    def test_mate_statistics_are_separated(self):
        self.assertEqual(self.stats["missed_forced_mates"], 21)
        self.assertEqual(self.stats["moves_allowing_forced_mate"], 40)
        self.assertEqual(self.stats["mate_comparison_moves"], 148)
        self.assertEqual(self.stats["other_mate_related_moves"], 1)

    def test_legacy_conversion_recovers_mate_scores(self):
        by_key = {
            (result["game_id"], result["ply"]): result
            for result in self.results
        }
        # Qxh7# (mate in 1 for White) from the original dataset.
        mate_in_one = by_key[
            ("2538c2d0-fd94-11f1-85d9-c8405601000f", 39)
        ]
        self.assertIsNone(mate_in_one["best_eval_cp"])
        self.assertEqual(mate_in_one["best_mate"], 1)
        self.assertEqual(mate_in_one["played_mate"], 1)
        self.assertEqual(mate_in_one["classification"], "mate_maintained")

        # Kf7 allowed mate in 3 for Black.
        allowed = by_key[
            ("09bc0f75-fd95-11f1-85d9-c8405601000f", 62)
        ]
        self.assertEqual(allowed["best_eval_cp"], -785)
        self.assertEqual(allowed["played_mate"], -3)
        self.assertIsNone(allowed["played_eval_cp"])
        self.assertEqual(allowed["classification"], "allows_mate")


if __name__ == "__main__":
    unittest.main()
