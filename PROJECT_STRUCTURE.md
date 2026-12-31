# HVAC Fusion - Project Structure & Architecture

**hvac-fusion** is a Home Assistant custom component integration (designed for HACS) that acts as the high-level brain for multi-source heating and cooling systems. It orchestrates physical mini-split and hydronic entities using the underlying calculation and arbitration engine from **hvac-crossover**.

---

## 1. Directory Structure

Every tracked file in the repository is organized as follows:

```text
hvac-fusion/
├── .github/
│   └── workflows/
│       ├── test.yml                  # GitHub Actions CI (pytest, frontend typecheck, bundle drift check)
│       └── validate.yml              # GitHub Actions CI (HACS Action & Home Assistant Hassfest validation)
├── .gitignore                        # Git ignore patterns
├── .pre-commit-config.yaml           # Pre-commit hook definitions (ruff formatting and linting)
├── CONFIGURATION.md                  # Full UI Configuration Reference (Config Flow & Options Flow)
├── LICENSE                           # Project license (MIT)
├── PROJECT_STRUCTURE.md              # Permanent architecture, layout, and onboarding map (updated every session)
├── README.md                         # Main repository documentation, feature overview, and setup guide
├── custom_components/
│   └── hvac_fusion/                  # Main Home Assistant integration package
│       ├── brand/                    # Brand assets (icon.png, logo.png, @2x versions)
│       │   ├── icon.png
│       │   ├── icon@2x.png
│       │   ├── logo.png
│       │   └── logo@2x.png
│       ├── frontend/                 # Compiled frontend distribution bundle
│       │   └── hvac-fusion-cards.js  # Production build of custom Lovelace cards
│       ├── translations/
│       │   └── en.json               # English UI translation strings (mirrors strings.json)
│       ├── advisor_guides/           # Bundled offline fallback Advisor guides
│       │   ├── equipment_profile_builder.md
│       │   ├── fusion_commissioning_and_sensors.md
│       │   ├── fusion_physics_calibration.md
│       │   └── schedule_efficiency_audit.md
│       ├── advisor_store.py          # Hosted + bundled Advisor guide loader (ETag + SHA-256)
│       ├── __init__.py               # HvacFusionManager: thin HA coordinator & lifecycle orchestration
│       ├── boiler_tracker.py         # Modulating boiler continuous call-duration timer & history bootstrap
│       ├── calibration_io.py         # Diagnostic snapshot, bounded calibration updates & version-gated backups
│       ├── climate.py                # HvacFusionSpaceClimate: virtual space climate entities (Tier 2/3)
│       ├── config_flow.py            # UI Setup & Options Flow (4-menu hub + collapsed Advanced calibration)
│       ├── const.py                  # Pure-Python domain constants, enums, configuration keys, and defaults
│       ├── cost_tracker.py           # Pure-Python capacity, recovery rates, continuous HDD/CDD & cost ledger
│       ├── diagnostics.py            # Standard HA Diagnostics download (provenance, synthesis, recovery rates)
│       ├── dispatcher.py             # HA actuation adapter: hydronic zones, mini-split cycling & compensation
│       ├── frontend_loader.py        # Uncached, version-fingerprinted Lovelace resource auto-loader
│       ├── history_io.py             # Scoped Recorder state-transition history reader for MCP advisor
│       ├── icons.json                # Custom icon mapping definitions
│       ├── llm.py                    # Native HA LLM / MCP tools (13 admin tools on LLM_API_HOME_ASSISTANT)
│       ├── manifest.json             # Home Assistant integration manifest & dependency pins
│       ├── profile_store.py          # Remote/custom producer profile catalog fetch, cache, save, delete & resolver
│       ├── profile_validator.py      # Pure-Python v1 producer profile schema & physics validator
│       ├── schedule_io.py            # Native 7-day schedule.* reader & guarded storage writer for MCP advisor
│       ├── sensor.py                 # Diagnostic & advisory sensors (crossover temp, COP, producer states)
│       ├── sensor_runtime.py         # HA adapter for outdoor failover/repairs & two-stage space temp synthesis
│       ├── sensor_synthesis.py       # Pure-Python two-stage (Sensors -> Room -> Space) temp synthesis engine
│       ├── services.py               # HA service registration (schedule lock, comfort boost, rapid recovery)
│       ├── services.yaml             # Service call schemas
│       ├── strings.json              # Source UI translation strings
│       ├── topology_builder.py       # Pure-Python config-to-SystemTopology builder & generic hydronic/boiler defaults
│       └── ui_structure.py           # Structured Options Flow UI tree generated from strings.json for MCP guidance
├── docs/
│   └── images/                       # Documentation screenshots and visual assets
│       ├── hvac_fusion_status_card.png
│       └── schedule_preset_card.png
├── frontend/                         # Lovelace custom dashboard card suite (TypeScript + Lit + Vite)
│   ├── .gitignore                    # Frontend build and dependency ignore patterns
│   ├── README.md                     # Frontend development, testing, and card configuration docs
│   ├── index.html                    # Vite local development dev harness
│   ├── package-lock.json             # NPM lockfile
│   ├── package.json                  # NPM dependencies and build scripts
│   ├── tsconfig.json                 # TypeScript compiler configuration
│   ├── vite.config.ts                # Vite build configuration (single IIFE bundle)
│   ├── tests/
│   │   └── schedule.test.ts          # Pure-TS schedule geometry, time & foreign-schedule invariant tests
│   └── src/
│       ├── index.ts                  # Bundle entry point & Lovelace custom card registration
│       ├── types.ts                  # TypeScript interfaces (HA entities, schedules, cards, presets)
│       ├── schedule-preset-card.ts   # custom:schedule-preset-card (7-day schedule grid editor)
│       ├── hvac-fusion-status-card.ts# custom:hvac-fusion-status-card (24h schedule, comfort bump, diagnostics)
│       ├── hvac-fusion-system-card.ts# custom:hvac-fusion-system-card (central plant crossover, costs, producers)
│       ├── components/
│       │   ├── card-editor.ts        # Visual card editor for custom:schedule-preset-card
│       │   ├── preset-dialog.ts      # Modal dialog for editing schedule timeblocks and setpoints
│       │   ├── shared-editor-styles.ts # Shared editor CSS & config-changed event dispatcher
│       │   ├── status-editor.ts      # Visual card editor for custom:hvac-fusion-status-card
│       │   └── system-editor.ts      # Visual card editor for custom:hvac-fusion-system-card
│       ├── services/
│       │   └── ha-schedule.ts        # WebSocket service abstraction for Home Assistant schedule entities
│       ├── styles/
│       │   └── shared-card-styles.ts # Shared expandable diagnostics drawer & pill CSS
│       └── utils/
│           ├── colors.ts             # Preset mode color scheme mapping
│           ├── schedule-geometry.ts  # Pure block carve/split/resize/copy & tooltip helpers
│           └── time.ts               # Time conversion, quantization, and formatting helpers
├── hacs.json                         # HACS integration metadata
├── pytest.ini                        # Pytest runner configuration
├── requirements-test.txt             # Test runner dependencies (pytest, pytest-homeassistant-custom-component)
└── tests/                            # Integration test suite
    ├── conftest.py                   # Pytest fixtures and environment setup
    ├── test_comfort_boost.py         # Space comfort boost, stacking, linear decay, and restart survival
    ├── test_config_flow.py           # Form navigation, validation, CRUD for producers/spaces/tariffs
    ├── test_cycling.py               # Setpoint clamping detection & hysteresis cycling
    ├── test_degree_days_and_schedule_cost.py # Continuous HDD/CDD, indoor DD, weather-baseline & schedule savings tests
    ├── test_llm_stage1.py            # Native LLM/MCP tools, Advisor guide ETag/SHA store & custom profile validation
    ├── test_llm_stage2.py            # Stage 2 MCP tools (diagnostics, history, schedules, calibration, backup) & Advanced UI
    ├── test_manager.py               # Manager lifecycle, topology generation, tariff sensors
    ├── test_problem_space_and_seams.py # Problem-space invariants, closed-loop compensation, runtime seams & MCP/service sync
    ├── test_profile_store.py         # Remote profile index fetch, cache hydration & path resolution
    ├── test_rapid_recovery_and_hydronics.py # Rapid all-sources recovery, boiler call-duration ramp, topology defaults
    ├── test_room_overrides.py        # Ephemeral room sensing overrides, standby rooms, implausible temp guard & reboot restore
    ├── test_sensor.py                # Diagnostic sensor state and attribute updates
    ├── test_sensor_synthesis.py      # Two-stage space temp synthesis, HA Area grouping, diagnostics & UI
    └── test_sensor_unavailable.py    # Graceful fallback on unavailable/unknown & outdoor sensor resilience
```

---

## 2. Core Integration Architecture

### A. Coordinator, Pure-Python Domain Modules & HA Runtime Adapters
[`HvacFusionManager`](custom_components/hvac_fusion/__init__.py) in [`__init__.py`](custom_components/hvac_fusion/__init__.py) is the thin Home Assistant lifecycle coordinator, delegating domain math and HA side effects to focused modules separated cleanly along the Home Assistant import boundary:

* **Pure-Python Domain Modules (zero `homeassistant` imports — extractable to a standalone library):**
  * [`const.py`](custom_components/hvac_fusion/const.py): Domain constants, enums (`TempSensorKind`, `OutdoorTempSource`, `OccupancySensorKind`, `EmitterConfigType`, `AdvisorGuideSource`, etc.), configuration keys, and defaults.
  * [`profile_validator.py`](custom_components/hvac_fusion/profile_validator.py): Pure-Python v1 producer profile schema & physics validator mirroring `hvac-profiles` CI rules.
  * [`topology_builder.py`](custom_components/hvac_fusion/topology_builder.py): Translates config dicts into `hvac-crossover`'s `SystemTopology` (producers, modulating boiler defaults, hydronic elements & GPM, and deterministic `{space_id}_{producer_id}_{idx}` emitter IDs) plus runtime lookup maps (`emitter_entity_map`, `emitter_types`, `emitter_zones`, `emitter_offsets`).
  * [`sensor_synthesis.py`](custom_components/hvac_fusion/sensor_synthesis.py): Two-stage (Sensors → Room → Space) temperature synthesis engine with implausible reading rejection (`[20, 130]°F`), explicit `standby` rooms, ephemeral two-pass room sensing overrides (`all`/`standby`/`coldest`/`occupied`/`unoccupied`/explicit `room_id`), symmetric `max_primary_overshoot_f` tapering, asymmetric off-emitter confidence intervals, and dual-scale occupancy weighting.
  * [`cost_tracker.py`](custom_components/hvac_fusion/cost_tracker.py): Emitter BTU capacity estimation, modeled per-space warm-up recovery rates (`estimate_space_recovery_rates`), continuous weather & UA-weighted/per-space indoor Heating/Cooling Degree Day integration (`DegreeDayTracker`), and hourly/cumulative cost, weather-baseline & schedule-savings ledger (`CostTracker`) operating on plain-Python telemetry inputs.
* **Home Assistant Runtime Adapters & MCP Surface:**
  * [`sensor_runtime.py`](custom_components/hvac_fusion/sensor_runtime.py): `SpaceAndOutdoorSensorRuntime` — resolves HA entity/device/area registries, filters out own `hvac_fusion` entities to prevent recursive feedback, runs outdoor temperature failover with TTL cache and HA repair issues, tracks emitter airflow transitions, and invokes `sensor_synthesis.py`.
  * [`dispatcher.py`](custom_components/hvac_fusion/dispatcher.py): Translates `DispatchPlan` directives into physical `climate.set_hvac_mode` / `climate.set_temperature` calls with closed-loop emitter sensor compensation (`T_emitter - T_comfort`, bounded by `max_comfort_boost_f`, quantized to `target_temp_step` with anti-chatter hysteresis, mini-split `off → on` unpurged-thermistor guard bypassed when explicitly configured with non-onboard `TempSensorKind`, and fail-safe revert to whole-space setpoint), shared boiler secondary space fallback, setpoint-limit hysteresis cycling, and mini-split heating overshoot standby (`base_temp + 2.0°F` off / `+ 1.0°F` re-arm, skipped during `RAPID_ALL_SOURCES`).
  * [`services.py`](custom_components/hvac_fusion/services.py): Registers integration services (`acquire_schedule_lock`, `release_schedule_lock`, `comfort_boost`, `clear_comfort_boost`, `register_space_preset`, `unregister_space_preset`, `rapid_recovery`, `set_room_override`, `clear_room_override`).
  * [`llm.py`](custom_components/hvac_fusion/llm.py), [`calibration_io.py`](custom_components/hvac_fusion/calibration_io.py), [`schedule_io.py`](custom_components/hvac_fusion/schedule_io.py), [`history_io.py`](custom_components/hvac_fusion/history_io.py), [`advisor_store.py`](custom_components/hvac_fusion/advisor_store.py), [`ui_structure.py`](custom_components/hvac_fusion/ui_structure.py): Exposes 13 admin-only tools on `LLM_API_HOME_ASSISTANT` (excluded from Assist) for Advisor guides, live Options Flow UI structure, read-only profile catalog/JSON/schema lookup, custom profile save/delete, diagnostic snapshot, scoped Recorder state-transition history, guarded 7-day native schedule read/write, bounded calibration updates with rolling `calibration_notes`, and version-gated config backup/restore.
* **Evaluation Loop ([`__init__.py`](custom_components/hvac_fusion/__init__.py)):** Collects real-time state (window binary sensors, solar export, live electric/gas/propane/oil tariff sensors, schedule presets), invokes `DualFuelCoordinator.evaluate(snapshot)`, updates `CostTracker`, dispatches physical commands via `dispatcher.py`, and notifies virtual space climate and diagnostic sensor entities.

### B. Virtual Space Climate Entity ([`custom_components/hvac_fusion/climate.py`](custom_components/hvac_fusion/climate.py))
Each living space configured in HVAC Fusion is exposed as a virtual `climate` entity ([`HvacFusionSpaceClimate`](custom_components/hvac_fusion/climate.py)):
* Supports `HEAT_COOL`, `HEAT`, `COOL`, and `OFF`.
* Maps preset modes to Home Assistant `schedule` entities or manual overrides.
* Restores active preset modes and target temperature setpoints across Home Assistant restarts via `RestoreEntity` (`async_get_last_state`).
* Exposes clean room-level state attributes (`space_id`, `preset_mode`, `active_producer`, `active_producers`, `active_source_type`, `active_delivery_units`, `cycling_emitters`, `overshoot_standby_emitters`, `phase`, `in_recovery`, `rapid_recovery`, `rapid_recovery_until_satisfied`, `rapid_recovery_remaining_minutes`, `supplemental_active`, `hp_load_fraction`, `physical_temperature`, `temp_uncertainty_f`, `temp_confidence_range`, `temp_sensor_degraded`, `window_open`, `explanation`).
* **Service Interactions & Hold Modes:** Supports custom integration services (e.g. `acquire_schedule_lock`, `release_schedule_lock`, `comfort_boost`, and `rapid_recovery`). State attributes reflect active overrides (e.g., `schedule_editing: true/false`, `current_boost: float`, `rapid_recovery: true/false`).
* **Polling Invariant:** Must strictly enforce `_attr_should_poll = False` to prevent unwanted 30-second background polling timers.

### C. Advisory & Producer Entities ([`custom_components/hvac_fusion/sensor.py`](custom_components/hvac_fusion/sensor.py))
* **Economic Crossover Temperature Sensor:** System-level break-even temperature between heat pump and auxiliary heating, with `break_even_cop`, `heat_pump`, `auxiliary_producer`, `system_phase`, and `control_enabled` attributes.
* **Cost, Savings & Degree-Day Sensors (`_build_cost_sensors`, `_build_degree_day_and_space_sensors`):** 4 enabled-by-default sensors (`Heating cost rate`, `Savings vs fossil`, `Heating degree days`, `Cooling degree days` in `°F·d`) plus opt-in matrix, stacked-graph (`TOTAL_INCREASING`), whole-house (`Indoor HDD`/`CDD`, `Weather baseline cost`, `Schedule savings`), and per-space (`<Space> indoor HDD`/`CDD`, `heating cost`, `weather baseline cost`, `schedule savings`) sensors, keeping stable `estimated_*` entity IDs via `suggested_object_id`.
* **Producer Status Sensors ([`HvacFusionProducerSensor`](custom_components/hvac_fusion/sensor.py)):** Dedicated operational state sensor (`idle`, `heating`, `cooling`, `locked_out`) for every energy producer:
  * Heat Pumps: Real-time `current_cop`, `capacity_derate_pct`, `mode_lock`, `nominal_capacity_btu`, `active_spaces`, and `safety_lockout`.
  * Boilers & Furnaces: `fuel_type`, `nominal_capacity_btu`, `rated_afue`, `reset_mode`, `estimated_supply_temp_f`, `estimated_return_temp_f`, `estimated_efficiency`, `estimated_load_btu`, `boiler_call_minutes`, `condensing_state`, and `active_spaces`.

### D. Options Flow & UI Configuration ([`custom_components/hvac_fusion/config_flow.py`](custom_components/hvac_fusion/config_flow.py))
Allows full UI-based setup and ongoing reconfiguration via Home Assistant Settings:
* **Initial Setup (Config Flow):** Captures coordinator name, outdoor temperature sensor, optional solar export sensor, and physical control toggle (dry-run mode).
* **Options Flow (4-Menu Configuration Hub):**
  1. **Environmental Sensors:** Outdoor temperature sensor entity and optional solar export sensor entity.
  2. **Producers Hub:** Add, edit, or delete heating/cooling equipment (heat pumps, modulating boilers, atmospheric boilers, steam boilers, furnaces). Configures equipment nominal capacity (BTU), selects generalized profiles (or manual), and applies conditional visibility for fuel types and ODR settings.
  3. **Spaces & Emitters Hub:** Add, edit, or delete living spaces with primary & curated additional temperature sensors (`temp_sensor`, `temp_sensors`), room occupancy sensors (`occupancy_sensors`), floor area, ceiling height, arbitration priority (1–10), window/door binary sensors, and shared boiler roles (`independent`, `primary`, `secondary`). Includes nested sub-flows for:
     * **Emitters:** Attach mini-split heads, hydronic loops, or furnace registers to producers and physical actuation entities (`climate` or `switch`), with setpoint offsets, hydronic emitter characteristics, and mini-split head ratings.
     * **Schedule Presets:** Add or edit space preset modes linked directly to Home Assistant `schedule` entities.
  4. **Tariffs, Safety Limits & Operational Policies:** Grouped into visual sections for electric, gas, propane, and oil tariffs (with live sensor/helper support and static fallbacks), heat pump low-ambient safety band, freeze-protection threshold, physical control toggle (dry-run mode), setpoint cycling band, shared max comfort boost & sensor compensation cap (`max_comfort_boost_f`, default `5.0°F`), evaluation interval, and configurable `hdd_base_temp_f` / `cdd_base_temp_f` (default `65.0°F`).

### E. Frontend Dashboard Card Suite ([`frontend/`](frontend/) & [`custom_components/hvac_fusion/frontend_loader.py`](custom_components/hvac_fusion/frontend_loader.py))
* **[`custom:schedule-preset-card`](frontend/src/schedule-preset-card.ts):** A 7-day schedule grid editor displaying visual preset blocks, enabling direct schedule editing, temperature target adjustments, and block additions/deletions.
* **[`custom:hvac-fusion-status-card`](frontend/src/hvac-fusion-status-card.ts):** A unified space status card for living space dashboards featuring a 24-hour preset schedule track with live NOW progress needle, temporary comfort bump toolbar (`Warmer` / `Cooler` / `Cancel`), first-class active source-type (`Heat Pump` / `Fossil` / `Hybrid`) and `Rapid Recovery` header chips, and expandable room diagnostics including opt-in `overshoot_standby_emitters` (aliases legacy `custom:climate-preset-timeline`).
* **[`custom:hvac-fusion-system-card`](frontend/src/hvac-fusion-system-card.ts):** A central-plant overview card displaying autonomous/dry-run/advisory mode, live economic crossover temperature & `COP*`, hourly cost rates & baseline comparisons (`Optimized` / `Rapid Recovery` / `Sub-optimal`), producer status pills (`Supply → Return` boiler telemetry, load-aware ODU COPs, and `Offline` styling), and expandable system diagnostics including dispatch overhead reasons.
* **Auto-Registration & Cache Busting:** [`frontend_loader.py`](custom_components/hvac_fusion/frontend_loader.py) registers an uncached, content-versioned resource endpoint (`/api/hvac_fusion/frontend/hvac-fusion-cards.js`) on integration setup, automatically injecting the cards into Lovelace without requiring manual dashboard resource configuration.
* **Progressive Enhancement:** Dashboard cards degrade gracefully with native Home Assistant `schedule` and `climate` entities even if the backend `hvac_fusion` custom component is not loaded.

---

## 3. Developer Quick Reference

### Virtual Environment & Backend Testing
All Python development and testing must use the project's dedicated virtual environment:
```bash
# Activate environment
source ./venv/bin/activate

# Run backend test suite with PYTHONPATH set
PYTHONPATH=. pytest

# Run hvac-crossover tests from sibling repository
cd ../hvac-crossover
python3 -m unittest discover -s tests
```

### Frontend Building & CI Drift Prevention
Whenever any file in `frontend/src/` is modified:
```bash
# 1. Typecheck frontend code (must pass with 0 errors)
npm --prefix frontend run typecheck

# 2. Build production bundle (updates custom_components/hvac_fusion/frontend/hvac-fusion-cards.js)
npm --prefix frontend run build
```
> [!IMPORTANT]
> CI strictly verifies frontend bundle drift with `git diff --exit-code custom_components/hvac_fusion/frontend/hvac-fusion-cards.js`. Unbuilt frontend edits will fail pipeline verification.

### Code Style & Pre-commit
```bash
# Run ruff lint and format checks
pre-commit run --all-files
```

### Dependency on `hvac-crossover`
* `hvac-crossover` is installed in editable mode (`pip install -e ../hvac-crossover`) inside `./venv`.
* Changes made in `hvac-crossover` take effect immediately in `hvac-fusion` tests.
* When updating versions, bump `pyproject.toml` and `hvac_crossover/__init__.py` in `hvac-crossover`, and update `"requirements": ["hvac-crossover==x.y.z"]` in `custom_components/hvac_fusion/manifest.json`.
