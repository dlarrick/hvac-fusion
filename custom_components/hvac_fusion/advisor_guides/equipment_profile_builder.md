# HVAC Equipment Profile Builder (Advisor Skill)

## Goal
Research authoritative performance data for an HVAC producer series (heat pump / mini-split outdoor unit, boiler, or furnace), construct a strictly valid **v1 producer profile JSON** for `hvac-crossover` / `hvac-fusion`, install it locally if connected to Home Assistant MCP, and produce a clean Pull Request package for [`dlarrick/hvac-profiles`](https://github.com/dlarrick/hvac-profiles).

## Authoritative Endpoints & MCP Tools
- **When connected via Home Assistant MCP (`hvac_fusion` v0.3.1+):** Prefer the native read-only MCP tools (no external HTTP fetch required):
  - `hvac_fusion__get_profile_catalog(category?, query?)` — search remote, local custom, and bundled generic profiles.
  - `hvac_fusion__get_profile(profile_id="schema")` — fetch the ETag-cached v1 JSON Schema.
  - `hvac_fusion__get_profile(profile_id="<make>/<model>.json")` — inspect any remote, custom, or bundled profile JSON.
- **Pre-install / HTTPS fallback endpoints:**
  - **Existing profile index:** `https://dlarrick.github.io/hvac-profiles/v1/index.json`
  - **v1 JSON Schema:** `https://dlarrick.github.io/hvac-profiles/schema/v1/producer.schema.json`
  - **Contribution & physics reference:** `https://github.com/dlarrick/hvac-profiles/blob/main/CONTRIBUTING.md`

---

## Workflow

### 1. Identify Product Series & Check Existing Catalog
1. Confirm the **manufacturer** and **outdoor condenser / boiler / furnace model number**, and identify its **product series**.
   - **Series-level wildcard profiles are the expected default** (e.g., `MXZ-xCxxNAHZ2`, `xUxxMS2VHB`, `Alta`, `BMFTHW`). Because capacity (`nominal_btu`) is configured per-home in `hvac-fusion`, generalizing across sizes that share substantially similar normalized curves keeps the profile catalog compact and maintainable.
   - Only split out a specific tonnage/model when its normalized COP or `capacity_percentage` curve materially diverges from the rest of the series.
   - Ask a brief clarifying question if the series or fuel variant is ambiguous (e.g., hyper-heat vs. standard, single-zone vs. multi-zone, natural gas vs. propane).
2. Check the existing catalog via `hvac_fusion__get_profile_catalog` (or fetch `https://dlarrick.github.io/hvac-profiles/v1/index.json` if pre-install) to see whether an existing **series-level** profile already covers the user's exact model (for example, `MXZ-3C30NAHZ2` is covered by `mitsubishi/mxz_xcxxnahz2`). If it does, point the user to that existing profile instead of creating a duplicate (unless they are fixing a curve error).

### 2. Fetch the Live v1 JSON Schema
Call `hvac_fusion__get_profile(profile_id="schema")` (or fetch `https://dlarrick.github.io/hvac-profiles/schema/v1/producer.schema.json` if pre-install) and treat it as the strict contract:
- Every schema branch sets `"additionalProperties": false`.
- **Never include installation-specific fields** (`nominal_btu`, `nominal_heating_btu`, `primary_flow_gpm`, `has_outdoor_reset`, `refrigerant`, `max_ports`, `reset_mode`). Those belong in per-home `hvac-fusion` configuration.

### 3. Gather Authoritative Performance Data
Prefer primary engineering data over marketing brochures:
1. **NEEP Cold Climate Air Source Heat Pump (ccASHP) List** — usually the cleanest source for inverter heat pumps (lists Max and Min capacity + COP at 47°F, 17°F, 5°F, and minimum operating temperature). *Search tip:* Because `ashp.neep.org/#!/` is a client-side SPA not directly indexable by web search, prompt the homeowner to paste a NEEP table/screenshot or upload the full submittal PDF whenever cold-end Min/Max rows are missing.
2. **Manufacturer Engineering Submittals / Extended Capacity Tables** — use **70°F** (or 68°F / 20°C) indoor return air columns. When searching submittals via web search, query explicitly for **Rated** (intermediate `part_load_cop`) and **Maximum** (`full_load_cop`) BTU/hr plus **Power Input (W)**. For multi-zone ODUs that publish **Ducted / Mixed / Non-Ducted** columns, default to **Non-Ducted** unless the series is ducted-only.
3. **AHRI Certificates / Spec Sheets** — reliable for boiler/furnace `rated_afue`, `turndown_ratio`, and baseline 47°F/17°F heat pump ratings.

Never fabricate missing curve points. If a datasheet gives power input (kW) and heating output (BTU/hr), compute $\text{COP} = \frac{\text{BTU/hr}}{\text{kW} \times 3412.14}$.

### 4. Apply Domain Physics Rules (Common Pitfalls)

#### `inverter_heat_pump`
- **`full_load_cop` (required):** COP at **maximum** heating capacity for each outdoor temperature (NEEP **Max** row). Do **not** enter rated/part-load COP here. Note that a slight COP dip around **`17°F`** (peak frost/defrost humidity band) relative to drier `5°F`/`-13°F` points is physically normal on NEEP/AHRI ratings—do not artificially smooth it away, while noting whether cold-end submittal points (`-13°F`) are steady-state dry-coil vs. defrost-inclusive.
- **`part_load_cop` (optional, strongly recommended):** COP at **minimum** or steady-state intermediate modulation (NEEP **Min** row or submittal **Rated** row). Must be `>= full_load_cop` at shared outdoor temperatures. If the manufacturer publishes only a single maximum-capacity curve, omit `part_load_cop` rather than duplicating `full_load_cop`. `part_load_cop` may legally span a narrower temperature range than `full_load_cop` when cold-end min-load specs are unpublished (`hvac-crossover` flat-extrapolates `part_load_cop` below its lowest key, while high cold-weather load fractions blend toward `full_load_cop`).
- **`capacity_percentage` (required):** Maximum available heating capacity at each outdoor temperature as a **100-based percentage** of 47°F rated heating capacity (`hvac-crossover` computes `max_capacity_at(T) = nominal_btu × capacity_percentage(T) / 100`):
  $$\text{capacity\_percentage}(T) = \frac{\text{Max Heating BTU/hr at } T}{\text{Rated Heating BTU/hr at } 47^\circ\text{F}} \times 100$$
  Use `100.0` at `47°F` when normalizing to rated capacity (matching existing catalog profiles), or `> 100.0` (up to `150.0`) only when sustained inverter overdrive above `47°F` rated BTU is explicitly documented; always divide cold-end points (`17°F`, `5°F`, `-13°F`) by `47°F` rated BTU (allowed range `5.0`–`150.0`, max value `>= 50.0`).
- **Temperature keys:** String numbers in **°F** within `[-50, 80]°F` (with at least one mild point `>= 30°F`, e.g., `"47"`, `"17"`, `"5"`, `"-13"`), no duplicate numeric keys (e.g., `"47"` and `"47.0"`), and every curve temperature key must be `>= min_operational_temp_f`.

#### Boilers & Furnaces (`modulating_boiler`, `atmospheric_boiler`, `steam_boiler`, `furnace`)
- **`rated_afue` (required):** Decimal between `0.50` and `1.00` (e.g., `0.95` for 95% AFUE, not `95`).
- **`fuel_type` (optional):** `"natural_gas"`, `"propane"`, or `"oil"`. For field-convertible NG/LP boilers, omit `fuel_type` so per-home configuration controls fuel selection (or set `"natural_gas"` if the profile is fuel-specific).
- **`turndown_ratio` (`modulating_boiler` only):** Numeric ratio `1.0`–`30.0` (e.g., `10.0` for 10:1). If `turndown_ratio` varies moderately across sizes within a series, use the conservative lower bound (split out a separate model only if materially divergent).

### 5. Self-Validate, Install Locally & Prepare Community PR
1. Verify all JSON Schema constraints and physics rules above before outputting or saving.
2. Pick a lowercase series slug `<manufacturer_slug>/<series_or_model_slug>` where each segment matches `^[a-z0-9][a-z0-9_-]*$` (e.g., `mitsubishi/mxz_smxxnamhz` for a shared series, or `burnham/alta`).
3. **Local Install (if HA MCP is connected):** If `hvac_fusion__save_custom_profile` is available, ask the user for confirmation and save the profile locally so they can select it immediately in HVAC Fusion.
4. **Community Contribution:** Present:
   - Target repository path: `producers/<manufacturer_slug>/<series_or_model_slug>.json`
   - Complete formatted JSON (2-space indent)
   - Source citation(s) (NEEP ID / AHRI reference / submittal document name + URL) and a brief note that contributions to `hvac-profiles` are licensed under **CC BY-SA 4.0**.

### 6. Custom-to-Upstream Profile Lifecycle Check (HA MCP)
When inspecting an existing installation via `hvac_fusion__get_diagnostic_snapshot`, review `custom_profiles` (metadata only—use `hvac_fusion__get_profile` to inspect the full local or remote curve JSON):
- **Matching upstream profile published (`matching_remote_profile_id` is non-null, already includes `.json`):** Fetch the published upstream profile via `hvac_fusion__get_profile(profile_id=matching_remote_profile_id)` (or HTTPS `https://dlarrick.github.io/hvac-profiles/v1/producers/<matching_remote_profile_id>`), compare it against the local copy (`hvac_fusion__get_profile(profile_id=profile_id)`), and ask whether the user wants to switch referencing producers (`in_use_by_producers`) to the upstream profile via `hvac_fusion__update_calibration` and/or remove the local copy via `hvac_fusion__delete_custom_profile`.
- **Unused local copy (`in_use_by_producers` is empty):** Offer to delete it via `hvac_fusion__delete_custom_profile` (after user confirmation).
- **Unshared local profile (`matching_remote_profile_id` is null):** Offer to format it as a community PR to `dlarrick/hvac-profiles`.
