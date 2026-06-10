// engine_core.cpp — C++ Quoridor engine, a faithful port of engine.py
//
// Board: 9x9, rows/cols 0..8.
//   Player 0 starts (0,4), goal row 8.
//   Player 1 starts (8,4), goal row 0.
//   10 walls each.
//
// Wall semantics (identical to engine.py):
//   H wall at (r,c): blocks edges (r,c)-(r+1,c) and (r,c+1)-(r+1,c+1)
//   V wall at (r,c): blocks edges (r,c)-(r,c+1) and (r+1,c)-(r+1,c+1)
//   r,c in 0..7
//
// Edge-block arrays:
//   hb[r][c]  true => vertical move between (r,c) and (r+1,c) blocked   (r:0..7, c:0..8)
//   vb[r][c]  true => horizontal move between (r,c) and (r,c+1) blocked (r:0..8, c:0..7)

#include <cstdint>
#include <cstring>
#include <cstdio>
#include <chrono>
#include <cmath>
#include <vector>
#include <algorithm>
#include <random>

using namespace std;

static const int N = 9;
static const int INF = 1000000;
static const int WIN = 100000;

// ───────────────────────── Tunable evaluation config ─────────────────────────
// Set from Python via set_eval_params() so we can sweep without recompiling.
struct EvalCfg {
    // Defaults tuned empirically (see bench.py). Wall economy (k_wall=3,
    // min_gain=2) is free and slightly stronger. Robustness (rob5) is the key
    // anti-funnel term: vs a barrier-building waller (the strategy that beats
    // us) it lifts win rate 62% -> 75%. It was wrongly dismissed earlier when
    // tested only against a weak opponent; against a real waller it clearly
    // pays, even though it costs some search depth.
    int k_path      = 10;   // weight on (opp_dist - my_dist)
    int k_wall      = 3;    // weight on (my_walls - opp_walls)  (wall economy)
    int wall_min_gain = 1;  // candidate walls must net >= this many steps.
                            // MUST stay 1 (not 2): the decisive endgame wall
                            // that flips race parity often nets only +1 step
                            // (the opponent reroutes around all but one tempo).
                            // top_k still caps branching, so this is ~free.
    int top_k       = 12;   // max candidate walls considered per node
    int robust_w    = 5;    // weight on path-robustness (anti-funnel); 0 = off
};
static EvalCfg g_cfg;

// ───────────────────────── Move ─────────────────────────
// type: 0 = pawn move, 1 = wall
// for pawn: (r,c) = target cell;  for wall: orient (0=H,1=V), (r,c) = corner
struct Move {
    int type;
    int orient;   // 0=H, 1=V  (pawn: unused, 0)
    int r, c;
};

static inline uint32_t encode_move(const Move& m) {
    // bit24 = found flag (always 1 for a real move)
    return (1u << 24) | ((uint32_t)m.type << 10) | ((uint32_t)m.orient << 8)
         | ((uint32_t)m.r << 4) | (uint32_t)m.c;
}

// ───────────────────────── Zobrist ─────────────────────────
static uint64_t z_pawn[2][9][9];
static uint64_t z_hwall[8][8];
static uint64_t z_vwall[8][8];
static uint64_t z_turn;

static void init_zobrist_tables() {
    mt19937_64 rng(1337);
    for (int p = 0; p < 2; p++)
        for (int r = 0; r < 9; r++)
            for (int c = 0; c < 9; c++)
                z_pawn[p][r][c] = rng();
    for (int r = 0; r < 8; r++)
        for (int c = 0; c < 8; c++) {
            z_hwall[r][c] = rng();
            z_vwall[r][c] = rng();
        }
    z_turn = rng();
}

// ───────────────────────── State ─────────────────────────
struct State {
    int pawn_r[2], pawn_c[2];
    int goal_row[2];        // {8, 0}
    int walls_left[2];
    int turn;               // 0 or 1
    int winner;             // -1 none, else player

    bool hb[8][9];          // vertical-move blocks
    bool vb[9][8];          // horizontal-move blocks
    bool hwall[8][8];       // placed H walls (corner grid)
    bool vwall[8][8];       // placed V walls

    uint64_t hash;

    void compute_hash() {
        hash = 0;
        hash ^= z_pawn[0][pawn_r[0]][pawn_c[0]];
        hash ^= z_pawn[1][pawn_r[1]][pawn_c[1]];
        for (int r = 0; r < 8; r++)
            for (int c = 0; c < 8; c++) {
                if (hwall[r][c]) hash ^= z_hwall[r][c];
                if (vwall[r][c]) hash ^= z_vwall[r][c];
            }
        if (turn == 1) hash ^= z_turn;
    }
};

// edge_open: can we step from (r,c) to (nr,nc)? assumes they are orthogonal neighbors.
static inline bool edge_open(const State& s, int r, int c, int nr, int nc) {
    if (nr < 0 || nr >= N || nc < 0 || nc >= N) return false;
    if (nr == r - 1)      return !s.hb[r - 1][c];   // up
    if (nr == r + 1)      return !s.hb[r][c];       // down
    if (nc == c - 1)      return !s.vb[r][c - 1];   // left
    if (nc == c + 1)      return !s.vb[r][c];       // right
    return false;
}

static const int DR[4] = {-1, 1, 0, 0};
static const int DC[4] = {0, 0, -1, 1};

// ───────────────────────── BFS distance ─────────────────────────
// Shortest path length for `player`, or INF if blocked.
static int dist(const State& s, int player) {
    int sr = s.pawn_r[player], sc = s.pawn_c[player];
    int goal = s.goal_row[player];
    if (sr == goal) return 0;

    static thread_local int d[N][N];
    for (int i = 0; i < N; i++)
        for (int j = 0; j < N; j++) d[i][j] = -1;

    // simple array queue
    int qr[81], qc[81], head = 0, tail = 0;
    qr[tail] = sr; qc[tail] = sc; tail++;
    d[sr][sc] = 0;

    while (head < tail) {
        int r = qr[head], c = qc[head]; head++;
        int cur = d[r][c];
        for (int k = 0; k < 4; k++) {
            int nr = r + DR[k], nc = c + DC[k];
            if (!edge_open(s, r, c, nr, nc)) continue;
            if (d[nr][nc] != -1) continue;
            if (nr == goal) return cur + 1;
            d[nr][nc] = cur + 1;
            qr[tail] = nr; qc[tail] = nc; tail++;
        }
    }
    return INF;
}

static inline bool has_path(const State& s, int player) {
    return dist(s, player) < INF;
}

// ───────────────────────── Pawn moves ─────────────────────────
static void pawn_moves(const State& s, vector<Move>& out) {
    int t = s.turn;
    int r = s.pawn_r[t], c = s.pawn_c[t];
    int orr = s.pawn_r[1 - t], oc = s.pawn_c[1 - t];

    for (int k = 0; k < 4; k++) {
        int nr = r + DR[k], nc = c + DC[k];
        if (!edge_open(s, r, c, nr, nc)) continue;
        if (nr != orr || nc != oc) {
            out.push_back({0, 0, nr, nc});
        } else {
            // opponent in the way: try straight jump
            int sr = nr + DR[k], sc2 = nc + DC[k];
            if (edge_open(s, nr, nc, sr, sc2)) {
                out.push_back({0, 0, sr, sc2});
            } else {
                // diagonal side-steps
                int p[2][2];
                if (DR[k] != 0) { p[0][0]=0; p[0][1]=-1; p[1][0]=0; p[1][1]=1; }
                else            { p[0][0]=-1;p[0][1]=0;  p[1][0]=1; p[1][1]=0; }
                for (int i = 0; i < 2; i++) {
                    int dr2 = nr + p[i][0], dc2 = nc + p[i][1];
                    if (edge_open(s, nr, nc, dr2, dc2))
                        out.push_back({0, 0, dr2, dc2});
                }
            }
        }
    }
}

// ───────────────────────── Wall conflict ─────────────────────────
static inline bool wall_conflict(const State& s, int orient, int r, int c) {
    if (orient == 0) { // H
        if (s.hwall[r][c]) return true;
        if (c > 0 && s.hwall[r][c - 1]) return true;
        if (c < 7 && s.hwall[r][c + 1]) return true;
        if (s.vwall[r][c]) return true;   // crossing
    } else {           // V
        if (s.vwall[r][c]) return true;
        if (r > 0 && s.vwall[r - 1][c]) return true;
        if (r < 7 && s.vwall[r + 1][c]) return true;
        if (s.hwall[r][c]) return true;
    }
    return false;
}

// add / remove the two edges a wall severs
static inline void wall_edges_set(State& s, int orient, int r, int c, bool v) {
    if (orient == 0) {            // H
        s.hb[r][c]     = v;
        s.hb[r][c + 1] = v;
    } else {                      // V
        s.vb[r][c]     = v;
        s.vb[r + 1][c] = v;
    }
}

// ───────────────────────── Path fragility (robustness) ─────────────────────
// How much can ONE opponent wall lengthen `player`'s shortest path? Traces one
// shortest path, then tries the walls that sever each step along it. A large
// value means the path runs through a chokepoint the opponent can exploit —
// exactly the "funnel" a strong human sets up. Cheap-ish: ~2*pathlen BFS calls.
static int path_fragility(State& s, int player) {
    int sr = s.pawn_r[player], sc = s.pawn_c[player];
    int goal = s.goal_row[player];
    int base = dist(s, player);
    if (base <= 0 || base >= INF) return 0;

    // BFS from start, recording parent, to recover one shortest path
    static thread_local int par[N][N];
    static thread_local int dd[N][N];
    for (int i = 0; i < N; i++)
        for (int j = 0; j < N; j++) { par[i][j] = -1; dd[i][j] = -1; }
    int qr[81], qc[81], head = 0, tail = 0;
    qr[tail] = sr; qc[tail] = sc; tail++; dd[sr][sc] = 0;
    int gr = -1, gc = -1;
    while (head < tail) {
        int r = qr[head], c = qc[head]; head++;
        if (r == goal) { gr = r; gc = c; break; }
        for (int k = 0; k < 4; k++) {
            int nr = r + DR[k], nc = c + DC[k];
            if (!edge_open(s, r, c, nr, nc) || dd[nr][nc] != -1) continue;
            dd[nr][nc] = dd[r][c] + 1; par[nr][nc] = k; // store dir used to reach
            qr[tail] = nr; qc[tail] = nc; tail++;
        }
    }
    if (gr < 0) return 0;

    // Walk back along the path, test the walls that sever each step.
    int worst = 0;
    int r = gr, c = gc;
    while (!(r == sr && c == sc)) {
        int k = par[r][c];
        int pr = r - DR[k], pc = c - DC[k];   // previous cell on path: pr,pc -> r,c
        // candidate corner walls that block the (pr,pc)<->(r,c) edge
        int cand[2][3]; int ncand = 0;        // {orient, wr, wc}
        if (r == pr) {                         // horizontal step -> V wall
            int wc = (c < pc) ? c : pc;        // left column of the edge
            if (pr - 1 >= 0) { cand[ncand][0]=1; cand[ncand][1]=pr-1; cand[ncand][2]=wc; ncand++; }
            if (pr     <= 7) { cand[ncand][0]=1; cand[ncand][1]=pr;   cand[ncand][2]=wc; ncand++; }
        } else {                               // vertical step -> H wall
            int wr = (r < pr) ? r : pr;        // top row of the edge
            if (pc - 1 >= 0) { cand[ncand][0]=0; cand[ncand][1]=wr; cand[ncand][2]=pc-1; ncand++; }
            if (pc     <= 7) { cand[ncand][0]=0; cand[ncand][1]=wr; cand[ncand][2]=pc;   ncand++; }
        }
        for (int i = 0; i < ncand; i++) {
            int o = cand[i][0], wr = cand[i][1], wc = cand[i][2];
            if (wr < 0 || wr > 7 || wc < 0 || wc > 7) continue;
            if (wall_conflict(s, o, wr, wc)) continue;
            wall_edges_set(s, o, wr, wc, true);
            int nd = dist(s, player);
            wall_edges_set(s, o, wr, wc, false);
            if (nd < INF && nd - base > worst) worst = nd - base;
        }
        r = pr; c = pc;
    }
    return worst;
}

// ───────────────────────── Candidate walls (top-k by net gain) ─────────────
struct ScoredWall { int gain, orient, r, c; };

static void candidate_walls(State& s, int top_k, vector<Move>& out) {
    int t = s.turn;
    if (s.walls_left[t] == 0) return;
    int opp = 1 - t;
    int base_opp = dist(s, opp);
    int base_me  = dist(s, t);

    vector<ScoredWall> scored;
    for (int orient = 0; orient < 2; orient++) {
        for (int r = 0; r < N - 1; r++) {
            for (int c = 0; c < N - 1; c++) {
                if (wall_conflict(s, orient, r, c)) continue;
                wall_edges_set(s, orient, r, c, true);
                int od = dist(s, opp);
                int md = dist(s, t);
                wall_edges_set(s, orient, r, c, false);
                if (od < INF && md < INF) {
                    int gain = (od - base_opp) - (md - base_me);
                    if (gain >= g_cfg.wall_min_gain) scored.push_back({gain, orient, r, c});
                }
            }
        }
    }
    sort(scored.begin(), scored.end(),
         [](const ScoredWall& a, const ScoredWall& b) { return a.gain > b.gain; });
    int n = min((int)scored.size(), top_k);
    for (int i = 0; i < n; i++)
        out.push_back({1, scored[i].orient, scored[i].r, scored[i].c});
}

// ───────────────────────── Ordered moves ─────────────────────────
static void ordered_moves(State& s, vector<Move>& out) {
    pawn_moves(s, out);
    int goal = s.goal_row[s.turn];
    // pawn moves closer to goal first
    sort(out.begin(), out.end(),
         [goal](const Move& a, const Move& b) {
             return abs(a.r - goal) < abs(b.r - goal);
         });
    candidate_walls(s, g_cfg.top_k, out);  // appended after pawn moves, gain-sorted
}

// ───────────────────────── Apply move (incremental, copy-based recursion) ──
static void apply_move(State& s, const Move& m) {
    int t = s.turn;
    if (m.type == 0) {                 // pawn
        s.hash ^= z_pawn[t][s.pawn_r[t]][s.pawn_c[t]];
        s.pawn_r[t] = m.r;
        s.pawn_c[t] = m.c;
        s.hash ^= z_pawn[t][s.pawn_r[t]][s.pawn_c[t]];
        if (m.r == s.goal_row[t]) s.winner = t;
    } else {                           // wall
        wall_edges_set(s, m.orient, m.r, m.c, true);
        if (m.orient == 0) { s.hwall[m.r][m.c] = true; s.hash ^= z_hwall[m.r][m.c]; }
        else               { s.vwall[m.r][m.c] = true; s.hash ^= z_vwall[m.r][m.c]; }
        s.walls_left[t]--;
    }
    s.turn = 1 - t;
    s.hash ^= z_turn;
}

// ───────────────────────── Evaluation ─────────────────────────
// Positive = good for `player`. Mirrors engine.py evaluate(). (A static tempo
// term is deliberately omitted: added equally to every leaf it cancels across
// sibling moves and cannot change the choice — tempo emerges from the search.)
static int evaluate(State& s, int player) {
    if (s.winner == player)      return WIN;
    if (s.winner == 1 - player)  return -WIN;
    int opp = 1 - player;
    int my_d = dist(s, player);
    int op_d = dist(s, opp);

    // Head-on jump tempo. When both pawns share a column with clear, straight,
    // unobstructed runs to their (opposite) goals AND are still approaching each
    // other, they will meet. The pawn whose turn it is at the moment they become
    // adjacent gets to JUMP the other — covering two cells in one move, i.e.
    // saving itself a full move (one tempo). That single tempo decides an
    // otherwise-even race, so it must be in the eval; pure shortest-distance is
    // blind to it and races straight into a lost jump. jump = +1 if `player`
    // will own the jump, -1 if the opponent will, 0 if no clean collision looms.
    int jump = 0;
    if (s.pawn_c[player] == s.pawn_c[opp]
        && my_d == abs(s.goal_row[player] - s.pawn_r[player])
        && op_d == abs(s.goal_row[opp]    - s.pawn_r[opp])
        && (s.pawn_r[opp] - s.pawn_r[player]) *
           (s.goal_row[player] - s.pawn_r[player]) > 0) {   // opp is ahead, will be met
        int gap = abs(s.pawn_r[player] - s.pawn_r[opp]);
        // Each ply shrinks the gap by 1; it hits 1 (adjacency) after gap-1 plies.
        // The mover then is the side-to-move iff (gap-1) is even.
        bool player_at_collision =
            ((gap - 1) % 2 == 0) ? (player == s.turn) : (player != s.turn);
        jump = player_at_collision ? 1 : -1;
    }

    // Exact endgame: with no walls left for EITHER side the game is a pure,
    // deterministic race. Effective move-count = shortest distance minus the
    // move saved by whoever wins the head-on jump. The side to move reaches goal
    // first iff its effective distance is <= the opponent's. Solving this exactly
    // (jump included) means the engine never misplays a won/lost race.
    if (s.walls_left[0] == 0 && s.walls_left[1] == 0) {
        int em = my_d - (jump > 0 ? 1 : 0);
        int eo = op_d - (jump < 0 ? 1 : 0);
        if (player == s.turn)   return (em <= eo) ? (WIN - my_d) : (-WIN + op_d);
        else                    return (eo <= em) ? (-WIN + op_d) : (WIN - my_d);
    }

    int score = (op_d - my_d) * g_cfg.k_path
              + (s.walls_left[player] - s.walls_left[opp]) * g_cfg.k_wall;
    // NOTE: a heuristic head-on-jump tempo term was tried here and dropped — it
    // was ~neutral on strength and caused shuffle/non-terminating games. The
    // real race fix is candidate_walls considering gain>=1 walls (so the
    // parity-flip block, which nets only +1 step, is actually generated); the
    // resulting distance advantage already makes the engine play it. The jump
    // only needs exact handling at the walls-exhausted leaf (the solver above).
    // Robustness: penalise my own funnel-vulnerability, reward the opponent's.
    // Only the side with walls in hand can actually exploit a chokepoint.
    if (g_cfg.robust_w) {
        int my_fragile = (s.walls_left[opp]    > 0) ? path_fragility(s, player) : 0;
        int op_fragile = (s.walls_left[player] > 0) ? path_fragility(s, opp)    : 0;
        score += (op_fragile - my_fragile) * g_cfg.robust_w;
    }
    return score;
}

// ───────────────────────── Transposition table ─────────────────────────
struct TTEntry {
    uint64_t hash;
    int depth;
    int value;
    int flag;        // 0 exact, 1 lower, -1 upper
    uint32_t best;   // encoded move
};
static const int TT_SIZE = (1 << 21);   // ~2M entries
static vector<TTEntry> TT;

// Move-ordering aids: killers (2 per depth) + history heuristic. Better
// ordering => more alpha-beta cutoffs => deeper search in the same time.
static const int MAXPLY = 64;
static int g_killer[MAXPLY][2];     // compact move keys that caused cutoffs
static int g_hist_heur[1024];       // [compact move key] -> cutoff score

static inline int mkey(const Move& m) {
    return (m.type << 9) | (m.orient << 8) | (m.r << 4) | m.c;   // 0..1023
}
static inline int mkey_enc(uint32_t e) {
    return (((e >> 10) & 1) << 9) | (((e >> 8) & 1) << 8)
         | (((e >> 4) & 0xF) << 4) | (e & 0xF);
}
static void reset_move_order() {
    for (int i = 0; i < MAXPLY; i++) { g_killer[i][0] = -1; g_killer[i][1] = -1; }
    memset(g_hist_heur, 0, sizeof(g_hist_heur));
}

// ───────────────────────── Search ─────────────────────────
static chrono::steady_clock::time_point t_start;
static long time_limit_ms = 0;
static bool timed_out = false;
static long node_count = 0;

static bool out_of_time() {
    if ((++node_count & 1023) == 0) {
        auto now = chrono::steady_clock::now();
        long ms = chrono::duration_cast<chrono::milliseconds>(now - t_start).count();
        if (ms > time_limit_ms) timed_out = true;
    }
    return timed_out;
}

// negamax: value is always from the side-to-move perspective (== engine.py).
static int negamax(State& s, int depth, int alpha, int beta, uint32_t& best_out) {
    if (out_of_time()) { best_out = 0; return evaluate(s, s.turn); }
    if (s.winner != -1)  { best_out = 0; return evaluate(s, s.turn); }
    if (depth == 0)      { best_out = 0; return evaluate(s, s.turn); }

    int alpha_orig = alpha;
    uint64_t key = s.hash;
    TTEntry& e = TT[key & (TT_SIZE - 1)];
    uint32_t tt_move = 0;
    if (e.hash == key && e.depth >= depth) {
        tt_move = e.best;
        if (e.flag == 0)                        { best_out = e.best; return e.value; }
        else if (e.flag == 1 && e.value >= beta){ best_out = e.best; return e.value; }
        else if (e.flag == -1 && e.value <= alpha){ best_out = e.best; return e.value; }
    }

    vector<Move> moves;
    moves.reserve(40);
    ordered_moves(s, moves);
    int nm = (int)moves.size();
    if (nm == 0) { best_out = 0; return evaluate(s, s.turn); }
    if (nm > 60) nm = 60;

    // Order: TT move, then killers, then base heuristic order + history nudge.
    int tt_key = tt_move ? mkey_enc(tt_move) : -1;
    int d = depth < MAXPLY ? depth : MAXPLY - 1;
    int idx[60], ord[60];
    for (int i = 0; i < nm; i++) {
        int k = mkey(moves[i]);
        int sc;
        if (k == tt_key)              sc = 1 << 30;
        else if (k == g_killer[d][0]) sc = 1 << 28;
        else if (k == g_killer[d][1]) sc = (1 << 28) - 1;
        else {
            int h = g_hist_heur[k]; if (h > 999) h = 999;
            sc = (nm - i) * 1000 + h;        // keep base order primary
        }
        idx[i] = i; ord[i] = sc;
    }
    std::sort(idx, idx + nm, [&](int a, int b) { return ord[a] > ord[b]; });

    int best_val = -INF;
    uint32_t best_mv = encode_move(moves[idx[0]]);

    for (int ii = 0; ii < nm; ii++) {
        const Move& m = moves[idx[ii]];
        State child = s;                    // copy-then-apply
        apply_move(child, m);
        uint32_t dummy;
        int val;
        if (ii == 0) {                      // PVS: full window on the PV move
            val = -negamax(child, depth - 1, -beta, -alpha, dummy);
        } else {                            // null window probe, re-search if it raises alpha
            val = -negamax(child, depth - 1, -alpha - 1, -alpha, dummy);
            if (!timed_out && val > alpha && val < beta)
                val = -negamax(child, depth - 1, -beta, -alpha, dummy);
        }
        if (timed_out) { best_out = best_mv; return best_val == -INF ? evaluate(s, s.turn) : best_val; }
        if (val > best_val) { best_val = val; best_mv = encode_move(m); }
        if (val > alpha) alpha = val;
        if (alpha >= beta) {                // cutoff: reward this move for next time
            int k = mkey(m);
            if (g_killer[d][0] != k) { g_killer[d][1] = g_killer[d][0]; g_killer[d][0] = k; }
            g_hist_heur[k] += depth * depth;
            break;
        }
    }

    e.hash = key;
    e.depth = depth;
    e.value = best_val;
    e.best = best_mv;
    if (best_val <= alpha_orig)  e.flag = -1;   // upper bound
    else if (best_val >= beta)   e.flag = 1;    // lower bound
    else                         e.flag = 0;    // exact

    best_out = best_mv;
    return best_val;
}

// ───────────────────────── Repetition history ─────────────────────────
// Recent game positions (pawn coords + turn) the engine should avoid
// revisiting. Walls only ever increase, so a position repeats iff pawns and
// turn match within a no-wall-added window — coords + turn fully identify it.
struct HistPos { int p0r, p0c, p1r, p1c, turn; };
static vector<HistPos> g_history;
static const int REPEAT_PENALTY = 18;   // > one path step: breaks horizon plateaus

static bool is_repeat(const State& s) {
    for (const auto& h : g_history)
        if (h.p0r == s.pawn_r[0] && h.p0c == s.pawn_c[0] &&
            h.p1r == s.pawn_r[1] && h.p1c == s.pawn_c[1] &&
            h.turn == s.turn)
            return true;
    return false;
}

// Root search: alpha-beta over root moves, with a penalty for any move that
// returns to a recently-seen position. Guarantees forward progress so the
// engine can't fall into an infinite shuffle.
static uint32_t search_root(State& s, int depth) {
    vector<Move> moves;
    moves.reserve(40);
    ordered_moves(s, moves);
    if (moves.empty()) return 0;

    int alpha = -INF, beta = INF;
    int best_val = -INF;
    uint32_t best_mv = 0;

    for (const auto& m : moves) {
        State child = s;
        apply_move(child, m);
        uint32_t dummy;
        int val = -negamax(child, depth - 1, -beta, -alpha, dummy);
        if (is_repeat(child)) val -= REPEAT_PENALTY;
        if (timed_out) break;
        if (val > best_val) {
            best_val = val;
            best_mv = encode_move(m);
        }
        if (val > alpha) alpha = val;
    }
    return best_mv;
}

// ═══════════════════════════ Policy/Value net ══════════════════════════════
// NNUE-style dense MLP, trained by train_net.py, feeds the MCTS below (priors +
// leaf value). Layout MUST match net_features.py / train_net.py exactly:
//   in(326) -> ReLU Linear(256) -> ReLU Linear(256) -> {policy(209), value(1)}
// Input + action indexing are CANONICAL (from side-to-move's POV, rows mirrored
// for player 1) so one weight set serves both players.
static const int NN_IN = 326, NN_H = 256, NN_POL = 209;
static float W1[NN_H][NN_IN], b1n[NN_H];
static float W2[NN_H][NN_H],  b2n[NN_H];
static float Wp[NN_POL][NN_H], bpn[NN_POL];
static float Wv[NN_H], bvn;
static bool g_net_loaded = false;

// canonical feature encode — mirrors net_features.encode()
static void nn_encode(const State& s, float* x) {
    for (int i = 0; i < NN_IN; i++) x[i] = 0.0f;
    int stm = s.turn, opp = 1 - stm;
    int pr = s.pawn_r[stm], pc = s.pawn_c[stm];
    int orr = s.pawn_r[opp], oc = s.pawn_c[opp];
    if (stm == 1) { pr = 8 - pr; orr = 8 - orr; }
    x[pr * 9 + pc] = 1.0f;
    x[81 + orr * 9 + oc] = 1.0f;
    for (int r = 0; r < 8; r++)
        for (int c = 0; c < 8; c++) {
            int rr = (stm == 0) ? r : 7 - r;
            if (s.hwall[r][c]) x[162 + rr * 9 + c] = 1.0f;
            if (s.vwall[r][c]) x[243 + rr * 9 + c] = 1.0f;
        }
    x[324] = s.walls_left[stm] / 10.0f;
    x[325] = s.walls_left[opp] / 10.0f;
}

// canonical policy index of a move — mirrors net_features.move_to_index()
static int nn_move_index(const Move& m, int turn) {
    if (m.type == 0) {                       // pawn move to (r,c)
        int r = m.r, c = m.c;
        if (turn == 1) r = 8 - r;
        return r * 9 + c;
    }
    int r = m.r, c = m.c;                     // wall
    if (turn == 1) r = 7 - r;
    int o = (m.orient == 0) ? 0 : 1;
    return 81 + o * 64 + r * 8 + c;
}

// forward pass: policy logits (NN_POL) + tanh value, from side-to-move's POV
static void nn_forward(const State& s, float* pol_out, float* val_out) {
    float x[NN_IN]; nn_encode(s, x);
    float h1[NN_H], h2[NN_H];
    for (int j = 0; j < NN_H; j++) {
        float a = b1n[j]; const float* w = W1[j];
        for (int k = 0; k < NN_IN; k++) a += w[k] * x[k];
        h1[j] = a > 0 ? a : 0;
    }
    for (int j = 0; j < NN_H; j++) {
        float a = b2n[j]; const float* w = W2[j];
        for (int k = 0; k < NN_H; k++) a += w[k] * h1[k];
        h2[j] = a > 0 ? a : 0;
    }
    if (pol_out)
        for (int j = 0; j < NN_POL; j++) {
            float a = bpn[j]; const float* w = Wp[j];
            for (int k = 0; k < NN_H; k++) a += w[k] * h2[k];
            pol_out[j] = a;
        }
    float v = bvn;
    for (int k = 0; k < NN_H; k++) v += Wv[k] * h2[k];
    *val_out = tanhf(v);
}

// ═══════════════════════════ MCTS (PUCT) ═══════════════════════════════════
// AlphaZero-shaped search, but the policy prior and leaf value come from our
// hand-crafted heuristics instead of a neural net. Unlike fixed-depth minimax,
// PUCT pours its simulations into the promising lines and follows them far
// deeper — so it can actually watch a wall barrier form many moves ahead.
//
//   prior P(move):  decays with the heuristic move order (ordered_moves)
//   value V(leaf):  tanh(eval / VALUE_SCALE), in (-1, 1), from side-to-move POV
//   selection:      Q + c_puct * P * sqrt(N_parent) / (1 + N_child)
//   backprop:       negamax sign flip each ply

static double  C_PUCT = 1.5;
static double  VALUE_SCALE = 80.0;   // eval units mapped to ~1.0 value
static double  PRIOR_DECAY = 0.85;   // prior weight ratio between ranked moves

struct MctsNode {
    State st;
    Move  move;           // move from parent that created this node (root: unused)
    int   N;
    double W;             // sum of values from st.turn's perspective
    double P;             // prior from parent expansion
    bool  terminal;
    bool  inited;         // children list generated?
    int   next_untried;
    vector<int>    children;
    vector<Move>   untried;
    vector<double> untried_p;
    MctsNode() : N(0), W(0), P(0), terminal(false), inited(false), next_untried(0) {}
};
static vector<MctsNode> pool;

static double heuristic_value(State& st) {
    if (st.winner != -1) return -1.0;            // mover already lost (turn flipped)
    if (g_net_loaded) { float v; nn_forward(st, nullptr, &v); return v; }
    return tanh((double)evaluate(st, st.turn) / VALUE_SCALE);
}

static void mcts_init_node(int idx) {
    pool[idx].inited = true;
    if (pool[idx].st.winner != -1) { pool[idx].terminal = true; return; }
    vector<Move> mv; mv.reserve(40);
    ordered_moves(pool[idx].st, mv);
    int m = (int)mv.size();
    vector<double> pr(m);
    if (g_net_loaded) {
        // priors = softmax of net policy logits over the legal moves
        float pol[NN_POL], v;
        nn_forward(pool[idx].st, pol, &v);
        int turn = pool[idx].st.turn;
        double mx = -1e30;
        for (int i = 0; i < m; i++) {
            double l = pol[nn_move_index(mv[i], turn)];
            pr[i] = l; if (l > mx) mx = l;
        }
        double sum = 0;
        for (int i = 0; i < m; i++) { pr[i] = exp(pr[i] - mx); sum += pr[i]; }
        if (sum <= 0) sum = 1;
        for (int i = 0; i < m; i++) pr[i] /= sum;
    } else {
        double sum = 0;
        for (int i = 0; i < m; i++) { pr[i] = pow(PRIOR_DECAY, i); sum += pr[i]; }
        if (sum <= 0) sum = 1;
        for (int i = 0; i < m; i++) pr[i] /= sum;
    }
    pool[idx].untried   = std::move(mv);
    pool[idx].untried_p = std::move(pr);
}

static int mcts_select(int idx) {
    double best = -1e18; int best_ch = -1;
    double sqrtN = sqrt((double)(pool[idx].N > 0 ? pool[idx].N : 1));
    for (int ci : pool[idx].children) {
        double q = (pool[ci].N > 0) ? -(pool[ci].W / pool[ci].N) : 0.0; // parent POV
        double u = C_PUCT * pool[ci].P * sqrtN / (1.0 + pool[ci].N);
        double sc = q + u;
        if (sc > best) { best = sc; best_ch = ci; }
    }
    return best_ch;
}

// One simulation: select → expand one leaf → evaluate → backprop. pool is
// pre-reserved so push_back never reallocates (indices stay valid regardless).
static void mcts_simulate(int root, int cap) {
    int path[400]; int plen = 0;
    int idx = root;
    while (true) {
        path[plen++] = idx;
        if (!pool[idx].inited) mcts_init_node(idx);
        if (pool[idx].terminal) break;
        if (pool[idx].next_untried < (int)pool[idx].untried.size()) {
            if ((int)pool.size() >= cap) break;          // out of room: treat as leaf
            int k = pool[idx].next_untried++;
            Move m = pool[idx].untried[k];
            double pri = pool[idx].untried_p[k];
            int ci = (int)pool.size();
            pool.push_back(MctsNode());
            pool[ci].st = pool[idx].st;
            apply_move(pool[ci].st, m);
            pool[ci].move = m;
            pool[ci].P = pri;
            pool[idx].children.push_back(ci);
            path[plen++] = ci;
            idx = ci;
            break;                                        // evaluate the new leaf
        }
        int ci = mcts_select(idx);
        if (ci < 0) break;
        idx = ci;
    }
    int leaf = path[plen - 1];
    if (!pool[leaf].inited) mcts_init_node(leaf);
    double v = pool[leaf].terminal ? -1.0 : heuristic_value(pool[leaf].st);
    for (int i = plen - 1; i >= 0; i--) {                 // backprop, flip each ply
        pool[path[i]].N += 1;
        pool[path[i]].W += v;
        v = -v;
    }
}

static uint32_t mcts_search(State& s, int max_time_ms, int max_sims) {
    int cap = (max_sims > 0 ? max_sims : 300000) + 32;
    pool.clear();
    pool.reserve(cap + 4);
    pool.push_back(MctsNode());
    pool[0].st = s;

    t_start = chrono::steady_clock::now();
    int sims = 0;
    while ((int)pool.size() < cap) {
        if (max_sims > 0 && sims >= max_sims) break;
        if ((sims & 255) == 0) {
            auto now = chrono::steady_clock::now();
            long ms = chrono::duration_cast<chrono::milliseconds>(now - t_start).count();
            if (ms > max_time_ms) break;
        }
        mcts_simulate(0, cap);
        sims++;
    }
    // most-visited root child = the robust choice
    int best_ch = -1, best_n = -1;
    for (int ci : pool[0].children)
        if (pool[ci].N > best_n) { best_n = pool[ci].N; best_ch = ci; }
    if (best_ch < 0) return 0;
    return encode_move(pool[best_ch].move);
}

// ───────────────────────── C API ─────────────────────────
extern "C" {

// Load policy/value net weights (raw float32, order per train_net.py). Returns
// 1 on success. Pass null/empty to disable the net (revert to heuristic MCTS).
int load_net(const char* path) {
    g_net_loaded = false;
    if (!path || !path[0]) return 0;
    FILE* f = fopen(path, "rb");
    if (!f) return 0;
    bool ok = true;
    ok &= fread(W1,   sizeof(float), NN_H * NN_IN,  f) == (size_t)(NN_H * NN_IN);
    ok &= fread(b1n,  sizeof(float), NN_H,          f) == (size_t)NN_H;
    ok &= fread(W2,   sizeof(float), NN_H * NN_H,   f) == (size_t)(NN_H * NN_H);
    ok &= fread(b2n,  sizeof(float), NN_H,          f) == (size_t)NN_H;
    ok &= fread(Wp,   sizeof(float), NN_POL * NN_H, f) == (size_t)(NN_POL * NN_H);
    ok &= fread(bpn,  sizeof(float), NN_POL,        f) == (size_t)NN_POL;
    ok &= fread(Wv,   sizeof(float), NN_H,          f) == (size_t)NN_H;
    ok &= fread(&bvn, sizeof(float), 1,             f) == (size_t)1;
    fclose(f);
    g_net_loaded = ok;
    return ok ? 1 : 0;
}

void init_engine() {
    init_zobrist_tables();
    TT.assign(TT_SIZE, TTEntry{0, 0, 0, 0, 0});
    g_cfg = EvalCfg{};   // defaults
    load_net("net_weights.bin");   // best-effort: net-backed MCTS if present
}

// Tune the evaluation without recompiling. Pass -1 to leave a field unchanged.
void set_eval_params(int k_path, int k_wall, int wall_min_gain, int top_k, int robust_w) {
    if (k_path        >= 0) g_cfg.k_path        = k_path;
    if (k_wall        >= 0) g_cfg.k_wall        = k_wall;
    if (wall_min_gain >= 0) g_cfg.wall_min_gain = wall_min_gain;
    if (top_k         >= 0) g_cfg.top_k         = top_k;
    if (robust_w      >= 0) g_cfg.robust_w      = robust_w;
}

// hwalls/vwalls: pointers to 8*8 row-major int grids (0/1), corner (r,c).
// hist: flattened [p0r,p0c,p1r,p1c,turn] * hist_len of recent positions to
//       avoid revisiting (may be null / hist_len 0).
uint32_t get_best_move(
    int turn,
    int p0r, int p0c, int p1r, int p1c,
    int w0, int w1,
    const int* hwalls, const int* vwalls,
    int max_depth, int max_time_ms,
    const int* hist, int hist_len)
{
    State s;
    memset(&s, 0, sizeof(State));
    s.turn = turn;
    s.winner = -1;
    s.pawn_r[0] = p0r; s.pawn_c[0] = p0c;
    s.pawn_r[1] = p1r; s.pawn_c[1] = p1c;
    s.goal_row[0] = 8; s.goal_row[1] = 0;
    s.walls_left[0] = w0; s.walls_left[1] = w1;

    // decode walls into corner grids and edge-block arrays
    for (int r = 0; r < 8; r++) {
        for (int c = 0; c < 8; c++) {
            if (hwalls[r * 8 + c]) {
                s.hwall[r][c] = true;
                wall_edges_set(s, 0, r, c, true);
            }
            if (vwalls[r * 8 + c]) {
                s.vwall[r][c] = true;
                wall_edges_set(s, 1, r, c, true);
            }
        }
    }
    s.compute_hash();

    g_history.clear();
    if (hist && hist_len > 0) {
        g_history.reserve(hist_len);
        for (int i = 0; i < hist_len; i++) {
            const int* h = hist + i * 5;
            g_history.push_back({h[0], h[1], h[2], h[3], h[4]});
        }
    }

    t_start = chrono::steady_clock::now();
    time_limit_ms = max_time_ms;
    timed_out = false;
    node_count = 0;
    reset_move_order();

    uint32_t global_best = 0;
    for (int d = 1; d <= max_depth; d++) {
        uint32_t mv = search_root(s, d);
        if (timed_out) break;
        if (mv) global_best = mv;       // keep deepest fully-completed result
    }
    return global_best;
}

// Build a State from flat args (shared decode for the MCTS entry point).
static State decode_state(int turn, int p0r, int p0c, int p1r, int p1c,
                          int w0, int w1, const int* hwalls, const int* vwalls) {
    State s;
    memset(&s, 0, sizeof(State));
    s.turn = turn; s.winner = -1;
    s.pawn_r[0] = p0r; s.pawn_c[0] = p0c;
    s.pawn_r[1] = p1r; s.pawn_c[1] = p1c;
    s.goal_row[0] = 8; s.goal_row[1] = 0;
    s.walls_left[0] = w0; s.walls_left[1] = w1;
    for (int r = 0; r < 8; r++)
        for (int c = 0; c < 8; c++) {
            if (hwalls[r * 8 + c]) { s.hwall[r][c] = true; wall_edges_set(s, 0, r, c, true); }
            if (vwalls[r * 8 + c]) { s.vwall[r][c] = true; wall_edges_set(s, 1, r, c, true); }
        }
    s.compute_hash();
    return s;
}

// MCTS move. max_sims<=0 means "run until max_time_ms".
uint32_t get_best_move_mcts(
    int turn, int p0r, int p0c, int p1r, int p1c, int w0, int w1,
    const int* hwalls, const int* vwalls, int max_time_ms, int max_sims)
{
    State s = decode_state(turn, p0r, p0c, p1r, p1c, w0, w1, hwalls, vwalls);
    return mcts_search(s, max_time_ms, max_sims);
}

// Run MCTS and export the root children as (encoded move, visit count) pairs —
// the AlphaZero policy target π. Returns the number of children written (<=cap).
// *out_value receives the root value estimate from the side-to-move's POV.
// pool is left populated by mcts_search, so we just read pool[0] afterwards.
int get_mcts_visits(
    int turn, int p0r, int p0c, int p1r, int p1c, int w0, int w1,
    const int* hwalls, const int* vwalls, int max_time_ms, int max_sims,
    uint32_t* out_moves, int* out_visits, int cap, double* out_value)
{
    State s = decode_state(turn, p0r, p0c, p1r, p1c, w0, w1, hwalls, vwalls);
    mcts_search(s, max_time_ms, max_sims);     // populates global `pool`
    int n = 0;
    for (int ci : pool[0].children) {
        if (n >= cap) break;
        out_moves[n]  = encode_move(pool[ci].move);
        out_visits[n] = pool[ci].N;
        n++;
    }
    if (out_value) *out_value = (pool[0].N > 0) ? (pool[0].W / pool[0].N) : 0.0;
    return n;
}

// Raw net forward pass for a position — for parity-testing C++ inference against
// the PyTorch model. pol_out must hold NN_POL (209) floats.
void nn_eval(int turn, int p0r, int p0c, int p1r, int p1c, int w0, int w1,
             const int* hwalls, const int* vwalls, float* pol_out, float* val_out) {
    State s = decode_state(turn, p0r, p0c, p1r, p1c, w0, w1, hwalls, vwalls);
    float v; nn_forward(s, pol_out, &v); *val_out = v;
}

// Tune MCTS constants without recompiling (pass <0 to leave unchanged).
void set_mcts_params(double c_puct, double value_scale, double prior_decay) {
    if (c_puct      >= 0) C_PUCT      = c_puct;
    if (value_scale >= 0) VALUE_SCALE = value_scale;
    if (prior_decay >= 0) PRIOR_DECAY = prior_decay;
}

} // extern "C"
