import { LitElement, html, css, PropertyValues } from 'lit';
import { property, state } from 'lit/decorators.js';
import {
  ActiveSourceType,
  ComfortBoostFeeling,
  ComfortBoostFeelingValue,
  DAYS_OF_WEEK,
  DAY_LABELS,
  DEFAULT_STATUS_DIAGNOSTICS,
  HAScheduleItem,
  HomeAssistant,
  HvacMode,
  InternalBlock,
  RoomSensorContribution,
  ScheduleDay,
  StatusCardConfig,
  TempSensorContribution
} from './types';
import {
  convertToInternalBlocks,
  fetchScheduleList,
  findScheduleInList,
  isForeignSchedule,
  subscribeScheduleUpdates
} from './services/ha-schedule';
import {
  emptyWeekBlocks,
  formatBlockTooltip,
  getTodayIndex
} from './utils/schedule-geometry';
import {
  getCoolColor,
  getCoolTextColor,
  getHeatColor,
  getHeatTextColor
} from './utils/colors';
import { diagnosticsStyles } from './styles/shared-card-styles';
import './components/status-editor';

export class HvacFusionStatusCard extends LitElement {
  @property({ attribute: false }) public hass?: HomeAssistant;
  @state() private config!: StatusCardConfig;

  @state() private schedules: HAScheduleItem[] = [];
  @state() private activeScheduleId = '';
  @state() private currentPresetMode = '';
  @state() private isManual = false;
  @state() private isYamlSchedule = false;
  @state() private isForeign = false;
  @state() private scheduleNotFound = false;
  private _lastLoadedScheduleHash = '';
  private _lastScheduleStateUpdated = '';

  @state() private blocksByDay: Record<ScheduleDay, InternalBlock[]> =
    emptyWeekBlocks<InternalBlock>();

  @state() private selectedDayIndex = getTodayIndex(); // Monday = 0
  @state() private diagnosticsExpanded = false;

  private _lastTodayIndex = getTodayIndex();
  private _timer?: ReturnType<typeof setInterval>;
  private _unsubscribeSync?: () => void;
  private _trackResizeObserver?: ResizeObserver;
  private _observedTrackEl?: Element;
  private _handleVisibilityChange = () => {
    if (typeof document !== 'undefined' && !document.hidden) {
      this._checkDayRollover();
      this.requestUpdate();
    }
  };

  private _checkDayRollover() {
    const currentTodayIndex = getTodayIndex();
    if (currentTodayIndex !== this._lastTodayIndex) {
      this._lastTodayIndex = currentTodayIndex;
      this.selectedDayIndex = currentTodayIndex;
    }
  }

  public static async getConfigElement(): Promise<HTMLElement> {
    return document.createElement('hvac-fusion-status-editor');
  }

  public static getStubConfig(): Record<string, unknown> {
    return {
      type: 'custom:hvac-fusion-status-card',
      title: '',
      entity: '',
      show_schedule: true,
      show_boost: true,
      show_diagnostics: true,
      diagnostics_expanded_by_default: false,
      diagnostic_attributes: [...DEFAULT_STATUS_DIAGNOSTICS]
    };
  }

  public getCardSize(): number {
    let size = 1;
    if (this.config?.show_schedule !== false) size += 2;
    if (this.config?.show_boost !== false) size += 1;
    if (this.config?.show_diagnostics !== false && this.diagnosticsExpanded) size += 2;
    return size;
  }

  connectedCallback() {
    super.connectedCallback();
    this._checkDayRollover();
    // Update 'NOW' needle position and check for midnight day rollover every 30 seconds
    this._timer = setInterval(() => {
      this._checkDayRollover();
      this.requestUpdate();
    }, 30000);

    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', this._handleVisibilityChange);
    }

    // Subscribe to cross-card schedule updates
    this._unsubscribeSync = subscribeScheduleUpdates(() => {
      this.refreshSchedules(true);
    });

    if (this.config?.diagnostics_expanded_by_default) {
      this.diagnosticsExpanded = true;
    }
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._timer) clearInterval(this._timer);
    if (this._unsubscribeSync) this._unsubscribeSync();
    if (this._trackResizeObserver) {
      this._trackResizeObserver.disconnect();
      this._trackResizeObserver = undefined;
      this._observedTrackEl = undefined;
    }
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', this._handleVisibilityChange);
    }
  }

  public setConfig(config: StatusCardConfig) {
    if (!config) throw new Error('Invalid configuration');
    this.config = {
      show_schedule: true,
      show_boost: true,
      show_diagnostics: true,
      diagnostics_expanded_by_default: false,
      diagnostic_attributes: [...DEFAULT_STATUS_DIAGNOSTICS],
      ...config
    };
    if (this.config.diagnostics_expanded_by_default) {
      this.diagnosticsExpanded = true;
    }
  }

  protected willUpdate(changedProps: PropertyValues) {
    if (changedProps.has('hass') && this.hass) {
      this.syncWithClimateEntity();
    }
  }

  protected updated() {
    this._ensureTrackResizeObserver();
    this._updateBandLabelVisibility();
  }

  private _ensureTrackResizeObserver() {
    if (typeof ResizeObserver === 'undefined') return;
    const trackEl = this.renderRoot.querySelector('.timeline-track-wrap');
    if (trackEl === this._observedTrackEl) return;
    if (this._trackResizeObserver) {
      this._trackResizeObserver.disconnect();
    }
    this._observedTrackEl = trackEl ?? undefined;
    if (trackEl) {
      this._trackResizeObserver = new ResizeObserver(() => {
        this._updateBandLabelVisibility();
      });
      this._trackResizeObserver.observe(trackEl);
    }
  }

  private _updateBandLabelVisibility() {
    const bands = this.renderRoot.querySelectorAll<HTMLElement>('.band-half, .band-single');
    for (const band of bands) {
      const label = band.querySelector<HTMLElement>('.band-label');
      if (!label) continue;
      const availableWidth = band.clientWidth - 2;
      const textWidth = label.getBoundingClientRect().width;
      label.style.visibility =
        availableWidth > 0 && textWidth <= availableWidth ? 'visible' : 'hidden';
    }
  }

  private async syncWithClimateEntity() {
    if (!this.hass || !this.config?.entity) return;

    const stateObj = this.hass.states[this.config.entity];
    if (!stateObj) return;

    const preset = String(stateObj.attributes.preset_mode || 'manual');
    this.currentPresetMode = preset;
    this.isManual = preset === 'manual';

    const activeSchedule =
      typeof stateObj.attributes.active_schedule === 'string'
        ? stateObj.attributes.active_schedule
        : '';
    let targetScheduleId = activeSchedule;

    const presetsMap = stateObj.attributes.presets as Record<string, string> | undefined;
    if (!targetScheduleId && presetsMap) {
      targetScheduleId = presetsMap[preset] || '';
    }

    if (targetScheduleId && targetScheduleId !== this.activeScheduleId) {
      this.activeScheduleId = targetScheduleId;
      this._lastScheduleStateUpdated =
        this.hass.states[targetScheduleId]?.last_updated || '';
      await this.refreshSchedules(false);
    } else if (this.activeScheduleId) {
      const schedUpdated =
        this.hass.states[this.activeScheduleId]?.last_updated || '';
      if (schedUpdated && schedUpdated !== this._lastScheduleStateUpdated) {
        this._lastScheduleStateUpdated = schedUpdated;
        await this.refreshSchedules(true);
      }
    }
  }

  private async refreshSchedules(forceRefresh = false) {
    if (!this.hass) return;
    try {
      this.schedules = await fetchScheduleList(this.hass);
      await this.loadActiveSchedule(forceRefresh);
    } catch (e) {
      console.error('[HvacFusionStatusCard] Failed to fetch schedules:', e);
    }
  }

  private async loadActiveSchedule(force = false) {
    if (!this.activeScheduleId || !this.hass) {
      this.scheduleNotFound = true;
      this.isYamlSchedule = false;
      this.isForeign = false;
      return;
    }

    const schedule = await findScheduleInList(this.schedules, this.activeScheduleId, this.hass);
    if (!schedule) {
      const fullEntityId = this.activeScheduleId.startsWith('schedule.')
        ? this.activeScheduleId
        : `schedule.${this.activeScheduleId}`;
      const stateExists = Boolean(this.hass.states[fullEntityId]);
      this.isYamlSchedule = stateExists;
      this.scheduleNotFound = !stateExists;
      this.isForeign = false;
      this.blocksByDay = emptyWeekBlocks<InternalBlock>();
      this._lastLoadedScheduleHash = '';
      return;
    }

    this.scheduleNotFound = false;
    this.isYamlSchedule = false;
    this.isForeign = isForeignSchedule(schedule);

    const scheduleHash = JSON.stringify(schedule);
    if (!force && scheduleHash === this._lastLoadedScheduleHash) {
      return;
    }
    this._lastLoadedScheduleHash = scheduleHash;

    this.blocksByDay = convertToInternalBlocks(schedule);
  }

  private changeDay(offset: number) {
    this.selectedDayIndex = (this.selectedDayIndex + offset + 7) % 7;
  }

  private async triggerComfortBoost(feeling: ComfortBoostFeelingValue) {
    if (!this.hass || !this.config?.entity || !this.hass.services?.hvac_fusion?.comfort_boost) {
      return;
    }
    try {
      await this.hass.callService('hvac_fusion', 'comfort_boost', {
        entity_id: this.config.entity,
        feeling: feeling,
        delta_f: 2.0,
        duration_minutes: 120,
        decay: true
      });
    } catch (err) {
      console.error('[HvacFusionStatusCard] Failed to trigger comfort boost:', err);
    }
  }

  private async clearComfortBoost() {
    if (
      !this.hass ||
      !this.config?.entity ||
      !this.hass.services?.hvac_fusion?.clear_comfort_boost
    ) {
      return;
    }
    try {
      await this.hass.callService('hvac_fusion', 'clear_comfort_boost', {
        entity_id: this.config.entity
      });
    } catch (err) {
      console.error('[HvacFusionStatusCard] Failed to clear comfort boost:', err);
    }
  }

  static styles = [
    diagnosticsStyles,
    css`
    :host {
      display: block;
      font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
      color: var(--primary-text-color, #e1e7ec);
    }

    ha-card {
      background: var(--card-background-color, var(--ha-card-background, #1e293b));
      border-radius: var(--ha-card-border-radius, 12px);
      box-shadow: var(--ha-card-box-shadow, 0 4px 6px -1px rgba(0, 0, 0, 0.1));
      padding: 16px;
      overflow: hidden;
      box-sizing: border-box;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
    }

    /* Primary Header */
    .header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 14px;
      gap: 12px;
      flex-wrap: nowrap;
    }

    .header-left {
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
      flex: 1 1 auto;
      overflow: hidden;
    }

    .card-title {
      font-size: 1.05rem;
      font-weight: 600;
      color: var(--primary-text-color, #ffffff);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .preset-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 3px 8px;
      border-radius: 9999px;
      font-size: 0.75rem;
      font-weight: 600;
      background: rgba(56, 189, 248, 0.15);
      color: #38bdf8;
      border: 1px solid rgba(56, 189, 248, 0.3);
      white-space: nowrap;
      flex-shrink: 0;
    }

    .preset-chip.manual {
      background: rgba(245, 158, 11, 0.15);
      color: #f59e0b;
      border-color: rgba(245, 158, 11, 0.3);
    }

    .rapid-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 3px 8px;
      border-radius: 9999px;
      font-size: 0.72rem;
      font-weight: 600;
      background: rgba(251, 146, 60, 0.16);
      color: #fb923c;
      border: 1px solid rgba(251, 146, 60, 0.35);
      white-space: nowrap;
      flex-shrink: 0;
    }

    .source-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 3px 8px;
      border-radius: 9999px;
      font-size: 0.72rem;
      font-weight: 600;
      white-space: nowrap;
      flex-shrink: 0;
    }

    .source-chip.heat-pump {
      background: rgba(52, 211, 153, 0.15);
      color: #34d399;
      border: 1px solid rgba(52, 211, 153, 0.32);
    }

    .source-chip.fossil {
      background: rgba(251, 146, 60, 0.15);
      color: #fb923c;
      border: 1px solid rgba(251, 146, 60, 0.32);
    }

    .source-chip.hybrid {
      background: rgba(167, 139, 250, 0.16);
      color: #c4b5fd;
      border: 1px solid rgba(167, 139, 250, 0.35);
    }

    .day-nav {
      display: flex;
      align-items: center;
      background: rgba(255, 255, 255, 0.05);
      border-radius: 8px;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.1));
      overflow: hidden;
      flex-shrink: 0;
    }

    .nav-btn {
      background: none;
      border: none;
      color: var(--secondary-text-color, #9ca3af);
      font-size: 1rem;
      padding: 4px 8px;
      cursor: pointer;
      line-height: 1;
      transition: background 0.15s;
    }

    .nav-btn:hover {
      background: rgba(255, 255, 255, 0.1);
      color: var(--primary-text-color, #ffffff);
    }

    .day-label {
      font-size: 0.8rem;
      font-weight: 600;
      padding: 0 4px;
      min-width: 60px;
      text-align: center;
      color: var(--primary-text-color, #ffffff);
    }

    /* Section 1: Timeline Track */
    .timeline-section {
      margin-bottom: 14px;
    }

    .timeline-track-wrap {
      position: relative;
      height: 38px;
      background: rgba(15, 23, 42, 0.6);
      border-radius: 8px;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.1));
      overflow: hidden;
      box-sizing: border-box;
    }

    .timeline-block {
      position: absolute;
      top: 0;
      bottom: 0;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      justify-content: center;
      padding: 1px;
      box-sizing: border-box;
      cursor: default;
    }

    .dual-band {
      display: flex;
      flex-direction: column;
      height: 100%;
      width: 100%;
      border-radius: 6px;
      overflow: hidden;
      border: 1px solid rgba(255, 255, 255, 0.15);
      box-sizing: border-box;
    }

    .dual-band.side-by-side {
      flex-direction: row;
    }

    .dual-band.side-by-side .band-half {
      font-size: 0.75rem;
    }

    .band-half {
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.7rem;
      font-weight: 700;
      line-height: 1;
      overflow: hidden;
    }

    .band-single {
      height: 100%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.75rem;
      font-weight: 700;
      border-radius: 6px;
      overflow: hidden;
      border: 1px solid rgba(255, 255, 255, 0.15);
      box-sizing: border-box;
    }

    .band-label {
      white-space: nowrap;
      flex-shrink: 0;
    }

    .now-needle {
      position: absolute;
      top: 0;
      bottom: 0;
      width: 2px;
      background: #ffffff;
      box-shadow: 0 0 6px rgba(255, 255, 255, 0.8), -1px 0 0 rgba(0, 0, 0, 0.8), 1px 0 0 rgba(0, 0, 0, 0.8);
      z-index: 10;
      pointer-events: none;
    }

    .now-needle::after {
      content: '';
      position: absolute;
      top: 0;
      left: 50%;
      transform: translateX(-50%);
      width: 0;
      height: 0;
      border-left: 4px solid transparent;
      border-right: 4px solid transparent;
      border-top: 5px solid #ffffff;
    }

    .time-ticks {
      display: flex;
      justify-content: space-between;
      margin-top: 4px;
      font-size: 0.68rem;
      color: var(--secondary-text-color, #9ca3af);
      padding: 0 2px;
    }

    .overlay-msg {
      position: absolute;
      inset: 0;
      background: rgba(15, 23, 42, 0.85);
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.8rem;
      font-weight: 500;
      color: var(--secondary-text-color, #cbd5e1);
      z-index: 5;
    }

    /* Section 2: Comfort Boost Toolbar */
    .boost-section {
      background: rgba(255, 255, 255, 0.02);
      border-radius: 8px;
      border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.06));
      padding: 10px 12px;
      margin-bottom: 12px;
    }

    .boost-header {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      margin-bottom: 8px;
    }

    .boost-title {
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--secondary-text-color, #94a3b8);
      display: flex;
      align-items: center;
      gap: 4px;
    }

    .boost-subtitle {
      font-size: 0.72rem;
      color: var(--secondary-text-color, #64748b);
    }

    .boost-controls {
      display: flex;
      align-items: center;
      gap: 6px;
      flex-wrap: nowrap;
      width: 100%;
    }

    .boost-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 4px;
      padding: 6px 8px;
      border-radius: 8px;
      font-size: 0.78rem;
      font-weight: 600;
      cursor: pointer;
      border: 1px solid transparent;
      transition: all 0.15s ease-in-out;
      white-space: nowrap;
      flex: 1 1 auto;
      min-width: 0;
    }

    .boost-btn-warm {
      background: rgba(239, 68, 68, 0.12);
      color: #f87171;
      border-color: rgba(239, 68, 68, 0.25);
    }

    .boost-btn-warm:hover {
      background: rgba(239, 68, 68, 0.2);
      border-color: #ef4444;
      color: #ffffff;
    }

    .boost-btn-cool {
      background: rgba(56, 189, 248, 0.12);
      color: #38bdf8;
      border-color: rgba(56, 189, 248, 0.25);
    }

    .boost-btn-cool:hover {
      background: rgba(56, 189, 248, 0.2);
      border-color: #38bdf8;
      color: #ffffff;
    }

    .boost-pill {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 4px 8px;
      border-radius: 9999px;
      font-size: 0.75rem;
      font-weight: 700;
      white-space: nowrap;
      flex-shrink: 0;
      margin-left: auto;
    }

    .boost-pill.warm {
      background: rgba(239, 68, 68, 0.2);
      color: #fca5a5;
      border: 1px solid rgba(239, 68, 68, 0.4);
    }

    .boost-pill.cool {
      background: rgba(56, 189, 248, 0.2);
      color: #7dd3fc;
      border: 1px solid rgba(56, 189, 248, 0.4);
    }

    .boost-cancel-btn {
      background: none;
      border: none;
      color: inherit;
      cursor: pointer;
      font-weight: 700;
      font-size: 0.8rem;
      padding: 0 0 0 2px;
      line-height: 1;
      opacity: 0.8;
      transition: opacity 0.15s;
    }

    .boost-cancel-btn:hover {
      opacity: 1;
    }

    /* Grouped-by-room temperature sensor contributions */
    .sensor-contrib-section {
      margin-top: 2px;
      padding: 8px 10px;
      border-radius: 8px;
      background: rgba(255, 255, 255, 0.025);
      border: 1px solid rgba(255, 255, 255, 0.07);
      display: flex;
      flex-direction: column;
      gap: 6px;
    }

    .sensor-contrib-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 0.7rem;
      font-weight: 600;
      letter-spacing: 0.03em;
      text-transform: uppercase;
      color: var(--secondary-text-color, #94a3b8);
      padding-bottom: 4px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.06);
    }

    .sensor-room-group {
      display: flex;
      flex-direction: column;
      gap: 3px;
    }

    .sensor-room-row {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto auto minmax(44px, 72px) 38px;
      align-items: center;
      gap: 8px;
      font-size: 0.76rem;
    }

    .sensor-room-name {
      display: flex;
      align-items: center;
      gap: 6px;
      min-width: 0;
      font-weight: 600;
      color: var(--primary-text-color, #f1f5f9);
    }

    .sensor-name-truncate {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .occ-badge {
      font-size: 0.65rem;
      font-weight: 600;
      padding: 1px 5px;
      border-radius: 4px;
      flex-shrink: 0;
      line-height: 1.3;
    }

    .occ-badge.occ {
      background: rgba(56, 189, 248, 0.16);
      color: #7dd3fc;
      border: 1px solid rgba(56, 189, 248, 0.35);
    }

    .occ-badge.empty {
      background: rgba(148, 163, 184, 0.12);
      color: #94a3b8;
      border: 1px solid rgba(148, 163, 184, 0.25);
    }

    .occ-badge.mixed {
      background: rgba(251, 191, 36, 0.16);
      color: #fcd34d;
      border: 1px solid rgba(251, 191, 36, 0.35);
    }

    .occ-badge.neutral {
      background: rgba(255, 255, 255, 0.05);
      color: #94a3b8;
      border: 1px solid rgba(255, 255, 255, 0.1);
    }

    .sensor-temp {
      font-weight: 600;
      color: var(--primary-text-color, #f1f5f9);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }

    .sensor-sigma {
      font-size: 0.7rem;
      color: var(--secondary-text-color, #94a3b8);
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }

    .sensor-sigma.degraded {
      color: #fbbf24;
      font-weight: 600;
    }

    .weight-bar-track {
      height: 6px;
      border-radius: 3px;
      background: rgba(255, 255, 255, 0.08);
      overflow: hidden;
    }

    .weight-bar-fill {
      height: 100%;
      border-radius: 3px;
      background: linear-gradient(90deg, #38bdf8, #818cf8);
    }

    .weight-bar-fill.degraded {
      background: linear-gradient(90deg, #f59e0b, #fbbf24);
    }

    .weight-pct {
      text-align: right;
      font-size: 0.72rem;
      font-weight: 600;
      color: var(--primary-text-color, #e2e8f0);
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }

    .sensor-subrow {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto auto 38px;
      align-items: center;
      gap: 8px;
      padding-left: 12px;
      font-size: 0.71rem;
      color: var(--secondary-text-color, #94a3b8);
    }

    .sensor-subrow-name {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .sensor-flag {
      font-size: 0.65rem;
      color: #fbbf24;
      font-weight: 600;
      margin-left: 4px;
    }
  `
  ];

  render() {
    if (!this.config?.entity) {
      return html`
        <ha-card>
          <div style="padding: 16px; text-align: center; color: var(--secondary-text-color);">
            Please configure a target space climate entity.
          </div>
        </ha-card>
      `;
    }

    const stateObj = this.hass?.states[this.config.entity];
    const friendlyName =
      this.config.title ||
      stateObj?.attributes?.friendly_name ||
      this.config.entity.replace('climate.', '').replace(/_/g, ' ');

    const currentBoost = Number(stateObj?.attributes?.current_boost || 0.0);
    const hasBoost = Math.abs(currentBoost) >= 0.1;
    const rapidRecoveryActive = Boolean(stateObj?.attributes?.rapid_recovery);
    const rapidRemaining = stateObj?.attributes?.rapid_recovery_remaining_minutes;
    const rapidChipTitle =
      rapidRemaining !== undefined && rapidRemaining !== null
        ? `Rapid Recovery active (${rapidRemaining}m remaining)`
        : 'Rapid Recovery active (all viable heat sources)';

    const rawSourceType =
      typeof stateObj?.attributes?.active_source_type === 'string'
        ? stateObj.attributes.active_source_type.toLowerCase()
        : '';
    const activeProducersList: string[] = Array.isArray(stateObj?.attributes?.active_producers)
      ? (stateObj.attributes.active_producers as string[])
      : stateObj?.attributes?.active_producer
      ? String(stateObj.attributes.active_producer)
          .split(',')
          .map((p: string) => p.trim())
          .filter(Boolean)
      : [];
    const producersSuffix =
      activeProducersList.length > 0 ? ` (${activeProducersList.join(', ')})` : '';
    const isCoolingAction =
      String(stateObj?.attributes?.hvac_action || '').toLowerCase() === 'cooling';
    let sourceChipClass = '';
    let sourceChipLabel = '';
    let sourceChipTitle = '';
    if (rawSourceType === ActiveSourceType.HEAT_PUMP) {
      sourceChipClass = 'heat-pump';
      sourceChipLabel = `${isCoolingAction ? '❄️' : '🌀'} Heat Pump`;
      sourceChipTitle = `Active source: Heat Pump${producersSuffix}`;
    } else if (rawSourceType === ActiveSourceType.FOSSIL) {
      sourceChipClass = 'fossil';
      sourceChipLabel = '🔥 Fossil';
      sourceChipTitle = `Active source: Fossil${producersSuffix}`;
    } else if (rawSourceType === ActiveSourceType.HYBRID) {
      sourceChipClass = 'hybrid';
      sourceChipLabel = '🔀 Hybrid';
      sourceChipTitle = `Active source: Hybrid${producersSuffix}`;
    }

    const selectedDay = DAYS_OF_WEEK[this.selectedDayIndex];
    const dayLabel = DAY_LABELS[selectedDay];
    const todayIndex = getTodayIndex();
    const isViewingToday = this.selectedDayIndex === todayIndex;
    const dayBlocks = this.blocksByDay[selectedDay] || [];
    const unit = this.config.temperature_unit || '°F';

    // NOW needle calculation
    const now = new Date();
    const nowMinutes = now.getHours() * 60 + now.getMinutes();
    const nowPct = Math.min(100, Math.max(0, (nowMinutes / 1440) * 100));

    return html`
      <ha-card>
        <!-- Card Header -->
        <div class="header">
          <div class="header-left">
            <span class="card-title" title="${friendlyName}">${friendlyName}</span>
            <span
              class="preset-chip ${this.isManual ? 'manual' : ''}"
              title="${this.isManual ? 'Manual Hold Mode' : this.currentPresetMode}"
            >
              ${this.isManual ? '⚠️ Manual Hold' : `🎯 ${this.currentPresetMode}`}
            </span>
            ${sourceChipLabel
              ? html`
                  <span class="source-chip ${sourceChipClass}" title="${sourceChipTitle}">
                    ${sourceChipLabel}
                  </span>
                `
              : ''}
            ${rapidRecoveryActive
              ? html`
                  <span class="rapid-chip" title="${rapidChipTitle}">
                    ⚡ Rapid Recovery
                  </span>
                `
              : ''}
          </div>

          <!-- Day Navigation -->
          <div class="day-nav">
            <button class="nav-btn" @click=${() => this.changeDay(-1)} title="Previous Day">‹</button>
            <span class="day-label">${isViewingToday ? `Today (${dayLabel.short})` : dayLabel.short}</span>
            <button class="nav-btn" @click=${() => this.changeDay(1)} title="Next Day">›</button>
          </div>
        </div>

        <!-- Section 1: 24h Schedule Timeline -->
        ${this.config.show_schedule !== false
          ? html`
              <div class="timeline-section">
                <div class="timeline-track-wrap">
                  <!-- Status Overlays -->
                  ${this.isManual
                    ? html`<div class="overlay-msg"><span>⏸️ Manual Hold Active — No schedule running</span></div>`
                    : this.isYamlSchedule
                    ? html`<div class="overlay-msg"><span>📄 YAML Schedule Active — Read-only</span></div>`
                    : this.isForeign
                    ? html`<div class="overlay-msg"><span>⚠️ Non-HVAC Schedule Active — Read-only</span></div>`
                    : this.scheduleNotFound
                    ? html`<div class="overlay-msg"><span>Schedule not found for preset "${this.currentPresetMode}"</span></div>`
                    : ''}

                  <!-- Timeline Blocks -->
                  ${dayBlocks.map((block) => {
                    const left = (block.startMinutes / 1440) * 100;
                    const width = ((block.endMinutes - block.startMinutes) / 1440) * 100;
                    const tooltip = formatBlockTooltip(block);

                    if (block.hvac_mode === HvacMode.HEAT_COOL) {
                      const isWide = block.endMinutes - block.startMinutes >= 180;
                      return html`
                        <div class="timeline-block" style="left: ${left}%; width: ${width}%;" title=${tooltip}>
                          <div class="dual-band ${isWide ? 'side-by-side' : ''}">
                            <div class="band-half" style="background: ${getCoolColor(block.cool_to, unit)}; color: ${getCoolTextColor(block.cool_to, unit)};">
                              <span class="band-label">${block.cool_to}°</span>
                            </div>
                            <div class="band-half" style="background: ${getHeatColor(block.heat_to, unit)}; color: ${getHeatTextColor(block.heat_to, unit)};">
                              <span class="band-label">${block.heat_to}°</span>
                            </div>
                          </div>
                        </div>
                      `;
                    } else if (block.hvac_mode === HvacMode.HEAT) {
                      return html`
                        <div class="timeline-block" style="left: ${left}%; width: ${width}%;" title=${tooltip}>
                          <div class="band-single" style="background: ${getHeatColor(block.heat_to, unit)}; color: ${getHeatTextColor(block.heat_to, unit)};">
                            <span class="band-label">${block.heat_to}°</span>
                          </div>
                        </div>
                      `;
                    } else if (block.hvac_mode === HvacMode.COOL) {
                      return html`
                        <div class="timeline-block" style="left: ${left}%; width: ${width}%;" title=${tooltip}>
                          <div class="band-single" style="background: ${getCoolColor(block.cool_to, unit)}; color: ${getCoolTextColor(block.cool_to, unit)};">
                            <span class="band-label">${block.cool_to}°</span>
                          </div>
                        </div>
                      `;
                    } else {
                      return html`
                        <div class="timeline-block" style="left: ${left}%; width: ${width}%;" title=${tooltip}>
                          <div class="band-single" style="background: #334155; color: #94a3b8;">
                            <span class="band-label">OFF</span>
                          </div>
                        </div>
                      `;
                    }
                  })}

                  <!-- NOW Needle (shown only on today's view) -->
                  ${isViewingToday
                    ? html`<div class="now-needle" style="left: ${nowPct}%;" title="Current Time"></div>`
                    : ''}
                </div>

                <!-- Time Ticks -->
                <div class="time-ticks">
                  <span>12a</span>
                  <span>4a</span>
                  <span>8a</span>
                  <span>12p</span>
                  <span>4p</span>
                  <span>8p</span>
                  <span>12a</span>
                </div>
              </div>
            `
          : ''}

        <!-- Section 2: Comfort Boost Toolbar -->
        ${this.config.show_boost !== false && Boolean(this.hass?.services?.hvac_fusion?.comfort_boost)
          ? html`
              <div class="boost-section">
                <div class="boost-header">
                  <span class="boost-title">🕒 Temporary Comfort Bump</span>
                  <span class="boost-subtitle">2-hour boost • Decays back to schedule</span>
                </div>
                <div class="boost-controls">
                  <button
                    class="boost-btn boost-btn-warm"
                    @click=${() => this.triggerComfortBoost(ComfortBoostFeeling.TOO_COLD)}
                    title="Applies a temporary +2°F boost that automatically decays back to schedule"
                  >
                    🔥 Warmer (+2°)
                  </button>
                  <button
                    class="boost-btn boost-btn-cool"
                    @click=${() => this.triggerComfortBoost(ComfortBoostFeeling.TOO_HOT)}
                    title="Applies a temporary -2°F cooling boost that automatically decays back to schedule"
                  >
                    ❄️ Cooler (-2°)
                  </button>

                  ${hasBoost
                    ? html`
                        <div class="boost-pill ${currentBoost > 0 ? 'warm' : 'cool'}">
                          <span>${currentBoost > 0 ? '🔥' : '❄️'} ${currentBoost > 0 ? `+${currentBoost}` : currentBoost}°</span>
                          <button
                            class="boost-cancel-btn"
                            @click=${this.clearComfortBoost}
                            title="Cancel temporary boost and return to schedule"
                          >
                            ✕ Cancel
                          </button>
                        </div>
                      `
                    : ''}
                </div>
              </div>
            `
          : ''}

        <!-- Section 3: Expandable Diagnostics & Attributes -->
        ${this.config.show_diagnostics !== false
          ? html`
              <div class="diagnostics-section">
                <button
                  class="diagnostics-toggle-btn"
                  @click=${() => (this.diagnosticsExpanded = !this.diagnosticsExpanded)}
                >
                  <span>ℹ️ Space Details & Diagnostics</span>
                  <span>${this.diagnosticsExpanded ? '▲ Hide' : '▼ Show'}</span>
                </button>

                ${this.diagnosticsExpanded
                  ? html`
                      <div class="diagnostics-drawer">
                        <div class="diag-pills">
                          ${this.renderDiagnosticAttributes(stateObj?.attributes || {})}
                        </div>
                        ${this.renderSensorContributions(stateObj?.attributes || {})}
                      </div>
                    `
                  : ''}
              </div>
            `
          : ''}
      </ha-card>
    `;
  }

  private shouldShowAttribute(attrKey: string): boolean {
    const list = this.config.diagnostic_attributes || DEFAULT_STATUS_DIAGNOSTICS;
    return list.includes(attrKey);
  }

  private renderDiagnosticAttributes(attrs: Record<string, unknown>) {
    const pills = [];
    const pill = (label: string, value: string, color?: string, tooltip?: string) => html`
      <div class="diag-pill" title="${tooltip || `${label}: ${value}`}">
        <span class="diag-label">${label}:</span>
        <span class="diag-value" style="${color ? `color: ${color};` : ''}">${value}</span>
      </div>
    `;

    if (this.shouldShowAttribute('phase')) {
      const rawPhase = String(attrs.phase || 'plateau_maintenance');
      const label = rawPhase.replace(/_/g, ' ').replace(/\b\w/g, (c: string) => c.toUpperCase());
      pills.push(pill('System Phase', label));
    }

    if (this.shouldShowAttribute('active_producer')) {
      const producers: string[] = Array.isArray(attrs.active_producers)
        ? attrs.active_producers
        : attrs.active_producer
        ? String(attrs.active_producer)
            .split(',')
            .map((p: string) => p.trim())
            .filter(Boolean)
        : [];
      const label = producers.length > 1 ? 'Active Producers' : 'Active Producer';
      pills.push(pill(label, producers.length > 0 ? producers.join(', ') : 'None (Idle)'));
    }

    if (this.shouldShowAttribute('rapid_recovery')) {
      const isRapid = Boolean(attrs.rapid_recovery);
      const isSupp = Boolean(attrs.supplemental_active);
      const rem = attrs.rapid_recovery_remaining_minutes;
      if (isRapid) {
        const suffix = typeof rem === 'number' ? ` (${rem}m left)` : '';
        pills.push(pill('Rapid Recovery', `⚡ Active${suffix}`, '#fb923c'));
      } else if (isSupp) {
        pills.push(pill('Rapid Recovery', 'Off (Supplemental Active)', '#fbbf24'));
      } else {
        pills.push(pill('Rapid Recovery', 'Off'));
      }
    }

    if (this.shouldShowAttribute('economic_crossover_temp')) {
      const xover = attrs.economic_crossover_temp;
      const label =
        typeof xover === 'number' && !Number.isNaN(xover)
          ? `${xover.toFixed(1)} °F`
          : 'N/A';
      pills.push(pill('Economic Crossover', label));
    }

    if (this.shouldShowAttribute('temp_confidence_range')) {
      const range = attrs.temp_confidence_range;
      const isDegraded = Boolean(attrs.temp_sensor_degraded);
      if (
        Array.isArray(range) &&
        range.length === 2 &&
        typeof range[0] === 'number' &&
        typeof range[1] === 'number'
      ) {
        const rangeStr = `${range[0].toFixed(1)}–${range[1].toFixed(1)} °F${
          isDegraded ? ' ⚠️ Degraded' : ''
        }`;
        const unc =
          typeof attrs.temp_uncertainty_f === 'number'
            ? ` (max uncertainty ±${attrs.temp_uncertainty_f.toFixed(1)} °F)`
            : '';
        pills.push(
          pill(
            'Temp Range',
            rangeStr,
            isDegraded ? '#fbbf24' : undefined,
            `Estimated confidence interval for the space temperature${unc}${
              isDegraded ? ' — degraded sensor reliability' : ''
            }`
          )
        );
      }
    }

    if (this.shouldShowAttribute('physical_temperature')) {
      const phys = attrs.physical_temperature;
      if (typeof phys === 'number' && !Number.isNaN(phys)) {
        pills.push(
          pill(
            'Space Average',
            `${phys.toFixed(1)} °F`,
            undefined,
            'Average room temperature across the space, without occupancy weighting (used for thermal-mass & cost tracking)'
          )
        );
      }
    }

    if (this.shouldShowAttribute('window_open')) {
      const isOpen = Boolean(attrs.window_open);
      pills.push(
        pill(
          'Window Interlock',
          isOpen ? '⚠️ Open (Paused)' : 'Closed',
          isOpen ? '#f87171' : '#34d399'
        )
      );
    }

    if (this.shouldShowAttribute('explanation') && attrs.explanation) {
      pills.push(pill('Explanation', String(attrs.explanation)));
    }

    if (this.shouldShowAttribute('active_delivery_units')) {
      const units = Array.isArray(attrs.active_delivery_units)
        ? (attrs.active_delivery_units as string[])
        : [];
      pills.push(pill('Delivery Units', units.length > 0 ? units.join(', ') : 'None'));
    }

    if (this.shouldShowAttribute('cycling_emitters')) {
      const cycling = Array.isArray(attrs.cycling_emitters)
        ? (attrs.cycling_emitters as string[])
        : [];
      pills.push(pill('Cycling Emitters', cycling.length > 0 ? cycling.join(', ') : 'None'));
    }

    if (this.shouldShowAttribute('overshoot_standby_emitters')) {
      const standby = Array.isArray(attrs.overshoot_standby_emitters)
        ? (attrs.overshoot_standby_emitters as string[])
        : [];
      pills.push(
        pill(
          'Overshoot Standby',
          standby.length > 0 ? standby.join(', ') : 'None',
          standby.length > 0 ? '#fbbf24' : undefined
        )
      );
    }

    if (this.shouldShowAttribute('in_recovery')) {
      pills.push(pill('Recovery State', Boolean(attrs.in_recovery) ? 'In Recovery' : 'Normal'));
    }

    return pills;
  }

  private getSensorDisplayName(entityId: string): string {
    const st = this.hass?.states?.[entityId];
    return String(st?.attributes?.friendly_name || entityId);
  }

  private formatSensorUncertainty(s: TempSensorContribution, roomDegraded?: boolean): string {
    if (
      roomDegraded ||
      (Array.isArray(s.confidence_range) &&
        s.confidence_range.length === 2 &&
        Math.abs((s.temp_f - s.confidence_range[0]) - (s.confidence_range[1] - s.temp_f)) > 0.3)
    ) {
      return `[${s.confidence_range[0].toFixed(1)}–${s.confidence_range[1].toFixed(1)}°]`;
    }
    return `±${s.sigma_f.toFixed(1)}°`;
  }

  private renderRoomOccupancyBadge(room: RoomSensorContribution) {
    const occ = Number(room.occupied_certainty || 0);
    const unocc = Number(room.unoccupied_certainty || 0);
    if (room.contradiction) {
      return html`<span
        class="occ-badge mixed"
        title="Conflicting occupancy signals (Occupied ${occ}% / Empty ${unocc}%)"
        >Mixed</span
      >`;
    }
    if (occ >= 50) {
      return html`<span class="occ-badge occ" title="Occupied certainty ${occ}%">Occ</span>`;
    }
    if (unocc >= 50) {
      return html`<span
        class="occ-badge empty"
        title="Unoccupied certainty ${unocc}% (allowed to float)"
        >Empty</span
      >`;
    }
    if (occ > 0 || unocc > 0) {
      return html`<span
        class="occ-badge neutral"
        title="Transitioning (Occupied ${occ}% / Empty ${unocc}%)"
        >~</span
      >`;
    }
    if (room.has_occupancy_sensors) {
      return html`<span
        class="occ-badge neutral"
        title="Occupancy settling (neutral weight after restart or sensor unavailable)"
        >—</span
      >`;
    }
    return html`<span class="occ-badge neutral" title="No occupancy sensor in this room">—</span>`;
  }

  private renderSensorContributions(attrs: Record<string, unknown>) {
    if (!this.shouldShowAttribute('temp_sensor_contributions')) {
      return '';
    }
    const rooms: RoomSensorContribution[] = Array.isArray(attrs.temp_sensor_contributions)
      ? attrs.temp_sensor_contributions
      : [];
    if (rooms.length === 0) {
      return '';
    }

    return html`
      <div class="sensor-contrib-section">
        <div class="sensor-contrib-header">
          <span>Temperature Sensors</span>
          <span>Weight</span>
        </div>
        ${rooms.map((room) => {
          const sensors = Array.isArray(room.sensors) ? room.sensors : [];
          const singleSensor = sensors.length === 1 ? sensors[0] : null;
          const pct = Math.max(0, Math.min(100, Number(room.weight_pct || 0)));
          const roomRange =
            Array.isArray(room.confidence_range) && room.confidence_range.length === 2
              ? `${room.confidence_range[0].toFixed(1)}–${room.confidence_range[1].toFixed(1)} °F`
              : '';
          const singleTooltip = singleSensor
            ? `${this.getSensorDisplayName(singleSensor.entity_id)} (${singleSensor.entity_id}) · Range ${singleSensor.confidence_range[0].toFixed(1)}–${singleSensor.confidence_range[1].toFixed(1)} °F${
                singleSensor.outlier_flagged ? ' · Outlier down-weighted' : ''
              }${
                singleSensor.stale_extra_sigma_f && singleSensor.stale_extra_sigma_f > 0
                  ? ` · Stale (+${singleSensor.stale_extra_sigma_f.toFixed(1)}°)`
                  : ''
              }`
            : `${room.room_name} · Range ${roomRange}`;

          return html`
            <div class="sensor-room-group">
              <div class="sensor-room-row" title="${singleTooltip}">
                <div class="sensor-room-name">
                  <span class="sensor-name-truncate">${room.room_name}</span>
                  ${this.renderRoomOccupancyBadge(room)}
                </div>
                <span class="sensor-temp">${Number(room.temp_f).toFixed(1)} °F</span>
                <span class="sensor-sigma ${room.degraded ? 'degraded' : ''}">
                  ${singleSensor
                    ? this.formatSensorUncertainty(singleSensor, room.degraded)
                    : room.degraded
                    ? `[${roomRange.replace(' °F', '°')}] ⚠️`
                    : ''}
                </span>
                <div class="weight-bar-track">
                  <div
                    class="weight-bar-fill ${room.degraded ? 'degraded' : ''}"
                    style="width: ${pct}%;"
                  ></div>
                </div>
                <span class="weight-pct">${Math.round(pct)}%</span>
              </div>

              ${!singleSensor
                ? sensors.map((s) => {
                    const sName = this.getSensorDisplayName(s.entity_id);
                    const sTip = `${sName} (${s.entity_id}) · ${s.kind} · Range ${s.confidence_range[0].toFixed(1)}–${s.confidence_range[1].toFixed(1)} °F · ${s.room_weight_pct.toFixed(0)}% of room (${s.weight_pct.toFixed(0)}% of space)${
                      s.outlier_flagged ? ' · Outlier' : ''
                    }`;
                    return html`
                      <div class="sensor-subrow" title="${sTip}">
                        <span class="sensor-subrow-name">
                          ${sName}${s.outlier_flagged
                            ? html`<span class="sensor-flag">outlier</span>`
                            : ''}
                        </span>
                        <span>${Number(s.temp_f).toFixed(1)} °F</span>
                        <span class="sensor-sigma ${room.degraded ? 'degraded' : ''}">
                          ${this.formatSensorUncertainty(s, room.degraded)}
                        </span>
                        <span class="weight-pct">${Math.round(Number(s.weight_pct || 0))}%</span>
                      </div>
                    `;
                  })
                : ''}
            </div>
          `;
        })}
      </div>
    `;
  }
}

if (!customElements.get('hvac-fusion-status-card')) {
  customElements.define('hvac-fusion-status-card', HvacFusionStatusCard);
}
