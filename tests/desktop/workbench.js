// Runs in the test-only native WKWebView. Exercises the same bundled CLI and
// UI handlers as a normal session. No external server or test runner needed.
const delay = (ms) => new Promise((r) => setTimeout(r, ms));
const get = (id) => document.getElementById(id);
const show = () => document.body.innerText.slice(-700);
const assert = (b, s) => {
  if (!b) throw Error(s + '\n' + show());
};
const wait = async (f) => {
  for (let n = 0; n < 900; n++) {
    if (f()) return;
    await delay(50);
  }
  throw Error('timeout\n' + show());
};
const click = (id) => get(id).click();
const change = (id, value) => {
  get(id).value = value;
  get(id).dispatchEvent(new Event('change'));
};
const mark = async (name) => {
  await delay(160);
  assert(document.documentElement.scrollWidth === innerWidth, 'horizontal overflow');
  assert(get('center').scrollWidth <= get('center').clientWidth + 1, 'center overflow');
  if (!get('view').hidden) assert(get('graph').clientHeight >= 115, 'graph not visible');
  await host('capture', { name });
};
const settle = async () => {
  await wait(() => !current && mode !== 'running');
  assert(mode === 'ready', 'invalid result');
};
const edit = (text) => {
  get('code').value = text;
  get('code').dispatchEvent(new Event('input'));
};
const native = window.webkit.messageHandlers.circuit;
try {
  await wait(() => !!document.querySelector('#values tr'));
  await settle();
  change('theme', 'light');
  assert(get('values').textContent.includes('V(RESET)'), 'missing trace');
  assert(Math.abs(plot.v.x[plot.marks[0]] - 0.011) < 1e-8, 'wrong cursor');
  await mark('01-main');
  change('xA', '21');
  assert(Math.abs(plot.v.x[plot.marks[0]] - 0.021) < 1e-8, 'cursor input');
  click('plus');
  assert(plot.range[1] - plot.range[0] < 5000, 'zoom');
  click('fit');
  assert(plot.range[1] - plot.range[0] === 5000, 'fit');
  click('fft');
  await settle();
  assert(overlay?.kind === 'spectrum' && overlay.metrics.length, 'spectrum');
  click('fft');
  assert(plot.v.kind === 'tran' && plot.marks[0] === 2100, 'back and cursor recovery');
  click('lang');
  change('theme', 'dark');
  get('tabs').children[1].click();
  assert(plot.v.kind === 'ac' && document.documentElement.lang === 'en', 'English AC');
  await mark('02-ac');
  click('phase');
  assert(phase && get('values').textContent.includes('°'), 'phase legend');
  click('lang');
  for (const [f] of examples.slice(1)) {
    change('examples', f);
    await settle();
    assert(filename === f, 'wrong example ' + f);
    const csv = Results.csv(plot.v, plot.lines, phase);
    assert(csv.split('\r\n').length === plot.v.x.length + 2, 'missing samples ' + f);
    if (f === 'adc-quality.json') {
      assert(get('summary').textContent.includes('73.193'), 'SINAD');
      assert(decibel && removeDC && plot.lines[0].values[0] === null, 'DC hidden for AC magnitude');
      assert(Math.abs(plot.lines[0].y[31] - 20 * Math.log10(1.5)) < 0.0001, 'decibel reference');
      await mark('03-fft');
      click('level');
      click('dc');
      assert(Math.abs(plot.lines[0].y[0] - 1.65) < 0.001, 'raw DC');
      change('theme', 'light');
    }
    if (f === 'divider.json') {
      await mark('10-mixed');
      get('tabs').children[1].click();
      assert(plot.v.kind === 'logic' && plot.v.lines[0].values[1] === 1, 'logic');
    }
    if (f === 'hot-switch.json') {
      assert(plot.v.x.length === 375 && plot.marks[0] === 370, 'worst case');
      await mark('04-study');
    }
    if (f === 'preamp.cir') await mark('11-noise');
    if (f === 'buck.json') await mark('12-periodic');
    if (f === 'settling.json') {
      assert(report.capture.grid_samples === 104001, 'warm-up');
      assert(
        report.capture.comparison.passed && get('summary').textContent.includes('193'),
        'missing repeat comparison',
      );
      await mark('15-repeat');
      get('tabs').children[1].click();
      assert(get('summary').textContent.includes('50'), 'logic transitions');
      assert(plot.v.decimated && get('summary').textContent.includes('17 / 201'), 'hidden ticks');
      await mark('13-logic');
      const mismatch = JSON.parse(get('code').value);
      mismatch.capture.repeat.period_ticks = 7;
      edit(JSON.stringify(mismatch, null, 2));
      click('run');
      await settle();
      assert(
        report.capture.comparison.digital_mismatches > 0 && get('summary').textContent.includes('超限'),
        'false repeat success',
      );
      await mark('16-mismatch');
      // This synthetic edit is disposable. Avoid the native confirmation when
      // loading the next example in the unattended test build.
      edited(false);
    }
    if (f === 'long-trace.json') assert(get('summary').textContent.includes('3.1789'), 'extrema');
  }
  change('examples', 'orion-reset.cir');
  await settle();
  click('pin');
  const code = get('code').value;
  edit(code.replace('10k', '5k'));
  assert(!report && get('export').disabled, 'stale results');
  click('run');
  await settle();
  assert(
    plot.lines.length === 3 &&
      plot.lines[2].pinned &&
      plot.lines[0].values[1000] > plot.lines[2].values[1000],
    'pin',
  );
  await host('resize', { width: 1024, height: 680 });
  await mark('06-compare');
  click('clear');
  assert(plot.lines.length === 2, 'clear');
  const divider = ['Divider', 'V1 x1 0 1.2'];
  for (let i = 1; i <= 32766; i++)
    divider.push('R' + i + ' x' + i + ' ' + (i === 32766 ? '0' : 'x' + (i + 1)) + ' 1k');
  edit([...divider, '.op', '.end'].join('\n'));
  click('run');
  await settle();
  assert(
    report.matrix.unknowns === 32768 && get('signalList').children.length === 64,
    'bounded series list',
  );
  click('next');
  assert(signalPage === 1, 'next page');
  const list = get('signalList');
  list.scrollTop = list.scrollHeight;
  list.lastElementChild.querySelector('button').click();
  assert(list.scrollTop > 0, 'lost probe scroll position');
  list.lastElementChild.querySelector('input').click();
  click('previous');
  assert(!list.scrollTop, 'page should start at top');
  get('search').value = 'x145';
  get('search').dispatchEvent(new Event('input'));
  assert(get('matches').textContent.includes('111'), 'search all nodes');
  get('signalList').querySelector('button').click();
  assert(plot.v.lines[chosen].name.includes('x145'), 'selection');
  await mark('14-scale');

  edit(code.replace('10k', '?'));
  click('run');
  await wait(() => mode === 'failed');
  assert(get('message').textContent.includes('第 5 行'), 'diagnostic');
  await mark('07-error');
  click('lang');
  edit('* Enter a SPICE deck');
  await mark('09-empty');
  click('lang');
  change('theme', 'dark');
  edit('Stress\nV1 p 0 PULSE(0 1 1u 10n 10n 200u 400u)\nR1 p q 1k\nC1 q 0 1n\n.tran 100n 9m\n.end');
  click('run');
  await mark('08-running');
  click('run');
  await wait(() => mode === 'cancelled');
  assert(get('export').disabled, 'stale after cancel');
  edit(code);
  click('run');
  await settle();
  native.postMessage({ action: 'finish', ok: true, text: 'desktop OK' });
} catch (e) {
  native.postMessage({ action: 'finish', ok: false, text: String(e) + '\n' + e.stack });
}
