#!/usr/bin/env python3
"""
QTP (Quoridor Text Protocol) adapter for the Wallz engine.

Lets `wallz` play against any QTP-speaking engine through the standard
`quoridor_referee.py` used by the UoA Quoridor engines (giorgosnikolaou,
pavlosdais, …). The referee launches this script as a subprocess and drives
it over stdin/stdout with QTP commands.

Coordinate mapping (referee  <->  wallz)
----------------------------------------
The referee uses (x = column, y = row) with:
    BLACK = player_1 : starts y=0,        goal y=size-1   (moves down)
    WHITE = player_2 : starts y=size-1,   goal y=0        (moves up)
Wallz uses (r = row, c = col) with:
    player 0 : starts row 0, goal row 8   == referee BLACK
    player 1 : starts row 8, goal row 0   == referee WHITE
So the mapping is simply:
    referee (x, y)            <->  wallz (r=y, c=x)
    referee HORIZONTAL / VERTICAL  <->  wallz "H" / "V"   (orientation preserved)
Coordinate strings: coordsToString(x, y) = chr('A'+x) + str(size - y).

The referee is the rule authority; we keep an internal wallz State only so the
engine can search. We trust every move the referee relays to us.

Move-time budget and engine choice are configurable via env vars:
    QTP_MOVE_TIME   per-move search seconds          (default 1.0)
    QTP_DEPTH       max iterative-deepening depth     (default 24)
    QTP_ENGINE      "ab" (alpha-beta) or "mcts"       (default "ab")
"""

import os
import sys

# Import the wallz engine from this script's own directory regardless of cwd.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine as _py            # noqa: E402  (State + pure-Python fallback)
import engine_cpp as _cpp       # noqa: E402  (C++ bridge, falls back to _py)

# Referee orientation constants (see quoridor_referee.py).
HORIZONTAL = 1
VERTICAL = 2

# Color -> wallz player index.
BLACK = 0
WHITE = 1

MOVE_TIME = float(os.environ.get("QTP_MOVE_TIME", "1.0"))
DEPTH = int(os.environ.get("QTP_DEPTH", "24"))
ENGINE = os.environ.get("QTP_ENGINE", "ab").lower()


class Adapter:
    def __init__(self):
        self.size = 9
        self.start_walls = 10      # set by `walls`; applied on clear_board
        self.state = _py.State()

    # ── coordinate conversion ────────────────────────────────────────────────
    def parse_coords(self, s):
        """Referee coord string 'E8' -> wallz (r, c)."""
        x = ord(s[0].lower()) - ord('a')
        y = self.size - int(s[1:])
        return y, x                # r=y, c=x

    def coords_str(self, r, c):
        """wallz (r, c) -> referee coord string."""
        return "%c%d" % (ord('A') + c, self.size - r)

    # ── board lifecycle ──────────────────────────────────────────────────────
    def new_state(self):
        st = _py.State()
        st.walls_left = [self.start_walls, self.start_walls]
        self.state = st

    # ── search ───────────────────────────────────────────────────────────────
    def gen_move(self, player):
        """Compute, apply, and return the QTP string for `player`'s move."""
        self.state.turn = player
        if ENGINE == "mcts":
            mv = _cpp.best_move_mcts(self.state, max_time=MOVE_TIME)
        else:
            mv = _cpp.best_move(self.state, depth=DEPTH, max_time=MOVE_TIME)
        if mv is None:
            # No move from the engine: fall back to any legal pawn move.
            legal = self.state.pawn_moves() or self.state.all_legal_moves()
            mv = legal[0]
        self.state.apply(mv)
        if mv[0] == "move":
            _, (r, c) = mv
            return self.coords_str(r, c)
        _, orient, r, c = mv
        word = "horizontal" if orient == "H" else "vertical"
        return "%s %s" % (self.coords_str(r, c), word)

    def play_move(self, player, coord):
        self.state.turn = player
        r, c = self.parse_coords(coord)
        self.state.apply(("move", (r, c)))

    def play_wall(self, player, coord, orient_word):
        self.state.turn = player
        r, c = self.parse_coords(coord)
        orient = "H" if orient_word.lower() in ("h", "horizontal") else "V"
        self.state.apply(("wall", orient, r, c))

    def winner_response(self):
        w = self.state.winner
        if w == BLACK:
            return "= true black"
        if w == WHITE:
            return "= true white"
        return "= false"


def reply(s):
    sys.stdout.write(s + "\n")
    sys.stdout.flush()


def color_to_idx(name):
    return BLACK if name.lower().startswith("b") else WHITE


def main():
    a = Adapter()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        parts = line.split()
        cmd = parts[0].lower()

        if cmd == "name":
            reply("= wallz")
        elif cmd == "boardsize":
            a.size = int(parts[1])
            a.new_state()
            reply("=")
        elif cmd == "walls":
            a.start_walls = int(parts[1])
            a.new_state()
            reply("=")
        elif cmd == "clear_board":
            a.new_state()
            reply("=")
        elif cmd == "playmove":
            a.play_move(color_to_idx(parts[1]), parts[2])
            reply("=")
        elif cmd == "playwall":
            a.play_wall(color_to_idx(parts[1]), parts[2], parts[3])
            reply("=")
        elif cmd == "genmove":
            reply("= " + a.gen_move(color_to_idx(parts[1])))
        elif cmd == "winner":
            reply(a.winner_response())
        elif cmd in ("quit", "exit"):
            reply("=")
            break
        elif cmd in ("known_commands", "list_commands"):
            reply("= name boardsize walls clear_board playmove playwall "
                  "genmove winner quit")
        else:
            # Unknown/admin command: acknowledge so the referee doesn't stall.
            reply("=")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
