"""Bounded subprocess lifetimes for trials and telemetry."""

import os
import signal
import subprocess


def stop(process):
    if process.poll() is not None:
        return
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        process.kill()
    process.wait()


def run(command, *, stdout, stderr, timeout, env=None):
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                          env=env, start_new_session=os.name == "posix") as process:
        try:
            code = process.wait(timeout=timeout)
        except BaseException:
            stop(process)
            raise
        if code:
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            raise subprocess.CalledProcessError(code, command)
