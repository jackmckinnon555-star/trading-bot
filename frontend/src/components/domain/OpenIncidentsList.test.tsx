import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const get = vi.fn();
const post = vi.fn();

vi.mock("../../lib/api", () => ({
  api: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
  },
}));

import { OpenIncidentsList } from "./OpenIncidentsList";

const restart = {
  id: 7,
  fingerprint: "PROCESS_RESTART_UNEXPECTED",
  action: "PROCESS_RESTART_UNEXPECTED",
  severity: "CRITICAL",
  first_seen: "2026-08-28T13:00:00",
  last_seen: "2026-09-09T12:00:00",
  count: 8,
  status: "OPEN",
  last_payload: { cause: "pc_restarted_or_lost_power" },
  resolution_note: null,
  resolved_at: null,
  resolved_by: null,
};

function mount() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <OpenIncidentsList />
    </QueryClientProvider>,
  );
}

async function openResolveForm() {
  fireEvent.click(
    await screen.findByRole("button", { name: "Resolve incident 7" }),
  );
  return screen.getByRole("button", { name: "Mark resolved" }) as HTMLButtonElement;
}

describe("OpenIncidentsList (P.99 INC-5)", () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
    get.mockResolvedValue({ status: "ok", incidents: [restart], open_count: 1 });
  });

  it("lists open incidents in plain words", async () => {
    mount();
    expect(await screen.findByText("App restarted unexpectedly")).toBeTruthy();
    expect(screen.getByText(/seen 8×/)).toBeTruthy();
    expect(screen.getByText(/the PC restarted or lost power/)).toBeTruthy();
  });

  it("needs a note before it posts the resolution", async () => {
    post.mockResolvedValue({ ok: true, incident_id: 7 });
    mount();
    const submit = await openResolveForm();
    expect(submit.disabled).toBe(true);

    fireEvent.change(screen.getByLabelText(/What did you check/), {
      target: { value: "Windows update restart; positions checked" },
    });
    expect(submit.disabled).toBe(false);
    fireEvent.click(submit);

    await waitFor(() =>
      expect(post).toHaveBeenCalledWith("/api/incidents/7/resolve", {
        note: "Windows update restart; positions checked",
      }),
    );
  });

  it("says when resolving failed", async () => {
    post.mockRejectedValue(new Error("boom"));
    mount();
    const submit = await openResolveForm();
    fireEvent.change(screen.getByLabelText(/What did you check/), {
      target: { value: "checked" },
    });
    fireEvent.click(submit);
    expect(await screen.findByRole("alert")).toBeTruthy();
  });

  it("says so when nothing is open", async () => {
    get.mockResolvedValue({ status: "ok", incidents: [], open_count: 0 });
    mount();
    expect(await screen.findByText("No open incidents.")).toBeTruthy();
  });

  it("is honest when the ledger isn't wired", async () => {
    get.mockRejectedValue(new Error("503"));
    mount();
    expect(
      await screen.findByText(/incident ledger isn't available/),
    ).toBeTruthy();
  });
});
