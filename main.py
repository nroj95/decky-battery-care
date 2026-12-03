"""
main.py — backend of the Decky plugin "Charge Limit" (Legion Go S / SteamOS).

What it does
  Turns the Legion Go S battery's 80% charge limit on or off, and reports the battery level.

How (and why this way)
  - The Go S battery has exactly one charge-limit control: the kernel file
    /sys/class/power_supply/BAT0/charge_types, which reads like "Fast [Standard] Long_Life"
    (the bracketed word is the active mode). "Long_Life" = stop charging at 80%,
    "Standard" = charge to 100%. There is no threshold file, so other levels (e.g. 90%) aren't
    possible in hardware.
  - KDE's "Limit the maximum battery charge" (desktop mode) and Lenovo's conservation_mode switch
    the same mode, so this plugin, KDE and SteamOS's vpower service always agree.
  - The mode is stored by the battery firmware itself: it survives reboots and sleep, so the
    plugin keeps no settings file and runs no background task. The file is the only truth.
  - Writing the file needs root, hence the "root" flag in plugin.json.
  - Reading charge_types sometimes fails with EINVAL on Lenovo Legion Go devices (vpower logs it as
    a "known problem"); then "limited" is None and the panel says it can't read the mode.

Sleep diagnostics (added 2026-12-03)
  On load, the backend writes 1 to /sys/power/pm_debug_messages (root only, resets at reboot) and
  writes 0 again on unload. The kernel then logs which hardware pin woke the device from sleep
  (pinctrl_amd: "GPIO <n> is active"), so a device that wakes itself right after suspending can be
  traced. It has nothing to do with charging; it lives here because this is the root plugin.

Callable from the frontend:
  get_state()          -> {"limited": bool | None, "capacity": int | None, "status": str | None}
  set_limited(on)      -> same as get_state(), read back after writing
"""
import decky

BATTERY = "/sys/class/power_supply/BAT0"
CHARGE_TYPES = f"{BATTERY}/charge_types"
MODE_LIMITED, MODE_FULL = "Long_Life", "Standard"
PM_DEBUG = "/sys/power/pm_debug_messages"


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError as error:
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


class Plugin:
    async def get_state(self) -> dict:
        mode = _active_mode()
        capacity = _read(f"{BATTERY}/capacity")
        return {
            "limited": None if mode is None else mode == MODE_LIMITED,
            "capacity": int(capacity) if capacity and capacity.isdigit() else None,
            "status": _read(f"{BATTERY}/status"),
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

    async def _main(self):
        decky.logger.info(f"Charge Limit loaded, mode: {_active_mode()}")
        _set_pm_debug(True)

    async def _unload(self):
        _set_pm_debug(False)
