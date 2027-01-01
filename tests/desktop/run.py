"""Exercise a test-only macOS build with actual WebKit and native CLI processes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import argparse
import json
import os
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def verify(command, destination):
    destination.mkdir(parents=True, exist_ok=True)
    domain = 'com.circuitcraft.test.'+uuid4().hex

    def launch(driver, message=None, rejected=False):
        env = dict(os.environ, CRAFT_TEST_DRIVER=str(HERE / driver), CRAFT_TEST_OUTPUT=str(destination),
                   CRAFT_TEST_DOMAIN=domain)
        result = subprocess.run([command]+(['--pcb-bridge'] if message else []), capture_output=True,
                                timeout=125, env=env, input=json.dumps(message).encode() if message else b'')
        if rejected:
            if result.returncode != 2 or result.stdout:
                raise ValueError('expected snapshot rejection')
            return
        if result.returncode or (not message and b'desktop OK' not in result.stderr):
            raise RuntimeError(result.stderr.decode(errors='replace')[-2000:])
        if message:
            target = 'current' if 'current' in message['probes'] else 'voltage'
            if len(result.stdout.splitlines()) != 1 or json.loads(result.stdout) != {
                    'probe': target, 'name': message['probes'][target]}:
                raise ValueError('incorrect desktop response')

    launch('workbench.js')
    launch('verification.js')
    print('Numerical verification: pass, partial, violations, cancel, provenance and cursor location passed')
    for kind, axis in [('op', [0]), ('tran', [0, 1e-4, 2e-4, 3e-4, 4e-4]),
                       ('ac', [10, 100, 1000]), ('dc', [5, 3, 1, -1])]:
        y = [[1, -i] if kind == 'ac' else i/10 for i in range(len(axis))]
        packet = dict(format='circuitcraft.probes/1', title='Control.SchDoc', document_id='sheet',
                      revision=12, fingerprint='a'*64, theme='dark', language='zh' if kind=='tran' else 'en',
                      probes=dict(voltage='RESET'),
                      result=dict(kind=kind, version='0.6.0', axis=axis, voltage=y))
        if kind in ('ac','tran'):
            packet['probes']['current'] = 'R5'
            packet['result']['current'] = [[x[0]*.001, x[1]*.001] if isinstance(x,list) else x*.001 for x in y]
        launch('snapshot.js', packet)
        packet['result']['voltage'] = []
        launch('snapshot.js', packet, True)
    packet['result']['voltage'] = y
    for bad in [dict(revision=-1), dict(fingerprint='none'), dict(theme='bad'),
                dict(probes={'voltage':'\n'}), dict(result=dict(packet['result'],axis=[0,2,2,1]))]:
        launch('snapshot.js', dict(packet, **bad), True)
    print('16 examples, dense and large sparse views, zoom/cursors, FFT, comparison and cancellation passed')
    print('4 native schematic replies and 9 rejected snapshots passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    subprocess.run(['bash', 'app/build.sh', '--test'], cwd=ROOT, check=True)
    target = Path(os.environ.get('CARGO_TARGET_DIR', 'target'))
    program = ROOT / target / 'desktop-test/CircuitCraft.app/Contents/MacOS/CircuitCraft'
    with TemporaryDirectory() as temp:
        verify(program, (args.out or Path(temp)).resolve())
