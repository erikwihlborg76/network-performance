"""Command-line arguments and exit status."""

import argparse
import os
from pathlib import Path
import re
import sys

from . import lab, rrul_report, sqm, sqm_analysis, sqm_plan, workflow


def identifier(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value):
        raise argparse.ArgumentTypeError(
            "use 1–64 letters, digits, dots, underscores or hyphens, starting with a letter or digit"
        )
    return value


def firmware_label(value):
    value = value.strip()
    if not value or len(value) > 80 or not value.isprintable():
        raise argparse.ArgumentTypeError("use a single-line firmware name of 1–80 printable characters")
    return value


def duration(value):
    if not re.fullmatch(r"[1-9][0-9]{0,4}", value):
        raise argparse.ArgumentTypeError("use a positive integer from 1 to 99999 seconds")
    return value


def tcp_port(value):
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("use a TCP port from 1 to 65535")
    return int(value)


def bounds(value):
    number = r"[0-9]+(?:\.[0-9]+)?"
    if not re.fullmatch(rf"(?:{number}(?:,{number})?|,{number})", value):
        raise argparse.ArgumentTypeError("use upper[,lower] or ,lower with non-negative numbers")
    return value


def path(value):
    if not value:
        raise argparse.ArgumentTypeError("use a non-empty path")
    return Path(value)


def repeats(value):
    if not re.fullmatch(r"[1-9][0-9]?", value) or int(value) > 50:
        raise argparse.ArgumentTypeError("use a repeat count from 1 to 50")
    return int(value)


def make_parsers():
    parser = argparse.ArgumentParser(description="Network performance benchmarking toolkit.", allow_abbrev=False)
    commands = parser.add_subparsers(required=True)

    apply_wifi = commands.add_parser("wifi-apply", help="Apply a private Wi-Fi profile over SSH", allow_abbrev=False)
    test = commands.add_parser("test", help="Run repeated RRUL trials with device observations", allow_abbrev=False)
    for guided in (apply_wifi, test):
        guided.add_argument("--profile", default="lab", metavar="NAME", help="profile in config/local/ (default lab)")
        action = guided.add_mutually_exclusive_group()
        action.add_argument("--dry-run", action="store_true", help="preview the profile without connecting or running traffic")
        action.add_argument("--refresh-host-key", action="store_true",
                            help="prompt for the AP's verified public SSH host key after a firmware flash")
    test.add_argument("--role", required=True, choices=("ap", "router"))
    test.add_argument("--repeat", type=repeats, metavar="N", help="override the profile repeat count")

    benchmark = commands.add_parser(
        "benchmark", help="Run one benchmark and generate its plots", allow_abbrev=False,
    )
    benchmark.add_argument("--backend", choices=("rrul", "iperf3"), default="rrul", help="benchmark backend (default rrul)")
    benchmark.add_argument("--device", required=True, type=identifier, metavar="ID")
    benchmark.add_argument("--config", type=identifier, metavar="LABEL",
                           help="test setup label (required except for labeled RRUL runs, which default to 'default')")
    benchmark.add_argument("--role", choices=("router", "ap"), help="RRUL role with --firmware, or iperf3 AP role with --config")
    benchmark.add_argument("--firmware", type=firmware_label, metavar="NAME",
                           help="RRUL firmware name and optional version (requires --role)")
    benchmark.add_argument(
        "--target", metavar="HOST", help="single authorized test server (or NETBENCH_TARGET, then rcfile hosts for RRUL)",
    )
    benchmark.add_argument(
        "--length", type=duration, default="60", metavar="SECONDS", help="load duration (default 60)",
    )
    benchmark.add_argument("--port", type=tcp_port, metavar="PORT", help="iperf3 server TCP port (default 5201)")
    benchmark.add_argument(
        "--rcfile", type=path, metavar="FILE",
        help="trusted Flent rcfile (default config/flent.local.ini if present, else config/flent.example.ini)",
    )
    benchmark.add_argument(
        "--output-dir", type=path, metavar="DIR", help="parent for unique result directories (default results/)",
    )
    benchmark.add_argument(
        "--throughput-bounds", type=bounds, metavar="BOUNDS", help="upper[,lower] or ,lower in Mbps (default autoscale)",
    )
    benchmark.add_argument(
        "--latency-bounds", type=bounds, metavar="BOUNDS", help="upper[,lower] or ,lower in ms (default autoscale)",
    )

    compare = commands.add_parser(
        "compare", help="Combine completed benchmark reports side by side", allow_abbrev=False,
        description="Combine completed benchmark reports in the supplied order. "
        "Use the same plot bounds and test settings for meaningful visual comparisons.",
    )
    compare.add_argument(
        "--output-dir", type=path, metavar="DIR",
        help="parent for unique comparison directories (default results/comparisons/)",
    )
    compare.add_argument("--replot", action="store_true", help="redraw saved RRUL data at shared scales without running traffic")
    compare.add_argument("--throughput-bounds", type=bounds, metavar="BOUNDS",
                         help="throughput bounds for --replot (default 1000,0 Mbps)")
    compare.add_argument("--latency-bounds", type=bounds, metavar="BOUNDS",
                         help="latency bounds for --replot (default 1000,0 ms)")
    compare.add_argument("runs", nargs="*", type=path, metavar="RUN_DIR", help="at least two completed run directories")
    report = commands.add_parser(
        "firmware-report", help="Refresh the firmware comparison for a saved RRUL run", allow_abbrev=False,
    )
    report.add_argument("run", type=path, metavar="RUN_DIR", help="completed RRUL run collected with --role and --firmware")
    suite = commands.add_parser(
        "sqm", help="Plan or run operator-guided wired SQM trials", allow_abbrev=False,
    )
    suite.add_argument("--plan", type=path, metavar="FILE", help="private SQM plan in JSON")
    suite.add_argument("--dry-run", action="store_true", help="preview without tool, DNS, route or SSH queries")
    suite.add_argument("--output-dir", type=path, metavar="DIR", help="parent for a new suite (default results/)")
    options = suite.add_mutually_exclusive_group()
    options.add_argument("--stage", choices=("control", "baseline"), help="run a separate direct control or only the baseline")
    options.add_argument("--rate", type=sqm_plan.rate_pair, metavar="DOWN[,UP]", help="run one shaping setting in Mbps")
    suite.add_argument("--resume", type=path, metavar="SUITE_DIR", help="retry unfinished trials in a saved suite")
    suite.add_argument("--control-from", type=path, metavar="SUITE_DIR", help="link an existing completed direct control")
    suite.add_argument("--ssh", action="store_true", help="enable optional read-only SSH via the configured alias")
    suite.add_argument("--manual-queues", type=path, metavar="DIR", help="read timestamped manual qdisc snapshots")
    suite.add_argument("--confirm-setting", action="store_true", help="confirm one setting for noninteractive collection")
    suite.add_argument("--confirm-path", action="store_true",
                       help="affirm the direct path or the WAN source already observed on the guest")
    suite.add_argument("--exploratory", action="store_true", help="allow unverified trials without certifying capacity")

    summary = commands.add_parser("sqm-report", help="Regenerate an SQM report without traffic", allow_abbrev=False)
    summary.add_argument("suite", type=path, metavar="SUITE_DIR")
    summary.add_argument("--manual-queues", type=path, metavar="DIR", help="attach saved snapshots by unique trial name")
    return parser, compare


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser, compare_parser = make_parsers()
    command = argv[0] if argv else None
    if command == "compare":
        # Allow options between run paths and preserve literal paths after --.
        compare_args = argv[1:]
        separator = compare_args.index("--") if "--" in compare_args else len(compare_args)
        args = compare_parser.parse_intermixed_args(compare_args[:separator])
        try:
            args.runs.extend(map(path, compare_args[separator + 1:]))
        except argparse.ArgumentTypeError as error:
            compare_parser.error(str(error))
    else:
        args = parser.parse_args(argv)
        if command == "benchmark" and args.config is None and args.role is None and args.firmware is None:
            parser.error("benchmark requires --config, or both --role and --firmware")

    os.umask(0o077)
    try:
        if command == "wifi-apply":
            output = lab.apply(args.profile, args.dry_run, refresh_host_key=args.refresh_host_key)
        elif command == "test":
            output = lab.test(args.profile, args.role, args.repeat, args.dry_run, refresh_host_key=args.refresh_host_key)
        elif command == "compare":
            output = workflow.compare(args.runs, args.output_dir, replot=args.replot,
                                      throughput_bounds=args.throughput_bounds, latency_bounds=args.latency_bounds)
        elif command == "firmware-report":
            output = rrul_report.write_report(args.run)
        elif command == "sqm":
            output = sqm.run(args.plan, output_dir=args.output_dir, stage=args.stage, rate=args.rate,
                             dry_run=args.dry_run, resume=args.resume, control=args.control_from,
                             use_ssh=args.ssh, manual=args.manual_queues, confirmed_setting=args.confirm_setting,
                             confirmed_path=args.confirm_path, exploratory=args.exploratory)
        elif command == "sqm-report":
            output = sqm_analysis.report(args.suite.resolve(), args.manual_queues)
        else:
            output = workflow.benchmark(
                backend=args.backend, port=args.port, device=args.device, configuration=args.config, target=args.target,
                length=args.length, rcfile=args.rcfile, output_dir=args.output_dir,
                role=args.role, firmware=args.firmware,
                throughput_bounds=args.throughput_bounds, latency_bounds=args.latency_bounds,
            )
    except workflow.USER_ERRORS as error:
        print(f"Error: {error}", file=sys.stderr)
        return workflow.exit_code(error)
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130

    if output is not None:
        print(output)
    return 0
