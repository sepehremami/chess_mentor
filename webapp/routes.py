from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
)

from .data import parse_filters

bp = Blueprint("main", __name__)


def _repository():
    return current_app.extensions["chess_mentor_repo"]


@bp.route("/")
def dashboard():
    stats = _repository().get_dashboard_stats()
    return render_template(
        "dashboard.html",
        title="Dashboard",
        active="dashboard",
        stats=stats,
    )


@bp.route("/games")
def games():
    repository = _repository()
    filters = parse_filters(request.args)
    games_list = repository.list_games(filters)
    options = repository.get_filter_options()
    return render_template(
        "games.html",
        title="Game history",
        active="games",
        games=games_list,
        filters=filters,
        options=options,
    )


@bp.route("/games/<game_id>")
def game_review(game_id):
    data = _repository().get_game(game_id)
    if data is None:
        abort(404)
    game = data["game"]
    return render_template(
        "review.html",
        title=f"Review vs {game['opponent']}",
        active="games",
        game=game,
        review_data=data,
    )


@bp.route("/api/games/<game_id>")
def api_game(game_id):
    data = _repository().get_game(game_id)
    if data is None:
        return jsonify({"error": "Game not found"}), 404
    return jsonify(data)
