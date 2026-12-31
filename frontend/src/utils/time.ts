export function timeStringToMinutes(timeStr: string): number {
  if (!timeStr) return 0;
  const parts = timeStr.split(':').map((p) => parseInt(p, 10));
  const hours = parts[0] || 0;
  const minutes = parts[1] || 0;
  const seconds = parts[2] || 0;
  // HA schedule/list serializes end-of-day as "23:59:59" (or "24:00:00"); normalize to 1440
  if (hours === 23 && minutes === 59 && seconds >= 59) {
    return 1440;
  }
  return Math.min(1440, Math.max(0, hours * 60 + minutes));
}

export function minutesToTimeString(minutes: number): string {
  const clamped = Math.min(1440, Math.max(0, Math.round(minutes)));
  const hours = Math.floor(clamped / 60);
  const mins = clamped % 60;
  return `${String(hours).padStart(2, '0')}:${String(mins).padStart(2, '0')}:00`;
}

export function formatTimeDisplay(minutes: number, use24Hour = true): string {
  const clamped = Math.min(1440, Math.max(0, Math.round(minutes)));
  const hours = Math.floor(clamped / 60);
  const mins = clamped % 60;

  if (use24Hour) {
    return `${String(hours).padStart(2, '0')}:${String(mins).padStart(2, '0')}`;
  }

  const period = hours >= 12 && hours < 24 ? 'PM' : 'AM';
  const displayHours = hours % 12 === 0 ? 12 : hours % 12;
  return `${displayHours}:${String(mins).padStart(2, '0')} ${period}`;
}

export function snapMinutes(minutes: number, stepSize = 15): number {
  const rounded = Math.round(minutes / stepSize) * stepSize;
  return Math.min(1440, Math.max(0, rounded));
}
