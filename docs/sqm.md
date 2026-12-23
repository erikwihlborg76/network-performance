# Local wired SQM capacity lab

This suite measures how much TCP payload a router can forward through IPv4 NAT and SQM while controlling latency. The 880/880 question refers to simultaneous traffic in one `rrul_be` trial. Configured shaper rate and measured payload rate are distinct. An upstream ISP queue is a separate experiment.

```mermaid
flowchart LR
    Client["Wired Windows client running WSL2"]
    DUT["Router under test with IPv4 NAT and SQM"]
    Bridge["Main LAN and Proxmox Linux bridge"]
    Guest["Debian 13 bridged guest with netserver and iperf3"]
    Client -->|Test router LAN| DUT -->|Ethernet WAN| Bridge --> Guest
    Client -.->|Direct control with test router bypassed| Bridge
```

## Prepare the lab manually

1. Attach a Debian 13 VM or LXC guest to the externally connected Proxmox Linux bridge. Assign the guest an IPv4 address on the main LAN. Leave the external gateway and Proxmox host settings as they are for this local path. For an LXC, use a bridged veth interface. For a VM, attach its NIC to that same bridge. [Proxmox networking](https://pve.proxmox.com/pve-docs/chapter-sysadmin.html#sysadmin_network_configuration) · [Proxmox container network options](https://pve.proxmox.com/pve-docs/pct.1.html)
2. Install netperf with demo mode and iperf3 on the guest. Start `netserver` and `iperf3 --server` if they are not already running. Check `ss -ltn` for their configured listeners, normally TCP 12865 and 5201. Netperf negotiates additional TCP and UDP connections. Permit those and ICMP between the authorized endpoints. IRTT is optional for general Flent experiments. The required suite uses standard ICMP and the UDP series supplied by `rrul_be`. [Netperf connections](https://hewlettpackard.github.io/netperf/doc/netperf.html#The-Design-of-Netperf) · [iperf3 invocation](https://software.es.net/iperf/invoking.html)
3. Keep the test router LAN on a separate IPv4 subnet. Wire the router WAN and guest into the main LAN. Enable IPv4 NAT and the normal firewall. Apply SQM manually on the effective WAN device. Start with hardware and software flow offload disabled and keep acceleration fixed throughout the main comparison. Collect the wired control with the client attached directly to the main LAN first. Give an accelerated baseline its own plan and suite. [SQM scripts](https://github.com/tohojo/sqm-scripts)
4. Reconnect the client only to a LAN port on the test router. Disable competing client paths manually for the test window. Check `ip route get "$server"` in WSL and `Find-NetRoute -RemoteIPAddress $server` in Windows PowerShell. A WSL NAT gateway is virtual. Verify the Windows Ethernet route uses the expected LAN gateway. During a trial, check `ss -tn` on the guest to confirm that its peer is the router's WAN IPv4 address. A ping establishes reachability only.

Install [the usual WSL2 Flent dependencies](installation.md) and a Linux iperf3 build with `--bidir`. The suite's iperf3 ceiling trials save JSON and do not require the Python plotting extra. The standalone Windows iperf3 benchmark still uses that extra.

## Plans and commands

The examples use documentation addresses. Copy the relevant example into an ignored `*.local.json` file and replace the target, gateway, expected guest-observed WAN source, firmware, link rates and the other operator-entered settings. Observe and record significant competing traffic. The quick plan uses 100, 250, 500 and 880 Mbps. The extended plan covers 100 through 950 Mbps including intermediate rates. The smoke plan is exploratory. The confirmation plan uses 120-second trials for 880 and the next higher rate. Edit its pair list if your first sweep finds a different boundary.

```bash
uv run --locked netbench.py sqm --plan config/sqm.example.json --dry-run
cp config/sqm.example.json config/sqm.local.json
cp config/sqm.smoke.example.json config/sqm-smoke.local.json
# After filling in the private plans, run an explicitly exploratory smoke trial.
uv run --locked netbench.py sqm --plan config/sqm-smoke.local.json --rate 100 --exploratory

# On the direct wired path, save the endpoint controls.
uv run --locked netbench.py sqm --plan config/sqm.local.json --stage control
# Behind the router, use the actual control path printed by the previous command.
uv run --locked netbench.py sqm --plan config/sqm.local.json --control-from "$control" --ssh

# Run only 880/880 in the same suite after collecting its baseline and 100 Mbps proof.
uv run --locked netbench.py sqm --resume "$suite" --rate 880 --ssh
uv run --locked netbench.py sqm-report "$suite"
```

Use `--ssh` only after configuring the router alias in the private plan. The main sweep prompts before each manual setting and evaluates the 100 Mbps proof before advancing to higher rates. It runs normal, reverse and bidirectional four-stream iperf3 controls, then Flent `tcp_ndown`, `tcp_nup` and `rrul_be` in sequence. Enable `include_rrul` for a separate classified traffic workload. Each workload uses the same server and paths. No iperf3 load runs during Flent.

Pass `--stage baseline` and then resume at `--rate 100` to work one setting at a time. An unattended invocation requires one `--stage` or `--rate` and `--confirm-setting`. Use `--confirm-path` only after you have already verified the applicable direct path or guest-observed WAN source. A blank prompt answer saves the evidence as unknown. Resume keeps completed attempts and writes a new directory for each unfinished repetition. It asks for confirmation again when resuming unfinished trials at a setting.

The defaults are three repeats, 60 seconds of load, 10 seconds of Flent baseline and 10 seconds of Flent recovery. The suite also waits the configured cooldown after a trial has finished. The first five seconds of load are omitted from SQM steady-state analysis, including the iperf3 receiver summaries. A dry run performs no route, DNS, SSH or installed-tool checks. It shows the requested order and the nominal time including Flent baseline, recovery and intertrial waits.

## Shaping evidence

For automatic observations, set a trusted OpenSSH config alias and explicitly pass `--ssh`. The probe uses key or agent authentication, strict host-key checking, fixed read-only commands and timeouts. It discovers the effective WAN device from OpenWrt interface status and tries to resolve the download IFB from the WAN ingress redirect. Set `router.upload_device` and `router.download_device` explicitly when detection is ambiguous. For CAKE the root counter is used. For HTB plus fq_codel the HTB root is counted once. The saved counters include bytes, drops, marks and overlimits when reported. Resets, a changed qdisc, and low load-related byte counts reduce confidence. Drops and overlimits alone do not fail a trial.

Without SSH, you can pass `--manual-queues "$snapshots"`. Provide JSON files named `<stage>-<workload>-r<N>-before.json` and `<stage>-<workload>-r<N>-after.json`. For example, at 100 Mbps the first simultaneous trial uses `100-100-rrul_be-r1-before.json`. Collect the before sample just before the load, and the after sample immediately when load exits. Each file needs an ISO timestamp with UTC offset in `observed_at`, `wan_device`, `upload_device`, `download_device` and `qdiscs` containing the array from `tc -s -j qdisc show`. An optional `configured_mbps` object records inspected down and up rates under the keys `download` and `upload`. The snapshot time must bracket the trial within 30 seconds. For snapshots collected alongside a running trial, use its full printed attempt directory name as the filename prefix and attach the pair afterward with `netbench.py sqm-report "$suite" --manual-queues "$snapshots"`. That keeps the original observation files. If you cannot gather evidence, use `--exploratory` to keep the data without certifying a pass.

At 100 Mbps, unshaped trials and endpoint controls must have shown higher capacity. TCP throughput should respect the cap and the queue byte deltas should account for the load. A near-gigabit result with flat shaper counters is evidence of a bypass. Check HNAT and other flow acceleration, the active WAN interface and the IFB redirect manually. The SSH sampler also records per-core `/proc/stat` deltas, including softirq. Check the busiest core's p95 and sustained utilization. Router timestamps need to be synchronized for CPU samples to align with the client load window.

## Read the report

`summary.md`, `summary.csv` and `summary.json` distinguish trial completion, performance, and available verification evidence. Trial directories retain commands, timing, raw logs, queue observations and the meaningful Flent plots. The report uses overlapping time intervals of the actual Netperf flow samples. It sums concurrent constituents only and leaves gaps out of the observed time and coverage. Raw ICMP replies establish idle p50 and loaded p50, p95 and p99. Added latency is the loaded percentile minus idle p50. UDP latency stays separate. Loss appears only when sent and received counts are available. Sparse samples can hide queueing or inflate a throughput estimate, so the policy checks coverage. Suite plots use autoscaling. No configured chart bounds clip the plotted samples.

The example's **90% payload goal** gives 792 Mbps each direction at a configured 880/880. It is an editable measurement goal. It does not predict framing or ACK overhead. Set `policy.accepted` after reviewing the goal for your link or supply explicit workload goals in `policy.payload_mbps`, keyed by rates such as `"880,880"`. Values are down/up Mbps pairs. The starting latency thresholds are added p95 at most 10 ms and added p99 at most 25 ms. All required repetitions must pass, including both directions in the same `rrul_be` trial. A slow direct wired control or unshaped router can make shaping capacity inconclusive. The default `control_headroom` requires both baselines to clear the payload goal by 2%. The measured link rate and a saturated core provide context when a 1 GbE ceiling is suspected.

A passing highest tested rate is a lower bound when all tested rates pass. The report identifies the next higher measured failure, flags non-monotonic results and keeps absent 880/880 measurements untested. The suite preserves local evidence and never adjusts device settings.
