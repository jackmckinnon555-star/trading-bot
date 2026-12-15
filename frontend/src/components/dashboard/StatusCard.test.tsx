/**
 * P.100 verification V19 — the kill response is read, and a flatten can be
 * retried while the kill stays engaged.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const post = vi.fn();

vi.mock("../../lib/hooks/useHealth", () => ({
  useHealth: () => ({
    data: { engine: { killed: true, paused: true }, uptime_seconds: 10 },
  }),
}));

vi.mock("@tanstack/react-query", () => ({
  useQuery: () => ({ data: undefined }),
}));

vi.mock("../../lib/api", () => ({
  api: {
    post: (...a: unknown[]) => post(...a),
    get: vi.fn(),
  },
}));

vi.mock("./ActivitySparkline", () => ({ ActivitySparkline: () => null }));

import { toast } from "../../lib/toast";
import { StatusCard } from "./StatusCard";

describe("StatusCard while killed", () => {
  beforeEach(() => {
    post.mockReset();
    toast._reset();
  });

  it("offers RETRY FLATTEN next to a START button that says it lifts the kill", () => {
    render(<StatusCard />);
    expect(screen.getByText(/RETRY FLATTEN/)).toBeInTheDocument();
    expect(screen.getByText(/START BOT \(lifts the kill\)/)).toBeInTheDocument();
  });

  it("shows the backend's note when the flatten is incomplete", async () => {
    post.mockResolvedValue({
      killed: true,
      complete: false,
      note: "the broker did not confirm every position closed (1 unconfirmed)",
    });
    render(<StatusCard />);
    fireEvent.click(screen.getByText(/RETRY FLATTEN/));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/api/control/kill"));
    await waitFor(() =>
      expect(toast._peek().some((t) => /1 unconfirmed/.test(t.message))).toBe(true),
    );
    const entry = toast._peek().find((t) => /1 unconfirmed/.test(t.message));
    expect(entry?.tone).toBe("error");
    expect(entry?.persist).toBe(true);
  });

  // P.101 review 5 (deliberate update) — a clean flatten now says so, and
  // that toast replaces an earlier press's red one.
  it("a complete flatten replaces an earlier unconfirmed result", async () => {
    post.mockResolvedValueOnce({ killed: true, complete: false, note: "1 unconfirmed" });
    post.mockResolvedValueOnce({ killed: true, complete: true });
    render(<StatusCard />);
    fireEvent.click(screen.getByText(/RETRY FLATTEN/));
    await waitFor(() => expect(toast._peek().some((t) => t.tone === "error")).toBe(true));
    fireEvent.click(screen.getByText(/RETRY FLATTEN/));
    await waitFor(() => expect(toast._peek().some((t) => t.tone === "success")).toBe(true));
    const q = toast._peek();
    expect(q).toHaveLength(1);
    expect(q[0]?.message).toMatch(/Flatten confirmed/);
    expect(q[0]?.persist).toBe(false);
  });

  it("a flatten still running does not replace an unconfirmed result", async () => {
    post.mockResolvedValueOnce({ killed: true, complete: false, note: "1 unconfirmed" });
    post.mockResolvedValueOnce({ killed: true, in_progress: true });
    render(<StatusCard />);
    fireEvent.click(screen.getByText(/RETRY FLATTEN/));
    await waitFor(() => expect(toast._peek().some((t) => t.tone === "error")).toBe(true));
    fireEvent.click(screen.getByText(/RETRY FLATTEN/));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    const q = toast._peek();
    expect(q).toHaveLength(1);
    expect(q[0]?.tone).toBe("error");
  });

  it("a flatten still running is reported without a sticky toast", async () => {
    post.mockResolvedValue({ killed: true, in_progress: true });
    render(<StatusCard />);
    fireEvent.click(screen.getByText(/RETRY FLATTEN/));
    await waitFor(() => expect(toast._peek()).toHaveLength(1));
    expect(toast._peek()[0]?.persist).toBe(false);
  });
});
