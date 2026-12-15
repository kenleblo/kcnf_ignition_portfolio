"""Scenario tests for the KCNF process model. Run: python3 tests_scenarios.py"""
import sys; sys.path.insert(0, '.')
from sim.model import Plant

def run(p, secs, dt=0.5):
    for _ in range(int(secs / dt)): p.step(dt)

def fresh():
    p = Plant(seed=7); run(p, 1800); return p, p.P.v

ok = True
def check(name, cond, info=""):
    global ok; ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, info)

p, v = fresh()
check("steady: line running", v["Line1/State"] == 1)
check("steady: core temp 172-182", 172 < v["Line1/Oven/Product_Core_Temp"] < 182, v["Line1/Oven/Product_Core_Temp"])

# 1. former fault -> degraded, still producing
v["Sim/Fault_Target"] = "Line1/Former03/Motor"; v["Sim/Fault_Code"] = 4; v["Sim/Fault_Trigger"] = True
run(p, 5)
check("former fault: status", v["Sim/Fault_Status"].startswith("OK"), v["Sim/Fault_Status"])
check("former fault: state 3", v["Line1/Former03/State"] == 3)
check("former fault: line degraded", v["Line1/State"] == 2)
check("former fault: 3/4 rate", abs(v["Line1/Nuggets_Per_Min"] - 1080) < 1, v["Line1/Nuggets_Per_Min"])
v["Line1/Former03/Motor/Cmd_Reset"] = True; run(p, 5)
check("former reset: running again", v["Line1/Former03/State"] == 1 and v["Line1/State"] == 1)

# 2. bagger fault -> line down, formers interlocked off, packaging faulted
v["Sim/Fault_Target"] = "Line1/Packaging/Bagger"; v["Sim/Fault_Trigger"] = True; run(p, 5)
check("bagger fault: line down", v["Line1/State"] == 3)
check("bagger fault: formers stopped", v["Line1/Nuggets_Per_Min"] == 0)
check("bagger fault: pkg state 3", v["Line1/Packaging/State"] == 3)
v["Line1/Packaging/Bagger/Cmd_Reset"] = True; run(p, 60)
check("bagger reset: line recovers", v["Line1/State"] == 1 and v["Line1/Nuggets_Per_Min"] == 1440)

# 3. oven zone1 flame failure -> core temp falls below 165 eventually
v["Sim/Fault_Target"] = "Line1/Oven/Zone1"; v["Sim/Fault_Trigger"] = True
t_low = None
for i in range(int(1200 / 0.5)):
    p.step(0.5)
    if t_low is None and v["Line1/Oven/Product_Core_Temp"] < 165: t_low = i * 0.5
check("flame fail: flame off", v["Line1/Oven/Zone1/Flame_On"] is False)
check("flame fail: core < 165 within 20 min", t_low is not None, f"at {t_low} s" if t_low else v["Line1/Oven/Product_Core_Temp"])
v["Line1/Oven/Zone1/Cmd_Reset"] = True; run(p, 900)
check("flame reset: core recovers > 170", v["Line1/Oven/Product_Core_Temp"] > 170, v["Line1/Oven/Product_Core_Temp"])

# 4. exhaust fan fault -> both burners interlocked off + line down
v["Sim/Fault_Target"] = "Line1/Oven/Exhaust_Fan"; v["Sim/Fault_Trigger"] = True; run(p, 5)
check("exhaust fault: burners off", not v["Line1/Oven/Zone1/Flame_On"] and not v["Line1/Oven/Zone2/Flame_On"])
check("exhaust fault: line down", v["Line1/State"] == 3)
v["Line1/Oven/Exhaust_Fan/Cmd_Reset"] = True; run(p, 600)

# 5. speed the oven belt -> undercook risk
p, v = fresh()
v["Line1/Oven/Belt/Speed_SP"] = 60.0; run(p, 600)
check("belt 60 Hz: core drops to marginal 163-170", 163 < v["Line1/Oven/Product_Core_Temp"] < 170, v["Line1/Oven/Product_Core_Temp"])

# 6. hand mode
p, v = fresh()
m = "Line1/Spiral/Fan02"
v[f"{m}/Mode"] = 1; run(p, 1)
check("hand: drops out of auto", v[f"{m}/Running"] is False)
v[f"{m}/Cmd_Start"] = True; run(p, 5)
check("hand: start", v[f"{m}/Running"] is True and v[f"{m}/Cmd_Start"] is False)
v[f"{m}/Cmd_Stop"] = True; run(p, 1)
check("hand: stop", v[f"{m}/Running"] is False)
v[f"{m}/Mode"] = 0; v[f"{m}/Cmd_Start"] = True; run(p, 1)
check("off: start ignored", v[f"{m}/Running"] is False)
v[f"{m}/Mode"] = 2; run(p, 1)

# 7. line stop / start sequencing
v["Line1/Cmd_Stop"] = True; run(p, 5)
check("line stop: all line motors stopped (exhaust stays on)", not any(v[k] for k in v if k.startswith("Line1") and k.endswith("/Running") and "Exhaust" not in k) and v["Line1/Oven/Exhaust_Fan/Running"])
check("line stop: state 0", v["Line1/State"] == 0)
v["Line1/Cmd_Start"] = True; run(p, 1)
check("line start: bagger first", v["Line1/Packaging/Bagger/Running"] and not v["Line1/Former01/Motor/Running"])
run(p, 40)
check("line start: formers running after sequence", v["Line1/Former04/Motor/Running"])

# 8. lift station: lead pump fault -> lag takes the call
p, v = fresh(); L = "Utilities/LiftStation"
for k in ("Pump01", "Pump02"):
    v["Sim/Fault_Target"] = f"{L}/{k}"; v["Sim/Fault_Trigger"] = True; run(p, 1)
v[f"{L}/Pump02/Cmd_Reset"] = True
run(p, 1800)
check("lift: pump02 carries load with pump01 faulted", v[f"{L}/Pump02/Start_Count"] > 0 and v[f"{L}/Level"] < 10.5, v[f"{L}/Level"])
# both faulted -> high float
v["Sim/Fault_Target"] = f"{L}/Pump02"; v["Sim/Fault_Trigger"] = True
run(p, 3600)
check("lift: both pumps faulted -> high float", v[f"{L}/High_Level_Float"] is True, v[f"{L}/Level"])

# 9. breading runs out with auto refill off -> rejects climb
p, v = fresh(); v["Line1/Breader/Auto_Refill"] = False
r0 = v["Line1/Packaging/Reject_Count"]; run(p, 3000)
check("breading empty: rejects climb", v["Line1/Packaging/Reject_Count"] - r0 > 200, v["Line1/Packaging/Reject_Count"] - r0)

# 10. bad fault target
v["Sim/Fault_Target"] = "Line1/Nope"; v["Sim/Fault_Trigger"] = True; run(p, 1)
check("bad target: error text", v["Sim/Fault_Status"].startswith("ERR"))

# 11. random faults happen
p, v = fresh(); v["Sim/Random_Faults"] = True; v["Sim/Random_MTBF"] = 2.0; run(p, 600)
check("random faults fire", v["Sim/Fault_Status"].startswith("RANDOM"), v["Sim/Fault_Status"])

# 12. startup core temp minimum
p = Plant(seed=3); mn = 999
for _ in range(3600): p.step(0.5); mn = min(mn, p.P.v["Line1/Oven/Product_Core_Temp"])
check("startup: core never < 168", mn >= 168, mn)

print("\nALL PASS" if ok else "\nSOME FAILED"); sys.exit(0 if ok else 1)
