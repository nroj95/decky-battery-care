"""
main.py — backend of the Decky plugin "Battery Care" (Legion Go S / SteamOS).
(Called "Charge Limit" up to 0.1.1.)

What it does
  1. Charge limit: turns the Legion Go S battery's 80% charge limit on or off.
  2. Hot-bag protection: shuts the device down if it gets hot while it should be asleep (e.g. it
     woke up by itself in a bag with a game still running) or while it's awake but nobody uses it
     (e.g. Remote Control while it's in its case; then it switches to low-power mode first).
  3. Sleep diagnostics: makes the kernel log which pin woke the device from sleep.

1. Charge limit
  - The Go S battery has exactly one charge-limit control: the kernel file
    /sys/class/power_supply/BAT0/charge_types, which reads like "Fast [Standard] Long_Life"
    (the bracketed word is the active mode). "Long_Life" = stop charging at 80%,
    "Standard" = charge to 100%. There is no threshold file, so other levels (e.g. 90%) aren't
    possible in hardware.
  - KDE's "Limit the maximum battery charge" (desktop mode) and Lenovo's conservation_mode switch
    the same mode, so this plugin, KDE and SteamOS's vpower service always agree.
  - The mode is stored by the battery firmware itself: it survives reboots and sleep, so the
    plugin keeps no setting for it. The file is the only truth.
  - Reading charge_types sometimes fails with EINVAL on Lenovo Legion Go devices (vpower logs it as
    a "known problem"); then "limited" is None and the panel says it can't read the mode.

2. Hot-bag protection
  While the device is really asleep (s2idle) nothing runs and it draws ~1 W, so it can't get hot,
  and no software could check anyway. The danger is a device that LOOKS asleep but is awake:
  it woke itself (a button pressed in the bag, the wake bounce seen on 2026-12-03) and a game
  carries on at full power with nowhere for the heat to go. Or one that is deliberately awake but
  unattended: used over Remote Control (coding with Claude) while it sits in its case. So:
  - ARMED when the device goes to sleep. Seen two ways: logind's PrepareForSleep signal (read from
    `gdbus monitor`; it also catches a suspend that fails), and as a fallback a jump between
    CLOCK_BOOTTIME and CLOCK_MONOTONIC (MONOTONIC stops while suspended, BOOTTIME doesn't).
  - Also ARMED ("untouched") when it is awake but nobody has used it for 10 min: no press, no touch,
    no clear stick or trigger push (so a racing game played on the triggers isn't "untouched").
  - DISARMED by deliberate use: one touch on the touchscreen, or two button presses within 10 s.
    One stray press (a button squashed in the bag, a key the firmware sends at resume) doesn't
    count. The power button and volume keys never count: they are the likeliest to be pressed by
    a bag, and pressing power is how you wake it, not proof someone is using it. Stick movement
    never disarms (a bag can push a stick); it only keeps the untouched timer from running out.
    Input is read straight from /dev/input/event* (needs root), all the time: every device that has
    a touchscreen touch, a gamepad A button, a mouse button or a space key. On the Go S the real
    controller is hidden and grabbed by InputPlumber, so its presses arrive through InputPlumber's
    virtual pad ("Microsoft X-Box 360 pad 0"); the touchscreen (NVTK0603) is read directly.
    Devices InputPlumber hides (mode 000) are skipped, and a press within 0.25 s of the previous
    one is ignored, so one physical press seen on two devices can't count as two.
    Devices are rescanned every 10 s, so a Bluetooth controller is picked up too.
  - While armed, the CPU temperature (k10temp Tctl) is checked every 5 s (and logged every 10 min).
    The limit is 65 °C, fixed; an idle awake Go S sits near 40 °C, a game 70–90 °C.
    Asleep: above the limit for 60 s in a row → warning (toast counting down 30 s) → `systemctl
    poweroff`.
    Untouched: above the limit for 60 s → first, quietly, the power profile goes to low-power
    (/sys/firmware/acpi/platform_profile; on battery it usually already is), so remote work keeps
    running; still above it 2 min later → the same warning and shutdown. Use puts the profile back.
    Deliberate use during the countdown cancels it, and so does cooling 3 °C below the limit or
    going back to sleep.
  - The firmware's own last resort is a forced shutdown at 110 °C (acpitz "critical" trip).
  - In low-power mode (~10–15 W) the Go S stayed near 45–62 °C under full load in open air
    (measured 2026-12-06); performance mode (~40 W) reached 83 °C within 20 s.
  - The last protective shutdown is saved and shown in the panel, so a dead-looking device can be
    explained afterwards.

3. Sleep diagnostics (added 2026-12-03)
  On load, the backend writes 1 to /sys/power/pm_debug_messages (root only, resets at reboot) and
  writes 0 again on unload. The kernel then logs which hardware pin woke the device from sleep
  (pinctrl_amd: "GPIO <n> is active"), so a device that wakes itself right after suspending can be
  traced. It lives here because this is the root plugin.

Root: writing charge_types and pm_debug_messages, reading /dev/input, and powering off all need it,
hence the "root" flag in plugin.json.

Callable from the frontend:
  get_state()              -> {"limited", "capacity", "status", "temp_c", "hot_bag": {...}}
  set_limited(on)          -> same as get_state(), read back after writing
  set_hot_bag(enabled) -> same as get_state()
Events to the frontend:
  "hot_bag_throttled" {"temp_c": int, "was": str}   (untouched + hot: switched to low-power)
  "hot_bag_warning"   {"seconds": int, "temp_c": float, "threshold_c": int}
  "hot_bag_cancelled" {"reason": "used" | "cooled" | "slept"}
  "hot_bag_released"  {"restored": bool}  (used soon after a notification, with no countdown to cancel)
  "state"             same as get_state()
"""
import asyncio
import collections
import json
import os
import re
import select
import struct
import subprocess
import threading
import time
from datetime import datetime

import decky

BATTERY = "/sys/class/power_supply/BAT0"
CHARGE_TYPES = f"{BATTERY}/charge_types"
MODE_LIMITED, MODE_FULL = "Long_Life", "Standard"
PM_DEBUG = "/sys/power/pm_debug_messages"
INPUT_DEVICES = "/proc/bus/input/devices"
HWMON = "/sys/class/hwmon"

DEFAULTS = {"hot_bag": True, "last_shutdown": None}
LIMIT_C = 65  # fixed on purpose: below ~60 risks needless shutdowns, above ~75 reacts too late

POLL_S = 5           # temperature check interval while armed
HOT_FOR_S = 60       # must stay above the limit this long before warning
HYSTERESIS_C = 3     # once hot, it counts as cooled only this far below the limit
COUNTDOWN_S = 30     # warning → poweroff
SLEEP_GAP_S = 3      # BOOTTIME − MONOTONIC growing by more than this = we were suspended
PRESS_WINDOW_S = 10  # two button presses within this = deliberate use
UNATTENDED_AFTER_S = 600  # awake but no local use for this long = unattended (e.g. Remote Control in a case)
THROTTLED_HOT_FOR_S = 120  # unattended: still hot this long after switching to low-power → warn
TEMP_LOG_S = 600     # while armed, log the CPU temperature this often (real numbers for later)
RECENT_ALERT_S = 120 # a touch this soon after a hot-bag notification gets its own "touch noticed" reply
SAME_PRESS_S = 0.25  # a second press sooner than this is the same press seen on two devices
RESCAN_S = 10        # input device rescan

# struct input_event on 64-bit: timeval (2 × long), type u16, code u16, value s32
EVENT = struct.Struct("llHHi")
EV_KEY = 1
EV_ABS = 3
BTN_TOUCH = 0x14A
# Stick/trigger movement doesn't disarm (a bag can push a stick), but it does count as someone playing
# for the unattended timer: sticks (X, Y, RX, RY) past half way, triggers (Z, RZ) past ~40 % of 0..255.
STICK_CODES, STICK_ACTIVE = {0, 1, 3, 4}, 16000
TRIGGER_CODES, TRIGGER_ACTIVE = {2, 5}, 100
PLATFORM_PROFILE = "/sys/firmware/acpi/platform_profile"
LOW_POWER = "low-power"
# Capabilities that make a device "something a person uses": touch, gamepad A, mouse left, space.
USER_KEYS = (BTN_TOUCH, 0x130, 0x110, 57)
# Never count as use: mute, volume down/up, power, sleep, wakeup.
IGNORED_KEYS = {113, 114, 115, 116, 142, 143}

# Decky's bundled libraries break system binaries (gdbus, systemctl).
SYSTEM_ENV = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME")}


def _read(path: str, quiet: bool = False) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError as error:
        if not quiet:
            decky.logger.warning(f"Can't read {path}: {error}")
        return None


def _set_pm_debug(on: bool):
    try:
        with open(PM_DEBUG, "w") as f:
            f.write("1" if on else "0")
        decky.logger.info(f"Sleep wake-source logging {'on' if on else 'off'} ({PM_DEBUG})")
    except OSError as error:
        decky.logger.warning(f"Can't write {PM_DEBUG}: {error}")


def _active_mode() -> str | None:
    """The bracketed word in charge_types, e.g. "Long_Life"."""
    text = _read(CHARGE_TYPES)
    if not text:
        return None
    return next((word[1:-1] for word in text.split() if word.startswith("[")), None)


# ---------------------------------------------------------------- temperature

_cpu_temp_path: str | None = None


def cpu_temp_c() -> float | None:
    """k10temp Tctl in °C (the hwmon number can change between boots, so find it by name)."""
    global _cpu_temp_path
    if _cpu_temp_path is None:
        for entry in sorted(os.listdir(HWMON)):
            if _read(f"{HWMON}/{entry}/name", quiet=True) == "k10temp":
                _cpu_temp_path = f"{HWMON}/{entry}/temp1_input"
                break
        else:
            return None
    raw = _read(_cpu_temp_path, quiet=True)
    return int(raw) / 1000 if raw and raw.lstrip("-").isdigit() else None


def sleep_gap() -> float:
    """Total time spent suspended since boot (s)."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)


# ---------------------------------------------------------------- input devices

def _has_key(bitmap: str, code: int) -> bool:
    """bitmap = the hex words of a "B: KEY=" line, most significant word first (64-bit words)."""
    words = bitmap.split()
    index = len(words) - 1 - code // 64
    return index >= 0 and bool(int(words[index], 16) >> (code % 64) & 1)


def user_input_devices(text: str) -> list[tuple[str, str]]:
    """[(name, "/dev/input/eventN")] for devices a person uses, from /proc/bus/input/devices."""
    found = []
    for block in text.split("\n\n"):
        name = re.search(r'^N: Name="(.*)"$', block, re.M)
        handler = re.search(r"^H: Handlers=.*\b(event\d+)\b", block, re.M)
        keys = re.search(r"^B: KEY=(.*)$", block, re.M)
        if name and handler and keys and any(_has_key(keys.group(1), code) for code in USER_KEYS):
            found.append((name.group(1), f"/dev/input/{handler.group(1)}"))
    return found


def parse_prepare_for_sleep(line: str) -> bool | None:
    """`gdbus monitor` line → True (going to sleep) / False (woke) / None (something else)."""
    match = re.search(r"PrepareForSleep \((true|false)", line)
    return None if match is None else match.group(1) == "true"


class InputWatcher:
    """While running, reads the user's input devices on a thread: reports deliberate use (a touch, or
    2 presses within PRESS_WINDOW_S) through on_use, on the loop, and keeps last_activity (monotonic
    time of the last press, touch or clear stick/trigger push) for the unattended timer."""

    def __init__(self, loop: asyncio.AbstractEventLoop, on_use):
        self._loop, self._on_use = loop, on_use
        self.last_activity = time.monotonic()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread and self._thread.is_alive():
            if not self._stop.is_set():
                return
            self._thread.join(3)  # a stopped thread is still finishing its 1 s select()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="hot-bag-input", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        devices: dict[int, tuple[str, str]] = {}  # fd -> (name, path)
        presses: collections.deque[float] = collections.deque()
        next_scan = 0.0
        try:
            while not self._stop.is_set():
                if time.monotonic() >= next_scan:
                    self._rescan(devices)
                    next_scan = time.monotonic() + RESCAN_S
                fds = list(devices)
                try:
                    readable = select.select(fds, [], [], 1)[0] if fds else []
                except OSError:
                    readable = []
                if not fds:
                    self._stop.wait(1)
                for fd in readable:
                    try:
                        data = os.read(fd, EVENT.size * 64)
                    except OSError:  # unplugged
                        os.close(fd)
                        devices.pop(fd, None)
                        continue
                    for offset in range(0, len(data) - EVENT.size + 1, EVENT.size):
                        _, _, kind, code, value = EVENT.unpack_from(data, offset)
                        if kind == EV_ABS and ((code in STICK_CODES and abs(value) >= STICK_ACTIVE)
                                               or (code in TRIGGER_CODES and value >= TRIGGER_ACTIVE)):
                            self.last_activity = time.monotonic()
                        if kind != EV_KEY or value != 1 or code in IGNORED_KEYS:
                            continue
                        now = time.monotonic()
                        self.last_activity = now
                        if code != BTN_TOUCH and presses and now - presses[-1] < SAME_PRESS_S:
                            continue
                        presses.append(now)
                        while presses and presses[0] < now - PRESS_WINDOW_S:
                            presses.popleft()
                        if code == BTN_TOUCH or len(presses) >= 2:
                            what = "touch" if code == BTN_TOUCH else f"buttons on {devices[fd][0]}"
                            presses.clear()
                            self._loop.call_soon_threadsafe(self._on_use, what)
        finally:
            for fd in devices:
                os.close(fd)

    @staticmethod
    def _rescan(devices: dict[int, tuple[str, str]]):
        open_paths = {path for _, path in devices.values()}
        for name, path in user_input_devices(_read(INPUT_DEVICES) or ""):
            if path in open_paths:
                continue
            try:
                if os.stat(path).st_mode & 0o777 == 0:
                    continue  # hidden by InputPlumber: its presses come through the virtual pad
            except OSError:
                continue
            try:
                devices[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = (name, path)
            except OSError as error:
                decky.logger.warning(f"Hot-bag: can't open {path} ({name}): {error}")


# ---------------------------------------------------------------- plugin

class Plugin:
    async def get_state(self) -> dict:
        mode = _active_mode()
        capacity = _read(f"{BATTERY}/capacity")
        temp = cpu_temp_c()
        return {
            "limited": None if mode is None else mode == MODE_LIMITED,
            "capacity": int(capacity) if capacity and capacity.isdigit() else None,
            "status": _read(f"{BATTERY}/status"),
            "temp_c": None if temp is None else round(temp),
            "hot_bag": {
                "enabled": self.settings["hot_bag"],
                "threshold_c": LIMIT_C,
                "armed_since": self.armed_since,
                "armed_how": self.armed_how,  # "asleep" | "untouched" | None
                "throttled": self.throttled_from is not None,
                "countdown_left": None if self.countdown_end is None
                else max(0, round(self.countdown_end - time.monotonic())),
                "last_shutdown": self.settings["last_shutdown"],
            },
        }

    async def set_limited(self, on: bool) -> dict:
        mode = MODE_LIMITED if on else MODE_FULL
        try:
            with open(CHARGE_TYPES, "w") as f:
                f.write(mode)
            decky.logger.info(f"Charge mode set to {mode}")
        except OSError as error:
            decky.logger.error(f"Can't set charge mode {mode}: {error}")
        return await self.get_state()

    async def set_hot_bag(self, enabled: bool) -> dict:
        self.settings["hot_bag"] = bool(enabled)
        self._save()
        decky.logger.info(f"Hot-bag protection {'on' if enabled else 'off'} (limit {LIMIT_C} °C)")
        if not enabled:
            await self._cancel_countdown(None)
        return await self.get_state()

    # ---- lifecycle

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self.settings = self._load()
        self.armed_since: str | None = None  # "21:10" when armed, for the panel
        self.armed_how: str | None = None    # "asleep" or "untouched"
        self.throttled_from: str | None = None  # platform profile before we switched to low-power
        self.hot_since: float | None = None
        self.countdown_end: float | None = None
        self.last_temp_log = 0.0
        self.last_alert: float | None = None  # when the last hot-bag notification was sent
        self.inputs = InputWatcher(self.loop, self._on_use)
        self.inputs.start()  # always: the unattended timer needs to know when it was last used
        self.tasks = [self.loop.create_task(self._poll()), self.loop.create_task(self._watch_logind())]
        decky.logger.info(f"Battery Care loaded, charge mode: {_active_mode()}, settings: {self.settings}")
        _set_pm_debug(True)

    async def _unload(self):
        for task in getattr(self, "tasks", []):
            task.cancel()
        if hasattr(self, "inputs"):
            self.inputs.stop()
        if getattr(self, "throttled_from", None):
            self._restore_profile()
        _set_pm_debug(False)

    # ---- settings

    def _settings_path(self) -> str:
        return os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")

    def _load(self) -> dict:
        try:
            with open(self._settings_path()) as f:
                saved = json.load(f)
            return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}
        except (OSError, ValueError):
            return dict(DEFAULTS)

    def _save(self):
        os.makedirs(decky.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
        with open(self._settings_path(), "w") as f:
            json.dump(self.settings, f, indent=2)

    # ---- arming

    async def _on_sleep(self, how: str):
        """Going to sleep (or just came back from it): arm, and restart the heat clock."""
        self.hot_since = None
        if self.countdown_end is not None:
            await self._cancel_countdown("slept")
        self.armed_how = "asleep"  # a real sleep takes the stricter path, even if it was armed untouched
        if self.armed_since is None:
            self.armed_since = datetime.now().strftime("%H:%M")
            decky.logger.info(f"Hot-bag: armed ({how})")
            await self._emit_state()

    async def _check_unattended(self):
        """Awake but nobody has used it for UNATTENDED_AFTER_S (e.g. Remote Control while it's in a case)."""
        if self.armed_since is None and self.settings["hot_bag"] \
                and time.monotonic() - self.inputs.last_activity >= UNATTENDED_AFTER_S:
            self.armed_since = datetime.now().strftime("%H:%M")
            self.armed_how = "untouched"
            self.hot_since = None
            decky.logger.info(f"Hot-bag: armed (untouched for {UNATTENDED_AFTER_S // 60} min)")
            await self._emit_state()

    def _on_use(self, what: str):
        """Deliberate use (called on the loop by InputWatcher)."""
        if self.armed_since is None:
            return
        decky.logger.info(f"Hot-bag: disarmed, device in use ({what})")
        was_throttled = self.throttled_from is not None
        counting_down = self.countdown_end is not None
        recent_alert = self.last_alert is not None and time.monotonic() - self.last_alert < RECENT_ALERT_S
        self.armed_since = None
        self.armed_how = None
        self.hot_since = None
        if was_throttled:
            self._restore_profile()
        if counting_down:
            self.loop.create_task(self._cancel_countdown("used"))
        elif was_throttled or recent_alert:
            # no countdown to cancel (e.g. it had just cooled down), but the user is answering a
            # notification: tell them the touch counted
            self.last_alert = None
            self.loop.create_task(decky.emit("hot_bag_released", {"restored": was_throttled}))
        self.loop.create_task(self._emit_state())

    async def _watch_logind(self):
        """PrepareForSleep from logind: true just before suspend, false right after waking."""
        while True:
            try:
                process = await asyncio.create_subprocess_exec(
                    "gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1",
                    "--object-path", "/org/freedesktop/login1",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=SYSTEM_ENV)
                try:
                    async for raw in process.stdout:
                        going = parse_prepare_for_sleep(raw.decode(errors="replace"))
                        if going is not None:
                            await self._on_sleep("going to sleep" if going else "woke up")
                finally:
                    if process.returncode is None:
                        process.kill()
                decky.logger.warning("Hot-bag: gdbus monitor ended; restarting in 10 s")
            except asyncio.CancelledError:
                raise
            except Exception as error:
                decky.logger.error(f"Hot-bag: can't watch logind: {error}; retrying in 10 s")
            await asyncio.sleep(10)

    # ---- the watchdog

    async def _poll(self):
        last_gap = sleep_gap()
        while True:
            await asyncio.sleep(POLL_S)
            try:
                gap = sleep_gap()
                if gap - last_gap > SLEEP_GAP_S:
                    await self._on_sleep(f"was suspended {gap - last_gap:.0f} s")
                last_gap = gap
                await self._check_heat()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                decky.logger.error(f"Hot-bag: check failed: {error}")

    async def _check_heat(self):
        await self._check_unattended()
        if self.armed_since is None or not self.settings["hot_bag"]:
            self.hot_since = None
            return
        temp = cpu_temp_c()
        limit = LIMIT_C
        now = time.monotonic()
        if temp is not None and now - self.last_temp_log >= TEMP_LOG_S:
            self.last_temp_log = now
            decky.logger.info(f"Hot-bag: watching ({self.armed_how}), CPU {temp:.0f} °C")
        cool_below = limit - HYSTERESIS_C if self.hot_since is not None else limit
        if temp is None or temp < cool_below:
            self.hot_since = None
            if self.countdown_end is not None:
                await self._cancel_countdown("cooled")
            return
        if self.hot_since is None:
            self.hot_since = now
            decky.logger.info(f"Hot-bag: {temp:.0f} °C ≥ {limit} °C while armed ({self.armed_how})")
        hot_for = now - self.hot_since
        if self.countdown_end is None:
            if self.armed_how == "untouched" and self.throttled_from is None:
                if hot_for >= HOT_FOR_S:  # step 1: quietly cut the power, keep it running
                    await self._throttle(temp)
                    self.hot_since = now
                return
            if hot_for >= (THROTTLED_HOT_FOR_S if self.armed_how == "untouched" else HOT_FOR_S):
                self.countdown_end = now + COUNTDOWN_S
                decky.logger.warning(f"Hot-bag: {temp:.0f} °C for {hot_for:.0f} s — shutting down in {COUNTDOWN_S} s")
                self.last_alert = now
                await decky.emit("hot_bag_warning", {"seconds": COUNTDOWN_S, "temp_c": round(temp), "threshold_c": limit})
                await self._emit_state()
        elif now >= self.countdown_end:
            await self._shut_down(temp)

    async def _throttle(self, temp: float):
        """Unattended and hot: switch the power profile to low-power (it may already be)."""
        before = _read(PLATFORM_PROFILE) or LOW_POWER
        if before != LOW_POWER:
            try:
                with open(PLATFORM_PROFILE, "w") as f:
                    f.write(LOW_POWER)
            except OSError as error:
                decky.logger.error(f"Hot-bag: can't switch to {LOW_POWER}: {error}")
        self.throttled_from = before
        decky.logger.warning(f"Hot-bag: {temp:.0f} °C for {HOT_FOR_S} s while untouched — power profile "
                             f"{before} → {LOW_POWER}; shutdown if still hot {THROTTLED_HOT_FOR_S} s from now")
        self.last_alert = time.monotonic()
        await decky.emit("hot_bag_throttled", {"temp_c": round(temp), "was": before})
        await self._emit_state()

    def _restore_profile(self):
        """Back to the profile from before _throttle, if nothing else changed it meanwhile."""
        before, self.throttled_from = self.throttled_from, None
        if before and before != LOW_POWER and _read(PLATFORM_PROFILE) == LOW_POWER:
            try:
                with open(PLATFORM_PROFILE, "w") as f:
                    f.write(before)
                decky.logger.info(f"Hot-bag: power profile back to {before}")
            except OSError as error:
                decky.logger.error(f"Hot-bag: can't restore power profile {before}: {error}")

    async def _cancel_countdown(self, reason: str | None):
        if self.countdown_end is None:
            return
        self.countdown_end = None
        self.hot_since = None
        decky.logger.info(f"Hot-bag: shutdown cancelled ({reason})")
        if reason:
            self.last_alert = time.monotonic()
            await decky.emit("hot_bag_cancelled", {"reason": reason})
        await self._emit_state()

    async def _shut_down(self, temp: float):
        self.settings["last_shutdown"] = {"at": datetime.now().strftime("%-d %b %H:%M"), "temp_c": round(temp)}
        self._save()
        decky.logger.warning(f"Hot-bag: powering off at {temp:.0f} °C")
        self.countdown_end = None
        subprocess.Popen(["systemctl", "poweroff"], env=SYSTEM_ENV)

    async def _emit_state(self):
        await decky.emit("state", await self.get_state())
