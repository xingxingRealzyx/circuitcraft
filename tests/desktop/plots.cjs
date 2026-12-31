// Exercise the plot math without a display or the native test driver.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');

const code = ['data.js', 'plot.js'].map((name) =>
  readFileSync(join(__dirname, '../../ui', name), 'utf8'),
);
const { nearest, envelope, Results } = vm.runInNewContext(
  code.join('\n') + '\n({ nearest, envelope, Results })',
);

test('zero span, reverse DC sweeps and unequal sample intervals map to real samples', () => {
  assert.equal(nearest([0], 1), 0);
  assert.equal(nearest([2, 1, -2, -5], 0.4), 1);
  assert.equal(nearest([2, 1, -2, -5], -8), 3);
  assert.equal(nearest([0, 0.02, 0.12, 0.121], 0.1209), 3);
  const [dc] = Results.views({
    format: 'circuitcraft.result/1',
    analyses: [{ kind: 'dc', source: 'Iin', unit: 'A', values: [1, 0], voltages_v: { out: [3, 0] } }],
  });
  assert.equal(dc.header, 'source_A');
  assert.equal(dc.unit, 'A');
});

test('screen-column envelope preserves both extrema, discontinuities and gaps', () => {
  const x = Array.from({ length: 100000 }, (_, i) => i);
  const y = x.map(() => 1);
  y[395] = 3;
  y[396] = -1;
  y[525] = null;
  y[526] = null;
  y[529] = 4;
  y[530] = 8;
  const visible = Array.from(envelope(x, y, 182, 99999, (t) => t / 400));
  assert(visible.length < 1050);
  for (const i of [182, 395, 396, 399, 400, 524, 525, 526, 527, 530, 99999]) assert(visible.includes(i));
  assert(visible.every((i, k) => k === 0 || i > visible[k - 1]));
});

test('linear, phase, peak decibels and hidden DC do not mutate samples', () => {
  assert.equal(Results.value([3, 4]), 5);
  assert.equal(Results.value([0, -1], true), -90);
  const peaks = [10, 0, 0.1, 1];
  assert.deepEqual(Array.from(Results.level(peaks, true, true)), [null, null, -20, 0]);
  assert.deepEqual(peaks, [10, 0, 0.1, 1]);
});

test('study comparison requires the same experiment and x coordinates', () => {
  function study(extra) {
    return Results.views({
      format: 'circuitcraft.study/1',
      target: 'V(out)',
      nominal: { analyses: [] },
      study: { kind: 'monte_carlo', parts: [], seed: 7, temperatures_c: [25], ...extra },
      study_result: { summary: {}, unit: 'V', rows: [{ value: 1, values_si: [] }] },
    })[0];
  }
  const a = study({});
  const pin = { ...a.lines[0], kind: a.kind, header: a.header, x: a.x, source: a.source };
  assert(Results.comparable(study({ workers: 3, upper: 1.2 }), a.lines[0], pin));
  assert(!Results.comparable(study({ seed: 4 }), a.lines[0], pin));
  assert(!Results.comparable(study({ temperatures_c: [40] }), a.lines[0], pin));
  assert(!Results.comparable(a, a.lines[0], { ...pin, x: [0] }));
  assert(!Results.comparable(a, a.lines[0], { ...pin, unit: 'A' }));
});

test('CSV quotes user labels, keeps blank bins empty and exports native tick IDs', () => {
  const csv = Results.csv(
    { x: [0, 1], ticks: [15, 18], header: 'time_s' },
    [{ name: '=cmd,"A"\n', unit: 'V', values: [null, 2] }],
    false,
  );
  assert.equal(csv, 'index,time_s,"\'=cmd,""A""  (V)",tick\r\n0,0,,15\r\n1,1,2,18\r\n');
});

test('gaps in retained digital ticks must not be drawn as held levels', () => {
  const mixed = {
    format: 'circuitcraft.mixed/1',
    time_s: [0, 0.2],
    tick_indices: [0, 1],
    digital: { hot: [false, true] },
  };
  const [a] = Results.views({ ...mixed, capture: { stride: 2, window_ticks: 3, tick_numbers: [0, 2] } });
  const [b] = Results.views(mixed);
  assert(a.decimated);
  assert(!b.decimated);
  assert.equal(a.metrics.at(-2)[2], '2 / 3');
});

test('only the exact command, version and input may populate waveforms', () => {
  const digest = 'ab'.repeat(32);
  const answer = { version: '0.6.0', digest };
  const sig = { version: answer.version, input_sha256: digest };
  for (const [command, record] of [
    ['solve', { format: 'circuitcraft.result/1', ...sig }],
    ['trace', { format: 'circuitcraft.trace/1', check: sig }],
    ['study', { format: 'circuitcraft.study/1', input_sha256: digest, nominal: sig }],
  ]) {
    assert.equal(Results.verify(command, answer, record), true);
    assert.equal(Results.verify(command, { ...answer, version: '0.5.0' }, record), false);
    assert.equal(Results.verify(command, { ...answer, digest: 'c'.repeat(64) }, record), false);
    assert.equal(Results.verify(command, answer, { ...record, format: 'other' }), false);
  }
});
