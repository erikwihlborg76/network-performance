"""Flent RRUL collection and offline plotting."""

import os
import subprocess
import sys


RAW_SUFFIXES = (".flent.gz", ".flent.bz2", ".flent", ".flent.json")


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


def collect(executable, run, log, *, rcfile, target, length, title):
    run_logged([
        executable, "rrul", "--rcfile", rcfile, "-H", target, "-l", length,
        "-t", title, "-D", run,
    ], log)
    return raw_file(run)


def raw_file(run):
    raw_files = [path for path in run.iterdir() if path.name.endswith(RAW_SUFFIXES) and path.is_file()]
    if len(raw_files) != 1 or not raw_files[0].stat().st_size:
        raise ValueError("Expected exactly one non-empty Flent data file")
    return raw_files[0]


def render(executable, raw, log, *, rcfile, throughput_bounds, latency_bounds):
    images = []
    plots = {"download": throughput_bounds, "upload": throughput_bounds, "ping": latency_bounds}
    for plot, bounds in plots.items():
        output = raw.parent / f"{plot}.png"
        command = [executable, "--rcfile", rcfile, "-i", raw, "-p", plot, "-o", output]
        if bounds:
            # The wrapper accepts upper,lower. Flent parses pairs as lower,upper.
            upper, comma, lower = bounds.partition(",")
            command.append(f"--bounds-y={lower},{upper}" if comma else f"--bounds-y={upper}")
        run_logged(command, log)
        if not output.is_file() or not output.stat().st_size:
            raise ValueError(f"Plot missing or empty: {plot}")
        images.append(output)
    return images
