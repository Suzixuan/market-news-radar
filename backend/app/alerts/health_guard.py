"""Bounded operational checks; no news decisions, source requests or DB writes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
import json
import sqlite3
import urllib.request


def utc(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (ValueError, TypeError):
        return None


def collect(config: dict) -> dict:
    result = {'issues': [], 'sources': []}
    def issue(key, detail, timeout=180, since=None):
        result['issues'].append(dict(key=key, detail=detail, timeout=timeout, since=since))
    try:
        with urllib.request.urlopen('http://127.0.0.1:8035/api/health', timeout=4) as response:
            health = json.load(response)
        result['version'] = health.get('version')
    except Exception as exc:
        issue('collector', '采集服务健康接口无法响应（' + type(exc).__name__ + '）。')
    try:
        with urllib.request.urlopen('http://127.0.0.1:8035/api/news-provider-status', timeout=4) as response:
            entries = json.load(response).get('providers', [])
        sources = [p for p in entries if p.get('selected') and p.get('configured')
                   and p.get('role') in {'news_primary','news_supplement','news_moomoo','flash'}]
        result['sources'] = [{k:p.get(k) for k in ['role','provider','status','last_success_at_utc']} for p in sources]
        successes = [utc(p.get('last_success_at_utc')) for p in sources]
        successes = [n for n in successes if n]
        # Success with zero returned articles is healthy. Quiet news is not an outage.
        if sources:
            latest = max(successes).isoformat() if successes else None
            issue('all_sources', '全部已启用新闻源长时间没有成功查询；可能无法发现最新新闻。', 600, latest)
        else:
            issue('no_sources', '没有发现已启用且已配置的新闻源，可能无法采集新闻。', 600)
        for p in sources:
            if p.get('status') in {'unavailable','closed','reconnecting','starting','credentials_missing'}:
                issue('source:' + p['role'], p['provider'] + '来源持续不可用，其他正常来源仍继续采集。',
                      900, p.get('last_success_at_utc'))
    except Exception:
        if not any(n['key']=='collector' for n in result['issues']):
            issue('source_status', '采集服务可访问，但来源状态查询失败。')
    paused = False
    try:
        flag = Path(config['previous_worker_deploy_root']) / 'delivery-enabled.json'
        paused = json.loads(flag.read_text(encoding='utf-8'))['enabled'] is False
    except Exception:
        pass
    result['intentionally_paused'] = paused
    try:
        with sqlite3.connect(Path(config['state_db']).as_uri()+'?mode=ro', uri=True, timeout=2) as db:
            db.row_factory = sqlite3.Row
            meta = dict(db.execute("SELECT key,value FROM worker_meta WHERE key IN ('last_heartbeat_at_utc','market_kill_switch')"))
            if not paused:
                issue('worker', '新闻判断进程没有及时更新心跳；已取得的重大新闻可能尚未处理。',
                      180, meta.get('last_heartbeat_at_utc'))
                if meta.get('market_kill_switch')=='true':
                    issue('delivery_paused', '原投递配置仍启用，但发送链停留在暂停状态。')
                row = db.execute("SELECT count(*) AS n,min(created_at_utc) AS oldest FROM outbox WHERE channel='telegram' AND status IN ('pending','sending','retry_wait')").fetchone()
                if row['n']:
                    issue('outbox', f"有{row['n']}条通知尚未取得发送确认；可能排队、受限或发送失败。", 180, row['oldest'])
                if config.get('guard_enabled_since'):
                    result['delivery_failures'] = [dict(r) for r in db.execute(
                        "SELECT id,status,attempted_at_utc FROM outbox WHERE channel='telegram' AND status IN ('delivery_unknown','failed_permanent') AND attempted_at_utc>=? ORDER BY attempted_at_utc DESC LIMIT 20",
                        (config['guard_enabled_since'],))]
            with sqlite3.connect(Path(config['market_db']).as_uri()+'?mode=ro', uri=True, timeout=2) as market:
                rows = market.execute('SELECT id,persisted_at_utc,content_version,fetched_at_utc FROM news_items ORDER BY fetched_at_utc DESC LIMIT 500').fetchall()
                tracked = config.get('guard_tracked_versions', {})
                if tracked:
                    extra = market.execute('SELECT id,persisted_at_utc,content_version,fetched_at_utc FROM news_items WHERE id IN (' + ','.join('?' for _ in tracked) + ')', list(tracked)).fetchall()
                    rows = list({r[0]:r for r in [*rows,*extra]}.values())
            if rows and not paused:
                versions = dict(db.execute('SELECT article_id,content_version FROM article_state WHERE article_id IN (' + ','.join('?' for _ in rows) + ')', [r[0] for r in rows]))
                result['pending_news'] = [dict(id=r[0],version=r[2]) for r in rows if versions.get(r[0])!=r[2]]
                result['confirmed_news'] = [r[0] for r in rows if versions.get(r[0])==r[2]]
                found = {r[0] for r in rows}
                absent = [key for key in tracked if key not in found]
                if absent:
                    old_versions = dict(db.execute('SELECT article_id,content_version FROM article_state WHERE article_id IN (' + ','.join('?' for _ in absent) + ')', absent))
                    result['confirmed_news'].extend(key for key in absent if old_versions.get(key)==tracked[key])
                    if any(old_versions.get(key)!=tracked[key] for key in absent):
                        issue('tracking_unknown', '此前延迟新闻的处理记录无法确认，暂不能判定恢复。')
    except Exception as exc:
        issue('local_state', '无法读取新闻处理状态（' + type(exc).__name__ + '）。')
    return result


def plan(state: dict, snapshot: dict, now: datetime) -> str | None:
    stamp = now.isoformat()
    previous = utc(state.get('last_check'))
    if previous is None or (now-previous).total_seconds()>180 or now<previous:
        state['grace_until'] = (now+timedelta(seconds=180)).isoformat()
        state['first_seen'] = {}
        state['pending_versions'] = {}
    state['last_check'] = stamp
    first_seen = state.setdefault('first_seen', {})
    pending = state.setdefault('pending_versions', {})
    current = {n['id']:n['version'] for n in snapshot.get('pending_news', [])}
    for key in list(pending):
        if key not in current:
            del pending[key]
    for key,version in current.items():
        if key not in pending or pending[key]['version']!=version:
            pending[key] = dict(version=version,first_seen=stamp)
    stalled = {key:value for key,value in pending.items() if (now-utc(value['first_seen'])).total_seconds()>=180}
    if stalled:
        snapshot = {**snapshot, 'issues': [*snapshot['issues'],dict(key='unevaluated',
            detail=f"同一批{len(stalled)}条新闻已连续超过3分钟未完成处理。",timeout=0,
            since=min(n['first_seen'] for n in stalled.values()))]}
    keys = {p['key'] for p in snapshot['issues']}
    for key in list(first_seen):
        if key not in keys:
            del first_seen[key]
    mature = []
    for issue in snapshot['issues']:
        since = utc(issue.get('since')) or utc(first_seen.setdefault(issue['key'], stamp))
        if since and (now-since).total_seconds() >= issue['timeout']:
            mature.append(issue)
    if now < (utc(state.get('grace_until')) or now):
        return None
    seen = state.setdefault('seen_delivery_ids', [])
    unseen = [n for n in snapshot.get('delivery_failures', []) if n['id'] not in seen]
    prior_attempt = utc(state.get('last_attempt'))
    if unseen and (prior_attempt is None or (now-prior_attempt).total_seconds()>=300):
        seen.extend(n['id'] for n in unseen)
        state['last_attempt'] = stamp
        state['delivery'] = 'delivery_unknown'
        return ('⚠️ Market News Radar｜通知投递异常\n\n'
                f'发现{len(unseen)}条新的通知投递异常；其中回执不明的不能认定手机一定未收到。\n\n'
                '原新闻不会自动重发，旧UNKNOWN记录保持不变。若Telegram自身也无法连接，本提醒可能无法送达，详情保留在本地。')
    signature = '|'.join(sorted(n['key'] for n in mature))
    old = state.get('incident', '')
    last = utc(state.get('last_attempt'))
    if signature:
        state['clear_checks'] = 0
        changed = signature!=old
        sent_times = state.setdefault('fault_last_attempt', {})
        if changed and all(utc(sent_times.get(n['key'])) and (now-utc(sent_times[n['key']])).total_seconds()<1800 for n in mature):
            return None
        if changed and last and (now-last).total_seconds()<300:
            return None
        if not changed and (state.get('delivery')!='sent' or (last and (now-last).total_seconds()<1800)):
            return None
        state['incident'] = signature
        state['incident_details'] = [n['detail'] for n in mature]
        if stalled:
            state['incident_pending'] = {key:value['version'] for key,value in stalled.items()}
        for n in mature:
            sent_times[n['key']] = stamp
        state['incident_started'] = state.get('incident_started') if old else stamp
        title = '⚠️ Market News Radar｜故障提醒' if changed else '⚠️ Market News Radar｜故障仍未恢复'
        if signature=='unevaluated':
            title = '⚠️ Market News Radar｜新闻处理延迟' if changed else '⚠️ Market News Radar｜新闻处理仍有延迟'
        lines = [title, *[n['detail'] for n in mature]]
        labels = {'worker':'判断进程最后心跳','all_sources':'来源最近查询成功','outbox':'最早待发消息入队','unevaluated':'本轮持续延迟首次发现'}
        for n in mature:
            if utc(n.get('since')):
                label = labels.get(n['key'],'相关异常参考时间')
                lines.append(label+'（北京）：'+utc(n['since']).astimezone(ZoneInfo('Asia/Shanghai')).strftime('%m-%d %H:%M'))
        if 'unevaluated' in signature and not any(n['key']=='worker' for n in mature):
            lines.append('判断进程仍有心跳；这是部分新闻处理延迟，尚不能认定整个机器人停止。')
    elif old:
        # "Below the alert timeout" is not proof of consecutive healthy checks.
        # Timestamp-based heartbeat/source observations can prove freshness;
        # an actual API/config/queue error still present cannot prove recovery.
        for observation in snapshot['issues']:
            if observation['key'] not in old.split('|') or observation['key']=='unevaluated':
                continue
            since = utc(observation.get('since'))
            if observation['key'] not in {'worker','all_sources'} or since is None or (now-since).total_seconds()>=observation['timeout']:
                state['clear_checks'] = 0
                return None
        incident_pending = state.get('incident_pending', {})
        if incident_pending and not set(incident_pending).issubset(snapshot.get('confirmed_news', [])):
            state['clear_checks'] = 0
            return None
        state['clear_checks'] = state.get('clear_checks', 0)+1
        if state['clear_checks']<5:
            return None
        lines = ['✅ Market News Radar｜处理恢复',
                 f'此前报警的{len(incident_pending)}条新闻已确认完成当前内容版本的判断，且连续5次检查稳定。' if incident_pending else '此前报警的组件已连续5次检查正常。']
        state['incident'] = ''
        state['incident_started'] = None
        state['incident_pending'] = {}
    else:
        return None
    state['last_attempt'] = stamp
    # Persist before sending; a crash/timeout must never automatically replay it.
    state['delivery'] = 'delivery_unknown'
    return '\n\n'.join(lines)
