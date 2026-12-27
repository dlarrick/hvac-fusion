export type ScheduleDay =
  | 'monday'
  | 'tuesday'
  | 'wednesday'
  | 'thursday'
  | 'friday'
  | 'saturday'
  | 'sunday';

export const DAYS_OF_WEEK: ScheduleDay[] = [
  'monday',
  'tuesday',
  'wednesday',
  'thursday',
  'friday',
  'saturday',
  'sunday'
];

export const DAY_LABELS: Record<ScheduleDay, { short: string; full: string }> = {
  monday: { short: 'Mon', full: 'Monday' },
  tuesday: { short: 'Tue', full: 'Tuesday' },
  wednesday: { short: 'Wed', full: 'Wednesday' },
  thursday: { short: 'Thu', full: 'Thursday' },
  friday: { short: 'Fri', full: 'Friday' },
  saturday: { short: 'Sat', full: 'Saturday' },
  sunday: { short: 'Sun', full: 'Sunday' }
};

export const HvacMode = {
  HEAT_COOL: 'heat_cool',
  HEAT: 'heat',
  COOL: 'cool',
  OFF: 'off'
} as const;

export type HvacModeValue = (typeof HvacMode)[keyof typeof HvacMode];

export const ComfortBoostFeeling = {
  TOO_COLD: 'too_cold',
  TOO_HOT: 'too_hot'
} as const;

export type ComfortBoostFeelingValue =
  (typeof ComfortBoostFeeling)[keyof typeof ComfortBoostFeeling];

export const OutdoorTempSource = {
  PRIMARY: 'primary',
  FALLBACK: 'fallback',
  CACHED: 'cached',
  UNAVAILABLE: 'unavailable'
} as const;

export interface ScheduleBlockData {
  hvac_mode?: HvacModeValue | string;
  mode?: string;
  heat_to?: number;
  cool_to?: number;
  target_temp_low?: number;
  target_temp_high?: number;
  temperature?: number;
  [key: string]: unknown;
}

export interface HAScheduleBlock {
  from: string; // "HH:MM:SS" or "HH:MM"
  to: string; // "HH:MM:SS" or "HH:MM"
  data?: ScheduleBlockData;
}

export interface HAScheduleItem {
  id: string;
  name: string;
  icon?: string;
  monday?: HAScheduleBlock[];
  tuesday?: HAScheduleBlock[];
  wednesday?: HAScheduleBlock[];
  thursday?: HAScheduleBlock[];
  friday?: HAScheduleBlock[];
  saturday?: HAScheduleBlock[];
  sunday?: HAScheduleBlock[];
}

export interface CardConfig {
  type: string;
  entity?: string;
  title?: string;
  step_size?: number; // snapping in minutes, default 15
  temperature_unit?: '°F' | '°C';
  min_deadband?: number; // default 2°F / 1°C
  min_temp?: number;
  max_temp?: number;
  compact?: boolean;
}

export interface StatusCardConfig extends CardConfig {
  show_schedule?: boolean;
  show_boost?: boolean;
  show_diagnostics?: boolean;
  diagnostics_expanded_by_default?: boolean;
  diagnostic_attributes?: string[];
}

export interface SystemCardConfig {
  type: string;
  entity: string; // Primary economic_crossover_temperature sensor
  title?: string;
  cost_rate_entity?: string;
  savings_entity?: string;
  producer_entities?: string[];
  show_costs?: boolean;
  show_producers?: boolean;
  show_diagnostics?: boolean;
  diagnostics_expanded_by_default?: boolean;
  diagnostic_attributes?: string[];
}

export const DispatchEfficiencyStatus = {
  OPTIMIZED: 'optimized',
  RAPID_RECOVERY: 'rapid_recovery',
  SUBOPTIMAL: 'suboptimal'
} as const;

export const ProducerState = {
  IDLE: 'idle',
  HEATING: 'heating',
  COOLING: 'cooling',
  LOCKED_OUT: 'locked_out',
  OFFLINE: 'offline'
} as const;

export const ActiveSourceType = {
  HEAT_PUMP: 'heat_pump',
  FOSSIL: 'fossil',
  HYBRID: 'hybrid'
} as const;

export const ProducerType = {
  INVERTER_HEAT_PUMP: 'inverter_heat_pump'
} as const;

export interface TempSensorContribution {
  entity_id: string;
  kind: string;
  temp_f: number;
  sigma_f: number;
  confidence_range: [number, number];
  weight_pct: number;
  room_weight_pct: number;
  stale_extra_sigma_f?: number;
  outlier_flagged?: boolean;
}

export interface RoomSensorContribution {
  room_id: string;
  room_name: string;
  temp_f: number;
  confidence_range: [number, number];
  weight_pct: number;
  occupied_certainty: number;
  unoccupied_certainty: number;
  contradiction?: boolean;
  degraded?: boolean;
  has_occupancy_sensors?: boolean;
  sensors: TempSensorContribution[];
}

export const DEFAULT_STATUS_DIAGNOSTICS: readonly string[] = [
  'phase',
  'active_producer',
  'economic_crossover_temp',
  'temp_confidence_range',
  'temp_sensor_contributions',
  'explanation',
  'window_open'
];

export const DEFAULT_SYSTEM_DIAGNOSTICS: readonly string[] = [
  'system_phase',
  'outdoor_temp_source',
  'dispatch_overhead_reason',
  'cumulative_estimated_cost'
];

export interface InternalBlock {
  id: string;
  day: ScheduleDay;
  startMinutes: number; // 0 to 1440
  endMinutes: number; // 0 to 1440
  hvac_mode: HvacModeValue;
  heat_to: number;
  cool_to: number;
  isGeneric?: boolean;
  originalData?: Record<string, unknown>;
}

export interface HassEntity {
  entity_id?: string;
  state: string;
  attributes: Record<string, unknown>;
  last_changed?: string;
  last_updated?: string;
}

export interface HomeAssistant {
  states: Record<string, HassEntity>;
  services?: Record<string, Record<string, unknown>>;
  config: {
    unit_system?: {
      temperature?: string;
    };
    [key: string]: unknown;
  };
  callWS<T = unknown>(params: { type: string; [key: string]: unknown }): Promise<T>;
  callService(
    domain: string,
    service: string,
    serviceData?: Record<string, unknown>
  ): Promise<unknown>;
}

export interface CustomCardEntry {
  type: string;
  name: string;
  description: string;
  preview?: boolean;
  getEntitySuggestion?: (
    hass: HomeAssistant,
    entityId: string
  ) => { config: Record<string, unknown> } | null;
}

declare global {
  interface Window {
    customCards?: CustomCardEntry[];
  }
}
