"""Self-play data generation for the wallz policy/value net.

Plays games with the (heuristic-prior) C++ MCTS, recording at each move:
  - the canonical encoded state x            (net input)
  - the visit-count policy target pi          (POLICY_SIZE)
  - the side to move
After the game, each position gets a value target z = +1 if its side-to-move
won, else -1. Saves an .npz with arrays X, P, Z.

Bootstrap iteration 0 uses the hand-crafted MCTS as the teacher; later
iterations can point this at a net-backed MCTS to close the AlphaZero loop.
"""

import ctypes
import os
import sys

import numpy as np

import engine as eng
import net_features as nf

_LIB = ctypes.CDLL(os.path.join(os.path.dirname(os.path.abspath(__file__)), "libengine.so"))
_LIB.init_engine()
_LIB.get_mcts_visits.restype = ctypes.c_int
_LIB.get_mcts_visits.argtypes = (
    [ctypes.c_int] * 7
    + [ctypes.POINTER(ctypes.c_int)] * 2            # hwalls, vwalls
    + [ctypes.c_int, ctypes.c_int]                   # max_time_ms, max_sims
    + [ctypes.POINTER(ctypes.c_uint32),              # out_moves
       ctypes.POINTER(ctypes.c_int),                 # out_visits
       ctypes.c_int,                                 # cap
       ctypes.POINTER(ctypes.c_double)]              # out_value
)

_CAP = 220


def _grids(s):
    hg = (ctypes.c_int * 64)()
    vg = (ctypes.c_int * 64)()
    for (r, c) in s.h_walls:
        hg[r * 8 + c] = 1
    for (r, c) in s.v_walls:
        vg[r * 8 + c] = 1
    return hg, vg


def _decode(enc):
    t = (enc >> 10) & 1
    o = (enc >> 8) & 1
    r = (enc >> 4) & 0xF
    c = enc & 0xF
    return ("move", (r, c)) if t == 0 else ("wall", "H" if o == 0 else "V", r, c)


def mcts_visits(s, max_sims=300, max_time_ms=100000):
    """Return (list[(move, visits)], root_value) for state s."""
    hg, vg = _grids(s)
    out_moves = (ctypes.c_uint32 * _CAP)()
    out_visits = (ctypes.c_int * _CAP)()
    out_value = ctypes.c_double(0.0)
    n = _LIB.get_mcts_visits(
        s.turn, s.pawns[0][0], s.pawns[0][1], s.pawns[1][0], s.pawns[1][1],
        s.walls_left[0], s.walls_left[1], hg, vg, max_time_ms, max_sims,
        out_moves, out_visits, _CAP, ctypes.byref(out_value))
    return [(_decode(out_moves[i]), out_visits[i]) for i in range(n)], out_value.value


def play_game(max_sims=300, temp_moves=12, max_moves=200, rng=None):
    """One self-play game. Returns list of (x, pi, turn) plus final winner."""
    if rng is None:
        rng = np.random.default_rng()
    s = eng.State()
    records = []
    for ply in range(max_moves):
        if s.winner is not None:
            break
        children, _ = mcts_visits(s, max_sims=max_sims)
        if not children:
            break
        moves = [m for m, _ in children]
        visits = np.array([v for _, v in children], dtype=np.float64)
        # policy target over the full action space
        pi = np.zeros(nf.POLICY_SIZE, dtype=np.float32)
        for m, v in zip(moves, visits):
            pi[nf.move_to_index(m, s.turn)] = v
        ssum = pi.sum()
        if ssum > 0:
            pi /= ssum
        records.append((nf.encode(s), pi, s.turn))
        # move selection: sample ∝ visits early (exploration), then argmax
        if ply < temp_moves and visits.sum() > 0:
            probs = visits / visits.sum()
            choice = moves[rng.choice(len(moves), p=probs)]
        else:
            choice = moves[int(visits.argmax())]
        s.apply(choice)
    return records, s.winner


def generate(n_games, max_sims=300, out="selfplay_data.npz", seed=0):
    rng = np.random.default_rng(seed)
    X, P, Z = [], [], []
    for g in range(n_games):
        recs, winner = play_game(max_sims=max_sims, rng=rng)
        if winner is None:
            print(f"  game {g}: non-terminal, skipped")
            continue
        for x, pi, turn in recs:
            X.append(x)
            P.append(pi)
            Z.append(1.0 if turn == winner else -1.0)
        print(f"  game {g}: winner={winner}, {len(recs)} positions "
              f"(total {len(X)})")
    X = np.asarray(X, dtype=np.float32)
    P = np.asarray(P, dtype=np.float32)
    Z = np.asarray(Z, dtype=np.float32)
    np.savez_compressed(out, X=X, P=P, Z=Z)
    print(f"saved {out}: X{X.shape} P{P.shape} Z{Z.shape}")
    return X, P, Z


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    sims = int(sys.argv[2]) if len(sys.argv) > 2 else 300
    out = sys.argv[3] if len(sys.argv) > 3 else "selfplay_data.npz"
    seed = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    print(f"generating {n} games at {sims} sims/move -> {out} (seed {seed})")
    generate(n, max_sims=sims, out=out, seed=seed)
