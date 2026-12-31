import {
  DAYS_OF_WEEK,
  HAScheduleBlock,
  HAScheduleItem,
  HomeAssistant,
  HvacMode,
  HvacModeValue,
  InternalBlock,
  ScheduleDay
} from '../types';
import { emptyWeekBlocks } from '../utils/schedule-geometry';
import { minutesToTimeString, timeStringToMinutes } from '../utils/time';

// Global broadcast channel & window event bus for synchronizing schedule cards
let syncChannel: BroadcastChannel | null = null;
try {
  if (typeof window !== 'undefined' && typeof BroadcastChannel !== 'undefined') {
    syncChannel = new BroadcastChannel('ha-schedule-sync-bus');
  }
} catch {
  // BroadcastChannel unavailable in older environments
}

let activeSubscribers = 0;
let pollTimer: ReturnType<typeof setInterval> | null = null;
const lastKnownHashes = new Map<string, string>();
let latestHass: HomeAssistant | null = null;

export async function checkSchedulesForChanges(): Promise<void> {
  if (!latestHass) return;
  if (typeof document !== 'undefined' && document.hidden) return;

  try {
    const list = await latestHass.callWS<HAScheduleItem[]>({ type: 'schedule/list' });
    if (!list) return;

    for (const item of list) {
      const currentHash = JSON.stringify(item);
      const prevHash = lastKnownHashes.get(item.id);
      if (prevHash && prevHash !== currentHash) {
        lastKnownHashes.set(item.id, currentHash);
        notifyScheduleUpdated(item.id);
      } else {
        lastKnownHashes.set(item.id, currentHash);
      }
    }
  } catch {
    // Ignore WebSocket error during background poll
  }
}

function startPolling(): void {
  if (pollTimer) return;
  pollTimer = setInterval(checkSchedulesForChanges, 15000);
}

function stopPolling(): void {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && activeSubscribers > 0) {
      checkSchedulesForChanges();
    }
  });
}

export function notifyScheduleUpdated(scheduleId: string): void {
  // 1. Dispatch custom DOM event on window for components in current document
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent('ha-schedule-updated', {
        detail: { scheduleId }
      })
    );
  }
  // 2. Broadcast across tabs/windows
  if (syncChannel) {
    try {
      syncChannel.postMessage({ type: 'schedule-updated', scheduleId });
    } catch {
      // Ignore
    }
  }
}

export function subscribeScheduleUpdates(callback: (scheduleId?: string) => void): () => void {
  activeSubscribers++;
  startPolling();

  const windowHandler = (e: Event) => {
    const detail = (e as CustomEvent).detail;
    callback(detail?.scheduleId);
  };

  const channelHandler = (e: MessageEvent) => {
    if (e.data?.type === 'schedule-updated') {
      callback(e.data?.scheduleId);
    }
  };

  if (typeof window !== 'undefined') {
    window.addEventListener('ha-schedule-updated', windowHandler);
  }
  if (syncChannel) {
    syncChannel.addEventListener('message', channelHandler);
  }

  return () => {
    activeSubscribers = Math.max(0, activeSubscribers - 1);
    if (activeSubscribers === 0) {
      stopPolling();
    }
    if (typeof window !== 'undefined') {
      window.removeEventListener('ha-schedule-updated', windowHandler);
    }
    if (syncChannel) {
      syncChannel.removeEventListener('message', channelHandler);
    }
  };
}

export async function fetchScheduleList(hass: HomeAssistant): Promise<HAScheduleItem[]> {
  latestHass = hass;
  try {
    const list = await hass.callWS<HAScheduleItem[]>({ type: 'schedule/list' });
    if (list) {
      for (const item of list) {
        const currentHash = JSON.stringify(item);
        const prevHash = lastKnownHashes.get(item.id);
        lastKnownHashes.set(item.id, currentHash);
        if (prevHash && prevHash !== currentHash) {
          notifyScheduleUpdated(item.id);
        }
      }
    }
    return list || [];
  } catch (err) {
    console.warn('[schedule-preset-card] Failed to fetch schedule list via WebSocket:', err);
    return [];
  }
}

export async function updateHASchedule(
  hass: HomeAssistant,
  scheduleId: string,
  name: string,
  days: Record<ScheduleDay, HAScheduleBlock[]>,
  icon?: string
): Promise<void> {
  latestHass = hass;
  const payload: { type: string; [key: string]: unknown } = {
    type: 'schedule/update',
    schedule_id: scheduleId,
    name,
    ...days
  };
  if (icon) {
    payload.icon = icon;
  }
  await hass.callWS(payload);
  const simulated = { id: scheduleId, name, icon, ...days };
  lastKnownHashes.set(scheduleId, JSON.stringify(simulated));
  notifyScheduleUpdated(scheduleId);
}

export function isClimatePayload(data: unknown): boolean {
  if (!data || typeof data !== 'object') return false;
  const rec = data as Record<string, unknown>;
  return (
    rec.hvac_mode !== undefined ||
    rec.mode !== undefined ||
    rec.heat_to !== undefined ||
    rec.cool_to !== undefined ||
    rec.target_temp_low !== undefined ||
    rec.target_temp_high !== undefined ||
    rec.temperature !== undefined
  );
}

export function isForeignSchedule(scheduleItem: HAScheduleItem | undefined): boolean {
  if (!scheduleItem) return false;
  let totalBlocks = 0;
  let climateBlocks = 0;

  for (const day of DAYS_OF_WEEK) {
    const rawBlocks = scheduleItem[day] || [];
    totalBlocks += rawBlocks.length;
    for (const b of rawBlocks) {
      if (isClimatePayload(b.data)) {
        climateBlocks++;
      }
    }
  }

  // A brand new, 100% blank schedule has 0 blocks and is NOT foreign (fully editable)
  if (totalBlocks === 0) return false;

  // Has entries, and at least one lacks climate/HVAC payload -> foreign (matches Python schedule_io.py)
  return climateBlocks < totalBlocks;
}

export async function findScheduleInList(
  list: HAScheduleItem[],
  entityId: string | null | undefined,
  hass?: HomeAssistant | null
): Promise<HAScheduleItem | undefined> {
  if (!list || list.length === 0 || !entityId) return undefined;

  const fullEntityId = entityId.startsWith('schedule.') ? entityId : `schedule.${entityId}`;
  const shortId = entityId.replace(/^schedule\./, '');

  // 1. Always resolve via Home Assistant Entity Registry first: entity_id -> unique_id (= storage ID).
  //    Never assume storage_id == shortId when an entity has been renamed.
  if (hass) {
    try {
      const entry = await hass.callWS<{ unique_id?: string }>({
        type: 'config/entity_registry/get',
        entity_id: fullEntityId
      });
      if (entry?.unique_id) {
        const match = list.find((s) => s.id === entry.unique_id);
        if (match) return match;
        return undefined;
      }
    } catch {
      // Entity not in registry (e.g. YAML schedule or mock environment) -> fall back below
    }
  }

  // 2. Fallback when no registry entry was available (direct storage ID match)
  return list.find((s) => s.id === fullEntityId || s.id === shortId);
}

const VALID_HVAC_MODES: ReadonlySet<string> = new Set(Object.values(HvacMode));

export function convertToInternalBlocks(
  scheduleItem: HAScheduleItem | undefined
): Record<ScheduleDay, InternalBlock[]> {
  const result = emptyWeekBlocks<InternalBlock>();

  if (!scheduleItem) return result;

  for (const day of DAYS_OF_WEEK) {
    const rawBlocks = scheduleItem[day] || [];
    result[day] = rawBlocks.map((b, index) => {
      const data = b.data || {};
      const hasClimate = isClimatePayload(data);

      const rawMode = String(
        data.hvac_mode || data.mode || (hasClimate ? HvacMode.HEAT_COOL : HvacMode.OFF)
      ).toLowerCase();
      const mode: HvacModeValue = VALID_HVAC_MODES.has(rawMode)
        ? (rawMode as HvacModeValue)
        : HvacMode.HEAT_COOL;

      const heat = data.heat_to ?? data.target_temp_low ?? data.temperature ?? 68;
      const cool = data.cool_to ?? data.target_temp_high ?? 74;

      return {
        id: `${day}_block_${index}_${Date.now()}`,
        day,
        startMinutes: timeStringToMinutes(b.from),
        endMinutes: timeStringToMinutes(b.to),
        hvac_mode: mode,
        heat_to: Number(heat),
        cool_to: Number(cool),
        isGeneric: !hasClimate,
        originalData: data
      };
    });
  }

  return result;
}

export function convertToHABlocks(
  blocksByDay: Record<ScheduleDay, InternalBlock[]>
): Record<ScheduleDay, HAScheduleBlock[]> {
  const result = emptyWeekBlocks<HAScheduleBlock>();

  for (const day of DAYS_OF_WEEK) {
    // 1. Only keep valid blocks with duration >= 1 minute
    const valid = blocksByDay[day].filter((b) => b.endMinutes > b.startMinutes);
    // 2. Sort strictly by startMinutes
    valid.sort((a, b) => a.startMinutes - b.startMinutes);

    // 3. Guarantee strictly non-overlapping intervals
    const sanitized: InternalBlock[] = [];
    for (const b of valid) {
      if (sanitized.length > 0) {
        const prev = sanitized[sanitized.length - 1];
        if (prev.endMinutes > b.startMinutes) {
          prev.endMinutes = b.startMinutes;
          if (prev.endMinutes <= prev.startMinutes) {
            sanitized.pop();
          }
        }
      }
      if (b.endMinutes > b.startMinutes) {
        sanitized.push({ ...b });
      }
    }

    result[day] = sanitized.map((block) => {
      const dataPayload: Record<string, unknown> = {
        ...(block.originalData || {}),
        hvac_mode: block.hvac_mode
      };
      // Strip legacy aliases so stale keys cannot contradict canonical hvac_mode/heat_to/cool_to
      delete dataPayload.mode;
      delete dataPayload.temperature;
      delete dataPayload.target_temp_low;
      delete dataPayload.target_temp_high;

      if (block.hvac_mode === HvacMode.HEAT_COOL) {
        dataPayload.heat_to = block.heat_to;
        dataPayload.cool_to = block.cool_to;
      } else if (block.hvac_mode === HvacMode.HEAT) {
        dataPayload.heat_to = block.heat_to;
        delete dataPayload.cool_to;
      } else if (block.hvac_mode === HvacMode.COOL) {
        dataPayload.cool_to = block.cool_to;
        delete dataPayload.heat_to;
      } else if (block.hvac_mode === HvacMode.OFF) {
        delete dataPayload.heat_to;
        delete dataPayload.cool_to;
      }

      return {
        from: minutesToTimeString(block.startMinutes),
        to: minutesToTimeString(block.endMinutes),
        data: dataPayload
      };
    });
  }

  return result;
}
