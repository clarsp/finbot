"""Refresh projected review partitions, reusing unrelated reporting history.

Run inside the active container. Uses the standard signed reporting importer and
export lock; never starts a trading worker or edits broker/account evidence.
"""
import json,sqlite3,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import analysis_scope
import performance_analysis
import reporting_export
import reporting_partitions
from s3_backup import BackupSettings

def replace_reviews(snapshot,previous,rebuild,conn):
    if not previous or previous.get('schema_version')!=2:
        raise ValueError('A previous partitioned manifest is required; full history was not replaced.')
    scope=analysis_scope.exclusions(conn)
    if not scope:raise ValueError('No analysis exclusions are registered.')
    from reporting_partitions import full_clean
    reviews=performance_analysis.list_reviews(conn,100000)
    if not reviews:raise ValueError('No source reviews are available; existing partitions were retained.')
    snapshot={**snapshot,'performance_reviews':[full_clean({**r,'created_at':reporting_export.timestamp(r.get('created_at'))}) for r in reviews]}
    rebuilt=set(rebuild or ())
    rebuilt.update(('performance_reviews',part['period']) for part in previous.get('parts',[]) if part.get('kind')=='performance_reviews')
    rebuilt.update(('performance_reviews',r['created_at'][:10]) for r in snapshot['performance_reviews'])
    return snapshot,rebuilt

def refresh():
    settings=BackupSettings.from_environment();original=reporting_partitions.publish_partitioned
    def publish(snapshot,client,bucket,prefix,notify,*,previous_manifest=None,rebuild_periods=None):
        conn=sqlite3.connect('file:'+str(settings.database_path)+'?mode=ro',uri=True);conn.row_factory=sqlite3.Row
        try:snapshot,rebuilt=replace_reviews(snapshot,previous_manifest,rebuild_periods,conn)
        finally:conn.close()
        return original(snapshot,client,bucket,prefix,notify,previous_manifest=previous_manifest,rebuild_periods=rebuilt)
    reporting_partitions.publish_partitioned=publish
    try:return reporting_export.publish_and_notify(settings)
    finally:reporting_partitions.publish_partitioned=original

if __name__=='__main__':print(json.dumps(refresh()),flush=True)
