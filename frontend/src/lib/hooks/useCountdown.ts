/**
 * useCountdown — ticks every second toward a target Date.
 *
 * Returns { hours, minutes, seconds, totalSeconds, expired }.
 * Used by the StepperPage countdown to next regime check / market close.
 */
import { useEffect, useState } from "react";

export interface CountdownReading {
  hours: number;
  minutes: number;
  seconds: number;
  totalSeconds: number;
  expired: boolean;
}

function compute(target: Date): CountdownReading {
  const now = Date.now();
  const t = target.getTime();
  const diff = Math.max(0, Math.floor((t - now) / 1000));
  return {
    totalSeconds: diff,
    hours: Math.floor(diff / 3600),
    minutes: Math.floor((diff % 3600) / 60),
    seconds: diff % 60,
    expired: diff <= 0,
  };
}

export function useCountdown(target: Date | null): CountdownReading {
  const [r, setR] = useState<CountdownReading>(() =>
    target ? compute(target) : { hours: 0, minutes: 0, seconds: 0, totalSeconds: 0, expired: true },
  );
  useEffect(() => {
    if (!target) return;
    setR(compute(target));
    const id = setInterval(() => setR(compute(target)), 1000);
    return () => clearInterval(id);
  }, [target]);
  return r;
}

/** Returns the next 16:00 ET on a weekday as a Date (in user's local TZ). */
export function nextRthClose(now: Date = new Date()): Date {
  const target = new Date(now);
  // 16:00 ET ≈ 20:00 UTC during EDT (March-Nov), 21:00 UTC during EST.
  // For simplicity assume EDT (close at 20:00 UTC). Production would use
  // Intl.DateTimeFormat with timeZone: "America/New_York" to be exact.
  target.setUTCHours(20, 0, 0, 0);
  if (target.getTime() <= now.getTime()) {
    target.setUTCDate(target.getUTCDate() + 1);
  }
  // Skip weekends.
  while (target.getUTCDay() === 0 || target.getUTCDay() === 6) {
    target.setUTCDate(target.getUTCDate() + 1);
  }
  return target;
}
