"""Flent RRUL collection and offline plotting."""

import os
import subprocess
import sys

from . import process as managed_process


RRUL_CAPTURE = "rrul-flent.gz"
RAW_SUFFIXES = (".flent.gz", ".flent.bz2", ".flent", ".flent.json")
THROUGHPUT_MAX_MBPS = 1000
LATENCY_MAX_MS = 1000
FIGURE_WIDTH = 12
FIGURE_HEIGHT = 4.5
FIGURE_DPI = 100


def run_logged(command, log):
    env = {**os.environ, "MPLBACKEND": "Agg"}
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env) as process:
        try:
            while chunk := process.stdout.read1(65536):
                log.write(chunk)
                log.flush()
                sys.stderr.buffer.write(chunk)
                sys.stderr.buffer.flush()
            exit_status = process.wait()
        except BaseException:
            process.kill()
            raise
        if exit_status:
            raise subprocess.CalledProcessError(exit_status, command)


DIRECTIONS = {"rrul": ("download", "upload"), "rrul_be": ("download", "upload"),
              "tcp_ndown": ("download",), "tcp_nup": ("upload",)}


def command(executable, run, *, rcfile, target, length, title, workload="rrul", delay=None,
            step_size=None, ip_version=None):
    args = [executable, workload, "--rcfile", rcfile, "-H", target, "-l", str(length), "-t", title, "-D", run]
    if delay is not None:
        args += ["--delay", str(delay)]
    if delay is not None or ip_version is not None:
        args.append(f"-{ip_version or 4}")
    if step_size is not None:
        args += ["--step-size", str(step_size)]
    if workload == "tcp_ndown":
        args += ["--test-parameter", "download_streams=4"]
    elif workload == "tcp_nup":
        args += ["--test-parameter", "upload_streams=4"]
    return args


def collect(executable, run, log, *, rcfile, target, length, title, workload="rrul", delay=None,
            step_size=None, ip_version=None):
    args = command(executable, run, rcfile=rcfile, target=target, length=length, title=title,
                   workload=workload, delay=delay, step_size=step_size, ip_version=ip_version)
    if delay is None:
        run_logged(args, log)
    else:
        managed_process.run(args, stdout=log, stderr=subprocess.STDOUT, timeout=int(length) + 2 * delay + 30,
                            env={**os.environ, "MPLBACKEND": "Agg"})
    raw = raw_file(run)
    if workload == "rrul" and raw.suffix == ".gz" and raw.name != RRUL_CAPTURE:
        return raw.rename(run / RRUL_CAPTURE)
    return raw


def raw_file(run):
    raw_files = [path for path in run.iterdir()
                 if (path.name == RRUL_CAPTURE or path.name.endswith(RAW_SUFFIXES)) and path.is_file()]
    if len(raw_files) != 1 or not raw_files[0].stat().st_size:
        raise ValueError("Expected exactly one non-empty Flent data file")
    return raw_files[0]


def render(executable, raw, log, *, rcfile, throughput_bounds, latency_bounds, workload="rrul", timeout=None,
           output_dir=None, aggregate=False, flow_plots=True):
    images = []
    plots = {name: throughput_bounds for name in DIRECTIONS[workload]} if flow_plots else {}
    if aggregate:
        plots["totals_bandwidth"] = throughput_bounds
    plots["ping"] = latency_bounds
    for plot, bounds in plots.items():
        output = (output_dir or raw.parent) / f"{plot}.png"
        command = [executable, "--rcfile", rcfile, "-i", raw, "-p", plot, "-o", output]
        if aggregate:
            command.extend((f"--figure-width={FIGURE_WIDTH}", f"--figure-height={FIGURE_HEIGHT}",
                            f"--figure-dpi={FIGURE_DPI}"))
        if bounds:
            # The wrapper accepts upper,lower. Flent parses pairs as lower,upper.
            upper, comma, lower = bounds.partition(",")
            command.append(f"--bounds-y={lower},{upper}" if comma else f"--bounds-y={upper}")
        if timeout is None:
            run_logged(command, log)
        else:
            managed_process.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=timeout,
                                env={**os.environ, "MPLBACKEND": "Agg"})
        if not output.is_file() or not output.stat().st_size:
            raise ValueError(f"Plot missing or empty: {plot}")
        images.append(output)
    # Aggregate reports put total download and upload above the latency plot.
    return images[-2:] if aggregate else images
