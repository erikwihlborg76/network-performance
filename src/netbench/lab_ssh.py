"""One password-prompted OpenSSH connection for a guided lab action."""

from contextlib import contextmanager
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic

from . import observe


READY = "NETBENCH_READY"
END = "NETBENCH_END"
OPERATIONS = ("apply", "runtime-ap", "runtime-router", "station")
HOST_KEY_ALIAS = "netbench-device"
HOST_KEY_FILE_ENV = "NETBENCH_PINNED_KNOWN_HOSTS"

SCRIPT_END = "NETBENCH_SCRIPT_END"
# Send the fixed helper after authentication to fit within Dropbear's exec limit.
BOOTSTRAP = '''script=
while IFS= read -r line; do
    [ "$line" != NETBENCH_SCRIPT_END ] || exec sh -c "$script"
    script="$script$line
"
done'''


def command(config, *, pinned=False):
    exe = shutil.which("ssh")
    if exe is None:
        raise ValueError("An OpenSSH client is required")
    trust = ["-o", "StrictHostKeyChecking=accept-new"]
    if pinned:
        # Use the verified key as this connection's trust anchor.
        trust = ["-o", "StrictHostKeyChecking=yes", "-o", f"HostKeyAlias={HOST_KEY_ALIAS}",
                 "-o", "UserKnownHostsFile=${" + HOST_KEY_FILE_ENV + "}", "-o", "GlobalKnownHostsFile=none",
                 "-o", "KnownHostsCommand=none", "-o", "VerifyHostKeyDNS=no", "-o", "UpdateHostKeys=no",
                 "-o", "NoHostAuthenticationForLocalhost=no"]
    return [exe, "-T", "-x", "-a", "-o", "BatchMode=no", *trust,
            "-o", "PreferredAuthentications=password,keyboard-interactive", "-o", "PubkeyAuthentication=no",
            "-o", "NumberOfPasswordPrompts=1", "-o", "ClearAllForwardings=yes", "-o", "PermitLocalCommand=no",
            "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
            "-l", config["user"], "-p", str(config["port"]), "--", config["host"], BOOTSTRAP]


class Session:
    def __init__(self, process):
        self.process = process
        self.lines = Queue()
        self.usable = True
        Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while line := self.process.stdout.readline(65537):
                if len(line) > 65536 or self.lines.qsize() > 4096:
                    break
                self.lines.put(line.decode("utf-8", errors="replace").rstrip("\r\n"))
        finally:
            self.lines.put(None)

    def receive(self, deadline):
        try:
            value = self.lines.get(timeout=max(0, deadline - monotonic()))
        except Empty as error:
            raise ValueError("The SSH exchange timed out") from error
        if value is None:
            raise ValueError("SSH closed before the device replied. Check the OpenSSH output above.")
        return value

    def ready(self):
        self.send(remote_script() + "\n" + SCRIPT_END + "\n")
        deadline = monotonic() + 120
        while self.receive(deadline) != READY:
            pass

    def request(self, operation, arguments=(), *, timeout=15):
        if operation not in OPERATIONS or any("\n" in value or "\r" in value or "\0" in value for value in arguments):
            raise ValueError("invalid device request")
        self.send("\n".join((operation, *arguments)) + "\n")
        self.usable = False
        response = []
        deadline = monotonic() + timeout
        while len(response) < 4096:
            line = self.receive(deadline)
            marker, _, result = line.partition("\t")
            if marker == END:
                if not result.isascii() or not result.isdigit() or len(result) > 3:
                    raise ValueError("Malformed device response")
                self.usable = True
                return int(result), response
            response.append(line)
        raise ValueError("The device response exceeded the supported size")

    def send(self, payload):
        if not self.usable:
            raise ValueError("The SSH exchange is no longer synchronized")
        try:
            self.process.stdin.write(payload.encode("utf-8"))
            self.process.stdin.flush()
        except OSError as error:
            self.usable = False
            raise ValueError("SSH closed while sending the request") from error


def remote_script():
    ap = (observe.DATA / "wireless_ap.inc").read_text(encoding="utf-8")
    main = (observe.DATA / "lab_openwrt.inc").read_text(encoding="utf-8")
    return "ap_snapshot() (\n" + ap + "\n)\n" + main


def prompt_host_key():
    try:
        fields = input("Paste the SSH public host key line from the AP's trusted console: ").split(maxsplit=2)
    except EOFError as error:
        raise ValueError("An SSH public host key is required") from error
    if len(fields) < 2 or not (re.fullmatch(r"[a-z0-9-]+", fields[0]) and
                               re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", fields[1])):
        raise ValueError("Paste an OpenSSH public key line such as ssh-ed25519 followed by the key")
    key = " ".join(fields[:2])
    try:
        fingerprint = observe.query(["ssh-keygen", "-l", "-E", "sha256", "-f", "-"], script=key + "\n")
    except ValueError as error:
        raise ValueError("OpenSSH could not read the public host key") from error
    match = re.search(r"\bSHA256:[A-Za-z0-9+/]+", fingerprint)
    if match is None:
        raise ValueError("OpenSSH did not report a SHA256 fingerprint for the public key")
    print(f"Verifying the AP against {match.group()}.", flush=True)
    return f"{HOST_KEY_ALIAS} {key}\n"


@contextmanager
def connect(config, *, pin_file=None, refresh_host_key=False):
    if not sys.stdin.isatty():
        raise ValueError("Run this command in an interactive terminal for the SSH password prompt")
    if pin_file is not None and (pin_file.is_symlink() or pin_file.exists() and not pin_file.is_file()):
        raise ValueError("The profile SSH key file must be a regular file")
    if refresh_host_key:
        if pin_file is None:
            raise ValueError("A lab profile is required to save a refreshed SSH host key")
        record = prompt_host_key()
        with TemporaryDirectory(prefix=".host-key-", dir=pin_file.parent) as folder:
            candidate = Path(folder) / "known_hosts"
            observe.atomic_write(candidate, record)
            with open_session(config, candidate) as session:
                observe.atomic_write(pin_file, record)
                print("Verified SSH host key saved for this profile.", flush=True)
                yield session
        return

    known_hosts = pin_file if pin_file is not None and pin_file.exists() else None
    with open_session(config, known_hosts) as session:
        yield session


@contextmanager
def open_session(config, known_hosts):
    env = {**os.environ, "SSH_ASKPASS_REQUIRE": "never"}
    if known_hosts is not None:
        env[HOST_KEY_FILE_ENV] = str(known_hosts)
    print("Enter the device SSH password when OpenSSH prompts.", flush=True)
    with subprocess.Popen(command(config, pinned=known_hosts is not None), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, env=env) as process:
        session = Session(process)
        try:
            session.ready()
            yield session
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
