/*
 * term-tools.js – search and key handling of the integrated terminal.
 *
 * Plain functions without the DOM or xterm.js, so that tests can run them
 * with node (tests/test_terminal_tools.py). index.html uses them as
 * window.TermTools.
 */
(function (root, factory) {
  'use strict';
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  } else {
    root.TermTools = api;
  }
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const MIN_FONT = 8;
  const MAX_FONT = 32;
  const DEFAULT_FONT = 13;

  function clampFont(size) {
    const n = Math.round(Number(size));
    if (!isFinite(n)) return DEFAULT_FONT;
    return Math.max(MIN_FONT, Math.min(MAX_FONT, n));
  }

  /*
   * One terminal line as text, with the cell column of every character.
   * cells: [{chars, width}] as xterm.js reports them; a wide character
   * (CJK) has width 2 and is followed by a cell of width 0.
   */
  function lineFromCells(cells) {
    let text = '';
    const cols = [];
    const widths = [];
    for (let x = 0; x < cells.length; x++) {
      const cell = cells[x];
      if (!cell || cell.width === 0) continue;
      const chars = cell.chars || ' ';
      for (let i = 0; i < chars.length; i++) {
        text += chars[i];
        cols.push(x);
        widths.push(i === chars.length - 1 ? cell.width : 0);
      }
    }
    return { text: text, cols: cols, widths: widths };
  }

  /* Cell column and length (in cells) of the characters [index, index + length). */
  function cellRange(line, index, length) {
    const start = line.cols[index];
    const last = index + length - 1;
    const end = line.cols[last] + Math.max(1, line.widths[last]);
    return { col: start, length: end - start };
  }

  function positions(text, query) {
    const found = [];
    if (!query) return found;
    let i = text.indexOf(query);
    while (i !== -1) {
      found.push(i);
      i = text.indexOf(query, i + 1);
    }
    return found;
  }

  /*
   * The next match of `query` in `lines` (text, top to bottom), ignoring case.
   * from: {row, index} of the current match, or null to start at the bottom
   * (backwards) or the top (forwards). backwards: towards older output.
   * Wraps around; returns {row, index} or null.
   */
  function find(lines, query, from, backwards) {
    const n = lines.length;
    if (!query || !n) return null;
    const q = query.toLowerCase();
    const low = function (row) { return (lines[row] || '').toLowerCase(); };
    if (backwards) {
      const start = from ? from.row : n - 1;
      const limit = from ? from.index : Infinity;
      for (let k = 0; k <= n; k++) {
        const row = ((start - k) % n + n) % n;
        let hits = positions(low(row), q);
        if (k === 0) hits = hits.filter(function (i) { return i < limit; });
        if (k === n) hits = hits.filter(function (i) { return i >= limit; });
        if (hits.length) return { row: row, index: hits[hits.length - 1] };
      }
    } else {
      const start = from ? from.row : 0;
      const limit = from ? from.index : -1;
      for (let k = 0; k <= n; k++) {
        const row = (start + k) % n;
        let hits = positions(low(row), q);
        if (k === 0) hits = hits.filter(function (i) { return i > limit; });
        if (k === n) hits = hits.filter(function (i) { return i <= limit; });
        if (hits.length) return { row: row, index: hits[0] };
      }
    }
    return null;
  }

  function count(lines, query) {
    if (!query) return 0;
    const q = query.toLowerCase();
    let total = 0;
    for (let row = 0; row < lines.length; row++) {
      total += positions((lines[row] || '').toLowerCase(), q).length;
    }
    return total;
  }

  /*
   * What a key press means for the app, or null to give it to the shell.
   * Like Windows Terminal: Ctrl+C copies only while text is selected (else
   * the shell gets Ctrl+C), Ctrl+Shift+C/V always copy and paste. Ctrl+F is
   * left to the shell (bash, less and vim use it); search is Ctrl+Shift+F.
   * AltGr arrives as Ctrl+Alt and is never taken.
   */
  function keyAction(ev, hasSelection) {
    if (!ev || ev.type !== 'keydown' || !ev.ctrlKey || ev.altKey || ev.metaKey) return null;
    const code = ev.code || '';
    const key = ev.key || '';
    if (ev.shiftKey) {
      if (code === 'KeyC') return 'copy';
      if (code === 'KeyV') return 'paste';
      if (code === 'KeyF') return 'search';
    } else {
      if (code === 'KeyC') return hasSelection ? 'copy' : null;
      if (code === 'KeyV') return 'paste';
      if (key === '0' || code === 'Numpad0') return 'zoomReset';
    }
    if (key === '+' || key === '=' || code === 'NumpadAdd') return 'zoomIn';
    if (key === '-' || code === 'NumpadSubtract') return 'zoomOut';
    return null;
  }

  /*
   * Alt+arrow as Ctrl+arrow, so that Alt+Left/Right jump by words in bash as
   * before: xterm.js 5 did this itself on Windows, xterm.js 6 sends the
   * plain Alt sequence (ESC[1;3D), which readline does not know. Only Alt:
   * AltGr (Ctrl+Alt), Shift and the Windows key keep their own sequences.
   */
  const ALT_ARROWS = {
    ArrowLeft: '\x1b[1;5D', ArrowRight: '\x1b[1;5C', ArrowUp: '\x1b[1;5A', ArrowDown: '\x1b[1;5B',
  };
  function altArrow(ev) {
    if (!ev || !ev.altKey || ev.ctrlKey || ev.shiftKey || ev.metaKey) return null;
    return Object.prototype.hasOwnProperty.call(ALT_ARROWS, ev.key) ? ALT_ARROWS[ev.key] : null;
  }

  return {
    MIN_FONT: MIN_FONT,
    MAX_FONT: MAX_FONT,
    DEFAULT_FONT: DEFAULT_FONT,
    clampFont: clampFont,
    lineFromCells: lineFromCells,
    cellRange: cellRange,
    find: find,
    count: count,
    keyAction: keyAction,
    altArrow: altArrow,
  };
}));
