# Set up Flent RRUL in WSL2

Use a WSL2 client on Windows and a separate authorized host running `netserver`. Place them on opposite sides of the link you want to measure. RRUL loads both directions and measures ICMP and UDP latency during the load. [Flent RRUL methodology](https://flent.org/tests.html#the-realtime-response-under-load-rrul-test)

## Set up WSL2

If WSL and Ubuntu are missing, open PowerShell as Administrator and run the install command. Restart if prompted and open Ubuntu to create the account. [Microsoft WSL installation guide](https://learn.microsoft.com/en-us/windows/wsl/install)

```powershell
wsl --install -d Ubuntu
```

From PowerShell, check that your Ubuntu or Debian distribution has `VERSION` 2. If it shows `1`, use `wsl --set-version Ubuntu 2` with the exact distribution name from the list. [WSL versions](https://learn.microsoft.com/en-us/windows/wsl/install#check-which-version-of-wsl-you-are-running)

```powershell
wsl --list --verbose
```

Use the distribution's terminal for the client commands below. Keep the checkout in the WSL filesystem, for example under `~/projects/`. Record whether WSL uses NAT or mirrored networking when comparing results. [WSL file storage](https://learn.microsoft.com/en-us/windows/wsl/setup/environment#file-storage) · [WSL networking](https://learn.microsoft.com/en-us/windows/wsl/networking)

## Install and check the client tools

From the repository root in Ubuntu or Debian, run the installer. It installs Flent, netperf, Python, Matplotlib, ImageMagick, and the ping tools through APT. Run the benchmark as your normal user. [Flent prerequisites](https://flent.org/intro.html#requirements)

```bash
bash scripts/install.sh
bash scripts/install.sh --check
flent --version
netperf -V
flent rrul --list-plots
```

If APT cannot locate a package, use `apt-cache policy flent netperf` to check availability, enable the applicable component in the distribution's existing official APT sources, and retry. Ubuntu 24.04 lists Flent under `universe` and netperf under `multiverse`. Debian 13 provides netperf in `main`, and Debian 12 provides it in `non-free`. [Ubuntu Flent package](https://packages.ubuntu.com/noble/flent) · [Ubuntu netperf package](https://packages.ubuntu.com/netperf) · [Debian netperf package history](https://sources.debian.org/src/netperf/)

Install uv inside WSL if needed, then open a fresh WSL shell. The toolkit's Python environment is managed by uv. The distribution packages above supply Flent and its plotting dependencies. [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

For a [wired SQM suite](sqm.md), the WSL2 distribution also needs a Linux iperf3 build with `--bidir`. The client can preview a sanitized SQM plan before any benchmark tools are installed. For a [wireless AP capture](wireless.md) in WSL2, Windows interop supplies the host route and association where permitted.

## Prepare netserver

On a separate authorized Ubuntu or Debian server, install netperf and check whether the package has started a listener. [Netserver manual](https://manpages.debian.org/trixie/netperf/netserver.1.en.html) · [Socket inspection manual](https://manpages.debian.org/trixie/iproute2/ss.8.en.html)

```bash
sudo apt-get update
sudo apt-get install netperf
ss -ltn 'sport = :12865'
```

If no service is listening, run `netserver -p 12865` on the server. Use TCP 12865 for control. The test also needs negotiated TCP and UDP data connections and ICMP echo replies. Restrict service access to the authorized test network or clients. [Netperf connections](https://hewlettpackard.github.io/netperf/doc/netperf.html#The-Design-of-Netperf)

## Run a short benchmark

Run the [README quick start](../README.md#quick-start-with-flent-rrul-in-wsl2) from the WSL shell. Use the server's IP address or hostname. Check the printed results directory for `complete` in `status.txt`, the raw Flent file, and `combined.png`.

If a run fails, review `run.log`. To check the TCP path and demo mode separately, run the following five-second upload during an authorized test window. Look for `Interim result` lines. If netperf reports that demo mode is unavailable, install a compatible build compiled with `--enable-demo`. [Netperf demo mode](https://hewlettpackard.github.io/netperf/doc/netperf.html#Using-_002d_002denable_002ddemo)

```bash
read -r -p 'netserver IP address or hostname: ' server
netperf -H "$server" -l 5 -t TCP_STREAM -D 0.5
```

For repeat runs, copy `config/flent.example.ini` to `config/flent.local.ini` if you do not already have a local file, then set `hosts` under `[global]`. An explicit `--target` takes precedence over `NETBENCH_TARGET`, then `[rrul]` and `[global]` in the rcfile. Keep local configuration and per-run artifacts private. [Flent rcfile example](https://github.com/tohojo/flent/blob/main/flentrc.example)
