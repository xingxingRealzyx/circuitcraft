'use strict';
const $ = (id) => document.getElementById(id);
const prefs = window.craftPreferences || { language: 'zh', theme: 'system' };
const t = (zh, en) => (prefs.language === 'en' ? en : zh);
const osTheme = matchMedia('(prefers-color-scheme: dark)');
const examples = [
  ['orion-reset.cir', 'RC 复位', 'RC reset'],
  ['driver.cir', '运放跟随器', 'Op-amp'],
  ['instrumentation.cir', '仪表放大器', 'Instrumentation amp'],
  ['comparator.cir', '迟滞比较器', 'Comparator'],
  ['acquisition.cir', '采样保持', 'Acquisition'],
  ['preamp.cir', '音频噪声', 'Noise'],
  ['trace.json', '选择探针', 'Probes'],
  ['long-trace.json', '长瞬态', 'Long trace'],
  ['adc-quality.json', 'ADC 频谱', 'ADC spectrum'],
  ['two-tone.json', '双音互调', 'Two tones'],
  ['hot-switch.json', '高温开关', 'Hot switch'],
  ['matched-divider.json', '相关容差', 'Correlation'],
  ['divider.json', '混合分频', 'Mixed divider'],
  ['settling.json', '长时反馈', 'Long feedback'],
  ['three-pole.json', '稳定性', 'Stability'],
  ['buck.json', '开关电源', 'Buck converter'],
];
const palette = ['blue', 'good', 'warn', 'violet', 'danger', 'text'];
let seq = 0,
  current = null,
  snapshot = false,
  mode = 'empty',
  error = '',
  filename = 'Untitled.cir',
  dirty = false;
let audit = null;
let original = null,
  report = null,
  frames = [],
  page = 0,
  chosen = 0,
  enabled = new Set(),
  pins = [],
  phase = false,
  overlay = null;
const pending = new Map();
const pageSize = 64;
let signalPage = 0,
  decibel = false,
  removeDC = false;
let savedTime = null;
const diagnostic = (s) => Results.diagnostic(s, prefs.language === 'en');

const plot = new WavePlot($('graph'), readout);
const post = (p) => {
  if (window.ipc) window.ipc.postMessage(JSON.stringify(p));
  else window.webkit.messageHandlers.circuit.postMessage(p);
};
function host(action, args = {}) {
  return new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    post({ action, id, ...args });
  });
}
function el(tag, text, cls) {
  const o = document.createElement(tag);
  if (text != null) o.textContent = text;
  if (cls) o.className = cls;
  return o;
}
function notice(s, fail = false) {
  $('status').textContent = s;
  $('status').title = s;
  $('status').classList.toggle('error', fail);
}
function edited(value) {
  dirty = value;
  $('file').textContent = filename + (dirty ? '  •' : '');
  $('file').title = filename;
  post({ action: 'dirty', value });
}
function appearance() {
  document.documentElement.lang = t('zh-Hans', 'en');
  document.documentElement.toggleAttribute(
    'data-dark',
    prefs.theme === 'dark' || (prefs.theme === 'system' && osTheme.matches),
  );
  document.querySelectorAll('[data-z]').forEach((o) => (o.textContent = t(o.dataset.z, o.dataset.e)));
  $('lang').textContent = t('中', 'EN');
  $('lang').title = t('切换到 English', '切换到中文');
  $('theme').value = prefs.theme;
  $('examples').replaceChildren(
    new Option(t('载入示例', 'Examples'), ''),
    ...examples.map(([n, z, e]) => new Option(t(z, e), n)),
  );
  $('graph').title = t(
    '拖动游标，滚轮缩放，按住 Shift 拖动平移。方向键逐点移动。',
    'Drag cursor, scroll to zoom, Shift-drag to pan. Use arrows for single steps.',
  );
  $('run').title = snapshot
    ? t('在原理图定位选中探针', 'Locate selected probe')
    : t('运行或取消计算', 'Run or cancel');
  refresh();
}
function state(next, msg = '') {
  mode = next;
  error = msg;
  refresh();
}
function refresh() {
  const busy = !!current,
    ready = !!report && mode === 'ready';
  for (const n of ['input', 'open', 'save', 'pin']) $(n).hidden = snapshot;
  document.body.classList.toggle('link', snapshot);
  for (const n of ['open', 'save', 'examples', 'mode', 'matrix']) $(n).disabled = busy;
  $('code').readOnly = busy;
  $('export').disabled = !ready || busy;
  $('run').disabled = busy ? current.kind !== 'run' || current.cancelled : snapshot && !ready;
  $('run').textContent =
    busy && current.kind === 'run'
      ? t('取消', 'Cancel')
      : snapshot
        ? t('定位原理图', 'Locate')
        : t('▶  运行', '▶  Run');
  $('empty').hidden = ready;
  $('view').hidden = $('measures').hidden = !ready;
  $('clear').hidden = !pins.length || !ready;
  $('clear').textContent = t('清除对比', 'Clear');
  $('pin').disabled = !ready || pins.length >= 3 || !!overlay;
  $('pin').textContent = t('固定对比', 'Pin run') + (pins.length ? ' ' + pins.length + '/3' : '');
  $('fft').hidden = true;
  $('tabs').replaceChildren();
  refreshAudit(ready);
  $('info').textContent = '';
  const notes = {
    empty: t('准备计算', 'Ready to simulate'),
    running: t('正在计算…', 'Running…'),
    failed: t('无法计算', 'Calculation failed'),
    cancelled: t('已取消', 'Cancelled'),
    ready: snapshot
      ? t('原理图只读快照', 'Read-only schematic')
      : t('本地求解', 'Local solver') + '  ·  ' + report?.solverVersion + t('  ·  协议 1', '  ·  v1'),
  };
  notice(notes[mode], mode === 'failed');
  if (!ready) {
    plot.v = null;
    plot.tx = null;
    plot.lines = [];
    $('empty').classList.toggle('error', mode === 'failed');
    $('emptyTitle').textContent = notes[mode];
    $('message').textContent =
      (error ? diagnostic(error) : '') ||
      (busy
        ? $('mode').value + '  ·  ' + filename
        : t(
            '打开文件、选择示例或编辑输入后运行。',
            'Open a file, select an example or edit the input and run.',
          ));
    return;
  }
  const view = frames[page];
  frames.forEach((f, i) => {
    const b = el('button', t(...Results.labels[f.kind]));
    b.setAttribute('aria-pressed', i === page && !overlay);
    if (audit?.open && audit.data && !overlay) {
      const state = audit.data.analyses[i].status;
      b.dataset.state = state;
      b.title = b.textContent + ' · ' + Verification.label(state);
      b.setAttribute('aria-label', b.title);
    }
    b.onclick = () => {
      if (overlay && i === page) {
        restoreTime();
        return;
      }
      savedTime = null;
      page = i;
      overlay = null;
      selectFrame();
    };
    $('tabs').append(b);
  });
  if (overlay) {
    const b = el('button', 'FFT');
    b.setAttribute('aria-pressed', 'true');
    $('tabs').append(b);
  }
  const v = overlay || view;
  const titles = {
    tran: t('瞬态波形', 'Transient response'),
    ac: t('交流响应', 'AC response'),
    dc: t('直流扫描', 'DC sweep'),
    study: t('多工况比较', 'Study cases'),
    spectrum: t('信号频谱', 'Spectrum'),
    logic: v.decimated ? t('逻辑 · 抽取样本', 'Logic · sampled') : t('逻辑', 'Logic'),
  };
  $('plotTitle').textContent = titles[v.kind] || t(...Results.labels[v.kind]);
  $('phase').hidden = v.kind !== 'ac';
  $('phase').textContent = phase ? t('相位', 'Phase') : t('幅值', 'Magnitude');
  $('phase').setAttribute('aria-pressed', phase);
  if (!current?.verification) $('run').disabled = busy || (snapshot && !!overlay);
  const matrix = report.matrix || report.check?.matrix || report.source?.matrix;
  $('info').textContent =
    (matrix ? matrix.backend + '  ·  ' + matrix.unknowns + t(' 未知量', ' unknowns') + '    /    ' : '') +
    v.x.length.toLocaleString('en-US') +
    t(' 点', ' pts');
  $('fft').hidden = !overlay && !(v.unit === 's' && v.lines[chosen]?.probe);
  $('fft').textContent = overlay
    ? t('返回波形', 'Back to traces')
    : t('A–B 频谱分析  ·  Hann', 'A–B spectrum  ·  Hann');
  $('fft').disabled = busy;
  const scroll = $('signalList').scrollTop;
  $('signalList').replaceChildren();
  const isFFT = v.kind === 'spectrum' && chosen === 0;
  $('level').hidden = $('dc').hidden = !isFFT;
  $('level').textContent = (decibel ? 'dB' : '') + v.lines[0].unit;
  $('level').setAttribute('aria-pressed', decibel);
  $('level').title = t(
    '幅值以 1 V 或 1 A 峰值为参考。零值留空。',
    'Amplitude referenced to 1 V or 1 A peak. Zero bins are blank.',
  );
  $('dc').textContent = t('去直流', 'No DC');
  $('dc').setAttribute('aria-pressed', removeDC);
  const needle = $('search').value.toLowerCase();
  $('search').placeholder = t('筛选信号', 'Filter signals');
  $('search').setAttribute('aria-label', $('search').placeholder);
  const matches = [];
  const start = signalPage * pageSize;
  v.lines.forEach((s, i) => {
    if (s.name.toLowerCase().includes(needle)) matches.push(i);
  });
  $('matches').textContent = matches.length
    ? start + 1 + '–' + Math.min(start + pageSize, matches.length) + ' / ' + matches.length
    : t('无匹配', 'No match');
  $('previous').hidden = $('next').hidden = matches.length <= pageSize;
  $('previous').disabled = signalPage === 0;
  $('next').disabled = start + pageSize >= matches.length;
  $('previous').setAttribute('aria-label', t('上一页', 'Previous'));
  $('next').setAttribute('aria-label', t('下一页', 'Next'));
  for (const i of matches.slice(start, start + pageSize)) {
    const s = v.lines[i];

    const row = el('div', null, 'signal' + (i === chosen ? ' selected' : ''));
    const check = el('input');
    check.type = 'checkbox';
    check.checked = enabled.has(i);
    const button = el('button');
    button.append(el('span', s.name));
    button.title = s.name + '  [' + s.unit + ']';
    check.setAttribute('aria-label', button.title);
    if (check.checked)
      check.style.accentColor = 'var(--' + palette[[...enabled].indexOf(i) % palette.length] + ')';
    const select = () => {
      if (v.lines[chosen].unit !== s.unit) enabled.clear();
      if (enabled.size >= 12 && !enabled.has(i)) {
        check.checked = false;
        notice(t('同屏最多显示 12 路。', 'Display up to 12 traces at a time.'), true);
        return;
      }
      enabled.add(i);
      chosen = i;
      refresh();
    };
    button.onclick = select;
    check.onchange = () => {
      if (check.checked) return select();
      if (enabled.size > 1) {
        enabled.delete(i);
        if (i === chosen) chosen = enabled.values().next().value;
      }
      refresh();
    };
    row.append(check, button);
    $('signalList').append(row);
  }
  $('signalList').scrollTop = scroll;
  const draw = [...enabled].map((i, n) => ({ ...v.lines[i], color: palette[n % palette.length] }));

  if (!overlay)
    for (const [i, p] of pins.entries()) {
      const active = v.lines[chosen];
      if (Results.comparable(v, active, p)) {
        draw.push({
          ...p,
          name: '#' + (i + 1) + ' · ' + p.name,
          color: ['warn', 'violet', 'danger'][i],
          pinned: true,
        });
      }
    }
  if (pins.length && !overlay && !draw.some((s) => s.pinned))
    notice(
      t('已固定对比。请选择相同信号和坐标轴。', 'Pinned. Select the same signal and axis to compare.'),
    );
  if (isFFT) {
    for (const line of draw) {
      line.values = Results.level(line.values, decibel, removeDC);
      if (decibel) line.unit = 'dB' + line.unit;
    }
  }
  if (plot.v !== v) plot.set(v);
  plot.plot(draw, phase);
}
function selectFrame(index = 0) {
  const v = overlay || frames[page];
  chosen = index;
  signalPage = 0;
  $('signalList').scrollTop = 0;
  $('search').value = '';
  $('measures').scrollTop = 0;
  decibel = v.kind === 'spectrum';
  removeDC = decibel;
  enabled = new Set([index]);
  phase = false;
  if (!index && v.lines[1]?.unit === v.lines[0].unit && ['tran', 'ac', 'mixed'].includes(v.kind))
    enabled.add(1);
  plot.set(v);
  state('ready');
}
function readout(p) {
  const [a, b] = p.marks,
    v = p.v,
    u = v.unit,
    x = v.x;
  $('a').setAttribute('aria-pressed', !p.active);
  $('b').setAttribute('aria-pressed', !!p.active);
  $('values').replaceChildren();
  const scale = prefix(Math.max(Math.abs(x[0]), Math.abs(x.at(-1))), u);
  for (const [i, id] of [a, b].entries()) {
    const input = $(i ? 'xB' : 'xA');
    if (document.activeElement !== input) input.value = num(x[id] / scale[0], 12);
    input.nextElementSibling.textContent = scale[1];
    input.dataset.factor = scale[0];
    input.setAttribute('aria-label', 'AB'[i] + ' / ' + v.header);
  }
  $('delta').textContent = 'Δ  ' + fmt(x[b] - x[a], u, 7);
  for (const s of p.lines) {
    const row = el('tr'),
      unit = phase ? '°' : v.kind === 'logic' ? '' : s.unit;
    const delta = finite(s.y[a]) && finite(s.y[b]) ? s.y[b] - s.y[a] : null;
    for (const value of [s.name, s.y[a], s.y[b], delta]) {
      const cell = el('td', fmt(value, unit));
      cell.title = finite(value) ? (value + ' ' + unit).trim() : cell.textContent;
      row.append(cell);
    }
    row.style.color = 'var(--' + s.color + ')';
    $('values').append(row);
  }
  $('summary').replaceChildren();
  const field = (z, e, value, unit) => {
    if (value == null) return;
    const r = el('div'),
      result = el('strong', fmt(value, unit));
    if (e === 'Cycle repeat')
      result.style.color = value === diagnostic('repeat_ok') ? 'var(--good)' : 'var(--danger)';
    r.append(el('span', t(z, e)), result);
    $('summary').append(r);
  };
  if (v.rows) {
    const i = p.marks[p.active],
      r = v.rows[i];
    field('工况', 'Case', i + 1);
    field('温度', 'Temperature', r.temperature_c, '°C');
    field('结果', 'Result', r.pass == null ? '—' : r.pass ? t('通过', 'Pass') : t('超限', 'Fail'));
    r.values_si.forEach((x, j) => field(v.study.parts[j].reference, v.study.parts[j].reference, x));
  }
  for (const [z, e, k, u] of v.metrics) field(z, e, typeof k === 'string' ? diagnostic(k) : k, u);
  const s = p.lines.find((l) => l.name === v.lines[chosen].name && !l.pinned);
  if (s) {
    const unit = phase ? '°' : v.kind === 'logic' ? '' : s.unit;
    let min = Infinity,
      max = -Infinity,
      rms = 0,
      n = 0;
    for (let i = p.range[0]; i <= p.range[1]; i++)
      if (finite(s.y[i])) {
        min = Math.min(min, s.y[i]);
        max = Math.max(max, s.y[i]);
        rms = Math.hypot(rms, s.y[i]);
        n++;
      }
    if (n && v.kind !== 'study') {
      field('视图最小', 'View min', min, unit);
      field('视图最大', 'View max', max, unit);
      if (!phase && v.unit === 's' && v.kind !== 'logic')
        field('样本 RMS', 'Sample RMS', rms / Math.sqrt(n), unit);
    }
    const activity = v.activity?.[s.name];
    if (activity) {
      field('翻转次数', 'Transitions', activity.transitions);
      field('高电平拍数', 'High ticks', activity.high_ticks);
    }
    const ext = v.extrema?.[s.name];
    if (ext) {
      field('抽取前最小', 'Grid min', ext.min, unit);
      field('抽取前最大', 'Grid max', ext.max, unit);
    }
  }
  for (const warn of v.warnings || [])
    field('提示', 'Note', typeof warn === 'string' ? diagnostic(warn) : JSON.stringify(warn));
}
function refreshAudit(ready) {
  if (audit && audit.source !== report) audit = null;
  const visible = ready && audit && !overlay && !snapshot;
  const active = !!(visible && audit.open);
  $('verify').hidden = !visible;
  $('verify').disabled = !!current && !current.verification;
  $('verify').setAttribute('aria-pressed', active);
  $('verify').title = t('核验当前求解的所有分析', 'Verify all analyses in this run');
  $('audit').hidden = !active;
  $('inspect').classList.toggle('auditing', active);
  if (active) Verification.render(audit, frames[page], page, locateAudit, verifyRun, () => run());
  else $('auditBody').replaceChildren();
}
function locateAudit(index, sample) {
  if (index >= 0) {
    const v = frames[page];
    if (v.lines[chosen].unit !== v.lines[index].unit || enabled.size >= 12) enabled.clear();
    chosen = index;
    enabled.add(index);
    $('search').value = '';
    signalPage = Math.floor(index / pageSize);
  }
  plot.active = 0;
  plot.marks[0] = sample;
  if (sample < plot.range[0] || sample > plot.range[1]) plot.range = [0, plot.v.x.length - 1];
  refresh();
}
async function verifyRun() {
  if (current || !audit || overlay || snapshot || mode !== 'ready') return;
  const job = (current = { kind: 'run', verification: true, cancelled: false });
  const target = audit;
  Object.assign(target, { state: 'running', open: true, message: '', data: null });
  refresh();
  try {
    const answer = await host('run', {
      name: 'verify', text: $('code').value, matrix: $('matrix').value,
    });
    const doc = JSON.parse(answer.text);
    if (target === audit && target.source === report && target.matrix === $('matrix').value &&
        Verification.matches(doc, answer, report, target.digest, frames)) {
      target.state = doc.status;
      target.data = doc;
    } else target.state = 'error';
  } catch (e) {
    target.state = 'error';
    target.message = e.message;
  } finally {
    if (job.cancelled) Object.assign(target, { state: 'cancelled', data: null, message: '' });
    if (current === job) current = null;
    refresh();
  }
}
function toggleAudit() {
  if (!audit) return;
  if (!audit.state) return verifyRun();
  audit.open = !audit.open;
  audit.view = null;
  refresh();
  if (!audit.open) $('verify').focus();
}
$('verify').onclick = $('closeAudit').onclick = toggleAudit;
function accept(data, raw, digest) {
  const views = Results.views(data);
  if (!views.length) throw Error('No signals');
  report = data;
  audit = data.format === 'circuitcraft.result/1' && !snapshot
    ? { source: data, digest, matrix: $('matrix').value, open: false } : null;
  original = raw;
  frames = views;
  page = report.format === 'circuitcraft.result/1' ? views.length - 1 : 0;
  overlay = null;
  selectFrame();
}
async function run(fft = null) {
  if (current) {
    if (current.kind === 'run') {
      current.cancelled = true;
      post({ action: 'cancel' });
      $('run').disabled = true;
      if (current.verification) refreshAudit(true);
    }
    return;
  }
  if (snapshot && !fft) {
    const signal = frames[page].lines[chosen];
    if (!overlay) post({ action: 'focus', name: signal.id, text: signal.probe });
    return;
  }
  const job = (current = { kind: 'run', cancelled: false });
  if (!fft) {
    report = null;
    original = null;
    frames = [];
    overlay = null;
    savedTime = null;
  }
  state('running');
  try {
    const command = fft ? 'spectrum' : $('mode').value;
    const answer = await host('run', {
      text: fft || $('code').value,
      matrix: $('matrix').value,
      name: command,
    });
    if (job.cancelled) throw Error(t('已取消', 'Cancelled'));
    const data = JSON.parse(answer.text);
    if (!Results.verify(command, answer, data))
      throw Error(
        t('结果与当前输入或求解器不符，请重新计算。', 'Mismatched input or solver. Run again.'),
      );
    data.solverVersion = answer.version;
    current = null;
    if (fft) {
      overlay = Results.views(data)[0];
      overlay.raw = answer.text;
      selectFrame();
    } else accept(data, answer.text, answer.resultDigest);
  } catch (e) {
    current = null;
    if (fft) {
      restoreTime();
      notice(diagnostic(e.message), true);
    } else state(job.cancelled ? 'cancelled' : 'failed', e.message);
  }
}
function lines() {
  const tx = $('code'),
    g = $('gutter');
  g.textContent = Array.from(
    { length: Math.min(100000, tx.value.split('\n').length) },
    (_, i) => i + 1,
  ).join('\n');
  g.scrollTop = tx.scrollTop;
}
async function file(action, name = '', text = '') {
  if (current) return;
  current = { kind: action };
  refresh();
  try {
    const r = await host(action, { name, text });
    current = null;
    if (r.status === 'cancel') {
      refresh();
      notice(t('已取消', 'Cancelled'));
      return;
    }
    if (action === 'save') {
      filename = r.name;
      edited(false);
      refresh();
      notice(t('已另存', 'Saved'));
      return;
    }
    if (action === 'export') {
      refresh();
      notice(t('已导出', 'Exported') + ' · ' + r.name);
      return;
    }
    let cmd = 'solve';
    try {
      cmd = Results.guess(r.text);
    } catch {
      cmd = 'trace';
    }
    $('mode').value = cmd;
    filename = r.name;
    $('code').value = r.text;
    $('code').scrollTop = 0;
    lines();
    edited(false);
    report = null;
    original = null;
    frames = [];
    overlay = null;
    savedTime = null;
    state('empty');
    if (action === 'example') await run();
  } catch (err) {
    current = null;
    refresh();
    notice(err.message, true);
  }
}
function frequency() {
  if (overlay) {
    restoreTime();
    return;
  }
  const s = plot.v.lines[chosen],
    start = Math.min(...plot.marks),
    end = Math.max(...plot.marks) + 1;
  if (end - start < 8) {
    notice(t('请在 A、B 游标之间至少保留 8 点。', 'Select at least 8 samples between A and B.'), true);
    return;
  }
  savedTime = {
    chosen,
    enabled: new Set(enabled),
    range: plot.range.slice(),
    marks: plot.marks.slice(),
    active: plot.active,
    query: $('search').value,
    signalPage,
  };

  run(
    JSON.stringify({
      source: {
        kind: 'samples',
        probe: s.probe,
        values: s.values.slice(start, end),
        time_s: plot.v.x.slice(start, end),
      },
      window: 'hann',
    }),
  );
}
function restoreTime() {
  overlay = null;
  const saved = savedTime;
  plot.set(frames[page]);
  chosen = saved.chosen;
  enabled = saved.enabled;
  signalPage = saved.signalPage;
  $('search').value = saved.query;
  Object.assign(plot, { range: saved.range, marks: saved.marks, active: saved.active });
  savedTime = null;
  state('ready');
}
window.receive = (p) => {
  if (p.event === 'reply') {
    const h = pending.get(p.id);
    pending.delete(p.id);
    if (h) {
      if (p.status === 'error') h.reject(Error(p.text));
      else h.resolve(p);
    }
  } else if (p.event === 'start') file('example', 'orion-reset.cir');
  else if (p.event === 'snapshot') {
    snapshot = true;
    filename = 'PCBCraft  /  ' + p.data.title + '  ·  R' + p.data.revision;
    $('file').textContent = filename;
    $('file').title = filename;
    accept(p.data, JSON.stringify(p.data));
  } else if (p.event === 'action') $(p.key).click();
};
$('code').oninput = () => {
  edited(true);
  lines();
  report = null;
  original = null;
  frames = [];
  overlay = null;
  savedTime = null;
  state('empty');
};
$('code').onscroll = () => ($('gutter').scrollTop = $('code').scrollTop);
$('mode').onchange = $('matrix').onchange = () => {
  report = null;
  original = null;
  frames = [];
  overlay = null;
  savedTime = null;
  state('empty');
};
$('open').onclick = () => file('open');
$('save').onclick = () => file('save', filename, $('code').value);
$('examples').onchange = (e) => {
  const name = e.target.value;
  e.target.value = '';
  if (name) file('example', name);
};
$('run').onclick = () => run();
$('fft').onclick = frequency;
$('export').onchange = (e) => {
  const ext = e.target.value;
  e.target.value = '';
  if (!ext || !report) return;
  const name = filename.replace(/\.[^.]*$/, '').replace(/[\/:]/g, '-') + '-' + plot.v.kind + '.' + ext;
  file('export', name, ext === 'csv' ? Results.csv(plot.v, plot.lines, phase) : overlay?.raw || original);
};
$('pin').onclick = () => {
  const v = plot.v;
  pins.push({ ...v.lines[chosen], kind: v.kind, source: v.source, header: v.header, x: v.x });
  refresh();
};
$('clear').onclick = () => {
  pins = [];
  refresh();
};
$('phase').onclick = () => {
  phase = !phase;
  refresh();
};
function showSignals(index) {
  signalPage = index;
  $('signalList').scrollTop = 0;
  refresh();
}
$('search').oninput = () => showSignals(0);
$('previous').onclick = () => showSignals(signalPage - 1);
$('next').onclick = () => showSignals(signalPage + 1);
$('level').onclick = () => {
  decibel = !decibel;
  refresh();
};
$('dc').onclick = () => {
  removeDC = !removeDC;
  refresh();
};
$('plus').onclick = () => plot.zoom(0.55);
$('minus').onclick = () => plot.zoom(1.9);
$('fit').onclick = () => plot.setRange(0, plot.v.x.length - 1);
for (const [i, id] of ['a', 'b'].entries()) {
  $(id).onclick = () => {
    plot.active = i;
    plot.paint();
  };
  const input = $(i ? 'xB' : 'xA');
  input.onchange = () => {
    if (!plot.v) return;
    const v = Number(input.value) * Number(input.dataset.factor);
    plot.active = i;
    input.blur();
    if (finite(v)) plot.mark(nearest(plot.v.x, v));
    else plot.paint();
  };
  input.onkeydown = (e) => {
    if (e.key === 'Enter') input.blur();
  };
}
function preference() {
  post({ action: 'preferences', text: JSON.stringify(prefs) });
  appearance();
}
$('lang').onclick = () => {
  prefs.language = t('en', 'zh');
  preference();
};
$('theme').onchange = (e) => {
  prefs.theme = e.target.value;
  preference();
};
osTheme.addEventListener('change', appearance);
appearance();
post({ action: 'ready' });
