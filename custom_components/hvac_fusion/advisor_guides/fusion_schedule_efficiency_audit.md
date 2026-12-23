# HVAC Fusion 7-Day Schedule & Efficiency Audit (Advisor Skill)

## Goal
Audit a home's 7-day native `schedule.*` presets and real-world dual-fuel cost performance, then propose—and upon confirmation apply—concrete schedule improvements grounded in heat-pump, boiler, and building-mass physics.

---

## Core Dual-Fuel & Hydronic Scheduling Principles

### 1. Inverter Heat Pump Part-Load vs. Full-Load COP Trap
- Inverter heat pumps operate at their highest **part-load COP** when holding a steady plateau (~20–35% load), but drop **15–30%** to **full-load COP** during hard setback recoveries (~85–100% load).
- In the **shoulder-season band** (where part-load COP beats fossil fuel, but full-load COP loses to fossil fuel):
  - **Avoid** single-step deep morning recoveries on the heat pump (forces full-load COP).
  - **Prefer** either letting the boiler handle a fast pull-up (then handing plateau maintenance to the heat pump), or stepping the heat-pump setpoint up gradually in small increments across a longer pre-warm window.

### 2. Setback Depth vs. Thermal Mass ($\tau$)
- Typical residential spaces have thermal time constants of ~30–50+ hours, so over a 6–8 hour night the average indoor temperature drops by only about **half** the setback depth—saving roughly **4–8% of daily envelope loss**.
- A 15–30% full-load HP recovery penalty or dry-efficiency boiler burst easily erases that thin overnight saving.
- **Rule of thumb:** Reserve deep setbacks for multi-day absences or spaces vacant most of the day. For routine nights, **shallow setbacks (`2–3°F`)** plus an **earlier evening coast-down (30–45 min before bed)** usually win on both cost and morning comfort.

### 3. The Symmetry Rule: Batch Boilers, Stagger Multi-Head ODUs
- **Modulating condensing boilers:** When only 1 light zone calls on primary-secondary piping, hot primary bypass pushes return water above condensing dew point (~130–135°F gas / ~120°F propane) and can trigger minimum-fire short-cycling. **Aligning morning recoveries of spaces that genuinely need heat within ~30–45 minutes** raises boiler efficiency—but never wake an isolated unoccupied room hours early just to piggyback (extra hours of heat loss cost far more than a few points of boiler efficiency).
- **Multi-head inverter ODUs:** The opposite applies.
  - **Stagger or step** shoulder-season morning ramps sharing the same ODU so the compressor stays in its high part-load COP regime instead of pinning at 100%.
  - **Prevent 03:00 single-head short-cycling:** If one small unoccupied room hits its overnight setback floor at 02:00–04:00, it wakes a large multi-head ODU to short-cycle below minimum modulation during the coldest, lowest-COP hours. Set unoccupied floors below the room's natural overnight free-decay trough so it sleeps until intended occupancy.

### 4. Non-Hermetic Spaces & Comfort Levers
- Open stairwells—and to a lesser degree uninsulated interior floors or antique passive convective floor registers—drive stack effect (lower floors carry extra load while upper floors receive rising heat), and passively conditioned/flanked interior rooms rely on adjacent spaces. Check neighbor impact before aggressively setting back a lower or flanking room.
- `hvac_fusion.rapid_recovery` (all-sources heating) is a deliberate **comfort** lever, not an efficiency tool—never rely on it in routine daily schedules.

---

## Workflow

### 1. Gather Schedules, Verify Wiring & Check Performance
1. Call `hvac_fusion__get_space_schedules` and `hvac_fusion__get_diagnostic_snapshot`.
2. **Verify schedule wiring & coverage:**
   - Confirm each Space has its intended schedule presets attached (e.g., occupied / unoccupied or intentional 24-hour presets) and isn't unexpectedly left in `manual` or missing a preset. Binding or adding schedule presets is GUI-only—if needed, call `hvac_fusion__get_ui_structure` to guide the homeowner to **Manage Schedule Presets**.
   - Check for blank schedules, missing weekdays, or unintended time gaps: **`hvac_fusion` turns a Space `off` during any unconfigured schedule gap**, so confirm with the homeowner whether any gap or `off` block is intentional rather than an accidental hole in 24-hour coverage. **Ignore empty future weekdays (`[]`) on `is_butler_owned` / `is_dynamic` rolling schedules**—audit 24-hour coverage on static baseline presets instead.
   - Respect every schedule's editability flags:
     - **`is_butler_owned`:** Read-only in `hvac_fusion` (managed dynamically by HVAC Butler; audit the homeowner's underlying baseline presets instead).
     - **`is_yaml` / `is_foreign` / `locked_for_editing`:** Read-only; flag any `is_foreign` (non-HVAC) schedule accidentally bound to a preset, and explain clearly if a schedule cannot be edited directly.
3. For a monthly value & savings review, combine `energy__get_preferences`, `history__get_history` (utility meters + `hvac_fusion` cost/savings baseline sensors), and `hvac_fusion__get_state_history` (actual recovery durations, overnight ODU short-cycling, boiler condensing states, cost-overhead reasons, and comfort-boost / manual-override patterns). **Important:** Measure true heating runtimes and overnight wakeups from `climate.*_space` `hvac_action == "heating"` crossed with `active_producer`—**not** producer sensor `state: "heating"`, which stays `"heating"` whenever a producer is mode-assigned even while spaces are idle.

### 2. Identify High-Leverage Opportunities
**Rely on evidence, not theory:** Ground every recommendation in this home's actual observed history (`history__get_history`, `hvac_fusion__get_state_history`, and the household's confirmed routine) rather than generic physics rules of thumb alone. Do not rewrite working schedule blocks unless observed data—or an explicit homeowner comfort/cost goal—shows a real issue; if history is sparse, label suggestions clearly as tentative hypotheses.

Check the 7-day blocks against the principles above and the household's real routine (ask briefly about wake/sleep/work-from-home patterns before guessing, and **distinguish continuous 24/7 daily presets from on-demand `Occupied`/`Unoccupied` presets** switched dynamically by occupancy or HVAC Butler before flagging edge transitions like a 05:00 start or midnight hold on an `Occupied` preset):
- Unoccupied rooms waking a multi-head ODU overnight,
- Simultaneous shoulder-season ramps colliding on a shared ODU,
- Deep overnight setbacks causing expensive full-load HP recoveries or missed morning comfort targets,
- Misaligned cold-weather boiler zones that wake within 45–60 min of each other and could cleanly batch,
- Evening blocks holding full comfort temperature right up to bedtime instead of starting a gentle 30–45 min coast-down,
- Monthly cost vs. fossil-fuel and pure-heat-pump counterfactual baselines (noting any persistent `comfort_overhead_cost_per_hr` / `cumulative_comfort_overhead_cost` and `dispatch_overhead_reason` values).

### 3. Confirm & Apply Schedule Edits
1. Present a concise before/after summary by space, preset, and weekday (citing the observed evidence and plain-English rationale) and ask for explicit approval.
2. Apply approved edits via `hvac_fusion__update_space_schedule` (omitted weekdays are preserved automatically; blocks must be non-overlapping with `from < to`, valid `hvac_mode`, and `45–90°F` setpoints with `heat_to <= cool_to`).
