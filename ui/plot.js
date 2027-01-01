'use strict';
const finite = Number.isFinite;
function prefix(x, unit) {
  if (!['s', 'V', 'A', 'Hz', 'V/√Hz', 'A/√Hz'].includes(unit) || !x) return [1, unit];
  const e = Math.max(-5, Math.min(3, Math.floor(Math.log10(Math.abs(x)) / 3)));
  return [10 ** (3 * e), ['f', 'p', 'n', 'µ', 'm', '', 'k', 'M', 'G'][e + 5] + unit];
}
function num(x, d = 5) {
  return finite(x) ? Number(x.toPrecision(d)).toString() : '—';
}
function fmt(x, u = '', d = 5) {
  if (x == null) return '—';
  if (typeof x === 'string') return x;
  const [scale, unit] = prefix(x, u);
  return num(x / scale, d) + (unit ? ' ' + unit : '');
}
// A tiny ripple on a large DC bias may round every tick to the same
// number. Label only that case relative to the exact, unpadded minimum.
// Keep the transformed coordinates, readouts, CSV and raw samples absolute.
function ordinate(low, high, count, unit, origin) {
  const span = high - low;
  function ticks(offset) {
    const [scale, suffix] = prefix(Math.max(Math.abs(low - offset), Math.abs(high - offset)), unit);
    const labels = Array.from({ length: count + 1 }, (_, j) =>
      num((high - offset - (span * j) / count) / scale, 5));
    return { labels, unit: suffix, offset };
  }
  const absolute = ticks(0);
  return origin && span > 0 && finite(span) && new Set(absolute.labels).size <= count
    ? ticks(origin) : absolute;
}
function nearest(x, q) {
  const asc = x[0] <= x.at(-1);
  let lo = 0,
    hi = x.length - 1;
  while (lo < hi) {
    let m = (lo + hi) >> 1;
    if (asc ? x[m] < q : x[m] > q) lo = m + 1;
    else hi = m;
  }
  return lo && Math.abs(x[lo - 1] - q) < Math.abs(x[lo] - q) ? lo - 1 : lo;
}
// Keep first, minimum, maximum and last samples of every screen column,
// in time order. Gaps and discontinuities must survive decimation.
function envelope(xs, ys, start, end, pixel) {
  const points = [];
  let first = start,
    min = start,
    max = start,
    prev = null;
  function flush(i) {
    if (first > i) return;
    points.push(first);
    for (const j of [Math.min(min, max), Math.max(min, max)])
      if (j !== points.at(-1) && j !== i) points.push(j);
    if (points.at(-1) !== i) points.push(i);
  }
  for (let i = start; i <= end; i++) {
    const col = Math.floor(pixel(xs[i]));
    if (!finite(ys[i])) {
      flush(i - 1);
      points.push(i);
      prev = null;
      first = i + 1;
      continue;
    }
    if (col !== prev) {
      flush(i - 1);
      first = min = max = i;
      prev = col;
    }
    if (ys[i] < ys[min]) min = i;
    if (ys[i] > ys[max]) max = i;
  }
  flush(end);
  return points;
}
class WavePlot {
  constructor(el, update) {
    this.canvas = el;
    this.update = update;
    this.ctx = el.getContext('2d');
    new ResizeObserver(() => this.paint()).observe(el);
    const x = (e) => e.clientX - el.getBoundingClientRect().left;
    el.onpointerdown = (e) => {
      if (!this.tx) return;
      el.focus();
      el.setPointerCapture(e.pointerId);
      const near = this.marks.map((i) => Math.abs(this.tx(this.v.x[i]) - x(e)));
      const index = near[0] <= near[1] ? 0 : 1;
      const pan = e.shiftKey || e.button === 1;
      if (!pan && near[index] < 10) this.active = index;
      this.drag = { left: x(e), range: this.range.slice(), pan };
      if (!pan) this.mark(this.at(x(e)));
    };
    el.onpointermove = (e) => {
      if (!this.drag) return;
      if (this.drag.pan) {
        const [l, r] = this.drag.range;
        this.setRange(l + Math.round(((r - l) * (this.drag.left - x(e))) / this.w), r - l);
      } else this.mark(this.at(x(e)));
    };
    el.onlostpointercapture =
      el.onpointercancel =
      el.onpointerup =
        () => {
          this.drag = null;
        };
    el.onwheel = (e) => {
      if (this.tx) {
        e.preventDefault();
        this.zoom(e.deltaY < 0 ? 0.7 : 1.45, this.at(x(e)));
      }
    };
    el.onkeydown = (e) => {
      if (!this.v) return;
      if (['ArrowRight', 'ArrowLeft'].includes(e.key)) {
        e.preventDefault();
        this.mark(this.marks[this.active] + (e.key === 'ArrowLeft' ? -1 : 1) * (e.shiftKey ? 10 : 1));
      }
      if (['a', 'b'].includes(e.key.toLowerCase())) {
        this.active = Number(e.key.toLowerCase() === 'b');
        this.paint();
      }
    };
  }
  set(v) {
    this.v = v;
    this.active = 0;
    this.drag = null;
    this.tx = null;
    this.lines = [];
    const n = v.x.length - 1;
    this.marks = [v.peak ?? Math.round(n * 0.22), Math.round(n * 0.65)];
    this.range = [0, n];
  }
  mark(i) {
    this.marks[this.active] = Math.min(this.v.x.length - 1, Math.max(0, i));
    this.paint();
  }
  setRange(start, width) {
    const n = this.v.x.length - 1;
    width = Math.min(n, Math.max(1, width));
    const left = Math.min(n - width, Math.max(0, start));
    this.range = [left, left + width];
    this.paint();
  }
  zoom(f, at) {
    const [lo, hi] = this.range;
    if (at == null) at = Math.max(lo, Math.min(hi, this.marks[this.active]));
    this.setRange(Math.round(at - f * (at - lo)), Math.round(f * (hi - lo)));
  }
  plot(lines, phase) {
    this.lines = lines.map((s) => ({ ...s, y: s.values.map((z) => Results.value(z, phase)) }));
    this.phase = phase;
    this.paint();
  }
  paint() {
    if (!this.v || !this.lines?.length) return;
    const { canvas: el, ctx: g, v } = this;
    const W = el.clientWidth,
      H = el.clientHeight,
      d = devicePixelRatio || 1;
    if (W < 90 || H < 65) return;
    if (el.width !== Math.round(d * W) || el.height !== Math.round(d * H)) {
      el.width = Math.round(d * W);
      el.height = Math.round(d * H);
    }
    g.setTransform(d, 0, 0, d, 0, 0);
    g.clearRect(0, 0, W, H);
    const css = getComputedStyle(el),
      color = (k) => css.getPropertyValue('--' + k).trim();
    const l = 63,
      w = (this.w = W - l - 18);
    const [lo, hi] = this.range;
    const f = (x) => (v.log ? Math.log10(x) : x);
    const x0 = f(v.x[lo]),
      span = f(v.x[hi]) - x0;
    const tx = (this.tx = (x) => (span ? l + (w * (f(x) - x0)) / span : l + w / 2));
    this.at = (px) => {
      const a = x0 + Math.max(0, Math.min(1, (px - l) / w)) * span;
      return nearest(v.x, v.log ? 10 ** a : a);
    };
    let low = Infinity,
      high = -Infinity;
    const include = (y) => {
      if (finite(y)) {
        low = Math.min(low, y);
        high = Math.max(high, y);
      }
    };
    this.lines.forEach((s) => {
      for (let i = lo; i <= hi; i++) include(s.y[i]);
    });
    (v.limits || []).forEach(include);
    if (v.kind === 'logic') {
      include(0);
      include(1);
    }
    if (!finite(low)) low = high = 0;
    if (v.kind === 'spectrum' && ['V', 'A'].includes(this.lines[0].unit)) include(0);
    const origin = low;
    let pad = (high - low) * 0.07 || Math.abs(high) * 0.1 || 1;
    low -= pad;
    high += pad;
    const unit = this.phase ? '°' : this.lines[0].unit;
    const count = v.kind === 'logic' ? 1 : Math.max(2, Math.floor((H - 66) / 64));
    const axis = ordinate(low, high, count, unit, origin);
    const t = axis.offset ? 43 : 28;
    const h = H - t - 38;
    const ty = (y) => t + (h * (high - y)) / (high - low);
    function stroke(x1, y1, x2, y2, c, d = 1) {
      g.lineWidth = d;
      g.strokeStyle = c;
      g.beginPath();
      g.moveTo(x1, y1);
      g.lineTo(x2, y2);
      g.stroke();
    }
    g.font = '11px Menlo, monospace';
    g.fillStyle = color('muted');
    if (axis.offset) {
      g.textAlign = 'left';
      g.fillText(axis.offset + ' ' + unit + ' + Δ', l, 12, w);
    }
    g.textAlign = 'right';
    for (let j = 0; j <= count; j++) {
      const y = v.kind === 'logic' ? ty(1 - j) : t + (h * j) / count;
      stroke(l, y, l + w, y, color('grid'));
      g.fillText(v.kind === 'logic' ? 1 - j : axis.labels[j], l - 9, y + 4, l - 10);
    }
    g.fillText((axis.offset ? 'Δ ' : '') + axis.unit, l - 9, t - 14);
    const steps = Math.min(Math.max(1, hi - lo), Math.max(2, Math.floor(w / 92)));
    for (let j = 0; j <= steps; j++) {
      if (lo === hi && j) break;
      const x = v.kind === 'study' ? Math.round(x0 + (span * j) / steps) : x0 + (span * j) / steps,
        px = lo === hi ? l + w / 2 : tx(v.log ? 10 ** x : x);
      stroke(px, t, px, t + h, color('grid'));
      g.fillStyle = color('muted');
      g.textAlign = j === steps ? 'right' : 'center';
      g.fillText(
        lo === hi && v.kind === 'op' ? 'OP' : fmt(v.log ? 10 ** x : x, v.unit, 4),
        px,
        t + h + 21,
        88,
      );
    }
    g.save();
    g.beginPath();
    g.rect(l - 3, t - 3, w + 6, h + 6);
    g.clip();
    for (const lim of v.limits || []) {
      g.setLineDash([5, 4]);
      stroke(l, ty(lim), l + w, ty(lim), color('danger'));
      g.setLineDash([]);
    }
    for (const s of this.lines) {
      const indices = hi - lo > w * 4 ? envelope(v.x, s.y, lo, hi, tx) : null;
      const c = color(s.color);
      let prev = null;
      g.beginPath();
      g.lineWidth = 1.9;
      g.lineJoin = 'round';
      g.strokeStyle = c;
      g.fillStyle = c;
      const n = indices ? indices.length : hi - lo + 1;
      for (let m = 0; m < n; m++) {
        const i = indices ? indices[m] : lo + m,
          y = s.y[i];
        if (!finite(y)) {
          prev = null;
          continue;
        }
        const x = tx(v.x[i]),
          p = ty(y);
        // With decimation a level may have changed many times between
        // samples. Drawing a held step would invent edge times.
        if (v.kind === 'study' || v.decimated || lo === hi) {
          g.fillStyle = !s.pinned && v.rows?.[i].pass === false ? color('danger') : c;
          const sz = lo === hi ? 7 : v.decimated ? 5 : 3.5;
          g.fillRect(x - sz / 2, p - sz / 2, sz, sz);
        } else if (v.kind === 'spectrum' && unit !== '°') {
          g.moveTo(x, ty(unit.startsWith('dB') ? low : 0));
          g.lineTo(x, p);
        } else if (prev === null) g.moveTo(x, p);
        else {
          if (v.kind === 'logic') g.lineTo(x, ty(prev));
          g.lineTo(x, p);
        }
        prev = y;
      }
      g.stroke();
    }
    g.restore();
    const overlap =
      this.marks.every((j) => j >= lo && j <= hi) &&
      Math.abs(tx(v.x[this.marks[0]]) - tx(v.x[this.marks[1]])) < 15;
    this.marks.forEach((i, k) => {
      if (overlap && this.marks[0] === this.marks[1] && k !== this.active) return;
      if (i < lo || i > hi) return;
      const px = tx(v.x[i]),
        c = color(k ? 'warn' : 'blue');
      g.setLineDash(k === this.active ? [] : [4, 3]);
      stroke(px, t, px, t + h, c, 1.2);
      g.setLineDash([]);
      g.fillStyle = c;
      g.textAlign = 'center';
      if (!overlap || k === this.active) g.fillText(overlap ? 'A/B' : 'AB'[k], px, t - 11);
      for (const s of this.lines) {
        if (!finite(s.y[i])) continue;
        g.beginPath();
        g.fillStyle = color(s.color);
        g.arc(px, ty(s.y[i]), 3.5, 0, Math.PI * 2);
        g.fill();
      }
    });
    this.update(this);
  }
}
