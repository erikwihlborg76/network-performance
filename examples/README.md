# Example workflows

Run these examples in the WSL2 shell after [setting up Flent](../docs/installation.md). Enter the authorized netserver address. Replace the run IDs with the actual paths printed by the benchmark.

```bash
read -r -p 'netserver IP address or hostname: ' server
# SQM comparison with fixed axes (avoid clipping your own link speed or RTT).
uv run --locked netbench.py benchmark --backend rrul --device router-a --config sqm-on --target "$server" --length 60 --throughput-bounds 1000,0 --latency-bounds 50,0
# Change the configuration on the router manually before the next test.
uv run --locked netbench.py benchmark --backend rrul --device router-a --config sqm-off --target "$server" --length 60 --throughput-bounds 1000,0 --latency-bounds 50,0
uv run --locked netbench.py compare results/rrul-router-a-sqm-on-RUN_ID results/rrul-router-a-sqm-off-RUN_ID
```

For Wi-Fi evaluation, use a wired netserver, keep radio conditions consistent and label the client or AP configuration. An iperf3-specific profile is planned, not implemented. Avoid publishing real benchmark artifacts unless reviewed for private metadata.
