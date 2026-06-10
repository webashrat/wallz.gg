"""
C++ engine bridge for Wallz.

Loads libengine.so (built from engine_core.cpp via `make`) and exposes a
`best_move(state, depth, max_time)` that is drop-in compatible with
engine.best_move — same move-tuple format:

    ("move", (r, c))
    ("wall", "H"|"V", r, c)

If the shared library is missing or fails to load, falls back transparently
to the pure-Python engine, so the app keeps working either way.
"""

import ctypes
import os

import engine as _py  # pure-Python fallback + State class

_LIB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "libengine.so")

_lib = None
USING_CPP = False


def _load():
    global _lib, USING_CPP
    if not os.path.exists(_LIB_PATH):
        return
    try:
        lib = ctypes.CDLL(_LIB_PATH)
        lib.init_engine.restype = None
        lib.init_engine.argtypes = []
        lib.get_best_move.restype = ctypes.c_uint32
        lib.get_best_move.argtypes = [
            ctypes.c_int,                                   # turn
            ctypes.c_int, ctypes.c_int,                     # p0 r,c
            ctypes.c_int, ctypes.c_int,                     # p1 r,c
            ctypes.c_int, ctypes.c_int,                     # walls 0,1
            ctypes.POINTER(ctypes.c_int),                   # hwalls 8x8
            ctypes.POINTER(ctypes.c_int),                   # vwalls 8x8
            ctypes.c_int,                                   # max_depth
            ctypes.c_int,                                   # max_time_ms
            ctypes.POINTER(ctypes.c_int),                   # hist (5 ints each)
            ctypes.c_int,                                   # hist_len
        ]
        if hasattr(lib, "set_eval_params"):
            lib.set_eval_params.restype = None
            lib.set_eval_params.argtypes = [ctypes.c_int] * 5
        if hasattr(lib, "get_best_move_mcts"):
            lib.get_best_move_mcts.restype = ctypes.c_uint32
            lib.get_best_move_mcts.argtypes = (
                [ctypes.c_int] * 7
                + [ctypes.POINTER(ctypes.c_int)] * 2
                + [ctypes.c_int, ctypes.c_int]
            )
            lib.set_mcts_params.restype = None
            lib.set_mcts_params.argtypes = [ctypes.c_double] * 3
        lib.init_engine()
        _lib = lib
        USING_CPP = True
    except Exception:
        _lib = None
        USING_CPP = False


_load()

_FOUND_BIT = 1 << 24


def set_eval_params(k_path=-1, k_wall=-1, wall_min_gain=-1, top_k=-1, robust_w=-1):
    """Tune the C++ evaluation at runtime (-1 = leave unchanged). No-op on fallback."""
    if USING_CPP and hasattr(_lib, "set_eval_params"):
        _lib.set_eval_params(int(k_path), int(k_wall), int(wall_min_gain),
                             int(top_k), int(robust_w))


def _walls_to_grid(wall_set):
    """8x8 row-major flat int grid (0/1) of placed-wall corners."""
    grid = (ctypes.c_int * 64)()
    for (r, c) in wall_set:
        if 0 <= r < 8 and 0 <= c < 8:
            grid[r * 8 + c] = 1
    return grid


def _decode(enc):
    if not (enc & _FOUND_BIT):
        return None
    m_type = (enc >> 10) & 1
    orient = (enc >> 8) & 1
    r = (enc >> 4) & 0xF
    c = enc & 0xF
    if m_type == 0:
        return ("move", (r, c))
    return ("wall", "H" if orient == 0 else "V", r, c)


def _history_to_array(history):
    """Flatten recent positions to [p0r,p0c,p1r,p1c,turn]*n for the engine.

    `history` is an iterable of engine.State objects (most recent positions
    the engine should avoid revisiting). Returns (c_int array, length).
    """
    if not history:
        return None, 0
    flat = []
    for st in history:
        flat += [int(st.pawns[0][0]), int(st.pawns[0][1]),
                 int(st.pawns[1][0]), int(st.pawns[1][1]), int(st.turn)]
    arr = (ctypes.c_int * len(flat))(*flat)
    return arr, len(history)


def best_move(state, depth=4, max_time=2.0, history=None):
    """Drop-in replacement for engine.best_move using the C++ engine.

    `history`: optional list of recent engine.State objects; the engine will
    avoid moving back into any of those positions (prevents shuffle loops and
    forces forward progress). Falls back to the Python engine if the .so isn't
    available.
    """
    if not USING_CPP:
        return _py.best_move(state, depth=depth, max_time=max_time)

    hgrid = _walls_to_grid(state.h_walls)
    vgrid = _walls_to_grid(state.v_walls)
    harr, hlen = _history_to_array(history)

    enc = _lib.get_best_move(
        int(state.turn),
        int(state.pawns[0][0]), int(state.pawns[0][1]),
        int(state.pawns[1][0]), int(state.pawns[1][1]),
        int(state.walls_left[0]), int(state.walls_left[1]),
        hgrid, vgrid,
        int(depth), int(max_time * 1000),
        harr, hlen,
    )
    mv = _decode(enc)

    # Safety net: if the engine returned nothing usable, defer to Python.
    if mv is None:
        return _py.best_move(state, depth=depth, max_time=max_time)
    return mv


def best_move_mcts(state, max_time=1.5, max_sims=0):
    """PUCT Monte-Carlo Tree Search move. max_sims<=0 => run until max_time.
    Falls back to the alpha-beta best_move if MCTS isn't available."""
    if not (USING_CPP and hasattr(_lib, "get_best_move_mcts")):
        return best_move(state, max_time=max_time)
    hgrid = _walls_to_grid(state.h_walls)
    vgrid = _walls_to_grid(state.v_walls)
    enc = _lib.get_best_move_mcts(
        int(state.turn),
        int(state.pawns[0][0]), int(state.pawns[0][1]),
        int(state.pawns[1][0]), int(state.pawns[1][1]),
        int(state.walls_left[0]), int(state.walls_left[1]),
        hgrid, vgrid, int(max_time * 1000), int(max_sims),
    )
    mv = _decode(enc)
    if mv is None:
        return best_move(state, max_time=max_time)
    return mv
