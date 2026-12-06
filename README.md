# Battery Care

A Decky Loader plugin for the **Lenovo Legion Go S** on SteamOS. In the "…" menu it offers:

- **Limit charge to 80%**: stop charging at 80%, or charge to 100%.
- **Hot-bag protection**: shut the device down if it gets hot while it should be asleep, or while it's
  awake but nobody is using it (switching to low-power mode first).

It was called **Charge Limit** up to 0.1.1.

## Charging

The Go S battery has one charge-limit control, `/sys/class/power_supply/BAT0/charge_types`. `Long_Life` stops at 80% and `Standard` charges to 100%. The hardware has no other levels.

- The battery firmware stores the mode, so it stays set after reboots and sleep.
- KDE's **System Settings → Power Management → Advanced Power Settings → "Limit the maximum battery charge"** in desktop mode is the same switch, so the two always agree.

## Hot-bag protection

While the Go S is really asleep it draws about 1 W and can't get hot. The risks are a device that *looks* asleep but woke up (a button pressed inside a bag, or a sleep that bounces straight back) with a game still running, and a device that's awake on purpose but unattended, such as one used over Remote Control while it sits in its case.

- **Watching starts** when the device goes to sleep, or when it's awake but nobody has used it for 10 minutes (no button press, no touch, no clear stick or trigger push).
- **Watching stops** when someone uses it: one touch on the screen, or two button presses within 10 seconds. The power button, the volume keys, stick movement and a single stray press don't count.
- **Asleep and hot:** if the CPU stays above the limit (**65 °C**, fixed) for a minute, a toast counts down "Too hot: shutting down in 30 s". One touch anywhere on the screen cancels it ("Shutdown cancelled"). So do cooling down or going back to sleep. Otherwise the device powers off.
- **Untouched and hot:** after a minute above the limit it first switches to low-power mode, quietly, so remote work keeps running. If it's still above the limit two minutes later, the same countdown and shutdown follow. Using it switches the power mode back, and a "Touch noticed" toast confirms it.
- While watching, the CPU temperature is written to the plugin's log every 10 minutes.
- The panel shows the CPU temperature, whether it's watching (and why), and the last protective shutdown.

Measured on the Go S: in low-power mode (about 10–15 W) the CPU stayed between 45 and 62 °C under full load in open air; in performance mode (about 40 W) it reached 83 °C within 20 seconds.

The firmware has its own last-resort shutdown at 110 °C. This protection acts far earlier.

## Sleep diagnostics

While the plugin is loaded, it also turns on the kernel's sleep debug messages (`/sys/power/pm_debug_messages`). The system log then shows which hardware pin woke the device from sleep. This helps trace a device that wakes itself a few seconds after going to sleep. The setting goes back off when the plugin unloads, and after a reboot.

## Root

The backend runs as root. It needs root to write the charge mode and the sleep debug setting, to read button and touch input from `/dev/input`, and to power off.

## Tests

```sh
python3 test/test_hot_bag.py
```

These are offline checks of the watchdog with a faked clock, temperature and power-off. The input reader is tested on real `input_event` bytes.

## Install (on the Go S)

```sh
pnpm install
node scripts/20261127-214500-deploy-local.ts
```

The deploy script builds the frontend, copies the plugin into `~/homebrew/plugins/decky-battery-care` with `sudo`, and restarts Decky. Remove the old `decky-charge-limit` folder first, if it's there.

## License

BSD-3-Clause
