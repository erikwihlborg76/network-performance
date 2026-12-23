"""Profile, SSH helper, and guided RRUL tests using local fixtures."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.netbench import cli, flent, lab, lab_profile, lab_runtime, lab_ssh, observe, rrul_report, wireless, workflow


EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "lab.example.json"
KEY = "test ' quote; $(printf literal) \\ end"
RUNTIME = ["board.distribution\tOpenWrt", "board.version\t25.12", "board.revision\tr123",
           "module.mt7915e\tloaded", "wed.mt7915e\tY", "radio.radio0.type\tmac80211",
           "radio.radio0.txpower\t20", "radio.radio0.band\t2g", "wan_device\teth1",
           "sqm.wan.enabled\t1", "sqm.wan.interface\teth1", "sqm.wan.download\t800000",
           'qdiscs\t[{"kind":"cake","dev":"eth1","root":true,"options":{"bandwidth":100000000}}]']


def fixture():
    data = observe.read_json(EXAMPLE)
    data["ssh"]["host"] = "lab-device"
    data["rrul"].update(netperf_server="netserver.lan", cooldown=0)
    for name in lab_profile.BANDS:
        data["wifi"][name].update(ssid=f"Lab {name}", password=KEY)
    return data


class LabTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.private = self.root / "profiles"
        self.private.mkdir()
        private = patch.object(lab_profile, "PRIVATE", self.private)
        private.start()
        self.addCleanup(private.stop)

    def save_profile(self, data=None):
        observe.save_json(self.private / "lab.json", data or fixture())

    def test_example_dry_run_and_creds(self):
        self.save_profile(observe.read_json(EXAMPLE))
        output = StringIO()
        with patch.object(lab_ssh, "connect") as ssh, patch.object(workflow, "rrul_tools") as tools, redirect_stdout(output):
            self.assertEqual(cli.main(["wifi-apply", "--dry-run"]), 0)
            self.assertEqual(cli.main(["test", "--role", "ap", "--dry-run"]), 0)
            ssh.assert_not_called()
            tools.assert_not_called()
        self.assertIn("wpa2-wpa3 · channel 100 · HE80", output.getvalue())
        self.assertIn("0–1000 Mbps · 0–1000 ms", output.getvalue())
        with self.assertRaisesRegex(ValueError, "example SSH host"):
            lab_profile.load("lab", action="apply")
        with self.assertRaises(ValueError):
            lab_profile.load("../lab", action="apply")

    def test_credentials_validation_and_role_override(self):
        data = fixture()
        data["rrul"] = {**data["rrul"], "netperf_server": "netserver.example.invalid",
                        "roles": {"ap": {"netperf_server": "testbox.lan"}}}
        profile = lab_profile.validate(data, action="test", role="ap")
        self.assertEqual(profile.rrul["roles"]["ap"]["netperf_server"], "testbox.lan")
        self.assertNotIn(KEY, repr(profile))
        with self.assertRaises(ValueError):
            lab_profile.validate(data, action="test", role="router")
        data["wifi"]["5ghz"]["security"] = []
        with self.assertRaisesRegex(ValueError, "security"):
            lab_profile.validate(data, action="apply")
        data["wifi"]["5ghz"].update(security="wpa2-wpa3", password="line\nbreak")
        with self.assertRaisesRegex(ValueError, "printable"):
            lab_profile.validate(data, action="apply")

    def test_ssh_apply_keeps_profile_secrets_off_output_and_command_line(self):
        self.save_profile()
        output = StringIO()
        with patch.object(lab_ssh, "connect") as connect, redirect_stdout(output):
            request = connect.return_value.__enter__.return_value.request
            request.return_value = (0, ["ready\t2.4 GHz\tradio0\twlan0 1 hostapd-enabled",
                                        "ready\t5 GHz\tradio1\twlan1 100 hostapd-enabled"])
            self.assertEqual(cli.main(["wifi-apply"]), 0)
        operation, lines = request.call_args.args
        self.assertEqual(operation, "apply")
        self.assertEqual(lines.count(KEY), 2)
        self.assertIn("psk2", lines)
        self.assertIn("sae-mixed", lines)
        self.assertNotIn(KEY, output.getvalue())
        with patch.object(lab_ssh.shutil, "which", return_value="ssh"):
            command = lab_ssh.command(fixture()["ssh"])
        self.assertIn("StrictHostKeyChecking=accept-new", command)
        self.assertIn("PreferredAuthentications=password,keyboard-interactive", command)
        self.assertNotIn(KEY, " ".join(command))
        self.assertLess(len(command[-1]), 9000)

    def test_refresh_host_key_uses_strict_verification_and_saves_after_login(self):
        pin = self.private / "lab.known_hosts"
        pin.write_text("prior verified key\n")
        key = "ssh-ed25519 QUJD"
        new_record = f"{lab_ssh.HOST_KEY_ALIAS} {key}\n"
        opened = []

        @contextmanager
        def verify(config, path):
            opened.append(path)
            self.assertEqual(pin.read_text(), "prior verified key\n")
            self.assertEqual(path.read_text(), new_record)
            yield "verified session"

        config = fixture()["ssh"]
        with patch.object(lab_ssh.sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", return_value=f"{key} console comment"), redirect_stdout(StringIO()), \
                patch.object(lab_ssh.observe, "query", return_value="256 SHA256:abc123 key (ED25519)\n") as validate, \
                patch.object(lab_ssh, "open_session", side_effect=verify):
            with lab_ssh.connect(config, pin_file=pin, refresh_host_key=True) as session:
                self.assertEqual(session, "verified session")
                self.assertEqual(pin.read_text(), new_record)
            self.assertFalse(opened[0].exists())
            self.assertEqual(validate.call_args.kwargs["script"], key + "\n")

        with patch.object(lab_ssh.shutil, "which", return_value="ssh"):
            command = lab_ssh.command(config, pinned=True)
        self.assertIn("StrictHostKeyChecking=yes", command)
        self.assertIn("UserKnownHostsFile=${NETBENCH_PINNED_KNOWN_HOSTS}", command)

        with patch.object(lab_ssh.sys.stdin, "isatty", return_value=True), \
                patch.object(lab_ssh, "open_session") as open_session:
            with lab_ssh.connect(config, pin_file=pin):
                pass
            open_session.assert_called_once_with(config, pin)

    def test_failed_host_key_refresh_keeps_the_saved_pin(self):
        pin = self.private / "lab.known_hosts"
        pin.write_text("prior verified key\n")
        with patch.object(lab_ssh.sys.stdin, "isatty", return_value=True), \
                patch.object(lab_ssh, "prompt_host_key", return_value="candidate\n"), \
                patch.object(lab_ssh, "open_session", side_effect=ValueError("Host key verification failed")):
            with self.assertRaisesRegex(ValueError, "Host key verification failed"):
                with lab_ssh.connect(fixture()["ssh"], pin_file=pin, refresh_host_key=True):
                    self.fail("An unverified connection was opened")
        self.assertEqual(pin.read_text(), "prior verified key\n")

    def test_apply_passes_refresh_host_key_to_the_connection(self):
        self.save_profile()
        with patch.object(lab_ssh, "connect") as connect, redirect_stdout(StringIO()):
            connect.return_value.__enter__.return_value.request.return_value = (0, [
                "ready\t2.4 GHz\tradio0\twlan0 1 hostapd-enabled",
                "ready\t5 GHz\tradio1\twlan1 100 hostapd-enabled",
            ])
            self.assertEqual(cli.main(["wifi-apply", "--refresh-host-key"]), 0)
            self.assertTrue(connect.call_args.kwargs["refresh_host_key"])
            self.assertEqual(connect.call_args.kwargs["pin_file"], self.private / "lab.known_hosts")

    def test_apply_explains_disconnect_and_leaves_result_unconfirmed(self):
        self.save_profile()
        output = StringIO()
        with patch.object(lab_ssh, "connect") as connect, redirect_stderr(output):
            session = connect.return_value.__enter__.return_value
            session.request.side_effect = ValueError("SSH closed before the device replied.")
            self.assertEqual(cli.main(["wifi-apply"]), 1)
        message = output.getvalue()
        self.assertIn("Wi-Fi setup result unconfirmed", message)
        self.assertIn("temporarily drop SSH over Wi-Fi", message)
        self.assertIn("check it over Ethernet before retrying", message)
        self.assertIn("SSH closed before the device replied", message)

    def test_apply_reports_uci_choices_when_the_band_is_ambiguous(self):
        self.save_profile()
        with patch.object(lab_ssh, "connect") as connect:
            session = connect.return_value.__enter__.return_value
            session.request.return_value = (25, ["ap_radio\tMT7986_1_2", "ap_interface\tprimary",
                                                 "ap_interface\tsecondary", "ignored\tprivate"])
            with self.assertRaisesRegex(ValueError, r"wifi\.5ghz\.interface.*MT7986_1_2.*primary, secondary"):
                lab.apply("lab", False)

    def test_firmware_sources_vendor_and_effective_sqm(self):
        snapshot = lab_runtime.parse(RUNTIME + ["board.model\tGL.iNet Flint 2", "radio.radio0.key\tPRIVATE"], "router")
        self.assertEqual(snapshot["firmware"]["label"], "OpenWrt 25.12 r123")
        self.assertEqual(snapshot["settings"]["driver"], "mt76")
        self.assertEqual(snapshot["settings"]["sqm"]["state"], "shaping-qdisc-on-configured-interface")
        self.assertNotIn("PRIVATE", json.dumps(snapshot))
        vendor = lab_runtime.parse(["release.ID\t'ImmortalWrt'", "radio.mt0.type\tmtwifi",
                                    "radio.mt0.txpower\t100", "radio.mt0.whnat\t1", "module.mt_wifi\tloaded"], "ap")
        self.assertEqual(vendor["firmware"]["label"], "ImmortalWrt (mt_wifi)")
        self.assertEqual(vendor["settings"]["radios"]["mt0"]["txpower_unit"], "percent")
        self.assertNotIn("sqm", vendor["settings"])
        milk = lab_runtime.parse(RUNTIME + ["brand.milkflint\tmilkflint.tuning"], "ap")
        self.assertEqual(milk["firmware"]["label"], "MilkFlint 25.12 r123")
        override = lab_runtime.parse(RUNTIME, "router", "Custom test build")
        self.assertEqual(override["firmware"]["label"], "Custom test build 25.12 r123")
        absent = lab_runtime.parse(RUNTIME[:-1] + ["qdiscs\t[]"], "router")
        self.assertEqual(absent["settings"]["sqm"]["state"], "no-cake-or-htb-observed")
        self.assertIsNone(lab_runtime.sqm_directory_label(absent["settings"]["sqm"]))
        disabled = lab_runtime.parse(["sqm.wan.enabled\t0", "qdiscs\t[]"], "router")
        self.assertEqual(lab_runtime.sqm_directory_label(disabled["settings"]["sqm"]), "sqm-off")
        unknown = lab_runtime.parse([], "router")
        self.assertIsNone(lab_runtime.sqm_directory_label(unknown["settings"]["sqm"]))

    def test_guided_repeats_reuse_session_and_pass_rrul_settings(self):
        self.save_profile()
        with patch.object(lab_ssh, "connect") as connect, patch.object(workflow, "rrul_tools"), \
                patch.object(lab.iperf3, "resolve_address", return_value="192.0.2.10"), \
                patch.object(workflow, "benchmark") as benchmark, patch.object(lab, "sleep") as pause, \
                redirect_stdout(StringIO()):
            session = connect.return_value.__enter__.return_value
            session.request.side_effect = [(0, RUNTIME), (0, RUNTIME),
                                           (0, ["interface\twlan1"]), (0, RUNTIME), (0, RUNTIME),
                                           (0, ["interface\twlan1"])]

            def trial(**options):
                before, after = options["runtime_capture"]
                self.assertEqual(lab_runtime.comparison(before, after())[0], "stable")
                self.assertEqual(options["remote_snapshot"]("none"), "interface\twlan1")
                self.assertEqual(options["firmware"], "OpenWrt 25.12 r123")
                self.assertEqual(options["rrul_options"], {"delay": 5, "step_size": .2, "ip_version": 4})

            benchmark.side_effect = trial
            self.assertEqual(cli.main(["test", "--role", "ap", "--repeat", "2"]), 0)
            self.assertEqual(benchmark.call_count, 2)
            connect.assert_called_once()
            pause.assert_called_once_with(0)

        args = flent.command("flent", "result", rcfile="rc", target="2001:db8::1", length=60,
                             title="trial", delay=5, step_size=.5, ip_version=6)
        self.assertEqual(args[-5:], ["--delay", "5", "-6", "--step-size", "0.5"])


    def test_guided_run_saves_measured_report_and_runtime(self):
        data = fixture()
        data["rrul"]["plots"] = {"throughput_max_mbps": 2500}
        self.save_profile(data)
        events = []

        def observe_device(operation, *, timeout):
            events.append(operation)
            return 0, RUNTIME

        def collect(executable, run, log, **options):
            events.append("collect")
            self.assertEqual(options["target"], "192.0.2.10")
            series = {f"TCP {direction} {marking}": {"UNITS": "Mbits/s", "MEAN_VALUE": 25}
                      for direction in ("download", "upload") for marking in rrul_report.CLASSES}
            origin = 1700000000
            samples = [{"t": origin + offset, "val": value} for offset, value in ((1, 2), (6, 8), (9, 15))]
            raw = run / "test.flent"
            observe.save_json(raw, {"metadata": {"NAME": "rrul", "LENGTH": 60, "TOTAL_LENGTH": 70, "STEP_SIZE": .2,
                              "T0": "2023-11-14T22:13:20Z", "SERIES_META": series},
                              "raw_values": {"Ping (ms) ICMP": samples}})
            return raw

        def combined(args, *, check):
            args[-1].write_bytes(b"synthetic plot")

        with patch.object(lab_ssh, "connect") as connect, patch.object(workflow, "RESULTS", self.root / "results"), \
                patch.object(workflow, "rrul_tools", return_value=("flent", "magick")), \
                patch.object(lab.iperf3, "resolve_address", return_value="192.0.2.10"), \
                patch.object(flent, "collect", side_effect=collect), patch.object(flent, "render", return_value=[]) as render, \
                patch.object(workflow.subprocess, "run", side_effect=combined), \
                patch.object(workflow, "benchmark_platform", return_value="linux"), \
                patch.object(wireless, "linux_client", return_value=(
                    {"interface": "eth0", "adapter_id": "eth0"}, {}, "wired-or-virtual")), \
                patch.object(wireless, "privacy_key", return_value=b"synthetic"), redirect_stdout(StringIO()):
            connect.return_value.__enter__.return_value.request.side_effect = observe_device
            self.assertEqual(cli.main(["test", "--role", "router", "--repeat", "2"]), 0)

        self.assertEqual(events, ["runtime-router", "collect", "runtime-router"] * 2)
        self.assertEqual(render.call_count, 2)
        for call in render.call_args_list:
            self.assertEqual(call.kwargs["throughput_bounds"], "2500,0")
            self.assertEqual(call.kwargs["latency_bounds"], "1000,0")
            self.assertTrue(call.kwargs["aggregate"])
        reports = []
        for run in (self.root / "results").iterdir():
            self.assertRegex(run.name, r"^rrul-device-a-router-\d{8}-\d{4}-OpenWrt-25\.12-sqm-on(?:-\d+)?$")
            self.assertEqual((run / "status.txt").read_text().strip(), "complete")
            self.assertEqual(observe.read_json(run / lab_runtime.ARTIFACT)["status"], "stable")
            reports.append((run / rrul_report.REPORT_NAME).read_text(encoding="utf-8"))
        self.assertTrue(all("Non-Wi-Fi client path" in report for report in reports))
        self.assertEqual(sum("OpenWrt 25.12 r123 (2)" in report for report in reports), 1)

    def test_runtime_changes_are_excluded_but_saved_runs_remain_visible(self):
        measurements = []
        for name, first, last in (("stable-1", "Y", "Y"), ("stable-2", "Y", "Y"),
                                  ("other", "N", "N"), ("changed", "Y", "N")):
            directory = self.root / name
            directory.mkdir()
            read = lambda value: lab_runtime.parse(RUNTIME + [f"wed.mt7915e\t{value}"], "router")
            with lab_runtime.capture(directory, "router", read(first), lambda: read(last)):
                pass
            metrics = {key: 10 for key, *_ in rrul_report.METRICS}
            info = {"role": "router", "firmware": "OpenWrt", "device": "unit", "configuration": "lab",
                    "length_seconds": "60", "device_runtime": lab_runtime.ARTIFACT}
            measurements.append(rrul_report.Measurement(directory, info, {"STEP_SIZE": .2}, metrics))
        page = rrul_report.render(measurements[0], measurements, [])
        self.assertIn("Run range 10.0–10.0", page)
        self.assertIn("WED parameter on", page)
        self.assertIn("WED parameter off", page)
        self.assertIn("firmware or device settings changed during load", page)
        self.assertIn("Loaded ICMP p99", page)


UCI_FIXTURE = '''
import json, os, shlex, sys
from pathlib import Path
args = sys.argv[1:]
root = Path(os.environ["LAB_TEST_ROOT"])
conf = root / "etc/config"
if "-c" in args:
    conf = Path(args[args.index("-c") + 1])
    args = args[5:]
args = [arg for arg in args if arg not in ("-q", "-X")]
command, *keys = args
path = conf / "wireless"
data = json.loads(path.read_text())
if command == "show":
    for key, value in data.items():
        print(f"wireless.{key}={value}")
elif command == "get":
    print(data[keys[0][9:]])
elif command == "batch":
    for line in sys.stdin:
        _, value = shlex.split(line)
        key, val = value.split("=", 1)
        data[key[9:]] = val
    path.write_text(json.dumps(data))
elif command == "changes" and (root / "pending").exists():
    print("wireless.radio0.channel=auto")
'''

SHELL_FIXTURE = '''
id() { printf '0\\n'; }
wifi() { printf '%s\\n' "$*" >>"$LAB_TEST_ROOT/wifi.calls"; }
uci() { "$LAB_TEST_PYTHON" "$LAB_TEST_ROOT/uci.py" "$@"; }
sleep() { :; }
ubus() {
    case "$2" in
        hostapd.wlan0) printf '1\\n';;
        hostapd.wlan1) printf '100\\n';;
    esac
    return 0
}
jsonfilter() {
    read -r payload
    case "$2" in
        @.radio*.up) printf 'true\\n';;
        @.radio0.interfaces*) printf 'wlan0\\n';;
        @.radio1.interfaces*) printf 'wlan1\\n';;
        @.status)
            if [ "$payload" = 100 ] && [ -f "$LAB_TEST_ROOT/fail" ]; then
                printf 'DFS\\n'
            else
                printf 'ENABLED\\n'
            fi ;;
        @.channel) printf '%s\\n' "$payload" ;;
    esac
}
'''


@unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "requires a local POSIX shell")
class LabDeviceShellTests(unittest.TestCase):
    def test_apply_selects_the_right_ap_and_restores_after_startup_failure(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = root / "etc/config/wireless"
            config.parent.mkdir(parents=True)
            (root / "tmp").mkdir()
            (root / "uci.py").write_text(UCI_FIXTURE)
            for dev in ("wlan0", "wlan1"):
                flags = root / "sys/class/net" / dev / "flags"
                flags.parent.mkdir(parents=True)
                flags.write_text("0x1003\n")
            vendor = root / "lib/netifd/wireless/mtwifi.sh"
            vendor.parent.mkdir(parents=True)
            vendor.touch()
            data = fixture()
            data["wifi"].update(country="SE", startup_timeout=30)
            profile = lab_profile.validate(data, action="apply")
            script = (SHELL_FIXTURE + lab_ssh.remote_script()).replace("/etc/config", str(root / "etc/config"))
            for path in ("/tmp/netbench-", "/sys/class/net/", "/lib/netifd/wireless/"):
                script = script.replace(path, str(root) + path)
            env = {**os.environ, "LAB_TEST_ROOT": str(root), "LAB_TEST_PYTHON": sys.executable}

            def apply_fixture(selected_profile=profile):
                request = "\n".join((script, lab_ssh.SCRIPT_END, "apply", *selected_profile.apply_lines(), ""))
                return subprocess.run(["sh", "-c", lab_ssh.BOOTSTRAP], input=request,
                                      capture_output=True, text=True, env=env, timeout=30, check=True).stdout

            for driver in ("mac80211", "mtwifi"):
                original = {"radio0": "wifi-device", "radio0.type": driver, "radio0.band": "2g",
                            "radio1": "wifi-device", "radio1.type": driver, "radio1.band": "5g",
                            "ap0": "wifi-iface", "ap0.device": "radio0", "ap0.mode": "ap", "ap0.network": "lan",
                            "ap1": "wifi-iface", "ap1.device": "radio1", "ap1.mode": "ap",
                            "ap1.key": "old synthetic password"}
                initial = json.dumps(original)
                config.write_text(initial)
                response = apply_fixture()
                self.assertIn("NETBENCH_READY\n", response)
                self.assertIn("NETBENCH_END\t0\n", response)
                self.assertNotIn(KEY, response)
                result = json.loads(config.read_text())
                self.assertEqual(result["ap1.key"], KEY)
                self.assertEqual(result["ap0.network"], "lan")
                self.assertEqual(result["radio1.htmode"], "HE80")
                self.assertEqual(result["radio0.disabled"], "0")
            for marker, expected in (("pending", 27), ("fail", 31)):
                config.write_text(initial)
                (root / marker).touch()
                self.assertIn(f"NETBENCH_END\t{expected}\n", apply_fixture())
                self.assertEqual(config.read_text(), initial)
                (root / marker).unlink()

            # An exact SSID match selects the second AP and preserves the first.
            multiple = {**original, "ap1.ssid": "Primary", "second": "wifi-iface", "second.device": "radio1",
                        "second.mode": "ap", "second.ssid": data["wifi"]["5ghz"]["ssid"]}
            config.write_text(json.dumps(multiple))
            self.assertIn("NETBENCH_END\t0\n", apply_fixture())
            result = json.loads(config.read_text())
            self.assertEqual(result["second.key"], KEY)
            self.assertEqual(result["ap1.key"], original["ap1.key"])

            # Renaming or duplicate SSIDs require an explicit section choice.
            for ssid in ("Other", data["wifi"]["5ghz"]["ssid"]):
                ambiguous = json.dumps({**multiple, "ap1.ssid": ssid, "second.ssid": ssid})
                config.write_text(ambiguous)
                response = apply_fixture()
                self.assertIn("NETBENCH_END\t25\n", response)
                self.assertIn("ap_radio\tradio1\n", response)
                self.assertIn("ap_interface\tap1\n", response)
                self.assertIn("ap_interface\tsecond\n", response)
                self.assertNotIn(KEY, response)
                self.assertEqual(config.read_text(), ambiguous)

            data["wifi"]["5ghz"].update(interface="second", ssid="Renamed")
            self.assertIn("NETBENCH_END\t0\n", apply_fixture(lab_profile.validate(data, action="apply")))
            result = json.loads(config.read_text())
            self.assertEqual(result["second.ssid"], "Renamed")
            self.assertEqual(result["ap1.ssid"], multiple["second.ssid"])
