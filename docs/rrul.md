# RRUL firmware comparisons

Use the same physical device throughout a firmware comparison and give it a consistent ID with `--device`. Use `--role ap` for a bridged access point or `--role router` for a routing device. Set `--firmware` to a name you will reuse for that exact build, such as `OpenWrt 25.12.x`, `MilkFlint <release>`, or `ImmortalWrt 25.12 + mt_wifi`. Add the exact version or build ID when you want to distinguish builds of the same firmware. The labels describe the device and firmware you tested.

## Run comparisons

For password-prompted SSH, automatic device settings capture, and repeated tests with only a role argument, see the [profile-driven workflow](lab.md).

Use an authorized wired netserver reachable from the Wi-Fi client. In AP mode, place the server on the same VLAN so the AP bridges between its radio and wired LAN. In router mode, place the server on the wired side of the routed path you want to measure. A WAN target adds upstream constraints and should have its own setup label.

Run from WSL2 after [installing Flent and netperf](installation.md). Set the device ID and exact firmware label as prompted. This example holds role, target and setup label constant.

```bash
read -r -p 'Device ID: ' device
read -r -p 'Firmware name and build: ' firmware
read -r -p 'Wired netserver IP address or hostname: ' server
uv run --locked netbench.py benchmark --device "$device" --role ap \
  --firmware "$firmware" --config wifi5-80mhz-sqm-off --target "$server" --length 60
```

Run the same command after changing firmware with the new firmware label. Keep `--config` the same for comparable setups. Use a different label when you change the band, channel width, client, topology, or settings such as SQM. If you omit `--config` on a run with a role and firmware, it defaults to `default`. Firmware labels apply to standard RRUL. Native Windows iperf3 also accepts `--role ap` with the usual `--config`.

A labeled run uses the folder format `rrul-DEVICE-ROLE-YYYYMMDD-HHMM-FIRMWARE[-DETAIL]` in the benchmark client's local timezone. The run metadata records the UTC start time, full firmware label and setup. The folder uses a shortened firmware label and skips the generic setup names `lab` and `default`. Guided router runs with a generic setup use `sqm-on` when a shaping queue is observed on an enabled SQM interface, or `sqm-off` when no SQM instance is enabled and no CAKE or HTB queue is observed. A collision in the same minute adds `-02`, then `-03` and so on. The compressed Flent capture is stored as `rrul-flent.gz`. Older capture names still work with reporting and replotting.

Each completed labeled run retains the Flent capture and PNG plots and generates `firmware-report.html` in its result directory. Open it in your browser. The report uses completed runs in the same results parent that match the device, role, setup label, target, duration, platform, Flent rcfile contents, and saved Flent settings including the client hostname, Flent version, IP version, sample interval, and TCP congestion control. Keep the same `--output-dir` if you override it. Unlabeled runs remain available through `compare` for side-by-side PNG plots.

The HTML report charts the median across repeats for each firmware and links each individual run to its plots. Each run's download and upload totals sum the four Netperf TCP means per direction. The latency columns show the idle median, loaded median and loaded p95 calculated from raw ICMP replies. The report uses Flent's nominal TCP load window, which starts after the baseline and ends before the recovery interval. Late or missing replies can make the latency percentiles look better. Check the reply counts and the raw ping plot alongside p95. [Flent RRUL methodology](https://flent.org/tests.html#the-realtime-response-under-load-rrul-test) · [Flent test options](https://flent.org/options.html#test-configuration-options)

An explicit AP run saves `wireless.json` before and after the load. The report shows observed settings and separates incompatible, legacy, and unverified captures. A changed association, wrong route, or mismatch is excluded from wireless medians. See [wireless collection and privacy](wireless.md).

After collecting more runs, refresh any labeled run's report offline. Use the actual path printed by the benchmark.

```bash
uv run --locked netbench.py firmware-report 'results/RUN_DIRECTORY'
```

## RRUL settings for Wi-Fi

- Use `--length 15` for a quick connectivity check. Start a firmware comparison with **60 seconds** at Flent's default **0.2-second** sampling interval. Try 120 seconds for every firmware in a separate set if the Wi-Fi rate or queues are still settling during the 60-second run.
- Run at least three repeats per firmware, preferably five. Alternate the order when practical and wait for idle latency to return to baseline between runs. Keep the client position and adapter, radio band, channel, width, wired link, server, and competing traffic consistent. Record the SQM and offload settings so you can explain differences.
- Use the standard RRUL traffic mix throughout a comparison. It exercises simultaneous upload and download with different traffic classes. If you want to isolate which direction causes spikes, run separate upload-only and download-only tests and use them as supporting evidence.
- Prefer lower loaded p95 with comparable throughput and reply counts. Keep autoscaling for inspection or use the same fixed bounds for both sets of PNGs. The HTML report reads the raw capture, so clipping a PNG does not change the report.

Reports and plots may reveal private network details. Review them before sharing.
