"""Operator-guided wired SQM collection using ordinary benchmark artifacts."""

from contextlib import contextmanager
import ipaddress
import json
from pathlib import Path
import platform
import subprocess
import sys
import time

from . import flent, iperf3, observe, router_observe, sqm_analysis, sqm_plan, workflow
from .process import stop


def preview(plan, stages):
    count = sum(len(stage.profiles) * plan["repeats"] for stage in stages)
    duration = sum(sqm_plan.duration(plan, profile) + plan["cooldown"]
                   for stage in stages for profile in stage.profiles) * plan["repeats"]
    print(f"IPv4 lab target {plan['target']} · {count} trials · about {duration} s excluding manual pauses and plotting")
    for stage in stages:
        setting = f"{stage.rates[0]*1000}/{stage.rates[1]*1000} kbit/s down/up" if stage.rates else {
            "control": "direct wired control", "baseline": "routed NAT with SQM off"}[stage.id]
        print(f"  {setting}: {', '.join(stage.profiles)} × {plan['repeats']}")


def path_evidence(plan, stage, machine, confirmation):
    reasons = []
    observed = {}
    try:
        local = observe.linux_route(plan["target"])
        observed["client_route"] = local
        if machine == "wsl":
            host = observe.windows_route(plan["target"])
            observed["host_route"] = {key: host.get(key) for key in
                                      ("state", "interface", "gateway", "source_ip", "other_default_routes",
                                       "tx_link_mbps", "rx_link_mbps")}
            if host.get("state") != "ethernet":
                reasons.append("The Windows host route was not verified on physical Ethernet.")
            if host.get("other_default_routes"):
                reasons.append("Windows has another default path. Check secondary adapters and VPNs.")
            gateway = host.get("gateway")
        else:
            interface = Path("/sys/class/net") / local["dev"]
            if (not (interface / "device").exists() or (interface / "phy80211").exists()
                    or (interface / "wireless").is_dir()):
                reasons.append("The Linux route was not verified on physical Ethernet.")
            routes = json.loads(observe.query(["ip", "-j", "route", "show", "default"], timeout=3))
            if len({item.get("dev") for item in routes if item.get("dev")}) > 1:
                reasons.append("Linux has another active default path.")
            gateway = local.get("gateway")
            try:
                link = int((interface / "speed").read_text(encoding="ascii").strip())
                observed["link_mbps"] = link if link > 0 else None
            except (OSError, ValueError):
                observed["link_mbps"] = None
        observed["effective_gateway"] = gateway
        if stage == "control":
            if gateway not in (None, "0.0.0.0"):
                reasons.append("The direct control used a gateway.")
        elif not plan["lan_gateway"] or gateway != plan["lan_gateway"]:
            reasons.append("The route does not establish the specified LAN gateway. Check for same-subnet bypass.")
    except (ValueError, KeyError, TypeError, OSError):
        reasons.append("The route could not be inspected locally.")
    if stage == "control":
        if confirmation != "direct":
            reasons.append("The operator did not confirm the router was bypassed.")
    elif not plan["wan_source"] or confirmation != plan["wan_source"]:
        reasons.append("The operator did not confirm the guest saw the router WAN IPv4 as the source.")
    observed.update(verified=not reasons, reasons=reasons, operator_confirmation=confirmation,
                    confirmation_source="operator" if confirmation else "unknown")
    return observed


def confirm(plan, stage, agreed, confirmed_path):
    if stage.id == "control":
        detail = "Connect the client directly to the wired guest LAN. Bypass the test router."
    elif stage.id == "baseline":
        detail = "Connect behind the test router. Keep IPv4 NAT on and manually disable SQM."
    else:
        down, up = stage.rates
        detail = f"Set SQM manually to download {down*1000} and upload {up*1000} kbit/s."
    print(detail + " Keep the configured acceleration setting fixed.")
    expected = "direct" if stage.id == "control" else plan["wan_source"]
    if not agreed:
        try:
            if input("Type 'yes' to confirm the setting is effective: ").strip().lower() != "yes":
                raise ValueError("The setting was not confirmed. Resume after checking the router.")
            if not confirmed_path:
                if stage.id == "control":
                    answer = input("Type 'direct' if the router is bypassed, or leave blank: ").strip()
                    return "direct" if answer == "direct" else None
                answer = input("Guest-observed source IPv4 for this routed path (blank if unknown): ").strip()
                return str(ipaddress.IPv4Address(answer)) if answer else None
        except EOFError as error:
            raise ValueError("Setting confirmation requires an interactive terminal") from error
    return expected if confirmed_path else None


@contextmanager
def locked(suite):
    # The suite runs in Linux or WSL2. flock releases the lease when the process exits.
    import fcntl
    with (suite / ".run.lock").open("a") as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("This suite is already running") from error
        yield


def tool_version(executable, flag):
    try:
        return observe.query([executable, flag], timeout=5).strip().splitlines()[0][:240]
    except (ValueError, IndexError):
        return "unavailable"


def make_tools(stages):
    profiles = {profile for stage in stages for profile in stage.profiles}
    tools = {}
    if profiles.intersection(flent.DIRECTIONS):
        tools.update(flent=workflow.require_command("flent"), netperf=workflow.require_command("netperf"),
                     image=workflow.image_tool())
    if profiles.intersection(sqm_plan.IPERF):
        tools["iperf3"] = workflow.require_command("iperf3")
    return tools


def versions(tools):
    return {name: tool_version(executable, flag) for name, flag in
            (("flent", "--version"), ("netperf", "-V"), ("iperf3", "--version"))
            if (executable := tools.get(name))}


def trial(suite, plan, stage, profile, repeat, tools, evidence, *, router, manual, exploratory):
    stem = f"{stage.id}-{profile}-r{repeat}"
    directory = workflow.new_directory(suite / "trials", stem)
    mode = profile[6:] if profile in sqm_plan.IPERF else None
    target, length = plan["target"], plan["duration"]
    options = dict(rcfile=workflow.EXAMPLE_RC, target=target, length=length, title=stem,
                   workload=profile, delay=plan["idle"])
    command = (iperf3.capacity_command(tools["iperf3"], target, length, mode, plan["iperf3_port"], plan["warmup"])
               if mode else flent.command(tools["flent"], directory, **options))
    metadata = {"schema_version": 1, "stage": stage.id, "rates_mbps": stage.rates, "repetition": repeat,
                "workload": profile, "command": list(map(str, command)), "planned_load_seconds": length,
                "path": evidence, "settings_confirmed": True, "exploratory": exploratory,
                "settings": {"discipline": plan["queue_discipline"], "overhead_bytes": plan["overhead_bytes"],
                             "acceleration": plan["acceleration"]}}
    workflow.write_status(directory, "running")
    observe.save_json(directory / "trial.json", metadata)
    (directory / "metadata.txt").write_text(f"backend={'iperf3' if mode else profile}\nsuite=sqm\n",
                                             encoding="utf-8")
    print(f"Trial {stem} · {directory}", flush=True)
    cpu = None
    timing = {}
    try:
        if stage.rates:
            router_observe.snapshot(router, directory, "before", manual, stem)
        cpu = router_observe.cpu_start(router, directory, sqm_plan.duration(plan, profile) + 10)
        with (directory / "run.log").open("wb") as log:
            timing["started"] = observe.now()
            try:
                if mode:
                    iperf3.collect_capacity(tools["iperf3"], directory, log, address=target, length=length,
                                           mode=mode, port=plan["iperf3_port"], warmup=plan["warmup"])
                else:
                    raw = flent.collect(tools["flent"], directory, log, **options)
            finally:
                timing["ended"] = observe.now()
                metadata["timing"] = timing
                # Preserve the primary load exception even if optional cleanup or writing evidence fails.
                failed = sys.exc_info()[0] is not None
                try:
                    if cpu is not None:
                        try:
                            stop(cpu)
                        except OSError:
                            print("Warning: the CPU sampler cleanup failed.", file=sys.stderr)
                        cpu = None
                    if stage.rates:
                        router_observe.snapshot(router, directory, "after", manual, stem)
                    observe.save_json(directory / "trial.json", metadata)
                except (Exception, KeyboardInterrupt):
                    if not failed:
                        raise
            if mode:
                iperf3.capacity_result(directory / "iperf3.json", length, mode, plan["warmup"],
                                       target=target, port=plan["iperf3_port"])
            else:
                sqm_analysis.flent_metrics(directory, plan, profile)
                plots = flent.render(tools["flent"], raw, log, rcfile=workflow.EXAMPLE_RC,
                                     throughput_bounds=None, latency_bounds=None, workload=profile, timeout=30)
                subprocess.run([tools["image"], *plots, "-append", directory / "combined.png"], check=True, timeout=30)
                if not (directory / "combined.png").stat().st_size:
                    raise ValueError("combined.png is empty")
        workflow.write_status(directory, "complete")
    except (Exception, KeyboardInterrupt) as error:
        metadata.update(error=type(error).__name__)
        try:
            if cpu is not None:
                stop(cpu)
            observe.save_json(directory / "trial.json", metadata)
            workflow.write_status(directory, f"failed ({workflow.exit_code(error)})")
        except OSError:
            pass
        raise


def run(plan_path, *, output_dir=None, stage=None, rate=None, dry_run=False, resume=None, control=None,
        use_ssh=False, manual=None, confirmed_setting=False, confirmed_path=False, exploratory=False):
    if resume:
        suite = resume.resolve()
        manifest = observe.read_json(suite / "manifest.json")
        if manifest.get("schema_version") != 1:
            raise ValueError("unsupported SQM suite manifest")
        plan = sqm_plan.validate(manifest["plan"], live=not dry_run)
        if plan_path and sqm_plan.load(plan_path, live=not dry_run) != plan:
            raise ValueError("resume requires the original plan settings")
        if output_dir or control:
            raise ValueError("resume uses the original suite and wired control reference")
        if (manifest["kind"] == "control") != (stage == "control"):
            if stage is None and manifest["kind"] == "control" and rate is None:
                stage = "control"
            else:
                raise ValueError("direct control and routed measurements use separate suite directories")
        use_ssh = use_ssh or manifest.get("use_ssh", False)
        exploratory = exploratory or manifest.get("exploratory", False)
        manual = manual or (Path(manifest["manual_observations"]) if manifest.get("manual_observations") else None)
    else:
        if plan_path is None:
            raise ValueError("specify --plan or --resume")
        plan = sqm_plan.load(plan_path, live=not dry_run)
    stages = sqm_plan.schedule(plan, stage=stage, rate=rate)
    preview(plan, stages)
    if dry_run:
        return None
    machine = workflow.benchmark_platform()
    if machine not in ("wsl", "linux"):
        raise ValueError("run the wired SQM suite in WSL2 or native Linux")
    if len(stages) > 1 and (confirmed_setting or not sys.stdin.isatty()):
        raise ValueError("noninteractive collection requires a single --stage or --rate and --confirm-setting")
    if not sys.stdin.isatty() and not confirmed_setting:
        raise ValueError("use --confirm-setting for a single noninteractive setting")
    if use_ssh and manual:
        raise ValueError("choose SSH or manual queue observation")
    if use_ssh and not plan["router"].get("ssh_alias"):
        raise ValueError("--ssh requires a trusted router.ssh_alias in the plan")
    if use_ssh and stage == "control":
        raise ValueError("a direct wired control does not observe the router")
    if control and stage == "control":
        raise ValueError("a control suite cannot reference another control")
    if manual and not manual.is_dir():
        raise ValueError("the manual observation directory does not exist")
    if manual:
        manual = manual.resolve()
    tools = make_tools(stages)
    tool_versions = versions(tools)
    client = {"platform": machine, "hostname": platform.node(), "kernel": platform.release(),
              "wsl_mode": observe.wsl_mode() if machine == "wsl" else None}
    if not resume:
        suite = workflow.new_directory(output_dir or workflow.RESULTS, f"sqm-{plan['device']}")
        manifest = {"schema_version": 1, "created_at": observe.now(), "kind": "control" if stage == "control" else "routed",
                    "plan": plan, "client": client, "versions": tool_versions,
                    "control": str(control.resolve()) if control else None, "exploratory": exploratory,
                    "manual_observations": str(manual) if manual else None, "use_ssh": use_ssh}
        if control:
            control_rows, count = sqm_analysis.control_evidence(manifest, plan)
            manifest["control_evidence"] = {"trials": control_rows, "repeats": count}
        observe.save_json(suite / "manifest.json", manifest)
        (suite / "trials").mkdir()
    elif client != manifest["client"] or any(
            key in manifest["versions"] and manifest["versions"][key] != value for key, value in tool_versions.items()):
        raise ValueError("client or tool versions changed. Start a separate suite to preserve comparable trials.")
    print(f"Suite directory: {suite}", flush=True)
    router = plan["router"] if use_ssh else {**plan["router"], "ssh_alias": None}
    with locked(suite):
        observe.save_json(suite / "manifest.json", {**manifest, "versions": {**manifest["versions"], **tool_versions},
                          "use_ssh": use_ssh, "manual_observations": str(manual) if manual else None})
        try:
            for setting in stages:
                summary = sqm_analysis.summarize(suite)
                if setting.rates and setting.rates != sqm_plan.SANITY and summary["sanity"] != "verified":
                    if not exploratory and not plan["smoke"]:
                        raise ValueError(f"100 Mbps shaping proof is {summary['sanity']}. "
                                         "Complete baseline and shaping proof or explicitly select --exploratory.")
                remaining = []
                for repeat in range(1, plan["repeats"] + 1):
                    for profile in setting.profiles:
                        previous = sqm_analysis.eligible_repeats(summary["trials"], setting.id, profile)
                        if not any(row["repetition"] == repeat for row in previous):
                            remaining.append((profile, repeat))
                if not remaining:
                    continue
                confirmation = confirm(plan, setting, confirmed_setting, confirmed_path)
                evidence = path_evidence(plan, setting.id, machine, confirmation)
                route = evidence.get("host_route") or evidence.get("client_route") or {}
                interface = route.get("interface") or route.get("dev") or "unavailable"
                print(f"Route to {plan['target']} via {interface}, "
                      f"gateway {evidence.get('effective_gateway') or 'on-link/unknown'} "
                      f"(expected {plan['lan_gateway'] if setting.id != 'control' else 'on-link'}).")
                for reason in evidence["reasons"]:
                    print(f"Path evidence: {reason}", file=sys.stderr)
                if not evidence["verified"] and not exploratory and not plan["smoke"]:
                    print("Warning: trials with unverified routing cannot certify capacity.", file=sys.stderr)
                for profile, repeat in remaining:
                    trial(suite, plan, setting, profile, repeat, tools, evidence, router=router,
                          manual=manual, exploratory=exploratory)
                    time.sleep(plan["cooldown"])
        finally:
            failed = sys.exc_info()[0] is not None
            try:
                result = sqm_analysis.report(suite)
                if failed:
                    print(f"SQM report: {result}", file=sys.stderr)
            except (OSError, ValueError):
                if not failed:
                    raise
    return result
