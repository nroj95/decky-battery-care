# Charge Limit

A Decky Loader plugin for the **Lenovo Legion Go S** on SteamOS: one switch in the "…" menu to limit the battery to **80%**, or let it charge to **100%**.

## What it does

- **Limit charge to 80%** on: the battery stops charging at 80%.
- Off: the battery charges to 100%.
- Under the switch: the battery level and whether it's charging.

## How it works

The Go S battery has one charge-limit control, `/sys/class/power_supply/BAT0/charge_types`. `Long_Life` stops at 80% and `Standard` charges to 100%. The hardware has no other levels.

- The battery firmware stores the mode, so it stays set after reboots and sleep. The plugin keeps no settings and runs nothing in the background.
- KDE's **System Settings → Power Management → Advanced Power Settings → "Limit the maximum battery charge"** in desktop mode is the same switch, so the two always agree.
- The backend runs as root, because writing that file needs it.

## Sleep diagnostics

While the plugin is loaded, it also turns on the kernel's sleep debug messages (`/sys/power/pm_debug_messages`). The system log then shows which hardware pin woke the device from sleep. This helps trace a device that wakes itself a few seconds after going to sleep. The setting goes back off when the plugin unloads, and after a reboot.

## Install (on the Go S)

```sh
pnpm install
node scripts/20261127-214500-deploy-local.ts
```

The deploy script builds the frontend, copies the plugin into `~/homebrew/plugins/decky-charge-limit` with `sudo`, and restarts Decky.

## License

BSD-3-Clause
