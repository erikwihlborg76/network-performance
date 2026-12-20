"""Offline measurements and firmware reports from saved RRUL results."""

import bz2
from dataclasses import dataclass
from datetime import datetime
import gzip
from html import escape
import json
import math
from pathlib import Path
from statistics import median
import tempfile
from urllib.parse import quote
import zlib

from .flent import raw_file


REPORT_NAME = "firmware-report.html"
GROUP_KEYS = ("device", "role", "configuration", "target", "length_seconds", "platform", "rcfile_sha256")
SETUP_KEYS = ("FLENT_VERSION", "IP_VERSION", "LENGTH", "TOTAL_LENGTH", "STEP_SIZE", "HOSTS", "LOCAL_HOST",
              "TEST_PARAMETERS")
CLASSES = ("BE", "BK", "CS5", "EF")
METRICS = (
    ("download", "Download", "Mbps", True),
    ("upload", "Upload", "Mbps", True),
    ("loaded_p95", "Loaded ICMP p95", "ms", False),
    ("loaded_replies", "Loaded ICMP replies", "replies", True),
)


@dataclass
class Measurement:
    directory: Path
    info: dict
    setup: dict
    metrics: dict


def read_metadata(directory):
    return dict(line.split("=", 1) for line in (directory / "metadata.txt").read_text(
        encoding="utf-8").splitlines() if "=" in line)


def number(value):
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError("expected a finite non-negative measurement")
    return value


def percentile(values, rank):
    ordered = sorted(values)
    position = (len(ordered) - 1) * rank
    lower = math.floor(position)
    return ordered[lower] + (ordered[math.ceil(position)] - ordered[lower]) * (position - lower)


def read_measurement(directory, info):
    raw = raw_file(directory)
    opener = {".gz": gzip.open, ".bz2": bz2.open}.get(raw.suffix, open)
    try:
        with opener(raw, "rt", encoding="utf-8") as source:
            data = json.load(source)
        meta = data["metadata"]
        if meta["NAME"] != "rrul" or meta.get("FAILED_RUNNERS", 0):
            raise ValueError("expected an RRUL result with no failed runners")
        length = number(meta["LENGTH"])
        total = number(meta["TOTAL_LENGTH"])
        if length != number(info["length_seconds"]) or length <= 0 or total < length:
            raise ValueError("RRUL duration does not match the run metadata")
        if number(meta["STEP_SIZE"]) <= 0:
            raise ValueError("invalid Flent step size")

        series = meta["SERIES_META"]
        metrics = {}
        setup = {key: meta.get(key) for key in SETUP_KEYS}
        for direction in ("download", "upload"):
            flows = [series[f"TCP {direction} {marking}"] for marking in CLASSES]
            if any(flow.get("UNITS") != "Mbits/s" for flow in flows):
                raise ValueError("expected four TCP flows per direction in Mbits/s")
            metrics[direction] = sum(number(flow["MEAN_VALUE"]) for flow in flows)
            setup[f"{direction}_congestion_control"] = [flow.get("CONG_CONTROL") for flow in flows]
        # Flent's RRUL adds the same delay before and after the TCP load.
        start = (total - length) / 2
        raw_values = data["raw_values"]
        if meta.get("FAKE_RAW_VALUES"):
            raise ValueError("the capture lacks original ICMP samples")
        t0 = datetime.fromisoformat(meta["T0"].replace("Z", "+00:00"))
        # Older Flent timestamps can lack an offset. Its time series starts at
        # the earliest raw sample, which is an epoch timestamp in every zone.
        origin = (t0.timestamp() if t0.tzinfo else
                  min(number(sample["t"]) for samples in raw_values.values() for sample in samples))
        pings = [(number(sample["t"]) - origin, number(sample["val"]))
                 for sample in raw_values["Ping (ms) ICMP"]]
        idle = [rtt for at, rtt in pings if 0 <= at < start]
        loaded = [rtt for at, rtt in pings if start <= at < start + length]
        metrics.update(idle_p50=median(idle) if idle else None,
                       loaded_p50=median(loaded) if loaded else None,
                       loaded_p95=percentile(loaded, .95) if loaded else None,
                       loaded_replies=len(loaded))
    except (OSError, EOFError, zlib.error, KeyError, TypeError, AttributeError, ValueError, OverflowError) as error:
        raise ValueError(f"Cannot analyze {raw.name}: {error}") from error
    return Measurement(directory, info, setup, metrics)


def complete(directory):
    try:
        return (directory / "status.txt").read_text(encoding="utf-8").strip() == "complete"
    except FileNotFoundError:
        return False


def write_report(directory, reference=None):
    directory = directory.resolve()
    if reference is None:
        if not complete(directory):
            raise ValueError(f"Not a completed run: {directory}")
        info = read_metadata(directory)
        if info.get("backend") != "rrul" or not info.get("firmware") or any(
                not info.get(key) for key in GROUP_KEYS):
            raise ValueError("Choose a completed RRUL run collected with --role and --firmware")
        reference = read_measurement(directory, info)

    runs = [reference]
    skipped = []
    for sibling in sorted(directory.parent.iterdir()):
        if sibling == directory or not sibling.is_dir() or sibling.is_symlink():
            continue
        try:
            if not complete(sibling):
                continue
            info = read_metadata(sibling)
            if info.get("backend") != "rrul" or not info.get("firmware") or any(
                    info.get(key) != reference.info[key] for key in GROUP_KEYS):
                continue
            measurement = read_measurement(sibling, info)
            if measurement.setup == reference.setup:
                runs.append(measurement)
        except (OSError, ValueError):
            skipped.append(sibling.name)

    output = directory / REPORT_NAME
    report = render(reference, runs, skipped)
    with tempfile.NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            temp.write(report.encode("utf-8"))
            temp.close()
            temp_path.replace(output)
        finally:
            temp_path.unlink(missing_ok=True)
    return output


def shown(value, key):
    if value is None:
        return "—"
    if key == "loaded_replies":
        return f"{value:g}"
    return f"{value:.1f}"


def chart(firmwares, key, label, units, higher):
    values = {}
    counts = {}
    for firmware, runs in firmwares.items():
        values_for_runs = [run.metrics[key] for run in runs if run.metrics[key] is not None]
        values[firmware] = median(values_for_runs) if values_for_runs else None
        counts[firmware] = len(values_for_runs)
    axis_max = max((value for value in values.values() if value is not None), default=0) or 1
    rows = []
    for firmware, value in values.items():
        numerator = counts[firmware]
        denominator = len(firmwares[firmware])
        sample_note = f" ({numerator}/{denominator} runs)" if numerator != denominator else ""
        meter = f'<meter min="0" max="{axis_max}" value="{value}"></meter>' if value is not None else ""
        rows.append(f'<li><span>{escape(firmware)}{sample_note}</span><b>{shown(value, key)}</b>{meter}</li>')
    direction = "Higher is better" if higher else "Lower is better"
    return (f'<section class="chart"><h3>{label} <small>{units}</small></h3>'
            f'<p>{direction} · scale 0–{shown(axis_max, key)}</p><ul>{"".join(rows)}</ul></section>')


def render(reference, runs, skipped):
    firmwares = {}
    rows = []
    for run in sorted(runs, key=lambda run: run.directory.name, reverse=True):
        name = run.directory.name
        firmware = run.info["firmware"]
        firmwares.setdefault(firmware, []).append(run)
        current = run.directory == reference.directory
        href = "combined.png" if current else f"../{quote(name)}/combined.png"
        marker = " <strong>(this run)</strong>" if current else ""
        cells = "".join(f"<td>{shown(run.metrics[key], key)}</td>"
                        for key in ("download", "upload", "idle_p50", "loaded_p50", "loaded_p95", "loaded_replies"))
        rows.append(f'<tr><th scope="row">{escape(firmware)}{marker}</th>'
                    f'<td><a href="{href}">{escape(name)}</a></td>{cells}</tr>')
    firmwares = dict(sorted(firmwares.items(), key=lambda item: item[0].casefold()))
    counts = " · ".join(f"{escape(name)} ({len(items)})" for name, items in firmwares.items())
    if len(firmwares) == 1:
        note = "Add a run from another firmware under the same test conditions to compare."
    elif any(len(items) < 3 for items in firmwares.values()):
        note = "Comparisons with fewer than three runs per firmware are provisional."
    else:
        note = "Use loaded p95 and reply counts alongside throughput to judge each firmware."
    skipped_note = (f"<p>Unreadable captures excluded ({len(skipped)}). "
                    f"{escape(', '.join(skipped))}</p>" if skipped else "")
    charts = "".join(chart(firmwares, *metric) for metric in METRICS)
    info = reference.info
    device = escape(info["device"])
    role = escape(info["role"].upper())
    configuration = escape(info["configuration"])
    length = escape(info["length_seconds"])
    version = escape(str(reference.setup.get("FLENT_VERSION") or "unknown"))
    expected_replies = round(float(info["length_seconds"]) / float(reference.setup["STEP_SIZE"]))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RRUL firmware comparison · {device} · {role}</title>
<style>
:root {{ color-scheme: light; font-family: system-ui, sans-serif; color: #172635; background: #f4f7fa; }}
body {{ margin: 0; }}
main {{ max-width: 1150px; margin: auto; padding: 2rem clamp(1rem, 3vw, 2rem); }}
h1 {{ font-size: clamp(1.7rem, 4vw, 2.4rem); margin: 0 0 .4rem; }}
h2 {{ margin: 1.8rem 0 .5rem; }}
p {{ margin: .4rem 0 .8rem; color: #405565; }}
.charts {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 235px), 1fr)); gap: .8rem; }}
.chart {{ background: white; border: 1px solid #d5e0e9; border-radius: .6rem; padding: 1rem; }}
.chart h3 {{ margin: 0; }}
small {{ font-weight: normal; color: #405565; }}
ul {{ list-style: none; padding: 0; margin-bottom: 0; }}
li {{ display: grid; grid-template-columns: 1fr auto; gap: .2rem .5rem; margin-top: .65rem; overflow-wrap: anywhere; }}
meter {{ width: 100%; height: .7rem; grid-column: 1 / -1; }}
.table {{ overflow-x: auto; }}
table {{ border-collapse: collapse; width: 100%; background: white; font-variant-numeric: tabular-nums; }}
th, td {{ text-align: left; padding: .55rem; border-bottom: 1px solid #d5e0e9; }}
thead {{ background: #e8f0f8; }}
a {{ color: #045579; }}
</style>
</head>
<body><main>
<header>
<h1>RRUL firmware comparison</h1>
<p>{device} · {role} · {configuration} · {length} s load · Flent {version}</p>
</header>
<h2>Median across runs</h2>
<p>{counts}</p><p>{note}</p>
<div class="charts">{charts}</div>
<h2>Individual runs</h2>
<div class="table"><table>
<thead><tr><th>Firmware</th><th>Run and plots</th><th>Download (Mbps)</th><th>Upload (Mbps)</th>
<th>Idle p50 (ms)</th><th>Loaded p50 (ms)</th><th>Loaded p95 (ms)</th><th>Loaded replies</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></div>
{skipped_note}
<p>RRUL loads both directions simultaneously. Throughput sums four per-flow Netperf means per direction.
RTT percentiles use raw ICMP replies received in the nominal load window. Missing replies can make RTT
percentiles look better. The schedule allows about {expected_replies} probes during load.
The reply count shows coverage in that window. Use it alongside the RTT percentiles.</p>
<p>The comparison uses completed sibling runs with matching device, role, configuration, client and test settings.</p>
</main></body></html>
"""
