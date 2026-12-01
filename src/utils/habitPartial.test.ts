import { describe, it, expect } from 'vitest';
import { habitDay, doseFraction } from './habits';

const habit = { createdAt: '2026-11-01T08:00:00Z', history: [] as string[], doseTimes: ['08:00', '20:00'], doseLog: { '2026-11-10': ['08:00'] } };

describe('partly done habit days', () => {
  it('shows progress, not a miss, when only some doses are in', () => {
    expect(habitDay(habit, '2026-11-10', '2026-11-20')).toBe('partial');
    expect(doseFraction(habit, '2026-11-10')).toBe('1/2');
  });
  it('still misses a day with no doses', () => {
    expect(habitDay(habit, '2026-11-11', '2026-11-20')).toBe('missed');
  });
});
