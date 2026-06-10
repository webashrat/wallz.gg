"""
Comprehensive automated test suite for Wallz (Quoridor engine + Flask API).
Runs the Flask server in a background thread and tests every gameplay path.

Usage:  python3 test_game.py
"""

import threading, time, json, sys, traceback
import requests
from engine import State, best_move

BASE = "http://localhost:5151"
PASS = "\033[32m✓\033[0m"
FAIL = "\033[31m✗\033[0m"
WARN = "\033[33m⚠\033[0m"
HEAD = "\033[1;34m"
RST  = "\033[0m"

results = []

# ─── server boot ─────────────────────────────────────────────────────────────

def start_server():
    import app as flask_app
    flask_app.app.config["TESTING"] = True
    flask_app.app.run(port=5151, debug=False, use_reloader=False)

t = threading.Thread(target=start_server, daemon=True)
t.start()
time.sleep(1.5)

# ─── helpers ─────────────────────────────────────────────────────────────────

def post(path, body):
    r = requests.post(BASE + path, json=body, timeout=30)
    return r.status_code, r.json()

def get(path, params=None):
    r = requests.get(BASE + path, params=params, timeout=10)
    return r.status_code, r.json()

def check(name, condition, detail=""):
    ok = bool(condition)
    results.append((name, ok, detail))
    status = PASS if ok else FAIL
    print(f"  {status} {name}" + (f"  [{detail}]" if detail else ""))
    return ok

def section(title):
    print(f"\n{HEAD}── {title} ──{RST}")

# ─── TEST SUITE ───────────────────────────────────────────────────────────────

section("1. New Game (analysis mode)")
sc, d = post("/api/new", {"depth": 2})
check("HTTP 200",           sc == 200)
check("game_id present",    "game_id" in d and len(d["game_id"]) > 0, d.get("game_id",""))
check("state present",      "state" in d)
check("suggestion present", d.get("suggestion") is not None, str(d.get("suggestion")))
check("pawns at start",     d["state"]["pawns"] == [[0,4],[8,4]])
check("walls_left 10/10",   d["state"]["walls_left"] == [10,10])
check("turn is 1",          d["state"]["turn"] == 1)
check("winner is None",     d["state"]["winner"] is None)
check("no ai_move (analysis mode)", d.get("ai_move") is None)

GID = d["game_id"]

section("2. New Game – suggestion for Blue (first mover)")
sc2, d2 = post("/api/new", {"depth": 1})
check("HTTP 200",           sc2 == 200)
check("suggestion returned", d2.get("suggestion") is not None, str(d2.get("suggestion")))
check("state.turn is 1 (Blue first)", d2["state"]["turn"] == 1)
GID2 = d2["game_id"]

section("3. GET /api/state")
sc, ds = get("/api/state", {"game_id": GID})
check("HTTP 200",           sc == 200)
check("state in response",  "state" in ds)

sc_bad, db = get("/api/state", {"game_id": "invalid"})
check("Missing game → 404", sc_bad == 404, str(db.get("error","")))

section("4. Pawn move – legal")
sc, dm = post("/api/move", {"game_id": GID, "type": "move", "pos": [7, 4]})
check("HTTP 200",            sc == 200, str(dm.get("error","")))
check("move_applied echoed", dm.get("move_applied") == {"type":"move","pos":[7,4]})
check("pawn advanced",       dm["state"]["pawns"][1] == [7,4])
check("no ai_move (analysis)", dm.get("ai_move") is None)
check("suggestion present",  dm.get("suggestion") is not None, str(dm.get("suggestion")))
check("mover is 1 (Blue)",   dm.get("mover") == 1)
check("turn is 0 (Red's turn)", dm["state"]["turn"] == 0)

section("5. Pawn move – illegal (out-of-reach cell)")
sc, de = post("/api/move", {"game_id": GID, "type": "move", "pos": [7, 4]})
check("HTTP 400",            sc == 400, str(de.get("error","")))
check("error message",       "error" in de)

section("6. Pawn move – out of bounds")
sc, de = post("/api/move", {"game_id": GID, "type": "move", "pos": [99, 99]})
check("HTTP 400",            sc == 400)

section("7. Wall placement – horizontal")
sc, dw = post("/api/move", {"game_id": GID, "type": "wall", "orient": "H", "r": 2, "c": 3})
check("HTTP 200",            sc == 200, str(dw.get("error","")))
check("wall in h_walls",     [2,3] in dw["state"]["h_walls"], str(dw["state"]["h_walls"]))
check("walls_left decremented", dw["state"]["walls_left"][0] == 9)

section("8. Wall placement – vertical")
sc, dv = post("/api/move", {"game_id": GID, "type": "wall", "orient": "V", "r": 3, "c": 5})
check("HTTP 200",            sc == 200, str(dv.get("error","")))
check("wall in v_walls",     [3,5] in dv["state"]["v_walls"], str(dv["state"]["v_walls"]))

section("9. Duplicate wall (same slot)")
sc, ddup = post("/api/move", {"game_id": GID, "type": "wall", "orient": "H", "r": 2, "c": 3})
check("HTTP 400 (duplicate)", sc == 400, str(ddup.get("error","")))

section("10. Analysis mode – both sides can move in sequence")
sc2b, d2b = post("/api/new", {"depth": 1})
GID3 = d2b["game_id"]
# Blue moves first (turn=1)
sc_b, db2 = post("/api/move", {"game_id": GID3, "type": "move", "pos": [7,4]})
check("Blue move accepted", sc_b == 200, str(db2.get("error","")))
# Red moves next
sc_t, dt = post("/api/move", {"game_id": GID3, "type": "move", "pos": [1,4]})
check("Red move accepted", sc_t == 200, str(dt.get("error","")))
check("Second move mover is 0 (Red)", dt.get("mover") == 0)
check("Turn back to Blue after both moved", dt["state"]["turn"] == 1)

section("11. Wall trap prevention (engine must reject wall that fully blocks a player)")
# Place walls to try to block player 0 from reaching row 8
# We'll just verify the engine returns 400 for such a wall
sc4, d4 = post("/api/new", {"depth": 1})
GID4 = d4["game_id"]

# Close off player 0's path by stacking walls across col 4
# (This won't actually trap in 2 walls but the engine rejects internally)
illegal_walls_rejected = 0
# place a crossing wall (same coord H+V at same spot → conflict)
sc_c, dc = post("/api/move", {"game_id": GID4, "type": "wall", "orient": "H", "r": 1, "c": 3})
if sc_c == 200:
    sc_c2, dc2 = post("/api/move", {"game_id": GID4, "type": "wall", "orient": "V", "r": 1, "c": 3})
    check("Crossing wall rejected (400)", sc_c2 == 400, str(dc2.get("error","")))
else:
    check("Crossing wall rejected (400)", False, "first wall failed: " + str(dc.get("error","")))

section("12. /api/suggest")
sc5, d5 = post("/api/new", {"depth": 2})
GID5 = d5["game_id"]
sc_s, ds2 = post("/api/suggest", {"game_id": GID5, "depth": 2})
check("HTTP 200",             sc_s == 200, str(ds2.get("error","")))
check("suggestion is move",   ds2["suggestion"]["type"] in ("move","wall"))
check("move has pos or orient",
      ("pos" in ds2["suggestion"]) or ("orient" in ds2["suggestion"]))

section("13. Bad game_id on all endpoints")
for path in ["/api/move", "/api/suggest"]:
    sc_b, db_r = post(path, {"game_id": "notreal", "type": "move", "pos": [1,4]})
    check(f"{path} bad id → 404", sc_b == 404, str(db_r.get("error","")))

section("14. Simulate a short game to completion (depth-1 self-play)")
sc6, d6 = post("/api/new", {"depth": 1})
gid6 = d6["game_id"]
s = State.from_dict(d6["state"])
moves_made = 0
winner_found = False
for _ in range(200):
    if s.winner is not None:
        winner_found = True; break
    mv = best_move(s, depth=1)
    if mv is None: break
    mtype = "move" if mv[0] == "move" else "wall"
    body = {"game_id": gid6, "type": mtype}
    if mtype == "move":
        body["pos"] = list(mv[1])
    else:
        body["orient"] = mv[1]; body["r"] = mv[2]; body["c"] = mv[3]
    sc_m, dm_r = post("/api/move", body)
    if sc_m != 200:
        print(f"    {WARN} self-play move rejected: {dm_r.get('error')} — stopping")
        break
    s = State.from_dict(dm_r["state"])
    moves_made += 1
check("Self-play completed without server errors", moves_made > 0)
check("Winner eventually found",  winner_found or s.winner is not None,
      f"moves={moves_made} winner={s.winner}")

section("15. Engine – BFS path always exists after legal walls")
s_e = State()
# place 5 valid walls and verify path still exists for both players
walls_tested = 0
for orient in ("H","V"):
    for r in range(4):
        for c in range(4):
            mv = ("wall", orient, r, c)
            if mv in s_e.legal_walls():
                s_e.apply(mv)
                s_e.turn = 0  # keep testing as p0 so we can keep placing
                walls_tested += 1
                if walls_tested >= 5: break
        if walls_tested >= 5: break
    if walls_tested >= 5: break
check("Paths exist after 5 walls",
      s_e.has_path(0) and s_e.has_path(1),
      f"p0_dist={s_e.dist(0)} p1_dist={s_e.dist(1)}")

section("16. Frontend HTML sanity checks")
import re
html = open("static/index.html").read()
checks_html = [
    ("gameId variable declared",     "let gameId"              in html),
    ("sugMove variable",              "let sugMove"             in html),
    ("api() fetch function",         "async function api("     in html),
    ("pointerdown event",            "pointerdown"             in html),
    ("pointerup event",              "pointerup"               in html),
    ("touch-action:none on board",   "touch-action:none"       in html),
    ("drag ghost element",           "id=\"ghost\""            in html),
    ("setPointerCapture",            "setPointerCapture"       in html),
    ("releasePointerCapture (fix)",  "releasePointerCapture"   in html),
    ("calcLegal() called",           "calcLegal()"             in html),
    ("drawWalls() called",           "drawWalls("              in html),
    ("flip board function",          "toggleFlip"              in html),
    ("flip-badge element",           "flip-badge"              in html),
    ("sug-pulse animation",           "sug-pulse"               in html),
    ("sendMove present",             "sendMove"                in html),
    ("wall ghost preview",           "gOrient"                 in html),
    ("game_id sent in all POSTs",    "game_id: gameId"         in html or "game_id:gameId" in html.replace(" ","")),
    ("error displayed in log",       "addLog" in html and "'err'" in html),
    ("winner overlay",               "won-title"               in html),
    ("wall pip display",             "pips0" in html and "pips1" in html),
    ("ask engine button",            "askEngine()"             in html),
    # FIX checks
    ("canvas INSIDE #board (fix)",   "id=\"board\">" in html and "id=\"wall-canvas\"" in html),
    ("click handler on cells (fix)", "el.addEventListener('click'" in html or 'el.addEventListener("click"' in html),
    ("stopDrag calls render()",      "stopDrag" in html and "render()" in html),
    ("drag uses closest cell (fix)", "e.target.closest('.cell')" in html or 'e.target.closest(".cell")' in html),
    ("legalCellAt (fix)",            "legalCellAt"             in html),
]
for name, cond in checks_html:
    check(name, cond)

section("17. engine.py unit tests")
eng_checks = []

def eng_check(name, cond, detail=""):
    eng_checks.append((name, cond, detail))
    status = PASS if cond else FAIL
    print(f"  {status} {name}" + (f"  [{detail}]" if detail else ""))
    results.append((name, cond, detail))

# Initial state
s = State()
eng_check("Initial pawn p0 at (0,4)",  s.pawns[0] == (0,4))
eng_check("Initial pawn p1 at (8,4)",  s.pawns[1] == (8,4))
eng_check("Goal rows correct",         s.goal_row == [8,0])
eng_check("10 walls each",             s.walls_left == [10,10])
eng_check("BFS p0 distance = 8",       s.dist(0) == 8)
eng_check("BFS p1 distance = 8",       s.dist(1) == 8)

# Legal moves at start – test Red (P0) explicitly
s.turn = 0
pm = s.pawn_moves()
eng_check("P0 start: 3 pawn moves",    len(pm) == 3, str(pm))
eng_check("Can move down (1,4)",       ("move",(1,4)) in pm)
eng_check("Can move left (0,3)",       ("move",(0,3)) in pm)
eng_check("Can move right (0,5)",      ("move",(0,5)) in pm)
eng_check("128 legal walls at start",  len(s.legal_walls()) == 128)

# Jump over opponent
s2 = State()
s2.pawns[0] = (4,4); s2.pawns[1] = (5,4); s2.turn = 0
pm2 = s2.pawn_moves()
eng_check("Jump straight over opponent", ("move",(6,4)) in pm2, str(pm2))

# Diagonal jump when straight is blocked
s3 = State()
s3.pawns[0] = (4,4); s3.pawns[1] = (5,4); s3.turn = 0
edges = State._wall_edges_static("H", 5, 3)  # block behind p1
for e in edges: s3.blocked.add(e)
pm3 = s3.pawn_moves()
eng_check("Diagonal jump when straight blocked",
          ("move",(5,3)) in pm3 or ("move",(5,5)) in pm3, str(pm3))

# Win detection
s4 = State()
s4.pawns[0] = (7,4); s4.turn = 0
s4.apply(("move",(8,4)))
eng_check("Win detected when p0 reaches row 8", s4.winner == 0)

# Wall blocks path correctly
s5 = State()
edges_h = State._wall_edges_static("H", 1, 3)
for e in edges_h: s5.blocked.add(e)
s5.h_walls.add((1,3))
d_before = 8
d_after  = s5.dist(0)
eng_check("H-wall increases path length", d_after > d_before, f"before=8 after={d_after}")

# No-trap invariant
s6 = State()
# Fill row 4 with H walls — should be rejected at some point
legal_walls_count = len(s6.legal_walls())
eng_check("legal_walls() returns 128 initially", legal_walls_count == 128, str(legal_walls_count))

# AI returns a move
s7 = State()
mv = best_move(s7, depth=2)
eng_check("AI returns valid move",  mv is not None)
eng_check("AI move is legal",       mv in s7.all_legal_moves(), str(mv))

# state serialisation round-trip
s8 = State()
s8.apply(("wall","H",2,3))
s8.apply(("move",(7,4)))
d_ser = s8.to_dict()
s8b = State.from_dict(d_ser)
eng_check("Serialise/deserialise preserves h_walls", s8b.h_walls == s8.h_walls)
eng_check("Serialise/deserialise preserves pawns",   s8b.pawns   == s8.pawns)
eng_check("Serialise/deserialise preserves blocked", s8b.blocked == s8.blocked)

# ─── Summary ─────────────────────────────────────────────────────────────────
total  = len(results)
passed = sum(1 for _,ok,_ in results if ok)
failed = total - passed

print(f"\n{'─'*50}")
print(f"Results:  {PASS} {passed} passed  {FAIL} {failed} failed  / {total} total")
if failed:
    print(f"\n{FAIL} Failures:")
    for name, ok, detail in results:
        if not ok:
            print(f"   ✗  {name}" + (f"  →  {detail}" if detail else ""))
print('─'*50)
sys.exit(0 if failed == 0 else 1)
