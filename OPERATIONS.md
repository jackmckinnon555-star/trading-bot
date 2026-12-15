# OPERATIONS.md

Day-to-day operations, the 50-point pre-live human checklist, the live ramp-up
schedule, and emergency procedures.

This document is **not optional**. Step 59 of the implementation plan
explicitly forbids skipping it. Process discipline is the single biggest
factor in real-money safety — more important than any one piece of code.

---

## 1. The 50-Point Pre-Live Human Checklist

Print this checklist. Initial each line and write the date. **No live trading
until every item is checked by a human and dated.**

### Account & funding (1-5)
1. [ ] Alpaca **live** account opened, funded, and KYC complete.
2. [ ] Account equity ≥ $25,000 (post-PDT, no longer required, but plan-recommended).
3. [ ] Bank ACH link verified with a test transfer in BOTH directions.
4. [ ] Margin agreement reviewed — intraday max ratio confirmed.
5. [ ] §475(f) MTM election decision made (file Form 3115 by April 15 if elected).

### Code state (6-12)
6. [ ] `LIVE_TRADING_ENABLED=1` set in production env, NOT in `.env.example`.
7. [ ] All tests passing: `make test` exits 0.
8. [ ] Backend type-check clean: `uv run mypy app`.
9. [ ] Frontend type-check clean: `pnpm typecheck`.
10. [ ] No TODO/FIXME comments in `modules/risk/*` or `modules/executor/*`.
11. [ ] Secret scan clean: `pre-commit run --all-files` passes — the
        `detect-secrets` + `detect-private-key` hooks are the key scan.
12. [ ] Latest commit is **tagged** (`git tag v0.X.0 && git push --tags`).
        (Not applicable today: this project's repository has no commits
        yet. Record the installer's SHA-256 from `dist/*.SHA256SUMS`
        instead, so you know exactly which build is running.)

### Secrets & access (13-17)
> Desktop build: credentials are entered in **Settings** and stored in the
> **OS keychain** (Windows Credential Manager) — not in a `.env` file on a
> server. Items 13 + 16 below are kept only because a `.env` still
> overrides the keychain if one is present.
13. [ ] No stray `.env` in the install dir or repo root shadowing the
        keychain (`TraTrading.exe --reset` clears keychain creds entirely).
14. [ ] Alpaca live keys NOT identical to paper keys — they go in the
        **LIVE** credential slot, which is a different slot from PAPER.
15. [ ] Anthropic, Finnhub, Slack webhook secrets all rotated within last 90 days.
16. [ ] Machine-level access documented: anyone who can log into this
        Windows user account can read the keychain and trade the account.
17. [ ] No secrets in `%LOCALAPPDATA%\TRA\TRA Trading\audit\*.jsonl` or the
        `bot_logs` table. Secrets never reach either by design — credentials
        live in the keychain and `app/logging_setup.py::redact()` strips
        secret keys from log payloads — so this is a spot-check, e.g.
        `Select-String -Path "$env:LOCALAPPDATA\TRA\TRA Trading\audit\*.jsonl" -Pattern 'sk-ant|PK[A-Z0-9]{16}'`
        returns nothing.

### Risk controls (18-25)
18. [ ] `risk_per_trade_pct` set to **0.0025** (0.25%) for first week.
19. [ ] Daily loss breaker thresholds verified: `-2/-3/-5/-7/-10`.
20. [ ] Live ceilings reviewed in **Settings → LIVE risk caps** (they are
        EQUITY-RELATIVE since P.91 — 5% max position, 1% max daily risk,
        3 concurrent, 10 trades/day, 1k shares — and editable there;
        the dollar values are recomputed from live equity on every order).
21. [ ] `IntradayMarginMonitor.intraday_max_ratio` matches broker dashboard.
22. [ ] Wash-sale tracker is enabled (or §475(f) bypass active and confirmed).
23. [ ] All 8 factors have positive 30-day rolling IC OR are explicitly muted.
24. [ ] Optimizer `consecutive_rejections` ≤ 5 right now.
25. [ ] No critical-level entries in `bot_logs` from the last 7 days.

### Process verification (26-32)
26. [ ] Kill switch test — paper: submit 3 brackets → press K → all canceled within 5s.
27. [ ] Pause / resume cycle test — engine pauses cleanly + resumes without restart.
28. [ ] Reconciler drift check — the Reconciler runs automatically every
        cycle during RTH. Confirm `GET /api/health/summary` is green and
        that the app's open positions match the Alpaca dashboard
        one-for-one. Any `RECONCILED_FROM_ALPACA` / `RECONCILED_EXTERNAL`
        rows in the Trades table must have a known explanation.
29. [ ] Restart durability test — quit from the tray mid-tick, relaunch,
        confirm `engine_state` resumes.
30. [ ] DB integrity check — returns "ok":
        `sqlite3 "%LOCALAPPDATA%\TRA\TRA Trading\data\trading.db" "PRAGMA integrity_check"`
31. [ ] Audit chain verifies — `verify_chain()` returns `(True, None)` for last 30 days.
32. [ ] Pre-live validation passes — `scripts/pre_live_validation.py` exits 0.

### Quiz & locks (33-37)
> P.91 — the lock is now evaluated in-app and the flag files live under
> the user data dir, not the process CWD. Work the list in
> **Settings → Go LIVE** (Ctrl-K → "Live readiness"); it shows every gate,
> why it fails, and the one action that satisfies it. There is no
> `--confirm-live` CLI flag any more — the second gate is a LIVE key saved
> in the LIVE credential slot and verified against the real-money host.
33. [ ] Quiz passed within the last 30 days (taken from the Go LIVE panel).
34. [ ] LIVE key saved in the **LIVE** slot and "Test connection" returns a
        live-venue profile (a paper key in the paper slot can never send a
        real-money order).
35. [ ] Kill flag **absent** OR its `until=` is in the past.
36. [ ] **Armed for today** — set from the Go LIVE panel; it expires at the
        next date, so this is a per-trading-day step.
37. [ ] LIVE trading enabled — the in-app typed-confirm toggle, or
        `LIVE_TRADING_ENABLED=1` in the environment.

> Two more gates are checked but are not operator checklist steps: the
> broker must report the live account usable (ACTIVE, not blocked,
> equity > 0 — satisfied by item 34's "Test connection"), and the engine
> kill switch must not be engaged (P.100 — in-memory state read live, so
> a killed or flattened engine cannot place an order even when its
> short-dated kill flag has been cleared). Five gates are required to
> CONNECT; all seven are re-evaluated on EVERY real-money order.

### Observability (38-43)
> **N/A on the desktop build.** Items 38-43 were written for the abandoned
> server deployment. There is no Prometheus scrape, no Grafana, no
> Alertmanager, no PagerDuty rotation, and no S3 bucket — the app runs as a
> tray application on the operator's own machine. Skip them and check the
> desktop equivalents below instead. (The `deploy/`, `infra/`, and
> `Dockerfile` artifacts in the repo are likewise server-era leftovers.)
38. [ ] SystemStatusBadge in the header is green — `GET /api/health/summary`
        is the same rollup (engine, kill switch, breaker tier, strategies
        armed, audit errors, last-trade age, data source, clock skew,
        connectivity, DB size).
39. [ ] `/api/health/tasks` reports every periodic loop alive (see item 52).
40. [ ] **Alert channel verified** — Settings → Alerts, then the ntfy
        "Test" button (after subscribing to the topic in the ntfy phone
        app), the Slack "Test" button, or, for e-mail, "Send test email"
        on the Reports card. This is a HARD gate: `guarded_enable` refuses to arm
        ANY strategy in LIVE unless a channel was verified within the last
        7 days and is still configured. No override bypasses it.
41. [ ] Someone is actually reachable on that channel during RTH — the
        breaker pages the phone, address or webhook above and nowhere
        else. Alerts are sent by the app itself: while this PC sleeps, is
        offline or the app is closed, no alert is sent on any channel.
42. [ ] Local backups are running — `%LOCALAPPDATA%\TRA\TRA Trading\data\backups\`
        contains a `trading-YYYYMMDD-HHMMSS.db` from the last 24h. The
        lifespan backup loop snapshots daily (`VACUUM INTO`, 14-day
        retention). To force one: `cd backend && python -m scripts.backup_db`
        (resolves the real per-user DB). Do **not** use `make backup` — that
        target still points at the repo-relative `data/trading.db`.
43. [ ] At least one backup copied OFF this machine (external drive or
        cloud sync folder) — every automatic backup lives on the same disk
        as the DB it protects.

### Compliance (44-47)
44. [ ] Disclaimer-language posture documented inline in this section (P.41.E F9: prior reference to standalone COMPLIANCE.md was a planning artifact — content lives in §P.27.23 of the plan file + the LearnDrawer's compliance section accessible via `E` hotkey).
45. [ ] 5-year retention plan for the audit chain. The monthly JSONL files
        under `%LOCALAPPDATA%\TRA\TRA Trading\audit\` are never pruned by
        the app, but the DB backups roll off at 14 days — decide where the
        long-term copy lives (there is no S3 bucket on the desktop build).
46. [ ] Tax-lot tracker reconciles to broker statements (run a test extract).
47. [ ] Privacy / data handling reviewed — no PII in trades, signals, logs.

### Final gates (48-50)
48. [ ] **Operator** has read OPERATIONS.md end-to-end (this doc).
49. [ ] **Operator** has read the plan file's compliance section (§P.27.23) and the LearnDrawer compliance + safety-controls sections end-to-end. (P.41.E F9: standalone COMPLIANCE.md/SECURITY.md never shipped — all content consolidated into the plan + in-app Learn drawer.)
50. [ ] **Operator** has explicit written authorization (email or signed memo) to deploy live capital.

### P.30 additions (51-55)
51. [ ] Operator has opened the **📚 Learn drawer** (`E` hotkey) and walked through all 10 sections at least once. Curriculum covers day-trading basics, the four-tier learning architecture, statistical tests, compliance, and the A-Z glossary.
52. [ ] No periodic loop reads dead: the TASKS pill in the header is not red, and in `/api/health/tasks` every row is alive, starting (`in_grace`: started this run, first beat not due yet) or not started this run (`spawned: false`, e.g. the reconciler in DEMO). The safety loops (daily-loss breaker, drawdown throttle, reconciler, override expiry, equity writer) carry `safety: true`; a dead one raises a critical `LOOP_HEARTBEAT_DEAD` and keeps the badge red in PAPER and LIVE.
53. [ ] `/api/audit/verify-chain` returns clean for current month and the prior 12 months of archived JSONL.
54. [ ] `/api/learning/state` returns non-empty `factor_ic`, all 12 `tunable_params`, and 4 `tier_bounds`.
55. [ ] Operator can answer the 7 plain-English questions from §P.27.18 (TimeMachine, Tier-2 attribution, walk-forward revert, rolling 90-day attribution, Self-refine track record, Per-feature LLM cap usage, Audit-chain integrity) using only the dashboard — no source-diving. (Per-strategy deep dives live in the Strategy Lab drawer + Strategy Detail modal triggered from there; the standalone `/strategy/:id` route mentioned in earlier P.28.B6 plan is deferred to P.32.)

**If ANY of the 55 items is unchecked, do not enable `LIVE_TRADING_ENABLED=1`.**

---

## 1.5. Strategy Launch Protocol (P.11)

Per pivot plan §P.11.7 / §P.11.19. Every strategy follows this sequence
before its sleeve goes live. Skipping a step is forbidden in software
(`PromotionGate` enforces).

### 1.5.A — Backtest baseline

```
python -m scripts.backtest <StrategyName> \
    --from <start> --to <end> --capital 50000 --cost-model realistic
```

Required to pass:

- [ ] Sharpe (net of CostModel) ≥ 0.5
- [ ] DSR ≥ 0.95
- [ ] Verdict prints `EDGE_DETECTED`
- [ ] Per-month P&L decomposition has no single month > -10%
- [ ] Cost drag % of gross < 30%

**The 30% above is a CHECKLIST REVIEW threshold, not the harness gate.**
The harness gate is far looser: `edge_verdict` refuses an edge only when
costs exceed **200% of gross** (stored as a percentage on the result JSON,
passed as a ratio at `scripts/backtest.py:1994`). A strategy whose cost
drag lands between 30% and 200% still *prints* its verdict — it is the
operator, at this checklist, who refuses to launch it. Do not read the
30% as something the software enforces.

The result JSON is written to **`user_data_dir()/backtest`** — on Windows
`%LOCALAPPDATA%\TRA\TRA Trading\backtest\` — NOT to the repo's
`data/backtest/`, which holds only historical/committed artifacts. (An
earlier version of this line named the repo path; that was wrong, and a
launch review that looked there saw stale files.) `TrackRecordWriter`
reads that same user-data directory, which is how a run becomes the
strategy's `backtest_sharpe` of record: it lands in
`strategy_track_record` and the `EdgeAttributionPanel` reads it. Two
carve-outs: a result JSON carrying `"superseded": true` is skipped by
`load_backtest_records` and never becomes anyone's record, and a research
run (a `_BT` runtime id) is additionally teed into the repo at
`backend/data/backtest/research/` so the artifact behind a
`docs/RESEARCH_LOG.md` verdict is version-controlled.

### 1.5.B — Stress test

```
python -m scripts.stress_test <StrategyName>
```

Required: 6/6 scenarios PASS. A strategy with any FAIL is flagged
"stress-fragile" and may not be promoted to live > $25k capital.

### 1.5.C — 30-day paper trading

Strategy registers DISABLED. Operator enables it in PAPER mode only:

- [ ] Strategy emits ≥ 30 trades over ≥ 30 calendar days
- [ ] Realized 30-trade Sharpe ≥ 50% of backtest Sharpe
- [ ] Realized slippage p50 within 25% of `CostModel` estimate
- [ ] No `DailyLossBreaker` fires in the 30-day window
- [ ] No EdgeDecayMonitor `DECAY_FLAG` or `AUTO_DISABLE` events

`PromotionGate.can_promote()` returns `(allowed=True, reasons=[])` on
the strategy's inputs.

### 1.5.D — Promotion + live ramp

Once 1.5.A–C pass AND the 50-point checklist (above) is signed off,
ramp per the per-strategy table in §2.

### 1.5.E — Monthly review

```
python -m scripts.monthly_report --month YYYY-MM
```

For each strategy with > 50% deviation from expected:

1. **Investigate** root cause via the failure-mode taxonomy (pivot plan
   §P.11.18).
2. **Document** the decision in `data/post-mortems/YYYY-MM-strategy-<id>.md`.
3. **Re-run** backtest with adjusted params before re-enabling.

A strategy auto-disabled by EdgeDecayMonitor stays disabled until the
operator re-enables it manually with a documented rationale. Software
will NOT bypass this gate.

### 1.5.F — Retirement criteria

A strategy is **retired** (removed from registration entirely) when:

- 90 days of disabled state without operator manual re-enable, OR
- 3 consecutive monthly reviews flag it for "investigate", OR
- Backtest re-run shows backtest Sharpe < 0.3 net (the published edge
  no longer exists historically), OR
- The supporting research has been retracted or revised against
  retail-feasibility.

Retirement creates an `audit_log` entry + a
`data/post-mortems/strategy-retired-{id}.md` file. The strategy's code
stays in the repo (for reference / future re-activation) but its row in
`strategy_runs` gets a `RETIRED` event.

---

## 2. Live Ramp-Up Schedule

Per plan Step 60. Operator may pause or extend any week if confidence is low.

**Only `live_risk_per_trade_pct` ramps.** The LIVE ceilings are a single
standing config, not a weekly schedule — since P.91 they are
**equity-relative** and recomputed from live equity on every order
(`backend/app/modules/risk/live_ceilings.py`). The pre-P.91 absolute
dollars ($5,000 position cap) and the weekly 5 → 7 → 10 trades/day
schedule that used to appear here **no longer exist anywhere in the code**;
an operator sizing from them would size wrong.

| Week | `live_risk_per_trade_pct` | Notes |
|------|---------------------------|-------|
| 1    | 0.0025 (0.25%)            | One trade at a time the first day |
| 2    | 0.0050 (0.50%)            | Re-run the validation harness Monday |
| 3    | 0.0075 (0.75%)            | Allow a second concurrent position |
| 4+   | 0.0100 (1.00%)            | Default ongoing operation |

The ceilings that sit above that ramp, unchanged week to week
(**Settings → LIVE risk caps**, `PUT /api/risk/live-limits`):

| Ceiling | Default | Meaning |
|---------|---------|---------|
| `max_position_pct`          | 5% of equity | Binding $ cap per position |
| `max_daily_risk_pct`        | 1% of equity | Binding $ risk cap per day |
| `max_concurrent_positions`  | 3            | Simultaneous open positions |
| `max_trades_per_day`        | 10           | Single value — NOT a weekly ramp |
| `max_qty_per_trade`         | 1,000 sh     | Share-count cap |

Optional absolute floors (`max_position_value_abs`,
`max_daily_dollar_risk_abs`) can be set alongside the percentages; when
set, the binding cap is the **lower** of the two. On a $20,000 account the
defaults mean a $1,000 position cap and $200 of daily risk — not $5,000.

A failed week (PF < 0.95 OR DailyLossBreaker fired ≥ 1× OR avg slippage > 15 bps)
**reverts** `live_risk_per_trade_pct` to the previous week's value.

---

## 3. Daily Operations (RTH)

Times are US Eastern. The platform events marked *close −* follow the broker's
real close, so on an early-close day they move earlier with it. Strategy entry
windows below are read from each strategy's own config — the dashboard's
**Before the open** card shows the same timeline for the strategies actually
registered today.

| Time (ET) | What happens | What to do |
|-----------|--------------|------------|
| 08:30 | The **session brief** is built and pushed once (INFO) to the verified alert channel. Change the time with `TRA_SESSION_BRIEF_AT=HH:MM`; turn it off with `TRA_SESSION_BRIEF_ENABLED=0`. It is not sent on weekends or on days the broker clock says the market is shut, and never re-sent after a restart. | Read the brief's *attention* list on the dashboard card (health, LIVE readiness, day-trade headroom, anything expiring within 24 h, open positions, earnings for held names, regime and VIX). Press **Mark reviewed**. If TRA Trading isn't running, launch it — nothing is pushed while the app is closed. |
| 09:30 | Market opens. ORB strategies start building their opening range. | — |
| 09:45 | RSI2_REVERSION and IBS_REVERSION entry windows open. | — |
| 10:00 | ORB_BREAKOUT / ORB_SIP, CROSS_ASSET_DUAL_MOM, QUALITY_LARGECAP_TILT and TURN_OF_MONTH (last four weekdays of the month only) entry windows open. VOL_MANAGED_SPY's window is set in code (10:00–15:55), not in config. | — |
| 14:00 | SMALL_CAP_RUNNER stops opening positions. (EARNINGS_SHORT_VOL's config says "flat by 14:00 ET on expiry day", but nothing enforces it; the strategy is disabled in every mode until options routing exists.) | — |
| 14:30 | ORB strategies stop opening positions. | — |
| 15:30 | RSI2, IBS and CROSS_ASSET stop opening positions. | — |
| close − 10 min | Entry orders that never filled are cancelled. | — |
| close − 5 min | Positions opened by intraday strategies are closed (`TIME_FORCED_EOD`). Multi-day positions stay open with their broker-side stops. | Check **Open positions** shows only multi-day holdings. |
| 15:55 | Last entries for TURN_OF_MONTH, QUALITY_LARGECAP_TILT and VOL_MANAGED_SPY. | — |
| 16:00 | Market close. | — |
| 16:05 | The daily report is written to the reports folder (and emailed if SMTP recipients are set). The AI narrative needs an Anthropic key and budget; without either the report is numbers-only. | Skim the day's report. |
| daily | The in-app backup loop snapshots the DB to `%LOCALAPPDATA%\TRA\TRA Trading\data\backups\` (14-day retention). | Spot-check the folder weekly (§4). |

CALENDAR_SEASONALITY, LLM_EVENT and PAIRS_STAT_ARB enter around scheduled
events or signals rather than a fixed window.

**Toast notifications.** On every page, an automatic kill shows a red
toast the moment it engages, replaced by the outcome when its flatten
finishes ("NOT confirmed" with the count of positions not confirmed closed,
which stays until dismissed, or "finished"). A KILL you press yourself
reports its result where you pressed it. The daily-loss breaker's WARN is an
amber toast that clears; PAUSE and the kill tiers share one red toast that
stays. Mode switches show their own result, and a strategy that stands
itself down appears in LIVE DECISIONS, not as a toast. Toasts are no
substitute for an alert: set up the phone push (ntfy). Dismiss a toast with Esc or
its close button; they do not block keyboard navigation. A persistent toast is
dropped once more than five toasts are queued.

**Strategy detail pages (P.37 §B6).** Click a strategy name in WHAT'S
RUNNING, or a promotion-gated one in WHAT'S GATED, to open
`/strategy/<id>`. It shows the strategy's catalog entry, with its citation,
and its tunable params. Its trade count, realized P&L, win rate and trade
list come from this strategy's own newest 200 trades in the running mode,
selected by the server; the label says what they cover. While the running
mode is loading, or when it can't be read, the page says so (with a Retry
button) instead of showing zero trades.

## 4. Weekly

- **Mon**: Review prior week's daily reports. Update `data/universe/kill_list.json` for slippage offenders > 25 bps avg.
- **Wed**: Re-train ML classifier (if M9+ feature enabled).
- **Fri**: Review per-factor IC trend. Mute / unmute as needed.
- **Sat**: Copy the newest `%LOCALAPPDATA%\TRA\TRA Trading\data\backups\trading-*.db`
  and the `audit\` folder to an external drive or cloud-sync folder. The
  automatic backups live on the same disk as the DB they protect, so this
  is the only step that survives a disk failure. (No S3 on this build.)

## 5. Monthly

- Review evolution champion vs current production combo.
- Audit trade reasons distribution (target hit % vs time exit %).
- Verify Alpaca account state matches the DB: open the app's Positions +
  Trades views side by side with the Alpaca dashboard. The Reconciler does
  this continuously during RTH; a monthly eyeball is the human backstop.
  Any unexplained `RECONCILED_FROM_ALPACA` / `RECONCILED_EXTERNAL` row is
  the thing to chase.
- Update dependencies: `uv lock --upgrade`, `pnpm update --interactive`.

---

## 6. Emergency Procedures

> **This is a Windows tray desktop app, not a server.** There is no
> `systemd`, no `journalctl`, and no `make dev` in production. Every path
> below is under the per-user data dir (`backend/app/paths.py`):
>
> ```
> %LOCALAPPDATA%\TRA\TRA Trading\
>   data\trading.db            ← the live DB (plus -wal / -shm siblings)
>   data\backups\              ← trading-YYYYMMDD-HHMMSS.db, 14-day retention
>   audit\YYYY-MM.jsonl        ← hash-chained audit log
>   logs\tra-trading.log       ← rotating log (.1 … .12 are older)
>   live_trading_kill.flag     ← the kill flag, when one exists
> ```
>
> **Stop** = tray icon → Quit (or Settings → Quit TRA Trading, which flips
> the same lever). Closing the window does NOT stop the engine.
> **Start** = Start-menu / desktop shortcut, or `TraTrading.exe`.
> The app binds **port 8765**; a second default launch exits quietly rather
> than starting a duplicate.
>
> **Scheduled tasks.** `TraTrading.exe --install-autostart` registers two
> Windows Task Scheduler jobs — `TRA Trading Keep-Alive` (at logon) and
> `TRA Trading Keep-Alive (2h)` (every 2 hours, relaunches if it died).
> Inspect with `schtasks /Query /TN "TRA Trading Keep-Alive" /V /FO LIST`;
> remove both with `TraTrading.exe --uninstall-autostart`. If the app keeps
> coming back after you quit it deliberately, that 2h job is why.

### Engine crash mid-day
1. Read the tail of the log:
   `Get-Content "$env:LOCALAPPDATA\TRA\TRA Trading\logs\tra-trading.log" -Tail 200`
2. Relaunch from the Start-menu shortcut (or wait ≤ 2h for the keep-alive
   task). Confirm the tray icon reappears and the header badge goes green.
3. Reconciler picks up Alpaca state within 30 s.
4. Verify positions match: the app's Positions view vs the Alpaca
   dashboard, and `GET /api/health/summary` green. Rows the reconciler
   recovered are tagged `RECONCILED_FROM_ALPACA` / `RECONCILED_EXTERNAL`.

### DB corruption
The backups are written by `backend/scripts/backup_db.py` — same folder as
the live DB, named `trading-YYYYMMDD-HHMMSS.db` (UTC). **Not** a
repo-relative `data/`, and **not** `trading-YYYY-MM-DD.db`.

1. **Quit the app from the tray** and wait for the icon to disappear. Do
   not copy over a DB that is still open.
2. Check integrity:
   ```
   sqlite3 "$env:LOCALAPPDATA\TRA\TRA Trading\data\trading.db" "PRAGMA integrity_check"
   ```
3. If not "ok", restore the newest snapshot:
   ```powershell
   $d = "$env:LOCALAPPDATA\TRA\TRA Trading\data"
   # Keep the corrupt file — do not overwrite it.
   Rename-Item "$d\trading.db" "trading.corrupt-$(Get-Date -f yyyyMMdd-HHmmss).db"
   Remove-Item "$d\trading.db-wal","$d\trading.db-shm" -ErrorAction SilentlyContinue
   $newest = Get-ChildItem "$d\backups\trading-*.db" | Sort-Object Name -Descending | Select-Object -First 1
   $newest.FullName            # confirm this is the snapshot you want
   Copy-Item $newest.FullName "$d\trading.db"
   ```
   The `-wal` / `-shm` siblings MUST go: leaving a WAL from the corrupt DB
   next to a restored one replays the wrong journal. (Snapshots are taken
   with `VACUUM INTO`, so the backup already contains everything that was
   in the WAL at snapshot time. A fallback copy-mode snapshot leaves its
   own `.db-wal` sibling — copy that too, matching names, if present.)
4. Relaunch. Expect to lose everything between the snapshot's timestamp and
   the crash; the reconciler will re-ingest broker-side truth for the gap.
5. Verify: `PRAGMA integrity_check` on the restored file, then
   `GET /api/audit/verify-chain` for the current month.

### Alpaca outage
- Circuit breaker opens after 3 consecutive 5xx — engine pauses new submits but
  lets exits run.
- Polls every 30 s for recovery.
- If outage > 30 min: manually engage the kill switch via the UI
  (Ctrl+Shift+K) or `curl -X POST localhost:8765/api/control/kill`.

### Sudden adversarial market move
- **Do NOT reflexively kill**. Could be a wick.
- Wait 1-2 min. If still trending negative, press **K** (KILL) in the UI.
- Document the event in `OPERATIONS.md` post-mortems.

### Live-trading kill flag fired (24h or 7d)
The DailyLossBreaker's KILL_24H / KILL_7D tiers write
`%LOCALAPPDATA%\TRA\TRA Trading\live_trading_kill.flag`. While it is
present and unexpired, the live lock's `kill_flag` gate fails and no
real-money order can go out. It is clearable — deliberately, not casually.

1. **Do not clear the flag prematurely.** Verify the cause first.
2. Read what it recorded — Settings → Go LIVE shows the flag's tier,
   reason, loss %, and `until=`; the same fields are in the file and in
   the `DAILY_LOSS_KILL_FLAG_WRITTEN` audit row.
3. Run `cd backend && python -m scripts.pre_live_validation`.
4. Reconcile against the broker: app Positions vs the Alpaca dashboard,
   and `GET /api/health/summary` green.
5. Once the root cause is fixed, either let `until=` expire on its own, or
   clear it from **Settings → Go LIVE → "Clear flag"** (destructive
   confirm; audited). Do not hand-edit the file.
6. Re-run the pre-live checklist.
7. Resume at the **previous week's** `live_risk_per_trade_pct`, not the
   current one.

### Audit chain integrity failure
- Treat as a security incident.
- Quit from the tray. Copy the whole `%LOCALAPPDATA%\TRA\TRA Trading\`
  folder somewhere else before touching anything (`Compress-Archive` is
  enough) — investigate the copy, not the original.
- Verify with `GET /api/audit/verify-chain` (Audit drawer) to find the
  first broken link, then compare that month's `audit\YYYY-MM.jsonl`
  against whatever off-machine copy you keep per checklist item 43. There
  is no automatic off-site replica on the desktop build; if you have not
  been copying the audit dir off this machine, there is nothing to compare
  against — that is the finding.
- File a post-mortem before resuming live operation.

---

## 7. Post-mortems

Every kill-switch fire (manual or automated), every audit chain failure, and
every week with PF < 0.95 requires a post-mortem committed to
`docs/post-mortems/YYYY-MM-DD-short-title.md` containing:

1. Timeline (UTC + ET).
2. What was observed.
3. Root cause (5-whys).
4. Corrective action (code, config, process).
5. Detection improvement (alert rule, log field, dashboard panel).
