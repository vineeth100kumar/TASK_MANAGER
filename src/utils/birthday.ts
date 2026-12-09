// The owner's birthday (9 December): confetti and small surprises, only that day.
// The Pi's Herald has its own `birthday` setting for the voice side.
export const BIRTHDAY_MD = '12-09';
export const CONFETTI_EVENT = 'sage:confetti';

export const isBirthday = (iso: string): boolean => iso.slice(5, 10) === BIRTHDAY_MD;

// Ask the confetti layer for a burst (big = more pieces). Safe to call any day.
export function fireConfetti(big = false): void {
  window.dispatchEvent(new CustomEvent(CONFETTI_EVENT, { detail: { big } }));
}
