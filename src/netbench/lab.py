"""Guided Wi-Fi setup and repeated RRUL collection."""

from time import sleep

from . import iperf3, lab_profile, lab_runtime, lab_ssh, workflow


APPLY_ERRORS = {
    20: "The device rejected the Wi-Fi request.",
    21: "Wi-Fi setup requires OpenWrt with root access, UCI wireless settings, wifi and jsonfilter.",
    22: "Could not select one supported 2.4 GHz radio. Check its band, driver and profile radio mapping.",
    23: "Could not select one supported 5 GHz radio. Check its band, driver and profile radio mapping.",
    24: "Could not select one existing 2.4 GHz AP interface. Check the profile interface mapping.",
    25: "Could not select one existing 5 GHz AP interface. Check the profile interface mapping.",
    26: "Channel 100 requires a configured regulatory country. Set wifi.country for the device location.",
    27: "Device settings are locked, have pending UCI changes, or changed during setup.",
    28: "Could not stage and verify both wireless settings.",
    31: "Both AP interfaces did not become ready. The previous wireless configuration was restored.",
    32: "Wi-Fi startup failed and recovery could not be verified. Check the device over Ethernet.",
}


def apply(profile_name, dry_run, *, refresh_host_key=False):
    profile = lab_profile.load(profile_name, action="apply", dry_run=dry_run)
    if dry_run:
        for band in lab_profile.BANDS:
            radio = profile.wifi[band]
            print(f"{profile.device} · {band} · {radio['security']} · "
                  f"channel {radio['channel']} · {radio['mode']}{radio['width_mhz']}")
        return
    pin_file = lab_profile.profile_path(profile_name).with_suffix(".known_hosts")
    with lab_ssh.connect(profile.ssh, pin_file=pin_file, refresh_host_key=refresh_host_key) as session:
        try:
            status, lines = session.request("apply", profile.apply_lines(), timeout=profile.wifi["startup_timeout"] + 90)
        except ValueError as error:
            raise ValueError(
                "Wi-Fi setup result unconfirmed. Restarting the radios can temporarily drop SSH over Wi-Fi. "
                "Wait a few minutes for the AP to come back, then reconnect. "
                "If it stays unreachable, check it over Ethernet before retrying.\n"
                f"{error}"
            ) from error
        except KeyboardInterrupt:
            print("Wi-Fi setup was interrupted. Verify the device state over Ethernet before retrying.", flush=True)
            raise
        if status:
            message = APPLY_ERRORS.get(status, "Wi-Fi setup failed. Check the device over Ethernet.")
            if status in (24, 25):
                band = lab_profile.BANDS[status - 24]
                radio = None
                interfaces = []
                for line in lines:
                    field, _, value = line.partition("\t")
                    if lab_profile.SECTION.fullmatch(value):
                        if field == "ap_radio":
                            radio = value
                        elif field == "ap_interface":
                            interfaces.append(value)
                if radio and interfaces:
                    choices = ", ".join(interfaces)
                    message = (f"Set wifi.{band}.interface to the intended AP on {radio}. "
                               f"Available sections: {choices}.")
                elif radio:
                    message = f"No AP interfaces were found on {radio}. Add an AP to that radio before applying the profile."
            raise ValueError(message)
        ready = {}
        for line in lines:
            fields = line.split("\t")
            if len(fields) == 4 and fields[0] == "ready" and all(field.isprintable() for field in fields[1:]):
                ready[fields[1]] = " · ".join(fields[1:])
        if ready.keys() != {"2.4 GHz", "5 GHz"}:
            raise ValueError("The device did not confirm both AP interfaces. Check the device over Ethernet.")
        for band in ("2.4 GHz", "5 GHz"):
            print(ready[band])


def test(profile_name, role, repeat, dry_run, *, refresh_host_key=False):
    profile = lab_profile.load(profile_name, action="test", dry_run=dry_run, role=role)
    settings = profile.rrul
    target = settings["roles"][role]["netperf_server"]
    count = repeat if repeat is not None else settings["repeats"]
    workload = {key: settings[key] for key in ("delay", "step_size", "ip_version")}
    plots = settings["plots"]
    print(f"{profile.device} · {role.upper()} · {count} RRUL run(s) · {target} · "
          f"{settings['length']}s load · IPv{workload['ip_version']} · "
          f"{workload['delay']}s delay · {workload['step_size']}s sampling · {settings['cooldown']}s between runs")
    print(f"Plot scales · 0–{plots['throughput_max_mbps']} Mbps · 0–{plots['latency_max_ms']} ms")
    if dry_run:
        return
    workflow.rrul_tools()
    address = iperf3.resolve_address(target, 12865, ip_version=workload["ip_version"])
    pin_file = lab_profile.profile_path(profile_name).with_suffix(".known_hosts")
    with lab_ssh.connect(profile.ssh, pin_file=pin_file, refresh_host_key=refresh_host_key) as session:
        def read_runtime():
            return lab_runtime.read(session, role, profile.firmware_label)

        def remote_snapshot(peer):
            status, lines = session.request("station", (peer,), timeout=15)
            if status:
                raise ValueError("AP station observation was unavailable")
            return "\n".join(lines)

        for index in range(count):
            if index:
                sleep(settings["cooldown"])
            before = read_runtime()
            if before is None:
                raise ValueError("Could not read the device configuration before RRUL")
            print(f"RRUL run {index + 1}/{count} · {before['firmware']['label']}", flush=True)
            workflow.benchmark(
                device=profile.device, configuration=settings["roles"][role]["setup"], target=target,
                length=settings["length"], rcfile=workflow.EXAMPLE_RC, output_dir=None,
                throughput_bounds=f"{plots['throughput_max_mbps']},0", latency_bounds=f"{plots['latency_max_ms']},0",
                role=role, firmware=before["firmware"]["label"], rrul_options=workload,
                resolved_address=address, runtime_capture=(before, read_runtime),
                remote_snapshot=remote_snapshot,
            )
