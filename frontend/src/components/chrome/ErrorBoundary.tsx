/**
 * Generic error boundary. Wraps every page-level lazy chunk so a runtime
 * error in one route doesn't take down the whole app.
 */
import { Component, type ErrorInfo, type ReactNode } from "react";

export interface ErrorBoundaryProps {
  fallback?: ReactNode;
  children: ReactNode;
  onError?: (err: Error, info: ErrorInfo) => void;
}

interface ErrorBoundaryState {
  err: Error | null;
}

export class ErrorBoundary extends Component<
  ErrorBoundaryProps,
  ErrorBoundaryState
> {
  override state: ErrorBoundaryState = { err: null };

  static getDerivedStateFromError(err: Error): ErrorBoundaryState {
    return { err };
  }

  override componentDidCatch(err: Error, info: ErrorInfo): void {
    console.error("react.error_boundary", err, info);
    this.props.onError?.(err, info);
  }

  override render(): ReactNode {
    if (this.state.err) {
      if (this.props.fallback) return this.props.fallback;
      return (
        <div
          role="alert"
          style={{
            padding: "var(--sp-6)",
            margin: "var(--sp-4)",
            border: "1px solid var(--neg)",
            borderRadius: "var(--r-md)",
            background: "var(--bg-panel)",
            color: "var(--text-primary)",
          }}
        >
          <div
            className="label"
            style={{ color: "var(--neg)", marginBottom: "var(--sp-2)" }}
          >
            Render error
          </div>
          <pre
            style={{
              whiteSpace: "pre-wrap",
              fontSize: "var(--fs-sm)",
              color: "var(--text-secondary)",
              margin: 0,
            }}
          >
            {this.state.err.message}
          </pre>
          <button
            type="button"
            onClick={() => this.setState({ err: null })}
            style={{
              marginTop: "var(--sp-3)",
              padding: "var(--sp-2) var(--sp-3)",
              background: "var(--bg-panel-elevated)",
              border: "1px solid var(--border-default)",
              borderRadius: "var(--r-sm)",
              color: "var(--text-primary)",
              fontSize: "var(--fs-xs)",
              letterSpacing: "0.06em",
              textTransform: "uppercase",
            }}
          >
            Retry
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
