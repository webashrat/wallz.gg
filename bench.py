"""
Strength benchmark harness for the Wallz engine.

Plays color-swapped games from varied openings between two "player functions",
returning win counts. Used to tune evaluation parameters empirically.
"""

import ctypes
import os
import random

import engine
import engine_cpp

FOUND = 1 << 24
_DIR = os.path.dirname(os.path.abspath(__file__))


# ── load a second (baseline) library instance for A/B vs the shipped engine ──
def load_lib(path, has_params):
    lib = ctypes.CDLL(os.path.join(_DIR, path))
    lib.init_engine.restype = None
    lib.get_best_move.restype = ctypes.c_uint32
    base_args = [ctypes.c_int] * 7 + [ctypes.POINTER(ctypes.c_int)] * 2 + [ctypes.c_int] * 2
    if has_params:
        lib.set_eval_params.restype = None
        lib.set_eval_params.argtypes = [ctypes.c_int] * 5
        lib.get_best_move.argtypes = base_args + [ctypes.POINTER(ctypes.c_int), ctypes.c_int]
    else:
        lib.get_best_move.argtypes = base_args  # old signature (no history)
    if hasattr(lib, "get_best_move_mcts"):
        lib.get_best_move_mcts.restype = ctypes.c_uint32
        lib.get_best_move_mcts.argtypes = (
            [ctypes.c_int] * 7 + [ctypes.POINTER(ctypes.c_int)] * 2 + [ctypes.c_int, ctypes.c_int])
        lib.set_mcts_params.restype = None
        lib.set_mcts_params.argtypes = [ctypes.c_double] * 3
    lib.init_engine()
    return lib


def _grids(s):
    hg = (ctypes.c_int * 64)()
    vg = (ctypes.c_int * 64)()
    for (r, c) in s.h_walls:
        if 0 <= r < 8 and 0 <= c < 8:
            hg[r * 8 + c] = 1
    for (r, c) in s.v_walls:
        if 0 <= r < 8 and 0 <= c < 8:
            vg[r * 8 + c] = 1
    return hg, vg


def _decode(e):
    if not (e & FOUND):
        return None
    t = (e >> 10) & 1; o = (e >> 8) & 1; r = (e >> 4) & 0xF; c = e & 0xF
    return ("move", (r, c)) if t == 0 else ("wall", "H" if o == 0 else "V", r, c)


def lib_player(lib, params=None, depth=8, max_time=0.25, use_hist=True):
    """A move-function backed by a C++ lib with optional eval params."""
    def fn(s, hist):
        if params is not None and hasattr(lib, "set_eval_params"):
            lib.set_eval_params(*params)
        hg, vg = _grids(s)
        args = [s.turn, s.pawns[0][0], s.pawns[0][1], s.pawns[1][0], s.pawns[1][1],
                s.walls_left[0], s.walls_left[1], hg, vg, depth, int(max_time * 1000)]
        if "hist" in [a for a in dir(lib)] or True:
            try:
                flat = []
                if use_hist:
                    for st in hist[-10:]:
                        flat += [st.pawns[0][0], st.pawns[0][1],
                                 st.pawns[1][0], st.pawns[1][1], st.turn]
                harr = (ctypes.c_int * len(flat))(*flat) if flat else None
                e = lib.get_best_move(*args, harr, len(hist[-10:]) if use_hist else 0)
            except (TypeError, ctypes.ArgumentError):
                e = lib.get_best_move(*args)  # old signature
        return _decode(e)
    return fn


def mcts_player(lib, max_time=0.5, max_sims=0, cpuct=None, vscale=None, decay=None):
    """Move-function backed by the C++ PUCT MCTS engine."""
    def fn(s, hist):
        if cpuct is not None and hasattr(lib, "set_mcts_params"):
            lib.set_mcts_params(float(cpuct), float(vscale if vscale else -1),
                                float(decay if decay else -1))
        hg, vg = _grids(s)
        e = lib.get_best_move_mcts(
            s.turn, s.pawns[0][0], s.pawns[0][1], s.pawns[1][0], s.pawns[1][1],
            s.walls_left[0], s.walls_left[1], hg, vg,
            int(max_time * 1000), int(max_sims))
        return _decode(e)
    return fn


def funnel_bot(p):
    """Heuristic ~1000-1100 human: race, but drop a wall when it sets the
    opponent back >=2 steps for <=0 cost to itself."""
    def fn(s, hist):
        opp = 1 - p
        my_d = s.dist(p); op_d = s.dist(opp)
        if s.walls_left[p] > 0 and op_d <= my_d + 1:
            best = None; best_net = 1
            for orient in ("H", "V"):
                for r in range(8):
                    for c in range(8):
                        if s._conflict(orient, r, c):
                            continue
                        edges = s._wall_edges(orient, r, c)
                        for e in edges: s.blocked.add(e)
                        od = s.dist(opp); md = s.dist(p)
                        for e in edges: s.blocked.discard(e)
                        if od < 9999 and md < 9999:
                            net = (od - op_d) - (md - my_d)
                            if net > best_net:
                                best_net = net; best = ("wall", orient, r, c)
            if best:
                return best
        # else race: pawn move minimizing my distance
        best_mv = None; best_d = 10**9
        for mv in s.pawn_moves():
            child = s.copy(); child.apply(mv)
            d = child.dist(p)
            if d < best_d:
                best_d = d; best_mv = mv
        return best_mv
    return fn


def barrier_bot(p):
    """Tougher ~human waller: spends walls aggressively to build a barrier
    across the opponent's path while keeping the race close — imitates the
    friend who walled ~10 times early. Walls whenever it has them and isn't
    clearly losing the race and the best wall sets the opponent back >=1 net."""
    def fn(s, hist):
        opp = 1 - p
        my_d = s.dist(p); op_d = s.dist(opp)
        # Wall aggressively while not losing the race; race once walls are gone
        # or we've fallen behind.
        if s.walls_left[p] > 0 and my_d <= op_d + 3:
            best = None; best_net = 0
            for orient in ("H", "V"):
                for r in range(8):
                    for c in range(8):
                        if s._conflict(orient, r, c):
                            continue
                        edges = s._wall_edges(orient, r, c)
                        for e in edges: s.blocked.add(e)
                        od = s.dist(opp); md = s.dist(p)
                        for e in edges: s.blocked.discard(e)
                        if od < 9999 and md < 9999:
                            # weight hurting opponent more than helping self;
                            # mild penalty for walls that slow us at all
                            net = (od - op_d) - 1.3 * (md - my_d)
                            if net > best_net:
                                best_net = net; best = ("wall", orient, r, c)
            # require a real setback, scaled down as our lead shrinks
            if best and best_net >= 1.0:
                return best
        best_mv = None; best_d = 10**9
        for mv in s.pawn_moves():
            child = s.copy(); child.apply(mv)
            d = child.dist(p)
            if d < best_d:
                best_d = d; best_mv = mv
        return best_mv
    return fn


def play(fn0, fn1, seed, opening_plies, max_moves=220):
    random.seed(seed)
    s = engine.State()
    for _ in range(opening_plies):
        m = s.all_legal_moves()
        if not m or s.winner is not None:
            break
        s.apply(random.choice(m))
    if s.winner is not None:
        return None
    fns = {0: fn0, 1: fn1}
    hist = []
    for _ in range(max_moves):
        if s.winner is not None:
            return s.winner
        mv = fns[s.turn](s, hist)
        if mv is None:
            return None
        hist.append(s.copy())
        s.apply(mv)
    return None  # non-terminating


def tournament(make0, make1, seeds, openings=(2, 4, 6, 8), label=""):
    """make0(p)/make1(p) build move-fns for the candidate and opponent. Plays
    both colors per (seed, opening). Returns (cand_wins, opp_wins, nonterm)."""
    cw = ow = nt = 0
    for seed in seeds:
        for op in openings:
            for cand_is in (0, 1):
                f = {cand_is: make0(cand_is), 1 - cand_is: make1(1 - cand_is)}
                w = play(f[0], f[1], seed * 31 + op, op)
                if w is None:
                    nt += 1
                elif w == cand_is:
                    cw += 1
                else:
                    ow += 1
    total = cw + ow + nt
    if label:
        print(f"  {label}: candidate {cw}/{total}  opp {ow}/{total}  nonterm {nt}")
    return cw, ow, nt
