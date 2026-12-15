/**
 * P.55 — LoginGate tests.
 *
 * The gate is inert until a `tra:auth-required` event fires AND the
 * backend confirms auth is actually required; a successful login
 * dismisses it and invalidates the query cache.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const apiGet = vi.fn();
const apiPost = vi.fn();
vi.mock("../../lib/api", () => ({
  api: {
    get: (...args: unknown[]) => apiGet(...args),
    post: (...args: unknown[]) => apiPost(...args),
  },
}));

import { LoginGate } from "./LoginGate";

function renderGate() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidateSpy = vi.spyOn(qc, "invalidateQueries");
  render(
    <QueryClientProvider client={qc}>
      <LoginGate />
    </QueryClientProvider>,
  );
  return { invalidateSpy };
}

async function fireAuthRequired() {
  await act(async () => {
    window.dispatchEvent(new CustomEvent("tra:auth-required"));
  });
}

beforeEach(() => {
  apiGet.mockReset();
  apiPost.mockReset();
});

describe("LoginGate", () => {
  it("renders nothing until auth is required", () => {
    renderGate();
    expect(screen.queryByTestId("login-gate")).not.toBeInTheDocument();
  });

  it("opens on tra:auth-required when the backend confirms auth_required", async () => {
    apiGet.mockResolvedValue({ auth_required: true, authenticated: false });
    renderGate();
    await fireAuthRequired();
    await waitFor(() =>
      expect(screen.getByTestId("login-gate")).toBeInTheDocument(),
    );
    expect(apiGet).toHaveBeenCalledWith("/api/auth/status");
  });

  it("stays closed when the status endpoint says no auth required", async () => {
    apiGet.mockResolvedValue({ auth_required: false, authenticated: false });
    renderGate();
    await fireAuthRequired();
    expect(screen.queryByTestId("login-gate")).not.toBeInTheDocument();
  });

  it("logs in, dismisses, and invalidates the query cache", async () => {
    apiGet.mockResolvedValue({ auth_required: true, authenticated: false });
    apiPost.mockResolvedValue({ ok: true });
    const { invalidateSpy } = renderGate();
    await fireAuthRequired();
    await waitFor(() =>
      expect(screen.getByTestId("login-gate")).toBeInTheDocument(),
    );

    fireEvent.change(screen.getByLabelText("Dashboard password"), {
      target: { value: "hunter2-but-long" },
    });
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));

    await waitFor(() =>
      expect(screen.queryByTestId("login-gate")).not.toBeInTheDocument(),
    );
    expect(apiPost).toHaveBeenCalledWith("/api/auth/login", {
      password: "hunter2-but-long",
    });
    expect(invalidateSpy).toHaveBeenCalled();
  });

  it("shows an error on a wrong password and stays open", async () => {
    apiGet.mockResolvedValue({ auth_required: true, authenticated: false });
    apiPost.mockRejectedValue(
      Object.assign(new Error("API 401: bad password"), { status: 401 }),
    );
    renderGate();
    await fireAuthRequired();
    await waitFor(() =>
      expect(screen.getByTestId("login-gate")).toBeInTheDocument(),
    );

    fireEvent.change(screen.getByLabelText("Dashboard password"), {
      target: { value: "wrong" },
    });
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(/wrong password/i),
    );
    expect(screen.getByTestId("login-gate")).toBeInTheDocument();
  });

  it("explains rate limiting on 429", async () => {
    apiGet.mockResolvedValue({ auth_required: true, authenticated: false });
    apiPost.mockRejectedValue(
      Object.assign(new Error("API 429: rate limited"), { status: 429 }),
    );
    renderGate();
    await fireAuthRequired();
    await waitFor(() =>
      expect(screen.getByTestId("login-gate")).toBeInTheDocument(),
    );

    fireEvent.change(screen.getByLabelText("Dashboard password"), {
      target: { value: "anything" },
    });
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(/too many attempts/i),
    );
  });
});
