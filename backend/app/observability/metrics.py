"""Prometheus metric registry — exposed via /api/metrics in text format.

Per plan Step 56, key gauges:
  tick_period_ms (p50/p99)        — Histogram
  open_positions                  — Gauge
  realized_pnl_today              — Gauge
  factor_ic{factor}               — Gauge
  consecutive_rejections          — Gauge
  write_queue_depth               — Gauge
  memory_rss                      — Gauge

We use a tiny vendored Prometheus exposition format to avoid pulling the
full prometheus-client dependency on the trading hot path. Histogram is a
classic 9-bucket spec (1, 2, 5, 10, 25, 50, 100, 250, 500 ms).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock

HISTOGRAM_BUCKETS_MS: tuple[float, ...] = (1, 2, 5, 10, 25, 50, 100, 250, 500)


@dataclass
class Histogram:
    name: str
    help: str
    buckets: tuple[float, ...] = HISTOGRAM_BUCKETS_MS
    counts: list[int] = field(default_factory=list)
    sum_observed: float = 0.0
    n: int = 0

    def __post_init__(self) -> None:
        self.counts = [0] * (len(self.buckets) + 1)

    def observe(self, value_ms: float) -> None:
        self.sum_observed += value_ms
        self.n += 1
        for i, b in enumerate(self.buckets):
            if value_ms <= b:
                self.counts[i] += 1
                return
        self.counts[-1] += 1


@dataclass
class Gauge:
    name: str
    help: str
    value: float = 0.0
    labels: dict[tuple[tuple[str, str], ...], float] = field(default_factory=dict)

    def set(self, v: float, *, labels: dict[str, str] | None = None) -> None:
        if labels:
            key = tuple(sorted(labels.items()))
            self.labels[key] = v
        else:
            self.value = v

    def inc(self, delta: float = 1.0, *, labels: dict[str, str] | None = None) -> None:
        if labels:
            key = tuple(sorted(labels.items()))
            self.labels[key] = self.labels.get(key, 0.0) + delta
        else:
            self.value += delta


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = Lock()
        self._gauges: dict[str, Gauge] = {}
        self._histograms: dict[str, Histogram] = {}
        # Predefine canonical metrics so /metrics is non-empty at boot.
        self.gauge("open_positions", "Currently-open positions")
        self.gauge("realized_pnl_today", "Today's realized P&L (USD)")
        self.gauge("unrealized_pnl_today", "Today's unrealized P&L (USD)")
        self.gauge("consecutive_rejections", "Optimizer rejection counter")
        self.gauge("write_queue_depth", "DB writer queue depth")
        self.gauge("memory_rss_mb", "Process RSS (MB)")
        self.gauge("ws_clients", "Connected WS clients")
        self.gauge("factor_ic", "Per-factor rolling Information Coefficient")
        self.histogram("tick_period_ms", "Tick loop period in milliseconds")
        self.histogram("ws_fanout_ms", "WS broadcast fanout latency in milliseconds")
        self.histogram("db_write_ms", "DB write latency in milliseconds")
        # ── P.28.D1 — learning architecture metrics ──
        self.gauge(
            "tier_2_proposals_total", "Tier-2 proposals emitted (cumulative)"
        )
        self.gauge(
            "tier_2_applied_total",
            "Tier-2 proposals that survived Tier-5 + applied",
        )
        self.gauge(
            "tier_2_rejected_total",
            "Tier-2 proposals rejected by Tier-5 backtest",
        )
        self.gauge(
            "tier_3_actions_total",
            "Lifecycle actions taken (NO_OP / CUT_SLEEVE / AUTO_DISABLE)",
        )
        self.gauge(
            "correlation_cuts_total", "Correlation-aware sleeve cuts applied"
        )
        self.gauge(
            "drawdown_throttle_active_level",
            "0 = no throttle; 1 = 50% halve; 2 = 25%; 3 = KILL",
        )
        self.gauge(
            "tier_4_calls_total", "Tier-4 self-refine analyzer calls"
        )
        self.gauge(
            "tier_4_parse_errors_total",
            "Tier-4 calls whose response failed strict-JSON parse",
        )
        self.gauge(
            "tier_4_proposals_queued_total",
            "Tier-4 proposals routed to HITL pending_review",
        )
        self.gauge(
            "tier_5_verdict_total", "Backtest validator verdicts (cumulative)"
        )
        self.gauge(
            "learning_snapshots_total", "Snapshot rows written"
        )
        self.gauge(
            "audit_chain_verify_failures_total",
            "Audit chain integrity check failures (should be 0)",
        )
        self.gauge(
            "walk_forward_reverts_total",
            "Walk-forward CV reverts of tuned params",
        )
        self.gauge(
            "walk_forward_keeps_total",
            "Walk-forward CV keeps of tuned params",
        )
        self.gauge(
            "freeze_window_blocks_total",
            "Tier-2 tunes blocked by freeze window",
        )
        self.gauge(
            "counterfactual_forks_opened_total",
            "Counterfactual forks opened",
        )
        self.gauge(
            "counterfactual_forks_collapsed_total",
            "Counterfactual forks collapsed (with verdict)",
        )
        self.gauge(
            "llm_spend_usd_30d", "Trailing 30-day LLM spend (USD)"
        )
        self.gauge(
            "lifespan_task_heartbeat_unix_ts",
            "Wall-clock unix ts of each periodic task's last tick",
        )

    def gauge(self, name: str, help: str) -> Gauge:
        with self._lock:
            g = self._gauges.get(name)
            if g is None:
                g = Gauge(name=name, help=help)
                self._gauges[name] = g
            return g

    def histogram(self, name: str, help: str) -> Histogram:
        with self._lock:
            h = self._histograms.get(name)
            if h is None:
                h = Histogram(name=name, help=help)
                self._histograms[name] = h
            return h

    def render(self) -> str:
        lines: list[str] = []
        with self._lock:
            for g in self._gauges.values():
                lines.append(f"# HELP {g.name} {g.help}")
                lines.append(f"# TYPE {g.name} gauge")
                lines.append(f"{g.name} {g.value:.6f}")
                for key, v in g.labels.items():
                    lbl = ",".join(f'{k}="{val}"' for k, val in key)
                    lines.append(f"{g.name}{{{lbl}}} {v:.6f}")
            for h in self._histograms.values():
                lines.append(f"# HELP {h.name} {h.help}")
                lines.append(f"# TYPE {h.name} histogram")
                cumulative = 0
                for i, b in enumerate(h.buckets):
                    cumulative += h.counts[i]
                    lines.append(f'{h.name}_bucket{{le="{b}"}} {cumulative}')
                lines.append(f'{h.name}_bucket{{le="+Inf"}} {cumulative + h.counts[-1]}')
                lines.append(f"{h.name}_sum {h.sum_observed:.6f}")
                lines.append(f"{h.name}_count {h.n}")
        return "\n".join(lines) + "\n"


# Process-wide singleton.
metrics = MetricsRegistry()


def render_text() -> str:
    return metrics.render()
