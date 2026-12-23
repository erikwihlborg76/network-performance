# Wireless evidence for AP runs

A run explicitly labeled `--role ap` saves `wireless.json` before and after the traffic generator. The first observation is written before load begins. The second is attempted even when the load fails or is interrupted. The two samples document the endpoints of the trial. A roam or channel switch that reverses between the observations can go undetected.

## Run an AP benchmark

In WSL2, from a client associated with the test AP, target an authorized wired netserver on the same VLAN. Set `device`, `firmware`, `setup` and `server` to your own values.

```bash
uv run --locked netbench.py benchmark --device "$device" --role ap \
  --firmware "$firmware" --config "$setup" --target "$server" --length 60
```

On native Windows with iperf3 installed, set `$device`, `$setup` and `$server` in PowerShell.

```powershell
uv run --locked --extra iperf3 netbench.py benchmark --backend iperf3 --device $device --role ap --config $setup --target $server
```

iperf3 requires `--config`. Use standard RRUL for firmware labels and automatic firmware comparison reports. Router and unlabeled benchmarks do not query Wi-Fi.

Inspect a capture and refresh the firmware report using the run directory printed by the benchmark.

```bash
python3 -m json.tool "$run/wireless.json"
uv run --locked netbench.py firmware-report "$run"
```

## Route and association evidence

The AP workflow resolves the target once and uses that address for the observation and load. On native Windows, the collector selects the route adapter using structured PowerShell and queries that interface through Native Wi-Fi. It reads cached matching BSS information when Windows supplies it. The collector does not start a scan or change location settings. Access denied, disconnected adapters, and virtual or wired interfaces are recorded. Windows may require location permission for current association details. [Microsoft Native Wi-Fi and location](https://learn.microsoft.com/en-us/windows/win32/nativewifi/wi-fi-access-location-changes) · [Native Wi-Fi association attributes](https://learn.microsoft.com/en-us/windows/win32/api/wlanapi/ns-wlanapi-wlan_association_attributes)

In WSL2, the host observation relies on Windows interop. In mirrored mode the Windows route source and Linux route source must agree for a verified route. In NAT mode the collector shows the Windows host candidate as unverified. Disabled interop, VPNs and ambiguous routes cannot establish the physical path. Native Linux uses `ip route get` and the selected interface's `iw` link state. It reads authentication and cipher from `wpa_cli status` when available for that association. [WSL networking](https://learn.microsoft.com/en-us/windows/wsl/networking) · [Linux iw documentation](https://wireless.docs.kernel.org/en/latest/en/users/documentation/iw.html)

The client observation includes the channel, PHY rates and signal data that the platform exposes. Windows signal quality and RSSI are separate values. Client width represents reported link information. AP operating width and configured width are separate fields. Missing fields are null and listed in each observation.

## Optional OpenWrt observation

Copy [wireless.example.json](../config/wireless.example.json) to `config/wireless.local.json`. Replace the device key with your benchmark device ID. Set `ssh_alias` to a trusted SSH config alias for the AP management interface. Use a known host key and login via key or agent. The collector uses a bounded batch connection and a fixed set of read-only commands. Its server target remains the wired netserver. Omit the alias to keep local-only capture. To use a different local file, set `NETBENCH_WIRELESS_CONFIG` to its path.

The observer matches the client BSSID to an AP interface, then records selected UCI radio and SSID settings separately from runtime. For example, a radio configured for auto channel can be operating on channel 100. OpenWrt's `iw` provides runtime data where supported. The read-only `ubus call iwinfo info` fallback exposes only the fields supported by the installed vendor driver and rpcd plugin. A missing runtime field remains unknown. Tested-station retry counts come from a targeted station query where supported. [OpenWrt iwinfo RPC source](https://github.com/openwrt/rpcd/blob/master/iwinfo.c)

SSID and BSSID use stable pseudonyms by default. Keep the generated `wireless-key.local.json` private alongside the local configuration. On Windows, keep its directory under your usual private filesystem permissions. Setting `clear_identifiers` to `true` in the local file includes clear identifiers in the artifacts. Populate `bssids` only with BSSIDs you have verified belong to the same test AP. That explicit mapping allows comparisons across firmware that changes the AP BSSID. It still excludes a roam within a trial.

The HTML report separates verified setups, unverified observations and legacy captures. A changed channel, association, route or incompatible AP match is visible alongside the run and excluded from medians. Different firmware drivers, PHY rates or signal readings remain contextual. Unknown settings stay visible in the before and after details. See the [synthetic wireless example](../examples/wireless.synthetic.json). Keep snapshots private.
