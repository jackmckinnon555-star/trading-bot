/**
 * P.40 — DiffViewer rendering smoke tests.
 */
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { DiffViewer } from "./DiffViewer";


describe("DiffViewer", () => {
  it("renders empty-state when no hunks", () => {
    render(<DiffViewer hunks={[]} />);
    expect(screen.getByText(/No diff hunks/)).toBeInTheDocument();
  });

  it("renders code hunk with file header + diff body + rationale", () => {
    render(
      <DiffViewer
        hunks={[
          {
            file_path: "backend/app/api/foo.py",
            unified_diff: "@@ -1 +1 @@\n-old\n+new\n",
            line_count: 2,
            rationale: "fix the thing",
          },
        ]}
      />,
    );
    expect(screen.getByText(/CODE · backend\/app\/api\/foo.py/)).toBeInTheDocument();
    expect(screen.getByText(/fix the thing/)).toBeInTheDocument();
  });

  it("distinguishes test hunks from code hunks", () => {
    render(
      <DiffViewer
        hunks={[
          {
            file_path: "backend/app/api/foo.py",
            unified_diff: "@@ -1 +1 @@\n+x\n",
            line_count: 1,
            rationale: "r",
          },
        ]}
        newTests={[
          {
            file_path: "backend/tests/unit/test_foo.py",
            unified_diff: "@@ -0,0 +1 @@\n+# t\n",
            line_count: 1,
            rationale: "regression",
          },
        ]}
      />,
    );
    expect(screen.getByText(/TEST · backend\/tests\/unit\/test_foo.py/)).toBeInTheDocument();
    expect(screen.getByText(/CODE · backend\/app\/api\/foo.py/)).toBeInTheDocument();
  });
});
