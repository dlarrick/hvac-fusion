import { LitElement, html, css } from 'lit';
import { property, state } from 'lit/decorators.js';
import { DEFAULT_SYSTEM_DIAGNOSTICS, HomeAssistant, SystemCardConfig } from '../types';
import { fireConfigChanged, sharedEditorStyles } from './shared-editor-styles';

const AVAILABLE_SYSTEM_DIAGNOSTICS: ReadonlyArray<{ key: string; label: string }> = [
  { key: 'system_phase', label: 'System Phase' },
  { key: 'outdoor_temp_source', label: 'Outdoor Temperature Sensor & Source' },
  { key: 'dispatch_overhead_reason', label: 'Dispatch Overhead / Sub-optimal Reason' },
  { key: 'break_even_cop', label: 'Break-Even COP' },
  { key: 'control_enabled', label: 'Control Mode (Autonomous / Dry Run)' },
  { key: 'heat_pump', label: 'Primary Heat Pump ID' },
  { key: 'auxiliary_producer', label: 'Auxiliary Producer ID' },
  { key: 'cumulative_estimated_cost', label: 'Cumulative Estimated Cost' }
];

export class HvacFusionSystemEditor extends LitElement {
  @property({ attribute: false }) public hass!: HomeAssistant;
  @state() private config!: SystemCardConfig;

  static styles = [
    sharedEditorStyles,
    css`
      .attrs-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
        gap: 8px;
        padding-top: 4px;
      }
    `
  ];

  public setConfig(config: SystemCardConfig) {
    this.config = { ...config };
  }

  private getSensorEntities(filter?: string): string[] {
    if (!this.hass?.states) return [];
    return Object.keys(this.hass.states)
      .filter((id) => id.startsWith('sensor.') && (!filter || id.includes(filter)))
      .sort();
  }

  private updateConfig(updates: Partial<SystemCardConfig>) {
    const newConfig = { ...this.config, ...updates };
    this.config = newConfig;
    fireConfigChanged(this, newConfig);
  }

  private toggleDiagnosticAttr(key: string, checked: boolean) {
    const current = this.config.diagnostic_attributes || DEFAULT_SYSTEM_DIAGNOSTICS;
    const next = checked
      ? Array.from(new Set([...current, key]))
      : current.filter((k) => k !== key);
    this.updateConfig({ diagnostic_attributes: next });
  }

  render() {
    if (!this.config) return html``;

    const allSensors = this.getSensorEntities();
    const xoverSensors = this.getSensorEntities('economic_crossover_temperature');
    const primarySensors = xoverSensors.length > 0 ? xoverSensors : allSensors;
    const selectedAttrs = this.config.diagnostic_attributes || DEFAULT_SYSTEM_DIAGNOSTICS;

    return html`
      <div class="editor-container">
        <div class="form-row">
          <label class="form-label">Economic Crossover Sensor (Required)</label>
          <select
            class="form-select"
            .value=${this.config.entity || ''}
            @change=${(e: Event) =>
              this.updateConfig({ entity: (e.target as HTMLSelectElement).value })}
          >
            <option value="">-- Select Crossover Sensor --</option>
            ${primarySensors.map(
              (eid) => html`
                <option value=${eid} ?selected=${this.config.entity === eid}>
                  ${String(this.hass.states[eid]?.attributes?.friendly_name || eid)} (${eid})
                </option>
              `
            )}
          </select>
          <span class="helper-text">
            Sibling cost, savings, and producer sensors are auto-discovered from this entity.
          </span>
        </div>

        <div class="form-row">
          <label class="form-label">Card Title (Optional)</label>
          <input
            type="text"
            class="form-input"
            .value=${this.config.title || ''}
            placeholder="HVAC Fusion"
            @input=${(e: Event) =>
              this.updateConfig({ title: (e.target as HTMLInputElement).value })}
          />
        </div>

        <div class="section-title">Visible Sections</div>

        <div class="checkbox-group">
          <label class="checkbox-item">
            <input
              type="checkbox"
              .checked=${this.config.show_costs !== false}
              @change=${(e: Event) =>
                this.updateConfig({ show_costs: (e.target as HTMLInputElement).checked })}
            />
            <span>Show Costs & Baseline Savings</span>
          </label>

          <label class="checkbox-item">
            <input
              type="checkbox"
              .checked=${this.config.show_producers !== false}
              @change=${(e: Event) =>
                this.updateConfig({ show_producers: (e.target as HTMLInputElement).checked })}
            />
            <span>Show Producers</span>
          </label>

          <label class="checkbox-item">
            <input
              type="checkbox"
              .checked=${this.config.show_diagnostics !== false}
              @change=${(e: Event) =>
                this.updateConfig({ show_diagnostics: (e.target as HTMLInputElement).checked })}
            />
            <span>Show Expandable System Diagnostics Drawer</span>
          </label>

          ${this.config.show_diagnostics !== false
            ? html`
                <label class="checkbox-item" style="margin-left: 20px;">
                  <input
                    type="checkbox"
                    .checked=${Boolean(this.config.diagnostics_expanded_by_default)}
                    @change=${(e: Event) =>
                      this.updateConfig({
                        diagnostics_expanded_by_default: (e.target as HTMLInputElement).checked
                      })}
                  />
                  <span>Expanded by default</span>
                </label>
              `
            : ''}
        </div>

        ${this.config.show_diagnostics !== false
          ? html`
              <div class="section-title">System Diagnostic Attributes</div>
              <div class="attrs-grid">
                ${AVAILABLE_SYSTEM_DIAGNOSTICS.map(
                  (attr) => html`
                    <label class="checkbox-item">
                      <input
                        type="checkbox"
                        .checked=${selectedAttrs.includes(attr.key)}
                        @change=${(e: Event) =>
                          this.toggleDiagnosticAttr(
                            attr.key,
                            (e.target as HTMLInputElement).checked
                          )}
                      />
                      <span>${attr.label}</span>
                    </label>
                  `
                )}
              </div>
            `
          : ''}
      </div>
    `;
  }
}

if (!customElements.get('hvac-fusion-system-card-editor')) {
  customElements.define('hvac-fusion-system-card-editor', HvacFusionSystemEditor);
}
