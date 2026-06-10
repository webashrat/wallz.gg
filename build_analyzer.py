"""Build analyzer.html from wa.html: reuse wa.html's exact engine + CSS, but
swap the play-vs-AI UI for a free-analysis UI.

Analyzer differences vs wa.html:
  - Human moves BOTH sides (no fixed human/engine colours); turn alternates.
  - Engine never auto-plays — it only SUGGESTS the best move for the side to
    move, shown blinking gold (auto after each move, or via "Suggest now").
  - Board has coordinate notations (a-i columns, 1-9 rows; a1 top-left) matching
    static/index.html.
Re-run this script if wa.html's engine changes.
"""
import re

src = open("wa.html", encoding="utf-8").read()

style = re.search(r"<style>(.*?)</style>", src, re.S).group(1)
engine = re.search(r'(<script id="enginecode">.*?</script>)', src, re.S).group(1)

EXTRA_CSS = """
/* ── analyzer additions ── */
#boardwrap{display:grid;grid-template-columns:22px auto;grid-template-areas:"rn bd" "sp cl";align-items:start;margin:6px auto 0;}
#rownums{grid-area:rn;display:grid;grid-template-rows:repeat(8,var(--cell) var(--groove)) var(--cell);padding:var(--groove) 0;}
#rownums span{display:flex;align-items:center;justify-content:center;font-size:11px;color:var(--dim);}
#colletters{grid-area:cl;display:grid;grid-template-columns:repeat(8,var(--cell) var(--groove)) var(--cell);padding:0 var(--groove);margin-top:3px;}
#colletters span{display:flex;align-items:center;justify-content:center;font-size:11px;color:var(--dim);}
@keyframes sugblink{0%,100%{opacity:.2}50%{opacity:1}}
.cell.suggest::before{content:"";position:absolute;inset:22%;border-radius:50%;border:3px solid var(--wall);animation:sugblink .8s ease-in-out infinite;}
.wallpiece.suggest{background:var(--wall);opacity:.9;z-index:4;animation:sugblink .8s ease-in-out infinite;}
.wallpiece.preview{background:#9aa3b0;}  /* legal wall placement preview: grey (was green). .preview.bad stays red */
.toggle{display:inline-flex;align-items:center;gap:5px;font-size:13px;color:var(--dim);cursor:pointer;}
#sugbox{margin-top:10px;font-size:13px;color:var(--txt);min-height:18px;text-align:center;}
#sugbox b{color:var(--wall);}
.turnmark.analyzing{color:var(--wall);}
/* black board */
:root{--board:#000;--cellc:#141414;--cellh:#27313d;}
/* placed walls coloured by who placed them: w0 = Blue (player 0), w1 = Red (player 1) */
.wallpiece.w0{background:var(--p0);}
.wallpiece.w1{background:var(--p1);}
#board.flip{transform:rotate(180deg);}
"""

BODY_TOP = """
<h1>QUORIDOR · Analyzer</h1>
<div class="sub">free analysis — move either side · engine suggests the best move (blinking gold) for whoever is to move</div>

<div class="controls">
  <label style="font-size:13px;color:var(--dim)">Engine strength</label>
  <select id="strength">
    <option value="120,3">Fast</option>
    <option value="400,30">Medium</option>
    <option value="1500,30" selected>Strong</option>
    <option value="4000,30">Max</option>
  </select>
  <label class="toggle"><input type="checkbox" id="autosug" checked> Auto-suggest</label>
  <button id="suggest">Suggest now</button>
  <button id="playbest">Play best</button>
  <button id="undo">Undo</button>
  <button id="newgame">New game</button>
  <button id="flip">Flip board</button>
</div>

<div class="statusbar">
  <span class="chip"><span class="dot p0"></span>Blue (bottom): <b id="wl0">10</b> walls</span>
  <span class="turnmark" id="turnmark">Blue to move</span>
  <span class="chip"><span class="dot p1"></span>Red (top): <b id="wl1">10</b> walls</span>
</div>

<div id="boardwrap">
  <div id="rownums"></div>
  <div id="board"></div>
  <div id="colletters"></div>
</div>
<div id="sugbox">Suggestion: <b id="sugtext">—</b></div>
<div id="engineinfo"></div>

<div id="overlay"><div class="box"><div id="overlaymsg"></div><button id="overlaynew">New game</button></div></div>
"""

# UI script: kept deliberately separate from the (verbatim) engine block above.
UI = r"""
<script>
(function () {
  "use strict";
  var COLS = "abcdefghi";
  var G = new Quoridor();
  var moveList = [];
  var gameOver = false;
  var sugMove = -1, sugWallEl = null;
  var autoSuggest = true;
  var flipped = false;

  // ---- notation helpers (a1 = top-left, matches static/index.html) ----
  function cellAlg(cell) { return COLS[cell % 9] + (((cell / 9) | 0) + 1); }
  function wallAlg(m) {
    var type = m < 200 ? 0 : 1, slot = m % 100, r = (slot / 8) | 0, c = slot % 8;
    return (type === 0 ? "H-wall " : "V-wall ") + COLS[c] + (r + 1);
  }
  function moveDesc(m) { return m < 0 ? "—" : (m < 100 ? "move → " + cellAlg(m) : wallAlg(m)); }

  // ---- engine worker (with synchronous fallback) ----
  function makeWorker() {
    try {
      var glue = [
        "var WG=new Quoridor();var WS=new Search(WG);",
        "self.onmessage=function(ev){var d=ev.data;WG.loadState({moves:d.moves});",
        " var r=WS.think(d.timeMs,d.maxDepth);r.token=d.token;self.postMessage(r);};"
      ].join("\n");
      var src = document.getElementById("enginecode").textContent + "\n" + glue;
      return new Worker(URL.createObjectURL(new Blob([src], { type: "text/javascript" })));
    } catch (e) { return null; }
  }
  var worker = makeWorker(), localSearch = null, thinkTok = 0;

  function engineThink(cb) {
    var sel = document.getElementById("strength").value.split(",");
    var timeMs = +sel[0], maxDepth = +sel[1];
    var token = ++thinkTok, finished = false;
    function finish(r) { if (finished) return; finished = true; cb(r); }
    function syncCompute() {
      try {
        if (!localSearch) localSearch = { g: new Quoridor(), s: null };
        localSearch.g.loadState({ moves: moveList });
        if (!localSearch.s) localSearch.s = new Search(localSearch.g);
        var r = localSearch.s.think(timeMs, maxDepth);
        if (token === thinkTok) finish(r);
      } catch (e) { document.getElementById("engineinfo").textContent = "engine error: " + e; }
    }
    function dropWorker() { try { worker.terminate(); } catch (e) {} worker = null; setTimeout(syncCompute, 20); }
    if (worker) {
      var wd = setTimeout(dropWorker, timeMs + 3000);
      worker.onmessage = function (ev) { if (ev.data.token !== token) return; clearTimeout(wd); finish(ev.data); };
      worker.onerror = function () { clearTimeout(wd); dropWorker(); };
      try { worker.postMessage({ moves: moveList.slice(), timeMs: timeMs, maxDepth: maxDepth, token: token }); }
      catch (e) { clearTimeout(wd); dropWorker(); }
    } else setTimeout(syncCompute, 20);
  }

  // ---- board construction (same 17x17 grid as wa.html) ----
  var board = document.getElementById("board");
  var cellEls = [], grooves = [];
  function gridPos(el, row, col, rowSpan, colSpan) {
    el.style.gridRow = row + (rowSpan ? " / span " + rowSpan : "");
    el.style.gridColumn = col + (colSpan ? " / span " + colSpan : "");
  }
  for (var gr = 1; gr <= 17; gr++) for (var gc = 1; gc <= 17; gc++) {
    var isCellRow = gr % 2 === 1, isCellCol = gc % 2 === 1;
    var el = document.createElement("div"); gridPos(el, gr, gc);
    if (isCellRow && isCellCol) {
      el.className = "cell";
      var cell = ((gr - 1) / 2) * 9 + (gc - 1) / 2;
      el.dataset.cell = cell; cellEls[cell] = el;
    } else {
      el.className = "groove";
      if (!isCellRow && isCellCol) { el.dataset.gtype = "h"; el.dataset.gr = (gr - 2) / 2; el.dataset.gc = (gc - 1) / 2; }
      else if (isCellRow && !isCellCol) { el.dataset.gtype = "v"; el.dataset.gr = (gr - 1) / 2; el.dataset.gc = (gc - 2) / 2; }
      else { el.dataset.gtype = "x"; el.dataset.gr = (gr - 2) / 2; el.dataset.gc = (gc - 2) / 2; }
      grooves.push(el);
    }
    board.appendChild(el);
  }
  var pawnEls = [document.createElement("div"), document.createElement("div")];
  pawnEls[0].className = "pawn p0"; pawnEls[1].className = "pawn p1";
  var wallEls = {}, previewEl = null;

  function buildLabels() {
    var rn = document.getElementById("rownums"); rn.innerHTML = "";
    for (var i = 0; i < 9; i++) { var s = document.createElement("span"); s.style.gridRow = (2 * i + 1); s.textContent = flipped ? (9 - i) : (i + 1); rn.appendChild(s); }
    var cl = document.getElementById("colletters"); cl.innerHTML = "";
    for (var c = 0; c < 9; c++) { var s2 = document.createElement("span"); s2.style.gridColumn = (2 * c + 1); s2.textContent = COLS[flipped ? 8 - c : c]; cl.appendChild(s2); }
  }

  function addWallEl(type, slot, preview, bad, suggest) {
    var r = (slot / 8) | 0, c = slot % 8;
    var el = document.createElement("div");
    el.className = "wallpiece" + (preview ? " preview" + (bad ? " bad" : "") : "") + (suggest ? " suggest" : "");
    if (type === 0) gridPos(el, 2 * r + 2, 2 * c + 1, 0, 3);
    else gridPos(el, 2 * r + 1, 2 * c + 2, 3, 0);
    el.style.pointerEvents = "none";
    board.appendChild(el);
    return el;
  }
  function clearPreview() { if (previewEl) { previewEl.remove(); previewEl = null; } }

  // ---- rendering ----
  function render() {
    cellEls[G.pawn[0]].appendChild(pawnEls[0]);
    cellEls[G.pawn[1]].appendChild(pawnEls[1]);
    Object.keys(wallEls).forEach(function (k) { wallEls[k].remove(); delete wallEls[k]; });
    // derive wall ownership from move order (turn alternates each ply, P0 first)
    var wo = {};
    for (var oi = 0; oi < moveList.length; oi++) {
      var om = moveList[oi];
      if (om >= 100) wo[(om < 200 ? "h" : "v") + (om % 100)] = oi % 2;
    }
    for (var s = 0; s < 64; s++) {
      if (G.hw[s]) { var eh = addWallEl(0, s, false); eh.classList.add("w" + (wo["h" + s] || 0)); wallEls["h" + s] = eh; }
      if (G.vw[s]) { var ev2 = addWallEl(1, s, false); ev2.classList.add("w" + (wo["v" + s] || 0)); wallEls["v" + s] = ev2; }
    }
    if (sugWallEl) { sugWallEl.remove(); sugWallEl = null; }
    cellEls.forEach(function (e) { e.classList.remove("hl", "suggest"); });
    if (!gameOver) {
      var buf = new Int16Array(16), n = G.genPawnMoves(buf, 0);
      for (var i = 0; i < n; i++) cellEls[buf[i]].classList.add("hl");
    }
    // suggestion blink (gold) for the side to move
    if (sugMove >= 0 && !gameOver) {
      if (sugMove < 100) cellEls[sugMove].classList.add("suggest");
      else sugWallEl = addWallEl(sugMove < 200 ? 0 : 1, sugMove % 100, false, false, true);
    }
    document.getElementById("wl0").textContent = G.wl[0];
    document.getElementById("wl1").textContent = G.wl[1];
    var tm = document.getElementById("turnmark");
    tm.className = "turnmark";
    if (gameOver) tm.textContent = (G.winner() === 0 ? "Blue" : "Red") + " wins";
    else tm.textContent = (G.turn === 0 ? "Blue" : "Red") + " to move";
    document.getElementById("undo").disabled = moveList.length < 1;
    document.getElementById("playbest").disabled = sugMove < 0;
  }

  function setInfo(r) {
    var t;
    if (r.score > MATE - 200) t = "mate in " + Math.ceil((MATE - r.score) / 2) + " (for side to move)";
    else if (r.score < -(MATE - 200)) t = "mate in " + Math.ceil((MATE + r.score) / 2) + " (against side to move)";
    else t = "eval " + (r.score > 0 ? "+" : "") + (r.score / 100).toFixed(2) + " (side-to-move view)";
    document.getElementById("engineinfo").textContent =
      "depth " + r.depth + " · " + t + " · " + (r.nodes / 1000).toFixed(0) + "k nodes · " + r.ms + " ms";
  }

  // ---- suggestion ----
  var sugToken = 0;
  function requestSuggestion(force) {
    sugMove = -1;
    document.getElementById("sugtext").textContent = "…";
    if ((!autoSuggest && !force) || gameOver) { document.getElementById("sugtext").textContent = "—"; render(); return; }
    var token = ++sugToken;
    document.getElementById("turnmark").classList.add("analyzing");
    engineThink(function (r) {
      if (token !== sugToken) return;
      document.getElementById("turnmark").classList.remove("analyzing");
      var legal = G.legalMoves();
      sugMove = legal.indexOf(r.move) >= 0 ? r.move : (legal.length ? legal[0] : -1);
      document.getElementById("sugtext").textContent = moveDesc(sugMove);
      setInfo(r);
      render();
    });
  }

  // ---- game flow (human controls BOTH sides) ----
  function applyMove(m) {
    G.makeMove(m); moveList.push(m);
    var w = G.winner();
    if (w >= 0) { gameOver = true; showOverlay((w === 0 ? "Blue" : "Red") + " wins."); }
  }
  function humanMove(m) {
    if (gameOver) return;
    if (G.legalMoves().indexOf(m) < 0) return;
    clearPreview(); sugMove = -1;
    applyMove(m); render();
    if (!gameOver) requestSuggestion(false);
  }

  function showOverlay(msg) {
    document.getElementById("overlaymsg").textContent = msg;
    document.getElementById("overlay").style.display = "flex";
  }
  function newGame() {
    sugToken++; thinkTok++;
    G.reset(); moveList = []; gameOver = false; sugMove = -1;
    document.getElementById("overlay").style.display = "none";
    document.getElementById("engineinfo").textContent = "";
    render(); requestSuggestion(false);
  }

  // ---- input: cells (pawn) ----
  board.addEventListener("click", function (ev) {
    var t = ev.target.closest(".cell");
    if (t && t.classList.contains("hl")) humanMove(+t.dataset.cell);
  });

  // ---- input: walls ----
  function slotCandidates(gtype, r, c, ev, el) {
    var rect = el.getBoundingClientRect();
    if (gtype === "h") {
      var frac = (ev.clientX - rect.left) / rect.width;
      if (flipped) frac = 1 - frac;   // 180° view: screen-left is logical-right
      return [0, valid(r, frac < 0.5 ? c - 1 : c), valid(r, frac < 0.5 ? c : c - 1)];
    }
    if (gtype === "v") {
      var fy = (ev.clientY - rect.top) / rect.height;
      if (flipped) fy = 1 - fy;
      return [1, valid(fy < 0.5 ? r - 1 : r, c), valid(fy < 0.5 ? r : r - 1, c)];
    }
    return [0, valid(r, c), null];
    function valid(rr, cc) { return rr >= 0 && rr <= 7 && cc >= 0 && cc <= 7 ? rr * 8 + cc : null; }
  }
  function pickSlot(gtype, r, c, ev, el) {
    if (G.wl[G.turn] <= 0) return null;
    var cand = slotCandidates(gtype, r, c, ev, el), type = cand[0];
    for (var i = 1; i <= 2; i++)
      if (cand[i] !== null && G.wallLegal(type, cand[i])) return { type: type, slot: cand[i], legal: true };
    if (cand[1] !== null && G.wallFits(type, cand[1])) return { type: type, slot: cand[1], legal: false };
    return null;
  }
  board.addEventListener("mousemove", function (ev) {
    var t = ev.target.closest(".groove");
    clearPreview();
    if (!t || gameOver) return;
    var pick = pickSlot(t.dataset.gtype, +t.dataset.gr, +t.dataset.gc, ev, t);
    if (pick) previewEl = addWallEl(pick.type, pick.slot, true, !pick.legal);
  });
  board.addEventListener("mouseleave", clearPreview);
  board.addEventListener("click", function (ev) {
    var t = ev.target.closest(".groove");
    if (!t || gameOver) return;
    var pick = pickSlot(t.dataset.gtype, +t.dataset.gr, +t.dataset.gc, ev, t);
    if (pick && pick.legal) humanMove((pick.type === 0 ? 100 : 200) + pick.slot);
  });

  // ---- controls ----
  document.getElementById("flip").addEventListener("click", function () {
    flipped = !flipped;
    board.classList.toggle("flip", flipped);
    buildLabels();
  });
  document.getElementById("newgame").addEventListener("click", newGame);
  document.getElementById("overlaynew").addEventListener("click", newGame);
  document.getElementById("suggest").addEventListener("click", function () { requestSuggestion(true); });
  document.getElementById("playbest").addEventListener("click", function () { if (sugMove >= 0) humanMove(sugMove); });
  document.getElementById("strength").addEventListener("change", function () { if (autoSuggest) requestSuggestion(false); });
  document.getElementById("autosug").addEventListener("change", function (e) {
    autoSuggest = e.target.checked;
    if (autoSuggest) requestSuggestion(false);
    else { sugMove = -1; document.getElementById("sugtext").textContent = "—"; render(); }
  });
  document.getElementById("undo").addEventListener("click", function () {
    if (moveList.length < 1) return;
    sugToken++; G.unmakeMove(); moveList.pop();
    gameOver = false; document.getElementById("overlay").style.display = "none";
    render(); requestSuggestion(false);
  });

  buildLabels();
  newGame();
})();
</script>
</body>
</html>
"""

HEAD = ('<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<title>Quoridor Analyzer</title>\n<style>' + style + EXTRA_CSS + '</style>\n</head>\n<body>\n')

out = HEAD + BODY_TOP + "\n" + engine + "\n" + UI
open("analyzer.html", "w", encoding="utf-8").write(out)
print("wrote analyzer.html (%d bytes)" % len(out))
