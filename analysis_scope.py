"""Explicit analytics exclusions. Broker history and saved source evidence remain intact."""
import copy
import json

SETTING='analysis_exclusions'

def position_id(value):
    return str(value or '').removesuffix('.0')

def exclusions(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'").fetchone():return []
    row=conn.execute('SELECT value FROM app_settings WHERE key=?',(SETTING,)).fetchone()
    if not row:return []
    values=json.loads(row[0])
    if not isinstance(values,list) or any(not isinstance(x,dict) or not position_id(x.get('position_id')) for x in values):
        raise ValueError('Invalid analysis exclusions; statistics were not calculated.')
    return values

def excluded(row, scope):
    pid=position_id(row.get('broker_position_id') or row.get('position_id'))
    tid=str(row.get('trade_id') or row.get('id') or '')
    return any(pid and pid==position_id(x['position_id']) or tid and tid==str(x.get('trade_id','')) for x in scope)

def ledger(conn, columns='*', scope=None):
    scope=exclusions(conn) if scope is None else scope
    return [dict(r) for r in conn.execute('SELECT '+columns+' FROM broker_closed_positions')
            if not excluded(dict(r),scope)]

def metadata(scope):
    return {'excluded_positions':[{'trade_id':x.get('trade_id'),'position_id':position_id(x['position_id'])} for x in scope],
            'excluded_position_count':len(scope),
            'basis':'Current analysis exclusions; original broker ledger, account equity and saved review evidence are retained.'}

def adjust_review(conn, review, scope=None):
    scope=exclusions(conn) if scope is None else scope
    if not scope:return review
    from performance_analysis import statistics,stamp,number
    result=copy.deepcopy(review);e=result['evidence']
    old=e.get('outcomes',[]);outcomes=[o for o in old if not excluded(o,scope)]
    if len(outcomes)!=len(old):
        e['outcomes']=outcomes;e['summary']=statistics(outcomes)
        e['groups']={field:{key:statistics([o for o in outcomes if o.get(field)==key])
            for key in sorted({o.get(field,'Unknown') for o in outcomes})}
            for field in ('side','symbol','policy_cohort')}
        summary=e['summary'];minimum=e.get('minimum_sample',20)
        recommendation=(f"Only {summary['closed_positions']} broker-confirmed net outcomes in this period after analysis exclusions; fewer than the {minimum}-position review threshold. Continue observation; no strategy adjustment is justified by this sample alone."
            if summary['closed_positions']<minimum else
            'Adjusted realized outcome is negative; investigate loss concentration before changing rules.' if summary['net_profit']<0 else
            'Adjusted realized outcome is positive; validate later periods before increasing exposure.')
        e['recommendations']=[recommendation,*e.get('recommendations',[])[1:]]
    end=stamp(result.get('window_end'))
    if end is not None and 'cumulative_summary' in e:
        cumulative=[]
        for row in ledger(conn,scope=scope):
            closed=stamp(row.get('closed_at'));net=number(row.get('net_profit'))
            if closed is not None and closed<end and net is not None:
                cumulative.append({'net_profit':net,'reported_fees':number(row.get('fees'))})
        e['cumulative_summary']=statistics(cumulative)
    e['analytics_scope']=metadata(scope)
    note='Statistics reflect current analysis exclusions. Cumulative statistics use the current verified ledger through the original window end; other saved evidence retains its original generation-time basis.'
    e['limitations']=[x for x in e.get('limitations',[]) if x!=note]+[note]
    return result
