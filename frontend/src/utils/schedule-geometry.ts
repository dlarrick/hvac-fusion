import { DAYS_OF_WEEK, HvacMode, InternalBlock, ScheduleDay } from '../types';
import { formatTimeDisplay } from './time';

/** Return a freshly allocated 7-day map with empty arrays. */
export function emptyWeekBlocks<T>(): Record<ScheduleDay, T[]> {
  return {
    monday: [],
    tuesday: [],
    wednesday: [],
    thursday: [],
    friday: [],
    saturday: [],
    sunday: []
  };
}

/** Return today's 0-based index where Monday = 0 and Sunday = 6. */
export function getTodayIndex(now: Date = new Date()): number {
  return (now.getDay() + 6) % 7;
}

/** Build a human-readable tooltip for a schedule timeblock. */
export function formatBlockTooltip(block: InternalBlock): string {
  const timeRange = `${formatTimeDisplay(block.startMinutes)} – ${formatTimeDisplay(block.endMinutes)}`;
  if (block.isGeneric) {
    return `Non-Climate Block: No HVAC targets (${timeRange})`;
  }
  if (block.hvac_mode === HvacMode.HEAT_COOL) {
    return `Dual: Heat ${block.heat_to}°, Cool ${block.cool_to}° (${timeRange})`;
  }
  if (block.hvac_mode === HvacMode.HEAT) {
    return `Heat: ${block.heat_to}° (${timeRange})`;
  }
  if (block.hvac_mode === HvacMode.COOL) {
    return `Cool: ${block.cool_to}° (${timeRange})`;
  }
  return `Off (${timeRange})`;
}

/**
 * Purely carve `[carveStart, carveEnd)` into a day's block list,
 * splitting/truncating any overlapping blocks and inserting a new block.
 */
export function carveBlockIntoDay(
  blockList: readonly InternalBlock[],
  day: ScheduleDay,
  carveStart: number,
  carveEnd: number,
  nowTs: number = Date.now()
): InternalBlock[] {
  const nextBlocks: InternalBlock[] = [];
  const intersected = blockList.find(
    (b) => b.startMinutes < carveEnd && b.endMinutes > carveStart
  );

  for (const b of blockList) {
    if (b.endMinutes <= carveStart || b.startMinutes >= carveEnd) {
      nextBlocks.push(b);
    } else if (b.startMinutes < carveStart && b.endMinutes > carveEnd) {
      nextBlocks.push({
        ...b,
        id: `${b.day}_block_${nowTs}_left`,
        endMinutes: carveStart
      });
      nextBlocks.push({
        ...b,
        id: `${b.day}_block_${nowTs}_right`,
        startMinutes: carveEnd
      });
    } else if (b.startMinutes < carveStart && b.endMinutes > carveStart && b.endMinutes <= carveEnd) {
      nextBlocks.push({ ...b, endMinutes: carveStart });
    } else if (b.startMinutes >= carveStart && b.startMinutes < carveEnd && b.endMinutes > carveEnd) {
      nextBlocks.push({ ...b, startMinutes: carveEnd });
    }
  }

  nextBlocks.push({
    id: `${day}_block_${nowTs}`,
    day,
    startMinutes: carveStart,
    endMinutes: carveEnd,
    hvac_mode: intersected?.hvac_mode ?? HvacMode.HEAT_COOL,
    heat_to: intersected?.heat_to ?? 68,
    cool_to: intersected?.cool_to ?? 74
  });

  return nextBlocks.sort((a, b) => a.startMinutes - b.startMinutes);
}

/** Purely split a block in a day at `splitMinute` without mutating input objects. */
export function splitBlockInDay(
  blockList: readonly InternalBlock[],
  blockId: string,
  day: ScheduleDay,
  splitMinute: number,
  nowTs: number = Date.now()
): InternalBlock[] {
  const index = blockList.findIndex((b) => b.id === blockId);
  if (index === -1) return [...blockList];

  const original = blockList[index];
  if (splitMinute <= original.startMinutes || splitMinute >= original.endMinutes) {
    return [...blockList];
  }

  const firstPiece: InternalBlock = { ...original, endMinutes: splitMinute };
  const secondPiece: InternalBlock = {
    ...original,
    id: `${day}_block_${nowTs}`,
    startMinutes: splitMinute
  };

  return [
    ...blockList.slice(0, index),
    firstPiece,
    secondPiece,
    ...blockList.slice(index + 1)
  ].sort((a, b) => a.startMinutes - b.startMinutes);
}

/** Purely resize a block boundary (and optional abutting neighbor) in lock-step. */
export function resizeBlockInDay(
  blockList: readonly InternalBlock[],
  blockId: string,
  edge: 'resize-start' | 'resize-end',
  nextMinute: number,
  abuttingBlockId?: string
): InternalBlock[] {
  return blockList.map((b) => {
    if (b.id === blockId) {
      return edge === 'resize-start'
        ? { ...b, startMinutes: nextMinute }
        : { ...b, endMinutes: nextMinute };
    }
    if (abuttingBlockId && b.id === abuttingBlockId) {
      return edge === 'resize-start'
        ? { ...b, endMinutes: nextMinute }
        : { ...b, startMinutes: nextMinute };
    }
    return b;
  });
}

/** Purely copy a block to weekdays, weekend, or all 7 days, replacing overlapping spans. */
export function copyBlockToDays(
  blocksByDay: Record<ScheduleDay, InternalBlock[]>,
  block: InternalBlock,
  target: 'weekdays' | 'weekend' | 'all',
  nowTs: number = Date.now()
): Record<ScheduleDay, InternalBlock[]> {
  const targetDays: ScheduleDay[] =
    target === 'weekdays'
      ? ['monday', 'tuesday', 'wednesday', 'thursday', 'friday']
      : target === 'weekend'
        ? ['saturday', 'sunday']
        : DAYS_OF_WEEK;

  const nextBlocks: Record<ScheduleDay, InternalBlock[]> = { ...blocksByDay };
  for (const day of targetDays) {
    const copy: InternalBlock = {
      ...block,
      id: `${day}_block_${nowTs}_${Math.random()}`,
      day
    };
    const carved: InternalBlock[] = [];
    for (const b of nextBlocks[day]) {
      if (b.endMinutes <= copy.startMinutes || b.startMinutes >= copy.endMinutes) {
        carved.push(b);
      } else if (b.startMinutes < copy.startMinutes && b.endMinutes > copy.endMinutes) {
        carved.push({
          ...b,
          id: `${day}_block_${nowTs}_left_${Math.random()}`,
          endMinutes: copy.startMinutes
        });
        carved.push({
          ...b,
          id: `${day}_block_${nowTs}_right_${Math.random()}`,
          startMinutes: copy.endMinutes
        });
      } else if (b.startMinutes < copy.startMinutes && b.endMinutes > copy.startMinutes) {
        carved.push({ ...b, endMinutes: copy.startMinutes });
      } else if (b.startMinutes < copy.endMinutes && b.endMinutes > copy.endMinutes) {
        carved.push({ ...b, startMinutes: copy.endMinutes });
      }
    }
    carved.push(copy);
    nextBlocks[day] = carved.sort((a, b) => a.startMinutes - b.startMinutes);
  }
  return nextBlocks;
}
