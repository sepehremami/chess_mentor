from pathlib import Path

from flask import Flask, render_template

from .data import (
    DEFAULT_ANALYSIS_SUFFIX,
    ChessMentorRepository,
    DataUnavailable,
)
from .routes import bp


def create_app(config=None):
    """Create the Flask application.

    Configuration keys:
        DATABASE: path to the SQLite database (default: data/chess_mentor.db)
        ANALYSIS_SUFFIX: analysis table suffix such as _v2 or _v3
    """
    package_root = Path(__file__).resolve().parent
    project_root = package_root.parent

    app = Flask(__name__)
    app.config.from_mapping(
        DATABASE=str(project_root / "data" / "chess_mentor.db"),
        ANALYSIS_SUFFIX=DEFAULT_ANALYSIS_SUFFIX,
    )
    if config:
        app.config.update(config)

    repository = ChessMentorRepository(
        app.config["DATABASE"],
        app.config["ANALYSIS_SUFFIX"],
    )
    app.extensions["chess_mentor_repo"] = repository
    app.register_blueprint(bp)

    @app.errorhandler(DataUnavailable)
    def handle_data_unavailable(error):
        return (
            render_template(
                "error.html",
                title="Data unavailable",
                message=str(error),
            ),
            500,
        )

    @app.errorhandler(404)
    def handle_not_found(error):
        return (
            render_template(
                "error.html",
                title="Page not found",
                message="The requested game or page could not be found.",
            ),
            404,
        )

    return app
