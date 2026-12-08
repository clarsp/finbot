# Finbot configuration reference

Finbot has three configuration layers. Values later in this list do not generally override earlier layers; they control different parts of the application.

1. **Environment and `.env.config`** configure providers, credentials, storage and process behavior.
2. **Persisted application settings** in SQLite configure automation, scheduling, AI research and API logging.
3. **Agent rules** in SQLite configure research, strategy, risk and execution decisions.

Secrets belong in the hosting provider's secret store or an uncommitted `.env.config`. Restart the workload after changing host-injected environment variables. Settings saved through the interface are read at runtime where supported.

## Execution modes

| Setting | Default | Purpose |
|---|---:|---|
| `FINBOT_BROKER_PROVIDER` | `dummy` | `dummy` runs local simulation; `etoro` enables the eToro demo workflow. |
| `ETORO_DEMO_TRADING` | `true` | Required for eToro demo access. Live order routing remains blocked in code. |
| Persisted `demo_automated_trading_enabled` | enabled on new databases | Allows approved candidates to proceed automatically to fresh broker checks and demo submission. |
| `FINBOT_PORTFOLIO_ACCOUNT_SOURCE` | `paper` | Selects the account used for displayed capital snapshots. |

## Research and AI

| Setting | Default | Purpose |
|---|---:|---|
| `FINBOT_NEWS_PROVIDER` | `yfinance` | News provider used by the active workflow. |
| `FINBOT_RESEARCH_PROVIDER` | `yfscreen` | Candidate discovery provider. |
| `FINBOT_NEWS_INTERVAL_SECONDS` | `3600` | Background Yahoo news-fetch interval; minimum 60 seconds. |
| `FINBOT_NEWS_SYMBOL_LIMIT` | `40` | Maximum screened symbols used for news discovery. |
| `FINBOT_NEWS_TICKERS` | empty | Optional comma-separated fallback discovery symbols. |
| `FINBOT_RESEARCH_MAX_CANDIDATES` | `8` | Maximum companies receiving full analysis in one cycle; range 1–20 in the UI. |
| `OPENAI_API_KEY` | empty | Enables OpenAI research when the persisted AI switch is also enabled. |
| `OPENAI_BASE_URL` | OpenAI API | OpenAI-compatible endpoint. |
| `OPENAI_MODEL` | `gpt-4o-mini` | Model used for research analysis. |
| `OPENAI_ADMIN_KEY` | empty | Optional organization usage/cost synchronization. |
| `OPENAI_ORGANIZATION_ID` | empty | Organization used with the admin key. |

The research schedule, suspension time and AI-enabled switch are persisted in SQLite and managed under **Research Actions** and **AI research settings**.

The news cycle stops issuing OpenAI research requests for the rest of that cycle
after the first rate-limit response. The affected and remaining candidates are
recorded as research-unavailable, with safe HTTP status, provider error code,
request ID and rate-limit headers when supplied. This prevents a single 429
from causing a request for every candidate; it cannot restore exhausted provider
quota. Related Yahoo tickers are considered only when they also appear as a
primary ticker in the current discovery batch.
The dashboard displays the latest OpenAI research error and provider code until
a successful OpenAI response is recorded. Reloading refreshes the display only;
the worker retries on its normal schedule.

## eToro

| Setting | Default | Purpose |
|---|---:|---|
| `ETORO_API_BASE_URL` | `https://public-api.etoro.com` | Public API host. |
| `ETORO_API_KEY` | empty | Public API key. |
| `ETORO_USER_KEY` | empty | User key sent with authenticated requests. |
| `ETORO_USER_AGENT` | browser-compatible value | User-Agent sent on every eToro request. |
| `ETORO_DEMO_ACCOUNT_ID` | empty | Optional explicit demo account identifier. |
| `ETORO_MAIN_ACCOUNT_ID` | empty | Read-only main-account identifier; live execution stays disabled. |
| `ETORO_API_DEBUG_LOGGING` | `false` | Initial masked request/response logging preference. The UI persists its current value in SQLite. |

## Risk and portfolio environment limits

| Setting | Default | Purpose |
|---|---:|---|
| `FINBOT_RISK_PER_TRADE_PCT` | `0.005` | Planned stop risk per new trade as a fraction of verified equity. |
| `FINBOT_MAX_TOTAL_RISK_PCT` | `0.02` | Maximum aggregate planned stop risk. |
| `FINBOT_MAX_GROSS_EXPOSURE_PCT` | `1.0` | Maximum gross notional exposure relative to equity. |
| `FINBOT_MAX_OPEN_POSITIONS` | `30` | Maximum verified broker positions. |
| `FINBOT_STARTING_CAPITAL` | `10000` | Local simulation starting capital. Broker mode uses verified broker snapshots where available. |

## Agent rules

Agent rules are edited in the sidebar and persisted in SQLite. The interface displays the current value and help text.

### Researcher

- `enabled`, `allowed_sectors`, `max_fetch_per_cycle`
- `include_market_fundamentals`, `default_leverage`

The active eToro news workflow discovers candidates dynamically. Some legacy researcher fields are hidden there because they apply only to local simulation.
`min_confidence` is retained in saved configurations but does not gate research
or market-selected direction.

### Strategist

- Recent trend, auto-confirm and volume-confirmation controls
- Combined direction evidence score and separation thresholds
- Session timing and structure context
- Strong/weak fundamental reference thresholds
- Integer default and maximum leverage

Researcher-confidence thresholds, company-specific-news toggles, mixed-trend
reversal toggle and v3 conditional-mean-reversion confidence/ATR values remain
stored for compatibility, but are not editable or used for current decisions.
V7 selects directional LONG/SHORT from combined market evidence; an entry that
opposes recent trend needs measured post-news confirmation. Exchange-local market
session, SMA trend and ATR are evidence; session timing does not independently
create direction.

### Risk Manager

- `risk_per_trade_pct`, `max_total_risk_pct`, `max_gross_exposure_pct`, `max_open_positions`
- Single-position, sector and stressed-gap exposure limits
- `stop_atr_multiple` and `target_reward_risk`
- `structure_targets_enabled` (default true): cap targets before daily swing zones and weekly/monthly highs/lows; preserve stops and require positive net target payoff for new entries
- Directional and mean-reversion maximum holding periods
- Estimated round-trip and financing costs

### Execution

- `enabled`, `allowed_side`, `max_trades_per_cycle`
- `max_order_units` (default 5)
- `max_order_spend_usd` (default $200 account capital/margin)
- `max_research_age_hours`
- `analysis_retention_days`

## SMTP notifications

| Setting | Default | Purpose |
|---|---:|---|
| `FINBOT_TRADE_EMAIL_ENABLED` | `false` | Send after an eToro demo submission is acknowledged. |
| `FINBOT_SMTP_HOST`, `FINBOT_SMTP_PORT` | empty, `587` | SMTP server. |
| `FINBOT_SMTP_SECURITY` | `starttls` | `starttls`, `tls`, or `none`. |
| `FINBOT_SMTP_USERNAME`, `FINBOT_SMTP_PASSWORD` | empty | Optional SMTP authentication. |
| `FINBOT_SMTP_FROM` | empty | Sender address. |
| `FINBOT_TRADE_EMAIL_TO` | empty | Comma, semicolon or line-separated recipients. |
| `FINBOT_TRADE_EMAIL_ATTACH_JSON` | `true` | Attach sanitized lifecycle evidence. |
| `FINBOT_SMTP_TIMEOUT_SECONDS` | `20` | Connection timeout. |
| `FINBOT_TRADE_EMAIL_SUBJECT_PREFIX` | `[Finbot]` | Email subject prefix. |

## Database, backup and hosting

| Setting | Default | Purpose |
|---|---:|---|
| `FINBOT_DB_PATH` | repository DB; `/data/finbot.db` in Compose | Active SQLite database. Compose uses Docker-managed `finbot_data` at `/data`; repository `data/` is not the live database. Use local or persistent block storage, never S3 as a mounted SQLite filesystem. |
| `FINBOT_S3_BACKUP_ENABLED` | `false` | Enable periodic consistent SQLite snapshots. |
| `FINBOT_S3_PROVIDER` | `s3` | `s3` or `tigris`; Tigris defaults to its S3 endpoint and region `auto`. |
| `FINBOT_S3_BUCKET`, `FINBOT_S3_PREFIX` | empty, `finbot` | Snapshot destination. |
| `FINBOT_S3_BACKUP_INTERVAL_SECONDS` | `3600` | Backup interval; minimum 60 seconds. |
| `FINBOT_S3_RESTORE_MODE` | `if_missing` | Preserve existing DB/WAL. Legacy `if_newer` now behaves identically; `always` requires explicit cold overwrite. `never` disables restore. |
| `FINBOT_S3_RESTORE_REQUIRED` | `false` | Fail startup when the required restore cannot complete. |
| `FINBOT_S3_ENDPOINT_URL` | empty | Optional S3-compatible endpoint. |
| `FINBOT_S3_SERVER_SIDE_ENCRYPTION` | `AES256` | S3 encryption mode. |
| `FINBOT_S3_KMS_KEY_ID` | empty | KMS key when using `aws:kms`. |
| `AWS_REGION` / `AWS_DEFAULT_REGION` | SDK default | S3 region. |
| `STREAMLIT_PORT` | `8501` | Internal Streamlit port. |
| `ENABLE_HTTPS` | Compose: `true`; image/Python: `false` | Direct local TLS with a persistent self-signed certificate. On Fly, keep false and terminate TLS at Fly Proxy. |
| `FINBOT_TLS_CERT_DIR` | Compose: `/data/certs`; Python: `./certs` | Local certificate/key directory; certificates include localhost and loopback IPs. |
| `FINBOT_PUBLIC_HTTPS` | `false` | Set true behind a trusted HTTPS ingress such as Fly; enables Secure session cookies even when internal Streamlit uses HTTP. |
| `FINBOT_LOG_TO_STDOUT` | Compose: `true` | Send scheduler logs to container stdout. |
| `FINBOT_LOG_LEVEL` | `INFO` | Backup/logger verbosity. |

## Authentication

| Setting | Purpose |
|---|---|
| `FINBOT_USERNAME` | Initial administrator username. |
| `FINBOT_PASSWORD` | Required initial administrator password. Use a hosting secret. |

Additional users, administrator roles, passwords and login sessions are stored in SQLite.

## Historical evaluation cost inputs

`FINBOT_BACKTEST_SPREAD_BPS_PER_SIDE`, `FINBOT_BACKTEST_COMMISSION_BPS_PER_SIDE`, `FINBOT_BACKTEST_FINANCING_ANNUAL_PCT`, `FINBOT_BACKTEST_FX_BPS_PER_SIDE`, and `FINBOT_BACKTEST_MAX_DRAWDOWN_PCT` configure historical evaluation assumptions. Historical evaluation remains informational and does not authorize or block demo orders.

## Deprecated or incomplete integrations

`NEWS_API_BASE_URL` and `NEWS_API_KEY` belong to the inactive generic news boundary. IBKR host, port, client and account fields are retained for future/read-only configuration; the active strategy does not submit IBKR orders.

## Shadow comparison and target ceiling

These are Risk Manager agent rules, edited in the existing Agent rule editor.
They are captured in each new plan; changing settings does not rewrite an active
comparison or existing broker protection.

| Rule | Default | Meaning |
|---|---|---|
| `max_target_atr_multiple` | `3.0` | Initial directional target ceiling, before support/resistance caps. Initial distance is the smaller of this and stop ATR × target reward/risk. |
| `shadow_tracking_enabled` | `true` | Enroll new approved directional fills. Existing comparisons continue when enrollment is disabled. |
| `shadow_stop_atr_multiples` | `[2, 3]` | Alternative stop distances compared with the 1.5 ATR production baseline; quantity is reduced for wider stops to preserve initial stop risk. |
| `shadow_target_atr_multiples` | `[1, 2]` | Alternative target distances before saved entry-time structure caps. |
| `shadow_horizons_hours` | `[168, 336]` | Additional calendar holding limits; production holding time is always included. |

SMTP uses the configured timeout for connection/authentication and at least 60
seconds while transferring a report and waiting for DATA acceptance. Notification
records distinguish all/partial recipient acceptance. An accepted message has a
Message-ID for mail-server tracing; SMTP acceptance does not confirm inbox
placement. Ambiguous timeouts are not automatically retried, to avoid duplicate
messages.

In local Compose, `FINBOT_ENV_CONFIG_PATH=/data/runtime.env` persists UI-saved
SMTP overrides on the named volume. Host `.env.config` still supplies initial
secrets through Compose. SMTP reloads persisted overrides at send time, so a
rebuild does not silently revert recipient changes. Keep this file private;
UI writes use mode 0600 and atomic replacement.

Directional production now defaults to `structure_target_mode=range_boundary`.
Risk Manager's `structure_range_months=1` includes the current month and one
preceding calendar month. LONG uses the highest high in that range; SHORT uses
the lowest low, buffered inward by 0.1 ATR. `structure_range_weeks=4` supplies a
weekly fallback. Earlier nearby levels remain visible in target evidence.
Selecting `nearest` restores the previous production cap. These controls do not
raise the initial maximum ATR target or bypass entry checks. The 1/2 ATR shadow
alternatives deliberately retain the earlier nearest-level selection; saved
plans are not rewritten.

## Broker action recovery

Position Manager rules `recovery_max_attempts` (3), `recovery_initial_check_seconds` (60), `recovery_max_check_seconds` (900), and `recovery_escalate_hours` (2 business hours) control durable per-action recovery. The maximum check interval precedes jitter; weekend close/entry checks wait at least 900 seconds, and broker Retry-After can extend any wait. These are per-action controls, not a shared API budget. Changing them does not bypass unknown-outcome protection or authorize repeat closes. Attention is displayed in Oversight and trade details; it does not send an additional email.

## Position Manager and Performance Analyst rules

Recovery controls now belong to `position_manager`. On the first upgrade, saved `execution.recovery_*` values move to the new owner; subsequent startups preserve Position Manager settings. Position Manager is required for broker safety and cannot be disabled through the rule editor. Execution retains entry limits, allowed sides and freshness controls. Legacy clients writing recovery-only Execution settings are redirected to Position Manager.

`performance_analyst.enabled` enables local daily/weekly advisory reports; `minimum_closed_positions` defaults to 20 (integer 5–1000). Review periods use Europe/Stockholm calendar boundaries. A 15-minute worker check makes completed-period reviews available shortly after midnight or restart. Reports do not tune settings, place orders or send additional email. There is still no shared API budget.

## Weekend controls

Under **Research Actions**, configure `weekend_pacing_enabled` (true), `weekend_trading_enabled` (false), `weekend_research_minutes` (360), `weekend_news_minutes` (360), `weekend_maintenance_minutes` (15), and `timezone` (Europe/Stockholm). Values persist as `research_schedule_*` keys in SQLite, alongside the existing automatic interval and suspension. Minute intervals accept integers 1–1440; the timezone must be an IANA name. Turning off reduced pacing does not turn on weekend entries. Saving mode/weekday interval alone preserves weekend options. Urgent protection/uncertain-order states retain one-minute maintenance even if a longer routine interval is configured.

Configuration audits are now owned by Position Manager (daily local check and manual action under Position management), with latest-50 scope. Historical path analysis and its batch controls are under Performance reviews; individual trades retain shortcuts. These historical-data requests are on demand only and do not bypass weekend entry controls or send broker orders. Existing frozen reports remain unchanged; new reviews consume saved audit/analysis evidence.

## Shared profiles and login permissions — 18 October 2026

The active trading runtime is now named **Finbot shared demo**. User memberships grant viewer, operator or owner access independently of platform-admin status. Existing admins retain shared-profile owner membership; new normal users default to viewers, with an explicit shared-access selection during registration. Platform admins can suspend/reactivate accounts; suspension revokes sessions without stopping the shared trading workflow. The last active platform admin and last active profile owner are protected.

The active profile is visible in the dashboard. All signed-in users can manage their own login, create inactive draft profile/account/connection metadata, and share owned profiles. Broker/SMTP/AI credentials remain platform-admin-only. Backend action checks and guarded cached reads enforce roles, account suspension and profile access. Existing trading records are tagged to profile 1 without changing their policies or broker actions.

Only the original shared profile can run or display trading data. Draft profiles are deliberately blocked from independent trading and from showing the shared profile's data as their own. Full broker/account isolation, additional adapters, per-profile workers and secret storage remain parked. [MULTITENANCY.md](MULTITENANCY.md) records the implemented boundary and contains a copy/paste prompt for that uplift.


### Tigris database backups (18 October 2026)

S3-compatible Tigris support uses private bucket `datadb`, endpoint
`https://t3.storage.dev`, region `auto`, prefix `finbot/shared-demo`.
Configure credentials in local `.env.config` or Fly Secrets. Periodic validated
Compressed SQLite snapshots run every 3600 seconds, with a final best-effort shutdown
snapshot. Existing local data wins at startup; only a missing database is
restored automatically. Restored snapshots pause new automated entries.
Admin sidebar **Database backup** provides status and isolated verification.
See [HOSTING.md](HOSTING.md) for settings, recovery and Fly deployment details.

GUI trading rules, schedules, users and profile memberships are database data.
Environment configuration supplies deployment settings and external credentials.
Injected environment values win over missing-value file defaults; GUI credential
updates affect the web process, and SMTP specifically reloads its runtime-file
overrides on send. Restart/recreate processes after changing host environment
settings. A SQLite backup does not carry those separate secrets to Fly.

## Which settings live where?

A GUI field is not necessarily stored in SQLite. Current storage is:

| Data | Local source of truth | Fly equivalent | Included in SQLite backup? |
|---|---|---|---|
| Users, password hashes, memberships, session signing state | SQLite | Same restored SQLite on volume | Yes |
| Agent rules, research schedule, AI/order toggles, starting capital | SQLite | Same SQLite | Yes |
| GUI-saved broker/API settings, selected portfolio, environment-based strategy fields | Runtime file; web process is updated on save | `/data/runtime.env` on volume, or injected app configuration | No |
| GUI-saved SMTP settings | Runtime file, reloaded for every send | Same runtime file, with missing values supplied by Fly Secrets/env | No |
| Locally supplied API keys and SMTP password | Ignored `.env.config`, injected by Compose | Fly Secrets | No |
| Standard ports, paths, TLS, backup bucket and interval | Compose / env configuration | Retired Fly manifest (archived) | No |

Under local Docker, the GUI runtime file is **/data/runtime.env**, not the host
repository's **.env.config**. It is a mode-600 plaintext file on the volume.
In a direct host run, the default GUI path is the repository `.env.config`.
The live GUI does not edit Fly's secret vault or the host Compose env file.

General backend startup precedence: injected environment wins; runtime-file
values fill missing keys. Saving GUI fields updates the web process immediately,
but the scheduler is a separate process. For general broker/strategy settings,
restart/recreate it and ensure a conflicting injected value is not masking the
runtime preference. SMTP is an explicit exception: runtime-file SMTP/email
values override injected values and are reloaded for each send.
Agent-rule/schedule controls saved in SQLite are read through their database APIs.

Fly Secrets override same-name TOML env entries. Do not configure the same key
in multiple places unnecessarily. Set stable hosting defaults in TOML, credentials
in Fly Secrets, and trading controls in their existing GUI/database workflow.
Do not remove an environment key merely because a similar GUI field exists:
some of those GUI fields save to runtime.env, and some file keys still supply
fallback credentials to that file.

Local cleanup on 18 October removed only these superseded host entries:
`FINBOT_STARTING_CAPITAL`, `FINBOT_TRADE_EMAIL_ENABLED`,
`FINBOT_TRADE_EMAIL_TO`, `FINBOT_TRADE_EMAIL_ATTACH_JSON`,
`FINBOT_SMTP_HOST`, `FINBOT_SMTP_PORT`, `FINBOT_SMTP_SECURITY`,
`FINBOT_SMTP_USERNAME`, `FINBOT_SMTP_FROM`.
Their effective values already exist in SQLite or runtime.env.
All actual API/SMTP credentials and still-consumed environment settings remain.
See [HOSTING.md](HOSTING.md) for the prepared Fly migration.

## Closure emails and weekly realized results

The **Closed trades** view provides period selection, winning-trade gains,
losing-trade losses, net realized P/L, trade details, a daily chart and CSV export.
It uses unique broker-confirmed positions recorded by Finbot; unrelated account
history that Finbot has not imported is outside its scope. Missing P/L is excluded
from gains/losses and flagged, and fees are not subtracted from broker net twice.

Two additional preferences live in SQLite, not .env or Fly Secrets:
`closure_email_enabled` and `weekly_closed_report_enabled`, both enabled by
default. Operators/owners can change them under **Closed trades → Closure emails
and weekly reports**. The existing SMTP master switch and recipients still apply;
the weekly scheduler also honors the Performance Analyst enabled setting.

Position Manager queues one closure event per broker position after closed
history confirms it. Existing saved closures are baselined on first upgrade and
do not generate historical alerts. Missing broker closure timestamps are marked
unavailable in closure mail and cannot be assigned to a weekly period.

Performance Analyst queues the previous complete Monday–Sunday report on
**Monday 09:00 Europe/Stockholm**, checked every fifteen minutes. A restart later
in the week catches up once for the most recent completed week. The report waits
for a complete broker-history refresh after the week boundary and within the last
24 hours, reusing Position Manager's existing history call. No extra broker
polling is introduced. A generated weekly report freezes the evidence then
available; later broker corrections appear in the current dashboard, not an
automatic resend of the old email.

Delivery uses a durable recipient-level outbox in the same database. Accepted
recipients are not resent when another recipient fails. Safe temporary failures
retry with backoff up to five attempts. An interrupted/ambiguous SMTP DATA send
is marked UNCERTAIN and held for review rather than automatically resent.
Operators can retry definitively FAILED deliveries in the dashboard. SENT means
SMTP acceptance, not proof of inbox arrival. Ordinary process restarts retain
this state; restoring an older disaster-recovery snapshot can roll it back, so
delivery history must also be considered during recovery.

Weekly email includes a closed-trades CSV and, when the existing attachment
preference is enabled, JSON evidence. Closure email includes direction, actual
units, entry/exit prices when known, net P/L and reported fees.


### Scheduled position reassessment (20 October 2026)

Elapsed time never authorizes a close. Forecast horizons set the first review;
review intervals schedule subsequent Position Manager reassessments. Historical
`news_max_hold_hours` and `mean_reversion_max_hold_hours` setting keys remain
compatible, but the GUI labels them review intervals (48h / 24h defaults).
`holding_hours` remains a cost-estimation/shadow horizon, not an enforced expiry.

Due reviews reuse the normal quote and broker protection snapshot, saved company
research, and fresh completed daily bars. Risk Manager reviews target alignment.
Trend mismatches remain advisory. Fresh structural opposing research and post-fill
sizing breaches may authorize closure only through the conservative net-profit guard. Stale or missing evidence
schedules a bounded follow-up. No extra AI cycle or automatic SL/TP movement is
introduced. Configured stops/targets remain active exits; explicit user-requested closes remain supported.

Verified open directional and mean-reversion trades migrate once to timing v3;
closed/closing and legacy trades are preserved. The old age-only exit is removed
from execution even for restored older policies. Reassessments appear in one
lifecycle step with a dated evidence trail. Frozen shadow time-exit experiments
remain unchanged and are counterfactual observations, not live close orders.

### Exit policy override — 21 October 2026

Elapsed time is advisory only. News/thesis and post-fill sizing reviews may authorize a discretionary close only when the net-profit guard passes. Configured SL/TP and explicit user closures remain available. Losing discretionary exits are blocked; market execution can still differ from a positive estimate.

### Position Manager review safeguards

| Rule | Default | Meaning |
|---|---:|---|
| `profit_review_exits_enabled` | true | Permit guarded profit exits for a current news/sizing reason. |
| `profit_exit_min_net_usd` | 1.0 | Minimum conservative estimated net profit in USD. |
| `profit_exit_min_margin_pct` | 0.5 | Percentage of actual margin; use the larger floor. |
| `profit_exit_slippage_bps` | 10 | Reserve on notional; at least two current spreads across units. |
| `pending_entry_max_minutes` | 60 | Validity period before requesting cancellation of a proven unfilled pending entry. |

These are persisted agent rules in the existing GUI. No additional environment variables are required. Every discretionary submission/retry refreshes the broker position, current quote and exchange-session evidence. Missing evidence blocks it. See [POSITION_MANAGEMENT.md](POSITION_MANAGEMENT.md) for the full policy and broker cancellation contract.

## Research instrument identity

Research prompt `news_instrument_identity_v2` explicitly identifies the target instrument. Company targets receive company financial-analysis instructions; the supported S&P 500 instruments receive index-specific instructions instead. A broad-market headline does not change a company target into an index assessment. The resolved target identity is retained in the research result for audit.

Neutral-cache fingerprints include the research prompt version, so a prompt correction does not reuse a verdict produced by the previous prompt. Historical lifecycle research is preserved as originally recorded; new scheduled assessments use the corrected prompt. This change does not override research confidence, strategy or execution gates.

## Lifecycle labels and manual rechecks

The dashboard describes preflight-only blocked candidates as **Not submitted · execution blocked**, with capacity constraints shown separately. **Broker pending** is reserved for submitted orders awaiting fill/confirmation; an uncertain submission outcome explicitly requires reconciliation. **Broker rejected** requires saved broker-rejection evidence, rather than a missing quote or an instrument preflight failure. Internal status codes and original audit events remain available unchanged.

**Manual recheck and submit** is for temporary quote/capacity/account-lock blockers that clear while the saved research remains valid. It rechecks execution eligibility and may submit a demo order; it does not rerun research. The control is disabled when research exceeds the configured age limit (24 hours by default). Expired Friday candidates cannot resume on Monday; fresh scheduled or manually initiated analysis must produce a new candidate through the ordinary gates. No automatic retry queue was added.

### Shared demo rule update — 26 October 2026 (trailing replaced 28 October)

- Risk Manager `minimum_reward_risk`: **0**, allowing strictly positive estimated
  net target profit below 1R. The previous default was 1. Targets and stops stay
  unchanged; nonpositive net payoff remains blocked, including after broker costs.
- Position Manager `profit_trailing_enabled`: **true** in the active runtime
  (false by default for other installations). Hourly observed broker P/L peaks
  above $10/$20 arm $3/$5 drawdown exits respectively. This also covers existing
  linked positions, starting from their first observation after activation.
- Existing active discretionary-exit floors remain **$5** and **2% of margin**.
  They do not gate the separately authorized trailing exits.

The earlier dollar trailing policy below is historical. Current ATR variables are
listed in the 28 October section. Its independent news-exit floors still apply.

Earlier profit trailing settings:

| Earlier rule | Historical value |
|---|---:|
| `profit_trailing_interval_minutes` | 30 |
| `profit_trailing_prime_min_usd` | 10 |
| `profit_trailing_major_min_usd` | 20 |
| `profit_trailing_prime_drop_usd` | 3 |
| `profit_trailing_major_drop_usd` | 5 |

Settings changes retain saved peaks and apply to existing tracked positions.

### Private Telegram assistant

The admin sidebar **Telegram bot** configures a private outbound-polling assistant.
It uses the existing worker and OpenAI configuration. `FINBOT_TELEGRAM_ENABLED`
defaults false; the private bot token, sender/chat IDs and mapped Finbot username
are loaded from runtime configuration without restart. See [TELEGRAM.md](TELEGRAM.md)
for setup, available commands, authorization and retry behavior.


### Entry ATR price tracking — 28 October 2026

Position Manager now uses `profit_trailing_prime_arm_atr=0.5`,
`profit_trailing_major_arm_atr=1.0`, `profit_trailing_prime_retreat_atr=0.15`
and `profit_trailing_major_retreat_atr=0.25`, with configurable
`profit_trailing_interval_minutes=30`. Arming is strictly above the threshold;
a retreat at or beyond the threshold requests closure after a fresh identity
and executable quote check. LONG measures bid minus entry and follows the
highest bid; SHORT measures entry minus ask and follows the lowest ask, then
closes on an upward retreat. All distances use the ATR14 saved in the entry
policy, frozen alongside actual broker entry in `price_trailing`. Size, margin,
leverage and cash P/L do not affect the price trigger. Missing/invalid entry ATR
or quotes withhold this discretionary exit; broker protection remains active.
Existing open positions start new observed price peaks at activation; legacy
`profit_trailing` dollar history and closure evidence remain unchanged. Current
settings replace the four legacy USD trailing fields. The independent news-exit
net USD/margin floors and broker SL/TP retain their existing behavior.

Streamlit shows ATR field tooltips and recorded tracking state. Telegram exposes
the new ATR settings and recorded price triggers. The reporting export includes
shared labels/help/units; finbotdashboard shows snapshot time, current imported
ATR rules and accessible tooltips, identifying older snapshots explicitly.

### ATR exit mechanism

Position Manager `profit_trailing_mode` is an enum: `scheduled` (default/current)
or `broker` (optional native trailing, not activated). The existing enable flag,
entry-ATR arming/retreat values and scan interval apply to both modes. The GUI
uses a labelled selector with help; Telegram accepts, for example,
`/set position_manager profit_trailing_mode "scheduled"`. The shared reporting
metadata also describes the mode. Broker mode continues scheduled verification
and uses scheduled exits as fallback until native protection is confirmed.
See POSITION_MANAGEMENT.md for tighter-stop retention, pending-update recovery
and the demo validation required before activation.

### Profit protection arming (30 October 2026)

Position Manager now offers `profit_trailing_arming_basis`: `amount` (default)
or `atr`. The effective amount threshold is the minimum of the configured USD
ceiling, a saved-spend-cap percentage (5% prime / 10% major), and a planned-net-
target fraction (50% prime / 80% major). Thus a $200 plan has $10 / $20 spend-
relative ceilings, but a $6 planned target arms at $3 / $4.80. Arming requires
strictly exceeding the effective threshold and has $2 / $4 minimum floors.
Relative arming applies only to version-2 entry policies and requires a current
positive P/L crossing; historical peaks cannot retroactively arm legacy trades.
Legacy amount-mode trades are exempt from trailing arming/closure and retain
their existing broker SL/TP protection.
ATR remains an alternative using
0.5 / 1 entry ATR. Retreat distances
remain 0.15 / 0.25 ATR in either mode. All thresholds are configurable; major
must exceed prime. These are alternative arming modes, not AND conditions.
Existing broker mode and scan interval are preserved. Broker P/L already reflects
sizing/leverage. A basis change resets observations but retains existing native
stops. See POSITION_MANAGEMENT.md for persistence and direction handling.

### Volume-supported qualification (3 November 2026)

Strategist exposes `volume_confirmation_enabled` (true), `volume_min_rvol` (1.5,
range 1–10) and `volume_max_vwap_distance_atr` (0.75, range 0.05–2). Fresh
RVOL/VWAP follow-through confirms recent-trend entries opposing the Researcher
bias; fresh strong opposing tape can defer an entry. Neither behavior changes
confidence thresholds or risk allocation. The historical
`volume_confidence_relaxation` value remains in saved configurations but is
inactive and not editable. Missing/stale confirmation does not create an
ordinary confidence gate; entries that require trend confirmation remain held.
See [volume qualification](LOCAL_MVP.md#volume-supported-directional-qualification--3-november-2026)
for calculation, discovery priority and unchanged reversal/capital limits.

### Recent price direction (3 November 2026)

`strategist.recent_trend_enabled` defaults true and is a validated boolean exposed
through the existing GUI, reporting metadata and Telegram rule interface. It uses
completed daily data already fetched; it has no additional credentials or schema.
Directional recent evidence owns entry bias; company metrics are contextual on that
path. A disabled control or mixed/unavailable recent direction uses the legacy
news/SMA path and is explicitly identified in decision text. RVOL/VWAP timing for
news/trend disagreement remains distinct from optional volume confidence relief.
See [recent price direction](LOCAL_MVP.md#recent-price-direction--3-november-2026).

### Short-horizon structure and speed (5 November 2026)

Completed daily bars now supply SMA5/SMA14 direction. LONG normally requires
`close > SMA5 > SMA14`; SHORT uses the symmetric inverse. Entry is also deferred
when less than 0.75 ATR remains to confirmed daily resistance (LONG) or support
(SHORT), unless the measured-reversal workflow confirms a new setup.

Yahoo beta and ATR percentage contribute only a capped opportunity-speed
ranking component. They never select direction or relax a failed gate. Beta
above 1.5 reduces Risk Manager allocation, with a 0.5 minimum multiplier.

The existing Yahoo five-minute OHLCV request now also retains intraday EMA9/20,
three-bar range structure, opening range, VWAP slope, directional candle volume,
gap from the prior session, and session time remaining. When these richer fields
are present, volume confirmation requires them to agree with LONG or SHORT; old
or unavailable evidence remains explicit and cannot supply that confirmation.
Ordinary entries wait for 15 completed session minutes and require at least 30
minutes before the regular close. Current-session relative performance versus
SPY is recorded when available but remains observational pending outcome data.

### Evidence aggregation and research reuse (5 November 2026)

New Strategist events retain one canonical `candidate_context`; repeated trend,
quote, fundamental and gate subtrees use immutable event-local `evidence_ref`
paths. Risk events similarly retain one daily structure and broker instrument.
Only six weekly and three monthly periods are retained because the configured
target rules cannot select older periods.

Research results are content-addressed and may be reused for six hours when the
selected headlines, fundamentals, model and prompt version are identical.
Neutral reuse expires after two hours. Changed headlines or fundamentals
invalidate reuse. Quote, intraday, Strategist, Risk and broker eligibility data
are always refreshed. Reuse records the source hash and count; the immutable
research payload is stored once in `evidence_blobs`.

`strategist.trend_auto_confirm_enabled` (boolean, default true) is labeled
**Auto-confirm trend entries**. ON lets the Strategist automatically confirm valid
measured entries. OFF holds entries needing confirmation, rather than bypassing
confirmation. Available in the existing agent sidebar, reporting metadata and
Telegram `/set strategist trend_auto_confirm_enabled false`. The execution/demo
master switches and all risk limits remain independent.

Recent-trend entries opposing Researcher bias require fresh RVOL/VWAP
follow-through; entries opposing the recent trend require measured post-news
reversal evidence. Entries aligned with both do not need extra confirmation.
Legacy Researcher-confidence thresholds, company-news toggles and the mixed-trend
reversal toggle remain stored for compatibility but cannot be edited or used to
change current decisions.
