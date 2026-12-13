"""Offline workflow tests. All benchmark and image commands are stubbed."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src.netbench import workflow

ROOT = Path(__file__).resolve().parents[1]
STUB = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
name = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ['MOCK_CALLS'], 'a') as f:
    f.write(json.dumps([name, *args]) + '\n')
if name == 'flent':
    if '-i' not in args:
        print('synthetic collection log')
        if os.environ.get('MOCK_FAIL') == 'live': sys.exit(7)
        Path(args[args.index('-D')+1], 'mock.flent.gz').write_text('synthetic')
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
        for name in ('benchmark', 'compare'):
            proc = self.invoke(name,'--help')
            self.assertEqual(proc.returncode,0,proc.stderr)
            self.assertIn('usage:', proc.stdout.lower())
        proc = subprocess.run([sys.executable, str(ROOT/'netbench.py'), '--help'],
                              cwd=self.base, text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('benchmark', proc.stdout)
        self.assertIn('compare', proc.stdout)

if __name__ == '__main__': unittest.main()
