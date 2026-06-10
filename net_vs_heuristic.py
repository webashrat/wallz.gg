"""Head-to-head: net-backed MCTS vs heuristic-prior MCTS, equal sims, both
colors, varied openings. Tests whether the learned policy/value helps."""
import ctypes
import sys

import bench

SIMS = int(sys.argv[1]) if len(sys.argv) > 1 else 200
SEEDS = list(range(int(sys.argv[2]))) if len(sys.argv) > 2 else list(range(8))

net = bench.load_lib("libengine.so", has_params=True)        # auto-loads net
non = bench.load_lib("libengine_nonet.so", has_params=True)  # copy; net disabled
for L in (net, non):
    L.load_net.restype = ctypes.c_int
    L.load_net.argtypes = [ctypes.c_char_p]
net.load_net(b"net_weights.bin")   # ensure ON
non.load_net(b"")                  # OFF -> heuristic prior + tanh(eval)

mk_net = lambda p: bench.mcts_player(net, max_sims=SIMS, max_time=100.0)   # noqa
mk_non = lambda p: bench.mcts_player(non, max_sims=SIMS, max_time=100.0)   # noqa

print(f"net-MCTS vs heuristic-MCTS  ({SIMS} sims/move, {len(SEEDS)} seeds x 4 openings x 2 colors)")
cw, ow, nt = bench.tournament(mk_net, mk_non, SEEDS, openings=(2, 4, 6, 8), label="")
tot = cw + ow + nt
print(f"\nNET  wins: {cw}/{tot} ({100*cw/tot:.0f}%)")
print(f"HEUR wins: {ow}/{tot} ({100*ow/tot:.0f}%)")
print(f"nonterm  : {nt}/{tot}")
