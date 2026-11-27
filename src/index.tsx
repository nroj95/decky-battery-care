/**
 * src/index.tsx — frontend of the Decky plugin "Charge Limit" (Legion Go S / SteamOS).
 *
 * Panel: one switch, "Limit charge to 80%", and a line under it with the battery level and
 * whether it is charging. The backend (main.py) reads and writes the battery's charge mode
 * (/sys/class/power_supply/BAT0/charge_types: Long_Life = 80%, Standard = 100%).
 *
 * The mode lives in the battery firmware, so the panel just shows what the hardware says. It
 * reads it when the panel opens, so a change made in desktop mode (KDE's "Limit the maximum
 * battery charge") shows up too. While the panel is open it refreshes on Steam's own battery
 * event, SteamClient.System.RegisterForBatteryStateChanges, so there is no polling. That event is
 * Steam-internal (not a Decky API); if it's missing, the panel still works but only refreshes
 * when it opens.
 */
import { PanelSection, PanelSectionRow, ToggleField, staticClasses } from "@decky/ui";
import { callable, definePlugin } from "@decky/api";
import { useEffect, useState } from "react";
import { FaBatteryThreeQuarters } from "react-icons/fa";

type State = { limited: boolean | null; capacity: number | null; status: string | null };

const getState = callable<[], State>("get_state");
const setLimited = callable<[on: boolean], State>("set_limited");

/** "Battery: 80% · Charging" */
function batteryLine(state: State): string {
  const level = state.capacity === null ? "?" : `${state.capacity}%`;
  return state.status ? `Battery: ${level} · ${state.status}` : `Battery: ${level}`;
}

function Content() {
  const [state, setState] = useState<State | null>(null);

  useEffect(() => {
    const refresh = () => getState().then(setState);
    refresh();
    const registration = (window as any).SteamClient?.System?.RegisterForBatteryStateChanges?.(refresh);
    return () => registration?.unregister?.();
  }, []);

  const description = !state
    ? "Reading the battery…"
    : state.limited === null
      ? `Can't read the charge mode right now. ${batteryLine(state)}`
      : batteryLine(state);

  return (
    <PanelSection>
      <PanelSectionRow>
        <ToggleField
          label="Limit charge to 80%"
          description={description}
          checked={state?.limited ?? false}
          disabled={state?.limited == null}
          onChange={(on) => setLimited(on).then(setState)}
        />
      </PanelSectionRow>
    </PanelSection>
  );
}

export default definePlugin(() => ({
  name: "Charge Limit",
  titleView: <div className={staticClasses.Title}>Charge Limit</div>,
  content: <Content />,
  icon: <FaBatteryThreeQuarters />,
}));
