# Development roadmap

## Phase 1 — Establish the repository

- [ ] Choose repository name and update title if desired.
- [ ] Review license, privacy rules and public file contents.
- [x] Add Bash workflow, example configuration, documentation and offline tests.
- [x] Move orchestration to Python and keep existing shell commands as wrappers.
- [ ] Commit and push after reviewing staged files.

## Phase 2 — Stabilize and validate

- [ ] Run real end-to-end RRUL tests in WSL2.
- [ ] Validate compatible netperf builds and Flent versions; document tested versions.
- [ ] Validate fixed axes, rendering and error cases with real data.
- [ ] Add offline replot command, optional repeat runs and richer metadata collection (privacy-aware).
- [ ] Add device and benchmark profile configuration and structured result manifests.
- [ ] Test comparison consistency and report warnings for mismatched axes or duration.

## Phase 3 — Expand

- [x] Add an iperf3 bidirectional TCP profile with concurrent ICMP probes.
- [x] Generate automatic RRUL firmware comparison reports by device and role.
- [x] Record route-specific wireless observations and add a local wired SQM suite.
- [ ] Validate wireless capture and SQM verdicts on the hardware lab.
- [ ] Validate the iperf3 profile with real Windows endpoints.
- [ ] Add iperf3 UDP and Wi-Fi benchmark profiles.
- [ ] Add latency, loss and jitter analysis, repetition statistics and regression checks.
- [ ] Generate standalone HTML reports and machine-readable summaries.
- [ ] Add safe export/sanitization workflow and synthetic examples.
