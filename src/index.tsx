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

/**
 * The shutdown warning is ONE toast whose text changes. Steam/Decky show toasts one at a time, and a
 * toast can't be taken off the screen early (dismiss() and removing it from Steam's queue both leave it
 * showing for its full duration — tested 2026-12-06), so a separate "cancelled" toast would only appear
 * after the 30 s warning ran out. Instead the warning's own title and body (React nodes, re-rendered
 * live) switch to the outcome: "Shutdown cancelled" / "Touch noticed".
 */
type Outcome = { title: string; body: string };
const warning = {
  end: 0,                          // Date.now() when the warning toast's time runs out
  temp: 0,
  outcome: null as Outcome | null, // set once cancelled
  listeners: new Set<() => void>(),
  showing() {
    return Date.now() < this.end;
  },
  set(outcome: Outcome) {
    this.outcome = outcome;
    this.listeners.forEach((update) => update());
  },
};

function useWarning(): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const update = () => setNow(Date.now());
    warning.listeners.add(update);
    const timer = setInterval(update, 250);
    return () => {
      warning.listeners.delete(update);
      clearInterval(timer);
    };
  }, []);
  return now;
}

function WarningTitle() {
  const now = useWarning();
  if (warning.outcome) return <>{warning.outcome.title}</>;
  return <>Too hot: shutting down in {Math.max(0, Math.ceil((warning.end - now) / 1000))} s</>;
}

function WarningBody() {
  useWarning();
  return <>{warning.outcome ? warning.outcome.body : `Touch the screen to stop it (CPU ${warning.temp} °C)`}</>;
}

/** Show an outcome: in the warning toast while it's still on screen, else as a toast of its own. */
function tell(outcome: Outcome) {
  if (warning.showing()) warning.set(outcome);
  else toaster.toast(outcome);
}

export default definePlugin(() => {
  const onWarning = addEventListener<[{ seconds: number; temp_c: number; threshold_c: number }]>(
    "hot_bag_warning",
    ({ seconds, temp_c }) => {
      warning.end = Date.now() + seconds * 1000;
      warning.temp = temp_c;
      warning.outcome = null;
      toaster.toast({
        title: <WarningTitle />,
        body: <WarningBody />, // toast lines are one line, ~276 px: keep every text short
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
    tell({ title: "Touch noticed", body: restored ? "Power mode switched back." : "You're using it, so it stays on." }),
  );
  const onCancelled = addEventListener<[{ reason: string }]>("hot_bag_cancelled", ({ reason }) =>
    tell({ title: "Shutdown cancelled", body: CANCEL_REASONS[reason] ?? reason }),
  );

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
