"""
Ken's Chicken Nugget Factory (KCNF) - process model.

Pure Python, no dependencies. Every value the outside world can see lives in
one flat point table (PointTable). The OPC UA layer (server.py) just mirrors
that table, so the model can be tested without any OPC UA library.

Line 1 flow:
  Grinder -> Formers 01-04 -> Breader -> Fryer -> Oven (2 zones)
          -> Spiral Freezer -> Packaging / Checkweigher
Utilities:
  Wastewater lift station (2 pumps, lead/lag, alternating)

Units: degF, Hz, A, %, lb, oz, ft, gpm. Times in seconds unless noted.
"""

from __future__ import annotations

import math
import random
import struct
from dataclasses import dataclass, field


# --------------------------------------------------------------------------
# Point table
# --------------------------------------------------------------------------

@dataclass
class PointMeta:
    path: str
    dtype: str            # Boolean | Int32 | Float | Double | String
    writable: bool
    units: str
    desc: str
    udt: str = ""         # which device class created it (for docs)
    member: str = ""      # member name inside that device


class PointTable:
    def __init__(self):
        self.meta: dict[str, PointMeta] = {}
        self.v: dict[str, object] = {}

    def add(self, path, dtype, value, writable=False, units="", desc="",
            udt="", member=""):
        if path in self.meta:
            raise ValueError(f"duplicate point {path}")
        self.meta[path] = PointMeta(path, dtype, writable, units, desc, udt,
                                    member or path.rsplit("/", 1)[-1])
        self.v[path] = value
        return path

    def coerce(self, path, value):
        """Convert an incoming client write to the point's type."""
        t = self.meta[path].dtype
        if t == "Boolean":
            return bool(value)
        if t == "Int32":
            return int(value)
        if t in ("Float", "Double"):
            return float(value)
        return str(value)


def f32(x: float) -> float:
    """Round a Python float to what an OPC UA Float (32-bit) round-trips as."""
    return struct.unpack("f", struct.pack("f", x))[0]


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


class Device:
    """Small helper base: points under a common path prefix."""
    UDT = ""

    def __init__(self, P: PointTable, prefix: str):
        self.P = P
        self.pre = prefix

    def add(self, name, dtype, value, writable=False, units="", desc=""):
        return self.P.add(f"{self.pre}/{name}", dtype, value, writable, units,
                          desc, self.UDT, name)

    def g(self, name):
        return self.P.v[f"{self.pre}/{name}"]

    def s(self, name, value):
        self.P.v[f"{self.pre}/{name}"] = value

    def take(self, name) -> bool:
        """Read a momentary command bit and clear it (PLC one-shot style)."""
        if self.g(name):
            self.s(name, False)
            return True
        return False


# --------------------------------------------------------------------------
# Motor  (maps to UDT KCNF_Motor)
# --------------------------------------------------------------------------

FAULT_TEXT = {0: "None", 1: "Overload", 2: "Drive Fault", 3: "E-Stop",
              4: "Jam", 5: "Comm Loss"}


class Motor(Device):
    UDT = "KCNF_Motor"

    def __init__(self, P, prefix, fla, speed_sp=60.0, ramp_hz_s=20.0,
                 critical=False, rng=None):
        super().__init__(P, prefix)
        self.fla = fla
        self.ramp = ramp_hz_s
        self.critical = critical
        self.rng = rng or random.Random()
        self.hand_latch = False
        self.speed = 0.0
        self.add("Mode", "Int32", 2, True, "", "0=Off 1=Hand 2=Auto")
        self.add("Cmd_Start", "Boolean", False, True, "", "Hand start (momentary)")
        self.add("Cmd_Stop", "Boolean", False, True, "", "Stop (momentary)")
        self.add("Cmd_Reset", "Boolean", False, True, "", "Fault reset (momentary)")
        self.add("Speed_SP", "Float", speed_sp, True, "Hz", "Drive speed setpoint, 0-60")
        self.add("Auto_Request", "Boolean", False, False, "", "Run request from line logic")
        self.add("Running", "Boolean", False, False, "", "Drive running")
        self.add("Faulted", "Boolean", False, False, "", "Drive/motor faulted")
        self.add("Fault_Code", "Int32", 0, False, "",
                 "0 None, 1 Overload, 2 Drive Fault, 3 E-Stop, 4 Jam, 5 Comm Loss")
        self.add("Speed_Fbk", "Float", 0.0, False, "Hz", "Drive output frequency")
        self.add("Current", "Float", 0.0, False, "A", "Motor current")
        self.add("Run_Hours", "Double", 0.0, False, "h", "Accumulated run hours")
        self.add("Start_Count", "Int32", 0, False, "", "Number of starts")
        self.add("FLA", "Float", float(fla), False, "A", "Nameplate full-load amps")

    @property
    def running(self) -> bool:
        return bool(self.g("Running"))

    @property
    def faulted(self) -> bool:
        return bool(self.g("Faulted"))

    def fault(self, code: int):
        self.s("Faulted", True)
        self.s("Fault_Code", int(code))
        self.hand_latch = False

    def step(self, dt: float, auto_req: bool, load: float = 1.0):
        mode = int(self.g("Mode"))
        if self.take("Cmd_Reset") and self.faulted:
            self.s("Faulted", False)
            self.s("Fault_Code", 0)
        if self.take("Cmd_Start") and mode == 1 and not self.faulted:
            self.hand_latch = True
        if self.take("Cmd_Stop"):
            self.hand_latch = False
        if mode != 1:
            self.hand_latch = False

        self.s("Auto_Request", bool(auto_req))
        run = (not self.faulted) and ((mode == 1 and self.hand_latch) or
                                      (mode == 2 and auto_req))
        if run and not self.running:
            self.s("Start_Count", int(self.g("Start_Count")) + 1)
        self.s("Running", run)

        target = clamp(float(self.g("Speed_SP")), 0.0, 60.0) if run else 0.0
        step = self.ramp * dt
        if self.speed < target:
            self.speed = min(target, self.speed + step)
        else:
            self.speed = max(target, self.speed - step)

        if self.speed > 0.5:
            fbk = self.speed + self.rng.gauss(0, 0.05)
            amps = self.fla * (0.25 + 0.65 * clamp(load, 0, 1.3)) * \
                (0.35 + 0.65 * self.speed / 60.0)
            amps *= 1 + self.rng.gauss(0, 0.015)
        else:
            fbk, amps = 0.0, 0.0
        self.s("Speed_Fbk", round(max(fbk, 0.0), 2))
        self.s("Current", round(max(amps, 0.0), 2))
        if run:
            self.s("Run_Hours", float(self.g("Run_Hours")) + dt / 3600.0)

    @property
    def speed_frac(self) -> float:
        return self.speed / 60.0


# --------------------------------------------------------------------------
# PI controller and temperature loop  (maps to UDT KCNF_TempLoop)
# --------------------------------------------------------------------------

class PI:
    def __init__(self, kp, ti, direct=False):
        self.kp, self.ti, self.direct = kp, ti, direct   # direct = cooling loop
        self.integ = 0.0
        self.out = 0.0

    def step(self, sp, pv, dt, enable=True):
        if not enable:
            self.integ = 0.0
            self.out = 0.0
            return 0.0
        e = (pv - sp) if self.direct else (sp - pv)
        raw = self.kp * (e + self.integ)
        # conditional integration anti-windup
        if not ((raw >= 100 and e > 0) or (raw <= 0 and e < 0)):
            self.integ += e * dt / self.ti
        self.out = clamp(self.kp * (e + self.integ), 0.0, 100.0)
        return self.out

    def preload(self, out):
        """Bumpless start at a known output."""
        self.integ = out / self.kp if self.kp else 0.0
        self.out = out


class TempLoop(Device):
    """Gas-fired heating loop: first-order thermal model + PI + flame status.

    Process: dT/dt = (T_ss - T) / tau,  T_ss = ambient + gain*Output - load_drop
    """
    UDT = "KCNF_TempLoop"

    def __init__(self, P, prefix, sp, gain, tau, load_drop, kp, ti,
                 ambient=70.0, rng=None):
        super().__init__(P, prefix)
        self.gain, self.tau, self.load_drop, self.amb = gain, tau, load_drop, ambient
        self.rng = rng or random.Random()
        self.pi = PI(kp, ti)
        self.T = sp
        # start warm and at steady output so the demo plant looks normal
        # preload at full-line load so a line start doesn't dip the temperature
        self.pi.preload(clamp((sp - ambient + load_drop) / gain, 0, 100))
        self.add("Temp_PV", "Float", sp, False, "degF", "Measured temperature")
        self.add("Temp_SP", "Float", sp, True, "degF", "Temperature setpoint")
        self.add("Output", "Float", round(self.pi.out, 1), False, "%", "Burner firing rate")
        self.add("Enable", "Boolean", True, True, "", "Burner enable (operator)")
        self.add("Flame_On", "Boolean", True, False, "", "Flame proven")
        self.add("Fault", "Boolean", False, False, "", "Flame failure lockout")
        self.add("Cmd_Reset", "Boolean", False, True, "", "Flame fault reset (momentary)")

    def fault(self, code=1):
        self.s("Fault", True)

    def step(self, dt, load_frac=0.0, permissive=True):
        if self.take("Cmd_Reset") and self.g("Fault"):
            self.s("Fault", False)
        fire = bool(self.g("Enable")) and permissive and not self.g("Fault")
        self.s("Flame_On", fire)
        out = self.pi.step(float(self.g("Temp_SP")), self.T, dt, enable=fire)
        t_ss = self.amb + self.gain * out - self.load_drop * load_frac
        self.T += (t_ss - self.T) * (1 - math.exp(-dt / self.tau))
        self.s("Temp_PV", round(self.T + self.rng.gauss(0, 0.3), 1))
        self.s("Output", round(out, 1))


# --------------------------------------------------------------------------
# Former  (maps to UDT KCNF_Former, which nests a KCNF_Motor)
# --------------------------------------------------------------------------

NUGGET_OZ = 0.60
FORMER_STATE = {0: "Stopped", 1: "Running", 2: "Starved", 3: "Faulted"}


class Former(Device):
    UDT = "KCNF_Former"
    HOPPER_LB = 200.0

    def __init__(self, P, prefix, rng):
        super().__init__(P, prefix)
        self.rng = rng
        self.motor = Motor(P, f"{prefix}/Motor", fla=14.0, critical=False, rng=rng)
        self.hopper_lb = self.HOPPER_LB * 0.7
        self.count_acc = 0.0
        self.starved = False
        self.rate = 0.0                     # nuggets/min, used by the line
        self.add("Strokes_SP", "Float", 30.0, True, "spm", "Stroke rate setpoint, 0-45")
        self.add("Strokes_PV", "Float", 0.0, False, "spm", "Actual stroke rate")
        self.add("Cavities", "Int32", 12, False, "", "Nuggets per stroke (mold plate)")
        self.add("Hopper_Level", "Float", 70.0, False, "%", "Meat hopper level")
        self.add("Portion_Weight", "Float", NUGGET_OZ, False, "oz", "Average nugget weight")
        self.add("Count_Total", "Int32", 0, False, "", "Nuggets formed (rolls over at 2^31)")
        self.add("State", "Int32", 0, False, "", "0 Stopped, 1 Running, 2 Starved, 3 Faulted")

    def step(self, dt, auto_req, feed_lb_min):
        self.motor.step(dt, auto_req, load=0.8)
        # hopper starvation with hysteresis
        lvl = 100 * self.hopper_lb / self.HOPPER_LB
        if lvl < 2:
            self.starved = True
        elif lvl > 10:
            self.starved = False

        sp = clamp(float(self.g("Strokes_SP")), 0, 45)
        msp = max(float(self.motor.g("Speed_SP")), 1.0)
        spm = sp * clamp(self.motor.speed / msp, 0, 1) if self.motor.running else 0.0
        producing = self.motor.running and not self.starved and spm > 0
        self.rate = spm * int(self.g("Cavities")) if producing else 0.0

        wt = NUGGET_OZ - (0.04 if lvl < 15 else 0.0) + self.rng.gauss(0, 0.008)
        use_lb = self.rate * wt / 16.0
        self.hopper_lb = clamp(self.hopper_lb + (feed_lb_min - use_lb) * dt / 60.0,
                               0, self.HOPPER_LB)
        self.count_acc += self.rate * dt / 60.0
        whole = int(self.count_acc)
        self.count_acc -= whole
        self.s("Count_Total", (int(self.g("Count_Total")) + whole) % 2**31)

        self.s("Strokes_PV", round(spm if producing else 0.0, 1))
        self.s("Hopper_Level", round(100 * self.hopper_lb / self.HOPPER_LB, 1))
        if producing:
            self.s("Portion_Weight", round(wt, 3))
        if self.motor.faulted:
            st = 3
        elif self.motor.running and self.starved:
            st = 2
        elif self.motor.running:
            st = 1
        else:
            st = 0
        self.s("State", st)


# --------------------------------------------------------------------------
# The plant
# --------------------------------------------------------------------------

LINE_STATE = {0: "Stopped", 1: "Running", 2: "Degraded", 3: "Down"}
PKG_STATE = {0: "Stopped", 1: "Running", 2: "Starved", 3: "Faulted"}
NOMINAL_NUGGETS_MIN = 4 * 30 * 12          # 1440 /min at design rate
NUGGETS_PER_BAG = 32.0 / NUGGET_OZ         # 2 lb bag


class Plant:
    START_STEP_S = 2.0       # line start sequencing delay between devices

    def __init__(self, seed=None):
        self.rng = random.Random(seed)
        P = self.P = PointTable()
        r = self.rng
        self.t = 0.0

        # ---- Sim control -------------------------------------------------
        P.add("Sim/Heartbeat", "Int32", 0, False, "", "Increments every scan")
        P.add("Sim/Sim_Time", "Double", 0.0, False, "s", "Simulated seconds since start")
        P.add("Sim/TimeScale", "Float", 1.0, True, "x", "Sim speed multiplier, 0.1-20")
        P.add("Sim/Fault_Target", "String", "", True, "", "Device path to fault, e.g. Line1/Former03/Motor")
        P.add("Sim/Fault_Code", "Int32", 1, True, "", "Motor fault code to inject (1-5)")
        P.add("Sim/Fault_Trigger", "Boolean", False, True, "", "Inject fault (momentary)")
        P.add("Sim/Fault_Status", "String", "", False, "", "Result of last injection")
        P.add("Sim/Fault_Targets", "String", "", False, "", "Comma list of valid fault targets")
        P.add("Sim/Random_Faults", "Boolean", False, True, "", "Enable random motor faults")
        P.add("Sim/Random_MTBF", "Float", 30.0, True, "min", "Mean time between random faults")

        # ---- Line ----------------------------------------------------------
        P.add("Line1/Cmd_Start", "Boolean", False, True, "", "Line start (momentary)")
        P.add("Line1/Cmd_Stop", "Boolean", False, True, "", "Line stop (momentary)")
        P.add("Line1/Run_Request", "Boolean", True, False, "", "Line start latched")
        P.add("Line1/State", "Int32", 0, False, "", "0 Stopped, 1 Running, 2 Degraded, 3 Down")
        P.add("Line1/Nuggets_Per_Min", "Float", 0.0, False, "1/min", "Total former output")
        P.add("Line1/Lbs_Per_Hour", "Float", 0.0, False, "lb/h", "Line throughput")
        self.run_req = True
        self.run_since = 0.0

        # ---- Grinder -------------------------------------------------------
        self.grinder = Motor(P, "Line1/Grinder/Motor", fla=40.0, rng=r)
        P.add("Line1/Grinder/Feed_Rate", "Float", 0.0, False, "lb/min", "Ground meat to formers")
        P.add("Line1/Grinder/Outlet_Temp", "Float", 35.5, False, "degF", "Ground meat temperature")
        self.grind_temp = 35.5
        self.grinder_on = True

        # ---- Formers -------------------------------------------------------
        self.formers = [Former(P, f"Line1/Former{i:02d}", r) for i in range(1, 5)]

        # ---- Breader -------------------------------------------------------
        self.breader = Motor(P, "Line1/Breader/Motor", fla=8.0, critical=True, rng=r)
        P.add("Line1/Breader/Breading_Level", "Float", 85.0, False, "%", "Breading hopper level")
        P.add("Line1/Breader/Cmd_Refill", "Boolean", False, True, "", "Refill breading (momentary)")
        P.add("Line1/Breader/Auto_Refill", "Boolean", True, True, "",
              "Sim helper: crew refills at 10% (turn off to demo the low-level alarm)")
        self.breading = 85.0

        # ---- Fryer ---------------------------------------------------------
        self.fryer_conv = Motor(P, "Line1/Fryer/Conveyor", fla=6.0, speed_sp=45.0,
                                critical=True, rng=r)
        # K=4 degF/%, tau=300 s; lambda tuning (lambda=60 s): Kp=1.25, Ti=300
        self.fryer = TempLoop(P, "Line1/Fryer/Burner", sp=375.0, gain=4.0, tau=300,
                              load_drop=40.0, kp=1.25, ti=300, rng=r)
        P.add("Line1/Fryer/Oil_Level", "Float", 92.0, False, "%", "Fryer oil level")
        P.add("Line1/Fryer/Oil_Makeup", "Boolean", False, False, "", "Oil makeup valve open")
        self.oil = 92.0

        # ---- Oven ----------------------------------------------------------
        self.oven_belt = Motor(P, "Line1/Oven/Belt", fla=6.0, speed_sp=45.0,
                               critical=True, rng=r)
        self.oven_exh = Motor(P, "Line1/Oven/Exhaust_Fan", fla=18.0, critical=True, rng=r)
        self.oven_exh.speed = 60.0
        P.v["Line1/Oven/Exhaust_Fan/Running"] = True
        # K=4.5 degF/%, tau=240 s; lambda=60 s: Kp=0.889, Ti=240
        self.zone1 = TempLoop(P, "Line1/Oven/Zone1", sp=400.0, gain=4.5, tau=240,
                              load_drop=20.0, kp=0.889, ti=240, rng=r)
        self.zone2 = TempLoop(P, "Line1/Oven/Zone2", sp=425.0, gain=4.5, tau=240,
                              load_drop=15.0, kp=0.889, ti=240, rng=r)
        P.add("Line1/Oven/Product_Core_Temp", "Float", 178.0, False, "degF",
              "Product core temp at oven exit (food safety >= 165)")
        P.add("Line1/Oven/Product_Present", "Boolean", False, False, "", "Product on oven belt")
        self.core = 178.0

        # ---- Spiral freezer ------------------------------------------------
        self.spiral_belt = Motor(P, "Line1/Spiral/Belt", fla=10.0, speed_sp=45.0,
                                 critical=True, rng=r)
        self.spiral_fans = [Motor(P, f"Line1/Spiral/Fan{i:02d}", fla=20.0, rng=r)
                            for i in (1, 2)]
        P.add("Line1/Spiral/Air_Temp_PV", "Float", -20.0, False, "degF", "Freezer air temperature")
        P.add("Line1/Spiral/Air_Temp_SP", "Float", -20.0, True, "degF", "Freezer air setpoint")
        P.add("Line1/Spiral/Refrig_Valve", "Float", 50.0, False, "%", "Refrigerant valve position")
        P.add("Line1/Spiral/Product_Exit_Temp", "Float", -5.0, False, "degF",
              "Product temp at freezer exit (target <= 10)")
        # K=-0.75 degF/% (cooling), tau=400 s; lambda=150: Kp=3.56, Ti=400
        self.spiral_pi = PI(3.56, 400, direct=True)
        self.spiral_pi.preload(clamp((40 + 20) / 0.75, 0, 100))
        self.air = -20.0
        self.exit_t = -5.0

        # ---- Packaging -----------------------------------------------------
        self.bagger = Motor(P, "Line1/Packaging/Bagger", fla=5.0, critical=True, rng=r)
        P.add("Line1/Packaging/State", "Int32", 0, False, "", "0 Stopped, 1 Running, 2 Starved, 3 Faulted")
        P.add("Line1/Packaging/Bags_Per_Min", "Float", 0.0, False, "bpm", "Bag rate, 1-min average")
        P.add("Line1/Packaging/Ideal_Rate", "Float", 30.0, False, "bpm", "Ideal rate for OEE")
        P.add("Line1/Packaging/Total_Count", "Int32", 0, False, "", "Bags checked")
        P.add("Line1/Packaging/Good_Count", "Int32", 0, False, "", "Bags accepted")
        P.add("Line1/Packaging/Reject_Count", "Int32", 0, False, "", "Bags rejected")
        P.add("Line1/Packaging/Checkweigher/Last_Weight", "Float", 32.4, False, "oz", "Last bag weight")
        P.add("Line1/Packaging/Checkweigher/Target_Weight", "Float", 32.0, True, "oz",
              "Label weight; bags below are rejected")
        self.buffer = 0.0
        self.bag_timer = 0.0
        self.starve_timer = 0.0
        self.bag_times: list[float] = []

        # ---- Lift station --------------------------------------------------
        L = "Utilities/LiftStation"
        self.pumps = [Motor(P, f"{L}/Pump{i:02d}", fla=25.0, rng=r) for i in (1, 2)]
        P.add(f"{L}/Level", "Float", 4.0, False, "ft", "Wet well level")
        P.add(f"{L}/Inflow", "Float", 0.0, False, "gpm", "Estimated inflow")
        P.add(f"{L}/Discharge_Flow", "Float", 0.0, False, "gpm", "Total pumped flow")
        P.add(f"{L}/High_Level_Float", "Boolean", False, False, "", "High level float (10.5 ft)")
        P.add(f"{L}/Lead_Pump", "Int32", 1, True, "", "Lead pump, 1 or 2")
        P.add(f"{L}/Auto_Alternate", "Boolean", True, True, "", "Swap lead pump each cycle")
        P.add(f"{L}/Start_Level", "Float", 6.0, True, "ft", "Lead pump start level")
        P.add(f"{L}/Lag_Start_Level", "Float", 8.0, True, "ft", "Lag pump start level")
        P.add(f"{L}/Stop_Level", "Float", 2.0, True, "ft", "All pumps stop level")
        self.L = L
        self.level = 4.0
        self.lead_call = False
        self.lag_call = False
        self.inflow_walk = 0.0

        # ---- fault registry ------------------------------------------------
        self.motors: dict[str, Motor] = {
            m.pre: m for m in [self.grinder, *[f.motor for f in self.formers],
                               self.breader, self.fryer_conv, self.oven_belt,
                               self.oven_exh, self.spiral_belt, *self.spiral_fans,
                               self.bagger, *self.pumps]}
        self.loops: dict[str, TempLoop] = {
            l.pre: l for l in (self.fryer, self.zone1, self.zone2)}
        P.v["Sim/Fault_Targets"] = ",".join(list(self.motors) + list(self.loops))

        # start order for line sequencing (downstream first)
        # (oven exhaust fan is not sequenced: it runs whenever a burner is enabled)
        self.sequence = [self.bagger, *self.spiral_fans, self.spiral_belt,
                         self.oven_belt, self.fryer_conv,
                         self.breader, self.grinder, *[f.motor for f in self.formers]]

    # ------------------------------------------------------------------
    def inject_fault(self, target: str, code: int) -> str:
        target = target.strip().strip("/")
        if target in self.motors:
            code = int(code) if 1 <= int(code) <= 5 else 1
            self.motors[target].fault(code)
            return f"OK: {target} faulted ({FAULT_TEXT[code]})"
        if target in self.loops:
            self.loops[target].fault()
            return f"OK: {target} flame failure"
        return f"ERR: unknown target '{target}'"

    def _auto(self, motor: Motor) -> bool:
        """Sequenced auto request for a line motor."""
        if not self.run_req:
            return False
        idx = self.sequence.index(motor)
        return (self.t - self.run_since) >= idx * self.START_STEP_S

    # ------------------------------------------------------------------
    def step(self, dt_real: float):
        P, v, r = self.P, self.P.v, self.rng
        scale = clamp(float(v["Sim/TimeScale"]), 0.1, 20.0)
        dt = dt_real * scale
        self.t += dt
        v["Sim/Sim_Time"] = self.t
        v["Sim/Heartbeat"] = (int(v["Sim/Heartbeat"]) + 1) % 2**31

        # ---- fault injection ---------------------------------------------
        if v["Sim/Fault_Trigger"]:
            v["Sim/Fault_Trigger"] = False
            v["Sim/Fault_Status"] = self.inject_fault(str(v["Sim/Fault_Target"]),
                                                     int(v["Sim/Fault_Code"]))
        if v["Sim/Random_Faults"] and self.run_req:
            mtbf_s = max(float(v["Sim/Random_MTBF"]), 0.5) * 60
            if r.random() < dt / mtbf_s:
                running = [m for m in self.motors.values() if m.running]
                if running:
                    m = r.choice(running)
                    code = r.choice([1, 1, 2, 4])
                    m.fault(code)
                    v["Sim/Fault_Status"] = f"RANDOM: {m.pre} faulted ({FAULT_TEXT[code]})"

        # ---- line commands ------------------------------------------------
        if v["Line1/Cmd_Start"]:
            v["Line1/Cmd_Start"] = False
            if not self.run_req:
                self.run_req = True
                self.run_since = self.t
        if v["Line1/Cmd_Stop"]:
            v["Line1/Cmd_Stop"] = False
            self.run_req = False
        v["Line1/Run_Request"] = self.run_req

        critical_ok = all(not m.faulted for m in self.motors.values() if m.critical)
        path_running = all(m.running for m in (self.breader, self.fryer_conv,
                                               self.oven_belt, self.spiral_belt,
                                               self.bagger))

        # ---- downstream conveyors (run to clear product even if Down) ------
        for m in (self.bagger, *self.spiral_fans, self.spiral_belt,
                  self.oven_belt, self.fryer_conv, self.breader):
            m.step(dt, self._auto(m), load=0.7)
        burners_wanted = bool(v["Line1/Oven/Zone1/Enable"] or v["Line1/Oven/Zone2/Enable"])
        self.oven_exh.step(dt, burners_wanted, load=0.8)

        # ---- grinder: hopper-level controlled, interlocked to the path ----
        avg_hopper = sum(f.hopper_lb for f in self.formers) / (4 * Former.HOPPER_LB) * 100
        if avg_hopper < 75:
            self.grinder_on = True
        elif avg_hopper > 95:
            self.grinder_on = False
        g_req = self._auto(self.grinder) and critical_ok and path_running and self.grinder_on
        self.grinder.step(dt, g_req, load=0.85)
        feed = 70.0 * self.grinder.speed_frac if self.grinder.running else 0.0
        v["Line1/Grinder/Feed_Rate"] = round(feed, 1)
        self.grind_temp = clamp(self.grind_temp + r.gauss(0, 0.02) * math.sqrt(dt)
                                + (35.5 - self.grind_temp) * 0.001 * dt, 32.0, 44.0)
        v["Line1/Grinder/Outlet_Temp"] = round(self.grind_temp, 2)

        # ---- formers -------------------------------------------------------
        for f in self.formers:
            f_req = self._auto(f.motor) and critical_ok and path_running
            share = feed / 4.0 if f.hopper_lb < Former.HOPPER_LB else 0.0
            f.step(dt, f_req, share)
        nug_min = sum(f.rate for f in self.formers)
        flow = nug_min / NOMINAL_NUGGETS_MIN         # 0..~1.5
        v["Line1/Nuggets_Per_Min"] = round(nug_min, 1)
        v["Line1/Lbs_Per_Hour"] = round(nug_min * NUGGET_OZ / 16 * 60, 0)

        # ---- breader -------------------------------------------------------
        bl = self.breading
        if v["Line1/Breader/Cmd_Refill"]:
            v["Line1/Breader/Cmd_Refill"] = False
            bl = 100.0
        if v["Line1/Breader/Auto_Refill"] and bl < 10.0:
            bl = 100.0
        if self.breader.running:
            bl -= flow * 100.0 / 2400.0 * dt          # ~40 min per hopper
        bl = self.breading = clamp(bl, 0, 100)
        v["Line1/Breader/Breading_Level"] = round(bl, 2)
        coat_ok = bl > 5

        # ---- fryer ---------------------------------------------------------
        self.fryer.step(dt, load_frac=flow)
        ol = self.oil
        ol -= flow * 0.004 * dt                        # absorption
        if ol < 85:
            v["Line1/Fryer/Oil_Makeup"] = True
        if ol > 95:
            v["Line1/Fryer/Oil_Makeup"] = False
        if v["Line1/Fryer/Oil_Makeup"]:
            ol += 0.05 * dt
        self.oil = clamp(ol, 0, 100)
        v["Line1/Fryer/Oil_Level"] = round(self.oil, 2)

        # ---- oven (burners interlocked to exhaust fan) ---------------------
        exh = self.oven_exh.running
        self.zone1.step(dt, load_frac=flow, permissive=exh)
        self.zone2.step(dt, load_frac=flow, permissive=exh)
        present = flow > 0.05 and self.oven_belt.running
        v["Line1/Oven/Product_Present"] = present
        if present:
            t_avg = (self.zone1.T + self.zone2.T) / 2
            belt_hz = max(self.oven_belt.speed, 5.0)
            dwell = (45.0 / belt_hz) ** 0.3
            fry_bonus = 0.05 * (self.fryer.T - 375.0)
            core_ss = 40.0 + 0.370 * (t_avg - 40.0) * dwell + fry_bonus
            self.core += (core_ss - self.core) * (1 - math.exp(-dt / 60.0))
        v["Line1/Oven/Product_Core_Temp"] = round(self.core + r.gauss(0, 0.2), 1)

        # ---- spiral freezer --------------------------------------------------
        fans = sum(1 for m in self.spiral_fans if m.running) / 2.0
        valve = self.spiral_pi.step(float(v["Line1/Spiral/Air_Temp_SP"]), self.air, dt)
        effect = 0.15 + 0.85 * fans                   # no air movement, little cooling
        air_ss = 40.0 - 0.75 * valve * effect + 10.0 * flow
        self.air += (air_ss - self.air) * (1 - math.exp(-dt / 400.0))
        v["Line1/Spiral/Air_Temp_PV"] = round(self.air + r.gauss(0, 0.15), 1)
        v["Line1/Spiral/Refrig_Valve"] = round(valve, 1)
        if present and self.spiral_belt.running:
            frac = 0.08 * (max(self.spiral_belt.speed, 5.0) / 45.0)
            exit_ss = self.air + (self.core - self.air) * frac
            self.exit_t += (exit_ss - self.exit_t) * (1 - math.exp(-dt / 90.0))
        v["Line1/Spiral/Product_Exit_Temp"] = round(self.exit_t, 1)

        # ---- packaging + checkweigher --------------------------------------
        if self.spiral_belt.running:
            self.buffer += nug_min * dt / 60.0
        self.buffer = min(self.buffer, NUGGETS_PER_BAG * 40)   # accumulation table
        ideal = float(v["Line1/Packaging/Ideal_Rate"])
        self.bag_timer += dt
        made = False
        if self.bagger.running and self.buffer >= NUGGETS_PER_BAG \
                and self.bag_timer >= 60.0 / ideal:
            self.buffer -= NUGGETS_PER_BAG
            self.bag_timer = 0.0
            made = True
            mean = 32.45 - (0.6 if not coat_ok else 0.0)
            wt = round(r.gauss(mean, 0.25), 2)
            v["Line1/Packaging/Checkweigher/Last_Weight"] = wt
            v["Line1/Packaging/Total_Count"] = (int(v["Line1/Packaging/Total_Count"]) + 1) % 2**31
            if wt >= float(v["Line1/Packaging/Checkweigher/Target_Weight"]):
                v["Line1/Packaging/Good_Count"] = (int(v["Line1/Packaging/Good_Count"]) + 1) % 2**31
            else:
                v["Line1/Packaging/Reject_Count"] = (int(v["Line1/Packaging/Reject_Count"]) + 1) % 2**31
            self.bag_times.append(self.t)
        self.bag_times = [t for t in self.bag_times if self.t - t <= 60.0]
        v["Line1/Packaging/Bags_Per_Min"] = round(len(self.bag_times) * 60.0 / min(60.0, max(self.t, 1.0)), 1)
        if made or not self.bagger.running:
            self.starve_timer = 0.0
        else:
            self.starve_timer += dt
        if self.bagger.faulted:
            pst = 3
        elif self.bagger.running and self.starve_timer > 10.0:
            pst = 2
        elif self.bagger.running:
            pst = 1
        else:
            pst = 0
        v["Line1/Packaging/State"] = pst

        # ---- line state ------------------------------------------------------
        if not self.run_req:
            ls = 0
        elif not critical_ok:
            ls = 3
        elif any(f.motor.faulted or f.starved for f in self.formers) or \
                self.grinder.faulted or any(m.faulted for m in self.spiral_fans):
            ls = 2
        else:
            ls = 1
        v["Line1/State"] = ls

        # ---- lift station ----------------------------------------------------
        self._lift_station(dt, flow)

    # ------------------------------------------------------------------
    def _lift_station(self, dt, flow):
        v, r, L = self.P.v, self.rng, self.L
        self.inflow_walk = clamp(self.inflow_walk + r.gauss(0, 3.0) * math.sqrt(dt)
                                 - 0.002 * self.inflow_walk * dt, -80, 200)
        inflow = max(0.0, 120 + 160 * min(flow, 1.2) + self.inflow_walk
                     + 40 * math.sin(self.t / 1800.0))
        lead_i = 0 if int(v[f"{L}/Lead_Pump"]) != 2 else 1
        lead, lag = self.pumps[lead_i], self.pumps[1 - lead_i]
        # if the lead pump is faulted, the lag pump takes the lead call
        if lead.faulted and not lag.faulted:
            lead, lag = lag, lead

        start = float(v[f"{L}/Start_Level"])
        lag_start = float(v[f"{L}/Lag_Start_Level"])
        stop = float(v[f"{L}/Stop_Level"])
        if self.level >= start:
            self.lead_call = True
        if self.level >= lag_start:
            self.lag_call = True
        if self.level <= stop:
            if self.lead_call and v[f"{L}/Auto_Alternate"]:
                v[f"{L}/Lead_Pump"] = 2 if lead_i == 0 else 1
            self.lead_call = False
            self.lag_call = False
        lead.step(dt, self.lead_call, load=0.9)
        lag.step(dt, self.lag_call, load=0.9)

        out = sum(400.0 * p.speed_frac for p in self.pumps if p.running)
        gal_per_ft = 376.0                       # 8 ft dia wet well
        self.level = clamp(self.level + (inflow - out) / gal_per_ft * dt / 60.0, 0, 12)
        v[f"{L}/Level"] = round(self.level + r.gauss(0, 0.01), 2)
        v[f"{L}/Inflow"] = round(inflow, 0)
        v[f"{L}/Discharge_Flow"] = round(out, 0)
        v[f"{L}/High_Level_Float"] = self.level >= 10.5
