import { LitElement, html } from 'lit';
import { property, state } from 'lit/decorators.js';
import { DEFAULT_STATUS_DIAGNOSTICS, HomeAssistant, StatusCardConfig } from '../types';
import { fireConfigChanged, sharedEditorStyles } from './shared-editor-styles';

const AVAILABLE_STATUS_DIAGNOSTICS: ReadonlyArray<{ key: string; label: string }> = [
  { key: 'phase', label: 'System Phase (Plateau Maintenance / Recovery / Ventilation)' },
  { key: 'active_producer', label: 'Active Producer (e.g. Heat Pump, Boiler)' },
  { key: 'rapid_recovery', label: 'Rapid Recovery (All-sources recovery override status)' },
  {
    key: 'economic_crossover_temp',
    label: 'Economic Crossover Temp (Per-space HP/boiler break-even)'
  },
  {
    key: 'temp_confidence_range',
    label: 'Temperature Confidence Range (Uncertainty bounds & degraded alert)'
  },
  {
    key: 'physical_temperature',
    label: 'Space Average Temperature (Average across rooms without occupancy weighting)'
  },
  {
    key: 'temp_sensor_contributions',
    label: 'Temperature Sensor Contributions (Grouped-by-room sensor weights)'
  },
  { key: 'explanation', label: 'Dispatch Explanation (Live explanation string from coordinator)' },
  { key: 'window_open', label: 'Window / Door Interlock (Open vs Closed)' },
  { key: 'active_delivery_units', label: 'Active Delivery Units (Indoor heads / hydronic loops)' },
  { key: 'cycling_emitters', label: 'Cycling Emitters (Emitters clamped by limit hysteresis)' },
  {
    key: 'overshoot_standby_emitters',
    label: 'Overshoot Standby Emitters (Mini-split heads paused for heating overshoot)'
  },
  { key: 'in_recovery', label: 'Setback Recovery State' }
];

export class HvacFusionStatusEditor extends LitElement {
  @property({ attribute: false }) public hass?: HomeAssistant;
  @state() private _config!: StatusCardConfig;

  static styles = [sharedEditorStyles];

  public setConfig(config: StatusCardConfig) {
    this._config = {
      show_schedule: true,
      show_boost: true,
      show_diagnostics: true,
      diagnostics_expanded_by_default: false,
      diagnostic_attributes: [...DEFAULT_STATUS_DIAGNOSTICS],
      ...config,
      type: 'custom:hvac-fusion-status-card'
    };
  }

  private _valueChanged<K extends keyof StatusCardConfig>(key: K, value: StatusCardConfig[K]) {
    if (!this._config) return;
    this._config = {
      ...this._config,
      [key]: value
    };
    fireConfigChanged(this, this._config);
  }

  private _toggleDiagnosticAttribute(attrKey: string, checked: boolean) {
    const current = this._config.diagnostic_attributes || DEFAULT_STATUS_DIAGNOSTICS;
    const next = checked
      ? current.includes(attrKey)
        ? [...current]
        : [...current, attrKey]
      : current.filter((k) => k !== attrKey);
    this._valueChanged('diagnostic_attributes', next);
  }

  render() {
    if (!this._config) return html``;

    const climateEntities = Object.keys(this.hass?.states || {})
      .filter((entityId) => entityId.startsWith('climate.'))
      .sort();

    const selectedAttrs = this._config.diagnostic_attributes || DEFAULT_STATUS_DIAGNOSTICS;

    return html`
      <div class="editor-container">
        <div class="form-row">
          <label class="form-label">Space Climate Entity (Required)</label>
          <select
            class="form-select"
            .value=${this._config.entity || ''}
            @change=${(e: Event) =>
              this._valueChanged('entity', (e.target as HTMLSelectElement).value)}
          >
            <option value="">(Select a climate entity...)</option>
            ${climateEntities.map((id) => {
              const stateObj = this.hass?.states[id];
              const friendlyName = String(stateObj?.attributes?.friendly_name || id);
              const isHvacFusion = stateObj?.attributes?.current_boost !== undefined;
              return html`
                <option value=${id} ?selected=${this._config.entity === id}>
                  ${friendlyName} (${id}) ${isHvacFusion ? '⚡' : ''}
                </option>
              `;
            })}
          </select>
          <span class="helper-text">
            Bound space entity (e.g. climate.living_room_space).
          </span>
        </div>

        <div class="form-row">
          <label class="form-label">Card Title (optional override)</label>
          <input
            type="text"
            class="form-input"
            placeholder="e.g. Living Room Space"
            .value=${this._config.title || ''}
            @input=${(e: Event) =>
              this._valueChanged('title', (e.target as HTMLInputElement).value)}
          />
        </div>

        <div class="form-row">
          <span class="section-title">Card Sections</span>
          <div class="checkbox-group">
            <label class="checkbox-item">
              <input
                type="checkbox"
                ?checked=${this._config.show_schedule !== false}
                @change=${(e: Event) =>
                  this._valueChanged('show_schedule', (e.target as HTMLInputElement).checked)}
              />
              <span>Show 24-Hour Schedule Timeline</span>
            </label>

            <label class="checkbox-item">
              <input
                type="checkbox"
                ?checked=${this._config.show_boost !== false}
                @change=${(e: Event) =>
                  this._valueChanged('show_boost', (e.target as HTMLInputElement).checked)}
              />
              <span>Show Temporary Comfort Bump Toolbar</span>
            </label>

            <label class="checkbox-item">
              <input
                type="checkbox"
                ?checked=${this._config.show_diagnostics !== false}
                @change=${(e: Event) =>
                  this._valueChanged('show_diagnostics', (e.target as HTMLInputElement).checked)}
              />
              <span>Show Space Details & Diagnostics Accordion</span>
            </label>
          </div>
        </div>

        ${this._config.show_diagnostics !== false
          ? html`
              <div class="form-row">
                <span class="section-title">Space Diagnostic Attributes to Display</span>
                <div class="checkbox-group">
                  ${AVAILABLE_STATUS_DIAGNOSTICS.map(
                    (attr) => html`
                      <label class="checkbox-item">
                        <input
                          type="checkbox"
                          ?checked=${selectedAttrs.includes(attr.key)}
                          @change=${(e: Event) =>
                            this._toggleDiagnosticAttribute(
                              attr.key,
                              (e.target as HTMLInputElement).checked
                            )}
                        />
                        <span>${attr.label}</span>
                      </label>
                    `
                  )}

                  <hr
                    style="border: 0; border-top: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08)); margin: 4px 0;"
                  />

                  <label class="checkbox-item">
                    <input
                      type="checkbox"
                      ?checked=${Boolean(this._config.diagnostics_expanded_by_default)}
                      @change=${(e: Event) =>
                        this._valueChanged(
                          'diagnostics_expanded_by_default',
                          (e.target as HTMLInputElement).checked
                        )}
                    />
                    <span style="font-weight: 500; color: var(--secondary-text-color, #9ca3af);">
                      Expand diagnostics by default (instead of collapsed)
                    </span>
                  </label>
                </div>
              </div>
            `
          : ''}
      </div>
    `;
  }
}

if (!customElements.get('hvac-fusion-status-editor')) {
  customElements.define('hvac-fusion-status-editor', HvacFusionStatusEditor);
}
