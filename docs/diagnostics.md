# OpenWrt diagnostics

Use PowerShell 7 and an OpenSSH client on the machine collecting the logs. The router or AP needs SSH access and the standard OpenWrt shell utilities. Use an account authorized to read the system and kernel logs. On OpenWrt that is typically `root`.

## Capture a snapshot

From the repository root, enter an SSH host alias or a destination such as `root@ap`.

```powershell
$target = Read-Host 'OpenWrt SSH target'
pwsh -File tools/openwrt-diagnostics.ps1 -Target $target
```

The default uses SSH keys or an agent and requires a trusted host key. For first-time setup, run `ssh -o StrictHostKeyChecking=ask $target` and independently verify the router fingerprint before accepting it. Use the same client, target, port and identity file for setup and collection. The collector accepts `-Port` (default 22), `-IdentityFile`, `-SshExecutable`, and `-TimeoutSeconds` (default 120). OpenSSH allows 10 seconds for connection setup. [OpenSSH configuration](https://man.openbsd.org/ssh_config)

Use `-PasswordAuthentication` from an interactive terminal if the device requires password login. SSH prompts directly for the password. Use `-SkipHostKeyChecking` only if you deliberately want to skip verification against your saved user host keys. Both choices are recorded in the capture metadata.

### Run from Windows PowerShell on a WSL checkout

Windows can apply `RemoteSigned` to a `\\wsl.localhost` share and reject unsigned scripts. If you trust this checkout, use the following command from its root.

```powershell
$target = Read-Host 'OpenWrt SSH target'
pwsh -NoProfile -ExecutionPolicy Bypass -File ./tools/openwrt-diagnostics.ps1 -Target $target
```

The override applies to this PowerShell process and its children. The script still verifies the router's SSH host key by default. Use the same flags before `-File` for offline reanalysis or the diagnostic tests. If an organization enforces an execution policy through Group Policy, use the approved way to run scripts in that environment. [PowerShell execution policy](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_execution_policies)

## Capture contents

Each attempt creates its own directory under `logs/openwrt/`. The collector runs a fixed set of read-only commands in one SSH session, including `logread`, `dmesg`, firmware and board identification, interface counters, addresses, routes, bridge and WAN settings, memory and storage usage, and qdisc statistics. It also checks for the custom firmware's pending defaults script when applicable.

The output includes the original SSH transcript, SSH stderr, `collection.json`, and a log per section that started. The analyzer produces `findings.md` and `findings.json` when it has usable system or kernel logs. The reports flag patterns such as kernel faults, memory pressure, Wi-Fi driver and offload errors, DFS and radar events, and DHCP and PPP issues. Review the cited lines in context. Counts refer to matching lines and a single event can appear in both logs.

Raw logs and reports are unsanitized and may contain credentials, addresses, MAC addresses, hostnames, and topology. The repository ignores `logs/`. Keep captures local and review them before sharing.

## Reanalyze a saved snapshot

Copy any captures you want to keep from the firmware repository into this repository's `logs/openwrt/` directory, preserving each capture directory and its files. Replace `CAPTURE` below with the directory name.

```powershell
pwsh -File tools/openwrt-diagnostics.ps1 -AnalyzePath 'logs/openwrt/CAPTURE'
```

Reanalysis works offline and updates the findings in the capture directory. If there are no usable logs, the tool retains the raw evidence and moves any old findings into `findings-archive/`.

| Exit code | Meaning |
| --- | --- |
| 0 | Complete capture or reanalysis of a complete capture |
| 1 | Invocation or local processing error |
| 2 | Failed or incomplete capture. Usable partial logs still receive findings. |

Run the diagnostic tests with `pwsh -File tools/test-openwrt-diagnostics.ps1`. The tests use synthetic captures and local subprocesses.

The collector and analyzer were imported from the [firmware repository's diagnostic tools](https://github.com/erikwihlborg76/immortalwrt-mt798x-25.12-custom-builds/tree/35194dc915a23d4b69eb171bd2e9c11f9887d870/tools).
