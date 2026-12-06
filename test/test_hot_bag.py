"""
test/test_hot_bag.py — offline checks for main.py's hot-bag protection (no Decky, no root, no sleep).
Run:  python3 test/test_hot_bag.py
A fake `decky` module records emits; time, temperature, poweroff and gdbus are faked. The input
reader is tested for real against FIFOs carrying struct input_event bytes.
"""
import asyncio, os, stat, struct, sys, tempfile, time, types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()

# fake gdbus on PATH, before main.py copies the environment
with open(f"{TMP}/gdbus", "w") as f:
    f.write('#!/bin/sh\necho "Monitoring signals on object /org/freedesktop/login1"\n'
            'sleep 0.2\necho "/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (true,)"\n'
            'sleep 30\n')
os.chmod(f"{TMP}/gdbus", 0o755)
os.environ["PATH"] = f"{TMP}:{os.environ['PATH']}"

emits = []
decky = types.SimpleNamespace(DECKY_PLUGIN_SETTINGS_DIR=f"{TMP}/settings", logger=types.SimpleNamespace(
    info=lambda m: print("  log:", m), warning=lambda m: print("  WARN:", m), error=lambda m: print("  ERR:", m)))
async def emit(event, *args): emits.append((event, *args))
decky.emit = emit
sys.modules["decky"] = decky
sys.path.insert(0, ROOT)
import main  # noqa: E402

failures = 0
def check(name, ok):
    global failures
    print(("✓ " if ok else "✗ ") + name)
    failures += not ok

# ---- pure helpers
devices = main.user_input_devices(open("/proc/bus/input/devices").read())
names = [n for n, _ in devices]
print("  user input devices:", devices)
check("touchscreen is watched", any("NVTK0603" in n for n in names))
check("InputPlumber's virtual pad is watched", any("X-Box 360 pad" in n for n in names))
hidden = [p for _, p in devices if os.stat(p).st_mode & 0o777 == 0]
print("  hidden by InputPlumber (skipped when reading):", hidden)
check("power button, steamos-manager, Video Bus, HDMI not watched",
      not any(n in ("Power Button", "steamos-manager", "Video Bus") or "HDMI" in n for n in names))
check("PrepareForSleep true", main.parse_prepare_for_sleep("/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (true,)") is True)
check("PrepareForSleep false", main.parse_prepare_for_sleep("/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (false,)") is False)
check("other signal ignored", main.parse_prepare_for_sleep("/org/freedesktop/login1: org.freedesktop.login1.Manager.SessionNew") is None)
t = main.cpu_temp_c()
check(f"real CPU temperature readable ({t} °C)", t is not None and 20 < t < 110)

# ---- input reader against FIFOs
def ev(code, value, kind=main.EV_KEY):
    return main.EVENT.pack(0, 0, kind, code, value)

async def input_case(name, chunks, expect_use, gap=0.05):
    fifo = f"{TMP}/ev-{abs(hash(name))}"
    os.mkfifo(fifo, 0o600)
    main.user_input_devices = lambda text: [("fake pad", fifo)]
    uses = []
    loop = asyncio.get_running_loop()
    w = main.InputWatcher(loop, uses.append)
    w.start()
    await asyncio.sleep(0.3)
    wfd = os.open(fifo, os.O_WRONLY)
    for chunk in chunks:
        os.write(wfd, chunk)
        await asyncio.sleep(gap)
    await asyncio.sleep(0.3)
    w.stop(); os.close(wfd)
    check(f"input: {name} → {'use' if expect_use else 'no use'} (got {uses})", bool(uses) == expect_use)

real_devices = main.user_input_devices
async def input_tests():
    await input_case("one button press", [ev(0x130, 1), ev(0x130, 0)], False)
    await input_case("two button presses", [ev(0x130, 1), ev(0x130, 0), ev(0x131, 1)], True, gap=0.4)
    await input_case("one press seen twice (two devices)", [ev(0x130, 1), ev(0x130, 1)], False)
    await input_case("one touch", [ev(main.BTN_TOUCH, 1)], True)
    await input_case("power + volume presses", [ev(116, 1), ev(116, 1), ev(115, 1), ev(114, 1)], False)
    await input_case("held button autorepeat", [ev(0x130, 1), ev(0x130, 2), ev(0x130, 2), ev(0x130, 2)], False)
    await input_case("stick movement only", [ev(0, 5000, kind=3), ev(1, -300, kind=3), ev(0, 0, kind=3)], False)

async def activity_case(name, chunks, expect_activity):
    """Untouched timer: does this input count as someone playing (last_activity moves)?"""
    fifo = f"{TMP}/act-{abs(hash(name))}"
    os.mkfifo(fifo, 0o600)
    main.user_input_devices = lambda text: [("fake pad", fifo)]
    w = main.InputWatcher(asyncio.get_running_loop(), lambda what: None)
    w.start()
    await asyncio.sleep(0.3)
    before = w.last_activity
    wfd = os.open(fifo, os.O_WRONLY)
    for chunk in chunks:
        os.write(wfd, chunk)
    await asyncio.sleep(0.4)
    w.stop(); os.close(wfd)
    check(f"activity: {name} → {'counts' if expect_activity else 'ignored'}", (w.last_activity > before) == expect_activity)

async def activity_tests():
    await activity_case("small stick drift", [ev(0, 3000, kind=3), ev(1, -2000, kind=3)], False)
    await activity_case("stick pushed most of the way", [ev(0, 30000, kind=3)], True)
    await activity_case("trigger pulled", [ev(5, 200, kind=3)], True)
    await activity_case("one button press", [ev(0x130, 1)], True)
    await activity_case("volume key", [ev(115, 1)], False)
asyncio.run(input_tests())
asyncio.run(activity_tests())
main.user_input_devices = real_devices

# ---- watchdog flow with fake clock/temperature
class Clock:
    now = 1000.0
clock = Clock()
main.time = types.SimpleNamespace(monotonic=lambda: clock.now, clock_gettime=time.clock_gettime,
                                  CLOCK_BOOTTIME=time.CLOCK_BOOTTIME, CLOCK_MONOTONIC=time.CLOCK_MONOTONIC)
temp = {"c": 40.0}
main.cpu_temp_c = lambda: temp["c"]
poweroffs = []
main.subprocess = types.SimpleNamespace(Popen=lambda args, env=None: poweroffs.append(args))
main._set_pm_debug = lambda on: None
main._active_mode = lambda: "Long_Life"

PROFILE = f"{TMP}/platform_profile"
main.PLATFORM_PROFILE = PROFILE
def profile(value=None):
    if value is not None:
        open(PROFILE, "w").write(value)
    return open(PROFILE).read().strip()
profile("low-power")

class FakeInputs:
    def __init__(self, loop, on_use): self.running = False; self.last_activity = clock.now
    def start(self): self.running = True
    def stop(self): self.running = False
main.InputWatcher = FakeInputs

async def new_plugin():
    p = main.Plugin()
    await p._main()
    for task in p.tasks: task.cancel()  # drive the checks by hand
    return p

async def run_for(p, seconds):
    for _ in range(int(seconds // main.POLL_S)):
        clock.now += main.POLL_S
        await p._check_heat()
    await asyncio.sleep(0)

def events(name): return [e for e in emits if e[0] == name]

async def flow():
    global emits
    # 1. not armed: heat does nothing
    p = await new_plugin(); emits = []; poweroffs.clear(); temp["c"] = 80
    await run_for(p, 300)
    check("awake and in use: hot for 5 min, no warning, no poweroff", not events("hot_bag_warning") and not poweroffs)

    # 2. armed + hot → warning after 60 s, poweroff 30 s later
    check("input reader runs all the time", p.inputs.running)
    await p._on_sleep("test"); check("sleep arms it (asleep)", p.armed_since is not None and p.armed_how == "asleep")
    await run_for(p, 55)
    check("hot for 55 s: no warning yet", not events("hot_bag_warning"))
    await run_for(p, 10)
    check("hot for 65 s: warning", len(events("hot_bag_warning")) == 1 and events("hot_bag_warning")[0][1]["seconds"] == 30)
    await run_for(p, 25)
    check("25 s into countdown: no poweroff yet", not poweroffs)
    await run_for(p, 10)
    check("countdown over: systemctl poweroff", poweroffs == [["systemctl", "poweroff"]])
    check("last shutdown saved", p._load()["last_shutdown"]["temp_c"] == 80)

    # 3. use during countdown cancels and disarms
    p = await new_plugin(); emits = []; poweroffs.clear()
    await p._on_sleep("test"); await run_for(p, 70)
    p._on_use("touch"); await asyncio.sleep(0)
    await run_for(p, 120)
    check("touch during countdown: cancelled (used), disarmed, no poweroff",
          events("hot_bag_cancelled") == [("hot_bag_cancelled", {"reason": "used"})] and p.armed_since is None and not poweroffs)

    # 4. cooling cancels (with hysteresis)
    p = await new_plugin(); emits = []; poweroffs.clear()
    await p._on_sleep("test"); await run_for(p, 70)
    temp["c"] = 63; await run_for(p, 5)
    check("63 °C (limit 65, within 3 °C): countdown continues", not events("hot_bag_cancelled"))
    temp["c"] = 61; await run_for(p, 5)
    check("61 °C: cancelled (cooled), still armed", events("hot_bag_cancelled")[-1][1]["reason"] == "cooled" and p.armed_since and not poweroffs)
    temp["c"] = 80

    # 5. going back to sleep cancels the countdown, stays armed
    emits = []
    await run_for(p, 70)
    await p._on_sleep("bounce")
    check("sleep during countdown: cancelled (slept), still armed", events("hot_bag_cancelled")[-1][1]["reason"] == "slept" and p.armed_since)
    await run_for(p, 55)
    check("after the bounce the 60 s starts over", len(events("hot_bag_warning")) == 1)

    # 6. switched off
    p = await new_plugin(); emits = []; poweroffs.clear()
    await p._on_sleep("test")
    await p.set_hot_bag(False)
    await run_for(p, 300)
    check("protection off: no warning, no poweroff", not events("hot_bag_warning") and not poweroffs)
    s = await p.set_hot_bag(True)
    check("limit is fixed at 65 °C", s["hot_bag"]["threshold_c"] == 65)
    await p.set_hot_bag(False)
    p2 = await new_plugin()
    check("settings survive a reload", p2.settings["hot_bag"] is False)
    await p.set_hot_bag(True)

    # 7. get_state shape
    s = await p.get_state()
    check("get_state has battery + hot_bag fields",
          {"limited", "capacity", "status", "temp_c", "hot_bag"} <= s.keys() and "countdown_left" in s["hot_bag"])

    # 8. logind watcher via fake gdbus
    p = await new_plugin()
    task = asyncio.get_running_loop().create_task(p._watch_logind())
    await asyncio.sleep(1.0)
    task.cancel()
    check("gdbus PrepareForSleep(true) arms it", p.armed_since is not None)

    # 9. awake but untouched (Remote Control in a case)
    p = await new_plugin(); emits = []; poweroffs.clear(); temp["c"] = 40
    await run_for(p, 595)
    check("untouched 9:55: not armed", p.armed_since is None)
    p.inputs.last_activity = clock.now  # a stick push / press
    await run_for(p, 300)
    check("activity resets the untouched timer", p.armed_since is None)
    await run_for(p, 305)
    check("untouched 10 min: armed (untouched)", p.armed_since is not None and p.armed_how == "untouched")
    s = await p.get_state()
    check("get_state shows how it's armed", s["hot_bag"]["armed_how"] == "untouched" and s["hot_bag"]["throttled"] is False)

    profile("performance"); temp["c"] = 80
    await run_for(p, 55)
    check("untouched + hot 55 s: nothing yet", not events("hot_bag_throttled") and profile() == "performance")
    await run_for(p, 10)
    check("untouched + hot 65 s: switched to low-power, no warning",
          profile() == "low-power" and events("hot_bag_throttled")[-1][1] == {"temp_c": 80, "was": "performance"}
          and not events("hot_bag_warning"))
    await run_for(p, 115)
    check("throttled, still hot 115 s: no warning yet", not events("hot_bag_warning"))
    await run_for(p, 10)
    check("throttled, still hot 2 min: warning", len(events("hot_bag_warning")) == 1)
    p._on_use("touch"); await asyncio.sleep(0)
    check("touch: cancelled, disarmed, power profile back to performance",
          events("hot_bag_cancelled")[-1][1]["reason"] == "used" and p.armed_since is None and profile() == "performance")
    await run_for(p, 120)
    check("after the touch: no poweroff", not poweroffs)

    # 10. untouched, already in low-power (on battery): straight to the 2-min wait, then shutdown
    p = await new_plugin(); emits = []; poweroffs.clear(); profile("low-power"); temp["c"] = 40
    await run_for(p, 605); temp["c"] = 75
    await run_for(p, 65)
    check("already low-power: throttle step is a no-op", profile() == "low-power" and events("hot_bag_throttled")[-1][1]["was"] == "low-power")
    await run_for(p, 125)
    check("still hot: warning", len(events("hot_bag_warning")) == 1)
    await run_for(p, 35)
    check("countdown over: poweroff", poweroffs == [["systemctl", "poweroff"]])

    # 11. cooling while throttled keeps low-power until someone uses it; a profile changed by someone else is kept
    p = await new_plugin(); emits = []; poweroffs.clear(); profile("balanced"); temp["c"] = 40
    await run_for(p, 605); temp["c"] = 80
    await run_for(p, 65)
    temp["c"] = 55; await run_for(p, 30)
    check("cooled while throttled: stays low-power, still armed", profile() == "low-power" and p.armed_since)
    profile("performance")  # e.g. Steam changed it meanwhile
    p._on_use("buttons"); await asyncio.sleep(0)
    check("use: a profile someone else set is left alone", profile() == "performance" and p.throttled_from is None)
    check("use while throttled (no countdown): 'touch noticed' reply", events("hot_bag_released")[-1][1] == {"restored": True})

    # 11b. the run-2 situation: countdown cancelled by cooling, then a touch → a reply too
    p = await new_plugin(); emits = []; poweroffs.clear(); profile("performance"); temp["c"] = 40
    await run_for(p, 605); temp["c"] = 80
    await run_for(p, 65); profile("performance")  # trapped heat
    await run_for(p, 125)
    check("warning after the throttle", len(events("hot_bag_warning")) == 1)
    temp["c"] = 55; await run_for(p, 5)
    check("cooled: countdown cancelled", events("hot_bag_cancelled")[-1][1]["reason"] == "cooled")
    p._on_use("touch"); await asyncio.sleep(0); await asyncio.sleep(0)
    check("touch right after: 'touch noticed', profile switched back", events("hot_bag_released")[-1][1] == {"restored": True})
    # a touch during a countdown gets the cancel toast, not a second reply
    p = await new_plugin(); emits = []; temp["c"] = 80
    await p._on_sleep("test"); await run_for(p, 65)
    p._on_use("touch"); await asyncio.sleep(0); await asyncio.sleep(0)
    check("touch during countdown: cancelled (used) only", events("hot_bag_cancelled")[-1][1]["reason"] == "used" and not events("hot_bag_released"))
    # plain use with no notification around: no reply
    p = await new_plugin(); emits = []; temp["c"] = 40
    await p._on_sleep("test"); await run_for(p, 30)
    p._on_use("touch"); await asyncio.sleep(0); await asyncio.sleep(0)
    check("ordinary wake + touch: no notification", not events("hot_bag_released") and not events("hot_bag_cancelled"))

    # 12. a real sleep while armed untouched takes the asleep path (60 s → warning, no throttle)
    p = await new_plugin(); emits = []; poweroffs.clear(); profile("performance"); temp["c"] = 40
    await run_for(p, 605)
    await p._on_sleep("going to sleep"); temp["c"] = 80
    await run_for(p, 65)
    check("slept after arming untouched: asleep path (warning at 60 s, no throttle)",
          p.armed_how == "asleep" and len(events("hot_bag_warning")) == 1 and not events("hot_bag_throttled"))

asyncio.run(flow())
print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
