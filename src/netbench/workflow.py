"""Run directories, status, and report assembly."""

from configparser import ConfigParser, Error as ConfigError
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

from . import flent, iperf3, rrul_report


ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"
EXAMPLE_RC = ROOT / "config" / "flent.example.ini"
LOCAL_RC = ROOT / "config" / "flent.local.ini"
USER_ERRORS = (ValueError, ConfigError, OSError, subprocess.CalledProcessError)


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


def new_directory(parent, prefix):
    parent = parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path(tempfile.mkdtemp(prefix=f"{prefix}-{stamp}-", dir=parent))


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


def benchmark(*, backend="rrul", port=None, device, configuration, target, length, rcfile, output_dir,
              throughput_bounds, latency_bounds, role=None, firmware=None):
    if (role is None) != (firmware is None):
        raise ValueError("Specify --role and --firmware together")
    if role and backend != "rrul":
        raise ValueError("--role and --firmware require the RRUL backend")
    if configuration is None:
        if not role:
            raise ValueError("Specify --config for runs without --role and --firmware")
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
        help_text = "run bash scripts/install.sh inside WSL2 as shown in docs/installation.md"
        executable = require_command("flent", help_text)
        require_command("netperf", help_text)
        image = image_tool()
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

    prefix = f"{backend}-{device}-{configuration}"
    if role:
        firmware_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", firmware).strip("-._")[:40] or "firmware"
        prefix = f"{backend}-{device}-{role}-{firmware_slug}-{configuration}"
    run = new_directory(output_dir or RESULTS, prefix)
    try:
        write_status(run, "running")
        print(f"{name}: {device} / {configuration} -> {target} ({length}s)\nResults: {run}", flush=True)
        machine = benchmark_platform()
        metadata = {
            "backend": backend,
            "device": device,
            "configuration": configuration,
            "target": target,
            "length_seconds": length,
            "platform": machine,
            "started_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "throughput_bounds": throughput_bounds or "auto",
            "latency_bounds": latency_bounds or "auto",
        }
        if role:
            metadata.update(role=role, firmware=firmware, rcfile_sha256=sha256(rcfile.read_bytes()).hexdigest())
        if machine == "wsl":
            metadata["wsl_networking_mode"] = "not_detected"
        if backend == "iperf3":
            metadata["port"] = port
        (run / "metadata.txt").write_text(
            "".join(f"{key}={value}\n" for key, value in metadata.items()), encoding="utf-8",
        )

        title = f"{device} {role} {firmware_slug} {configuration}" if role else f"{device} {configuration}"
        with (run / "run.log").open("wb") as log:
            if backend == "rrul":
                raw = flent.collect(executable, run, log, rcfile=rcfile, target=target, length=length, title=title)
                plots = flent.render(
                    executable, raw, log, rcfile=EXAMPLE_RC,
                    throughput_bounds=throughput_bounds, latency_bounds=latency_bounds,
                )
                subprocess.run([image, *plots, "-append", run / "combined.png"], check=True)
            else:
                iperf3.collect(executable, ping, run, log, target=target, port=port, length=int(length))
                iperf3.render(run, figure, title=title, throughput_bounds=throughput_bounds, latency_bounds=latency_bounds)
        combined = run / "combined.png"
        if not combined.is_file() or not combined.stat().st_size:
            raise ValueError("Combined plot missing or empty")
        measurement = rrul_report.read_measurement(run, metadata) if role else None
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


def compare(runs, output_dir):
    if len(runs) < 2:
        raise ValueError("Select at least two completed run directories")
    images = []
    backends = set()
    for run in runs:
        run = run.resolve()
        status = run / "status.txt"
        combined = run / "combined.png"
        if (not status.is_file() or status.read_text(encoding="utf-8").rstrip("\n") != "complete"
                or not combined.is_file() or not combined.stat().st_size):
            raise ValueError(f"Not a completed run: {run}")
        metadata = run / "metadata.txt"
        lines = metadata.read_text(encoding="utf-8").splitlines() if metadata.is_file() else []
        backends.add(next((line.split("=", 1)[1] for line in lines if line.startswith("backend=")), "rrul"))
        images.append(combined)

    if len(backends) != 1:
        raise ValueError("Select runs from one benchmark backend")

    image = image_tool()
    comparison = new_directory(output_dir or RESULTS / "comparisons", "comparison")
    output = comparison / "comparison.png"
    subprocess.run([image, *images, "+append", output], check=True)
    if not output.is_file() or not output.stat().st_size:
        raise ValueError(f"Comparison plot missing or empty: {output}")
    (comparison / "sources.txt").write_text("".join(f"{source}\n" for source in images), encoding="utf-8")
    return output
