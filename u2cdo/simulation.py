"""Exercise application updates on a private memory copy with no device transport"""

from dataclasses import dataclass
from hashlib import sha256
from typing import Literal, final

from . import DeviceError, firmware, patches
from .backup import validate_for_plan
from .boot_reports import BLOCK, SECTOR, SECTORS, SIZE
from .boot_sim import VirtualBootloader, replay
from .firmware import BASE, CONTROLLER_ID, END, FLASH_SIZE, PADDING, PAYLOAD_SIZE, TARGETS


@dataclass(frozen=True, slots=True)
class Step:
    phase: Literal["erase", "write", "verify", "restart"]
    number: int
    offset: int
    end: int


def _steps() -> tuple[Step, ...]:
    # One erase request can lose power partway through its 19 sectors
    steps = [
        Step("erase", i + 1, pos, pos + SECTOR) for i, pos in enumerate(range(0, SIZE, SECTOR))
    ]
    for i, pos in enumerate(range(0, PAYLOAD_SIZE, BLOCK)):
        steps.append(Step("write", i + 1, pos, min(pos + BLOCK, PAYLOAD_SIZE)))
    for i, pos in enumerate(range(0, SIZE, BLOCK)):
        steps.append(Step("verify", i + 1, pos, min(pos + BLOCK, SIZE)))
    steps.append(Step("restart", 1, 0, 0))
    return tuple(steps)


STEPS = _steps()
_INDEX = {f"{step.phase}:{step.number}": i for i, step in enumerate(STEPS)}


def interruption(value: str) -> tuple[int, bool] | None:
    if value == "complete":
        return None
    side, _, name = value.partition(":")
    if side in ("before", "after") and name in _INDEX:
        return _INDEX[name], side == "after"
    raise DeviceError("Use --simulate alone or specify an interruption such as after:write:10.")


@dataclass(frozen=True)
class Checkpoint:
    backup_hash: bytes
    interrupted_hash: bytes
    completed: int


@final
class Simulator:
    def __init__(self, snapshot: bytes, identity: int | None = CONTROLLER_ID):
        if len(snapshot) != FLASH_SIZE:
            raise DeviceError("Simulation requires a full controller backup.")
        self.identity = identity
        self.memory = bytearray(snapshot)
        self.completed = 0
        self.restarted = False

    def check_protected(self, saved: bytes) -> None:
        if self.identity != CONTROLLER_ID:
            raise DeviceError("Missing or incorrect simulated controller identity.")
        if len(saved) != FLASH_SIZE or len(self.memory) != FLASH_SIZE:
            raise DeviceError("Invalid simulated flash size.")
        if bytes(self.memory[:BASE]) != saved[:BASE] or bytes(self.memory[END:]) != saved[END:]:
            raise DeviceError("Protected memory differs from the verified backup.")

    def readback(self, start: int, end: int) -> bytes:
        if not 0 <= start < end <= SIZE:
            raise DeviceError("Read outside the simulated application.")
        return bytes(self.memory[BASE + start : BASE + end])

    def _apply(self, saved: bytes, target: bytes, stop: tuple[int, bool] | None) -> bool:
        app = memoryview(self.memory)[BASE:END]
        for index in range(self.completed, len(STEPS)):
            step = STEPS[index]
            if stop == (index, False):
                return False
            start, end = step.offset, step.end
            if step.phase == "erase":
                app[start:end] = b"\xff" * SECTOR
            elif step.phase == "write":
                app[start:end] = target[start:end]
            elif step.phase == "verify":
                if self.readback(start, end) != target[start:end]:
                    raise DeviceError(
                        f"Simulated readback failed at {BASE + start:#x}. Restart blocked."
                    )
            else:
                self.check_protected(saved)
                if bytes(app) != target:
                    raise DeviceError("Simulated application changed before restart.")
                self.restarted = True
            self.completed = index + 1
            if stop == (index, True):
                return False
        return True

    def install(
        self, saved: bytes, target: bytes, cut: str = "complete", *, stock: bytes | None = None
    ) -> Checkpoint | None:
        stop = interruption(cut)
        self.check_protected(saved)
        if self.completed or bytes(self.memory) != saved:
            raise DeviceError("Simulated controller changed after planning.")
        validate_for_plan(saved)
        if len(target) != SIZE or target[PAYLOAD_SIZE:] != PADDING:
            raise DeviceError("Invalid simulated target application.")
        # Experiments must match a fresh rebuild from verified stock
        if sha256(target).hexdigest() not in TARGETS.values() and (
            stock is None
            or not any(
                target == patches.build_paddles(stock, profile)
                for profile in firmware.PADDLE_HASHES
            )
        ):
            raise DeviceError("Invalid simulated target application.")
        if saved[BASE:END] == target:
            if stop is not None:
                raise DeviceError("An unchanged application has no step to interrupt.")
            return None
        finished = self._apply(saved, target, stop)
        self.check_protected(saved)
        if not finished:
            return Checkpoint(sha256(saved).digest(), sha256(self.memory).digest(), self.completed)
        return None

    def recover(self, saved: bytes, stock: bytes, checkpoint: Checkpoint) -> None:
        self.check_protected(saved)
        validate_for_plan(saved)
        if self.completed or not 0 < checkpoint.completed < len(STEPS):
            raise DeviceError("No interrupted application to recover.")
        if (
            sha256(saved).digest() != checkpoint.backup_hash
            or sha256(self.memory).digest() != checkpoint.interrupted_hash
        ):
            raise DeviceError("The interruption record does not match this backup and memory.")
        if firmware.identify(stock) != () or sha256(stock).hexdigest() != TARGETS["stock"]:
            raise DeviceError("Recovery requires verified stock 1.09.")
        if bytes(self.memory[BASE:END]) != stock:
            if bytes(self.memory[BASE:END]) == firmware.ERASED:
                self.completed = SECTORS
            _ = self._apply(saved, stock, None)
        self.check_protected(saved)


def _check_replay(before: bytes, target: bytes, sim: Simulator) -> VirtualBootloader:
    device = replay(before[BASE:END], target, sim.completed)
    steps = STEPS[SECTORS if device.already_erased else 0 : sim.completed]
    if (
        device.app != sim.memory[BASE:END]
        or device.restarted != sim.restarted
        or device.erased != sum(s.phase == "erase" for s in steps)
        or device.blank_checked != (SIZE if device.erased and device.written else 0)
        or device.written != sum(s.end - s.offset for s in steps if s.phase == "write")
        or device.verified != sum(s.end - s.offset for s in steps if s.phase == "verify")
    ):
        raise DeviceError("Bootloader replay disagrees with the simulated update.")
    return device


def simulate(
    saved: bytes, target: bytes, cut: str, *, stock: bytes | None = None
) -> tuple[Simulator, Checkpoint | None, VirtualBootloader]:
    sim = Simulator(saved)
    checkpoint = sim.install(saved, target, cut, stock=stock)
    return sim, checkpoint, _check_replay(saved, target, sim)


def recover_stock(
    interrupted: bytes, saved: bytes, stock: bytes, checkpoint: Checkpoint
) -> VirtualBootloader:
    fresh = Simulator(interrupted)
    fresh.recover(saved, stock, checkpoint)
    return _check_replay(interrupted, stock, fresh)


def _summary(sim: Simulator, device: VirtualBootloader) -> dict[str, object]:
    return {
        "outcome": "verified" if sim.restarted else "unchanged",
        "interruption": None,
        "completed_steps": sim.completed,
        "bootloader_requests": device.requests,
        "recovery_requests": 0,
        "recovery_erase_sectors": 0,
        "blank_checked_bytes": device.blank_checked,
        "erase_sectors": device.erased,
        "write_blocks": sum(s.phase == "write" for s in STEPS[: sim.completed]),
        "verified_bytes": device.verified,
        "restart_sent": sim.restarted,
        "protected_memory_unchanged": True,
        "recovery": "unnecessary",
    }


def rehearse(saved: bytes, target: bytes, stock: bytes, cut: str) -> dict[str, object]:
    sim, checkpoint, device = simulate(saved, target, cut, stock=stock)
    report = _summary(sim, device)
    if checkpoint is not None:
        report["outcome"] = "interrupted"
        report["interruption"] = cut
        if sim.restarted:
            # The restart took effect before the reply was lost
            report["recovery"] = "restart-unconfirmed"
        elif sim.completed:
            restored = recover_stock(bytes(sim.memory), saved, stock, checkpoint)
            report["recovery_requests"] = restored.requests
            report["recovery_erase_sectors"] = restored.erased
            report["recovery"] = "stock-verified"
    return report


def round_trip(
    saved: bytes, target: bytes, stock: bytes
) -> tuple[dict[str, object], dict[str, object]]:
    installed, _, update = simulate(saved, target, "complete", stock=stock)
    restored, _, restore = simulate(bytes(installed.memory), stock, "complete")
    if bytes(restored.memory) != saved[:BASE] + stock + saved[END:]:
        raise DeviceError("Simulated stock restore differs from the expected controller memory.")
    return _summary(installed, update), _summary(restored, restore)
