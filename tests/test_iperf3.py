"""Exercise the iperf3 workflow with synthetic tool output and no network."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from src.netbench import iperf3, workflow


class Iperf3Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="iperf3 test ")
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name)
        self.iperf_result = {
            "start": {"version": "iperf 3.16", "test_start": {"duration": 1}},
            "intervals": [{
                "sum": {"end": 1, "bits_per_second": 30_000_000},
                "sum_bidir_reverse": {"end": 1, "bits_per_second": 80_000_000},
            }],
            "end": {"sum_received": {"seconds": 1}, "sum_received_bidir_reverse": {"seconds": 1}},
        }

    def run_benchmark(self, target="test.example"):
        return workflow.benchmark(
            backend="iperf3", port=5202, device="router-a", configuration="sqm-on", target=target,
            length="1", rcfile=None, output_dir=self.output, throughput_bounds="100,0", latency_bounds=None,
        )

    def exercise(self, *, ping_output=b"64 bytes from test: time=12.5 ms\n", ping_status=0):
        peer = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.10", 5202))]
        process = MagicMock()
        process.__enter__.return_value = process
        process.poll.side_effect = (None, 0)
        process.returncode = 0
        self.figures = [MagicMock() for _ in range(4)]
        self.axes = [MagicMock() for _ in range(3)]
        self.figures[0].subplots.return_value = self.axes
        for figure in self.figures:
            figure.savefig.side_effect = lambda path: path.write_bytes(b"mock image")

        def launch(command, *, stdout, stderr):
            self.command = command
            stdout.write(json.dumps(self.iperf_result).encode("utf-8"))
            return process

        reply = subprocess.CompletedProcess([], ping_status, stdout=ping_output)
        with patch.object(workflow, "require_command", side_effect=lambda command: command), \
                patch.object(iperf3, "new_figure", side_effect=self.figures), \
                patch.object(iperf3.socket, "getaddrinfo", return_value=peer), \
                patch.object(iperf3.subprocess, "Popen", side_effect=launch) as popen, \
                patch.object(iperf3.subprocess, "run", return_value=reply) as ping, \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.popen, self.ping = popen, ping
            return self.run_benchmark()

    def test_saves_one_bidirectional_run_and_plots_the_correct_directions(self):
        run = self.exercise()
        self.popen.assert_called_once()
        self.ping.assert_called_once()
        self.assertIn("--bidir", self.command)
        self.assertIn("--json", self.command)
        self.assertEqual(self.command[self.command.index("--port") + 1], "5202")
        self.assertEqual(self.ping.call_args.args[0][-1], "192.0.2.10")
        self.assertEqual(json.loads((run / "iperf3.json").read_text()), self.iperf_result)
        self.assertIn("time=12.5 ms", (run / "ping.log").read_text())
        self.assertIn(",12.5", (run / "ping.csv").read_text())
        self.assertIn("backend=iperf3", (run / "metadata.txt").read_text())
        self.assertEqual((run / "status.txt").read_text().strip(), "complete")
        self.assertEqual(self.axes[0].plot.call_args.args[1], (80,))
        self.assertEqual(self.axes[1].plot.call_args.args[1], (30,))
        self.axes[0].set_ylim.assert_called_once_with(bottom=0, top=100)
        for filename in ("download.png", "upload.png", "ping.png", "combined.png"):
            self.assertTrue((run / filename).is_file())

    def test_missing_ping_reply_is_preserved_as_a_gap(self):
        run = self.exercise(ping_output=b"Request timed out.\n", ping_status=1)
        self.assertIn("Request timed out", (run / "ping.log").read_text())
        self.assertEqual((run / "ping.csv").read_text().splitlines()[-1].split(",")[-1], "")
        self.assertEqual(self.axes[2].text.call_args.args[2], "No ICMP replies measured")

    def test_readme_placeholder_is_rejected_before_dependency_checks(self):
        with patch.object(workflow, "require_command") as need:
            with self.assertRaisesRegex(ValueError, "Replace the example target"):
                self.run_benchmark(target="YOUR_IPERF3_SERVER")
        need.assert_not_called()
        self.assertEqual(list(self.output.iterdir()), [])

    def test_resolution_failure_is_saved_in_run_log(self):
        with patch.object(workflow, "require_command"), patch.object(iperf3, "new_figure"), \
                patch.object(iperf3.socket, "getaddrinfo", side_effect=socket.gaierror), \
                patch.object(iperf3.subprocess, "Popen") as launch, \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            with self.assertRaisesRegex(ValueError, "Could not resolve iperf3 server"):
                self.run_benchmark()
        launch.assert_not_called()
        run = next(self.output.iterdir())
        self.assertIn("Could not resolve iperf3 server", (run / "run.log").read_text())
        self.assertEqual((run / "status.txt").read_text().strip(), "failed (1)")

    def test_incomplete_json_keeps_raw_data_and_marks_run_failed(self):
        self.iperf_result["end"]["sum_received"]["seconds"] = 0.1
        with self.assertRaisesRegex(ValueError, "Incomplete bidirectional throughput"):
            self.exercise()
        run = next(self.output.iterdir())
        self.assertEqual((run / "status.txt").read_text().strip(), "failed (1)")
        self.assertTrue((run / "iperf3.json").is_file())
        self.assertFalse((run / "combined.png").exists())

    def test_mixed_backend_comparison_fails_before_image_processing(self):
        run = self.exercise()
        legacy = self.output / "legacy rrul"
        legacy.mkdir()
        (legacy / "status.txt").write_text("complete\n", encoding="utf-8")
        (legacy / "combined.png").write_bytes(b"mock image")
        with self.assertRaisesRegex(ValueError, "one benchmark backend"):
            workflow.compare([legacy, run], self.output / "comparison")
        self.assertFalse((self.output / "comparison").exists())
