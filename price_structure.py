"""Daily swing zones, weekly/monthly boundaries, and target selection."""
import math
import pandas as pd


def entry_structure_room(side, entry, atr, structure, minimum_atr=.75):
    """Summarize opposing structure across horizons; proximity is evidence, not a veto."""
    evidence = {"available": False, "side": side, "minimum_room_atr": minimum_atr,
                "qualified": True, "blocking": False,
                "reason": "Confirmed opposing structure unavailable."}
    try:
        sign = 1 if side == "LONG" else -1
        key = "resistance" if side == "LONG" else "support"
        if not math.isfinite(float(atr)) or float(atr) <= 0:
            return evidence
        entry, atr = float(entry), float(atr)
        edge = lambda z: float(z["low"] if sign == 1 else z["high"])
        as_of = pd.Timestamp((structure or {}).get("as_of")) if (structure or {}).get("as_of") else None
        horizons = {}
        eligible = []
        for zone in (structure or {}).get(key, []):
            timeframe = str(zone.get("timeframe") or "daily").lower()
            if timeframe not in {"daily", "weekly", "monthly"}:
                continue
            if timeframe == "daily" and zone.get("kind") not in (None, "confirmed_swing_zone"):
                continue
            level = edge(zone)
            signed_distance = sign * (level - entry)
            if signed_distance < 0:
                continue
            observed = zone.get("last_confirmed_at") or zone.get("source_through")
            age_days = None
            if observed and as_of is not None:
                stamp = pd.Timestamp(observed)
                if stamp.tzinfo and as_of.tzinfo:
                    stamp = stamp.tz_convert(as_of.tz)
                elif stamp.tzinfo:
                    stamp = stamp.tz_localize(None)
                elif as_of.tzinfo:
                    as_of = as_of.tz_localize(None)
                age_days = max(0.0, (as_of - stamp).total_seconds() / 86400)
            item = {"zone": zone, "level": level, "distance": signed_distance,
                    "room_atr": signed_distance / atr, "age_days": age_days}
            eligible.append((timeframe, item))
        for timeframe in ("daily", "weekly", "monthly"):
            candidates = [item for tf, item in eligible if tf == timeframe]
            if candidates:
                horizons[timeframe] = min(candidates, key=lambda item: item["distance"])
        if not horizons:
            return evidence
        nearest = min((item for item in horizons.values()), key=lambda item: item["distance"])
        recent_daily = [item for tf, item in eligible
                        if tf == "daily" and item["age_days"] is not None and item["age_days"] <= 35]
        recent = min(recent_daily, key=lambda item: item["distance"]) if recent_daily else None
        return {"available": True, "side": side, "boundary": key, "entry": entry,
                "distance": nearest["distance"], "room_atr": nearest["room_atr"],
                "zone": nearest["zone"], "nearest_by_timeframe": horizons,
                "recent_daily_within_35_days": recent, "eligible_zone_count": len(eligible),
                "minimum_room_atr": float(minimum_atr), "qualified": True,
                "blocking": False, "reason": "Multi-horizon structure retained for Risk Manager target and payoff assessment."}
    except (KeyError, TypeError, ValueError, OverflowError, pd.errors.OutOfBoundsDatetime):
        return evidence


def daily_structure(bars):
    """Use at most 120 completed bars; pivots need two bars on either side.

    A zone requires two independent pivots, separated by at least five bars.
    Yahoo adjusted prices match the existing ATR price basis.
    """
    if bars is None or len(bars) < 20:
        return {"available": False, "reason": "Fewer than 20 completed daily bars."}
    frame = bars.tail(120)
    atr = float(frame.iloc[-1]["atr14"])
    if not math.isfinite(atr) or atr <= 0:
        return {"available": False, "reason": "Invalid daily ATR."}
    zones = {}
    for kind, column in (("resistance", "High"), ("support", "Low")):
        values = [float(v) for v in frame[column]]
        clusters = []
        for i in range(2, len(values)-2):
            window = values[i-2:i+3]
            value = values[i]
            if not math.isfinite(value) or value <= 0:
                continue
            if max(window) == min(window) or value != (max(window) if kind == "resistance" else min(window)):
                continue
            cluster = next((c for c in clusters if abs(value-c["center"]) <= .25*atr), None)
            if cluster is None:
                clusters.append({"center": value, "values": [value], "indices": [i]})
            elif i-cluster["indices"][-1] >= 5:
                cluster["values"].append(value)
                cluster["indices"].append(i)
                cluster["center"] = sum(cluster["values"])/len(cluster["values"])
        zones[kind] = [{"low": min(c["values"]), "high": max(c["values"]),
                        "touches": len(c["values"]),
                        "last_confirmed_at": frame.index[c["indices"][-1]+2].isoformat()}
                       for c in clusters if len(c["values"]) >= 2]
    return {"available": True, "method": "daily_swings_v1", "lookback_bars": len(frame),
            "pivot_confirmation_bars": 2, "cluster_atr": .25,
            "as_of": frame.index[-1].isoformat(), **zones}


def structure_target(side, entry, baseline, atr, structure, *, mode="nearest", range_months=1, range_weeks=4,
                     include_recent_daily=False):
    """Cap at the near edge of the nearest opposing zone, buffered by .1 ATR.

    A zone containing entry blocks a new entry rather than being skipped.
    Reward/risk and cost validation belong to the caller.
    """
    if mode not in {'nearest', 'range_boundary'}:
        raise ValueError('Unknown structure target mode.')
    if mode == 'range_boundary':
        return range_boundary_target(side, entry, baseline, atr, structure, range_months, range_weeks,
                                     include_recent_daily=include_recent_daily)
    sign = 1 if side == "LONG" else -1
    evidence = {"baseline_target": baseline, "selected_target": baseline,
                "adjusted": False, "mode": "nearest", "structure": structure or {"available": False}}
    if not structure or not structure.get("available"):
        return baseline, evidence
    zones = structure.get("resistance" if side == "LONG" else "support", [])
    candidates = [z for z in zones if (z["high"] >= entry if sign == 1 else z["low"] <= entry)]
    if not candidates:
        return baseline, evidence
    zone = min(candidates, key=lambda z: sign*((z["low"] if sign == 1 else z["high"])-entry))
    capped = (zone["low"] if sign == 1 else zone["high"]) - sign*.1*atr
    if sign*(capped-baseline) < 0:
        evidence.update(selected_target=capped, adjusted=True, zone=zone, buffer_atr=.1)
        return capped, evidence
    return baseline, evidence


def range_boundary_target(side, entry, baseline, atr, structure, months=1, weeks=4, *, include_recent_daily=False):
    """Use the outer recent monthly boundary; nearer levels remain obstacles.

    Current month + N preceding calendar months, using completed bars only.
    Weekly fallback spans W calendar weeks through as_of. Old multi-year highs
    never become the target merely because they appear in the input history.
    The ATR baseline is never extended. Missing range metadata falls back to the
    original nearest-level rule, with an explicit reason.
    """
    sign = 1 if side == 'LONG' else -1
    key = 'resistance' if side == 'LONG' else 'support'
    nearest, evidence = structure_target(side, entry, baseline, atr, structure)
    evidence.update(mode='range_boundary', requested_mode='range_boundary',
        range_months=months, range_weeks=weeks, nearest_rule_target=nearest)
    if not structure or not structure.get('available'):
        evidence['fallback_reason']='Structure unavailable; ATR baseline retained.'
        return baseline, evidence
    try:
        as_of = pd.Timestamp(structure['as_of'])
        if as_of.tzinfo:
            as_of = as_of.tz_localize(None)
        monthly_cutoff = (as_of.to_period('M')-int(months)).start_time
        weekly_cutoff = as_of-pd.Timedelta(weeks=int(weeks))
    except (KeyError, ValueError, TypeError):
        evidence.update(mode='nearest', fallback_reason='Range dates unavailable; nearest-level fallback.')
        return nearest, evidence
    zones = structure.get(key, [])
    def recent(timeframe, cutoff):
        selected=[]
        for zone in zones:
            if zone.get('timeframe')!=timeframe or not zone.get('source_through'):
                continue
            observed=pd.Timestamp(zone['source_through'])
            if observed.tzinfo:
                observed=observed.tz_localize(None)
            if cutoff <= observed <= as_of:
                selected.append(zone)
        return selected
    monthly = recent('monthly', monthly_cutoff)
    weekly = recent('weekly', weekly_cutoff)
    candidates = monthly or weekly
    if not candidates:
        evidence.update(mode='nearest', fallback_reason='No recent monthly/weekly range; nearest-level fallback.')
        return nearest, evidence
    edge = lambda z: float(z['low'] if sign==1 else z['high'])
    boundary = max(candidates, key=lambda z:sign*edge(z))
    capped = edge(boundary)-sign*.1*atr
    target = baseline if sign*(baseline-capped)<=0 else capped
    range_target = target
    recent_daily_zone = None
    if include_recent_daily:
        recent_daily = []
        for zone in zones:
            if zone.get('timeframe') != 'daily' or zone.get('kind') not in (None, 'confirmed_swing_zone'):
                continue
            observed = zone.get('last_confirmed_at')
            if not observed:
                continue
            stamp = pd.Timestamp(observed)
            reference = as_of
            if stamp.tzinfo and reference.tzinfo:
                stamp = stamp.tz_convert(reference.tz)
            elif stamp.tzinfo:
                stamp = stamp.tz_localize(None)
            elif reference.tzinfo:
                reference = reference.tz_localize(None)
            age_days = (reference-stamp).total_seconds()/86400
            if not 0 <= age_days <= 35:
                continue
            level = float(zone['low'] if sign == 1 else zone['high'])
            distance = sign*(level-entry)
            if distance >= 0 and sign*(level-entry) < sign*(target-entry):
                recent_daily.append((distance, zone, level, age_days))
        if recent_daily:
            _, recent_daily_zone, level, age_days = min(recent_daily, key=lambda item:item[0])
            recent_cap = level-sign*.1*atr
            target = recent_cap
            evidence['recent_daily_age_days'] = age_days
            if sign*(recent_cap-entry) <= 0:
                evidence.update(entry_blocked=True,
                    entry_block_reason='Recent confirmed daily structure leaves no valid target clearance after the ATR buffer.')
    obstacles=[z for z in zones if sign*(edge(z)-entry)>=0 and sign*(target-edge(z))>0]
    # A boundary behind entry intentionally fails normal directional/net gates;
    # the policy does not silently authorize a new monthly breakout.
    evidence.update(selected_target=target, adjusted=target!=baseline, zone=boundary,
        boundary_timeframe='monthly' if monthly else 'weekly', buffer_atr=.1,
        crossed_obstacles=obstacles, requires_nearby_breakout=bool(obstacles),
        range_boundary_target=range_target,
        selected_target_source='recent_confirmed_daily_swing' if recent_daily_zone else 'recent_range_boundary',
        recent_daily_zone=recent_daily_zone,
        breakout_assumption='Existing directional strategy approval; closer levels may fail to break.',
        formula='ATR target capped at the outer recent monthly range (weekly fallback); nearer levels recorded as obstacles.')
    if sign*(edge(boundary)-entry)<=0:
        direction='above' if side=='LONG' else 'below'
        level='resistance' if side=='LONG' else 'support'
        evidence.update(entry_blocked=True,entry_block_reason=f'Not executed: price already {direction} the configured {evidence["boundary_timeframe"]} {level} range; breakout confirmation required.')
    return target, evidence


def multi_timeframe_structure(bars):
    """Daily confirmed zones plus observed weekly/monthly range boundaries.

    Period highs/lows are potential barriers, not confirmed swing zones. The
    current period uses only completed daily bars and is explicitly labelled
    evolving. Never treat a future resampling label as an observation date.
    """
    daily = daily_structure(bars)
    if not daily.get("available"):
        return daily
    result = {**daily, "method": "daily_weekly_monthly_v2",
              "resistance": [{**z, "timeframe": "daily", "kind": "confirmed_swing_zone"}
                             for z in daily["resistance"]],
              "support": [{**z, "timeframe": "daily", "kind": "confirmed_swing_zone"}
                          for z in daily["support"]]}
    as_of = pd.Timestamp(bars.index[-1])
    # The entry rules use the current/preceding monthly range and a four-week
    # fallback. Older extrema bloated every persisted decision without changing
    # the selected boundary.
    for timeframe, frequency, limit in (("weekly", "W-FRI", 6), ("monthly", "ME", 3)):
        for end, group in list(bars.resample(frequency))[-limit:]:
            if group.empty:
                continue
            # Current period is evolving unless its final calendar day is in
            # the supplied completed daily bars (conservative on holidays).
            complete = end.date() <= as_of.date()
            for kind, column, aggregate in (("resistance", "High", max), ("support", "Low", min)):
                value = float(aggregate(group[column]))
                if not math.isfinite(value) or value <= 0:
                    continue
                result[kind].append({"low": value, "high": value,
                                     "timeframe": timeframe, "kind": "period_extreme",
                                     "period_complete": complete,
                                     "period_end": end.isoformat(),
                                     "source_through": group.index[-1].isoformat(),
                                     "daily_bars": len(group)})
    result["timeframes"] = ["daily", "weekly", "monthly"]
    return result
