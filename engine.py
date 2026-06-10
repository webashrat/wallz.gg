"""
Quoridor / Wallz.gg engine.

Board:   9×9 grid, rows 0-8, cols 0-8
Player 0 starts at (0,4), goal row 8
Player 1 starts at (8,4), goal row 0
Each player has 10 walls.

Walls: placed on intersections between cells.
  H wall at (r,c) blocks the edge between (r,c)↔(r+1,c) AND (r,c+1)↔(r+1,c+1)
  V wall at (r,c) blocks the edge between (r,c)↔(r,c+1) AND (r+1,c)↔(r+1,c+1)
  r in 0..7, c in 0..7
"""

from collections import deque
import copy
import math
import time

N = 9

# ─── helpers ────────────────────────────────────────────────────────────────

def _edge(a, b):
    return (min(a, b), max(a, b))


DIRS = [(-1, 0), (1, 0), (0, -1), (0, 1)]


# ─── State ──────────────────────────────────────────────────────────────────

class State:
    __slots__ = (
        "pawns", "goal_row", "walls_left",
        "h_walls", "v_walls", "blocked", "turn", "winner",
        "h_walls_by_player", "v_walls_by_player",
    )

    def __init__(self):
        self.pawns = [(0, 4), (8, 4)]
        self.goal_row = [8, 0]
        self.walls_left = [10, 10]
        self.h_walls: set = set()   # (r,c) top-left corner
        self.v_walls: set = set()
        self.blocked: set = set()   # frozenset of two (r,c) tuples
        self.turn = 1
        self.winner = None
        self.h_walls_by_player = [set(), set()]
        self.v_walls_by_player = [set(), set()]

    # ── edge traversal ──────────────────────────────────────────────────────

    def edge_open(self, a, b):
        r, c = b
        if not (0 <= r < N and 0 <= c < N):
            return False
        return _edge(a, b) not in self.blocked

    # ── pawn moves ──────────────────────────────────────────────────────────

    def pawn_moves(self):
        me = self.pawns[self.turn]
        opp = self.pawns[1 - self.turn]
        r, c = me
        out = []
        for dr, dc in DIRS:
            nxt = (r + dr, c + dc)
            if not self.edge_open(me, nxt):
                continue
            if nxt != opp:
                out.append(("move", nxt))
            else:
                # opponent in the way — try jump straight
                straight = (nxt[0] + dr, nxt[1] + dc)
                if self.edge_open(opp, straight):
                    out.append(("move", straight))
                else:
                    # blocked behind → diagonal side-steps
                    perps = [(0, -1), (0, 1)] if dr != 0 else [(-1, 0), (1, 0)]
                    for sdr, sdc in perps:
                        diag = (nxt[0] + sdr, nxt[1] + sdc)
                        if self.edge_open(opp, diag):
                            out.append(("move", diag))
        return out

    # ── BFS distance / reachability ─────────────────────────────────────────

    def dist(self, player):
        """Shortest path length for player, or 9999 if blocked."""
        start = self.pawns[player]
        goal = self.goal_row[player]
        if start[0] == goal:
            return 0
        visited = {start}
        q = deque([(start, 0)])
        while q:
            (r, c), d = q.popleft()
            for dr, dc in DIRS:
                nx = (r + dr, c + dc)
                if nx not in visited and self.edge_open((r, c), nx):
                    if nx[0] == goal:
                        return d + 1
                    visited.add(nx)
                    q.append((nx, d + 1))
        return 9999

    def has_path(self, player):
        return self.dist(player) < 9999

    # ── wall placement helpers ───────────────────────────────────────────────

    @staticmethod
    def _wall_edges(orient, r, c):
        """Return the two cell-pair edges a wall severs."""
        if orient == "H":
            return [
                _edge((r, c), (r + 1, c)),
                _edge((r, c + 1), (r + 1, c + 1)),
            ]
        else:  # V
            return [
                _edge((r, c), (r, c + 1)),
                _edge((r + 1, c), (r + 1, c + 1)),
            ]

    def _conflict(self, orient, r, c):
        if orient == "H":
            if (r, c) in self.h_walls:
                return True
            # overlap: adjacent horizontal walls sharing a slot
            if (r, c - 1) in self.h_walls or (r, c + 1) in self.h_walls:
                return True
            # crossing vertical wall at same corner
            if (r, c) in self.v_walls:
                return True
        else:
            if (r, c) in self.v_walls:
                return True
            if (r - 1, c) in self.v_walls or (r + 1, c) in self.v_walls:
                return True
            if (r, c) in self.h_walls:
                return True
        return False

    def legal_walls(self):
        if self.walls_left[self.turn] == 0:
            return []
        out = []
        for orient in ("H", "V"):
            for r in range(N - 1):
                for c in range(N - 1):
                    if self._conflict(orient, r, c):
                        continue
                    edges = self._wall_edges(orient, r, c)
                    for e in edges:
                        self.blocked.add(e)
                    if self.has_path(0) and self.has_path(1):
                        out.append(("wall", orient, r, c))
                    for e in edges:
                        self.blocked.discard(e)
        return out

    def candidate_walls(self, top_k=12):
        """Top-k walls that net-slow the opponent more than they slow us.

        Replaces legal_walls()+score in negamax: one pass, two BFS per
        candidate, returns only walls with gain > 0 sorted by gain desc.
        """
        if self.walls_left[self.turn] == 0:
            return []
        opp = 1 - self.turn
        me = self.turn
        base_opp = self.dist(opp)
        base_me  = self.dist(me)
        scored = []
        for orient in ("H", "V"):
            for r in range(N - 1):
                for c in range(N - 1):
                    if self._conflict(orient, r, c):
                        continue
                    edges = self._wall_edges_static(orient, r, c)
                    for e in edges:
                        self.blocked.add(e)
                    od = self.dist(opp)
                    md = self.dist(me)
                    for e in edges:
                        self.blocked.discard(e)
                    if od < 9999 and md < 9999:
                        gain = (od - base_opp) - (md - base_me)
                        if gain > 0:
                            scored.append((gain, orient, r, c))
        scored.sort(key=lambda x: -x[0])
        return [("wall", o, r, c) for _, o, r, c in scored[:top_k]]

    def all_legal_moves(self):
        return self.pawn_moves() + self.legal_walls()

    # ── apply move ──────────────────────────────────────────────────────────

    def apply(self, move):
        if move[0] == "move":
            _, pos = move
            self.pawns[self.turn] = pos
            if pos[0] == self.goal_row[self.turn]:
                self.winner = self.turn
        else:
            _, orient, r, c = move
            edges = self._wall_edges(orient, r, c)
            for e in edges:
                self.blocked.add(e)
            if orient == "H":
                self.h_walls.add((r, c))
                self.h_walls_by_player[self.turn].add((r, c))
            else:
                self.v_walls.add((r, c))
                self.v_walls_by_player[self.turn].add((r, c))
            self.walls_left[self.turn] -= 1
        self.turn = 1 - self.turn

    # ── copy ────────────────────────────────────────────────────────────────

    def copy(self):
        s = State.__new__(State)
        s.pawns = list(self.pawns)
        s.goal_row = list(self.goal_row)
        s.walls_left = list(self.walls_left)
        s.h_walls = set(self.h_walls)
        s.v_walls = set(self.v_walls)
        s.blocked = set(self.blocked)
        s.turn = self.turn
        s.winner = self.winner
        s.h_walls_by_player = [set(self.h_walls_by_player[0]), set(self.h_walls_by_player[1])]
        s.v_walls_by_player = [set(self.v_walls_by_player[0]), set(self.v_walls_by_player[1])]
        return s

    # ── serialise ────────────────────────────────────────────────────────────

    def to_dict(self):
        return {
            "pawns": list(self.pawns),
            "goal_row": list(self.goal_row),
            "walls_left": list(self.walls_left),
            "h_walls": list(self.h_walls),
            "v_walls": list(self.v_walls),
            "h_walls_p0": list(self.h_walls_by_player[0]),
            "h_walls_p1": list(self.h_walls_by_player[1]),
            "v_walls_p0": list(self.v_walls_by_player[0]),
            "v_walls_p1": list(self.v_walls_by_player[1]),
            "turn": self.turn,
            "winner": self.winner,
        }

    @classmethod
    def from_dict(cls, d):
        s = cls()
        s.pawns = [tuple(p) for p in d["pawns"]]
        s.goal_row = d["goal_row"]
        s.walls_left = d["walls_left"]
        s.h_walls = {tuple(w) for w in d["h_walls"]}
        s.v_walls = {tuple(w) for w in d["v_walls"]}
        # rebuild blocked from stored walls
        s.blocked = set()
        for r, c in s.h_walls:
            for e in cls._wall_edges_static("H", r, c):
                s.blocked.add(e)
        for r, c in s.v_walls:
            for e in cls._wall_edges_static("V", r, c):
                s.blocked.add(e)
        s.h_walls_by_player = [
            {tuple(w) for w in d.get("h_walls_p0", [])},
            {tuple(w) for w in d.get("h_walls_p1", [])},
        ]
        s.v_walls_by_player = [
            {tuple(w) for w in d.get("v_walls_p0", [])},
            {tuple(w) for w in d.get("v_walls_p1", [])},
        ]
        s.turn = d["turn"]
        s.winner = d.get("winner")
        return s

    @staticmethod
    def _wall_edges_static(orient, r, c):
        if orient == "H":
            return [
                _edge((r, c), (r + 1, c)),
                _edge((r, c + 1), (r + 1, c + 1)),
            ]
        else:
            return [
                _edge((r, c), (r, c + 1)),
                _edge((r + 1, c), (r + 1, c + 1)),
            ]


# ─── Evaluation ─────────────────────────────────────────────────────────────

def evaluate(state, player):
    """Positive = good for `player`."""
    if state.winner == player:
        return 100000
    if state.winner == 1 - player:
        return -100000
    my_d = state.dist(player)
    op_d = state.dist(1 - player)
    # Small wall-reserve bonus (coefficient 1 instead of 2: wall spending is
    # nearly free — what matters is the path-length advantage it creates).
    wall_bonus = (state.walls_left[player] - state.walls_left[1 - player])
    return (op_d - my_d) * 10 + wall_bonus


# ─── Move ordering ──────────────────────────────────────────────────────────

def ordered_moves(state):
    """Pawn moves (sorted toward goal) + top-12 net-positive walls."""
    pawns = state.pawn_moves()
    walls = state.candidate_walls(top_k=12)
    goal = state.goal_row[state.turn]
    pawns.sort(key=lambda m: abs(m[1][0] - goal))   # closer to goal first
    return pawns + walls   # walls already sorted by gain desc


# ─── Transposition table ────────────────────────────────────────────────────

_tt: dict = {}   # key -> (depth, flag, value, best_move)
                 # flag: 0=exact  1=lower-bound  -1=upper-bound


def _state_key(state):
    return (
        state.pawns[0], state.pawns[1],
        frozenset(state.h_walls), frozenset(state.v_walls),
        state.turn,
    )


# ─── Negamax with alpha-beta ────────────────────────────────────────────────

def negamax(state, depth, alpha, beta, root_player, deadline=None):
    # Time-limited search: return static eval when deadline is exceeded
    if deadline is not None and time.monotonic() > deadline:
        return evaluate(state, root_player), None
    if state.winner is not None:
        return evaluate(state, root_player), None
    if depth == 0:
        return evaluate(state, root_player), None

    key = _state_key(state)
    entry = _tt.get(key)
    orig_alpha = alpha
    if entry and entry[0] >= depth:
        _, flag, val, mv = entry
        if flag == 0:          return val, mv        # exact
        if flag == 1  and val >= beta:  return val, mv  # lower bound
        if flag == -1 and val <= alpha: return val, mv  # upper bound

    best_val = -math.inf
    best_mv = None
    for move in ordered_moves(state):
        child = state.copy()
        child.apply(move)
        val = -negamax(child, depth - 1, -beta, -alpha, 1 - root_player, deadline)[0]
        if val > best_val:
            best_val = val
            best_mv = move
        alpha = max(alpha, val)
        if alpha >= beta:
            break

    flag = 0 if orig_alpha < best_val < beta else (1 if best_val >= beta else -1)
    _tt[key] = (depth, flag, best_val, best_mv)
    return best_val, best_mv


def best_move(state, depth=4, max_time=2.0):
    """Iterative deepening negamax with a wall-clock time limit.

    Searches depth 1 … depth, stopping early if max_time seconds elapse.
    Always returns the result of the deepest *fully-completed* iteration.
    """
    global _tt
    _tt = {}   # clear TT for each new root search
    deadline = time.monotonic() + max_time
    result = None
    for d in range(1, depth + 1):
        _, mv = negamax(state, d, -math.inf, math.inf, state.turn, deadline)
        if mv is not None:
            result = mv          # keep best fully-searched depth
        if time.monotonic() > deadline:
            break
    return result
