import { describe, expect, it } from 'vitest';
import { ClockSync } from '../src/lib/protocol/clock';

describe('ClockSync', () => {
  it('keeps the smallest round trip and bounds a one-sided delay by half of it', () => {
    const clock = new ClockSync();
    // Server stamps at receive time, then the client waits out the rest of a 140 ms RTT.
    // offset = serverT - (sent + rtt/2) = (sent + 140) - (sent + 70) = 70.
    const sent = 1_000_000;
    clock.add(sent, sent + 140, sent + 140);
    expect(clock.rttMs).toBe(140);
    expect(clock.offsetMs).toBe(70);

    // A later quiet sample replaces it. Symmetric 4 ms delay, clocks agree: offset 0.
    clock.add(sent + 500, sent + 504, sent + 502);
    expect(clock.rttMs).toBe(4);
    expect(clock.offsetMs).toBe(0);
  });

  it('ignores a negative round trip and reports nothing until a real sample', () => {
    const clock = new ClockSync();
    clock.add(10, 9, 10);
    expect(clock.ready).toBe(false);
    expect(clock.offsetMs).toBe(0);
    expect(clock.rttMs).toBeNull();
  });
});
