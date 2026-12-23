# Architecture

## Current implementation

```mermaid
flowchart TD
  CLI[Python CLI] --> CFG[Explicit options and local Flent RC]
  CLI --> IPERF[iperf3 bidirectional TCP and ICMP]
  CFG --> RRUL[One live Flent RRUL run]
  RRUL --> RAW[Raw result and metadata]
  IPERF --> RAW
  RAW --> FW[Offline firmware comparison for labeled RRUL runs]
  CLI --> SQM[Operator-guided wired SQM suite]
  SQM --> RAW
  SQM --> EVIDENCE[Read-only path, qdisc and CPU evidence]
  EVIDENCE --> SUMMARY[Offline SQM reports]
  RAW --> SUMMARY
  RAW --> DL[Download plot]
  RAW --> UL[Upload plot]
  RAW --> RTT[Ping plot]
  DL --> COMB[Combined report]
  UL --> COMB
  RTT --> COMB
  COMB --> CMP[Explicit comparison of completed runs]
```

`cli.py` parses arguments and `workflow.py` owns result directories and completion status. For RRUL, the CLI runs inside WSL2, where `flent.py` launches Flent for collection and offline plotting. `iperf3.py` saves iperf3 JSON and ICMP samples before plotting with Matplotlib. uv manages the project environment on each platform.

Each benchmark creates a unique timestamped directory in the output parent. RRUL folder names use the client's local date and time, and run metadata records the UTC start time. The raw Flent file is retained alongside `download.png`, `upload.png`, `ping.png`, `combined.png`, `metadata.txt`, `run.log` and `status.txt`. Status is `running`, `complete` or `failed (exit code)`. Abrupt termination may leave `running`. Only complete runs can be compared. Comparison creates a unique directory with `comparison.png` and `sources.txt`. All artifacts stay local.

The `--device` and `--config` values are portable identifiers, not hardware detection or configuration actions. Neither router configuration nor operating system settings are changed by benchmarks. The original implementation's three separate RRUL runs have been replaced with a single run and three offline plots. Comparison order is explicitly selected rather than inferred from filename patterns.

The [RRUL firmware report](rrul.md) compares completed sibling runs using the saved Flent captures and explicit labels. Its HTML charts summarize per-firmware medians and link to individual plots. A report failure leaves a completed measurement available for offline reanalysis.

The [wireless collector](wireless.md) wraps the traffic generator for explicitly labeled AP runs. The collection step saves before and after observations in the trial directory. Offline firmware reports read those files for grouping.

The [wired SQM suite](sqm.md) reuses the Flent and iperf3 adapters. It stores a versioned plan and unique trials. The analysis module reads preserved files to compute timing, throughput, queue evidence and verdicts. SQM settings remain operator-controlled.

The [OpenWrt diagnostics tool](diagnostics.md) collects a read-only SSH snapshot independently of benchmark runs. It keeps the transcript and parsed sections under `logs/openwrt/`. Its offline analysis reads a saved capture and writes Markdown and JSON findings alongside the evidence.

## Target architecture (not implemented)

```mermaid
flowchart TD
  CLI[Python CLI] --> ORCH[Profiles and orchestration]
  ORCH --> F[Flent adapter]
  ORCH --> I[iperf3 adapter]
  ORCH --> P[Ping adapter]
  F --> R[Raw results and versioned metadata]
  I --> R
  P --> R
  R --> A[Analysis and comparisons]
  A --> H[HTML, PNG, CSV or JSON]
```

Add a versioned metadata schema, explicit offline replotting, and additional benchmark profiles. Preserve backend-specific raw artifacts and keep test adapters independent from environment-specific router control.

## Benchmark validity

Record topology, link speed, backend, tool versions, router configuration, SQM settings, and competing traffic locally as needed. Use repeated tests, stable conditions, and comparable axes. Keep benchmark methods consistent when comparing runs.
