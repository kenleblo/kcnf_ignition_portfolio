# Ken's Chicken Nugget Factory — Plant Simulator

An OPC UA server that pretends to be a chicken nugget line, so an Ignition
Perspective project has a live plant to talk to. No PLC required.

```
Grinder → Formers 01-04 → Breader → Fryer → Oven (Zone 1, Zone 2) → Spiral Freezer → Bagger/Checkweigher
Utilities: wastewater lift station (2 pumps, lead/lag, alternating)
```

305 points (105 writable), served at `opc.tcp://<host>:4840/kcnf/`, namespace `urn:kcnf:sim`.

## Run it

**Whole stack (Ignition + Postgres + sim):**
```bash
cp .env.example .env        # add your Maker license key + activation token
docker compose up -d
```

**Just the simulator:**
```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m sim -v            # --port 4840 --scan 0.5 --seed 42 --host 0.0.0.0
```

**Tests (no OPC library needed):** `python tests_scenarios.py`

**Point list:** `python -m sim.export_points points.csv`

## Connect Ignition

Gateway → Connections → OPC → **Create OPC UA connection**

| Setting | Value |
|---|---|
| Name | `KCNF_Sim` (the UDTs assume this name) |
| Endpoint URL | `opc.tcp://sim:4840/kcnf/` (compose) or `opc.tcp://localhost:4840/kcnf/` |
| Security policy | None |
| Authentication | Anonymous |

If the connection faults with the server advertising `0.0.0.0`, set the
connection's **Host Override** to `sim` (or `localhost`), or start the sim with
`--host <name>`.

**OPC item path format:** `nsu=urn:kcnf:sim;s=Line1/Former01/Motor/Running`.
Browse one tag in the Designer's OPC browser first to confirm the exact form your gateway shows.

## How the plant behaves

- **Line start/stop:** `Line1/Cmd_Start` / `Cmd_Stop` (momentary). Start is sequenced downstream-first, 2 s apart
  (bagger → spiral fans → spiral belt → oven belt → fryer conveyor → breader → grinder → formers).
  The sim autostarts the line on boot.
- **Line state:** 0 Stopped, 1 Running, 2 Degraded (a former, the grinder, or a spiral fan is down/starved),
  3 Down (a critical-path motor is faulted: breader, fryer conveyor, oven belt, oven exhaust, spiral belt, bagger).
  When Down, the grinder and formers are interlocked off; downstream conveyors keep running to clear product.
- **Motors:** `Mode` 0 Off / 1 Hand / 2 Auto. In Hand, use `Cmd_Start` / `Cmd_Stop`. `Cmd_Reset` clears a fault.
- **Grinder:** runs on hopper level (on below 75 % average, off above 95 %), so it cycles on its own.
- **Formers:** stroke rate × 12 cavities. A hopper below 2 % starves the former (resumes above 10 %).
- **Temperature loops** (fryer, oven zones): first-order process + PI, tuned by lambda method. `Enable`
  is the operator burner switch. Flame failure latches `Fault` until `Cmd_Reset`. Oven burners need the exhaust fan.
- **Food-safety cause and effect:** oven core temp depends on zone temps, belt speed, and fryer temp.
  At the default 45 Hz, core temp is about 178 °F. At 60 Hz it's about 166 °F (marginal). A zone flame failure drops it below 165 °F in about 2 minutes.
- **Breader:** a hopper lasts about 40 min. `Auto_Refill` (default on) has a "crew member" refill it at 10 %.
  Turn it off to demo the low-level alarm. An empty breader makes bags light, so rejects climb.
- **Packaging:** ideal 30 bpm, line typically makes about 27 bpm (performance ≈ 90 %). Bags below
  `Target_Weight` are rejected. `State` 2 (Starved) after 10 s without a bag.
- **Lift station:** lead pump starts at 6 ft, lag at 8 ft, both stop at 2 ft, lead alternates each cycle.
  A faulted lead pump hands its call to the lag pump. High float at 10.5 ft.

## Demo controls (`Sim/` folder)

| Point | Use |
|---|---|
| `Fault_Target` + `Fault_Code` + `Fault_Trigger` | Fault any motor or flame on cue. Targets are listed in `Fault_Targets`. Codes: 1 Overload, 2 Drive Fault, 3 E-Stop, 4 Jam, 5 Comm Loss |
| `Fault_Status` | Result of the last injection |
| `Random_Faults` / `Random_MTBF` | Random motor faults (MTBF in minutes) |
| `TimeScale` | 0.1–20× sim speed. Turn it up to watch the breader drain or the wet well cycle |
| `Heartbeat` | Increments each scan. Alarm on it going stale to detect a dead sim |

### Good demo scenarios
1. **Jam a former:** target `Line1/Former03/Motor`, code 4 → line Degraded, throughput drops 25 %.
2. **Lose a burner:** target `Line1/Oven/Zone1` → Zone 1 cools, core temp alarm goes critical.
3. **Greedy supervisor:** set `Line1/Oven/Belt/Speed_SP` to 60 → more product, core temp creeps to the edge.
4. **Stop the bagger:** target `Line1/Packaging/Bagger` → line Down, OEE availability takes the hit.
5. **Both pumps down:** fault Pump01 and Pump02 → high-level float in roughly 8–12 min (faster with TimeScale).
