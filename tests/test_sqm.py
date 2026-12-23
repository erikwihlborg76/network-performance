"""Synthetic validation, analysis and orchestration for the wired SQM suite."""

import bz2
from contextlib import nullcontext, redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from src.netbench import cli, flent, iperf3, observe, router_observe, sqm, sqm_analysis as analysis, sqm_plan, workflow


T0 = 1700000000
RECEIVER = {"seconds": 60, "bits_per_second": 813_000_000}
ROUTE = {"verified": True, "reasons": []}


def fixture_plan(**changes):
    return {"schema_version": 1, "target": "198.18.0.20", "device": "synthetic-router", "firmware": "test-fw",
            "queue_discipline": "cake", "acceleration": "disabled", "competing_traffic": "none",
            "lan_gateway": "198.19.0.1", "wan_source": "198.18.0.10", "link_mbps": [1000, 1000],
            "overhead_bytes": 44, "rates_mbps": [[100, 100], [700, 700], [800, 800], [880, 880]],
            "policy": {"accepted": True}, **changes}


def raw_capture(plan, workload="rrul_be", rates=(95, 92)):
    duration, delay = plan["duration"], plan["idle"]
    total = duration + 2 * delay
    start, finish = delay, duration + delay
    flows = analysis.flow_names(workload)
    points = {}
    meta = {}
    for direction, names in flows.items():
        rate = dict(zip(analysis.DIRECTIONS, rates))[direction]
        for name in names:
            points[name] = [{"t": T0 + finish, "dur": duration, "val": rate / 4}]
            meta[name] = {"UNITS": "Mbits/s"}
        points[f"TCP {direction} sum"] = [{"t": T0 + finish, "dur": duration, "val": rate * 10}]
        meta[f"TCP {direction} sum"] = {"UNITS": "Mbits/s"}
    for series in ("Ping (ms) ICMP", "Ping (ms) UDP BE1"):
        points[series] = [{"t": T0 + i / 5, "val": 2 if i / 5 < start or i / 5 >= finish else 7}
                          for i in range(total * 5)]
        meta[series] = {"UNITS": "ms"}
    return {"metadata": {"T0": "2023-11-14T22:13:20Z", "NAME": workload, "LENGTH": duration, "IP_VERSION": 4,
                         "TOTAL_LENGTH": total, "STEP_SIZE": .2, "HOSTS": [plan["target"]], "SERIES_META": meta},
            "raw_values": points}


def trial_rows(stage, workload, down, up, *, rate=None, queue="auto", coverage=1, count=3):
    directions = (iperf3.CAPACITY_DIRECTIONS[workload[6:]] if workload.startswith("iperf-")
                  else flent.DIRECTIONS[workload])
    return [{"stage": stage, "workload": workload, "rates_mbps": rate, "status": "complete",
             "path": ROUTE, "settings_confirmed": True, "repetition": index + 1,
             "metrics": {"mbps": {key: value for key, value in zip(analysis.DIRECTIONS, (down, up)) if key in directions},
                         "tcp_observed_seconds": 55, "coverage": coverage,
                         "icmp": {"added_p95_ms": 2, "added_p99_ms": 5, "loaded_replies": 275,
                                  "idle_replies": 50, "loaded_expected": 275, "idle_expected": 50}},
             "queues": {key: {"bytes": int(dict(zip(analysis.DIRECTIONS, (down, up)))[key] * 60e6 / 8)
                              if queue == "auto" else queue} for key in directions}}
            for index in range(count)]


class SqmTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="SQM reports ")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.plan = sqm_plan.validate(fixture_plan())
        self.base = [row for profile in sqm_plan.FLENT
                     for row in trial_rows("baseline", profile, 960, 960)]
        self.control = [row for profile in sqm_plan.IPERF
                        for row in trial_rows("control", profile, 960, 960)]
        self.sanity = [row for profile in sqm_plan.FLENT
                       for row in trial_rows("100-100", profile, 95, 95, rate=(100, 100))]

    def test_dry_run_no_tools_or_query_and_reject_placeholders_live(self):
        path = self.directory / "fixture.json"
        observe.save_json(path, fixture_plan(target="192.0.2.10"))
        with patch.object(observe, "query", side_effect=AssertionError("query")), \
                patch.object(workflow, "require_command", side_effect=AssertionError("tool")), \
                patch.object(workflow, "new_directory", side_effect=AssertionError("write")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("process")), redirect_stdout(StringIO()) as out:
            self.assertEqual(cli.main(["sqm", "--plan", str(path), "--dry-run"]), 0)
            self.assertIn("192.0.2.10", out.getvalue())
            self.assertIn("880000/880000", out.getvalue())
            with self.assertRaisesRegex(ValueError, "example IPv4"):
                sqm.run(path)

    def test_flent_arguments_directional_and_bidirectional_units(self):
        args = flent.command("flent", self.directory, rcfile="test.ini", target="192.0.2.1",
                             length=60, title="trial", workload="tcp_ndown", delay=10)
        self.assertIn("-4", args)
        self.assertIn("download_streams=4", args)
        self.assertNotIn("upload_streams=4", args)
        args[1] = "tcp_nup"
        with patch.object(flent, "run_logged") as collect:
            def plot(command, _log):
                Path(command[command.index("-o") + 1]).write_text("png")
            collect.side_effect = plot
            plots = flent.render("flent", self.directory / "fixture.flent.bz2", None, rcfile="test.ini",
                                 throughput_bounds=None, latency_bounds=None, workload="tcp_nup")
        self.assertEqual([path.name for path in plots], ["upload.png", "ping.png"])
        for profile in sqm_plan.FLENT + ("rrul",):
            path = self.directory / "fixture.flent.bz2"
            with bz2.open(path, "wt", encoding="utf-8") as file:
                json.dump(raw_capture(self.plan, profile), file)
            result = analysis.flent_metrics(self.directory, self.plan, profile)
            self.assertEqual(result["mbps"], {key: value for key, value in (("download", 95), ("upload", 92))
                                             if key in flent.DIRECTIONS[profile]})
            self.assertEqual(result["windows_seconds"], {"idle": [0, 10], "steady": [15, 70]})
            self.assertEqual(result["icmp"]["added_p95_ms"], 5)
            self.assertIsNone(result["icmp"]["loss_percent"])

    def test_weighted_common_windows_with_unequal_intervals_and_gaps(self):
        data = {"one": [{"t": 2, "dur": 2, "val": 50}, {"t": 4, "dur": 1, "val": 30}],
                "two": [{"t": 1, "dur": 1, "val": 30}, {"t": 4, "dur": 3, "val": 90}],
                "up": [{"t": 4, "dur": 4, "val": 100}]}
        values, seconds = analysis.weighted_rates(data, {"download": ["one", "two"], "upload": ["up"]}, 0, 0, 4)
        self.assertEqual(seconds, 3)
        self.assertAlmostEqual(values["download"], (80 + 140 + 120) / 3)
        self.assertEqual(values["upload"], 100)

    def test_iperf3_uses_receiver_counters_and_mode(self):
        raw = self.directory / "iperf3.json"
        end = {"sum_sent": {"seconds": 60, "bits_per_second": 900_000_000},
               "sum_received": RECEIVER, "sum_received_bidir_reverse": {"seconds": 60, "bits_per_second": 850_000_000}}
        for mode, expected in (("normal", {"upload": 813}), ("reverse", {"download": 813}),
                               ("bidir", {"upload": 813, "download": 850})):
            observe.save_json(raw, {"start": {"test_start": {"duration": 60, "num_streams": 4,
                              "reverse": int(mode == "reverse"), "bidir": int(mode == "bidir")}}, "end": end})
            self.assertEqual(iperf3.capacity_result(raw, 60, mode), expected)

    def test_queue_mapping_counts_root_and_rejects_resets(self):
        common = {"observed_at": "2023-11-14T22:13:20Z", "wan_device": "edge.42", "upload_device": "edge.42",
                  "download_device": "ingress-shaper"}
        def state(when, amount):
            return {**common, "observed_at": when, "qdiscs": [
                {"dev": "edge.42", "root": True, "handle": "1:", "kind": "htb", "bytes": amount},
                {"dev": "edge.42", "parent": "1:1", "handle": "10:", "kind": "fq_codel", "bytes": amount},
                {"dev": "ingress-shaper", "root": True, "handle": "2:", "kind": "cake", "bytes": amount,
                 "options": {"bandwidth": 12_500_000}, "drops": 2}]}
        timing = {"started": "2023-11-14T22:13:21Z", "ended": "2023-11-14T22:14:20Z"}
        before = state("2023-11-14T22:13:20Z", 50)
        after = state("2023-11-14T22:14:21Z", 100)
        measured = router_observe.queue_deltas(before, after, timing)
        self.assertEqual(measured["upload"]["bytes"], 50)
        self.assertEqual(measured["download"]["observed_rate_mbps"], 100)
        self.assertEqual(router_observe.redirects([{"options": {"actions": [
            {"kind": "mirred", "mirred_action": "redirect", "to_dev": "ingress-shaper"}]}}]), {"ingress-shaper"})
        reset = router_observe.queue_deltas({**after, "observed_at": before["observed_at"]},
                                           {**before, "observed_at": after["observed_at"]}, timing)
        self.assertIn("reset", reset["upload"]["reason"])

    def test_offline_manual_pair_uses_attempt_name_and_keeps_original(self):
        suite = self.directory
        trial = suite / "trials" / "100-100-rrul_be-r1-attempt"
        trial.mkdir(parents=True)
        snapshots = suite / "manual"
        snapshots.mkdir()
        observe.save_json(suite / "manifest.json", {"schema_version": 1, "plan": fixture_plan()})
        observe.save_json(trial / "trial.json", {"rates_mbps": [100, 100],
            "timing": {"started": "2023-11-14T22:13:21Z", "ended": "2023-11-14T22:14:20Z"}})
        observe.save_json(trial / "queues-before.json", {"source": "unavailable"})
        fixture = {"wan_device": "edge.42", "download_device": "ifb-synthetic", "qdiscs": []}
        observe.save_json(snapshots / f"{trial.name}-before.json", {
            **fixture, "observed_at": "2023-11-14T22:12:20Z"})
        observe.save_json(snapshots / f"{trial.name}-after.json", {
            **fixture, "observed_at": "2023-11-14T22:14:21Z"})
        with patch.object(observe, "query", side_effect=AssertionError("network query")):
            with self.assertRaisesRegex(ValueError, "do not bracket"):
                analysis.attach_manual(suite, snapshots)
            observe.save_json(snapshots / f"{trial.name}-before.json", {
                **fixture, "observed_at": "2023-11-14T22:13:20Z"})
            analysis.attach_manual(suite, snapshots)
        self.assertEqual(observe.read_json(trial / "queues-before.json"), {"source": "unavailable"})
        self.assertEqual(observe.read_json(trial / "queues-manual.json")["before"]["source"], "operator snapshot")

    def test_sanity_bypass_and_inadequate_controls_cannot_pass(self):
        over = trial_rows("100-100", "rrul_be", 920, 920, rate=(100, 100), queue=0)
        verdict = analysis.evaluate(self.base + over, self.plan, self.control)
        self.assertEqual(verdict["sanity"], "bypass")
        self.assertEqual(analysis.evaluate(self.base + self.sanity, self.plan)["sanity"], "inconclusive")
        no_counters = trial_rows("100-100", "rrul_be", 95, 95, rate=(100, 100), queue=None)
        self.assertEqual(analysis.shape_evidence(no_counters[0], self.plan)[0], "unknown")
        self.assertEqual(analysis.shape_evidence(self.sanity[0], self.plan)[0], "verified")

    def rate_rows(self, next_upload):
        return [row for pair, down, up in [((700, 700), 680, 680), ((800, 800), 790, next_upload)]
                for profile in sqm_plan.FLENT
                for row in trial_rows(sqm_plan.stage_id(pair), profile, down, up if profile == "rrul_be" else down,
                                      rate=pair)]

    def test_weak_upload_fails_and_highest_is_tested_700(self):
        rows = self.base + self.sanity + self.rate_rows(695)
        verdict = analysis.evaluate(rows, self.plan, self.control)
        self.assertEqual(verdict["sanity"], "verified")
        self.assertEqual(verdict["highest_verified_symmetric_mbps"], 700)
        self.assertEqual(verdict["next_higher_failed_mbps"], 800)
        self.assertEqual(verdict["verdict_880"], "untested")
        self.assertEqual(next(row for row in verdict["rates"] if row["rate_mbps"] == (800, 800))[
            "profiles"]["rrul_be"]["verdict"], "fail")

    def test_all_pass_noise_missing_and_unaccepted_goals(self):
        rows = self.base + self.sanity + self.rate_rows(770)
        output = analysis.evaluate(rows, self.plan, self.control)
        self.assertEqual(output["highest_verified_symmetric_mbps"], 800)
        self.assertTrue(output["lower_bound_only"])
        rows[-1]["metrics"]["icmp"]["added_p99_ms"] = 60
        output = analysis.evaluate(rows, self.plan, self.control)
        self.assertTrue(output["rates"][2]["profiles"]["rrul_be"]["inconsistent"])
        rows[-1]["status"] = "failed (1)"
        output = analysis.evaluate(rows, self.plan, self.control)
        self.assertEqual(output["rates"][2]["verdict"], "inconclusive")
        plan = sqm_plan.validate(fixture_plan(policy={"accepted": False}))
        self.assertIsNone(analysis.evaluate(rows, plan, self.control)["highest_verified_symmetric_mbps"])

    def test_cpu_uses_per_core_and_softirq_deltas(self):
        raw = self.directory / "cpu.log"
        raw.write_text("".join(f"{T0+i}\ncpu0 {i*60} 0 0 0 0 0 {i*40} 0\n"
                               f"cpu1 {i*3} 0 0 {i*97} 0 0 0 0\n" for i in range(5)))
        cpu = router_observe.read_cpu(raw, T0, T0 + 4)
        self.assertEqual(cpu["busiest_core"], "cpu0")
        self.assertTrue(cpu["cores"]["cpu0"]["sustained_saturation"])
        self.assertEqual(cpu["cores"]["cpu0"]["median_softirq_percent"], 40)

    def test_timeout_keeps_partial_raw_and_attempts_after_evidence(self):
        def partial(_tool, directory, _log, **_kwargs):
            (directory / "partial.flent").write_text("partial")
            raise subprocess.TimeoutExpired("synthetic flent", 2)
        with patch.object(flent, "collect", side_effect=partial), \
                patch.object(router_observe, "snapshot") as observation, \
                patch.object(router_observe, "cpu_start", return_value=None), redirect_stdout(StringIO()):
            with self.assertRaises(subprocess.TimeoutExpired):
                sqm.trial(self.directory, self.plan, sqm_plan.Stage("100-100", (100, 100), ("rrul_be",)),
                          "rrul_be", 1, {"flent": "mock"}, ROUTE, router={}, manual=None, exploratory=True)
        self.assertEqual([call.args[2] for call in observation.call_args_list], ["before", "after"])
        directory = next((self.directory / "trials").iterdir())
        self.assertIn("failed", (directory / "status.txt").read_text())
        self.assertEqual((directory / "partial.flent").read_text(), "partial")

    def test_interruption_resume_and_offline_summary_without_external_commands(self):
        path = self.directory / "plan.json"
        plan = fixture_plan(repeats=1, duration=5, idle=2, cooldown=1, warmup=1, smoke=True)
        observe.save_json(path, plan)
        seen = []
        def collect(suite, settings, stage, workload, repeat, tools, evidence, **kwargs):
            directory = workflow.new_directory(suite / "trials", workload)
            seen.append(workload)
            mode = workload[6:]
            if len(seen) == 2:
                workflow.write_status(directory, "failed (130)")
                raise KeyboardInterrupt
            observe.save_json(directory / "trial.json", {"stage": stage.id, "rates_mbps": [], "workload": workload,
                                                          "repetition": repeat, "path": evidence})
            data = {"start": {"test_start": {"duration": 4, "omit": 1, "num_streams": 4, "reverse": int(mode=="reverse"),
                                            "bidir": int(mode=="bidir")},
                              "connecting_to": {"host": settings["target"], "port": settings["iperf3_port"]}},
                    "end": {key: {"seconds": 4, "bits_per_second": 900e6}
                            for key in ("sum_received", "sum_received_bidir_reverse")}}
            observe.save_json(directory / "iperf3.json", data)
            workflow.write_status(directory, "complete")
        with patch.object(sqm, "locked", side_effect=lambda _: nullcontext()), \
                patch.object(sqm, "trial", side_effect=collect), patch.object(sqm, "versions", return_value={"iperf3": "fixture"}), \
                patch.object(sqm, "make_tools", return_value={}), patch.object(sqm, "path_evidence", return_value=ROUTE), \
                patch.object(workflow, "benchmark_platform", return_value="linux"), patch.object(sqm.time, "sleep"), \
                patch.object(observe, "query", side_effect=AssertionError("unexpected command")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected process")), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                sqm.run(path, output_dir=self.directory, stage="control", confirmed_setting=True)
            suite = next(self.directory.glob("sqm-*"))
            first = next((suite / "trials").glob("iperf-normal-*"))
            summary = sqm.run(None, resume=suite, confirmed_setting=True)
            previous = (first / "iperf3.json").read_bytes()
            self.assertEqual(analysis.report(suite), summary)
            self.assertEqual((first / "iperf3.json").read_bytes(), previous)
        self.assertEqual(seen, ["iperf-normal", "iperf-reverse", "iperf-reverse", "iperf-bidir"])
        self.assertTrue((suite / "summary.csv").exists())


if __name__ == "__main__":
    unittest.main()
