// Exercise the exact result binding and coverage on the installed solver.
// The long PWM run is checked separately by tools/check_closed_loop.py.
'use strict';
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const { readFileSync, readdirSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');
const limits = require('./netlists.json');
const source = join(__dirname, '../..');
const root = process.env.CIRCUITCRAFT_TEST_PREVIEW;
assert(root, 'Set CIRCUITCRAFT_TEST_PREVIEW to the extracted native package');
const cli = process.platform === 'win32' ? join(root, 'bin/circuitcraft.exe')
  : join(root, 'CircuitCraft.app/Contents/Helpers/circuitcraft');
const code = ['data.js', 'verification.js'].map(name =>
  readFileSync(join(source, 'ui', name), 'utf8')).join('\n');
const { Results, Verification } = vm.runInNewContext(code + '\n({ Results, Verification })');
const digest = bytes => createHash('sha256').update(bytes).digest('hex');

function* decks(dir) {
  for (const entry of readdirSync(join(source, dir), { withFileTypes: true })) {
    const file = dir + '/' + entry.name;
    if (entry.isDirectory()) yield* decks(file);
    else if (entry.name.endsWith('.cir') && file !== 'examples/power/closed-loop.cir') yield file;
  }
}

function check(file) {
  const input = readFileSync(join(source, file));
  function run(command) {
    const proc = spawnSync(cli, [command, '-'], { input, timeout: 180000, maxBuffer: 64 * 1024 * 1024 });
    if (proc.error) throw proc.error;
    assert.equal(proc.status, 0, file + ' ' + command + ' ' + proc.stderr);
    assert.equal(proc.stderr.length, 0, file + ' ' + proc.stderr);
    return proc.stdout.toString('utf8').replace(/[\r\n]+$/, '');
  }
  const raw = run('solve');
  const solution = JSON.parse(raw);
  const report = JSON.parse(run('verify'));
  const answer = { version: solution.version, digest: digest(input) };
  assert(Verification.matches(report, answer, solution, digest(raw), Results.views(solution)),
    file + ' failed Workbench verification binding');
  const { minChecked, maxSkipped, reasons } = limits[file];
  assert(report.checked >= minChecked && report.skipped <= maxSkipped && !report.violations,
    file + ' coverage declined or violations detected');
  for (const analysis of report.analyses) {
    assert.equal(analysis.diagnostics.length, 0, file + ' ' + analysis.diagnostics);
    for (const row of analysis.checks) {
      for (const reason of Object.keys(row.reasons ?? {}))
        assert(reasons.includes(reason), file + ' unexpected gap ' + reason);
    }
  }
  return report;
}

const files = Array.from(decks('examples')).sort();
assert.deepEqual(files, Object.keys(limits).sort(), 'Review the netlist coverage baseline');
const reports = Object.fromEntries(files.map(file => [file, check(file)]));
console.log(JSON.stringify({ solver_sha256: digest(readFileSync(cli)), reports }, null, 2));
