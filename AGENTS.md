# Agent instructions

## Purpose and scope

Build a reproducible network performance benchmarking toolkit for Windows. Use WSL2 for Flent RRUL and Windows Python for iperf3 with ICMP probes. Do not assume a final repository or CLI name. Keep the architecture tool-agnostic where practical.

## Working agreements

- Read `README.md`, `docs/architecture.md` and `docs/roadmap.md` before substantial changes.
- Prefer small, reviewable changes. Preserve behavior and raw benchmark data; document intentional interface changes.
- Do not hardcode personal devices, targets, private IPs, credentials or local paths. Never publish result files or automatically sanitize and upload them; require explicit review.
- No live network load, remote server actions, package installation, router changes or privileged commands during automated tests without explicit authorization. Use mocks or synthetic inputs. Do not change firewall, routing or traffic shaping automatically.
- Use Bash (not POSIX sh) with quoted expansions, arrays and explicit error handling; avoid parsing `ls`, eval and unsafe globbing. Keep LF line endings and support paths with spaces. Prefer Python for future structured orchestration.
- Keep collection separate from analysis. A plot must not silently rerun a measurement. Preserve raw files, use unique result directories and make failure visible. Do not compare incomplete runs as successful.
- Confirm upstream CLI flags and config behavior against official tool documentation; distinguish verified behavior from proposals. Record versions and platform limits when making performance claims.
- Maintain backward compatibility when reasonable; update README, help and tests when behavior changes. Do not introduce dependencies or new features without a clear benefit.
- Before finishing, run `uv run --locked python -m unittest discover -s tests -v`. If shell wrappers changed, check them with `bash -n`. Inspect changes for secrets, generated files and platform-specific assumptions. Report tests actually run and any blockers.

## Reusable tasks

Only execute tasks when requested. To review and improve agent instructions, follow `docs/tasks/maintenance/review-agent-instructions.md`. Task files supplement, not override, these instructions or the user's explicit direction.
