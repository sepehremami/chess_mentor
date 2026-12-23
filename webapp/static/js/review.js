(function () {
  "use strict";

  const dataElement = document.getElementById("review-data");
  if (!dataElement) {
    return;
  }

  const review = JSON.parse(dataElement.textContent);
  const game = review.game || {};
  const moves = review.moves || [];
  const initialFen = review.initial_fen || "";
  const flipped = (game.user_color || "").toLowerCase() === "black";
  const files = "abcdefgh";

  const boardEl = document.getElementById("board");
  const arrowsEl = document.getElementById("arrows");
  const statusEl = document.getElementById("move-status");
  const analysisEl = document.getElementById("analysis-content");
  const moveListEl = document.getElementById("move-list");
  const btnFirst = document.getElementById("btn-first");
  const btnPrev = document.getElementById("btn-prev");
  const btnNext = document.getElementById("btn-next");
  const btnLast = document.getElementById("btn-last");

  const PIECE_GLYPHS = {
    k: "\u265a",
    q: "\u265b",
    r: "\u265c",
    b: "\u265d",
    n: "\u265e",
    p: "\u265f"
  };

  const CLASSIFICATIONS = {
    good: { label: "Good", mark: "\u2713", tone: "good" },
    inaccuracy: { label: "Inaccuracy", mark: "?!", tone: "inaccuracy" },
    mistake: { label: "Mistake", mark: "?", tone: "mistake" },
    blunder: { label: "Blunder", mark: "??", tone: "blunder" },
    missed_mate: { label: "Missed mate", mark: "\u00d7", tone: "mate" },
    allows_mate: { label: "Allows mate", mark: "\u203c", tone: "mate-danger" },
    mate_maintained: { label: "Mate maintained", mark: "=", tone: "mate-neutral" },
    mate_improved: { label: "Mate improved", mark: "\u2191", tone: "good" },
    mate_worse: { label: "Mate worsened", mark: "\u2193", tone: "mate-danger" },
    mate_found: { label: "Mate found", mark: "#", tone: "good" },
    mate_avoided: { label: "Mate avoided", mark: "\u21b7", tone: "mate-neutral" },
    mate_terminal: { label: "Terminal mate", mark: "#", tone: "mate-neutral" },
    unknown: { label: "Unknown", mark: "\u00b7", tone: "neutral" }
  };

  let currentPly = 0;

  function classificationInfo(key) {
    return CLASSIFICATIONS[key] || CLASSIFICATIONS.unknown;
  }

  function displayToSquare(row, col) {
    const fileIndex = flipped ? 7 - col : col;
    const rankIndex = flipped ? row : 7 - row;
    return files[fileIndex] + String(rankIndex + 1);
  }

  function squareToDisplay(square) {
    const fileIndex = square.charCodeAt(0) - 97;
    const rankIndex = parseInt(square[1], 10) - 1;
    return {
      row: flipped ? rankIndex : 7 - rankIndex,
      col: flipped ? 7 - fileIndex : fileIndex
    };
  }

  function parseFen(fen) {
    const placement = (fen || "").split(" ")[0] || "";
    const squares = {};
    let rankIndex = 7;
    let fileIndex = 0;

    for (const char of placement) {
      if (char === "/") {
        rankIndex -= 1;
        fileIndex = 0;
      } else if (char >= "1" && char <= "8") {
        fileIndex += parseInt(char, 10);
      } else {
        if (rankIndex >= 0 && rankIndex <= 7 && fileIndex >= 0 && fileIndex <= 7) {
          squares[files[fileIndex] + String(rankIndex + 1)] = char;
        }
        fileIndex += 1;
      }
    }

    return squares;
  }

  function uciSquares(uci) {
    if (typeof uci !== "string" || !/^[a-h][1-8][a-h][1-8]/.test(uci)) {
      return null;
    }
    return { from: uci.slice(0, 2), to: uci.slice(2, 4) };
  }

  function formatCp(value) {
    if (value === null || value === undefined) {
      return "\u2014";
    }
    const pawns = value / 100;
    const sign = pawns > 0 ? "+" : "";
    return sign + pawns.toFixed(2);
  }

  function formatMate(value) {
    if (value === null || value === undefined) {
      return "\u2014";
    }
    if (value === 0) {
      return "Checkmate";
    }
    if (value > 0) {
      return "Mate in " + value;
    }
    return "Mated in " + Math.abs(value);
  }

  function formatPv(line) {
    if (!Array.isArray(line) || line.length === 0) {
      return "\u2014";
    }
    return line.join(" ");
  }

  function moveLabel(move) {
    const dots = move.side === "white" ? "." : "...";
    return move.move_number + dots + " " + move.san;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function createArrowMarker(defs, id, color) {
    const marker = document.createElementNS("http://www.w3.org/2000/svg", "marker");
    marker.setAttribute("id", id);
    marker.setAttribute("viewBox", "0 0 10 10");
    marker.setAttribute("refX", "8");
    marker.setAttribute("refY", "5");
    marker.setAttribute("markerWidth", "3.4");
    marker.setAttribute("markerHeight", "3.4");
    marker.setAttribute("orient", "auto-start-reverse");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M 0 0 L 10 5 L 0 10 z");
    path.setAttribute("fill", color);
    marker.appendChild(path);
    defs.appendChild(marker);
  }

  function addArrow(fromSquare, toSquare, options) {
    const from = squareToDisplay(fromSquare);
    const to = squareToDisplay(toSquare);
    let x1 = from.col + 0.5;
    let y1 = from.row + 0.5;
    let x2 = to.col + 0.5;
    let y2 = to.row + 0.5;
    const dx = x2 - x1;
    const dy = y2 - y1;
    const length = Math.hypot(dx, dy);
    if (length < 0.01) {
      return;
    }
    const ux = dx / length;
    const uy = dy / length;
    x1 += ux * 0.26;
    y1 += uy * 0.26;
    x2 -= ux * 0.3;
    y2 -= uy * 0.3;

    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.setAttribute("x1", x1.toFixed(3));
    line.setAttribute("y1", y1.toFixed(3));
    line.setAttribute("x2", x2.toFixed(3));
    line.setAttribute("y2", y2.toFixed(3));
    line.setAttribute("stroke", options.color);
    line.setAttribute("stroke-width", "0.11");
    line.setAttribute("stroke-linecap", "round");
    line.setAttribute("marker-end", "url(#" + options.markerId + ")");
    if (options.dashed) {
      line.setAttribute("stroke-dasharray", "0.2 0.14");
    }
    arrowsEl.appendChild(line);
  }

  function drawArrows(playedSquares, bestSquares) {
    arrowsEl.replaceChildren();
    if (!playedSquares && !bestSquares) {
      return;
    }

    const defs = document.createElementNS("http://www.w3.org/2000/svg", "defs");
    if (playedSquares) {
      createArrowMarker(defs, "arrow-played", "#16a34a");
    }
    if (bestSquares) {
      createArrowMarker(defs, "arrow-best", "#2563eb");
    }
    arrowsEl.appendChild(defs);

    if (playedSquares) {
      addArrow(playedSquares.from, playedSquares.to, {
        color: "#16a34a",
        markerId: "arrow-played"
      });
    }
    if (bestSquares) {
      addArrow(bestSquares.from, bestSquares.to, {
        color: "#2563eb",
        markerId: "arrow-best",
        dashed: true
      });
    }
  }

  function renderBoard(fen, playedSquares, bestSquares, classificationTone) {
    const pieces = parseFen(fen);
    const playedSet = new Set(
      playedSquares ? [playedSquares.from, playedSquares.to] : []
    );
    const bestSet = new Set(
      bestSquares ? [bestSquares.from, bestSquares.to] : []
    );
    const alertTones = new Set([
      "inaccuracy",
      "mistake",
      "blunder",
      "mate",
      "mate-danger"
    ]);

    const fragment = document.createDocumentFragment();

    for (let row = 0; row < 8; row += 1) {
      for (let col = 0; col < 8; col += 1) {
        const squareName = displayToSquare(row, col);
        const square = el(
          "div",
          "square " + ((row + col) % 2 === 0 ? "light" : "dark")
        );
        square.dataset.square = squareName;

        if (playedSet.has(squareName)) {
          square.classList.add("sq-played");
          if (alertTones.has(classificationTone)) {
            square.classList.add("sq-alert-" + classificationTone);
          }
        }
        if (bestSet.has(squareName)) {
          square.classList.add("sq-best");
        }

        const piece = pieces[squareName];
        if (piece) {
          const isWhite = piece === piece.toUpperCase();
          const pieceEl = el(
            "span",
            "piece " + (isWhite ? "piece-white" : "piece-black"),
            PIECE_GLYPHS[piece.toLowerCase()] || ""
          );
          pieceEl.setAttribute("aria-hidden", "true");
          square.appendChild(pieceEl);
        }

        if (row === 7) {
          square.appendChild(
            el("span", "coord coord-file", squareName[0])
          );
        }
        if (col === 0) {
          square.appendChild(
            el("span", "coord coord-rank", squareName[1])
          );
        }

        fragment.appendChild(square);
      }
    }

    boardEl.replaceChildren(fragment);
  }

  function appendDetailRow(list, label, value) {
    const row = el("div");
    row.appendChild(el("dt", "", label));
    row.appendChild(el("dd", "", value));
    list.appendChild(row);
  }

  function renderAnalysis(move) {
    analysisEl.replaceChildren();

    if (!move) {
      analysisEl.appendChild(
        el(
          "p",
          "detail-hint",
          "Starting position. Use the navigation controls, click a move in the list, or use the arrow keys to review each move."
        )
      );
      return;
    }

    const analysis = move.analysis;
    const heading = el("div", "detail-heading");
    const title = el("h3", "", moveLabel(move) + " \u00b7 " + move.side);
    heading.appendChild(title);

    if (!analysis) {
      heading.appendChild(
        el("span", "classification-badge tone-neutral", "Opponent move")
      );
      analysisEl.appendChild(heading);
      analysisEl.appendChild(
        el(
          "p",
          "detail-hint",
          "This move was played by your opponent and was not analyzed by Stockfish. Only your moves have engine feedback."
        )
      );
      return;
    }

    const info = classificationInfo(analysis.classification);
    heading.appendChild(
      el(
        "span",
        "classification-badge tone-" + info.tone,
        info.label
      )
    );
    analysisEl.appendChild(heading);

    const sameMove = analysis.best_uci && move.uci && analysis.best_uci === move.uci;
    if (sameMove) {
      analysisEl.appendChild(
        el(
          "p",
          "detail-hint",
          "You played Stockfish's top choice for this position."
        )
      );
    }

    const compare = el("div", "move-compare");

    const playedCard = el("div", "compare-card" + (sameMove ? " is-same" : ""));
    playedCard.appendChild(el("span", "compare-label", "Played move"));
    playedCard.appendChild(el("strong", "", move.san));
    playedCard.appendChild(el("code", "", move.uci || ""));
    compare.appendChild(playedCard);

    const bestCard = el("div", "compare-card is-best");
    bestCard.appendChild(el("span", "compare-label", "Stockfish best"));
    bestCard.appendChild(el("strong", "", analysis.best_move || "\u2014"));
    bestCard.appendChild(el("code", "", analysis.best_uci || ""));
    compare.appendChild(bestCard);

    analysisEl.appendChild(compare);

    const evalSection = el("div", "eval-section");
    evalSection.appendChild(el("h4", "", "Evaluation"));
    const evalList = el("dl", "eval-list");

    const isMateEvaluation =
      analysis.evaluation_type === "mate" ||
      analysis.evaluation_type === "mixed" ||
      (analysis.cp_loss === null &&
        (analysis.best_mate !== null && analysis.best_mate !== undefined ||
          analysis.played_mate !== null && analysis.played_mate !== undefined));

    if (isMateEvaluation) {
      appendDetailRow(
        evalList,
        "Best",
        analysis.best_mate !== null && analysis.best_mate !== undefined
          ? formatMate(analysis.best_mate)
          : formatCp(analysis.best_eval_cp)
      );
      appendDetailRow(
        evalList,
        "Played",
        analysis.played_mate !== null && analysis.played_mate !== undefined
          ? formatMate(analysis.played_mate)
          : formatCp(analysis.played_eval_cp)
      );
      if (analysis.mate_change) {
        appendDetailRow(
          evalList,
          "Mate change",
          analysis.mate_change.charAt(0).toUpperCase() + analysis.mate_change.slice(1)
        );
      }
      if (analysis.loss_type) {
        appendDetailRow(
          evalList,
          "Loss type",
          analysis.loss_type.replace(/_/g, " ")
        );
      }
      evalSection.appendChild(evalList);
      evalSection.appendChild(
        el(
          "p",
          "eval-note",
          "Mate scores are compared directly as mate distances and are never converted into centipawn loss."
        )
      );
    } else {
      appendDetailRow(
        evalList,
        "Centipawn loss",
        analysis.cp_loss !== null && analysis.cp_loss !== undefined
          ? analysis.cp_loss + " cp"
          : "\u2014"
      );
      appendDetailRow(evalList, "Best eval", formatCp(analysis.best_eval_cp));
      appendDetailRow(evalList, "Played eval", formatCp(analysis.played_eval_cp));
      evalSection.appendChild(evalList);
      evalSection.appendChild(
        el(
          "p",
          "eval-note",
          "Evaluations are shown from your perspective in pawns (centipawns / 100). CPL is the centipawn loss for this move."
        )
      );
    }
    analysisEl.appendChild(evalSection);

    const bestPv = el("div", "pv-block");
    bestPv.appendChild(el("h4", "", "Engine principal variation \u00b7 best line"));
    bestPv.appendChild(
      el("div", "pv-line", formatPv(analysis.best_line))
    );
    analysisEl.appendChild(bestPv);

    if (
      Array.isArray(analysis.played_line) &&
      analysis.played_line.length > 0 &&
      formatPv(analysis.played_line) !== formatPv(analysis.best_line)
    ) {
      const playedPv = el("div", "pv-block");
      playedPv.appendChild(el("h4", "", "Line after played move"));
      playedPv.appendChild(
        el("div", "pv-line muted", formatPv(analysis.played_line))
      );
      analysisEl.appendChild(playedPv);
    }
  }

  function renderPosition() {
    const move = currentPly > 0 ? moves[currentPly - 1] : null;
    const fen = move ? move.fen_after : initialFen;
    const playedSquares = move ? uciSquares(move.uci) : null;
    const analysis = move ? move.analysis : null;
    const bestSquaresRaw =
      analysis && analysis.best_uci ? uciSquares(analysis.best_uci) : null;
    const sameMove =
      Boolean(analysis && move && analysis.best_uci && analysis.best_uci === move.uci);
    const bestSquares = sameMove ? null : bestSquaresRaw;

    const classificationTone = analysis
      ? classificationInfo(analysis.classification).tone
      : null;
    renderBoard(fen, playedSquares, bestSquares, classificationTone);
    drawArrows(playedSquares, bestSquares);

    if (!move) {
      statusEl.textContent =
        "Starting position \u00b7 " + moves.length + " moves";
    } else {
      let text = moveLabel(move);
      if (analysis) {
        text += " \u00b7 " + classificationInfo(analysis.classification).label;
      } else {
        text += " \u00b7 opponent move";
      }
      statusEl.textContent = text;
    }

    boardEl.setAttribute(
      "aria-label",
      move
        ? "Chess position after " + moveLabel(move)
        : "Starting chess position"
    );

    renderAnalysis(move);
  }

  function updateControls() {
    btnFirst.disabled = currentPly <= 0;
    btnPrev.disabled = currentPly <= 0;
    btnNext.disabled = currentPly >= moves.length;
    btnLast.disabled = currentPly >= moves.length;

    const buttons = moveListEl.querySelectorAll(".move-btn");
    buttons.forEach(function (button) {
      const ply = parseInt(button.dataset.ply, 10);
      const isCurrent = ply === currentPly;
      button.classList.toggle("is-current", isCurrent);
      if (isCurrent) {
        button.setAttribute("aria-current", "true");
        const scroller = button.closest(".moves-scroll");
        if (scroller) {
          const buttonRect = button.getBoundingClientRect();
          const scrollerRect = scroller.getBoundingClientRect();
          if (
            buttonRect.top < scrollerRect.top ||
            buttonRect.bottom > scrollerRect.bottom
          ) {
            scroller.scrollTop +=
              buttonRect.top - scrollerRect.top - 60;
          }
        }
      } else {
        button.removeAttribute("aria-current");
      }
    });
  }

  function setPly(ply) {
    const clamped = Math.max(0, Math.min(moves.length, ply));
    currentPly = clamped;
    renderPosition();
    updateControls();
  }

  function makeMoveCell(move) {
    const cell = document.createElement("td");
    if (!move) {
      return cell;
    }

    const button = el("button", "move-btn");
    button.type = "button";
    button.dataset.ply = String(move.ply);
    button.title = moveLabel(move);

    button.appendChild(el("span", "move-san", move.san));

    if (move.analysis) {
      const info = classificationInfo(move.analysis.classification);
      button.classList.add("tone-" + info.tone);
      const mark = el("span", "move-mark", info.mark);
      mark.title = info.label;
      button.appendChild(mark);
    }

    button.addEventListener("click", function () {
      setPly(move.ply);
    });

    cell.appendChild(button);
    return cell;
  }

  function buildMoveList() {
    const byNumber = new Map();
    moves.forEach(function (move) {
      if (!byNumber.has(move.move_number)) {
        byNumber.set(move.move_number, {});
      }
      byNumber.get(move.move_number)[move.side] = move;
    });

    const fragment = document.createDocumentFragment();
    Array.from(byNumber.keys())
      .sort(function (a, b) {
        return a - b;
      })
      .forEach(function (number) {
        const pair = byNumber.get(number);
        const row = document.createElement("tr");
        row.appendChild(el("td", "", number));
        row.appendChild(makeMoveCell(pair.white || null));
        row.appendChild(makeMoveCell(pair.black || null));
        fragment.appendChild(row);
      });

    moveListEl.replaceChildren(fragment);
  }

  btnFirst.addEventListener("click", function () {
    setPly(0);
  });
  btnPrev.addEventListener("click", function () {
    setPly(currentPly - 1);
  });
  btnNext.addEventListener("click", function () {
    setPly(currentPly + 1);
  });
  btnLast.addEventListener("click", function () {
    setPly(moves.length);
  });

  document.addEventListener("keydown", function (event) {
    if (event.metaKey || event.ctrlKey || event.altKey) {
      return;
    }
    const target = event.target;
    const tagName = target && target.tagName ? target.tagName.toLowerCase() : "";
    if (tagName === "input" || tagName === "select" || tagName === "textarea") {
      return;
    }

    if (event.key === "ArrowLeft") {
      event.preventDefault();
      setPly(currentPly - 1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      setPly(currentPly + 1);
    } else if (event.key === "Home") {
      event.preventDefault();
      setPly(0);
    } else if (event.key === "End") {
      event.preventDefault();
      setPly(moves.length);
    }
  });

  buildMoveList();
  setPly(0);
})();
