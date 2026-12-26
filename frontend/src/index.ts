/**
 * HVAC Fusion Lovelace Card Suite
 *
 * Bundles:
 * 1. schedule-preset-card: 7-day interactive schedule calendar editor
 * 2. hvac-fusion-status-card: Unified space status card (24h schedule, comfort bump, diagnostics)
 * 3. hvac-fusion-system-card: Coordinator-level system card (crossover, costs & savings, producers)
 */

import './schedule-preset-card';
import './hvac-fusion-status-card';
import './hvac-fusion-system-card';
import type { HomeAssistant } from './types';

export * from './types';

// Custom card registrations and suggestions for Home Assistant card picker
window.customCards = window.customCards || [];

// 1. 7-Day Schedule Editor Card
window.customCards.push({
  type: 'schedule-preset-card',
  name: 'Climate Preset Schedule Card',
  description:
    'Visual 7-day schedule editor for climate dual-setpoints and native HA schedule entities.',
  preview: true
});

// 2. Standalone Status Card
window.customCards.push({
  type: 'hvac-fusion-status-card',
  name: 'HVAC Fusion Status Card',
  description:
    'Unified space status card with 24-hour preset schedule, temporary comfort bump, and room diagnostics.',
  preview: true,
  getEntitySuggestion: (hass: HomeAssistant, entityId: string) => {
    const state = hass?.states?.[entityId];
    if (!entityId.startsWith('climate.') || state?.attributes?.current_boost === undefined) {
      return null;
    }
    return {
      config: {
        type: 'custom:hvac-fusion-status-card',
        entity: entityId
      }
    };
  }
});

// 3. 2-Card Stack Suggestion: Native Tile + HVAC Fusion Status Card
window.customCards.push({
  type: 'hvac-fusion-space-stack',
  name: 'HVAC Fusion Space Stack (Tile + Status)',
  description:
    'Pre-configured 2-card vertical stack: Native Tile Card (thermostat & presets) + HVAC Fusion Status Card.',
  preview: true,
  getEntitySuggestion: (hass: HomeAssistant, entityId: string) => {
    const state = hass?.states?.[entityId];
    if (!entityId.startsWith('climate.') || state?.attributes?.current_boost === undefined) {
      return null;
    }
    return {
      config: {
        type: 'vertical-stack',
        cards: [
          {
            type: 'tile',
            entity: entityId,
            features: [
              {
                type: 'climate-preset-modes',
                style: 'dropdown'
              }
            ]
          },
          {
            type: 'custom:hvac-fusion-status-card',
            entity: entityId
          }
        ]
      }
    };
  }
});

// 4. System-Level Coordinator Card
window.customCards.push({
  type: 'hvac-fusion-system-card',
  name: 'HVAC Fusion System Card',
  description:
    'System-level overview with economic crossover, cost & baseline savings, producer states, and diagnostics.',
  preview: true,
  getEntitySuggestion: (hass: HomeAssistant, entityId: string) => {
    const states = hass?.states || {};
    const attrs = states[entityId]?.attributes;
    if (!entityId.startsWith('sensor.') || !attrs) {
      return null;
    }
    const isSystemOrProducer =
      attrs.break_even_cop !== undefined ||
      (attrs.producer_id !== undefined && attrs.producer_type !== undefined) ||
      attrs.fossil_fuel_baseline_cost_per_hr !== undefined ||
      attrs.savings_vs_fossil_fuel_total !== undefined;
    if (!isSystemOrProducer) {
      return null;
    }
    const primaryEntity =
      attrs.break_even_cop !== undefined
        ? entityId
        : Object.keys(states).find(
            (id) =>
              id.startsWith('sensor.') &&
              states[id]?.attributes?.break_even_cop !== undefined
          ) || entityId;
    return {
      config: {
        type: 'custom:hvac-fusion-system-card',
        entity: primaryEntity
      }
    };
  }
});
