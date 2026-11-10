"""Derived query/coverage contracts; reads old journals without migrating them."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3


def coverage_state(coverage: dict, *, now: datetime, authorized=False, deadline=None) -> dict:
    result = deepcopy(coverage)
    rows = result.get('windows', [])
    expired = deadline is not None and now >= deadline
    scopes = {}
    for row in rows:
        terminal = bool(row.get('query_complete'))
        if 'query_complete' not in row:
            # Old COMPLETE meant a successful terminal page, never exhaustive coverage.
            terminal = row.get('status') == 'COMPLETE'
        if terminal:
            query = 'QUERY_COMPLETE'
        elif row.get('status') in {'UNSUPPORTED', 'BLOCKED'}:
            query = 'BLOCKED'
        elif row.get('status') == 'RETRYABLE_ERROR':
            query = 'FAILED'
        elif expired:
            query = 'EXPIRED'
        elif not authorized:
            query = 'BLOCKED'
        elif row.get('turns',0) or row.get('last_completed_page_at'):
            query = 'PARTIAL'
        else:
            query = 'NOT_QUERIED'
        row.update(query_status=query,source_coverage_status='PARTIAL',
                   missing_news_count='UNKNOWN',actual_new_news=row.get('accepted',0),
                   last_attempt_at=row.get('last_attempt_at'),last_success_at=row.get('last_success_at'),
                   last_failure_at=row.get('last_failure_at'),
                   failure_class=row.get('failure_class'),query_complete=terminal)
        scopes.setdefault((row['provider'],row['scope']),[]).append(row)
    progress=[]
    for (provider,scope), windows in sorted(scopes.items()):
        ordered=sorted(windows,key=lambda w:w['start'])
        point=ordered[0]['start']
        for row in ordered:
            if row['query_complete'] and row['start'] <= point < row['end']:
                point=row['end']
        progress.append({'provider':provider,'scope':scope,
                        'contiguous_query_complete_through':point if point!=ordered[0]['start'] else None,
                        'latest_successful_time':point if point!=ordered[0]['start'] else None,
                        'source_coverage_complete_through':None,
                        'unresolved_windows':sum(w['query_status']!='QUERY_COMPLETE' for w in windows),
                        'source_coverage_status':'PARTIAL'})
    result.update(source_coverage_status='PARTIAL',scope_progress=progress,
                  query_complete_windows=sum(r['query_complete'] for r in rows),
                  unresolved_query_windows=sum(not r['query_complete'] for r in rows),
                  coverage_gap_windows=len(rows),authorized=bool(authorized),
                  phase='catchup_pending' if not authorized else 'authorization_expired' if expired else 'catching_up',
                  state_observed_at=now.astimezone(timezone.utc).isoformat(),
                  meaning='QUERY_COMPLETE is not SOURCE_COVERAGE_COMPLETE; missing_news_count UNKNOWN')
    if result.get('end') and datetime.fromisoformat(result['end']) < now:
        result['new_unqueried_range']={'start':result['end'],'end':now.isoformat(),
                                       'query_status':'NOT_QUERIED','authorization_required':True}
    if authorized and rows and all(r['query_complete'] for r in rows):
        result['phase']='queries_finished_coverage_partial'
    return result


def read_pending_state(root: Path, *, now: datetime, authorized=False, deadline=None) -> dict:
    path=Path(root)/'catchup-control.sqlite'
    if not path.is_file():
        return {'phase':'catchup_pending','authorized':False,'source_coverage_status':'NOT_QUERIED',
                'windows':[],'unresolved_query_windows':None,'reason':'no_saved_journal_no_request_sent'}
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        db.row_factory=sqlite3.Row
        head=db.execute('SELECT * FROM jobs ORDER BY created DESC LIMIT 1').fetchone()
        if not head:
            return {'phase':'catchup_pending','authorized':False,'source_coverage_status':'NOT_QUERIED','windows':[]}
        rows=[]
        for stored in db.execute('SELECT * FROM windows WHERE job_id=? ORDER BY start,provider,scope',(head['id'],)):
            row=dict(stored)
            row['query_complete']=bool(db.execute('SELECT 1 FROM pages WHERE window_id=? AND next_cursor IS NULL',(row['id'],)).fetchone())
            row['last_completed_page_at']=db.execute('SELECT max(completed) FROM pages WHERE window_id=?',(row['id'],)).fetchone()[0]
            meta=db.execute('SELECT value FROM meta WHERE key=?',(f"window_runtime:{row['id']}",)).fetchone()
            row.update(json.loads(meta[0]) if meta else {})
            delay=db.execute('SELECT until,reason FROM backoff WHERE provider=?',(row['provider'],)).fetchone()
            row['retry_not_before']=delay[0] if delay else None
            row['rate_limited_until']=delay[0] if delay and delay[1]=='rate_limited' else None
            rows.append(row)
        data={**dict(head),'job_id':head['id'],'windows':rows,
              'source_mode':db.execute("SELECT value FROM meta WHERE key='source_mode'").fetchone()[0],
              'raw':sum(w['raw'] for w in rows),'accepted':sum(w['accepted'] for w in rows),
              'deduped':sum(w['deduped'] for w in rows)}
    return coverage_state(data,now=now,authorized=authorized,deadline=deadline)


def news_health(rows: list[dict], *, coverage_status='UNKNOWN') -> list[dict]:
    """Only news role receipts qualify; quote connectivity is deliberately ignored."""
    return [{'provider':r['provider'],'news_status':r.get('status','UNKNOWN'),
             'last_news_success_at':r.get('last_success_at_utc'),
             'last_news_failure_at':r.get('last_failure_at_utc'),
             'last_news_attempt_at':r.get('last_attempt_at_utc'),
             'failure_class':r.get('error_type') or r.get('reason_code'),
             'rate_limited_until':r.get('rate_limited_until'),
             'source_coverage_status':coverage_status,
             'failure_time_note':'UNKNOWN unless the original journal supplies a failure timestamp'}
            for r in rows if str(r.get('role','')).startswith('news_')]
