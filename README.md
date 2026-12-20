# Network Performance Benchmarking Toolkit

Reproducible throughput and latency-under-load benchmarks for router and SQM comparisons. Run Flent RRUL in WSL2 or use iperf3 from Windows PowerShell.

## Quick start with Flent RRUL in WSL2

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

### Compare firmware by role

Use `--role ap` or `--role router` and give each build a reusable `--firmware` label. Every completed labeled RRUL run generates an offline HTML report with throughput and latency charts. It compares matching runs in the same results directory. See the [firmware comparison guide](docs/rrul.md) for a complete command and recommended Wi-Fi test settings.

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

## OpenWrt diagnostics

Collect and analyze a read-only SSH snapshot of a running OpenWrt router or AP. From PowerShell 7, run the following command and enter your SSH target when prompted.

```powershell
$target = Read-Host 'OpenWrt SSH target'
pwsh -File tools/openwrt-diagnostics.ps1 -Target $target
```

Raw captures and the generated Markdown and JSON reports stay in the ignored `logs/openwrt/` directory. See the [diagnostics guide](docs/diagnostics.md) for SSH setup and offline reanalysis. If Windows PowerShell blocks the script on a WSL share, use the [command for WSL checkouts](docs/diagnostics.md#run-from-windows-powershell-on-a-wsl-checkout).

## Current capabilities

- Flent RRUL and bidirectional iperf3 benchmarks with download, upload, and latency plots.
- Unique timestamped run directories; no overwriting older measurements.
- Explicit device/configuration labels, duration, target and optional graph bounds.
- RRUL firmware comparisons by device and role with automatic HTML reports.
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
| `config/` | Public example Flent rcfile; local configuration is ignored |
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
