import ctypes
import io
import json
import queue
import unittest
from contextlib import redirect_stdout
from typing import cast
from unittest.mock import Mock, patch

from u2cdo import linux, windows
from u2cdo.monitor import Timeline


class LinuxTests(unittest.TestCase):
    def test_bluez_matches_only_the_controller(self):
        def row(name: str, connected: bool) -> dict[str, linux.BluezProperties]:
            return {"org.bluez.Device1": {"Name": {"data": name}, "Connected": {"data": connected}}}

        objects = {"unrelated": row("Headphones", True)}
        self.assertEqual(linux.link_status(objects), "unobserved")
        objects["controller"] = row("8BitDo Ultimate 2C (X/S)", False)
        self.assertEqual(linux.link_status(objects), "disconnected")
        objects["controller"] = row("8BitDo Ultimate 2C (X/S)", True)
        self.assertEqual(linux.link_status(objects), "connected")
        objects["another"] = objects["controller"]
        self.assertEqual(linux.link_status(objects), "ambiguous")

    def test_missing_busctl(self):
        with patch("u2cdo.linux.subprocess.run", side_effect=OSError):
            self.assertEqual(linux.bluez(), "unavailable")

    def test_event_counts_without_values(self):
        source = linux.LinuxMonitor()
        source.fd = 123
        packet = linux.EVENT.pack(0, 0, 3, 0, -32000) + linux.EVENT.pack(0, 0, 0, 0, 0)
        with patch("u2cdo.linux.os.read", side_effect=[packet, BlockingIOError]):
            self.assertEqual(source.sample(), ({}, 1))
        with patch("u2cdo.linux.os.read", side_effect=OSError), patch("u2cdo.linux.os.close"):
            self.assertEqual(source.sample(), ({"input": "lost"}, 0))
            self.assertIsNone(source.fd)

    def test_permission_denied_is_not_disconnect(self):
        with (
            patch("u2cdo.linux.bluez", return_value="connected"),
            patch(
                "u2cdo.linux.gamepads", return_value=[("event1", "fake", "bluetooth", "xpadneo")]
            ),
            patch("u2cdo.linux.os.open", side_effect=PermissionError),
        ):
            source = linux.LinuxMonitor()
            self.assertEqual(source.refresh()["input"], "permission-denied")
            self.assertEqual(source.link, "connected")


class WindowsTests(unittest.TestCase):
    def test_link_events_survive_between_samples(self):
        watcher = windows.LinkWatcher.__new__(windows.LinkWatcher)
        watcher.connected = set()
        watcher.events = queue.SimpleQueue()
        watcher.added(None, "unnamed")
        watcher.added("Other", "other")
        watcher.added("8BitDo Ultimate 2C (X/S)", "private-id")
        watcher.events.put(("removed", "other"))
        watcher.events.put(("removed", "private-id"))
        watcher.added("8BitDo Ultimate 2C (X/S)", "private-id")
        self.assertEqual(watcher.poll(), ["connected", "disconnected", "connected"])

    def test_xinput_no_change_slot_loss_and_reconnect(self):
        slots = {0: 10}

        def state(slot: int, pointer: ctypes.Array[ctypes.c_uint32]) -> int:
            if slot not in slots:
                return 1167
            pointer[0] = slots[slot]
            return 0

        with (
            patch("u2cdo.windows.hid_module"),
            patch("u2cdo.windows.LinkWatcher", side_effect=ImportError),
            patch("ctypes.WinDLL", create=True),
        ):
            monitor = windows.WindowsMonitor()
        monitor.get_state = state
        self.assertEqual(monitor.link, "unavailable")
        self.assertEqual(monitor.sample()[0]["xinput_slots"], [0])
        self.assertEqual(monitor.sample()[1], 0)
        slots[0] += 1
        self.assertEqual(monitor.sample()[1], 1)
        slots.clear()
        self.assertEqual(monitor.sample()[0]["xinput_slots"], [])
        slots[1] = 5
        _ = monitor.refresh()
        self.assertEqual(monitor.sample()[0]["xinput_slots"], [1])
        slots[2] = 9
        _ = monitor.refresh()
        slots[1] += 1
        self.assertEqual(monitor.sample()[1], 0)
        monitor.close()

    def test_marker_counts_only_once_until_release(self):
        monitor = windows.WindowsMonitor.__new__(windows.WindowsMonitor)
        monitor.marked = False
        monitor.key_state = Mock(side_effect=[-32768, -32768, 0, -32768])
        self.assertEqual([monitor.mark() for _ in range(4)], [True, False, False, True])


class TimelineTests(unittest.TestCase):
    def test_input_silence_and_missing_telemetry_do_not_imply_radio_loss(self):
        stream = io.StringIO()
        with redirect_stdout(io.StringIO()):
            timeline = Timeline(stream, 100)
            timeline.update(100, {"ble": "connected", "input": "present"}, 1)
            timeline.update(120, {"input": "absent"})
            timeline.report(130, "marker")
            timeline.update(132, {"ble": "unavailable"})
            timeline.update(134, {"ble": "disconnected"})
            self.assertEqual(timeline.losses, 0)
            timeline.update(140, {"ble": "connected"})
            timeline.update(141, {"ble": "disconnected"})
            timeline.update(142, {"ble": "disconnected"})
            timeline.report(150, "stop")
        events = [
            cast(dict[str, object], json.loads(line)) for line in stream.getvalue().splitlines()
        ]
        self.assertEqual(events[-1]["observed_ble_losses"], 1)
        self.assertEqual(events[-1]["markers"], 1)
        self.assertEqual(events[-1]["last_change_s"], 0)
        self.assertEqual(events[-1]["seconds"], 50)
