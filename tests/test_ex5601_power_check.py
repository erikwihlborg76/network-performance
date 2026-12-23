"""Verify EX5601 Factory collection and interpretation using synthetic data."""

from contextlib import redirect_stdout
import hashlib
from io import StringIO
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import ex5601_power_check as power


def fixture():
    data = bytearray(power.SIZE)
    data[:2] = b"\x86\x79"
    data[0x441:0x459] = bytes(range(0x20, 0x38))
    data[0x465:0x485] = b"\xa5" * 32
    return bytes(data)


def frame(data, *, digest=None, prefix=b"Board synthetic\n"):
    checksum = digest or hashlib.sha256(data).hexdigest()
    return prefix + b"FACTORY-SHA256 " + checksum.encode() + b"\n" + data


class FactoryPowerTests(unittest.TestCase):
    def test_reference_offsets_and_channel_groups(self):
        report = power.inspect(fixture())
        self.assertIn("5G G0 (ch 36)", report)
        self.assertIn("5G G2 (ch 100)", report)
        self.assertIn("mt_wifi firmware mapping remains unverified", report)
        for offset in range(0x441, 0x459):
            self.assertIn(f"{offset - 0x441 + 0x20:02X} @ 0x{offset:03X}", report)
        self.assertNotIn("A5 @ ", report)

    def test_blank_bands_and_unexpected_header(self):
        data = bytearray(fixture())
        data[0x441:0x445] = b"\x00" * 4
        data[0x445:0x459] = b"\xff" * 20
        report = power.inspect(data)
        self.assertIn("2.4 GHz reference block is uniformly 00", report)
        self.assertIn("5 GHz reference block is uniformly FF", report)
        data[:2] = b"\x81\x79"
        self.assertIn("Unexpected EEPROM ID", power.inspect(data))
        self.assertNotIn("0x441", power.inspect(data))

    def test_exact_input_size_and_framing(self):
        data = fixture()
        raw = frame(data)
        self.assertEqual(power.unpack(raw), ("Board synthetic\n", data))
        for bad in (raw[:-1], raw + b"x", frame(data, digest="1" * 64), frame(data, prefix=b"junk")):
            with self.subTest(length=len(bad)), self.assertRaisesRegex(ValueError, "checksum"):
                power.unpack(bad)
        for bad in (data[:-1], data + b"x"):
            with self.subTest(length=len(bad)), self.assertRaisesRegex(ValueError, "exactly"):
                power.inspect(bad)

    def test_verified_ssh_capture_and_offline_cli(self):
        data = fixture()
        with tempfile.TemporaryDirectory() as path, redirect_stdout(StringIO()) as output:
            result = subprocess.CompletedProcess(args=[], returncode=0, stdout=frame(data))
            with patch.object(power.subprocess, "run", return_value=result) as ssh:
                power.main(["root@ap.example", "--output-dir", path])
            command, = ssh.call_args.args
            self.assertIn("StrictHostKeyChecking=yes", command)
            self.assertEqual(command[-3:], ["root@ap.example", "sh", "-s"])
            self.assertEqual(ssh.call_args.kwargs["input"], power.REMOTE.encode())
            self.assertIn("Verified backup", output.getvalue())

            folder, = Path(path).iterdir()
            backup = folder / "factory.bin"
            checksum = folder / "factory.sha256"
            report = folder / "report.txt"
            self.assertEqual(backup.read_bytes(), data)
            self.assertEqual(checksum.read_text(), hashlib.sha256(data).hexdigest() + "  factory.bin\n")
            self.assertIn("20 @ 0x441", report.read_text())
            self.assertIn("26 @ 0x447", report.read_text())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
                for file in (backup, checksum, report):
                    self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)

            with patch.object(power.subprocess, "run") as ssh, redirect_stdout(StringIO()) as offline:
                power.main(["--file", str(backup)])
            ssh.assert_not_called()
            self.assertIn("26 @ 0x447", offline.getvalue())

    def test_rejects_bad_transfer_before_saving(self):
        raw = frame(fixture(), digest="1" * 64)
        with tempfile.TemporaryDirectory() as path, patch.object(
            power.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=raw)
        ):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                power.main(["root@ap.example", "--output-dir", path])
            self.assertEqual(list(Path(path).iterdir()), [])

    @unittest.skipUnless(shutil.which("awk"), "requires awk to check the remote MTD selector")
    def test_partition_selector_requires_unique_exact_label_and_size(self):
        selector = power.REMOTE.split("part=$(awk '\n", 1)[1].split("' /proc/mtd", 1)[0]
        factory = 'mtd2: 00200000 00020000 "Factory"\n'
        def select(text):
            return subprocess.run(["awk", selector], input=text, capture_output=True, text=True)
        self.assertEqual(select(factory + 'mtd3: 00200000 00020000 "other_factory"\n').stdout, "mtd2\n")
        cases = (
            factory + 'mtd3: 00100000 00020000 "factory"\n',
            factory.replace("00200000", "00100000"),
            factory.replace('"Factory"', '"factory-backup"'),
            factory.replace("mtd2:", "other:"),
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertNotEqual(select(text).returncode, 0)
