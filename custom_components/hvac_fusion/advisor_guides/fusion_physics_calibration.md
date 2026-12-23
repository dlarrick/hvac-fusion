# HVAC Fusion Metered Physics Calibration (Advisor Skill)

## Goal
Calibrate `hvac_fusion`'s per-space thermal model (`envelope_score`, `load_factor`, `thermal_mass`) against observed Home Assistant utility meters and Recorder state transitions so crossover economics, cost/savings baselines, and modeled warm-up recovery rates reflect reality.

Best run after **1–2+ weeks of representative heating/cooling data** (ideally including cold, low-solar periods).

---

## Model Equations (How `hvac_fusion` Uses These Parameters)
Understanding the exact separation of roles prevents parameter cross-talk:

1. **Instantaneous Net Mechanical Heating Load (BTU/hr):**
   $$\text{gross\_loss} = \text{ua\_factor}(\text{envelope\_score}) \times \text{floor\_area\_sqft} \times \frac{\text{ceiling\_height\_ft}}{9.0} \times (T_{\text{in}} - T_{\text{out}}) \times \text{load\_factor}$$
   $$\text{net\_heat\_loss} = \max\left(0,\ \text{gross\_loss} - 1.0 \times \text{floor\_area\_sqft}\right)$$
   - `envelope_score` (`1.0`–`10.0`, supports fine decimals like `4.25`) scales UA (`1 → 0.70`, `3 → 0.42`, `5 → 0.26`, `7 → 0.16`, `9 → 0.09`, `10 → 0.06` BTU/(hr·°F·sqft)) **without** changing thermal capacitance.
   - `1.0 BTU/(hr·sqft)` represents fixed baseline internal gains (appliances, lighting, occupants).
2. **Thermal Capacitance (BTU/°F):**
   $$\text{thermal\_capacitance} = \text{volume\_cuft} \times 0.018 \times \text{mass\_multiplier}(\text{thermal\_mass}) \times \max(1.0,\ \text{load\_factor})$$
   - `mass_multiplier` by `thermal_mass` (`1.0–5.0`, supports decimals with piecewise-linear interpolation between anchors): `1 → 6`, `2 → 10`, `3 → 14`, `4 → 28`, `5 → 48`.
   - `thermal_mass` changes coast-down and warm-up speed **without** changing steady-state BTU/hr.
   - **`load_factor` (`0.2`–`3.0`, default `1.0`)** scales gross heat loss; when `> 1.0` it **also** scales thermal capacitance upward (modeling a lower floor losing heat into and warming an open stairwell/foyer), while `< 1.0` reduces loss for sheltered upper/interior zones without shrinking their own structural mass.
3. **Modeled Recovery Rate (`modeled_recovery_rates` in snapshot):**
   $$\text{rate\_f\_per\_hr} = \frac{Q_{\text{emitter}} - \text{net\_heat\_loss}}{\text{thermal\_capacitance}}$$

---

## Workflow

### 1. Baseline Snapshot, Backup & Short Home Interview
1. Call `hvac_fusion__get_diagnostic_snapshot`, `repairs__get_issues`, and `hvac_fusion__export_config_backup`.
2. **Interview, don't guess (check prior notes first):** Read `calibration_notes` in the snapshot (and the House Almanac if `hvac_butler` is installed) so you don't re-ask facts already recorded. Then briefly ask the homeowner about physical context Home Assistant cannot see:
   - **Envelope & layout quirks:** Open stairwells or cathedral foyers (stack effect), uninsulated basements/crawlspaces or sloped-roof attics, unusually drafty additions/corner rooms, heavy south/west solar glazing, or sheltered interior rooms buffered by heated spaces.
   - **Unmetered heat sources & window anomalies:** Any woodstove, fireplace, space heaters, or unusual periods (vacations, outages) during the dates you plan to analyze so those windows can be excluded.
   - **Utility meter scope:** Whether discovered meters isolate HVAC (e.g., circuit CTs) or share non-HVAC baseload (whole-home electric, or gas/propane/oil shared with domestic hot water, range, or dryer).
3. Exclude any dates/windows where outdoor or indoor sensors had active outages (`repairs__get_issues` or degraded synthesis) or exogenous heat loads reported above.
4. Discover metered energy sources via `energy__get_preferences` and `history__search_statistics` (gas/oil/propane meters, whole-home or HVAC circuit CTs, solar export, and `hvac_fusion`'s own cost/baseline sensors), then pull hourly/daily series via `history__get_history`.
5. Pull discrete state & attribute transitions (`hvac_action`, `active_producer`, `phase`, `in_recovery`, setpoints, `current_temperature`, `boiler_call_minutes`, `current_cop`) for clean cold nights and morning recoveries via `hvac_fusion__get_state_history` (note: HA's `history__get_history` only queries numeric Long-Term Statistics and cannot show discrete climate/emitter state transitions).

### 2. Three-Step Calibration Sequence
Calibrate in this order so steady-state loss is anchored before tuning thermal inertia:

#### Step A — Whole-House Steady-State Energy (`envelope_score`)
- Pick cold, overcast/nighttime multi-hour or multi-day windows where metered HVAC fuel/electric energy is cleanly attributable (subtracting non-HVAC baseload if using a whole-home meter).
- Convert metered fuel (therms/gal × estimated in-situ boiler efficiency) and heat-pump electricity (kWh × `3412.14` × effective COP) into delivered BTU, and compare against `hvac_fusion`'s modeled heat loss and cost baselines.
- Adjust `envelope_score` (using decimal precision such as `3.75` or `4.25`) so modeled whole-house steady-state energy matches metered delivery within ~10–15%.

#### Step B — Inter-Space Asymmetry (`load_factor`)
- Compare per-space heating duty cycles, active emitter runtimes, and holding loads from `hvac_fusion__get_state_history` alongside the physical layout & envelope quirks confirmed with the homeowner in Step 1.
- Never invent architectural explanations from telemetry alone—confirm with the homeowner before attributing an imbalance to stack effect or envelope differences. Where confirmed (for example, a ground floor losing heat up an open stairwell or over an uninsulated basement while upstairs coasts on rising heat), raise that space's `load_factor` (typically `1.15`–`1.40`) and optionally reduce sheltered upper/interior zones (`0.75`–`0.95`) while preserving whole-house total BTU balance.

#### Step C — Coast-Down & Warm-Up Slopes (`thermal_mass`)
- Identify clean overnight idle coast-down windows (`hvac_action: idle` or `off`, stable outdoor temp) and clean morning warm-up ramps from `hvac_fusion__get_state_history`.
- Compare observed warm-up slopes (`°F/hr`) against `modeled_recovery_rates` (`rate_f_per_hr`) in the snapshot (and verify coast-down time constant $\tau \approx \text{thermal\_capacitance} / (\text{UA}_{\text{space}} \times \text{load\_factor})$, where $\text{UA}_{\text{space}} = \text{ua\_factor}(\text{envelope\_score}) \times \text{floor\_area\_sqft} \times (\text{ceiling\_height\_ft} / 9.0)$ in `BTU/(hr·°F)`).
- Because steady-state UA is already anchored by Steps A–B, adjust `thermal_mass` (`1.0–5.0`, using decimal precision such as `3.5` when needed) until modeled recovery and coast-down speeds align with observation.
- If a modulating boiler's modeled recovery rate still diverges sharply on a single zone, revisit `hydronic_elements` / `design_gpm` or `demand_ramp_*` (see `fusion_commissioning_and_sensors`).

### 3. Confirm, Apply & Record Provenance
1. Present a concise before/after table showing the empirical evidence (dates analyzed, metered vs. modeled BTU/cost, observed vs. modeled `°F/hr` slopes) and ask for confirmation.
2. Apply approved updates via `hvac_fusion__update_calibration` with a dated, factual `note` summarizing the evidence (stored in `calibration_notes`).
3. Let the homeowner know they can revert anytime using the exported backup via `hvac_fusion__restore_config_backup`.
