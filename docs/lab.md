# Profile-driven Wi-Fi and RRUL

Run these commands from the repository root in an interactive WSL2 terminal. The test command uses the existing [Flent and Netperf installation](installation.md), and both commands use OpenSSH.

```bash
mkdir -p config/local
cp -n config/lab.example.json config/local/lab.json
chmod 600 config/local/lab.json
```

Edit `config/local/lab.json`. Set `device` to an ID you can reuse for the same hardware across firmware installs. Set `ssh.host` to the device's management IP, hostname, or SSH alias. Set `ssh.user` and `ssh.port` if needed. OpenSSH saves a new device host key on first connection and rejects changes to a saved key. It prompts for the device’s SSH password in the terminal. The profile stores the two Wi-Fi passwords. [OpenSSH host key checking](https://man.openbsd.org/ssh_config#StrictHostKeyChecking)

Set each band's `ssid` and `password`. Use the same values across firmware installs for a controlled comparison. The defaults are Wi-Fi 6 with 2.4 GHz WPA2 on channel 1 at 20 MHz and 5 GHz WPA2/WPA3 transition mode on channel 100 at 80 MHz. Set `wifi.country` to the country where the device is operating. A value of `null` keeps each radio's current country setting. Channel 100 requires DFS where supported. The default 150-second timeout accommodates a typical channel availability check. Increase it if your chosen channel and regulatory region require a longer wait.

Connect to the device over Ethernet when applying Wi-Fi settings so the management session can survive the radio restart.

```bash
uv run --locked netbench.py wifi-apply --dry-run
uv run --locked netbench.py wifi-apply
```

The command updates one existing AP interface on each supported radio and enables both radios and interfaces. Automatic selection matches bands and looks for one AP interface on each radio. If a radio has several AP interfaces, it selects a unique exact match for the SSID in the profile. To rename an AP or resolve duplicate matches, set the band's `interface` to the intended UCI section name. Selection errors list the available AP section names for that radio. Specify `radio` as well if there are multiple radios for that band.

Wi-Fi apply supports OpenWrt UCI with netifd on `mac80211` (including mt76) and compatible `mtwifi` builds using the MediaTek UCI converter. Both selected interfaces must come up on their expected channels. On mac80211 the command also waits for hostapd to report `ENABLED`. Vendor builds need to expose channel state through `iw` or the `iwinfo` ubus service. The command restores the previous wireless configuration if startup checks fail. A radio restart can temporarily drop SSH over Wi-Fi. If the CLI reports an unconfirmed result, allow a few minutes for the AP to come back and reconnect. If it stays unreachable, check over Ethernet before retrying. [OpenWrt Wi-Fi helper](https://github.com/openwrt/openwrt/blob/main/package/network/config/wifi-scripts/files/sbin/wifi) · [OpenWrt UCI source](https://github.com/openwrt/uci/blob/master/cli.c) · [OpenWrt hostapd status](https://github.com/openwrt/openwrt/blob/main/package/network/services/hostapd/src/src/ap/ubus.c)

## Refresh the SSH host key after a firmware flash

A clean flash can generate a different host key at the same management address. OpenSSH compares the device's key with the one saved for that address. Verify the new fingerprint from a trusted console on the AP before refreshing the saved entry. On OpenWrt with Dropbear, display the ED25519 public key and fingerprint on the AP's console. [OpenWrt Dropbear key locations](https://github.com/openwrt/openwrt/blob/main/package/network/services/dropbear/Makefile#L886-L897) · [Dropbear key manual](https://github.com/mkj/dropbear/blob/main/manpages/dropbearkey.1#L456-L460)

```sh
dropbearkey -y -f /etc/dropbear/dropbear_ed25519_host_key
```

Run the command below and paste the public key line starting with `ssh-ed25519` from the AP console. OpenSSH checks the presented key against that public key before password authentication. After a successful SSH login, the CLI saves the verified key in `config/local/NAME.known_hosts` for the selected profile. Later lab commands use this file, and your regular OpenSSH known-hosts files are untouched. [OpenSSH host key checking](https://man.openbsd.org/ssh_config#StrictHostKeyChecking)

```bash
uv run --locked netbench.py wifi-apply --refresh-host-key
```

You can also refresh the key with `uv run --locked netbench.py test --role ap --refresh-host-key` when you want to benchmark without applying Wi-Fi settings.

## Run and compare

Set `rrul.netperf_server` to your authorized netserver host, with an optional role-specific replacement in `rrul.roles`. An AP test normally crosses a bridge to a wired server. A router test should put the server on the routed side you want to measure. Set `rrul.roles.<role>.setup` to distinguish different topologies or conditions. The role describes the test setup.

```bash
uv run --locked netbench.py test --role ap
uv run --locked netbench.py test --role router
uv run --locked netbench.py test --role ap --repeat 5
```

Use `--profile NAME` with either command to select another JSON file directly in `config/local/`. Both commands accept `--dry-run` for an offline preview. The standard test uses three 60-second repeats with five seconds before and after the load, 0.2-second samples, IPv4, and a 10-second cooldown between trials. Keep these values consistent across builds. Place the client in the same position, connect to the same band, and use the same server and traffic path. [Flent test settings](https://flent.org/options.html#test-configuration-options)

Guided runs render each PNG panel at 1200 × 450 px. The combined plot stacks total download and upload above latency. Its default axes are 0–1000 Mbps and 0–1000 ms. Set `rrul.plots.throughput_max_mbps` and `rrul.plots.latency_max_ms` to use other limits. Raise an axis if a trace reaches the top. The saved capture and HTML metrics retain the full measurements. [Flent plotting options](https://flent.org/options.html#plot-configuration-options)

Use `netbench.py compare --replot RUN_A RUN_B` to redraw saved RRUL runs side by side at the default scales. Add `--throughput-bounds 2500,0` or `--latency-bounds 2000,0` to set common bounds for those runs. The comparison writes a new directory under `results/comparisons/` and keeps the original files.

Each completed run generates `firmware-report.html` alongside the raw capture and plots. Open the latest report to see the runs collected so far for that role. Compare p95 and p99 loaded latency, the ICMP reply count, download and upload throughput, and their range across repeats. The per-run plots show when spikes or dips occurred. Read the device evidence and client path when deciding which results are comparable.

The test reads firmware evidence from the device's board, release, and OS metadata. It recognizes MilkFlint branding and a MilkFlint tuning service where present. Set `firmware_label` when a custom build uses upstream release branding. The report retains the version and revision the device reports. The device snapshot also records radio and driver data, configured and reported transmit power, WED module parameters or vendor offload evidence, and router flow offload and SQM settings. Router SQM evidence includes observed CAKE or HTB queues when `tc` supports JSON. WED enablement and the presence of a shaping queue do not establish which path a particular flow used.

Profile files and results stay local. The Wi-Fi keys travel over SSH as input to the device helper and are omitted from generated results. Firmware comparisons also use the existing [wireless capture and privacy settings](wireless.md). The [explicit RRUL, comparison and offline report commands](rrul.md) remain available.
