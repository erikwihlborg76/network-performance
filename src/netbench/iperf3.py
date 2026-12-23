"""Bidirectional TCP collection, concurrent ICMP probes, and offline plots."""

import csv
import json
import math
import os
import re
import socket
import subprocess
from time import monotonic

from . import process as managed_process


PING_RTT = re.compile(rb"[=<]\s*([0-9]+(?:[.,][0-9]+)?)\s*ms\b", re.IGNORECASE)


def ping_command(executable, address):
    if os.name == "nt":
        return [executable, "-n", "1", "-w", "1000", address]
    return [executable, "-n", "-c", "1", "-W", "1", "-s", "32", address]


def probe(command, raw_log, elapsed):
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=2,
            env={**os.environ, "LC_ALL": "C"},
        )
        output = result.stdout
        outcome = f"exit {result.returncode}"
    except subprocess.TimeoutExpired as error:
        output = error.output or b""
        outcome = "timeout"
    raw_log.write(f"\n--- {elapsed:.3f}s | {outcome} ---\n".encode("ascii"))
    raw_log.write(output)
    match = PING_RTT.search(output)
    if match is not None:
        # Windows reports sub-millisecond replies as <1 ms. Plot the upper bound.
        return float(match[1].replace(b",", b"."))
    return None


def resolve_address(target, port, *, ip_version=None):
    # Resolve once so both tools measure the same endpoint and address family.
    try:
        family = {4: socket.AF_INET, 6: socket.AF_INET6}.get(ip_version)
        options = {"family": family} if family is not None else {}
        _, _, _, _, peer = socket.getaddrinfo(target, port, type=socket.SOCK_STREAM, **options)[0]
    except socket.gaierror as error:
        label = "iperf3" if ip_version is None else f"IPv{ip_version} Netperf"
        message = f"Could not resolve {label} server {target}. Check the server's IP address or hostname."
        raise ValueError(message) from error
    address = peer[0]
    if len(peer) == 4 and peer[3] and "%" not in address:
        address = f"{address}%{peer[3]}"
    return address


def collect(executable, ping, run, log, *, target, port, length, address=None):
    if address is None:
        try:
            address = resolve_address(target, port)
        except ValueError as error:
            log.write(f"{error}\n".encode("utf-8"))
            raise
    command = [executable, "--client", address, "--port", str(port), "--time", str(length),
               "--interval", "1", "--bidir", "--json"]
    ping_args = ping_command(ping, address)
    log.write(f"iperf3 TCP endpoint {address}, port {port}\n".encode("utf-8"))
    log.flush()

    with (run / "iperf3.json").open("wb") as raw, (run / "ping.log").open("wb") as ping_log, \
            (run / "ping.csv").open("w", encoding="utf-8", newline="") as samples:
        writer = csv.writer(samples)
        writer.writerow(("elapsed_seconds", "rtt_ms"))
        started = monotonic()
        with subprocess.Popen(command, stdout=raw, stderr=log) as process:
            try:
                while process.poll() is None:
                    elapsed = monotonic() - started
                    if elapsed >= length + 15:
                        raise ValueError(f"iperf3 did not finish within {length + 15} seconds")
                    writer.writerow((f"{elapsed:.3f}", probe(ping_args, ping_log, elapsed)))
                    try:
                        process.wait(timeout=max(0, started + elapsed + 1 - monotonic()))
                    except subprocess.TimeoutExpired:
                        pass
            except BaseException:
                process.kill()
                raise
            if process.returncode:
                raise subprocess.CalledProcessError(process.returncode, command)


CAPACITY_DIRECTIONS = {"normal": ("upload",), "reverse": ("download",), "bidir": ("download", "upload")}


def capacity_command(executable, address, length, mode, port=5201, warmup=0):
    args = [executable, "--client", address, "--port", str(port), "--time", str(length - warmup),
            "--parallel", "4", "--interval", "1", "--json", "-4"]
    if warmup:
        args += ["--omit", str(warmup)]
    if mode != "normal":
        args.append("--reverse" if mode == "reverse" else "--bidir")
    return args


def collect_capacity(executable, run, log, *, address, length, mode, port, warmup=0):
    command = capacity_command(executable, address, length, mode, port, warmup)
    with (run / "iperf3.json").open("wb") as raw:
        managed_process.run(command, stdout=raw, stderr=log, timeout=length + 20)


def capacity_result(path, length, mode, warmup=0, *, target=None, port=5201):
    data = json.loads(path.read_text(encoding="utf-8"))
    try:
        if data.get("error"):
            raise ValueError("iperf3 reported a test error")
        start = data["start"]["test_start"]
        if target is not None:
            peer = data["start"]["connecting_to"]
            if peer["host"] != target or peer["port"] != port:
                raise ValueError("iperf3 endpoint differs from the suite plan")
        if (start["duration"] != length - warmup or start.get("omit", 0) != warmup or start["num_streams"] != 4
                or bool(start.get("reverse")) != (mode == "reverse")
                or bool(start.get("bidir", start.get("bidirectional"))) != (mode == "bidir")):
            raise ValueError("iperf3 duration, stream count or direction differs from the plan")
        rates = {}
        for direction in CAPACITY_DIRECTIONS[mode]:
            key = "sum_received_bidir_reverse" if direction == "download" and mode == "bidir" else "sum_received"
            row = data["end"][key]
            elapsed = float(row["seconds"])
            rate = float(row["bits_per_second"]) / 1e6
            if not math.isfinite(elapsed) or elapsed < length - warmup - .5 or not math.isfinite(rate) or rate < 0:
                raise ValueError("incomplete receiver result")
            rates[direction] = rate
        return rates
    except (KeyError, AttributeError, TypeError, OverflowError) as error:
        raise ValueError("iperf3 receiver summary is incomplete") from error


def throughput_series(path):
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise ValueError("Invalid iperf3 JSON result")
    if result.get("error"):
        raise ValueError(f"iperf3 reported: {result['error']}")
    try:
        # iperf3's client JSON uses the reverse sum for download and the normal sum for upload.
        summaries = ("sum_received_bidir_reverse", "sum_received")
        duration = float(result["start"]["test_start"]["duration"])
        elapsed = [float(result["end"][name]["seconds"]) for name in summaries]
        if (not math.isfinite(duration) or duration < 1
                or any(not math.isfinite(value) or value < duration - 0.5 for value in elapsed)):
            raise ValueError("Missing or truncated final throughput summaries")
        series = []
        for key in ("sum_bidir_reverse", "sum"):
            data = [interval[key] for interval in result["intervals"] if not interval[key].get("omitted")]
            points = [(float(row["end"]), float(row["bits_per_second"]) / 1_000_000) for row in data]
            if not points or any(not math.isfinite(value) or value < 0 for point in points for value in point):
                raise ValueError("Missing or invalid throughput samples")
            series.append(points)
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError("Incomplete bidirectional throughput in iperf3.json") from error
    return series


def new_figure(rows=3):
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except ImportError as error:
        raise ValueError("iperf3 plots require Matplotlib (use uv run --locked --extra iperf3; see README.md)") from error
    figure = Figure(figsize=(8, 2.8 * rows), layout="constrained")
    FigureCanvasAgg(figure)
    return figure


def draw(axis, points, name, units, bounds):
    if points:
        times, values = zip(*points)
        axis.plot(times, values, marker=".", markersize=4)
    if not any(math.isfinite(value) for _, value in points):
        axis.text(0.5, 0.5, "No ICMP replies measured", ha="center", transform=axis.transAxes)
    if bounds:
        upper, _, lower = bounds.partition(",")
        axis.set_ylim(bottom=float(lower) if lower else None, top=float(upper) if upper else None)
    axis.set(title=name, xlabel="Elapsed seconds", ylabel=units)
    axis.grid(alpha=0.25)


def render(run, figure, *, title, throughput_bounds, latency_bounds):
    download, upload = throughput_series(run / "iperf3.json")
    with (run / "ping.csv").open(encoding="utf-8", newline="") as samples:
        latency = [(float(row["elapsed_seconds"]), float(row["rtt_ms"] or "nan")) for row in csv.DictReader(samples)]
    plots = (
        ("download", "Download", "Mbps", download, throughput_bounds),
        ("upload", "Upload", "Mbps", upload, throughput_bounds),
        ("ping", "ICMP round-trip time", "ms", latency, latency_bounds),
    )
    figure.suptitle(f"iperf3 / {title}")
    for axis, (filename, name, units, points, bounds) in zip(figure.subplots(3, 1), plots):
        draw(axis, points, name, units, bounds)
        single = new_figure(rows=1)
        draw(single.subplots(), points, name, units, bounds)
        single.savefig(run / f"{filename}.png")
    figure.savefig(run / "combined.png")
