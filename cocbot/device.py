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

    def deploy_select(self, card_xy, field_xy, hold_ms: int = 600) -> None:
        """Select one battle-bar slot, then press-hold the field to dump it.

        Runs in a single shell call so the tap/hold gap is 150 ms, not the
        ~1 s adb round-trip that made troops die one at a time.
        """
        cx, cy = int(card_xy[0]), int(card_xy[1])
        fx, fy = int(field_xy[0]), int(field_xy[1])
        hold = max(60, int(hold_ms))
        self.shell(
            f"input tap {cx} {cy} ; sleep 0.15 ; "
            f"input swipe {fx} {fy} {fx} {fy} {hold}",
            timeout=int(hold / 1000) + 15,
        )

    def deploy_hold(self, field_xy, hold_ms: int = 600) -> None:
        """Press-hold a field point without touching the card again.

        Used for a slot that is already armed (tapping its card a second time
        would deselect it, turning the hold into a camera pan).
        """
        fx, fy = int(field_xy[0]), int(field_xy[1])
        hold = max(60, int(hold_ms))
        self.shell(
            f"input swipe {fx} {fy} {fx} {fy} {hold}",
            timeout=int(hold / 1000) + 15,
        )

    def touch_info(self) -> tuple[str, int, int]:
        """Return (event node, max_x, max_y) of the real multitouch screen.

        `getevent -pl` is parsed instead of hard-coding `/dev/input/event6`
        with a 4095 range, because both change between phones and ROMs. Falls
        back to the configured/default node when the device list is unreadable.
        """
        cached = getattr(self, "_touch_info", None)
        if cached is not None:
            return cached
        dev = str(self.cfg.get("touch_device") or "").strip()
        max_x = max_y = 4095
        try:
            res = self.shell("getevent -pl")
            parsed = parse_touch_devices(res.out + res.err)
        except (OSError, subprocess.SubprocessError):
            parsed = []
        if parsed:
            by_path = {path: (x, y) for path, x, y in parsed}
            if dev not in by_path:
                dev = parsed[0][0]
            max_x, max_y = by_path.get(dev, parsed[0][1:])
        if not dev:
            dev = "/dev/input/event6"
        self._touch_info = (dev, int(max_x), int(max_y))
        return self._touch_info

    def _pinch(self, width: int, height: int, direction: str) -> None:
        """Two-finger pinch via sendevent. ``out`` zooms out, ``in`` zooms in."""
        w = int(width or self.width)
        h = int(height or self.height)
        if w <= 0 or h <= 0:
            return
        dev, max_x, max_y = self.touch_info()

        def sx(value: float) -> int:
            return max(0, min(max_x, int(value * max_x / w)))

        def sy(value: float) -> int:
            return max(0, min(max_y, int(value * max_y / h)))

        cx, cy = w // 2, h // 2
        spread = int(w * 0.18)
        tight = int(spread * 0.15)
        # Pinch-in (fingers together) zooms out; pinch-out zooms in.
        start0, start1, end0, end1 = (
            (cx - spread, cx + spread, cx - tight, cx + tight)
            if direction == "out"
            else (cx - tight, cx + tight, cx - spread, cx + spread)
        )
        frames = 10
        cmds = [f"sendevent {dev} 1 330 1", f"sendevent {dev} 0 0 0"]

        def frame(x0: int, x1: int) -> None:
            cmds.extend([
                f"sendevent {dev} 3 47 0",
                f"sendevent {dev} 3 57 1",
                f"sendevent {dev} 3 53 {sx(x0)}",
                f"sendevent {dev} 3 54 {sy(cy)}",
                f"sendevent {dev} 3 47 1",
                f"sendevent {dev} 3 57 2",
                f"sendevent {dev} 3 53 {sx(x1)}",
                f"sendevent {dev} 3 54 {sy(cy)}",
                f"sendevent {dev} 0 0 0",
            ])

        for i in range(frames + 1):
            t = i / frames
            frame(int(start0 + (end0 - start0) * t), int(start1 + (end1 - start1) * t))
            cmds.append("sleep 0.02")
        cmds.extend([
            f"sendevent {dev} 3 47 0",
            f"sendevent {dev} 3 57 -1",
            f"sendevent {dev} 3 47 1",
            f"sendevent {dev} 3 57 -1",
            f"sendevent {dev} 1 330 0",  # BTN_TOUCH up
            f"sendevent {dev} 0 0 0",
        ])
        res = self.shell(" ; ".join(cmds), timeout=20)
        if not res.ok:
            raise DeviceError(
                "pinch-zoom failed: " + (res.err or res.out).strip()[:200]
            )

    def zoom_out(self, width: int | None = None, height: int | None = None) -> None:
        """Pinch in to zoom the camera out (see more of the base)."""
        self._pinch(int(width or self.width), int(height or self.height), "out")

    def zoom_in(self, width: int | None = None, height: int | None = None) -> None:
        """Pinch out to zoom the camera in (place troops precisely)."""
        self._pinch(int(width or self.width), int(height or self.height), "in")

    def pan(self, dx: int, dy: int, ms: int = 350) -> None:
        """Drag the battlefield camera by (dx, dy) screen pixels."""
        w = int(self.width or 0)
        h = int(self.height or 0)
        if not w or not h:
            return
        cx, cy = w // 2, h // 2
        x2 = max(20, min(w - 20, cx + int(dx)))
        y2 = max(20, min(h - 20, cy + int(dy)))
        self.swipe(cx, cy, x2, y2, ms)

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
                    check=False,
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
        # Should not be reached, but mypy needs a return
        raise DeviceError("rish: exhausted retry attempts without success")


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
                check=False,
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
        """Capture the screen, retrying the flaky ``exec-out screencap`` path.

        On a busy real phone `adb exec-out screencap -p` occasionally returns
        empty/garbled bytes (the "no PNG data" error). Retry a few times, then
        fall back to writing the PNG on the device and `adb pull`-ing it.
        """
        last_error = "no data"
        for attempt in range(4):
            try:
                proc = subprocess.run(
                    self._base() + ["exec-out", "screencap", "-p"],
                    check=False,
                    capture_output=True,
                    timeout=self.timeout,
                )
            except FileNotFoundError as exc:
                raise DeviceError(f"adb not found: {exc}") from exc
            except subprocess.TimeoutExpired:
                last_error = "timeout"
            else:
                image = decode_png(proc.stdout)
                if image is not None and image.size and image.shape[0] > 100:
                    self.height, self.width = image.shape[:2]
                    return image
                last_error = (proc.stderr or b"empty png").decode(
                    "utf-8", "replace"
                ).strip()[:200] or "empty png"
            time.sleep(0.3 * (attempt + 1))

        image = self._capture_via_pull()
        if image is not None:
            self.height, self.width = image.shape[:2]
            return image
        raise DeviceError(f"adb screencap returned no PNG data ({last_error})")

    def _capture_via_pull(self) -> np.ndarray | None:
        """Fallback capture: write the screenshot on the phone, then pull it."""
        remote = f"{self.sdcard}/screen.png"
        local = "/tmp/opencode/cocbot-screen.png"
        try:
            self.shell(f"mkdir -p {shlex.quote(self.sdcard)}")
            res = self.shell(f"screencap -p {shlex.quote(remote)}")
            if not res.ok:
                return None
            os.makedirs(os.path.dirname(local), exist_ok=True)
            proc = subprocess.run(
                self._base() + ["pull", remote, local],
                check=False,
                capture_output=True,
                timeout=self.timeout,
            )
            if proc.returncode != 0:
                return None
            return read_png(local)
        except (OSError, subprocess.SubprocessError):
            return None


def parse_touch_devices(text: str) -> list[tuple[str, int, int]]:
    """Parse ``getevent -pl`` output for multitouch screens.

    Returns ``[(node, max_x, max_y), ...]`` for every input device that
    exposes both ABS_MT_POSITION_X and ABS_MT_POSITION_Y.
    """
    import re

    max_re = re.compile(r"max\s+(\d+)")
    devices: list[tuple[str, int, int]] = []
    path: str | None = None
    max_x = max_y = None

    def flush() -> None:
        nonlocal path, max_x, max_y
        if path and max_x and max_y:
            devices.append((path, max_x, max_y))
        path, max_x, max_y = None, None, None

    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("add device"):
            flush()
            path = line.rsplit(":", 1)[-1].strip() or None
            continue
        if path is None:
            continue
        match = max_re.search(line)
        if not match:
            continue
        value = int(match.group(1))
        if "ABS_MT_POSITION_X" in line:
            max_x = value
        elif "ABS_MT_POSITION_Y" in line:
            max_y = value
    flush()
    return devices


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
        rish_device = RishDevice(cfg)
        probe = rish_device.shell("id", timeout=15)
        if "uid=" in (probe.out + probe.err):
            return rish_device
        if backend == "rish":
            raise DeviceError(
                "rish is not connected: " + (probe.err or probe.out).strip()[:300]
            )

    if backend in ("adb", "auto"):
        adb_device = AdbDevice(cfg)
        probe = adb_device.shell("id", timeout=15)
        if "uid=" in (probe.out + probe.err):
            return adb_device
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

    def deploy_select(self, card_xy, field_xy, hold_ms: int = 600) -> None:
        # Simulate the real select+dump so the offline state machine advances.
        self.tap(int(card_xy[0]), int(card_xy[1]))
        self.tap(int(field_xy[0]), int(field_xy[1]))

    def deploy_hold(self, field_xy, hold_ms: int = 600) -> None:
        self.tap(int(field_xy[0]), int(field_xy[1]))

    def zoom_out(self, width: int | None = None, height: int | None = None) -> None:
        return

    def zoom_in(self, width: int | None = None, height: int | None = None) -> None:
        return

    def pan(self, dx: int, dy: int, ms: int = 350) -> None:
        return

    def on_tap(self, x: int, y: int) -> None:
        pass


def wait_for_file(path: str, timeout: float = 2.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return True
        time.sleep(0.05)
    return False
