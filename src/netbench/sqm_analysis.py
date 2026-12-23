"""Offline SQM trial metrics, verification and capacity reports."""

import bz2
from collections import defaultdict
import csv
import gzip
from io import StringIO
import json
from pathlib import Path
from statistics import median
import zlib

from . import flent, iperf3, observe, router_observe, sqm_plan
from .rrul_report import CLASSES, number, percentile


DIRECTIONS = ("download", "upload")


def flow_names(workload):
    classes = {"rrul": CLASSES, "rrul_be": ("BE", "BE2", "BE3", "BE4")}
    if workload in classes:
        return {direction: [f"TCP {direction} {name}" for name in classes[workload]]
                for direction in DIRECTIONS}
    return {direction: [f"TCP {direction}::{index}" for index in range(1, 5)]
            for direction in flent.DIRECTIONS[workload]}


def weighted_rates(raw, flows, origin, start, end):
    """Use only the intersection of real Netperf intervals across required flows."""
    events = defaultdict(list)
    for direction, names in flows.items():
        for name in names:
            previous_end = start
            for point in sorted(raw.get(name, []), key=lambda point: point["t"]):
                right = round(number(point["t"]) - origin, 6)
                left = max(previous_end, round(right - number(point["dur"]), 6))
                right = min(right, end)
                if right <= left:
                    continue
                previous_end = right
                events[left].append((1, name, direction, number(point["val"])))
                events[right].append((0, name, direction, 0))
    total_flows = sum(map(len, flows.values()))
    active = {}
    seconds = 0.0
    totals = dict.fromkeys(flows, 0.0)
    previous = start
    for at, changes in sorted(events.items()):
        if len(active) == total_flows:
            delta = at - previous
            seconds += delta
            for direction, rate in active.values():
                totals[direction] += rate * delta
        for insert, name, direction, rate in sorted(changes):
            if insert:
                active[name] = (direction, rate)
            else:
                active.pop(name, None)
        previous = at
    return {key: value / seconds if seconds else None for key, value in totals.items()}, seconds


def latency(samples, origin, idle_end, start, end, step, series):
    points = [(round(number(row["t"]) - origin, 6), number(row["val"])) for row in samples]
    idle = [rtt for at, rtt in points if 0 <= at < idle_end]
    loaded = [rtt for at, rtt in points if start <= at < end]
    idle_p50 = median(idle) if idle else None
    data = {"idle_p50_ms": idle_p50, "idle_replies": len(idle), "loaded_replies": len(loaded),
            "idle_expected": round(idle_end / step) if step else None,
            "loaded_expected": round((end - start) / step) if step else None,
            "loss_percent": None}
    sent, received = series.get("PACKETS_SENT"), series.get("PACKETS_RECEIVED")
    if type(sent) is int and type(received) is int and 0 <= received <= sent and sent:
        data.update(loss_percent=100 * (sent - received) / sent, loss_scope="whole capture",
                    packets_sent=sent, packets_received=received)
    for label, rank in (("p50", .5), ("p95", .95), ("p99", .99)):
        value = percentile(loaded, rank) if loaded else None
        data[f"loaded_{label}_ms"] = value
        data[f"added_{label}_ms"] = value - idle_p50 if value is not None and idle_p50 is not None else None
    return data


def flent_metrics(directory, plan, workload):
    path = flent.raw_file(directory)
    source = {".bz2": bz2.open, ".gz": gzip.open}.get(path.suffix, open)
    with source(path, "rt", encoding="utf-8") as contents:
        data = json.load(contents)
    meta = data["metadata"]
    if (meta["NAME"] != workload or meta.get("FAILED_RUNNERS") or meta.get("FAKE_RAW_VALUES")
            or meta.get("IP_VERSION") != 4 or number(meta["LENGTH"]) != plan["duration"]):
        raise ValueError("the Flent capture does not match the requested IPv4 workload")
    hosts = meta.get("HOSTS") or [meta.get("HOST")]
    if not isinstance(hosts, list) or hosts != [plan["target"]]:
        raise ValueError("the saved Flent target differs from the suite plan")
    delay = (number(meta["TOTAL_LENGTH"]) - plan["duration"]) / 2
    step = number(meta["STEP_SIZE"])
    if delay != plan["idle"] or step <= 0:
        raise ValueError("Flent timing differs from the plan")
    start, end = delay + plan["warmup"], delay + plan["duration"]
    origin = router_observe.epoch(meta["T0"])
    raw = data["raw_values"]
    series = meta["SERIES_META"]
    flows = flow_names(workload)
    if any(series.get(name, {}).get("UNITS") != "Mbits/s" for names in flows.values() for name in names):
        raise ValueError("missing TCP streams or unrecognized throughput units")
    rates, seconds = weighted_rates(raw, flows, origin, start, end)
    icmp, udp = {}, {}
    for name in series:
        if name == "Ping (ms) ICMP" or name.startswith("Ping (ms) UDP "):
            if series[name].get("UNITS") != "ms":
                continue
            info = latency(raw.get(name, []), origin, delay, start, end,
                           step if name.endswith(" ICMP") else None, series[name])
            if name.endswith(" ICMP"):
                icmp = info
            else:
                udp[name] = info
    return {"mbps": rates, "tcp_observed_seconds": seconds, "coverage": min(1, seconds / (end - start)),
            "windows_seconds": {"idle": [0, delay], "steady": [start, end]},
            "icmp": icmp, "udp": udp, "flent_version": meta.get("FLENT_VERSION")}


def read_trials(suite, plan):
    rows = []
    for path in sorted((suite / "trials").glob("*")):
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            row = observe.read_json(path / "trial.json")
            status = (path / "status.txt").read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            rows.append({"directory": path.name, "status": "incomplete", "metrics": {},
                         "read_error": "Trial metadata or status is unavailable."})
            continue
        row.update(directory=path.name, status=status, metrics={})
        if status != "complete":
            rows.append(row)
            continue
        try:
            workload = row["workload"]
            if workload.startswith("iperf-"):
                row["metrics"] = {"mbps": iperf3.capacity_result(
                    path / "iperf3.json", plan["duration"], workload[6:], plan["warmup"],
                    target=plan["target"], port=plan["iperf3_port"])}
            else:
                row["metrics"] = flent_metrics(path, plan, workload)
            timing = row.get("timing") or {}
            if row.get("rates_mbps"):
                before, after = {}, {}
                for name, snapshot in (("before", before), ("after", after)):
                    try:
                        snapshot.update(observe.read_json(path / f"queues-{name}.json"))
                    except (OSError, ValueError, TypeError):
                        pass
                manual_path = path / "queues-manual.json"
                if manual_path.is_file():
                    manual = observe.read_json(manual_path)
                    before, after = manual["before"], manual["after"]
                row["queues"] = router_observe.queue_deltas(before, after, timing, plan["queue_discipline"])
                row["queue_sources"] = {key: item.get("source") for key, item in (("before", before), ("after", after))}
            if timing:
                idle = plan["idle"] if not workload.startswith("iperf-") else 0
                start = router_observe.epoch(timing["started"]) + idle + plan["warmup"]
                end = router_observe.epoch(timing["started"]) + idle + plan["duration"]
                try:
                    row["cpu"] = router_observe.read_cpu(path / "router-cpu.log", start, end)
                except (OSError, ValueError):
                    row["cpu"] = None
        except (OSError, EOFError, zlib.error, KeyError, ValueError, TypeError, AttributeError, OverflowError) as error:
            row["read_error"] = f"Required measurement or evidence is unavailable ({type(error).__name__})."
        rows.append(row)
    return rows


def eligible_repeats(rows, stage, workload):
    # Preserve all attempts in the report. At most one usable completed measurement represents each repeat.
    by_repeat = {}
    for row in rows:
        if (row.get("stage") == stage and row.get("workload") == workload and row["status"] == "complete"
                and row.get("metrics") and not row.get("read_error")):
            by_repeat[row["repetition"]] = row
    return list(by_repeat.values())


def adequate(rows, stage, workload, goals, repeats, coverage=None):
    trials = eligible_repeats(rows, stage, workload)
    if len(trials) < repeats:
        return False
    return all(row.get("path", {}).get("verified")
               and (coverage is None or row["metrics"].get("coverage", 0) >= coverage)
               and all((row["metrics"]["mbps"].get(direction) or 0) >= target for direction, target in goals.items())
               for row in trials)


def shape_evidence(row, plan):
    rates = row.get("rates_mbps")
    measured = row.get("metrics", {}).get("mbps") or {}
    if not rates or not measured or any(value is None for value in measured.values()):
        return "unknown", "TCP data is unavailable."
    if row["metrics"]["coverage"] < plan["policy"]["min_coverage"]:
        return "unknown", "TCP interval coverage is too sparse."
    configured = dict(zip(DIRECTIONS, rates))
    if any(rate > configured[direction] * (1 + plan["policy"]["cap_tolerance"]) for direction, rate in measured.items()):
        return "bypass", "TCP payload clearly exceeded the configured cap."
    for direction, rate in measured.items():
        queue = row.get("queues", {}).get(direction, {})
        observed = queue.get("observed_rate_mbps")
        if observed is not None and abs(observed - configured[direction]) > max(1, configured[direction] * .01):
            return "unknown", f"The observed {direction} shaper rate did not match the confirmed setting."
        queued = queue.get("bytes")
        if queued == 0 and rate > 1:
            return "bypass", f"The {direction} queue did not count the measured load."
        expected = rate * 1e6 / 8 * row["metrics"]["tcp_observed_seconds"]
        if not expected or queued is None or queued < expected * plan["policy"]["min_queue_byte_ratio"]:
            detail = queue.get("reason")
            return "unknown", detail or f"The {direction} queue lacks byte evidence consistent with the trial."
        # The qdisc snapshots include the idle/recovery phases as well as payload.
        max_bytes = configured[direction] * 1e6 / 8 * (plan["duration"] + 2 * plan["idle"]) * 1.25
        if queued > max_bytes:
            return "unknown", f"The {direction} queue counted more traffic than the trial can explain."
    if not row.get("path", {}).get("verified") or not row.get("settings_confirmed"):
        return "unknown", "The routed path or effective setting was not confirmed."
    return "verified", "The measured load respected the cap and traversed the expected queue."


def control_adequate(control_rows, workload, goals, control_repeats):
    profile = {"tcp_ndown": "iperf-reverse", "tcp_nup": "iperf-normal"}.get(workload, "iperf-bidir")
    return adequate(control_rows, "control", profile, goals, control_repeats)


def evaluate(rows, plan, control_rows=(), control_repeats=3, exploratory=False):
    policy = plan["policy"]
    repeats = plan["repeats"]
    names = sqm_plan.FLENT
    sanity_id = sqm_plan.stage_id(sqm_plan.SANITY)
    for row in rows:
        if row.get("rates_mbps"):
            state, reason = shape_evidence(row, plan)
            row["shaping"] = {"status": state, "reason": reason}
    proofs = {profile: eligible_repeats(rows, sanity_id, profile) for profile in names}
    sanity_bypass = any(row.get("shaping", {}).get("status") == "bypass" for row in rows
                        if row.get("stage") == sanity_id)
    sanity = not sanity_bypass and all(
        len(trials) >= repeats and all(row["shaping"]["status"] == "verified" for row in trials)
        and adequate(rows, "baseline", name, {direction: 100 * (1 + policy["cap_tolerance"])
                     for direction in flent.DIRECTIONS[name]}, repeats, policy["min_coverage"])
        and control_adequate(control_rows, name, {direction: 100 * (1 + policy["cap_tolerance"])
                             for direction in flent.DIRECTIONS[name]}, control_repeats)
        for name, trials in proofs.items())

    for row in rows:
        row["verdict"], row["reasons"] = "inconclusive", []
        reasons = row["reasons"]
        rate = row.get("rates_mbps")
        workload = row.get("workload")
        if row["status"] != "complete" or row.get("read_error"):
            reasons.append(row.get("read_error") or "Trial did not complete.")
        elif not rate:
            reasons.append("Endpoint or routed baseline. This trial has no shaping verdict.")
        else:
            measured = row["metrics"]["mbps"]
            goals = {key: value for key, value in sqm_plan.goal(plan, rate, workload).items() if key in measured}
            row["payload_goal_mbps"] = goals
            row["ratio_of_shaper"] = {key: measured[key] / rate[DIRECTIONS.index(key)] if measured[key] is not None
                                      else None for key in goals}
            shape = row["shaping"]
            if shape["status"] != "verified":
                reasons.append(shape["reason"])
            if not sanity:
                reasons.append("The 100 Mbps shaping proof is incomplete or failed.")
            if plan["smoke"] or plan["duration"] < 60 or repeats < 3 or plan["idle"] < 10 or plan["cooldown"] < 10:
                reasons.append("Short or reduced-repeat measurements cannot certify capacity.")
            if exploratory or row.get("exploratory"):
                reasons.append("The suite or trial is exploratory.")
            if not policy["accepted"]:
                reasons.append("The TCP payload goal was not explicitly accepted or calibrated.")
            headroom = {key: value * policy["control_headroom"] for key, value in goals.items()}
            if not control_adequate(control_rows, workload, headroom, control_repeats):
                reasons.append("Direct wired controls did not establish sufficient endpoint capacity.")
            if not adequate(rows, "baseline", workload, headroom, repeats, policy["min_coverage"]):
                reasons.append("Unshaped forwarding did not establish sufficient capacity for this workload.")
            icmp = row["metrics"].get("icmp") or {}
            if (icmp.get("loaded_replies", 0) < max(10, (icmp.get("loaded_expected") or 0) * policy["min_coverage"])
                    or icmp.get("idle_replies", 0) < max(5, (icmp.get("idle_expected") or 0) * policy["min_coverage"])
                    or icmp.get("added_p99_ms") is None):
                reasons.append("ICMP baseline or loaded samples are too sparse.")
            if not reasons:
                for direction, goal in goals.items():
                    if measured[direction] < goal:
                        reasons.append(f"{direction} TCP payload fell below its goal.")
                for quantile in ("p95", "p99"):
                    if icmp[f"added_{quantile}_ms"] > policy[f"added_{quantile}_ms"]:
                        reasons.append(f"Added ICMP {quantile} exceeded its threshold.")
                row["verdict"] = "fail" if reasons else "pass"
    rates = []
    for pair in plan["rates_mbps"]:
        stage = sqm_plan.stage_id(pair)
        observed = any(row.get("stage") == stage for row in rows)
        profiles = {}
        for profile in names:
            trials = eligible_repeats(rows, stage, profile)
            decisions = [row["verdict"] for row in trials]
            verdict = ("fail" if "fail" in decisions else
                       "pass" if len(decisions) >= repeats and all(item == "pass" for item in decisions) else
                       "inconclusive" if observed else "untested")
            measures = {}
            for direction in flent.DIRECTIONS[profile]:
                values = [row["metrics"]["mbps"].get(direction) for row in trials
                          if row["metrics"]["mbps"].get(direction) is not None]
                if values:
                    measures[direction] = {"median": median(values), "min": min(values), "max": max(values)}
            profiles[profile] = {"verdict": verdict, "repeats": len(trials), "mbps": measures,
                                 "inconsistent": len(set(decisions)) > 1}
        decisions = [result["verdict"] for result in profiles.values()]
        verdict = ("pass" if all(item == "pass" for item in decisions) else "fail" if "fail" in decisions else
                   "inconclusive" if observed else "untested")
        rates.append({"rate_mbps": pair, "verdict": verdict, "profiles": profiles})
    symmetric = sorted((row for row in rates if row["rate_mbps"][0] == row["rate_mbps"][1]),
                       key=lambda row: row["rate_mbps"][0])
    passing = [row["rate_mbps"][0] for row in symmetric if row["verdict"] == "pass"]
    failures = [row["rate_mbps"][0] for row in symmetric if row["verdict"] == "fail"]
    best = max(passing, default=None)
    return {"rates": rates, "sanity": "bypass" if sanity_bypass else "verified" if sanity else "inconclusive",
            "highest_verified_symmetric_mbps": best,
            "next_higher_failed_mbps": min((item for item in failures if best is not None and item > best), default=None),
            "lower_bound_only": best is not None and all(row["verdict"] in ("pass", "untested") for row in symmetric),
            "non_monotonic": bool(failures and best is not None and min(failures) < best),
            "verdict_880": next((row["verdict"] for row in symmetric if tuple(row["rate_mbps"]) == sqm_plan.GOAL), "untested")}


def control_evidence(manifest, plan):
    recorded = manifest.get("control_evidence")
    if recorded is not None:
        return recorded["trials"], recorded["repeats"]
    if not manifest.get("control"):
        return [], plan["repeats"]
    try:
        path = Path(manifest["control"])
        saved = observe.read_json(path / "manifest.json")
        other = sqm_plan.validate(saved["plan"])
        keys = ("target", "iperf3_port", "duration", "warmup")
        if (saved.get("kind") != "control" or saved.get("client") != manifest.get("client")
                or saved.get("versions", {}).get("iperf3") != manifest.get("versions", {}).get("iperf3")
                or other["smoke"] or other["repeats"] < 3 or any(other[key] != plan[key] for key in keys)):
            return [], plan["repeats"]
        return read_trials(path, other), other["repeats"]
    except (OSError, ValueError, TypeError, KeyError):
        return [], plan["repeats"]


def summarize(suite):
    manifest = observe.read_json(suite / "manifest.json")
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported SQM manifest schema")
    plan = sqm_plan.validate(manifest["plan"])
    trials = read_trials(suite, plan)
    controls, control_repeats = control_evidence(manifest, plan)
    result = evaluate(trials, plan, controls, control_repeats, bool(manifest.get("exploratory")))
    return {"schema_version": 1, **result, "trials": trials, "manifest": manifest}


def attach_manual(suite, source):
    if not source.is_dir():
        raise ValueError("the manual snapshot directory does not exist")
    manifest = observe.read_json(suite / "manifest.json")
    router = sqm_plan.validate(manifest["plan"])["router"]
    attached = 0
    for directory in sorted((suite / "trials").glob("*")):
        if directory.is_symlink() or not (directory / "trial.json").is_file():
            continue
        row = observe.read_json(directory / "trial.json")
        if not row.get("rates_mbps"):
            continue
        # The unique attempt name avoids attaching a retry snapshot to the failed attempt.
        paths = {when: source / f"{directory.name}-{when}.json" for when in ("before", "after")}
        if not all(path.is_file() for path in paths.values()):
            continue
        pair = {}
        for when, path in paths.items():
            snapshot = observe.read_json(path)
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("qdiscs"), list):
                raise ValueError(f"{path.name} requires a qdiscs array")
            snapshot.update(source="operator snapshot",
                            upload_device=router.get("upload_device") or snapshot.get("upload_device")
                            or snapshot.get("wan_device"),
                            download_device=router.get("download_device") or snapshot.get("download_device"))
            pair[when] = snapshot
        if not router_observe.brackets_trial(pair["before"], pair["after"], row.get("timing", {})):
            raise ValueError(f"Manual queue observations do not bracket {directory.name}")
        target = directory / "queues-manual.json"
        if target.is_file() and observe.read_json(target) != pair:
            raise ValueError(f"Manual queue evidence is already attached to {directory.name}")
        if not target.is_file():
            observe.save_json(target, pair)
        attached += 1
    if not attached:
        raise ValueError("No matching manual snapshot pairs. Use the complete unique attempt directory name.")


def report(suite, manual=None):
    if manual is not None:
        attach_manual(suite, manual)
    summary = summarize(suite)
    observe.save_json(suite / "summary.json", summary)
    def rate(value):
        return f"{value:.1f}" if value is not None else "—"
    csv_data = StringIO()
    writer = csv.writer(csv_data)
    writer.writerow(("trial", "stage", "workload", "repetition", "download_mbps", "upload_mbps",
                     "download_ratio_of_shaper", "upload_ratio_of_shaper", "idle_p50_ms", "loaded_p50_ms", "loaded_p95_ms", "loaded_p99_ms", "verdict", "reasons"))
    lines = ["# Wired SQM capacity", "", f"880/880 verdict **{summary['verdict_880']}**.",
             f"100 Mbps shaping proof **{summary['sanity']}**.",
             f"Highest verified passing symmetric rate **{rate(summary['highest_verified_symmetric_mbps'])} Mbps**.",
             f"Next higher observed failure **{rate(summary['next_higher_failed_mbps'])} Mbps**."]
    if summary["lower_bound_only"]:
        lines += ["All tested symmetric rates passed. This is a lower bound."]
    if summary["non_monotonic"]:
        lines += ["A lower rate failed below a passing rate. Retest both."]
    lines += ["", "| Shaper down/up Mbps | Download | Upload | Simultaneous | Overall |",
              "| --- | --- | --- | --- | --- |"]
    for row in summary["rates"]:
        down, up = row["rate_mbps"]
        cells = []
        for profile in sqm_plan.FLENT:
            stats = row["profiles"][profile]
            ranges = ", ".join(f"{key} {rate(v['median'])} ({rate(v['min'])}–{rate(v['max'])})"
                               for key, v in stats["mbps"].items())
            flag = " · inconsistent" if stats["inconsistent"] else ""
            cells.append(f"{stats['verdict']}{flag}" + (f"<br>{ranges}" if ranges else ""))
        lines.append(f"| {down}/{up} | {' | '.join(cells)} | {row['verdict']} |")
    baselines = [("control", summary["manifest"].get("control_evidence", {}).get("trials", [])),
                 ("baseline", summary["trials"])]
    if summary["manifest"]["kind"] == "control":
        baselines = [("control", summary["trials"])]
    lines += ["", "## Endpoint and forwarding baselines", "",
              "| Stage | Workload | Repeats | TCP payload median and range (Mbps) |", "| --- | --- | --- | --- |"]
    for stage, source in baselines:
        for profile in sqm_plan.IPERF + (sqm_plan.FLENT if stage == "baseline" else ()):
            selected = eligible_repeats(source, stage, profile)
            means = []
            for direction in DIRECTIONS:
                values = [row["metrics"]["mbps"][direction] for row in selected
                          if row["metrics"]["mbps"].get(direction) is not None]
                if values:
                    means.append(f"{direction} {rate(median(values))} ({rate(min(values))}–{rate(max(values))})")
            if selected:
                lines.append(f"| {stage} | {profile} | {len(selected)} | {', '.join(means)} |")
    lines += ["", "## Individual trials", "",
              "| Trial | Stage | Workload | TCP down/up Mbps | Idle p50 / loaded p95/p99 ms | Verdict |",
              "| --- | --- | --- | --- | --- | --- |"]
    for row in summary["trials"]:
        metrics = row["metrics"]
        mbps, icmp = metrics.get("mbps", {}), metrics.get("icmp", {})
        down, up = mbps.get("download"), mbps.get("upload")
        reason = " ".join(row["reasons"]) or "Meets the accepted payload and latency goals."
        if row.get("cpu"):
            core = row["cpu"]["busiest_core"]
            cpu = row["cpu"]["cores"][core]
            reason += f" Busiest core {core} p95 {cpu['p95_utilization_percent']:.1f}%."
            if cpu["sustained_saturation"]:
                reason += " Sustained core saturation."
        trial = row["directory"]
        ratios = row.get("ratio_of_shaper", {})
        ratio_note = ", ".join(f"{key} {value:.0%}" for key, value in ratios.items() if value is not None)
        if ratio_note:
            reason += f" Shaper ratios {ratio_note}."
        writer.writerow((trial, row.get("stage"), row.get("workload"), row.get("repetition"), down, up,
                         ratios.get("download"), ratios.get("upload"), *(icmp.get(key) for key in ("idle_p50_ms", "loaded_p50_ms", "loaded_p95_ms", "loaded_p99_ms")),
                         row["verdict"], reason))
        latency_values = " / ".join(rate(icmp.get(key)) for key in ("idle_p50_ms", "loaded_p95_ms", "loaded_p99_ms"))
        lines.append(f"| {trial} | {row.get('stage', '—')} | {row.get('workload', '—')} | "
                     f"{rate(down)} / {rate(up)} | {latency_values} | {row['verdict']}. {reason} |")
    lines += ["", "Rates in the first column are shaper settings. Per-direction measurements are TCP payload.",
              "The JSON includes settings, exact windows, ICMP and UDP sample counts, queue evidence and CPU telemetry.",
              "A saturated core is evidence to investigate alongside direct link and forwarding limits.", ""]
    observe.atomic_write(suite / "summary.csv", csv_data.getvalue())
    output = suite / "summary.md"
    observe.atomic_write(output, "\n".join(lines))
    return output
