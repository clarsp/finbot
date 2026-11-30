# Finbot 7

**Application release:** `7` · **Entry workflow:** `news_reaction_v7` · **Strategy:** version 7. These are sequential project versions, not semantic-version numbers. The application version is defined in [app_version.py](app_version.py); submitted trade records retain both application and strategy versions. The dashboard displays the versions loaded by the running process.

## Objective and current scope

Finbot is a **news-triggered, short-horizon trade analysis system** for stocks and ETFs. News is the catalyst to investigate a company and its likely near-term price reaction. Company fundamentals help assess the strength and relevance of that catalyst; they do not override what the market is doing. The Strategist should decide whether the news supports LONG or SHORT after checking whether recent price action, support/resistance, completed-bar direction such as SMA5/SMA14, volume, and post-news reaction support a timely entry. Risk then checks whether the selected trade has a viable protective stop, target, positive estimated net payoff after costs, and acceptable portfolio exposure. HOLD or rejection is a valid result; the goal is selective trades with better odds of near-term success, not a high trade count. Success rates and positive net expectancy have not been established. Finbot is a demo experiment; live eToro orders are blocked.

This is an analytical workflow triggered by news, not a continuous trend scanner or a promise to trade every news item. The current directional review cadence defaults to 48 hours and can be shortened by the Researcher's forecast horizon. Elapsed time schedules reassessment; it does not force a day-end close. So “day-trader-like” describes the selective, near-term analytical intent, not a strict intraday-only holding rule.

**Intended direction contract:** the Researcher records its news-based view and evidence; the Strategist's selected direction is the first actual LONG/SHORT signal. The Researcher's view remains useful for comparison and later outcome analysis. Risk Manager evaluates the Strategist's selected side and does not choose or reverse direction.

**Current v7 source flow:** relevant news can proceed to Strategy even when Researcher direction is neutral or confidence is low. Strategist combines completed post-news movement, fresh intraday price action, directional volume, recent trend, short-term averages and multi-horizon support/resistance. Evidence scores, groups and thresholds are recorded; trend and Researcher bias cannot choose a side without market evidence, and nearby levels reduce conviction without acting as a direction veto. Recent-trend countertrades require an identifiable measured post-news reaction; multiple fresh signal groups may strengthen that confirmation. It returns HOLD when evidence is mixed, insufficient or stale. Fresh company-linked after-hours candidates may be deferred for recheck after the configured opening buffer. Risk evaluates the selected side's protection, structure-capped target, net payoff after costs, exposure and sizing, and may reduce leverage; it does not reverse direction. A strictly positive estimated net target and hard loss/portfolio limits remain required, but v7 does not impose a minimum per-trade reward/stop ratio by default.

**Trade-off:** this lets market evidence lead the trade direction, including when it opposes Researcher bias or company fundamentals. It requires observable, sufficiently fresh price evidence and does not claim that the chosen direction predicts a successful trade. If evidence is mixed or stale, the Strategist holds. Version 7 combines evidence groups and records component scores; outcome improvement remains unproven.

**How success should be judged:** prioritize the share of trades that close net positive while ensuring aggregate broker-reported net results remain positive after costs. A stop defines the loss the position is allowed to take; a per-trade target/stop ratio is not a forecast of success and should not substitute for outcome evidence. Track positive-trade rate, average win/loss, aggregate net P&L, drawdown and holding time by Strategist direction, Researcher bias, catalyst/reaction type and framework. Do not claim predictive certainty. Version 7 is deployed; outcome improvement still needs to be established from subsequent results.

## Current agent responsibilities

1. **Researcher** gathers supplied news, company and market context. It returns evidence and an initial directional bias; it does not own the final trade direction.
2. **Strategist** evaluates that bias against company relevance, recent completed price/volume evidence, trend and measured reversal/continuation rules. It owns LONG, SHORT or HOLD and records why. If evidence challenges the initial bias, it assesses the alternate side as well.
3. **Risk Manager** evaluates the Strategist's selected side: quote and account eligibility, protection, structure, costs, payoff, exposure and portfolio limits. It can reduce leverage within the Strategist's ceiling, but cannot choose the direction or tighten a structural stop to force approval. Breakout confirmation is evaluated here from evidence passed by Strategy.
4. **Execution** performs an analysis preflight. A `ready` result means ready for fresh final checks; it is not a broker submission. Immediately before submission, the flow refreshes quote, strategy, account and risk checks, then records broker acknowledgement or pending/uncertain status.
5. **Position Manager** owns submitted positions: fill confirmation, protection, reconciliation, recovery, monitoring and exits. **Performance Analyst** reports historical outcomes and comparisons; it does not change settings or trade.

Research, Strategy, Risk and Execution decisions are distinct lifecycle stages. Missing optional evidence is recorded as unavailable; missing required execution evidence blocks submission. Unknown broker symbols fail closed until an exact mapping is verified.

## Runtime and safety

The active runtime is one local Docker Compose worker. Its SQLite database is `/data/finbot.db` inside the external Docker volume `finbot_migrated_20261022`. Do not launch a second worker, open the active SQLite files from macOS, or run destructive volume commands such as `docker compose down -v`. A direct Python launch may create a separate `./finbot.db`; use Compose for the active application. Live orders are disabled in the eToro adapter.

Credentials and the initial administrator password belong in the ignored `.env.config`. Trading settings are managed in the application and persisted to its active database. Do not print or copy credentials into source or documentation.

## Run locally

```sh
docker compose up -d --build --force-recreate
docker compose logs -f finbot
```

Open <https://localhost:8501>. The local Compose certificate is self-signed. Tests can be run with:

```sh
.venv/bin/python -m unittest discover -s tests
```

Do not start another worker to run tests or inspect the live database. Tests should use temporary databases and mocked external services.

## Fresh-session reading order

1. Read this README for the stable project and runtime contract.
2. Read [CONTEXT.md](docs/reference/CONTEXT.md) for the current source/deployment handoff and working-tree cautions.
3. Check `git status` and preserve existing edits.
4. Read only the relevant reference pages listed below; historical implementation notes are not current operating instructions.

## Reference map

- [Operating contract and strategy/risk rules](docs/reference/LOCAL_MVP.md)
- [Runtime, deployment and backups](docs/reference/HOSTING.md)
- [Environment and persisted configuration](docs/reference/CONFIGURATION.md)
- [Broker ownership and adapters](docs/reference/BROKER_ARCHITECTURE.md)
- [Position lifecycle](docs/reference/POSITION_MANAGEMENT.md)
- [Shared profiles and permissions](docs/reference/MULTITENANCY.md)
- [Lifecycle reports](docs/reference/REPORTING_CONTRACT.md)
- [Current handoff](docs/reference/CONTEXT.md)
- [Dated implementation history](docs/reference/IMPLEMENTATION_HISTORY.md)

See [docs/README.md](docs/README.md) for the full reference index. Keep this README and CONTEXT concise and current; put detailed durable operating rules in the relevant reference page, and date historical notes.
