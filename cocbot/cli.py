"""Command line entry point: python -m cocbot <command>."""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path

from . import config as config_mod
from . import macros, vision
from .bot import OPTIONAL, REQUIRED, Bot, BotStuck
from .device import DeviceError, make_device
from .vision import TemplateSet

# Optional template groups: a feature only works when its whole set is present.
FEATURE_TEMPLATES = {
    "training (cookbook)": ["cookbook_tab", "use_button"],
    "auto-upgrade (rush)": [
        "build_button", "rec_panel", "suggested_row", "upgrade_button",
        "confirm_button", "gold_icon", "gem_icon",
    ],
    "placement": ["move", "place_confirm", "place_cancel"],
    "reward/modal": ["chest", "skip_button", "try_again"],
}


def setup_logging(verbose: bool = False) -> None:
    config_mod.ensure_dirs()
    config_mod.rotate_log()
    config_mod.prune_fail_screenshots()
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        handlers.append(logging.FileHandler(config_mod.LOG_DIR / "bot.log", encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )


def cmd_init(args) -> int:
    path = config_mod.write_default()
    config_mod.ensure_dirs()
    print(f"config: {path}")
    print(f"templates: {config_mod.TEMPLATE_DIR}")
    print("next: python -m cocbot doctor")
    return 0


def cmd_doctor(args) -> int:
    cfg = config_mod.load()
    print(f"project : {config_mod.ROOT}")
    print(f"python  : {sys.version.split()[0]}")
    try:
        import cv2

        print(f"opencv  : {cv2.__version__}")
    except ImportError:
        print("opencv  : MISSING -> pkg install opencv-python")
        return 1

    problems = config_mod.validate(cfg)
    print(f"config  : {'ok' if not problems else str(len(problems)) + ' problem(s)'}")
    for problem in problems:
        print(f"          - {problem}")

    tesseract = os.environ.get("TESSERACT", "tesseract")
    if shutil.which(tesseract):
        print(f"tesseract: {shutil.which(tesseract)}")
    else:
        print("tesseract: MISSING -> pkg install tesseract (OCR checks are skipped)")

    hcfg = cfg.get("history", {}) or {}
    if hcfg.get("enabled", True):
        print(f"history : {hcfg.get('path', 'logs/history.db')}")
    else:
        print("history : disabled")
    farm = cfg.get("farm", {}) or {}
    mins = (
        int(farm.get("minimum_gold", 0) or 0),
        int(farm.get("minimum_elixir", 0) or 0),
        int(farm.get("minimum_dark", 0) or 0),
    )
    print(
        "loot gate: "
        + ("off" if not any(mins) else f"gold>={mins[0]} elixir>={mins[1]} dark>={mins[2]}")
    )

    templates = TemplateSet()
    print(f"templates: {len(templates.names)} (ref_width={templates.ref_width})")
    missing = [n for n in REQUIRED if not templates.has(n)]
    print("required : " + ("none missing" if not missing else "MISSING " + ", ".join(missing)))
    for label, names in FEATURE_TEMPLATES.items():
        gaps = [n for n in names if not templates.has(n)]
        state = "ready" if not gaps else "missing " + ", ".join(gaps)
        print(f"  {label:<20} {state}")

    if getattr(args, "offline", False):
        print("backend  : skipped (--offline)")
        print("screen   : skipped (--offline)")
        print("game     : skipped (--offline)")
        print("capture  : skipped (--offline)")
        if missing or problems:
            return 1
        return 0

    try:
        device = make_device(cfg)
        width, height = device.probe()
        print(f"backend  : {device.name} ({device.__class__.__name__})")
        print(f"screen   : {width}x{height}")
        print(f"game     : {'installed' if device.package_installed('com.supercell.clashofclans') else 'NOT FOUND'}")
        image = device.screencap()
        out = config_mod.LOG_DIR / "doctor.png"
        vision.imwrite(out, image)
        print(f"capture  : {out} ({image.shape[1]}x{image.shape[0]})")
    except DeviceError as exc:
        print(f"backend  : FAILED - {exc}")
        return 2

    if missing or problems:
        print("next: fix the items above, then python -m cocbot calibrate")
        return 1
    return 0


def cmd_shot(args) -> int:
    cfg = config_mod.load()
    device = make_device(cfg)
    image = device.screencap()
    out = Path(args.output or (config_mod.LOG_DIR / "shot.png"))
    vision.imwrite(out, image)
    print(f"saved {out} ({image.shape[1]}x{image.shape[0]})")
    return 0


def cmd_calibrate(args) -> int:
    from .calibrate import load_device_capture, serve

    cfg = config_mod.load()
    device = None
    if args.image:
        image = vision.imread(args.image)
        if image is None:
            print(f"cannot read image: {args.image}")
            return 1
    else:
        image, device = load_device_capture(cfg)
        saved = config_mod.LOG_DIR / "calibration_source.png"
        vision.imwrite(saved, image)
        print(f"screen captured: {saved}")
    serve(
        image,
        device=device,
        port=args.port,
        open_browser=not args.no_open,
    )
    return 0


def cmd_run(args) -> int:
    cfg = config_mod.load()
    if args.minutes is not None:
        cfg["safety"]["max_runtime_minutes"] = args.minutes
    if args.delay_scale is not None:
        cfg["safety"]["delay_scale"] = args.delay_scale
    if args.backend:
        cfg["device"]["backend"] = args.backend
    problems = config_mod.validate(cfg)
    if problems:
        print("invalid config:")
        for problem in problems:
            print(f"  - {problem}")
        return 2
    bot = Bot(cfg, dry_run=args.dry_run)

    try:
        if args.once:
            bot.attach()
            bot.keep_awake()
            bot.open_game()
            label = bot.step()
            print(f"state: {label}")
            bot.write_stats()
            return 0
        if args.state:
            bot.attach()
            bot.shot()
            label = _detect_label(bot)
            print(f"state: {label}")
            return 0
        bot.run(max_minutes=args.minutes)
        print(f"done: {bot.stats['attacks']} attacks")
        return 0
    except (BotStuck, DeviceError) as exc:
        print(f"error: {exc}")
        return 2


def _detect_label(bot: Bot) -> str:
    # Order matters: end_battle also matches the home screen, so check
    # attack_button first (same order as Bot.step).
    for name, label in (
        ("return_home", "result"),
        ("attack_button", "home"),
        ("end_battle", "battle"),
        ("surrender", "battle"),
        ("attack_now", "army"),
        ("find_match", "attack_menu"),
    ):
        match = bot.find([name])
        if match:
            return f"{label} ({name} {match.score:.2f})"
    return "unknown"


def cmd_templates(args) -> int:
    templates = TemplateSet()
    if not templates.names:
        print("no templates yet: python -m cocbot calibrate")
        return 1
    print(f"ref_width={templates.ref_width}")
    for name in templates.names:
        image = templates.get(name)
        size = f"{image.shape[1]}x{image.shape[0]}" if image is not None else "MISSING FILE"
        mark = "required" if name in REQUIRED else "optional" if name in OPTIONAL else "custom"
        print(f"  {name:<22} {size:<12} {mark}")
    return 0


def cmd_macro(args) -> int:
    cfg = config_mod.load()
    bot = Bot(cfg, dry_run=args.dry_run)
    path = macros.find_macro(args.name, config_mod.ROOT / "macros")
    steps = macros.load(path)
    try:
        bot.attach()
        bot.shot()
        macros.run(bot, steps)
    except (macros.MacroError, BotStuck, DeviceError) as exc:
        print(f"macro failed: {exc}")
        return 2
    print(f"macro ok: {path}")
    return 0


def cmd_place(args) -> int:
    cfg = config_mod.load()
    bot = Bot(cfg, dry_run=args.dry_run)
    try:
        bot.attach()
        bot.shot()
        ok = bot.place_building()
    except (BotStuck, DeviceError) as exc:
        print(f"placement failed: {exc}")
        return 2
    if not ok:
        print("nothing to place (set placement.enabled and calibrate move/place_confirm)")
        return 1
    print("placement: done")
    return 0


def cmd_stats(args) -> int:
    path = config_mod.LOG_DIR / "stats.json"
    if not path.exists():
        print("no stats yet: logs/stats.json is written after each run")
        return 1
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read {path}: {exc}")
        return 1
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    order = [
        "attacks", "sessions", "unknown_screens", "attacks_per_hour",
        "runtime_seconds", "started_at", "ended_at",
    ]
    for key in order:
        if key in data:
            print(f"{key:<18} {data[key]}")
    return 0


def cmd_history(args) -> int:
    """Show farming sessions recorded in the SQLite history."""
    from .history import History

    cfg = config_mod.load()
    hcfg = cfg.get("history", {}) or {}
    path = Path(str(hcfg.get("path", "logs/history.db")))
    if not path.is_absolute():
        path = config_mod.ROOT / path
    if not path.exists():
        print(f"no history yet: {path}")
        return 1
    with History(path) as history:
        sessions = history.sessions(limit=args.limit)
        if not sessions:
            print("history is empty")
            return 0
        if args.json:
            print(
                json.dumps(
                    [history.session_detail(int(s["id"])) for s in sessions],
                    indent=2,
                )
            )
            return 0
        print(
            f"{'id':<4} {'started':<19} {'attacks':>7} {'skips':>5} "
            f"{'gold':>10} {'elixir':>10} {'dark':>8} {'walls':>5} status"
        )
        for s in sessions:
            print(
                f"{s['id']:<4} {s['started_at']:<19} {s['attacks']:>7} "
                f"{s['skipped']:>5} {s['loot_gold']:>10} {s['loot_elixir']:>10} "
                f"{s['loot_dark']:>8} {s['walls']:>5} {s['status']}"
            )
        if args.detail:
            detail = history.session_detail(int(args.detail))
            print(json.dumps(detail, indent=2))
    return 0


def cmd_detect(args) -> int:
    cfg = config_mod.load()
    try:
        device = make_device(cfg)
        image = device.screencap()
    except DeviceError as exc:
        print(f"capture failed: {exc}")
        return 2
    templates = TemplateSet()
    threshold = float(cfg["vision"]["threshold"])
    rows = []
    for name in templates.names:
        match = templates.find(name, image, 0.0)
        if match:
            rows.append((match.score, name, match.cx, match.cy))
    rows.sort(reverse=True)
    print(f"screen {image.shape[1]}x{image.shape[0]}  threshold {threshold}")
    for score, name, cx, cy in rows[: max(1, args.limit)]:
        mark = "*" if score >= threshold else " "
        print(f"{mark} {name:<20} {score:.3f}  @({cx},{cy})")
    return 0


def cmd_template_check(args) -> int:
    """Score templates against a local screenshot file (no device needed)."""
    import cv2

    if not args.image:
        print("--image required")
        return 1
    image = cv2.imread(args.image)
    if image is None:
        print(f"cannot read image: {args.image}")
        return 1
    cfg = config_mod.load()
    templates = TemplateSet()
    threshold = float(cfg["vision"]["threshold"])
    rows = []
    for name in templates.names:
        match = templates.find(name, image, 0.0)
        if match:
            rows.append((match.score, name, match.cx, match.cy))
    rows.sort(reverse=True)
    print(f"screen {image.shape[1]}x{image.shape[0]}  threshold {threshold}")
    for score, name, cx, cy in rows[: max(1, args.limit)]:
        mark = "*" if score >= threshold else " "
        print(f"{mark} {name:<20} {score:.3f}  @({cx},{cy})")
    return 0


def cmd_config_validate(args) -> int:
    """Validate config.json without connecting to a device."""
    cfg = config_mod.load()
    problems = config_mod.validate(cfg)
    if not problems:
        print("config: ok")
        return 0
    print(f"config: {len(problems)} problem(s)")
    for p in problems:
        print(f"  - {p}")
    return 1


def cmd_pair(args) -> int:
    """Pair/connect adb to this same phone (no PC): wireless debugging."""
    import shutil
    import subprocess

    cfg = config_mod.load()
    binary = str(cfg["device"].get("adb") or "adb")
    if shutil.which(binary) is None:
        print("adb not installed: pkg install android-tools")
        return 1
    steps = []
    if args.pair_port and args.code:
        steps.append([binary, "pair", f"127.0.0.1:{args.pair_port}", args.code])
    elif args.pair_port or args.code:
        print("give both --pair-port and --code (from the wireless debugging dialog)")
        return 1
    steps.append([binary, "connect", f"127.0.0.1:{args.connect_port}"])
    for command in steps:
        proc = subprocess.run(command, check=False, capture_output=True, text=True)
        print("$ " + " ".join(command))
        print((proc.stdout or proc.stderr).strip())
        if proc.returncode != 0:
            return 2
    probe = subprocess.run(
        [binary, "shell", "id"], check=False, capture_output=True, text=True
    )
    print("id:", (probe.stdout or probe.stderr).strip())
    cfg["device"]["backend"] = "adb"
    config_mod.write_default()
    with config_mod.CONFIG_PATH.open("w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
        fh.write("\n")
    print("backend set to adb in config.json; run: python -m cocbot doctor")
    return 0


def cmd_setup(args) -> int:
    """One-shot on-device setup: folders, config, dependency check."""
    config_mod.write_default()
    config_mod.ensure_dirs()
    print(f"project  : {config_mod.ROOT}")
    import shutil

    for label, tool in (("python", "python"), ("opencv", None), ("adb", "adb"), ("rish", "rish")):
        if tool is None:
            try:
                import cv2

                print(f"opencv   : {cv2.__version__}")
            except ImportError:
                print("opencv   : missing -> pkg install opencv-python")
            continue
        print(f"{label:<9}: {shutil.which(tool) or 'missing'}")
    print("\non-device control needs ONE of:")
    print("  Shizuku running  -> python -m cocbot doctor")
    print("  wireless adb     -> python -m cocbot pair --pair-port P --code C --connect-port 5555")
    print("  (Wireless debugging is in Developer options; no PC required.)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cocbot",
        description="Template-driven Clash of Clans farming assistant (Android, Shizuku/adb).",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="write config.json and create folders")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("setup", help="on-device setup and dependency check")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("pair", help="pair adb over wireless debugging on this phone")
    p.add_argument("--pair-port", type=int, default=0)
    p.add_argument("--code", default="")
    p.add_argument("--connect-port", type=int, default=5555)
    p.set_defaults(func=cmd_pair)

    p = sub.add_parser("doctor", help="check backend, screen and templates")
    p.add_argument("--offline", action="store_true", help="skip device/capture checks")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("shot", help="capture one screenshot")
    p.add_argument("-o", "--output")
    p.set_defaults(func=cmd_shot)

    p = sub.add_parser("calibrate", help="open the crop UI in the browser")
    p.add_argument("--image", help="calibrate from an existing PNG instead of a live capture")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true")
    p.set_defaults(func=cmd_calibrate)

    p = sub.add_parser("run", help="start the farming loop")
    p.add_argument("--minutes", type=float)
    p.add_argument("--delay-scale", type=float, help="multiply all pacing delays")
    p.add_argument("--backend", choices=["auto", "rish", "adb"])
    p.add_argument("--dry-run", action="store_true", help="log taps, do not send them")
    p.add_argument("--once", action="store_true", help="run exactly one state step")
    p.add_argument("--state", action="store_true", help="print the detected screen only")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("templates", help="list recorded templates")
    p.set_defaults(func=cmd_templates)

    p = sub.add_parser("stats", help="show the last run's stats")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("history", help="show recorded farming sessions")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--detail", type=int, default=0, help="session id to dump as JSON")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("detect", help="score every template against the current screen")
    p.add_argument("--limit", type=int, default=15)
    p.set_defaults(func=cmd_detect)

    p = sub.add_parser("macro", help="replay a recorded macro")
    p.add_argument("name")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_macro)

    p = sub.add_parser("place", help="place/move a building (needs placement templates)")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_place)

    p = sub.add_parser("template-check", help="score templates against a local screenshot")
    p.add_argument("--image", required=True, help="path to screenshot PNG/JPG")
    p.add_argument("--limit", type=int, default=15)
    p.set_defaults(func=cmd_template_check)

    p = sub.add_parser("config", help="config management")
    config_sub = p.add_subparsers(dest="config_cmd", required=True)
    cv = config_sub.add_parser("validate", help="validate config.json")
    cv.set_defaults(func=cmd_config_validate)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(args.verbose)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\nstopped")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
