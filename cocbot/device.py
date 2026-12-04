"""Android device control through Shizuku (rish) or adb.

An app cannot inject input events into another app by itself, but the shell
user (uid 2000) can. Shizuku hands us that shell, so every tap and screenshot
goes through `rish -c ...`. When `adb` is installed and connected to localhost,
that backend is used instead.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import time
from dataclasses import dataclass

import numpy as np


class DeviceError(RuntimeError):
    pass


@dataclass
class ShellResult:
    rc: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        return self.rc == 0 and "Exception occurred" not in (self.out + self.err)


class BaseDevice:
    name = "base"

    def __init__(self, cfg: dict):
        self.cfg = cfg["device"]
        self.timeout = int(self.cfg.get("command_timeout", 30))
        self.sdcard = self.cfg.get("sdcard", "/sdcard/cocbot").rstrip("/")
        self._shot_path = f"{self.sdcard}/screen.png"
        self.width = 0
        self.height = 0

    # -- shell -----------------------------------------------------------
    def shell(self, command: str, timeout: int | None = None) -> ShellResult:
        raise NotImplementedError

    def check(self, command: str) -> bool:
        return self.shell(command).ok

    # -- helpers ---------------------------------------------------------
    def _prepare_dirs(self) -> None:
        self.shell(f"mkdir -p {shlex.quote(self.sdcard)}")

    def probe(self) -> tuple[int, int]:
        """Return screen size in pixels."""
        if self.width and self.height:
            return self.width, self.height
        for cmd in ("wm size", "dumpsys window displays | grep -m1 -oE 'cur=[0-9]+x[0-9]+'"):
            res = self.shell(cmd)
            text = res.out + res.err
            for token in text.replace(":", " ").split():
                if "x" in token and token[0].isdigit():
                    left, _, right = token.partition("x")
                    if left.isdigit() and right.isdigit() and int(left) > 200:
                        self.width, self.height = int(left), int(right)
                        return self.width, self.height
        raise DeviceError(
            "cannot read screen size; run `cocbot doctor` and check the backend"
        )

    def screencap(self) -> np.ndarray:
        raise NotImplementedError

    def tap(self, x: int, y: int) -> None:
        self.shell(f"input tap {int(x)} {int(y)}", timeout=self.timeout)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        self.shell(
            f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}",
            timeout=self.timeout,
        )

    def key(self, code: str) -> None:
        self.shell(f"input keyevent {code}")

    def text(self, value: str) -> None:
        self.shell("input text " + shlex.quote(value.replace(" ", "%s")))

    def force_stop(self, package: str) -> None:
        self.shell(f"am force-stop {package}")

    def start(self, package: str) -> None:
        self.shell(f"monkey -p {package} -c android.intent.category.LAUNCHER 1")

    def package_installed(self, package: str) -> bool:
        res = self.shell(f"pm list packages {package}")
        return package in (res.out + res.err)


class RishDevice(BaseDevice):
    name = "rish"

    def shell(self, command: str, timeout: int | None = None) -> ShellResult:
        binary = self.cfg.get("rish", "rish")
        # Shizuku wakes up slowly. "blocked" means the command never ran, so
        # resending is safe; a timeout might mean it ran, so only screencap
        # (idempotent) is retried after one.
        for attempt in range(6):
            try:
                proc = subprocess.run(
                    [binary, "-c", command],
                    capture_output=True,
                    timeout=timeout or self.timeout,
                )
            except FileNotFoundError as exc:
                raise DeviceError(f"rish not found: {exc}") from exc
            except subprocess.TimeoutExpired as exc:
                if command.startswith("screencap") and attempt < 5:
                    time.sleep(2.0)
                    continue
                raise DeviceError(
                    "rish timed out. Shizuku is likely asleep: disable battery "
                    "optimization for OpenCode and Shizuku, then reconnect."
                ) from exc
            out = proc.stdout.decode("utf-8", "replace")
            err = proc.stderr.decode("utf-8", "replace")
            blocked = "Shizuku" in out + err and (
                "timeout" in (out + err).lower() or "blocked" in (out + err).lower()
            )
            if blocked and attempt < 5:
                time.sleep(3.0)
                continue
            if blocked:
                raise DeviceError(
                    "Shizuku connection blocked after 6 tries: "
                    + (out + err).strip()[:300]
                )
            return ShellResult(proc.returncode, out, err)


    def screencap(self) -> np.ndarray:
        self._capture_to_file()
        image = read_png(self._shot_path)
        if image is not None:
            self.height, self.width = image.shape[:2]
            return image
        raise DeviceError("screencap produced no readable PNG")

    def _capture_to_file(self) -> None:
        res = self.shell(f"screencap -p {shlex.quote(self._shot_path)}")
        if not res.ok:
            self._prepare_dirs()
            res = self.shell(f"screencap -p {shlex.quote(self._shot_path)}")
        if not res.ok:
            raise DeviceError(
                "screencap failed: " + (res.err or res.out).strip()[:300]
            )


class AdbDevice(BaseDevice):
    name = "adb"

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.binary = self.cfg.get("adb", "adb")
        self.serial = str(self.cfg.get("adb_serial") or "").strip()

    def _base(self) -> list[str]:
        cmd = [self.binary]
        if self.serial:
            cmd += ["-s", self.serial]
        return cmd

    def shell(self, command: str, timeout: int | None = None) -> ShellResult:
        try:
            proc = subprocess.run(
                self._base() + ["shell", command],
                capture_output=True,
                timeout=timeout or self.timeout,
            )
        except FileNotFoundError as exc:
            raise DeviceError(f"adb not found: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise DeviceError("adb command timed out") from exc
        return ShellResult(
            proc.returncode,
            proc.stdout.decode("utf-8", "replace"),
            proc.stderr.decode("utf-8", "replace"),
        )

    def screencap(self) -> np.ndarray:
        try:
            proc = subprocess.run(
                self._base() + ["exec-out", "screencap", "-p"],
                capture_output=True,
                timeout=self.timeout,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise DeviceError(f"adb screencap failed: {exc}") from exc
        image = decode_png(proc.stdout)
        if image is None:
            raise DeviceError("adb screencap returned no PNG data")
        self.height, self.width = image.shape[:2]
        return image


def decode_png(data: bytes) -> np.ndarray | None:
    import cv2

    if not data:
        return None
    array = np.frombuffer(data, dtype=np.uint8)
    return cv2.imdecode(array, cv2.IMREAD_COLOR)


def read_png(path: str) -> np.ndarray | None:
    import cv2

    try:
        # np.fromfile keeps working with spaces/unicode in the path.
        data = np.fromfile(path, dtype=np.uint8)
    except OSError:
        return None
    if data.size == 0:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def make_device(cfg: dict) -> BaseDevice:
    backend = str(cfg["device"].get("backend", "auto")).lower()

    if backend in ("rish", "auto"):
        device = RishDevice(cfg)
        probe = device.shell("id", timeout=15)
        if "uid=" in (probe.out + probe.err):
            return device
        if backend == "rish":
            raise DeviceError(
                "rish is not connected: " + (probe.err or probe.out).strip()[:300]
            )

    if backend in ("adb", "auto"):
        device = AdbDevice(cfg)
        probe = device.shell("id", timeout=15)
        if "uid=" in (probe.out + probe.err):
            return device
        if backend == "adb":
            raise DeviceError(
                "adb is not connected: " + (probe.err or probe.out).strip()[:300]
            )

    raise DeviceError(
        "no usable backend. Start Shizuku (wireless debugging, battery "
        "optimization off) and rerun `python -m cocbot doctor`."
    )


class FakeDevice(BaseDevice):
    """Offline device used by the smoke test and by `--dry-run` replay."""

    name = "fake"

    def __init__(self, cfg: dict, frames: dict[str, np.ndarray], taps: list | None = None):
        super().__init__(cfg)
        self.frames = frames
        self.frame = "home"
        self.taps: list[tuple[int, int]] = taps if taps is not None else []
        self.width = int(frames["home"].shape[1])
        self.height = int(frames["home"].shape[0])

    def shell(self, command: str, timeout: int | None = None) -> ShellResult:
        return ShellResult(0, "", "")

    def screencap(self) -> np.ndarray:
        return self.frames[self.frame].copy()

    def tap(self, x: int, y: int) -> None:
        self.taps.append((int(x), int(y)))
        self.on_tap(int(x), int(y))

    def swipe(self, x1, y1, x2, y2, ms=300) -> None:  # pragma: no cover
        self.taps.append((int(x2), int(y2)))

    def on_tap(self, x: int, y: int) -> None:
        pass


def wait_for_file(path: str, timeout: float = 2.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return True
        time.sleep(0.05)
    return False
