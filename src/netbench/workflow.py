"""Run directories, status, and report assembly."""

from configparser import ConfigParser, Error as ConfigError
from contextlib import nullcontext
from datetime import datetime, timezone
from hashlib import sha256
from itertools import count
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

from . import flent, iperf3, lab_runtime, rrul_report, wireless


ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"
EXAMPLE_RC = ROOT / "config" / "flent.example.ini"
LOCAL_RC = ROOT / "config" / "flent.local.ini"
USER_ERRORS = (ValueError, ConfigError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired)


def exit_code(error):
    if isinstance(error, subprocess.CalledProcessError):
        return error.returncode if error.returncode > 0 else 128 - error.returncode
    return 130 if isinstance(error, KeyboardInterrupt) else 1


def require_command(name, help_text="see README.md"):
    executable = shutil.which(name)
    if executable is None:
        raise ValueError(f"Missing dependency: {name} ({help_text})")
    return executable


def image_tool():
    # Windows provides a different convert.exe. ImageMagick 7 uses magick.exe.
    executable = shutil.which("magick")
    if not executable and os.name != "nt":
        executable = shutil.which("convert")
    if executable is None:
        raise ValueError("ImageMagick is required (see README.md)")
    return executable


def new_directory(parent, prefix, *, rrul_started=None, rrul_suffix=""):
    parent = parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    if rrul_started is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return Path(tempfile.mkdtemp(prefix=f"{prefix}-{stamp}-", dir=parent))

    local_start = rrul_started.astimezone()
    name = f"{prefix}-{local_start:%Y%m%d-%H%M}"
    if rrul_suffix:
        name += f"-{rrul_suffix}"
    for attempt in count(1):
        run = parent / (name if attempt == 1 else f"{name}-{attempt:02d}")
        try:
            run.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return run


def firmware_directory_label(firmware):
    label = re.split(r"[- _]+SNAPSHOT\b", firmware, maxsplit=1, flags=re.IGNORECASE)[0]
    label = re.sub(r"[- _]+r\d+(?:-[A-Za-z0-9]+)*$", "", label.rstrip(" ._-"))
    return re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-._")[:40].rstrip("-._") or "firmware"


def write_status(run, status):
    pending = run / ".status.tmp"
    pending.write_text(f"{status}\n", encoding="utf-8")
    pending.replace(run / "status.txt")


def resolve_target(target, rcfile):
    if target is None:
        target = os.environ.get("NETBENCH_TARGET", "")
        if not target and rcfile is not None:
            config = ConfigParser(interpolation=None)
            with rcfile.open(encoding="utf-8") as source:
                config.read_file(source)
            default = config.get("global", "hosts", fallback="")
            target = config.get("rrul", "hosts", fallback=default).strip()

    if target.upper() in {"YOUR_IPERF3_SERVER", "YOUR_NETSERVER"}:
        raise ValueError(f"Replace the example target {target} with the test server's IP address or hostname")
    if (not re.fullmatch(r"[A-Za-z0-9:][A-Za-z0-9.:_%-]*", target)
            or target.lower().rstrip(".").endswith(".invalid")):
        sources = "--target or NETBENCH_TARGET" if rcfile is None else "--target, NETBENCH_TARGET or rcfile hosts"
        raise ValueError(f"Specify a single real target using {sources}")
    return target


def benchmark_platform():
    system = platform.system().lower()
    if system == "linux" and (os.environ.get("WSL_DISTRO_NAME") or "microsoft" in platform.release().lower()):
        return "wsl"
    return system


def rrul_tools():
    help_text = "run bash scripts/install.sh inside WSL2 as shown in docs/installation.md"
    executable = require_command("flent", help_text)
    require_command("netperf", help_text)
    return executable, image_tool()


def benchmark(*, backend="rrul", port=None, device, configuration, target, length, rcfile, output_dir,
              throughput_bounds, latency_bounds, role=None, firmware=None, rrul_options=None,
              resolved_address=None, runtime_capture=None, remote_snapshot=None):
    if backend == "rrul" and (role is None) != (firmware is None):
        raise ValueError("Specify --role and --firmware together for RRUL")
    if backend != "rrul" and (firmware is not None or role not in (None, "ap")):
        raise ValueError("iperf3 accepts --role ap with --config and does not accept --firmware")
    if configuration is None:
        if not firmware:
            raise ValueError("Specify --config except when labeling an RRUL firmware run")
        configuration = "default"
    if backend == "rrul":
        if port is not None:
            raise ValueError("--port requires --backend iperf3")
        if rcfile is None:
            rcfile = LOCAL_RC if LOCAL_RC.is_file() else EXAMPLE_RC
        if not rcfile.is_file():
            raise ValueError(f"RC file not found: {rcfile}")
        rcfile = rcfile.resolve()
        target = resolve_target(target, rcfile)
        executable, image = rrul_tools()
        name = "RRUL"
    else:
        if rcfile is not None:
            raise ValueError("--rcfile applies to the RRUL backend")
        target = resolve_target(target, None)
        executable = require_command("iperf3")
        ping = require_command("ping")
        figure = iperf3.new_figure()
        port = port or 5201
        name = "iperf3"

    started = datetime.now(timezone.utc)
    parent = output_dir or RESULTS
    firmware_slug = firmware_directory_label(firmware) if firmware else None
    if backend == "rrul":
        prefix = "-".join(filter(None, (backend, device, role)))
        detail = configuration if configuration.casefold() not in ("lab", "default") else None
        if detail is None and role == "router" and runtime_capture:
            before = runtime_capture[0] or {}
            detail = lab_runtime.sqm_directory_label(before.get("settings", {}).get("sqm", {}))
        suffix = "-".join(filter(None, (firmware_slug, detail)))
        run = new_directory(parent, prefix, rrul_started=started, rrul_suffix=suffix)
    else:
        run = new_directory(parent, f"{backend}-{device}-{configuration}")
    try:
        write_status(run, "running")
        print(f"{name}: {device} / {configuration} -> {target} ({length}s)\nResults: {run}", flush=True)
        machine = benchmark_platform()
        metadata = {
            "backend": backend,
            "device": device,
            "configuration": configuration,
            "target": target,
            "length_seconds": str(length),
            "platform": machine,
            "started_utc": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "throughput_bounds": throughput_bounds or "auto",
            "latency_bounds": latency_bounds or "auto",
        }
        if role:
            metadata["role"] = role
        if firmware:
            metadata.update(firmware=firmware, rcfile_sha256=sha256(rcfile.read_bytes()).hexdigest())
        if role == "ap" or runtime_capture:
            metadata["wireless"] = wireless.ARTIFACT
        if runtime_capture:
            metadata["device_runtime"] = lab_runtime.ARTIFACT
            metadata["plot_size_px"] = f"{flent.FIGURE_WIDTH * flent.FIGURE_DPI}x{int(flent.FIGURE_HEIGHT * flent.FIGURE_DPI)}"
        if machine == "wsl":
            metadata["wsl_networking_mode"] = "not_detected"
        if backend == "iperf3":
            metadata["port"] = port
        (run / "metadata.txt").write_text(
            "".join(f"{key}={value}\n" for key, value in metadata.items()), encoding="utf-8",
        )

        title = f"{device} {role} {firmware_slug} {configuration}" if firmware else f"{device} {configuration}"
        with (run / "run.log").open("wb") as log:
            address = resolved_address
            if role == "ap" and address is None:
                try:
                    address = iperf3.resolve_address(target, port or 12865)
                except ValueError as error:
                    log.write(f"{error}\n".encode("utf-8"))
                    with wireless.capture(run, None, machine, device):
                        raise
            ap_options = {"remote_snapshot": remote_snapshot} if remote_snapshot else {}
            if runtime_capture and role == "router":
                ap_options["routed"] = True
            capture = (wireless.capture(run, address, machine, device, **ap_options)
                       if role == "ap" or runtime_capture else nullcontext())
            if backend == "rrul":
                runtime = lab_runtime.capture(run, role, *runtime_capture) if runtime_capture else nullcontext()
                with runtime, capture:
                    raw = flent.collect(executable, run, log, rcfile=rcfile, target=address or target,
                                        length=length, title=title, **(rrul_options or {}))
                plots = flent.render(
                    executable, raw, log, rcfile=EXAMPLE_RC,
                    throughput_bounds=throughput_bounds, latency_bounds=latency_bounds, aggregate=runtime_capture is not None,
                )
                subprocess.run([image, *plots, "-append", run / "combined.png"], check=True)
            else:
                with capture:
                    iperf3.collect(executable, ping, run, log, target=target, port=port, length=int(length),
                                   address=address)
                iperf3.render(run, figure, title=title, throughput_bounds=throughput_bounds, latency_bounds=latency_bounds)
        combined = run / "combined.png"
        if not combined.is_file() or not combined.stat().st_size:
            raise ValueError("Combined plot missing or empty")
        measurement = rrul_report.read_measurement(run, metadata) if firmware else None
        write_status(run, "complete")
    except (Exception, KeyboardInterrupt) as error:
        try:
            write_status(run, f"failed ({exit_code(error)})")
        except OSError as status_error:
            print(f"Could not update run status: {status_error}", file=sys.stderr)
        print(f"Incomplete results: {run}", file=sys.stderr)
        raise
    if measurement is not None:
        try:
            report = rrul_report.write_report(run, measurement)
        except (OSError, ValueError):
            print(f"RRUL results are complete in {run}. Retry with firmware-report.", file=sys.stderr)
            raise
        print(f"Firmware report: {report}")
    return run


def compare(runs, output_dir, *, replot=False, throughput_bounds=None, latency_bounds=None):
    if len(runs) < 2:
        raise ValueError("Select at least two completed run directories")
    if not replot and (throughput_bounds is not None or latency_bounds is not None):
        raise ValueError("Plot bounds require compare --replot")
    sources = []
    backends = set()
    for run in runs:
        run = run.resolve()
        status = run / "status.txt"
        combined = run / "combined.png"
        if (not status.is_file() or status.read_text(encoding="utf-8").rstrip("\n") != "complete"
                or not replot and (not combined.is_file() or not combined.stat().st_size)):
            raise ValueError(f"Not a completed run: {run}")
        metadata = run / "metadata.txt"
        lines = metadata.read_text(encoding="utf-8").splitlines() if metadata.is_file() else []
        backends.add(next((line.split("=", 1)[1] for line in lines if line.startswith("backend=")), "rrul"))
        sources.append(run if replot else combined)

    if len(backends) != 1:
        raise ValueError("Select runs from one benchmark backend")

    if replot and backends != {"rrul"}:
        raise ValueError("Offline replotting requires completed RRUL runs")
    if replot:
        sources = [flent.raw_file(run) for run in sources]
        executable = require_command("flent")
        throughput_bounds = throughput_bounds or f"{flent.THROUGHPUT_MAX_MBPS},0"
        latency_bounds = latency_bounds or f"{flent.LATENCY_MAX_MS},0"
    image = image_tool()
    comparison = new_directory(output_dir or RESULTS / "comparisons", "comparison")
    images = sources
    if replot:
        images = []
        with (comparison / "plot.log").open("wb") as log:
            for index, raw in enumerate(sources, 1):
                folder = comparison / f"run-{index:02}"
                folder.mkdir()
                panels = flent.render(executable, raw, log, rcfile=EXAMPLE_RC, output_dir=folder,
                                      throughput_bounds=throughput_bounds, latency_bounds=latency_bounds,
                                      aggregate=True, flow_plots=False)
                combined = folder / "combined.png"
                subprocess.run([image, *panels, "-append", combined], check=True)
                images.append(combined)
    output = comparison / "comparison.png"
    subprocess.run([image, *images, "+append", output], check=True)
    if not output.is_file() or not output.stat().st_size:
        raise ValueError(f"Comparison plot missing or empty: {output}")
    (comparison / "sources.txt").write_text("".join(f"{source}\n" for source in sources), encoding="utf-8")
    return output
