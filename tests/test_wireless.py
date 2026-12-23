"""Synthetic wireless association, privacy and ordering tests."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.netbench import observe, rrul_report, wireless, workflow


BSSID = "02:00:00:00:00:01"
OTHER = "02:00:00:00:00:02"
CLIENT = "02:00:00:00:00:05"
SSID = "synthetic <script>alert('test')</script>"
LINK = f"""Connected to {BSSID} (on wlp1)
	SSID: {SSID}
	freq: 5500
	signal: -47 dBm
	tx bitrate: 1201.0 MBit/s 80MHz HE-MCS 11 HE-NSS 2 HE-GI 0
	rx bitrate: 864.5 MBit/s
"""
AP = f"""interface	ra0
bssid	{OTHER}
channel	36
interface	wlan1
bssid	{BSSID}
channel	100
width_mhz	80
frequency_mhz	5500
cfg_radio	radio1
cfg_channel	auto
cfg_htmode	HE80
cfg_encryption	sae
cfg_key	synthetic-secret
station_tx_retries	17
"""


class WirelessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wireless tests ")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.link = wireless.parse_iw(LINK, f"addr {CLIENT}")
        self.adapter = {"interface": "wlp1", "adapter_id": "adapter-test"}
        self.settings = {"alias": "test-ap"}
        self.key = b"fixture" * 4 + b"1234"

    def snapshot(self, *, status="verified", bssid=BSSID, text=AP, settings=None, **changes):
        settings = self.settings if settings is None else settings
        with patch.object(wireless, "linux_client", return_value=(
                    self.adapter, {**self.link, "bssid": bssid, **changes}, status)), \
                patch.object(observe, "query", return_value=text):
            return wireless.observation("192.0.2.10", "linux", "lab-ap", settings, self.key, False)

    def test_linux_link_and_two_AP_radios_match_bssid(self):
        sample = self.snapshot()
        self.assertEqual(sample["ap_state"], "matched")
        self.assertEqual(sample["configured_ap"]["radio"], "radio1")
        self.assertEqual(sample["configured_ap"]["channel"], "auto")
        self.assertEqual(sample["effective_ap"]["channel"], 100)
        self.assertEqual(sample["effective_ap"]["station_tx_retries"], 17)
        self.assertEqual(sample["client"]["tx_rate_mbps"], 1201)
        self.assertEqual(sample["client"]["rssi_dbm"], -47)
        self.assertEqual(sample["client"]["nss"], 2)
        serialized = json.dumps(sample)
        for private in (BSSID, OTHER, CLIENT, SSID, "synthetic-secret"):
            self.assertNotIn(private, serialized)
        self.assertEqual(self.snapshot()["client"]["bssid"], sample["client"]["bssid"])

    def test_channel_switch_roam_and_wrong_route_exclude_but_phy_rate_does_not(self):
        before = self.snapshot()
        self.assertEqual(wireless.eligibility(before, self.snapshot(tx_rate_mbps=700))[0], "verified")
        self.assertEqual(wireless.eligibility(before, self.snapshot(text=AP.replace("channel\t100", "channel\t104")))[0],
                         "excluded")
        self.assertEqual(wireless.eligibility(before, self.snapshot(bssid=OTHER))[0], "excluded")
        self.assertEqual(wireless.eligibility(before, self.snapshot(status="wired-or-virtual"))[0], "excluded")
        self.assertEqual(wireless.eligibility(before, self.snapshot(state="disconnected"))[0], "excluded")

    def test_explicit_bssid_mapping_bridges_firmware_installations(self):
        settings = {"bssids": [BSSID, OTHER]}
        one = self.snapshot(settings=settings)
        two = self.snapshot(settings=settings, bssid=OTHER)
        self.assertEqual(wireless.stable_fields(one), wireless.stable_fields(two))
        self.assertEqual(wireless.eligibility(one, two)[0], "excluded")

    def test_failed_ssh_and_partial_vendor_output(self):
        with patch.object(wireless, "linux_client", return_value=(self.adapter, dict(self.link), "verified")), \
                patch.object(observe, "query", side_effect=ValueError("ssh unavailable")), \
                patch.object(observe, "ssh_command", wraps=observe.ssh_command) as command:
            sample = wireless.observation("192.0.2.10", "linux", "lab-ap", self.settings, self.key, False)
        self.assertEqual(sample["ap_state"], "unavailable")
        command.assert_called_once_with("test-ap", CLIENT)
        self.assertIn("StrictHostKeyChecking=yes", observe.ssh_command("test-ap", CLIENT))
        self.assertEqual(wireless.eligibility(sample, sample)[0], "unverified")
        vendor = self.snapshot(text=f"interface\tra0\nbssid\t{BSSID}\nfrequency\t5500\n")
        self.assertEqual(vendor["ap_state"], "matched")
        self.assertIsNone(vendor["effective_ap"]["width_mhz"])
        self.assertIn("effective_ap.width_mhz", vendor["missing"])

    def test_windows_uses_structured_route_and_permission_failure(self):
        win = {"state": "wireless", "adapter_id": "system-guid", "source_ip": "192.0.2.20",
               "link": {"connected": True, "bssid": BSSID, "quality_percent": 85,
                        "phy": 10, "channel": 100, "frequency_mhz": 5500}}
        with patch.object(observe, "windows_route", return_value=win), \
                patch.object(observe, "linux_route", return_value={"prefsrc": "192.0.2.20"}), \
                patch.object(observe, "wsl_mode", return_value="mirrored"):
            _, native, status = wireless.windows_client("192.0.2.10", "windows")
            self.assertEqual(status, "verified")
            self.assertIsNone(native["rssi_dbm"])
            self.assertEqual(native["quality_percent"], 85)
            self.assertEqual(native["band"], "5 GHz")
            self.assertEqual(wireless.windows_client("192.0.2.10", "wsl")[2], "verified")
        with patch.object(observe, "windows_route", return_value=win), \
                patch.object(observe, "linux_route", return_value={"prefsrc": "192.0.2.21"}), \
                patch.object(observe, "wsl_mode", return_value="nat"):
            self.assertEqual(wireless.windows_client("192.0.2.10", "wsl")[2], "wsl-host-route-ambiguous")
        with patch.object(observe, "windows_route", return_value={**win, "link": {"error": 5}}):
            self.assertEqual(wireless.windows_client("192.0.2.10", "windows")[2], "location-or-access-denied")

    def test_fresh_observations_surround_all_attempts_including_interrupts(self):
        for error in (None, RuntimeError("load failed"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                directory = self.directory / f"attempt-{type(error).__name__}"
                directory.mkdir()
                sample = self.snapshot()
                with patch.object(wireless, "configuration", return_value=({}, False, [])), \
                        patch.object(wireless, "privacy_key", return_value=self.key), \
                        patch.object(wireless, "observation", side_effect=[sample, sample]) as snapshots:
                    def collect():
                        with wireless.capture(directory, "192.0.2.10", "wsl", "lab-ap"):
                            pending = observe.read_json(directory / "wireless.json")
                            self.assertIsNotNone(pending["before"])
                            self.assertIsNone(pending["after"])
                            if error is not None:
                                raise error
                    if error is None:
                        collect()
                    else:
                        with self.assertRaises(type(error)):
                            collect()
                    self.assertEqual(snapshots.call_count, 2)
                self.assertEqual(observe.read_json(directory / "wireless.json")["comparison"]["status"], "verified")

    def test_report_separates_verified_legacy_and_changed_runs(self):
        def run(name, before=None, after=None):
            path = self.directory / name
            path.mkdir()
            if before:
                observe.save_json(path / "wireless.json", {"schema_version": 1, "run_id": name,
                    "before": before, "after": after, "comparison": {"reason": "Synthetic wireless evidence."}})
            return rrul_report.Measurement(path, {"role": "ap", "firmware": name, "device": "lab",
                "configuration": "test", "length_seconds": "60"}, {"STEP_SIZE": .2},
                {"download": 100, "upload": 80, "loaded_p95": 15, "loaded_replies": 295,
                 "idle_p50": 2, "loaded_p50": 7})
        base = self.snapshot()
        base["client"]["ssid"] = SSID
        after = self.snapshot(tx_rate_mbps=700)
        after["client"]["ssid"] = SSID
        first = run("first", base, after)
        repeats = run("repeat", base, after)
        other = self.snapshot(text=AP.replace("channel\t100", "channel\t104"), channel=104)
        changed = run("changed", base, other)
        different = run("different", other, other)
        old = run("legacy")
        malformed = run("malformed")
        (malformed.directory / "wireless.json").write_text("not JSON")
        html = rrul_report.render(first, [first, repeats, changed, different, old, malformed], [])
        self.assertIn("Legacy without wireless evidence", html)
        self.assertIn("Unverified wireless setup", html)
        self.assertIn("Excluded from wireless medians", html)
        self.assertIn("first (1) · repeat (1)", html)
        self.assertNotIn("changed (1)", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)

    def test_workflow_only_queries_wireless_for_ap_and_before_plotting(self):
        for role, backend, firmware in (
                ("ap", "rrul", "firmware"), ("ap", "iperf3", None),
                ("router", "rrul", "firmware"), (None, "rrul", None)):
            events = []
            def capture(*args):
                events.append("wireless-before")
                self.assertEqual(args[1], "192.0.2.10")
                return cleanup
            class Capture:
                def __enter__(self):
                    return None
                def __exit__(self, *exc):
                    events.append("wireless-after")
            cleanup = Capture()
            def load(*_args, **_kwargs):
                events.append("load")
            def combine(args, **_kwargs):
                Path(args[-1]).write_text("png")
            def plot(run, *_args, **_kwargs):
                events.append("plot")
                if isinstance(run, Path):
                    (run / "combined.png").write_text("png")
                return []
            with patch.object(workflow, "require_command", return_value="mock"), \
                    patch.object(workflow, "image_tool", return_value="mock"), \
                    patch.object(workflow.iperf3, "new_figure"), \
                    patch.object(workflow.iperf3, "collect", side_effect=load), \
                    patch.object(workflow.iperf3, "render", side_effect=plot), \
                    patch.object(workflow.flent, "collect", side_effect=load), \
                    patch.object(workflow.flent, "render", side_effect=lambda *a, **k: plot(None)), \
                    patch.object(workflow.subprocess, "run", side_effect=combine), \
                    patch.object(workflow.rrul_report, "read_measurement"), \
                    patch.object(workflow.rrul_report, "write_report"), \
                    patch.object(workflow.wireless, "capture", side_effect=capture):
                with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                    run = workflow.benchmark(backend=backend, device="lab-ap", configuration="test",
                                             target="192.0.2.10", length="3", rcfile=None, output_dir=self.directory,
                                             throughput_bounds=None, latency_bounds=None, role=role, firmware=firmware)
            expected = ["wireless-before", "load", "wireless-after", "plot"] if role == "ap" else ["load", "plot"]
            self.assertEqual(events, expected)
            self.assertEqual("wireless=wireless.json" in (run/"metadata.txt").read_text(), role == "ap")


if __name__ == "__main__":
    unittest.main()
