"""Small template-driven macro runner.

CoC's upgrade screens change between versions, so hard-coding a build order
would rot. Instead a macro is a JSON list of steps you record once with
`cocbot calibrate` and replay from the bot loop. Example in macros/example.json.
"""
from __future__ import annotations

import json
from pathlib import Path

from .bot import Bot, BotStuck


class MacroError(RuntimeError):
    pass


def load(path: Path | str) -> list[dict]:
    with Path(path).open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        data = data.get("steps", [])
    if not isinstance(data, list):
        raise MacroError("macro must be a list of steps")
    return data


def run(bot: Bot, steps: list[dict], dry_run: bool | None = None) -> None:
    dry = bot.dry_run if dry_run is None else dry_run
    for index, step in enumerate(steps):
        try:
            _step(bot, step, dry)
        except (KeyError, TypeError, ValueError) as exc:
            raise MacroError(f"step {index} is malformed: {exc}") from exc


def _step(bot: Bot, step: dict, dry: bool) -> None:
    if "tap" in step:
        match = bot.wait_for([step["tap"]], timeout=float(step.get("timeout", 8)))
        if not match:
            raise MacroError(f"template not found: {step['tap']}")
        bot.tap_match(match)
        bot.pause_random(0.4, 0.9)
    elif "tap_frac" in step:
        fx, fy = step["tap_frac"]
        bot.tap_frac(float(fx), float(fy))
        bot.pause_random(0.4, 0.9)
    elif "wait" in step:
        match = bot.wait_for(
            [step["wait"]], timeout=float(step.get("timeout", 15))
        )
        if not match:
            raise MacroError(f"timeout waiting for: {step['wait']}")
    elif "sleep" in step:
        value = step["sleep"]
        if isinstance(value, (int, float)):
            bot.pause(float(value))
        else:
            bot.pause_random(float(value[0]), float(value[1]))
    elif "key" in step:
        if not dry:
            bot.device.key(str(step["key"]))
        bot.pause_random(0.4, 0.8)
    elif "repeat" in step:
        count = int(step["repeat"])
        inner = step.get("steps") or []
        for _ in range(max(0, count)):
            run(bot, inner, dry)
    elif "if" in step:
        match = bot.find([step["if"]])
        run(bot, step.get("then", []) if match else step.get("else", []), dry)
    elif "place" in step:
        if not bot.place_building():
            raise MacroError("nothing to place (templates missing or not in move mode)")
    else:
        raise MacroError(f"unknown step: {sorted(step)}")


def find_macro(name: str, root: Path) -> Path:
    for candidate in (root / name, root / f"{name}.json", Path(name)):
        if candidate.is_file():
            return candidate
    raise MacroError(f"macro not found: {name}")
