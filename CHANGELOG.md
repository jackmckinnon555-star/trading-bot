# Changelog

All notable changes follow [Keep a Changelog](https://keepachangelog.com/) +
[SemVer](https://semver.org/).

## [Unreleased] — next build

Nothing yet.

## [p50.4] — 2026-09-22 (P.105 — LIVE enablement: per-system, durable, honest)

`TraTrading-Setup.exe` / `TraTrading-Setup-p50.4.exe`, SHA-256
`25fd98af476de61bc5e3375c41b3a8a22fa858f03b5dc97b2e70c13134e92057`,
134335098 bytes. (The packaged `TraTrading.exe` inside is unchanged from
the launch-verified build — SHA-256 `371ffaba…2f67`; only the installer
wrapper was recompiled for the README fix below.)

**Fixed — installing no longer opens a text editor.** `[Files]` shipped
`SHARE.md` as `README.md` with Inno's `isreadme` flag, which makes Setup
OPEN that file when the install finishes, using whatever the shell
associates with `.md`. On a machine with an editor installed that is the
editor, so every upgrade popped VS Code open beside the dashboard. The
README still installs to `{app}\README.md`; it just no longer launches
anything. Pinned by two new checks in `test_p50_installer_contract.py`
(no `isreadme` directive, and nothing in `[Run]` opens a document).

**Gates.** Backend unit **5806 passed / 0 failed** on the full sweep; the
two pins added after that sweep verified on their file (`test_p105_live_
enable_durability.py` **26/26**) with the paths/guard suites (40/40) and
the lock/control/health batch (117/117). Frontend **915 vitest** across 134
files; `tsc --noEmit` clean. The lock + readiness + mode integration batch
**51/51**.

**Ship-gate review.** A 64-agent refute-by-default sweep over the P.105
diff (6 lenses → 3 diverse skeptics per finding → completeness critic):
19 candidates, **13 confirmed** (converging on 6 distinct defects) plus 2
critic findings, 6 refuted 0/3. All 8 fixed before the build, each with a
test that fails against the pre-fix code. Itemised below.

**Isolated DEMO launch-verify on the built exe** (scratch `TRA_DATA_DIR` +
`DATABASE_URL`, port 8976, headless, teardown by executable path):
`app_version p50.4`, engine running, 10 armed, `errors_1h` 0,
`critical_1h` 0, breaker OK, kill false, 0 tracebacks in the boot log.

The verify instance is itself a frozen build reading redirected state, so
it doubles as the live proof of the new warning:
`state_redirect` = "Running against redirected state — TRA_DATA_DIR and
DATABASE_URL are set…", and the readiness payload carries the matching
note. Gate 1 reads `LIVE trading enabled (in-app toggle)` / `not enabled on
this machine yet` with the new hint; `lock-status.failed` carries
`live_trading_not_enabled` and NOT `env_var_LIVE_TRADING_ENABLED_not_1`;
all 7 gates present with `engine_kill` passing; `POST /api/mode/live` →
**409**. Isolation held: the operator's 8765 owner **PID 7556 unchanged
before AND after**, their Desktop reports **zero-diff (98 files,
byte-identical manifest)**, port 8976 released.

### P.105 — LIVE enablement: per-system, durable, and honest about it

**The headline is that nothing needed building.** Enabling LIVE was already
activatable entirely in-app and already survived upgrades; this phase proves
it stays that way and stops four surfaces from contradicting it.

Verified before changing anything: `LiveReadinessPanel` has no `disabled=`
logic on the Enable button, gate 1 is a pure OR in which the in-app toggle
alone suffices, the toggle persists to `engine_state` in the per-user
database (outside the install directory), `soft_restart` reuses the lock
singleton rather than rebuilding it, and the installer's only `{app}` delete
is `installer-source.txt`. Precisely, the setting is per WINDOWS USER, not
per install directory — stated plainly rather than implied stronger.

**Added — durability is now pinned** (`tests/unit/test_p105_live_enable_durability.py`). The persisted toggle alone passes gate 1 with no env var; the lock
holds no copy of the answer, so nothing in it can go stale across a mode
switch; `app/api/settings.py` may never assign `state.live_lock` (a
source-level pin against the recurring "soft_restart drops a long-lived
object" class — P.61 conviction gate, P.68 throttle, P.72.R breaker, P.79
lifecycle); and no installer delete target resolves under
`{localappdata}\TRA`. The persisted row's `at` stamp is asserted, so "enabled
since" stays recoverable.

**Changed — the app stops calling it an environment setting.** Gate 1's
label was `LIVE trading enabled (LIVE_TRADING_ENABLED=1 or the in-app
toggle)` and is surfaced VERBATIM as a mode-switch blocker, so the 409 named
an environment variable as the way to enable real-money trading. It is now
`LIVE trading enabled (in-app toggle)`, and the hint leads with the in-app
action, says the setting persists across upgrades, and demotes the env var
to the headless/server escape hatch it is. The failure reason
`env_var_LIVE_TRADING_ENABLED_not_1` — emitted even when the operator had
never touched an env var — is now `live_trading_not_enabled`, with the gate
detail `not enabled on this machine yet`. *Deliberate test updates:*
`test_live_lock_status_api.py` (both copies) for the reason string, and
`test_mode_endpoint.py` ×2 for the label.

**Added — a redirected build says so** (P.105 C). `TRA_DATA_DIR` and
`DATABASE_URL` detach a process from the state the operator saved. The P.99
isolation guard would refuse the latter, but it returns early for a frozen
build, so the installed app accepted a foreign database SILENTLY and then
rendered the resulting virgin gates as the truth — which reads exactly like
"the LIVE toggle I set reverted". New `paths.redirected_state_env()` /
`paths.state_redirect_note()` (frozen-only — dev and tests set these
constantly and are not the audience); the boot logs it at WARN, audits
`STATE_REDIRECTED` once, and it surfaces on `/api/health/summary`
(`state_redirect`) and at the top of the Go LIVE panel. The boot is never
refused — cloud and headless deploys set these legitimately.

**Added — the one silent revert is now loud** (P.105 D). An unreadable
`engine_state.live_trading_enabled` fails gate 1 CLOSED (correct, unchanged)
but was indistinguishable from "never enabled" anywhere except the gate's
own detail string. `Gate` gains `unreadable`; `LiveTradingLock` gains an
`on_toggle_error` hook, wired in `build_live_lock` to audit
`LIVE_TRADING_TOGGLE_UNREADABLE` (rate-limited to once per 10 min, since
gate 1 is evaluated on every LIVE submit) and surface
`live_toggle_unreadable` on the summary and in the panel. The panel renders
an unreadable gate as a red **ERROR**, not an amber **TODO**, and says the
stored setting has not been changed. Both new audit actions render in LIVE
DECISIONS (`STATE_REDIRECTED` needed its own prefix entry or it would have
been invisible; `LIVE_TRADING_TOGGLE_UNREADABLE` already matched `LIVE_` but
fell through to the stripped grey default).

**Fixed — one failed poll no longer hides the Enable button** (P.105 E).
`useLiveReadiness` used `retry: 0`, and the panel rendered ONLY "Readiness
unavailable" on error — no gate rows, so no Enable button — for up to 15
seconds. Two quick retries close the first-load window; a later failure now
keeps the last known payload on screen with a staleness marker.

**Fixed — gate 7 has a fix action** (P.105 F). `engine_kill` fell through
`gateAction` to `null`, so if a FLATTEN, a drawdown kill or the KILL button
ever engaged it the operator got a red row with nothing to click. It now
offers "Start engine" behind a confirm, the same remedy the status card
carries.

**Ship-gate review — 19 candidates over 6 lenses, 13 confirmed (converging
on 6 distinct defects) + 2 critic findings. All fixed before the build; 6
findings refuted 0/3 and left alone.** Every fix carries a test that fails
against the code as it stood an hour earlier.

- *The rate limiter dropped the one event it existed to record.* The
  `LIVE_TRADING_TOGGLE_UNREADABLE` throttle seeded its slot with `0.0` and
  compared it against `time.monotonic()`, which counts from SYSTEM boot — so
  on a machine up for less than the 10-minute interval the FIRST occurrence
  was skipped and no window was ever started. That is precisely the
  auto-start-at-login case, and precisely when a cold-boot `database is
  locked` is most likely. Now a `None` sentinel.
- *The unreadable flag latched for the life of the process.* It drives a
  present-tense red alert ("real-money orders are refused"), but nothing
  ever cleared it — so one transient fault pinned it beside a GREEN gate row
  for the rest of the session, the panel contradicting itself on the go-live
  surface. It now clears the moment the toggle reads again.
- *Gate 1 had a THIRD source, credited to the wrong one.*
  `settings.live_trading_enabled` is a pydantic field, so
  `LIVE_TRADING_ENABLED=true` or a `.env` entry sets it while the lock's own
  `os.getenv(...) == "1"` check does not match. It was OR'd into the toggle
  reader, so the gate reported "in-app toggle" and the panel offered a Turn
  off button that could not turn it off. The out-of-app signal is now a
  separate `env_override`, `Gate` carries `source`, and Turn off appears
  only when the in-app toggle is what enabled it. Splitting them also closed
  an accidental bypass of P.95 A5: the settings value short-circuited
  BEFORE the database read, so with it set a storage error never raised and
  gate 1 passed. It now fails closed in every mode of enabling — the
  refuse-more direction.
- *"Start engine" would have looked broken.* `POST /api/control/start`
  clears the kill — LIVE gate 7 — but was the one gate-changing action that
  did not drop the lock's report cache or the readiness memo, so the new
  button left the gate red for up to 30 seconds. It now invalidates both.
- *An unreadable-toggle refusal was recorded as "you never enabled LIVE".*
  `order_blockers()` returns gate labels only, so a LIVE order refused by a
  database read error was logged as `LIVE trading enabled (in-app toggle)`.
  The executor's eval-error filter now also rescues
  `live_enabled_check_err(...)`. The refusal itself is unchanged.
- *A destructive confirm silently took focus every 15 seconds.*
  `ConfirmModal` focused its Confirm button from an effect whose deps
  include `onConfirm`/`onCancel`, and every caller passes inline arrows — so
  any parent re-render re-ran it. On the readiness panel, which polls, that
  moved the operator's focus onto a destructive Confirm while they were
  still reading the dialog. Focus now belongs to the open transition only,
  which fixes every modal in the app.
- Also: the two new health-summary fields now colour the badge amber
  (`state_redirected`, `live_toggle_unreadable`) rather than being
  API-only — the release note claimed the status summary would say so.

## [p50.3] — 2026-09-22 (P.104 — stop losing hours to a sleeping host)

`TraTrading-Setup.exe` / `TraTrading-Setup-p50.3.exe`, SHA-256
`eb2e2a64899feb0bc2174174cb2d06adf9761f88ba1abe11311b515b21360c28`,
134331945 bytes.

**Gates.** Backend unit 5782 passed / 0 failed; frontend 905 vitest across
134 files; `tsc --noEmit` clean. 18 new tests (15 backend in
`test_p104_duplicate_launch.py`, 3 frontend).

**Isolated DEMO launch-verify on the built exe** (scratch `TRA_DATA_DIR` +
`DATABASE_URL`, port 8976, headless, teardown by executable path):
`app_version p50.3`, engine running, 10 armed, `errors_1h` 0,
`critical_1h` 0, 0 tracebacks in the boot log; the only amber is the
expected scratch `alert_channel_verified` wiring gap. `keep_awake:
{wanted: false, held: false}` — correct, the market was closed, which is
the policy declining the lock rather than failing to take it. Both new
loops present with `alive: true`, `spawned: true`, `last_error: null`.
Isolation held: the scratch instance wrote its own DB and six cadence
report folders under the scratch dir, the operator's Desktop reports were
**zero-diff** (98 files, byte-identical mtimes), and the operator's 8765
owner **PID 38480 was unchanged before AND after**.

### P.104 — stop losing hours to a sleeping host, and stop calling it a crash

Diagnosis first, because it changes what needed fixing. Of the 12
`PROCESS_RESTART_UNEXPECTED` records on the operator's machine, **none are
app crashes**: 6 are Windows dirty shutdowns (Event Id 41 + 6008, 6 of them
mid-session), 4 are the operator shutting the PC down — normal operation —
1 is an installer relaunch, and 1 was self-inflicted (below). The app was
not dying. The host was off, asleep, or crashing, and 185.9 hours of S3
sleep in 32 days (24.2% of wall-clock) is where the "dead loops for hours"
actually went. Twice that sleep ran through the market open.

- **The host is held awake while, and only while, the engine trades.** New
  `app/power.py` takes a Windows `ES_SYSTEM_REQUIRED` wake lock, asserted by
  a new 60 s `keep_awake_loop` when there is a live engine inside RTH and
  released outside it — the machine still sleeps normally the rest of the
  day, which is what the operator wants. The display is never pinned. The
  policy is a pure `should_keep_awake()` so it is testable without a
  machine, and `/api/health/summary` now reports
  `keep_awake: {wanted, held}`: the two disagreeing is the signal that the
  host can still sleep mid-session. Nothing in the app had ever asked
  Windows to stay awake (`STANDBYIDLE` on AC is 900 s).
- **A duplicate launch no longer runs a second trading engine, nor reports
  the healthy one as crashed.** `cli._find_free_port` bound a probe socket
  and closed it again, but uvicorn with `lifespan="on"` does not bind until
  the whole startup has run (~14 s) — so for that window port 8765 was free,
  a second launch passed the single-instance guard, booted a complete
  duplicate engine, read the live instance's `clean_shutdown={"clean":
  False}` and recorded it CRITICAL-crashed with `outage_s: 1`. Replaced by
  `_acquire_port`, which binds, listens, and HOLDS the port, handing that
  socket straight to uvicorn; on Windows it deliberately omits
  `SO_REUSEADDR`, which there would let a second process bind the same
  address and defeat the guard outright.
- **The boot probe checks whether the predecessor is still alive.**
  `classify_previous_shutdown` gained `previous_alive`, checked before every
  crash verdict, backed by `previous_process_alive()` (pid + executable-name
  match, never this process, False on any uncertainty — so it can only
  downgrade a false CRITICAL, never mask a real one). A live predecessor now
  yields `PROCESS_DUPLICATE_LAUNCH` (WARN, amber in LIVE DECISIONS) instead
  of a crash alarm.
- **A dead feed now pages in PAPER, not just LIVE.** `is_critical_in_context`
  gated `DATA_FEED_DEGRADED` escalation on `mode == "LIVE"`, which is exactly
  why a dead websocket feed ran unnoticed from 2026-09-18 to 2026-09-22: two
  full sessions of frozen core rings behind an amber badge that paged nobody.
  PAPER is the book the operator actually watches, so it escalates in-session
  too. Off-hours stays silent in every mode; DEMO stays silent because its
  prices are synthetic.
- **An external dead-man's switch — the only alert that survives the
  machine.** Every existing channel (ntfy, Slack, email, tray) dispatches on
  the app's own event loop, so the one event they can never report is the app
  or host dying: all 6 host crashes and every sleep notified nobody. New
  credential `external_heartbeat_url` (added to `CRED_NAMES` and the
  `CredentialIn` Literal in lockstep) plus a 60 s `external_heartbeat_loop`
  that pings a healthchecks.io-style URL while alive; when the pings stop,
  that external service pages the operator. Default-off, re-read each cycle
  so saving it needs no restart, and surfaced as its own Settings card that
  is honest about why no "Test connection" button would prove anything.
- Both new loops report *whether their work succeeded* on the heartbeat's
  `last_error`, not merely that they ran — the P.104 Part D principle, after
  `clock_skew_loop` beat green for 3.15 days while never once measuring.

Deliberate test updates: `test_p95_operational_visibility` (PAPER in-session
now escalates, plus new off-hours cases for PAPER/DEMO); the uvicorn fakes in
`test_cli_single_instance` / `test_cli_headless` take `sockets`; the
single-instance tests patch `_acquire_port`. New
`tests/unit/test_p104_duplicate_launch.py` (15) pins the held port, the
listening socket, the duplicate-vs-crash verdict, that a real crash still
reports CRITICAL, the liveness probe's refusals, and the wake-lock policy
including that it never sets `ES_DISPLAY_REQUIRED`.

## [p50.2] — 2026-09-22 (P.102 + P.103 — the price and fill streams connect for the first time, and the app is made safe to connect a real account)

`TraTrading-Setup.exe` / `TraTrading-Setup-p50.2.exe`, SHA-256
`d2511d7d4c177da7268574233e4188213a8e6fc7c5669f6cc3e5fbd7ce04e16d`, 134322468 bytes. Supersedes p50.1, which was
built but never installed, so this build carries both releases.

**The honest bottom line has not changed.** No strategy passes this
project's own promotion gate. RSI2_REVERSION — the one the operator chose to
arm — has a NO_EDGE backtest and a 7-trade paper record, so arming it in
LIVE takes the typed override, which is recorded as a CRITICAL event and
expires after 7 days. This release makes connecting a real account safe; it
is not evidence that anything here will make money.

**Gates on the shipped tree.** Backend unit suite 5765 passed / 0 failed; the kill-switch
suite (1096) and the touched integration files 43 passed (soft_restart parity + full suite, control API, breaker-to-kill cascade, health, mode, PAPER boot); frontend 903 vitest,
`tsc -b` clean, eslint 0 errors; `ruff check --select F,E9 app tests` clean;
no file's line endings changed. Five review rounds ran over the diff
(rounds 21-25), each fixing what the one before it found; every fix carries
a test that fails on the code it replaced, except where a bullet says
otherwise.

**Not proven here, and stated as such.** The price and fill streams have
never run against Alpaca's real endpoints — their first real run happens on
the operator's machine after this install, which is why the release notes
say to check them during a market session before connecting the live key.

### Fixed — DEMO's "daily" bars were 5-minute bars (found by the p50.1 launch-verify, Sep 14)
- **Every DEMO install with the bundled data key read 5-minute bars as trading
  days.** `DemoBroker.daily()` asked its own `bars()` for `1Day`, and `bars()`
  ignores the timeframe whenever a real data source is wired, so it returned
  the last five days of 5-minute bars. The daily cache behind the daily
  strategies (RSI2, IBS, turn-of-month, the 52-week-high and cross-asset
  strategies), the regime loop and the analytics panels all read those as
  sessions: every bar on one date, and an ATR of about 0.1% of the close.
  DEMO now asks the Alpaca data client for real daily bars. When that fails
  or returns nothing, the market-data layer falls back to yfinance daily
  bars and flags a symbol with neither as unavailable. PAPER and LIVE were
  not affected. Pinned by `tests/unit/test_p101_demo_daily_bars.py`.
- The portfolio-risk headline for an unmeasured stress said no position had
  enough price history. It now says none of the held positions has a usable
  beta, and points at each one's reason listed below.

### Fixed — gaps found by checking p50.1's release notes against the code (Sep 14)
Every factual claim in the p50.1 notes was checked against the code: 138
claims, 54 flagged by at least one of two verifiers, 16 confirmed false or
overstated. The [p50.1] text below now says what that build does. These are
the ones that were real gaps, fixed here:
- **Dashboard toasts for a kill or a breaker never appeared.** The toast
  bridge listened for event names no backend code sends. It now reads the
  frames the kill switch and the daily-loss breaker actually publish, on
  every page (it used to live only inside the dashboard):
  - An automated kill shows a red toast the moment it engages. When the
    flatten finishes, that same toast is replaced by the outcome: "NOT
    confirmed" with the count of positions not confirmed closed (stays until
    dismissed), or "finished" when every position is confirmed (clears on its
    own). The count is of close orders *sent*; the kill frame now also
    carries whether the flatten was confirmed, using the kill API's rule.
  - A flatten that fails or is cancelled part-way now reports too ("the
    flatten was interrupted before it finished"), so the "positions are
    being closed" toast can't stay up after nothing is closing them. When
    you press KILL again to retry an automated kill, the retry's outcome
    replaces that kill's toast.
  - A daily-loss breaker WARN is an amber toast that clears on its own.
    PAUSE, FLATTEN, KILL_24H and KILL_7D share one red toast that stays, each
    replacing the last: a kill tier may find the kill already engaged by an
    earlier tier, so no new kill toast appears, and in DEMO it pauses entries
    without engaging the kill (the toast says so). A kill you pressed
    yourself isn't toasted twice. Mode-switch and auto-disable toasts are
    gone — nothing published them.
  - When more than five toasts are showing, the one pushed out is, in order,
    the oldest that clears on its own, then the oldest other one that stays,
    and only then a kill or breaker toast. A new toast is never the one
    pushed out, and repeated KILL presses share one toast. A toast that
    replaces another counts as the newest. Esc closes the newest toast that
    clears on its own, never a toast that stays. After a backend restart the
    dashboard, including the header's P&L, no longer ignores new frames until
    their sequence numbers climb past the old ones.
  - A KILL press whose flatten is confirmed now says so ("Flatten
    confirmed", clears on its own) and replaces an earlier press's red
    "not confirmed" toast; before, that red toast stayed although the retry
    had confirmed the flatten. "A flatten is already running" now clears on
    its own and never replaces a "not confirmed" toast that still applies.
- **The Strategy Lab viewer could show a green `EDGE_DETECTED` that no real
  replay earned:** PAIRS' seeded-random Sharpe 34.9 (a fixture replay) and
  CALENDAR_SEASONALITY's assumed-win-rate ledger (`synthetic_fallback`). A
  stored result from anything but a replay of real market bars is now served
  as `NO_EDGE`, with the stored verdict and the reason; the file isn't
  changed. That includes a file labelled `"real"`: the backtest script
  stopped writing that label in P.72, so such a file is an older
  assumed-win-rate ledger. Those files also no longer supply the backtest
  Sharpe the LIVE promotion gate reads. A result the research log marked
  superseded is skipped, as every other consumer already skipped it.
- **Budget checks that didn't exist or didn't say why.**
  - The support agent's one-shot endpoints and Tier-4 self-refine treated an
    unreadable LLM spend record as zero spend and went ahead. They now refuse,
    and so does a governor that can't decide. Those refusals are recorded as
    "budget unavailable" with the cause (`SUPPORT_AGENT_BUDGET_UNAVAILABLE`,
    `LLM_SELF_REFINE_SKIPPED_BUDGET_UNAVAILABLE`), not as a reached cap.
    Self-refine retries in 10 minutes instead of losing its 6-hour cycle; the
    retry keeps the strategy it was about to review rather than moving on to
    the next one, and a run of refusals writes one audit row, not one every
    10 minutes.
  - **Tier-4 self-refine checked only the $250 total**, so its own $50 cap
    (`tier_4_critique`) was never enforced. It now checks that cap; the total
    still applies.
  - **A spend record the app couldn't read was overwritten.** The recorder
    started a fresh record and saved it, erasing the 30-day history every
    cap reads. It now leaves the record alone and drops that one call's
    spend. A record that reads but isn't a spend record at all is copied to
    `llm_spend_daily_corrupt` and counting starts again.
  - **The Support drawer's chat sessions never checked the support agent's
    $30 cap at all.** A session is now refused when the budget refuses
    (`SUPPORT_AGENT_SESSION_REFUSED_BY_BUDGET`) and the drawer says why
    (for a typed request and for Fix on a captured failure). A running
    session stops before any call the budget would refuse; it ends as
    `aborted` with a summary naming the budget.
  - **The BASELINE report's AI narrative never checked its $5 cap.** It now
    does, and skips the narrative when the cap is reached or the record can't
    be read.
  - The drawer's budget pill showed "OK $0.00 / $30" when the spend record
    couldn't be read, or when the health check itself failed or was still
    loading; it now says the budget is unavailable and why.
- **Performance stats and the journal review never said when their scan caps
  bound.** The panels now show a note. Performance stats flags it only when
  the cap was actually exceeded and the oldest trade scanned is still inside
  the chosen window; it used to flag any table of 20,000 or more rows, even
  when the window was fully scanned.
- **The strategy page took the whole book's newest 200 trades** (every
  strategy, mode and validation-book row) and filtered them in the browser,
  so a busy book could leave a strategy showing few or none of its trades,
  with PAPER and LIVE counted together. It now asks the server for this
  strategy's own newest 200 trades in the running mode (`GET /api/trades`
  gained `strategy` and `source` filters, applied in SQL before the limit).
  Its "TODAY" label now says what it covers, and the citation panel shows the
  citation. While the running mode is still loading it says so, and a failed
  request says it failed; neither shows "No trades" or a count of zero. If
  the running mode itself can't be read, the page says so and doesn't ask
  for trades (it used to show every mode's trades together).
- **A close that sold part of a position and then ended could be re-sent
  for the whole position (present in p50.1).** The executor's guard on a
  close with an unknown outcome skipped any close order that ended canceled
  or expired, without checking whether it had filled. So when a close sold
  3 of 10 shares and then ended, the guard reported no close at the broker,
  and the next close (the max-hold or end-of-day sweep, or a KILL re-press
  after a relaunch) sent a sell for all 10. On a shared or real account that
  sells shares the position no longer holds. A close that ended with any fill
  now keeps the guard refusing: the row stays OPEN and nothing is re-sent
  (`paper.close_unverified_partial_found` in the log). The remaining shares
  have to be closed by hand.
- **Closes could sell more shares than the position still held (present in
  p50.1).** Nothing in the app shrinks a row's quantity after part of it is
  sold, and four paths sent the row's full quantity anyway. On a shared
  paper account, or next to your own shares on a real account, the broker
  accepts such a sell.
  - **A bracket leg had already sold part or all of the position.** A
    target that filled 4 of 10 shares left the row at 10, and the next
    close (max-hold, end of day, manual, or KILL) sold 10. A close now
    cancels the legs, waits up to about 1.5 seconds until no leg can still
    fill, counts what the legs sold, and sends only the rest; the row is
    booked at the blended price of both parts. When the legs sold everything,
    the row is closed from their fills and nothing is sent. When the legs
    can't be read, or are still working after the wait, nothing is sent and
    the next sweep tries again (`paper.close_waiting_for_legs`). The kill
    switch does the same: `closed_by_legs` counts rows the legs had already
    closed, and `legs_unsettled` rows it could not count, which leave the
    flatten unconfirmed.
  - **Two closes of the same row at once** (a double click, a max-hold sweep
    from a stalled tick, or KILL while a close was running) both went out.
    A row now has one close at a time; the second attempt sends nothing,
    and a kill counts such a row as not confirmed.
  - **A close the broker accepted was recorded only after its row was
    written.** If that write failed, or the app stopped while reading the
    fill back, the next sweep sent the close again. The close is now
    recorded the moment the broker accepts it (with its order id, so a later
    attempt reads that order directly), and a close interrupted while at
    the broker is recorded too.
  - **The check for a close whose answer was lost read only the newest 200
    orders on the whole account,** and matched only the row's current
    quantity. On a busy account the earlier close fell off the list, or
    was skipped because it was sent for a different quantity, and the check
    reported no close at the broker. It now reads that symbol's orders
    oldest first to the end of the window (a list it can't read to the end
    proves nothing), matches the quantity the close was sent for, and closes
    the row from a filled close only when that close and any leg fills add
    up to exactly the row's quantity.
  - Pressing KILL again skipped this check for a row whose first close had
    failed, and the kill's retry of a close that ended unfilled never ran
    it. Both now check.
- When a kill's close is refused and it cancels every open order on that
  symbol to free the shares, it no longer cancels its own close for another
  row on the same symbol.
- A kill restored at boot or on a mode switch now keeps the reason it was
  engaged for, so pressing KILL again afterwards still replaces that kill's
  toast.
- **A kill whose close order filled only part of a position reported the
  flatten as confirmed.** The verify step counted any fill as a finished
  close, so `complete: true` could go out with shares still open. A partly
  filled close is still never sent again (that would sell more than the
  position), but it now counts as not confirmed: a close still filling is
  checked again, and one that stopped part-way counts as unverified
  (`partial_fills_unverified`). The kill API, its audit row and the toast
  all use that count. No order is sent differently.
- **A correlation cut did not survive a relaunch or a mode switch.** The cut
  was written only to the running strategy object, so the rebuilt strategy
  came back at its full sleeve while the cut list still named it, and the
  weekly run skipped it as already cut. Each cut now records the sleeve it
  set (`correlation_cut_levels`; a cut can sit on an operator lock or a
  reallocation cut), and that level is re-applied at boot and on every mode
  switch, after locks and reallocation cuts. Each weekly run also brings
  every listed cut that it didn't lift back down to its level if the running
  sleeve is above it (audited `SLEEVE_CUT_CORRELATION_REAPPLIED`); it reads
  the running sleeve at that moment, so a drawdown-throttle cut made during
  the run is never raised. A run that cannot evaluate correlation (for
  example fewer than two strategies with closed trades) still does this. A
  cut recorded before levels were kept comes back at half the design
  sleeve. The cut list is not per mode, so a cut made in PAPER also applies
  after a switch to LIVE.
- **The other sleeve controls could raise a cut strategy above its cut**
  until the next weekly run or relaunch: the weekly reallocation, an
  operator lock or unlock, and a drawdown-throttle recovery. Each now keeps a
  listed strategy at or below its cut (a lock is still recorded at the value
  you set; the strategy runs at the lower of the two). A cut made while a
  throttle tier is active halves the throttled sleeve now, records its level
  from the sleeve before the throttle, and the throttle's recovery restores
  that level instead of the pre-cut sleeve; before, the level was taken from
  the throttled sleeve and pinned the strategy at a quarter of design. Each
  cut also records the design sleeve and any lock it halved: a later build
  that changes the design sleeve scales the level, and releasing that lock
  halves the restored sleeve rather than keeping the released lock's value.
  If the cut store can't be read, none of these controls raises a sleeve.
  Not handled: a cut that halved a weekly-reallocation cut is not re-derived
  when a later reallocation would raise that strategy, so it stays at the
  lower level until the cut is lifted.
- **A correlation run that couldn't evaluate wrote no audit row**, so "nothing
  to do" and "never ran" looked the same. Such a run now writes
  `LIFECYCLE_CORRELATION_EVALUATED` with a `skipped_reason` (for example
  fewer than two strategies with closed trades in the window).
- **Found by the sixth review, and by the reviews of its fixes.** All are on
  the close, kill and sleeve paths above; each only sends less, waits, or
  says more.
  - **A close whose answer was lost could be matched to someone else's
    sale.** The check took any filled sale of the same symbol and size, from
    two minutes before the close up to now, oldest first. That could be
    another row's close, another install's close on the shared paper
    account, or your own sale, and the row was then closed while its shares
    stayed open with no stop. The check now only looks at orders sent within
    two minutes either side of the close and not before the row was entered,
    and skips orders that belong to another row. It prefers an order this
    install sent as a close, refuses when two orders could be the close, and
    accepts an order it can't prove is its own only once the broker no
    longer holds the row's shares. When a close's order id arrives after
    the call timed out, it is attached to the waiting check, which then
    reads that order directly.
  - **A close found for a row that had meanwhile been closed** (by the
    reconciler or a stream fill) wrote over that row and announced a second
    close. It now leaves the row as it is.
  - **A close stopped part-way sent nothing.** A shutdown or cancellation
    while a close waited for its bracket legs to be cancelled left the legs
    cancelled and no close sent. A timed-out retry after a refused close
    recorded no guard. The close now sends what the legs left, and a timeout
    is recorded as a close in flight that the next attempt checks first.
  - **Guards from the previous run.** When the saved close guards couldn't
    be read at startup, the next save overwrote them, and a close could go
    out again for a row the previous run had left guarded. They are now
    merged, never overwritten. While they can't be read, no close is sent
    and a KILL press leaves those rows alone; bracket stops and targets stay
    working. That is recorded once per run as CRITICAL
    `CLOSE_GUARDS_UNREADABLE`, which alerts.
  - **The reconciler and a running close.** The reconciler could book a row
    closed while the app's own close for it was still running (booking the
    wrong price for part of it). It could also re-open a closed row while
    that row's own close, or a short's buy-to-cover, was still waiting at
    the broker, so the next sweep sent a second one. It now skips a row
    whose close is running, and counts a row's own working close as a sale.
  - **The kill switch.**
    - It no longer sends a second close for a row the executor closed while
      the kill was working (`closed_elsewhere`).
    - When a row's legs were still working because the order snapshot
      failed, the kill skipped the row with nothing sent. It now cancels
      those legs (or frees the symbol when a leg cancel doesn't land) and
      closes what is left.
    - A kill cancelled mid-flatten could keep a claim that blocked later
      closes of that row; every claim is now released.
    - A KILL press while a flatten is running now says who started that
      flatten: an earlier KILL press, the daily-loss breaker, the drawdown
      throttle, or an automated check. It used to always say an earlier
      press.
    - The dashboard no longer hides "a flatten is still running" under a
      "the kill request failed" error, which can be wrong when a proxy times
      out while the flatten continues.
  - **Correlation cuts, locks and the throttle.**
    - A weekly reallocation that couldn't read the cut store forgot its own
      earlier cut, leaving the strategy stuck at it. It now keeps it.
    - A cut made while a strategy was throttled ignored a lock placed during
      the throttle, so recovery restored the lock and the cut was lost. It
      now halves the lower of the two, and caps the throttle's recovery
      snapshot in every mode, not only the running one.
    - Unlocking while the cut store couldn't be read restored the pre-lock
      sleeve without the cut and deleted the pre-lock record. It now
      restores nothing, keeps the record and says to unlock again. Locking
      again before that keeps the record.
    - Releasing a lock on a path that doesn't re-derive the cut left the
      cut's note of that lock, so a later lock and unlock halved the sleeve
      a second time. The note is now cleared. If it can't be, the unlock
      response and audit say so, and unlocking again clears it.
    - A failed second read during a correlation run lost the recorded levels
      of cuts carried from earlier runs. They are kept.
    - The drawdown throttle, a new cut, an unlock and the recovery confirm
      could read and write the throttle's state at the same moment, one
      undoing another. They now take turns, and the throttle's flatten runs
      after its state is saved.
  - When the running mode can't be read, the strategy page now has a Retry
    button.
  - **What still runs while the saved guards can't be read.** Only sells
    are held back. A resting entry that never filled is still cancelled,
    by the max-hold and end-of-day sweeps, a manual close and a KILL press.
    The first version of this change held those too, so a GTC entry could
    fill after the sweep or kill meant to cancel it. New PAPER and LIVE
    entries are refused until the guards can be read (CRITICAL
    `ENTRY_GUARDS_UNREADABLE`, once per run). An entry is also refused on a
    symbol where the broker holds an order the trade log does not show yet.
  - **The reconciler's record of its own closes.** One failed read of that
    record at startup was never retried, and the next save wrote over it.
    After the following restart, this install's own earlier closes could be
    booked as outside activity. A failed read is now retried, nothing is
    saved over the record while it is unread, and in that time no fill is
    booked as outside activity and any working order on the symbol keeps a
    closed row closed.
  - After a mode switch, the reconciler's links to the executor are set
    before it starts, not after the rebuilt engine's first tick.
  - When every bracket leg had already finished by the time a kill tried to
    cancel it, the kill cancelled every other open order on that symbol,
    including your own manual orders. It no longer does.
  - **One failed read could raise every locked strategy's sleeve.** When
    the saved pre-lock sleeves couldn't be read, lock and unlock treated
    that as "none recorded" and saved the empty list back. That erased
    every strategy's record, and unlock then raised the sleeve to its full
    design value. Now nothing is restored or erased, and the response says
    to try again. The same applies when the weekly reallocator's saved cuts
    can't be read.
  - **A kill could report a clean flatten it could not know was clean.** The
    saved record of broker orders the trade log can't see yet is read with
    the close guards. When it couldn't be read, a kill with no open rows
    counted none and reported everything closed. It now reads that record
    itself, and if the read still fails the kill is reported as not
    confirmed, with the reason in its note.
  - Freeing a symbol's orders for one row during a kill no longer cancels
    another row's close that is still working at the broker, when that
    close's order id is known (a close whose call timed out before its id
    came back can still be cancelled; that row is then reported not
    confirmed). A resting entry the kill cannot read is now still cancelled
    by its own id. That cancel is best-effort: when the broker's circuit
    breaker refuses it, the kill waits out the breaker once if its time
    budget allows and tries again; otherwise the kill's note (and its LIVE
    DECISIONS row) says an entry order may still fill and to check the
    open orders at your broker. A partly filled entry whose rest may
    still fill now leaves the kill reported as not confirmed, with the
    same note: the filled part was closed and the kill read as clean
    while the rest could still fill. That rest counts as ended only when
    the broker reports the order finished; an accepted cancel is not
    enough, since an order waiting to be cancelled can still fill.
    Pressing KILL again re-cancels and re-reads that entry; it used to
    re-check only the close and could then report the kill clean. The
    same check now covers an entry that was booked as a trade after a
    partial fill while the rest kept working (the kill closed the booked
    shares and read as clean), including when that trade's stop and
    target can't be read. After every close has gone out, the kill also
    reads the entry of each trade it closed, even when the entry is no
    longer open, so shares it filled after the trade was booked are no
    longer missed. The kill sends every close first, then every cancel
    (an entry that may still be working is cancelled by its own id
    without being read first), then re-sends any close that failed, and
    only then makes these reads, so they never delay a close, a re-sent
    close or an entry order's cancel. When the list of open orders could
    not be read at the start, it is read again before those cancels, and
    an entry flagged only because of that, and not open in the list read
    again, gets no cancel. The cancels stop at the first one that fails
    for a reason other than the order having ended, or while the broker's
    circuit breaker is waiting. The ones not sent then, and any the kill
    reaches only after its time has run out, go out after the re-sent
    closes (see the round-20 and round-21 sections below). The same goes for a trade the kill finds
    already closed (by the app's own exit logic, another path or the
    operator), whose entry is also cancelled when it may still be
    working, and for a booked trade whose entry may still be working
    while the list of open orders can't be read. When such an entry
    can't be read, the kill is reported as not confirmed (an entry that
    may still be working is reported as possibly working too) and a later
    KILL press cancels and reads it again after its closes. Shares an entry filled beyond what was
    closed for its trade are reported as not closed by the kill, which
    does not sell them (check OPEN POSITIONS and your broker); for a
    trade another path closed, they are reported as possibly still held,
    since that close may have covered them (check your broker's
    positions before selling anything). They are measured once the
    kill's closes are done,
    so a close the kill had to send a second time still counts. A later
    KILL press reports them again until a close the kill sends covers
    them or the kill is lifted. While no close for the trade has gone
    out, the whole trade is reported as not confirmed instead. Pressing
    KILL again also used to re-send a partly filled entry's failed close
    for the entry's full ordered size, selling shares it never bought;
    it is now re-sent for the shares that had filled, or for the booked
    size once the trade is booked. An entry order of this install with no
    open trade now leaves the kill reported as not confirmed when it may
    still fill or has filled. After its cancels the kill reads each such
    order: one still working with nothing filled (its cancel failed, timed
    out or did not end it) may still fill; a partly filled one (left
    working, since part of it is a position, or still working after the
    cancel) may fill further; one that filled before the cancel ended it
    is a position no trade holds, which the kill does not close; and one
    it could not cancel or read (it ran out of time, or the broker's
    circuit breaker was refusing calls) may be either. When the list of
    open orders
    can't be read (the kill tries again before it finishes when the
    broker allows), the kill is reported as not confirmed too.
    These used to be left out, and the kill read as clean. When entry
    orders that may still fill are the only open items (including an
    open trade's entry that filled nothing and was not confirmed
    cancelled, but never an entry the kill could not read), the kill's
    note says so instead of saying a position close was not confirmed.
    A kill press that holds back a close already in flight (the app's
    own, or one sent before a restart) says it may still land; a trade
    held back only because the saved record of closes already sent
    couldn't be read is reported as having no close sent. A GTC
    entry the broker
    reports as done for the day (it resumes the next session) is now
    cancelled like any working entry. The kill's cancel count now
    includes the entries it cancelled while settling them.
  - **A kill no longer strips a position's stop and target before it knows
    it can close it.** For a row whose entry had not been booked as
    filled, the kill cancelled every order of this install on that symbol
    before reading the entry; and for every row it cancelled the stop and
    target before reading them to work out how many shares to close. When
    either read failed, no close went out and the position was left with
    neither. Now only the entry order itself is cancelled before the entry
    is read, and a row's stop and target are read before its close cancels
    the orders on its symbol; if that read fails, nothing of that row's is
    cancelled (except a still-working entry, by its own id), no close is
    sent, and the kill is reported as not confirmed. Two gaps remain: a
    read that fails in the moment between the cancel and the close, and a
    symbol holding two of this install's rows, where the first row's close
    also cancels the second row's stop and target (the app keeps one row
    per symbol).
  - The CRITICAL alerts for held closes and held entries now repeat once a
    day while the hold lasts, instead of once per run (a single alert left
    the health badge's one-hour window while trading stayed halted). The
    badge still counts only the last hour, so between the daily repeats it
    can show clear while closes or entries are still held. If the audit
    call fails or is cancelled, the next held close or entry that day tries
    again. A failed database write of the alert row is only logged
    (`audit.db_write_err`); the alert and the audit file line still go out,
    but the badge, which reads that table, does not count it.
  - An operator-approved HITL trade is no longer used up while the saved
    guards can't be read. It stays approved and is retried on the next tick
    until its review window ends.
  - **The reconciler, again.** A failed save of its record of its own
    closes is retried; before, one failed save marked the ids saved and
    they were lost at the next restart. While that record can't be read, a
    row whose position went flat waits up to three passes (about 90
    seconds) so the app's own earlier close can be recognised and booked
    at its real price; after that it is booked from a quote as before, so
    a loss is not kept from the daily-loss breaker. Three failed reads in a
    row write a `RECONCILER_LIQ_IDS_UNREADABLE` warning, once a day. On stop
    it makes one short last attempt to save ids no pass could save; shutdown
    now also stops the reconciler, engine and market data rebuilt by a mode
    switch, which were left running before. The rebuilt ones are stopped
    first, so the rebuilt reconciler's running pass can no longer write
    over the close ids the old one saves as it stops, and the reconcilers
    of up to five earlier generations left by repeated mode switches are
    stopped again too.
  - After a mode or credential switch, every Finnhub request (news for
    LLM_EVENT, the earnings calendar) failed quietly until the next launch:
    stopping the old market data closed the Finnhub client the rebuilt
    engine shares, and the health page still showed Finnhub as OK. The
    client is now closed only at shutdown (the one the app built, and a
    replacement if one was installed).
  - **A lock that can't save the sleeve it replaces is now refused.** When
    the saved pre-lock sleeves couldn't be read or written, the lock was
    applied with nothing saved, and the later unlock raised the strategy to
    its full design sleeve (a strategy locked from 4% came back at 8%). The
    lock is now refused and nothing changes; the sleeve slider shows the
    error and snaps back. Re-locking a strategy that is already locked is
    unaffected.
  - When an unlock can't finish, its response now says to unlock again
    before locking the strategy again; a lock placed first saves the sleeve
    the strategy runs at then, and the unlock after it restores less. A
    refused lock's message now says that disabling the strategy or pausing
    trading cuts its risk right away.
  - A saved sleeve value that isn't a usable number (NaN, negative, text,
    or a lock above 100%) no longer lets a strategy run at its full design
    sleeve. When locks and weekly-reallocator cuts are re-applied after a
    relaunch or mode switch, such a lock or cut holds the strategy at 0;
    the 0 is saved in its place, and each hold is written to the audit
    log once (`SLEEVE_LOCK_UNUSABLE_ON_REWIRE`,
    `SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE`), counted as a warning and
    shown in LIVE DECISIONS. Setting the sleeve with the Strategy Lab
    slider (a new lock) ends a held lock; an unlock (through the API; the
    app has no unlock control) can end it too, depending on the saved
    pre-lock sleeve. A weekly reallocation that sizes the strategy
    re-derives a held cut; one the reallocator stops sizing returns to
    its design sleeve at the next relaunch, unless LIVE's long-only
    posture excluded it, which keeps the 0. A drawdown-throttle recovery
    can also change a held cut (not a held lock: the throttle never
    raises a sleeve above a lock). For a strategy
    the engine runs, an unlock whose saved pre-lock sleeve isn't usable
    is refused: any lock stays, the record is replaced with the sleeve
    the strategy is locked at (with no lock, the sleeve an active
    drawdown throttle will restore, else the one it runs at), capped at
    its design sleeve and, when it can be read, the weekly reallocator's
    cut; the refusal is audited (`SLEEVE_UNLOCK_REFUSED`), and the next
    unlock restores that sleeve as usual (while a drawdown-throttle tier
    is active, the tier's recovery does). If the record can't be saved, the unlock fails
    with an error and the lock stays. Other strategies' saved pre-lock
    sleeves are kept as they are when the record is rewritten, and locks
    and unlocks now run one at a time, so two at once can no longer lose
    a strategy's saved pre-lock sleeve. An unusable reallocator cut still
    restores nothing on unlock, as before. The app never saves such values
    itself, so
    they only come from a damaged or hand-edited settings store. Before, a
    negative value held the strategy at 0 but a NaN one ran it at its full
    design sleeve (and a NaN lock kept the reallocator's cut from applying
    after a relaunch).
  - **An active drawdown-throttle tier now survives a relaunch or mode
    switch in PAPER and LIVE.** The rebuilt strategies started at their
    full design sleeves, and the throttle's later runs only watch for a
    change of tier, so after the 2-hour keep-alive relaunch, a crash or a
    mode switch every strategy traded at full size while the tier still
    read active (two to four times the size the tier allows) until the
    drawdown got worse or recovered. The tier is now re-applied before
    the first tick, as a cut only (`DRAWDOWN_TIER_REAPPLIED`, shown in
    LIVE DECISIONS). A strategy the tier recorded no sleeve for (added
    after it engaged) is cut too, and the sleeve it was cut from is
    recorded so the tier's recovery restores it. A launch in DEMO still
    clears DEMO's own active tier (and an unstamped one an older version
    saved), but no longer the tier or the kill LIVE or PAPER saved, and
    pressing Start in DEMO or PAPER lifts only that mode's kill. A
    sleeve lock set while a tier is active (or while a throttle run is
    engaging one: the lock now waits for it) no longer raises the
    strategy above the tier's cut; when the tier recovers, the strategy
    returns to the sleeve the tier recorded before it engaged (no higher
    than the lock; a tier that recorded none for it leaves it where it
    is), and a relaunch while a tier is still active keeps it under that
    tier: at no more than that tier's cut of the sleeve the tier recorded
    for it (of the lock, or of a correlation cut under it, when it recorded
    none). Once the tier has recovered, the lock applies in full at the
    next relaunch or re-lock, unless a correlation cut on the strategy still
    applies under it. Until then the strategy stays at the sleeve the
    recovery restored, which is below the lock when the tier recorded less
    than the lock for it. (Corrected in round 21: this said the lock
    applies in full once the tier has recovered.) The sleeve the lock records for an unlock is the one
    the tier will restore, not the cut,
    and a lock is refused while the throttle's saved state can't be read
    (one whose second read of that state fails is applied no higher than
    the strategy ran).
    An unlock during a tier also cuts the strategy to what the tier allows
    for the sleeve it restores, and an unlock that meets a tier engaging
    takes the tier's path instead of restoring above its cut. Unlocking a strategy also no longer reads
    another mode's drawdown tier as active; when the unlock restores the
    sleeve, another mode's active tier is updated to restore that sleeve
    when it recorded the released lock, and lowered to it when it recorded
    more (it is never raised).
  - The task-health count no longer includes the weekly, monthly and
    annual baseline report loops that the unified report scheduler
    replaced: an install that ran them before showed an amber "24/27
    TASKS" with nothing wrong.
  - After a mode switch, closes on the rebuilt engine's first tick now
    reach their strategy and the adaptive learner, the learner is attached
    before the engine starts, and the LLM cost governor runs after the new
    engine is in place (it used to miss it, so a budget stop didn't reach
    LLM_EVENT until the next daily run).
- Tests: `tests/unit/test_p501_claim_audit_fixes.py`,
  `tests/unit/test_p501_review2_fixes.py`,
  `tests/unit/test_p501_review3_fixes.py`,
  `tests/unit/test_p501_review3b_fixes.py`,
  `tests/unit/test_p501_review4_fixes.py`,
  `tests/unit/test_p501_review5_fixes.py`,
  `tests/unit/test_p501_review6_{guard,close,reconciler,kill,sleeves}.py`,
  `tests/unit/test_p501_review7_{executor,reconciler,kill,sleeves}.py`,
  `tests/unit/test_p501_review8_{pending_entry,entry_guards,reconciler,soft_restart_wiring,kill,sleeves}.py`,
  `tests/unit/test_p501_review9_{kill,reconciler,executor,sleeves}.py`,
  `tests/unit/test_p501_review10_fixes.py`,
  `tests/unit/test_p501_review11_{kill,sleeves}.py`,
  `tests/unit/test_p501_review12_{kill,sleeves,shutdown}.py`,
  `tests/unit/test_p501_review13_{kill,sleeves}.py`,
  `tests/unit/test_p501_review14_{kill,sleeves}.py`,
  `tests/unit/test_p501_review15_{kill,sleeves}.py`,
  `tests/unit/test_p501_review16_{kill,sleeves}.py`,
  `tests/unit/test_p501_review17_{kill,sleeves}.py`,
  `src/components/dashboard/DecisionFeed.review{12,13,14,15,16,17}.test.tsx`,
  `src/lib/killResult.review6.test.ts`,
  `src/pages/StrategyDetailPage.review6.test.tsx`, `src/lib/criticalToasts.test.ts`,
  `src/lib/toast.test.ts`, `src/lib/hooks/useCriticalToastWiring.test.tsx`
  and new cases in the journal-review, Algorithm Lab, Support drawer, toast
  system, strategy page and header P&L tests.
- `OPERATIONS.md` describes the installed p50.1 build; its toast and
  strategy-page paragraphs need updating when this ships.

### Fixed — the Alpaca live streams had never connected (P.102, Sep 14)

**What was wrong.** Neither the trade-updates stream (your fills) nor the
market-data stream (live bars) had ever connected, in any release.
`AlpacaClient._supervise` ran `asyncio.to_thread(stream._run_forever)`, but
in alpaca-py 0.43.3 `_run_forever` is a coroutine function. So that call
only built a coroutine nobody ran and returned at once, and the supervisor
logged it as a clean exit. Your log matches: `alpaca.trade_stream_started`
and `alpaca.data_stream_started` once per boot, and zero `paper.fill*`
events. The "dead fill stream on the shared paper account" diagnoses in
P.49.7 and P.80 were almost certainly this bug. The consequences:

- The Reconciler's 30-second REST sync was the only thing booking fills.
- The LIVE daily-risk true-up (C7), which runs when a fill arrives, never
  fired, so the counter stayed at its worst-case booking all day.
- The 18-name core universe got no live bars in PAPER or LIVE.

**Why the fix is not just `await stream._run_forever()`.** With the network
stubbed out, alpaca-py's own run loop:

- **Retries a 406 "connection limit exceeded" with no wait.** It made
  153,000 attempts in one second, and the 406 never reached our backoff.
- **Stops the trade stream for good after one bad message.** It never
  reads or reconnects again, and nothing reports it.
- **Deadlocks on `subscribe_bars` once running.** Called from the app's
  event loop, the loop waits on itself. The strategy warmups call it.

So the supervisor now drives the SDK's connect → subscribe → read steps
itself, on the event loop:

- It waits between retries after any failure: 1 s doubling to 60 s, with
  jitter, for a 406, an auth failure, a DNS error or a dropped socket.
- The wait drops back to 1 s only after a connection has stayed up for a
  minute, so a flapping endpoint can't be hammered.
- The connect is capped at 30 s.
- A stream closes its socket however it ends, including on shutdown, so a
  leaked socket can't use up the connection limit.
- "Insufficient subscription" stops that stream with an error, because
  retrying can't fix it.

Subscription changes go out on the live socket without the deadlock.
`/api/health` gains `streams_connected` per stream, and `streams_running`
no longer counts a supervisor that has given up. A test pins the SDK
internals we rely on, so an alpaca-py upgrade that changes them fails in
tests instead of silently stopping the feed.

**What running the streams changes, and what was fixed because of it.**
The stream and the Reconciler now see the same fills, and the checks added
in P.72 and P.80 were not enough to stop both booking the same one:

- **A stop or target fill could be booked twice.** The stream, the
  Reconciler or a manual/max-hold close could each pass the "still OPEN"
  check and write the close, adding a second audit row and a second update
  to the adaptive learner. Closes are now conditional in the database
  (`TradesRepo.close_if_open`): exactly one path books a close, and the
  others skip their side effects.
- **A just-closed trade could be re-opened with its P&L wiped.** This
  happened when the stream closed a trade between the Reconciler reading
  positions and reading the book: the old position list made the
  Reconciler's orphan re-adopt (Direction 3) treat it as still held. It now
  skips any symbol whose row changed during the pass and checks again on
  the next one.
- **An entry filled in several executions booked the last execution's
  price.** It now books the order's blended average.
- **Fills from other installs on the shared account are ignored,** as
  before: their order ids aren't in this install's index.

**Shared built-in paper key.** Alpaca allows one market-data websocket per
account. Once several installs run this version, one gets live bars. The
others get a 406 and retry about once a minute, logged as
`alpaca.ws_406_reconnect`, and their core-universe bars stay at the startup
snapshot, which is how every install behaves today. Our websocket set is 20
symbols (18 core + 2 from warmups; the 40 small-caps are REST-polled),
under the ~30-symbol cap.

**Verified:**
- 23 new unit tests. 18 of them were run against the old behaviour and
  fail: 13 stream tests against the restored original methods, 5 fill-race
  tests against an emulation of it.
- The full unit suite and the integration tests that boot a real client.
- Offline, against a local fake Alpaca websocket server (real SDK, real
  websockets, the real 1m→5m aggregation): 406 backoff timing, a correct 5m
  bar from six 1m bars, a subscription change on a live socket without
  stalling the loop, partial and full fills with the blended price,
  reconnect after a drop, and a clean stop with both sockets closed.

**Not verified yet:** a run against Alpaca's real endpoints. That needs a
PAPER boot on the shared key, which can place orders, so it waits for your
go-ahead.

**Known, not fixed here:**
- A stop or target fill that arrives before the entry fill is recorded
  still closes the row at the intended entry price.
- Each fill from another install logs `paper.fill_unknown_order` as a
  WARNING.
- ~~The feed watchdog is also refreshed by the small-cap REST poll, so it
  doesn't notice when the websocket bars stop.~~ Fixed below (the core
  symbols' own bar freshness).
- The first 5m bar after a connect covers only part of its bucket.
- Fill handlers are registered after the streams start, so a fill in the
  first second after boot is left to the Reconciler.
- The tests no longer open real websockets: a conftest fixture parks each
  stream's connection loop.

### Fixed — background loops that stopped, or kept running while failing, without saying so (Sep 21)
A read-only check of the running p50.0 app found its websocket bars frozen
since Friday while every indicator was green, and an audit of all 36
periodic loops found most of them could fail without anything showing it.
What changed:
- **The websocket feed is judged by its own bars.** The feed watchdog read a
  timestamp that the small-cap REST poll refreshes every minute, so a stream
  that delivered nothing (the P.102 fault, still in p50.0) left the core
  symbols frozen behind a healthy badge. The health summary now reads how
  old the core symbols' own 5-minute bars are (`core_bar_age_s`,
  `core_symbols_stale`), and in market hours a stale core feed turns the
  badge amber. During market hours the small-cap poll also fetches, in the
  same batched REST call, any core symbol whose stream bars stopped. Round
  20 found that this rescue itself kept a dead stream reading healthy; see
  "A stopped websocket stream stays flagged while the REST rescue refills
  its bars" below.
- **The reconciler has a heartbeat.** The REST fill and close sync had no
  liveness row at all. It now beats every pass, with the pass's error, and a
  degraded episode that recovers says so (`RECONCILER_RECOVERED`), which also
  closes its incident. A `DATA_FEED_DEGRADED` or `RECONCILER_DEGRADED`
  incident left open by a restart closes on its own once the condition
  clears.
- **Every loop's heartbeat carries its failure.** A loop used to beat
  "alive, no error" whether its work succeeded or not. Each now reports what
  its last cycle could not do (round 20 below names the few that still do
  not), and the Settings panel and the TASKS pill show it (amber). The ones that mattered:
  - the daily-loss breaker says why it skipped an evaluation (the account
    could not be read, the realized or open P&L could not be read, or no
    breaker is wired) instead of reading healthy while evaluating nothing;
  - the drawdown throttle says when its equity series is unreadable, empty
    or stale (its kill tier could not fire, unnoticed);
  - the equity writer no longer writes a failed read as 0 (it skips the row
    and says why), and no longer falls back to the startup broker while a
    mode switch rebuilds (it could stamp the new mode on the old account's
    equity);
  - the clock-skew check probed a host that does not serve HTTPS, so the
    skew was never measured; it now uses hosts that answer, and the summary
    says how old the measurement is;
  - the weekly database VACUUM had never succeeded (a thread error on every
    attempt); it now runs;
  - the audit-count cache drops back to a live count when its read fails,
    instead of serving frozen counts;
  - the pairs scan loop retries its own failed scan in 15 minutes (it
    waited 7 days; a rescan started by a rebuild runs once, see round 20
    below), and the daily-bar cache judges a run by what it actually
    refreshed.
- **A dead safety loop is an alert.** A heartbeat that stopped reached
  nothing: not the badge, the incident ledger or any alert. The daily-loss
  breaker, drawdown throttle, reconciler, override-expiry and equity-writer
  loops are now watched every minute: a dead one is audited
  `LOOP_HEARTBEAT_DEAD` (critical, so it reaches the ledger and your alert
  channel) and turns the badge red in PAPER and LIVE (in DEMO too for the
  hour, as every critical audit does, then amber; see round 20 below); its
  recovery closes the incident, in the same run or, from round 20, after a
  relaunch once the loop beats again. In LIVE, a breaker, throttle, reconciler or override-expiry loop
  that runs but fails also turns the badge red.
- **Loops that were never started now are.** Self-refine, the conviction
  evaluator and the baseline validation books only started if their piece
  existed at boot, so a boot without a key (or before the live key was
  saved) never ran them, even after the engine was rebuilt. They start
  always and idle until there is something to do. A rebuild now builds the
  validation books when a boot could not, and the conviction evaluator runs
  within minutes of a rebuild instead of up to 6 hours later.
- **One rebuild at a time.** Two overlapping rebuilds (Restart pressed
  during a mode switch, a credential save, a second window) could each start
  a full engine; the loser kept running with nothing referencing or
  stopping it. Rebuilds now wait for each other.
- **A rebuild re-points everything.** The parameter tuner and walk-forward
  check kept the startup mode, and self-refine the old engine, after a mode
  switch. A fresh conviction gate starts from the saved proven set, never
  the old default seed.
- **Rows for loops not running this session are labelled.** A loop this run
  does not start (baseline off, no key) left an old row that read dead
  forever; it now reads "not running this session" and is not counted.
- **A foreign position with no price no longer blinds the breaker.** One
  position the broker returned without a price (possibly another install's,
  on the shared paper account) failed the whole positions read, so the
  breaker skipped every cycle. Such a row is now kept with its P&L marked
  unknown; the breaker skips only when it is one of this install's own
  positions, and says so.
- **The event sources restart.** A news or filings source whose task ended
  stayed dead until a relaunch (a restart could not revive it), and
  `/api/events/health` still said ok. It now respawns, reports `degraded`,
  and each source has a heartbeat. An empty watchlist no longer spins the
  event loop.
- **Starting a mode clears only that mode's kill.** At startup, DEMO (and the
  one-time PAPER migration) replaced the whole shared kill row with an
  unkilled one, erasing another mode's kill riding on it. It now removes only
  its own kill and keeps the other mode's. That includes DEMO's own kill
  riding on a LIVE kill, which startup never cleared (only Start in DEMO
  did), so DEMO started killed on every launch. LIVE's kill is still left
  exactly as it was. Engaging a DEMO or PAPER kill no longer replaces another
  mode's engaged kill either. That includes a row that already held this
  mode's own earlier kill (possible after a failed database read or write),
  where every other mode's kill on it was dropped. Pressing Start in LIVE
  when the stored kill could not be read still resumes LIVE, but it no longer
  overwrites the stored kill: another mode's kill on it is kept, and a LIVE
  kill stored there comes back at the next relaunch or engine rebuild in LIVE
  (press Start again then). In any mode, a Start that could not read or
  update the stored kill now says so in LIVE DECISIONS: its "Kill switch
  cleared — trading resumed by operator" entry adds that the saved kill was
  left as it is, and that a kill saved there for the mode the Start was
  pressed in, which it names, comes back at the next relaunch or engine
  rebuild in that mode. In DEMO it says that such a kill comes back at the
  next engine rebuild in DEMO and that a relaunch in DEMO clears it, since
  startup clears DEMO's own saved kill. (Corrected in round 21: the entry
  said "this mode", which read as the mode on screen, and in DEMO it
  overstated what a relaunch does.) The entry is saved to the
  same database, so while the database is still failing it can be missing
  from LIVE DECISIONS (it is still written to the audit file).
  Such a Start logs `kill.reset_preserved_row_unreadable` when the read
  failed, and its `KILL_SWITCH_CLEARED_API` audit row carries
  `stored_kill_row_unchanged` and the mode; the Start response itself does
  not say so. An engage over a row that already held this mode's kill logs
  `kill.persist_kept_other_mode_kills` when it keeps another mode's kill.

### Fixed — found by reviewing the fixes above (Sep 21)
A review of the fixes above found the gaps below. Each fix was designed, checked
by independent skeptics against the code, and applied with tests that fail on
the code before it. Where a fix makes an earlier bullet in this section wrong,
that bullet has been corrected in place too.

**The websocket feed.**
- **A stopped websocket stream stays flagged while the REST rescue refills its bars.** The websocket feed check still missed a dead stream. It read the newest bar in each core symbol's ring, and the small-cap poll's REST rescue refills those same rings once a core symbol goes 10 minutes without a bar. Each refill reset the age the check read. A dead stream therefore read healthy except for about a minute at a time. Depending on how the two loops' timings lined up, the feed incident either flapped between degraded and recovered every 5 to 15 minutes or was never recorded at all. Now the health check reads only the bars the stream itself delivered: a core symbol is measured from where its newest stream bar ended, or, when the stream has not delivered it in this run, from when this run began waiting on it. (Since round 21. Before it, the check read a symbol's ring bars again once a stream bar had cleared the rescue's mark; see the round-21 section below.) The first REST bar the rescue pushes into a core symbol's ring marks the symbol as rescued, and a stream bar for it clears the mark. The strategies still read the REST bars.
  - In market hours, once none of the core symbols has a bar from the stream that ended in the last 10 minutes (about 10 minutes after the stream stops), the feed reads degraded, and it stays degraded while the rescue runs. You get one `DATA_FEED_DEGRADED` for the outage and one `DATA_FEED_RECOVERED` when the stream delivers again. A relaunch during the outage writes another `DATA_FEED_DEGRADED` once the new run finds the stream stopped, and it joins the same open incident. The self-heal sweep leaves the incident open as long as the stream stays stopped in market hours; after a relaunch it closes it only once the stream has delivered a bar in the new run. The close still closes it (see below); a rebuild no longer does.
  - When nothing else has turned the badge red, it names the cause: "websocket bars stopped", plus "rest rescue core symbols N" while the rescue is keeping N of them current. The Data feed row shows the stream's state whatever colour the badge is.
  - The popover's Data feed row used to show the broker's source, which reads "live" after any REST fetch, so a stopped stream showed "live ✓" under an amber badge. It now reads "websocket stopped · REST rescue on N symbols" (or "websocket stopped" before the first refill) with ✗. Any degraded feed gets ✗, even when the source still says "live".
  - A symbol counts as rescued only while the rescue is actually keeping it current: the poll must be succeeding, and the symbol's ring must hold a bar that ended in the last 15 minutes. In the session's first 15 minutes that age is counted from the open. So a symbol still marked from the previous session counts as rescued until 9:45, even if the poll has not refilled it that day. Only a stream bar or a rebuild of market data clears a symbol's rescue mark, so the mark outlives a failing poll and the night. If the stream is stopped and either the poll is erroring or a rescued symbol's newest bar is more than 15 minutes old, the badge adds "rest rescue failing" and the Data feed row reads "websocket stopped · REST rescue failing". Before the open and after the close nothing counts as rescued, since the rescue does not run then. (Since round 21. Before it, today's open, still ahead, read every core symbol as 0 seconds old and rescued before the open.)
  - The health summary gains `core_stream_stopped`, `core_symbols_rest_rescued` and `core_rest_rescue_failing` (null in DEMO). `core_stream_stopped` is also null outside market hours and in the open's first 10 minutes, when the stream is not judged (since round 21; it read false then). The `DATA_FEED_DEGRADED` and `DATA_FEED_RECOVERED` rows gain `core_stream_stopped`, `core_symbols_rest_rescued` and `core_rest_rescue_lapsed`. A `DATA_FEED_DEGRADED` row written while the stream is stopped also carries a plain-English note that says so and describes what the rescue is doing at that moment. That row is written only once, when the feed turns degraded. A rescue that starts, or starts failing, after that shows only on the badge and the Data feed row. If the rescue is already failing when the row is written, the note names the poll's error, or how many symbols were not refilled in the last 15 minutes, and does not count those symbols as being refilled.
  - As long as the stream is still delivering bars for any one core symbol, the feed does not read as degraded, however many of the others the rescue is carrying. Those symbols are counted in `core_symbols_stale` and `core_symbols_rest_rescued`. But the badge does not turn amber for them or name them, and the Data feed row shows the broker's source.
  - The rescue's pace is unchanged. A core ring is refilled only once it has no bar that ended in the last 10 minutes. The REST bars the strategies read can therefore be up to about 15 minutes old, and the newest can be a partial bar fetched while it was still forming.
  - A Restart, a mode switch or saving an Anthropic key no longer makes the feed flap (round 21). Each of these rebuilds market data, and the rebuilt instance now keeps where the stream's bars reached, so a stream that was already dead stays flagged through the rebuild: no `DATA_FEED_RECOVERED` closes its incident and no new `DATA_FEED_DEGRADED` follows. After a launch in market hours, a stream that is dead from the start is caught about 10 minutes after the launch (at 9:40 for a launch before the open), because its age is the time since the launch, not the age of the start-up backfill's bars.
  - The feed is not judged outside market hours, nor in the open's first 10 minutes. It is recorded as recovered at the close even if the stream is still stopped, which closes the incident. That row's `core_stream_stopped` is null, and its note says the stream is only judged in market hours and how long ago the stream's newest core bar ended, or that the stream has delivered none since the app started. (Since round 21; before, it read false, as if the stream were fine.) If the stream is still stopped at the next open, the feed reads degraded again from 9:40. Market hours here mean weekdays 9:30 to 16:00 ET by the clock, not the exchange calendar. On a weekday market holiday the feed reads degraded from 9:40 with "websocket bars stopped", and a `DATA_FEED_DEGRADED` row is recorded although no bars are expected. After an early close the same happens from 10 minutes after the close until 16:00. On those days the badge can also show "rest rescue failing", because REST has no new bars to refill with.
  - `core_bar_age_s` and `core_symbols_stale`, on the health summary and on the `DATA_FEED_DEGRADED` and `DATA_FEED_RECOVERED` rows, count only the bars the stream delivered, never the REST rescue's or the start-up backfill's. `core_bar_age_s` is how long ago the newest core bar from the stream ended; a symbol the stream has not delivered in this run is measured from when this run began waiting on it. Once the open has come, a symbol is measured from the open if that is later; before the open the ages are real. (Since round 21. Before it, the start-up backfill's bars counted, and before the open today's open, still ahead, read every core symbol as 0 seconds old.) Before round 20, `core_bar_age_s` could read fresh right after each refill while the stream was dead (0 when the newest REST bar was still forming). The badge and the popover do not show `core_bar_age_s`. It appears only in the summary and on those rows.
- **A bar the REST poll fetches again is counted once.** The poll's window overlaps the previous one on purpose, so each fetch pushes the newest bar again: every minute for the small caps, and at every refill for rescued core symbols. Each re-push added another reading to that symbol's ATR. A two-hour test run of the poll on made-up prices read about half the true ATR. That loosened SMALL_CAP_RUNNER's range/ATR entry gate and shrank ATR-based stops and targets, which could let risk-based sizing buy more shares against the tighter stop. Each re-push also counted the bar again in the 15-minute and 1-hour bars, so their volume grew with every re-push. Re-pushing the last 5-minute bar of a quarter hour appended a duplicate 15-minute bar, and re-pushing the last one of an hour appended a duplicate 1-hour bar. Now the ATR counts each 5-minute bar once, and counts a REST or backfill bar only after it has ended: the still-forming version is skipped and the completed one is counted. A replaced 5-minute bar rebuilds its 15-minute and 1-hour bars from the 5-minute bars they hold.

**Background loops and their heartbeats.**
- **A relaunch no longer reports the last run's rows as dead safety loops.**
  The safety-loop watchdog's first check ran before this run had registered
  its loops, so every stale row left by the last run read dead, with no
  start-up grace. On a DEMO or keyless relaunch after the app had been off
  long enough for those rows to go stale, it audited `LOOP_HEARTBEAT_DEAD`
  for every safety loop, the reconciler included, which DEMO never runs: a
  page to your alert channel and an hour of red badge. The watchdog now
  starts judging only once this run has registered its loops.
- **The badge no longer trusts an old safety-loop check.** The audit-cache
  loop checks the safety loops every minute, and the badge used its last
  verdict without looking at its age. If that loop stopped, or its check
  failed every time, the last verdict ("nothing dead") stayed on the badge
  for good. A safety loop that died afterwards then reached neither the
  badge, the incident ledger nor your alert channel: only its own row in the
  TASKS pill and the Settings panel showed it. A verdict older than 3
  minutes (three missed checks), or no check within 3 minutes of the loops
  being registered, now reads `safety_loops_unverified`: red in LIVE, amber
  in PAPER and DEMO. `/api/health/summary` gives the verdict's age
  (`safety_loops.age_s`) and the flag (`safety_loops.unverified`); a time
  stamp that cannot be read counts as unknown, not as stale. After the
  computer wakes from sleep, LIVE can read red until the next check: nobody
  checked the loops while it slept. The audit counts on the badge (critical
  events in the last hour, for one) are refreshed by the same loop and are
  not yet checked for age.
- **A dead-loop incident closes after a relaunch, and only when the loop
  beats again.** A `LOOP_HEARTBEAT_DEAD` incident closed by itself only on
  the watchdog's recovery audit, and the watchdog's list of dead loops
  starts empty at every launch, so relaunching the app, the natural fix,
  left the incident open for good. The incident self-heal sweep (at startup
  and in the 10-minute ops loop) now closes it once the loop has beaten in
  this run after the incident was last seen, with the note `auto-resolved:
  the <loop> loop has beaten again since`. A loop this run does not start
  (the reconciler in DEMO), or whose only beat is the last run's, keeps its
  incident. The watchdog also closed incidents it should not have: a loop
  stopped on purpose (a switch to DEMO stops the reconciler) left the dead
  list and was audited `LOOP_HEARTBEAT_RECOVERED`, which closed the incident
  although the loop never beat again. It now leaves that incident to the
  sweep, and a restarted loop still in its start-up grace stays on the dead
  list until it beats. A loop whose first beat comes after the startup sweep
  (the drawdown throttle waits 5 minutes) has its incident closed at the
  next ops pass.
  Each incident the sweep closes this way also shows in LIVE DECISIONS as "Incident closed automatically" (loop heartbeat dead — the condition cleared), like the sweep's other closed incidents. That row does not say which loop it was; the incident's note does.
- **A dead safety loop is critical in every mode, DEMO included.** The section above
  said only that a dead safety loop turns the badge red in PAPER and LIVE.
  `LOOP_HEARTBEAT_DEAD` is critical in every mode, so in DEMO too it reaches
  the ledger and your alert channel and, like every critical audit, turns
  the badge red for the hour. It stays critical in DEMO because the safety
  loops carry on across a switch to PAPER or LIVE: one that died in DEMO
  would otherwise reach LIVE without a page. After that hour, a loop that is
  still dead keeps the badge red in PAPER and LIVE and amber in DEMO. Its
  recovery closes the incident, in the same run or, from this fix, after
  a relaunch (see above). Keeping it critical in DEMO is intended; this
  bullet corrects the wording above, not that behaviour.
- **The TASKS pill no longer says "safety loop down" for a loop that has
  just started.** After a relaunch the drawdown throttle waits 5 minutes
  before its first beat, so its row kept the last run's beat, which reads
  dead once the app has been off a while. The pill counted it dead and
  turned red, while the health badge, which gives a loop this run has just
  started a start-up grace, stayed green. `/api/health/tasks` now marks the
  rows inside that grace (`in_grace`), and the watchdog uses the same flag,
  so the two agree. The grace is twice the loop's interval, at least 2
  minutes, counted from when this run started the loop; after it the row
  reads dead as before. A row in its grace shows grey, with a ⚪ dot in the
  pill and a grey dot in the Settings panel, and both show the note
  "starting - no beat yet since it started (judged dead after its start-up
  grace)". The pill's tooltip adds "N starting (no beat yet in this run)".
  A starting row counts toward the total but not as alive, and does not
  colour the pill.
  In the Settings panel a starting row is now listed below the dead rows and the rows whose last cycle reported an error, and above the healthy ones; before, it was listed at the top with the dead loops.
- **The override-expiry loop no longer shows a LIVE read failure after you
  leave LIVE.** When a LIVE cycle could not read the overrides record, the
  error stayed on the loop's heartbeat after a switch to PAPER or DEMO,
  where nothing is read, and showed as an amber "erroring" safety loop until
  you were back in LIVE with a clean read. Outside LIVE the old error is now
  cleared; back in LIVE the loop reads the record again and reports any new
  failure.
- **A restart or mode switch records the new account's equity at once.** The
  equity writer, which writes the equity rows the drawdown throttle reads,
  slept its full 30-minute interval through a rebuild. After a switch into
  LIVE the throttle meanwhile read an empty or days-old LIVE series, and as
  a failing safety loop in LIVE it turned the badge red. A rebuild now wakes
  the writer as it finishes (a failed one too), so the new account's row is
  recorded straight away. That wake lands just when a LIVE switch's account
  check may undo the switch, so the writer now skips the row when the engine
  changed while it was reading (a rebuild started, another broker was
  connected, or the mode changed), and stamps each row with the mode it read
  together with the broker: one account's equity is not recorded under
  another mode. The skip is logged
  (`equity_writer.row_skipped_engine_changed`), not shown on the heartbeat,
  and the undo's own rebuild wakes the writer again. After a rebuild that
  left no broker or executor, the writer's next cycle now says `not_wired`
  instead of reading clean. When the rebuild left no engine at all (a
  rebuild that failed), its later cycles, every 30 minutes, read clean
  again; the badge's `engine_not_running` is what keeps saying so. The
  throttle can still report the missing or old series once, if its own
  5-minute check runs during the rebuild or in the seconds before the
  writer's row lands; its next check reads the new row. If the writer's
  reads fail on that woken cycle, it records no row (its heartbeat says
  why) until its next cycle, 30 minutes later, and the throttle keeps
  reporting the missing series meanwhile (red in LIVE).
- **Keyless DEMO starts run the tuner, the walk-forward check and the
  drawdown throttle for DEMO.** A start with no key and no mode chosen
  switches itself to DEMO after these three are built, and they stayed on
  PAPER until the next Restart or mode switch. The wiring check reported
  the two learners as two amber gaps on every keyless start, and the
  drawdown throttle read PAPER's equity rows instead of DEMO's (none, on an
  install that only runs DEMO, so it never evaluated). All three now switch
  to DEMO at that point, the throttle with DEMO's tiers and DEMO's starting
  equity, and the wiring check now also reports a drawdown throttle running
  for another mode as a gap.
- **News and filing sources say why they fail.** When SEC refuses a request
  (HTTP 403), the EDGAR client returns no filings and backs off, longer each
  time up to 5 minutes, while the source's heartbeat expected a beat every
  minute, so the row read dead much of the time with no reason given. Its
  heartbeat now allows for the back-off and carries the reason: "SEC
  answered HTTP 403 (N in a row) - no 8-K filings are being read". While the
  app sends its own placeholder User-Agent the note adds that SEC requires
  one with a real contact email (set `EDGAR_USER_AGENT`); with any other
  User-Agent it says SEC answers 403 both to a User-Agent it does not accept
  and to an IP over its request-rate limit. A 429 and a failed fetch are
  named too. While SEC refuses the polls, the EDGAR row, and with it the
  TASKS pill, reads amber. On an install that has not set
  `EDGAR_USER_AGENT` the app sends that placeholder, which SEC refuses, so
  that is all the time; `EDGAR_USER_AGENT` is set in the environment or the
  `.env` file, and the app has no screen for it. The Finnhub news source
  read healthy while its fetches failed, because the Finnhub client logs a
  failed request and returns nothing. The client now keeps what its last
  request could not do (the HTTP status, the error type, or this app's call
  budget running out; never the error text, which can carry your API key in
  the URL, and its request-error log line now records only the type too),
  and the source's heartbeat and `/api/events/health` say "news fetch failed
  for K of N symbols: ...". With a Finnhub key and the default news
  watchlist (the 18 scan symbols), each poll asks for all 18, but this app
  allows itself 12 Finnhub calls a minute: 6 symbols go unfetched on every
  poll, more when the earnings screen or the earnings strategy used calls in
  the same minute. The news row, and with it the TASKS pill, then reads
  amber all the time with "news fetch failed for 6 of 18 symbols: Finnhub
  call budget exhausted (this app's per-minute limit)". Those symbols were
  skipped before too; only now is it shown. The client's record of its last
  request is shared with the app's other Finnhub calls (the earnings screen
  and the earnings strategy), so one of those finishing at the same moment
  can hide one symbol's failure or add one. A single failed symbol in any
  other poll shows amber for that poll, and the count says it is partial.
  `/api/events/health` now gives the EDGAR reason as well, in that source's `last_error`; before, a poll that returned normally always cleared it, so a refused or failed EDGAR poll read null there. The endpoint's `status` still reads `ok` while SEC refuses the polls: it reads `degraded` only when a source's task has ended.
- **A failed pairs rescan after a rebuild says it is not retried.** The section above
  said the pairs scan retries a failed scan in 15 minutes (it waited 7
  days). That holds for the pairs scan loop's own scans. The rescan a
  rebuild starts (a Restart, a mode switch or a key save) runs once; when it
  failed, its heartbeat still expected another scan within 30 minutes (the
  cadence set for the loop's own 15-minute retry) and read dead an hour
  later, while nothing retried it. Its row now says "... - this rescan
  (after a restart or mode switch) is not retried: PAIRS tracks no pairs
  until the weekly pairs scan or the next Restart" and stays alive, amber
  with that error. If the loop's own last scan had failed too, its 15-minute
  retry comes sooner than the note says.
- **Not every loop's heartbeat carries its failure yet.** The
  walk-forward and sleeve-reallocation loops beat once as they start, before
  their boot delay, and that beat cleared the last run's error, so a
  relaunch hid it until the loop next ran. Those two start beats now keep
  the last error. What still beats without its failure: a
  sleeve-reallocation cycle that is skipped (nothing to act on yet, a
  drawdown tier active, or the throttle's state could not be read) reads
  error-free; the ops loop beats without its steps' failures (its wiring
  check reports what it finds, its own errors included, through the wiring
  gaps, and the incident sweep and repair-ticket drafting only log theirs);
  and the internet check reports through `internet_ok`, not a heartbeat
  error.

**The kill switch.**
- **A held-back trade's working entry order is now cancelled.** The kill sometimes holds back a trade's close: the app was already closing it, the trade could not be re-read, the saved record of closes already sent could not be read, or a close was already in flight for it. When that happened, or when the kill ran out of time before reaching the trade, nothing cancelled, tracked or reported that trade's entry order. A partly filled entry could go on filling after the kill, and the kill's note did not mention it. The sweep of leftover entry orders leaves a partly filled one working, since part of it is a position. Such an entry is now handled like the entry of a trade whose close went out. When it may still be working (listed open, the list of open orders unreadable, or left working by an earlier press), it is cancelled by its own id after every close and then read. (Since round 21: an entry flagged only because the list was unreadable, and not open when the list is read again before the cancels, gets no cancel; it is still read and reported.) That cancel never touches a stop or target. If the cancel does not end the entry, the kill's note (and its LIVE DECISIONS row) says part of an entry order may still be working, and the note says to check the open orders at your broker. The trade is still counted only once among the unconfirmed items. Two gaps remain. The first is a trade whose entry has not been booked as filled yet. If such a trade is held back because it could not be re-read, because the app was already closing it or because a close was already in flight, or if it was not reached, the kill still does not cancel a partly filled entry. The trade itself is counted as not confirmed. The second is a kill that stops because the broker's circuit breaker would still be refusing orders when its time ran out. The trades after the one it stopped at are counted as not confirmed, but their entry orders are not cancelled or reported unless an earlier press left them working. The entry of the trade it stopped at can be reported as possibly working, but a first press does not cancel it. A later KILL press sends that cancel.
- **An entry cancel the kill reaches after its time has run out still goes out, after the kill has checked its closes.** On a slow broker a KILL press could use up its time on closes before it reached its entry cancels. An entry order that might still be working (for example one an earlier press had left working) then got no cancel at all: it was reported as possibly working, but nothing cancelled it. Now that cancel goes out by the entry's own id after the kill has checked its closes and re-sent the failed closes it is still allowed to re-send, so a failed close (a position with no stop) does not wait behind it. The kill re-sends no failed close when its time ran out before it reached every trade, or when the broker's circuit breaker would still be refusing orders when that time ends. Those closes are counted as not confirmed, as before. Only the read after the cancel is skipped. The entry therefore stays reported as possibly working and unread, and a later KILL press cancels and reads it again. Since round 21 the cancels sent inside the kill's time stop the same way, and the ones not sent join these late cancels (see the round-21 section below). These late cancels stop at the first one that fails for any reason other than the order having already ended (a timeout, a breaker refusal, another error). A timeout or an error counts toward the broker's circuit breaker, and a breaker refusal means the breaker is already refusing calls. The cancels not sent are logged (`kill.late_entry_cancels_stopped`) and those entries are also reported as possibly working. A broker that is slow but still answers gets every late cancel, one after another, so the press can take longer to finish. Until it finishes, another KILL press reports the flatten as still in progress, and Start does not lift the kill.
- **The note no longer says "past what was closed" for a trade the kill did not close.** Sometimes an entry order that may still be working could not be read. The kill's note then always said the shares it filled past what was closed were unknown, even when the kill had not closed that trade (its stop and target could not be read, its close failed, its close ended with nothing filled and was not re-sent (since round 21), or it was held back or not reached). The kill's result now counts those entries separately (`pending_entries_rest_working_unread_not_closed_by_kill`). For those entries the note says the kill did not close the trade, so what its entry filled is unknown and its position may still be open, and to check your broker's positions. A held-back trade may still have a close in flight from the app, and the note's separate clause for that close still says it may land. Entries of trades that were closed (by the kill, by their own stop or target, or outside the kill) keep the "past what was closed" wording. The LIVE DECISIONS row is unchanged: it says only that the entry could not be read (fills unknown).
- **An entry order the breaker refused is counted once.** Take a re-press while the broker's circuit breaker is open. The entry of a trade not yet booked as filled could be counted twice: once when the kill settled that entry, and once for its cancel by id after the closes. The note then said "2 entry orders may not have been cancelled" for one order. The count is now kept per trade, so the kill's note and its LIVE DECISIONS row count each entry order once. A read after the closes that the breaker refused is still not counted there, since that clause says the order may not have been cancelled. That entry is reported as unread instead, and as possibly working when it may still be working.
- **A cancel refused because the entry had already ended is logged as a refusal.** The kill logged every failed cancel of an entry by its id, other than a timeout (`kill.entry_cancel_by_id_timeout`), under the error name `kill.entry_cancel_by_id_err`. That included the broker's answer that the order had already ended. This answer is routine now, because an entry that may still be working is cancelled before it is read. It (a 404 or 422, or "not cancelable") is now logged as `kill.entry_cancel_by_id_refused` with the broker's message, and other failures keep the error name. Counts and notes are unchanged by this, but such a refusal does not stop the late cancels above. A log alert keyed on the error name no longer sees these refusals.
- **The kill explanation names this mode's own kill.** When a PAPER or DEMO
  kill rode on another mode's stored kill, the status badge, dashboard, kill
  banner and session brief explained it with that other mode's reason, and
  the banner showed that mode's time. For example, a PAPER -5% daily-loss
  kill read "Operator engaged the kill switch via the UI button." with DEMO's
  date. They now give this mode's own reason, and the banner its time. When
  the database holds no kill for this mode, or cannot be read, they give the
  running kill switch's own reason, or "Engine paused — reason unknown.". The
  kill banner now also shows such a kill, without a time. Before, they gave
  another mode's reason (and the banner its time) when only that mode's kill
  was stored, and the banner stayed hidden when the database held no kill at
  all or could not be read. The startup and engine-rebuild log lines for a
  kill restored from the database also name this mode's reason (and, at
  startup, its time).

**Sleeve locks and the drawdown throttle.**
- **A lock placed during a drawdown tier now says what a relaunch during the
  tier gives.** When the tier had recorded a sleeve for the strategy, the
  lock's note said a relaunch while the tier is active runs it at "the
  tier's cut of the lock". For such a strategy a relaunch cuts from the
  sleeve the tier recorded, not from the lock: after a relaunch during the
  half-size tier, a 6% lock runs at 4% when the tier recorded 8% and at 2%
  when it recorded 4%, not at 3%. The note now names this tier's cut of the
  sleeve the tier recorded and says that a less severe tier the throttle
  steps down to allows more, so the number is the most this tier allows, not
  a limit for as long as a tier is active. (A 6% lock during the
  quarter-size tier, with 8% recorded, runs at 2%; after a step down to the
  half-size tier it runs at 4%, and so does a relaunch then.) It adds "not
  of the lock" only when the recorded sleeve differs from the lock. For a
  strategy the tier recorded no sleeve for, the note still says the tier's
  cut of the lock, which is what a relaunch gives it when no correlation cut
  applies. Only the note changed; the sleeve the lock applies is the same.
  The Strategy Lab slider does not show lock notes; they are in the lock's
  API response.
  When the stored tier is one this mode's ladder does not have, its cut is unknown, a relaunch does not re-apply it and the throttle never recovers it. Since round 21 the note says so and makes no other promise: the tier is not one of this mode's drawdown levels, the throttle never recovers it or restores a sleeve for it, a relaunch runs the strategy at no more than the lock (or a correlation cut under it), and until then the strategy stays where it runs, a re-lock included. An unlock under such a tier says the sleeve is left where it is and that nothing restores the pre-lock value while that tier is stored. (Round 20's version of these notes still promised the tier's recovery.)
- **A lock held down by both a tier and a correlation cut no longer says the
  lock applies in full after the tier.** The tier notes said so, but the cut
  still applies under the lock at a relaunch or a re-lock: an 8% lock over a
  6% cut, where the tier recorded 6% for the strategy, comes back at 6%
  after the recovery and stays at 6% through a relaunch or a re-lock. The
  note now says that once the tier has recovered, a relaunch or a re-lock
  runs the strategy at no more than the correlation cut, and that the lock
  applies in full once nothing cuts it. For a strategy the tier recorded no
  sleeve for, the note also said a relaunch during the tier cuts the lock
  and the recovery then restores the lock. A relaunch applies the cut before
  the tier, so the tier cuts from, records and restores the cut's level, and
  the note now names that level.
- **A lock over an unreadable correlation-cut store no longer claims a
  cut.** The lock held the strategy no higher than it ran, as before, but
  the note said "a correlation cut on it is still in place" when the store
  only could not be read. It now says the store could not be read, and that
  a correlation cut or a drawdown tier still applies under the lock at a
  relaunch or a re-lock. During a tier, the tier notes say a correlation cut
  may still apply. Only the note changed: the lock's response and its
  `SLEEVE_LOCKED` audit record still set `correlation_cut_capped` in that
  case.
- **An unlock no longer names a correlation cut that a drawdown tier made.**
  An unlock restores the sleeve under the throttle's state lock, and a
  throttle run waiting on that lock could engage a tier and cut the strategy
  right after the restore. The note then read the lower sleeve as a
  correlation cut ("under the correlation cut that still applies to it")
  when there was none. It now decides that from what the restore wrote and
  names the sleeve it restored. When the sleeve changed afterwards, it adds
  what the strategy runs at now and, when that is lower, that a tier that
  engaged since, or another cut, changed it. The `SLEEVE_UNLOCKED` audit
  record also carries the restored value (`restored_pct`). The unlock writes
  the same sleeve, tier snapshot and saved records as before. The app has no
  unlock control, so this note is only in the unlock's API response.
- **An unlock that did finish no longer asks to be run again.** When the
  first read of the drawdown-throttle state failed but the unlock then found
  the tier and rewrote its snapshot to the pre-lock sleeve, the note still
  ended with the retry-first warning ("Do this before re-locking this
  strategy..."), though nothing was owed and a retry changes nothing. An
  unreadable throttle state on its own now adds the warning only when the
  unlock did not reach the correlation cut (it had no pre-lock sleeve to
  restore, or the strategy is not registered in the running engine), which
  leaves the cut's record of the lock in place. The cases that still owe a
  restore keep the warning: an unreadable pre-lock, reallocator or
  correlation-cut store, or a tier snapshot that was not rewritten.
- **The drawdown recovery's audit record says what each strategy runs at.**
  `DRAWDOWN_RECOVERY` listed the sleeves the tier had recorded as
  `restored_sleeves`, but a recovery never raises a sleeve above a held
  operator lock, so after the recovery a strategy locked below its recorded
  sleeve ran at its lock while the record said it was restored higher.
  `restored_sleeves` now holds what the sleeve setter wrote for each
  strategy, with no value (null) where it wrote nothing: a strategy that
  isn't registered, a write that failed, or no setter wired. The recorded
  sleeves are under `recorded_sleeves`, and a strategy a lock held below its
  recorded sleeve is listed under `held_by_lock`. The values come from the
  writes, not from the throttle's own link to the engine, which during an
  in-app restart or a mode switch could still point at the old engine while
  the setter wrote the new one. (Since round 21 the throttle decides nothing
  while such a rebuild is in progress, so a recovery no longer lands then.) What the recovery writes is unchanged. LIVE
  DECISIONS shows the same "sleeves restored" headline and none of these
  fields. The operator override (`DRAWDOWN_RECOVERY_OPERATOR_OVERRIDE`)
  still lists the recorded sleeves as restored, in its record and its
  response.

**Mode switches and positions without a price.**
- **A mode switch can no longer mix two accounts in the daily-loss breaker or the equity history.** A switch sets the new mode a few seconds before the old broker and breaker are torn down. In that window the breaker could save the old account's equity as the new mode's starting equity for the rest of the day. After PAPER to LIVE, the real-money loss limits were then off by the ratio of the two accounts' equity: looser when the paper account is the larger one (for example about 20 times with a $100k paper account and a $5k live account), tighter when it is the smaller one. After LIVE to PAPER it could judge the old LIVE breaker by PAPER P&L, which could mean a false real-money flatten and a 7-day lockout. The equity writer could record a LIVE row carrying the PAPER account's equity, either from a broker of the other mode or from a switch that landed while it read the account. Each cycle now reads the mode, the broker and the breaker once, together, and evaluates or records nothing when they are not one account. When no rebuild is running, the heartbeat says so. The breaker writes `mode_mismatch: the running mode is LIVE but the daily-loss breaker is the PAPER one - the loss ladder was not evaluated`, or `... but the connected broker is the PAPER account - the loss ladder was not evaluated` when only the broker differs. The equity writer writes `mode_mismatch: the running mode is LIVE but the connected broker is the PAPER account - no equity recorded`. During a rebuild, which is where an ordinary switch's window falls, such a cycle is skipped without a note, the same as the cycles after the old breaker is torn down. The equity writer skips every cycle during a rebuild, as before. A same-mode rebuild, whose mode, broker and breaker agree, still evaluates. A wrong starting equity already saved today clears at the next ET day. The check tells modes apart, not two accounts of one mode. If you save a key for a different account in the same mode, the first account's starting equity is still used for the rest of that day, the equity history carries on from the first account's rows, and the P&L baseline stays the first account's until Reset total P/L.
- **The P&L baseline is no longer saved from another mode's account, or by a header or equity-curve poll during a rebuild.** A header or equity-curve poll that landed in a switch could save the new mode's first baseline from the old account (for example LIVE's from the PAPER account), for good. A rebuild also clears the record of which key is in use until late in the rebuild, after the new broker is wired. So a poll during any rebuild could save the $100k config default as the permanent baseline of an own-key paper account that had none yet (for example: DEMO, then add your paper key, then switch to PAPER). The whole-account total P/L and the equity curve were then off by the gap between that account and $100k until a manual reset. Now a poll during a rebuild saves nothing. The first baseline is still saved by the rebuild itself, from the new broker, or by the first poll after it. The header can still show a total against the default until the rebuild finishes. The header also used to show another mode's account's equity as this mode's. Now a broker of another mode is read as no broker: the header shows this mode's last known equity, marked stale, or says it is unavailable. A Reset total P/L that landed in that window used to go through and rebase the new mode's total P/L on the other account's equity. It is now refused while the connected broker is another mode's account. The API answers 409 with "the connected broker is the PAPER account, not LIVE - a mode switch is still finishing; try again in a moment". A failed equity read still answers 502 "Could not read account equity". The reset panel still shows only "Reset failed — try again." A wrong baseline saved on an earlier build is not repaired. If your first switch into LIVE or PAPER happened on an earlier build and that mode's whole-account total looks wrong, use Reset total P/L once. The whole-account total then counts from $0. This system's total counts from when the baseline was saved and does not use its value, so the wrong value did not change it. It also restarts from the reset, and a position still open keeps its open P/L in it. An equity-curve poll that lands while another mode's broker is still connected also saves nothing, and logs `account_equity.baseline_broker_mode_mismatch`. If this mode has no saved baseline yet, its equity curve is drawn against the config default until the switch finishes. The header does not write that line, because it reads the other mode's broker as no broker.
- **A position the broker returns with no price, market value or P&L is shown as unknown, not as a known figure.** Since the earlier fix "A foreign position with no price no longer blinds the breaker", such a position no longer fails the whole positions read, and its P&L is marked unknown. The P&L header then left it out and showed the rest of the open P&L as a complete figure ($0 when it was the only open position). The stress test and the session brief priced it at its average entry, which is a placeholder the row carries, not a price. When it is one of this install's own positions, the header now says the open P&L could not be read ("Open positions couldn't be read right now, so this is closed trades only."). Another install's unpriced row is still left out. The stress test and the session brief list it without a price ("No broker price for this position — not valued.", "N without a broker price"). In LIVE, the account-wide margin check refuses new entries while any position on the account has no broker price or market value, a manual holding included (`positions_read_failed:the broker returned no price for XYZ - the account-wide margin ratio cannot be checked`), as p50.1 did. The risk pre-flight preview, a what-if panel and not a gate, still counts such a row at a stand-in value: its cost basis, or cost plus P&L when the broker sent a P&L.
- **A position with a P&L but no price or market value is now valued from that P&L.** Such a row was valued at its cost basis and priced at its average entry, which contradicted its own P&L. Its market value is now cost plus P&L (the identity Alpaca uses), and its price follows from that, so value, price and P&L agree. The LIVE margin check does not rely on that derived value. It refuses such a row the same way.
- **A rebuild that cannot read the saved validation-book setting now logs a read failure.** The failed read was logged as a build error (`soft_restart.baseline_build_err`) although no build was attempted. It now logs `soft_restart.baseline_config_read_err`. It appears only in the log. Nothing is built either way, because the saved choice, which may be off, is unknown. The setting is read only when the rebuild could build the books (none exist yet and an engine was built), so the line never appears for a rebuild that had nothing to build.

### Fixed — round 21: found by reviewing the round-20 fixes, and by the go-live audit (Sep 22)
A review of the round-20 fixes above, and an audit of everything that connecting
a real-money account touches, found the gaps below. Each fix has tests that fail
on the code before it; a test named a control or a pin passes on both and holds
the behaviour in place. Where a fix makes an earlier bullet wrong, that bullet
has been corrected in place.

**First: tests can no longer reach your keychain or your phone.**
- **Every test gets its own empty, in-memory keychain.** The app keeps credentials in the operating system's keychain (Windows Credential Manager), which on your machine holds your Alpaca keys and your private ntfy topic. A test that did not install its own fake read that real store, and a test that booted the app and raised a critical event could push an alert to your phone. Now every test gets an empty in-memory keychain that disappears when the test ends, and the alert senders and the tray toast do nothing unless a test asks for the real sender. The real keychain also refuses to open inside a test run (reads return nothing, writes fail), so a probe run from outside `backend/tests` cannot reach it either. The side-effect guard the start-up tests share (`no_real_side_effects`) moved into the shared test setup, and the fast app fixture now uses it. Tests: `test_p103_test_isolation.py`.

**Real money.**
- **The reconciler reconciles only the running mode's trades.** The trades table is one file across DEMO, PAPER and LIVE. The reconciler read every open row whatever its mode, so the first LIVE pass after a switch from PAPER checked your open PAPER positions against the real-money account, found no such positions there, and booked each PAPER trade CLOSED with a made-up exit while the paper position stayed open at the paper broker. Its pass that re-opens a trade whose position is still held likewise considered other modes' closed trades. In PAPER and LIVE it now reads and re-opens only that mode's trades. Tests: `test_p501_review21_reconciler.py` (a LIVE pass leaves an open PAPER trade alone, and the reverse; a LIVE pass never re-opens a closed PAPER trade; control: a LIVE trade closed by its own stop is still booked closed with the real fill).
- **Kill: failing cancels no longer stop a failed close from being re-sent.** After its closes, the kill cancels the entry orders that may still be working. Those cancels had no stop. When several failed, their failures could open the broker's circuit breaker before the kill checked its closes, and the kill then did not re-send a close that had failed: a position with no stop. The cancels now stop at the first one that fails for a reason other than the order having already ended, or while the breaker is waiting. The ones not sent go out after the kill has checked its closes and re-sent the failed ones, and the log says how many waited (`kill.entry_cancels_deferred`). A refusal because the order had already ended stops neither these cancels nor the late ones. (Corrected in round 22: this covered only the cancels of entries that may still be working. The sweep of orphan entry orders ran next and still sent its cancels into a failing broker; it now stops and defers the same way. The deferred cancels stop at the first that fails, so some may never be sent; the log no longer says they will all go out.) Tests: `test_failing_in_grace_cancels_do_not_stop_a_failed_close_being_re_sent`; pins `test_pin_an_ended_order_refusal_does_not_stop_the_in_grace_cancels` and `test_pin_an_ended_order_refusal_does_not_stop_the_late_cancels` (all in `test_p501_review21_kill.py`).
- **Kill: an unreadable order list no longer leaves an orphan entry order working.** When the kill could not read the list of open orders at the start, it flagged every booked entry as possibly still working and cancelled each one by its id before reading the list again. On a slow broker those cancels (each refused, since the entries had filled long before) used up the time it had left. It then never read the list again and never cancelled an unfilled entry order of this install that belonged to no trade, and that order could fill after the kill. The kill now reads the list again before those cancels. An entry flagged only because the list was unreadable, and not open in the fresh list, gets no cancel; it is still read and reported. An entry still open in the fresh list is cancelled as before. (Corrected in round 22: the entries of trades found closed during the press were still cancelled by their ids; they are checked against the fresh list too now.) When that second read fails too, the kill carries on as in round 20 and does not read the list a third time. Tests: `test_an_orphan_entry_is_still_cancelled_when_the_list_was_unreadable_at_the_start`; control `test_control_an_entry_still_open_in_the_fresh_list_is_cancelled`. Earlier kill tests that pinned the old order were updated on purpose, each with a note in its docstring: `test_p501_review6_kill.py`, `test_p501_review7_kill.py`, `test_p501_review8_kill.py`, `test_p501_review9_kill.py`, `test_p501_review15_kill.py`, `test_p501_review17_kill.py`, `test_p501_review19_kill.py` and `test_p501_review20_kill.py`.
- **Kill: a close that ended unfilled no longer counts as closed by the kill.** A close the broker accepted and then ended with nothing filled (rejected, canceled or expired), which the kill did not re-send, still counted as "closed by the kill". The note then said the shares an entry filled "past what was closed" were unknown, when nothing had been closed. That trade now reads as one the kill did not close: the note says its position may still be open and to check your broker's positions. Tests: `test_a_close_that_ended_unfilled_is_not_counted_as_closed_by_the_kill`; control `test_control_a_close_that_filled_is_still_closed_by_the_kill`.
- **The drawdown throttle decides nothing while the engine is being rebuilt.** An in-app Restart or a mode switch points the strategies' sleeves at the new engine, then takes several more steps before the app switches over to it. A throttle recovery landing in that window wrote the old engine, saved the tier as recovered and audited sleeves the running engine never got. After the switch the strategy stayed at the tier's cut with no tier active, until a relaunch. While a Restart or a mode switch is rebuilding the engine, the throttle now skips its check, decides nothing and saves nothing, and checks again within 15 seconds instead of its usual 5 minutes, so a drawdown that crosses a tier during a rebuild is acted on at the first check after it. If a rebuild is still running after 15 minutes, the throttle's heartbeat says so. A failure to tell whether a rebuild is running is ignored (the throttle evaluates as before). A mode switch counts as rebuilding from before the new mode is set until its rebuild, or its switch back, is over. Tests: `test_p501_review21_throttle_mode.py` (a drawdown or a recovery during a rebuild changes nothing; the wording of the heartbeat error; a switch, and a failed switch, clears the mark; control: a failing check is ignored). (Corrected in round 22: these tests built their own throttles and checked only the heartbeat error's wording. Round 22 adds tests of the app's own wiring, the loop and its heartbeat.)
- **A failed switch back is critical and says nothing is trading.** When a mode switch failed and the app's switch back to the old mode failed too, the engine stayed down until a relaunch and only a log line said so. It now writes a critical `MODE_SWITCH_REVERT_FAILED` row (red badge, an incident and an alert), and the switch's error says nothing is trading until the app is relaunched. LIVE DECISIONS shows it ("Mode switch to X failed and Y could not be rebuilt — nothing is trading"), and it now shows a failed switch that was reverted too ("Mode switch to X failed — back on Y"); neither reached the feed before. Tests: `test_a_failed_switch_back_is_critical_and_says_nothing_trades`; control `test_control_a_switch_back_that_works_is_not_critical`; `DecisionFeed.review21.test.tsx`.
- **Other web sites can no longer send requests to the app's controls.** (Round 22: nor frame the app to steer a click onto them; see the round-22 section.) With no dashboard password set (the desktop default), every control on 127.0.0.1:8765 answers without a login. A plain POST from any web page you had open is a "simple" request, which a browser sends without asking first, so such a page could press KILL, arm the day or switch the mode; the browser only hid the answer from the page. A page served from a name that resolves to 127.0.0.1 (DNS rebinding) even counted as the same site. A state-changing request under `/api` (POST, PUT, PATCH or DELETE) is now refused with 403 when the browser marks it as coming from another site: an `Origin` (or, with none, a `Referer`) that is neither the app's own address nor on the CORS allow-list, an `Origin` of `null`, or, with neither header, a `Sec-Fetch-Site` of `cross-site` or `same-site`. With no dashboard password set, a browser request addressed to a host name that is not loopback or an IP address is refused too. The app's own window is the same site and always passes, and a request with none of those headers (the installer's shutdown request, scripts) is not from a browser and passes. The websocket applies the same rule when it connects. Tests: `test_p103_origin_guard.py` (a cross-site POST, `Origin: null`, a cross-site Referer, a cross-site fetch with no Origin, DNS rebinding, every unsafe method, the real app registering the guard, and the websocket cases; controls: the app's own window, a request with no browser headers, the dev server's origin, safe methods and non-API paths, and a named host with a password set).

**The websocket feed.**
- **One outage is one DEGRADED and one RECOVERED, and a relaunch never reads the backfill as the stream.** Round 20 measured a core symbol from where its ring's newest bar ended once a stream bar had cleared its rescue mark. Right after the stream resumed, that bar could be a REST bar. When the rescue marked the symbol again before the stream's first 5-minute bar closed, it recorded the REST bar as where the stream stopped, the feed read stopped again, and a second `DATA_FEED_DEGRADED` (a page in LIVE) was written for the same outage. After a relaunch, the start-up backfill's bars read as the stream's, so a stream dead from the start read healthy for up to 15 minutes. The app now records where the bars the stream itself delivered end (a 1-minute stream bar counts from its end), and the feed check reads only that. A symbol the stream has not delivered in this run is measured from when this run began waiting on it: when the streams started, or when the symbol was added. Tests: `test_a_resuming_stream_is_one_degraded_edge_and_one_recovered_edge`, `test_a_one_minute_stream_bar_counts_from_its_end`, `test_a_relaunch_reads_neither_the_backfill_as_the_stream_nor_an_instant_outage`, `test_a_symbol_subscribed_after_the_streams_start_is_waited_on_from_then` (all in `test_p501_review21_feed.py`). The helper in `test_p501_review19_feed.py` now delivers core bars through the stream path, since a bar pushed straight into a ring no longer counts as the stream's.
- **A Restart, a mode switch or saving a key keeps the stream's record.** Each of these rebuilds market data, which forgot where the stream's bars reached. A stream already dead read fresh for up to 10 minutes after the rebuild: the check recorded a false `DATA_FEED_RECOVERED`, which closed the outage's incident, then a new `DATA_FEED_DEGRADED` (a page in LIVE). The rebuild now hands the old record to the new instance before it starts, in both rebuild paths (DEMO, and PAPER or LIVE). Tests: `test_a_rebuild_keeps_a_dead_streams_record`, `test_both_rebuild_branches_carry_the_stream_record`.
- **Before the open, the core ages are real and nothing counts as rescued.** Before 9:30, today's open was still ahead, and the rule that measures a symbol from the open read every core symbol as 0 seconds old and carried by the rescue. That rule now applies only once the open has come, and outside market hours the rescue counts nothing as carried (it does not run then). Tests: `test_before_the_open_the_core_ages_are_real_and_nothing_is_carried`, `test_the_summary_before_the_open_does_not_report_a_live_stream`.
- **A row written outside market hours no longer says the stream is fine.** The `DATA_FEED_RECOVERED` row written at the close said `core_stream_stopped: false` for a stream that was still dead, and so did the health summary. Outside market hours, and in the open's first 10 minutes, the stream is not judged: `core_stream_stopped` is null. The row's note says the stream is only judged in market hours, and how long ago its newest core bar ended, or that it has delivered none since the app started; LIVE DECISIONS shows that note. The off-hours test in `test_p501_review20_feed.py` was updated on purpose (null, not false). Tests: `test_the_row_written_after_the_close_does_not_say_the_stream_is_fine`, `test_the_summary_after_the_close_leaves_the_stream_unjudged`, `test_the_open_s_first_ten_minutes_leave_the_stream_unjudged`, `test_a_row_after_the_close_says_when_the_stream_never_delivered`; control `test_in_market_hours_the_row_still_says_the_stream_stopped`.
- **After a relaunch, a feed incident closes only once the stream has delivered.** The start-up sweep closed an open `DATA_FEED_DEGRADED` incident on the first healthy read, and after a relaunch the backfilled bars made that read healthy before any stream bar had arrived. On a real broker the sweep now waits for a stream bar in this run. DEMO, which has no stream, is unchanged. Tests: `test_the_startup_sweep_waits_for_a_stream_bar_in_this_process`; control `test_the_sweep_on_a_demo_broker_is_unchanged`.
- **`/api/health` reports the broker's streams.** Before P.102 the streams had never connected, and nothing showed whether they connect now. `/api/health` gains `broker_streams`. For each stream (trade updates and market data) it gives whether its supervisor is running and its socket is up, how many times it connected and when it last did, how many times the broker refused it for its connection limit (406), and its last error and when. It also gives how many bars the stream delivered, when the last one arrived, and the broker's consecutive REST failures since the last success (the circuit breaker's count, which any successful call resets). It is null for a broker with no streams (DEMO). This is how the streams' first run against the real endpoints gets checked. Tests: `test_the_stream_report_counts_connects_406s_and_stream_bars`, `test_the_stream_report_says_a_stream_stopped_for_its_data_plan`, `test_api_health_carries_the_broker_streams_report`.
- **LIVE DECISIONS says when the stream stopped.** A `DATA_FEED_DEGRADED` row showed "last real bar N s old" from the broker's time stamp, which the REST poll keeps fresh while the stream is dead. When the stream stopped, the row now reads "Market-data feed degraded — the websocket stream stopped" and shows the row's own note, or, without one, how long ago the stream's newest core bar ended. A degraded feed the stream is not behind keeps the bar age. Tests: `DecisionFeed.review21.test.tsx`.
- Two controls were added: the backfill and the REST poll never count a still-forming bar in the ATR (`test_the_backfill_and_the_rest_poll_never_count_a_forming_bar_in_the_atr`), and a marked ring the poll no longer refills reads "lapsed", never "carried" (`test_a_marked_ring_the_poll_no_longer_refills_is_lapsed_not_carried`).

**What the screens and the support agent say.**
- **A lock under a tier this mode does not know makes no promises.** A saved drawdown tier whose name is not one of this mode's levels (a damaged or foreign name) still holds a lock no higher than the strategy runs. But the throttle never recovers such a tier and a relaunch does not apply it, while the lock and unlock notes promised the tier's cut at a relaunch and a restore at its recovery. The lock's note now says that the tier is not one of this mode's drawdown levels, that the app cannot work out its cut, and that the throttle never recovers it or restores a sleeve for it. It says a relaunch does not apply it and runs the strategy at no more than the lock (or a correlation cut under it), and that until then the strategy stays where it runs, a re-lock included. The unlock's note says the sleeve is left where it is and nothing restores the pre-lock value while that tier is stored. Tests: `test_a_lock_under_an_unknown_tier_promises_no_cut_and_no_recovery`, `test_a_lock_under_an_unknown_tier_and_a_correlation_cut_names_the_cut`, `test_an_unlock_under_an_unknown_tier_promises_no_recovery`; control `test_a_known_tier_still_gets_the_tier_notes` (all in `test_p501_review21_surfaces.py`).
- **The support agent no longer calls a starting loop dead.** Its health-tasks tool and `/api/support/diagnose` counted every loop that had not beaten as dead. During a relaunch's start-up grace they told the agent the drawdown throttle, a real-money safety loop, was down, and they counted the reconciler, which DEMO does not run. They now read each loop the way the TASKS pill does (not started this run, starting inside its grace, alive, or dead), and the tool also counts the starting and not-started loops. Tests: `test_the_tool_does_not_call_a_starting_or_idle_loop_dead`, `test_diagnose_hands_the_agent_each_loops_state`.
- **A switch during a header or equity-curve poll no longer pairs two modes.** Each poll read the mode twice, and a switch landing between the two reads paired one mode's P&L baseline with the other mode's equity: for example a LIVE $5,000 baseline against the $100,000 paper account, +$95,000 on the header. Each poll now reads the mode once. Tests: `test_a_switch_during_a_header_poll_never_pairs_live_baseline_with_paper_equity`, `test_a_switch_during_an_equity_curve_poll_never_pairs_modes`; control: after a failed rebuild that left no engine, the equity writer says `not_wired` (`test_the_writer_says_not_wired_after_a_rebuild_that_left_no_engine`).
- **The live-trading quiz shows its questions.** The server sends each question as `{id, q}`, but the Go LIVE panel read a field named `question`, so all five questions were blank ("1. ", "2. " and so on). The quiz is one of the gates to connect a live account, and it could not be passed in the app. The panel's own tests used an empty question list, which hid it. Tests: `LiveReadinessPanel.quiz.test.tsx`.
- **The "saved kill left as it is" row names the mode.** A Start that lifted the kill but could not read or update the saved kill said a kill "for this mode" comes back. LIVE DECISIONS is not filtered by mode, so that read as the mode on screen. The row now names the mode the Start was pressed in. In DEMO it says what is true there: the kill comes back at the next engine rebuild, and a relaunch clears it. Tests: `DecisionFeed.review21.test.tsx`; the round-20 test that pinned "this mode" was updated on purpose (`DecisionFeed.review20.test.tsx`).
- **Copy that described the controls wrongly.**
  - The KILL confirm dialog and the Help drawer said KILL "cancels ALL open orders and CLOSES every position". It acts on the orders this app placed and the positions this app holds, in the current mode, and leaves your own manual orders and shares alone. Both now say so, in one shared wording. (Corrected in round 22: "leaves your own manual orders alone" was not true in every case. When a close is refused, or one of this app's stop or target orders cannot be cancelled, the kill cancels every other open order on that symbol, a manual one included, so the position can close. The dialog, the Help drawer, the quickstart and SHARE.md now say so.)
  - The Help drawer described the live-trading lock as six gates. There have been seven since the engine's kill switch was added as one; it now lists all seven.
  - Settings' "Test all connections" skipped ntfy, the phone channel most often used to pass the LIVE alert gate. It now tests all seven services, ntfy included, and the arming screen's alert-gate message names ntfy alongside Slack and e-mail.
  - After connecting LIVE, the confirmation said to enable each strategy "from the Go LIVE panel", which has no per-strategy switch. Strategies are armed in Strategy Lab, and every real-money order also needs "Arm for today" in the Go LIVE panel. The confirmation now says so, and the lock's hint for that gate names the "Arm for today" button.
  - Tests: `copy.review21.test.tsx`, `ModeSwitcher.review21.test.tsx`, and the ntfy assertion in `EnableStrategyConfirm.test.tsx`.

**Tests.**
- The regime loop sleeps no longer than the time left until the market opens, and one test did not pin that clock, so it failed every weekday between 08:30 and 09:30 ET. It now pins it (`test_regime_loop.py`). The app is unchanged.

### Fixed — round 22: found by reviewing the round-21 fixes (Sep 22)
A review of the round-21 fixes found the gaps below. Each fix has tests that
fail on the code before it; a test named a control or a pin passes on both
and holds the behaviour in place. (Corrected in round 23: not quite. One
"pin" also asserted the R2 fix and is renamed; `test_in_grace_cancels_wait_while_the_breaker_is_open`
pins round-21 behaviour; the note change in the third kill bullet had no test
until round 23; and several controls import names new in round 22, so they
cannot run on the round-21 code.) Where a fix makes an earlier bullet wrong,
that bullet has been corrected in place.

**Real money.**
- **Kill: the sweep of orphan entry orders now stops like the other entry cancels.** Round 21 stopped the post-close entry cancels at their first failure, so failing cancels could not open the broker's circuit breaker before the kill re-sent a failed close. The sweep of this install's unfilled entry orders that belong to no trade ran next, still before that check, and kept sending cancels into the failing broker. After one failed entry cancel, two failing orphan cancels opened the breaker, and a close that had failed was not re-sent: a position with no stop. The sweep now stops at its own first failure (other than the order having already ended), when an entry cancel before it failed, or while the breaker is waiting. The rest go out after the kill has checked its closes, stopping at the first that fails; those not sent are read and reported (`kill.late_residual_cancels_stopped`). Past its time limit the sweep stops as before. (Corrected in round 23: a failure defers the rest only when the kill sent a close this press; with none, the sweep sends them within its time limit as round 21 did. See the round-23 section.) Tests (`test_p501_review22_kill.py`): `test_failing_orphan_cancels_do_not_stop_a_failed_close_being_re_sent`, `test_orphan_cancels_deferred_by_an_in_grace_failure_go_out_after_the_re_sent_close`, `test_the_sweep_stops_at_its_own_first_failed_cancel`; pin `test_pin_an_ended_order_refusal_does_not_stop_the_sweep`. Two older tests that pinned the sweep's stop log were updated on purpose (`test_p501_review15_kill.py`); their calls and counts are unchanged.
- **Kill: trades closed during the press no longer get blind cancels.** When the order list could not be read at the start, round 21 checked the flagged entries against the list read again, but only those of trades the kill tracked itself. The entries of trades found closed during the press (closed elsewhere, or whose close finished) were still cancelled by their ids, each refused because the entry had filled long before, and on a slow broker that used up the time before the sweep reached an orphan entry order. They are now checked against the fresh list too: not open there, no cancel (still read and reported). Tests: `test_entries_of_trades_closed_during_the_press_are_checked_against_the_fresh_list`; `test_a_closed_trades_entry_still_listed_is_cancelled_and_a_filled_one_is_not` (named a pin in round 22, but it also asserts this fix).
- The kill's deferral log (`kill.entry_cancels_deferred`) said the cancels it held back "go out after the verify's re-sent closes". They stop at the first that fails, so some may never be sent; the log now says so. The deferral while the breaker is waiting now has a test: `test_in_grace_cancels_wait_while_the_breaker_is_open`.
- **KILL's description no longer says your manual orders are always left alone.** When a close is refused, or one of this app's stop or target orders cannot be cancelled, the kill cancels every other open order on that symbol, a manual one included, so the position can close. The KILL dialog, the Help drawer, the quickstart and SHARE.md now say so. (Corrected in round 23: SHARE.md named only the refused close; it now names both.) Tests: `killCopy.test.ts`; `copy.review21.test.tsx` updated on purpose.
- **A failed mode switch no longer says it went back when it did not.** When the switch back failed too, LIVE DECISIONS showed "Mode switch to LIVE failed — back on PAPER" beside the red "nothing is trading" row. The failed row now records whether the switch back worked (`revert_ok`) and says "back on" only when it did. Tests: `test_a_failed_switch_back_is_marked_on_the_failed_row`, `test_a_switch_back_that_worked_is_marked_too` (`test_p501_review22_surfaces.py`), `DecisionFeed.review22.test.tsx`.
- **A failed switch back now reads as the emergency it is.** When the switch back fails too, the rebuild has torn the engine down: KILL answers 503, and the daily-loss breaker and the reconciler do not run, while any open position keeps only the stop and target orders already at the broker (corrected in round 23: an intraday position's expire at the close, and a resting entry order can fill; the texts now say so). The alert, the error and the LIVE DECISIONS row said only that nothing is trading, which reads as a calm pause. They now say what is down and to relaunch the app now (or close positions at the broker), and KILL's 503 says the same. Tests: `test_a_failed_switch_back_says_kill_and_the_breaker_are_down`, `DecisionFeed.review22.test.tsx`; `test_control_api.py` and `DecisionFeed.review21.test.tsx` updated on purpose.

**The web guard.**
- **The cloud deploy's buttons work.** Behind the HTTPS proxy (Caddy) the app sees plain http while the browser's origin is https. The guard compared the default ports as well (80 against 443), so every button, the login included, was refused. On a named host whose Host header has no port, an origin on the same host at a default port now counts as the same site. (Corrected in round 23: only an https Origin at 443 against an app that sees plain http at 80; round 22 matched both ways round.) An IP or loopback address keeps the exact match, and a named host still needs a dashboard password. Tests: `test_p103_review22_security.py` (the proxied origin; controls: an explicit port, another host, a non-default port, IPs and loopback, and no password).
- **The 403 says why.** It said "came from another web site" for every rule. It now gives the reason, and for the host-name rule the remedy: open the app by its IP address, or set `TRA_DASHBOARD_PASSWORD`. (Round 23: the password comes first now, and the address is 127.0.0.1 on this computer.) The KILL toast shows it.
- **No other web site can frame the app.** A page could show the dashboard in a frame under a decoy and steer a click onto KILL: the framed page's own requests are same-site, so the guard let them through. Every response now carries `X-Frame-Options: SAMEORIGIN` and `Content-Security-Policy: frame-ancestors 'self'` (the Reports drawer frames the app's own reports).
- **The development UI works on any local port.** The Vite dev proxy rewrote the Host but not the Origin, so a dev UI on a port other than 5173 was refused on every button. A request from the dev server's own page on a loopback address now gets the backend's origin; any other page's origin is forwarded as it is. Tests: `devProxyOrigin.test.ts`.
- **The installed app trusts no development origin.** It shipped the Vite dev server's origins (`localhost:5173`) as trusted, and on this machine that port is another app, whose pages could then send requests to this app's controls and read the answers. The installed app now trusts no such origin unless the `CORS_ORIGINS` environment variable is set (a value in a `.env` file does not count for the installed app); a run from source keeps the dev default. Tests: `test_the_installed_app_trusts_no_dev_server_origin_by_default`, `test_the_cli_applies_the_frozen_defaults_before_the_app_starts`.

**Honest surfaces.**
- The Help drawer's LIVE row and the command palette's LIVE entries still said six checks. They now say seven: five to connect, all seven on every order. Tests: `copy.review22.test.tsx`.
- The arming screen sent you to Settings to test e-mail, and Settings has no e-mail test. It now names "Send test email" on the Reports card (`EnableStrategyConfirm.test.tsx`, updated on purpose).
- A feed row written because the check stopped judging at the close read as a green "Market-data feed recovered". It now reads "Market-data feed not judged — outside market hours". (Corrected in round 23: so did a real recovery in the open's first 10 minutes; the payload now says why the stream was not judged.)
- Unlocking a strategy while a drawdown tier that this mode's levels do not know is stored named no way to restore its sleeve. The note now names the drawdown override (the Override button on the drawdown banner), then a second unlock when the pre-lock value was kept on record. The refusal for an unusable saved pre-lock value no longer promises that such a tier recovers. Tests: `test_p501_review22_surfaces.py`; one round-21 test updated on purpose.
- A switch from DEMO to PAPER or LIVE carried DEMO's bars (fetched, replayed or simulated) into the new engine as the websocket stream's record, so a stream dead from the start was flagged late. Only a real broker's stream record is carried now, and a carried end more than 60 s later than the current time is dropped. (Corrected in round 23: it is clamped to now instead; dropping it caused false feed alarms on a slow clock.) Tests: `test_p501_review22_surfaces.py`.

**Tests.**
- The throttle's skip during a rebuild is now tested through the app itself. A keyless DEMO boot shows the throttle skipping while a Restart or a mode switch is marked in progress, its loop re-checking within seconds, and its heartbeat reporting a rebuild that ran past 15 minutes. (Corrected in round 23: that boot ran the loop at 0.2 s, so it could not show the 15-second re-check; round 23 adds a test that does.) The loop's step is a function now, and the loop's waits accept test overrides that can only shorten them (from round 23, only under the test runner). Tests: `test_p501_review22_throttle_loop.py`; the round-21 helper test was renamed to say what it checks.
- Two reports-files API tests seeded their files under the settings folder, which the test isolation folder overrides by design, so they failed. They now seed where the app looks (`test_reports_files_api.py`).
- The shared start-up guard `no_real_side_effects` said nothing real is read or sent, but a DEMO boot still downloads public market data. Its description now says so.

### Fixed — round 23: found by reviewing the round-22 fixes (Sep 22)
A second review, of the round-22 fixes, found the problems below; its final
completeness pass found nothing further. Most fixes have a test that fails on
the round-22 code; those named `test_pin_` (or a control) pass on both and
hold round-22 behaviour the review found untested. Round-22 bullets this
makes wrong are corrected in place. (Corrected in round 25: "each fix" was
too broad — the build fix, the SHARE.md wording and the frame-guard test are
config, copy and a test rewrite, and have no failing-first test of their own.)

**Build.**
- **The frontend build failed.** Round 22's dev-proxy change made `vite.config.ts` import `src/lib/devProxyOrigin.ts`, a file the composite `tsconfig.node.json` did not list, so `tsc -b`, and with it `pnpm build` and the Docker image build, stopped with TS6307. It is listed now. `pnpm typecheck` (`tsc -b --noEmit`) had never worked with that project reference (TS6310, on the pre-round-22 configs too) and now runs the same `tsc -b` the build runs. `scripts/package.ps1` did not check the build's exit code, and Windows PowerShell does not stop on a failed native command, so a failed build would have packaged the stale bundle already on disk; it now stops.

**Real money.**
- **Kill: the orphan-entry sweep defers its cancels only when a close could need re-sending.** Round 22 deferred them at the first failed cancel even when the kill had sent no close (no open trade, an unreadable book, every trade held back), so the check that follows had nothing to protect. The late cancels then stopped at their first failure and left entry orders working that round 21 cancelled, including the unfilled entry of a trade the kill had to hold back. With no close sent, the sweep now sends every cancel within its time limit, as round 21 did; the breaker's own wait still holds them back. Tests (`test_p103_review23_kill.py`): `test_with_no_close_to_verify_a_failed_orphan_cancel_does_not_stop_the_sweep` (no trades, and an unreadable book), `test_a_held_back_trades_entry_is_still_cancelled_when_orphan_cancels_fail`; pin `test_pin_with_a_close_to_verify_a_failed_orphan_cancel_still_defers_the_rest`.
- Round-22 kill behaviour the review found untested now has tests (each of the four kill-path pins was checked by removing the line it guards; the note pin asserts the K1 note only — corrected in round 25): a timed-out orphan cancel defers the rest behind the re-sent close (`test_pin_a_timed_out_sweep_cancel_defers_the_rest_behind_the_re_sent_close`); the late cancels stop at their own first failure or timeout (`test_pin_the_late_sweep_stops_at_its_own_first_failed_cancel`); an order that filled before its late cancel landed is read and reported (`test_pin_a_late_swept_order_that_filled_first_is_read_and_reported`); the entries of trades whose close finished during the press are checked against the fresh list (`test_pin_entries_of_trades_whose_close_finished_are_checked_against_the_fresh_list`); and the deferral notes do not promise that every held-back cancel goes out (`test_pin_the_deferral_notes_do_not_promise_that_every_cancel_goes_out`).
- **KILL answers from the new engine's first tick.** A Restart or mode switch stored the new kill switch only after the new engine had started trading, so a KILL pressed in between was refused. It is stored before the engine starts now, and a KILL pressed while the engine is still being rebuilt says so ("press KILL again in a few seconds") instead of "the engine is not running, relaunch the app". Tests (`test_p103_review23_surfaces.py`): `test_a_restart_wires_kill_before_the_new_engine_ticks_and_captures_the_old_feed` (a real Restart), `test_kill_during_a_rebuild_says_to_press_again`; pin `test_pin_kill_with_no_rebuild_still_says_the_engine_is_not_running`.
- **A failed switch back no longer says your positions keep their protection.** Round 22 said any open position keeps its stop and target orders at the broker. An intraday position's stop and target are day orders that expire at the close, and an entry order still resting at the broker can fill; with the engine down nothing closes the one or cancels the other. The alert and the error now say so and add "cancel open orders" to the remedy; the LIVE DECISIONS row says what is at risk and to relaunch (a feed row carries no broker remedy). (Corrected in round 25: round 23 credited the row with the remedy too.) After a failed switch away from DEMO they say DEMO's positions are virtual. Tests: `test_a_failed_switch_back_says_intraday_stops_expire_and_entries_can_fill`, `test_a_failed_switch_back_from_demo_says_its_positions_are_virtual`, `DecisionFeed.review23.test.tsx`; `DecisionFeed.review22.test.tsx` updated on purpose.
- **The drawdown loop's test overrides are ignored by the installed app.** Round 22's `TRA_DRAWDOWN_INTERVAL_S` and `TRA_DRAWDOWN_BOOT_DELAY_S` could only shorten the loop's waits, but a shorter interval also shortens recovery (five healthy evaluations restore the sleeves). A variable left in the environment of a real launch would have loosened the throttle; they are honoured only under the test runner now. Tests: `test_the_drawdown_loop_overrides_are_ignored_outside_pytest`; pin `test_pin_the_drawdown_loop_overrides_still_work_under_pytest`.

**The web guard.**
- **The proxy rule accepts only the TLS-terminating pair.** Round 22 matched any Origin on the same host at port 80 or 443, both ways round, so an app that itself sees https (behind a proxy uvicorn trusts, or serving TLS) would have accepted a plaintext `http://` Origin of its own name. Only an `https` Origin at 443 against an app that sees plain http at 80 matches now. Tests: `test_round23_the_proxy_rule_accepts_only_https_origin_against_plain_http`; control `test_control_round23_the_tls_proxy_pair_still_passes`.
- The host-name 403 led with "open it by its IP address", the wrong advice for an app reachable from the internet. It now leads with setting `TRA_DASHBOARD_PASSWORD`, then opening it at 127.0.0.1 on this computer. Test: `test_the_rebinding_refusal_names_the_remedy` (updated).
- The real-app framing test only looked for the class name, which the import line alone supplies. It now builds the real app and checks both headers on the guard's own 403, so the frame guard must be registered and outermost (`test_the_real_app_registers_the_frame_guard`).
- The frozen-CORS test left `CORS_ORIGINS="[]"` in the environment for every later test in the run. It restores it now.

**Honest surfaces.**
- **A feed recovery in the open's first 10 minutes reads as a recovery.** Round 22 labelled every feed row written while the stream is not judged "not judged — outside market hours", including a real recovery between 9:30 and 9:40 ET. The payload now says why the stream was not judged (`stream_not_judged`: `opening_minutes` or `market_closed`); an older row without it is read by its time. Tests: `test_the_feed_payload_says_why_the_stream_is_not_judged`, `DecisionFeed.review23.test.tsx`; `DecisionFeed.review22.test.tsx` updated on purpose.
- The notes that send you to the drawdown override (for a stored tier this mode does not know) now say what else it does: it pauses the whole drawdown throttle, the kill tier included, for 30 minutes or until the account makes a new peak, and restores every sleeve that tier recorded. Tests: `test_the_unknown_tier_unlock_note_says_the_override_pauses_the_throttle`, `test_the_unknown_tier_refusal_says_the_override_pauses_the_throttle`.
- SHARE.md named only a refused close as the case in which KILL cancels your manual orders on a symbol; it now names the stop-or-target case too, as the app does. `killCopy.test.ts` pins both.

**The websocket feed.**
- **A slow PC clock no longer turns a Restart into a false feed alarm.** Round 22 dropped a carried stream end later than now and kept the symbol's older watch time, so on a clock more than a minute behind the exchange every rebuild read a live stream as silent since the open (a `DATA_FEED_DEGRADED`, a page in LIVE, then a recovery). Such an end is clamped to now instead; a bogus future end can hide a dead stream for at most the 10-minute window. Test: `test_a_carried_end_in_the_future_counts_as_now`; `test_a_carried_end_later_than_now_is_not_adopted` updated on purpose.

**Tests.**
- The drawdown loop's quick re-check after a skipped run is now observed in a running app with a long normal interval (`test_pin_the_loop_rechecks_quickly_after_a_skipped_run`); round 22's boot test ran the loop at 0.2 s and could not tell 15 s from 5 minutes. The stream-record capture during a Restart is now checked in a real Restart (it runs, and sees the old market data before the teardown); round 22 checked only that the call's text appears in the source.
- Labels and docstrings: a round-22 "pin" that also asserted R2 itself is renamed (`test_a_closed_trades_entry_still_listed_is_cancelled_and_a_filled_one_is_not`), and two review-15 docstrings now describe the deferred log their assertions require.

### Fixed — round 24: found by reviewing the round-23 fixes (Sep 22)

**Real money.**
- **Kill: the entry cancels stop deferring too when there is no close to verify.** Round 23 made the orphan-entry sweep send every cancel when the kill had sent no close, but left the same deferral on the per-trade entry cancels above it. With nothing for the verify to re-send, one failed cancel there still handed the rest to the late pass, which stops at ITS first failure — so an unfilled entry order this app placed was left working, exactly the case round 23 set out to fix one layer down. Both now read the same test (a close was sent this press and the broker can be asked about it). Test (`test_p103_review24_kill.py`): `test_with_no_close_to_verify_a_failed_entry_cancel_does_not_defer_the_rest`; pin `test_pin_with_a_close_to_verify_a_failed_entry_cancel_still_defers_the_rest`.
- **A cancel the sweep already sent is not a failed cancel.** An entry the residual sweep had cancelled while the per-trade cancels were deferred (the broker's circuit breaker waited through those, then closed) answered 0 from the cancel-by-id helper without the ended-order flag, so the late pass read it as a failure and stopped every cancel behind it. It is skipped as landed now, as the in-grace pass already does. Test: `test_a_late_cancel_of_an_entry_the_sweep_already_cancelled_does_not_stop_the_rest`.

### Fixed — round 25: found by reviewing the round-23 and round-24 fixes (Sep 22)

Two adversarial reviews ran over this diff: the round-3 review of round 23
(27 candidates, 4 confirmed) and a review of rounds 23-24 together (17
candidates, 5 confirmed). The confirmed real-money and honesty findings are
fixed below; each carries a test that fails on the code it replaces, except
where noted. The rest are listed as residuals at the end of this section.

**Real money — the kill switch.**
- **A press that blew its flatten budget no longer defers its entry cancels.** The verify re-sends nothing once the budget has gone (`retry_rows and not budget_expired`), so rounds 23/24's gate — which read the closes sent alone — deferred a failed cancel's successors behind a verify that could do nothing, and the late pass then stopped at ITS first failure. An unfilled entry order this app placed was left working after the kill. The gate reads the budget too now. Test (`test_p103_review25_kill.py`): `test_a_press_that_blew_its_budget_does_not_defer_its_entry_cancels`.
- **Rows the breaker break never reached are tracked and cancelled.** When the broker's circuit breaker opens with less cooldown left than the flatten's budget, the row loop breaks. The budget break right above it queues every unreached row's working entry for a cancel by id and a read (P.101 review 20); this one did not, so those entries were never cancelled, never read, and not even counted as possibly working. It queues them now. Test: `test_rows_the_breaker_break_never_reached_are_still_tracked_and_reported`.
- **A cancel the client's own breaker refuses no longer stops the rest.** That refusal is raised before the request and never counts toward the breaker, yet it halted the late entry-cancel pass and discarded every deferred residual cancel with it. The pass waits the breaker out once when the grace it has left allows, and a refusal no longer stops it. Test: `test_entry_cancels_deferred_by_the_breaker_wait_it_out_instead_of_halting`.

**Honest surfaces.**
- **A KILL row no longer claims "flat-all complete" for a press that closed nothing.** The audit row is written before the endpoint decides whether the flatten is complete, so LIVE DECISIONS headlined every operator KILL as complete — including a re-press that landed while the first flatten was still running (whose KILL_SWITCH_INCOMPLETE row is deliberately suppressed) and a press that finished with positions it could not confirm closed. The headline follows the payload now. Tests (`DecisionFeed.review25.test.tsx`): the in-progress re-press, the unconfirmed press, and a confirmed one that still reads complete.
- **A failed Restart answers 503, not 200.** `POST /api/control/restart` tears the engine down before it rebuilds, so a failed rebuild leaves nothing trading — no orchestrator, no reconciler, no market data, and the kill switch and daily-loss breaker down with them. The body said `ok: false`; the status code said success, and the RESTART ENGINE button reads the status code. A failure is a 503 with that body as its detail; every in-process caller still calls `soft_restart` directly. Tests (`test_p103_review25_surfaces.py`): `test_restart_answers_503_when_the_rebuild_failed`; pin `test_pin_restart_still_answers_the_body_when_the_rebuild_worked`. (The route function is new, so its failing-first proof is that round 24 had no such function: the route was `soft_restart` itself, returning 200.)
- **A KILL with no engine to pause no longer reports one.** Round 23 made a KILL pressed during a Restart or mode switch engage the switch it can reach, which is right; the response still reported `"paused": true` although there was no orchestrator. The flag is honest now. Its note still reads as the common case ("the engine is paused") — rewording that conditionally would make about forty existing kill tests, which pass no orchestrator purely as a shorthand for an ordinary kill, assert a rebuild their scenario is not in; that half is a residual. Test: `test_a_kill_with_no_engine_to_pause_does_not_claim_it_paused`.
- **The health summary reports an engaged kill switch that outlived its engine.** It read the switch off the engine alone, so after a failed rebuild it answered `kill_switch_engaged: false` while `/api/health/kill-reason` said the switch was engaged. Test: `test_health_summary_reports_an_engaged_switch_with_no_engine`; pin `test_pin_health_summary_still_reports_no_kill_when_nothing_is_engaged`.
- **A feed "recovery" that judged nothing no longer closes the outage.** The 16:00 clock flip (and the open's first 10 minutes) write a DATA_FEED_RECOVERED that says nothing about the stream — the feed row itself renders it as "not judged" — and it silently resolved the open "market data degraded" incident. It is kept open now until a row says the stream delivered again. Tests: `test_a_not_judged_feed_recovery_leaves_the_degraded_incident_open` (both reasons); pin `test_pin_a_real_feed_recovery_still_closes_the_degraded_incident`.
- **A not-judged feed row that does not say why is no longer guessed.** Round 23 derived the reason from the row's timestamp for rows written before the payload carried it, and that boundary counts 16:00 ET as in hours — so the row the close's own clock flip writes was headlined as a green recovery in the open's first minutes, and an unclear guess tie-broke to the reassuring headline. Such a row reads as "not judged" now. Tests: `DecisionFeed.review25.test.tsx`; `DecisionFeed.review23.test.tsx` updated on purpose.

**Residuals — found, verified, and deliberately not fixed in this release.**
The review loop is capped at three rounds by the plan, and these are all low
severity or pre-existing behaviour rather than a regression of this work.
They are recorded here so the next phase starts from them, not from scratch:
an install-tagged residual entry on an open row's symbol is cancelled without
a read-back and can appear in no `residual_*` count (KILL-2); re-selecting the
current mode after a failed revert answers `ok: true`/no-op while the engine
is torn down (API-6); `restart_recommended` is false in exactly the case a
restart is required (API-7); `POST /api/control/resume` answers
`status: "running"` without consulting the kill switch (API-8);
`http://host:443` still passes the origin guard's scheme-blind exact match;
the PAPER/LIVE half of round 23's KILL-wiring fix has no test (only the DEMO
rebuild branch is booted); and three test docstrings claim checks their tests
do not make.

## [p50.1] — 2026-09-13 (P.100 — readiness for a real-money account: bounded flatten, mode-scoped kill, an honest arming screen, phone alerts)

Operator (Sep 13): *"I want to add the money key and begin making real
trades. Make sure there are no further issues and everything is ready to go
for the real money addition."*

**The honest bottom line first.** After this release the app is **safe to
connect** to a real account. It is **not** evidence that it should trade.
Eleven of eleven scored strategies fail this project's own promotion gate
today; no strategy has ever produced `EDGE_DETECTED` on real market bars;
the paper book is **−$2,075 over 38 closed trades** at a 34% win rate; and
the one backtest that looks like an edge (PAIRS, Sharpe 34.9) is computed
from a seeded random-number fixture, which this release now labels as such.
Day one in LIVE is **connect only** — every strategy registers OFF.

### Added — four read-only tools (P.101, Sep 14)

You asked whether seven ChatGPT-style trading prompts could improve the bot.
Four of them could, as **computed** features that describe the book and the
market; the rest could not, because they would produce unvalidated trade
signals: an LLM can't scan the market for "high-probability setups", a
Buy/Hold/Sell rating or an "expected move range" is an uncalibrated forecast,
and an LLM "backtest" with "improvements" would invent its numbers and tune
to recent results. The real backtest harness already exists. None of the
four below can place, size or refuse a trade. Import-scan tests pin that for
portfolio stress, journal review and technical context. The session brief
has no such test: it reads the executor and the broker account. It writes
only its own send record, your reviewed stamp and one
`SESSION_BRIEF_ACKNOWLEDGED` audit row each time you press Mark reviewed (plus
the INFO push described below and an in-memory copy of the brief).

- **Before the open.** A checklist card on the dashboard and one push
  (INFO) to your verified alert channel at 08:30 ET on trading days: health,
  LIVE readiness, day-trade headroom (the order gate's own arithmetic, pinned
  by a parity test), anything expiring within 24 hours (quiz, account check,
  alert channel, overrides, kill flag), open positions, earnings for names you
  hold, regime and VIX, and today's timeline — each strategy's entry window
  as its config declares it, plus the platform's own cancel, flatten and
  report times. It is never sent twice (a restart mid-send costs one brief,
  never adds a second), never backfilled for a day that is over, and skipped
  when the broker clock says the market is shut. `TRA_SESSION_BRIEF_AT`
  moves it; `TRA_SESSION_BRIEF_ENABLED=0` turns it off. **Mark reviewed**
  records that you read it.
- **Portfolio risk & stress** (Advanced view). For the positions this system
  holds: each name's beta to SPY on date-aligned daily returns with a 95%
  interval and its day count (fewer than 60 days → no beta, and the position
  is listed as not covered rather than assumed to move with the market); what
  a 10/20/30% market fall is estimated to cost, as dollars, a range and a %
  of equity, with the breaker tier that would reach (labelled informational);
  a replay of SPY's worst ≥20% fall if one is in the cached history (usually
  it isn't — the panel says so); correlation between held names; weight
  against the per-position cap; and the sector ETF each name tracks most
  closely. Suggestions are labelled "not an order".
- **Journal review** (Advanced view). Patterns in your last 20–200 closed
  trades: how they exit, re-entering a symbol the same day it stopped out,
  the trade after a loss, hold time, entry hour and weekday, streaks, per
  strategy, and entry/exit/round-trip slippage. Win rate, average and total
  for each breakdown, and the slippage medians, are shown with their count
  and suppressed below five trades; streak lengths and the P/L of the worst
  trades and of noted trades are shown at any count. Estimated marks and orphan
  re-adoptions are counted but kept out. Skipped proposals are counted once
  per strategy, symbol, side and day; what they would have made is shown as
  unknown. It is headed "Hypotheses to pre-register in docs/RESEARCH_LOG.md —
  not rules", and nothing it finds reaches a parameter, the review queue or
  the engine. An optional AI summary uses its own $2 cap and needs a key.
- **Technical context** under each trade chart: close versus the 50/200-day
  averages, RSI(2)/RSI(14), ATR, the 20-day range, distance from the 52-week
  high, relative volume and session VWAP — each with the bars behind it and
  "insufficient" when there aren't enough. No rating, direction or target.

### Fixed — found while building those tools
Some of these change what the engine does. All but one only refuse or
shrink. The exception is the correlation fix, which re-measures: it can halve
a sleeve the old pairing missed, and it can also leave alone a sleeve the old
pairing would have halved.
- **The lifecycle manager could halve a strategy's capital on a correlation
  that didn't exist.** It paired two strategies' trade P&L by position in a
  list, not by date, across every mode's trades. Correlation is now measured
  on daily P&L by the day each trade closed (ET), within the running mode's
  own book, over days both strategies traded, with at least 10 of them. An
  existing cut is kept when the strategy has no pair with that much overlap.
  When it has at least one such pair and every one is below the threshold, the
  cut is lifted — even if the strategy it was cut against no longer overlaps
  enough. Lifting a cut only removes it from the cut list (audited
  `SLEEVE_RESTORED`); the running sleeve stays reduced until you restore it,
  and a later high reading can halve it again. In this build a cut lives only
  on the running strategy: a relaunch or mode switch brings the strategy back
  at its full sleeve while the cut list still names it, and later runs skip
  it as already cut. Every run that has at least two strategies with closed
  trades in the window is audited (`LIFECYCLE_CORRELATION_EVALUATED`); a run
  without them writes nothing. The dashboard's
  correlation matrix uses the same method and shows its day counts.
- **The LLM budget wasn't enforced where it mattered.** LLM_EVENT recorded
  its spend under no feature name, never checked its own cap, and a daily
  write of its own **wiped every other feature's spend record for the day**
  (in this build the recorder still replaces a record it can't read with a
  fresh one, which erases the history).
  The daily governor loop only checked the $250 total. The why-P&L paragraph
  had no cap and the spend recorder could lose concurrent writes. Fixed:
  LLM_EVENT, the why-P&L paragraph, the journal-review summary and the
  daily-report narrative each check their own cap (LLM_EVENT 80 → 75 to fund
  why-P&L $3 and journal review $2; the total is still $250), and for those
  four an unreadable spend record refuses the call. Not covered in this build:
  the support agent's one-shot endpoints check their cap but treat an
  unreadable record as zero spend; its chat sessions (the Support drawer)
  don't check the budget at all; Tier-4 self-refine checks only the $250 total
  and treats an unreadable record as zero; and the BASELINE report narrative
  doesn't check its $5 cap. LLM_EVENT also skips events for symbols it has no
  price for
  instead of asking the model to invent levels. The prompt-cache marker
  compared characters to a token minimum and never cached; the backtest's LLM
  cost assumed 70% cache hits that couldn't happen — it now assumes none.
- **A trade approval could be submitted into a different mode.** A proposal
  parked for review in PAPER and approved after a switch to LIVE would have
  been sent to the live account. Approvals now carry the mode they were made
  in and are refused (`[mode_mismatch]`) anywhere else; an old approval with
  no mode is refused in LIVE. The approval queue also now appears on the
  dashboard when something is waiting — it used to be reachable only from a
  page the app redirects away from, so a parked trade simply expired.
- **Fixture backtests can no longer claim an edge.** The PAIRS, earnings and
  8-K replays run the real strategy code on curated or seeded-random data;
  they prove the pipeline, not a market edge. They can no longer earn
  `EDGE_DETECTED`: a new or re-run PAIRS, earnings or 8-K replay reads
  `NO_EDGE`, even at a Sharpe of 34.9. Result files already on disk are not
  rewritten, so the stored PAIRS result still shows `EDGE_DETECTED` in the
  Strategy Lab viewer until it is re-run (the promotion gate ignores it and
  the arming screen labels it a fixture). One list of fixture sources is
  shared by the verdict and the promotion gate (they disagreed).
- **The Strategy Lab's backtest viewer** only knew seven strategy ids and
  looked in a folder the tool stopped writing to in P.62, so no current
  result was found. Its "recent runs" table was invented numbers, four of its
  inputs fed nothing and SAVE did nothing — all removed. The installed app
  can't run the backtest tool (it isn't bundled), so the viewer says so
  instead of offering a run that could only fail.
- **Beta and alpha in Performance stats** mixed every mode's trades, binned
  them by entry date in UTC, filled missing SPY days with zero and gave no
  units. They are now this mode's book, by ET exit day, on days that have
  both a P&L and an SPY return, labelled in dollars — **the numbers change**.
- **SPY and QQQ closes were never recorded** with the equity curve, so the
  report's market move and CAPM figures were always blank. They are recorded
  from now on (not backfilled).
- The News feed was always empty (the API looked for methods the event
  router never had). The simulator substituted random trades when a "real"
  run found none, and reported results for them — it now says there is not
  enough data. A short entry was drawn as a green BUY arrow. Risk limits
  advertised a sector cap that never binds — it now says "not enforced". The
  command palette's two optimizer commands posted to an endpoint that only
  pretended to queue and one that didn't exist — removed, and the endpoint
  refuses. Skipped-proposal and review audit rows now record their mode. The
  earnings calendar re-fetched every ticker whenever two callers asked for
  different symbols.

### Fixed — final verification of the real-money path
- **The daily risk counter is now trued up from the reconciler's fills.**
  It used to true up only from a streamed fill, and the streams don't run
  (below), so every LIVE entry stayed booked at its worst case all day. The
  reconciler now reports entry fills, including cumulative partial fills.
- LIVE entry refusals now say which problem it was: no usable quote
  (`live_entry_unpriced:<cause>`) or a limit that would cross its own
  bracket (`live_entry_bracket_crossed`).
- Concurrent writes to the LIVE arming record could lose a stand-down; they
  are now serialised. A scored strategy found armed in LIVE with no arming
  record has its promotion gate re-run by the five-minute LIVE enforcer. If
  the gate refuses, or the verdict can't be computed, the strategy is stood
  down with a critical `LIVE_ARMING_RECORD_MISSING` alert; if the gate allows
  it, it stays armed and its record is re-written. A boot that replays an
  override resumes its paused ramp.
- A kill engaged in memory is written down when state is restored, and a LIVE
  kill keeps its reason across a mode switch.
- Confirming recovery from a drawdown throttle reads and records the running
  mode (a PAPER throttle state could be confirmed from LIVE).
- The per-trade risk cap is editable with the other LIVE limits (0–5%), and
  unknown fields in a limits save are rejected instead of ignored.
- Per-request HTTP client log lines (httpx/httpcore INFO lines, whose URLs
  carried the ntfy topic) are no longer written; those loggers now pass only
  warnings and errors.
- When a kill's flatten is incomplete the status card offers **RETRY
  FLATTEN**, and **START BOT** says it lifts the kill. LIVE DECISIONS now
  renders a recovered close outcome and a missing arming record.

### Fixed — found by the last review before shipping (Sep 14)
Three independent reviews of this release found 25 problems; every one is
fixed, and all but one have a test (the Performance-stats scan cap and its
`scan_truncated` flag have none).
- **A stand-down could be written back as armed.** The in-process check for
  a strategy armed with no arming record read the record, then computed the
  promotion gate. A disable pressed — or an automatic cut that landed — during
  that computation was overwritten with `enabled: true`, so the next restart
  would re-arm real money. The decision is now re-checked against the slot and
  the record as they are at that moment, and an arming still being written is
  never stood down with a false "record missing".
- A LIVE kill written over another mode's kill (a PAPER kill carried into LIVE
  by a mode switch) replaced it, so lifting LIVE later left PAPER un-killed.
  The other mode's kill is now kept.
- The LLM spend prune read and wrote the spend record without the lock the
  cost recorder uses, so a call recorded in between could be lost.
- A LIVE order whose row the stream had marked entered on a partial fill never
  had its daily risk trued up when it finished; it now is.
- **The morning brief recorded "sent" even when nothing was delivered** — the
  push was started in the background and never checked. It now records what
  happened: delivered, not pushed (no alert channel), refused (retried up to
  three times, five minutes apart) or not confirmed (a timeout that may have
  arrived, so it is not resent). The card says which.
- The brief's day-trade figure now reads the account the way the order gate
  does: when the LIVE account can't be read, or shows no equity, it says LIVE
  entries are refused instead of showing headroom. A refusal with an unknown
  count now reaches the attention list, a multi-day kill flag says "active
  until" its date instead of "expires within 24h", and the card no longer
  shows the 08:30 health and positions all day.
- **Portfolio risk showed "$0.00 (0.00% of equity)" when nothing was
  measured** (no held name had enough history for a beta); it now says not
  measured. A historical replay with no holding covering the window says not
  replayed instead of $0. KILL tiers are coloured as severe, and two action
  lines no longer read like advice.
- **The new own-positions figure priced open P/L from the whole shared
  account's average entry.** On a name other installs also hold it could be
  wrong in size and, for an opposite-side position, in sign. It now uses this
  system's own entries. The figure is returned as `unrealized_pl` in the
  session-brief and portfolio-risk API responses; no card, panel or push shows
  it yet, no estimate uses it, and the Open Positions table did not change (it
  still shows each trade's stored P&L).
- Performance stats counted estimated-mark and orphan-recovery closes in the
  trade count, Sharpe and PSR (the daily series already left them out), served
  CAPM alpha and beta of 0.0 when under 10 paired days (now "—"), fetched SPY
  history sized by the trades' span rather than back to the first trade, and
  scanned only the newest 2,000 trades (the cap is now 20,000; hitting it sets
  `scan_truncated` in the API response, which the panel does not show yet).
- The evening equity snapshot recorded an earlier session's SPY/QQQ close
  after the ring's last bar aged out; it now uses today's last regular-session
  bar.
- A short daily-bars request could fill the chart fallback cache with a few
  bars that a long request then got for an hour. The journal's missed
  opportunities read only the newest 2,000 skips (now up to 20,000 from the
  reviewed trades' own window; hitting the cap sets
  `missed_opportunities.truncated` in the API response, which the journal
  panel does not show yet). Breakeven trades counted as losses in the
  streaks. A backtest fed from a hand-made `--daily-bars-json` file was tagged
  as real bars and could print `EDGE_DETECTED`; it is now a fixture and
  cannot. SEC filings showed as news in the event feed. A price above the
  prior 52-week high or 20-day range read as "-1.2% below".

### Fixed — an emergency flatten can no longer strand positions
- **Every broker call the kill switch depends on is now bounded.** The
  Alpaca SDK passes no HTTP timeout, so a hung close or cancel could block
  forever. Three layers now bound them: a connect/read timeout injected into
  the SDK's own session, a per-call budget on each close/cancel, and a
  dedicated worker thread so an abandoned call leaks one thread instead of
  starving the shared pool. A timeout is a typed failure that counts against
  the broker's health, and **a timed-out close is not re-sent blindly** —
  re-sending it on a position that did close would open a short. It is held
  back for at least 90 seconds and sent again only if the broker's recent
  order list then shows no matching close (see *Orders and closes whose
  answer is lost*, below).
- **The flatten is per-symbol now.** It used to cancel every position's
  protective stop and target first, then close the positions one at a time —
  so a hang on the first row left every remaining position naked, with the
  app having already removed its broker-side protection. It now cancels one
  symbol's legs and immediately closes that symbol, so a hang leaves every
  remaining position still protected by its live stop.
- **The kill engages before it touches the broker.** Blocking new entries is
  local and free; flattening is remote and can fail. They no longer share a
  fate.
- **A partial flatten reports itself as partial.** Each row comes back
  submitted / failed / timed-out / not-attempted, there is a 60-second phase
  budget checked *between* rows (never mid-call), and anything unverified
  makes the result `complete: false` with a CRITICAL `KILL_SWITCH_INCOMPLETE`
  alert. Pressing KILL can no longer return a spinner or a false all-clear.

### Fixed — the kill switch could have closed the wrong book's positions
The kill switch read open positions with **no mode filter**, unlike every
other closing path. In LIVE it would have submitted closes for the two stale
PAPER rows still on this install (27 IWM, 1 SPY) — liquidating real holdings
the LIVE book never owned, wherever the live account happened to hold those
names. It is now scoped to the running mode at all three places it is built.
As you chose, **the two stale PAPER positions stay open**; after this fix a
LIVE kill cannot see them.

### Fixed — the daily caps granted a second full allowance on a database error
The LIVE daily counters (trades/day and dollars of risk/day) marked
themselves "loaded" on their *failure* path, so a read error priced the caps
against zero. They now fail closed: an unreadable counter refuses the entry
and audits `LIVE_DAILY_COUNTERS_UNAVAILABLE` once per trading day, so a
permanent halt can never be quiet.

### Fixed — a −5% flatten kept refusing orders
The −5% FLATTEN tier engaged the kill switch and paused the engine but wrote
no kill flag, and the lock reads the *file* — so a restart or one press of
Start cleared the kill while every gate still read green. FLATTEN now writes
a short-dated flag that expires at the next market open (−5% stays distinct
from −7%'s 24 hours and −10%'s 7 days), **and a seventh lock gate reads the
in-memory kill state live**. The seventh gate is checked on every real-money
order but is not required to connect — connecting with the engine killed is
harmless.

### Fixed — the arming screen showed green ticks on criteria that had FAILED
This is the one screen where you commit real capital, and it was wrong. The
browser was parsing the backend's reason strings on a bracket the backend
stopped using, so a strategy failing five criteria rendered a checklist of
green ticks beside the "NOT MET" banner. The screen now renders **all seven
criteria** resolved by the server (it described four), four drifted copy
keys are fixed, three missing ones added, and a third state — *not
evaluated* — is shown for criteria that honestly abstain (the slippage
estimate is always unavailable; the Sharpe ratio and the record-age check
abstain when their inputs are null).

### Changed — sizing controls that were advisory are now real
- **The four-week LIVE ramp is a ceiling, not a starting point.** Its weekly
  percentage was a *base* the volatility multiplier could lift above — week
  one's 0.25% could reach 0.50% on a quiet-tape name with a wide stop. It is
  now applied after the multipliers as a hard cap, mirrored into the
  diagnostic view so the two cannot disagree, with a matching per-order
  ceiling on the LIVE limits (itself bounded by the daily cap). PAPER sizing
  is untouched.
- **Fixed-quantity orders respect the ramp too** — they never applied its
  percentage. The clamp only ever shrinks.
- **The daily risk counter is priced on the worst price the broker can pay**
  and then **trued up to the real fill**. The ceiling check itself
  deliberately still prices on the plan entry: pricing it worst-case
  rejected orders the sizer had already sized under the cap — the exact
  failure mode p49.9 fixed — so that half was reverted and pinned by a test.
- **An error while evaluating the entry gates now refuses the trade in
  LIVE** (audited with the exception type). It used to leave the verdict
  unset and let the order through. PAPER keeps its permissive behaviour.
- **Found while building that:** the entry-gate block read a bracket field
  that does not exist, so for every ATR-only bracket the gates had been
  silently disabled — the error was swallowed by a catch-all. The ATR is now
  resolved the way the sizer resolves it.
- The drawdown throttle's saved state is stamped with the mode that wrote
  it, so a PAPER-engaged throttle no longer silently no-ops the LIVE tier.
  LIVE also ignores an older, unstamped record outright (LIVE never ran
  before this release, so such a record can only be PAPER's).

### Changed — a typed override expires, and its replay is recorded
Waiving the promotion gate with a typed confirmation used to create a marker
that never expired and re-armed real-money trading on every later boot with
nothing recorded. Overrides now expire after 7 days, and a boot that re-arms
a strategy on a still-valid override audits `LIVE_PROMOTION_OVERRIDE_REPLAYED`
at CRITICAL. The expiry is enforced **while the app runs**, not only at the
next boot: every five minutes in LIVE, a strategy armed on a lapsed override
has its gate re-run and, if the gate still refuses it, is stood down with a
CRITICAL `LIVE_PROMOTION_OVERRIDE_EXPIRED`. A strategy whose gate now passes
stays armed — it earned the promotion. A pre-p50.1 marker with no expiry
falls back to its timestamp and, failing that, is treated as expired.

### Changed — a seeded-random-number fixture stops counting as a real backtest
PAIRS_STAT_ARB's stored backtest Sharpe of **34.864** comes from a synthetic
fixture (a random walk plus a mean-reverting spread, n=16, 100% win rate, 0%
drawdown). Only synthetic *bar sources* were excluded, so it counted as a
real baseline and the readiness panel would have displayed "EDGE_DETECTED"
for it. Fixture-derived records stay visible and are now **labelled**, and
contribute nothing to the backtest Sharpe the promotion gate reads. Your
files on disk are not touched.

### Added — ntfy push alerts (alerts that reach your phone)
A third alert channel beside Slack and email: free, no account, open source.
The app posts to a private topic; the phone app subscribes to it. It
satisfies the same verified-within-7-days check that gates arming a strategy
in LIVE. Settings → Alerts has a **Generate** button for a long random
topic, copy-to-clipboard, and a Test button.
- Two traps designed around: alert dispatch used to *return early* when
  Slack was unconfigured, which would have made ntfy dead in exactly your
  setup; and ntfy carries the title in an HTTP header, which must be ASCII —
  the app's own alert titles contain em-dashes, so titles are sanitised for
  the header while the full text goes in the body.
- **Honest limits, stated in the app:** alerts are pushed by this process,
  so if the machine is asleep, offline, or the app is not running there is
  no alert on any channel. On the public server anyone who learns your topic
  can read your alerts and send you convincing fake ones — hence the long
  random topic, the optional token, and the option to self-host. The topic
  is treated as a secret: never previewed, never logged, and scrubbed from
  error messages. Changing it clears the verification stamp.

### Fixed — found by reviewing this release before shipping it
An adversarial review of this release's own changes (four lenses, each
finding checked independently) confirmed defects in the new code. All were
fixed before the build, each with a test that fails on the unfixed code.

**Orders and closes whose answer is lost.**
- A LIVE **submit or close that reached the broker but whose response was
  lost** (a read timeout, a dropped connection, a 504) was treated like one
  that never went out. It is now classified as *outcome unknown*: never
  retried (writes use a separate client with the SDK's own retry switched
  off), and a late-landing close is still recorded when it arrives.
- A submit whose outcome is unknown is **looked up by its client order id**.
  If the broker has it, the order is booked normally; if the lookup fails,
  the order is counted against today's caps, its symbol is blocked from a
  second entry, and a CRITICAL `LIVE_SUBMIT_OUTCOME_UNKNOWN` is written.
- A close whose outcome is unknown is **not re-sent** until 90 seconds have
  passed and the broker's own order list shows no close for that position
  (`TRADE_CLOSE_OUTCOME_UNKNOWN`, CRITICAL). Known issue in this build: a
  close order that filled part of the position and then ended canceled or
  expired is read as "no close", so the full position can be sent again,
  selling more than it still holds. The same build also sends a row's full
  quantity when a bracket leg already sold part of it, can send two closes
  of one row at once, can re-send an accepted close whose row write failed,
  and checks only the newest 200 orders on the account. All are fixed in the
  next build (see [Unreleased]); none matters while no position is open.

**The kill switch and the lockout flags.**
- A kill engaged in LIVE could be lifted by pressing Start in DEMO or PAPER,
  and a mode switch could carry — or drop — a kill across modes. The saved
  kill now records its mode; only an action taken in LIVE lifts a LIVE kill,
  and a soft restart re-applies the kill **before** the rebuilt engine starts
  (it used to run a few ticks unkilled first). While the rebuild is under
  way, the seventh gate refuses orders.
- **A new lockout can no longer shorten a longer one.** There is one flag
  file for every mode, and the new next-morning FLATTEN flag could overwrite
  a 7-day real-money lockout. The longer lockout is kept, and a LIVE stamp
  is never downgraded.
- A FLATTEN that fired before the open expired at that same morning's open,
  blocking nothing. It now lasts until the next session after the day it
  fired.
- The breaker's own-position and session-mark reads are scoped to the
  running mode, like the kill switch.
- **Pressing KILL again — or RETRY FLATTEN on the status card — now retries an incomplete flatten**, from a record of
  what the first attempt did: a close that timed out is never re-sent (it
  may have landed), a submitted close is checked rather than duplicated, and
  only closes that provably did not go out are tried again. Automated
  callers still treat a second call as a no-op.
- A second press **while the first flatten is still running** used to page
  you with a false "kill incomplete". It now says a flatten is in progress.
- If the open-trade record could not be read during a kill, this install's
  **unfilled entry orders stayed live** and could fill after the kill. They
  are now cancelled; protective stops and partly filled entries are left
  alone.
- If the broker's own circuit breaker opened mid-flatten, every remaining
  position was refused within milliseconds while budget remained. The
  flatten now waits the cooldown out when the budget allows, and reports
  `breaker_open` when it cannot.
- The automated breaker path did not flag a kill whose open-trade read
  failed as incomplete. It does now, matching the button.

**The daily risk counter.**
- A LIVE entry with **no fresh quote** used to fall back to a market order
  with no price bound, and one whose price had run away from the plan went
  out as a limit carrying several times the planned risk. Both are now
  refused (`live_entry_unpriced`, `live_entry_price_drift`,
  `live_entry_bracket_crossed`). PAPER keeps the
  market fallback.
- The true-up waits for the order to be **fully filled** and uses the blended
  price (it used the first partial fill's price for the whole order), and a
  fill that lands after midnight ET adds to the new day instead of
  subtracting yesterday's booking.
- Known and accepted: if a fill arrives before the order is indexed, the
  true-up is skipped and the booking stays at its conservative worst case.

**Alerts, credentials and limits.**
- **An ntfy 429 or 5xx consumed the alert's rate-limit slot**, so a
  rate-limited "kill incomplete" push silenced every repeat for five minutes.
  A failed push now releases the slot.
- The credential-change audit row stored the **last four characters of the
  ntfy topic and token**, which the credential list deliberately never
  shows. Those names now log `(set)`, and a secret shorter than four
  characters is never logged in full. An ntfy test error is scrubbed of the
  topic.
- The per-trade LIVE risk cap was **dropped by every save of any other
  limit** and on every boot. It is now kept, validated and restored.
- `/api/control/restart` had lost its route binding (its decorator sat on a
  helper), so the restart button answered 422. Every route binding is now
  pinned by a test.
- Unit tests no longer read the real OS keychain.
- Several tests were strengthened so they can actually fail: an ordering
  assertion the code under test swallowed, a return value that was thrown
  away, and helpers tested in place of the real order path.

### Housekeeping
- `/api/health` now reports `broker_session_timeouts`. The HTTP timeouts
  above are injected into the Alpaca library's own session through a
  private attribute, so an SDK rename has to degrade quietly rather than
  break startup — which means the only honest way to know the injection
  took effect against real endpoints is to read it back. It was computed
  and thrown away; now it is visible.
- Deleted two unrouted legacy pages that could still write to the LIVE
  credential slot. Neither was reachable from the shipped app.
- The entry-gate validator's documentation now says what it actually does:
  **three** of its ten gates enforce here (per-symbol cooldown, concurrency
  cap, bracket sanity), six defer to a tighter enforcer downstream, and the
  earnings window is the one genuinely uncovered gap.
- The intraday margin monitor's 4.0 exposure ratio is documented as a
  broker-parity backstop, not an active control: at the LIVE defaults (5% a
  position × 3 concurrent) aggregate exposure is capped around 15% of
  equity, so a breach means a mis-set ceiling or a bad account read.
- Gate-count copy corrected from six to seven across the backend, SHARE.md,
  README.md, the operator quickstart and OPERATIONS.md. **Five** gates are
  still required to CONNECT.

### What this release does NOT prove
Stated plainly because it can only be verified with real money on the wire:
that the SDK timeout injection takes effect against Alpaca's live endpoints
(surfaced in `/api/health` and the boot log); that a bounded close actually
flattens a real position inside its budget (the budgets are judgement, and
env-overridable for that reason); that the live account's day-trade fields
populate as expected (a missing count falls back to this install's own
count, which is permissive on day one); that the marketable-limit basis
matches real fills; and that ntfy reaches your phone (only your Test press
proves that).

**One defect found and deliberately NOT fixed in this release.** The live
market-data and trade-update websocket streams have never actually run: the
stream supervisor hands a coroutine to a worker thread without awaiting it,
so it returns at once. Everything today already works without them — fills
come from the 30-second reconciler, which is what has been doing the job all
along — and since P.101 the reconciler also trues up the daily risk
counter, which used to stay at its worst-case booking. Switching the
streams on is a new code path on the real-money client and cannot be proven
without a paper-account soak, so it is a separate task. It does not affect a
connect-only first day.

## [p50.0] — 2026-09-11 (P.99 — this system's P&L everywhere, an upgrade that lands, close-path and incident fixes)

Operator (Sep 11): *"fix any issues and ensure the top right is adjusted
accordingly with the localized P/L as the default."*

**Install note.** The app running on this PC reports p49.6. p49.7, p49.8 and
p49.9 were built but never installed, so installing p50.0 brings all of them
(their entries follow). p49.9 made the top-right P&L this system's own;
p50.0 makes every other P&L headline agree with it and makes sure the new
page is what you see after installing.

### Why the p49.9 header never reached the screen
- Setup stopped `TraTrading.exe` but not the dashboard window. That window is
  a separate Edge/Chrome process started detached from the server, so it
  kept running the old page.
- `index.html` was served with no cache instruction, so a window could keep
  showing an old bundle.

### Changed — every P&L headline shows this system by default
Operator decision (Sep 11): *"I don't want it to be shared, I want it to be
localized per system."* This supersedes p49.9's note that the hero card and
the instrument view were unchanged.
- The header, the hero card, the Quick Rundown's today tile, the browser tab
  title and the instrument view's core headline all show this system's own
  P&L, and all follow the one switch in Settings → Header P/L. "Whole
  account" flips them together.
- A figure the app can't vouch for reads "—", not $0.00. The hero card's old
  fallback, which mixed this system's today with the whole account's total,
  is deleted.
- What still describes the whole shared account says so: the equity chart
  reads "EQUITY CURVE — WHOLE ACCOUNT (SHARED)" on a shared key, and the
  instrument view's equity tape and 30-day trace are labelled whole account.
- The daily summary card reads "THIS SYSTEM · CLOSED TODAY", and
  `/api/summary/today` counts only this system's closes (source == mode) on
  the market's date. It used this PC's calendar day and every mode's rows,
  RECONCILED fills included.
- Header bars: days before your P/L baseline are grey and no longer set the
  scale, so bars after a reset don't look flat; on the day the baseline falls
  on, only trades closed after it count. Past bars say "closed trades only";
  today's bar includes open positions only during market hours, and says so.
  The caption reads "This system · since <date>" or "all time", with loading,
  "restart to update" (older backend) and "last known HH:MM" (failed read)
  states. When open positions can't be read, today falls back to closed
  trades and says that.
- The header refreshes on trade and equity events in both dashboard layouts
  (the classic layout never refreshed it from live events), and its right
  side wraps instead of clipping at 480 px and below.
- A command-palette jump into Settings' advanced section (for example
  "Reset total P/L") now opens that section and lands focus there.

### Fixed — installing puts the new version on screen
- **Setup closes the dashboard window first.** It acts only on Edge or
  Chrome processes started with TRA's dedicated browser profile
  (`…\TRA\TRA Trading\browser-profile`), and treats as the window only the
  app-mode process among them, so your own browser windows and any other
  program are untouched. It asks the window to close, waits up to 5
  seconds, then force-closes only what is left of it. Every step is
  best-effort and never blocks the install.
- **The "Launch TRA Trading" box is ticked by default**, so setup reopens
  the new version. Silent installs still launch nothing.
- **The page can't come from an old cache.** `index.html` is sent with
  `Cache-Control: no-cache`, hashed assets as immutable, and the app opens
  its window at `/?v=<version>`.
- **From p50.0 on, an open page reloads itself once** when the server
  reports a different version: not while a dialog is open, and not twice
  for the same version.
- Removed the step that tried to silently uninstall the previous version
  first. It looked up a registry key that never existed (the AppId ends in
  `}}`, which Inno keeps as written), so it never ran, and it was never
  needed: the same AppId installs over the old version in place.

### Fixed — the update chip could never light on an installed build
- It only looked beside the installed exe, where no installer ever is.
  Setup now writes `installer-source.txt` beside the app (the folder it ran
  from, and the version; removed on uninstall), and the chip looks there
  first, then beside the exe. A source checkout looks in the repo's `dist/`;
  no developer path is compiled in any more.
- The version-less `TraTrading-Setup.exe` counts too: its release is read
  from the file's own version resource.
- Network drives, removable drives and cloud-only files (OneDrive
  placeholders) are skipped, and the scan runs off the request path with a
  2-second wait, so a slow folder can't stall the health poll.
- The tooltip no longer tells you to run an installer "from dist/".

### Fixed — closes (the Sep 10 14:00Z incidents)
- **A re-adopted position couldn't release its own orders (INC-3).** After a
  restart, a row the reconciler re-adopted had no index of its stop and
  target orders, so its close was refused while those orders held the
  shares. The close now fetches and indexes the trade's orders first (at
  most 3 fetches per trade).
- **Cancelling an entry that hadn't filled could orphan a position (INC-2).**
  The close now reads the entry order, cancels only the parent, reads it
  again, and marks the row NEVER_FILLED only when the broker confirms a
  terminal no-fill. A fill is left for the reconciler to book; a partial
  fill cancels the rest and books the filled part.
- **One refused close tripped the broker connection's breaker and raised an
  alarm straight away (INC-1).** A 403 because the trade's own orders hold
  the shares no longer counts as a broker failure; a 403 for buying power
  still does. After cancelling those orders the close waits up to 1.5 s for
  them to release and retries once. TRADE_CLOSE_FAILED is raised only when
  a second consecutive sweep is refused; the first logs a warning.
- The max-hold sweep, the end-of-day pass and the off-hours scan act only on
  the executor's own mode, so a DEMO row can never be sold through the paper
  account; a leftover "demo-" row seen by PAPER/LIVE is finished as
  ORDER_NOT_AT_BROKER without broker calls. The end-of-day pass alarms on an
  entry cancel still unconfirmed after 120 seconds in the final minutes.

### Changed — orderly restarts are warnings (operator decision)
- An orderly Windows shutdown, restart or update restart is now
  `PROCESS_RESTART_AFTER_OS_SESSION_END`, a warning: no red badge, no
  incident, no alert. A hidden window (present even when headless) catches
  Windows' session-end message, records it, and asks the app to shut down
  cleanly, waiting at most 4 seconds.
- Without that record the restart is still CRITICAL
  `PROCESS_RESTART_UNEXPECTED`, now with a likely cause
  (`pc_restarted_or_lost_power` when the PC booted after the app was last
  alive, else `app_process_died`), the outage length, this system's open
  positions at boot and the last strategy tick. The cause never lowers the
  severity: power loss and crashes still alarm.
- For scale: of the eight PROCESS_RESTART_UNEXPECTED alarms on record on
  Sep 11, four were Windows shutdowns, three were power losses or host
  crashes, and one was an old installer run.

### Added — incidents that resolve themselves
- TRADE_CLOSE_FAILED resolves once its trade is no longer open and no open
  trade in the same symbol and book is past its max hold;
  RECONCILED_ORPHAN_READOPTED resolves once that trade is no longer open.
  Checked at boot, in the ops loop and after each successful close.
- A Resolve action (a note is required) on open incidents in the system
  status badge and the annunciations panel. PROCESS_RESTART_UNEXPECTED is
  only ever resolved by you.

### Disclosure — our tooling wrote into your audit log
On Sep 10 between 13:59 and 14:03 UTC, review agents working on p49.9 ran
test probes that booted the app with only its database redirected. They ran
outside the test folder, so every other path still pointed at your real
data folder, and three test boots appended audit rows to
`%LOCALAPPDATA%\TRA\TRA Trading\audit\2026-09.jsonl` (lines 146–154 and
159–163), chained from your last entry. September's hash chain therefore
forks at line 146, and verify-chain on that file reports the break. Nothing
else in your data folder or Desktop reports changed in that window. We are
not rewriting a hash-chained log: the rows stay, and October's file starts
clean.
- **Not silently, ever again.** Outside the installed app, resolving the
  data folder raises `DataDirIsolationError` when `TRA_DATA_DIR` is unset and
  the process is a test run or points `DATABASE_URL` somewhere other than
  the default database. `TRA_ALLOW_DEFAULT_DATA_DIR=1` is the explicit
  escape hatch; the cloud compose file sets it so existing server paths
  don't move. The test suite sets `TRA_DATA_DIR` for the whole session.
- **A foreign writer is recorded.** Before each append the audit logger
  compares the file's last hash with the last one it wrote; on a mismatch it
  records `AUDIT_CHAIN_FOREIGN_WRITE_DETECTED` (a warning carrying both
  hashes) chained from the file, then the real entry, so the chain stays
  verifiable and the intrusion is on record.

### Residuals — not fixed here
- The September audit file keeps the stray Sep 10 rows (above).
- A page opened on a build before p50.0 has no reload hook; this first
  upgrade relies on setup closing the window.
- Setup matches the dashboard window by the default per-user profile path
  and by Edge or Chrome; a window started under a custom `TRA_DATA_DIR`, or
  in another browser via `TRA_BROWSER` (the installed app sets neither),
  isn't closed.
- On an installed build the chip looks where the installer ran; if that
  installer is later moved or deleted, it only checks beside the exe.
- Autostart is selected on this PC but no keep-alive scheduled task exists,
  so `--install-autostart` may be failing silently. Not investigated here.
- The p49.9 residuals below still stand.

### Tooling (developer-facing; no change to what the app does)
- **`pnpm lint` works again.** ESLint 9 doesn't read `.eslintrc.cjs`, so the
  script had been failing before it linted anything. A flat
  `eslint.config.js` keeps the same plugins and rules and adds three
  settings, each explained in the file: plain quotes and apostrophes are
  allowed in JSX text, case labels separated only by a comment are allowed,
  and `any` is a warning. Result: 0 errors, 38 warnings. `pnpm lint:fix`
  added. Two code fixes: a component that uses hooks was named `_Row`, which
  the hooks rule doesn't recognise as a component (now `TimelineRow`), and
  one `let` became `const`.
- **The build had been reading a compiled copy of its Vite config.** `tsc -b`
  wrote `vite.config.js` beside `vite.config.ts`, and Vite loads the `.js`
  first. The node tsconfig now builds into `node_modules/.tmp`, and the
  stale `vite.config.js`, `vite.config.d.ts`, `tsconfig.node.tsbuildinfo`
  and a leftover `test_entity.jsx` are deleted. The two configs were
  identical, so the bundle doesn't change.
- **`ruff check --select F,E9` is clean** across `app`, `scripts` and
  `tests`: 157 findings to 0 (144 automatic safe fixes, mostly unused
  imports, plus hand fixes). One was a latent error: `small_cap_runner.py`
  used `Any` in annotations without importing it, harmless at runtime
  (annotations aren't evaluated) but fatal to `typing.get_type_hints`. Dead
  code removed: an unused settings read in `/api/health`, an unused drawdown
  computation, an unused target price in the backtest script.
- `make lint` and CI now run that same ruff gate; CI's `ruff format --check`
  step is gone (the tree was never ruff-formatted) and CI lints the
  frontend. `make lint` no longer runs mypy, which stays under
  `make typecheck`. Removed Makefile targets that pointed at scripts that no
  longer exist (`seed`, `sweep`, `evolve`, `reset-paper`, `test-e2e`) or at a
  database path the app no longer uses (`backup`). The release workflow no
  longer copies from `frontend/dist`, which the build never produces. The
  pre-commit ruff version matches `uv.lock` (0.15.12).

### Gates and build
- Backend unit tests: 3,540 passed. The 17 integration files this release
  touches: 78 passed, and the whole integration suite collects (300 tests).
- Frontend: 621 tests passed across 98 files; `tsc` clean; `pnpm lint`
  0 errors (38 warnings). `ruff check --select F,E9` clean.
- Installer: `dist/TraTrading-Setup.exe`, 133,946,667 bytes, version p50.0,
  SHA-256 `06190e9a5d9bf6671ed372bd1e6f91469c648a95c3dd8b25004bdf6edb5e750f`.
  A versioned copy, `dist/TraTrading-Setup-p50.0.exe`, has the same hash.
- Launch-verified on the built exe, kept apart from your data (a scratch
  data folder and database, port 8976, DEMO):
  - The header, hero card, quick rundown, today card, tab title and
    instrument view all showed the seeded system figure (+$27.50), not the
    whole account. Paper and reconciled trades seeded as decoys were left
    out. A −$900 day from before the reset showed as a grey bar and didn't
    set the scale.
  - Switching Settings to the whole account changed all of them together,
    and the choice survived a reload. At 375 px wide all eight header
    buttons were visible. The command palette's "Reset total P/L" opened
    Settings on the reset panel (the reset wasn't confirmed).
  - `/` and `/paper` are sent `no-cache`, and the hashed bundle is cached as
    immutable. When the server reported a newer release, the open page
    reloaded once and not again.
  - A restart after an orderly Windows shutdown logged a warning with no
    incident. A restart after the app was stopped without warning logged a
    critical event and opened one incident.
  - Going LIVE was still refused (409).
  - Nothing of yours changed. The Desktop reports folder (88 files), your
    running instance's process, its open window and its audit log were
    identical before and after.

## [p49.9] — 2026-09-10 (P.98 — refine how the app operates to maximize profit)

Operator (Sep 9): *"refine how this app operates to maximize profit.
Research thoroughly to find best methodologies."* A literature sweep plus
three read-only audits of the live instance found the recoverable P&L is
not in a new strategy. It is in four things the app was doing to itself.

**The finding.** Over the same window (trades exited Jul 9 → Sep 9) the
same four strategies ran in both books: the REAL paper book traded them at
~19x the average notional of the $10k validation book and lost
**−$2,046.80** (31 trades, 35% win, avg notional $28,798, four positions
opened at about 100% of account equity), while the VALIDATION book made
**+$456.74** (74 trades, 53% win, avg notional $1,497). Four trades lost
$3,503 between them — 171% of that real loss; the other 27 made +$1,456 —
and three of the four were old-build defects already fixed. (The whole
real book, six strategies, was 35 trades and −$1,999.78; an earlier draft
of this entry mixed the two and quoted "116%".) Meanwhile the executor's
ceiling was
*rejecting* over-cap orders rather than trimming them
(`position_value:34854>cap:8498`), so the largest skip bucket every window
was an unexplained `executor_returned_none`: the bot oversized what it
traded and discarded what it could have traded at a sane size.

Nothing in this release invents an edge, tunes an entry parameter, moves a
gate, or promotes anything to LIVE.

### Fixed — sizing and the executor stop disagreeing (A)
- **Notional caps moved INSIDE the sizer's min-of-caps chain** (`position_value`,
  `exposure_headroom`), so an over-cap signal is TRIMMED to fit instead of
  rejected at the executor. PAPER mirrors the executor's own ceiling
  (10% per position, 1x exposure, own-book scoped, same-tick submits
  included without double-counting); LIVE uses the operator's
  `LiveCeilingConfig`. Both are priced on equity less a 1% margin (third
  review, below), so the executor ceiling stays as a backstop for a real
  move in equity rather than a few dollars of drift. The fixed-qty path is
  trimmed too, and `binding_cap` is persisted in the submit audit.
- **The strategy's own `SizeHint` is honored, cut-only.** A strategy
  designed at 0.5% per-trade risk was being sized at the SmartSizer's 1%
  base; the base is now `min(designed, LIVE ramp cap, sizer base)` — it can
  shrink a strategy to its design, never lift one above the base.
- **The cost gate prices EDGE on the sized quantity.** It compared an edge
  computed on an `estimated_qty` (~half the sized order) against a cost
  priced on the real one — inconsistent with itself, and it had never
  fired in 421 skips. The 2.0x ratio is unchanged.
- **`executor_returned_none` now says why.** The three silent None paths
  (wide spread, broker submit failure, persist failure) record a reason,
  a raising executor is audited as `executor_exception:<Type>`, and
  `/api/health/summary` carries `proposal_skips_since_boot` bucketed by
  reason.

### Fixed — measuring with measurements instead of constants (B)
- **Measured cost inputs.** The live cost model was fed a hardcoded 4.0 bps
  spread and an ADV faked as 100x the order notional — which is why
  `cost_drag_bps` read exactly 12.0 on every row ever written. New
  `risk/cost_inputs.py` resolves spread and ADV from a fresh two-sided
  quote → the measured liquidity reference → a conservative default, and
  labels the source. Absence never makes a name cheaper (the P.82 rule).
- **Realized slippage is persisted per trade** — entry (vs the row's own
  intended entry price), exit (vs the bracket level the leg belongs to, or
  a pre-close two-sided quote mid) and the round trip, all adverse-positive,
  all NULL rather than 0 when there is no honest reference. Migration
  `0025_trade_exit_slippage`.
- **Per-strategy turnover and realized cost became first-class stats**
  (round trips/month, average hold, one-sided monthly turnover, realized
  round-trip slippage p50, realized cost as a share of gross, P&L by
  regime), surfaced on `/api/strategies` and in the deep report.
- **The drawdown throttle stamps every evaluation.** It only persisted on a
  tier transition, so its state was dated June 30 and looked frozen. It
  was not frozen — that was a visibility gap, and this fixes it.

### Changed — holds, Kelly, regime (C, D, F)
- **A MULTI_DAY strategy keeps its registered hold, up to 35 days**
  (operator decision; `honor_registered_holds_multi_day`, default on). The
  flat 7-day cap was forcing QUALITY (21 trading days), CROSS_ASSET (35),
  and PAIRS (10) into a weekly round-trip — ~4x their designed turnover,
  paid in real costs. INTRADAY and EVENT_DRIVEN are unchanged, positions
  already open keep the horizon they were opened with, and the validation
  book applies the identical ceiling so the two engines still run one exit
  rule. Every submit records registered vs applied, the cap source and
  whether it truncated.
- **The dead Kelly cap is wired at quarter-Kelly, n >= 30**, built from the
  conviction gate's realized record. It can only shrink a position, and it
  turns negative exactly when expectancy does — which the conviction demote
  already locks.
- **The regime detector finally runs — measure-only.** `classify()` and
  `note()` had zero callers, so every registered regime gate was inert. A
  supervised loop now produces readings (VIX, SPY vs EMA-50, sector breadth
  and dispersion); trades are stamped and attributed by regime, and the
  registered gates stay inert until `regime_enforce_gates` is turned on.
  "CRASH" is still never emitted.

### Added — the hold posture is observable everywhere, and settable (C)
- Every `STRATEGY_TRADE_SUBMITTED` and every `MAX_HOLD` exit carries
  `max_hold_seconds_registered`, `max_hold_seconds_applied`,
  `hold_cap_source` and `hold_truncated`, so a hold that the platform (not
  the design) chose is visible in the decision feed.
- `/api/trades` rows carry `hold_deadline` and `hold_truncated`; OPEN
  POSITIONS shows the time left against the applied horizon with an amber
  CAPPED pill when the platform set it.
- `/api/strategies` rows and the Strategy Lab carry
  `registered_hold_days` / `applied_hold_cap_days` / `hold_truncated`; the
  deep report gains a per-strategy designed-vs-applied hold line;
  `/api/health/summary` carries the flag and the ceiling it selects.
- **The flag is an operator setting, not a constant.**
  `GET`/`POST /api/settings/risk-flags` reads and writes
  `honor_registered_holds_multi_day`; the Settings drawer's hold-policy
  panel is a working toggle. A change applies to the primary orchestrator
  AND the validation-book runner together (the two books can never diverge
  on hold caps), takes effect without a restart, is persisted so a restart
  reproduces it, and is audited as `RISK_FLAGS_CHANGED`. Positions already
  open keep the horizon they were opened with.

### Fixed — pre-existing, found while adding the above
- **`GET /api/trades/today` and `GET /api/trades/window/{window}` returned
  500.** Both call the `list_trades` handler directly, and the parameters
  they omitted arrived as FastAPI `Query(...)` sentinel objects rather than
  their defaults — so `to.replace(tzinfo=None)` raised `AttributeError` on
  every request. Both now pass every parameter explicitly.

### Fixed — found by the adversarial review of this release
- **HIGH — a long hold went blind to its own exit after day 7.** The
  reconciler's broker-order read was bounded to 7 days ("comfortably past
  the 5-trading-day platform hold cap"), but this release raises that cap to
  35 days for MULTI_DAY plans. From day 8 of a 21-day QUALITY hold the parent
  order and its stop/target legs were no longer in the read, so a real stop
  fill would have been booked from a quote mid as `RECONCILED_EXTERNAL`
  (wrong exit price, wrong exit reason in the strategy's record, no measured
  slippage), and a phantom-closed position could never be re-adopted. The
  read now spans the longest hold the platform can apply; any OPEN row whose
  own order is still missing (a busy shared account's 500-order page) is
  fetched individually with its legs; the executor's restart re-index gets
  the same fallback. Ingesting OTHER installs' fills keeps its 7-day scope,
  so the upgrade does not sweep a month of shared-account activity into the
  trade log.
- **HIGH — the hold toggle silently reverted at every restart.** The
  operator's saved choice was replayed only inside the optional
  validation-book block, and only after the engine had started. With the
  validation book off (the default), a toggle turned OFF came back ON on
  every relaunch — up to 3x the intended exposure on a 21-day hold — while
  the dashboard showed whatever the engine was applying. The choice is now
  restored onto settings before any engine is built, so the primary book,
  the validation book and every later rebuild all start from it.
- **The toggle could also be lost on a mode switch, and misreported.** A
  runtime rebuild constructs the engine from settings, which the toggle never
  updated; and the health summary read the shipped default rather than the
  engine's own flag. Both fixed (found while wiring the Settings control).
- **LOW — a documented slippage fallback was dead.** The close path's second
  reference price ("the last ring close") read a market-data handle that was
  never passed to the executor. It is wired now, and a bar older than 15
  minutes is not accepted as a reference for a close sent now.

### Fixed — found by the second review (of this release's own changes)
A second refute-by-default review looked at the P.98 diff itself. Every
confirmed finding is fixed and pinned by `test_p98_review2_{sizing,regime,
executor,sleeve,holds}.py`. Several are cases where a claim in the sections
above was not yet true; those are named.
- **A close could be refused by the measurement taken for it.** The
  reference quote read before `close_position` counted against the broker
  client's shared circuit breaker, so a burst of closes during a data-API
  outage could open the circuit and have the closes themselves refused. The
  reference is now a bounded (1 s), single-flight `peek_quote` that never
  notes a success or a failure on the breaker; `close()` never calls
  `get_quote` first, and a healthy close reuses the peeked quote for its exit
  mark. The DEMO broker implements the same peek.
- **Close slippage is measured only against the close order's own fill.** A
  reconciled or external exit, or a price that did not come from the close
  order, now records NULL instead of a number measured against the wrong
  fill.
- **The measure-only regime could still steer position size.** Making the
  BULL / BEAR / CHOPPY labels reachable (sector ETFs now actually cached)
  would have fed them into the adaptive learner's buckets, which scale
  sizing. The learner now keys on the ENFORCED regime only, on both lookup
  and accrual, so "measure-only" means what it says.
- **A regime reading could go stale and keep reporting.** A label is now
  current only while it was measured within 3 loop cycles; after that it
  reads "no label" — the pre-P.98 state every gate already treats as inert.
  The DB row is untouched. Tradeoff, stated plainly: with gates enforced, a
  RISK_OFF gate lapses 15 minutes after the last successful reading in
  market hours — up to about 30 minutes into a VIX outage, because VIX
  readings are cached for 15 minutes — which is never worse than before
  P.98, when no label existed at all. (The third review, below, fixed a
  reading taken just before the open staying current for 90 minutes.) With
  the detector off, nothing is restored at boot and a running label is
  cleared.
- **Breadth and dispersion had no data.** The loop's docstring said the 11
  SPDR sector ETFs were in the daily cache; they were not. They are now
  (backfill only, never a websocket subscription).
- **Notional caps are priced on the entry price the order actually uses**
  (the rounded plan entry), in the sizer, the fixed-quantity path and the
  LIVE max-quantity calculation, so a rounding cent can no longer push a
  trimmed order over the executor's ceiling.
- **The audit and the cost snapshot record the cost inputs the sizer
  priced**, instead of resolving them a second time.
- **The max-hold exit audit exists.** The "every MAX_HOLD exit carries…"
  bullet above was not true: a successful max-hold close now writes
  `STRATEGY_MAX_HOLD_CLOSED` with registered vs applied hold, cap source and
  truncation.
- **"CAPPED" only when the platform cut the hold.** A trade row and the exit
  audit share one rule (`risk.config.hold_truncation`): truncated means the
  applied hold equals a platform ceiling shorter than the design — the live
  ceiling, or the one the other toggle state applies (rows opened under the
  old 7-day cap, or before the toggle was flipped). A shorter hold the
  strategy chose itself (PAIRS sizes its hold to the pair's half-life) is
  not truncation. Residual: a per-signal hold that happens to equal a
  ceiling exactly still reads as truncated.
- **Report hold columns follow the toggle in force.** They were resolved
  once per process from a fresh Settings() default, so a report generated
  after the operator changed the toggle showed the old ceiling. The
  scheduler, the manual generate and the regenerate script (which reads the
  persisted choice) now pass the live value, and the report renders the
  pair as a "Designed hold / applied cap" column — the "designed-vs-applied
  hold line" promised above did not render until now.
- **Turning the toggle off could cut an open validation-book hold.** A
  restored virtual order was re-clamped against the toggle in force at the
  restart. Each order now records the ceiling it was placed under and
  restores against that (bounded by the 35-day maximum); rows written before
  this change keep the previous rule.
- **A sleeve could silently come back full after LIVE → PAPER.** The
  reallocator dropped its own prior cut for a strategy excluded only by the
  LIVE long-only posture (PAIRS in LIVE), because the persisted map is
  rewritten each pass. That cut is now carried; a strategy excluded by a
  permanent declaration still drops it.
- The Strategy Lab's designed/applied hold pair, the decision feed's cap
  source labels and the open-positions countdown were half-applied when the
  review workflow was interrupted (the frontend did not compile); they are
  complete.

### Fixed — found by the third review (before shipping)
Three read-only reviewers looked at the finished release: the sizing and
close path, the regime/holds/reports changes, and the header P&L. Every
confirmed finding below is fixed and pinned by `test_p98_review3_fixes.py`
(plus the header P&L tests); the last bullets say plainly what was not
changed.
- **HIGH — one failed close could lock itself out.** `close()` cancels every
  order a trade owns, including its already-FILLED entry order, and the
  broker client counted each refused cancel as a broker failure. After one
  failed close attempt, each retry's three refused cancels opened the shared
  circuit breaker, and every `close_position` after that was refused too —
  a position with no stop, retried and refused every tick. A cancel refused
  because of the order's own state (HTTP 422 "not cancelable", or 404) no
  longer counts; a real broker failure still does. (Older than this
  release — P.90 — but on the path this release changed.)
- **A trimmed order could still be refused after a few dollars of equity
  movement.** The sizer priced the caps on the equity read at the start of
  the tick; the executor re-reads the account at submit. An order trimmed to
  the exact cap failed when equity dipped by $10 in between. Both caps are
  now priced on equity less 1% (a capped order is 9.9% of equity, not 10%).
  Shrink-only; the executor ceiling is unchanged.
- **Exit slippage on PAPER/LIVE closes was never actually measured.** A real
  `close_position` returns the order it just accepted, normally without a
  fill price, so the exit was marked from the pre-close quote and its
  slippage stayed empty — the "(or a pre-close two-sided quote mid)" line
  above was, in practice, the only case on a real account. `close()` now
  reads the close order back for up to about a second and books the broker's
  own fill when it reports one; otherwise it keeps the quote mark and records
  no measurement, as before.
- **A quote read that never returned disabled the close reference for the
  rest of the process.** It is abandoned after 60 seconds.
- **Another install's row could hide this book's own position.** Open rows
  were keyed by symbol alone, so a RECONCILED row on a symbol this book also
  held could replace the own row, understate the exposure used and get the
  order refused. The own row now wins.
- **Regime freshness.** A reading taken just before the open was stamped
  with the overnight window and stayed current for the first 90 minutes of
  the session; from the open the session window now applies, and the loop
  wakes at 09:30 instead of sleeping through it. A database refresh failing
  after the commit could leave a duplicate open regime row; it can't now.
- **A failed read could erase a carried sleeve cut.** If the reallocator
  could not read its own previous map, it rewrote the map as empty — dropping
  PAIRS' carried cut, the exact silent up-size the carry exists to prevent.
  It now leaves the stored map untouched when the read fails.
- **Header P&L honesty.** An older install's baseline carried over from a
  previous build was dated when this app first recorded it, and the tooltip
  called that "when this account's P/L baseline was set"; it now says it
  only knows when the baseline was recorded. An unknown "today" shows "—"
  instead of $0.00. Hover now works over each day's whole column (a flat day
  was a 1-pixel target), and screen readers get a summary of the bars. When
  open positions can't be read, the "opened before that date" count no
  longer includes positions whose P&L is not in the figure.
- **Test-only:** `test_llm_event_hitl_e2e.py` had been failing since the
  conviction gate arrived (P.61/P.76): its fixture pre-created the schema
  and never marked the injected LLM_EVENT slot proven, so the proposal was
  stopped before it reached human review. It now uses the same fixture as
  its sibling file (the P.62 fix). Also test-only: a timing flake in
  `test_repair_tickets.py` (two incidents stamped a moment apart) now
  diagnoses one incident twice.
- **Not changed, stated as residuals.** (1) The pre-trade cost gate prices a
  multi-day short's borrow on the strategy's designed hold, while the cost
  snapshot stored on the trade uses the capped hold, so the gate is the more
  conservative of the two. (2) A regime reading is "fresh" when the loop
  measured it; the age of the cached daily bars behind it is not checked
  (measure-only). (3) A close the reconciler discovers after the fact
  (outside a bracket) is dated when it was discovered, so it lands on that
  day's bar in the header chart.

### Added — the header P&L is this system's, with daily bars (H)
Operator (Sep 10): *"make the pl chart in the top right include daily and
only be for the local system with an option in settings to switch to what it
is right now."*
- **The top-right P&L describes this system by default.** The big number is
  this app's own P&L: the trades it closed since the account's P/L baseline
  (your last P/L reset, or when the baseline was taken from the account's
  equity; for an install whose baseline was carried over from an older
  build, since this app first recorded it — the tooltip says which) plus its
  open positions' P&L now, pro-rated on a symbol another install also holds.
  Under it: one bar per trading day for the last 20 sessions (today's bar
  live; hover anywhere over a day's column for its date and amount) and
  "This system · today". The own
  book is the P.96 rule — rows whose source is the current mode — so
  RECONCILED fills and other installs' positions on a shared key are not
  counted.
- **Nothing is guessed.** A closed trade with no recorded P&L is counted and
  disclosed, never summed; a close booked from an estimated mark is summed and
  disclosed; when open positions can't be read the total says it is closed
  trades only; when the history can't be read the number is "—", not $0,
  and a "today" that isn't known reads "—" too.
  Positions opened before the baseline date are named, because part of their
  P&L predates it.
- **Dates follow this PC's clock** (P.87). Which trading day a trade belongs
  to is the market's: a close lands on the America/New_York date of its exit,
  correctly across both daylight-time changes. A weekend bookkeeping close is
  shown, not dropped; a market holiday shows as a day with nothing closed.
- **Settings → Header P/L → "Whole account (previous view)"** puts the header
  back exactly as it was — pinned by a markup snapshot recorded before the
  change. It is also on the command palette, and the choice is stored in this
  browser. The dashboard hero card and the instrument view are unchanged and
  keep showing the whole account. *(Superseded in p50.0: the hero card, the
  tab title, the Quick Rundown and the instrument view now follow the same
  switch.)*
- New `GET /api/analytics/own-daily-pnl?sessions=20` (clamped to 5–60;
  `available: false` with a reason instead of an error; deliberately no total
  field) and additive `own_*` fields on `/api/analytics/account`. The reset
  panel now says that a reset restarts the this-system total too, and why it
  may not read exactly $0 while a position is still open.

### Research — R-006 pre-registered, run once, recorded verbatim (G)
- **R-006 (QUALITY tilt with a top-3-buy / top-5-hold band): NO_EDGE.**
  n=344, win 57.6%, net Sharpe 4.14, cost drag 3.18% of gross, **DSR
  0.982**. The DSR bar (>= 0.95) was cleared **for the first time in this
  project's history — and the verdict is still NO_EDGE**, because the
  regime-fragility honesty gate fails: `regime_sharpe_variance` is 2.0048
  against a 0.50 ceiling, with block Sharpes decaying 6.18 → 4.58 → 2.78 →
  2.79 across the sample. A headline Sharpe that halves is an artifact of
  the early window; no bar was moved to let it through. **Not adopted, not
  probed**, and the live QUALITY probe is untouched (it never sets
  `hold_band_n`, so it runs the R-002 registration verbatim).
- The run is NOT a like-for-like improvement on R-002 — the two runs do not
  measure an identical window, so the DSR difference cannot be attributed
  to the band. A pre-run prediction that turned out wrong is corrected in
  the log rather than deleted.
- The binding constraint has moved: R-001…R-005 all died on DSR; R-006
  cleared DSR and died on regime fragility.

### Honesty hygiene (G)
- Two `EDGE_DETECTED` results JSONs whose bar source can no longer earn
  that verdict, and one stale RSI2 result, are marked `superseded` (verdict
  and every other field kept — nothing deleted); the track-record loader
  skips them.
- `docs/strategies/expected_performance.md` is retired: its per-strategy
  Sharpe ranges and "$5–10k/yr" were invented, the same class of claim P.95
  deleted from SHARE.md. The only performance sources are the RESEARCH_LOG
  verdicts and the live conviction snapshot.
- **The same invented numbers were still ON SCREEN, and are gone.** The
  dashboard had an "EXPECTED ANNUAL P&L · CITED" panel that summed
  per-strategy dollar ranges from the retired doc into a forecast, and the
  Learn drawer stated a "realistic year-1 expectation on $50k is
  $1,500–$10,000". Every dollar projection is deleted; the panel is now
  STRATEGY EVIDENCE and reports only facts from live data (how many scored
  strategies are enabled, how many hold capital vs are LOCKED at $0, and
  that no strategy has earned PROVEN). The surviving Sharpe figures are
  relabelled "literature Sharpe (not this bot's result)", carry their
  source, and were re-checked against the papers — four entries that could
  not be sourced at all now show no number rather than an unsourced one.
- One wording for the cost-drag gate (200% of gross, stored as a percentage
  and passed as a ratio) across the code and docs, and OPERATIONS.md now
  names the real results directory.
- R-001…R-005 results and the pre-p82 archive are copied into
  `backend/data/backtest/research/` so research artifacts are versioned in
  the repo rather than living only under the user-data directory — which is
  also why earlier changelog entries pointed at the wrong path.

### Added — one probe, on the validation book only (E)
- **`ORB_SIP`** — ORB_BREAKOUT's rule UNCHANGED plus the opening
  relative-volume gate the literature says does most of the work (RVOL >= 1.0
  and the day's top-5, per Zarattini & Aziz 2024). It is registered
  DISABLED in the primary orchestrator in every mode (`BASELINE_ONLY_PROBE`,
  a structural reason the generic enable paths refuse) and kept by the
  validation runner, so the $10k virtual book is its only evidence path.
  No backtest is possible for it on free intraday data, and none is
  claimed.

## [p49.8] — 2026-09-08 (P.97 post-ship — follow-up review of the p49.7 fix set, round 3)

The three review dimensions the session limit killed in round 2
(strategy fixes, test correctness, completeness critic) were re-run
against the final p49.7 tree. The strategies finder + skeptics confirmed
4 findings; the tests finder returned 15 (its skeptics died again — hand-
adjudicated); the critic died. Fixed here and pinned by
`tests/unit/test_p97_postship_round3.py`.

### Fixed — code
- **PAIRS failed OPEN on a failed book read (primary engine).** With
  `book_read_ok=False` the orchestrator still calls emit; `book_holds`
  evaluated False, so the Kalman stepped under a live position and
  `_check_entry` re-armed a fake frozen frame (wrong direction possible)
  before the proposal was dropped downstream. PAIRS now stands aside for
  the whole tick (no step, no re-arm, no exit scoring) and leaves the
  bar unconsumed so it is scored once the read recovers.
- `tp.last_zx` is set at entry, so the "holding … z_entry-frame" trace no
  longer prints the previous trade's exit z until the next aligned bar.
- De-rostered validation books are no longer closed at boot while a
  restore is still PENDING (the retry could restore a position INTO a
  book just closed as empty).

### Corrected — honesty
- **QUALITY's "CRASH regime filter" does not exist.** The p49.7 docstring,
  dossier and CHANGELOG claimed a live, risk-reducing regime filter; the
  platform's regime detector never emits "CRASH" (a rout is RISK_OFF), so
  the configured entry is inert and the live probe has NO effective
  regime filter. All three texts now say so; mapping it to RISK_OFF is
  left as an explicit operator decision.
- QUALITY's registration reading R3 now states the cold-cache refinement
  (a session with no data at all does not consume the monthly budget).

### Tests — pins made real
- The head-count-ratchet pin passed on the p49.6 code (design 0.08 vs
  the 1/12 share of 0.083 — nothing to cut); it now uses design 0.30.
- The refresh-before-emit pin was satisfied by the warm-up's own refresh;
  it now asserts exactly one MORE refresh on the emit path.
- The "primary-series drawdown scale" pin could not detect the scale
  (identical evidence never cuts); renamed to what it proves, with the
  real scale pins named.
- New pins: PAIRS stand-aside + positive control (the re-arm half of the
  freeze pin was vacuous), `last_zx` at entry, the primary orchestrator's
  `book_read_failed` skip, VOL_MANAGED_SPY sizing from the DESIGN sleeve
  under an instance cut, the `_rewiring` tick gate, the deferred
  TIME_MAX_HOLD's real-mark branch, CALENDAR's no-burn guards, the 10%
  dead-band, the 60-tick retry cadence, the replay's daily aggregation,
  `n_primary` in the conviction snapshot, the broker `market_data`
  re-point on soft_restart, the round-2 failed-read fixture (now rosters
  the strategy and asserts the book stays open).

### Still unpinned (LOW, documented — next maintenance pass)
- ORB's hard-deadline lock on a feed whose bars never reach the window
  end; `/api/strategies` response fields; the reset endpoint's flag/order;
  PAIRS' reconcile `_book_ok` gate; the unregistered-id lock clamp.

## [p49.7] — 2026-09-08 (P.97 post-ship audit — fix everything the exhaustive review of p49.6 confirmed)

Operator (Sep 2): "fix any remaining issues then link installer." An
exhaustive refute-by-default review of the whole p49.6 diff (10 finder
dimensions, 47 unique findings, every one adjudicated against the code
by hand) confirmed ~35 real defects. All are fixed here and pinned by
`tests/unit/test_p97_postship_fixes.py`; a second review of the fix set
itself (below) added 20 more, pinned by
`tests/unit/test_p97_postship_round2.py`. Backend unit sweep on the
shipped tree: 2950 passed / 0 failed; frontend 469 vitest + tsc clean.
No entry threshold and no pre-registered gate changed.

### Fixed — capital-allocation wiring (the P.97 B-track)
- **soft_restart installed an UNCLAMPED throttle sleeve-setter**, so a
  throttle RECOVERY after any mode switch overwrote the operator's lock.
  Boot and soft_restart now share one clamped setter
  (`risk/sleeve_write.py`): a lock wins on the way UP; a throttle may
  still cut BELOW it.
- **Lock rewire** falls back to the persisted `sleeve_operator_locks`
  when the pre-restart allocator had nothing to capture (dashboard-only
  boots), re-applies the reallocator's persisted cuts to the fresh
  instances (lock wins; clamped to design), and runs BEFORE
  `orchestrator.start()` in both branches.
- **Reallocation loop — the head-count ratchet is gone.** With 12 equal
  strategies each got 1/12 of the budget (0.083), so every design sleeve
  above that was cut on NO evidence, and cuts could never be restored.
  Cuts are now relative to the roster's equal share (only
  under-performance beyond a 10% dead-band cuts); the loop's OWN prior
  cuts are re-derived from design every pass (a recovered strategy gets
  its sleeve back) while cuts made by another controller (throttle,
  lifecycle, lock) are never raised; PRIMARY-series drawdown is scaled
  to the account (a $2.1k dip is 2% of a $100k account, not 21% of the
  $10k book); applied cuts persist (`sleeve_realloc_applied`) so a
  rewire cannot silently restore them.
- **Unlock restores the sleeve recorded at lock time.** p49.6's
  no-write unlock plus a cut-only reallocator made lock→unlock a
  permanent one-way ratchet (and the API note promised a restore that
  never came). The pre-lock value is captured on the FIRST lock only; a
  cut that pre-dated the lock is preserved by construction; unlock
  leaves the sleeve alone while a throttle tier is active; an
  unregistered id no longer charges the allocator budget.
  (Corrects the p49.6 note "unlock restores the design sleeve" — it
  restored nothing in p49.6; it now restores the pre-lock value.)
- `/api/strategies` shows the APPLIED sleeve (was the allocator's
  whole-equity fraction) plus `allocator_pct` / `operator_lock_pct` /
  `design_sleeve_pct`.
- The pairs rescan task is scheduled after `state.orchestrator` is
  assigned; the DemoBroker's `market_data` is re-pointed on
  soft_restart; boot always creates the realloc task.

### Fixed — validation engine (A4/A5 follow-through)
- `rewire_strategies` warms incoming instances BEFORE publishing them,
  and emits are suspended while rewiring or resetting; the reset
  endpoint flags the runner and calls `on_books_reset` before the books
  are cleared.
- Restore follows what the broker actually rebuilt: rows the broker
  could not reconstruct stay unmapped and are retried every ~60 ticks,
  and the un-restored snapshot survives later persists instead of being
  overwritten (it was silently dropped after the first fill).
- One open position per symbol per book; a failed book read now fails
  CLOSED (`PlatformCtx.book_read_ok`) in BOTH engines instead of
  emitting against an empty view; `refresh_params` runs before every
  emit (parity with the primary engine); book equity is seeded from the
  DB on warm.
- Broker: a restored over-held order with no real mark yet no longer
  closes at its entry seed on the first tick (a fabricated ~$0 P&L) —
  TIME_MAX_HOLD is deferred until a real mark or a 15-minute grace (a
  FRESH submit is marked by construction — it fills at the real entry
  mark the runner seeds — so only RESTORED orders are ever deferred);
  the platform 7-day hold cap (P.90) now binds on virtual brackets too;
  `restore_open_orders` returns the ids it rebuilt.
- VOL_MANAGED_SPY is excluded from the validation book — its resize
  adapter needs the primary orchestrator's `wants_close` hook, which the
  baseline runner does not have (it would have accumulated a
  never-resized position under a false label).

### Fixed — strategies
- **PAIRS**: exits are scored only on ALIGNED y/x bars (a mixed-
  timestamp spread never scores); the frozen-frame z is recorded; the
  hedge stays frozen and no entry re-arms while the BOOK still holds the
  y leg, even when the strategy's own flag is flat; reconciliation
  requires a good book read.
- **ORB**: the range locks on the first bar at/after the window end, or
  a hard deadline three grace periods later — no permanently-unlocked
  range on a gappy feed.
- **CALENDAR**: a persistently failing fired-events load (≥12) is
  audited (`STRATEGY_STATE_LOAD_FAILED`), counted as an error and blocks
  entries (it was silently double-fire-prone); avoidance is counted only
  inside a window; budget-burning proposals are gated on
  `book_read_ok`, `symbol_already_open` and equity availability BEFORE
  the one-shot state is stamped.
- **QUALITY**: the month is stamped only after data was actually seen —
  a cold daily cache no longer costs the whole month; documented that
  the platform's 7-day hold cap truncates its monthly hold (effective
  hold ≤7 calendar days); the p49.7 note that "the CRASH regime filter
  applies" was WRONG — see [p49.8].
- **VOL_MANAGED_SPY**: adopts its pending weight when its row is
  SIGHTED — on the operator's shared paper account the trade-updates
  stream is dead, so `on_fill` never ran and the band check closed every
  entry a tick after submit (daily churn); sizes from the DESIGN sleeve
  (the orchestrator applies sleeve/throttle/probation multipliers on the
  fixed-qty path itself — instance sleeve × multiplier double-shrunk
  it); persists the sighted trade id.
- yfinance daily bars are stamped at ET midnight (a naive index was
  treated as UTC, shifting the session date); the intraday replay's
  `daily_bars_cached` aggregates visible 5-min bars into prior-ET-date
  daily bars (was empty).
- TSMOM docstrings reconciled to the implemented and harness-run
  "through and INCLUDING the entry session's close" reading.

### Fixed — review round 2 (an adversarial review of THIS fix set)
A refute-by-default review of the p49.7 fixes themselves (7 finder
dimensions; the session limit killed most of its skeptics, so the
surviving findings were hand-adjudicated against the code) confirmed
the following, all fixed + pinned before the build:
- **The own-cut restore never worked in-process.** The reallocator wrote
  an UNROUNDED target to the slot but persisted `round(target, 6)`, and
  the ownership test demanded 1e-9 equality — so its own cuts read as
  foreign and were never re-derived until a process restart (the p49.6
  ratchet in a new coat). The slot and the persisted value are now the
  same rounded float and the tolerance is half a 6-dp unit.
- A respected FOREIGN cut (throttle / lifecycle) was persisted as the
  loop's own on the pass that respected it, then raised to design a week
  later. Only DERIVED targets are persisted now.
- A lock→weekly pass→unlock cycle dropped the loop's own prior cut from
  its map, turning it into a "foreign" cut it would never restore. The
  own cut now survives a lock.
- The `src == "baseline"` drawdown-scale branch was unreachable (the
  conviction gate stamps only `primary`/`combined`), so a shadow-book
  30% drawdown read as 3% of the account and the allocator's max-DD
  penalty never fired. Each pnl is now scaled to the equity it was sized
  against (the snapshot carries `n_primary`), and a split-less combined
  series is book-scaled (more penalty, never less).
- Unlock while a throttle tier was active discarded the pre-lock value
  and the throttle's RECOVERY then restored the LOCK value permanently;
  the RECOVERY snapshot entry is now rewritten to the pre-lock value. A
  p49.6-era lock (no pre-lock record) is restored to the reallocator's
  own cut or the design sleeve, never parked at the released lock value.
- **Validation engine — a failed engine_state READ at boot wiped the
  snapshot**: nothing was stashed, so the first fill overwrote the only
  copy and the prior multi-day holds stayed OPEN forever. Persists are
  now withheld until the retry re-reads and restores the key, and the
  retry runs the orphan-cancel warmup skipped.
- A restored sibling order on the same symbol got a fabricated STOP /
  TARGET at the other order's entry seed on the first unmarked tick —
  STOP/TARGET now require a real mark (a fresh submit is marked by
  construction). The 7-day cap binds on restore too.
- Boot-time seed-pause compared against the CONFIG starting equity (a
  raised config paused every book with zero drawdown); it uses the row's
  own now. Reset clears the restore stash. The one-per-symbol guard also
  checks the broker live (two proposals in one pass could still stack).
  De-rostered books (VOL_MANAGED_SPY) are closed at boot once empty.
- **An approved HITL trade was silently consumed** if the book read
  failed on the dispatch tick (marked `[dispatched]`, never submitted,
  never retried). The dispatch loop now probes the read first and leaves
  the row APPROVED for the next tick.
- Docs: the roster arithmetic was wrong for the operator's PAPER box
  (11 register + 2 blocked rows, 9 validation books — not 14/13); "roughly a third" of
  QUALITY's hold is roughly a quarter; the dossier now says install
  p49.7; the p49.6 CHANGELOG/release-note lines on unlock and cut-only
  were corrected in place.

### Deliberately updated pins (behaviour changed on purpose)
- `test_unlock_releases_lock_without_resurrecting_cut_capital` →
  unlock RESTORES the pre-lock sleeve (+ pre-lock cut preserved,
  throttle-active no-op, relock keeps the original pre-lock value).
- `test_p97_sleeve_realloc`: a loser is cut relative to the roster
  (`< 0.05`, not `== 0.05`); a winner cut by ANOTHER controller is not
  raised.
- `test_restored_overheld_order_closes_time_max_hold`: a restored
  over-held order with NO real mark is deferred on the first tick, then
  closes TIME_MAX_HOLD once the warm-up grace expires (it used to close
  at the stale seed immediately).

### Docs — honesty
- p49.6 CHANGELOG/release notes: PAIRS' +$769.86 is its VALIDATION-book
  record (zero real trades since the Jul-9 cutover); the validation-book
  reset is a manual one-time `POST /api/baseline/reset` after install
  (it does not fire on its own). Dossier: EARNINGS_SHORT_VOL is
  structurally disabled regardless of a Finnhub key (it needs options
  routing the platform lacks); QUALITY's effective hold is ≤7 calendar
  days; VMS runs in the primary book only; the roster arithmetic
  explained and verified against the API (PAPER: 13 rows = 11 registered
  + 2 blocked, 10 armed, 9 validation books; DEMO: 14 = 12 + 2, 10, 9).
  RESEARCH_LOG: the R1
  conservative reading now matches the reconciled spec; the cadence
  resumes with R-006.

## [p49.6] — 2026-09-02 (P.97 — un-break the quiet strategies; capital follows evidence; the two probes)

Operator (Sep 1): "Most strategies have also still not made a trade yet…
momentum seems to not be very profitable." Diagnosis: no momentum
strategy has run since P.84 (the dead books' May–June history drove the
perception), and the quiet strategies were blocked by BUGS, not weak
thresholds. Every fix below changes zero entry thresholds and zero
pre-registered gates.

### Fixed — the four structural bugs that silenced the roster
- **PAIRS live z-score un-pinned** (`pairs_stat_arb.py`): the 5s tick
  fed the same 5-min bar to the Kalman ~60×/bar so the innovation
  collapsed and z read −0.00 since Jul 6, and the denominator was the
  lifetime post-update residual (the exact wrong statistic P.70 fixed
  in the replay only). Live now computes the replay's statistic:
  bar-gated updates, rolling 60-bar pstdev of PRE-update spreads,
  hedge frozen while a position is open, exits scored in the frozen
  entry frame. The docstring-promised weekly re-scan actually runs
  (supervised 7-day loop; scans BOTH engines' PAIRS instances).
- **ORB range survives restarts + measures the cited ATR**
  (`orb_breakout.py`): a missing/stale opening range is rebuilt from
  the day's own bars (full 30-min window incl. the 09:55 bucket the
  old code dropped), and the range-sanity band divides by the DAILY
  ATR(14) the cited research defines (was 5-min ATR — a chronic
  suppressor). Band values unchanged (P.82 fix-the-ruler precedent).
- **CALENDAR enters any time inside an event window**
  (`calendar_seasonality.py`): the 30-second entry coincidence is
  gone; entries are accepted whenever `entry <= now < exit` with the
  hold sized to the REMAINING window, and fired events persist to
  engine_state so restarts can't double-fire.
- **The two engines no longer share strategy objects** (`registry.
  build_baseline_strategies` + lifespan + both soft_restart branches):
  the baseline runner ticked the primary's OWN instances and burned
  their one-shot state — TURN_OF_MONTH stamped its month with zero
  real rows, CALENDAR's fired-set raced, PAIRS' Kalman stepped at 2×.
  Fresh baseline instances are stamped `engine_scope="baseline"` and
  persisted per-strategy state keys are namespaced per engine (primary
  keeps the historical unsuffixed keys — live state migrates
  untouched). Pinned permanently in `test_soft_restart_parity`.

### Added — multi-day baseline persistence (A5)
- Open validation-book positions now SURVIVE restarts: the broker
  persists its open-order export (+ the runner's order→trade maps) to
  engine_state after every entry/exit, and warmup restores them before
  a now-TARGETED orphan cancel (only unrecoverable rows are cleaned).
  A restored over-held position closes honestly as TIME_MAX_HOLD.
  Before this, TOM had 4 CANCELED / 0 CLOSED rows ever, and PAIRS lost
  46 virtual trades to restart cancellation vs 38 completed.

### Added — capital follows evidence (operator re-authorized Sep 1)
- **Sleeve locks write through** (`/sleeve/lock`): the operator pin now
  sets the field the sizer actually reads (was display-only), clamped
  to the design sleeve (the sizer's relative-to-base multiplier is
  capped at 1.0 — a lock can only cut). Audited; locks survive
  soft_restart. (Unlock was a NO-WRITE in this build — p49.7 makes it
  restore the pre-lock sleeve.)
- **`SleeveAllocator.recompute()` finally has a caller**: a weekly
  supervised loop (`sleeve_realloc` heartbeat) builds per-strategy
  stats from the conviction evidence and applies allocations to real
  sizing — honoring locks, never exceeding design sleeves
  (structural), skipping strategies below 30 trades, standing down
  whenever a drawdown-throttle tier is active, fail-safe (all writes
  planned before any mutation), fully audited (`SLEEVE_REALLOCATED`).

### Added — the two operator-chosen probes (recorded verdicts NO_EDGE)
- **QUALITY_LARGECAP_TILT** (R-002, DSR 0.9265 — the closest miss on
  record) and **VOL_MANAGED_SPY** (R-004, DSR 0.9209, cost drag 0.63%)
  join the live suite as explicitly-labelled operator-chosen probes —
  NOT edge claims. Both start UNLOCKED per P.76 at 0.06 sleeves;
  parameters are the registrations verbatim with no tuning surface;
  the `_BT` backtest ids stay isolated from the live track records.
  R-004's resize adapter expresses the weight as ONE SPY row (the
  platform's one-open-trade-per-symbol guard), resizing only on the
  registered ≥20% band via a new narrow `wants_close` orchestrator
  hook (a strategy may close its OWN trade — risk-reducing only);
  deviations from the bracket-less spec (far 3×ATR catastrophe stop,
  ~weekly max-hold recycle) are documented as risk-reducing /
  cost-adding, never hidden. LIVE promotion remains untouched — both
  probes are correctly gated out of LIVE.

### Research — R-005 run once as pre-registered: NO_EDGE
- Time-series momentum (12-1, monthly, long-or-flat) on the liquid ETF
  set: n=539, 54.7% win, net Sharpe 1.681, cost drag 13.9%, DSR 0.346
  → **rejected**; recorded verbatim in `docs/RESEARCH_LOG.md`.

### Docs
- NEW `docs/operator/strategy-review-2026-09.md` — honest attribution
  of the recent losses (old-build defects + PC-off operational gaps vs
  design), per-strategy verdicts incl. what was BROKEN and is now
  fixed, the probes' honest framing, and the uptime recommendation.

## [p49.5] — 2026-09-01 (P.97 — upgrades no longer report themselves as crashes)

Since P.95, a boot that finds the previous run's `clean_shutdown` flag
unset fires the CRITICAL `PROCESS_RESTART_UNEXPECTED` audit + incident.
The installer's pre-install `taskkill /F /IM TraTrading.exe` ends the
process before the lifespan teardown can persist that flag — so every
upgrade produced a false "crash" critical on the operator's first
post-install boot (observed live on the p49.4 install at
2026-09-01T13:55:30Z).

### Fixed — installer (the primary fix)
- **The installer now asks the app to quit itself before killing it**:
  `InitializeSetup` POSTs the audited P.78.A2 quit endpoint
  (`/api/control/shutdown`, `{"confirm":"QUIT"}`) via the WinHttp COM
  object and waits up to ~10s for the process to exit, so the app
  persists `clean_shutdown = True` through its normal teardown. The
  existing `taskkill /F` remains as the fallback for stragglers.
  Best-effort by design: a non-default `--port`, a password-protected
  dashboard (401), a headless boot (503) or any COM/HTTP failure all
  degrade to exactly the previous behavior.

### Added — backend (belt-and-braces)
- **Installer-replacement marker**: before any stop attempt the
  installer writes a one-shot `<user_data_dir>/.installer_shutdown`
  marker. The next boot consumes it (deleted on every boot that finds
  it, clean or not) and — when the taskkill fallback won anyway —
  records the INFO-class `PROCESS_RESTART_BY_INSTALLER` instead of the
  CRITICAL action: still in the ledger, but no red badge, no incident,
  no alert fan-out. A marker older than 24h (an installer that aborted
  between writing it and stopping the app) is deleted but not honored,
  so it can never downgrade a later, genuine crash. Unit-tested:
  `tests/unit/test_p97_installer_shutdown_marker.py`.

## [p49.4] — 2026-08-31 (P.96 — the reports now describe YOUR account)

The operator, down $6k+, opened their weekly report and saw −$4.10 across
2 trades. They concluded the reporting was seriously broken — and they
were right. Five of the six report cadences rendered ONLY the virtual
$10k-per-strategy validation book, under a title that reads like the
account, with nothing saying "this is virtual money." A second, related
complaint — "the bot P/L in the header makes no sense" — traced to the
same attribution failure: the line labelled "Bot · today" was charging
this install for other installs' positions on the shared paper key.

### Fixed — reports (the headline defect)
- **Weekly/monthly/quarterly/seasonal/annual reports now LEAD with the
  real account**: your actual closed trades for the period (the same
  `trades` source the daily report always used), an account-first KPI
  strip ("Account P&L" first), and a **reconciliation section** whose
  lines sum exactly to the account's drift for the period — realized by
  this bot, unrealized on its open positions, and an explicitly labelled
  **unattributed residual** ("activity on the shared paper account this
  bot did not place"). The residual is never presented as a measured
  figure — we do not have those fills, and inventing a number for them
  would be the exact failure this release corrects.
- **The validation book is still there, unmistakably labelled**:
  "VALIDATION BOOK — virtual money, NOT your account", with the $10k
  virtual-sleeve explainer, after the real account. Old report payloads
  (and the daily cadence) render exactly as before.
- Acceptance was run against a snapshot of the operator's own database:
  the regenerated 2026-W34 weekly now says **Account P&L −$1,139.99 over
  3 trades** (AVGO +399.23, SPY −409.62, QQQ −1,129.60) where the
  shipped one said −$4.10 over 2 — and the reconciliation sums to the
  period drift to the cent.
- All existing report files are regenerated through the fixed path (the
  originals are backed up first; numbers in the archive change — that is
  the fix landing, not drift).
- **Second adversarial review round (18 agents, all completed) hardened
  the reconciliation before ship**: the "realized by this bot" line is
  now source-scoped to the account being reconciled (virtual DEMO fills
  and foreign RECONCILED rows can no longer leak into it — or into the
  residual — on days that mix modes), the manual Generate button now
  scopes its equity read by mode like the scheduler does (the P.94
  spliced-modes bug class would otherwise have fabricated a drift on
  manually generated reports), long-cadence reports fetch enough equity
  history to cover the whole period rather than silently measuring its
  tail, the three displayed reconciliation figures now sum exactly to
  the cent, and a report whose real-account section failed to build now
  says so inside the file instead of quietly looking like an old-format
  one. Plus: deleting the LIVE key now refreshes the header's gate state
  like saving/testing one does, and the stale-equity fallback keeps the
  own-book position count honest during a broker outage.

### Fixed — the header P/L ("Bot · today")
- The bot line now measures **this install's own book only**: positions
  are ownership-scoped to OUR open rows, pro-rated by our quantity on
  shared symbols, and counted as TODAY's session delta rather than a
  position's lifetime open loss — the same three fixes the daily-loss
  breaker received in P.90, finally applied to the display. On the
  operator's instance the line stops reading −$1,389.02 (a broker
  position their bot does not hold) and honestly reads $0.00; the
  foreign loss moves to the report's "unattributed" line.
- The whole-account figure stays, clearly secondary, marked "(shared)"
  when the install runs on the built-in shared paper key — losing it
  would hide exactly the signal that caused the −$6k confusion. The
  "Combined" line (real money + virtual validation book in one figure)
  is removed as a category error.
- **Start-from-scratch executed + discoverable**: the operator-authorized
  P/L rebase ran on their instance (total P/L now $0.00 from the current
  equity), and the existing Settings → "Reset total P/L" panel is now one
  keystroke away (Ctrl+K → "Reset total P/L") with the header tooltip
  pointing at it.

### Fixed — the "broken" real-money option (no gate weakened)
- The LIVE row in the mode dropdown was `disabled` while looking
  clickable — a dead control indistinguishable from a bug, which is
  exactly what the operator reported. It is now clickable while still
  visually locked (🔒): clicking names the failing gates and opens the
  Go LIVE panel that fixes them. It never opens the confirm modal and
  never sends the switch while the lock says no.
- The row now distinguishes blocked / still-loading / backend-unreachable
  instead of one silent grey state, and saving or testing a credential
  refreshes the header's gate state immediately (it used to stay stale
  until a reload while the Go LIVE panel already showed the gate green).
- The 409 refusal now reads "LIVE is locked: …" with the first failing
  gate's fix hint appended, instead of leaking the machine code
  `live_unlocked_failed`; the duplicate blocking alert is gone (one
  toast, one dismissal).
- Backend honesty fixes on the same surface: an empty gate list can never
  read as ready (fail closed), `/api/live-readiness` reports the
  executor's own `orders_ready`/`order_blockers()` definition, an
  unreadable LIVE toggle reports "unreadable" instead of the misleading
  "not enabled", and the readiness panel renders its blockers summary +
  a fix action for the account gate. A second unreachable mode switcher
  with a weaker LIVE confirm (`ModeBadge`) is deleted.
- **No gate was weakened.** The verification gate explicitly asserts LIVE
  is still refused for an operator without a key/quiz/toggle.

### Added — reports one click away
- A 📄 Reports drawer in the header shortcut cluster (Ctrl+Shift+O, also
  in the command palette): browse all six cadences, read a report
  in-app, open it in a new tab, or open the reports folder in Explorer.
  The dashboard Reports card is unchanged (its browse list is now a
  shared component).

## [p49.3] — 2026-08-26 (P.95 — real-money readiness)



The operator asked to make sure everything is ready for real trading.
Three read-only audits (LIVE order path / edge evidence / operational
readiness) plus hands-on verification of every critical claim. The answer
had two halves, and both are recorded here honestly.

**The software had a stop-ship defect.** The LIVE order path deadlocked on
its own non-reentrant lock the first time an order cleared the gates —
reproduced against the real `PaperExecutor` — and because the release lives
in a `finally` that never ran, the lock leaked and wedged every later LIVE
submit. The tick that awaited it never returned, so `_run_exit_management`
stopped for the life of the process: **no max-hold sweep, no 15:55 EOD
flatten**, no exception to catch, every health indicator green. It could
not bite in PAPER or DEMO, which is why 2589 tests passed over it.

**The evidence does not support going live, and no amount of code changes
that.** All 12 strategies fail the project's own LIVE promotion gate. Every
real-bar backtest verdict on record is NO_EDGE or INSUFFICIENT_SAMPLE —
there has never been a single EDGE_DETECTED on real bars. This release
makes flipping the switch SAFE; it does not make it advisable.

### Fixed — real-money path (none of this could be deferred past connecting a key)
- **The LIVE submit deadlock.** `_ensure_live_day_locked()` split from the
  lock-acquiring `_ensure_live_day()`; BOTH in-lock call sites redirected
  (the second, immediately before the counter increment, survived only
  because the first had already run). A structural AST test now fails the
  build if the submit path ever calls the acquiring variant again.
- **A hung strategy no longer kills exit management.** The unbounded
  `asyncio.gather` over strategy ticks became `asyncio.wait` with a stall
  timeout. Stalled tasks are deliberately NOT cancelled — cancelling
  mid-submit can leave a real broker order with no book row — they are left
  running and skipped on later ticks, with a once-per-episode CRITICAL
  audit.
- **The trading loop finally has a liveness signal.** `heartbeat_repo.bump`
  had ~30 call sites and every one was in `lifespan.py`: every auxiliary
  loop was supervised and the loop that trades was not. `last_tick_at` plus
  an `engine_tick_fresh` wiring expectation (red in LIVE) takes detection
  of "the engine stopped trading" from never to under ten minutes.
- **The daily dollar-risk cap was priced on the wrong stop.** The bracket
  repair ran AFTER the gate, so a wrong-side stop showed the gate
  $0.05/share while the broker received $1.25 — a 25x understatement that
  compounded into the persisted counter. The repair is hoisted above the
  gate; the cap, the counter, the persisted row and the websocket broadcast
  now all carry the bracket the broker actually holds. (The
  degenerate-bracket check stays on the RAW plan — it detects a strategy bug
  that the repair would otherwise mask.)
- **A lock report could say "blocked" and list no blockers.** `unlocked`
  derived from `failed` while `order_blockers()` derived from `gates`, and
  the executor decided on the latter — so a DB error reading the LIVE toggle
  let orders through while the readiness panel rendered red. `orders_ready`
  now requires both sources to agree, and gate 1 fails closed.

### Fixed — operational
- A verified alert channel and engine-tick freshness are now wiring checks,
  inheriting the existing CRITICAL-audit and alert fan-out path.
- `DATA_FEED_DEGRADED` escalates to CRITICAL during a LIVE session (it stays
  WARN overnight and at weekends, where paging would be noise).
- Alert sends moved off the awaited path — a hung SMTP could add 35s to the
  very tick that runs the EOD flatten. Moving them broke the per-title rate
  limit on the first cut (duplicates raced a stamp the background task had
  not written yet); the slot is now reserved synchronously and released only
  on a visible failure, preserving the P.90 invariant that a failed send
  must not consume the budget. Both behaviours are pinned by tests.
- An unclean shutdown is now recorded and reported CRITICAL on the next
  boot. This matters because the ~2h keep-alive task relaunches after a
  crash with every LIVE gate still satisfied and resumes trading unattended.
- A failing backup no longer reports "alive": the heartbeat bump moved into
  the success branch, and failures audit CRITICAL once per episode.
- An expired kill flag is cleared at boot (an ACTIVE one never is).

### Fixed — honesty of shipped artifacts
- **`SHARE.md`**, the installed operator README, carried a per-strategy
  Sharpe table of invented ranges with no n, a projected annual return, a
  strategy that can never trade, and a claim that two strategies had
  "earned" the conviction gate — which is not an edge test. Rewritten to
  state what the record actually shows, quoting the API's own honesty note
  verbatim so the two cannot drift. Six tests pin the class of defect.
- **`config.py` shipped two personal Gmail addresses as the default report
  recipients** — and via the AlertSink fallback, as the default destination
  for CRITICAL alerts. Any recipient configuring SMTP silently emailed a
  stranger their trading results and their kill-switch alerts. Now empty.
- **`backend/scripts/start_live.sh` deleted** — it bound the trading API to
  `0.0.0.0` with no dashboard password, and armed the LIVE flag with
  `date -u` against a reader using local time.
- Settings and Help drawer copy corrected: Alerts are REQUIRED for LIVE (not
  "OPTIONAL"), SMTP credentials live in the drawer (not "env vars"), the
  daily-loss breaker's kill flag IS operator-clearable, and PromotionGate IS
  overridable with a typed confirm.
- `OPERATIONS.md`: the DB-restore procedure was wrong in both path and
  filename format; six references pointed at scripts that do not exist; the
  ramp table showed absolute caps that became equity-relative in P.91.

### Changed
- The trading day now has ONE definition (`et_today()`). The arm flag used
  machine-local dates while the LIVE counters used ET — identical in
  Mountain time, and broken for any machine whose local date rolls during
  the session.
- `tzdata` declared explicitly. It was transitive-only via pandas, in no
  manifest and no hiddenimports, while `ZoneInfo("America/New_York")` is
  evaluated at module import.
- The update-check no longer bakes the author's absolute path into every
  recipient's binary.

### The research round — four candidates, four NO_EDGE

The other half of "ready for real trading" is having something worth
trading. All four candidates pre-registered in `docs/RESEARCH_LOG.md` on
2026-07-21 were run ONCE on real daily bars with the parameters exactly
as registered. No parameter was tuned after seeing a result, no window
was shopped, no gate was touched.

| # | Candidate | n | Net Sharpe | DSR | Cost drag | Verdict |
|---|---|---|---|---|---|---|
| R-001 | Weekly index mean-reversion | 116 | 1.443 | 0.354 | 16.1% | NO_EDGE |
| R-002 | Quality large-cap monthly tilt | 338 | 3.572 | 0.9265 | 3.7% | NO_EDGE |
| R-003 | Sector-pair weekly relative value | 142 | 1.832 | 0.438 | 17.8% | NO_EDGE |
| R-004 | Volatility-managed SPY exposure | 3771* | 0.918 | 0.9209 | 0.63% | NO_EDGE |

*R-004's rows are sessions held (mark-to-market), not round-trips; its
realized turnover was 253 resizes / 16.9 per year.

Every candidate cleared the net-Sharpe floor. **All four failed on DSR** —
after the multiple-testing correction none is distinguishable from luck.
Two came close (0.9265, 0.9209) and are the strongest results this project
has recorded. "Close" is not the bar, and the bar does not move to
accommodate a result. Nothing was adopted; nothing joined the live roster.

The design bias worked and was still not enough. P.82's lesson was that
cost drag ate 60–320% of gross edge; these were built low-turnover on
purpose and friction duly collapsed (R-004 at 0.63% is the cheapest
instrument ever measured here). Cost is no longer the binding constraint —
statistical strength is. That redirects future candidates from "make it
cheaper" to "find a genuinely larger effect".

R-004 needed an instrument the bracket engine cannot express (a
continuously-held, resized, bracket-less position), so it runs through its
own direct replay — the same precedent as OVERNIGHT_DRIFT's close→open
path. That path emits one row per SESSION rather than per resize on
purpose: the results layer builds the daily-return series by grouping
trade P&L by date, so a row-per-resize ledger would book a multi-week
segment on a single date and annualize ~250 lumpy observations by √252 — an
inflated, meaningless Sharpe. The trade-off is documented in the research
log: `n_trades` counts sessions, `win_rate` is the share of up days.

### Fixed — the adversarial review of this diff

A refute-by-default review of the P.95 diff (four lenses, 32 agents,
two diverse skeptics per candidate) produced 14 candidates and **4
confirmed**. Every one was reproduced by hand before being changed.

- **CRITICAL — every `WIRING_GAP_CRITICAL` alert was silently swallowed.**
  `AlertSink._dispatch` splatted `**alert.fields` into a structlog call
  that already passed `severity=` and `title=`. A payload carrying its own
  `severity` key therefore supplied that keyword twice and raised
  `TypeError` — before the history append, before the tray toast, before
  the email. Wiring-gap payloads carry exactly such a key, so the
  off-dashboard alert for the one control built to detect a dead trading
  loop reached nobody. The audit row survived (the hook is suppressed
  inside `record`), which is precisely why it was invisible: it surfaced
  only as a generic `audit.alert_hook_err`. Reproduced live, then fixed by
  namespacing colliding keys (nothing dropped) and wrapping the log step so
  a future collision can never again take the notification path down.
- **HIGH — the tick-freshness check cried wolf every night.**
  `_stamp_tick` was reached only AFTER the paused / kill / outside-RTH
  early returns, so `last_tick_at` stopped advancing in states where the
  loop is perfectly alive. `engine_tick_fresh` then fired a CRITICAL "dead
  trading loop" nightly, all weekend, and — worst — about two minutes after
  the daily-loss breaker calls `pause()`, claiming exit management had
  stopped when P.90 A5 deliberately runs it ABOVE that gate. It also burned
  the per-title email budget a genuine red gap would need. Split into
  `last_loop_at` (loop liveness, stamped on every completed pass including
  idle ones) and `last_tick_at` (last pass that evaluated strategies, which
  the unclean-shutdown record uses). A genuinely hung tick still stamps
  neither, so the deadlock class is still caught.
- **HIGH — the in-flight guard evicted its own replacement.** The
  done-callback popped `_inflight_ticks[sid]` unconditionally. Callbacks
  are queued via `call_soon`, so a stalled task's callback can fire after a
  later tick installed a replacement — deleting the newer entry, letting
  the slot stack a task per tick again, and retracting the stall CRITICAL
  with a false `STRATEGY_TICK_RECOVERED`. Now pops only when the finished
  task is still the mapped one.
- **MEDIUM — `stop()` raced teardown.** A2 swapped `gather` for
  `ensure_future` + `wait`, which stopped propagating cancellation to the
  children, and nothing else touched `_inflight_ticks`. So `stop()`
  returned while a tick could still be inside `executor.submit`: on
  shutdown the write queue and DB then close under it (a real position with
  no book row — the exact orphan A2 exists to avoid), and on soft_restart
  the surviving task still holds the OLD LIVE executor, so a stalled submit
  could place a real order seconds after switching to PAPER/DEMO. `stop()`
  now drains, bounded, and deliberately does NOT cancel.

Two split findings (one of two skeptics) were hand-verified as real and
fixed as well:

- **HIGH — the daily-counter lock was held across an unbounded broker
  call.** A1 fixed the same-task deadlock; the cross-task leak survived.
  The held span covers `alpaca.submit_bracket`, which is
  `asyncio.to_thread(...submit_order)`, and alpaca-py passes no timeout to
  `requests`. A half-open socket blocks that thread indefinitely, the lock
  is never released, and every later LIVE submit parks forever on a bare
  `acquire()` — no exception, no audit, empty block reasons, dashboard
  green. A hung thread cannot be safely cancelled, so the fix bounds the
  WAIT: later submits now fail fast, loudly and fail-safe, with a CRITICAL
  `LIVE_COUNTER_LOCK_TIMEOUT`.
- **MEDIUM — a brand-new install reported a crash that never happened.** A
  fresh DB has no `clean_shutdown` key and the probe read a missing key as
  unclean, so the operator's introduction to the alert channel was a
  CRITICAL claim that trading may have resumed unattended, plus a
  permanently-open phantom incident. A never-booted install is now
  distinguished from a genuine crash.

Eight further candidates were refuted by both skeptics and deliberately
left alone.

### Fixed — a live defect found while building the research instrument

`YFinanceClient.daily()` returned **all-NaN closes for any single-symbol
fetch**. With `group_by="ticker"` yfinance returns MultiIndex columns even
for one ticker, but the parser used the raw frame whenever exactly one
symbol was requested, so every `row.get("Close")` missed its key. This was
live, not theoretical: `vix()` fetches `["^VIX"]` alone and was returning
`nan` in production — every comparison against NaN is False, so the regime
classifier was silently degraded — and the analytics SPY benchmark fetches
one symbol too. Verified against the live API before and after: `vix()`
`nan` → `15.45`. A bar that cannot be priced is now dropped rather than
emitted as a NaN that poisons every downstream consumer.

### Notes
- **Tier-3 edge-decay auto-disable still does not run**, and the comment
  claiming otherwise is corrected. It is not one dead link but three: the
  repo attribute is never assigned; the columns it reads do not exist and
  nothing writes them; and AUTO_DISABLE needs a `decay_first_flag` that is
  read but written nowhere, making the tier unreachable by construction. It
  would also be inert while every `backtest_sharpe` is None. The wiring
  check declares it as an acknowledged gap — that is the honest state.
  Building it belongs in a standalone, shadow-first change.
- Standing limitations, unchanged: in-process alerting cannot report its own
  death (a crash is detected on the NEXT boot); one machine holds the
  engine, the DB and the alerting, so a power loss during RTH leaves
  positions with only broker-side bracket legs; the binary is unsigned; and
  on the free plan signals are computed on IEX bars while fills happen on
  the real NBBO.

## [p49.2] — 2026-08-26 (P.94 — an optional instrument view, and reports that show what was already being computed)

The operator approved the five instrument-cluster design worlds from the
P.93 preview and asked for all of them, with the app defaulting to the
current design and the instrument view as an option — plus a reassessment
of the reports to maximise information and add graphs, and a regeneration
of every historical report file.

### Added
- **An optional instrument view of the whole dashboard, in five worlds.**
  Swiss light, Night cockpit, Phosphor, Print ledger, Soft daylight,
  chosen from a header picker. Ten headline surfaces are drawn as real
  instruments — the P&L core (one dominant signed numeral with the equity
  trace inside it), a 270-degree daily-loss arc with its tier zones on the
  frame and a damped needle, PDT slots, an equity tape (moving scale past
  a fixed pointer, value inside the pointer, trend vector that VANISHES
  when it cannot be computed), the session as a track with decisions
  plotted on it, positions as chips on a P&L axis, the strategies as a
  breaker board, and an annunciator panel. Every instrument keeps its
  classic list/table one click away, and all 18 dashboard sections render
  in the instrument shell, so nothing is reachable in one view and not the
  other.
- **First readers for three live-but-unconsumed endpoints**:
  `/api/incidents`, `/api/alerts` and `/api/strategies/{id}/conviction-history`
  had been shipped and wired with no frontend consumer at all.
- **Nine report chart primitives** — signed daily bars, dated line,
  histogram, underwater/drawdown, dual-line overlay, waterfall, heatmap,
  correlation matrix and grouped bars — all inline, self-contained SVG
  under the existing no-`xmlns`/no-external-asset contract.
- **Report sections built from data the pipeline already computed and
  discarded**: day-by-day realized P&L plus the cumulative curve (from the
  gap-filled `daily_series` that was built on every report and drawn
  nowhere), a gross-to-net cost and edge waterfall, drawdown from peak,
  a hold-time histogram, strategy correlation with the most-correlated
  pair named in words, the significance tests (Wilcoxon, Ljung-Box,
  Jarque-Bera, CAPM alpha p-value) that `build_report` computed and the
  flattening step dropped, and **"what broke this period"** from the
  incident ledger and the risk-breach table — neither of which any report
  had ever read, despite `risk_breaches_repo`'s own docstring claiming the
  daily report queried it.
- **A print-first report stylesheet**: serif display, mono tabular
  numerals, hairline rules, and real `@media print` page-break control so
  a section never splits mid-table.
- `--equity-mode` on `scripts/regenerate_report_files.py`.

### Changed
- **All 73 existing report files regenerated** in the new format. The
  originals were copied to a timestamped `TRA Trading Reports BACKUP …`
  folder first, and the live database was snapshotted through SQLite's
  online-backup API rather than a file copy — the app was running with a
  3.6 MB write-ahead log that a plain copy would have silently missed.
  Monthly reports roughly doubled in size (11 charts each).
- The dashboard's WebSocket dedupe, invalidation map and toast bridge were
  extracted from `Dashboard.tsx` into `useDashboardWiring` so both shells
  share one copy instead of drifting.

### Fixed
- **Report equity curves were read without scoping to a mode.** One SQLite
  file serves DEMO, PAPER and LIVE; `EquityCurveRepo.list_recent` grew a
  `mode` parameter precisely to stop those series being concatenated, and
  reports were the last caller still reading unscoped — so a PAPER→LIVE
  switch could draw a profit that never happened. Regenerated reports may
  legitimately differ from the originals for this reason.
- **The `EQUITY` WebSocket frame invalidated `["equity"]` while
  `useEquityCurve` keys on `["equity-curve"]`**, so the equity chart never
  refreshed from the socket and only ever updated on its own 60s poll.
- `open_positions` is finally passed to `build_deep_sections`: it had been
  accepted, stored and rendered since P.85 with no production caller
  supplying it.
- `scripts/regenerate_report_files.py` no longer swallows deep-section
  failures — it previously printed `WROTE` and counted success even when a
  report had lost every one of its new sections.

### Review fixes (adversarial diff review, applied before this build)
A refute-by-default review of the P.94 diff (5 lenses, 46 agents) raised 41
candidates and confirmed 25. The load-bearing ones, all fixed here:
- **Every scheduled report was silently losing its ENTIRE deep payload.**
  `scheduler_runner` called a helper that was never defined; the NameError
  was swallowed by a bare `suppress(Exception)` around the whole deep
  block, so the shipping app wrote reports with no equity curve, no
  attribution, no risk section and no narrative — while the heartbeat and
  the audit row still reported success. The regenerate script does not use
  that call site, which is why the 73 regenerated files looked correct.
  The helper now exists, and a failed deep block is LOUD (logged + on the
  tick's error summary) instead of silent.
- **The two new operational sections were structurally dead in the app.**
  `ReportTickDeps` is a `slots=True` dataclass with no `incident_repo` /
  `risk_breaches_repo` fields, so the `getattr(deps, …, None)` that fed
  them returned None forever. Both are now declared and wired.
- **The daily-loss gauge under-read by 100×.** `loss_pct` is a signed
  FRACTION (-0.05 = -5%); the instrument read it as a percent. A real -5%
  day — positions being liquidated — pinned the needle at zero, printed
  "−0.05%", and reported every tier including KILL as "clear". The gauge
  also gained the enforced KILL_24H tier at -7%, which its ladder omitted.
- **A loss displayed as a gain.** The account total was rendered through a
  helper that formats the absolute value, so it never carried its sign.
- **The session track was empty for any non-ET operator.** Marks were
  positioned with the operator's LOCAL clock against a fixed 9:30–16:00 ET
  axis, so a Mountain-time session (07:30–14:00 local) fell entirely
  before the axis began. Position is now measured in ET; timestamps still
  print local. The track also carried multi-day audit history on a
  single-session axis — it is now scoped to today.
- **Strategy correlation was manufactured from non-trading days.** Every
  strategy was zero-filled across the union of all trading days before
  correlating, which defeated the sample gate and built rho out of (0, 0)
  pairs for strategies whose activity never overlapped. Pairs are now
  correlated over the intersection of their real trading days, and the
  overlap sample is printed beside the rho.
- **Absent health data painted a full green all-clear.** The annunciator
  strip defaulted every field optimistic, so a health query that had not
  landed showed a green lamp, "SYSTEM GREEN", "DATA LIVE", "BREAKER OK".
  Missing data now reads UNKNOWN — the ladder this strip exists to
  implement.
- The "6-second trend" vector was measured off the damped ANIMATION value,
  not the account data — it was reading its own easing curve. It now
  samples the account value at a real cadence over a real horizon.
- The risk-breach "When" column was blank on every row (the model field is
  `breach_ts`, not `ts`); the drawdown chart could be built from a series
  that spliced ~$92k account equity with ~$500 combined P&L (the P.69 bug
  class, which turns into a ~99% "drawdown" that never happened); the
  EQUITY websocket frame invalidated a query key no hook uses; the PDT
  slots drew free day-trade slots when the broker's own flag had forced
  headroom to zero; and the day-count prose called gap-filled calendar
  days "trading days".

All 73 report files were regenerated again after these fixes.

### Notes
- Classic is byte-identical. The world token blocks are keyed on
  `[data-world]`, which is only ever set while the instrument shell is
  active, and they also declare the nine variables the app references but
  `tokens.css` never defined (`--bg-app` alone has 49 uses). Declaring
  those globally would have changed the default design, so each world
  declares them for itself; a test pins that classic never receives the
  attribute.
- An hour-by-weekday heatmap was built and then removed: only the two
  marginals are attributed, not the cross product, so it collapsed to a
  single row — a coloured copy of a table the report already had.
- Pre-existing and NOT fixed here: `frontend/public/fonts/` contains only
  a README, so the two declared `@font-face` rules 404 on every boot and
  the app renders in fallback. The instrument worlds therefore use system
  font stacks only.

## [p49.1] — 2026-08-20 (P.92 — the app checks its own wiring and remembers its own failures)

The operator shared two articles about AI trading platforms and asked what
was worth taking — for the APP itself, not the strategies. Two ideas fit:
"a chief of staff checks every handoff" and "a critic reads the journal;
negative results are the most undervalued asset". Both map directly onto
this codebase's most recurring bug class: safety controls constructed but
never wired, or wired at boot and silently dropped by a runtime restart
(the P.61 / P.68 / P.79 / P.91 lineage).

### Added
- **Wiring self-check.** A declared registry of every safety-critical
  handoff (conviction gate, drawdown throttle, lifecycle manager, emit
  watchdog, the executor's shared live lock/limits/margin monitor, kill
  switch, reconciler-by-mode, breaker, adaptive learner, live ramp, alert
  hook) verified by IDENTITY at the end of boot, after every soft restart,
  and every 10 minutes. Dead controls turn the health badge amber (red for
  a real-money control in LIVE), emit a `WIRING_GAP` /
  `WIRING_GAP_CRITICAL` audit row once per process, and show in the badge
  popover. Two known, deliberately-deferred gaps (`track_record_repo`,
  `strategy_repo` — never assigned anywhere, documented since P.83/P.91)
  are listed as ACKNOWLEDGED rather than hidden or silently "fixed". The
  checker never fabricates OK: before its first run the status is
  "unknown", and an evaluator error reports as unknown, never green. The
  soft-restart parity test now asserts ZERO unacknowledged gaps after a
  real boot + restart — the entire historical re-wiring bug class is
  pinned in CI from here on.
- **Incident memory.** A persistent `incidents` table (migration 0024):
  every critical audit event upserts a row keyed by fingerprint (action +
  stable ids), so recurrence accumulates as a count instead of every boot
  starting amnesiac. Recovery events auto-resolve their pair
  (broker-read recovered, feed recovered); resolving by hand takes a note
  and is audited; recurrence after a resolution REOPENS the row. Open
  count on the health badge; list/resolve via `/api/incidents`. The
  ingest is CHAINED into the existing critical-alert fan-out with a
  pinned guarantee: a broken ledger can never mute an alert.
- **Self-repair tickets.** When the same incident fingerprint recurs
  (3x within 14 days, env-tunable), the app drafts ONE deterministic
  repair ticket: the implicated module, the occurrence timeline, the
  payload's own failure reasons, and a suggested next step. Fully useful
  with no Anthropic key. Nothing is ever auto-applied — patches stay in
  the existing human-approved support-agent flow, and the optional LLM
  draft endpoint is operator-triggered (honest 503 keyless).

### Diff review — six fixes applied to the day-old code before the build
A 3-finder / 2-lens adversarial review of the P.92 diff confirmed three
defects (one reproduced by executing the module) and surfaced a real tail:
- **The gap announce-once dedupe muted the CRITICAL alert exactly on the
  switch to LIVE** (keyed on the gap key alone, so amber-in-PAPER consumed
  the announcement red-in-LIVE needed). Now keyed on (key, severity), only
  a SUCCESSFUL audit write consumes it, and a healed-then-recurring gap
  re-announces.
- **An operator ticket dismissal racing the generator was silently
  reverted to OPEN** (whole-dict read-modify-write) — one lock now
  serializes every tickets writer.
- **The 10-minute check could evaluate the half-rebuilt state mid
  soft-restart** and record false gaps; a restart-in-progress flag makes
  the loop skip that window while the restart's own final check forces
  through on the fully re-wired state.
- Plus: the DATA_FEED recovery pairing was dead (degraded incidents were
  never created — now ingested as WARN); the badge's open count refreshes
  on resolve/auto-resolve instead of the next tick; concurrent first
  occurrences of one fingerprint both land; the ops loop heartbeats at
  boot and its setup can no longer silently kill the recurring loop.

### Notes
- The articles' flashiest idea — a strategy that "rewrites its own code
  and re-tests until the curve turns green" — was evaluated and REFUSED:
  iterate-until-green is institutionalized overfitting, the exact failure
  mode the DSR gate exists to punish.
- During development one `alembic upgrade head` ran against the live DB
  before isolation was applied: it added the empty `incidents` table and
  the 0024 stamp. Purely additive, zero rows, no effect on the running
  p49.0; installing p49.1 adopts it exactly.

## [p49.0] — 2026-08-18 (P.91 — ready to connect a real account)

The operator asked for the app to be ready for connecting a real Alpaca
account, and chose a STAGED posture: make the connect-your-own-key flow
bulletproof (paper first), and build genuine LIVE readiness behind gates
that actually hold. The account will be a MARGIN account under $25,000, so
the PDT rule applies. Day one in LIVE is **connect only** — the account
connects, the book reconciles, the dashboard reads real equity, and EVERY
strategy stays OFF until the operator enables it individually.

Three read-only explorations found the LIVE story was far weaker than the
plan history implied. Everything below fixes something that was wrong or
missing, not a new feature dressed as one.

### The venue can no longer be wrong
- **LIVE keys live in their own credential slot.** Before, paper-vs-live was
  decided ONLY by a stored `alpaca_paper` string, never by the mode — so
  `mode=LIVE` with the default flag sent "real-money"-labelled orders to the
  paper API, and `mode=PAPER` with the flag off sent REAL orders through the
  paper code path (paper ceilings, every strategy enabled, trades tagged
  "PAPER"). The venue is now derived from the MODE plus which slot holds a
  key. The built-in shared key is paper-only and can never trade LIVE.
- **Existing installs migrate on boot.** A raw `alpaca_paper=false` with a
  paper-slot key MOVES that key into the gated LIVE slot and audits
  `CREDENTIAL_SLOT_MIGRATED` — whoever had that setting was sending real
  orders through the paper path, and this makes them safe on first boot.
- **"Test connection" tests the SAVED key**, per venue, against the real
  host, with an explicit VENUE_MISMATCH answer and a plain-English fix. It
  can no longer false-green in DEMO or test the running client instead.

### The six-gate lock is real now
- It was DEAD: the mode endpoint read a `state.live_trading_lock` nothing
  ever set, and called an async method as if it were sync. There is now ONE
  evaluator, consulted in three places: `GET /api/mode` (advisory),
  `POST /api/mode/live` (five gates must pass to CONNECT), and **every LIVE
  order** (all six, cached at most 30 seconds). Any evaluation error fails
  CLOSED — no order.
- Gate 2 is no longer a CLI flag that never existed; it is "a LIVE key is
  saved and verified against the real-money host". Gate 6 (account usable)
  was never wired and now is. Arming for today, the quiz and the
  LIVE-trading toggle are all in-app (typed confirm to enable) and audited,
  and the flag files moved out of the process working directory into the
  user data dir — the packaged app and the onboarding endpoint used to read
  different files.

### Limits, PDT, and what LIVE will not do
- **LIVE ceilings are equity-relative and actually injected.** They were
  absolute dollars tuned for a $100k paper account ($5k on a sub-$25k real
  account is 20%+ of equity) AND the executor was constructed without them
  at both sites, so the configured object was inert. Now 5% max position,
  1% max daily risk, 3 concurrent, 10 trades/day — editable in
  Settings → LIVE risk caps, persisted and audited.
- **PDT headroom is enforced.** Nothing counted day trades before. On a
  sub-$25k margin account the bot uses the broker's own count (falling back
  to its own closed round trips as a FLOOR), adds the round trips it has
  already committed to today, and refuses an intraday entry once the
  3-per-5-business-days headroom is gone. Multi-day entries are exempt.
- **LIVE is long-only** and **options routing is refused in every mode.**
  EARNINGS_SHORT_VOL built option legs the platform cannot route and would
  have submitted a NAKED EQUITY SHORT through an earnings print; PAIRS'
  unhedged short leg is likewise stood down in LIVE.
- Per-trade risk starts at 0.25% of equity and widens over four weeks only
  if no breaker fires — the ramp had zero consumers before.

### Enabling a strategy in LIVE
- The PromotionGate was fed hardcoded nulls, so in LIVE every scored
  strategy was disabled at boot — but `POST /enable` had no mode check, no
  gate re-evaluation, and its override was replayed blindly at every boot.
  One click was full-size real-money trading with no edge gate.
- Enabling now runs the gate on REAL paper data (30 days, 30 trades,
  realized Sharpe >= 0.5x its backtest, backtest >= 0.5), refuses
  structurally (shorting / options), requires a verified alert channel, and
  needs an explicit confirm — an override needs the typed strategy id and
  emits a CRITICAL audit. The boot replay re-runs the same gate instead of
  trusting the stored flag. **This gate is a PAPER-CONSISTENCY check, not a
  claim of edge. Nothing in this app has cleared the DSR >= 0.95 bar.**

### Connecting YOUR account without absorbing your history
- The reconciler used to ingest the operator's entire manual 7-day order
  history as bot trades. It now carries an ingest watermark (reset when the
  venue or key changes) and labels foreign activity honestly.
- The account P/L baseline is mode-keyed and seeded from the real account
  (a $10k real account used to read -$90k against the $100k default), and a
  failed broker read no longer freezes a guess in place.
- The kill switch cancels by EVIDENCE — this instance's order id, the
  executor's registered bracket legs, or a legacy TRA id on a symbol we hold
  — so it never cancels your manual resting order, and it can no longer
  report success while a protective leg blocks the flatten.

### Seeing it
- **Settings -> Go LIVE** (Ctrl-K -> "Live readiness") is one surface showing
  every gate, why it is failing, the action that fixes it, the broker
  account, the limits in dollars, PDT headroom, and each strategy's verdict
  with its `n`. It never renders readiness it could not prove: a block the
  backend could not read shows "unknown" with the reason, never a number.
- Report-email recipients are editable (they were two hardcoded addresses
  with no writer anywhere in the app).
- LIVE now gets the same market data as PAPER — the websocket subscription
  had been running past the free-plan cap in LIVE.

### Second-pass review — eight more, most of them in the first pass's own fixes

A second adversarial pass was pointed at the code written AFTER the main
review (the least-reviewed code in the build). It found that several of the
first pass's fixes were incomplete or actively wrong.

- **CRITICAL — a kill during a database outage reported an all-clear.** The
  own-book read returns an empty list when it FAILS, indistinguishable from a
  genuinely empty book, so the kill cancelled nothing, closed nothing, and
  answered `complete: true, positions_closed: 0` with no caveat — while every
  real position was still open at the broker, during exactly the outage that
  makes an operator hit KILL. The read failure is now tracked and the verdict
  becomes "unknown".
- **CRITICAL — the new daily-cap restore had a race that removed the caps.**
  Strategy ticks run under `asyncio.gather`, so proposals interleave. The
  restore marked itself "loaded" BEFORE its database read, so a proposal
  arriving mid-restore evaluated the daily trade and $-risk ceilings against
  zero. On the first tick after a restart the caps were simply absent. A
  reviewer reproduced this by running the real class. Fixed with a lock, and
  the flag is now set after the read.
- **The same caps could be exceeded by concurrent orders.** The gate read the
  counters and the increment happened a broker round-trip later, so two
  proposals could both pass at 9 with a cap of 10. The whole check-to-increment
  span now holds one lock.
- **A stand-down whose record failed to save was reported as HTTP 404
  "strategy not found".** Two untrue statements at once: the strategy exists,
  and it WAS disabled. Introduced by the first pass, which collapsed "unknown
  strategy" and "persist failed" into one boolean.
- **The PDT fix made the count WEAKER on early-close days.** Reading the real
  close made this agree with the order-type chooser — but the two ask
  different questions, and the end-of-day pass flattens intraday positions at
  the real close regardless of horizon, so rows that DO become day trades were
  dropped. Reverted to a 16:00 floor, the conservative direction.
- **An arming whose record failed to save reported a bare success** (the
  mirror of the stand-down defect), and **the revocation audit claimed it
  stood nothing down** when it had. Both now report what actually happened,
  and the dashboard shows it instead of discarding the response.
- **Re-pressing KILL reported a clean kill.** A second press returns
  immediately without re-attempting the flatten; those zeros meant "nothing
  done now", not "nothing left to do".
- **The build left a stamped version file in the source tree.** It told the
  reader to restore it with git, but this project has no git history — so
  every build dirtied the tree, a later dev run reported the release version,
  and the test suite went red afterwards looking like a code regression. The
  build now restores it itself, including after a failed build.

Also confirmed and deliberately NOT changed in this release: the strategy
lifecycle manager's edge-decay tier has never run, because the repository it
needs is never attached. That is a pre-existing dormant path, and switching on
a never-validated automatic disable at a release gate is its own risk. It is
recorded for a change that can be validated on its own.

### Release-gate review — seven further defects found and fixed pre-build

A refute-by-default adversarial review of the whole P.91 diff (49 agents
across five finder dimensions, each candidate re-verified in code by hand
before any change) found the cluster below. All seven are cases where the
app told the operator something untrue about REAL money, or let a
real-money control quietly lapse.

- **CRITICAL — a fabricated drawdown could fire the kill switch.** One
  SQLite file serves DEMO, PAPER and LIVE, and the drawdown throttle read
  the equity series UNSCOPED. Weeks of PAPER at ~$100k followed by a real
  $10k LIVE account computed a ~90% drawdown that never happened — which in
  LIVE reaches the tier that flattens real positions, with a CRITICAL audit
  row reporting a −$90,000 loss. The same unscoped read drew a ~$90,000
  profit on the account equity curve. Both now read one account.
- **CRITICAL — the equity writer stamped the CURRENT mode but read a
  broker captured at boot,** so after a runtime mode switch it wrote rows
  labelled LIVE holding PAPER equity, poisoning the series the fix above
  depends on.
- **A partial flatten reported "complete".** The kill switch counted
  SUBMITTED closes, so 1-of-3 positions closed still answered as a clean
  kill. It now reports how many closes it could not CONFIRM at the broker,
  and says so plainly when it could not verify at all.
- **The LIVE daily caps reset to zero on a restart.** `max_trades_per_day`
  and the daily $-risk ceiling lived only in memory: a crash, a Windows
  update or a quit-and-relaunch mid-session handed the account a fresh set
  of caps (a 10-trade day could become 20). They are now DB-backed, keyed
  by the ET date they belong to.
- **A safety stand-down could report success without persisting.** The
  write swallowed its exceptions, so a stand-down whose persist failed
  still answered True while the stored arming record said `enabled: True` —
  and the next boot replayed it and re-armed real money. The failure is now
  surfaced, logged and audited.
- **The "LIVE risk caps" panel priced its dollars off the PAPER account.**
  In PAPER it rendered "At $100,000 equity: max position $5,000" under a
  label promising live numbers. It now refuses to attribute equity unless
  the wired client is a live-venue client.
- **Two PDT counting defects.** The own-book fallback window walked
  calendar weekdays, so a market holiday inside it shortened the window
  below FINRA's five trading days and dropped a day trade that still
  counted — more headroom than the account has. And the pending-day-trade
  count hardcoded 16:00 while the TIF chooser used the broker's real close,
  so on an early-close day the two gates disagreed about the same row.
- Plus: a dashboard-only LIVE boot (the documented day-1 connect-only
  state) left the emit-storm watchdog and the lifecycle manager unbuilt,
  and a later soft-restart only ever re-POINTED them — so those controls
  were absent for the rest of the process. Both are now constructed if boot
  could not. And the readiness panel now renders the kill flag's tier and
  reason, which the frontend type had been dropping.


## [p48.3] — 2026-08-14 (P.90 — behavioral overhaul: multi-day holds, GTC brackets, own-book scoping, restart persistence, alerting, version identity)

Supersedes the UNINSTALLED p48.2 (same lineage + this phase). A full
behavioral audit ("what the bot DOES vs what we want") of the code + the
operator's live DB surfaced ~45 findings; the operator approved fixing
everything (Tier A+B+C) in one release with four locked decisions:
multi-day holds restored (capped 7 calendar days), GTC brackets + a
15:55-ET EOD flatten for intraday strategies, shared-paper-account safety
via CODE SCOPING (breaker/kill/close/equity read this install's OWN book
only), and one consolidated ship.

### The headline behavior changes
- **Strategies now hold for their DESIGNED horizons.** The sizer no
  longer replaces every strategy's `max_hold_seconds` with a 90–140-min
  price-tier guardrail, and no longer overwrites designed stops/targets
  with 5-min-ATR intraday levels: strategy intent threads through
  `SizerInputs`, tier guardrails apply to INTRADAY plans only, and a
  platform cap of 7 CALENDAR days (~5 trading days) clamps the top.
  Honest consequence: CROSS_ASSET_DUAL_MOM's 35-day rotation is
  deliberately truncated to the cap; TURN_OF_MONTH (7d) sits at the
  boundary; RSI2 (3d) / IBS (2d) unaffected.
- **Positions that survive the close are no longer naked.** Multi-day
  plans submit GTC bracket legs (they survive nights/weekends); intraday
  strategies are force-flattened at 15:55 ET keyed off Alpaca's real
  market clock (hardcoded wallclock fallback); still-unfilled GTC
  entries are cancelled at EOD; the max-hold sweep runs even while
  paused/killed (pause blocks ENTRIES only).
- **The shared paper account can no longer trip this install's
  controls.** The DailyLossBreaker's unrealized numerator counts only
  positions with an OPEN row in THIS install's book (June-24 class:
  foreign −$9.2k can never fire KILL_7D again); the kill switch closes
  own rows per-symbol WITH qty (never account-wide `close_all`);
  drawdown/sizing equity is own-book scoped.
- **Kill/pause now survive a restart.** Engine state is restored at
  boot, the PAPER auto-kill-clear is retired, and one breaker eval runs
  immediately at boot (the 2h keep-alive relaunch can no longer resurrect
  a killed bot inside a protection gap).

### Also in this release (per audit tier)
- PAPER position ceilings (10% of equity per position, max 5 concurrent,
  1.0x exposure); ET-session day-math (per-day unrealized DELTA, not
  lifetime, charged to the daily budget); partial entry fills book real
  filled qty (zero-fill → NEVER_FILLED).
- Executor order-map rehydrated at boot; exit-price resolution
  restricted to own tra-stamped orders; `fanout_close` wired from all 3
  close sites (PAIRS loser-kill + the adaptive learner finally receive
  closes); zombie CANCELED/RECONCILED states managed; boot-delay loops
  persist watermarks; keep-alive port check runs BEFORE data bootstrap.
- Feed watchdog (real-bar age, RTH-gated) + a health rollup that goes
  red on engine-down/critical-events and amber on degraded feed/all
  locked/stale conviction eval; critical audit actions fan out to EMAIL
  (30-min per-title rate limit) + tray toast via the audit-log choke
  point — the SAME classifier drives the badge and the alerts;
  `/api/alerts` serves real alert history; RECONCILER_DEGRADED after 10
  consecutive broker-read failures.
- Conviction: demote band closed (Sharpe floor 0.05→0.09), probation
  0.25x sizing for proven-but-bar-unmet records (n<12), evidence
  filtered to PAPER/LIVE fills, estimated-mark (`_EST`) closes excluded
  from evidence (the breaker deliberately still counts them —
  fail-safe), retired ids pruned from persisted state.
- Ops: DB backups via `VACUUM INTO` (WAL-complete — old copies missed
  ~half the state), log retention 5→30 backups (600MB cap), version
  identity baked at build (`app_version` on health + an update-available
  header chip), reconciler order window widened (7d / 500).
- Entry gates wired in `_handle_proposal` (PAPER/LIVE): per-symbol
  5-min cooldown, max-5 concurrency, bracket sanity — honest inputs
  only (sector/earnings/spread/correlation stay neutral where no honest
  data source exists, each documented).
- Reports: email failures + catch-up truncation audited + surfaced on
  the Reports card; equity sections annotate >4h data gaps.
- Cosmetics: validation-book P/L labeled "since <cutover date>";
  external (RECONCILED) rows filterable in the trade log; stale roster
  copy corrected.

### Ship-gate adversarial review (13 further fixes applied pre-build)
A 6-dimension refute-by-default multi-agent review of the whole P.90
diff (each top finding independently re-verified by a skeptic agent)
confirmed 10 defects; 3 more flagged-unverified items were
hand-adjudicated real. All 13 fixed + regression-pinned before this
build:
- Cost-vs-edge gate read the raw (None) target price for ATR-relative
  brackets — the target distance equaled the FULL SHARE PRICE,
  inflating expected edge ~40-100x and making the friction filter
  decorative for the momentum/calendar class. Now derives from the ATR
  target (1R conservative fallback).
- The fixed-qty sizing path (EARNINGS_SHORT_VOL's option contracts)
  bypassed every de-risk multiplier (sleeve/micro-throttle/probation);
  now scaled down like everything else (0 contracts → trade rejected).
- Breaker own-book scoping pro-rates a SHARED symbol's aggregate
  unrealized P/L by our qty — a foreign install holding the same name
  can no longer leak its losses into our daily-loss ladder.
- The kill switch verifies its qty-scoped closes by ORDER STATUS
  instead of residual position qty — a foreign install's shares on a
  shared symbol can no longer trigger re-sells of stock we don't own.
- Close-day double-charge: a multi-day position's close now charges
  only TODAY's move to the daily ladder (prior sessions already
  charged their unrealized deltas) — a 3-day loser can no longer
  falsely FLATTEN the book on a mild day.
- The B10 entry gates crashed (silently fail-open) on ATR-only
  brackets and double-counted same-tick entries against the
  concurrency cap; the cooldown no longer stamps on the error path.
- The day-vs-GTC TIF chooser consults the broker clock's REAL next
  close — early-close days (13:00 ET) no longer strand day-TIF legs.
- The reconciler persists liquidation order ids across restarts (own
  kill-switch close fills stay provable — no more quote-mid booked
  over a real fill after a restart) and its DEGRADED alert now fires
  when list_positions (not just list_orders) is the failing read.
- A failed daily report no longer re-generates + re-emails every
  NEWER day each 60s tick; a failed alert email no longer consumes
  the 30-min rate-limit slot; the probation multiplier is clamped
  to [0,1]; the EOD cancel path re-checks for a race-winning fill
  before stamping NEVER_FILLED.

### Operator notes at install
- The QQQ position (past its truncated horizon) will be closed by the
  sweep on first boot.
- SMALL_CAP_RUNNER is expected to LOCK at the next conviction eval on
  its post-repair record.
- The first conviction eval prunes retired ids from persisted state.

## [p48.2] — 2026-08-13 (P.89 — phantom-close fix + restart-proof max-hold + per-system attribution)

Live incident: the operator woke to −$2,285 "before the open". Diagnosis:
rows 148 (CLSK) + 152 (LUNR) were marked CLOSED/MAX_HOLD with estimated
pnl, but the broker order history shows NO sell was ever placed — the
positions sat live and unmanaged for 9–14 days (day-TIF bracket legs
long expired) and LUNR gapped −13.9% overnight (−$2,483 on 1,055 sh).
Operator-authorized: both flattened (CLSK 630 @ $12.16 = −$1,486.80
real; LUNR 1,055 @ $14.871 = +$1,037.18 real) and rows 148/152 repaired
to broker truth via the new script (`MAX_HOLD_REPAIRED`).

### Fixed
- **Phantom close** — `paper.close()` swallowed a failed
  `close_position` (classic cause: Alpaca 40310000 "insufficient qty
  available" while bracket child legs held the shares) and persisted
  CLOSED with an estimated mark anyway. Now: cancel THIS trade's own
  orders (new `AlpacaClient.cancel_order(id)`) and retry once; if the
  broker still refuses, the row STAYS OPEN, `close()` returns False,
  and the caller audits `TRADE_CLOSE_FAILED` (red row in Live
  Decisions). A CLOSED row without a broker order can no longer exist
  going forward.
- **Restart-proof max-hold** — enforcement iterated in-memory
  `slot.open_trade_ids`, wiped by every keep-alive relaunch: a QQQ
  trade sat 3 days past its 2h20m horizon unenforced. New per-tick
  `_sweep_max_hold_from_db()` covers EVERY DB-open trade.
- **Orphan re-adoption (reconciler Direction 3)** — a broker-held
  position behind a CLOSED book row (our own entry order, exact qty,
  no filled sell after entry) is re-opened (`RECONCILED_ORPHAN_READOPTED`)
  so the sweep resumes managing + retrying the close. A later sell or
  a qty mismatch means possible foreign activity → hands off.

### Added
- **Per-system order attribution** — every order now carries
  `client_order_id = tra-<instance8>-<hex>` (P.43 federation identity);
  the reconciler parses origins on external fills
  (`origin_system: "TRA-ab12cd34"` / "TRA install (unlabeled,
  pre-p48.2)" / "non-TRA / manual") into the audit payload + an
  `origin:` signal tag on RECONCILED rows; DecisionFeed shows
  "placed by TRA-…" on external activity.
- `scripts/repair_orphan_closes.py` — repairs CLOSED rows against
  broker truth (matches real top-level sell fills after entry;
  dry-run default, `--confirm` writes). Run authorized on the live
  DB: 2 rows repaired, bracket-leg exits correctly left alone.
- 11 tests in `tests/unit/test_p89_phantom_close.py` (fail-loud ×3,
  sweep ×3, re-adoption ×3, attribution ×2).

## [p48.1] — 2026-08-10 (P.88 — old reports regenerated + in-app report browser)

Operator: "make sure even the old reports are updated. Please also add
a spot in the sidebar for reports."

### Added
- `scripts/regenerate_report_files.py` — regenerates EXISTING report
  HTML files in place through the current pipeline (local-time labels,
  P.85 deep sections, deterministic narrative). Enumerates
  `{cadence}_{label}.html`, maps each label back to an anchor date,
  verifies the bounds functions reproduce the label (never overwrites
  the wrong period), and renders against a snapshot DB. Dry-run by
  default; `--confirm` writes. Ran operator-authorized against the
  real Desktop folder: **61/61 regenerated, 0 failed** — every file
  now self-contained with "Account equity (local time)" labels and
  zero "times ET" remnants.
- `GET /api/reports/files` — full per-cadence listing of every
  generated report file (newest label first).
- `GET /api/reports/files/{cadence}/{filename}` — serves one report's
  self-contained HTML for in-app viewing. Path-safe: cadence
  allowlist, strict `<cadence>_<label>.html` filename shape, resolved
  path pinned inside the reports root.
- ReportsCard "📄 Browse reports": expandable per-cadence list of all
  reports, each opening in a new tab — the dashboard sidebar's
  "Reports" entry now lands on a full report browser, not just a
  folder pointer.

## [p48.0] — 2026-08-10 (P.87 — local-PC-time listings + per-row out-of-hours notes)

Operator: "make sure all trades are listed on the local PC's time. Also
make sure if anything is done out of hours there is a further
description as to why." Reverses P.86's ET display convention (kept for
one release) in favor of the machine's local timezone, and adds a
visible per-row explanation on any out-of-hours stamp.

### Changed
- Frontend `fmtTimeET`/`fmtDateTimeET` replaced by `fmtTimeLocal`/
  `fmtDateTimeLocal` — Intl formatters with no `timeZone` override, so
  every trade table, the live decisions feed, trade-detail audit rows,
  and the learning card render in the PC's local time (zone label
  shown where space allows). Legacy bare-naive ISO still parses as UTC.
- TodayTrades header `TIME (ET)` → `TIME (local)`; all "US market time
  (ET)" tooltips reworded to local-time wording.
- Report equity-curve axis labels convert naive-UTC snapshots via
  system-local `astimezone()`; axis labeled "Account equity (local
  time)". The by-hour/by-weekday attribution sections REMAIN ET-labeled
  — those buckets are computed in market time and saying otherwise
  would be dishonest.
- Glossary "market hours", Learn (RTH passage + glossary entry), and
  the Help drawer FAQ now explain that timestamps are local while
  market hours stay 9:30–16:00 ET.

### Added
- `isOutsideMarketHours(iso)` — ET-anchored weekday 9:30–16:00 probe
  (the market property stays ET no matter what the display shows).
- `outOfHoursNote(iso, reason)` — per-row plain-English explanation:
  MAX_HOLD/EOD → time-limit bookkeeping settling on the next engine
  tick; RECON/REPAIR/BACKFILL → broker-record sync stamp; anything
  else → generic bookkeeping note.
- Amber "AH" marker on TodayTrades + TradeLogTable time cells whenever
  the entry OR exit is stamped outside market hours (exit checked
  first — it's the usual culprit), with the note as its tooltip.

## [p47.9] — 2026-08-10 (P.86 — ET timestamps + baseline RTH entry gate)

Operator: "a lot of the trades seem to occur outside of trading hours."
DB evidence: they don't — 61/62 baseline + 17/17 primary entries in the
last 21 days were inside 9:30–16:00 ET. The symptom was raw naive-UTC
timestamps rendered unlabeled on every surface (a 15:55 ET close read
"19:55"); the investigation also unmasked one real gap.

### Fixed
- **Every timestamp now renders in labeled ET (US market time).**
  Backend serializers stamp the true UTC offset (`TradeOut`
  entry/exit via pydantic field_serializer; audit `ts`); a shared
  `fmtTimeET`/`fmtDateTimeET` helper (Intl, America/New_York,
  legacy-naive tolerant) replaces the raw `.slice(11,19)` rendering in
  TodayTrades / DecisionFeed / TradeChartModal / LearningCard and the
  no-op `new Date(naive).toLocaleTimeString()` in TradeLogTable (a
  bare ISO parses as LOCAL time — it round-tripped the UTC digits
  while looking correct). Column headers say "(ET)"; report
  equity-curve axis labels convert to ET ("Account equity (times
  ET)"). The offset-stamped wire format also silently fixes the
  day-bucketing `new Date()` comparisons in TodayTrades/EquityChart/
  PnlBySymbol.
- **Baseline pre-market entry gap closed.** The BaselineRunner is a
  separate driver loop that never passed through the orchestrator's
  `rth_only` choke point — 4 genuine pre-market virtual entries in 21
  days (SMALL_CAP_RUNNER 8:30/9:02/9:14 ET; PAIRS 9:24 ET) at
  stale/thin marks. New `rth_only` gate on ENTRIES (constants imported
  from the orchestrator so the engines can't drift), wired
  `mode != "DEMO"`; broker bookkeeping (mark-to-market, stop/target,
  max-hold exits) still ticks off-hours by design.

### Added — in-app explanation (the operator's ask)
- Glossary "market hours" entry, HelpDrawer Common Issues FAQ ("Trades
  look like they happened after hours"), and corrected Learn copy: the
  bot only ENTERS during RTH; a "max hold time" exit may stamp minutes
  after the close (virtual-book bookkeeping, not an after-hours trade);
  all app times are ET.

### Verified
- 12 new tests (7 backend: serializer offsets ×2, RTH gate ×4, ET
  equity labels ×1; 5 frontend fmtTimeET cases); full sweeps green.

## [p47.8] — 2026-08-10 (P.85 — reports depth round 2: trajectory + risk)

Installer: `dist/TraTrading-Setup.exe` (SHA-256 in
`dist/TraTrading-Setup.SHA256SUMS`). Operator: "optimize the reports —
better and more in depth." Anchor insight: the six-consecutive-positive-
weeks turnaround that re-framed the whole profitability picture was
invisible in every single-period report.

### Added
- **Recent Trend strip** in every report (all six cadences): the last
  k completed periods (10 days / 8 weeks / 6 months / 4 quarters /
  4 seasons / 3 years) as a table + sparkline, current period marked,
  with a vs-prior-period delta line. Baseline cadences collect it via
  ONE `list_closed_between` query spanning the window, bucketed by the
  SAME period-bounds functions the generator uses (labels can't drift);
  the daily report walks the last 10 weekdays via `list_closed_on`.
- **Risk & Drawdown section**: max account drawdown within the period
  (from the real equity snapshots), best/worst single day, daily P&L
  volatility (stdev), longest losing streak (chronological trade
  sequence), and positions open at period end when known.
- **Three new attribution dimensions** (`analytics/attribution.py`,
  additive): `by_symbol` (top contributors by absolute P&L),
  `by_weekday` (entry weekday, ET), `hold_time_stats` (avg/median hold
  + P&L bucketed <1h / 1–4h / 4–24h / 1–3d / >3d) — rendered as three
  new report sections.
- **Narrative upgrades**: the deterministic narrative now states the
  vs-prior delta ("up $107.84 versus the prior weekly"), the
  profitable-streak count ("this is the 3rd consecutive profitable
  weekly period"), and the risk line (max drawdown + worst day).
- Manual `POST /api/baseline/reports/generate` builds the same trend
  strip (scheduler parity).

### Verified
- 13 new tests (attribution ×6, deep-sections ×5, renderer ×2); all
  prior report suites pass untouched; real-DB render audit clean on
  weekly + monthly (the weekly narrative correctly reads the June
  bleed → July recovery arc from the operator's own book; zero defect
  probes; self-containment holds with the new sparkline).

## [p47.7] — 2026-07-21 (P.84 — profitability rework by subtraction)

Installer: `dist/TraTrading-Setup.exe` (SHA-256 in
`dist/TraTrading-Setup.SHA256SUMS`). Operator: "This bot has been
consistently losing money. We need a complete rework." The fresh
evidence said otherwise — the June bleed (−$5,655, W22–W25, old
momentum roster on broken measurement) already gave way to SIX
consecutive positive weeks (+$1,037) after the P.60/P.61/P.73 fixes;
the −$1,762.98 headline is June wreckage + foreign shared-account
soak, not the current system. The rework is therefore SUBTRACTION and
discipline, per four operator decisions (flat sleeves kept; dead
weight retired; weekly research cadence; headline rebase on install).

### Removed — roster surgery (criterion: NO_EDGE/never-cleared backtest
### AND no-or-negative realized record since the July-9 real-price
### cutover, applied cadence-fairly)
- **MOMENTUM_V2 retired** — executes the fix-or-cut rule P.60.C
  pre-registered for itself (clear the harness + a 30-paper-day record
  or momentum is cut; it did neither — zero closed trades in six weeks
  of an intraday cadence). The momentum lineage — the family behind
  June's −$7k bleed — ends. Its relaxation entry left the lockstep
  tables with it.
- **FIFTY_TWO_WEEK_HIGH (daily form) retired** — NO_EDGE on every
  honest backtest (P.82 full-window DSR 0.453) + combined realized
  ≈ −$19 since the cutover. The XS monthly form already refused itself
  via the regime-fragility gate.
- Both classes remain importable for backtests (OVERNIGHT/ETF/
  DONCHIAN/LOW_VOL precedent). Roster 14 → 12. Exempt with rationale:
  CROSS_ASSET + TURN_OF_MONTH (monthly cadence — quiet weeks are not
  evidence of absence), CALENDAR (event-driven), RSI2 + IBS (POSITIVE
  post-cutover records: +$329 @ 86% / +$95 @ 88%), PAIRS + ORB
  (positive real pre-cutover records), SMALL_CAP_RUNNER (+$417 real /
  +$660 validation @ 72% since the cutover — the evidence leader).

### Added
- `docs/RESEARCH_LOG.md` — the standing weekly research cadence: one
  pre-registered LOW-TURNOVER candidate per week through the honest
  harness, verdict recorded verbatim; four candidate specs
  pre-registered (weekly index mean-reversion, quality monthly tilt,
  sector-pair weekly relative value, volatility-managed SPY exposure).
  Adoption only via the unchanged DSR/Sharpe gates.

### Unchanged (deliberately)
- No sleeve, entry parameter, or threshold of any surviving strategy
  was modified (operator chose flat allocation; the conviction gate,
  slow-bleed stand-down, micro-throttle, and probation sizing remain
  the sole judges). Pruning alone concentrates capital in survivors.

## [p47.6] — 2026-07-20 (P.83 — report reliability + full-depth rework)

Installer: `dist/TraTrading-Setup.exe` (SHA-256 in
`dist/TraTrading-Setup.SHA256SUMS`). Operator: "rework the reports to be
more in-depth; a lot of the recent ones have also not been working."

### Fixed — why recent reports "weren't working" (three confirmed causes)
- **CRITICAL — verify-instance clobbering.** `paths.reports_output_dir()`
  ignored the `TRA_DATA_DIR` isolation seam, so launch-verify scratch
  instances with EMPTY databases overwrote the operator's real Desktop
  report files with zero-data versions (verified to the minute on
  2026-07-20: all six cadence files clobbered at 16:42 by the p47.5
  verify boot — the operator's own app had written a correct daily at
  14:05). Isolation now beats EVERYTHING including the settings
  override; the clobbered files were regenerated from real data via an
  authorized watermark clear on the running instance before this build.
- **Silent failures.** Per-cadence generation errors were log-only and
  the `report_scheduler` heartbeat bumped healthy unconditionally. Now:
  `REPORT_GENERATION_FAILED` audit rows (visible in LIVE DECISIONS with
  a ⚠ row), `TickResult.errors` → the heartbeat's new `last_error`
  (surfaced on `/api/health` tasks), success clears it.
- **Daily reports died with the baseline subsystem.** The whole
  scheduler task was gated on `baseline_runner`; the tick (extracted to
  the testable `reports/scheduler_runner.py`) now runs the daily digest
  with only `trades_repo`, skipping baseline cadences individually with
  their watermark untouched.
- **Folder drift.** The Desktop/OneDrive chain re-resolved per write;
  the resolution is now persisted (`reports/output_dir.py`, audited as
  `REPORTS_FOLDER_RESOLVED`) and reused while writable, and
  `/api/reports/output-status` + "Open folder" use the same resolver as
  the writer.

### Added — full-depth reports (all six cadences)
- Inline-SVG charts (`reports/report_charts.py`, zero deps,
  self-contained): account equity curve over the period, P&L-by-strategy
  bars, rolling-Sharpe sparklines.
- Deep sections (`reports/deep_sections.py`): P&L attribution by
  strategy / market regime / exit reason / entry hour; biggest winners &
  losers each with a plain-English explanation of why the trade won or
  lost; realized-vs-backtest honesty table; conviction status +
  graduation/demotion transitions; slippage by symbol; and — on
  monthly/quarterly/seasonal/annual — the statistical battery (PSR +
  verdict, bootstrap Sharpe CI, CAPM alpha verdict).
- **Deterministic narrative** that works with no AI key — every report
  now opens with written paragraphs derived from the numbers (what
  happened, what drove it, friction, honesty flags); an Anthropic
  narrative, when configured, appends as an "Analyst note". Kills the
  permanent "No narrative generated for this period."
- The daily report keeps the FULL digest (best/worst trade, avg
  win/loss, top signal tags, exit-reason breakdown — previously computed
  then discarded) and the periodic reports finally render the
  capital-tier projections the generator always computed.
- `POST /api/reports/regenerate` (confirm-gated, audited) — clears the
  watermark for chosen cadences and wakes the scheduler; manual
  `POST /api/baseline/reports/generate` now also writes the Desktop
  HTML (returns `file_path`).

### Changed
- `BaselineTradeRepo.list_closed_between` — one query per report
  replaces 2 × N-strategies × 5000-row fetches in the generator.
  NOTE: the batch fetch returns trades in CHRONOLOGICAL (entry_time
  ascending) order — the old per-strategy path was newest-first, so
  sequence-sensitive numbers (per-strategy max drawdown in the
  projections) are now computed over the correct forward-in-time
  equity path. The fallback path sorts to match. Cap raised to 50k
  rows with a truncation warning (was a silent 20k cap).

### Hand-verified review fixes (subagent limit killed the skeptics —
### all 9 candidate findings adjudicated inline, 9 confirmed + fixed)
- **Honesty** — the statistical battery's per-strategy CAPM verdict +
  rolling Sharpe were computed from the ACCOUNT-level equity series and
  stamped identically under every strategy's name. Now built from each
  strategy's OWN day-grouped trade P&L (vs its $10k baseline book) with
  a date-aligned SPY benchmark; short series honestly report
  "Insufficient daily observations" instead of borrowed numbers.
- **Honesty** — the per-trade SPY/QQQ "market context" in winner/loser
  explanations now requires an equity snapshot within 3 days of the
  trade timestamp; beyond that the context line is omitted, not
  fabricated from a far-away snapshot.
- "P&L by entry hour (ET)" rendered "—:00" for every row (renderer read
  `hour`, attribution emits `hour_et`).
- The realized-vs-backtest section was dead in production —
  `app.state.strategy_repo` is never assigned anywhere, so the deps
  always received None; a real `StrategyRepo` is now constructed for
  the scheduler AND manual generation (which also gains the conviction
  section + audits `REPORT_GENERATION_FAILED` on render errors,
  matching the scheduler).
- `POST /reports/regenerate` on a transient watermark-read failure
  proceeded with an empty dict — a destructive write that cleared ALL
  cadences; it now aborts with 503. The scheduler's watermark write
  re-reads and merges only its own cadence key, so an in-flight tick
  can no longer resurrect a watermark regenerate just cleared.

## [p47.5] — 2026-07-20 (P.82 — evidence-calibrated cost model + verdict re-measurement)

Installer: `dist/TraTrading-Setup.exe` (SHA-256 in
`dist/TraTrading-Setup.SHA256SUMS`). Operator asked to improve the
underperforming strategies; the structural finding was that the
MEASUREMENT INSTRUMENT was broken in both directions, not the
strategies: the CostModel charged a flat 8 bps base+latency floor to
every symbol (overstating SPY-class friction ~4-5× against live-measured
IEX spreads) while the daily replay hardcoded a flat 3 bps spread + $100M
ADV for every name (understating small-caps ~3×), and two recorded
verdicts (IBS, 52WK) had been silently measured on ~2y/~1y of data by
the pre-P.77.B2 `_period_str` cap while claiming 5.5-year windows.

### Changed — the cost model is now evidence-calibrated (gates untouched)
- **Liquidity-tiered slippage floor** (`risk/cost_model.py`): the flat
  5+3 bps base+latency floor now scales 0.2× at ≥$1B ADV and 0.6× at
  ≥$100M ADV; mid/small-caps are UNCHANGED (1.0×). Calibration evidence:
  live IEX top-of-book medians sampled 2026-07-20 (SPY 1.34 bps, QQQ
  0.86, IWM 0.68, AAPL 1.85, LCID 13.47) vs the model's flat defaults;
  standard microstructure (Almgren-Chriss 2000; Frazzini-Israel-Moskowitz
  2018). The scale applies ONLY to the flat floor — the spread-crossing
  and impact layers already price per-symbol liquidity.
- **Per-symbol liquidity reference** (`risk/liquidity_ref.py`, NEW):
  measured spreads rounded UP + public ADV rounded DOWN for the symbols
  the daily strategies trade; unlisted symbols keep the conservative
  flat defaults — absence never makes a name cheaper. The daily replay's
  cost inputs now use it instead of hardcoded flat values.
- **Verdict re-measurement under the corrected instrument** (originals
  archived in `backtest/pre-p82-archive/`; every verdict remains
  NO_EDGE — the DSR ≥ 0.95 bar is unchanged and still unmet):
  TURN_OF_MONTH net Sharpe 0.123→1.036 (identical fills, costs only);
  RSI2 0.63→1.285 (identical fills); IBS −1.305→0.739 and 52WK
  −1.049→**+1.922** on their now-full 5.5-year windows (their July-8
  records were the truncated-data artifacts above — 52WK's "negative
  gross edge" was measured on ~1 year of trades);
  CROSS_ASSET_DUAL_MOM at an extended 15-year window resolves its
  INSUFFICIENT_SAMPLE (n=7→100): net Sharpe 3.07, DSR 0.713 — the
  strongest DSR on record, still below the bar.

### Added
- **Realized-slippage observability** (`executor/reconciler.py`): a
  recovered entry fill now records intended-vs-broker-fill slippage to
  `slippage_log` (adverse-positive bps, broker fill timestamp) — the
  table had been empty since the shared-account stream died, leaving the
  cost model uncalibratable against the bot's own fills. Best-effort;
  can never break a reconciliation tick.
- **FIFTY_TWO_WEEK_HIGH_XS** (`strategies/fifty_two_week_high_xs.py`,
  BACKTEST-ONLY): the literature-faithful cross-sectional monthly
  George-Hwang form (rank by proximity, top 30%, ~6-month holds).
  Pre-registered one-shot verdict: **NO_EDGE** — net Sharpe 5.90 and
  DSR 0.9919 clear their bars, but regime-fragility 3.52 fails the
  0.50 honesty gate (the return stream is concentrated mega-cap-tech
  beta, not an all-weather edge). Per the pre-registered adoption gate
  it does NOT join the roster; runtime id deliberately distinct so it
  can never join to the live strategy's track record.

### Honesty notes
- No promotion-gate, DSR, or Sharpe threshold changed; no strategy
  parameter was tuned to results; the pre-P.82 result files are
  preserved verbatim in `backtest/pre-p82-archive/`.

## [p47.4] — 2026-07-20 (P.81 — Fable strategy check + TURN_OF_MONTH)

Installer: `dist/TraTrading-Setup.exe` (SHA-256 in
`dist/TraTrading-Setup.SHA256SUMS`). Operator asked for a Fable check of
all strategies at account −$1,762.98. Attribution verified to the dollar:
−$1,736.6 = the July-13 foreign soak positions on the shared account,
≈ −$551 = the pre-P.71 June accounting era, +$525.27 = the bot's own
round-trips since the fill fixes — **98% of the deficit is not strategy
quality**. Full per-strategy dossier at
`docs/operator/strategy-review-2026-07.md`.

### Added
- **TURN_OF_MONTH strategy** (`app/modules/strategies/turn_of_month.py`) —
  the turn-of-month equity effect (Lakonishok & Smidt 1988; McConnell &
  Xu 2008) on SPY/QQQ: long the last 4 weekdays of the month, ~7-day time
  exit, 3×ATR catastrophe stop, one round-trip per month per symbol.
  Registered (roster → 14), CLI-backtestable, 15 unit tests on the date
  math + gates. **Pre-registered one-shot 5-yr replay verdict: NO_EDGE**
  (recorded as-is, never tuned): gross Sharpe 1.316 / 59.2% WR — the
  anomaly is present — but the ~16bps/trade edge loses 90.7% to ~14bps
  round-trip costs (net Sharpe 0.123, DSR 0.166). It starts unlocked per
  the operator's P.76 posture and must earn capital on the real record;
  the LIVE promotion gate stays correctly closed to it.

### Review outcome (no code changes by design)
- No parameter was tuned to recent trades (the standing overfit rule) and
  no strategy was locked (operator's explicit posture choice, July 20).
  Since the July-9 real-price cutover the real-capital actors are
  SMALL_CAP_RUNNER (+381.69 real / +413 validation) and
  FIFTY_TWO_WEEK_HIGH (+143.58 on n=2); PAIRS/ORB are re-proving on thin
  post-cutover data; IBS/RSI2 remain no-edge on their own pre-registered
  tests but keep shadow-trading.

## [p47.3] — 2026-07-17 (P.80 — broker-truth fill sync; stop erasing real P&L)

Installer: `dist/TraTrading-Setup.exe` (SHA-256 in
`dist/TraTrading-Setup.SHA256SUMS`). Root-caused the operator's "down
$1,660 but LIVE DECISIONS doesn't show it": −$1,184 was the July-13
foreign SPY orphan (closed with authorization), −$477 was the bot's own
AAPL stop-out whose P&L had been ERASED — one of FIVE genuinely-filled
round-trips (net **+$525.27**) wiped from the books over July 15-17.
Backend **1941 unit / 0 failed** (+26 new P.80 tests); frontend **347
vitest** + tsc clean.

### Fixed — the erasure chain (three defects, all empirically confirmed)
- **`_map_order` enum-status bug** (`alpaca_client.py`): alpaca-py
  returns the `OrderStatus` ENUM and `str(OrderStatus.FILLED)` is
  `"OrderStatus.FILLED"` — so `.lower()` never matched `"filled"` /
  `"canceled"`. This silently disabled the Reconciler's Direction-1
  foreign-order ingestion (`inserted:0` on every tick for the app's
  whole life — why the July-13 foreign SPY/AAPL positions were invisible
  for 4 days) AND the P.57.F terminal-no-fill guard. Same class as
  P.54's `QueryOrderStatus` crash. Statuses (and the new
  `OrderRef.order_type`) now normalize via the enum's `.value`, pinned
  by regression tests against the real SDK enums.
- **The P.71 `sm_state == "PENDING_FILL"` stamp trusted the DB over the
  broker** (`reconciler.py`): with the trade-updates stream mute (the
  shared paper account allows ONE stream consumer; other installs hold
  it), entry fills were never processed, and when the bracket leg closed
  the position the still-PENDING row was stamped CANCELED/NEVER_FILLED
  with pnl=None. **Deleted.** A trade is marked NEVER_FILLED only on
  broker EVIDENCE (terminal status + zero fill); an unverifiable row
  stays OPEN with a once-per-trade warning.
- **No fill path independent of the stream.** The Reconciler is now a
  full broker-truth fill sync (every 30s): a filled entry order
  finalizes the row (real entry price, `sm_state=ENTERED`); a FILLED
  bracket child leg closes the trade with the REAL leg fill (pnl,
  reason TARGET/STOP, leg fill time); partial fills stay OPEN.

### Added — visibility (why LIVE DECISIONS couldn't explain the account)
- The Reconciler now audits every book mutation (it previously had no
  audit logger at all): `RECONCILED_ENTRY_FILL`,
  `RECONCILED_TRADE_CLOSED`, `TRADE_MARKED_NEVER_FILLED`, and
  `RECONCILED_EXTERNAL_FILL` — the last one surfaces OTHER installs'
  fills on the shared paper account as "External account activity: not
  this bot's decision", finally answering "why did my equity move when
  the bot did nothing?". DecisionFeed renders all four.
- `exitReasonLabel` renders `TARGET_REPAIRED`/`STOP_REPAIRED` as
  "target hit (restored from broker record)" etc.

### Operator's books — repaired (authorized)
- NEW `scripts/repair_never_filled.py` (dry-run default, `--confirm`)
  restored the five erased rows from the broker's order history with
  their REAL fills: LCID +205.35 (TARGET), LCID +424.20 (TARGET), AAPL
  +620.80 (TARGET), LCID −247.86 (STOP), AAPL −477.22 (STOP) — net
  **+$525.27** back on the books; zero NEVER_FILLED rows remain; "Bot ·
  today" now honestly shows today's −$477.22.

### Recommended operator action
- Add your OWN Alpaca paper key (Settings → Credentials): it removes
  the shared-account pollution (foreign trades moving your equity) and
  gives your instance exclusive use of the trade-updates stream so fills
  arrive live again — the 30s reconciler sync remains as the safety net.

## [p47.2] — 2026-07-15 (P.79 — deep whole-app audit fixes)

Installer: `dist/TraTrading-Setup.exe` (SHA-256 in
`dist/TraTrading-Setup.SHA256SUMS`). A 14-dimension adversarial audit
(find → dedup → 3-skeptic verify) over the whole app; only workflow-
confirmed + hand-verified findings shipped. Backend **1915 unit / 0
failed** (incl. 15 new P.79 regression tests); frontend **345 vitest**
(66 files) + tsc clean. Isolated launch-verify (scratch port, never the
operator's 8765): health green, 9 armed, alpaca provider, conviction
consistent (no PROVEN-without-`meets_bar`), audit chain verifies from
GENESIS on the isolated file, operator's audit dir untouched.

### Fixed — real-money risk controls
- **DrawdownThrottle was silently inert on a real sub-$100k account**
  (R1). The min-peak guard compared the REAL account-equity peak (~$92.6k)
  against a STATIC `starting_equity × 1.005` ($100,500), so the whole
  book-level DD control returned STAY every cycle. The static-anchor guard
  is now applied ONLY on the legacy fallback path; on the real-account
  path the throttle evaluates the account's genuine peak-to-trough.
- **compute_drawdown_equity no longer mixes bases** (R3): a transient
  `get_account` failure writing `account_equity=None` no longer injects a
  ~$100k fallback row as a phantom peak above the real series.
- **starting_equity re-applied on soft_restart** (R4) — a DEMO→PAPER
  switch no longer leaves the $50k DEMO anchor guarding a $100k account.
- **DailyLossBreaker fail-CLOSES on the unrealized read** (R9): a
  `list_positions()` failure now skips the cycle instead of evaluating
  with `unrealized=0.0` (which could hide a large open loss).
- **LifecycleManager + EmitWatchdog re-wired on soft_restart** (R8/R10)
  so Tier-3 auto-disable / sleeve cuts act on the rebuilt orchestrator.

### Fixed — executor / conviction honesty
- **Reconciler no longer ingests close/liquidation orders as phantom
  RECONCILED trades** (R5): the AlpacaClient records the ids of orders it
  mints via `close_position`/`close_all_positions`; the reconciler skips
  them.
- **Orphan-close exit price descends into nested bracket child legs**
  (R6) so a reconciler-closed trade books the real stop/target fill, not a
  quote-mid estimate.
- **Conviction can't flap LOCKED↔PROVEN every 6h** (R7): a strong-overall
  but recently-bleeding record no longer re-graduates while its recent
  window is in the acute-loss demote state.
- **Synthetic backtest Sharpes are never persisted as real** (R2):
  `TrackRecordWriter` skips results whose `bar_source` is `synthetic*`.
- **Audit `verify_chain` no longer false-BROKEN across month boundaries**
  (R16): it seeds from the first entry's own `prev_hash` (month files
  chain continuously) — genuine mid-file breaks still fail.

### Fixed — analytics + unified trade log
- **P&L distribution no longer drops the single largest trade** (F11):
  the last histogram bin is inclusive of its upper edge.
- **The default `/api/trades` (include_baseline) carries signal_tags /
  regime / stop / target for primary rows** (F12), so the SIGNAL
  PERFORMANCE + REGIME panels get real data and open positions show
  stop/target.
- **Analytics KPI strip labelled "today"** (F13) + a note when the 30-day
  panels hit the 1,000-trade cap (F14).
- **The frontend subscribes to all WS topics** (F-WS): it was subscribing
  to none, so the per-subscription broadcaster delivered zero frames and
  the app ran on REST polling only.

### Fixed — launch-verify safety + copy truth
- **`TRA_DATA_DIR` env override isolates the WHOLE data dir** (audit,
  reports, logs, kill flags) — a launch-verify instance no longer appends
  boot rows into the operator's real audit hash-chain (`DATABASE_URL` only
  redirected the DB). Discovered live during this ship's verify.
- Corrected the false "picks the next free port" docs to the real
  single-instance behavior (C15); reworded the stale "only PAIRS/ORB place
  capital; the rest observe at $0" to the P.76 start-unlocked reality
  (C17); trued up quickstart hotkeys + the "5-step" tour count (C18).

## [p47.1] — 2026-07-14 (P.78 — perfection pass: identification sort-outs + fixes + true standalone)

Installer: `dist/TraTrading-Setup.exe` (SHA-256 in
`dist/TraTrading-Setup.SHA256SUMS`).

### Fixed — conviction display honesty (P.78.A1)
- The evaluator now snapshots RAW stats plus its OWN bar verdicts
  (`span_qualified`, `meets_bar`), and `/api/strategies` reads those
  verdicts instead of recomputing from display-rounded values. Before: a
  real 89.97-day record span stored as `round(…, 1) == 90.0` let the API
  re-derive low-cadence qualification across the 90-day floor and render
  a false PROVEN (with a self-contradicting `bar:"standard"`) up to one
  full eval cycle early. Rounding now happens only at row emission; rows
  carry `meets_bar` so every PROVEN pill traces to the bar it cleared.

### Fixed — one "armed" definition everywhere (P.78.A4)
- `strategies_armed` on `/api/health/summary` = ENABLED and SCORED
  (was `len(slots)`, which counted disabled slots and the
  HELLO_WORLD/MOMENTUM_DEMO stubs). The hero, SystemStatusBadge,
  WHAT'S RUNNING, and DemoLiveStatus now all agree (they disagreed
  10 vs 11); WHAT'S RUNNING no longer lists the non-trading stubs.

### Added — in-app Quit + one shutdown seam (P.78.A2)
- Closing the standalone app window never stopped the bot (it keeps
  running in the system tray) — the app now SAYS so (Settings note +
  first-run tour), and Settings gains a confirm-gated **Quit TRA
  Trading** control backed by the new audited
  `POST /api/control/shutdown` (`{"confirm":"QUIT"}`;
  `APP_SHUTDOWN_VIA_UI` audit row; 503 on headless/cloud instances).
  The tray's Quit and the endpoint share ONE code path via the new
  `app/shutdown.py`; the route sits behind dashboard auth when enabled.

### Fixed — header connection chips were permanently dead (P.78.A3)
- The ALPACA/OpenAI/Flexis/yfinance chips read WS fields that were never
  published, so every chip said "not loaded" forever. They now poll the
  REST `/api/health` providers map: ALPACA / ANTHROPIC (renamed from the
  wrong "OpenAI") / FINNHUB / FLEXIS, plus a DATA chip from
  `demo_data_provider`. A missing optional key renders neutral
  ("no key configured"), never red.

### Changed — Analytics page now shows real data (P.78.A5)
- All six chart panels (equity curve, P&L distribution, signal
  performance, duration vs P&L, regime, hourly) are computed from REAL
  closed trades (`/api/trades` + `/api/analytics/equity-curve`) via the
  new pure `lib/analytics_aggregations.ts`; every synthetic fixture —
  including the fabricated UNKNOWN-regime bar — is deleted. Panels show
  an honest "No closed trades in this window yet." when empty; trade
  panels are labeled "(incl. baseline)" like the trade log.

### Changed — self-explanatory fallbacks (P.78.C3–C7)
- REGIME "UNKNOWN" renders as muted "Not yet classified" with a tooltip
  (needs live VIX/SPY — normal in DEMO); new `fmtRegime()`.
- Exit reasons render in plain English via the new `exitReasonLabel()`
  (null → "no reason recorded"; `_EST` → "(estimated mark)") in
  TodayTrades, the trade log, and DecisionFeed close rows.
- DecisionFeed's unhandled actions render "System event: Title Case…"
  instead of raw lowercased enums; "?" fallbacks became
  "(unnamed strategy)" / "(unknown)" / "—".
- Blocked strategy rows' optional fields are now optional in the TS
  types (closes a latent unguarded-access class); the live P&L window
  title now updates on every route, not just the dashboard.

### Docs — copy-truth pass + signing recipe (P.78.B/C1)
- SHARE.md (the installed README) no longer points at the WRONG port
  8000 with browser-tab copy — it now describes the standalone app
  window at 8765, the tray behavior, and both quit paths; ditto
  DISTRIBUTION.md, docs/operator/quickstart.md, the installer header
  comment, cli.py/tray.py docstrings, and the Learn drawer's stale
  "runs without any optional keys" list (EARNINGS_SHORT_VOL needs
  Finnhub; DONCHIAN/LOW_VOL were retired in P.73).
- New `docs/operator/code-signing.md`: the exact signtool + Inno
  SignTool recipe for when a signing identity is purchased (Azure
  Trusted Signing ~$10/mo recommended); until then recipients keep
  clicking "More info → Run anyway" (README says so).

## [p47.0] — 2026-07-13 (P.77 — standalone app window + honest strategy reassessment + Simple-by-default UX)

Installer: `dist/TraTrading-Setup.exe` (SHA-256 in
`dist/TraTrading-Setup.SHA256SUMS`).

### Added — a true standalone app window (P.77.A)
- TRA Trading now opens as its OWN window with its own taskbar icon —
  Edge/Chrome `--app` mode via the new `app/app_window.py` (env override →
  registry App Paths → Program Files probes → Chrome → plain browser-tab
  fallback; a dedicated `browser-profile` user-data-dir means it never
  touches your real browser profile, and a detached spawn means closing the
  window never touches the engine). `--browser` (or `TRA_FORCE_BROWSER=1`)
  keeps the old tab behavior; `--no-browser`/`--headless` unchanged.
- The Startup shortcut now OPENS the window at sign-in (operator decision);
  the 2h keep-alive job stays silent (`--no-browser`).
- New raster `favicon.png` (256×256 candlestick mark) so the app window's
  taskbar icon is the TRA logo, not a generic globe.

### Added — Simple-by-default dashboard (P.77.C)
- The dashboard opens in a clean SIMPLE view: a new hero card FIRST — are
  you up or down today, is the bot OK, and why — then rundown, status,
  today's summary, strategies, positions, equity, reports. Every advanced
  panel (bot thinking, statistics, attribution, correlations…) is one click
  away on the persisted header toggle + a "Show 9 advanced panels" button.
- Plain-English subtitles on the 5 jargon-heavy panels, a ~16-term glossary
  with hover definitions (Sharpe, DSR, expectancy, …), "sleeves" renamed
  "strategy budgets" in the drawdown banner, and the Settings drawer's nine
  expert panels behind one persisted Basics/Advanced accordion.
- First-run tour reworked (v3): step 1 is the money answer, step 2 the view
  toggle.

### Changed — cadence-aware conviction graduation (P.77.B1)
- The n>=25-in-180-days bar was structurally UNREACHABLE for the daily
  roster (IBS ~18 trades/180d, RSI2 ~11, 52WK ~8) — the gate could demote
  them but never graduate them. A pre-registered LOW-CADENCE bar now admits
  a smaller sample ONLY with a >=90-day record span and STRICTLY higher
  per-trade evidence (Sharpe >= 0.15 vs 0.10, t-stat >= 1.0 vs 0.5).
  Demotion is symmetric (a span-qualified record demotes at the same n=12).
  Audit rows + the API record WHICH bar graduated; readiness copy describes
  the nearer bar.

### Changed — blocked strategies are visible (P.77.B4)
- EARNINGS_SHORT_VOL keyless now shows as **BLOCKED — needs Finnhub key —
  add in Settings** (like LLM_EVENT) instead of registering as silent dead
  weight; blocked strategies appear with a BLOCKED chip in WHAT'S GATED.

### Honest research record (P.77.B2/B3)
- Corrected 11-year RSI2 backtest (after fixing a harness bug that silently
  truncated every "5-year" run to ~13 months): n=931, net Sharpe 0.63,
  DSR 0.052 → decisively NO_EDGE. The earlier Sharpe-4.97 result was a
  bull-sample artifact. Nothing was promoted on it.
- PAIRS fixture replay recorded as pipeline evidence only; CALENDAR recorded
  as un-backtestable honestly — and the attempt exposed + fixed a verdict
  hole where a synthetic assumed-win-rate ledger could print EDGE_DETECTED
  (synthetic sources can never claim an edge now).
- Universe widening (B3) skipped with rationale: both validation targets are
  NO_EDGE on honest windows, so there is no edge to preserve by widening.

### Tests
- Backend 1888 passed / 0 failed (+22 this phase); frontend 305 vitest
  across 60 files + tsc clean; Simple/Advanced + blocked chips + accordion +
  tour verified live in the browser against an isolated DEMO backend.

## [p46.6] — 2026-07-13 (P.77.0 — hotfix: un-stall PAPER trading)

Installer: `dist/TraTrading-Setup.exe` — SHA-256
`c3c5b790d808b69d29630a6e0bc4c842483fc51bcf9591b3276f395ad6cdc7ba`.
**The bot had effectively stopped trading since July 9** — exactly one closed
shadow trade in four days, with `account_equity.get_account_err` ×625 and 109
skipped breaker cycles in the log.

### Fixed — the None-equity stall (root-caused by live probe)
Alpaca's paper API started returning **None** for `daytrading_buying_power` +
`pattern_day_trader` on the built-in paper account (~July 9). The naive
`float(raw.x)` in `AlpacaClient.get_account()` then raised TypeError on
**every call** → the orchestrator's equity cache stayed at its 0.0 boot value
→ fraction-of-equity sizing produced qty 0 → **no orders, primary or shadow**,
and the DailyLossBreaker skipped every cycle (no starting equity).

Four layered fixes (no fabricated equity anywhere — coercion of real broker
fields + last-known persisted snapshots only; **LIVE keeps strict fail-safe
behavior by construction**):
- **(a) None-tolerant account coercion.** equity falls back
  equity → portfolio_value → cash; secondary fields get conservative
  fallbacks (buying_power → equity ×1, daytrading_bp → buying_power,
  cash → 0). ALL money fields None → one typed `BrokerAccountUnusable`
  error instead of a TypeError flood.
- **(b) Last-known-equity fallback (DEMO/PAPER only).** The orchestrator's
  sizing cache and the breaker's starting-equity probe fall back to the most
  recent persisted account-equity snapshot when the broker read fails — a
  persistent broker error can no longer pin sizing at $0 or starve the
  breaker. The factory nulls the fallback repo in LIVE.
- **(c) Boot probe + honest health note.** PAPER boot runs a one-shot
  `get_account()` probe; an unusable account logs loudly ONCE and surfaces
  `broker_note` on `/api/health/summary` ("broker account unavailable…")
  instead of failing silently per-call.
- **(d) Rate-limited warnings.** The `/account`-poll failure warning is
  capped at one per 10 minutes (was ~625/day, burying real errors).

### Verification
Backend **1849 unit / 0 failed** (+14 new: account coercion ×8, orchestrator
equity fallback ×6; + 2 lifespan probe integration tests). **10-minute PAPER
soak on the built exe** (isolated `DATABASE_URL`, scratch port, operator's
8765 untouched): overall green the whole soak, engine running, 11 armed,
**errors_1h 0 / warnings_1h 0**, boot probe OK ×1, equity **live and moving**
($92,069 → $91,907 tracking the market), **zero** `get_account_err` /
`no_starting_equity_skipping_cycle` in the soak window. Prior p46.5 SHA
`c30714d2…` superseded.

## [p46.5] — 2026-07-13 (P.76.G — fix: double-clicking the app icon opens the dashboard)

Installer: `dist/TraTrading-Setup.exe` — SHA-256
`c30714d2c900a254cc1666dcbe3091ce99e0c11bc1bfab8100954e07f3e6d2e1`.
Operator-reported: *"The app is not opening a window like it used to."*

### Fixed — the single-instance guard swallowed foreground launches
The P.48 always-running feature launches TRA Trading `--no-browser` at login
(the Startup-folder shortcut) and every 2h (the keep-alive Task Scheduler job),
so an instance silently owns port 8765 with no window. The P.72 single-instance
guard then saw 8765 already bound whenever the operator **double-clicked the
Start Menu / Desktop icon** and exited immediately **without opening any
browser** — so the app appeared to do nothing.

Now a foreground (browser-ful, non-headless) launch that finds 8765 already
bound **surfaces the running instance**: it confirms the bound port is really
TRA Trading via `/api/health` (auth-exempt), then opens the operator's browser
to the running dashboard — instead of exiting silently. The no-duplicate-engine
guarantee is preserved (a background `--no-browser` / headless relaunch still
exits quietly, and no second engine is ever started). If the bound port never
answers `/api/health` (a foreign service or a wedged instance), no browser is
opened to an unidentified local service.

`cli.py`: new `_open_running_instance()` helper (synchronous, so it fires before
the guard returns) + the `headless` flag moved above the port guard so the guard
can branch on it. 5 new tests in `tests/unit/test_cli_single_instance.py`
(foreground surfaces the instance; `--no-browser` and headless relaunches stay
silent; the health probe opens on 200 and stays closed when unreachable).

### Verification
- `cli` unit suite **17/17 green** (5 new + 12 existing). DEMO launch-verify on
  the built exe: normal boot on an isolated scratch port is **green** (engine
  running, 12 armed, 0 errors — the change didn't break the happy path); a
  default `--no-browser` launch that finds the operator's real 8765 bound
  **exits in 4s / code 0** (guard fires, no duplicate engine, no browser), and
  the operator's live instance on 8765 was never touched (lineage-safe
  throughout). Prior p46.4 SHA `722f88e8…` superseded.

## [p46.4] — 2026-07-10 (P.76 — start all strategies UNLOCKED, lock the losers)

Installer: `dist/TraTrading-Setup.exe` — SHA-256
`722f88e815e0f8fca8f0c74efc6f7b6cec5034e5fcb90eca9962a9fcd12c88a4`.
Flips the conviction *starting posture* from "everything LOCKED, earn your way
up" to "everything UNLOCKED (holds paper capital from boot), lock the losers
over time." **PAPER/DEMO-only by construction** — the ConvictionGate governs
only DEMO/PAPER (`is_proven()` returns `True` for LIVE), so no real-money
control is loosened; LIVE stays behind the untouched PromotionGate, and no
strategy unlocked in PAPER is auto-unlocked in LIVE. Reuses the existing
demote/graduate machinery verbatim (auto re-earn, calibrated thresholds) — the
demote logic is unchanged.

### Added — start-unlocked seed
- **Every scored strategy starts UNLOCKED and places paper capital from boot.**
  New config `conviction_start_unlocked: bool = True` (env
  `TRA_CONVICTION_START_UNLOCKED`, reversible) + a new
  `apply_start_unlocked_seed()` helper run after strategy registration on both
  boot and soft_restart. The seed is **one-time per strategy** via a persisted
  `conviction_unlock_seeded_ids` set: a restart never re-unlocks a strategy the
  demote loop has since LOCKED, and a future-added strategy still gets its one
  unlock. Emits a `CONVICTION_UNLOCK_SEEDED` audit row. The P.73 real-price
  cutover block is unchanged (clears the proven set first; the seed then
  re-populates).

### Added — honest third display state
- **UNLOCKED vs PROVEN vs LOCKED.** Seeding a strategy into the proven set
  without the evaluator earning it must not surface the green "PROVEN — proven
  positive realized edge" label (a factual-integrity violation). `_conviction_row`
  now derives an honest 3-way status: **LOCKED** ($0 — locked out / not yet
  unlocked), **UNLOCKED** (holds paper capital, edge not yet proven — on
  probation), **PROVEN** (earned the strict n≥25 + expectancy + Sharpe≥0.10 +
  t-stat≥0.5 bar). Lifecycle: boot → UNLOCKED → clears the bar → PROVEN → does
  bad → LOCKED → re-clears the bar → PROVEN (a locked strategy never reverts to
  the seed-grace UNLOCKED state — it must earn). A LOCKED strategy whose overall
  180-day record clears the bar but was locked on a recent window renders the
  honest recent-streak wording, never "PROVEN imminent."

### Changed — frontend + copy
- `ConvictionPill` renders 3 tiers (green PROVEN / cyan UNLOCKED / amber LOCKED
  $0) with readiness on LOCKED + UNLOCKED. `DecisionFeed` gains a
  `CONVICTION_UNLOCK_SEEDED` (🔓) row and reworded demotion (→ LOCKED $0) /
  graduation (→ PROVEN) rows. WhyIdlePanel + `/api/health` idle reason renamed
  `all_observing` → `all_locked` (only fires when every strategy is LOCKED —
  never at boot under start-unlocked). Stale "PAIRS/ORB seeded PROVEN" copy
  reworked across learn_content, HelpDrawer, and PnlHeader tooltips.

### Verification
- Backend **1830 unit / 0 failed**; frontend **284 vitest** + `tsc` clean;
  touched integration green (soft_restart parity 2/2 asserting the seed unlocks
  every scored strategy after boot + restart). One adversarial-review honesty
  defect (a LOCKED-clears-overall-bar row falsely reading "PROVEN on the next
  eval") fixed + pinned. DEMO launch-verify on the built exe (isolated
  `DATABASE_URL`, scratch port 8799, operator's 8765 untouched): overall
  **green**, engine running, 12 armed, 0 errors, `idle_reason: null`,
  `data_provider: alpaca`; `/api/strategies` roster 13 with **all 10 scored
  strategies UNLOCKED at boot** (none LOCKED); a forced demote of MOMENTUM_V2
  followed by a full restart flips it to **LOCKED** (`holds_capital: false`,
  readiness "To re-earn (unlock): needs 25 more closed trade(s); expectancy must
  turn positive") while the one-time seed correctly does **not** resurrect it —
  proving the sticky-lock guarantee end-to-end.

## [p46.3] — 2026-07-08 (P.75 — "make it perfect" review-driven fit-and-finish)

Installer: `dist/TraTrading-Setup.exe` — SHA-256
`444355b7951c6d716b0d156fabdc4c989c447815480fd863b7be1367088e95f1`.
A whole-app review (three read-only agents + a refute-by-default adversarial
diff review that returned **NO CONFIRMED DEFECTS**) surfaced a finite set of
genuine imperfections. Pure correctness + honesty + polish — no invented edge,
no trading-logic change, nothing promoted to LIVE.

### Fixed — risk-control correctness
- **The DailyLossBreaker's realized-P&L numerator is now mode-scoped.**
  `trades_repo.realized_pnl_today()` gained an optional `source` filter, and the
  breaker loop, the equity-writer loop, and `account_snapshot` all pass the
  current `settings.mode` (read fresh from `app.state`, so it survives a
  soft_restart). Previously a same-day DEMO→PAPER switch blended the morning's
  virtual DEMO P&L into the real-money loss ratio — fail-dangerous both ways (a
  DEMO gain could mask a real loss; a DEMO loss could spuriously trip
  FLATTEN/KILL on real positions). P.72.R already mode-keyed the *denominator*
  (starting equity); this fixes the numerator to match. Omitting `source` keeps
  the old sum-all behavior (back-compat pinned by test).

### Fixed — zero tracked-known-bugs
- **Credential POST schema drift resolved.** `slack_alerts_webhook` +
  `email_alerts_to` were in `secrets.CRED_NAMES` (and DELETE-able) but missing
  from `CredentialIn`'s name `Literal`, so POST silently couldn't store them —
  tracked by a standing `xfail`. Both are live alert channels (consumed by the
  AlertManager wiring), so they were added to the `Literal`; the `CredentialIn`
  Literal now equals `CRED_NAMES` (guarded by a new drift test), and the xfail
  is a normal passing assertion. The suite has no tracked-known-bugs.

### Changed — operator-facing honesty + UX
- **WHAT'S RUNNING shows friendly strategy names.** `IBS_REVERSION`,
  `FIFTY_TWO_WEEK_HIGH`, `ORB_BREAKOUT`, `SMALL_CAP_RUNNER`, `RSI2_REVERSION`,
  `CROSS_ASSET_DUAL_MOM` had no catalog entry, so the roster showed raw
  uppercase IDs. Added a `displayNameFor()` helper (catalog display → friendly
  name map → title-case fallback) — **no fabricated Sharpe/return metrics** for
  the NO_EDGE / OBSERVING strategies (the factual-integrity rule forbids
  inventing numbers; the StrategyDetail modal keeps its honest "under
  observation" fallback).
- **LIVE DECISIONS empty state** is now mode-agnostic + OBSERVING-aware (was a
  DEMO-specific "first decision within ~30 seconds in DEMO mode" that
  contradicted the WhyIdle panel for a PAPER/OBSERVING operator).
- **Dropped the stale "PROVEN (PAIRS, ORB)" P/L tooltip** — after the P.73
  cutover nothing is PROVEN; the copy is generic so it can't drift from live
  conviction state.
- **Stale P/L affordance** — during a broker reconnect blip the big P/L number
  now dims + carries a "last-known · not live" title, so a frozen last-known
  value can't read as live (the P.74 stale branch only marked the small line).
- **`STRATEGY_AUTO_DISABLED` renders a real row** in LIVE DECISIONS (was the
  grey generic default that dropped the reason) — a strategy self-disabling
  (lifecycle / cost-governor / pairs kill) now shows "⏹ X auto-disabled — <why>".
- **WhyIdlePanel "all observing"** adds a clause that the bot is still
  shadow-trading the validation book to prove an edge, so the amber "Not
  trading" reads as expected, not broken.
- **Conviction readiness** suppresses the per-trade Sharpe / t-stat blocker text
  until n≥5, so a <5-trade strategy no longer shows "Sharpe must clear 0.10
  (now +0.000)" (which read as a measured zero); the honest "needs N more
  closed trades" stands alone below the sample floor.
- **`FiftyTwoWeekHighStrategy`** falls back to a non-empty config `universe`
  (SPY/QQQ/IWM) when constructed without one, mirroring `IBSReversionStrategy`
  (defensive; the registry always passes the live scan universe).

### Verification
- Backend **1823 unit / 0 failed**; touched integration green (breaker cascade +
  lifespan wiring + p72r breaker-loop 11/11; credential API 10/10 — the flipped
  xfail passes). Frontend **283 vitest** + `tsc` clean. Migration state unchanged.
- Refute-by-default adversarial diff review (extra scrutiny on the mode-scoped
  breaker path) → **NO CONFIRMED DEFECTS** (verified case-canonical mode tags,
  numerator/denominator consistency, and that reconciler-closed PAPER losses
  keep their `source` tag — no blind spot).
- DEMO launch-verify on the built exe (isolated `DATABASE_URL`, scratch port
  8798, operator's 8765 untouched): overall **green**, engine running, **12
  armed**, 0 errors, `idle_reason: all_observing`, `data_provider: alpaca`;
  roster 13 incl. IBS_REVERSION + FIFTY_TWO_WEEK_HIGH (friendly-named), all
  OBSERVING; daily-cache backfill **64/64 symbols cached** (lookback 420 bars ≫
  the 252 FIFTY_TWO_WEEK_HIGH needs — not a latent zombie);
  `/api/analytics/account` returns the mode-scoped `realized_today`.

## [p46.2] — 2026-07-08 (P.74 — top-right P/L resilience + decision-rationale logging)

### Fixed
- **The top-right P/L no longer blanks to $0 on a transient broker/network
  blip.** Root cause found by reading the operator's live instance: in PAPER
  mode with the Alpaca connection momentarily down (their machine intermittently
  fails DNS for `paper-api.alpaca.markets` — the circuit breaker recovers every
  time, but a header poll can land on a bad tick), `account_snapshot` returned
  `available:false` with all zeros, collapsing the entire headline. It now falls
  back to the last persisted `account_equity` snapshot (P.56, written every
  30 min) and flags `stale=true` + `equity_as_of`, so the header keeps the
  last-known total and shows a "last known HH:MM · reconnecting…" marker. The
  DB-sourced Bot + Validation-book lines stay live throughout (they never needed
  the broker). New `EquityCurveRepo.latest_account_equity()`; `available:false`
  now only on a genuinely cold start (no broker AND no persisted snapshot).

### Added — "every decision, logged" (LIVE DECISIONS)
- Every real-capital decision now carries a plain-English "why" in LIVE
  DECISIONS. Placed trades surface the strategy's own **entry rationale** (e.g.
  "ORB BUY SPY close=747.77 OR=[746.1,748.9] target=2R"), not just "via STRAT ·
  conf". Skip reasons are humanized — most importantly the conviction-gate hold
  ("held at $0 — strategy is OBSERVING until it proves an edge on the validation
  book"), plus `symbol_already_open`, margin/exposure caps, LIVE ceilings, and
  de-risk throttles. This is the #1 "why isn't it trading?" answer surfaced at
  the moment of decision.

### Notes
- Pure resilience + observability — no trading-logic change, no invented edge.
  9 new tests (4 backend snapshot/repo fallback, 1 header stale-state, 3
  decision-rationale, +existing). Backend/frontend sweeps green.
- **Honest-gating polish (post-audit):** the "Reset total P/L" control is now
  disabled while the broker read is stale (reconnecting) — a reset must rebase
  to LIVE equity, so it no longer presents a 30-min-old "last known" figure as
  "the current equity" in the confirm dialog. Surfaced by a 6-lens
  refute-by-default audit that otherwise found ZERO confirmed defects across
  the p46.1 + p46.2 diffs. +3 ResetPnlPanel tests.

## [p46.1] — 2026-07-08 (P.73.E — two new daily angles, OBSERVING $0)

### Added
- **IBS_REVERSION** (`ibs_reversion.py`) — daily internal-bar-strength
  mean-reversion on the three most-liquid broad-index ETFs (SPY/QQQ/IWM):
  buys an ETF that closed in the bottom fifth of its daily range (a
  documented equity-index liquidity-provision anomaly), long-only, ATR
  stop/target bracket, 2-day max-hold.
- **FIFTY_TWO_WEEK_HIGH** (`fifty_two_week_high.py`) — near-52-week-high
  momentum (George & Hwang 2004) as a DAILY per-symbol entry over the
  mega-cap universe (proximity ≥ 97% of the 252-bar high AND close > SMA-50),
  long-only, asymmetric ATR bracket (reward > risk), 20-day max-hold. Built
  as a daily entry (not a monthly rotation) so it can actually reach the
  trade-count graduation gate.
- Both wired into the bar-replay backtest CLI (`_P60E_DAILY_STRATEGIES`,
  `_CLI_TO_RUNTIME_ID`, `_build_daily_strategy`) so they earn an honest
  `backtest_sharpe`. 14 new unit tests (indicators, gates, bracket sanity,
  end-to-end replay).

### Notes
- **Both enter OBSERVING at $0.** Post the P.73 conviction cutover the gate
  seeds no proven set, so the two new strategies place no real capital until
  they earn conviction on the now-real shadow book. The roster reaches 13.
- **Honest backtests, no tuning to chase a number.** Fresh 5-yr real-daily
  replays return NO_EDGE for both (IBS gross Sharpe 0.598 but net −1.305,
  costs 318% of gross — the tiny index-ETF edge is dwarfed by friction;
  52-week-high gross Sharpe −0.699, the daily per-symbol form doesn't
  reproduce the cross-sectional monthly George-Hwang effect). No entry
  parameter was tuned to improve those numbers; the conviction gate keeps
  both at $0 until a real record justifies capital.
- DEMO launch-verify on the built exe (isolated DB, scratch port 8796):
  overall green, engine running, breaker OK, 13 armed, 0 errors,
  `data_provider: alpaca`, `idle_reason: all_observing`, PROVEN [], both new
  strategies OBSERVING (`holds_capital: false`).

## [p46.0] — 2026-07-08 (P.73 — fix the validation book: real prices, not noise)

### Fixed (the root defect behind every "which strategy is better" question)
- **The validation shadow book now marks to REAL market prices.** It was
  filling every virtual trade against a Gaussian random walk
  (`baseline_broker._advance_synth`), so the record the conviction gate used
  to graduate strategies to real (paper) capital was pure noise (SPY "hit"
  its 12.2% catastrophe stop intraday twice; PAIRS 28/38 same-day >8% moves;
  14 weekend exits). `tick()` now marks open orders to the live 5-minute
  close (falling back to the latest daily close); no data → no fabricated
  stop/target close, with max-hold as the honest backstop.
- **Max-hold exit plumbed** — `BracketRequest.max_hold_seconds` + `Fill.reason`
  added; the shadow broker's TIME_MAX_HOLD branch was dead code (the field
  never existed), turning the designed-to-exit-on-time monthly strategies
  into stop/target lottery tickets.

### Changed
- **Honest conviction cutover (operator-chosen "fix fully, accept
  stand-down").** On the first boot of this build the gate stamps
  `baseline_real_prices_since`, stands the noise-proven strategies
  (PAIRS/ORB/SMALL_CAP) **down to OBSERVING $0**, and thereafter ignores all
  pre-cutover synthetic baseline rows — so strategies re-prove only on
  real-price data. The bot may place little real-paper capital for a few
  weeks while it re-proves; that is the truthful state. Audited
  `BASELINE_REALPRICE_CUTOVER`.
- **Retired DONCHIAN_SWING + LOW_VOL_FACTOR** from the live suite — fresh
  honest 5-yr daily-replay backtests confirm NO_EDGE (DONCHIAN 0.43 Sharpe /
  0.09 DSR; LOW_VOL 0.08 Sharpe + can-never-reach the sample floor). Classes
  kept for backtests (precedent: OVERNIGHT/ETF).

### Notes
- No entry parameter was tuned to recent trades and no edge was invented.
  RSI2's zero live emissions are legitimate rarity of the Connors
  RSI-2<5-in-uptrend condition (not a bug) — left unchanged.
- The 2 new daily angles (IBS index mean-reversion, 52-week-high momentum)
  are deferred to a p46.1 fast-follow rather than rushed into the same build
  as a real-capital-gating rewrite; they enter OBSERVING $0.
- +9 regression tests (5 broker real-price, 4 conviction cutover); adversarial
  diff review confirmed + fixed a cutover crash-ordering bug (clear the proven
  set before stamping the cutover so a crash re-runs the stand-down).

## [p45.1] — 2026-07-07 (P.72.R — fix-diff-review fixes)

### Fixed (4 confirmed findings from the adversarial review of the p45.0 fix diff)
- **Daily-loss breaker loop always starts at boot** — the p45.0 gate skipped
  the loop on a dashboard-only (keyless LIVE) boot, so a later runtime
  switch to PAPER/LIVE built a breaker that NO loop ever evaluated. The
  loop now always runs, reads `app.state.daily_loss_breaker` fresh each
  cycle (idling while None), and resolves the broker fresh from app.state
  so `_starting_equity_today` + unrealized-pnl survive a soft_restart.
- **HITL countdown parses naive-UTC correctly** — `remainingSeconds()`
  appends `Z` to the backend's offset-less timestamps before `Date.parse`;
  east-of-UTC operators no longer see every pending review as expired with
  Approve/Reject dead.
- **SleeveSlider no longer snaps back after a commit** — `local` re-syncs
  only when the server value actually changes (tracked via ref), not on
  the busy→false transition while the refetch is still in flight.
- **TimeMachine reopen reset is render-synchronous** — the snapshot query
  can no longer fire once with the prior session's stale timestamp before
  the `[open]` effect reset it.

### Fixed (second adversarial-review round over the p45.1 diff itself)
- **SleeveSlider recovers from a FAILED commit** — the catch path now
  resets the thumb to the server value (the ref-guarded sync only fires
  on a server-value change, so a failed POST previously left the
  uncommitted % displayed forever).
- **SleeveSlider commits keyboard-only changes** — arrow-key adjustments
  fire onChange but never mouseup/touchend; Enter and blur now commit.
- **`/start` audits `KILL_SWITCH_CLEARED_API` only when a kill was
  actually cleared** — a plain resume no longer writes a misleading
  "kill cleared" row into the compliance trail.
- **Breaker starting-equity cache is mode-keyed** — a same-day
  DEMO→PAPER/LIVE switch no longer evaluates the real-money breaker
  against the DEMO broker's virtual baseline for the rest of the day.
- **Time Machine queries gated on the drawer being open** — no more
  snapshot fetch on every app load / diff refetches after close.

### Audit
- Hand-verified the three dimensions the p45.0 review never covered
  (subagent limits): the 1m→5m live-bar aggregation hot path, the
  `bar_source` relabel consumers + engine_state index self-heal, and the
  paper entry-guard / kill-switch-clear surfaces — no further defects.
  Accepted residual (documented): the entry-guard's `_forget_trade` on a
  CANCELED row relies on the Reconciler for the
  broker-fills-after-terminal-cancel race, which requires a broker-side
  inconsistency to occur at all.
- +13 regression tests (2 backend breaker-loop, 11 frontend).

## [p45.0] — 2026-07-02 (P.72 — deepest audit + new logo)

### Added
- **New abstract-chart-mark logo** (letters-free rising candlesticks, cyan→
  green→amber) wired into the favicon, header BrandMark, tray icon, exe icon
  (multi-res `backend/assets/tra.ico`), installer, and report HTML. New
  `backend/scripts/gen_logo_assets.py` generator + 10 tests.
- **~99 coverage lock-in tests** across 7 previously-zero-test mission-critical
  surfaces: control API, live-lock status, tenants (encrypt-at-rest), settings
  credentials (secret-never-echoed), broadcaster, reconciler-unit, patch-applier
  security.

### Fixed (deepest audit — 19 confirmed findings, 3-skeptic verified)
- **Live WS bars now reach the ring in PAPER/LIVE** — `_on_live_bar` aggregates
  Alpaca's 1-minute bars into 5-minute buckets (they were silently dropped, so
  the core universe's 5m rings froze at boot-backfill all session).
- **Delayed entry fill no longer resurrects a CANCELED trade** — `handle_fill`'s
  entry path guards on `status == OPEN`, preventing an unmanaged position with
  NULL pnl.
- **Daily-loss breaker follows the live instance after a mode switch** —
  `_breaker_loop` reads `app.state.daily_loss_breaker` fresh each cycle instead
  of the stale closure-captured boot breaker.
- **Kill switch `/api/control/start` actually clears the kill** — calls
  `KillSwitch.reset()` (was `ks.killed = False` on a read-only property, which
  silently failed) + audits `KILL_SWITCH_CLEARED_API`.
- **Patch-applier rollback baseline is byte-exact** when two hunks target one
  file; **denylist matches case-insensitively** (Windows), closing a
  `RISK/`-style bypass of the risk/kill-switch/audit write guard.
- **Single-instance guard** — a default launch exits fast when port 8765 is
  owned instead of starting a duplicate engine.
- **Backtest honesty** — a parametric ledger scaled by real vol is stamped
  `synthetic_realvol`, not `real` (reserved for a genuine bar-by-bar replay).
- Anthropic credential-test uses the correct client attr/kwargs; Alpaca live-bar
  vwap/trade_count None-guard; `engine_state` upsert-arbiter self-heal.
- Frontend: SleeveSlider re-syncs to server value; HotkeyHelp/HelpDrawer/Learn
  show `Ctrl+Shift+` bindings; TimeMachine diff resets on reopen; PendingReview
  countdown ticks per-second; README/SHARE/glossary copy corrected.

## [0.1.0] — 2026-04-26 (M0–M9 paper-ready, live-eligible)

### Added — Phase 1 · Foundation (Steps 1-10)
- Repo scaffold + `pyproject.toml`, `Makefile`, `.gitignore`, `.env.example`
- Alembic baseline migration for 16 tables (`0001_baseline.py`)
- FastAPI factory + lifespan + structlog setup
- WriteQueue (single-writer SQLite serialization with WAL pragmas)
- WebSocket broadcaster (per-client queue, 15s heartbeat, dead-client pruning)
- Vite + React 18 + TypeScript scaffold with Bloomberg-style design tokens
- 11 reusable primitives (StatBlock, KpiBar, Panel, Tabs, Pill, ProgressBar,
  Sparkline, HeatCell, Marquee, KeystrokeHint, DataGrid)
- Singleton WS client (ref-counted, exponential-backoff reconnect)
- Zustand store with caps (SCANNER 50, LOGS 1000, EQUITY 1000, NEWS 200)
- AppFrame + 6 lazy-loaded routes

### Added — Phase 2 · Trading Core (Steps 11-18)
- Alpaca client with REST + WS data + WS trade streams + 406 reconnect +
  circuit breaker
- MarketData facade: ring buffers (5m/15m/1h), streaming Wilder ATR, VWAP,
  relative volume, daily cache, yfinance/Finnhub/Anthropic/Flexis fallbacks
- 4-cap composite RiskSizer + per-tier guardrails + 50bps stop-limit
- PaperExecutor with bracket submission + slippage tracking (>15bps WARN)
- Idempotent reconciler + 6-step KillSwitch
- BotEngine 5s tick loop with first signal (F3 AboveVWAP)
- PaperTradingPage MVP (KPI bar + virtualized trade log + positions)

### Added — Phase 3 · Signal Pack + Regime + Universe (Steps 19-25)
- All 8 alpha factors (F1–F8) + cross-section z-score engine with non-linear
  interactions (momentum × volume, trend × VWAP, momentum × reversal dampener)
- 5-state regime detector (BULL/BEAR/CHOPPY/RISK_OFF/UNKNOWN + BACKTEST)
- Universe selector + incremental rotator (sector cap, liquidity floor, vol band)
- Hard guardrails + 10-gate entry validator + time exits (max-hold + 15:55 ET)
- AnalyticsPage with 6 charts (Equity, Distribution, Signals, Duration,
  Regime, Hourly) + SectorNewsPage with 4×3 heatmap

### Added — Phase 4 · Optimizer + Adaptive Learning (Steps 26-30) **M3 acceptance**
- Grid56 + Grid75Fine ATR/hold sweep
- Walk-forward folds with embargo + drop-fold-if-too-few-trades
- CPCV (Combinatorial Purged Cross-Validation)
- Deflated Sharpe Ratio (Bailey & López de Prado 2014)
- OptimizerRunner: 56-combo sweep + DSR ≥ 0.95 + neighbor robustness ≥ 90%
  + 10-rejection counter
- Adaptive bucket weights with 30-day half-life + Bayesian shrinkage +
  1.5× human-override bonus
- Rolling-100 IC tracker with auto-mute (<-0.02 over 50+) and auto-unmute
  (>+0.05 over 100+)
- Confidence tier (T1/T2/T3/FULL) with soft + hard demotion
- Right-rail OptimizationPanel matching LinkedIn screenshot pixel-for-pixel

### Added — Phase 5 · AI Lab + Polish (Steps 31-44)
- 9-gene Genome with mutation, uniform crossover, tournament selection,
  diversity penalty, elitism
- AlgorithmLab generations every 6 hours, champion auto-promote at 1.05×
- StepperPage with countdown, scanner marquee, positions table, KILL/PAUSE
  confirm modals
- BotLogsPage virtualized stream with module/level/text filters,
  auto-scroll toggle, AI Lab magenta border, 10-rejection sticky banner
- Override capture + Bot-only-vs-Override comparison
- ApiQuotaBar + CacheStats + full /api/health detail
- Daily report (Anthropic Haiku 4.5 with 5-min ephemeral cache)
- 14 hotkeys + cmdk command palette (25+ commands) + HotkeyHelp + ConfirmModal
- Export menu (CSV / XLSX multi-sheet / PNG)
- Simulator engine + Monte Carlo bootstrap (block size 5, 1000 runs default)
  + SimulatorPage with config form + results panel + 95% CIs
- TradingView Lightweight Charts swap for equity curve (~45 KB gz)
- DataGrid 100k+ tuning (auto sortingFn:'basic' on numeric, ramped overscan)

### Added — Phase 6 · Real-Money Safety Harness (Steps 45-53)
- 6-check LiveTradingLock (env / CLI / unlock flag / quiz / kill flag / equity)
- 5-question CLI quiz with 30-day refresh requirement
- IntradayMarginMonitor (post-PDT, with legacy phase-in fallback)
- WashSaleTracker (cross-account, options, §475(f) bypass) + TaxLotTracker
  (FIFO/LIFO with basis adjustments)
- DailyLossBreaker 5-tier auto-shutdown (-2/-3/-5/-7/-10)
- LiveCeilings + live_pre_flight pipeline (8-step fail-fast)
- AuditLogger with hash-chained JSONL + DB rows + verify_chain()
- 30-day pre_live_validation.py harness (6 checks)

### Added — Phase 7 · Production Hardening + Cloud (Steps 54-60)
- SQLite → Postgres migration script with resume support
- AWS CloudFormation (t3.small + RDS Postgres + S3 backup with replication)
- Fly.io fly.toml for cheap WS-native alternative
- systemd unit + backend + frontend Dockerfiles + nginx.conf
- Prometheus metrics registry + /api/metrics text exposition
- Grafana dashboard JSON + alert_rules.yml + alertmanager.yml (Slack)
- backup_to_s3.py with sha256 verification + rolling 14-day local backup_db.py
- OPERATIONS.md with the 50-point pre-live human checklist + ramp-up + emergency
  procedures
- start_live.sh — refuses to launch unless all 5 pre-flight gates pass
  (DELETED in P.95: it exec'd uvicorn on `--host 0.0.0.0` with the empty
  default dashboard password, exposing the whole trading API to the LAN,
  and armed the LIVE unlock flag from `date -u` while the lock reads
  machine-local `date.today()`. Use Settings → "Go LIVE" instead.)
- `live_risk_per_trade_pct` defaulted to 0.0025 (0.25%) for first week per Step 60

### Notes
- All plan §11.2 risks are addressed in code or runbook.
- Token budget for build matches plan estimate (≥ 400k tokens).
- M3 acceptance gate (Step 30) explicitly marked; M9 live-eligible after
  the 50-point checklist clears (Step 59).
