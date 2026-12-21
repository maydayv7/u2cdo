import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import cast
from unittest.mock import Mock, patch

from u2cdo import DeviceError, paddles
from u2cdo.cli import main
from u2cdo.devices import Device

PAD = Device("bluetooth-xbox-candidate", b"private-device", gamepad=True, paddle_input=True)


def packet(mask: int) -> bytes:
    return b"\x01" + bytes(18) + bytes([mask])


REPORTS = [packet(mask) for mask in (0, 4, 4, 0, 1, 0, 1, 5, 4, 0)]


class PaddleInputTests(unittest.TestCase):
    def test_requires_every_step_and_final_release(self):
        prompt = Mock()
        for count in range(len(REPORTS)):
            with self.assertRaisesRegex(DeviceError, "timed out"):
                _ = paddles.check_reports(REPORTS[:count], prompt)
        prompt.reset_mock()
        result = paddles.check_reports(REPORTS, prompt)
        self.assertEqual(result["reports"], len(REPORTS))
        self.assertTrue(result["released"])
        self.assertEqual(prompt.call_count, 7)

    def test_wrong_profile_swapped_paddles_and_extra_buttons(self):
        for offset, value in (
            (0, 2),
            (13, 3),
            (14, 1),
            (15, 1),
            (16, 1),
            (17, 1),
            (18, 1),
            (19, 1),
            (19, 5),
            (19, 8),
        ):
            data = bytearray(packet(4))
            data[offset] = value
            with self.subTest(offset=offset), self.assertRaises(DeviceError):
                _ = paddles.check_reports([packet(0), bytes(data), *REPORTS], Mock())
        for size in (0, 19, 21, 64):
            with self.assertRaisesRegex(DeviceError, "report 1"):
                _ = paddles.check_reports([bytes(size)], Mock())

    def test_unidentified_or_ambiguous_gamepads_are_never_opened(self):
        for found in (
            [],
            [PAD, PAD],
            [Device("bluetooth-xbox-candidate", b"other")],
            [PAD, Device("receiver", b"receiver")],
            [Device(PAD.mode, PAD.path, False, paddle_input=True)],
        ):
            with (
                patch("u2cdo.paddles.devices", return_value=found),
                patch("os.open") as opened,
                patch("u2cdo.paddles.hid_module") as hid,
                self.assertRaises(DeviceError),
            ):
                _ = paddles.check_paddles(1)
            opened.assert_not_called()
            hid.assert_not_called()

    def test_windows_nonblocking_read_only_and_private_result(self):
        read = Mock(side_effect=[[], *(list(report) for report in REPORTS)])
        close, write = Mock(), Mock()
        raw = Mock(set_nonblocking=Mock(return_value=0), read=read, close=close, write=write)
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("sys.platform", "win32"),
            patch("u2cdo.paddles.devices", return_value=[PAD]),
            patch("u2cdo.paddles.hid_module", return_value=Mock(device=Mock(return_value=raw))),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            self.assertEqual(main(["paddles"]), 0)
            read.side_effect = OSError("private-device")
            self.assertEqual(main(["paddles"]), 1)
        result = cast(dict[str, object], json.loads(out.getvalue()))
        self.assertTrue(result["together"])
        self.assertNotIn("private-device", out.getvalue() + err.getvalue())
        self.assertEqual(close.call_count, 2)
        write.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "requires Linux file flags")
    def test_linux_closes_on_success_and_disconnect(self):
        with (
            patch("u2cdo.paddles.devices", return_value=[PAD]),
            patch("os.open", return_value=44) as opened,
            patch("os.close") as close,
            patch("os.read", side_effect=[BlockingIOError(), *REPORTS, b""]),
            redirect_stderr(io.StringIO()),
        ):
            self.assertTrue(paddles.check_paddles(1)["released"])
            opened.assert_called_once_with(PAD.path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            with self.assertRaisesRegex(DeviceError, "disconnected"):
                _ = paddles.check_paddles(1)
            self.assertEqual(close.call_count, 2)
