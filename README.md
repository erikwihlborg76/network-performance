# Network Performance Benchmarking Toolkit

Reproducible throughput and latency-under-load benchmarks for router and SQM comparisons. Run Flent RRUL in WSL2 or use iperf3 from Windows PowerShell.

## Repeat Wi-Fi and firmware tests

Use an interactive WSL2 shell with uv, OpenSSH, Flent, and Netperf. Set up a reachable, authorized netserver on a separate host. [WSL2 and netserver setup](docs/installation.md)

### 1. Create your private profile

From the repository root, copy the example to the ignored `config/local/` directory.

```bash
mkdir -p config/local
cp -n config/lab.example.json config/local/lab.json
chmod 600 config/local/lab.json
```

Edit `config/local/lab.json` and fill in these settings.

| Setting | What to enter |
| --- | --- |
| `device` | A consistent ID for the same hardware across firmware installs |
| `ssh.host` | The device's management IP, hostname, or SSH alias. Set `ssh.user` and `ssh.port` if needed. |
| `wifi.country` | The two-letter country code for the device's location. Use `null` to keep the configured country. |
| `wifi.2.4ghz` | Set `ssid` and `password`. Defaults are WPA2, channel 1, and 20 MHz. |
| `wifi.5ghz` | Set `ssid` and `password`. Defaults are WPA2/WPA3 transition mode, channel 100, and 80 MHz. |
| `rrul.netperf_server` | The netserver IP or hostname. Set `rrul.roles.ap.netperf_server` or `rrul.roles.router.netperf_server` when the roles use different servers. |

### 2. Apply Wi-Fi settings

Connect to the device over Ethernet so the SSH session can survive the radio restart. OpenSSH saves new device keys on first connection. If a clean firmware flash replaces the key, use `wifi-apply --refresh-host-key` to paste the AP's public host key from a trusted console. Preview the profile, then apply it. [Refresh the SSH host key after a firmware flash](docs/lab.md#refresh-the-ssh-host-key-after-a-firmware-flash)

```bash
uv run --locked netbench.py wifi-apply --dry-run
uv run --locked netbench.py wifi-apply
```

OpenSSH prompts for the device's SSH password. The command applies the settings and checks that both AP interfaces come up. If a band has several AP interfaces, it can select the one with an exact, unique SSID match. Set the band's `interface` to a UCI section name to select a specific AP when renaming it. It supports OpenWrt with mt76 and compatible MediaTek `mtwifi` builds that use UCI.

### 3. Run RRUL for the device's role

Use `ap` when the device bridges the Wi-Fi client to a wired netserver. Use `router` when the test traffic crosses the device's routed path. Reconnect the test client to the Wi-Fi band you want to measure after applying settings.

```bash
uv run --locked netbench.py test --role ap
# For a routed test
uv run --locked netbench.py test --role router
```

The test prompts for SSH once and defaults to three 60-second repeats. Add `--repeat 5` to override the count or `--dry-run` to preview without connecting. Either command accepts `--profile NAME` to use `config/local/NAME.json`.

### 4. Compare firmware and settings

RRUL folder names use the date and time in the benchmark client's local timezone. The compressed capture is stored as `rrul-flent.gz`.

```text
rrul-device-a-ap-20261221-2049-MilkFlint-1.0.0b9-OpenWrt-25.12/
rrul-device-a-ap-20261221-2055-ImmortalWrt-mt_wifi-25.12/
rrul-device-a-router-20261221-2110-OpenWrt-25.12-sqm-off/
rrul-device-a-router-20261221-2116-OpenWrt-25.12-sqm-on/
```

The folder skips generic setup labels such as `lab` and `default`. Guided router runs with a generic setup name use an SQM suffix when runtime evidence supports it. A second run with the same folder name in one minute gets a `-02` suffix.

Open the `firmware-report.html` path printed after each completed run. The report compares matching runs for the same role and shows download and upload throughput, loaded p95 and p99 latency, ICMP reply counts, and ranges across repeats. Device evidence includes firmware, Wi-Fi driver, transmit power, WED, and router SQM and flow offload.

For another firmware, reuse the same device ID, client, band, target, and RRUL parameters. Set `firmware_label` in the private profile when a custom build reports upstream branding. Open the latest report after collecting the new runs. [Profile setup and report interpretation](docs/lab.md)

### Compare RRUL plots side by side

Guided runs use **1200 × 450 px per panel**, with fixed axes of **0–1000 Mbps** for total download and upload and **0–1000 ms** for latency. Use 1000 Mbps for a gigabit test path. Set `rrul.plots.throughput_max_mbps` to 2500 for a 2.5 GbE test path that can exceed 1 Gbps. Set `rrul.plots.latency_max_ms` to 2000 if spikes reach the top or to 100 for a closer view of a low-latency setup. The axis limits affect the images and leave the raw measurements intact.

Use the actual run directory paths to redraw two saved RRUL runs at shared scales and place them side by side. This uses the saved data without running another test.

```bash
uv run --locked netbench.py compare --replot results/FIRST_RUN results/SECOND_RUN
```

Add `--throughput-bounds 2500,0` or `--latency-bounds 2000,0` to override the comparison axes. Select runs with the same duration and test setup for a direct comparison.

## Manual Flent RRUL in WSL2

Set up Ubuntu or Debian in WSL2, install uv inside the distribution, and prepare a reachable netserver on a separate authorized host. [WSL2 and netserver setup](docs/installation.md)

From the repository root in the WSL2 shell, install the RRUL client tools and run a short benchmark.

```bash
bash scripts/install.sh
bash scripts/install.sh --check
read -r -p 'netserver IP address or hostname: ' server
uv run --locked netbench.py benchmark --backend rrul --device router-a --config sqm-on --target "$server" --length 15
```

For an SQM comparison, change the router configuration and repeat with a different label and the same benchmark settings. Use the actual paths printed by the benchmark commands.

```bash
uv run --locked netbench.py compare results/rrul-router-a-sqm-on-RUN_ID results/rrul-router-a-sqm-off-RUN_ID
```

For comparable fixed-axis plots, add `--throughput-bounds 1000,0 --latency-bounds 50,0` to both runs. The toolkit accepts `upper,lower` values in Mbps and ms, an upper bound alone, or `,lower` for a lower bound alone. Values outside the displayed range may be clipped. Autoscaling is the default. Keep the unmodified raw results.

### Label a manual firmware run

With the `benchmark` command, use `--role ap` or `--role router` and give each build a reusable `--firmware` label. Every completed labeled RRUL run generates an offline HTML report with throughput and latency charts. It compares matching runs in the same results directory. See the [firmware comparison guide](docs/rrul.md) for a complete command and recommended Wi-Fi test settings.

## Quick start with iperf3

Use a client and a separate authorized server on opposite sides of the link you want to measure. Install iperf3 on both machines. For Windows, run this in PowerShell and open a new terminal afterward. [WinGet iperf3 manifest](https://github.com/microsoft/winget-pkgs/tree/master/manifests/a/ar51an/iPerf3)

```powershell
winget install --exact --id ar51an.iPerf3
```

Both ends need a build that supports `--bidir`. The client saves the bidirectional JSON output. The Windows package is a community build. [iperf3 command reference](https://software.es.net/iperf/invoking.html) · [Windows build details](https://github.com/ar51an/iperf3-win-builds)

On the server, start iperf3 unless an existing iperf3 service already listens on the test interface. TCP 5201 is the default test port. Allow ICMP echoes across the test path to measure latency. [iperf3 server options](https://software.es.net/iperf/invoking.html)

```text
iperf3 --server
```

On the client, install uv if needed. On Windows, you can run `winget install --exact --id astral-sh.uv` in PowerShell. From the repository root, use the commands for your shell and enter the actual iperf3 server's IP address or hostname when prompted. Keep both `--extra iperf3`, which installs the plotting extra, and `--backend iperf3`, which selects the benchmark. [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/)

```powershell
$server = Read-Host 'iperf3 server IP address or hostname'
uv run --locked --extra iperf3 netbench.py benchmark --backend iperf3 --device router-a --config sqm-on --target "$server" --length 15
```

This runs simultaneous TCP upload and download with approximately one ICMP probe per second during the iperf3 invocation. The output directory contains the original `iperf3.json`, raw `ping.log`, timestamped `ping.csv`, and individual and combined PNG plots. A blank latency sample records a probe without a measured reply. Windows `ping` reports sub-millisecond replies as `<1 ms`, which the plot shows at 1 ms. The raw ping output retains the original value. Use `--port` if your server listens on another TCP port.

A successful run has `complete` in `status.txt`. If the run fails, check `run.log` and the error in `iperf3.json` if present.

For a comparison, repeat with the same client, iperf3 build, test length, and plot bounds after changing the router configuration. Use the two directories printed by the benchmark. The `compare` command needs ImageMagick. On Windows, install it with `winget install --exact --id ImageMagick.Q16-HDRI`. [ImageMagick Windows installation](https://imagemagick.org/download/#windows-binary-release)

```text
uv run --locked netbench.py compare results/iperf3-router-a-sqm-on-RUN_ID results/iperf3-router-a-sqm-off-RUN_ID
```

Keep comparisons within the same backend. The iperf3 test measures bidirectional TCP and ICMP latency. RRUL has a different traffic mix and also measures UDP latency. [Flent test methodology](https://flent.org/tests.html#the-realtime-response-under-load-rrul-test)

Use `uv run --locked netbench.py --help` to see the available commands. Argument parsing errors use exit status 2.

### Wireless settings for AP runs

Explicit AP tests capture the route and wireless settings before and after the load. AP firmware reports use the saved evidence to separate wireless setups. Native Windows iperf3 also supports `--role ap` with `--config`. See [wireless capture and privacy](docs/wireless.md).

## Local wired SQM capacity

Use the operator-guided suite to check if a router can sustain a configured 880/880 Mbps shaper with low latency and to compare tested rates. Preview the plan without any network activity.

```bash
uv run --locked netbench.py sqm --plan config/sqm.example.json --dry-run
```

See the [local lab and operator commands](docs/sqm.md) for the direct wired control, routed baseline, queue verification, and offline reports.

## OpenWrt diagnostics

Collect and analyze a read-only SSH snapshot of a running OpenWrt router or AP. From PowerShell 7, run the following command and enter your SSH target when prompted.

```powershell
$target = Read-Host 'OpenWrt SSH target'
pwsh -File tools/openwrt-diagnostics.ps1 -Target $target
```

Raw captures and the generated Markdown and JSON reports stay in the ignored `logs/openwrt/` directory. See the [diagnostics guide](docs/diagnostics.md) for SSH setup and offline reanalysis. If Windows PowerShell blocks the script on a WSL share, use the [command for WSL checkouts](docs/diagnostics.md#run-from-windows-powershell-on-a-wsl-checkout).

### Inspect a Zyxel EX5601-T0 Factory backup

From the repository root in WSL, enter the device's SSH target. OpenSSH uses the device's trusted host key and prompts for the password if needed. The tool reads the 2 MiB Factory partition and verifies its SHA-256 before saving a backup. [OpenSSH host-key checking](https://man.openbsd.org/ssh_config#StrictHostKeyChecking)

```bash
read -r -p 'EX5601 SSH target (for example root@ap.example): ' ap
python3 tools/ex5601_power_check.py "$ap"
```

The command prints the path to a private `ex5601-*` directory in your Linux home. It contains `factory.bin`, `factory.sha256`, and `report.txt`. Add `--output-dir` to choose an existing private directory. Keep the binary and report out of Git. The binary can contain device identifiers and calibration data.

The report shows exact offsets and raw bytes for the four 2.4 GHz entries (`0x441–0x444`) and five 5 GHz groups per chain (`0x445–0x458`), including the groups for channels 36 and 100. These labels follow the [mt76 MT7976 reference](https://github.com/openwrt/mt76/blob/ddead0a725dee429bfd4a07be0402c880325ae27/mt7915/eeprom.c#L298-L339). The proprietary `mt_wifi` firmware's interpretation remains unverified.

Reinspect an existing backup offline using the path printed by the tool.

```bash
python3 tools/ex5601_power_check.py --file /path/to/factory.bin
```

## Current capabilities

- Flent RRUL and bidirectional iperf3 benchmarks with download, upload, and latency plots.
- Unique timestamped run directories; no overwriting older measurements.
- Explicit device/configuration labels, duration, target and optional graph bounds.
- RRUL firmware comparisons by device and role with automatic HTML reports.
- Route-specific wireless observations surrounding explicitly labeled AP tests.
- Operator-guided local SQM capacity trials with offline verdicts and rate summaries.
- Combined vertical report and explicit side-by-side comparison of completed runs.
- Run metadata, platform detection, and failure status.
- Mocked workflow tests that run on Windows without a live test server.

## Layout

| Path | Purpose |
| --- | --- |
| `netbench.py` | Python CLI entry point |
| `pyproject.toml`, `uv.lock` | Python project metadata and environment lockfile |
| `src/netbench/` | CLI, run management, and benchmark backends |
| `scripts/` | RRUL client installer and optional compatibility commands |
| `tools/` | OpenWrt SSH snapshot collection, offline analysis and tests |
| `config/` | Example configuration and ignored private profiles in `config/local/` |
| `tests/` | Offline automated tests |
| `docs/` | Installation, architecture, development roadmap and reusable agent tasks |
| `examples/` | Example benchmark commands |
| `results/` | Private generated artifacts (ignored except directory marker) |
| `.github/workflows/` | Offline CI |

## Privacy and safety

Targets, hostnames, timestamps, topology, hardware, routes, notes and addresses may appear in raw results, metadata or plots. Keep all generated data and local configuration out of Git unless deliberately reviewed and sanitized. Git ignore rules do not protect files already tracked, and custom output directories may not be ignored. Do not commit credentials, private paths or production infrastructure details. Run load tests only against authorized endpoints and during appropriate windows.

## Development

```powershell
uv run --locked python -m unittest discover -s tests -v
pwsh -File tools/test-openwrt-diagnostics.ps1
```

The tests use synthetic benchmark and diagnostic data. See the [agent instructions](AGENTS.md) and [roadmap](docs/roadmap.md).

## License

MIT (see [LICENSE](LICENSE)). External tools are not bundled and have their own licenses.
