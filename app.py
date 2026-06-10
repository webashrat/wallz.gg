"""
Flask backend for Wallz analysis board (Quoridor engine).
Analysis mode: both sides are human-controlled. Engine suggests the best
move for whoever's turn it is after every move.
"""

import uuid
from flask import Flask, request, jsonify, send_from_directory
from engine import State
from engine_cpp import best_move, USING_CPP

app = Flask(__name__, static_folder="static")
app.secret_key = "wallz-dev-key"

# in-memory store: game_id -> {state, depth}
games: dict = {}

print(f"[wallz] engine backend: {'C++ (libengine.so)' if USING_CPP else 'Python fallback'}")


# ── helpers ───────────────────────────────────────────────────────────────────

def move_from_payload(data) -> tuple | None:
    kind = data.get("type")
    if kind == "move":
        pos = data.get("pos")
        if pos and len(pos) == 2:
            return ("move", (int(pos[0]), int(pos[1])))
    elif kind == "wall":
        orient = data.get("orient")
        if orient in ("H", "V"):
            return ("wall", orient, int(data.get("r", 0)), int(data.get("c", 0)))
    return None


def move_to_dict(move) -> dict | None:
    if move is None:
        return None
    if move[0] == "move":
        return {"type": "move", "pos": list(move[1])}
    return {"type": "wall", "orient": move[1], "r": move[2], "c": move[3]}


def get_game(data):
    gid = data.get("game_id") or request.args.get("game_id", "")
    return gid, games.get(gid)


def recent_states(g, n=8):
    """Recent prior positions, reconstructed from history, for repetition
    avoidance — keeps the engine from suggesting a pointless back-and-forth."""
    return [State.from_dict(d) for d in g.get("history", [])[-n:]]


def suggest_for_current(s, depth, history=None):
    """Suggestion for whoever's turn it is. Search budget is the dominant
    strength lever (measured: depth-4/0.03s ~50% vs a human-style bot, but
    depth-12/0.5s ~78%), so we give it real thinking time and a deep cap."""
    return move_to_dict(best_move(s, depth=max(depth, 14), max_time=1.5, history=history))


# ── routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory("static", "index.html")


@app.route("/static/<path:path>")
def static_files(path):
    return send_from_directory("static", path)


@app.route("/api/new", methods=["POST"])
def new_game():
    data = request.json or {}
    depth = min(int(data.get("depth", 10)), 12)

    gid = uuid.uuid4().hex[:10]
    s = State()
    games[gid] = {"state": s, "depth": depth, "history": []}

    # Suggest first move for Red (player 0, goes first)
    sugg = suggest_for_current(s, depth)

    return jsonify({
        "game_id": gid,
        "state": s.to_dict(),
        "suggestion": sugg,
        "message": "New game — Blue moves first.",
    })


@app.route("/api/state", methods=["GET"])
def get_state_route():
    gid = request.args.get("game_id", "")
    g = games.get(gid)
    if not g:
        return jsonify({"error": "Game not found"}), 404
    return jsonify({"state": g["state"].to_dict()})


@app.route("/api/move", methods=["POST"])
def make_move():
    """Apply a move for the current player (either side — analysis mode)."""
    data = request.json or {}
    gid, g = get_game(data)
    if not g:
        return jsonify({"error": f"Game not found (id={gid!r}). Start a new game."}), 404

    s: State = g["state"]
    depth = g["depth"]

    if s.winner is not None:
        return jsonify({"error": "Game is already over"}), 400

    move = move_from_payload(data)
    if move is None:
        return jsonify({"error": "Invalid move payload"}), 400

    legal = s.all_legal_moves()
    if move not in legal:
        return jsonify({"error": "Illegal move", "legal_count": len(legal)}), 400

    g["history"].append(s.to_dict())   # snapshot before applying
    mover = s.turn          # who just moved
    s.apply(move)

    resp = {
        "state": s.to_dict(),
        "move_applied": move_to_dict(move),
        "mover": mover,
        "winner": s.winner,
        "suggestion": None,
    }

    # Immediately suggest best move for the NEW current player
    if s.winner is None:
        resp["suggestion"] = suggest_for_current(s, depth, history=recent_states(g))

    return jsonify(resp)


@app.route("/api/undo", methods=["POST"])
def undo_move():
    data = request.json or {}
    gid, g = get_game(data)
    if not g:
        return jsonify({"error": "Game not found"}), 404
    if not g["history"]:
        return jsonify({"error": "Nothing to undo"}), 400
    prev_dict = g["history"].pop()
    s = State.from_dict(prev_dict)
    g["state"] = s
    sugg = suggest_for_current(s, g["depth"], history=recent_states(g))
    return jsonify({
        "state": s.to_dict(),
        "suggestion": sugg,
        "history_len": len(g["history"]),
    })


@app.route("/api/suggest", methods=["POST"])
def suggest():
    """Deep suggestion (uses full depth budget, up to 2 s)."""
    data = request.json or {}
    gid, g = get_game(data)
    if not g:
        return jsonify({"error": "Game not found"}), 404
    s: State = g["state"]
    if s.winner is not None:
        return jsonify({"error": "Game over"}), 400
    depth = min(int(data.get("depth", g["depth"])), 12)
    mv = best_move(s, depth=max(depth, 14), max_time=5.0, history=recent_states(g))
    return jsonify({"suggestion": move_to_dict(mv)})


if __name__ == "__main__":
    app.run(debug=True, port=5050)
