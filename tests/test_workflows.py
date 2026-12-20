"""Offline workflow tests. All benchmark and image commands are stubbed."""
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src.netbench import workflow

ROOT = Path(__file__).resolve().parents[1]
STUB = r'''#!/usr/bin/env python3
import gzip, json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ['MOCK_CALLS'], 'a') as f:
    f.write(json.dumps([name, *args]) + '\n')
if name == 'flent':
    if '-i' not in args:
        print('synthetic collection log')
        if os.environ.get('MOCK_FAIL') == 'live': sys.exit(7)
        raw = Path(args[args.index('-D')+1], 'mock.flent.gz')
        if os.environ.get('MOCK_FAIL') == 'raw':
            raw.write_text('broken gzip')
        else:
            length = int(args[args.index('-l')+1])
            target = args[args.index('-H')+1]
            series = {}
            for direction, default in [('download', '100'), ('upload', '80')]:
                rate = float(os.environ.get('MOCK_' + direction.upper(), default))
                for marking in ('BE', 'BK', 'CS5', 'EF'):
                    series[f'TCP {direction} {marking}'] = {
                        'MEAN_VALUE': rate / 4, 'UNITS': 'Mbits/s', 'CONG_CONTROL': 'cubic',
                    }
            start = 1700000000
            ramp = float(os.environ.get('MOCK_RTT', '10'))
            samples = [{'t': start + t, 'val': rtt} for t, rtt in
                       [(0, 2), (1, 4), (5, ramp), (5.2, ramp + 10), (5.4, ramp + 20),
                        (5.6, ramp + 30), (length + 5.2, 900)]]
            with gzip.open(raw, 'wt', encoding='utf-8') as out:
                json.dump({'metadata': {
                    'NAME': 'rrul', 'LENGTH': length, 'TOTAL_LENGTH': length + 10,
                    'STEP_SIZE': float(os.environ.get('MOCK_STEP', '0.2')), 'FAILED_RUNNERS': 0,
                    'FLENT_VERSION': '2.2.0', 'IP_VERSION': 4, 'HOSTS': [target],
                    'LOCAL_HOST': 'test-client', 'T0': '2023-11-14T22:13:20Z', 'SERIES_META': series,
                }, 'raw_values': {'Ping (ms) ICMP': samples}}, out)
    else:
        if os.environ.get('MOCK_FAIL') == 'plot': sys.exit(8)
        Path(args[args.index('-o')+1]).write_text('synthetic plot')
elif name in ('magick', 'convert'):
    if os.environ.get('MOCK_FAIL') != 'image':
        Path(args[-1]).write_text('synthetic image')
'''

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='benchmark test ')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        for name in ('flent', 'netperf', 'magick'):
            path = self.bin / name
            path.write_text(STUB, encoding='utf-8')
            if os.name == 'nt':
                wrapper = self.bin / f'{name}.cmd'
                wrapper.write_text(f'@"{sys.executable}" "%~dp0{name}" %*\n', encoding='utf-8')
            else:
                path.chmod(0o755)
        self.calls_file = self.base / 'calls.jsonl'
        self.out = self.base / 'results with spaces'
        self.env = os.environ.copy()
        self.env.pop('NETBENCH_TARGET', None)
        self.env.update(PATH=str(self.bin)+os.pathsep+self.env['PATH'], MOCK_CALLS=str(self.calls_file))
        self.env.pop('MOCK_FAIL', None)
        self.rc = ROOT / 'config/flent.example.ini'

    def invoke(self, command, *args, **env):
        return subprocess.run([sys.executable, str(ROOT/'netbench.py'), command, *map(str,args)], cwd=self.base,
                              env={**self.env, **env}, text=True, capture_output=True)

    def benchmark(self, *extra, target=True, **env):
        args = ['--device','router-a','--config','sqm-on','--rcfile',self.rc,
                '--output-dir',self.out]
        if target: args += ['--target','192.0.2.10']
        return self.invoke('benchmark', *args, *extra, **env)

    def calls(self):
        if not self.calls_file.exists(): return []
        return [json.loads(line) for line in self.calls_file.read_text().splitlines()]

    def run_ok(self, *extra, **kwargs):
        proc = self.benchmark(*extra, **kwargs)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return Path(proc.stdout.splitlines()[-1])

    def test_single_live_run_three_offline_plots(self):
        run = self.run_ok('--throughput-bounds','260,160','--latency-bounds',',2')
        flent = [x for x in self.calls() if x[0]=='flent']
        self.assertEqual(len(flent),4)
        self.assertNotIn('-i',flent[0])
        self.assertEqual([x[x.index('-p')+1] for x in flent[1:]],['download','upload','ping'])
        self.assertTrue(all(x[x.index('-i')+1]==str(run/'mock.flent.gz') for x in flent[1:]))
        self.assertIn('--bounds-y=160,260', flent[1])
        self.assertIn('--bounds-y=2,', flent[3])
        self.assertIn('latency_bounds=,2', (run/'metadata.txt').read_text())
        self.assertIn('synthetic collection log', (run/'run.log').read_text())
        self.assertEqual((run/'status.txt').read_text().strip(),'complete')
        for name in ['download.png','upload.png','ping.png','combined.png','metadata.txt','run.log']:
            self.assertTrue((run/name).exists(),name)

    def test_unique_results_and_explicit_comparison(self):
        one,two = self.run_ok(),self.run_ok()
        self.assertNotEqual(one,two)
        result = self.invoke('compare', two, '--output-dir', self.base/'comparisons', '--', one)
        self.assertEqual(result.returncode,0,result.stderr)
        path = Path(result.stdout.strip())
        self.assertTrue(path.is_file())
        self.assertEqual((path.parent/'sources.txt').read_text().splitlines(),[str(two/'combined.png'),str(one/'combined.png')])

    def test_missing_target_and_invalid_label_no_traffic(self):
        self.assertNotEqual(self.benchmark(target=False).returncode,0)
        self.assertNotEqual(self.benchmark('--device','../escape').returncode,0)
        self.assertNotEqual(self.benchmark('--length','0').returncode,0)
        self.assertEqual(self.calls(),[])

    def test_local_target_and_env_override(self):
        self.rc = self.base/'local.ini'
        self.rc.write_text('[global]\nhosts = 192.0.2.11\n[rrul]\nhosts = 192.0.2.12\n')
        self.run_ok(target=False)
        self.assertIn('192.0.2.12',self.calls()[0])
        self.run_ok(target=False,NETBENCH_TARGET='192.0.2.13')
        self.assertIn('192.0.2.13',self.calls()[5])

    def test_failure_retained_not_compared(self):
        failed = self.benchmark(MOCK_FAIL='live')
        self.assertNotEqual(failed.returncode,0)
        run = next(self.out.iterdir())
        self.assertIn('failed',(run/'status.txt').read_text())
        self.assertNotEqual(self.invoke('compare',run,run).returncode,0)

    def test_plot_failure_does_not_mark_complete(self):
        failed = self.benchmark(MOCK_FAIL='plot')
        self.assertNotEqual(failed.returncode,0)
        run = next(self.out.iterdir())
        self.assertIn('failed',(run/'status.txt').read_text())
        self.assertFalse((run/'combined.png').exists())

    def test_comparison_requires_generated_image(self):
        one, two = self.run_ok(), self.run_ok()
        failed = self.invoke('compare', '--output-dir', self.base/'comparisons', one, two, MOCK_FAIL='image')
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn('Comparison plot missing or empty', failed.stderr)

    def test_firmware_report_uses_repeat_medians_and_matches_role(self):
        older = self.run_ok('--role', 'ap', '--firmware', 'OpenWrt', MOCK_DOWNLOAD='60')
        self.assertIn('Add a run from another firmware', (older/'firmware-report.html').read_text(encoding='utf-8'))
        self.run_ok('--role', 'ap', '--firmware', 'OpenWrt', MOCK_DOWNLOAD='100')
        self.run_ok('--role', 'router', '--firmware', 'Router-only firmware')
        self.run_ok('--role', 'ap', '--firmware', 'Different cadence', MOCK_STEP='0.5')
        latest = self.run_ok('--role', 'ap', '--firmware', 'ImmortalWrt <mt_wifi>', MOCK_DOWNLOAD='120')
        report = latest/'firmware-report.html'
        html = report.read_text(encoding='utf-8')
        self.assertIn('OpenWrt (2)', html)
        self.assertIn('<span>OpenWrt</span><b>80.0</b><meter', html)
        self.assertIn('ImmortalWrt &lt;mt_wifi&gt; (1)', html)
        self.assertIn('<td>3.0</td><td>25.0</td><td>38.5</td><td>4</td>', html)
        self.assertIn(f'../{older.name}/combined.png', html)
        self.assertNotIn('Router-only firmware', html)
        self.assertNotIn('Different cadence', html)
        metadata = (latest/'metadata.txt').read_text(encoding='utf-8')
        self.assertIn('role=ap', metadata)
        self.assertIn('firmware=ImmortalWrt <mt_wifi>', metadata)

    def test_offline_firmware_report_skips_unusable_and_mismatched_captures(self):
        flags = ('--role', 'ap', '--firmware', 'OpenWrt')
        reference = self.run_ok(*flags)
        original = (reference/'metadata.txt').read_text(encoding='utf-8')
        for field in ('device', 'configuration', 'target', 'length_seconds', 'rcfile_sha256', 'platform'):
            sibling = shutil.copytree(reference, self.out/f'different-{field}')
            rows = original.replace('firmware=OpenWrt', 'firmware=Excluded').splitlines()
            rows = [f'{field}=different' if row.startswith(f'{field}=') else row for row in rows]
            (sibling/'metadata.txt').write_text('\n'.join(rows), encoding='utf-8')
        broken = shutil.copytree(reference, self.out/'broken-capture')
        failed = shutil.copytree(reference, self.out/'failed-capture')
        (broken/'mock.flent.gz').write_text('corrupt')
        (failed/'status.txt').write_text('failed (1)')
        untagged = self.run_ok()
        self.assertNotEqual(self.invoke('firmware-report', untagged).returncode, 0)
        calls_before = self.calls()
        raw_before = (reference/'mock.flent.gz').read_bytes()
        result = self.invoke('firmware-report', reference)
        self.assertEqual(result.returncode, 0, result.stderr)
        html = Path(result.stdout.strip()).read_text(encoding='utf-8')
        self.assertIn('OpenWrt (1)', html)
        self.assertIn('Unreadable captures excluded (1)', html)
        self.assertIn('broken-capture', html)
        self.assertNotIn('failed-capture', html)
        self.assertNotIn('Excluded', html)
        self.assertEqual(self.calls(), calls_before)
        self.assertEqual((reference/'mock.flent.gz').read_bytes(), raw_before)

    def test_firmware_options_and_default_configuration(self):
        for args in (('--role', 'ap'), ('--firmware', 'OpenWrt'),
                     ('--role', 'ap', '--firmware', 'Line\nbreak'),
                     ('--backend', 'iperf3', '--role', 'ap', '--firmware', 'OpenWrt')):
            with self.subTest(args=args):
                self.assertNotEqual(self.benchmark(*args).returncode, 0)
        self.assertEqual(self.calls(), [])
        result = self.invoke('benchmark', '--device', 'example', '--role', 'ap', '--firmware', 'OpenWrt',
                             '--target', '192.0.2.10', '--rcfile', self.rc, '--output-dir', self.out)
        self.assertEqual(result.returncode, 0, result.stderr)
        run = Path(result.stdout.splitlines()[-1])
        self.assertIn('configuration=default', (run/'metadata.txt').read_text(encoding='utf-8'))

    def test_firmware_report_rejects_bad_raw_result(self):
        result = self.benchmark('--role', 'ap', '--firmware', 'OpenWrt', MOCK_FAIL='raw')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Cannot analyze', result.stderr)
        run = next(self.out.iterdir())
        self.assertIn('failed', (run/'status.txt').read_text())
        self.assertEqual((run/'mock.flent.gz').read_text(), 'broken gzip')
        self.assertFalse((run/'firmware-report.html').exists())

    def test_platform_detects_wsl_from_distro_or_kernel(self):
        cases = (
            ('Linux', '6.6.1', 'Ubuntu', 'wsl'),
            ('Linux', '6.6.1-microsoft-standard-WSL2', '', 'wsl'),
            ('Linux', '6.6.1', '', 'linux'),
            ('Windows', '11', 'Ubuntu', 'windows'),
        )
        for system, release, distro, expected in cases:
            with self.subTest(system=system, release=release, distro=distro), \
                    patch.object(workflow.platform, 'system', return_value=system), \
                    patch.object(workflow.platform, 'release', return_value=release), \
                    patch.dict(os.environ, {'WSL_DISTRO_NAME': distro}):
                self.assertEqual(workflow.benchmark_platform(), expected)

    def test_help(self):
        for name in ('benchmark', 'compare', 'firmware-report'):
            proc = self.invoke(name,'--help')
            self.assertEqual(proc.returncode,0,proc.stderr)
            self.assertIn('usage:', proc.stdout.lower())
        proc = subprocess.run([sys.executable, str(ROOT/'netbench.py'), '--help'],
                              cwd=self.base, text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('benchmark', proc.stdout)
        self.assertIn('compare', proc.stdout)

if __name__ == '__main__': unittest.main()
