from recent_trend import recent_trend_note
from agent_rule_metadata import LEGACY_AGENT_RULES
from volume_context import load_volume_context, adjusted_rules, decision_note
from brokers.factory import demo_execution_enabled, account_lease_name
from brokers.contracts import instrument_blockers, validate_runtime_binding
from brokers.quotes import ENTRY_MAX_QUOTE_AGE_SECONDS
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import time
import uuid
from functools import wraps
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from app_version import APP_VERSION
from trading_workflow import VERSION as WORKFLOW_VERSION, MANAGED_VERSIONS, size_order, mean_reversion_setup, reaction_from_bars, exit_reason, select_entry_side, propose_entry_direction, continuation_setup, recent_entry_requirements
import workflow_store
import broker_recovery
import performance_analysis
import outcome_notifications
import position_timing
import position_policy
import native_trailing
import scheduler_policy
from profile_access import AccessControl
import profile_access
import shadow_tracking
from email_notifications import send_trade_execution_email
from market_sessions import build_market_session_context

# Load environment variables from .env.config if it exists
env_config_path = Path(os.getenv("FINBOT_ENV_CONFIG_PATH", str(Path(__file__).resolve().parent / ".env.config")))
if env_config_path.exists():
    with open(env_config_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key, value)

from integrations import (
    create_broker_adapter,
    IntegrationSettings,
    OpenAIResearchAdapter,
    YahooFinanceNewsProvider,
    fetch_company_fundamentals,
    fetch_market_quote,
    fetch_market_trends,
    submit_broker_order,
    validate_trade_price_path,
)
from strategy import (
    BacktestCosts,
    STRATEGY_VERSION,
    configured_symbols,
    evaluate_latest_signal,
    load_daily_bars,
    run_portfolio_backtest,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

DB_PATH = Path(os.getenv("FINBOT_DB_PATH", str(Path(__file__).resolve().parent / "finbot.db"))).expanduser().resolve()
DATASET_PATH = Path(__file__).resolve().parent / "research_feed.json"
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
PROFILE_AVATARS = {
    "account_circle": "Classic",
    "face": "Face",
    "support_agent": "Support",
    "terminal": "Builder",
    "bolt": "Bolt",
    "psychology": "Analyst",
}

DEFAULT_AGENT_RULES: Dict[str, Dict[str, Any]] = {
    "researcher": {"enabled": True, "status": "idle", "min_confidence": 0.6, "allowed_sectors": ["Technology", "Energy"], "max_fetch_per_cycle": 6, "include_market_fundamentals": True, "default_leverage": 2},
    "strategist": {
        "enabled": True,
        "status": "idle",
        "min_confidence": 0.7,
        "direction_evidence_min_score": 1.5,
        "direction_evidence_min_margin": 0.5,
        "direction_evidence_countertrend_min_score": 2.0,
        "recent_trend_enabled": True,
        "trend_auto_confirm_enabled": True,
        "volume_confirmation_enabled": True,
        "volume_min_rvol": 1.5,
        "volume_max_vwap_distance_atr": 0.75,
        "volume_confidence_relaxation": 0.05,
        "fundamental_confirmation_min_confidence": 0.6,
        "countertrend_short_min_confidence": 0.85,
        "countertrend_long_min_confidence": 0.85,
        "conditional_mean_reversion_min_atr_multiple": 1.25,
        "conditional_mean_reversion_min_confidence": 0.7,
        "conditional_mean_reversion_confirmation_atr": 0.2,
        "conditional_mean_reversion_stop_cushion_atr": 0.25,
        "allow_mixed_trend_reversals": True,
        "fresh_boundary_entries_enabled": True,
        "short_term_trend_enabled": True,
        "structure_entry_room_enabled": True,
        "structure_min_room_atr": 0.75,
        "speed_ranking_enabled": True,
        "preferred_beta": 1.0,
        "avoid_opening_minutes": 15,
        "minimum_session_remaining_minutes": 30,
        "strong_fundamentals_min_revenue_growth_pct": 15.0,
        "strong_fundamentals_min_net_profit_margin_pct": 20.0,
        "strong_fundamentals_max_debt_to_equity": 1.0,
        "weak_fundamentals_max_revenue_growth_pct": 0.0,
        "weak_fundamentals_max_net_profit_margin_pct": 5.0,
        "weak_fundamentals_min_debt_to_equity": 2.0,
        "require_company_specific_news_for_fundamental_confirmation": True,
        "require_company_specific_news_for_countertrend_short": True,
        "require_company_specific_news_for_countertrend_long": True,
        "require_current_market_quote": True,
        "default_leverage": 2,
        "minimum_leverage": 2,
        "max_leverage": 3,
        "position_limit": 0.35,
    },
    "risk_manager": {
        "enabled": True,
        "status": "idle",
        "max_drawdown": 0.05,
        "max_volatility": 0.03,
        "exit_on_risk_breach": True,
        "stop_loss_pct": 0.02,
        "openai_trend_review_enabled": True,
        "trend_opposition_min_confidence": 0.8,
        "risk_per_trade_pct": float(os.getenv("FINBOT_RISK_PER_TRADE_PCT", "0.005")),
        "max_total_risk_pct": float(os.getenv("FINBOT_MAX_TOTAL_RISK_PCT", "0.02")),
        "max_gross_exposure_pct": float(os.getenv("FINBOT_MAX_GROSS_EXPOSURE_PCT", "1.0")),
        "max_open_positions": int(os.getenv("FINBOT_MAX_OPEN_POSITIONS", "30")),
        "max_single_position_exposure_pct": 0.10,
        "high_beta_size_threshold": 1.5,
        "high_beta_minimum_multiplier": 0.5,
        "stress_gap_pct": 0.05,
        "max_stressed_loss_pct": 0.10,
        "sector_exposure_enabled": False,
        "max_sector_exposure_pct": 0.35,
        "stop_atr_multiple": 1.5,
        "max_planned_loss_spend_pct": 0.10,
        "max_planned_loss_margin_pct": 0.10,
        "protection_slippage_bps": 10.0,
        "target_reward_risk": 1.5,
        "max_target_atr_multiple": 3.0,
        "shadow_tracking_enabled": False,
        "shadow_stop_atr_multiples": [2.0, 3.0],
        "shadow_target_atr_multiples": [1.0, 2.0],
        "shadow_horizons_hours": [168.0, 336.0],
        "structure_targets_enabled": True,
        "structure_target_mode": "range_boundary",
        "structure_range_months": 1,
        "structure_range_weeks": 4,
        "minimum_reward_risk": 0.0,
        "news_max_hold_hours": 336.0,
        "mean_reversion_max_hold_hours": 336.0,
        "estimated_roundtrip_cost_bps": 10.0,
        "estimated_financing_annual_pct": 8.0,
    },
    "execution": {"enabled": True, "status": "idle", "paper_trading_only": True, "max_trade_value": 2500, "max_trades_per_cycle": 2, "allowed_side": ["LONG", "SHORT"], "max_order_units": 5.0, "max_order_spend_usd": 200.0, "analysis_retention_days": 3, "analysis_archive_retention_days": 7, "operational_history_retention_days": 3, "max_research_age_hours": 24.0},
    "position_manager": {"enforce_cost_inclusive_protection": False,**position_policy.TRAILING_DEFAULTS, "profit_trailing_mode": "scheduled", "profit_trailing_enabled": False, "profit_review_exits_enabled": True, "profit_exit_min_net_usd": 1.0, "profit_exit_min_margin_pct": 0.5, "profit_exit_slippage_bps": 10.0, "pending_entry_max_minutes": 60.0, "recovery_max_attempts": 3, "recovery_initial_check_seconds": 60, "recovery_max_check_seconds": 900, "recovery_escalate_hours": 2.0, "enabled": True, "status": "idle"},
    "performance_analyst": {"enabled": True, "status": "idle", "minimum_closed_positions": 20},
}

INSTRUMENT_NAMES = {
    "AAPL": "Apple Inc.",
    "AMD": "Advanced Micro Devices, Inc.",
    "CL": "WTI Crude Oil Futures",
    "META": "Meta Platforms, Inc.",
    "MSFT": "Microsoft Corporation",
    "NVDA": "NVIDIA Corporation",
    "USOIL": "WTI Crude Oil",
    "SPX500": "S&P 500 Index (Non Expiry)",
    "SPY": "SPDR S&P 500 ETF Trust",
    "VOO": "Vanguard S&P 500 ETF",
    "IVV": "iShares Core S&P 500 ETF",
    "XLE": "Energy Select Sector SPDR Fund",
    "XOM": "Exxon Mobil Corporation",
}
BASE_TAKE_PROFIT_PCT = 0.05
_benchmark_cache = {"until": 0.0, "value": None}


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn



access=AccessControl(lambda:get_connection(),lambda token:validate_session_token(token))


def permission(level):
    def decorate(function):
        def check():
            if level=='admin':access.require_admin()
            else:access.require_profile(level)
        if asyncio.iscoroutinefunction(function):
            @wraps(function)
            async def async_call(*args,**kwargs):
                check();return await function(*args,**kwargs)
            return async_call
        @wraps(function)
        def sync_call(*args,**kwargs):
            check();return function(*args,**kwargs)
        return sync_call
    return decorate

def runtime_broker_adapter(settings):
    conn = get_connection()
    try:
        validate_runtime_binding(conn, settings.broker_provider)
    finally:
        conn.close()
    return create_broker_adapter(settings)


def serialized_account(function):
    @wraps(function)
    async def wrapped(*args, **kwargs):
        access.require_profile('operator')
        async with workflow_store.lease(get_connection, account_lease_name(IntegrationSettings.from_environment())):
            return await function(*args, **kwargs)
    return wrapped


def load_news_reaction(symbol: str, headlines: list) -> dict:
    # Anchor a directly supplied catalyst, not the newest commentary headline.
    now = datetime.now(timezone.utc)
    topic = None
    reports = []
    for category, pattern in [('earnings', r'\b(earnings|results)\b'), ('guidance', r'\b(guidance|forecast|spending)\b'),
            ('regulatory', r'\b(approval|recall|regulator)\b'), ('legal', r'\b(lawsuit|court|settlement)\b'),
            ('transaction', r'\b(merger|acquisition|takeover)\b'),
            ('price_action', r'\b(how low can|sell[- ]?off|slump|plunge|tumble|shares? (?:fall|fell|drop|dropped|slide|slid)|stock (?:falls?|fell|drops?|dropped|slides?|slid|declines?|declined))\b')]:
        for article in headlines:
            if re.search(pattern, str(article.get('title') or ''), re.IGNORECASE):
                timestamp = newest_known_article_time([article])
                if 0 <= now.timestamp()-timestamp <= 86400:
                    reports.append((timestamp, article))
        if reports:
            topic = category
            break
    if not reports:
        return {'available': False, 'reason': 'A dated identifiable catalyst within 24 hours is required to anchor the reaction.'}
    timestamp, article = min(reports, key=lambda item: item[0])
    conn = get_connection()
    try:
        conn.execute('''CREATE TABLE IF NOT EXISTS reaction_anchors (
            symbol TEXT NOT NULL, topic TEXT NOT NULL, event_at REAL NOT NULL,
            article_key TEXT NOT NULL, title TEXT NOT NULL, first_seen_at REAL NOT NULL,
            PRIMARY KEY(symbol,topic))''')
        conn.execute('''INSERT INTO reaction_anchors VALUES (?,?,?,?,?,?)
            ON CONFLICT(symbol,topic) DO UPDATE SET event_at=excluded.event_at,
            article_key=excluded.article_key,title=excluded.title,first_seen_at=excluded.first_seen_at
            WHERE reaction_anchors.event_at<? AND ?=1 AND reaction_anchors.article_key<>excluded.article_key''',
            (symbol.upper(), topic, timestamp, article.get('article_key') or article.get('url') or '',
             str(article.get('title') or ''), now.timestamp(), now.timestamp()-86400,
             int(bool(re.search(r'\b(reports?|posts?|announces?|releases?|raises|cuts)\b', str(article.get('title') or ''), re.IGNORECASE))
                 and not bool(re.search(r'\b(preview|ahead|could|update)\b', str(article.get('title') or ''), re.IGNORECASE)))))
        row = conn.execute('SELECT event_at,article_key,title FROM reaction_anchors WHERE symbol=? AND topic=?', (symbol.upper(),topic)).fetchone()
        conn.commit()
        timestamp = float(row[0])
        anchor_evidence = {'topic': topic, 'event_at': datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
            'article_key': row[1], 'title': row[2], 'source': 'first_recorded_catalyst_report',
            'timing_warning': 'First recorded report time; actual event release time is unverified.'}
    finally:
        conn.close()
    if now.timestamp()-timestamp > 86400:
        return {'available': False, 'reason': 'Recorded catalyst has expired; a distinct new event report is required, not later commentary.',
                'catalyst_anchor': anchor_evidence}
    try:
        import yfinance as yf
        bars = yf.Ticker(symbol).history(period="5d", interval="5m", auto_adjust=True, actions=False)
        return {**reaction_from_bars(bars, anchor_evidence['event_at']), 'catalyst_anchor': anchor_evidence}
    except Exception as error:
        return {"available": False, "reason": f"Post-news price history unavailable ({type(error).__name__})."}


@permission('operator')
def cleanup_stale_analysis() -> dict:
    rules=get_agent_rules()["execution"]
    days = int(rules.get("analysis_retention_days", 3))
    archive_days=int(rules.get("analysis_archive_retention_days",7))
    operational_days=int(rules.get('operational_history_retention_days',3))
    conn = get_connection()
    try:
        preview=workflow_store.purge_archived_analysis(conn,archive_days)
        ids = workflow_store.archive_analysis(conn, days, archive_retention_days=archive_days)
        operational=workflow_store.purge_operational_history(conn,operational_days,apply=True)
        conn.commit()
        return {"archived": len(ids), "retention_days": days,"purged":preview["count"],
                "purged_compressed_bytes":preview["compressed_bytes"],"archive_retention_days":archive_days,
                "operational_rows_purged":operational['count'],"operational_payload_bytes_purged":operational['payload_bytes'],
                "operational_history_retention_days":operational_days}
    finally:
        conn.close()


@permission('operator')
def restore_archived_analysis(trade_id: int) -> None:
    conn = get_connection()
    try:
        workflow_store.restore_analysis(conn, trade_id)
    finally:
        conn.close()


@permission('viewer')
def get_broker_performance() -> dict:
    conn = get_connection()
    try:
        result = workflow_store.broker_performance(conn)
        result["archived_analysis_count"] = conn.execute("SELECT COUNT(*) FROM archived_analysis").fetchone()[0]
        return result
    finally:
        conn.close()


async def manage_etoro_demo_positions(settings=None) -> dict:
    """Compatibility entrypoint; the Position Manager owns account maintenance."""
    return await PositionManagerAgent().manage(settings)


async def _manage_etoro_demo_positions(settings=None) -> dict:
    """Independent maintenance: broker history, fill-based protection and exits."""
    ownership = get_connection()
    adopted = performance_analysis.adopt(ownership)
    ownership.close()
    settings = settings or IntegrationSettings.from_environment()
    if not demo_execution_enabled(settings):
        return {"status": "not_demo"}
    adapter = runtime_broker_adapter(settings)
    recovery = PositionManagerAgent().recovery_manager()
    account, snapshot, history = await asyncio.gather(
        asyncio.to_thread(adapter.get_account_snapshot), asyncio.to_thread(adapter.get_positions),
        asyncio.to_thread(adapter.get_closed_positions), return_exceptions=True)
    if not isinstance(snapshot, dict) or not snapshot.get("available"):
        return {"status": "broker_unavailable"}
    positions = snapshot["positions"]
    # Refresh already-recorded outcomes from the existing history read. No new
    # broker requests, and no unrelated account history is imported.
    if isinstance(history,dict) and history.get('available'):
        conn=get_connection()
        try:
            for completed in history.get('positions',[]):
                position_id=outcome_notifications.pid(completed.get('position_id'))
                if position_id and not any(outcome_notifications.pid(p.get('position_id'))==position_id for p in positions):
                    conn.execute("UPDATE broker_closed_positions SET closed_at=COALESCE(?,closed_at),net_profit=COALESCE(?,net_profit),fees=COALESCE(?,fees),payload=? WHERE position_id=?",
                        (completed.get('closed_at'),completed.get('net_profit'),completed.get('fees'),json.dumps(completed),position_id))
            conn.executemany("INSERT INTO app_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                [('closed_history_synced_at',datetime.now(timezone.utc).isoformat()),
                 ('closed_history_complete',str(bool(history.get('complete',False))).lower())])
            conn.commit()
        finally:conn.close()
    conn = get_connection()
    rows = [dict(r) for r in conn.execute("SELECT * FROM trades WHERE status IN ('SUBMITTING','SUBMITTED_PENDING_RECONCILIATION','OPEN','RECONCILIATION_REQUIRED','EXIT_PENDING','CLOSED_PNL_UNAVAILABLE') AND (broker_order_id IS NOT NULL OR broker_position_id IS NOT NULL OR order_reference IS NOT NULL)")]
    conn.close()
    closed = {str(p["position_id"]): p for p in history.get("positions", []) if p.get("position_id")} if isinstance(history, dict) and history.get("available") else {}
    if isinstance(history, dict) and history.get('available'):
        conn=get_connection()
        try:
            completed_entry_trades=[dict(r) for r in conn.execute("""SELECT t.* FROM trades t
                JOIN broker_actions a ON a.trade_id=t.id AND a.kind='entry'
                WHERE a.state='EXECUTION_REPORTED' AND t.status IN ('CLOSED','CLOSED_PNL_UNAVAILABLE')
                AND t.broker_position_id IS NOT NULL""")]
        finally:conn.close()
        for completed_trade in completed_entry_trades:
            position_id=str(completed_trade.get('broker_position_id') or '').removesuffix('.0')
            completed=closed.get(position_id)
            if completed:
                recovery.resolve_closed_entry_from_history(completed_trade,completed)
    for trade in rows:
        position_id = str(trade.get("broker_position_id") or "").removesuffix(".0")
        position = next((p for p in positions if str(p.get("position_id")).removesuffix(".0") == position_id), None)
        if not position and (trade.get("order_reference") or trade.get("broker_order_id")) and trade["status"] in {"SUBMITTING", "SUBMITTED_PENDING_RECONCILIATION", "RECONCILIATION_REQUIRED"}:
            try:
                lookup = await recovery.lookup_entry(trade, adapter) or {}
                executions = lookup.get("positionExecutions") or []
                if len(executions) == 1:
                    position_id = str(executions[0]["positionId"])
                    conn = get_connection()
                    conn.execute("UPDATE trades SET broker_position_id=?, broker_order_id=COALESCE(?,broker_order_id), status='SUBMITTED_PENDING_RECONCILIATION' WHERE id=?", (position_id, str(lookup.get("orderId")) if lookup.get("orderId") is not None else None, trade["id"]))
                    conn.commit(); conn.close()
                    trade.update(broker_position_id=position_id,broker_order_id=str(lookup.get("orderId")) if lookup.get("orderId") is not None else trade.get("broker_order_id"))
                    position = next((p for p in positions if str(p.get("position_id")) == position_id), None)
                elif broker_recovery.named_status(lookup) in {"rejected", "cancelled", "canceled", "expired"}:
                    conn = get_connection()
                    conn.execute("UPDATE trades SET status='REJECTED_EXECUTION', reconciliation_status='broker_confirmed_rejection', allocated_capital=0, quantity=0 WHERE id=?", (trade["id"],))
                    conn.commit(); conn.close()
            except Exception as error:
                logger.warning("Order lookup unresolved for lifecycle %s: %s", trade["id"], type(error).__name__)
        recovery.import_legacy(trade, position)
        if position:
            entry_action = recovery.get(trade['id'],'entry')
            if entry_action: recovery.finish(entry_action,'RESOLVED','Broker portfolio confirms the entry position.')
        await recovery.observe_close(trade, position, adapter)
        await recovery.observe_protection(trade, position, adapter)
        completed = closed.get(position_id)
        if completed and not position:
            conn = get_connection()
            conn.execute("INSERT INTO broker_closed_positions(position_id,closed_at,net_profit,fees,payload) VALUES (?,?,?,?,?) ON CONFLICT(position_id) DO UPDATE SET closed_at=excluded.closed_at,net_profit=excluded.net_profit,fees=excluded.fees,payload=excluded.payload", (position_id, completed.get("closed_at"), completed.get("net_profit"), completed.get("fees"), json.dumps(completed)))
            conn.execute("UPDATE trades SET status=?, closed_at=?, close_rate=?, realized_pnl=?, broker_fees=COALESCE(?,broker_fees), reconciliation_status='broker_history_confirmed' WHERE id=?", ("CLOSED" if completed.get("net_profit") is not None else "CLOSED_PNL_UNAVAILABLE", completed.get("closed_at"), completed.get("close_rate"), completed.get("net_profit") or 0, completed.get("fees"), trade["id"]))
            outcome_notifications.queue_closure(conn, position_id)
            conn.commit(); conn.close()
            record_trade_event(trade["id"], "reconciliation", "position_manager", "completed", "accepted", "Broker closed-trade history confirms closure.", completed)
            continue
        if not position:
            continue
        migrated_policy=position_timing.migrate_open_policy(trade)
        if migrated_policy is not None and not recovery.get(trade['id'],'close'):
            conn=get_connection()
            conn.execute('UPDATE trades SET policy_json=? WHERE id=?',(json.dumps(migrated_policy),trade['id']))
            conn.commit();conn.close()
            trade['policy_json']=json.dumps(migrated_policy)
            record_trade_event(trade['id'],'timing','position_manager','completed','accepted',
                'Time-based closure disabled; elapsed time schedules evidence-based reassessment.',
                {k:migrated_policy.get(k) for k in ('previous_hard_limit_hours','review_after_hours','review_interval_hours','time_exit_enabled','timing_policy_version')})
        native_trailing.adopt_verified_stop(get_connection,trade,position)
        policy = json.loads(trade.get("policy_json") or "{}")
        # Existing historical positions keep their original levels. New orders
        # carry a versioned policy whose directional ATR levels follow the fill.
        stop, target = trade.get("stop_loss_price"), trade.get("take_profit_price")
        if trade.get("strategy_version") in MANAGED_VERSIONS and not policy.get("fill_adjusted") and position.get("open_rate"):
            if policy.get("framework") != "CONDITIONAL_MEAN_REVERSION":
                stop = float(position["open_rate"]) + float(policy["stop_offset"])
                if not policy.get("target_selection", {}).get("adjusted"):
                    target = float(position["open_rate"]) + float(policy["target_offset"])
            policy["fill_adjusted"] = True
            conn = get_connection()
            conn.execute("UPDATE trades SET stop_loss_price=?,take_profit_price=?,policy_json=?,opened_at=COALESCE(opened_at,?) WHERE id=?", (stop, target, json.dumps(policy), position.get("opened_at") or datetime.now(timezone.utc).isoformat(), trade["id"]))
            conn.commit(); conn.close()
            trade.update(stop_loss_price=stop, take_profit_price=target, opened_at=trade.get("opened_at") or position.get("opened_at") or datetime.now(timezone.utc).isoformat())
        matches = stop is not None and position.get("stop_loss_price") is not None and abs(float(stop)-float(position["stop_loss_price"])) <= max(.01,abs(float(stop))*.0001)
        tp_matches = target is None and position.get("take_profit_price") is None or target is not None and position.get("take_profit_price") is not None and abs(float(target)-float(position["take_profit_price"])) <= max(.01,abs(float(target))*.0001)
        protection_update_needed = not matches or (target is not None and not tp_matches)
        if stop and protection_update_needed and not recovery.get(trade['id'],'protection'):
            try:
                await recovery.request_protection(trade,position,adapter,float(stop),float(target) if target is not None else None)
            except Exception as error:
                logger.warning("Tracked protection correction awaits recovery for %s: %s",trade['id'],type(error).__name__)
        if trade['status']=='EXIT_PENDING':
            continue
        mark = None
        native_status = None
        try:
            rate = await asyncio.to_thread(adapter.get_rate, int(position["instrument_id"]))
            mark = rate.get("bid" if trade["side"] == "LONG" else "ask")
            if mark and math.isfinite(float(mark)) and float(mark) > 0:
                position["current_rate"] = float(mark)
                position["quote_observed_at"] = datetime.now(timezone.utc).isoformat()
                if isinstance(rate,dict):
                    position['executable_quote']={'available':True,'provider':'eToro','bid':rate.get('bid'),'ask':rate.get('ask'),'fetched_at':position['quote_observed_at']}
            else:
                mark = None
        except Exception:
            mark = None
        # Scheduled entry-ATR trailing also covers adopted, broker-owned positions.
        if recovery.rules.get('profit_trailing_enabled', False) and mark:
            conn = get_connection()
            try:
                trailing = position_policy.observe_trailing_profit(conn, trade, position, rate, time.time(), recovery.rules)
            except (ValueError, TypeError, KeyError):
                trailing = None
            finally:
                conn.close()
            if recovery.rules.get('profit_trailing_mode','scheduled')=='broker':
                try:
                    conn=get_connection()
                    try:
                        fast=position_policy.observe_trailing_profit(conn,trade,position,rate,time.time(),recovery.rules,peak_only=True)
                    finally:conn.close()
                    native_status=await native_trailing.reconcile(recovery,trade,position,adapter,fast)
                except (ValueError,TypeError,KeyError) as error:
                    native_status={'status':'unavailable','error_type':type(error).__name__,'confirmed':False}
            if trailing:
                trailing['mode']=recovery.rules.get('profit_trailing_mode','scheduled')
                if native_status:trailing['broker_trailing']=native_status
                record_trade_event(trade['id'], 'profit_trailing', 'position_manager', 'completed',
                    'close_due' if trailing['close_due'] else 'tracking',
                    'Scheduled entry-ATR price trailing observation.', trailing)
                if trailing['close_due'] and not (native_status or {}).get('confirmed'):
                    try:
                        await recovery.request_close(trade, position, adapter, 'profit_trailing:drawdown')
                    except Exception as error:
                        logger.warning('Tracked profit-trailing close awaits recovery for %s: %s', trade['id'], type(error).__name__)
                    continue
        if trade.get("strategy_version") not in MANAGED_VERSIONS:
            continue
        captured = json.loads(trade.get("config_json") or "{}")
        caps = captured.get("execution", DEFAULT_AGENT_RULES["execution"])
        actual_units = abs(float(position.get("units") or 0))
        actual_spend = position.get("amount")
        if actual_spend is None:
            actual_spend = actual_units*float(position.get("open_rate") or 0)/max(1,float(position.get("leverage") or trade["leverage"]))
        size_violation = actual_units > float(caps["max_order_units"])+.000001 or float(actual_spend)+max(0,float(position.get("fees") or 0)) > float(caps["max_order_spend_usd"])+.01
        reason = None
        if mark:
            reason = exit_reason({**trade, "policy": policy}, float(mark))
            if reason=='stop_level_observed' and (native_status or {}).get('confirmed'):
                # The native broker stop owns this execution; keep reconciling
                # instead of adding a competing market-close request.
                continue
        if not reason:
            conn = get_connection()
            latest = conn.execute("SELECT created_at,details FROM trade_events WHERE stage='research' AND trade_id IN (SELECT id FROM trades WHERE symbol=?) ORDER BY id DESC LIMIT 1", (trade["symbol"],)).fetchone()
            conn.close()
            evidence = json.loads(latest["details"]) if latest else {}
            # News/sizing exits additionally require a conservative profit gate.
            # Recovery rechecks profit, reason and regular session immediately
            # before every write; configured SL/TP exits remain independent.
            advisory = RiskManagerAgent().review_position_invalidation(trade,evidence,latest['created_at'] if latest else None)
            if size_violation:
                advisory = 'actual_fill_exceeded_configured_units_or_spend_cap'
            if advisory and mark and position_policy.profit_exit_evidence(trade,position,rate,recovery.rules)['allowed'] and time.time()-float(policy.get('last_profit_review_check',0))>=900:
                reason = 'profit_review:' + advisory
                policy['last_profit_review_check']=time.time()
                conn=get_connection()
                try:conn.execute('UPDATE trades SET policy_json=? WHERE id=?',(json.dumps(policy),trade['id']));conn.commit()
                finally:conn.close()
            if position_timing.review_due(trade,policy) or (advisory and advisory != policy.get('last_advisory_reason')):
                await PositionManagerAgent().reassess_position(trade,position,policy,mark,evidence,latest['created_at'] if latest else None,advisory_reason=advisory)
        if reason:
            try:
                await recovery.request_close(trade,position,adapter,reason)
            except Exception as error:
                logger.warning("Tracked close awaits recovery for %s: %s",trade['id'],type(error).__name__)
    reconciliation = reconcile_news_demo_positions(positions)
    try:PositionManagerAgent().audit_configuration_if_due()
    except Exception:logger.exception('Local configuration audit failed; broker maintenance continues')
    sync_linked_test_workflows()
    shadow_result = await PositionManagerAgent().observe_shadow_exits(adapter)
    if time.time() >= _benchmark_cache["until"]:
        try:
            bars = await asyncio.to_thread(load_daily_bars, "SPY", "1y")
            _benchmark_cache.update(until=time.time()+3600, value=float(bars.iloc[-1]["Close"]) if bars is not None and not bars.empty else None)
        except Exception:
            _benchmark_cache.update(until=time.time()+3600, value=None)
    conn = get_connection()
    if isinstance(account, dict):
        workflow_store.record_snapshot(conn, account, snapshot, _benchmark_cache["value"])
    conn.close()
    conn = get_connection()
    last = conn.execute("SELECT created_at FROM agent_events WHERE agent_name='position_manager' AND action='position_maintenance' ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    if adopted or not last or time.time()-performance_analysis.stamp(last['created_at']).timestamp() >= 900:
        record_agent_event('position_manager','completed','position_maintenance',
            f"Managed {len(positions)} broker positions; {adopted} ownership records adopted.",'observed',
            {'reconciliation':reconciliation,'shadow':shadow_result,'adopted':adopted})
    return {"status": "completed", "reconciliation": reconciliation, "shadow": shadow_result}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(digest).decode()}"


def verify_password(stored_hash: str, password: str) -> bool:
    if stored_hash.startswith("scrypt$"):
        _, encoded_salt, encoded_digest = stored_hash.split("$", 2)
        salt = base64.urlsafe_b64decode(encoded_salt)
        expected = base64.urlsafe_b64decode(encoded_digest)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, expected)
    legacy_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return hmac.compare_digest(stored_hash, legacy_hash)


def ensure_db() -> None:
    logger.info("Initializing SQLite database at %s", DB_PATH)
    conn = get_connection()
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        logger.warning("WAL initialization was busy; retaining the current journal mode until next initialization.")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, avatar TEXT NOT NULL DEFAULT 'account_circle', is_admin INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS signals (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sector TEXT NOT NULL, signal TEXT NOT NULL, catalyst TEXT NOT NULL, confidence REAL NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS news_articles (id INTEGER PRIMARY KEY AUTOINCREMENT, article_key TEXT NOT NULL UNIQUE, ticker TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', published_at TEXT, fetched_at TEXT NOT NULL, payload TEXT NOT NULL DEFAULT '{}', relevance_status TEXT NOT NULL DEFAULT 'unreviewed', relevance_tickers TEXT NOT NULL DEFAULT '', relevance_reason TEXT NOT NULL DEFAULT '', relevance_analyzed_at TEXT);
        CREATE TABLE IF NOT EXISTS trades (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, symbol TEXT NOT NULL, side TEXT NOT NULL, leverage REAL NOT NULL, exit_target REAL NOT NULL, status TEXT NOT NULL, notes TEXT, allocated_capital REAL NOT NULL DEFAULT 0, entry_price REAL, current_price REAL, quantity REAL NOT NULL DEFAULT 0, realized_pnl REAL NOT NULL DEFAULT 0, closed_at TEXT, company_name TEXT NOT NULL DEFAULT '', stop_loss_price REAL, take_profit_price REAL, broker_order_id TEXT, broker_position_id TEXT, broker_fill_price REAL, broker_fill_units REAL, broker_fees REAL, stop_state TEXT NOT NULL DEFAULT 'unknown', reconciliation_status TEXT NOT NULL DEFAULT 'unverified', signal_timestamp TEXT, signal_provider TEXT, quote_provider TEXT, quote_timestamp TEXT, application_version TEXT);
        CREATE TABLE IF NOT EXISTS trade_events (id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL REFERENCES trades(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, stage TEXT NOT NULL, agent_name TEXT NOT NULL, status TEXT NOT NULL, decision TEXT NOT NULL, message TEXT NOT NULL, details TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS risk_events (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, pnl REAL NOT NULL, volatility REAL NOT NULL, action TEXT NOT NULL, details TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS agent_rules (id INTEGER PRIMARY KEY AUTOINCREMENT, agent_name TEXT NOT NULL UNIQUE, rules_json TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS agent_events (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, agent_name TEXT NOT NULL, status TEXT NOT NULL, action TEXT NOT NULL, message TEXT NOT NULL, decision TEXT NOT NULL DEFAULT 'pending', details TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS openai_usage_events (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, model TEXT NOT NULL, prompt_tokens INTEGER NOT NULL, completion_tokens INTEGER NOT NULL, total_tokens INTEGER NOT NULL, rate_limits_json TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS openai_usage_history (id INTEGER PRIMARY KEY AUTOINCREMENT, period_started_at TEXT NOT NULL, period_ended_at TEXT NOT NULL, tokens_used INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS auth_sessions (token_id TEXT PRIMARY KEY, username TEXT NOT NULL, expires_at INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS company_analytics (id INTEGER PRIMARY KEY AUTOINCREMENT, ticker TEXT NOT NULL UNIQUE, company_name TEXT NOT NULL, sector TEXT NOT NULL, times_analyzed INTEGER NOT NULL DEFAULT 1, last_analyzed_at TEXT NOT NULL, last_signal TEXT, last_confidence REAL, avg_confidence REAL NOT NULL DEFAULT 0.0, trade_count INTEGER NOT NULL DEFAULT 0, trades_accepted INTEGER NOT NULL DEFAULT 0, acceptance_rate REAL NOT NULL DEFAULT 0.0, last_updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS research_cycle_companies (id INTEGER PRIMARY KEY AUTOINCREMENT, cycle_timestamp TEXT NOT NULL, ticker TEXT NOT NULL, signal TEXT NOT NULL, confidence REAL NOT NULL, UNIQUE(cycle_timestamp, ticker));
        CREATE TABLE IF NOT EXISTS deferred_market_candidates (symbol TEXT PRIMARY KEY, trade_id INTEGER NOT NULL, headlines_json TEXT NOT NULL, catalyst_expires_at REAL NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS test_workflows (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, symbol TEXT NOT NULL, amount REAL NOT NULL, status TEXT NOT NULL, broker_order_id TEXT, broker_position_id TEXT, details_json TEXT NOT NULL DEFAULT '{}');
        """
    )
    workflow_store.ensure_schema(conn)

    existing_user_columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
    for column, definition in {
        "avatar": "TEXT NOT NULL DEFAULT 'account_circle'",
        "is_admin": "INTEGER NOT NULL DEFAULT 0",
        "is_active": "INTEGER NOT NULL DEFAULT 1",
    }.items():
        if column not in existing_user_columns:
            conn.execute(f"ALTER TABLE users ADD COLUMN {column} {definition}")

    existing_columns = {row["name"] for row in conn.execute("PRAGMA table_info(trades)")}
    for column, definition in {
        "allocated_capital": "REAL NOT NULL DEFAULT 0", "entry_price": "REAL", "current_price": "REAL",
        "quantity": "REAL NOT NULL DEFAULT 0", "realized_pnl": "REAL NOT NULL DEFAULT 0", "closed_at": "TEXT",
        "company_name": "TEXT NOT NULL DEFAULT ''", "stop_loss_price": "REAL", "take_profit_price": "REAL",
        "broker_order_id": "TEXT", "broker_position_id": "TEXT", "broker_fill_price": "REAL",
        "broker_fill_units": "REAL", "broker_fees": "REAL", "stop_state": "TEXT NOT NULL DEFAULT 'unknown'",
        "reconciliation_status": "TEXT NOT NULL DEFAULT 'unverified'", "signal_timestamp": "TEXT",
        "signal_provider": "TEXT", "quote_provider": "TEXT", "quote_timestamp": "TEXT",
        "strategy_version": "TEXT", "application_version": "TEXT", "policy_json": "TEXT NOT NULL DEFAULT '{}'",
        "order_reference": "TEXT", "opened_at": "TEXT", "close_rate": "REAL",
        "config_json": "TEXT NOT NULL DEFAULT '{}'",
    }.items():
        if column not in existing_columns:
            conn.execute(f"ALTER TABLE trades ADD COLUMN {column} {definition}")

    existing_news_columns = {row["name"] for row in conn.execute("PRAGMA table_info(news_articles)")}
    for column, definition in {
        "relevance_status": "TEXT NOT NULL DEFAULT 'unreviewed'",
        "relevance_tickers": "TEXT NOT NULL DEFAULT ''",
        "relevance_reason": "TEXT NOT NULL DEFAULT ''",
        "relevance_analyzed_at": "TEXT",
    }.items():
        if column not in existing_news_columns:
            conn.execute(f"ALTER TABLE news_articles ADD COLUMN {column} {definition}")

    conn.executescript("""
        CREATE INDEX IF NOT EXISTS idx_trade_events_trade_id_id ON trade_events(trade_id,id);
        CREATE INDEX IF NOT EXISTS idx_trades_symbol_id ON trades(UPPER(symbol),id);
        CREATE INDEX IF NOT EXISTS idx_trades_created_id ON trades(created_at,id);
        CREATE INDEX IF NOT EXISTS idx_agent_events_agent_id ON agent_events(agent_name,id);
        CREATE INDEX IF NOT EXISTS idx_agent_events_created_agent ON agent_events(created_at,agent_name);
        CREATE INDEX IF NOT EXISTS idx_news_articles_fetched ON news_articles(fetched_at);
    """)

    starting_capital = float(os.getenv("FINBOT_STARTING_CAPITAL", "10000"))
    conn.execute(
        "INSERT OR IGNORE INTO app_settings (key, value) VALUES ('starting_capital', ?)",
        (str(starting_capital),),
    )
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('auth_signing_key', ?)", (secrets.token_urlsafe(48),))
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('ai_research_enabled', 'false')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('openai_tokens_used', '0')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('openai_tokens_synced_at', '')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('research_schedule_mode', 'manual')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('research_schedule_interval_minutes', '60')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('research_schedule_suspended_until', '')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('research_schedule_last_run', '')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('research_candidate_offset', '0')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('etoro_api_debug_logging', 'false')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('strategy_evaluation_json', '')")
    conn.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('demo_automated_trading_enabled', 'true')")
    # Older releases silently switched this preference off after a broker
    # reconciliation mismatch. Restore the requested default once on upgrade;
    # subsequent user changes remain persistent.
    automation_default_migration = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'demo_automation_default_migration_v1'"
    ).fetchone()
    if not automation_default_migration:
        conn.execute(
            "UPDATE app_settings SET value = 'true' WHERE key = 'demo_automated_trading_enabled'"
        )
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES ('demo_automation_default_migration_v1', 'complete')"
        )
    user_count = conn.execute("SELECT COUNT(*) AS count FROM users").fetchone()["count"]
    if user_count == 0:
        bootstrap_password = os.getenv("FINBOT_PASSWORD")
        if not bootstrap_password:
            conn.close()
            raise ValueError("FINBOT_PASSWORD is required to create the first administrator.")
        conn.execute(
            "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, 1)",
            (os.getenv("FINBOT_USERNAME", "admin"), hash_password(bootstrap_password)),
        )
    admin_count = conn.execute("SELECT COUNT(*) AS count FROM users WHERE is_admin = 1").fetchone()["count"]
    if admin_count == 0:
        first_user = conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()
        if first_user:
            conn.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (first_user["id"],))
    old_execution = conn.execute("SELECT rules_json FROM agent_rules WHERE agent_name='execution'").fetchone()
    inherited_recovery = {k:v for k,v in json.loads(old_execution['rules_json']).items() if k.startswith('recovery_')} if old_execution else {}
    for agent_name, rules in DEFAULT_AGENT_RULES.items():
        existing = conn.execute(
            "SELECT rules_json FROM agent_rules WHERE agent_name = ?",
            (agent_name,),
        ).fetchone()
        if not existing:
            if agent_name == 'position_manager':
                rules = {**rules, **inherited_recovery}
            conn.execute(
                "INSERT INTO agent_rules (agent_name, rules_json) VALUES (?, ?)",
                (agent_name, json.dumps(rules, sort_keys=True)),
            )
        else:
            saved_rules = json.loads(existing["rules_json"])
            merged_rules = {**rules, **saved_rules}
            if agent_name == 'position_manager':
                for legacy_key in position_policy.LEGACY_TRAILING_KEYS:
                    merged_rules.pop(legacy_key, None)
            if agent_name == 'execution':
                merged_rules = {k:v for k,v in merged_rules.items() if not k.startswith('recovery_')}
            leverage_keys = {
                "researcher": ("default_leverage",),
                "strategist": ("default_leverage", "max_leverage"),
            }.get(agent_name, ())
            for key in leverage_keys:
                try:
                    value = float(merged_rules[key])
                    if math.isfinite(value) and value.is_integer():
                        merged_rules[key] = int(value)
                except (KeyError, TypeError, ValueError):
                    pass
            serialized_rules = json.dumps(merged_rules, sort_keys=True)
            if serialized_rules != existing["rules_json"]:
                conn.execute(
                    "UPDATE agent_rules SET rules_json = ?, updated_at = CURRENT_TIMESTAMP WHERE agent_name = ?",
                    (serialized_rules, agent_name),
                )
    # v6 no longer treats a per-trade reward/stop ratio as a directional
    # forecast. Migrate the documented legacy default once, while preserving
    # any separately configured value.
    risk_ratio_migration = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'news_reaction_v6_reward_risk_migration'"
    ).fetchone()
    if not risk_ratio_migration:
        risk_row = conn.execute(
            "SELECT rules_json FROM agent_rules WHERE agent_name = 'risk_manager'"
        ).fetchone()
        saved_risk_rules = json.loads(risk_row['rules_json']) if risk_row else {}
        try:
            legacy_reward_risk = float(saved_risk_rules.get('minimum_reward_risk', 0))
        except (TypeError, ValueError, OverflowError):
            legacy_reward_risk = None
        if legacy_reward_risk == 1.0:
            saved_risk_rules['minimum_reward_risk'] = 0.0
            conn.execute(
                "UPDATE agent_rules SET rules_json = ?, updated_at = CURRENT_TIMESTAMP WHERE agent_name = 'risk_manager'",
                (json.dumps(saved_risk_rules, sort_keys=True),),
            )
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES ('news_reaction_v6_reward_risk_migration', 'complete')"
        )
    conn.commit()
    profile_access.migrate(conn,os.getenv('FINBOT_BROKER_PROVIDER','etoro'))
    conn.close()


def load_research_feed() -> List[Dict[str, Any]]:
    if not DATASET_PATH.exists():
        return [
            {
                "timestamp": "2026-10-03T09:00:00Z",
                "sector": "Technology",
                "signal": "bullish",
                "catalyst": "earnings",
                "confidence": 0.82,
                "ticker": "AAPL",
                "notes": "Strong earnings guidance and platform spending rebound.",
            },
            {
                "timestamp": "2026-10-03T09:15:00Z",
                "sector": "Energy",
                "signal": "bearish",
                "catalyst": "OPEC_supply",
                "confidence": 0.68,
                "ticker": "USOIL",
                "notes": "Supply uptick and softer macro sentiment.",
            },
            {
                "timestamp": "2026-10-03T09:30:00Z",
                "sector": "Technology",
                "signal": "neutral",
                "catalyst": "valuation",
                "confidence": 0.44,
                "ticker": "MSFT",
                "notes": "Momentum is positive but valuation risk is elevated.",
            },
            {
                "timestamp": "2026-10-03T09:45:00Z",
                "sector": "Energy",
                "signal": "bullish",
                "catalyst": "macro_shift",
                "confidence": 0.76,
                "ticker": "XLE",
                "notes": "Demand pick-up and lower inventories support a positive turn.",
            },
            {
                "timestamp": "2026-10-03T10:00:00Z",
                "sector": "Technology",
                "signal": "bearish",
                "catalyst": "guidance",
                "confidence": 0.52,
                "ticker": "NVDA",
                "notes": "Margin pressure and slower enterprise pacing.",
            },
        ]

    with DATASET_PATH.open("r", encoding="utf-8") as f:
        payload = json.load(f)
        if isinstance(payload, list):
            return payload
    return []


def format_json_readable(data: Any) -> str:
    """Format JSON with comma-separated large numbers for readability."""
    def format_value(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: format_value(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [format_value(item) for item in obj]
        elif isinstance(obj, (int, float)) and abs(obj) >= 1000:
            if isinstance(obj, int):
                return f"{obj:,}"
            else:
                return f"{obj:,.2f}"
        else:
            return obj
    
    if isinstance(data, str):
        data = json.loads(data)
    
    formatted = format_value(data)
    return json.dumps(formatted, indent=2)


def calculate_leveraged_exit_prices(
    entry_price: Optional[float],
    side: str,
    leverage: float,
    stop_loss_pct: float,
    base_exit_target: float,
) -> tuple[Optional[float], Optional[float], float]:
    if leverage <= 0:
        raise ValueError("Trade leverage must be greater than zero.")
    if entry_price is None:
        return None, None, base_exit_target
    if side == "HOLD":
        return entry_price, entry_price, 1.0
    if side not in {"LONG", "SHORT"}:
        raise ValueError(f"Unsupported position side: {side}")

    stop_distance = stop_loss_pct / leverage
    adjusted_exit_target = 1 + (base_exit_target - 1) / leverage
    stop_loss_price = (
        entry_price * (1 - stop_distance)
        if side == "LONG"
        else entry_price * (1 + stop_distance)
    )
    take_profit_price = entry_price * adjusted_exit_target
    return stop_loss_price, take_profit_price, adjusted_exit_target


@permission('viewer')
def get_agent_rules() -> Dict[str, Dict[str, Any]]:
    conn = get_connection()
    rows = conn.execute("SELECT agent_name, rules_json FROM agent_rules").fetchall()
    conn.close()

    data: Dict[str, Dict[str, Any]] = {
        name: dict(rules) for name, rules in DEFAULT_AGENT_RULES.items()
    }
    for row in rows:
        data.setdefault(row["agent_name"], {}).update(json.loads(row["rules_json"]))
    for key in position_policy.LEGACY_TRAILING_KEYS:
        data['position_manager'].pop(key, None)
    return data


@permission('viewer')
def get_ai_research_enabled() -> bool:
    conn = get_connection()
    row = conn.execute("SELECT value FROM app_settings WHERE key = 'ai_research_enabled'").fetchone()
    conn.close()
    return bool(row and row["value"].lower() == "true")


@permission('viewer')
def get_etoro_api_debug_logging() -> bool:
    conn = get_connection()
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'etoro_api_debug_logging'"
    ).fetchone()
    conn.close()
    return bool(row and row["value"].strip().lower() in {"1", "true", "yes", "on"})


@permission('admin')
def set_etoro_api_debug_logging(enabled: bool) -> None:
    conn = get_connection()
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('etoro_api_debug_logging', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ("true" if enabled else "false",),
    )
    conn.commit()
    conn.close()


@permission('viewer')
def get_strategy_evaluation() -> Dict[str, Any]:
    conn = get_connection()
    row = conn.execute("SELECT value FROM app_settings WHERE key = 'strategy_evaluation_json'").fetchone()
    conn.close()
    if not row or not row["value"]:
        return {"status": "not_run", "reason": "Historical evaluation has not run; this does not block demo execution."}
    try:
        result = json.loads(row["value"])
    except json.JSONDecodeError:
        return {"status": "inconclusive", "reason": "Saved strategy evaluation is invalid."}
    if result.get("evaluation_method") == "unavailable_without_historical_news_replay":
        return result
    expected_costs = BacktestCosts.from_environment()
    if (
        result.get("strategy") != STRATEGY_VERSION
        or result.get("symbols_used") != sorted(configured_symbols())
        or not expected_costs
        or result.get("cost_assumptions") != expected_costs.__dict__
        or result.get("risk_assumptions") != {
            "risk_per_trade_pct": _parse_risk_setting("FINBOT_RISK_PER_TRADE_PCT", 0.005),
            "max_total_risk_pct": _parse_risk_setting("FINBOT_MAX_TOTAL_RISK_PCT", 0.02),
            "max_positions": int(_parse_risk_setting("FINBOT_MAX_OPEN_POSITIONS", 5)),
            "max_gross_exposure_pct": _parse_risk_setting("FINBOT_MAX_GROSS_EXPOSURE_PCT", 1.0),
            "max_drawdown_pct": _parse_risk_setting("FINBOT_BACKTEST_MAX_DRAWDOWN_PCT", 20),
        }
    ):
        return {"status": "inconclusive", "reason": "Strategy, symbol universe, or configured costs changed; rerun evaluation."}
    return result


@permission('viewer')
def get_demo_automated_trading_enabled() -> bool:
    conn = get_connection()
    row = conn.execute("SELECT value FROM app_settings WHERE key = 'demo_automated_trading_enabled'").fetchone()
    conn.close()
    return bool(row and row["value"].strip().lower() in {"1", "true", "yes", "on"})


@permission('operator')
def set_demo_automated_trading_enabled(enabled: bool) -> None:
    settings = IntegrationSettings.from_environment()
    if enabled and not demo_execution_enabled(settings):
        raise ValueError("Select eToro as the broker provider before enabling demo automation.")
    if enabled and not settings.etoro_demo_trading:
        raise ValueError("Live execution is disabled; ETORO_DEMO_TRADING must remain true.")
    # Historical evaluation is a performance report, not an execution lock.
    # Demo execution still has per-order account, quote, sizing, and stop checks.
    conn = get_connection()
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('demo_automated_trading_enabled', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ("true" if enabled else "false",),
    )
    conn.commit()
    conn.close()


async def _run_daily_trend_strategy_evaluation_retired() -> Dict[str, Any]:
    costs = BacktestCosts.from_environment()
    if costs is None:
        result = {
            "status": "inconclusive",
            "reason": "Set FINBOT_BACKTEST_SPREAD_BPS_PER_SIDE, FINBOT_BACKTEST_COMMISSION_BPS_PER_SIDE, FINBOT_BACKTEST_FINANCING_ANNUAL_PCT, and FINBOT_BACKTEST_FX_BPS_PER_SIDE before evaluation.",
            "strategy": STRATEGY_VERSION,
            "symbols_used": configured_symbols(),
        }
    else:
        symbols = configured_symbols()
        universe_errors: Dict[str, str] = {}
        resolved_symbols: list[str] = []
        if not symbols:
            universe_errors["<universe>"] = "The configured symbol allowlist is empty."
        try:
            adapter = runtime_broker_adapter(IntegrationSettings.from_environment())
        except Exception as error:
            adapter = None
            universe_errors["<eToro>"] = f"{type(error).__name__}: {error}"
        if adapter:
            for symbol in symbols:
                try:
                    instrument = await asyncio.to_thread(adapter.resolve_instrument, symbol)
                    if not instrument.get("tradeable") or not instrument.get("supported_asset"):
                        raise ValueError("eToro did not confirm a tradeable supported stock, ETF or S&P 500 index.")
                    if str(instrument.get("currency") or "").upper() != "USD":
                        raise ValueError("Only USD-denominated instruments are currently supported for risk conversion.")
                    resolved_symbols.append(symbol)
                except Exception as error:
                    universe_errors[symbol] = f"{type(error).__name__}: {error}"
        if universe_errors:
            result = {
                "status": "inconclusive",
                "reason": "The complete configured universe could not be confirmed as tradeable eToro USD stocks/ETFs.",
                "universe_errors": universe_errors,
                "symbols_configured": symbols,
                "symbols_resolved": resolved_symbols,
                "strategy": STRATEGY_VERSION,
            }
            symbols = []
        if not symbols:
            results = []
        else:
            results = await asyncio.gather(
                *(asyncio.to_thread(load_daily_bars, symbol, "5y") for symbol in symbols),
                return_exceptions=True,
            )
        if symbols:
            bars = {symbol: result for symbol, result in zip(symbols, results) if not isinstance(result, Exception)}
            risk_assumptions = {
                "risk_per_trade_pct": _parse_risk_setting("FINBOT_RISK_PER_TRADE_PCT", 0.005),
                "max_total_risk_pct": _parse_risk_setting("FINBOT_MAX_TOTAL_RISK_PCT", 0.02),
                "max_positions": int(_parse_risk_setting("FINBOT_MAX_OPEN_POSITIONS", 5)),
                "max_gross_exposure_pct": _parse_risk_setting("FINBOT_MAX_GROSS_EXPOSURE_PCT", 1.0),
                "max_drawdown_pct": _parse_risk_setting("FINBOT_BACKTEST_MAX_DRAWDOWN_PCT", 20),
            }
            result = await asyncio.to_thread(
                run_portfolio_backtest, bars, costs, leverage=2,
                risk_per_trade_pct=risk_assumptions["risk_per_trade_pct"],
                max_total_risk_pct=risk_assumptions["max_total_risk_pct"],
                max_positions=risk_assumptions["max_positions"],
                max_gross_exposure_pct=risk_assumptions["max_gross_exposure_pct"],
            )
            result["risk_assumptions"] = risk_assumptions
            result["symbols_configured"] = symbols
            if set(result.get("symbols_used", [])) != set(symbols):
                result["status"] = "inconclusive"
                result["reason"] = "Not all configured symbols have sufficient historical data; evaluation is not comparable across the full universe."
    result["generated_at"] = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('strategy_evaluation_json', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps(result, sort_keys=True),),
    )
    conn.commit()
    conn.close()
    return result


@permission('operator')
async def run_strategy_evaluation() -> Dict[str, Any]:
    """Report the current news strategy's historical-evaluation evidence status."""
    result = {
        "status": "inconclusive",
        "reason": "Historical point-in-time news and research decisions are not archived for a chronological performance backtest. This is informational and does not gate eToro demo execution.",
        "strategy": STRATEGY_VERSION,
        "evaluation_method": "unavailable_without_historical_news_replay",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    conn = get_connection()
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('strategy_evaluation_json', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps(result, sort_keys=True),),
    )
    conn.commit()
    conn.close()
    return result


@permission('operator')
def set_ai_research_enabled(enabled: bool) -> None:
    if enabled and not IntegrationSettings.from_environment().openai_api_key:
        raise ValueError("Set OPENAI_API_KEY in .env.config before enabling OpenAI research.")
    conn = get_connection()
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('ai_research_enabled', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ("true" if enabled else "false",),
    )
    conn.commit()
    conn.close()


def record_openai_usage(model: str, usage: Dict[str, int], rate_limits: Dict[str, str]) -> None:
    total_tokens = max(0, int(usage.get("total_tokens", 0)))
    conn = get_connection()
    conn.execute(
        "INSERT INTO openai_usage_events (model, prompt_tokens, completion_tokens, total_tokens, rate_limits_json) VALUES (?, ?, ?, ?, ?)",
        (model, max(0, int(usage.get("prompt_tokens", 0))), max(0, int(usage.get("completion_tokens", 0))), total_tokens, json.dumps(rate_limits, sort_keys=True)),
    )
    conn.execute(
        "UPDATE app_settings SET value = CAST(CAST(value AS INTEGER) + ? AS TEXT) WHERE key = 'openai_tokens_used'",
        (total_tokens,),
    )
    conn.commit()
    conn.close()


@permission('admin')
def sync_openai_token_allowance() -> None:
    conn = get_connection()
    conn.execute("BEGIN IMMEDIATE")
    now = datetime.now(timezone.utc).isoformat()
    settings = {
        row["key"]: row["value"]
        for row in conn.execute(
            "SELECT key, value FROM app_settings WHERE key IN ('openai_tokens_used', 'openai_tokens_synced_at')"
        )
    }
    tokens_used = int(settings.get("openai_tokens_used", "0"))
    if tokens_used > 0:
        conn.execute(
            "INSERT INTO openai_usage_history (period_started_at, period_ended_at, tokens_used) VALUES (?, ?, ?)",
            (settings.get("openai_tokens_synced_at") or now, now, tokens_used),
        )
    conn.executemany(
        "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (("openai_tokens_used", "0"), ("openai_tokens_synced_at", now)),
    )
    conn.commit()
    conn.close()


@permission('viewer')
def get_openai_usage_summary() -> Dict[str, Any]:
    conn = get_connection()
    settings = {row["key"]: row["value"] for row in conn.execute(
        "SELECT key, value FROM app_settings WHERE key IN ('openai_tokens_used', 'openai_tokens_synced_at')"
    )}
    latest = conn.execute(
        "SELECT created_at, model, prompt_tokens, completion_tokens, total_tokens, rate_limits_json FROM openai_usage_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    history = [dict(row) for row in conn.execute(
        "SELECT period_started_at, period_ended_at, tokens_used FROM openai_usage_history ORDER BY id DESC"
    )]
    conn.close()
    used = int(settings.get("openai_tokens_used", "0"))
    return {
        "used": used,
        "synced_at": settings.get("openai_tokens_synced_at", ""),
        "history": history,
        "latest": {
            **dict(latest), "rate_limits": json.loads(latest["rate_limits_json"])
        } if latest else None,
    }


@permission('operator')
def configure_research_schedule(mode: str, interval_minutes: int, **weekend_options) -> None:
    if mode not in {"manual", "automatic"}:
        raise ValueError("Research mode must be manual or automatic.")
    if not 1 <= interval_minutes <= 1440:
        raise ValueError("Research interval must be between 1 minute and 24 hours.")
    for key,value in weekend_options.items():
        if key not in scheduler_policy.DEFAULTS:raise ValueError('Unknown scheduler option: '+key)
        default=scheduler_policy.DEFAULTS[key]
        if isinstance(default,bool):
            if not isinstance(value,bool):raise ValueError(key+' must be true or false.')
        elif isinstance(default,int):
            if isinstance(value,bool) or not isinstance(value,int) or not 1<=value<=1440:
                raise ValueError(key+' must be an integer from 1 to 1440 minutes.')
        else:
            from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
            try:ZoneInfo(value)
            except (ZoneInfoNotFoundError,ValueError,TypeError):raise ValueError('Choose a valid IANA scheduler timezone.')
    conn = get_connection()
    values = {
        "research_schedule_mode": mode,
        "research_schedule_interval_minutes": str(interval_minutes),
    }
    values.update({'research_schedule_'+k:str(v).lower() if isinstance(v,bool) else str(v) for k,v in weekend_options.items()})
    conn.executemany(
        "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        values.items(),
    )
    conn.commit()
    conn.close()


@permission('operator')
def suspend_research_schedule(resume_at: Optional[str]) -> None:
    conn = get_connection()
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('research_schedule_suspended_until', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (resume_at or "",),
    )
    conn.commit()
    conn.close()


@permission('viewer')
def get_research_schedule(now: Optional[datetime] = None) -> Dict[str, Any]:
    conn = get_connection()
    settings = {row["key"]: row["value"] for row in conn.execute(
        "SELECT key, value FROM app_settings WHERE key LIKE 'research_schedule_%'"
    )}
    conn.close()
    interval = int(settings.get("research_schedule_interval_minutes", "60"))
    suspended_until = settings.get("research_schedule_suspended_until", "")
    last_run = settings.get("research_schedule_last_run", "")
    now = now or datetime.now(timezone.utc)
    pacing = scheduler_policy.policy(settings,now)
    resume_at = datetime.fromisoformat(suspended_until) if suspended_until else None
    is_suspended = bool(resume_at and resume_at > now)
    next_run = scheduler_policy.due_at(settings,'research',datetime.fromisoformat(last_run),interval,now) if last_run else now
    if is_suspended:
        next_run = max(next_run, resume_at)
    return {
        **pacing,
        "effective_interval_minutes": scheduler_policy.interval(settings,'research',interval,now),
        "mode": settings.get("research_schedule_mode", "manual"),
        "interval_minutes": interval,
        "suspended_until": suspended_until,
        "suspended": is_suspended,
        "last_run": last_run,
        "next_run": next_run.isoformat(),
    }


@permission('viewer')
def get_latest_openai_research_failure() -> Optional[Dict[str, Any]]:
    conn = get_connection()
    try:
        failure = conn.execute(
            """
            SELECT id, created_at,
                   json_extract(details, '$.openai.error_type') AS error_type,
                   json_extract(details, '$.openai.error_details.status_code') AS status_code,
                   json_extract(details, '$.openai.error_details.code') AS error_code,
                   json_extract(details, '$.openai.error_details.request_id') AS request_id
            FROM agent_events
            WHERE agent_name = 'researcher'
              AND action = 'dynamic_news_research'
              AND json_type(details, '$.openai.error_details') = 'object'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        if failure is None:
            return None
        latest_success = conn.execute(
            """
            SELECT MAX(id)
            FROM agent_events
            WHERE agent_name = 'researcher'
              AND action = 'dynamic_news_research'
              AND json_extract(details, '$.openai.status') = 'available'
            """
        ).fetchone()[0]
    finally:
        conn.close()

    if latest_success is not None and latest_success > failure["id"]:
        return None
    return {
        "created_at": failure["created_at"],
        "error_type": failure["error_type"],
        "status_code": failure["status_code"],
        "error_code": failure["error_code"],
        "request_id": failure["request_id"],
    }


@permission('viewer')
def get_latest_research_cycle_status() -> Optional[Dict[str, Any]]:
    conn = get_connection()
    candidate_pool = conn.execute(
        """
        SELECT id, created_at, message
        FROM agent_events
        WHERE agent_name = 'researcher' AND action = 'candidate_pool'
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if not candidate_pool:
        conn.close()
        return None

    outcome = conn.execute(
        """
        SELECT id, created_at, message, decision, details
        FROM agent_events
        WHERE action = 'cycle_trade_selection' AND id > ?
        ORDER BY id
        LIMIT 1
        """,
        (candidate_pool["id"],),
    ).fetchone()
    end_id = outcome["id"] if outcome else None
    rejection_query = """
        SELECT agent_name, action, message
        FROM agent_events
        WHERE id > ? AND decision = 'rejected' AND status = 'completed'
          AND action NOT IN ('candidate_pool', 'cycle_trade_selection')
    """
    rejection_parameters: List[Any] = [candidate_pool["id"]]
    if end_id is not None:
        rejection_query += " AND id < ?"
        rejection_parameters.append(end_id)
    rejection_query += " ORDER BY id DESC LIMIT 8"
    rejections = conn.execute(rejection_query, rejection_parameters).fetchall()
    conn.close()

    details = json.loads(outcome["details"]) if outcome and outcome["details"] else {}
    return {
        "started_at": candidate_pool["created_at"],
        "candidate_pool_message": candidate_pool["message"],
        "completed_at": outcome["created_at"] if outcome else None,
        "outcome_message": outcome["message"] if outcome else None,
        "outcome_decision": outcome["decision"] if outcome else None,
        "outcome_details": details,
        "rejections": [dict(row) for row in rejections],
    }


@permission('operator')
def claim_due_research_cycle(now: Optional[datetime] = None) -> bool:
    now = now or datetime.now(timezone.utc)
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        settings = {row["key"]: row["value"] for row in conn.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE 'research_schedule_%'"
        )}
        if settings.get("research_schedule_mode", "manual") != "automatic":
            conn.rollback()
            return False
        suspended_until = settings.get("research_schedule_suspended_until", "")
        if suspended_until and datetime.fromisoformat(suspended_until) > now:
            conn.rollback()
            return False
        last_run = settings.get("research_schedule_last_run", "")
        due_at = scheduler_policy.due_at(settings,'research',datetime.fromisoformat(last_run),
            int(settings.get("research_schedule_interval_minutes", "60")),now) if last_run else now
        if due_at > now:
            conn.rollback()
            return False
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES ('research_schedule_last_run', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (now.isoformat(),),
        )
        conn.commit()
        return True
    finally:
        conn.close()



@permission('operator')
def claim_due_news_fetch(normal_seconds, now=None):
    now=now or datetime.now(timezone.utc)
    conn=get_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        saved={r['key']:r['value'] for r in conn.execute("SELECT key,value FROM app_settings WHERE key LIKE 'research_schedule_%'")}
        last=saved.get('research_schedule_last_news_fetch')
        if last and scheduler_policy.due_at(saved,'news',datetime.fromisoformat(last),normal_seconds/60,now)>now:
            conn.rollback();return False
        conn.execute("INSERT INTO app_settings VALUES ('research_schedule_last_news_fetch',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(now.isoformat(),))
        conn.commit();return True
    finally:conn.close()


def weekend_entry_block_reason(now=None):
    schedule=get_research_schedule(now)
    if schedule['is_weekend'] and not schedule['weekend_trading_enabled']:
        return f"New weekend entries are disabled in scheduler timezone {schedule['timezone']}; research and position management continue."
    return None


def position_maintenance_interval(now=None):
    schedule=get_research_schedule(now)
    if not schedule['reduced_pacing']:return 60
    conn=get_connection()
    try:
        urgent=conn.execute("""SELECT 1 FROM trades WHERE status IN ('SUBMITTING','SUBMITTED_PENDING_RECONCILIATION','RECONCILIATION_REQUIRED')
            UNION ALL SELECT 1 FROM broker_actions WHERE state NOT IN ('APPLIED','CLOSED','SUPERSEDED','RESOLVED')
            AND (kind IN ('entry','protection') OR state IN ('UNKNOWN','SUBMITTING')) LIMIT 1""").fetchone()
    finally:conn.close()
    return 60 if urgent else max(60,schedule['weekend_maintenance_minutes']*60)

@permission('operator')
def update_company_analytics(ticker: str, company_name: str, sector: str, signal: str, confidence: float, accepted: bool) -> None:
    """Update company analytics after analysis."""
    conn = get_connection()
    existing = conn.execute(
        "SELECT times_analyzed, avg_confidence, trade_count, trades_accepted FROM company_analytics WHERE ticker = ?",
        (ticker,)
    ).fetchone()
    
    now = datetime.now(timezone.utc).isoformat()
    if existing:
        new_times = existing["times_analyzed"] + 1
        new_avg_confidence = (existing["avg_confidence"] * existing["times_analyzed"] + confidence) / new_times
        new_trades = existing["trade_count"] + 1
        new_accepted = existing["trades_accepted"] + (1 if accepted else 0)
        acceptance_rate = new_accepted / new_trades if new_trades > 0 else 0.0
        
        conn.execute(
            """UPDATE company_analytics 
               SET times_analyzed = ?, last_analyzed_at = ?, last_signal = ?, last_confidence = ?,
                   avg_confidence = ?, trade_count = ?, trades_accepted = ?, acceptance_rate = ?,
                   last_updated_at = ?
               WHERE ticker = ?""",
            (new_times, now, signal, confidence, new_avg_confidence, new_trades, new_accepted,
             acceptance_rate, now, ticker)
        )
    else:
        acceptance_rate = 1.0 if accepted else 0.0
        conn.execute(
            """INSERT INTO company_analytics 
               (ticker, company_name, sector, times_analyzed, last_analyzed_at, last_signal,
                last_confidence, avg_confidence, trade_count, trades_accepted, acceptance_rate, last_updated_at)
               VALUES (?, ?, ?, 1, ?, ?, ?, ?, 1, ?, ?, ?)""",
            (ticker, company_name, sector, now, signal, confidence, confidence,
             1 if accepted else 0, acceptance_rate, now)
        )
    conn.commit()
    conn.close()


def record_research_cycle_company(cycle_timestamp: str, ticker: str, signal: str, confidence: float) -> None:
    """Record which companies were analyzed in this research cycle."""
    conn = get_connection()
    conn.execute(
        """INSERT INTO research_cycle_companies (cycle_timestamp, ticker, signal, confidence)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(cycle_timestamp, ticker) DO UPDATE SET signal = excluded.signal, confidence = excluded.confidence""",
        (cycle_timestamp, ticker, signal, confidence)
    )
    conn.commit()
    conn.close()


@permission('viewer')
def get_broker_actions(trade_id=None, active_only=False):
    conn=get_connection()
    try: return broker_recovery.list_actions(conn,trade_id,active_only)
    finally: conn.close()


@permission('viewer')
def get_shadow_exits(trade_id=None):
    conn = get_connection()
    try:
        return shadow_tracking.rows(conn, trade_id)
    finally:
        conn.close()


def _company_lifecycles(days=30, ticker=None):
    conn = get_connection()
    try:
        return [dict(r) for r in conn.execute("""SELECT t.*,
            COALESCE(json_extract(e.details,'$.signal'), t.side) AS research_signal,
            COALESCE(json_extract(e.details,'$.confidence'),0) AS research_confidence,
            e.decision AS research_decision, e.created_at AS research_at,
            COALESCE(json_extract(e.details,'$.evidence.fundamentals.sector'),
                     json_extract(t.policy_json,'$.sector'),'Unknown') AS company_sector
            FROM trades t LEFT JOIN trade_events e ON e.id=(
                SELECT MIN(id) FROM trade_events WHERE trade_id=t.id AND stage='research')
            WHERE julianday(t.created_at)>=julianday('now', ?)
            AND (? IS NULL OR UPPER(t.symbol)=UPPER(?)) ORDER BY t.id DESC""",
            (f'-{int(days)} days', ticker, ticker))]
    finally:
        conn.close()


def _broker_submitted(trade):
    return bool(trade.get('broker_order_id') or trade.get('broker_position_id'))


@permission('viewer')
def get_company_analytics(days=30):
    groups = {}
    for t in _company_lifecycles(days):
        groups.setdefault(t['symbol'].upper(), []).append(t)
    result = []
    for symbol, trades in groups.items():
        latest = trades[0]
        accepted = sum(t['research_decision']=='accepted' for t in trades)
        submitted = sum(_broker_submitted(t) for t in trades)
        result.append(dict(ticker=symbol, company_name=latest.get('company_name') or INSTRUMENT_NAMES.get(symbol,symbol),
            sector=latest['company_sector'], times_analyzed=len(trades),
            last_analyzed_at=latest['research_at'] or latest['created_at'],
            last_signal=latest['research_signal'], avg_confidence=sum(t['research_confidence'] or 0 for t in trades)/len(trades),
            trade_count=submitted, trades_accepted=accepted, acceptance_rate=accepted/len(trades),
            open_positions=sum(t['status']=='OPEN' and _broker_submitted(t) for t in trades),
            not_executed=sum(not _broker_submitted(t) for t in trades),
            realized_pnl=sum(float(t['realized_pnl'] or 0) for t in trades if t['status']=='CLOSED'),
            source='trade lifecycles'))
    return sorted(result, key=lambda r:r['times_analyzed'], reverse=True)


@permission('viewer')
def get_company_analysis_history(ticker, days=30):
    trades = _company_lifecycles(days, ticker)
    company = next((r for r in get_company_analytics(days) if r['ticker']==ticker.upper()), None)
    return dict(company=company, trades=trades, analysis_cycles=[dict(
        cycle_timestamp=t['research_at'] or t['created_at'], signal=t['research_signal'],
        confidence=t['research_confidence'] or 0, trade_id=t['id'], decision=t['research_decision']) for t in trades])


def get_least_analyzed_companies(limit=10):
    return sorted(get_company_analytics(365), key=lambda r:(r['times_analyzed'],r['last_analyzed_at']))[:limit]


def _legacy_get_company_analytics(days: int = 30) -> List[Dict[str, Any]]:
    """Get aggregated analytics per company."""
    conn = get_connection()
    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = conn.execute(
        """SELECT * FROM company_analytics 
           WHERE last_analyzed_at >= ? 
           ORDER BY times_analyzed DESC, acceptance_rate DESC, avg_confidence DESC""",
        (cutoff_date,)
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def _legacy_get_company_analysis_history(ticker: str, days: int = 30) -> List[Dict[str, Any]]:
    """Get analysis history for a specific company."""
    conn = get_connection()
    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    
    company_data = conn.execute(
        "SELECT * FROM company_analytics WHERE ticker = ?", (ticker,)
    ).fetchone()
    
    cycles = conn.execute(
        """SELECT cycle_timestamp, signal, confidence FROM research_cycle_companies
           WHERE ticker = ? AND cycle_timestamp >= ?
           ORDER BY cycle_timestamp DESC""",
        (ticker, cutoff_date)
    ).fetchall()
    
    trades = conn.execute(
        """SELECT id, created_at, side, status, entry_price, current_price, realized_pnl,
                  allocated_capital, leverage, quantity, take_profit_price
           FROM trades
           WHERE symbol = ? AND created_at >= ?
           ORDER BY created_at DESC""",
        (ticker, cutoff_date)
    ).fetchall()
    
    conn.close()
    return {
        "company": dict(company_data) if company_data else None,
        "analysis_cycles": [dict(row) for row in cycles],
        "trades": [dict(row) for row in trades],
    }


def _legacy_get_least_analyzed_companies(limit: int = 10) -> List[Dict[str, Any]]:
    """Get companies analyzed least frequently to reduce repetition."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT * FROM company_analytics 
           ORDER BY times_analyzed ASC, last_analyzed_at ASC LIMIT ?""",
        (limit,)
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


@permission('viewer')
def get_decision_timeline(start_at: Optional[str] = None, end_at: Optional[str] = None) -> List[Dict[str, Any]]:
    conditions = []
    parameters: List[str] = []
    if start_at:
        conditions.append("created_at >= ?")
        parameters.append(start_at)
    if end_at:
        conditions.append("created_at <= ?")
        parameters.append(end_at)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    conn = get_connection()
    rows = conn.execute(
        f"SELECT created_at, agent_name, decision FROM agent_events {where_clause} ORDER BY id ASC",
        parameters,
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


@permission('operator')
def update_agent_rules(agent_name: str, new_rules: Dict[str, Any]) -> Dict[str, Any]:
    current = get_agent_rules()
    retired = set(new_rules) & LEGACY_AGENT_RULES.get(agent_name, frozenset())
    if retired:
        raise ValueError(
            "These settings are retained for saved-configuration compatibility and no longer affect decisions: "
            + ", ".join(sorted(retired))
        )
    if agent_name == 'execution' and any(k.startswith('recovery_') for k in new_rules):
        recovery_rules = {k:v for k,v in new_rules.items() if k.startswith('recovery_')}
        update_agent_rules('position_manager', recovery_rules)
        new_rules = {k:v for k,v in new_rules.items() if not k.startswith('recovery_')}
        if not new_rules:return get_agent_rules()['position_manager']
    if 'enforce_cost_inclusive_protection' in new_rules:
        if not isinstance(new_rules['enforce_cost_inclusive_protection'],bool):
            raise ValueError('Protection enforcement must be true or false.')
        if new_rules['enforce_cost_inclusive_protection']:
            raise ValueError('Held-position cost protection is retired; cost-inclusive limits apply only before new entries.')
    if agent_name == 'position_manager' and new_rules.get('enabled') is False:
        raise ValueError('Position Manager cannot be disabled while broker safety maintenance is required.')
    if agent_name == 'performance_analyst' and 'minimum_closed_positions' in new_rules:
        n=new_rules['minimum_closed_positions']
        if isinstance(n,bool) or not isinstance(n,(int,float)) or not math.isfinite(n) or not float(n).is_integer() or not 5<=n<=1000:
            raise ValueError('Review sample threshold must be an integer between 5 and 1000.')
    merged = dict(current.get(agent_name, DEFAULT_AGENT_RULES.get(agent_name, {})))
    merged.update(new_rules)
    for key, value in new_rules.items():
        if key in {'trend_auto_confirm_enabled', 'recent_trend_enabled', 'volume_confirmation_enabled', 'fresh_boundary_entries_enabled'} and not isinstance(value, bool):
            raise ValueError(f'{key} must be true or false.')
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if not math.isfinite(float(value)):
                raise ValueError(f"{key} must be finite.")
            if key in {"max_order_units", "max_order_spend_usd", "analysis_retention_days", "analysis_archive_retention_days", "operational_history_retention_days", "max_research_age_hours", "stop_atr_multiple", "target_reward_risk", "max_target_atr_multiple", "max_open_positions", "risk_per_trade_pct", "max_total_risk_pct", "max_gross_exposure_pct", "max_single_position_exposure_pct", "max_stressed_loss_pct", "max_sector_exposure_pct", "max_planned_loss_spend_pct", "news_max_hold_hours", "mean_reversion_max_hold_hours", "conditional_mean_reversion_min_atr_multiple", "conditional_mean_reversion_confirmation_atr", "conditional_mean_reversion_stop_cushion_atr"} and float(value) <= 0:
                raise ValueError(f"{key} must be greater than zero.")
            if key in {"minimum_reward_risk", "stress_gap_pct", "estimated_roundtrip_cost_bps", "estimated_financing_annual_pct"} and float(value) < 0:
                raise ValueError(f"{key} cannot be negative.")
            if "confidence" in key and not 0 <= float(value) <= 1:
                raise ValueError("Confidence thresholds must be between zero and one.")
    for key in ("default_leverage", "max_leverage", "minimum_leverage", "max_open_positions", "max_trades_per_cycle", "analysis_retention_days", "analysis_archive_retention_days", "operational_history_retention_days"):
        if key in merged and (float(merged[key]) < (2 if key in {"minimum_leverage", "default_leverage", "max_leverage"} and agent_name == "strategist" else 1) or not float(merged[key]).is_integer()):
            raise ValueError(f"{key} must be a positive integer." + (" Strategist leverage settings must be at least 2x." if key in {"minimum_leverage", "default_leverage", "max_leverage"} and agent_name == "strategist" else ""))
    if int(merged.get("analysis_retention_days", 3)) > 365:
        raise ValueError("Analysis retention cannot exceed 365 days.")
    if int(merged.get("analysis_archive_retention_days",7)) > 365:
        raise ValueError("Archived analysis retention cannot exceed 365 days.")
    if int(merged.get("operational_history_retention_days",7)) > 365:
        raise ValueError("Operational history retention cannot exceed 365 days.")
    if int(merged.get("analysis_archive_retention_days",7)) < int(merged.get("analysis_retention_days",3)):
        raise ValueError("Archived analysis retention must be at least the active analysis retention.")
    if agent_name == 'strategist':
        for key, low, high in [('volume_min_rvol', 1, 10), ('volume_max_vwap_distance_atr', .05, 2)]:
            value = merged.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f'{key} must be numeric between {low} and {high}.')
        for key, low, high in [('direction_evidence_min_score', .5, 10),
                               ('direction_evidence_min_margin', 0, 10),
                               ('direction_evidence_countertrend_min_score', .5, 10)]:
            value = merged.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f'{key} must be numeric between {low} and {high}.')
    if agent_name == "risk_manager":
        for key in ('max_planned_loss_margin_pct',):
            value=merged.get(key,.10)
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 0<value<=1:
                raise ValueError('Maximum loss / actual margin must be between 0% and 100%.')
        reserve=merged.get('protection_slippage_bps',10)
        if isinstance(reserve,bool) or not isinstance(reserve,(int,float)) or not math.isfinite(reserve) or reserve<0:
            raise ValueError('Protection slippage reserve must be finite and nonnegative.')
        planned_loss_pct = merged.get('max_planned_loss_spend_pct')
        if isinstance(planned_loss_pct, bool) or not isinstance(planned_loss_pct, (int, float)) or not 0 < planned_loss_pct <= 1:
            raise ValueError('Maximum planned loss must be greater than 0% and at most 100% of the order spend cap.')
        value = merged.get('max_target_atr_multiple')
        if isinstance(value, bool) or not isinstance(value, (int,float)) or not math.isfinite(value) or value <= 0:
            raise ValueError('max_target_atr_multiple must be finite and positive.')
        if merged.get('structure_target_mode') not in {'nearest','range_boundary'}:
            raise ValueError('Structure target mode must be nearest or range_boundary.')
        for key, maximum in [('structure_range_months',12),('structure_range_weeks',52)]:
            value=merged.get(key)
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not float(value).is_integer() or not 1<=value<=maximum:
                raise ValueError(f'{key} must be an integer from 1 to {maximum}.')
        shadow_tracking.validate_rules(merged)
    if agent_name == "risk_manager" and not merged.get("enabled", True):
        raise ValueError("Risk Manager is a required execution gate.")
    if agent_name == 'position_manager':
        if merged.get('profit_trailing_mode') not in position_policy.TRAILING_MODES:
            raise ValueError('Profit trailing mode must be scheduled or broker.')
        if position_policy.LEGACY_TRAILING_KEYS.intersection(new_rules):
            raise ValueError('Dollar trailing thresholds were replaced by entry-ATR arming and retreat thresholds.')
        position_policy.trailing_rules(merged)
        for key,low,high in [('recovery_max_attempts',1,5),('recovery_initial_check_seconds',60,900),('recovery_max_check_seconds',300,7200),('recovery_escalate_hours',.25,72),('profit_exit_min_net_usd',.01,10000),('profit_exit_min_margin_pct',.01,100),('profit_exit_slippage_bps',1,1000),('pending_entry_max_minutes',5,1440)]:
            value=merged.get(key)
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not low<=value<=high:
                raise ValueError(f'{key} must be between {low} and {high}.')
        if not isinstance(merged.get('profit_trailing_enabled', False),bool):raise ValueError('Profit trailing enabled must be true or false.')
        if not isinstance(merged.get('profit_review_exits_enabled'),bool):raise ValueError('Profit review exits must be true or false.')
        if not float(merged['recovery_max_attempts']).is_integer():
            raise ValueError('Recovery attempt limit must be a whole number.')
        if merged['recovery_max_check_seconds']<merged['recovery_initial_check_seconds']:
            raise ValueError('Maximum recovery check interval must be at least the initial interval.')
    if agent_name == "execution" and any(side not in {"LONG", "SHORT"} for side in merged.get("allowed_side", [])):
        raise ValueError("Execution directions must be LONG and/or SHORT.")

    conn = get_connection()
    conn.execute(
        "UPDATE agent_rules SET rules_json = ?, updated_at = CURRENT_TIMESTAMP WHERE agent_name = ?",
        (json.dumps(merged, sort_keys=True), agent_name),
    )
    conn.commit()
    conn.close()
    if agent_name == 'risk_manager' and merged.get('shadow_tracking_enabled') is False:
        conn=get_connection()
        try:
            shadow_tracking.disable_active(conn)
            conn.commit()
        finally:
            conn.close()
    return merged


@permission('operator')
def record_agent_event(
    agent_name: str,
    status: str,
    action: str,
    message: str,
    decision: str = "pending",
    details: Optional[Dict[str, Any]] = None,
) -> None:
    conn = get_connection()
    conn.execute(
        "INSERT INTO agent_events (agent_name, status, action, message, decision, details) VALUES (?, ?, ?, ?, ?, ?)",
        (
            agent_name,
            status,
            action,
            message,
            decision,
            json.dumps(workflow_store.compact_operational_detail(details or {}), sort_keys=True),
        ),
    )
    conn.commit()
    conn.close()


@permission('viewer')
def get_agent_summary(start_at: Optional[str] = None, end_at: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection()
    rules_map = {name: dict(rules) for name, rules in DEFAULT_AGENT_RULES.items()}
    for row in conn.execute("SELECT agent_name, rules_json FROM agent_rules").fetchall():
        rules_map.setdefault(row["agent_name"], {}).update(json.loads(row["rules_json"]))
    for legacy_key in position_policy.LEGACY_TRAILING_KEYS:
        rules_map['position_manager'].pop(legacy_key, None)

    conditions = []
    parameters: List[str] = []
    if start_at:
        conditions.append("created_at >= ?")
        parameters.append(start_at)
    if end_at:
        conditions.append("created_at <= ?")
        parameters.append(end_at)
    event_where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    counters = conn.execute(
        f"""
        SELECT agent_name,
               SUM(CASE WHEN decision = 'accepted' THEN 1 ELSE 0 END) AS accepted_count,
               SUM(CASE WHEN decision = 'rejected' THEN 1 ELSE 0 END) AS rejected_count
        FROM agent_events
        {event_where}
        GROUP BY agent_name
        """,
        parameters,
    ).fetchall()
    counts = {
        row["agent_name"]: {
            "accepted_count": row["accepted_count"],
            "rejected_count": row["rejected_count"],
        }
        for row in counters
    }

    latest_events = conn.execute(
        f"""
        SELECT agent_name, status, action, message, decision
        FROM agent_events
        WHERE id IN (
            SELECT MAX(id) FROM agent_events {event_where} GROUP BY agent_name
        )
        """,
        parameters,
    ).fetchall()
    latest_map = {row["agent_name"]: dict(row) for row in latest_events}
    conn.close()

    summaries: List[Dict[str, Any]] = []
    for agent_name, rules in rules_map.items():
        latest = latest_map.get(agent_name, {})
        summaries.append(
            {
                "agent_name": agent_name,
                "status": latest.get("status", rules.get("status", "idle")),
                "action": latest.get("action", "waiting"),
                "message": latest.get("message", "No recent activity."),
                "decision": latest.get("decision", "pending"),
                "accepted_count": counts.get(agent_name, {}).get("accepted_count", 0),
                "rejected_count": counts.get(agent_name, {}).get("rejected_count", 0),
                "rules": rules,
            }
        )
    return summaries


@permission('admin')
def add_user(username: str, password: str, is_admin: bool = False, profile_role: Optional[str] = 'viewer') -> bool:
    if not username or not password or len(password) < 12:
        return False
    if profile_role is not None and profile_role not in profile_access.ROLES:raise ValueError('Choose viewer, operator or owner.')

    conn = get_connection()
    try:
        existing = conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
        if existing:
            return False

        cursor=conn.execute(
            "INSERT INTO users (username, password_hash, is_admin) VALUES (?, ?, ?)",
            (username.strip(), hash_password(password), int(is_admin)),
        )
        if profile_role is not None:
            conn.execute('INSERT INTO profile_memberships VALUES (1,?,?)',(cursor.lastrowid,profile_role))
        access.audit(conn,'create_user',{'username':username.strip(),'is_admin':bool(is_admin),'profile_role':profile_role})
        conn.commit()
        return True
    finally:
        conn.close()


def get_user_profile(username: str) -> Optional[Dict[str, Any]]:
    access.require_self(username)
    conn = get_connection()
    row = conn.execute(
        "SELECT id, username, created_at, avatar, is_admin, is_active FROM users WHERE username = ?",
        (username,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


@permission('admin')
def list_users() -> List[Dict[str, Any]]:
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, username, created_at, avatar, is_admin, is_active FROM users ORDER BY username COLLATE NOCASE"
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def update_user_avatar(username: str, avatar: str) -> None:
    access.require_self(username)
    if avatar not in PROFILE_AVATARS:
        raise ValueError("Choose one of the available profile avatars.")
    conn = get_connection()
    cursor = conn.execute("UPDATE users SET avatar = ? WHERE username = ?", (avatar, username))
    conn.commit()
    conn.close()
    if cursor.rowcount == 0:
        raise ValueError("User account was not found.")


def change_user_password(username: str, current_password: str, new_password: str) -> None:
    access.require_self(username)
    if len(new_password) < 12:
        raise ValueError("New password must contain at least 12 characters.")
    conn = get_connection()
    row = conn.execute(
        "SELECT password_hash,is_active FROM users WHERE username = ?",
        (username,),
    ).fetchone()
    if not row or not verify_password(row["password_hash"], current_password):
        conn.close()
        raise ValueError("Current password is incorrect.")
    conn.execute(
        "UPDATE users SET password_hash = ? WHERE username = ?",
        (hash_password(new_password), username),
    )
    conn.execute('UPDATE auth_sessions SET revoked=1 WHERE username=?',(username,))
    conn.commit()
    conn.close()


@permission('admin')
def set_user_admin(username: str, is_admin: bool) -> None:
    conn=get_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT id,is_admin,is_active FROM users WHERE username=?',(username,)).fetchone()
        if not row:raise ValueError('User account was not found.')
        if row['is_admin'] and row['is_active'] and not is_admin:
            if conn.execute('SELECT count(*) FROM users WHERE is_admin=1 AND is_active=1').fetchone()[0]<=1:
                raise ValueError('The last active platform admin cannot be demoted.')
        conn.execute('UPDATE users SET is_admin=? WHERE id=?',(int(is_admin),row['id']))
        access.audit(conn,'set_platform_admin',{'username':username,'is_admin':bool(is_admin)})
        conn.commit()
    finally:conn.close()


def _protect_active_profile_owners(conn,user_id):
    for profile in conn.execute("SELECT profile_id FROM profile_memberships WHERE user_id=? AND role='owner'",(user_id,)):
        count=conn.execute("SELECT count(*) FROM profile_memberships m JOIN users u ON u.id=m.user_id WHERE m.profile_id=? AND m.role='owner' AND u.is_active=1 AND u.id<>?",(profile['profile_id'],user_id)).fetchone()[0]
        if count==0:raise ValueError('Transfer profile ownership to another active user first.')


@permission('admin')
def set_user_suspended(username: str, suspended: bool, acting_username: Optional[str] = None) -> None:
    actor=access.identity()
    acting=actor['username'] if actor else acting_username
    if suspended and username==acting:raise ValueError('You cannot suspend your own signed-in account.')
    conn=get_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT id,is_admin,is_active FROM users WHERE username=?',(username,)).fetchone()
        if not row:raise ValueError('User account was not found.')
        if suspended and row['is_active']:
            if row['is_admin'] and conn.execute('SELECT count(*) FROM users WHERE is_admin=1 AND is_active=1').fetchone()[0]<=1:
                raise ValueError('The last active platform admin cannot be suspended.')
            _protect_active_profile_owners(conn,row['id'])
        conn.execute('UPDATE users SET is_active=? WHERE id=?',(0 if suspended else 1,row['id']))
        if suspended:conn.execute('UPDATE auth_sessions SET revoked=1 WHERE username=?',(username,))
        access.audit(conn,'suspend_user' if suspended else 'reactivate_user',{'username':username})
        conn.commit()
    finally:conn.close()


@permission('admin')
def delete_user(username: str, acting_username: str) -> None:
    actor=access.identity();acting=actor['username'] if actor else acting_username
    if username==acting:raise ValueError('You cannot delete your own account while signed in.')
    conn=get_connection()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT id,is_admin,is_active FROM users WHERE username=?',(username,)).fetchone()
        if not row:raise ValueError('User account was not found.')
        if row['is_admin'] and row['is_active'] and conn.execute('SELECT count(*) FROM users WHERE is_admin=1 AND is_active=1').fetchone()[0]<=1:
            raise ValueError('The last active platform admin cannot be deleted.')
        if row['is_active']:_protect_active_profile_owners(conn,row['id'])
        conn.execute('DELETE FROM auth_sessions WHERE username=?',(username,))
        # Keep connection provenance even when a login is deleted.
        conn.execute('UPDATE broker_connections SET owner_user_id=NULL WHERE owner_user_id=?',(row['id'],))
        conn.execute('DELETE FROM users WHERE id=?',(row['id'],))
        access.audit(conn,'delete_user',{'username':username});conn.commit()
    finally:conn.close()


def authenticate_user(username: str, password: str) -> bool:
    access.login_verified(None)
    if not username or not password:
        return False

    conn = get_connection()
    user = conn.execute(
        "SELECT password_hash,is_active FROM users WHERE username = ?",
        (username,),
    ).fetchone()
    if not user or not user['is_active'] or not verify_password(user["password_hash"], password):
        conn.close()
        return False
    if not user["password_hash"].startswith("scrypt$"):
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (hash_password(password), username),
        )
        conn.commit()
    conn.close()
    access.login_verified(username)
    return True


def create_session_token(username: str) -> str:
    access.require_login_ticket(username)
    now = int(time.time())
    token_id = secrets.token_urlsafe(24)
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {"sub": username, "jti": token_id, "iat": now, "exp": now + SESSION_TTL_SECONDS}
    encode = lambda value: base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).rstrip(b"=").decode()
    signing_input = f"{encode(header)}.{encode(payload)}"
    conn = get_connection()
    active=conn.execute('SELECT is_active FROM users WHERE username=?',(username,)).fetchone()
    if not active or not active['is_active']:
        conn.close();raise PermissionError('Cannot create a session for an inactive account.')
    secret = conn.execute("SELECT value FROM app_settings WHERE key = 'auth_signing_key'").fetchone()["value"]
    conn.execute(
        "INSERT INTO auth_sessions (token_id, username, expires_at) VALUES (?, ?, ?)",
        (token_id, username, payload["exp"]),
    )
    conn.commit()
    conn.close()
    signature = hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


def validate_session_token(token: str) -> Optional[str]:
    try:
        header_part, payload_part, signature_part = token.split(".")
        signing_input = f"{header_part}.{payload_part}"
        decode = lambda value: json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        payload = decode(payload_part)
        conn = get_connection()
        secret_row = conn.execute("SELECT value FROM app_settings WHERE key = 'auth_signing_key'").fetchone()
        session = conn.execute(
            "SELECT s.username,s.expires_at,s.revoked,u.is_active FROM auth_sessions s JOIN users u ON u.username=s.username WHERE s.token_id = ?",
            (payload["jti"],),
        ).fetchone()
        conn.close()
        if not secret_row or not session or not session['is_active'] or session["revoked"] or session["expires_at"] <= int(time.time()):
            return None
        expected = hmac.new(secret_row["value"].encode(), signing_input.encode(), hashlib.sha256).digest()
        supplied = base64.urlsafe_b64decode(signature_part + "=" * (-len(signature_part) % 4))
        if not hmac.compare_digest(expected, supplied) or payload.get("sub") != session["username"]:
            return None
        return session["username"]
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def revoke_session_token(token: str) -> None:
    username=validate_session_token(token)
    if not username:return
    access.require_self(username)
    try:
        payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
    except (IndexError, ValueError, json.JSONDecodeError):
        return
    conn = get_connection()
    conn.execute("UPDATE auth_sessions SET revoked = 1 WHERE token_id = ?", (payload.get("jti"),))
    conn.commit()
    conn.close()


@permission('operator')
def record_trade_event(
    trade_id: int, stage: str, agent_name: str, status: str, decision: str,
    message: str, details: Optional[Dict[str, Any]] = None,
) -> None:
    if stage in {'protection','reconciliation','recovery','exit','shadow'}:
        agent_name = 'position_manager'
    conn = get_connection()
    conn.execute(
        "INSERT INTO trade_events (trade_id, stage, agent_name, status, decision, message, details) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (trade_id, stage, agent_name, status, decision, message,
         json.dumps(workflow_store.compact_trade_event_detail(stage, details or {}), sort_keys=True)),
    )
    conn.commit()
    conn.close()


@permission('operator')
def set_starting_capital(amount: float) -> None:
    if amount <= 0:
        raise ValueError("Starting capital must be greater than zero.")
    conn = get_connection()
    invested = conn.execute(
        "SELECT COALESCE(SUM(allocated_capital), 0) AS amount FROM trades WHERE status = 'OPEN'"
    ).fetchone()["amount"]
    if amount < float(invested):
        conn.close()
        raise ValueError("Starting capital cannot be lower than capital allocated to open positions.")
    conn.execute("UPDATE app_settings SET value = ? WHERE key = 'starting_capital'", (str(float(amount)),))
    conn.commit()
    conn.close()


@permission('viewer')
def get_portfolio_summary(as_of: Optional[str] = None) -> Dict[str, float]:
    conn = get_connection()
    starting = float(conn.execute("SELECT value FROM app_settings WHERE key = 'starting_capital'").fetchone()["value"])
    tracked_active = "(status = 'OPEN' OR (status IN ('EXIT_PENDING', 'SUBMITTED_PENDING_RECONCILIATION', 'RECONCILIATION_REQUIRED') AND (broker_order_id IS NOT NULL OR broker_position_id IS NOT NULL)))"
    if as_of:
        open_clause = f"created_at <= ? AND ({tracked_active} OR (status = 'CLOSED' AND closed_at > ?))"
        position_params = (as_of, as_of)
        realized_clause = "status = 'CLOSED' AND closed_at <= ?"
        realized_params = (as_of,)
    else:
        open_clause = tracked_active
        position_params = ()
        realized_clause = "status = 'CLOSED'"
        realized_params = ()
    positions = conn.execute(
        f"SELECT COALESCE(SUM(allocated_capital), 0) AS invested, COALESCE(SUM(allocated_capital * leverage), 0) AS gross_exposure FROM trades WHERE {open_clause}",
        position_params,
    ).fetchone()
    realized = conn.execute(
        f"SELECT COALESCE(SUM(realized_pnl), 0) AS pnl FROM trades WHERE {realized_clause}",
        realized_params,
    ).fetchone()["pnl"]
    conn.close()
    invested = float(positions["invested"] or 0)
    gross_exposure = float(positions["gross_exposure"] or 0)
    realized = float(realized or 0)
    return {
        "starting_capital": starting,
        "cash_available": starting - invested + realized,
        "invested_capital": invested,
        "gross_exposure": gross_exposure,
        "realized_pnl": realized,
        "account_equity": starting + realized,
    }


@permission('viewer')
def get_open_positions() -> List[Dict[str, Any]]:
    """Return open positions and broker-linked submissions awaiting final reconciliation."""
    conn = get_connection()
    positions = conn.execute(
        "SELECT * FROM trades WHERE status = 'OPEN' OR (status IN ('EXIT_PENDING', 'SUBMITTED_PENDING_RECONCILIATION', 'RECONCILIATION_REQUIRED') AND (broker_order_id IS NOT NULL OR broker_position_id IS NOT NULL)) ORDER BY id DESC"
    ).fetchall()
    conn.close()
    result = []
    for row in positions:
        item = dict(row)
        item["company_name"] = item.get("company_name") or INSTRUMENT_NAMES.get(item["symbol"], item["symbol"])
        result.append(item)
    return result


@permission('viewer')
def get_trade_history(start_at: Optional[str] = None, end_at: Optional[str] = None, *,
                      include_details: bool = True, trade_ids: Optional[List[int]] = None,
                      limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
    """Batch lifecycle reads; optional SQL pagination precedes event hydration.

    Compact mode preserves decisions/search/chart metadata, without decoding or
    transferring research documents and API logs. Order gates never use this cache.
    """
    if trade_ids is not None and not trade_ids:
        return []
    conn = get_connection()
    try:
        conditions, parameters = [], []
        if start_at:
            conditions.append("t.created_at >= ?")
            parameters.append(start_at)
        if end_at:
            conditions.append("t.created_at <= ?")
            parameters.append(end_at)
        if trade_ids is not None:
            conditions.append("t.id IN (SELECT value FROM json_each(?))")
            parameters.append(json.dumps([int(tid) for tid in trade_ids]))
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        pagination = ""
        if limit is not None:
            if int(limit) < 1 or int(offset) < 0:
                raise ValueError("Page size must be positive and offset nonnegative.")
            pagination = " LIMIT ? OFFSET ?"
            parameters.extend([int(limit), int(offset)])
        trades = conn.execute(f"""SELECT t.*,
            (SELECT architecture_version FROM position_management pm WHERE pm.trade_id=t.id) AS management_architecture,
            (SELECT origin FROM position_management pm WHERE pm.trade_id=t.id) AS management_origin,
            (SELECT MAX(prior.id) FROM trades prior WHERE UPPER(prior.symbol)=UPPER(t.symbol) AND prior.id<t.id) AS previous_analysis_trade_id,
            (SELECT MAX(prior.id) FROM trades prior WHERE UPPER(prior.symbol)=UPPER(t.symbol) AND prior.side=t.side AND prior.id<t.id
             AND (prior.broker_order_id IS NOT NULL OR prior.broker_position_id IS NOT NULL
                  OR EXISTS(SELECT 1 FROM trade_events pe WHERE pe.trade_id=prior.id AND pe.stage='execution' AND pe.decision='submitted'))
             AND ((prior.broker_order_id IS NOT NULL AND prior.broker_order_id=t.broker_order_id)
                  OR (prior.broker_position_id IS NOT NULL AND prior.broker_position_id=t.broker_position_id)
                  OR (prior.closed_at IS NOT NULL AND julianday(prior.closed_at)>=julianday(COALESCE(t.opened_at,t.created_at)))
                  OR (prior.closed_at IS NULL AND prior.status IN ('SUBMITTING','SUBMITTED_PENDING_RECONCILIATION','OPEN','RECONCILIATION_REQUIRED','EXIT_PENDING')))
            ) AS duplicate_of_trade_id
            FROM trades t {where} ORDER BY t.id DESC{pagination}""", parameters).fetchall()
        if not trades:
            return []
        ids = json.dumps([t["id"] for t in trades])
        event_params = [ids]
        event_filter = ""
        if end_at:
            event_filter = " AND created_at <= ?"
            event_params.append(end_at)
        if include_details:
            event_columns = "*"
        else:
            # Only fields required to preserve legacy status inference. Heavy
            # evidence remains in SQLite until the user opens a lifecycle.
            event_columns = """id,trade_id,created_at,stage,agent_name,status,decision,message,
                json_object('reasons',json_extract(details,'$.reasons'),
                            'execution_reasons',json_extract(details,'$.execution_reasons')) AS details"""
        events = conn.execute(f"SELECT {event_columns} FROM trade_events WHERE trade_id IN (SELECT value FROM json_each(?)){event_filter} ORDER BY id", event_params).fetchall()
        by_trade = {}
        for event in events:
            by_trade.setdefault(event["trade_id"], []).append({**dict(event), "details": json.loads(event["details"] or "{}")})
        result = []
        for trade in trades:
            item = dict(trade)
            item["company_name"] = item.get("company_name") or INSTRUMENT_NAMES.get(item["symbol"], item["symbol"])
            item["is_duplicate"] = item["duplicate_of_trade_id"] is not None and bool(
                item.get('broker_order_id') or item.get('broker_position_id') or any(
                    e['stage']=='execution' and e['decision']=='submitted' for e in by_trade.get(item['id'], [])))
            item["events"] = by_trade.get(item["id"], [])
            item["evidence_loaded"] = include_details
            if not include_details:
                item.pop("policy_json", None)
                item.pop("config_json", None)
            # Earlier news-cycle rows were all stored as ANALYSIS_ONLY unless the
            # Researcher rejected them. Derive the visible status from their saved
            # gate events without rewriting historical database records.
            if item.get("status") == "ANALYSIS_ONLY" and "OpenAI research" in str(item.get("signal_provider") or ""):
                stages = {event["stage"]: event for event in item["events"]}
                research_event = stages.get("research")
                strategy_event = stages.get("strategy")
                risk_event = stages.get("risk")
                execution_event = stages.get("execution")
                if research_event and strategy_event and risk_event and execution_event:
                    derived_status = news_candidate_lifecycle_status(
                        research_decision=research_event["decision"],
                        strategy_result={"decision": strategy_event["decision"]},
                        risk_result={**risk_event["details"], "decision": risk_event["decision"]},
                        execution_result={**execution_event["details"], "decision": execution_event["decision"]},
                    )
                    if derived_status != "ANALYSIS_ONLY":
                        item["stored_status"] = item["status"]
                        item["status"] = derived_status
                        item["status_inferred_from_events"] = True
            result.append(item)
        return result
    finally:
        conn.close()


VALIDATION_STAGE_FOR_STATUS = {
    "OPEN": "execution",
    "CLOSED": "execution",
    "EXIT_PENDING": "execution",
    "RECONCILIATION_REQUIRED": "execution",
    "CLOSED_PNL_UNAVAILABLE": "execution",
    "REJECTED_RESEARCH": "research",
    "RESEARCH_UNAVAILABLE": "research",
    "REJECTED_STRATEGY": "strategy",
    "REJECTED_RISK": "risk",
    "REJECTED_EXECUTION": "execution",
    "DEFERRED_CAPACITY": "execution",
}


@permission('operator')
async def validate_trade_outcome(trade_id: int, max_days: int = 14) -> Dict[str, Any]:
    """Compatibility API for Performance Analyst's on-demand historical analysis."""
    return await PerformanceAnalystAgent().analyze_historical_path(trade_id,max_days)


async def _analyze_historical_trade_path(trade_id: int, max_days: int = 14) -> Dict[str, Any]:
    conn = get_connection()
    trade = conn.execute(
        "SELECT id, symbol, side, status, entry_price, stop_loss_price, take_profit_price, broker_position_id "
        "FROM trades WHERE id = ?",
        (trade_id,),
    ).fetchone()
    stage = VALIDATION_STAGE_FOR_STATUS.get(trade["status"]) if trade else None
    execution = conn.execute(
        "SELECT created_at FROM trade_events WHERE trade_id = ? AND stage = ? "
        "ORDER BY id DESC LIMIT 1",
        (trade_id, stage),
    ).fetchone() if stage else None
    conn.close()

    if not trade or not stage or not execution:
        return {
            "available": False,
            "reason": "No matching research or decision-stage timestamp is available for this opportunity.",
        }
    if any(trade[field] is None for field in ("entry_price", "stop_loss_price", "take_profit_price")):
        return {
            "available": False,
            "reason": "This opportunity has no complete entry, stop-loss, and take-profit reference prices.",
        }

    result = await validate_trade_price_path(
        ticker=trade["symbol"],
        side=trade["side"],
        entry_price=trade["entry_price"],
        stop_loss_price=trade["stop_loss_price"],
        take_profit_price=trade["take_profit_price"],
        placed_at=execution["created_at"],
        max_days=max_days,
    )
    result["validated_at"] = datetime.now(timezone.utc).isoformat()
    result["validation_type"] = "historical_trade_outcome"
    result["validation_scope"] = (
        "broker_position_reference" if trade['broker_position_id'] else
        "simulated_position_reference" if trade["status"] in {"OPEN", "CLOSED"}
        else "counterfactual_opportunity"
    )
    result["trade_status_at_validation"] = trade["status"]
    result["decision_stage"] = stage
    result['reference_prices'] = {key:trade[key] for key in ('entry_price','stop_loss_price','take_profit_price')}
    result['reference_timestamp'] = execution['created_at']
    result['analysis_owner'] = 'performance_analyst'
    if result.get("available"):
        message = (
            f"Historical path checked over up to {result['window_days']} days using "
            f"{result['bars_analyzed']} five-minute bars. First outcome: {result['first_exit']}."
        )
        status = "completed"
    else:
        message = result.get("reason", "Historical price validation is unavailable.")
        status = "warning"
    record_trade_event(
        trade_id,
        "validation",
        "performance_analyst",
        status,
        "observed",
        message,
        result,
    )
    return result


@permission('operator')
async def validate_pending_trade_outcomes(
    min_age_days: float = 1,
    max_age_days: float = 18,
    max_validation_days: int = 14,
    progress_callback: Optional[Callable[[int, int, int, Optional[bool]], None]] = None,
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    low_age = float(min_age_days)
    high_age = float(max_age_days)
    if not 1.0 <= low_age <= high_age <= 18.0:
        raise ValueError("Opportunity age range must be within 1–18 days and in ascending order.")
    eligible_ids = []
    for trade in get_trade_history():
        if trade["status"] not in VALIDATION_STAGE_FOR_STATUS:
            continue
        if any(trade.get(field) is None for field in ("entry_price", "stop_loss_price", "take_profit_price")):
            continue
        if any(
            event.get("details", {}).get("validation_type") == "historical_trade_outcome"
            and event.get("details", {}).get("available")
            for event in trade["events"]
        ):
            continue
        decision_stage = VALIDATION_STAGE_FOR_STATUS[trade["status"]]
        decision_event = next(
            (event for event in reversed(trade["events"]) if event["stage"] == decision_stage),
            None,
        )
        if not decision_event:
            continue
        decision_time = datetime.fromisoformat(decision_event["created_at"].replace("Z", "+00:00"))
        if decision_time.tzinfo is None:
            decision_time = decision_time.replace(tzinfo=timezone.utc)
        age_days = (now - decision_time.astimezone(timezone.utc)).total_seconds() / 86400
        if low_age <= age_days <= high_age:
            eligible_ids.append(int(trade["id"]))

    results = []
    total = len(eligible_ids)
    for index, trade_id in enumerate(eligible_ids, start=1):
        if progress_callback:
            progress_callback(index, total, trade_id, None)
        result = await validate_trade_outcome(trade_id, max_days=max_validation_days)
        results.append({"trade_id": trade_id, **result})
        if progress_callback:
            progress_callback(index, total, trade_id, bool(result.get("available")))
    return {
        "selected_count": len(eligible_ids),
        "available_count": sum(bool(result.get("available")) for result in results),
        "unavailable_count": sum(not result.get("available") for result in results),
        "age_range_days": {"older_than": low_age, "younger_than": high_age},
        "validation_window_days": min(14, max(1, int(max_validation_days))),
        "results": results,
    }


@permission('operator')
def close_paper_trade(trade_id: int, exit_price: float) -> bool:
    conn = get_connection()
    trade = conn.execute("SELECT * FROM trades WHERE id = ? AND status IN ('OPEN','RECONCILIATION_REQUIRED','EXIT_PENDING')", (trade_id,)).fetchone()
    if not trade:
        conn.close()
        return False
    direction = 1 if trade["side"] == "LONG" else -1
    pnl = (float(exit_price) - float(trade["entry_price"] or exit_price)) * trade["quantity"] * direction
    conn.execute(
        "UPDATE trades SET status = 'CLOSED', current_price = ?, realized_pnl = ?, closed_at = CURRENT_TIMESTAMP WHERE id = ?",
        (exit_price, pnl, trade_id),
    )
    conn.execute(
        "INSERT INTO trade_events (trade_id, stage, agent_name, status, decision, message, details) VALUES (?, 'exit', 'position_manager', 'completed', 'accepted', ?, ?)",
        (trade_id, f"Paper position closed at {exit_price:.4f}; realized P&L {pnl:.2f}.", json.dumps({"exit_price": exit_price, "realized_pnl": pnl})),
    )
    conn.commit()
    conn.close()
    return True


@permission('viewer')
def get_test_workflow_runs(limit: int = 10) -> List[Dict[str, Any]]:
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM test_workflows ORDER BY id DESC LIMIT ?", (max(1, min(int(limit), 50)),)
    ).fetchall()
    conn.close()
    result = []
    for row in rows:
        item = dict(row)
        try:
            item["details"] = json.loads(item.pop("details_json") or "{}")
        except json.JSONDecodeError:
            item["details"] = {"error": "Saved workflow details are invalid."}
        result.append(item)
    return result


def _update_test_workflow(
    workflow_id: int,
    status: str,
    details: Dict[str, Any],
    *,
    order_id: Optional[str] = None,
    position_id: Optional[str] = None,
) -> None:
    conn = get_connection()
    conn.execute(
        "UPDATE test_workflows SET updated_at = CURRENT_TIMESTAMP, status = ?, "
        "broker_order_id = COALESCE(?, broker_order_id), "
        "broker_position_id = COALESCE(?, broker_position_id), details_json = ? WHERE id = ?",
        (status, order_id, position_id, json.dumps(details, sort_keys=True), workflow_id),
    )
    conn.commit()
    conn.close()


def _load_test_workflow(workflow_id: int) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    row = conn.execute("SELECT * FROM test_workflows WHERE id = ?", (workflow_id,)).fetchone()
    conn.close()
    if not row:
        return None
    item = dict(row)
    item["details"] = json.loads(item.pop("details_json") or "{}")
    return item


@permission('operator')
def sync_linked_test_workflows() -> None:
    conn = get_connection()
    rows = conn.execute("SELECT * FROM test_workflows WHERE status NOT IN ('FAILED','REJECTED_EXECUTION')").fetchall()
    for row in rows:
        details = json.loads(row["details_json"] or "{}")
        trade_id = details.get("trade_id")
        if not trade_id:
            continue
        trade = conn.execute("SELECT * FROM trades WHERE id=?", (trade_id,)).fetchone()
        if not trade or trade["status"] in {"ANALYSIS_ONLY","DEFERRED_CAPACITY"}:
            continue
        details["broker_state"] = {key: trade[key] for key in ("status","broker_fill_price","broker_fill_units","broker_fees","reconciliation_status","realized_pnl")}
        conn.execute("UPDATE test_workflows SET status=?,broker_order_id=?,broker_position_id=?,details_json=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (trade["status"],trade["broker_order_id"],trade["broker_position_id"],json.dumps(details),row["id"]))
    conn.commit(); conn.close()


def get_sample_research_inputs() -> List[Dict[str, Any]]:
    """Return saved bullish research fixtures that can be replayed in demo tests."""
    candidates = []
    for item in load_research_feed():
        symbol = str(item.get("ticker") or "").strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", symbol) or str(item.get("signal") or "").lower() != "bullish":
            continue
        timestamp = str(item.get("timestamp") or "").strip()
        notes = str(item.get("notes") or "").strip()
        if not timestamp or not notes:
            continue
        try:
            datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        candidates.append({
            "symbol": symbol,
            "timestamp": timestamp,
            "sector": str(item.get("sector") or "Unknown"),
            "signal": "bullish",
            "catalyst": str(item.get("catalyst") or "unspecified"),
            "confidence": float(item.get("confidence") or 0),
            "notes": notes,
            "source": "research_feed.json sample fixture",
        })
    return candidates


@serialized_account
@permission('operator')
async def run_demo_test_workflow(symbol: str, amount: float = 10.0) -> Dict[str, Any]:
    """Replay saved research through the same durable order path as automation."""
    symbol = str(symbol or "").strip().upper()
    amount = float(amount)
    if not math.isfinite(amount) or not 1 <= amount <= 25:
        raise ValueError("Test stake must be between $1 and $25.")
    settings = IntegrationSettings.from_environment()
    if not demo_execution_enabled(settings):
        raise ValueError("Test purchases require the eToro demo provider.")
    replay = next((r for r in get_sample_research_inputs() if r["symbol"] == symbol), None)
    if not replay:
        raise ValueError(f"No valid saved bullish sample research input is available for {symbol}.")
    conn = get_connection()
    active = conn.execute("SELECT id FROM test_workflows WHERE symbol=? AND status IN ('RUNNING','SUBMITTING','RECONCILIATION_REQUIRED','SUBMITTED_PENDING_RECONCILIATION','OPEN','EXIT_PENDING')", (symbol,)).fetchone()
    if active:
        conn.close()
        raise ValueError("This symbol already has an unresolved or open test workflow.")
    details = {"workflow_type": "sample_replay_demo_test", "research_input": replay,
               "warning": "Saved fixture test, not a new production research prediction. Included in account equity; excluded from strategy attribution.",
               "steps": [{"name": "research_replay", "status": "passed", "input": replay}]}
    cursor = conn.execute("INSERT INTO test_workflows(symbol,amount,status,details_json) VALUES (?,?,'RUNNING',?)", (symbol,amount,json.dumps(details)))
    workflow_id = cursor.lastrowid
    conn.commit(); conn.close()
    candidate = {"ticker": symbol, "company_name": symbol, "signal": replay["signal"],
                 "company_news_sentiment": replay["signal"], "confidence": replay["confidence"],
                 "notes": replay["notes"], "fundamentals": {}, "ai_analysis": {},
                 "test_workflow_id": workflow_id, "test_max_spend_usd": amount,
                 "related_news": [{"title": replay["notes"], "published_at": replay["timestamp"], "source": replay["source"]}]}
    trade_id = save_trade(symbol,"LONG",2,1,"ANALYSIS_ONLY",notes="Saved fixture demo test; not a production signal.")
    details["trade_id"] = trade_id
    # A saved fixture is explicitly replayed research; the shared helper performs
    # the actual fresh Strategist/Risk/Execution reviews before sending anything.
    record_trade_event(trade_id,"research","researcher","completed","accepted","Saved research fixture replay.",candidate)
    record_trade_event(trade_id,"strategy","strategist","waiting","accepted","Fixture admitted for fresh strategy review.",{"candidate_context":candidate})
    _update_test_workflow(workflow_id,"RUNNING",details)
    try:
        # Account lease is already held by this workflow.
        result = await place_analysis_candidate_demo_order.__wrapped__(trade_id)
        details["steps"].append({"name":"execution","status":"submitted","result":result})
    except Exception as error:
        details["steps"].append({"name":"execution","status":"failed","error":str(error),"api_logs":getattr(error,"api_logs",[])})
    conn = get_connection()
    trade = dict(conn.execute("SELECT * FROM trades WHERE id=?",(trade_id,)).fetchone())
    events = [dict(r) for r in conn.execute("SELECT * FROM trade_events WHERE trade_id=? ORDER BY id",(trade_id,))]
    conn.close()
    details["lifecycle_events"] = events
    status = trade["status"] if trade["status"] not in {"ANALYSIS_ONLY","DEFERRED_CAPACITY"} else "FAILED"
    _update_test_workflow(workflow_id,status,details,order_id=trade["broker_order_id"],position_id=trade["broker_position_id"])
    return {"workflow_id":workflow_id,"trade_id":trade_id,"status":status,"symbol":symbol,"amount":amount,
            "order_id":trade["broker_order_id"],"position_id":trade["broker_position_id"],"details":details,
            "reason": details["steps"][-1].get("error")}


@permission('operator')
async def reconcile_demo_test_workflow(workflow_id: int) -> Dict[str, Any]:
    workflow = _load_test_workflow(workflow_id)
    if not workflow:
        raise ValueError("Test workflow run was not found.")
    settings = IntegrationSettings.from_environment()
    if not demo_execution_enabled(settings):
        raise ValueError("Test workflow reconciliation requires the eToro demo provider.")
    adapter = runtime_broker_adapter(settings)
    positions = await asyncio.to_thread(adapter.get_positions)
    if not positions.get("available"):
        raise ValueError("eToro demo positions could not be verified.")
    details = workflow["details"]
    if details.get("trade_id"):
        reconcile_news_demo_positions(positions["positions"])
        sync_linked_test_workflows()
        refreshed = _load_test_workflow(workflow_id)
        return {"workflow_id": workflow_id, "status": refreshed["status"], "details": refreshed["details"]}
    instrument_id = str(details.get("instrument_id") or "")
    matches = [item for item in positions["positions"] if (
        workflow.get("broker_position_id") and str(item.get("position_id")) == str(workflow["broker_position_id"])
    ) or (instrument_id and str(item.get("instrument_id")) == instrument_id)]
    if len(matches) > 1:
        raise ValueError("Multiple matching eToro positions were found; refusing ambiguous test reconciliation.")
    position = matches[0] if matches else None
    if position:
        details["broker_position"] = position
        status = "OPEN"
        position_id = str(position.get("position_id") or workflow.get("broker_position_id") or "") or None
        details.setdefault("steps", []).append({"name": "reconciliation", "status": "open", "position_id": position_id, "fill_price": position.get("open_rate"), "units": position.get("units"), "fees": position.get("fees")})
        _update_test_workflow(workflow_id, status, details, position_id=position_id)
    elif workflow["status"] == "EXIT_PENDING":
        details.setdefault("steps", []).append({"name": "reconciliation", "status": "closed_confirmed", "message": "No longer present in the complete eToro demo positions snapshot; close P&L is not reported by this workflow."})
        _update_test_workflow(workflow_id, "CLOSED_PNL_UNAVAILABLE", details)
        status = "CLOSED_PNL_UNAVAILABLE"
    else:
        details.setdefault("steps", []).append({"name": "reconciliation", "status": "pending", "message": "Position is not yet visible in the demo portfolio."})
        _update_test_workflow(workflow_id, workflow["status"], details)
        status = workflow["status"]
    return {"workflow_id": workflow_id, "status": status, "details": details}


@serialized_account
@permission('operator')
async def close_demo_test_workflow(workflow_id: int) -> Dict[str, Any]:
    workflow = _load_test_workflow(workflow_id)
    if not workflow or workflow.get("status") != "OPEN" or not workflow.get("broker_position_id"):
        raise ValueError("Only a reconciled open test position can be closed.")
    settings = IntegrationSettings.from_environment()
    if not demo_execution_enabled(settings):
        raise ValueError("Test position closes require the eToro demo provider.")
    if workflow["details"].get("trade_id"):
        result = await request_etoro_demo_close.__wrapped__(int(workflow["details"]["trade_id"]))
        sync_linked_test_workflows()
        return {"workflow_id": workflow_id, "status": "EXIT_PENDING", "close": result}
    adapter = runtime_broker_adapter(settings)
    broker_positions = await asyncio.to_thread(adapter.get_positions)
    if not broker_positions.get("available") or not any(
        str(item.get("position_id")) == str(workflow["broker_position_id"])
        for item in broker_positions.get("positions", [])
    ):
        raise ValueError("The test position is no longer present in the broker snapshot; refresh its state before closing.")
    # Older fixture workflows predate linked trade lifecycles. Adopt the known
    # broker position for recovery tracking; this records an existing fill,
    # never submits another entry order.
    position=next(p for p in broker_positions['positions'] if str(p.get('position_id'))==str(workflow['broker_position_id']))
    c=get_connection()
    existing=c.execute('SELECT id FROM trades WHERE broker_position_id=?',(str(workflow['broker_position_id']),)).fetchall();c.close()
    if len(existing)>1:raise ValueError('Multiple lifecycles reference the test position; resolve its identity before closing.')
    if existing:trade_id=existing[0]['id']
    else:
        trade_id=save_trade(workflow['symbol'],position['side'],float(position.get('leverage') or 1),1,'OPEN',
            notes='Existing legacy test position adopted for durable close tracking; no new order submitted.',
            entry_price=position['open_rate'],quantity=abs(float(position['units'])),
            allocated_capital=float(position.get('amount') or 0),stop_loss_price=position.get('stop_loss_price'),take_profit_price=position.get('take_profit_price'))
        c=get_connection();c.execute('UPDATE trades SET broker_position_id=?,broker_fill_price=?,broker_fill_units=?,policy_json=? WHERE id=?',
            (str(workflow['broker_position_id']),position['open_rate'],abs(float(position['units'])),json.dumps({'test_workflow_id':workflow_id,'framework':'LEGACY_TEST_RECOVERY'}),trade_id));c.commit();c.close()
    details=workflow['details'];details['trade_id']=trade_id
    _update_test_workflow(workflow_id,'OPEN',details)
    result=await request_etoro_demo_close.__wrapped__(int(trade_id))
    sync_linked_test_workflows()
    return {'workflow_id':workflow_id,'status':'EXIT_PENDING','close':result}



@serialized_account
@permission('operator')
async def request_etoro_demo_close(trade_id: int) -> Dict[str, Any]:
    settings = IntegrationSettings.from_environment()
    if not demo_execution_enabled(settings):
        raise ValueError("Only an eToro demo position can be closed through this action.")
    conn = get_connection()
    trade = conn.execute("SELECT * FROM trades WHERE id = ? AND status IN ('OPEN','RECONCILIATION_REQUIRED')", (trade_id,)).fetchone()
    conn.close()
    if not trade or not trade["broker_position_id"]:
        raise ValueError("No known eToro demo position ID is stored for this trade.")
    adapter = runtime_broker_adapter(settings)
    snapshot = await asyncio.to_thread(adapter.get_positions)
    if not snapshot.get("available") or not any(str(p.get("position_id")) == str(trade["broker_position_id"]) for p in snapshot.get("positions", [])):
        raise ValueError("The broker did not verify that this position is currently open.")
    position = next(p for p in snapshot['positions'] if str(p.get('position_id'))==str(trade['broker_position_id']))
    manager=PositionManagerAgent().recovery_manager()
    manager.import_legacy(dict(trade),position)
    return await manager.request_close(dict(trade),position,adapter,'User requested closure; awaiting broker confirmation.')



@serialized_account
@permission('operator')
async def update_etoro_demo_protection(
    trade_id: int, stop_loss_price: float, take_profit_price: float,
) -> Dict[str, Any]:
    """Submit one user-requested SL/TP update and persist it for reconciliation."""
    settings = IntegrationSettings.from_environment()
    if not demo_execution_enabled(settings):
        raise ValueError("Protection updates are available only for eToro demo positions.")
    stop = float(stop_loss_price)
    target = float(take_profit_price)
    if not math.isfinite(stop) or not math.isfinite(target) or stop <= 0 or target <= 0:
        raise ValueError("Stop loss and take profit must be positive finite prices.")
    conn = get_connection()
    trade = conn.execute(
        "SELECT * FROM trades WHERE id = ? AND status IN ('OPEN','RECONCILIATION_REQUIRED')",
        (int(trade_id),),
    ).fetchone()
    conn.close()
    if not trade or not trade["broker_position_id"]:
        raise ValueError("No verified open eToro demo position is linked to this trade.")

    adapter = runtime_broker_adapter(settings)
    snapshot = await asyncio.to_thread(adapter.get_positions)
    matches = [
        position for position in snapshot.get("positions", [])
        if str(position.get("position_id")) == str(trade["broker_position_id"])
    ]
    if len(matches) != 1:
        raise ValueError("The broker did not return exactly one matching open position.")
    position = matches[0]
    instrument_id = position.get("instrument_id")
    mark = float(position.get("current_rate") or 0)
    if mark <= 0 and instrument_id:
        rate = await asyncio.to_thread(adapter.get_rate, int(instrument_id))
        mark = float(rate.get("bid" if str(trade["side"]).upper() == "LONG" else "ask") or 0)
    if mark <= 0:
        mark = float(position.get("open_rate") or 0)
    if mark <= 0:
        raise ValueError("The broker did not provide a usable position price.")
    side = str(trade["side"] or position.get("side") or "").upper()
    if side == "LONG" and not (stop < mark < target):
        raise ValueError("For a LONG position, stop loss must be below and take profit above the current broker price.")
    if side == "SHORT" and not (target < mark < stop):
        raise ValueError("For a SHORT position, take profit must be below and stop loss above the current broker price.")
    if side not in {"LONG", "SHORT"}:
        raise ValueError("The stored position direction is unavailable.")

    result = await PositionManagerAgent().recovery_manager().request_protection(dict(trade),position,adapter,stop,target,explicit=True)
    if result.get('deduplicated'):
        return {'status':'pending','stop_loss_price':stop,'take_profit_price':target,'response':result}
    policy = json.loads(trade["policy_json"] or "{}")
    signature = json.dumps(
        {"stop_loss_price": round(stop, 8), "take_profit_price": round(target, 8)},
        sort_keys=True,
    )
    policy["last_protection_request"] = time.time()
    policy["last_protection_request_signature"] = signature
    policy["protection_updated_manually"] = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    conn.execute(
        "UPDATE trades SET stop_loss_price=?, take_profit_price=?, status='RECONCILIATION_REQUIRED', "
        "reconciliation_status='protection_update_pending', stop_state='broker_verification_pending', policy_json=? WHERE id=?",
        (stop, target, json.dumps(policy, sort_keys=True), int(trade_id)),
    )
    conn.commit()
    conn.close()
    if result.get('already_applied'):
        conn=get_connection()
        conn.execute("UPDATE trades SET status='OPEN',reconciliation_status='reconciled',stop_state='broker_reported_matches_requested' WHERE id=?",(trade_id,));conn.commit();conn.close()
        record_trade_event(int(trade_id),'protection','position_manager','completed','accepted','Fresh broker snapshot already reports the requested protection; no PATCH was sent.',{'stop_loss_price':stop,'take_profit_price':target})
    return {"status": "already_applied" if result.get('already_applied') else "submitted", "stop_loss_price": stop, "take_profit_price": target, "response": result}


@permission('operator')
def save_signal(sector: str, signal: str, catalyst: str, confidence: float, payload: Dict[str, Any]) -> None:
    conn = get_connection()
    conn.execute(
        "INSERT INTO signals (sector, signal, catalyst, confidence, payload) VALUES (?, ?, ?, ?, ?)",
        (sector, signal, catalyst, confidence, json.dumps(workflow_store.compact_operational_detail(payload), sort_keys=True)),
    )
    conn.commit()
    conn.close()


@permission('operator')
def save_news_articles(articles: List[Dict[str, Any]]) -> Dict[str, int]:
    conn = get_connection()
    inserted = 0
    updated = 0
    for article in articles:
        fetched_at = datetime.fromisoformat(
            article["fetched_at"].replace("Z", "+00:00")
        ).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        existing = conn.execute(
            "SELECT 1 FROM news_articles WHERE article_key = ?",
            (article["article_key"],),
        ).fetchone()
        cursor = conn.execute(
            """
            INSERT INTO news_articles
                (article_key, ticker, title, summary, source, url, published_at, fetched_at, payload)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(article_key) DO UPDATE SET
                ticker = excluded.ticker,
                title = excluded.title,
                summary = excluded.summary,
                source = excluded.source,
                url = excluded.url,
                published_at = excluded.published_at,
                fetched_at = excluded.fetched_at,
                payload = excluded.payload,
                relevance_status = CASE
                    WHEN news_articles.title != excluded.title OR news_articles.summary != excluded.summary
                    THEN 'unreviewed' ELSE news_articles.relevance_status END,
                relevance_tickers = CASE
                    WHEN news_articles.title != excluded.title OR news_articles.summary != excluded.summary
                    THEN '' ELSE news_articles.relevance_tickers END,
                relevance_reason = CASE
                    WHEN news_articles.title != excluded.title OR news_articles.summary != excluded.summary
                    THEN '' ELSE news_articles.relevance_reason END,
                relevance_analyzed_at = CASE
                    WHEN news_articles.title != excluded.title OR news_articles.summary != excluded.summary
                    THEN NULL ELSE news_articles.relevance_analyzed_at END
            """,
            (
                article["article_key"], article["ticker"], article["title"],
                article.get("summary", ""), article.get("source", "Yahoo Finance"),
                article.get("url", ""), article.get("published_at"),
                fetched_at, json.dumps(article, sort_keys=True),
            ),
        )
        if existing:
            updated += cursor.rowcount
        else:
            inserted += cursor.rowcount
        for ticker in set([article["ticker"], *(article.get("related_tickers") or [])]):
            conn.execute("INSERT INTO article_companies(article_key,ticker,evidence) VALUES (?,?,?) ON CONFLICT(article_key,ticker) DO UPDATE SET evidence=excluded.evidence", (article["article_key"], str(ticker).upper(), article.get("association_evidence") or "Yahoo ticker news association"))
    conn.commit()
    conn.close()
    return {"inserted": inserted, "updated": updated}


@permission('viewer')
def get_news_articles(
    start_at: Optional[str] = None,
    end_at: Optional[str] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    conditions = []
    parameters: List[Any] = []
    if start_at:
        conditions.append("fetched_at >= ?")
        parameters.append(start_at)
    if end_at:
        conditions.append("fetched_at <= ?")
        parameters.append(end_at)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    parameters.append(limit)
    conn = get_connection()
    rows = conn.execute(
        f"SELECT article_key, ticker, title, summary, source, url, published_at, fetched_at, relevance_status, relevance_tickers, relevance_reason, relevance_analyzed_at FROM news_articles {where_clause} ORDER BY fetched_at DESC LIMIT ?",
        parameters,
    ).fetchall()
    conn.close()
    articles = [dict(row) for row in rows]
    for article in articles:
        article["relevance_tickers"] = [ticker for ticker in article["relevance_tickers"].split(",") if ticker]
    return articles


def classify_research_headlines(
    headlines: List[Dict[str, Any]], candidates: List[Dict[str, Any]],
) -> Dict[str, int]:
    sector_terms = {
        "technology": ("artificial intelligence", "ai", "semiconductor", "chip", "memory", "cloud", "software", "data center", "datacenter", "compute", "earnings", "guidance"),
        "energy": ("crude", "oil", "opec", "inventory", "inventories", "natural gas", "energy", "refinery", "production"),
    }
    totals = {"relevant": 0, "not_relevant": 0}
    for headline in headlines:
        text = f"{headline.get('title', '')} {headline.get('summary', '')}".lower()
        matched_tickers = []
        reasons = []
        for candidate in candidates:
            ticker = str(candidate.get("ticker", "")).upper()
            company = str(candidate.get("company_name", "")).lower()
            if ticker and headline.get("ticker", "").upper() == ticker:
                matched_tickers.append(ticker)
                reasons.append(f"Ticker matches {ticker}")
                continue
            if company and company in text:
                matched_tickers.append(ticker)
                reasons.append(f"Company name matches {company}")
                continue
            terms = sector_terms.get(str(candidate.get("sector", "")).lower(), ())
            matching_terms = [
                term for term in terms
                if (" " in term and term in text) or (" " not in term and re.search(rf"\b{re.escape(term)}\b", text))
            ]
            if matching_terms:
                matched_tickers.append(ticker)
                reasons.append(f"{candidate.get('sector')} topic match: {', '.join(matching_terms[:3])}")

        matched_tickers = list(dict.fromkeys(filter(None, matched_tickers)))
        status = "relevant" if matched_tickers else "not relevant"
        reason = "; ".join(dict.fromkeys(reasons)) if reasons else "No matching candidate ticker, company, or sector research terms."
        update_news_relevance(headline["article_key"], status, matched_tickers, reason)
        totals["relevant" if matched_tickers else "not_relevant"] += 1
    return totals


@permission('operator')
def update_news_relevance(article_key: str, status: str, tickers: List[str], reason: str) -> None:
    conn = get_connection()
    conn.execute(
        "UPDATE news_articles SET relevance_status = ?, relevance_tickers = ?, relevance_reason = ?, relevance_analyzed_at = CURRENT_TIMESTAMP WHERE article_key = ?",
        (status, ",".join(tickers), reason, article_key),
    )
    conn.commit()
    conn.close()


@permission('operator')
async def run_hourly_news_fetch() -> Dict[str, int]:
    settings = IntegrationSettings.from_environment()
    if settings.news_provider not in {"yfinance", "yahoo", "yahoo_finance"}:
        logger.info("News provider is '%s'; skipping remote news fetch.", settings.news_provider)
        return {"fetched": 0, "inserted": 0, "updated": 0}

    try:
        articles = await YahooFinanceNewsProvider(settings).fetch_news()
        counts = save_news_articles(articles)
        
        # The eToro workflow discovers research candidates from article tickers;
        # do not classify its headlines against the retired fixed research feed.
        if not demo_execution_enabled(IntegrationSettings.from_environment()):
            researcher = ResearcherAgent()
            market_data = await researcher.run_data_fetch(max_candidates=100)
            candidates = market_data.get("candidates", [])
            if candidates:
                recent_news = get_news_articles(limit=200)
                classification_results = classify_research_headlines(recent_news, candidates)
                logger.info(
                    "Headline classification after fetch: %d relevant, %d not relevant",
                    classification_results.get("relevant", 0),
                    classification_results.get("not_relevant", 0),
                )
        
        record_agent_event(
            "researcher", "completed", "hourly_news_fetch",
            f"Fetched {len(articles)} Yahoo Finance headlines; stored {counts['inserted']} new and refreshed {counts['updated']} existing articles.",
            "accepted" if articles else "rejected",
            {"fetched": len(articles), **counts},
        )
        logger.info("Hourly Yahoo news fetch completed: %d fetched, %d new, %d refreshed", len(articles), counts["inserted"], counts["updated"])
        return {"fetched": len(articles), **counts}
    except Exception as error:
        logger.exception("Hourly news fetch failed; the dummy research feed remains available")
        record_agent_event(
            "researcher", "warning", "hourly_news_fetch", str(error), "rejected", {}
        )
        return {"fetched": 0, "inserted": 0, "updated": 0}


@permission('operator')
def save_trade(
    symbol: str,
    side: str,
    leverage: float,
    exit_target: float,
    status: str,
    notes: Optional[str] = None,
    allocated_capital: float = 0,
    entry_price: Optional[float] = None,
    current_price: Optional[float] = None,
    quantity: float = 0,
    company_name: str = "",
    stop_loss_price: Optional[float] = None,
    take_profit_price: Optional[float] = None,
    signal_timestamp: Optional[str] = None,
    signal_provider: Optional[str] = None,
    quote_provider: Optional[str] = None,
    quote_timestamp: Optional[str] = None,
) -> int:
    conn = get_connection()
    cursor = conn.execute(
        "INSERT INTO trades (symbol, side, leverage, exit_target, status, notes, allocated_capital, entry_price, current_price, quantity, company_name, stop_loss_price, take_profit_price, signal_timestamp, signal_provider, quote_provider, quote_timestamp, application_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (symbol, side, leverage, exit_target, status, notes, allocated_capital, entry_price, current_price, quantity, company_name, stop_loss_price, take_profit_price, signal_timestamp, signal_provider, quote_provider, quote_timestamp, APP_VERSION),
    )
    conn.commit()
    trade_id = int(cursor.lastrowid)
    conn.close()
    return trade_id


@permission('operator')
def save_risk_event(pnl: float, volatility: float, action: str, details: str) -> None:
    conn = get_connection()
    conn.execute(
        "INSERT INTO risk_events (pnl, volatility, action, details) VALUES (?, ?, ?, ?)",
        (pnl, volatility, action, details),
    )
    conn.commit()
    conn.close()


@permission('viewer')
def get_dashboard_summary(start_at: Optional[str] = None, end_at: Optional[str] = None, *, include_details: bool = True) -> Dict[str, Any]:
    conn = get_connection()
    conditions = []
    parameters: List[str] = []
    if start_at:
        conditions.append("created_at >= ?")
        parameters.append(start_at)
    if end_at:
        conditions.append("created_at <= ?")
        parameters.append(end_at)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    signal_columns = "sector,signal,catalyst,confidence,created_at" + (",payload" if include_details else "")
    latest_signal = conn.execute(
        f"SELECT {signal_columns} FROM signals {where_clause} ORDER BY id DESC LIMIT 1",
        parameters,
    ).fetchone()
    latest_trade = conn.execute(
        f"SELECT symbol, side, leverage, exit_target, status, notes, created_at FROM trades {where_clause} ORDER BY id DESC LIMIT 1",
        parameters,
    ).fetchone()
    risk_events = conn.execute(
        f"SELECT pnl, volatility, action, details, created_at FROM risk_events {where_clause} ORDER BY id DESC LIMIT 5",
        parameters,
    ).fetchall()
    conn.close()
    agent_summary = get_agent_summary(start_at, end_at)
    portfolio = get_portfolio_summary(end_at)
    performance = get_broker_performance()
    if demo_execution_enabled(IntegrationSettings.from_environment()) and performance.get("broker_equity") is not None:
        portfolio.update(starting_capital=performance["first_observed_equity"],
                         account_equity=performance["broker_equity"], cash_available=performance["cash_available"],
                         invested_capital=performance["invested_capital"], gross_exposure=performance["gross_exposure"],
                         source=performance["source"], as_of=performance["as_of"])

    return {
        "latest_signal": dict(latest_signal) if latest_signal else None,
        "latest_trade": dict(latest_trade) if latest_trade else None,
        "risk_events": [dict(row) for row in risk_events],
        "agents": agent_summary,
        "decision_timeline": get_decision_timeline(start_at, end_at) if include_details else [],
        "portfolio": portfolio,
        "broker_performance": performance,
        "open_positions": get_open_positions(),
        "trades": get_trade_history(start_at, end_at, include_details=include_details),
        "news": get_news_articles(start_at, end_at),
    }


def _research_error_details(error: Exception) -> Dict[str, Any]:
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", {}) or {}
    body = getattr(error, "body", None)
    api_error = body.get("error", body) if isinstance(body, dict) else {}
    if not isinstance(api_error, dict):
        api_error = {}
    status_code = getattr(error, "status_code", None) or getattr(response, "status_code", None)
    try:
        status_code = int(status_code) if status_code is not None else None
    except (TypeError, ValueError):
        status_code = None
    code = getattr(error, "code", None) or api_error.get("code")
    request_id = getattr(error, "request_id", None) or headers.get("x-request-id")
    header_names = (
        "retry-after",
        "x-ratelimit-limit-requests",
        "x-ratelimit-remaining-requests",
        "x-ratelimit-reset-requests",
        "x-ratelimit-limit-tokens",
        "x-ratelimit-remaining-tokens",
        "x-ratelimit-reset-tokens",
    )
    rate_limit_headers = {
        name: str(headers[name])
        for name in header_names
        if name in headers and headers[name] is not None
    }
    return {
        "error_type": type(error).__name__,
        "status_code": status_code,
        "code": str(code)[:100] if code is not None else None,
        "request_id": str(request_id)[:120] if request_id is not None else None,
        "rate_limit_headers": rate_limit_headers,
        "rate_limited": type(error).__name__ == "RateLimitError" or status_code == 429,
    }


class ResearcherAgent:
    def __init__(self):
        self._rate_limit_details: Optional[Dict[str, Any]] = None

    async def analyze_news_candidate(
        self,
        *,
        ticker: str,
        company_name: str,
        sector: Optional[str],
        headlines: List[Dict[str, Any]],
        fundamentals: Dict[str, Any],
        market_context: Dict[str, Any],
        research_adapter: Optional[OpenAIResearchAdapter],
    ) -> Dict[str, Any]:
        """Analyze a live news-discovered company using the available evidence."""
        if not get_agent_rules().get("researcher", {}).get("enabled", True):
            return {"status":"unavailable", "signal":"neutral", "confidence":0.0, "reason":"Researcher Agent is disabled."}
        if research_adapter is None:
            return {
                "status": "unavailable",
                "reason": "OpenAI research is disabled or OPENAI_API_KEY is not configured.",
                "signal": "neutral",
                "confidence": 0.0,
            }
        from news_evidence import select_headlines, research_fingerprint, cached_research, remember_research
        selected, selection = select_headlines(ticker, company_name, headlines)
        subject = {
                "ticker": ticker,
                "company_name": company_name,
                "sector": sector,
                "background": "News-discovered candidate. Base the assessment on the supplied dated evidence; identify uncertainty and do not invent facts.",
                "headlines": selected,
                "fundamentals": fundamentals,
                "market_context": market_context,
            }
        fingerprint = research_fingerprint(subject, getattr(getattr(research_adapter, "settings", None), "openai_model", "unknown"))
        conn = get_connection()
        try:
            prior = cached_research(conn, ticker, fingerprint)
        finally:
            conn.close()
        if prior:
            return {**prior, "headline_selection": selection}
        if self._rate_limit_details:
            return {
                "status": "unavailable",
                "reason": "Research paused for this cycle after an OpenAI rate-limit response.",
                "signal": "neutral",
                "confidence": 0.0,
                "error_type": self._rate_limit_details["error_type"],
                "error_details": {**self._rate_limit_details, "circuit_open": True},
                "rate_limited": True,
            }
        try:
            result = await research_adapter.research(subject)
            result = {**result, "status": "available", "headline_selection": selection}
            conn = get_connection()
            try:
                remember_research(conn, ticker, fingerprint, result)
            finally:
                conn.close()
            return result
        except Exception as error:
            logger.warning("Researcher OpenAI analysis failed for %s: %s", ticker, type(error).__name__)
            error_details = _research_error_details(error)
            if error_details["rate_limited"]:
                self._rate_limit_details = error_details
            return {
                "status": "unavailable",
                "reason": f"Research request failed ({type(error).__name__}).",
                "signal": "neutral",
                "confidence": 0.0,
                "error_type": error_details["error_type"],
                "error_details": error_details,
                "rate_limited": error_details["rate_limited"],
            }

    def _next_payload_for_sector(self, sector: str) -> Dict[str, Any]:
        feed = load_research_feed()
        candidates = [item for item in feed if item.get("sector") == sector]
        if not candidates:
            candidates = feed
        conn = get_connection()
        fetch_count = conn.execute("SELECT COUNT(*) AS count FROM signals WHERE sector = ?", (sector,)).fetchone()["count"]
        conn.close()
        selected = candidates[int(fetch_count) % len(candidates)]
        ticker = selected.get("ticker", "UNKNOWN")
        return {
            "sector": selected.get("sector", sector),
            "signal": selected.get("signal", "neutral"),
            "catalyst": selected.get("catalyst", "macro"),
            "confidence": float(selected.get("confidence", 0.5)),
            "ticker": ticker,
            "company_name": selected.get("company_name", INSTRUMENT_NAMES.get(ticker, ticker)),
            "price": float(selected["price"]) if selected.get("price") is not None else None,
            "notes": selected.get("notes", "No notes supplied."),
            "timestamp": selected.get("timestamp", "2026-10-03T00:00:00Z"),
        }

    async def poll_technology(self) -> Dict[str, Any]:
        rules = get_agent_rules().get("researcher", DEFAULT_AGENT_RULES["researcher"])
        logger.info("Polling technology market signals...")
        await asyncio.sleep(0.2)
        payload = self._next_payload_for_sector("Technology")
        allowed = bool(rules.get("enabled", True)) and "Technology" in rules.get("allowed_sectors", ["Technology", "Energy"])
        decision = "accepted" if allowed else "rejected"
        save_signal(
            sector="Technology",
            signal=payload["signal"],
            catalyst=payload["catalyst"],
            confidence=payload["confidence"],
            payload=payload,
        )
        record_agent_event(
            "researcher",
            "completed",
            "fetch_market_data",
            f"Technology data fetched with confidence {payload['confidence']}",
            decision,
            payload,
        )
        return payload

    async def poll_energy(self) -> Dict[str, Any]:
        rules = get_agent_rules().get("researcher", DEFAULT_AGENT_RULES["researcher"])
        logger.info("Polling energy macro shifts...")
        await asyncio.sleep(0.2)
        payload = self._next_payload_for_sector("Energy")
        allowed = bool(rules.get("enabled", True)) and "Energy" in rules.get("allowed_sectors", ["Technology", "Energy"])
        decision = "accepted" if allowed else "rejected"
        save_signal(
            sector="Energy",
            signal=payload["signal"],
            catalyst=payload["catalyst"],
            confidence=payload["confidence"],
            payload=payload,
        )
        record_agent_event(
            "researcher",
            "completed",
            "fetch_market_data",
            f"Energy data fetched with confidence {payload['confidence']}",
            decision,
            payload,
        )
        return payload

    async def run_data_fetch(self, max_candidates: int) -> Dict[str, Any]:
        rules = get_agent_rules().get("researcher", DEFAULT_AGENT_RULES["researcher"])
        allowed_sectors = rules.get("allowed_sectors", ["Technology", "Energy"])
        feed = load_research_feed()
        candidates_by_ticker: Dict[str, Dict[str, Any]] = {}
        for item in feed:
            sector = item.get("sector", "Unknown")
            ticker = str(item.get("ticker", "UNKNOWN")).upper()
            if sector not in allowed_sectors or ticker == "UNKNOWN":
                continue
            candidates_by_ticker[ticker] = {
                "sector": sector,
                "signal": str(item.get("signal", "neutral")).lower(),
                "catalyst": item.get("catalyst", "macro"),
                "confidence": float(item.get("confidence", 0.5)),
                "ticker": ticker,
                "company_name": item.get("company_name", INSTRUMENT_NAMES.get(ticker, ticker)),
                "price": float(item["price"]) if item.get("price") is not None else None,
                "notes": item.get("notes", "No notes supplied."),
                "timestamp": item.get("timestamp", ""),
            }
        candidate_pool = sorted(
            candidates_by_ticker.values(),
            key=lambda item: item["timestamp"],
        )
        if not candidate_pool:
            record_agent_event(
                "researcher", "warning", "candidate_pool",
                "No candidates matched the enabled researcher sectors.", "rejected", {},
            )
            return {"candidates": [], "candidate_pool_size": 0}

        conn = get_connection()
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'research_candidate_offset'"
        ).fetchone()
        offset = int(row["value"]) % len(candidate_pool) if row else 0
        rotated_pool = candidate_pool[offset:] + candidate_pool[:offset]
        selected = rotated_pool[:max(0, int(max_candidates))]
        next_offset = (offset + len(selected)) % len(candidate_pool)
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES ('research_candidate_offset', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(next_offset),),
        )
        conn.commit()
        conn.close()

        record_agent_event(
            "researcher", "completed", "candidate_pool",
            f"Selected {len(selected)} of {len(candidate_pool)} unique candidates for this cycle.",
            "accepted" if selected else "rejected",
            {
                "candidate_pool_size": len(candidate_pool),
                "selected_count": len(selected),
                "max_fetch_per_cycle": max_candidates,
                "rotation_offset": offset,
                "tickers": [candidate["ticker"] for candidate in selected],
            },
        )
        return {"candidates": selected, "candidate_pool_size": len(candidate_pool)}


class StrategistAgent:
    def analyze_and_decide(self, market_data: Dict[str, Any]) -> Dict[str, Any]:
        rules = get_agent_rules().get("strategist", DEFAULT_AGENT_RULES["strategist"])
        logger.info("Analyzing market data and forming strategy...")
        tech_data = market_data.get("tech_data", {})
        energy_data = market_data.get("energy_data", {})

        signal = tech_data.get("signal")
        researcher_bias = "LONG" if signal == "bullish" else "SHORT" if signal == "bearish" else "HOLD"
        quote = tech_data.get('market_quote') or {}
        risk_rules = get_agent_rules().get('risk_manager')
        direction_proposal = propose_entry_direction(tech_data, rules, risk_rules)
        analytics_proposal = direction_proposal.get('side', researcher_bias)

        def candidate_for_side(side):
            price = quote.get('ask' if side == 'LONG' else 'bid') if side in {'LONG', 'SHORT'} else None
            return {**tech_data, 'strategist_direction_evidence': direction_proposal,
                    **({'price': price} if price else {})}

        # Research records the catalyst bias. Strategist direction comes from
        # measured post-news/session price evidence, including when Research is neutral.
        primary_candidate = candidate_for_side(analytics_proposal)
        primary_gate = evaluate_strategist_gate(
            primary_candidate, analytics_proposal, market_data.get("recent_news", []),
            rules, risk_rules=risk_rules,
        )
        position = analytics_proposal
        tech_data = primary_candidate
        decision_gate = primary_gate
        alternate_gate = None
        direction_resolution = {
            'researcher_bias': researcher_bias,
            'analytics_proposal': analytics_proposal,
            'selected_direction': position,
            'selected_by': 'strategist',
            'proposal_source': direction_proposal.get('source'),
            'proposal_reason': direction_proposal.get('reason'),
            'proposal_evidence': direction_proposal.get('evidence', {}),
            'reason': (
                'Market reaction selected the direction and passed the Strategist gate: '
                + str(direction_proposal.get('reason')) if primary_gate.get('accepted') else
                'No trade direction passed from observed market reaction: ' + str(direction_proposal.get('reason'))
            ),
            'researcher_bias_gate': None,
            'market_direction_gate': {'accepted': bool(primary_gate.get('accepted')),
                                      'rejection_reasons': primary_gate.get('rejection_reasons', [])},
            'alternate_gate': None,
        }
        decision_gate['direction_resolution'] = direction_resolution
        default_leverage_value = float(rules.get("default_leverage", 2))
        max_leverage_value = float(rules.get("max_leverage", 3))
        if (
            not math.isfinite(default_leverage_value)
            or not math.isfinite(max_leverage_value)
            or not default_leverage_value.is_integer()
            or not max_leverage_value.is_integer()
        ):
            raise ValueError("Strategist default_leverage and max_leverage must be whole numbers.")
        default_leverage = int(default_leverage_value)
        max_leverage = int(max_leverage_value)
        minimum_leverage = max(2, int(float(rules.get("minimum_leverage", 2))))
        leverage = max(minimum_leverage, min(default_leverage, max_leverage))
        exit_target = (
            1 + BASE_TAKE_PROFIT_PCT
            if position == "LONG"
            else 1 - BASE_TAKE_PROFIT_PCT
            if position == "SHORT"
            else 1.0
        )
        recent_news = market_data.get("recent_news", [])
        trend_note = decision_gate.get("decision_message", "")
        direction_note = (f" Direction resolution: Researcher bias {researcher_bias}; proposal {analytics_proposal} "
                          f"from {direction_proposal.get('source')}; selected {position}. "
                          f"{direction_resolution['reason']}")
        decision = "accepted" if decision_gate["accepted"] and leverage > 0 else "rejected"
        if leverage <= 0:
            decision_gate["rejection_reasons"].append("Proposed leverage is not positive.")
            decision_gate["accepted"] = False

        payload = {
            "position": position,
            "leverage": leverage,
            "exit_target": exit_target,
            "assets": [tech_data.get("ticker", "AAPL"), energy_data.get("ticker", "USOIL")],
            "research_input": {
                "signal": tech_data.get("signal"),
                "confidence": tech_data.get("confidence"),
                "catalyst": tech_data.get("catalyst"),
                "notes": tech_data.get("notes"),
            },
            "news_context": recent_news,
            "ai_analysis": tech_data.get("ai_analysis"),
            "fundamentals": tech_data.get("fundamentals", {}),
            "daily_trend_context": tech_data.get("daily_trend_context", {}),
            "market_quote": tech_data.get("market_quote", {}),
            "market_session_context": tech_data.get("market_session_context", {}),
            "decision_gate": decision_gate,
            "notes": decision_gate.get("notes") or (
                f"Received {len(recent_news)} headlines; decision applied confidence, company evidence, and available trend context."
            ),
        }
        record_agent_event(
            "strategist",
            "completed",
            "build_strategy",
            (
                f"Strategist approved {position} at {float(tech_data.get('confidence', 0.0)):.0%} confidence."
                if decision == "accepted"
                else f"Strategist rejected {position}: {' '.join(decision_gate['rejection_reasons'])}"
            ) + direction_note + decision_note(decision_gate.get("volume_confirmation")) + trend_note,
            decision,
            payload,
        )
        return payload


class RiskManagerAgent:
    def review_position_invalidation(self,trade,evidence,observed_at):
        return position_timing.invalidation_reason(trade,evidence,observed_at,
            max_age_hours=get_agent_rules()['execution'].get('max_research_age_hours',24))

    def build_shadow_plan(self, risk, policy, instrument_id):
        return shadow_tracking.build_plan(get_agent_rules()["risk_manager"], risk, policy, instrument_id)

    def review_open_position_target(self, trade, position, quote, bars):
        """Review a target-only change; existing stop and broker quantity stay fixed."""
        from price_structure import multi_timeframe_structure, structure_target
        result={'id':trade['id'],'symbol':trade['symbol'],'status':'skipped'}
        if not is_fresh_broker_quote(quote):
            return {**result,'reason':'No fresh eToro quote'}
        policy=json.loads(trade.get('policy_json') or '{}')
        if policy.get('framework') == 'CONDITIONAL_MEAN_REVERSION':
            return {**result,'reason':'Mean-reversion anchor target retained'}
        rules=get_agent_rules()['risk_manager']
        if not rules.get('structure_targets_enabled',True):
            return {**result,'reason':'Structure targets disabled'}
        structure=multi_timeframe_structure(bars)
        if not structure.get('available'):
            return {**result,'reason':structure.get('reason','Structure unavailable')}
        side=trade['side']
        if side not in {'LONG','SHORT'} or position.get('side',side)!=side:
            return {**result,'reason':'Position direction unavailable or inconsistent'}
        sign=1 if side=='LONG' else -1
        entry=float(position['open_rate']); units=abs(float(position['units']))
        stop=float(position['stop_loss_price']); old=float(position['take_profit_price'])
        mark=float(quote['bid' if side=='LONG' else 'ask'])
        atr=float(bars.iloc[-1]['atr14'])
        source_atr=float(policy.get('atr14') or atr)
        captured=json.loads(trade.get('config_json') or '{}').get('risk_manager') or rules
        baseline=entry+sign*source_atr*min(float(captured.get('stop_atr_multiple',2))*float(captured.get('target_reward_risk',1.5)), float(rules.get('max_target_atr_multiple',3)))
        target,evidence=structure_target(side,entry,baseline,atr,structure,
            mode=rules.get('structure_target_mode','range_boundary'),
            range_months=rules.get('structure_range_months',1),range_weeks=rules.get('structure_range_weeks',4))
        result.update(entry=entry,current_price=mark,stop=stop,old_target=old,new_target=target,
            baseline_target=baseline,baseline_atr=source_atr,
            baseline_atr_source='entry-time policy' if policy.get('atr14') else 'current completed bars; entry-time ATR unavailable',evidence=evidence)
        if not all(math.isfinite(v) and v>0 for v in [entry,units,stop,old,mark,atr,source_atr,target]):
            return {**result,'reason':'Invalid broker or market fields'}
        hours=float(policy.get('holding_hours',48))
        opened=position.get('opened_at') or trade.get('opened_at')
        if opened:hours=max(hours,(datetime.now(timezone.utc)-position_timing.stamp(opened)).total_seconds()/3600)
        cost_per_unit=entry*(float(rules.get('estimated_roundtrip_cost_bps',10))/10000+float(rules.get('estimated_financing_annual_pct',8))/100*hours/8760)+max(0,float(trade.get('broker_fees') or 0))/units
        reward=sign*(target-entry); risk=max(0,sign*(entry-stop))
        result.update(estimated_net_profit=units*(reward-cost_per_unit),net_reward_risk=(reward-cost_per_unit)/risk if risk else None)
        if sign*(mark-stop)<=0 or sign*(target-mark)<=max(.01,.05*atr) or reward<=cost_per_unit:
            return {**result,'reason':'Target fails current-price clearance, unchanged-stop or positive net profit check'}
        if abs(target-old)<max(.01,abs(old)*.00001):
            return {**result,'status':'unchanged','reason':'Broker target already matches the range rule'}
        return {**result,'status':'eligible','reason':'Fresh range target passes existing-position checks; stop preserved'}

    def review_news_demo_candidate(
        self,
        *,
        candidate: Dict[str, Any],
        strategy: Dict[str, Any],
        account: Dict[str, Any],
        broker_snapshot: Dict[str, Any],
        instrument: Dict[str, Any],
        atr14: Optional[float],
    ) -> Dict[str, Any]:
        """Apply portfolio and stop-distance checks without sending an order."""
        all_rules = get_agent_rules()
        rules = all_rules.get("risk_manager", DEFAULT_AGENT_RULES["risk_manager"])
        execution_rules = all_rules.get("execution", DEFAULT_AGENT_RULES["execution"])
        _, volume_confirmation = adjusted_rules(candidate, strategy.get("position"), all_rules.get("strategist", DEFAULT_AGENT_RULES["strategist"]))
        positions = broker_snapshot.get("positions") or []
        equity = account.get("equity")
        reasons: List[str] = []
        execution_reasons: List[str] = []
        if not bool(rules.get("enabled", True)):
            execution_reasons.append("Risk Manager is disabled.")
        if not account.get("available") or equity is None or float(equity) <= 0:
            execution_reasons.append("Verified positive account equity is required before an order can be sized.")
        if not broker_snapshot.get("available") or not isinstance(positions, list):
            execution_reasons.append("A complete broker positions snapshot is required before order execution.")
        if account.get("pending_order_count", 0) or account.get("unsupported_mirror_positions", 0):
            execution_reasons.append("Broker pending orders or mirrored positions have unverified aggregate stop risk.")
        execution_reasons.extend(instrument_blockers(instrument, strategy.get("position")))
        if strategy.get("position") == "SHORT" and instrument.get("short_enabled") is False:
            execution_reasons.append("eToro has disabled short orders for this instrument.")
        if strategy.get("position") == "LONG" and instrument.get("buy_enabled") is False:
            execution_reasons.append("eToro has disabled buy orders for this instrument.")
        if strategy.get("position") not in execution_rules.get("allowed_side", ["LONG", "SHORT"]):
            execution_reasons.append("The proposed direction is disabled in Execution settings.")

        recent_check = recent_entry_requirements(candidate, strategy.get("position"), all_rules.get("strategist", DEFAULT_AGENT_RULES["strategist"]))
        reasons.extend(recent_check.get("reasons") or [])
        daily_trend = candidate.get("daily_trend_context") or {}
        structure_assessment = strategy.get("decision_gate", {}).get("structure_entry_room") or {}
        breakout_assessment = None
        market_session = candidate.get("market_session_context") or {}
        trend_state = str(daily_trend.get("trend_state") or "unknown").lower()
        if not daily_trend.get("available") or trend_state not in {"bullish", "bearish", "mixed"}:
            trend_alignment = "unavailable"
            risk_budget_multiplier = 0.5
        elif strategy.get("position") == "LONG" and trend_state == "bearish":
            trend_alignment = "opposes_news_direction"
            risk_budget_multiplier = 0.5
        elif strategy.get("position") == "SHORT" and trend_state == "bullish":
            trend_alignment = "opposes_news_direction"
            risk_budget_multiplier = 0.5
        elif trend_state == "mixed":
            trend_alignment = "mixed_or_not_directional"
            risk_budget_multiplier = 0.5
        else:
            trend_alignment = "confirms_news_direction"
            risk_budget_multiplier = 1.0

        if recent_check['active']:
            if recent_check['countertrend']:
                risk_budget_multiplier = min(risk_budget_multiplier, .5)
        beta = (candidate.get('fundamentals') or {}).get('beta')
        beta_risk_multiplier = 1.0
        try:
            beta_value = float(beta)
            beta_threshold = float(rules.get('high_beta_size_threshold', 1.5))
            if math.isfinite(beta_value) and beta_value > beta_threshold:
                beta_risk_multiplier = max(float(rules.get('high_beta_minimum_multiplier', .5)), beta_threshold / beta_value)
                risk_budget_multiplier = min(risk_budget_multiplier, beta_risk_multiplier)
        except (TypeError, ValueError):
            beta = None
        ticker = str(candidate.get("ticker") or "").upper()
        instrument_id = str(instrument.get("instrument_id") or "")
        matching_position = next((position for position in positions if (
            ticker == str(position.get("symbol") or "").upper()
            or (instrument_id and instrument_id == str(position.get("instrument_id") or ""))
        )), None)
        if matching_position:
            execution_reasons.append("A position in this instrument is already open.")
        max_positions = max(1, int(rules.get("max_open_positions", 30)))
        if len(positions) >= max_positions:
            execution_reasons.append(f"Open position limit reached ({len(positions)}/{max_positions}).")

        quote = candidate.get("market_quote") or {}
        side = strategy.get("position")
        entry = quote.get("ask" if side == "LONG" else "bid")
        if not quote.get("available") or not entry:
            execution_reasons.append("Broker quote unavailable: " + str(quote.get("reason") or "no valid bid/ask prices were obtained"))
        elif quote.get("executable") is False:
            execution_reasons.append("Broker quote is not executable: " + str(quote.get("reason") or "quote eligibility or freshness could not be verified"))
        elif quote.get("fetched_at") and not is_fresh_broker_quote(quote, max_age_seconds=ENTRY_MAX_QUOTE_AGE_SECONDS):
            execution_reasons.append("Broker quote expired; a new executable quote is required.")
        valid_atr = False
        try:
            valid_atr = atr14 is not None and math.isfinite(float(atr14)) and float(atr14) > 0
        except (TypeError, ValueError):
            pass
        if not valid_atr:
            execution_reasons.append("A valid positive 14-day ATR is required before order execution.")
        sized = {}
        approved_leverage = strategy.get("leverage", min(
            int(all_rules.get("strategist", {}).get("default_leverage", 2)),
            int(all_rules.get("strategist", {}).get("max_leverage", 3))))
        selected_leverage = int(approved_leverage) if str(approved_leverage).replace(".", "", 1).isdigit() else 1
        leverage_trials = []
        sizing_inputs_available = bool(
            entry and valid_atr and account.get("available") and equity is not None and float(equity) > 0
        )
        try:
            if not float(approved_leverage).is_integer():
                raise ValueError("Leverage must be a whole number.")
            if sizing_inputs_available:
                requested_leverage = int(approved_leverage)
                minimum_leverage = max(2, int(float(all_rules.get("strategist", {}).get("minimum_leverage", 2))))
                if requested_leverage < minimum_leverage:
                    raise ValueError("Strategist leverage must be at least 2x.")
                setup = strategy.get("decision_gate", {}).get("entry_setup") or strategy.get("decision_gate", {}).get("conditional_mean_reversion")
                if (strategy.get("decision_gate", {}).get("strategy_framework") == "NEWS_BREAKOUT_CONTINUATION"
                        or (setup or {}).get("framework") == "NEWS_BREAKOUT_CONTINUATION"):
                    breakout_assessment = continuation_setup(
                        candidate, side, all_rules.get("strategist", DEFAULT_AGENT_RULES["strategist"]), rules,
                    )
                    setup = breakout_assessment
                    if not breakout_assessment.get("approved"):
                        reasons.extend(breakout_assessment.get("reasons") or ["Breakout confirmation failed Risk Manager assessment."])
                first_attempt_reasons = []
                first_attempt_execution_reasons = []
                selected_attempt_passed = False
                for leverage_try in range(requested_leverage, minimum_leverage - 1, -1):
                    attempt = size_order(
                        side=side, entry=entry, atr=atr14, equity=equity,
                        cash=account.get("cash_available") or 0, leverage=leverage_try,
                        positions=positions, risk_rules=rules, sector=(candidate.get("fundamentals") or {}).get("sector"),
                        execution_rules={**execution_rules, "observed_spread": max(0, float(quote.get("ask") or 0)-float(quote.get("bid") or 0))},
                        multiplier=risk_budget_multiplier, setup=setup,
                        structure=daily_trend.get("price_structure") if rules.get("structure_targets_enabled", True) else None,
                        structure_assessment=structure_assessment,
                    )
                    attempt_reasons = list(attempt.pop("rejection_reasons", []))
                    attempt_execution_reasons = list(attempt.pop("execution_reasons", []))
                    passed = not attempt_reasons and not attempt_execution_reasons and bool(attempt.get("proposed_units"))
                    leverage_trials.append({"leverage": leverage_try, "passed": passed,
                                            "proposed_units": attempt.get("proposed_units"),
                                            "reasons": attempt_reasons,
                                            "execution_reasons": attempt_execution_reasons})
                    if passed:
                        sized, selected_leverage = attempt, leverage_try
                        selected_attempt_passed = True
                        break
                    if leverage_try == requested_leverage:
                        sized = attempt
                        first_attempt_reasons = attempt_reasons
                        first_attempt_execution_reasons = attempt_execution_reasons
                if not selected_attempt_passed:
                    reasons.extend(first_attempt_reasons)
                    execution_reasons.extend(first_attempt_execution_reasons)
                forecast = (candidate.get("ai_analysis") or {}).get("forecast_horizon_hours")
                if sized:
                    sized.update(position_timing.timing_fields(sized["holding_hours"], forecast))
        except (ValueError, TypeError, KeyError) as error:
            execution_reasons.append(f"An executable price, ATR, equity and valid order configuration are required: {error}")
        result = {
            **sized, "agent": "Risk Manager", "decision": "accepted" if not reasons else "rejected",
            "status": "completed", "reasons": reasons, "execution_reasons": execution_reasons,
            "execution_ready": not reasons and not execution_reasons and bool(sized.get("proposed_units")),
            "verified_equity": equity, "open_position_count": len(positions), "max_open_positions": max_positions,
            "atr14": atr14, "daily_trend_context": daily_trend, "daily_trend_alignment": trend_alignment,
            "structure_assessment": structure_assessment,
            "breakout_assessment": breakout_assessment,
            "market_session_context": market_session,
            "strategy_notes": strategy.get("notes"), "strategy_framework": strategy.get("decision_gate", {}).get("strategy_framework"),
            "recent_trend_decision": recent_check, "volume_confirmation": volume_confirmation, "risk_budget_multiplier": risk_budget_multiplier,
            "opportunity_speed": {"beta": beta, "atr_pct": daily_trend.get("atr_pct"), "beta_risk_multiplier": beta_risk_multiplier,
                                  "role": "ranking and downside sizing only; never directional permission"},
            "leverage": selected_leverage,
            "leverage_trials": leverage_trials,
            "broker_order_submitted": False,
            "broker_instrument": instrument,
            "broker_quote": quote,
        }
        volume_confirmation.update({key: strategy.get('decision_gate', {}).get('volume_confirmation', {}).get(key)
                                    for key in ('baseline_accepted', 'relaxation_used')})
        speed_note = (f" Opportunity speed: beta {float(beta):.2f}, ATR {float(daily_trend.get('atr_pct')):.2f}% of price; volatility sizing multiplier {beta_risk_multiplier:.2f}."
                      if beta is not None and daily_trend.get('atr_pct') is not None else "")
        leverage_note = (f" Risk Manager tested {len(leverage_trials)} leverage level(s), selected {selected_leverage}x, and retained the structural stop."
                         if leverage_trials else "")
        result['decision_message'] = ("; ".join(reasons) if reasons else "Portfolio, position, quote, and ATR risk checks passed; no order was submitted.") + leverage_note + decision_note(volume_confirmation) + recent_trend_note(daily_trend.get("recent_trend"), applied=recent_check["active"]) + recent_check.get("confirmation_message", "") + speed_note
        record_agent_event(
            "risk_manager", "completed", "news_candidate_portfolio_risk",
            result['decision_message'],
            result["decision"], result,
        )
        return result

    def check_risk(
        self,
        pnl: float,
        volatility: float,
        strategy_signal: Dict[str, Any],
        trend_review: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        rules = get_agent_rules().get("risk_manager", DEFAULT_AGENT_RULES["risk_manager"])
        news_context = strategy_signal.get("news_context", [])
        logger.info("Checking risk thresholds...")
        if pnl < -float(rules.get("max_drawdown", 0.05)) or volatility > float(rules.get("max_volatility", 0.03)):
            action = "EXIT_IMMEDIATELY"
            details = "Risk thresholds breached. Emergency exit triggered."
            decision = "rejected" if bool(rules.get("exit_on_risk_breach", True)) else "accepted"
            logger.warning(details)
        else:
            action = "HOLD"
            details = "Within risk limits. Continue monitoring."
            decision = "accepted"
        # Risk does not replace the Strategist's market-reaction direction.
        # Trend review is retained as context; exposure sizing and hard loss
        # limits below remain the risk decision.
        trend_opposes = bool(
            trend_review and trend_review.get("status") == "complete"
            and trend_review.get("opposes_proposed_position")
        )
        if trend_opposes:
            details = f"{details} Trend review conflicts with the selected direction; recorded for analysis and sizing context."
        details = f"{details} Received {len(news_context)} research headlines."

        save_risk_event(pnl=pnl, volatility=volatility, action=action, details=details)
        record_agent_event(
            "risk_manager",
            "completed",
            "risk_check",
            details,
            decision,
            {
                "pnl": pnl,
                "volatility": volatility,
                "action": action,
                "max_drawdown": float(rules.get("max_drawdown", 0.05)),
                "max_volatility": float(rules.get("max_volatility", 0.03)),
                "exit_on_risk_breach": bool(rules.get("exit_on_risk_breach", True)),
                "news_context": news_context,
                "ai_analysis": strategy_signal.get("ai_analysis"),
                "trend_review": trend_review,
                "trend_opposition_min_confidence": float(rules.get("trend_opposition_min_confidence", 0.8)),
            },
        )
        return {
            "action": action,
            "details": details,
            "decision": decision,
            "pnl": pnl,
            "volatility": volatility,
            "thresholds": {
                "max_drawdown": float(rules.get("max_drawdown", 0.05)),
                "max_volatility": float(rules.get("max_volatility", 0.03)),
                "exit_on_risk_breach": bool(rules.get("exit_on_risk_breach", True)),
            },
            "news_context": news_context,
            "ai_analysis": strategy_signal.get("ai_analysis"),
            "trend_review": trend_review,
        }


class PositionManagerAgent:
    """Owns held positions, protection, reconciliation, recovery and exit actions."""
    @serialized_account
    async def manage(self, settings=None):
        return await _manage_etoro_demo_positions(settings)

    async def reassess_position(self,trade,position,policy,mark,research,research_at,exit_reason=None,advisory_reason=None):
        """One due review, reusing normal broker observations and saved agent research."""
        now=datetime.now(timezone.utc)
        stale = not research_at or (now-position_timing.stamp(research_at)).total_seconds()>float(get_agent_rules()['execution'].get('max_research_age_hours',24))*3600
        if stale:
            conn=get_connection()
            try:
                position_policy.request_research(conn,trade['symbol'],research_at,now);conn.commit()
            finally:conn.close()
            # Keep one review while waiting for the same dependency; Researcher
            # claims the symbol in its ordinary scheduled cycle with hourly backoff.
            waiting=policy.get('waiting_for_research')
            if waiting and waiting.get('source_research_at')==research_at and advisory_reason==policy.get('last_advisory_reason'):
                policy['next_review_at']=(now+timedelta(hours=1)).isoformat()
                conn=get_connection()
                try:conn.execute('UPDATE trades SET policy_json=? WHERE id=?',(json.dumps(policy),trade['id']));conn.commit()
                finally:conn.close()
                return {'decision':'waiting_for_research','next_review_at':policy['next_review_at']}
        policy['waiting_for_research']={'source_research_at':research_at} if stale else None
        details={'reviewed_at':now.isoformat(),'mark':mark,'research_at':research_at,
                 'research_signal':research.get('signal'),'research_confidence':research.get('confidence'),
                 'broker_stop':position.get('stop_loss_price'),'broker_target':position.get('take_profit_price'),
                 'decision':'close' if exit_reason else 'review_required' if advisory_reason else 'hold','exit_reason':exit_reason,
                 'time_exit_enabled':False,'advisory_reason':advisory_reason,'automatic_news_exit_enabled':bool(get_agent_rules()['position_manager'].get('profit_review_exits_enabled',True)),'limitations':[]}
        if not mark:
            details['decision']='review_required';details['limitations'].append('Fresh executable quote unavailable; no thesis close authorized.')
        try:
            bars=await asyncio.to_thread(load_daily_bars,trade['symbol'],'5y')
            trend=evaluate_latest_signal(trade['symbol'],bars)
            details['daily_trend']={k:trend.get(k) for k in ('available','trend_state','close','sma50','sma200','atr14','reason')}
            opposing='bearish' if trade['side']=='LONG' else 'bullish'
            if not exit_reason and (not trend.get('available') or trend.get('trend_state')==opposing):details['decision']='review_required'
            if mark:
                quote=position.get('executable_quote') or {}
                details['target_review']=RiskManagerAgent().review_open_position_target(trade,position,quote,bars)
            # Trend/target proposals are supporting evidence, not automatic level changes.
        except Exception as error:
            details['limitations'].append('Market context unavailable: '+type(error).__name__)
        if not research_at or (now-position_timing.stamp(research_at)).total_seconds()>float(get_agent_rules()['execution'].get('max_research_age_hours',24))*3600:
            details['limitations'].append('Current company research unavailable; next normal Researcher cycle supplies it.')
        if details['limitations'] and not exit_reason:details['decision']='review_required'
        interval=float(policy.get('review_interval_hours',policy['review_after_hours']))
        if details['limitations']:interval=1.0 if stale else min(interval,float(get_agent_rules()['position_manager'].get('recovery_max_check_seconds',900))/3600)
        policy.update(last_advisory_reason=advisory_reason,last_reassessed_at=now.isoformat(),next_review_at=(now+timedelta(hours=interval)).isoformat())
        details['next_review_at']=policy['next_review_at']
        conn=get_connection()
        try:
            conn.execute('UPDATE trades SET policy_json=? WHERE id=?',(json.dumps(policy),trade['id']));conn.commit()
        finally:conn.close()
        trade['policy_json']=json.dumps(policy)
        record_trade_event(trade['id'],'reassessment','position_manager','completed',
            'deferred' if details['decision']=='review_required' else 'observed',
            'Position reassessed: '+details['decision']+'. Elapsed time alone does not close or change protection.',details)
        return details

    def audit_configuration(self):
        access.require_profile('operator')
        result=TradeConfigurationAuditor().audit_all_trades()
        conn=get_connection()
        try:
            cursor=conn.execute('INSERT INTO configuration_audits(created_at,evidence) VALUES (?,?)',(result['timestamp'],json.dumps(result,sort_keys=True)))
            conn.commit();result['audit_id']=cursor.lastrowid
        finally:conn.close()
        record_agent_event('position_manager','completed','configuration_audit',
            f"Active-position configuration audit: {result['total_trades_audited']} checked, {result['trades_with_issues']} with actionable issues.",
            'attention' if result['trades_with_issues'] else 'observed',{'audit_id':result['audit_id'],'trades_with_issues':result['trades_with_issues']})
        return result

    def audit_configuration_if_due(self):
        conn=get_connection()
        try:row=conn.execute('SELECT created_at FROM configuration_audits ORDER BY id DESC LIMIT 1').fetchone()
        finally:conn.close()
        if row and time.time()-performance_analysis.stamp(row['created_at']).timestamp()<86400:return None
        return self.audit_configuration()

    def recovery_manager(self):
        access.require_profile('operator')
        return broker_recovery.RecoveryManager(get_connection, record_trade_event, get_agent_rules()['position_manager'])

    async def get_position_quote(self, adapter, position):
        """Quote a verified held instrument without repeating symbol discovery."""
        access.require_profile('operator')
        instrument_id=position.get('instrument_id')
        if instrument_id is None:
            return {'available':False,'reason':'Verified position instrument ID unavailable'}
        try:
            rate=await asyncio.to_thread(adapter.get_rate,int(instrument_id))
            bid=float(rate['bid']);ask=float(rate['ask'])
            if not math.isfinite(bid) or not math.isfinite(ask) or not 0<bid<=ask:
                raise ValueError('Invalid executable bid/ask')
            return {'available':True,'provider':'eToro','instrument_id':str(instrument_id),
                'bid':bid,'ask':ask,'price':(bid+ask)/2,
                'executable':not rate.get('quote_validation') or rate['quote_validation'].get('code') == 'fresh',
                'quote_at':(rate.get('quote_validation') or {}).get('quote_at'),
                'quote_validation':rate.get('quote_validation'),
                'reason':(rate.get('quote_validation') or {}).get('reason'),
                'fetched_at':datetime.now(timezone.utc).isoformat(),
                'source':'eToro verified held instrument ID'}
        except Exception as error:
            return {'available':False,'reason':f'Position quote unavailable: {type(error).__name__}'}

    async def observe_shadow_exits(self, adapter):
        access.require_profile('operator')
        if not get_agent_rules().get('risk_manager', {}).get('shadow_tracking_enabled', False):
            return {'status': 'paused', 'quotes_requested': 0, 'completed': 0}
        # Runs under the same account lease as normal position maintenance.
        conn = get_connection()
        instruments = [r[0] for r in conn.execute("SELECT DISTINCT instrument_id FROM shadow_exits WHERE status='ACTIVE'")]
        conn.close()
        completed = []
        unavailable = []
        for instrument_id in instruments:
            try:
                rate = await asyncio.to_thread(adapter.get_rate, int(instrument_id))
                if not isinstance(rate, dict):
                    continue
                conn = get_connection()
                try:
                    completed.extend(shadow_tracking.observe(conn, instrument_id, rate))
                    conn.commit()
                finally:
                    conn.close()
            except Exception as error:
                unavailable.append(instrument_id)
                logger.warning("Shadow quote unavailable for %s: %s", instrument_id, type(error).__name__)
        for event in completed:
            record_trade_event(event['trade_id'], 'shadow', 'position_manager', 'completed', 'observed',
                f"Shadow {event['variant']} / {event['horizon_hours']:g}h: {event['status']}; no broker order sent.", event)
        return {'completed': len(completed), 'unavailable_instruments': unavailable}



class ExecutionAgent:
    def review_news_demo_candidate(
        self,
        *,
        candidate: Dict[str, Any],
        strategy: Dict[str, Any],
        risk: Dict[str, Any],
        evaluation: Dict[str, Any],
        automation_enabled: bool,
    ) -> Dict[str, Any]:
        """Evaluate demo execution readiness without using historical evaluation as a lock."""
        rules = get_agent_rules().get("execution", DEFAULT_AGENT_RULES["execution"])
        reasons = []
        weekend_reason=weekend_entry_block_reason()
        if weekend_reason:reasons.append(weekend_reason)
        if not bool(rules.get("enabled", True)):
            reasons.append("Execution Agent is disabled.")
        if not strategy.get("decision_gate", {}).get("accepted"):
            reasons.append("Strategist did not approve this candidate.")
        if risk.get("decision") != "accepted":
            reasons.append("Risk Manager did not approve this candidate.")
        if not automation_enabled:
            reasons.append("Automated demo orders are disabled.")
        reasons.extend(risk.get("execution_reasons") or [])
        execution_ready = not reasons and bool(risk.get("execution_ready"))
        capacity_deferred = any(
            phrase in str(reason).casefold()
            for reason in risk.get("execution_reasons") or []
            for phrase in (
                "open position limit reached",
                "position in this instrument is already open",
                "no risk budget remains",
            "portfolio exposure capacity",
            "per-cycle order limit reached",
            )
        )
        if not strategy.get("decision_gate", {}).get("accepted") or risk.get("decision") != "accepted":
            status = "rejected"
        elif not automation_enabled:
            status = "automation_disabled"
        elif execution_ready:
            status = "ready"
        elif capacity_deferred:
            status = "deferred_capacity"
        else:
            status = "waiting_for_execution_data"
        result = {
            "agent": "Execution",
            "decision": (
                "pending" if status in {"automation_disabled", "waiting_for_execution_data"}
                else "deferred" if status == "deferred_capacity"
                else "accepted" if execution_ready else "rejected"
            ),
            "status": status,
            "phase": "preflight",
            "reasons": reasons,
            "analysis_completed": True,
            "symbol": candidate.get("ticker"),
            "proposed_side": strategy.get("position"),
            "strategy_notes": strategy.get("notes"),
            "strategy_framework": strategy.get("decision_gate", {}).get("strategy_framework"),
            "market_session_context": candidate.get("market_session_context", {}),
            "broker_order_submitted": False,
            "submission_state": "not_submitted",
            "evaluation_status_informational_only": evaluation.get("status", "not_run"),
        }
        record_agent_event(
            "execution", "completed", "news_candidate_execution_preflight",
            "; ".join(reasons), result["decision"], result,
        )
        return result

    def place_trade(self, signal: Dict[str, Any], pnl: float = 0.0, volatility: float = 0.01) -> Dict[str, Any]:
        agent_rules = get_agent_rules()
        rules = agent_rules.get("execution", DEFAULT_AGENT_RULES["execution"])
        logger.info("Placing paper trade based on strategy signal.")
        symbol = signal["assets"][0]
        side = signal["position"]
        strategist_rules = agent_rules.get("strategist", DEFAULT_AGENT_RULES["strategist"])
        configured_leverage = max(
            2.0,
            min(
                float(strategist_rules.get("default_leverage", 2.0)),
                float(strategist_rules.get("max_leverage", 3.0)),
            ),
        )
        leverage = float(signal.get("leverage", configured_leverage))
        exit_target = float(signal.get("exit_target", 1.0))

        decision = "accepted" if side in rules.get("allowed_side", ["LONG", "SHORT"]) else "rejected"

        trade = {
            "symbol": symbol,
            "side": side,
            "leverage": leverage,
            "exit_target": exit_target,
            "status": "PAPER_FILLED" if decision == "accepted" else "REJECTED",
            "notes": "Paper trade for local testing." if decision == "accepted" else "Execution rejected by rule set.",
        }
        save_trade(
            symbol=trade["symbol"],
            side=trade["side"],
            leverage=trade["leverage"],
            exit_target=trade["exit_target"],
            status=trade["status"],
            notes=trade["notes"],
        )
        record_agent_event(
            "execution",
            "completed",
            "trade_execution",
            trade["notes"],
            decision,
            trade,
        )
        return trade


def evaluate_strategist_gate(
    candidate: Dict[str, Any],
    proposed_position: str,
    related_news: List[Dict[str, Any]],
    rules: Dict[str, Any],
    risk_rules: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    baseline_rules = rules
    recent_check = recent_entry_requirements(candidate, proposed_position, rules)
    rules, volume_confirmation = adjusted_rules(candidate, proposed_position, rules)
    rejection_reasons = []
    confidence = float(candidate.get("confidence", 0.0))
    base_threshold = float(baseline_rules.get("min_confidence", 0.7))
    price = candidate.get("price")
    quote = candidate.get("market_quote") or {}
    quote_available = bool(quote.get("available"))

    if not bool(rules.get("enabled", True)):
        rejection_reasons.append("Strategist is disabled.")
    if proposed_position not in {"LONG", "SHORT"}:
        rejection_reasons.append("No directional position was proposed.")
    # Quotes determine whether an order can be sized and sent, not whether
    # news/fundamentals provide a directional thesis. Execution rechecks quote.

    fundamentals = candidate.get("fundamentals") or {}
    revenue_growth = fundamentals.get("revenue_yoy_growth_pct")
    profit_margin = fundamentals.get("net_profit_margin_pct")
    free_cash_flow = fundamentals.get("free_cash_flow_ttm")
    debt_to_equity = fundamentals.get("debt_to_equity_ratio")
    eps_values = [
        value for value in (
            fundamentals.get("trailing_eps"),
            fundamentals.get("forward_eps"),
        )
        if value is not None
    ]
    eps_known = bool(eps_values)
    eps_strong = eps_known and all(float(value) > 0 for value in eps_values)
    eps_weak = eps_known and all(float(value) < 0 for value in eps_values)
    strong_checks = (
        revenue_growth is not None
        and float(revenue_growth) >= float(rules.get("strong_fundamentals_min_revenue_growth_pct", 15.0)),
        profit_margin is not None
        and float(profit_margin) >= float(rules.get("strong_fundamentals_min_net_profit_margin_pct", 20.0)),
        free_cash_flow is not None and float(free_cash_flow) > 0,
        debt_to_equity is not None
        and 0 <= float(debt_to_equity) <= float(rules.get("strong_fundamentals_max_debt_to_equity", 1.0)),
        eps_strong,
    )
    weak_checks = (
        revenue_growth is not None
        and float(revenue_growth) <= float(rules.get("weak_fundamentals_max_revenue_growth_pct", 0.0)),
        profit_margin is not None
        and float(profit_margin) <= float(rules.get("weak_fundamentals_max_net_profit_margin_pct", 5.0)),
        free_cash_flow is not None and float(free_cash_flow) < 0,
        debt_to_equity is not None
        and float(debt_to_equity) >= float(rules.get("weak_fundamentals_min_debt_to_equity", 2.0)),
        eps_weak,
    )
    known_fundamental_count = sum(value is not None for value in (
        revenue_growth, profit_margin, free_cash_flow, debt_to_equity
    )) + int(eps_known)
    strong_fundamentals = known_fundamental_count >= 3 and sum(strong_checks) >= 3
    weak_fundamentals = known_fundamental_count >= 3 and sum(weak_checks) >= 3
    if strong_fundamentals and weak_fundamentals:
        strong_fundamentals = False
        weak_fundamentals = False

    ticker = str(candidate.get("ticker", "")).strip().upper()
    company_name = str(candidate.get("company_name", "")).strip().casefold()
    company_alias = company_name.split(",", 1)[0].removesuffix(" inc.").strip()
    short_alias = company_alias.split()[0] if company_alias else ""
    bullish_terms = re.compile(
        r"\b(?:grow\w*|strong\w*|beat\w*|exceed\w*|record\w*|rais\w*|increas\w*|"
        r"profit\w*|upgrad\w*|approv\w*|expand\w*|launch\w*|win\w*|positive|surge\w*|"
        r"upside|outperform\w*|improv\w*|accelerat\w*)\b",
        re.IGNORECASE,
    )
    bearish_terms = re.compile(
        r"\b(?:declin\w*|weak\w*|slow\w*|soften\w*|cut\w*|lower\w*|miss\w*|drop\w*|"
        r"fell|fall\w*|pressure|risk|reduc\w*|downturn|headwind\w*|adverse|concern\w*|"
        r"sensitivity|loss\w*|downgrad\w*|warn\w*|lawsuit\w*|probe\w*|layoff\w*)\b",
        re.IGNORECASE,
    )
    company_news_sentiments = set()
    supplied_sentiment = candidate.get("company_news_sentiment")
    if isinstance(supplied_sentiment, str):
        supplied_sentiment = [supplied_sentiment]
    for sentiment in supplied_sentiment or []:
        normalized_sentiment = str(sentiment).lower()
        if normalized_sentiment in {"bullish", "bearish"}:
            company_news_sentiments.add(normalized_sentiment)
    for article in ([] if company_news_sentiments else related_news):
        text = f"{article.get('title', '')} {article.get('summary', '')}"
        company_mentioned = (
            (ticker and re.search(rf"\b{re.escape(ticker)}\b", text, re.IGNORECASE))
            or (company_alias and company_alias in text.casefold())
            or (len(short_alias) >= 4 and re.search(rf"\b{re.escape(short_alias)}\b", text, re.IGNORECASE))
        )
        if not company_mentioned:
            continue
        if bullish_terms.search(text):
            company_news_sentiments.add("bullish")
        if bearish_terms.search(text):
            company_news_sentiments.add("bearish")

    company_news_supports_position = (
        (proposed_position == "LONG" and "bullish" in company_news_sentiments)
        or (proposed_position == "SHORT" and "bearish" in company_news_sentiments)
    )
    company_news_opposes_position = (
        (proposed_position == "LONG" and "bearish" in company_news_sentiments)
        or (proposed_position == "SHORT" and "bullish" in company_news_sentiments)
    )
    fundamentals_align = (
        (proposed_position == "LONG" and strong_fundamentals)
        or (proposed_position == "SHORT" and weak_fundamentals)
    )
    fundamentals_conflict = (
        (proposed_position == "LONG" and weak_fundamentals)
        or (proposed_position == "SHORT" and strong_fundamentals)
    )
    countertrend = fundamentals_conflict or company_news_opposes_position
    fundamental_confirmation = fundamentals_align and company_news_supports_position

    daily_trend = candidate.get("daily_trend_context") or {}
    intraday = candidate.get("volume_context") or {}
    if intraday.get("available"):
        elapsed = intraday.get("session_elapsed_minutes")
        remaining = intraday.get("session_remaining_minutes")
        if elapsed is not None and float(elapsed) < float(rules.get("avoid_opening_minutes", 15)):
            rejection_reasons.append(f"Entry deferred during the first {int(rules.get('avoid_opening_minutes',15))} regular-session minutes; opening structure is incomplete.")
        if remaining is not None and float(remaining) < float(rules.get("minimum_session_remaining_minutes", 30)):
            rejection_reasons.append(f"Entry deferred with only {float(remaining):.0f} session minutes remaining; insufficient time for the intraday thesis.")
    # This gate judges one proposed side. The Strategist caller can assess an
    # evidence-led alternate separately while retaining the Researcher bias.
    if volume_confirmation.get('intraday_confirmation_applied'):
        expected_opposition = 'bearish' if proposed_position == 'LONG' else 'bullish'
        opposition_votes = [
            intraday.get('intraday_structure_state') == expected_opposition,
            intraday.get('vwap_slope') == ('falling' if expected_opposition == 'bearish' else 'rising'),
            (float(intraday['ema9']) < float(intraday['ema20'])) if expected_opposition == 'bearish' else
            (float(intraday['ema9']) > float(intraday['ema20'])),
            (float(intraday['last']) < float(intraday['vwap'])) if expected_opposition == 'bearish' else
            (float(intraday['last']) > float(intraday['vwap'])),
        ]
        opening_boundary = intraday.get('opening_range_low' if expected_opposition == 'bearish' else 'opening_range_high')
        if opening_boundary is not None:
            opposition_votes.append(
                float(intraday['last']) < float(opening_boundary) if expected_opposition == 'bearish'
                else float(intraday['last']) > float(opening_boundary))
        opposing_count = sum(opposition_votes)
        if opposing_count >= 3 and opposing_count / len(opposition_votes) >= .75:
            rejection_reasons.append(
                f"Entry deferred: fresh intraday tape is strongly {expected_opposition} "
                f"({opposing_count}/{len(opposition_votes)} structure, VWAP, EMA and opening-range signals) "
                f"and opposes the proposed {proposed_position}."
            )
    short_term_state = str(daily_trend.get("short_term_trend_state") or "unknown").lower()
    expected_short_term = "bullish" if proposed_position == "LONG" else "bearish"
    short_term_alignment = ("unavailable" if short_term_state not in {"bullish", "bearish", "mixed"}
                            else "confirms" if short_term_state == expected_short_term
                            else "mixed" if short_term_state == "mixed" else "opposes")
    from price_structure import entry_structure_room, structure_target
    structure_room = {"available": False, "qualified": True, "reason": "Structure-room gate disabled."}
    entry_quote = quote.get("ask" if proposed_position == "LONG" else "bid") or candidate.get("price")
    if rules.get("structure_entry_room_enabled", True) and entry_quote and daily_trend.get("atr14"):
        structure_room = entry_structure_room(
            proposed_position, entry_quote, daily_trend["atr14"], daily_trend.get("price_structure"),
            rules.get("structure_min_room_atr", .75))
    if fundamentals.get('instrument_family')=='sp500':
        if (candidate.get('ai_analysis') or {}).get('company_relevance')!='direct':
            rejection_reasons.append('S&P 500 entries require direct index-wide market evidence, not ticker association or fund-issuer news.')
        if fundamentals.get('data_status')!='available' or not daily_trend.get('available'):
            rejection_reasons.append('S&P 500 entries require available instrument metadata and completed daily price context.')
    trend_state = str(daily_trend.get("trend_state") or "unknown").lower()
    current_price = candidate.get("price")
    sma50 = daily_trend.get("sma50")
    atr14 = daily_trend.get("atr14")
    conditional_setup = bool(recent_check['active'] and recent_check['countertrend'])
    setup_info = (
        recent_check.get('setup') if recent_check['active'] and conditional_setup
        else {}
    )
    conditional_approved = bool(conditional_setup and setup_info.get("approved"))
    # SMA5/SMA14 remain recorded context. A fresh, measured post-news market
    # reaction may oppose that context; Risk sizes the disagreement instead.
    breakout_info = {}
    if not conditional_setup:
        breakout_info = {'approved': False, 'framework': None,
                         'side': proposed_position,
                         'boundary_evidence': {}}
        try:
            sign = 1 if proposed_position == 'LONG' else -1
            entry = float(entry_quote or candidate.get('price'))
            atr_value = float(daily_trend.get('atr14'))
            _, boundary = structure_target(
                proposed_position, entry, entry+sign*3*atr_value, atr_value,
                daily_trend.get('price_structure'), mode='range_boundary',
                range_months=(risk_rules or {}).get('structure_range_months', 1),
                range_weeks=(risk_rules or {}).get('structure_range_weeks', 4),
            )
            breakout_info['boundary_evidence'] = {
                key: value for key, value in boundary.items()
                if key not in {'structure', 'crossed_obstacles'}
            }
        except (TypeError, ValueError, OverflowError):
            breakout_info['boundary_evidence'] = {'available': False, 'reason': 'Boundary inputs unavailable.'}
    conditional_failed_variance = bool(conditional_setup and not conditional_approved)
    variance_available = bool(setup_info.get("atr14"))
    variance_distance = setup_info.get("distance")
    conditional_atr_multiple = float(rules.get("conditional_mean_reversion_min_atr_multiple", 1.25))

    # Research confidence describes catalyst interpretation quality. It is
    # retained for comparison and audit, not used as directional confidence.
    required_confidence = 0.0
    if recent_check['active']:
        rejection_reasons.extend(recent_check['reasons'])
    elif conditional_failed_variance:
        rejection_reasons.extend(setup_info.get("reasons") or ["Measured post-news reversal is not confirmed."])

    trend_alignment = "unavailable"
    if not daily_trend.get("available") or trend_state not in {"bullish", "bearish", "mixed"}:
        # Missing trend context is recorded as unavailable; it is not evidence
        # against the independently researched news thesis.
        trend_alignment = "unavailable"
    elif proposed_position == "LONG" and trend_state == "bearish":
        trend_alignment = "opposes_news_direction"
    elif proposed_position == "SHORT" and trend_state == "bullish":
        trend_alignment = "opposes_news_direction"
    elif proposed_position == "LONG" and trend_state == "bullish":
        trend_alignment = "confirms_news_direction"
    elif proposed_position == "SHORT" and trend_state == "bearish":
        trend_alignment = "confirms_news_direction"
    else:
        trend_alignment = "mixed_or_not_directional"

    if recent_check['active']:
        trend_alignment = (
            'not_applicable_no_direction' if proposed_position not in {'LONG', 'SHORT'} else
            'opposes_recent_price_trend' if recent_check['countertrend'] else
            'confirms_recent_price_trend'
        )
    entry_floor = entry_ceiling = None
    breakout_crossed = bool((breakout_info.get('boundary_evidence') or {}).get('entry_blocked'))
    framework = 'NEWS_BREAKOUT_CONTINUATION' if breakout_crossed else None
    if framework:
        breakout_info.update(framework=framework, confirmation_owner='risk_manager')
    notes = ('STRATEGY: NEWS_BREAKOUT_CONTINUATION; measured boundary and follow-through evidence passed to Risk Manager.'
             if framework else None)
    if (proposed_position in {'LONG', 'SHORT'} and recent_check['active'] and not recent_check['countertrend']
            and not breakout_info.get('approved') and not breakout_crossed):
        framework = 'RECENT_TREND_CONTINUATION'
        breakout_info = {'approved': not recent_check['reasons'], 'framework': framework, 'side': proposed_position}
        notes = 'STRATEGY: RECENT_TREND_CONTINUATION; direction from recent completed price history; fundamentals are context.'
    if conditional_approved:
        framework = setup_info.get('framework', 'CONDITIONAL_MEAN_REVERSION')
        entry_floor = setup_info.get("entry_zone_floor")
        entry_ceiling = setup_info.get("entry_zone_ceiling")
        atr14 = setup_info.get("atr14")
        notes = (f"STRATEGY: {framework}; confirmed post-news price reversal."
                 if entry_floor is None else
                 f"STRATEGY: {framework}; ENTRY_ZONE: {entry_floor:.4f} to {entry_ceiling:.4f}; SOURCE_ATR: {atr14:g}.")

    baseline_accepted = None
    return {
        "accepted": not rejection_reasons,
        "rejection_reasons": rejection_reasons,
        "confidence": confidence,
        "base_confidence_threshold": base_threshold,
        "volume_confirmation": {**volume_confirmation, "baseline_accepted": baseline_accepted, "relaxation_used": False},
        "required_confidence": required_confidence,
        "confidence_role": "research_quality_only_not_a_trade_direction_gate",
        "countertrend_short_confidence_threshold": float(
            rules.get("countertrend_short_min_confidence", 0.85)
        ),
        "fundamental_confirmation_min_confidence": float(
            rules.get("fundamental_confirmation_min_confidence", 0.6)
        ),
        "fundamentals_strong": strong_fundamentals,
        "fundamentals_weak": weak_fundamentals,
        "fundamentals_supporting_metrics": sum(strong_checks if proposed_position == "LONG" else weak_checks),
        "fundamentals_known_metrics": known_fundamental_count,
        "fundamental_alignment": (
            "aligned" if fundamentals_align else "countertrend" if fundamentals_conflict else "mixed_or_unknown"
        ),
        "company_news_sentiment": sorted(company_news_sentiments),
        "company_news_supports_position": company_news_supports_position,
        "company_news_opposes_position": company_news_opposes_position,
        "fundamental_confirmation": fundamental_confirmation,
        "fundamental_evidence_role": "context_only",
        "recent_trend_decision": recent_check,
        "decision_message": recent_trend_note(daily_trend.get("recent_trend"), applied=recent_check["active"])
            + recent_check.get("confirmation_message", "")
            + f" Near-term direction: SMA5 {daily_trend.get('sma5')}, SMA14 {daily_trend.get('sma14')} = {short_term_state} ({short_term_alignment} {proposed_position})."
            + ((" Structure room: " + structure_room.get("reason", "")) if structure_room.get("available") else ""),
        "daily_trend_state": trend_state,
        "daily_trend_alignment": trend_alignment,
        "short_term_trend_state": short_term_state,
        "short_term_trend_alignment": short_term_alignment,
        "structure_entry_room": structure_room,
        "strategy_framework": framework,
        "entry_setup": setup_info if conditional_setup else breakout_info,
        "conditional_mean_reversion": {
            **setup_info,
            "eligible": conditional_setup,
            "approved": conditional_approved,
            "variance_available": variance_available,
            "price": current_price if variance_available else None,
            "sma50": sma50 if variance_available else None,
            "atr14": atr14 if variance_available else None,
            "atr_multiple": conditional_atr_multiple,
            "distance_from_sma50": variance_distance,
            "required_distance": setup_info.get("required_distance"),
            "entry_zone_floor": entry_floor,
            "entry_zone_ceiling": entry_ceiling,
        },
        "notes": notes,
        "daily_trend_context": daily_trend,
        "market_quote_available": quote_available,
        "market_quote": quote,
        "fundamentals": fundamentals,
    }


def calculate_market_evidence_priority(
    candidate: Dict[str, Any],
    strategy: Dict[str, Any],
    risk: Dict[str, Any],
) -> Dict[str, Any]:
    position = strategy.get("position")
    sign = 1 if position == "LONG" else -1 if position == "SHORT" else 0
    reaction = candidate.get("news_reaction") or {}
    atr = (candidate.get("daily_trend_context") or {}).get("atr14")
    reaction_score = 0.0
    displacement_atr = None
    follow_through = False
    try:
        if sign and reaction.get("available") and float(atr) > 0:
            displacement = sign * (float(reaction["last"]) - float(reaction["anchor"]))
            continuation = sign * (float(reaction["last"]) - float(reaction["previous"])) > 0
            displacement_atr = max(0.0, displacement / float(atr))
            follow_through = continuation
            reaction_score = .7 * min(1.0, displacement_atr) + .3 * float(continuation)
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    intraday = candidate.get("volume_context") or {}
    intraday_score = 0.0
    if sign and intraday.get("available"):
        side = "bullish" if sign > 0 else "bearish"
        directions = []
        if intraday.get("intraday_structure_state") in {"bullish", "bearish"}:
            directions.append(intraday["intraday_structure_state"])
        if intraday.get("vwap_slope") in {"rising", "falling"}:
            directions.append("bullish" if intraday["vwap_slope"] == "rising" else "bearish")
        try:
            if intraday.get("ema9") is not None and intraday.get("ema20") is not None:
                directions.append("bullish" if float(intraday["ema9"]) > float(intraday["ema20"]) else "bearish")
            if intraday.get("last") is not None and intraday.get("vwap") is not None:
                directions.append("bullish" if float(intraday["last"]) > float(intraday["vwap"]) else "bearish")
        except (TypeError, ValueError, OverflowError):
            directions = []
        if directions:
            intraday_score = directions.count(side) / len(directions)
    score = max(reaction_score, intraday_score)
    return {
        "score": round(min(1.0, score), 4),
        "components": {
            "post_news_displacement_atr": round(displacement_atr, 4) if displacement_atr is not None else None,
            "post_news_follow_through": follow_through if displacement_atr is not None else None,
            "post_news_reaction_strength": round(reaction_score, 4) if displacement_atr is not None else None,
            "intraday_direction_agreement": round(intraday_score, 4) if intraday_score else None,
        },
        "method": "Candidate ordering heuristic based on selected-side post-news displacement/follow-through and fresh intraday agreement; not a success probability. Researcher confidence, fundamentals, and trend do not rank trade directions.",
    }


class TradeConfigurationAuditor:
    """Validates agent configurations are correctly applied and monitors trade health."""
    
    def __init__(self):
        self.audit_log_path = DB_PATH.parent / "audit_logs" / f"oversight_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.jsonl"
        self.audit_log_path.parent.mkdir(exist_ok=True)
    
    def validate_trade_configuration(self, trade_id: int) -> Dict[str, Any]:
        """Validate that all agent configurations were correctly applied to a trade."""
        conn = get_connection()
        trade = conn.execute(
            "SELECT * FROM trades WHERE id = ?", (trade_id,)
        ).fetchone()
        
        if not trade:
            return {"trade_id": trade_id, "status": "error", "message": "Trade not found"}
        
        # Get agent rules
        agent_rules = get_agent_rules()
        strategist_rules = agent_rules.get("strategist", DEFAULT_AGENT_RULES["strategist"])
        risk_rules = agent_rules.get("risk_manager", DEFAULT_AGENT_RULES["risk_manager"])
        
        # Get trade events to see what each agent decided
        events = conn.execute(
            "SELECT stage, agent_name, decision, details FROM trade_events WHERE trade_id = ? ORDER BY id",
            (trade_id,)
        ).fetchall()
        conn.close()
        
        checks = {
            "trade_id": trade_id,
            "ticker": trade["symbol"],
            "status": trade["status"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "configuration_checks": {},
            "issues": [],
        }
        
        # Judge historical trades against their entry-time configuration.
        snapshot_rules = json.loads(trade["config_json"] or "{}")
        strategist_rules = snapshot_rules.get("strategist", strategist_rules)
        expected_leverage = float(strategist_rules.get("default_leverage", 2.0))
        max_leverage = float(strategist_rules.get("max_leverage", 3.0))
        actual_leverage = float(trade["leverage"])
        
        checks["configuration_checks"]["leverage"] = {
            "expected": expected_leverage,
            "max_allowed": max_leverage,
            "actual": actual_leverage,
            "valid": abs(actual_leverage - min(expected_leverage, max_leverage)) < 0.01
        }
        
        if not checks["configuration_checks"]["leverage"]["valid"]:
            checks["issues"].append(f"Leverage mismatch: expected {expected_leverage}, got {actual_leverage}")
        
        side = trade["side"]
        entry = trade["broker_fill_price"] or trade["entry_price"]
        snapshot_rules = json.loads(trade["config_json"] or "{}")
        if snapshot_rules:
            strategist_rules = snapshot_rules.get("strategist", strategist_rules)
            approved = min(float(strategist_rules.get("default_leverage", 2)), float(strategist_rules.get("max_leverage", 3)))
            checks["configuration_checks"]["leverage"] = {"expected": approved, "actual": actual_leverage, "valid": actual_leverage == approved}
        for field, key, sign in (("stop_loss_price", "stop_loss", -1), ("take_profit_price", "take_profit", 1)):
            level = trade[field]
            direction = 1 if side == "LONG" else -1
            valid = bool(entry and level and direction*sign*(float(level)-float(entry)) > 0)
            checks["configuration_checks"][key] = {"actual": level, "entry": entry, "valid": valid,
                "basis": "Side-aware protective/target levels; strategy policy governs ATR distances."}
            if level is not None and not valid:
                checks["issues"].append(f"{key} is on the wrong side of the entry price.")
        if trade["strategy_version"] in MANAGED_VERSIONS:
            execution_rules = snapshot_rules.get("execution", DEFAULT_AGENT_RULES["execution"])
            spent = float(trade["quantity"])*float(entry or 0)/actual_leverage
            size_valid = float(trade["quantity"]) <= float(execution_rules["max_order_units"]) and spent <= float(execution_rules["max_order_spend_usd"])
            checks["configuration_checks"]["size"] = {"units": trade["quantity"], "margin": spent, "valid": size_valid}
            if not size_valid:
                checks["issues"].append("Actual fill exceeds the entry-time units or spending cap.")
        # Get strategist and research decisions from events
        strategist_decision = None
        researcher_decision = None
        for event in events:
            if event["stage"] in {"strategy", "strategist"}:
                strategist_decision = json.loads(event["details"]) if event["details"] and event["details"] != '{}' else {}
            elif event["stage"] in {"research", "researcher"}:
                researcher_decision = json.loads(event["details"]) if event["details"] and event["details"] != '{}' else {}
        
        checks["agent_decisions"] = {
            "researcher": "approved" if researcher_decision else "unknown",
            "strategist": "approved" if strategist_decision and strategist_decision.get("leverage") else "unknown",
        }
        conn=get_connection()
        try:
            actions=[{k:a.get(k) for k in ('id','kind','state','position_id','attempts','checks','mismatches','next_check_at','last_error')}
                     for a in broker_recovery.list_actions(conn,trade_id,active_only=True)]
        finally:conn.close()
        checks['recovery_actions']=actions
        if trade['status'] in {'OPEN','RECONCILIATION_REQUIRED','EXIT_PENDING'}:
            for action in actions:
                if action['kind']=='protection' or action['state']=='ESCALATED' or not action['position_id']:
                    checks['issues'].append(f"Unresolved broker recovery action {action['id']}: {action['kind']} / {action['state']}; position ID {action['position_id'] or 'missing'}.")
        return checks
    
    def audit_trade(self, trade_id: int) -> Dict[str, Any]:
        """Log trade validation results to audit log."""
        result = self.validate_trade_configuration(trade_id)
        with open(self.audit_log_path, "a") as f:
            f.write(json.dumps(result) + "\n")
        return result
    
    def audit_all_trades(self) -> Dict[str, Any]:
        """Audit current broker-linked positions for issues that can still be acted on."""
        access.require_profile('operator')
        conn = get_connection()
        trades = conn.execute(
            "SELECT id FROM trades WHERE status IN ('OPEN', 'RECONCILIATION_REQUIRED', 'EXIT_PENDING', 'SUBMITTED_PENDING_RECONCILIATION') AND broker_position_id IS NOT NULL ORDER BY created_at DESC,id DESC LIMIT 50"
        ).fetchall()
        conn.close()
        
        summary = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "total_trades_audited": len(trades),
            "audit_log_file": str(self.audit_log_path),
            "trades_audited": [], "results": [], "scope": "latest_50_active_broker_positions"
        }
        
        for trade in trades:
            result = self.audit_trade(trade["id"])
            summary["results"].append(result)
            summary["trades_audited"].append(trade["id"])
        summary['trades_with_issues'] = sum(bool(r.get('issues')) for r in summary['results'])
        summary['active_trades_with_issues'] = sum(bool(r.get('issues')) and r.get('status') not in {'CLOSED','CLOSED_PNL_UNAVAILABLE'} for r in summary['results'])
        
        # Log summary
        with open(self.audit_log_path, "a") as f:
            f.write(json.dumps({"summary": summary}) + "\n")
        
        logger.info(f"Audit complete: {len(trades)} trades audited. Log: {self.audit_log_path}")
        return summary


# Compatibility name for external scripts; audits are owned by Position Manager.
OverwatcherAgent = TradeConfigurationAuditor


def _parse_risk_setting(name: str, default: float) -> float:
    try:
        number = float(os.getenv(name, str(default)))
    except ValueError:
        return default
    return number if math.isfinite(number) and number > 0 else default


def group_news_candidates(articles: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Group primary tickers and related tickers independently discovered in this batch."""
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    primary_tickers = {
        str(article.get("ticker") or "").strip().upper()
        for article in articles
        if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", str(article.get("ticker") or "").strip().upper())
    }
    for article in articles:
        ticker = str(article.get("ticker") or "").strip().upper()
        published_at = str(article.get("published_at") or "").strip()
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", ticker):
            continue
        if published_at:
            try:
                published = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
                if published.tzinfo is None:
                    published = published.replace(tzinfo=timezone.utc)
                article = {**article, "published_at": published.astimezone(timezone.utc).isoformat()}
            except ValueError:
                article = {**article, "published_at": None}
        else:
            article = {**article, "published_at": None}
        related_tickers = [
            str(related).strip().upper()
            for related in (article.get("related_tickers") or [])
            if str(related).strip().upper() in primary_tickers
        ]
        tickers = list(dict.fromkeys([ticker, *related_tickers]))
        for related in tickers:
            related = str(related).upper()
            if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", related):
                grouped.setdefault(related, []).append({
                    **article,
                    "ticker": related,
                    "candidate_source_ticker": ticker,
                    "ticker_association": "primary" if related == ticker else "related_ticker",
                })
    return grouped


def newest_known_article_time(articles: List[Dict[str, Any]]) -> float:
    timestamps = []
    for article in articles:
        try:
            published = datetime.fromisoformat(str(article.get("published_at") or "").replace("Z", "+00:00"))
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            timestamps.append(published.timestamp())
        except ValueError:
            continue
    return max(timestamps, default=0.0)


def _instrument_id_from_trade_events(conn: sqlite3.Connection, trade_id: int) -> Optional[str]:
    row = conn.execute(
        "SELECT details FROM trade_events WHERE trade_id = ? AND stage = 'strategy' ORDER BY id DESC LIMIT 1",
        (trade_id,),
    ).fetchone()
    if not row:
        return None
    try:
        details = json.loads(row["details"] or "{}")
    except (TypeError, json.JSONDecodeError):
        return None

    def find(value: Any) -> Optional[str]:
        if isinstance(value, dict):
            for key in ("instrument_id", "instrumentId", "instrumentID", "internalInstrumentId"):
                candidate = value.get(key)
                if candidate is not None and str(candidate).strip():
                    return str(candidate).strip()
            for nested in value.values():
                found = find(nested)
                if found:
                    return found
        elif isinstance(value, list):
            for nested in value:
                found = find(nested)
                if found:
                    return found
        return None

    return find(details)


def reconciliation_blocks_new_order(trade: Dict[str, Any]) -> bool:
    """Block uncertain submissions, but not known positions with a recorded broker mismatch."""
    status = str(trade.get("status") or "")
    if status in {"SUBMITTING", "SUBMITTED_PENDING_RECONCILIATION"}:
        return True
    if status != "RECONCILIATION_REQUIRED":
        return False
    known_position_mismatch = (
        bool(trade.get("broker_position_id"))
        and trade.get("reconciliation_status") in {
            "broker_stop_differs_from_requested_stop",
            "unexpected_broker_take_profit",
        }
    )
    return not known_position_mismatch


@permission('operator')
def reconcile_news_demo_positions(positions: List[Dict[str, Any]]) -> Dict[str, int]:
    """Reconcile local demo lifecycles to a verified broker positions list."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM trades WHERE status IN ('SUBMITTED_PENDING_RECONCILIATION', 'OPEN', 'EXIT_PENDING', 'RECONCILIATION_REQUIRED') "
        "AND (broker_order_id IS NOT NULL OR broker_position_id IS NOT NULL OR status = 'RECONCILIATION_REQUIRED')"
    ).fetchall()
    counts = {"open": 0, "closed": 0, "pending": 0, "errors": 0}
    event_messages: List[tuple[int, str, str]] = []
    for row in rows:
        trade = dict(row)
        expected_instrument_id = _instrument_id_from_trade_events(conn, int(trade["id"]))
        matched = [position for position in positions if (
            trade.get("broker_position_id") and str(position.get("position_id")).removesuffix(".0") == str(trade["broker_position_id"]).removesuffix(".0")
        )]
        if not matched and not trade.get("broker_position_id"):
            by_instrument = [position for position in positions if (
                expected_instrument_id
                and position.get("instrument_id") is not None
                and str(position.get("instrument_id")) == expected_instrument_id
            )]
            if len(by_instrument) == 1:
                matched = by_instrument
        if not matched and not trade.get("broker_position_id"):
            by_symbol = [position for position in positions if str(position.get("symbol") or "").upper() == str(trade["symbol"]).upper()]
            if len(by_symbol) == 1:
                matched = by_symbol
        if len(matched) != 1:
            previously_filled = bool(trade.get("broker_position_id") and trade.get("broker_fill_price") and trade.get("broker_fill_units"))
            if trade["status"] == "EXIT_PENDING" or previously_filled:
                conn.execute(
                    "UPDATE trades SET status = 'CLOSED_PNL_UNAVAILABLE', closed_at = CURRENT_TIMESTAMP, reconciliation_status = 'broker_closed_fill_unavailable' WHERE id = ?",
                    (trade["id"],),
                )
                event_messages.append((int(trade["id"]), "accepted", "A complete eToro snapshot no longer reports the previously verified position. Close reason, fill and realized P&L await broker history."))
                counts["closed"] += 1
            elif trade["status"] in {"OPEN", "SUBMITTED_PENDING_RECONCILIATION"}:
                conn.execute(
                    "UPDATE trades SET status = 'RECONCILIATION_REQUIRED', reconciliation_status = 'position_not_confirmed_by_broker' WHERE id = ?",
                    (trade["id"],),
                )
                counts["errors"] += 1
            else:
                counts["pending"] += 1
            continue
        position = matched[0]
        fill_price = position.get("open_rate")
        fill_units = position.get("units")
        position_id = position.get("position_id")
        if not fill_price or not fill_units or not position_id:
            conn.execute(
                "UPDATE trades SET status = 'RECONCILIATION_REQUIRED', reconciliation_status = 'broker_fill_fields_missing' WHERE id = ?",
                (trade["id"],),
            )
            counts["errors"] += 1
            continue
        requested_stop = trade.get("stop_loss_price")
        broker_stop = position.get("stop_loss_price")
        broker_take_profit = position.get("take_profit_price")
        stop_matches = bool(
            requested_stop and broker_stop
            and abs(float(requested_stop) - float(broker_stop)) <= max(0.01, abs(float(requested_stop)) * 0.0001)
        )
        requested_take_profit = trade.get("take_profit_price")
        # Compare the intended target with the broker report; never infer a match.
        take_profit_matches = (
            broker_take_profit is None if requested_take_profit is None else
            broker_take_profit is not None and abs(float(requested_take_profit) - float(broker_take_profit))
            <= max(0.01, abs(float(requested_take_profit)) * 0.0001)
        )
        policy = json.loads(trade.get("policy_json") or "{}")
        protection_pending = (
            trade.get("reconciliation_status") == "protection_update_pending"
            and time.time() - float(policy.get("last_protection_request") or 0) < 300
        )
        status = "EXIT_PENDING" if trade["status"] == "EXIT_PENDING" else "OPEN" if stop_matches and take_profit_matches else "RECONCILIATION_REQUIRED"
        reconciliation_reason = (
            "close_submitted" if status == "EXIT_PENDING" else "reconciled" if status == "OPEN"
            else "protection_update_pending" if protection_pending
            else "broker_stop_differs_from_requested_stop" if not stop_matches
            else "unexpected_broker_take_profit"
        )
        policy["broker_observation"] = {
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "provider": "eToro", "position_id": str(position_id),
            "units": float(fill_units), "entry_price": float(fill_price),
            "current_price": position.get("current_rate"),
            "quote_observed_at": position.get("quote_observed_at"),
            "margin": position.get("amount"), "leverage": position.get("leverage"),
            "reported_running_pnl": position.get("unrealized_pnl"),
            "reported_fees": position.get("fees"),
        }
        conn.execute("INSERT OR IGNORE INTO position_management VALUES (?,?,?,?)", (trade['id'],performance_analysis.VERSION,datetime.now(timezone.utc).isoformat(),'verified_fill'))
        created = shadow_tracking.initialize(conn, {**trade, "policy_json": json.dumps(policy)}, position)
        if created:
            conn.execute("INSERT INTO trade_events (trade_id,stage,agent_name,status,decision,message,details) VALUES (?,'shadow','position_manager','completed','observed',?,?)", (trade['id'], f'Initialized {created} prospective shadow exits from the verified fill; actual order unchanged.', json.dumps({'rows':created,'plan_version':1})))
        conn.execute("UPDATE trades SET policy_json=? WHERE id=?", (json.dumps(policy),trade["id"]))
        conn.execute(
            "UPDATE trades SET status = ?, broker_position_id = ?, broker_fill_price = ?, broker_fill_units = ?, entry_price = ?, quantity = ?, current_price = COALESCE(?,current_price), broker_fees = COALESCE(?, broker_fees), reconciliation_status = ?, stop_state = ?, allocated_capital=COALESCE(?,allocated_capital), notes=CASE WHEN ?='OPEN' THEN 'eToro demo position confirmed from the broker portfolio; fill, quantity and protection were reconciled.' ELSE notes END WHERE id = ?",
            (status, str(position_id), float(fill_price), float(fill_units), float(fill_price), float(fill_units),
             position.get("current_rate"), position.get("fees"),
             reconciliation_reason,
             "broker_reported_matches_requested" if stop_matches else "stop_not_confirmed", position.get("amount"), status, trade["id"]),
        )
        counts["pending" if status == "EXIT_PENDING" else "open" if status == "OPEN" else "errors"] += 1
        if not take_profit_matches and trade.get("reconciliation_status") != reconciliation_reason:
            event_messages.append((int(trade["id"]), "rejected", f"Broker reports take-profit {broker_take_profit}; requested target is {requested_take_profit}. Position requires broker reconciliation."))
    conn.commit()
    conn.close()
    for trade_id, decision, message in event_messages:
        record_trade_event(trade_id, "reconciliation", "position_manager", "completed", decision, message, {})
    return counts


def is_fresh_broker_quote(
    quote: Dict[str, Any], *, checked_at: Optional[datetime] = None, max_age_seconds: int = 60,
) -> bool:
    """Return whether a broker bid/ask quote is current at the time it is checked."""
    if not quote.get("available") or not quote.get("provider") or not quote.get("fetched_at"):
        return False
    if quote.get("executable") is False:
        return False
    try:
        quote_time = datetime.fromisoformat(str(quote["fetched_at"]).replace("Z", "+00:00"))
        if quote_time.tzinfo is None:
            quote_time = quote_time.replace(tzinfo=timezone.utc)
        now = checked_at or datetime.now(timezone.utc)
        age_seconds = (now - quote_time.astimezone(timezone.utc)).total_seconds()
        if not 0 <= age_seconds <= max_age_seconds:
            return False
        if quote.get('quote_at'):
            broker_time = datetime.fromisoformat(str(quote['quote_at']).replace('Z', '+00:00'))
            if broker_time.tzinfo is None:broker_time = broker_time.replace(tzinfo=timezone.utc)
            return -5 <= (now-broker_time).total_seconds() <= max_age_seconds
        return not quote.get('quote_validation') or quote['quote_validation'].get('code') == 'fresh'
    except (TypeError, ValueError):
        return False


# Compatibility for existing callers; execution uses the broker-neutral check.
is_fresh_etoro_quote = is_fresh_broker_quote

def news_candidate_auto_submit_ready(
    *, automation_enabled: bool, research_decision: str, strategy_result: Dict[str, Any],
    strategy: Dict[str, Any], risk_result: Dict[str, Any], execution_result: Dict[str, Any],
) -> bool:
    """Require every research, risk, and execution gate to be positively ready."""
    return bool(
        automation_enabled
        and research_decision == "accepted"
        and strategy_result.get("decision") == "accepted"
        and strategy.get("position") in {"LONG", "SHORT"}
        and risk_result.get("decision") == "accepted"
        and risk_result.get("execution_ready") is True
        and execution_result.get("decision") == "accepted"
        and execution_result.get("status") == "ready"
    )


def news_candidate_lifecycle_status(
    *, research_decision: str, strategy_result: Dict[str, Any],
    risk_result: Dict[str, Any], execution_result: Dict[str, Any],
) -> str:
    """Persist the terminal analysis/execution gate in the lifecycle status."""
    if research_decision == "rejected":
        return "REJECTED_RESEARCH"
    if research_decision == "unavailable":
        return "RESEARCH_UNAVAILABLE"
    if strategy_result.get("decision") == "rejected":
        return "REJECTED_STRATEGY"
    if risk_result.get("decision") == "rejected":
        return "REJECTED_RISK"
    if execution_result.get("decision") == "rejected":
        return "REJECTED_EXECUTION"

    capacity_reasons = [
        *(risk_result.get("execution_reasons") or []),
        *(execution_result.get("reasons") or []),
    ]
    if any(
        phrase in str(reason).casefold()
        for reason in capacity_reasons
        for phrase in (
            "open position limit reached",
            "position in this instrument is already open",
            "no risk budget remains",
            "portfolio exposure capacity",
            "per-cycle order limit reached",
        )
    ):
        return "DEFERRED_CAPACITY"
    return "ANALYSIS_ONLY"


def news_candidate_lifecycle_notes(
    analysis_reasons: List[str], execution_reasons: List[str],
) -> str:
    """Prefer the actual analysis blocker over a downstream skipped-stage note."""
    reasons = analysis_reasons or execution_reasons
    return "Research opportunity recorded. " + "; ".join(
        reasons or ["Execution review complete."]
    )


@permission('operator')
async def run_etoro_news_research_cycle(settings: Optional[IntegrationSettings] = None) -> Dict[str, Any]:
    """Discover news, run every agent gate, and submit eligible automated demo orders."""
    settings = settings or IntegrationSettings.from_environment()
    if not demo_execution_enabled(settings):
        message = "eToro research is available only when the broker is configured for demo mode."
        return {"mode": "blocked", "status": "blocked", "reason": message, "signals": {}, "trades": []}

    automation_enabled = get_demo_automated_trading_enabled()
    evaluation = get_strategy_evaluation()  # displayed for research; never gates demo orders

    adapter = runtime_broker_adapter(settings)
    try:
        account, broker_snapshot = await asyncio.gather(
            asyncio.to_thread(adapter.get_account_snapshot),
            asyncio.to_thread(adapter.get_positions),
        )
    except Exception as error:
        logger.warning("eToro account snapshot unavailable; continuing news analysis: %s", type(error).__name__)
        account = {"available": False, "reason": f"{type(error).__name__}: {error}"}
        broker_snapshot = {"available": False, "positions": [], "reason": account["reason"]}
    if not account.get("available") or not broker_snapshot.get("available"):
        logger.info("eToro state is unavailable; candidates will be analyzed, while execution remains unavailable.")
    else:
        reconciliation = reconcile_news_demo_positions(broker_snapshot.get("positions") or [])
        if reconciliation["errors"]:
            logger.warning("Some eToro demo trades require reconciliation: %s", reconciliation)

    try:
        fetched_articles = await YahooFinanceNewsProvider(settings).fetch_news()
        article_counts = save_news_articles(fetched_articles) if fetched_articles else {"inserted": 0, "updated": 0}
    except Exception as error:
        fetched_articles = []
        article_counts = {"inserted": 0, "updated": 0}
        logger.warning("Dynamic Yahoo news discovery failed: %s", type(error).__name__)

    grouped = group_news_candidates(fetched_articles)

    max_candidates = max(1, min(20, int(os.getenv("FINBOT_RESEARCH_MAX_CANDIDATES", "8"))))
    conn=get_connection()
    conn.execute("DELETE FROM held_research_requests WHERE symbol NOT IN (SELECT symbol FROM trades WHERE status IN ('OPEN','RECONCILIATION_REQUIRED') AND broker_position_id IS NOT NULL)");conn.commit()
    refresh_symbols=position_policy.claim_research(conn,max(1,max_candidates//2));conn.close()
    if refresh_symbols:
        try:refresh_articles=await asyncio.to_thread(YahooFinanceNewsProvider._fetch_ticker_news,refresh_symbols)
        except Exception:
            logger.exception('Held-position news refresh unavailable; queued work retains backoff')
            refresh_articles=[]
        if refresh_articles:save_news_articles(refresh_articles)
        refresh_grouped=group_news_candidates(refresh_articles)
        for symbol in refresh_symbols:grouped[symbol]=refresh_grouped.get(symbol,grouped.get(symbol,[]))
    candidates = [(symbol,grouped.get(symbol,[])) for symbol in refresh_symbols]
    pool = sorted(((symbol, headlines) for symbol, headlines in grouped.items() if symbol not in refresh_symbols),
                  key=lambda pair: newest_known_article_time(pair[1]), reverse=True)[:40]
    volume_limit = asyncio.Semaphore(4)
    async def volume_for(symbol):
        async with volume_limit:
            return symbol, await asyncio.to_thread(load_volume_context, symbol)
    volume_by_symbol = dict(await asyncio.gather(*(volume_for(symbol) for symbol, _ in pool)))
    from volume_context import prioritize
    candidates += prioritize(pool, volume_by_symbol, max_candidates - len(candidates))
    conn = get_connection()
    now_epoch = datetime.now(timezone.utc).timestamp()
    expired_deferred = conn.execute("SELECT trade_id FROM deferred_market_candidates WHERE catalyst_expires_at <= ?", (now_epoch,)).fetchall()
    for expired in expired_deferred:
        conn.execute("UPDATE trades SET status='ANALYSIS_ONLY', notes=COALESCE(notes,'') || ' Deferred post-open review expired with its catalyst.' WHERE id=? AND status='DEFERRED_MARKET_CLOSED'", (expired['trade_id'],))
    conn.execute("DELETE FROM deferred_market_candidates WHERE catalyst_expires_at <= ?", (now_epoch,))
    deferred_rows = conn.execute("SELECT symbol,trade_id,headlines_json FROM deferred_market_candidates").fetchall()
    conn.commit()
    conn.close()
    deferred_by_symbol = {row['symbol']: dict(row) for row in deferred_rows}
    present = {symbol for symbol, _ in candidates}
    for symbol, deferred in deferred_by_symbol.items():
        if symbol not in present:
            try:
                saved_headlines = json.loads(deferred['headlines_json'])
            except (TypeError, ValueError):
                saved_headlines = []
            candidates.append((symbol, saved_headlines))
    signals: Dict[str, Dict[str, Any]] = {}
    research_results: List[Dict[str, Any]] = []
    submitted_this_cycle = 0
    lifecycle_trades: List[Dict[str, Any]] = []
    researcher_agent = ResearcherAgent()
    strategist_agent = StrategistAgent()
    risk_agent = RiskManagerAgent()
    execution_agent = ExecutionAgent()
    risk_rules = get_agent_rules().get("risk_manager", DEFAULT_AGENT_RULES["risk_manager"])
    ai_enabled = get_ai_research_enabled()
    ai = OpenAIResearchAdapter(settings, record_openai_usage) if settings.openai_api_key and ai_enabled else None
    for ticker, headlines in candidates:
        fundamentals, quote, trends = await asyncio.gather(
            fetch_company_fundamentals(ticker),
            fetch_market_quote(ticker),
            fetch_market_trends(ticker),
            return_exceptions=True,
        )
        fundamentals = fundamentals if isinstance(fundamentals, dict) else {"data_status": "unavailable", "reason": str(fundamentals)}
        quote = quote if isinstance(quote, dict) else {"available": False, "provider": "eToro", "reason": str(quote)}
        trends = trends if isinstance(trends, dict) else {"data_status": "unavailable", "reason": str(trends)}
        company_name = str(fundamentals.get("company_name") or ticker)
        from news_evidence import select_headlines
        collected_headlines = headlines
        headlines, headline_selection = select_headlines(ticker, company_name, collected_headlines)
        instrument: Dict[str, Any] = {}
        instrument_error = None
        try:
            instrument = quote.get('instrument') or await asyncio.to_thread(adapter.resolve_instrument, ticker)
            if not instrument.get("supported_asset"):
                raise ValueError("Broker instrument asset class is unsupported.")
            if str(instrument.get("currency") or "").upper() != "USD":
                raise ValueError("The current research workflow supports USD-denominated instruments only.")
        except Exception as error:
            instrument_error = f"{type(error).__name__}: {error}"
            if not instrument:
                instrument = {"resolved": False, "provider": settings.broker_provider, "reason": instrument_error}

        market_session_context = build_market_session_context(
            instrument=instrument,
            fundamentals=fundamentals,
            quote=quote,
        )

        deferred = deferred_by_symbol.get(ticker)
        if deferred:
            rules = get_agent_rules().get('strategist', DEFAULT_AGENT_RULES['strategist'])
            opening_buffer = int(rules.get('avoid_opening_minutes', 15))
            session_ready = bool(market_session_context.get('is_regular_session')) and int(
                market_session_context.get('minutes_from_open') or 0
            ) >= opening_buffer
            if not session_ready:
                # Keep the persisted candidate dormant until its own exchange
                # has formed the configured opening range.
                continue
            saved = json.loads(deferred['headlines_json'])
            known = {str(item.get('url') or item.get('title') or '').casefold() for item in headlines}
            headlines = list(headlines) + [item for item in saved
                if str(item.get('url') or item.get('title') or '').casefold() not in known]
            collected_headlines = headlines
            headlines, headline_selection = select_headlines(ticker, company_name, collected_headlines)

        # Compare with the time the quote was checked, not the start of the
        # whole research cycle; network and AI work can take longer than 60s.
        quote_fresh = is_fresh_broker_quote(quote, max_age_seconds=ENTRY_MAX_QUOTE_AGE_SECONDS)

        # Only company-linked headlines may anchor a measured post-news move.
        # Provider-associated and ambiguous-ticker stories remain available to
        # Researcher for relevance review, but cannot define the event time.
        reaction_headlines = [article for article in headlines
                              if article.get('selection_relevance') == 'direct_text_match']
        reaction = await asyncio.to_thread(load_news_reaction, ticker, reaction_headlines)
        volume_context = volume_by_symbol.get(ticker)
        if volume_context is None:
            volume_context = await asyncio.to_thread(load_volume_context, ticker)
        try:
            bars = await asyncio.to_thread(load_daily_bars, ticker, "5y")
        except Exception as error:
            logger.info("Historical price context unavailable for %s: %s", ticker, type(error).__name__)
            bars = None
        daily_trend_context = evaluate_latest_signal(ticker, bars)
        trends = {**trends, "daily_trend_context": {k: v for k, v in daily_trend_context.items() if k != "price_structure"}, "volume_context": volume_context, "news_reaction": reaction, "market_session_context": market_session_context}
        ai_result = await researcher_agent.analyze_news_candidate(
            ticker=ticker,
            company_name=company_name,
            sector=fundamentals.get("sector"),
            headlines=headlines,
            fundamentals=fundamentals,
            market_context=trends,
            research_adapter=ai,
        )
        if ai_result.get("neutral_reuse") and ticker not in refresh_symbols:
            record_agent_event("researcher", "completed", "unchanged_neutral_research",
                f"{ticker}: unchanged neutral evidence reused; no duplicate trade lifecycle created.",
                "observed", {"ticker": ticker, "neutral_reuse": ai_result["neutral_reuse"],
                             "neutral_reason": ai_result.get("neutral_reason"), "headline_selection": headline_selection})
            research_results.append({"ticker": ticker, "decision": "neutral_reused", "neutral_reuse": ai_result["neutral_reuse"]})
            continue

        signal = str(ai_result.get("signal") or "neutral").lower()
        if signal not in {"bullish", "bearish", "neutral"}:
            signal = "neutral"
        confidence = float(ai_result.get("confidence") or 0.0)
        confidence = min(1.0, max(0.0, confidence))
        reasons = []
        if not headlines:
            reasons.append("No Yahoo news articles were available for this candidate.")
        if ai_result.get("status") != "available":
            reasons.append(str(ai_result.get("reason") or "OpenAI research is unavailable."))
        if instrument_error:
            # Record missing broker instrument data, but keep it out of the
            # research verdict; instrument availability is an execution check.
            logger.info("eToro instrument unavailable for %s: %s", ticker, instrument_error)
        if not fundamentals or fundamentals.get("data_status") != "available":
            reasons.append("Yahoo company financial data is unavailable or incomplete.")
        if signal == "neutral":
            reasons.append("Research found no directional evidence.")
        related_news = [{
            **article,
            "relevance_status": "relevant",
            "relevance_tickers": [ticker],
        } for article in headlines]
        quote_price = quote.get("ask") or quote.get("price")
        atr14 = float(bars.iloc[-1]["atr14"]) if bars is not None and not bars.empty else None
        atr_timestamp = bars.index[-1].isoformat() if bars is not None and not bars.empty else None
        if not daily_trend_context.get("available"):
            daily_trend_context = {**daily_trend_context, "trend_state": "unknown"}
        # Preserve the news-derived bias here. The Strategist evaluates both it
        # and any evidence-led alternate direction before Risk sees a side.
        provisional_side = "LONG" if signal == "bullish" else "SHORT"
        quote_price = quote.get("ask" if provisional_side == "LONG" else "bid")
        research_candidate = {
            "ticker": ticker,
            "company_name": company_name,
            "sector": fundamentals.get("sector") or "Unknown",
            "signal": signal,
            "research_bias": signal,
            "news_reaction": reaction,
            "volume_context": volume_context,
            "confidence": confidence,
            "catalyst": ai_result.get("catalyst") or "news_research",
            "notes": ai_result.get("summary") or ai_result.get("reason") or "OpenAI research did not return a summary.",
            "price": quote_price or (float(bars.iloc[-1]["Close"]) if bars is not None and not bars.empty else None),
            "market_quote": {**quote, "executable": bool(quote_fresh)},
            "daily_trend_context": daily_trend_context,
            "market_session_context": market_session_context,
            "fundamentals": fundamentals,
            "ai_analysis": ai_result,
            "related_news": related_news,
        }
        research_decision = (
            "unavailable" if ai_result.get("status") != "available"
            else "rejected" if ai_result.get("company_relevance") == "irrelevant"
            else "accepted"
        )
        researcher_result = {
            "agent": "Researcher",
            "decision": research_decision,
            "status": "unavailable" if research_decision == "unavailable" else "completed",
            "source": "Yahoo Finance headlines + company financials + market context + OpenAI research",
            "signal": signal,
            "confidence": confidence,
            "headline_count": int(ai_result.get("headline_count_analyzed", min(8,len(headlines)) if ai_result.get("status")=="available" else 0)),
            "headline_count_collected": len(collected_headlines),
            "headline_selection": headline_selection,
            "research_reason": ai_result.get("summary") or ai_result.get("reason"),
            "openai": ai_result,
            "evidence": {"headlines": headlines, "collected_headlines": collected_headlines, "fundamentals": fundamentals, "market_context": trends},
            "market_session_context": market_session_context,
        }
        if ai_result.get('research_reuse'):
            reference=ai_result['research_reuse']
            researcher_result['openai']={'evidence_ref':f"evidence_blobs:{reference['evidence_hash']}",
                                         'reused':True,'signal':signal,'confidence':confidence}
            researcher_result['evidence']={'evidence_ref':f"evidence_blobs:{reference['evidence_hash']}",
                                           'research_reuse':reference,'headline_selection':headline_selection}
        research_event_message = (
            f"{ticker}: {signal} research; {researcher_result['headline_count']} "
            f"of {len(collected_headlines)} collected headlines analyzed."
        )
        if researcher_result["status"] == "unavailable":
            error_details = ai_result.get("error_details") or {}
            diagnostic = error_details.get("code") or error_details.get("status_code") or ai_result.get("error_type")
            research_event_message = (
                f"{ticker}: research unavailable"
                + (f" ({diagnostic})" if diagnostic else "")
                + f"; {researcher_result['headline_count']} of {len(collected_headlines)} collected headlines analyzed."
            )
        record_agent_event(
            "researcher", researcher_result["status"], "dynamic_news_research",
            research_event_message,
            research_decision, researcher_result,
        )

        if ticker in refresh_symbols:
            conn=get_connection()
            held=conn.execute("SELECT id FROM trades WHERE symbol=? AND status IN ('OPEN','RECONCILIATION_REQUIRED') AND broker_position_id IS NOT NULL",(ticker,)).fetchall()
            if ai_result.get('status')=='available':
                conn.execute('DELETE FROM held_research_requests WHERE symbol=?',(ticker,));conn.commit()
            conn.close()
            if ai_result.get('status')=='available':
                for held_trade in held:
                    record_trade_event(held_trade['id'],'research','researcher','completed',research_decision,
                        'Scheduled held-position research refresh; no new entry requested.',researcher_result)
            research_results.append({'ticker':ticker,'purpose':'held_position_refresh','decision':research_decision})
            continue

        if research_decision == "rejected":
            strategy_payload = {"position": "HOLD", "leverage": 1, "decision_gate": {
                "accepted": False, "rejection_reasons": ["Researcher rejected this candidate; later agents were skipped."],
            }}
            strategy_result = {"agent": "Strategist", "decision": "skipped", "status": "skipped",
                               "decision_gate": strategy_payload["decision_gate"], "analysis": {}}
            risk_result = {"agent": "Risk Manager", "decision": "skipped", "status": "skipped",
                           "reasons": ["Skipped because Researcher rejected this candidate."],
                           "execution_reasons": [], "execution_ready": False}
            execution_result = {"agent": "Execution", "decision": "skipped", "status": "skipped",
                                "reasons": ["Skipped because Researcher rejected this candidate."]}
        else:
            strategy_payload = strategist_agent.analyze_and_decide({
            "tech_data": research_candidate,
            "energy_data": research_candidate,
            "recent_news": related_news,
            })
            strategy_result = {
            "agent": "Strategist",
            "decision": "accepted" if strategy_payload.get("decision_gate", {}).get("accepted") else "rejected",
            "status": "completed",
            "position": strategy_payload.get("position"),
            "leverage": strategy_payload.get("leverage"),
            "decision_gate": strategy_payload.get("decision_gate"),
            "analysis": strategy_payload,
            "candidate_context": research_candidate,
            }
            if strategy_result["decision"] == "rejected":
                risk_result = {"agent": "Risk Manager", "decision": "skipped", "status": "skipped",
                               "reasons": ["Skipped because Strategist rejected this candidate."],
                               "execution_reasons": [], "execution_ready": False}
                execution_result = {"agent": "Execution", "decision": "skipped", "status": "skipped",
                                    "reasons": ["Skipped because Strategist rejected this candidate."]}
            else:
                selected_candidate = {
                    **research_candidate,
                    "strategist_direction_evidence": {
                        "side": strategy_payload.get("position"),
                        "evidence": ((strategy_payload.get("decision_gate") or {})
                                     .get("direction_resolution") or {}).get("proposal_evidence", {}),
                    },
                    "price": (research_candidate.get("market_quote") or {}).get(
                        "ask" if strategy_payload.get("position") == "LONG" else "bid"
                    ) or research_candidate.get("price"),
                }
                risk_result = risk_agent.review_news_demo_candidate(
                    candidate=selected_candidate,
                    strategy=strategy_payload,
                    account=account,
                    broker_snapshot=broker_snapshot,
                    instrument=instrument,
                    atr14=atr14,
                )
                if risk_result["decision"] == "rejected":
                    execution_result = {"agent": "Execution", "decision": "skipped", "status": "skipped",
                                        "reasons": ["Skipped because Risk Manager rejected this candidate."]}
                else:
                    if submitted_this_cycle >= int(get_agent_rules()["execution"].get("max_trades_per_cycle", 2)):
                        risk_result = {**risk_result, "execution_ready": False,
                                       "execution_reasons": [*risk_result.get("execution_reasons", []), "Per-cycle order limit reached."]}
                    execution_result = execution_agent.review_news_demo_candidate(
                        candidate=selected_candidate,
                        strategy=strategy_payload,
                        risk=risk_result,
                        evaluation=evaluation,
                        automation_enabled=automation_enabled,
                    )
        agent_workflow = {
            "researcher": researcher_result,
            "strategist": strategy_result,
            "risk_manager": risk_result,
            "execution": execution_result,
        }
        if strategy_result["decision"] != "accepted":
            reasons.extend(strategy_result["decision_gate"].get("rejection_reasons") or [])
        if risk_result["decision"] != "accepted":
            reasons.extend(risk_result.get("reasons") or [])
        analysis_reasons = list(reasons)
        if researcher_result["status"] == "unavailable":
            analysis_reasons.append(str(ai_result.get("reason") or "OpenAI research is unavailable."))
        signal_result = {
            "ticker": ticker,
            "company_name": company_name,
            "signal": signal,
            "confidence": confidence,
            "catalyst": ai_result.get("catalyst"),
            "research_status": ai_result.get("status"),
            "research_summary": ai_result.get("summary"),
            "fundamental_analysis": ai_result.get("fundamental_analysis"),
            "research_input": {
                "provider": "Yahoo Finance News",
                "article_count": len(headlines),
                "articles": headlines[:8],
                "company_data_provider": fundamentals.get("data_source"),
                "company_data_status": fundamentals.get("data_status"),
                "market_trend_provider": trends.get("data_source"),
                "market_trend_fetched_at": trends.get("fetched_at"),
                "atr14": atr14,
                "atr_provider": "Yahoo Finance adjusted daily OHLC" if atr14 is not None else None,
                "atr_timestamp": atr_timestamp,
                "daily_trend_provider": daily_trend_context.get("signal_provider"),
                "daily_trend_timestamp": daily_trend_context.get("signal_timestamp"),
                "daily_trend_context": daily_trend_context,
                "quote_provider": quote.get("provider"),
                "quote_timestamp": quote.get("fetched_at"),
                "instrument_id": instrument.get("instrument_id"),
                "primary_exchange": market_session_context.get("primary_exchange"),
                "exchange_timezone": market_session_context.get("exchange_timezone"),
                "market_session": market_session_context.get("market_session"),
                "underlying_session_state": market_session_context.get("underlying_session_state"),
                "etoro_execution_state": market_session_context.get("etoro_execution_state"),
                "market_session_context": market_session_context,
            },
            "fundamentals": fundamentals,
            "market_trends": trends,
            "quote": quote,
            "agent_workflow": agent_workflow,
            "analysis_status": "complete" if researcher_result["status"] == "completed" else "incomplete",
            "analysis_decision": "unavailable" if research_decision == "unavailable" else "accepted" if (
                research_decision == "accepted"
                and strategy_result["decision"] == "accepted"
                and risk_result["decision"] == "accepted"
            ) else "rejected",
            "execution_status": execution_result["status"],
            "execution_reasons": execution_result.get("reasons") or [],
            "decision": "analysis_complete" if researcher_result["status"] == "completed" else "analysis_incomplete",
            "analysis_reasons": analysis_reasons,
            "reasons": analysis_reasons,
        }
        # Persist the complete analysis as a non-executed trade lifecycle so it
        # appears in the same Trade Lifecycle UI as the local agent workflow.
        lifecycle_status = news_candidate_lifecycle_status(
            research_decision=research_decision,
            strategy_result=strategy_result,
            risk_result=risk_result,
            execution_result=execution_result,
        )
        signal_timestamp = max(
            (str(article.get("published_at") or "") for article in headlines),
            default=None,
        ) or None
        notes = news_candidate_lifecycle_notes(
            analysis_reasons, execution_result.get("reasons") or [],
        )
        trade_id = save_trade(
            symbol=ticker,
            side=strategy_payload.get("position") or "HOLD",
            leverage=float(strategy_payload.get("leverage") or 1),
            exit_target=1.0,
            status=lifecycle_status,
            notes=notes,
            allocated_capital=0.0,
            entry_price=float(quote_price) if quote_price is not None else None,
            current_price=float(quote_price) if quote_price is not None else None,
            quantity=0.0,
            company_name=company_name,
            stop_loss_price=risk_result.get("proposed_stop"),
            take_profit_price=risk_result.get("proposed_take_profit"),
            signal_timestamp=signal_timestamp,
            signal_provider="Yahoo Finance News + OpenAI research",
            quote_provider=str(quote.get("provider") or "unknown"),
            quote_timestamp=quote.get("fetched_at"),
        )
        if deferred:
            signal_result['recheck_of_trade_id'] = int(deferred['trade_id'])
            conn = get_connection()
            conn.execute("UPDATE trades SET notes=COALESCE(notes,'') || ? WHERE id=?",
                         (f' Post-open recheck of deferred lifecycle #{int(deferred["trade_id"])}.', trade_id))
            conn.execute('DELETE FROM deferred_market_candidates WHERE symbol=?', (ticker,))
            conn.commit()
            conn.close()
        elif (research_decision == 'accepted' and strategy_result['decision'] == 'rejected'
              and not market_session_context.get('is_regular_session')
              and headline_selection.get('direct_text_matches', 0) > 0):
            newest = newest_known_article_time([
                article for article in headlines
                if article.get('selection_relevance') == 'direct_text_match'
            ])
            if newest and 0 <= now_epoch - newest <= 24 * 3600:
                conn = get_connection()
                conn.execute("""INSERT OR REPLACE INTO deferred_market_candidates
                    (symbol,trade_id,headlines_json,catalyst_expires_at) VALUES (?,?,?,?)""",
                    (ticker, trade_id, json.dumps(headlines), newest + 24 * 3600))
                conn.execute("UPDATE trades SET status='DEFERRED_MARKET_CLOSED', notes=COALESCE(notes,'') || ' Fresh company-linked catalyst saved for a post-open Strategy recheck.' WHERE id=?", (trade_id,))
                conn.commit()
                conn.close()
                signal_result['market_recheck'] = {
                    'status': 'deferred_until_post_open',
                    'reason': 'Fresh company-linked news was analyzed outside the regular session; Strategy will reassess after the configured opening buffer.',
                    'expires_at': datetime.fromtimestamp(newest + 24 * 3600, timezone.utc).isoformat(),
                }
        signal_result["trade_id"] = trade_id
        record_trade_event(
            trade_id, "research", "researcher", researcher_result["status"],
            researcher_result["decision"],
            f"{signal.upper()} research; {researcher_result['headline_count']} of {len(headlines)} collected headlines analyzed. {ai_result.get('summary') or ai_result.get('reason') or ''}",
            researcher_result,
        )
        record_trade_event(
            trade_id, "strategy", "strategist", "skipped" if strategy_result["decision"] == "skipped" else "completed",
            strategy_result["decision"],
            "; ".join(strategy_result["decision_gate"].get("rejection_reasons") or [
                f"Strategist proposed {strategy_result.get('position')} with leverage {strategy_result.get('leverage')}x."
            ]) + decision_note(strategy_result["decision_gate"].get("volume_confirmation")) + strategy_result["decision_gate"].get("decision_message", ""),
            strategy_result,
        )
        record_trade_event(
            trade_id, "risk", "risk_manager", "skipped" if risk_result["decision"] == "skipped" else "completed",
            risk_result["decision"],
            risk_result.get("decision_message") or "; ".join(risk_result.get("reasons") or ["Portfolio and ATR-based sizing checks passed."]),
            risk_result,
        )
        record_trade_event(
            trade_id, "execution", "execution",
            "skipped" if execution_result["decision"] == "skipped" else "completed",
            execution_result["decision"],
            "; ".join(execution_result.get("reasons") or [
                "Execution readiness approved; final broker recheck and demo submission follow."
            ]),
            {**execution_result, "trade_id": trade_id},
        )
        if news_candidate_auto_submit_ready(
            automation_enabled=automation_enabled,
            research_decision=research_decision,
            strategy_result=strategy_result,
            strategy=strategy_payload,
            risk_result=risk_result,
            execution_result=execution_result,
        ):
            try:
                submission = await place_analysis_candidate_demo_order(trade_id)
                submitted_this_cycle += 1
                lifecycle_status = submission["status"]
                execution_result = {
                    **execution_result,
                    "status": "submitted_pending_reconciliation",
                    "broker_order_submitted": True,
                    "order": submission.get("order"),
                }
                signal_result["execution_status"] = execution_result["status"]
                signal_result["execution_reasons"] = []
                conn = get_connection()
                conn.execute(
                    "UPDATE trades SET status = ?, notes = ? WHERE id = ?",
                    (lifecycle_status, "Automated eToro demo order submitted after fresh strategy, account, quote, risk, and stop checks. Broker reconciliation is pending.", trade_id),
                )
                conn.commit()
                conn.close()
            except Exception as error:
                # The order helper marks uncertain post-submit outcomes for
                # reconciliation. Pre-submit failures remain queued for a
                # future cycle and do not invalidate the analysis.
                conn = get_connection()
                current = conn.execute("SELECT status FROM trades WHERE id = ?", (trade_id,)).fetchone()
                lifecycle_status = str(current["status"]) if current else lifecycle_status
                conn.close()
                is_rejected = lifecycle_status == "REJECTED_EXECUTION"
                message = (
                    f"eToro rejected the demo order: {error}"
                    if is_rejected
                    else f"Demo execution is waiting for fresh broker data or a safe order result: {error}"
                )
                record_trade_event(trade_id, "execution", "execution", "completed" if is_rejected else "waiting",
                                   "rejected" if is_rejected else "pending", message,
                                   {"error": str(error), "broker_order_submitted": lifecycle_status == "RECONCILIATION_REQUIRED"})
                execution_result = {**execution_result, "status": "rejected" if is_rejected else "waiting", "reasons": [message]}
                signal_result["execution_status"] = execution_result["status"]
                signal_result["execution_reasons"] = [message]
                if lifecycle_status == "ANALYSIS_ONLY":
                    conn = get_connection()
                    conn.execute("UPDATE trades SET notes = ? WHERE id = ?", (message, trade_id))
                    conn.commit()
                    conn.close()
            signal_result["agent_workflow"]["execution"] = execution_result
        lifecycle_trades.append({
            "trade_id": trade_id,
            "symbol": ticker,
            "side": strategy_payload.get("position"),
            "status": lifecycle_status,
            "broker_order_submitted": bool(execution_result.get("broker_order_submitted")),
            "reason": notes if lifecycle_status == "ANALYSIS_ONLY" else execution_result.get("status"),
        })
        signals[ticker] = signal_result
        research_results.append(signal_result)
        save_signal(
            sector=str(fundamentals.get("sector") or "Unknown"),
            signal=signal,
            catalyst=str(ai_result.get("catalyst") or "news_research"),
            confidence=confidence,
            payload=signal_result,
        )

    result = {
        "mode": "eToro demo",
        "status": "analysis_complete" if research_results else "no_candidates",
        "reason": (
            "News research and agent analysis run independently of historical evaluation. Evaluation is informational only; enabled demo automation submits only after fresh broker, quote, sizing, and stop checks."
            if research_results else "No ticker-tagged news candidates were available to analyze in this cycle."
        ),
        "strategy": STRATEGY_VERSION,
        "evaluation": evaluation,
        "automation_enabled": automation_enabled,
        "account": {"equity": account.get("equity"), "cash_available": account.get("cash_available"), "fetched_at": account.get("fetched_at")},
        "broker_position_count": len(broker_snapshot.get("positions", [])),
        "news": {"fetched": len(fetched_articles), **article_counts},
        "candidate_pool_size": len(grouped),
        "ai_research_enabled": ai_enabled,
        "research_candidates": research_results,
        "signals": signals,
        "trades": lifecycle_trades,
    }
    record_agent_event("execution", "completed", "news_strategy_cycle", result["reason"], "pending", result)
    return result


@serialized_account
@permission('operator')
async def place_analysis_candidate_demo_order(trade_id: int) -> Dict[str, Any]:
    """Submit one explicitly confirmed, freshly rechecked analysis candidate to eToro demo."""
    return await _place_analysis_candidate_demo_order_once(trade_id)


async def _place_analysis_candidate_demo_order_once(
    trade_id: int, refresh_budget: int = 1, leverage_ceiling: Optional[int] = None,
) -> Dict[str, Any]:
    """Refresh an expired pre-order calculation once under the existing account lease."""
    weekend_reason=weekend_entry_block_reason()
    if weekend_reason:raise ValueError(weekend_reason)

    settings = IntegrationSettings.from_environment()
    if not demo_execution_enabled(settings):
        raise ValueError("Manual orders are available only for the configured eToro demo account.")

    conn = get_connection()
    row = conn.execute("SELECT * FROM trades WHERE id = ?", (int(trade_id),)).fetchone()
    event_rows = conn.execute(
        "SELECT * FROM trade_events WHERE trade_id = ? ORDER BY id", (int(trade_id),)
    ).fetchall()
    conn.close()
    if not row or row["status"] not in {"ANALYSIS_ONLY", "DEFERRED_CAPACITY"}:
        raise ValueError("This lifecycle is no longer eligible for manual submission.")
    events = [{**dict(event), "details": json.loads(event["details"] or "{}")} for event in event_rows]
    researcher = next((event for event in events if event["stage"] == "research"), None)
    strategy_event = next((event for event in events if event["stage"] == "strategy"), None)
    if not researcher or researcher["decision"] != "accepted" or not strategy_event or strategy_event["decision"] != "accepted":
        raise ValueError("Researcher and Strategist must both have accepted this candidate.")
    candidate = strategy_event["details"].get("candidate_context")
    if not isinstance(candidate, dict):
        raise ValueError("The lifecycle does not contain the source research context needed for review.")
    symbol = str(row["symbol"]).upper()
    if symbol != str(candidate.get("ticker") or "").upper():
        raise ValueError("Stored candidate symbol does not match its lifecycle.")
    created = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    max_age = float(get_agent_rules()["execution"].get("max_research_age_hours", 24))
    if (datetime.now(timezone.utc)-created).total_seconds() > max_age*3600:
        raise ValueError("This research has expired; run a fresh news analysis before submitting.")
    articles = candidate.get("related_news") or []
    if not articles:
        raise ValueError("The lifecycle has no news articles to support its research decision.")

    adapter = runtime_broker_adapter(settings)
    account, snapshot = await asyncio.gather(
        asyncio.to_thread(adapter.get_account_snapshot),
        asyncio.to_thread(adapter.get_positions),
    )
    if not account.get("available") or not snapshot.get("available"):
        raise ValueError(account.get("reason") or "eToro demo equity or positions could not be verified.")
    # A prior acknowledged order may now be visible; refresh its state before
    # deciding that an account dependency still exists.
    reconcile_news_demo_positions(snapshot["positions"])
    conn = get_connection()
    unresolved = [dict(r) for r in conn.execute("SELECT id,symbol,status,broker_position_id,reconciliation_status FROM trades WHERE id<>? AND status IN ('SUBMITTING','SUBMITTED_PENDING_RECONCILIATION','RECONCILIATION_REQUIRED')", (trade_id,))]
    conn.close()
    blocker = next((r for r in unresolved if reconciliation_blocks_new_order(r)), None)
    if blocker:
        raise ValueError(f"Trade #{blocker['id']} ({blocker['symbol']}) has an unresolved submission; verify its order outcome before adding account risk.")
    instrument = await asyncio.to_thread(adapter.resolve_instrument, symbol)
    # Quote-time availability below owns the final broker state.
    blockers = instrument_blockers({**instrument, 'exchange_open': None})
    if str(instrument.get("currency") or "").upper() != "USD":
        blockers.append("Instrument currency is not supported by the USD execution workflow.")
    if blockers:
        raise ValueError("Order not submitted: " + "; ".join(blockers))
    if any(str(pos.get("symbol") or "").upper() == symbol
           or str(pos.get("instrument_id") or "") == str(instrument.get("instrument_id") or "")
           for pos in snapshot.get("positions", [])):
        raise ValueError("A broker position already exists for this symbol.")
    bars, fundamentals, reaction = await asyncio.gather(
        asyncio.to_thread(load_daily_bars, symbol, "5y"),
        fetch_company_fundamentals(symbol),
        asyncio.to_thread(load_news_reaction, symbol, articles),
    )
    volume_context = await asyncio.to_thread(load_volume_context, symbol)
    daily = evaluate_latest_signal(symbol, bars)
    account, snapshot = await asyncio.gather(asyncio.to_thread(adapter.get_account_snapshot), asyncio.to_thread(adapter.get_positions))
    if not account.get("available") or not snapshot.get("available"):
        raise ValueError("Fresh account equity and positions are required at submission.")
    quote = await fetch_market_quote(symbol)
    if not is_fresh_broker_quote(quote, max_age_seconds=ENTRY_MAX_QUOTE_AGE_SECONDS):
        validation = quote.get('quote_validation') or {}
        reason = validation.get('reason') if validation.get('code') not in {None, 'fresh'} else quote.get('reason')
        raise ValueError("Order not submitted: " + str(reason or 'A fresh executable broker bid/ask quote is required before submission.'))
    quoted_instrument = quote.get('instrument')
    if quoted_instrument:
        if str(quoted_instrument.get('instrument_id')) != str(instrument.get('instrument_id')):
            raise ValueError('Broker instrument identity changed during quote verification.')
        instrument = quoted_instrument
    blockers = instrument_blockers(instrument)
    if blockers:
        raise ValueError('Order not submitted: ' + '; '.join(blockers))
    signal = str(candidate.get("signal"))
    trend = daily.get("trend_state")
    # Start final revalidation from the original research bias. The Strategist
    # repeats direction resolution using this fresh quote and completed data.
    side = "LONG" if signal == "bullish" else "SHORT"
    entry = quote["ask" if side == "LONG" else "bid"]
    market_session_context = build_market_session_context(
        instrument=instrument, fundamentals=fundamentals, quote=quote,
    )
    candidate = {**candidate, "volume_context": volume_context, "market_quote": quote, "price": entry,
                 "fundamentals": fundamentals, "news_reaction": reaction, "daily_trend_context": daily,
                 "market_session_context": market_session_context}
    strategy = StrategistAgent().analyze_and_decide({
        "tech_data": candidate, "energy_data": candidate,
        "recent_news": candidate.get("related_news") or [],
    })
    if not strategy.get("decision_gate", {}).get("accepted") or strategy.get("position") not in {"LONG", "SHORT"}:
        detail = "; ".join(strategy.get("decision_gate", {}).get("rejection_reasons") or [])
        raise ValueError("Fresh Strategist review did not approve this demo entry"
                         + (f": {detail}" if detail else "."))
    side = strategy["position"]
    candidate = {**candidate, "price": quote.get("ask" if side == "LONG" else "bid") or candidate.get("price"),
                 "strategist_direction_evidence": {
                     "side": side,
                     "evidence": ((strategy.get("decision_gate") or {}).get("direction_resolution") or {})
                                 .get("proposal_evidence", {}),
                 }}
    atr14 = float(bars.iloc[-1]["atr14"]) if bars is not None and not bars.empty else None
    risk_strategy = strategy
    if leverage_ceiling is not None:
        risk_strategy = {**strategy, "leverage": max(2, min(int(strategy.get("leverage") or leverage_ceiling), int(leverage_ceiling)))}
    risk = RiskManagerAgent().review_news_demo_candidate(
        candidate=candidate, strategy=risk_strategy, account=account,
        broker_snapshot=snapshot, instrument=instrument, atr14=atr14,
    )
    if (risk.get("decision") != "accepted" or risk.get("execution_ready") is not True
            or risk.get("execution_reasons") or not risk.get("proposed_units")
            or not risk.get("proposed_stop") or not risk.get("proposed_take_profit")):
        raise ValueError("Fresh Risk Manager review blocked the order: " + "; ".join([*(risk.get("reasons") or []), *(risk.get("execution_reasons") or [])]))
    if not get_agent_rules()["execution"].get("enabled", True):
        raise ValueError("Execution Agent is disabled.")
    if candidate.get("test_max_spend_usd"):
        cap = min(float(candidate["test_max_spend_usd"]), float(get_agent_rules()["execution"]["max_order_spend_usd"]))
        factor = min(1, cap / float(risk["estimated_total_spend"]))
        original = risk["proposed_units"]
        risk["proposed_units"] = math.floor(original*factor*1_000_000)/1_000_000
        factor = risk["proposed_units"]/original
        for field in ("required_margin", "notional", "estimated_total_spend", "planned_stop_risk", "estimated_costs", "estimated_net_target_profit"):
            risk[field] *= factor
        risk["sizing"]["limits_units"]["test_stake"] = risk["proposed_units"]
        risk["sizing"]["binding_limit"] = "test_stake"
        if risk["proposed_units"] <= 0:
            raise ValueError("The test stake is too small for an executable order.")
    units = float(risk["proposed_units"])
    leverage = max(2, int(risk["leverage"]))
    cost_evidence = {"available": False, "source": "Configured cost estimate", "estimated_costs": risk["estimated_costs"]}
    try:
        cost_payload = await asyncio.to_thread(adapter.estimate_order_costs, symbol, side, units, leverage)
        costs = cost_payload.get("costs")
        if isinstance(costs, list) and all(c.get("currency") == "USD" for c in costs):
            opening_cost = sum(max(0, float(c.get("value") or 0)) for c in costs if c.get("costType") not in {"overnightFee", "overWeekendFee"})
            max_spend = min(float(get_agent_rules()["execution"]["max_order_spend_usd"]), float(candidate.get("test_max_spend_usd") or float("inf")))
            cost_per_unit = float(risk["estimated_costs"])/units
            cash_cap = min(max_spend, float(account.get("cash_available") or 0))
            cost_capacity = max(0, (cash_cap-opening_cost)/(float(entry)/leverage+cost_per_unit))
            if units > cost_capacity:
                # A broker fixed opening fee must fit inside the spending cap.
                units = math.floor(cost_capacity*1_000_000)/1_000_000
                cost_payload = await asyncio.to_thread(adapter.estimate_order_costs, symbol, side, units, leverage)
                costs = cost_payload.get("costs", [])
                opening_cost = sum(max(0, float(c.get("value") or 0)) for c in costs if c.get("costType") not in {"overnightFee", "overWeekendFee"})
            if units <= 0 or units*(float(entry)/leverage+cost_per_unit)+opening_cost > cash_cap+.000001:
                raise ValueError("The broker's opening fees leave no order within the spending cap.")
            cost_evidence = {"available": True, "source": "eToro demo what-if costs", "response": cost_payload}
    except ValueError as error:
        # Broker/API unavailability keeps the explicit configured estimate;
        # a verified cap violation remains a rejection.
        if "spending cap" in str(error):
            if leverage > 2:
                record_trade_event(trade_id, "risk", "risk_manager", "completed", "deferred",
                    f"Broker what-if costs did not fit at {leverage}x; rerunning fresh Risk sizing at a lower leverage.",
                    {"leverage": leverage, "next_leverage_ceiling": leverage-1,
                     "reason": str(error), "broker_order_submitted": False})
                return await _place_analysis_candidate_demo_order_once(
                    trade_id, refresh_budget, leverage-1,
                )
            raise
        cost_evidence["reason"] = str(error)
    except Exception as error:
        cost_evidence["reason"] = type(error).__name__
    original_units = float(risk["proposed_units"])
    scale = units / original_units
    for field in ("required_margin", "notional", "estimated_total_spend", "planned_stop_risk", "estimated_costs", "estimated_net_target_profit"):
        if field in risk:
            risk[field] *= scale
    risk["projected_gross_exposure"] = risk.get("gross_exposure", 0) + units * float(entry)
    risk["proposed_units"] = units
    risk["sizing"]["units"] = units
    if scale < 1:
        risk["sizing"]["binding_limit"] = "broker_opening_costs"
        risk["sizing"]["limits_units"]["broker_opening_costs"] = units
    risk["broker_cost_evidence"] = cost_evidence
    if cost_evidence.get("available"):
        risk["estimated_costs"] += opening_cost
        risk["estimated_total_spend"] += opening_cost
        risk["estimated_net_target_profit"] -= opening_cost
        if risk["estimated_net_target_profit"] <= 0:
            raise ValueError("Broker costs eliminate the estimated positive net target payoff.")
    total_loss = risk['planned_stop_risk'] + risk['estimated_costs']
    risk_rules_now=get_agent_rules()['risk_manager']
    final_budget=min(float(get_agent_rules()['execution']['max_order_spend_usd'])*float(risk_rules_now.get('max_planned_loss_spend_pct',.1)),
                     units*float(entry)/leverage*float(risk_rules_now.get('max_planned_loss_margin_pct',.1)))
    if total_loss>final_budget+1e-6 or risk['estimated_net_target_profit']<=0 or risk['estimated_net_target_profit']+1e-6<float(risk_rules_now.get('minimum_reward_risk',0))*total_loss:
        message = 'Final broker costs violate the cost-inclusive loss budget or minimum net reward/risk; no order submitted.'
        if leverage > 2:
            record_trade_event(trade_id, "risk", "risk_manager", "completed", "deferred",
                f"{message} Rechecking with a lower leverage configuration.",
                {"leverage": leverage, "next_leverage_ceiling": leverage-1,
                 "total_loss": total_loss, "risk_budget": final_budget,
                 "estimated_net_target_profit": risk['estimated_net_target_profit'],
                 "broker_cost_evidence": cost_evidence, "broker_order_submitted": False})
            return await _place_analysis_candidate_demo_order_once(
                trade_id, refresh_budget, leverage-1,
            )
        raise ValueError(message)
    if risk.get("economic_gate"):
        gate = risk["economic_gate"]
        gate.update(actual_units=units, estimated_cost_per_unit=risk["estimated_costs"]/units,
                    net_reward_per_unit=risk["estimated_net_target_profit"]/units,
                    net_reward_risk=risk["estimated_net_target_profit"]/total_loss,
                    estimated_gross_target_profit=risk["estimated_net_target_profit"]+risk["estimated_costs"],
                    estimated_net_target_profit=risk["estimated_net_target_profit"],
                    planned_stop_loss_before_costs=risk["planned_stop_risk"],
                    estimated_stop_loss_with_costs=risk["planned_stop_risk"]+risk["estimated_costs"],
                    required_target_distance=(risk["estimated_costs"]+gate["minimum_reward_risk"]*risk["planned_stop_risk"])/units)
        risk["protection"]["net_reward_risk_ratio"] = gate["net_reward_risk"]
    required_margin = units * float(entry) / leverage
    cash = account.get("cash_available")
    if cash is None or float(cash) < required_margin + risk["estimated_costs"]:
        raise ValueError("Verified demo cash is insufficient for the freshly sized order.")

    if not is_fresh_broker_quote(quote, max_age_seconds=ENTRY_MAX_QUOTE_AGE_SECONDS):
        if refresh_budget:
            record_trade_event(trade_id, 'execution', 'execution', 'completed', 'deferred',
                'Quote expired during pre-order review; refreshing account, strategy, sizing and costs before any submission.',
                {'broker_order_submitted': False, 'quote_validation': quote.get('quote_validation'), 'quote_at': quote.get('quote_at')})
            return await _place_analysis_candidate_demo_order_once(trade_id, refresh_budget-1, leverage_ceiling)
        raise ValueError('The execution quote expired during review; fresh recalculation also expired. No order was sent.')
    reference = str(uuid.uuid4())
    policy = {"entry_submitted_at": datetime.now(timezone.utc).isoformat(), "sector": (candidate.get("fundamentals") or {}).get("sector"), "research_model": (candidate.get("ai_analysis") or {}).get("model"),
              "research_provider": (candidate.get("ai_analysis") or {}).get("provider"),
              "research_confidence": candidate.get("confidence"),
              "research_prompt_version": (candidate.get("ai_analysis") or {}).get("prompt_version") or "news_reaction_v2",
              "test_workflow_id": candidate.get("test_workflow_id"), "framework": strategy["decision_gate"].get("strategy_framework") or "DIRECTIONAL_NEWS",
              "holding_hours": risk["holding_hours"],
              **position_timing.timing_fields(risk["holding_hours"],risk.get("forecast_horizon_hours")), "sizing": risk["sizing"],
              "estimated_costs": risk["estimated_costs"], "cost_assumptions": risk.get("cost_assumptions", {}), "atr14": atr14,
              "estimated_net_target_profit": risk["estimated_net_target_profit"],
              "planned_stop_risk": risk["planned_stop_risk"],
              "max_order_spend_usd": float(get_agent_rules()["execution"]["max_order_spend_usd"]),
              "profit_trailing_policy_version": 2,
              "protection_policy_version": 1,
              "profit_protection_costs": risk["estimated_costs"],
              "broker_cost_evidence": cost_evidence,
              "market_session_context": market_session_context,
              "requested_entry": entry, "stop_offset": risk["proposed_stop"]-entry,
              "target_offset": risk["proposed_take_profit"]-entry,
              "target_selection": risk.get("protection", {}).get("target_selection", {}),
              "recent_trend_decision": strategy["decision_gate"].get("recent_trend_decision") or {},
              "mean_reversion": strategy["decision_gate"].get("conditional_mean_reversion") or {}}
    plan = RiskManagerAgent().build_shadow_plan(risk, policy, instrument['instrument_id'])
    if plan:
        policy['shadow_plan'] = plan
    weekend_reason=weekend_entry_block_reason()
    if weekend_reason:raise ValueError(weekend_reason)
    conn = get_connection()
    cursor = conn.execute(
        "UPDATE trades SET status='SUBMITTING', side=?, entry_price=?, current_price=?, quote_provider=?, quote_timestamp=?, quantity=?, leverage=?, stop_loss_price=?, take_profit_price=?, allocated_capital=?, strategy_version=?, application_version=?, policy_json=?, config_json=?, order_reference=? WHERE id=? AND status IN ('ANALYSIS_ONLY','DEFERRED_CAPACITY')",
        (side, float(entry), float(entry), quote["provider"], quote["fetched_at"], units, leverage,
         float(risk["proposed_stop"]), float(risk["proposed_take_profit"]), required_margin, WORKFLOW_VERSION, APP_VERSION,
         json.dumps(policy), json.dumps(get_agent_rules()), reference, int(trade_id)),
    )
    conn.commit()
    conn.close()
    if cursor.rowcount != 1:
        raise ValueError("This candidate has already been submitted or changed; refresh the lifecycle.")

    record_trade_event(trade_id, "strategy", "strategist", "completed", "accepted",
                       "Fresh demo-order strategy recheck passed." + decision_note(strategy["decision_gate"].get("volume_confirmation")) + strategy["decision_gate"].get("decision_message", ""), {**strategy, "candidate_context": candidate})
    record_trade_event(trade_id, "risk", "risk_manager", "completed", "accepted",
                       risk.get("decision_message") or "Fresh account, positions, quote, ATR, sizing, and stop checks passed.", risk)
    attempted_submission = False
    try:
        if not is_fresh_broker_quote(quote, max_age_seconds=ENTRY_MAX_QUOTE_AGE_SECONDS):
            raise ValueError("The execution quote expired; the order was not sent.")
        attempted_submission = True
        order = await submit_broker_order({
            "symbol": symbol, "side": side, "units": units, "leverage": leverage,
            "stop_loss_price": float(risk["proposed_stop"]), "take_profit_price": float(risk["proposed_take_profit"]),
            "currency": "usd", "reference_id": reference,
        })
    except Exception as error:
        if getattr(error, "request_sent", None) is False:
            attempted_submission = False
        response_status = re.search(r"HTTP\s+(\d{3})", str(error), re.IGNORECASE)
        http_status = getattr(error, "status_code", None) or (int(response_status.group(1)) if response_status else None)
        definitely_rejected = bool(attempted_submission and http_status in {400, 401, 403, 404, 422})
        failure_status = "REJECTED_EXECUTION" if definitely_rejected else "RECONCILIATION_REQUIRED" if attempted_submission else "ANALYSIS_ONLY"
        reconciliation_status = "broker_rejected" if definitely_rejected else "submission_outcome_uncertain" if attempted_submission else "not_submitted"
        failure_message = (f"Broker rejected the order: {error}" if definitely_rejected else
                           f"Order outcome requires broker reconciliation; do not resubmit blindly. {error}" if attempted_submission else
                           f"Order not submitted: {error}")
        conn = get_connection()
        conn.execute("UPDATE trades SET status = ?, reconciliation_status = ?, notes = ? WHERE id = ?",
                     (failure_status, reconciliation_status,
                      failure_message,
                      int(trade_id)))
        if not attempted_submission or definitely_rejected:
            conn.execute("UPDATE trades SET quantity=0,allocated_capital=0 WHERE id=?", (int(trade_id),))
        conn.commit()
        conn.close()
        record_trade_event(trade_id, "execution", "execution", "completed",
                           "rejected" if definitely_rejected else "uncertain" if attempted_submission else "blocked",
                           failure_message,
                           {"api_logs": getattr(error, "api_logs", []), "symbol": symbol, "broker_order_submitted": attempted_submission})
        raise
    conn = get_connection()
    conn.execute(
        "UPDATE trades SET status = 'SUBMITTED_PENDING_RECONCILIATION', broker_order_id = ?, broker_position_id = ?, reconciliation_status = 'awaiting_broker_position', stop_state = 'submitted_not_confirmed', notes = ? WHERE id = ?",
        (str(order.get("order_id") or "") or None, str(order.get("position_id") or "") or None,
         "eToro demo order submitted; waiting for broker fill and exit-level confirmation.", int(trade_id)),
    )
    conn.commit()
    conn.close()
    record_trade_event(trade_id, "execution", "execution", "completed", "submitted",
                       "eToro demo order submitted; broker reconciliation is pending.", order)
    email_result = {"status": "disabled"}
    try:
        email_result = await asyncio.to_thread(send_trade_execution_email, DB_PATH, int(trade_id))
        if email_result.get("status") == "sent":
            record_trade_event(
                trade_id, "notification", "execution", "completed", "accepted",
                "SMTP server accepted the demo-order notification for all configured recipients; inbox delivery is unconfirmed.",
                email_result,
            )
        elif email_result.get('status') == 'partial':
            record_trade_event(trade_id, 'notification', 'execution', 'completed', 'partial',
                'SMTP server accepted some recipients and refused others; inspect notification evidence.', email_result)
    except Exception as error:
        # Notification delivery must never change a broker-acknowledged order
        # into an execution failure or encourage a duplicate submission.
        logger.exception("Trade #%s executed but its email notification failed", trade_id)
        record_trade_event(
            trade_id, "notification", "execution", "completed", "rejected",
            f"Trade executed, but email delivery failed: {type(error).__name__}: {error}",
            {"error_type": type(error).__name__},
        )
        email_result = {"status": "failed", "error_type": type(error).__name__}
    return {
        "trade_id": int(trade_id),
        "status": "SUBMITTED_PENDING_RECONCILIATION",
        "order": order,
        "email_notification": email_result,
    }


async def _run_retired_etoro_trend_cycle(settings: Optional[IntegrationSettings] = None) -> Dict[str, Any]:
    """Keep old callers from submitting through the retired unbounded path."""
    raise ValueError("The SMA-only order path is retired; use the active news workflow.")


@permission('operator')
async def run_trading_cycle(use_openai: Optional[bool] = None) -> Dict[str, Any]:
    ai_enabled = get_ai_research_enabled() if use_openai is None else use_openai
    settings = IntegrationSettings.from_environment()
    if settings.broker_provider != "dummy" and not demo_execution_enabled(settings):
        return {"mode": settings.broker_provider, "status": "broker_disabled",
                "reason": "No validated demo execution adapter is enabled for this provider. No simulated or broker order was created.", "trades": []}
    if demo_execution_enabled(settings):
        try:
            async with workflow_store.lease(get_connection, "news_research_cycle"):
                return await run_etoro_news_research_cycle(settings)
        except workflow_store.AccountBusy as error:
            return {"mode": "eToro demo", "status": "cycle_in_progress", "reason": str(error), "trades": []}
    agent_rules = get_agent_rules()
    researcher_rules = agent_rules.get("researcher", DEFAULT_AGENT_RULES["researcher"])
    strategist_rules = agent_rules.get("strategist", DEFAULT_AGENT_RULES["strategist"])
    risk_rules = agent_rules.get("risk_manager", DEFAULT_AGENT_RULES["risk_manager"])
    execution_rules = agent_rules.get("execution", DEFAULT_AGENT_RULES["execution"])
    trend_review_enabled = bool(risk_rules.get("openai_trend_review_enabled", True))
    if ai_enabled:
        ai_researcher = OpenAIResearchAdapter(settings, record_openai_usage)
    elif trend_review_enabled and settings.openai_api_key:
        ai_researcher = OpenAIResearchAdapter(settings, record_openai_usage)
    else:
        ai_researcher = None
    researcher = ResearcherAgent()
    strategist = StrategistAgent()
    risk_manager = RiskManagerAgent()
    execution = ExecutionAgent()

    record_agent_event("researcher", "running", "start_cycle", "Starting market research cycle.", "pending", {})
    record_agent_event("strategist", "running", "start_cycle", "Starting strategist evaluation.", "pending", {})
    record_agent_event("risk_manager", "running", "start_cycle", "Starting risk validation.", "pending", {})
    record_agent_event("execution", "running", "start_cycle", "Starting execution review.", "pending", {})

    research_limit = max(0, int(researcher_rules.get("max_fetch_per_cycle", 6)))
    market_data = await researcher.run_data_fetch(research_limit)
    recent_news = get_news_articles(limit=50)
    relevance_counts = classify_research_headlines(
        recent_news, market_data["candidates"]
    )
    recent_news = get_news_articles(limit=50)
    market_data["recent_news"] = recent_news
    market_data["headline_relevance"] = relevance_counts
    market_data["ai_research_enabled"] = ai_enabled
    candidates = market_data["candidates"]
    cycle_trades: List[Dict[str, Any]] = []
    approved_candidates: List[Dict[str, Any]] = []

    for candidate in candidates:
        fundamentals = {}
        if bool(researcher_rules.get("include_market_fundamentals", True)):
            fundamentals = await fetch_company_fundamentals(candidate["ticker"])
        market_quote = await fetch_market_quote(candidate["ticker"])
        entry_price = market_quote.get("price")
        price_source = market_quote.get("source") if entry_price is not None else None
        if entry_price is not None and fundamentals:
            fundamentals = {
                **fundamentals,
                "share_price": entry_price,
                "currency": market_quote.get("currency") or fundamentals.get("currency"),
                "quote_source": market_quote.get("source"),
                "quote_fetched_at": market_quote.get("fetched_at"),
            }
        if entry_price is None and not bool(strategist_rules.get("require_current_market_quote", True)):
            entry_price = candidate.get("price")
            price_source = "Research feed" if entry_price is not None else None
        candidate = {
            **candidate,
            "fundamentals": fundamentals,
            "market_quote": market_quote,
            "price": entry_price,
            "price_source": price_source,
        }
        related_news = [
            article for article in recent_news
            if article["relevance_status"] == "relevant"
            and candidate["ticker"] in article["relevance_tickers"]
        ]
        ai_analysis = None
        if ai_researcher:
            ai_analysis = await ai_researcher.research(
                {
                    "company_name": candidate["company_name"],
                    "ticker": candidate["ticker"],
                    "sector": candidate["sector"],
                    "dummy_signal": candidate["signal"],
                    "dummy_confidence": candidate["confidence"],
                    "background": candidate["notes"],
                    "headlines": related_news,
                    "fundamentals": candidate["fundamentals"],
                }
            )
            candidate = {
                **candidate,
                "signal": ai_analysis["signal"],
                "confidence": ai_analysis["confidence"],
                "catalyst": ai_analysis["catalyst"],
                "notes": ai_analysis["summary"],
                "ai_analysis": ai_analysis,
            }

        sector_allowed = candidate["sector"] in researcher_rules.get("allowed_sectors", ["Technology", "Energy"])
        signal_decision = "accepted" if bool(researcher_rules.get("enabled", True)) and sector_allowed else "rejected"
        save_signal(
            sector=candidate["sector"],
            signal=candidate["signal"],
            catalyst=candidate["catalyst"],
            confidence=candidate["confidence"],
            payload=candidate,
        )
        cycle_timestamp = datetime.now(timezone.utc).isoformat()
        record_research_cycle_company(cycle_timestamp, candidate["ticker"], candidate["signal"], candidate["confidence"])
        
        if ai_analysis:
            record_agent_event(
                "researcher", "completed", "openai_research",
                f"OpenAI returned {candidate['signal']} at {candidate['confidence']:.0%} confidence for {candidate['ticker']}.",
                signal_decision, ai_analysis,
            )
        inferred_side = "LONG" if candidate["signal"] == "bullish" else "SHORT" if candidate["signal"] == "bearish" else "HOLD"
        entry_price = float(candidate["price"]) if candidate.get("price") is not None else None
        protection_pct = float(risk_rules.get("stop_loss_pct", 0.02))
        initial_exit_target = (
            1 + BASE_TAKE_PROFIT_PCT
            if inferred_side == "LONG"
            else 1 - BASE_TAKE_PROFIT_PCT
            if inferred_side == "SHORT"
            else 1.0
        )
        # Use default leverage from researcher rules
        default_leverage = float(researcher_rules.get("default_leverage", 2.0))
        stop_loss_price, take_profit_price, initial_exit_target = calculate_leveraged_exit_prices(
            entry_price=entry_price,
            side=inferred_side,
            leverage=default_leverage,
            stop_loss_pct=protection_pct,
            base_exit_target=initial_exit_target,
        )
        trade_id = save_trade(
            symbol=candidate["ticker"], side=inferred_side, leverage=default_leverage, exit_target=initial_exit_target,
            status="RESEARCHED", notes=candidate["notes"], entry_price=entry_price,
            company_name=candidate["company_name"], stop_loss_price=stop_loss_price,
            take_profit_price=take_profit_price,
        )
        price_note = (
            f"Quote {entry_price:.4f} from {candidate['price_source']}. Stop loss {stop_loss_price:.4f}; take-profit {take_profit_price:.4f}."
            if entry_price is not None
            else "No usable market quote; price-based stop-loss and take-profit were not generated."
        )
        record_trade_event(
            trade_id, "research", "researcher", "completed", signal_decision,
            f"{candidate['company_name']} ({candidate['ticker']}): {candidate['signal']} research at {candidate['confidence']:.0%} confidence. {price_note}",
            {**candidate, "related_news": related_news, "ai_analysis": ai_analysis},
        )

        trade_result: Dict[str, Any] = {
            "trade_id": trade_id,
            "symbol": candidate["ticker"],
            "status": "REJECTED_RESEARCH",
            "leverage": default_leverage,
            "stop_loss_price": stop_loss_price,
            "take_profit_price": take_profit_price,
        }
        if signal_decision != "accepted":
            conn = get_connection()
            conn.execute("UPDATE trades SET status = 'REJECTED_RESEARCH' WHERE id = ?", (trade_id,))
            conn.commit()
            conn.close()
            update_company_analytics(
                ticker=candidate["ticker"],
                company_name=candidate["company_name"],
                sector=candidate["sector"],
                signal=candidate["signal"],
                confidence=candidate["confidence"],
                accepted=False
            )
            cycle_trades.append(trade_result)
            continue

        candidate_market = {
            "tech_data": {**candidate, "related_news": related_news},
            "energy_data": {**candidate, "related_news": related_news},
            "recent_news": related_news,
        }
        strategy = strategist.analyze_and_decide(candidate_market)
        strategy_leverage = float(strategy["leverage"])
        strategy_leverage = max(2.0, float(strategy_leverage))
        if strategy_leverage > 0:
            stop_loss_price, take_profit_price, strategy["exit_target"] = calculate_leveraged_exit_prices(
                entry_price=entry_price,
                side=strategy["position"],
                leverage=strategy_leverage,
                stop_loss_pct=protection_pct,
                base_exit_target=strategy["exit_target"],
            )
        else:
            stop_loss_price = take_profit_price = None
            strategy["exit_target"] = 1.0
        price_note = (
            f"Quote {entry_price:.4f} from {candidate['price_source']}. "
            f"Stop loss {stop_loss_price:.4f}; take-profit {take_profit_price:.4f}."
            if entry_price is not None and stop_loss_price is not None and take_profit_price is not None
            else "No usable market quote or positive leverage; price-based exits were not generated."
        )
        conn = get_connection()
        conn.execute(
            "UPDATE trades SET side = ?, leverage = ?, exit_target = ?, stop_loss_price = ?, take_profit_price = ? WHERE id = ?",
            (
                strategy["position"],
                strategy_leverage,
                strategy["exit_target"],
                stop_loss_price,
                take_profit_price,
                trade_id,
            ),
        )
        conn.commit()
        conn.close()
        decision_gate = strategy["decision_gate"]
        strategy_decision = "accepted" if decision_gate["accepted"] else "rejected"
        strategy_message = (
            f"Strategist approved {strategy['position']} {candidate['company_name']} ({candidate['ticker']}) at {candidate['confidence']:.0%} confidence. {price_note}"
            if strategy_decision == "accepted"
            else f"Strategist rejected {strategy['position']} {candidate['company_name']} ({candidate['ticker']}): {' '.join(decision_gate['rejection_reasons'])} {price_note}"
        )
        record_trade_event(
            trade_id, "strategy", "strategist", "completed", strategy_decision,
            strategy_message + decision_note(decision_gate.get("volume_confirmation")) + decision_gate.get("decision_message", ""),
            {**strategy, "stop_loss_price": stop_loss_price, "take_profit_price": take_profit_price},
        )
        trade_result["side"] = strategy["position"]
        trade_result.update({
            "leverage": strategy_leverage,
            "stop_loss_price": stop_loss_price,
            "take_profit_price": take_profit_price,
        })
        if strategy_decision != "accepted":
            conn = get_connection()
            conn.execute("UPDATE trades SET side = ?, status = 'REJECTED_STRATEGY' WHERE id = ?", (strategy["position"], trade_id))
            conn.commit()
            conn.close()
            update_company_analytics(
                ticker=candidate["ticker"],
                company_name=candidate["company_name"],
                sector=candidate["sector"],
                signal=candidate["signal"],
                confidence=candidate["confidence"],
                accepted=False
            )
            record_trade_event(trade_id, "risk", "risk_manager", "skipped", "pending", "Skipped because the strategist rejected this setup.")
            record_trade_event(trade_id, "execution", "execution", "skipped", "pending", "No order submitted after strategy rejection.")
            record_agent_event("risk_manager", "skipped", "risk_check", "Skipped after strategy rejection.", "pending", {})
            record_agent_event("execution", "skipped", "trade_execution", "No order submitted after strategy rejection.", "pending", {})
            trade_result["status"] = "REJECTED_STRATEGY"
            cycle_trades.append(trade_result)
            continue

        trend_review = None
        if trend_review_enabled:
            if ai_researcher is None:
                trend_review = {
                    "status": "unavailable",
                    "reason": "OpenAI API key is not configured for the risk trend review.",
                }
            else:
                market_trends = await fetch_market_trends(candidate["ticker"])
                if not market_trends.get("available"):
                    trend_review = {
                        "status": "unavailable",
                        "reason": market_trends.get("unavailable_reason", "No usable price history was returned."),
                        "market_trends": market_trends,
                    }
                else:
                    try:
                        trend_review = await ai_researcher.review_market_trends(
                            ticker=candidate["ticker"],
                            company_name=candidate["company_name"],
                            proposed_position=strategy["position"],
                            fundamentals=candidate.get("fundamentals", {}),
                            market_trends=market_trends,
                        )
                    except Exception as error:
                        logger.warning(
                            "OpenAI risk trend review failed for %s: %s",
                            candidate["ticker"], type(error).__name__,
                        )
                        trend_review = {
                            "status": "unavailable",
                            "reason": "OpenAI trend review request failed; deterministic risk checks remain active.",
                            "market_trends": market_trends,
                        }

        risk = risk_manager.check_risk(
            pnl=0.0,
            volatility=0.018,
            strategy_signal=strategy,
            trend_review=trend_review,
        )
        record_trade_event(trade_id, "risk", "risk_manager", "completed", risk["decision"], risk["details"], risk)
        trade_result["risk"] = risk
        if risk["decision"] != "accepted":
            conn = get_connection()
            conn.execute("UPDATE trades SET side = ?, status = 'REJECTED_RISK' WHERE id = ?", (strategy["position"], trade_id))
            conn.commit()
            conn.close()
            record_trade_event(trade_id, "execution", "execution", "skipped", "rejected", "Risk manager blocked execution.")
            record_agent_event("execution", "skipped", "trade_execution", "Risk manager blocked execution.", "rejected", {})
            trade_result["status"] = "REJECTED_RISK"
            cycle_trades.append(trade_result)
            continue

        if not bool(execution_rules.get("enabled", True)):
            execution_readiness_error = "Execution agent is disabled by its rule set."
        elif not bool(execution_rules.get("paper_trading_only", True)) and not demo_execution_enabled(settings):
            execution_readiness_error = "Non-eToro live execution is not implemented; trade blocked."
        elif strategy["position"] not in execution_rules.get("allowed_side", ["LONG", "SHORT"]):
            execution_readiness_error = "Execution side is disabled by the current rules."
        else:
            execution_readiness_error = None

        if execution_readiness_error:
            conn = get_connection()
            conn.execute(
                "UPDATE trades SET side = ?, status = 'REJECTED_EXECUTION', notes = ? WHERE id = ?",
                (strategy["position"], execution_readiness_error, trade_id),
            )
            conn.commit()
            conn.close()
            record_trade_event(
                trade_id, "execution", "execution", "completed", "rejected",
                execution_readiness_error, {"paper_only": True, "decision_gate": strategy["decision_gate"]},
            )
            record_agent_event(
                "execution", "completed", "trade_execution", execution_readiness_error,
                "rejected", {"trade_id": trade_id, "symbol": candidate["ticker"]},
            )
            trade_result.update({"status": "REJECTED_EXECUTION", "reason": execution_readiness_error})
            cycle_trades.append(trade_result)
            continue

        market_evidence_priority = calculate_market_evidence_priority(candidate, strategy, risk)
        approved_candidates.append({
            "trade_id": trade_id,
            "candidate": candidate,
            "strategy": strategy,
            "risk": risk,
            "trade_result": trade_result,
            "entry_price": entry_price,
            "stop_loss_price": stop_loss_price,
            "take_profit_price": take_profit_price,
            "price_note": price_note,
            "market_evidence_priority": market_evidence_priority,
        })

    ranked_candidates = sorted(
        approved_candidates,
        key=lambda item: (
            -item["market_evidence_priority"]["score"],
            item["candidate"]["ticker"],
        ),
    )
    max_trades = max(0, int(execution_rules.get("max_trades_per_cycle", 2)))
    opened_count = 0
    for rank, item in enumerate(ranked_candidates, start=1):
        trade_id = item["trade_id"]
        candidate = item["candidate"]
        strategy = item["strategy"]
        trade_result = item["trade_result"]
        selection_score = item["market_evidence_priority"]["score"]
        selection_details = {
            "selection_rank": rank,
            "selection_score": selection_score,
            "market_evidence_priority": item["market_evidence_priority"],
            "execution_limit": max_trades,
            "risk_review": item["risk"].get("trend_review"),
        }

        if opened_count >= max_trades:
            deferred_message = (
                f"Risk-approved but not opened: rank {rank} with direction-neutral score "
                f"{selection_score:.3f}; the cycle limit of {max_trades} trades was reached."
            )
            conn = get_connection()
            conn.execute(
                "UPDATE trades SET side = ?, status = 'DEFERRED_CAPACITY', notes = ? WHERE id = ?",
                (strategy["position"], deferred_message, trade_id),
            )
            conn.commit()
            conn.close()
            record_trade_event(
                trade_id, "execution", "execution", "skipped", "pending",
                deferred_message, selection_details,
            )
            record_agent_event(
                "execution", "skipped", "trade_execution", deferred_message,
                "pending", {"trade_id": trade_id, "symbol": candidate["ticker"], **selection_details},
            )
            trade_result.update({
                "status": "DEFERRED_CAPACITY",
                "selection_rank": rank,
                "selection_score": selection_score,
            })
            cycle_trades.append(trade_result)
            continue

        portfolio = get_portfolio_summary()
        allocation = min(
            float(execution_rules.get("max_trade_value", 2500)),
            portfolio["cash_available"],
            portfolio["starting_capital"] * float(strategist_rules.get("position_limit", 0.35)),
        )
        if allocation <= 0:
            execution_message = "Insufficient available cash for another paper position."
            conn = get_connection()
            conn.execute(
                "UPDATE trades SET side = ?, status = 'REJECTED_EXECUTION', notes = ? WHERE id = ?",
                (strategy["position"], execution_message, trade_id),
            )
            conn.commit()
            conn.close()
            record_trade_event(
                trade_id, "execution", "execution", "completed", "rejected",
                execution_message, selection_details,
            )
            record_agent_event(
                "execution", "completed", "trade_execution", execution_message,
                "rejected", {"trade_id": trade_id, "symbol": candidate["ticker"], **selection_details},
            )
            trade_result.update({
                "status": "REJECTED_EXECUTION",
                "reason": execution_message,
                "selection_rank": rank,
                "selection_score": selection_score,
            })
            cycle_trades.append(trade_result)
            continue

        entry_price = item["entry_price"]
        stop_loss_price = item["stop_loss_price"]
        take_profit_price = item["take_profit_price"]
        broker_order = None
        paper_only = True
        if demo_execution_enabled(settings):
            try:
                broker_order = await submit_broker_order(
                    {
                        "symbol": candidate["ticker"],
                        "side": strategy["position"],
                        "amount": allocation,
                        "leverage": strategy["leverage"],
                        "stop_loss_price": stop_loss_price,
                        "take_profit_price": take_profit_price,
                        "currency": candidate.get("market_quote", {}).get("currency") or candidate.get("fundamentals", {}).get("currency") or "usd",
                    }
                )
                paper_only = False
                execution_message = (
                    f"eToro {broker_order['mode']} order opened with {allocation:.2f} allocated to {candidate['ticker']}."
                )
            except Exception as error:
                execution_message = f"eToro order failed for {candidate['ticker']}: {error}"
                conn = get_connection()
                conn.execute(
                    "UPDATE trades SET side = ?, status = 'REJECTED_EXECUTION', notes = ? WHERE id = ?",
                    (strategy["position"], execution_message, trade_id),
                )
                conn.commit()
                conn.close()
                record_trade_event(
                    trade_id, "execution", "execution", "completed", "rejected",
                    execution_message,
                    {
                        **selection_details,
                        "paper_only": False,
                        **({"broker_api_logs": getattr(error, "api_logs", [])} if getattr(error, "api_logs", None) else {}),
                    },
                )
                record_agent_event(
                    "execution", "completed", "trade_execution", execution_message,
                    "rejected", {"trade_id": trade_id, "symbol": candidate["ticker"], **selection_details},
                )
                trade_result.update({
                    "status": "REJECTED_EXECUTION",
                    "reason": execution_message,
                    "selection_rank": rank,
                    "selection_score": selection_score,
                })
                cycle_trades.append(trade_result)
                continue
        else:
            execution_message = f"Paper position opened with {allocation:.2f} allocated to {candidate['ticker']}."
        conn = get_connection()
        conn.execute(
            "UPDATE trades SET side = ?, leverage = ?, exit_target = ?, status = 'OPEN', allocated_capital = ?, entry_price = ?, current_price = ?, quantity = ?, take_profit_price = ?, stop_loss_price = ?, notes = ? WHERE id = ?",
            (strategy["position"], strategy["leverage"], strategy["exit_target"], allocation, entry_price, entry_price, allocation * strategy["leverage"] / entry_price, take_profit_price, stop_loss_price, execution_message, trade_id),
        )
        conn.commit()
        conn.close()
        update_company_analytics(
            ticker=candidate["ticker"],
            company_name=candidate["company_name"],
            sector=candidate["sector"],
            signal=candidate["signal"],
            confidence=candidate["confidence"],
            accepted=True
        )
        record_trade_event(
            trade_id, "execution", "execution", "completed", "accepted",
            f"{execution_message} Stop loss {stop_loss_price:.4f}; take-profit {take_profit_price:.4f}.",
            {
                "allocated_capital": allocation,
                "paper_only": paper_only,
                "broker_order": broker_order,
                "stop_loss_price": stop_loss_price,
                "take_profit_price": take_profit_price,
                "side": strategy["position"],
                "leverage": strategy["leverage"],
                "research_input": strategy.get("research_input"),
                "news_context": strategy.get("news_context", []),
                "ai_analysis": strategy.get("ai_analysis"),
                **selection_details,
            },
        )
        record_agent_event(
            "execution", "completed", "trade_execution", execution_message,
            "accepted", {"trade_id": trade_id, "symbol": candidate["ticker"], **selection_details},
        )
        trade_result.update({
            "status": "OPEN",
            "allocated_capital": allocation,
            "selection_rank": rank,
            "selection_score": selection_score,
            "broker_order": broker_order,
        })
        cycle_trades.append(trade_result)
        opened_count += 1

    record_agent_event(
        "execution", "completed", "cycle_trade_selection",
        f"Opened {opened_count} of {len(approved_candidates)} risk-approved candidates; limit {max_trades}.",
        "accepted" if opened_count else "rejected",
        {
            "approved_candidate_count": len(approved_candidates),
            "opened_count": opened_count,
            "max_trades_per_cycle": max_trades,
            "ranking_method": approved_candidates[0]["market_evidence_priority"]["method"] if approved_candidates else "No candidates passed all gates.",
        },
    )

    return {
        "market_data": market_data,
        "trades": cycle_trades,
        "agent_summary": get_agent_summary(),
        "ai_research_enabled": ai_enabled,
        "research_candidate_count": len(candidates),
        "risk_approved_candidate_count": len(approved_candidates),
        "max_trades_per_cycle": max_trades,
    }


async def maintenance_loop() -> None:
    last_cleanup = float("-inf")
    while True:
        try:
            if time.monotonic()-last_cleanup >= 3600:
                async with workflow_store.lease(get_connection, "analysis_cleanup"):
                    cleanup_stale_analysis()
                last_cleanup = time.monotonic()
            if demo_execution_enabled(IntegrationSettings.from_environment()):
                await manage_etoro_demo_positions()
        except workflow_store.AccountBusy:
            logger.info("Account maintenance will retry after the current operation.")
        except Exception:
            logger.exception("Maintenance failed; retrying next minute")
        # Wake locally every minute so configuration changes and weekday transitions
        # do not wait out a fifteen-minute sleep; external work has its own due time.
        elapsed=0
        while elapsed<position_maintenance_interval():
            await asyncio.sleep(60)
            elapsed+=60




@permission('admin')
def get_storage_backup_status():
    from s3_backup import BackupSettings,read_status
    settings=BackupSettings.from_environment()
    result={'configuration':settings.public(),'status':read_status(settings)}
    conn=get_connection()
    try:result['restore']={r['key']:r['value'] for r in conn.execute("SELECT key,value FROM app_settings WHERE key IN ('backup_restored_at','backup_restored_from')")}
    finally:conn.close()
    return result


@permission('admin')
def backup_database_now():
    from s3_backup import BackupSettings,S3SQLiteBackup
    settings=BackupSettings.from_environment()
    if not settings.enabled:raise ValueError('S3 backups are disabled in environment configuration.')
    backup=S3SQLiteBackup(settings)
    uploaded=backup.create_snapshot()
    return {'uploaded':uploaded,'verified':backup.verify_latest()}


@permission('admin')
def verify_database_backup():
    from s3_backup import BackupSettings,S3SQLiteBackup
    settings=BackupSettings.from_environment()
    if not settings.enabled:raise ValueError('S3 backups are disabled in environment configuration.')
    return S3SQLiteBackup(settings).verify_latest()

@permission('viewer')
def get_managed_positions():
    conn=get_connection()
    try:
        return [dict(r) for r in conn.execute("""SELECT t.id,t.symbol,t.side,t.status,t.broker_position_id,
            t.stop_loss_price,t.take_profit_price,t.reconciliation_status,t.stop_state,
            pm.architecture_version,pm.origin,pm.adopted_at,
            pt.entry_atr AS trailing_entry_atr,pt.best_price AS trailing_best_price,
            datetime(pt.checked_at,'unixepoch') AS trailing_checked_at_utc,
            json_extract(pt.evidence,'$.tier') AS trailing_tier,
            json_extract(pt.evidence,'$.retreat_atr') AS trailing_retreat_atr,
            json_extract(pt.evidence,'$.trigger_price') AS trailing_trigger_price
            FROM position_management pm JOIN trades t ON t.id=pm.trade_id
            LEFT JOIN price_trailing pt ON pt.trade_id=t.id
            WHERE t.status IN ('OPEN','EXIT_PENDING','RECONCILIATION_REQUIRED','SUBMITTED_PENDING_RECONCILIATION')
            ORDER BY t.id DESC""")]
    finally:conn.close()


@permission('viewer')
def get_configuration_audits(limit=20):
    conn=get_connection()
    try:return [{**dict(r),'evidence':json.loads(r['evidence'])} for r in conn.execute('SELECT * FROM configuration_audits ORDER BY id DESC LIMIT ?',(limit,))]
    finally:conn.close()


@permission('viewer')
def get_historical_path_analyses(limit=50):
    conn=get_connection()
    try:return [{**dict(r),'details':json.loads(r['details'])} for r in conn.execute("""SELECT e.*,t.symbol FROM trade_events e JOIN trades t ON t.id=e.trade_id
        WHERE e.stage='validation' AND json_extract(e.details,'$.validation_type')='historical_trade_outcome'
        ORDER BY e.id DESC LIMIT ?""",(limit,))]
    finally:conn.close()


@permission('viewer')
def get_closed_trade_report(period='last_week'):
    from datetime import timedelta
    now=datetime.now(timezone.utc).astimezone(outcome_notifications.TZ)
    today=now.replace(hour=0,minute=0,second=0,microsecond=0)
    monday=today-timedelta(days=today.weekday())
    if period=='last_week':start,end=monday-timedelta(days=7),monday
    elif period=='this_week':start,end=monday,now
    elif period=='last_30_days':start,end=today-timedelta(days=29),now
    elif period=='all_history':start,end=None,None
    else:raise ValueError('Unknown report period.')
    conn=get_connection()
    try:return outcome_notifications.report(conn,start.astimezone(timezone.utc) if start else None,end.astimezone(timezone.utc) if end else None)
    finally:conn.close()


@permission('operator')
def get_outcome_notification_status():
    conn=get_connection()
    try:
        return dict(preferences=outcome_notifications.preferences(conn),
            deliveries=[dict(r) for r in conn.execute("""SELECT d.id,e.kind,e.event_key,d.recipient,d.state,d.attempts,d.last_error,d.accepted_at
                FROM outcome_notification_deliveries d JOIN outcome_notification_events e ON e.event_key=d.event_key
                ORDER BY d.id DESC LIMIT 100""")],
            weekly_reports=[{**dict(r),'payload':json.loads(r['payload'])} for r in conn.execute("SELECT event_key,created_at,payload FROM outcome_notification_events WHERE kind='weekly' ORDER BY created_at DESC LIMIT 12")])
    finally:conn.close()


@permission('operator')
def set_outcome_notification_preferences(closure_enabled,weekly_enabled):
    if not isinstance(closure_enabled,bool) or not isinstance(weekly_enabled,bool):raise ValueError('Expected boolean preferences.')
    conn=get_connection()
    try:
        conn.executemany("INSERT INTO app_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            [('closure_email_enabled',str(closure_enabled).lower()),('weekly_closed_report_enabled',str(weekly_enabled).lower())])
        conn.commit()
    finally:conn.close()


@permission('operator')
def retry_failed_outcome_notification(delivery_id):
    conn=get_connection()
    try:
        changed=conn.execute("UPDATE outcome_notification_deliveries SET state='PENDING',attempts=0,next_attempt_at=0,last_error=NULL WHERE id=? AND state='FAILED'",(int(delivery_id),)).rowcount
        if not changed:raise ValueError('Only definitively failed deliveries can be retried. Uncertain sends require investigation.')
        conn.commit()
    finally:conn.close()


@permission('viewer')
def get_performance_reviews(limit=30):
    conn=get_connection()
    try:return performance_analysis.list_reviews(conn,limit)
    finally:conn.close()


class PerformanceAnalystAgent(performance_analysis.PerformanceAnalystAgent):
    def run_due(self,now=None):
        access.require_profile('operator')
        return super().run_due(now)

    async def analyze_historical_path(self,trade_id,max_days=14):
        access.require_profile('operator')
        return await _analyze_historical_trade_path(trade_id,max_days)

    def queue_weekly_outcome_report(self,now=None):
        access.require_profile('operator')
        if not get_agent_rules()['performance_analyst'].get('enabled',True):return False
        conn=get_connection()
        try:
            queued=outcome_notifications.queue_weekly(conn,now,require_fresh_history=True)
            conn.commit()
            return queued
        finally:conn.close()

    def __init__(self):
        super().__init__(get_connection,get_agent_rules()['performance_analyst'])


async def performance_review_loop():
    while True:
        try:
            async with workflow_store.lease(get_connection,'performance_reviews'):
                for report in PerformanceAnalystAgent().run_due():
                    record_agent_event('performance_analyst','completed',report['cadence']+'_review',
                        f"Advisory review saved: {report['summary']['closed_positions']} confirmed closures; no rules or orders changed.",
                        'observed',report)
                if get_agent_rules()['performance_analyst'].get('enabled',True):
                    async with workflow_store.lease(get_connection,account_lease_name(IntegrationSettings.from_environment())):
                        PerformanceAnalystAgent().queue_weekly_outcome_report()
        except workflow_store.AccountBusy:
            pass
        except Exception:
            logger.exception('Performance review failed; retrying in fifteen minutes')
        await asyncio.sleep(900)

async def outcome_notification_loop():
    """Notification delivery is independent of broker maintenance and its lease."""
    while True:
        try:
            await asyncio.to_thread(outcome_notifications.process_outbox,get_connection)
        except Exception as error:
            logger.warning("Outcome email service will retry: %s",type(error).__name__)
        await asyncio.sleep(60)


async def heartbeat_loop() -> None:
    while True:
        conn = get_connection()
        try:
            conn.execute("INSERT INTO app_settings(key,value) VALUES ('worker_heartbeat',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (datetime.now(timezone.utc).isoformat(),))
            conn.commit()
        finally:
            conn.close()
        await asyncio.sleep(10)


async def main() -> None:
    ensure_db()
    settings = IntegrationSettings.from_environment()
    maintenance = asyncio.create_task(maintenance_loop())
    analyst = asyncio.create_task(performance_review_loop())
    heartbeat = asyncio.create_task(heartbeat_loop())
    notifications = asyncio.create_task(outcome_notification_loop())
    import sys
    import telegram_bot
    telegram = asyncio.create_task(telegram_bot.run(sys.modules[__name__]))
    try:
        while True:
            if heartbeat.done() or maintenance.done() or analyst.done() or notifications.done() or telegram.done():
                raise RuntimeError("A required worker task exited; supervisor must restart the worker.")
            now = time.monotonic()
            if claim_due_news_fetch(settings.news_interval_seconds):
                try:
                    await run_hourly_news_fetch()
                except Exception:
                    logger.exception("Scheduled news fetch failed")
            if claim_due_research_cycle():
                logger.info("Scheduled research cycle starting")
                try:
                    await run_trading_cycle()
                except Exception:
                    logger.exception("Scheduled research cycle failed")
            await asyncio.sleep(min(10, settings.news_interval_seconds))
    finally:
        analyst.cancel()
        maintenance.cancel()
        heartbeat.cancel()
        notifications.cancel()
        telegram.cancel()
        await asyncio.gather(maintenance, heartbeat, analyst, notifications, telegram, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
