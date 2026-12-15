/**
 * Store dispatch tests. Verifies that:
 *   - SCANNER caps at 50, newest first
 *   - LOGS caps at 1000
 *   - EQUITY caps at 1000
 *   - POSITIONS upsert + remove
 *   - lastSeq tracks per-topic
 */
import { describe, expect, it, beforeEach } from "vitest";
import { useStore, __resetStoreForTests } from "./store";
import type { LogEvent, ScannerEvent, EquityEvent } from "../types/ws";

beforeEach(() => {
  __resetStoreForTests();
});

describe("scanner slice", () => {
  it("appends newest-first and caps at 50", () => {
    const s = useStore.getState();
    for (let i = 0; i < 75; i++) {
      const ev: ScannerEvent = {
        symbol: `S${i}`,
        score: i,
        tags: [],
        ts: new Date().toISOString(),
      };
      s.appendScanner(ev);
    }
    const arr = useStore.getState().scanner;
    expect(arr.length).toBe(50);
    expect(arr[0]?.symbol).toBe("S74"); // newest first
    expect(arr[49]?.symbol).toBe("S25");
  });
});

describe("logs slice", () => {
  it("appends and caps at 1000", () => {
    const s = useStore.getState();
    for (let i = 0; i < 1500; i++) {
      const ev: LogEvent = {
        ts: new Date().toISOString(),
        level: "INFO",
        module: "test",
        message: `msg-${i}`,
      };
      s.appendLog(ev);
    }
    const arr = useStore.getState().logs;
    expect(arr.length).toBe(1000);
    expect(arr[arr.length - 1]?.message).toBe("msg-1499");
    expect(arr[0]?.message).toBe("msg-500"); // oldest after trim
  });
});

describe("equity slice", () => {
  it("caps at 1000", () => {
    const s = useStore.getState();
    for (let i = 0; i < 1200; i++) {
      const ev: EquityEvent = {
        ts: new Date().toISOString(),
        realized_pnl: i,
        unrealized_pnl: 0,
        combined_pnl: i,
        open_positions: 0,
      };
      s.appendEquity(ev);
    }
    expect(useStore.getState().equity.length).toBe(1000);
  });
});

describe("positions slice", () => {
  it("upserts by symbol", () => {
    const s = useStore.getState();
    s.upsertPosition({
      symbol: "AAPL",
      qty: 10,
      entry_price: 195,
      current_price: 196,
      unrealized_pnl: 10,
      unrealized_pnl_pct: 0.5,
    });
    s.upsertPosition({
      symbol: "AAPL",
      qty: 10,
      entry_price: 195,
      current_price: 197,
      unrealized_pnl: 20,
      unrealized_pnl_pct: 1.0,
    });
    const pos = useStore.getState().positions;
    expect(Object.keys(pos)).toEqual(["AAPL"]);
    expect(pos.AAPL?.unrealized_pnl).toBe(20);
  });

  it("removes by symbol", () => {
    const s = useStore.getState();
    s.upsertPosition({
      symbol: "AAPL",
      qty: 10,
      entry_price: 195,
      current_price: 196,
      unrealized_pnl: 10,
      unrealized_pnl_pct: 0.5,
    });
    s.removePosition("AAPL");
    expect(useStore.getState().positions.AAPL).toBeUndefined();
  });
});

describe("lastSeq", () => {
  it("notes per-topic seq", () => {
    const s = useStore.getState();
    s.noteSeq("SCANNER", 5);
    s.noteSeq("EQUITY", 12);
    const m = useStore.getState().lastSeq;
    expect(m.SCANNER).toBe(5);
    expect(m.EQUITY).toBe(12);
  });
});
