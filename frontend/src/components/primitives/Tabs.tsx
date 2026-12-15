/**
 * Tabs — controlled tab strip used in right-rail panels (e.g. PaperTradingPage's
 * OPTIMIZATION / TRAINING / EXECUTION tabs).
 *
 * Keep the API tiny: caller owns active state. No animations beyond a
 * 1-frame underline transition. Keyboard: ←/→ moves focus per WAI-ARIA.
 */
import { useId, useRef, type KeyboardEvent } from "react";

export interface TabItem<TKey extends string = string> {
  key: TKey;
  label: string;
  count?: number;
  disabled?: boolean;
}

export interface TabsProps<TKey extends string = string> {
  items: TabItem<TKey>[];
  active: TKey;
  onChange: (key: TKey) => void;
  className?: string;
  ariaLabel?: string;
}

export function Tabs<TKey extends string = string>({
  items,
  active,
  onChange,
  className,
  ariaLabel,
}: TabsProps<TKey>) {
  const id = useId();
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});

  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const enabled = items.filter((i) => !i.disabled);
    const cur = enabled.findIndex((i) => i.key === active);
    if (cur < 0) return;
    const next =
      e.key === "ArrowRight"
        ? enabled[(cur + 1) % enabled.length]
        : enabled[(cur - 1 + enabled.length) % enabled.length];
    if (!next) return;
    onChange(next.key);
    refs.current[next.key]?.focus();
    e.preventDefault();
  };

  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={["tabs", className].filter(Boolean).join(" ")}
      onKeyDown={onKey}
      style={{
        display: "flex",
        gap: 0,
        borderBottom: "1px solid var(--border-subtle)",
      }}
    >
      {items.map((it) => {
        const isActive = it.key === active;
        return (
          <button
            key={it.key}
            ref={(el) => {
              refs.current[it.key] = el;
            }}
            id={`${id}-tab-${it.key}`}
            role="tab"
            type="button"
            aria-selected={isActive}
            aria-disabled={it.disabled || undefined}
            tabIndex={isActive ? 0 : -1}
            disabled={it.disabled}
            onClick={() => !it.disabled && onChange(it.key)}
            style={{
              padding: "var(--sp-2) var(--sp-4)",
              fontSize: "var(--fs-xs)",
              letterSpacing: "0.08em",
              textTransform: "uppercase",
              color: isActive ? "var(--text-primary)" : "var(--text-secondary)",
              background: "transparent",
              borderBottom: `2px solid ${
                isActive ? "var(--cyan)" : "transparent"
              }`,
              transition: "color var(--t-fast) var(--ease)",
              opacity: it.disabled ? 0.4 : 1,
              cursor: it.disabled ? "not-allowed" : "pointer",
            }}
          >
            {it.label}
            {typeof it.count === "number" && (
              <span
                style={{
                  marginLeft: "var(--sp-2)",
                  color: "var(--text-tertiary)",
                  fontVariantNumeric: "tabular-nums",
                }}
              >
                {it.count}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}
