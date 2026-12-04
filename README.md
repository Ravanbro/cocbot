# cocbot — on-device Clash of Clans farming bot (Android, no PC)

Template-driven farmer that runs entirely on the phone: Python + OpenCV in the
OpenCode terminal, screen control through **Shizuku** (`rish`) or **loopback
adb**. No computer, no emulator, no Docker.

```
home ──tap Attack──► attack menu ──tap Find a Match──► battle
  ▲                                                      │
  └──tap Return Home── result ◄──deploy troops, wait──────┘
```
One loop = one attack. After the result screen the bot returns home, optionally
quick-trains a saved army, and repeats. Every N attacks it takes a randomised
break.

---

## 1. What it automates (and what it does not)

Automated:

- Find a match, deploy a full army along the map edge, wait for the result.
- Surrender when a battle runs past the time limit.
- Return home, dismiss dialogs, restart the game after an unknown screen.
- Quick-train a saved army (if you calibrate those two buttons).
- Randomised taps/delays, attack breaks, stats in `logs/stats.json`.
- Keep the screen on so screenshots stay valid.

Not automated (by design, these need the macro system or manual play):

- Skipping bases by loot value (needs OCR of the loot numbers).
- Collecting from resource collectors / requesting clan troops.
- Wall upgrades and Town Hall upgrade decisions.

TH1 → "max TH" is a progression, not one button: the bot farms loot forever,
you spend it. `macros/` lets you record your preferred upgrade flow once;
`macros/start_attack.json` shows the format the bot can replay.

> **Ban risk:** botting violates Supercell's Terms of Service. Accounts have
> been banned for input automation. Use an account you can afford to lose.

---

## 2. Requirements (all on the phone)

- Android 11+ (Android 13+ recommended).
- Clash of Clans installed and logged in.
- OpenCode app with the Linux userspace (`pkg`) — you are already in it.
- Control layer, one of:
  1. **Shizuku** (recommended). Start it from its own app via *Wireless
     debugging*; no PC is required. Grant Shizuku to OpenCode.
  2. **Wireless debugging + adb to yourself** when Shizuku is unavailable.

Install dependencies once:

```bash
pkg install python python-numpy python-pillow opencv-python android-tools
```

`android-tools` is only needed for the adb backend.

---

## 3. Quick start

```bash
cd /storage/emulated/0/Download/Animetail/cocbot
bash setup.sh           # installs deps + the `cocbot` launcher, runs self test
cocbot setup            # folders + config + dependency report
cocbot doctor           # backend, screen size, game, screenshot test
```

`/sdcard` is mounted `noexec`, so run scripts with `bash run.sh ...` unless
`setup.sh` has installed the `$PREFIX/bin/cocbot` launcher (it does).

Start Shizuku, then open CoC and sit on the main village screen.

### 3.1 Calibrate the buttons

```bash
cocbot calibrate
```

The phone browser opens `http://127.0.0.1:8765`. Drag a tight box around each
button and save it with the exact name below (the page lists them; `*` = the
bot refuses to run without it).

| Template | Where it is |
|---|---|
| `attack_button` * | main village, bottom-left crossed swords |
| `find_match` * | attack menu, big green button |
| `end_battle` * | in battle, top-right flag/end icon (must be visible during battle) |
| `return_home` * | battle result screen button |
| `surrender` * | in battle, end-battle button used for the timeout path |
| `surrender_confirm` * | confirmation dialog of that button |
| `ok_button` * | generic OK/Retry button in connection dialogs |
| `troop_slot` | first troop card in the battle bar (optional; falls back to a fixed position) |
| `army_icon` | home screen Army button (for quick-train) |
| `quick_train` | Army Overview "Quick Train" button |
| `close_x` | X/close button used to leave overlays |
| `next_button`, `reload`, `maintenance`, `builder_icon` | optional extras |

Tips:

- Use **Refresh screen** in the page before each crop; the game changes screens.
- Keep the crop tight: button only, no surrounding background.
- Template scaling is automatic; calibrating once at your normal resolution is
  enough for other resolutions of the same aspect ratio.
- `cocbot templates` lists what is recorded.

### 3.2 Check state detection

```bash
cocbot run --state     # prints home / attack_menu / battle / result / unknown
cocbot run --once      # one step only, then stop
```

`unknown` means no template matched: take a screenshot from `logs/`, add the
missing button with `calibrate` (or submit a PR with the name).

### 3.3 Run

```bash
cocbot run                 # default 180 min, randomised pacing
cocbot run --minutes 600   # longer session
cocbot run --dry-run       # log taps without sending them
```

Stats: `logs/stats.json`. Failures: `logs/fail/`. Log: `logs/bot.log`.

---

## 4. No-PC control layer

### Shizuku (default)

`rish` is the Shizuku shell client. The first call may take a second.
If `doctor` reports a timeout, the Shizuku service was frozen by the system:

1. Disable battery optimisation for **Shizuku** and for **OpenCode**.
2. Open Shizuku and let it restart, then run `cocbot doctor` again.
3. `svc power stayon true` is applied by the bot; keep the phone on the charger.

### Loopback adb (fallback, still no PC)

1. Developer options → **Wireless debugging** → on.
2. Tap *Pair device with pairing code*; note the port and 6-digit code.
3. Note the **connect** port on the main Wireless debugging screen.
4. Run:

```bash
cocbot pair --pair-port 37123 --code 123456 --connect-port 5555
cocbot doctor
```

This writes `"backend": "adb"` into `config.json`. Pairing survives until
wireless debugging is turned off or the phone reboots.

Note: `adb pair/connect` needs `pkg install android-tools`.

---

## 5. Configuration (`config.json`)

```json
{
  "device": { "backend": "auto", "rish": "rish", "adb": "adb", "sdcard": "/sdcard/cocbot" },
  "vision": { "threshold": 0.86, "ref_width": 1080 },
  "farm": {
    "attacks_before_break": 12,
    "break_minutes": [8, 20],
    "battle_max_seconds": 210,
    "deploy_columns": 7,
    "deploy_sides": 2,
    "troop_repeat": 4,
    "require_full_army": true,
    "train_each_attack": true
  },
  "safety": {
    "max_runtime_minutes": 180,
    "max_unknown_steps": 10,
    "screenshot_interval": 0.35,
    "jitter_px": 5,
    "delay_scale": 1.0
  }
}
```

- `deploy_sides` is how many loot-richest edges to attack from (2 = the two
  sides with the most gold/elixir storage). Troops are spread along those edges.
- `troop_repeat` × `deploy_columns` = taps per attack; lower it if you run out
  of troops early, raise it for big armies.
- `require_full_army` makes the bot wait on the army screen until the troop and
  spell counters read full before it starts a battle (army-full check uses OCR).
- `threshold` lower = more matches but more false positives. 0.86 is a good
  start; go to 0.90 on a 1440p screen.
- `delay_scale: 2` makes everything twice as slow and less mechanical.

---

## 6. Macros (upgrades, collecting, donations)

A macro is a list of steps replayed against the live screen. `steps` support
`tap`, `tap_frac`, `wait`, `sleep`, `key`, `repeat`, `if`.

```json
{
  "steps": [
    { "tap": "builder_icon" },
    { "wait": "suggested_tab", "timeout": 10 },
    { "tap": "suggested_tab" },
    { "tap": "upgrade_button" },
    { "wait": "upgrade_confirm", "timeout": 8 },
    { "tap": "upgrade_confirm" }
  ]
}
```

Run it:

```bash
cocbot calibrate            # record the extra buttons first
cocbot macro upgrades      # macros/upgrades.json
```

Calibrating a `suggested_tab` / `upgrade_button` pair on your current CoC
version is version-proof: the macro fails loudly with a timeout instead of
mis-tapping. Chain macros after attacks with `macros/` and the CLI.

---

## 7. Layout

```
cocbot/
├── cocbot/
│   ├── cli.py         # init, setup, pair, doctor, shot, calibrate, run, macro
│   ├── device.py      # rish / adb / fake backends, screencap, input
│   ├── vision.py      # template index, multi-scale matching
│   ├── bot.py         # state machine, deployment, training, breaks, stats
│   ├── calibrate.py   # local web UI for cropping templates
│   └── macros.py      # JSON macro runner
├── templates/         # calibration PNGs + index.json
├── macros/            # recorded flows
├── logs/              # bot.log, stats.json, fail/
├── tests/test_smoke.py
└── run.sh
```

Offline test (synthetic screens, no device):

```bash
python tests/test_smoke.py
```

---

## 8. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `rish timed out` | Shizuku frozen; disable battery optimisation, restart Shizuku |
| `Injecting input events requires INJECT_EVENTS` | you ran `input` directly instead of through `rish`/`adb`; use `run.sh` |
| `screencap failed` | screen off/locked; `svc power stayon true`, unlock once manually |
| Everything is `unknown` | wrong calibration resolution or a game update changed the UI; recalibrate |
| `find_match` never appears | attack menu layout changed; recalibrate that button |
| `attack menu did not open` spam | `attack_button` matched something else; raise `threshold` |
| Bot stops after 10 unknowns | it saved screenshots to `logs/fail/`; inspect and calibrate |
| Phone gets hot / battery drains | normal for a game plus screenshots; test with `--minutes 30` first |
