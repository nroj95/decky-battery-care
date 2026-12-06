/**
 * src/index.tsx — frontend of the Decky plugin "Battery Care" (Legion Go S / SteamOS).
 * (Called "Charge Limit" up to 0.1.1.)
 *
 * Panel, two groups:
 *   Charging            — "Limit charge to 80%" switch, battery level and charging state under it.
 *   Hot-bag protection  — on/off switch, the temperature slider, and a status line: CPU temperature,
 *                         whether it's watching (armed since the device last went to sleep) and the
 *                         last protective shutdown.
 * The backend (main.py) does the work; see its docstring for how "asleep but awake" is detected.
 *
 * Toasts (registered for the plugin's lifetime, not only while the panel is open):
 *   hot_bag_warning    "Too hot in sleep — shutting down in 30 s" (with Steam's normal toast sound)
 *   hot_bag_cancelled  why the shutdown was called off
 *
 * The charge mode lives in the battery firmware, so the panel just shows what the hardware says.
 * It reads it when the panel opens, refreshes on Steam's own battery event
 * (SteamClient.System.RegisterForBatteryStateChanges, Steam-internal; if missing, the panel only
 * refreshes when it opens), on the backend's "state" event, and every 5 s for the temperature.
 */
import { PanelSection, PanelSectionRow, ToggleField, staticClasses } from "@decky/ui";
import { addEventListener, callable, definePlugin, removeEventListener, toaster } from "@decky/api";
import type { ToastNotification } from "@decky/api";
import { useEffect, useState } from "react";
import { FaBatteryThreeQuarters } from "react-icons/fa";

type HotBag = {
  enabled: boolean;
  threshold_c: number;
  armed_since: string | null;
  armed_how: "asleep" | "untouched" | null;
  throttled: boolean;
  countdown_left: number | null;
  last_shutdown: { at: string; temp_c: number } | null;
};
type State = {
  limited: boolean | null;
  capacity: number | null;
  status: string | null;
  temp_c: number | null;
  hot_bag: HotBag;
};

const getState = callable<[], State>("get_state");
const setLimited = callable<[on: boolean], State>("set_limited");
const setHotBag = callable<[enabled: boolean], State>("set_hot_bag");

/** "Battery: 80% · Charging" */
function batteryLine(state: State): string {
  const level = state.capacity === null ? "?" : `${state.capacity}%`;
  return state.status ? `Battery: ${level} · ${state.status}` : `Battery: ${level}`;
}

/** "CPU 41 °C · Watching since 21:10" (+ last shutdown) */
function hotBagLine(state: State): string {
  const hb = state.hot_bag;
  const temp = `CPU ${state.temp_c ?? "?"} °C (limit ${hb.threshold_c} °C)`;
  const watching = !hb.enabled
    ? "Off"
    : hb.countdown_left !== null
      ? `Too hot: shutting down in ${hb.countdown_left} s`
      : hb.armed_since && hb.armed_how === "untouched"
        ? `Watching: untouched since ${hb.armed_since}${hb.throttled ? " · switched to low-power mode" : ""}`
        : hb.armed_since
          ? `Watching since it slept at ${hb.armed_since}`
          : "Off while you're using it — watches when it sleeps or nobody touches it for 10 min";
  const last = hb.last_shutdown ? `\nLast hot shutdown: ${hb.last_shutdown.at}, ${hb.last_shutdown.temp_c} °C` : "";
  return `${temp} · ${watching}${last}`;
}

function Content() {
  const [state, setState] = useState<State | null>(null);

  useEffect(() => {
    const refresh = () => getState().then(setState);
    refresh();
    const timer = setInterval(refresh, 5000);
    const registration = (window as any).SteamClient?.System?.RegisterForBatteryStateChanges?.(refresh);
    const listener = addEventListener<[State]>("state", setState);
    return () => {
      clearInterval(timer);
      registration?.unregister?.();
      removeEventListener("state", listener);
    };
  }, []);

  if (!state) {
    return (
      <PanelSection>
        <PanelSectionRow>Reading the battery…</PanelSectionRow>
      </PanelSection>
    );
  }

  const hb = state.hot_bag;
  const chargeDescription =
    state.limited === null ? `Can't read the charge mode right now. ${batteryLine(state)}` : batteryLine(state);

  return (
    <>
      <PanelSection title="Charging">
        <PanelSectionRow>
          <ToggleField
            label="Limit charge to 80%"
            description={chargeDescription}
            checked={state.limited ?? false}
            disabled={state.limited === null}
            onChange={(on) => setLimited(on).then(setState)}
          />
        </PanelSectionRow>
      </PanelSection>
      <PanelSection title="Hot-bag protection">
        <PanelSectionRow>
          <ToggleField
            label="Shut down if hot and unattended"
            description={<span style={{ whiteSpace: "pre-line" }}>{hotBagLine(state)}</span>}
            checked={hb.enabled}
            onChange={(on) => setHotBag(on).then(setState)}
          />
        </PanelSectionRow>
      </PanelSection>
    </>
  );
}

const CANCEL_REASONS: Record<string, string> = {
  used: "You're using it, so it stays on.",
  cooled: "It cooled down.",
  slept: "It went back to sleep.",
};

/** The warning toast's title, counting down live (toast titles are React nodes, so they can update). */
function ShutdownCountdown({ end }: { end: number }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(timer);
  }, []);
  const left = Math.max(0, Math.ceil((end - now) / 1000));
  return <>Too hot: shutting down in {left} s</>;
}

export default definePlugin(() => {
  let warning: ToastNotification | null = null;
  const onWarning = addEventListener<[{ seconds: number; temp_c: number; threshold_c: number }]>(
    "hot_bag_warning",
    ({ seconds, temp_c }) => {
      warning?.dismiss();
      warning = toaster.toast({
        title: <ShutdownCountdown end={Date.now() + seconds * 1000} />,
        body: `Touch the screen to stop it (CPU ${temp_c} °C)`, // toast lines are one line, ~276 px
        duration: seconds * 1000,
        critical: true,
      });
    },
  );
  const onThrottled = addEventListener<[{ temp_c: number; was: string }]>("hot_bag_throttled", () =>
    toaster.toast({
      title: "Getting hot while untouched",
      body: "Switched to low-power. Touch to undo.",
    }),
  );
  const onReleased = addEventListener<[{ restored: boolean }]>("hot_bag_released", ({ restored }) =>
    toaster.toast({
      title: "Touch noticed",
      body: restored ? "Power mode switched back." : "You're using it, so it stays on.",
    }),
  );
  const onCancelled = addEventListener<[{ reason: string }]>("hot_bag_cancelled", ({ reason }) => {
    warning?.dismiss(); // the countdown is over: don't leave it counting on screen
    warning = null;
    toaster.toast({ title: "Shutdown cancelled", body: CANCEL_REASONS[reason] ?? reason });
  });

  return {
    name: "Battery Care",
    titleView: <div className={staticClasses.Title}>Battery Care</div>,
    content: <Content />,
    icon: <FaBatteryThreeQuarters />,
    onDismount() {
      removeEventListener("hot_bag_warning", onWarning);
      removeEventListener("hot_bag_cancelled", onCancelled);
      removeEventListener("hot_bag_throttled", onThrottled);
      removeEventListener("hot_bag_released", onReleased);
    },
  };
});
