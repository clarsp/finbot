"""Auditable headline ranking and bounded reuse of unchanged research."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone

VERSION = "relevance_v1"
RESEARCH_PROMPT_VERSION = "news_market_horizon_v3"
RESEARCH_TTL_SECONDS = 6 * 3600
NEUTRAL_TTL_SECONDS = 2 * 3600

# These symbols are ordinary words or common abbreviations. A bare symbol
# match (e.g. "cost cuts" for COST) is too weak to establish company relevance.
AMBIGUOUS_TICKERS = {"COST", "ALL", "ON", "CAT", "GPS", "KEY", "LOVE", "LOW", "POOL", "RACE", "RUN", "SO", "TAP", "ULTA", "USB", "NOW"}


def select_headlines(ticker, company_name, articles, limit=8):
    """Rank textual relevance above provider association; keep uncertain evidence.

    This selects inputs, not a trading verdict. The Researcher still establishes
    relevance and direction. Unknown timestamps and indirect stories are retained.
    """
    from market_instruments import SP500
    name = re.sub(r"\b(incorporated|corporation|company|limited|holdings|inc|corp|ltd|plc)\b\.?", "", company_name, flags=re.I).strip(" ,.")
    aliases = [name] if len(name) >= 3 else []
    aliases += {"AMZN": ["Amazon"], "GOOG": ["Google", "Alphabet"],
                "GOOGL": ["Google", "Alphabet"], "META": ["Meta", "Facebook"],
                "MA": ["Mastercard"], "FCEL": ["FuelCell"]}.get(ticker.upper(), [])
    symbol = str(ticker).upper()
    ticker_pattern = re.compile(r"(?:\$" + re.escape(symbol) + r"\b|\(" + re.escape(symbol) + r"\)|\b" + re.escape(symbol) + r"\.(?:US|NYSE|NASDAQ)\b)", re.I)
    company_pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(x) for x in aliases) + r")(?!\w)", re.I) if aliases else None
    index_pattern = re.compile(r"S\s*&\s*P\s*500|S&P500|Federal Reserve|\bFed\b|inflation|nonfarm|payrolls|Treasury yields|US stocks|U\.S\. stocks", re.I)
    seen = set()
    ranked = []
    for article in articles:
        title = str(article.get("title") or "")
        summary = str(article.get("summary") or "")
        # Syndicated copies with the same title should not consume multiple slots.
        identity = re.sub(r"\W+", " ", title).strip().casefold() or str(article.get("url") or article.get("article_key"))
        if identity in seen:
            continue
        seen.add(identity)
        if symbol in SP500:
            score = 3 if index_pattern.search(title) else 2 if index_pattern.search(summary) else 0
        else:
            direct_title = bool((company_pattern and company_pattern.search(title)) or ticker_pattern.search(title))
            direct_summary = bool((company_pattern and company_pattern.search(summary)) or ticker_pattern.search(summary))
            # Bare ticker tokens remain usable for non-ambiguous symbols only.
            if symbol not in AMBIGUOUS_TICKERS:
                bare = re.compile(r"(?<!\w)" + re.escape(symbol) + r"(?!\w)", re.I)
                direct_title = direct_title or bool(bare.search(title))
                direct_summary = direct_summary or bool(bare.search(summary))
            score = 3 if direct_title else 2 if direct_summary else 0
        try:
            stamp = datetime.fromisoformat(str(article.get("published_at") or "").replace("Z", "+00:00"))
            stamp = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp
            timestamp = stamp.timestamp()
        except ValueError:
            timestamp = 0
        ranked.append((score, timestamp, {**article, "selection_relevance": "direct_text_match" if score else "provider_association_only"}))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    selected = [item[2] for item in ranked[:limit]]
    return selected, {"version": VERSION, "collected": len(articles), "unique": len(ranked),
                      "selected": len(selected), "direct_text_matches": sum(score > 0 for score, _, _ in ranked[:limit]),
                      "method": "instrument text relevance, then publication recency; duplicate titles removed"}


def neutral_fingerprint(subject, model):
    """Legacy exact substantive fingerprint, including market observations."""
    clocks = {"fetched_at", "retrieved_at", "observed_at", "last_updated", "last_updated_at", "quote_observed_at",
              "etoro_quote_timestamp", "local_timestamp", "session_progress", "minutes_from_open", "minutes_to_close"}
    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items() if k not in clocks}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value
    payload = {"version": VERSION, "research_prompt_version": RESEARCH_PROMPT_VERSION, "model": model, "subject": clean(subject)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def research_fingerprint(subject, model):
    """Stable news/fundamental identity; live market data is rechecked later."""
    stable={k:v for k,v in subject.items() if k!='market_context'}
    return neutral_fingerprint(stable,model)


def cached_research(conn, ticker, fingerprint, now=None):
    now = time.time() if now is None else now
    row = conn.execute("SELECT fingerprint, result_json, analyzed_at, reuse_count FROM neutral_research_cache WHERE symbol=?", (ticker,)).fetchone()
    if row is None or row[0] != fingerprint:
        return None
    saved=json.loads(row[1]);ttl=NEUTRAL_TTL_SECONDS if saved.get('signal')=='neutral' else RESEARCH_TTL_SECONDS
    if not 0 <= now-row[2] < ttl:return None
    conn.execute("UPDATE neutral_research_cache SET reuse_count=reuse_count+1 WHERE symbol=?", (ticker,))
    conn.commit()
    result=saved;encoded=json.dumps({k:v for k,v in result.items() if k not in {'research_reuse','neutral_reuse'}},sort_keys=True,separators=(',',':')).encode()
    evidence_hash=hashlib.sha256(encoded).hexdigest()
    reuse={"fingerprint":fingerprint,"evidence_hash":evidence_hash,"analyzed_at":row[2],"reuse_count":row[3]+1,
        "expires_at":row[2]+ttl,"stable_inputs":"selected headlines + fundamentals + model + prompt version",
        "fresh_downstream":"quote, intraday data, strategy, risk and broker eligibility"}
    result={**result,"research_reuse":reuse}
    if result.get('signal')=='neutral':result['neutral_reuse']=reuse
    return result


def remember_research(conn, ticker, fingerprint, result, now=None):
    if result.get("status") != "available":return
    stamp=time.time() if now is None else now
    conn.execute("DELETE FROM neutral_research_cache WHERE analyzed_at < ?", (stamp-RESEARCH_TTL_SECONDS,))
    saved={k:v for k,v in result.items() if k not in {'research_reuse','neutral_reuse'}}
    payload=json.dumps(saved,sort_keys=True,separators=(',',':'))
    evidence_hash=hashlib.sha256(payload.encode()).hexdigest()
    conn.execute("CREATE TABLE IF NOT EXISTS evidence_blobs (sha256 TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, payload TEXT NOT NULL)")
    conn.execute("INSERT OR IGNORE INTO evidence_blobs(sha256,kind,payload) VALUES (?,'research',?)",(evidence_hash,payload))
    conn.execute("INSERT OR REPLACE INTO neutral_research_cache VALUES (?,?,?,?,0)",
                 (ticker,fingerprint,json.dumps(saved),stamp))
    conn.commit()


def cached_neutral(conn, ticker, fingerprint, now=None):
    result=cached_research(conn,ticker,fingerprint,now)
    return result if result and result.get('signal')=='neutral' else None


def remember_neutral(conn, ticker, fingerprint, result, now=None):
    if result.get('signal')=='neutral':remember_research(conn,ticker,fingerprint,result,now)
    else:
        conn.execute("DELETE FROM neutral_research_cache WHERE symbol=?",(ticker,));conn.commit()
