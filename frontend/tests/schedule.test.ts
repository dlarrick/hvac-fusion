import test from 'node:test';
import assert from 'node:assert/strict';

import {
  DAYS_OF_WEEK,
  HAScheduleItem,
  HvacMode,
  InternalBlock,
  ScheduleDay
} from '../src/types';
import { minutesToTimeString, timeStringToMinutes } from '../src/utils/time';
import {
  carveBlockIntoDay,
  copyBlockToDays,
  emptyWeekBlocks,
  resizeBlockInDay,
  splitBlockInDay
} from '../src/utils/schedule-geometry';
import {
  convertToHABlocks,
  convertToInternalBlocks,
  findScheduleInList,
  isForeignSchedule
} from '../src/services/ha-schedule';

function assertDayInvariants(blocks: readonly InternalBlock[], label: string): void {
  for (let i = 0; i < blocks.length; i++) {
    const b = blocks[i];
    assert.ok(
      b.startMinutes >= 0 && b.endMinutes <= 1440 && b.startMinutes < b.endMinutes,
      `${label}: invalid span ${b.startMinutes}..${b.endMinutes}`
    );
    if (i > 0) {
      assert.ok(
        blocks[i - 1].endMinutes <= b.startMinutes,
        `${label}: overlap/disorder ${blocks[i - 1].endMinutes} > ${b.startMinutes}`
      );
    }
  }
}

function totalCoverageMinutes(blocks: readonly InternalBlock[]): number {
  return blocks.reduce((acc, b) => acc + (b.endMinutes - b.startMinutes), 0);
}

test('timeStringToMinutes maps HA end-of-day 23:59:59 to 1440 without midnight OFF gap', () => {
  assert.equal(timeStringToMinutes('00:00:00'), 0);
  assert.equal(timeStringToMinutes('24:00:00'), 1440);
  assert.equal(timeStringToMinutes('23:59:59'), 1440);
  assert.equal(timeStringToMinutes('23:59:00'), 1439);
  assert.equal(minutesToTimeString(1440), '24:00:00');

  const haItem: HAScheduleItem = {
    id: 'ff_occ',
    name: 'FF Occupied',
    monday: [
      {
        from: '00:00:00',
        to: '23:59:59',
        data: { hvac_mode: 'heat_cool', heat_to: 68, cool_to: 74 }
      }
    ]
  };
  const internal = convertToInternalBlocks(haItem);
  assert.equal(internal.monday[0].endMinutes, 1440);
  const roundTripped = convertToHABlocks(internal);
  assert.equal(roundTripped.monday[0].to, '24:00:00');
});

test('copyBlockToDays carves overlapping 24h blocks instead of deleting them', () => {
  const week = emptyWeekBlocks<InternalBlock>();
  for (const day of DAYS_OF_WEEK) {
    week[day] = [
      {
        id: `${day}_all`,
        day,
        startMinutes: 0,
        endMinutes: 1440,
        hvac_mode: HvacMode.HEAT_COOL,
        heat_to: 66,
        cool_to: 76
      }
    ];
  }

  const morningBlock: InternalBlock = {
    id: 'src_morning',
    day: 'monday',
    startMinutes: 420, // 07:00
    endMinutes: 540, // 09:00
    hvac_mode: HvacMode.HEAT,
    heat_to: 70,
    cool_to: 74
  };

  const copied = copyBlockToDays(week, morningBlock, 'weekdays', 1000);
  // Input week must remain unmutated
  assert.equal(week.tuesday.length, 1);

  for (const day of ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'] as ScheduleDay[]) {
    assertDayInvariants(copied[day], `copy:${day}`);
    assert.equal(totalCoverageMinutes(copied[day]), 1440, `${day} lost 24h coverage`);
    assert.equal(copied[day].length, 3);
    assert.deepEqual(
      copied[day].map((b) => [b.startMinutes, b.endMinutes, b.heat_to]),
      [
        [0, 420, 66],
        [420, 540, 70],
        [540, 1440, 66]
      ]
    );
  }
  // Weekend untouched
  assert.equal(copied.saturday.length, 1);
  assert.equal(copied.saturday[0].heat_to, 66);
});

test('geometry operations preserve 24h coverage, ordering, non-overlap, and immutability', () => {
  const fullDay: InternalBlock[] = [
    {
      id: 'mon_0',
      day: 'monday',
      startMinutes: 0,
      endMinutes: 1440,
      hvac_mode: HvacMode.HEAT_COOL,
      heat_to: 66,
      cool_to: 76
    }
  ];

  const carved = carveBlockIntoDay(fullDay, 'monday', 360, 600, 100);
  assertDayInvariants(carved, 'carve');
  assert.equal(totalCoverageMinutes(carved), 1440);
  assert.equal(carved.length, 3);

  const split = splitBlockInDay(carved, carved[1].id, 'monday', 480, 200);
  assertDayInvariants(split, 'split');
  assert.equal(totalCoverageMinutes(split), 1440);
  assert.equal(split.length, 4);

  const resized = resizeBlockInDay(split, split[1].id, 'resize-end', 510, split[2].id);
  assertDayInvariants(resized, 'resize');
  assert.equal(totalCoverageMinutes(resized), 1440);
  assert.equal(fullDay[0].endMinutes, 1440);
});

test('isForeignSchedule flags mixed climate/non-climate schedules as foreign and allows blank schedules', () => {
  const blank: HAScheduleItem = { id: 'blank', name: 'Blank', monday: [] };
  assert.equal(isForeignSchedule(blank), false);

  const pureClimate: HAScheduleItem = {
    id: 'climate',
    name: 'Climate',
    monday: [
      { from: '00:00:00', to: '24:00:00', data: { hvac_mode: 'heat', heat_to: 68 } }
    ]
  };
  assert.equal(isForeignSchedule(pureClimate), false);

  const mixed: HAScheduleItem = {
    id: 'mixed',
    name: 'Mixed',
    monday: [
      { from: '00:00:00', to: '08:00:00', data: { hvac_mode: 'heat', heat_to: 68 } },
      { from: '08:00:00', to: '18:00:00', data: { brightness: 200 } }
    ]
  };
  assert.equal(isForeignSchedule(mixed), true);
});

test('convertToHABlocks strips stale legacy payload aliases when switching modes', () => {
  const week = emptyWeekBlocks<InternalBlock>();
  week.monday = [
    {
      id: 'b1',
      day: 'monday',
      startMinutes: 0,
      endMinutes: 1440,
      hvac_mode: HvacMode.HEAT,
      heat_to: 69,
      cool_to: 75,
      originalData: {
        mode: 'cool',
        temperature: 72,
        target_temp_low: 65,
        target_temp_high: 78,
        cool_to: 75
      }
    }
  ];
  const ha = convertToHABlocks(week);
  const data = ha.monday[0].data as Record<string, unknown>;
  assert.equal(data.hvac_mode, 'heat');
  assert.equal(data.heat_to, 69);
  assert.equal('cool_to' in data, false);
  assert.equal('mode' in data, false);
  assert.equal('temperature' in data, false);
  assert.equal('target_temp_low' in data, false);
  assert.equal('target_temp_high' in data, false);
});

test('findScheduleInList resolves renamed schedules strictly via Entity Registry unique_id', async () => {
  const list: HAScheduleItem[] = [
    { id: 'orig_storage_uid', name: 'Original Name' },
    { id: 'renamed_slug', name: 'Decoy Collision' }
  ];
  const mockHass = {
    callWS: async (msg: { type: string; entity_id: string }) => {
      if (msg.type === 'config/entity_registry/get' && msg.entity_id === 'schedule.renamed_slug') {
        return { unique_id: 'orig_storage_uid' };
      }
      if (msg.type === 'config/entity_registry/get' && msg.entity_id === 'schedule.ghost') {
        return { unique_id: 'nonexistent_uid' };
      }
      throw new Error('not found');
    }
  } as unknown as Parameters<typeof findScheduleInList>[2];

  const matched = await findScheduleInList(list, 'schedule.renamed_slug', mockHass);
  assert.equal(matched?.id, 'orig_storage_uid');

  // If registry returns a unique_id not in storage list, must return undefined (not guess by slug)
  const ghost = await findScheduleInList(list, 'schedule.ghost', mockHass);
  assert.equal(ghost, undefined);
});
