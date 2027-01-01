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
const verify = async (status) => {
  click('verify');
  assert(current?.verification && !get('run').disabled, 'cancellable verification');
  await settle();
  assert(audit?.state === status, 'expected ' + status + ', got ' + audit?.state);
  assert(get('auditBody').dataset.state === status && !get('audit').hidden, 'report hidden');
  assert(!get('export').disabled, 'export unavailable');
};
const solve = async (code) => {
  edit(code);
  assert(!audit && get('verify').hidden, 'stale verification');
  click('run');
  await settle();
  assert(!get('verify').hidden && !audit.open && !audit.data, 'not on demand');
};
const checkSize = () => {
  for (const id of ['auditBody', 'inspect', 'center'])
    assert(get(id).scrollWidth <= get(id).clientWidth + 1, id + ' overflow');
  assert(get('auditBody').clientHeight >= 260, 'no room for details');
};
try {
  await wait(() => !!document.querySelector('#values tr'));
  await settle();
  if (prefs.language !== 'zh') click('lang');
  change('theme', 'light');
  const code = get('code').value;
  const raw = original;
  const csv = () => Results.csv(plot.v, plot.lines, phase);
  const before = csv();
  click('verify');
  click('run');
  await settle();
  assert(audit.state === 'cancelled' && !audit.data && original === raw, 'cancel lost solve');
  get('auditBody').querySelector('button').click();
  await settle();
  assert(audit.state === 'pass' && audit.data.checked > 0 && !audit.data.skipped, 'pass and counts');
  assert(original === raw && csv() === before, 'solve changed after verification');
  await mark('verification-pass');
  checkSize();
  const worst = audit.data.analyses[page].checks.find((c) => c.id === 'backend_current').worst;
  const row = document.querySelector('details[data-check="backend_current"]');
  row.open = true;
  row.querySelector('button').click();
  assert(plot.marks[0] === worst.sample && plot.lines.some((s) => s.id === worst.probe && s.unit === 'A'),
    'locate wrong sample or trace');
  get('tabs').children[1].click();
  assert(plot.v.kind === 'ac' && !document.querySelector('[data-check="refined_charge"]'), 'AC details');
  click('closeAudit');
  assert(get('audit').hidden && get('measures').clientHeight > 0, 'inspector not restored');
  click('verify');
  assert(!current && audit.data.status === 'pass' && !get('audit').hidden, 'cached report');
  await solve(code);
  const digest = audit.digest;
  audit.digest = 'a'.repeat(64);
  await verify('error');
  assert(!audit.data && original === raw && csv() === before, 'accepted stale solve');
  await mark('verification-mismatch');
  audit.digest = digest;
  get('auditBody').querySelector('button').click();
  await settle();
  assert(audit.state === 'pass', 'retry after mismatch');
  change('matrix', 'sparse');
  assert(!audit && get('verify').hidden && get('audit').hidden, 'stale matrix');
  click('lang');
  change('theme', 'dark');
  await solve('diode\nV1 in 0 1\nR1 in a 1k\nD1 a 0 d\n.model d D(RS=5)\n.op\n.end');
  await verify('partial');
  assert(audit.data.matrix.backend === 'sparse' && audit.data.skipped > 0 &&
    get('auditBody').textContent.includes('Partial coverage') &&
    document.querySelector('.audit-note'), 'missing skip reason');
  await mark('verification-partial');
  checkSize();
  click('lang');
  assert(get('auditBody').textContent.includes('部分覆盖'), 'toggle language');
  change('matrix', 'auto');
  change('theme', 'light');
  await host('resize', { width: 1024, height: 680 });
  await solve('precision\nVref lo 0 1e9\nV1 in lo PWL(0 0 1m 1m)\nR1 in a 1k\nC1 a lo 1u\n.tran 10u 1m\n.end');
  await verify('fail');
  assert(audit.data.violations > 0 && get('auditBody').textContent.includes('限值') && document.querySelectorAll('.audit-value').length >= 2, 'exit 2');
  await mark('verification-fail-compact');
  checkSize();
  await solve('reverse\nV1 node 0 1\nR1 node 0 1k\n.dc V1 3 -2 -1\n.end');
  await verify('pass');
  assert(audit.data.analyses[0].samples === 6, 'reverse DC');
  await solve('noise\nV1 input 0 AC 1\nR1 input out 1k\nR2 out 0 1k\n.noise V(out) V1 lin 5 10 1k\n.end');
  await verify('pass');
  assert(document.querySelector('[data-check="input_referred_noise"]'), 'noise details');
  await solve(code);
  click('verify');
  edit('changed while checking');
  await wait(() => !current);
  assert(!audit && !report && get('audit').hidden, 'late reply attached to new source');
  await solve(code);
  click('fft');
  await settle();
  assert(overlay && get('verify').hidden, 'FFT should not offer verification');
  click('fft');
  assert(!get('verify').hidden, 'missing verification after FFT');
  native.postMessage({ action: 'finish', ok: true, text: 'desktop OK' });
} catch (e) {
  native.postMessage({ action: 'finish', ok: false, text: String(e) + '\n' + e.stack });
}
