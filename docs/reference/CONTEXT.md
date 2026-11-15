# Current session handoff — 15 November 2026

**Runtime versions:** Finbot application `7`; entry workflow `news_reaction_v7`. The single source of truth is [app_version.py](../../app_version.py). Submitted trade rows store both versions. The existing Compose service was rebuilt and recreated on 15 November; it is healthy and the running process reports application `7` / workflow `news_reaction_v7`.

Read [the project README](../../README.md) first. Then inspect `git status` and preserve all existing edits. Read only task-relevant reference pages. This file is the current handoff; dated deployment notes are preserved in [IMPLEMENTATION_HISTORY.md](IMPLEMENTATION_HISTORY.md).

## Runtime

The documented active setup is one local Docker Compose worker and dashboard at `https://localhost:8501`. Its database is `/data/finbot.db` inside external volume `finbot_migrated_20261022`. Verify runtime state before operational changes. Do not start another worker, inspect the live SQLite database from macOS, or use `docker compose down -v`. Fly compute and its volume were retired. eToro is a demo/reference broker; live orders are blocked. Preserve broker ownership on existing trades and actions.

## Current workflow contract

- Intended contract: Researcher records the relevant catalyst, evidence, and its own bias; Strategist makes the first actual LONG/SHORT/HOLD decision from the market reaction and company context; Risk assesses only the chosen direction and never reverses it.
- Current v7 source implements combined direction evidence: completed post-news movement, fresh candle/tape structure, directional volume, recent trend, short-term averages and multi-horizon support/resistance are scored together and saved with group/threshold evidence. Researcher bias contributes only weak context and cannot satisfy the independent market evidence requirement. Nearby structure reduces conviction but does not veto direction. Neutral/low-confidence Researcher output can continue; unavailable or explicitly irrelevant research remains a terminal evidence failure.
- Risk Manager assesses the chosen side, including breakout confirmation, protection, structure, cost-inclusive payoff, exposure and account limits. It may step leverage down within the Strategist's ceiling; it does not reverse direction or tighten the stop to manufacture approval.
- Execution preflight `ready` means readiness for fresh final checks, not that an order was submitted. Submission performs fresh quote/strategy/risk checks and records broker acknowledgement or uncertainty.
- Position Manager owns submitted trades and held-position lifecycle. Performance Analyst is advisory.
- Structure proximity is multi-horizon evidence. Nearby support/resistance is not by itself a directional veto. Risk evaluates targets and payoff against measured structure. Unknown broker symbols remain fail-closed until exact mappings are verified.

See [LOCAL_MVP.md](LOCAL_MVP.md) for full rules and configuration behavior, [BROKER_ARCHITECTURE.md](BROKER_ARCHITECTURE.md) for broker semantics, and [POSITION_MANAGEMENT.md](POSITION_MANAGEMENT.md) for post-submission ownership.

## eToro rejection investigation boundary

Static adapter review shows distinct preflight eligibility failures (`request_sent=false`), definitive API refusals after submission, and uncertain transport outcomes. These must not all be counted as broker rejections. Only the CVX → CVX.US identity has a verified alias in source; other ticker suffixes are deliberately not guessed. This session did not inspect runtime lifecycle rows or the active database, so it cannot establish why a particular day's candidates failed or justify adding aliases. A follow-up runtime review must use the application's lifecycle reports or approved in-container diagnostics and classify each failure by stage and `request_sent` before changing symbol mappings.

## Workspace state at handoff

The current deployment is v7 with combined market evidence direction, Risk-owned breakout assessment, lower permitted leverage trials, and no per-trade reward/risk minimum by default. News-triggered candidate discovery remains intentional.

The reporting exporter now preserves a compact decision summary for oversized lifecycle events, including company fundamentals, observed volume context, volume-confirmation outcome and fundamental alignment when available. `reporting_truncated` still marks other omitted nested evidence; full event evidence remains in Finbot. This source update has not yet been deployed to the dashboard feed.

Read-only in-container check after deployment: active Risk rules report `minimum_reward_risk=0.0`, and the one-time `news_reaction_v6_reward_risk_migration` marker is complete.

The workspace may contain pre-existing user changes. Preserve them. Do not access the active SQLite volume from macOS or launch a second worker. The documented test command is `.venv/bin/python -m unittest discover -s tests`.

## Session start checklist

- Read README, this handoff, and `git status`.
- Check the relevant reference docs before changing workflow behavior.
- Keep agent responsibilities explicit: Researcher bias → Strategist decision → Risk approval/sizing → Execution preflight and fresh submission checks → Position Manager.
- Do not query the active database from the host or run a second trading worker.
- Update this file when source/deployment state materially changes; record dated historical work in IMPLEMENTATION_HISTORY rather than letting this handoff grow stale.
