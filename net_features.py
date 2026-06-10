"""Feature encoding + action indexing for the wallz policy/value net.

CANONICAL form: everything is presented from the side-to-move's (STM) point of
view, as if STM is "player 0" moving toward row 8. For player 1 (whose real goal
is row 0) we mirror rows. One weight set then serves both players, and the value
head means "probability STM wins". This file is the single source of truth for
the encoding; engine_core.cpp mirrors it exactly for inference.

Layout (must match C++):
  INPUT  = 326 floats:
     [0:81]    STM pawn one-hot (9x9 row-major, canonical)
     [81:162]  opponent pawn one-hot
     [162:243] H-wall corners (1.0 at 9*r+c for each placed H wall corner)
     [243:324] V-wall corners
     [324]     STM walls-left / 10
     [325]     opponent walls-left / 10
  POLICY = 209 logits:
     [0:81]    pawn move to canonical cell (9*r + c)
     [81:209]  wall: 81 + orient*64 + r*8 + c   (orient 0=H,1=V; r,c in 0..7)
"""

import numpy as np

N = 9
INPUT_SIZE = 326
POLICY_SIZE = 209
_PAWN = 81
_WALLBASE = 81


def _flip_cell(r):      # mirror a cell row (0..8)
    return 8 - r


def _flip_corner(r):    # mirror a wall-corner row (0..7)
    return 7 - r


def encode(state):
    """State -> canonical float32 input vector of length INPUT_SIZE."""
    stm = state.turn
    opp = 1 - stm
    x = np.zeros(INPUT_SIZE, dtype=np.float32)

    pr, pc = state.pawns[stm]
    orr, oc = state.pawns[opp]
    if stm == 1:
        pr, orr = _flip_cell(pr), _flip_cell(orr)
    x[pr * N + pc] = 1.0
    x[_PAWN + orr * N + oc] = 1.0

    for (r, c) in state.h_walls:
        rr = r if stm == 0 else _flip_corner(r)
        x[162 + rr * N + c] = 1.0
    for (r, c) in state.v_walls:
        rr = r if stm == 0 else _flip_corner(r)
        x[243 + rr * N + c] = 1.0

    x[324] = state.walls_left[stm] / 10.0
    x[325] = state.walls_left[opp] / 10.0
    return x


def move_to_index(move, turn):
    """Real move tuple -> canonical policy index."""
    if move[0] == "move":
        r, c = move[1]
        if turn == 1:
            r = _flip_cell(r)
        return r * N + c
    _, orient, r, c = move
    if turn == 1:
        r = _flip_corner(r)
    o = 0 if orient == "H" else 1
    return _WALLBASE + o * 64 + r * 8 + c


def index_to_move(idx, turn):
    """Canonical policy index -> real move tuple."""
    if idx < _PAWN:
        r, c = divmod(idx, N)
        if turn == 1:
            r = _flip_cell(r)
        return ("move", (r, c))
    j = idx - _WALLBASE
    o = j // 64
    r, c = divmod(j % 64, 8)
    if turn == 1:
        r = _flip_corner(r)
    return ("wall", "H" if o == 0 else "V", r, c)
