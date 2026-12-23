"""Local entry point for the Chess Mentor web interface."""

import argparse
import os
from pathlib import Path

from webapp import create_app
from webapp.data import DEFAULT_ANALYSIS_SUFFIX


def build_app():
    project_root = Path(__file__).resolve().parent
    default_db = os.environ.get(
        "CHESS_MENTOR_DB",
        str(project_root / "data" / "chess_mentor.db"),
    )
    default_suffix = os.environ.get(
        "CHESS_MENTOR_ANALYSIS_SUFFIX", DEFAULT_ANALYSIS_SUFFIX
    )
    return create_app({
        "DATABASE": default_db,
        "ANALYSIS_SUFFIX": default_suffix,
    })


app = build_app()


def main():
    parser = argparse.ArgumentParser(
        description="Run the local Chess Mentor Flask web interface."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument(
        "--database",
        default=os.environ.get(
            "CHESS_MENTOR_DB",
            str(Path(__file__).resolve().parent / "data" / "chess_mentor.db"),
        ),
    )
    parser.add_argument(
        "--suffix",
        default=os.environ.get(
            "CHESS_MENTOR_ANALYSIS_SUFFIX", DEFAULT_ANALYSIS_SUFFIX
        ),
        help="Analysis suffix/table version (default: _v2).",
    )
    args = parser.parse_args()

    flask_app = create_app({
        "DATABASE": args.database,
        "ANALYSIS_SUFFIX": args.suffix,
    })
    flask_app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
