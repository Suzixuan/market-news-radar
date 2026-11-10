"""Offline readiness: read existing receipts; never activate collection."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from app.catchup.status import read_pending_state


def _time(value):
    try:
        result = datetime.fromisoformat(value)
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (TypeError, ValueError):
        return None


def read_readiness(collector_state: Path, research_root: Path, *, now: datetime,
                   symbols=()) -> dict:
    if now.tzinfo is None:
        raise ValueError('timezone-aware now required')
    now = now.astimezone(timezone.utc)
    rows = []
    collector_status = 'UNAVAILABLE'
    if Path(collector_state).is_file():
        try:
            with closing(sqlite3.connect(Path(collector_state).resolve().as_uri() + '?mode=ro', uri=True)) as db:
                db.execute('PRAGMA query_only=ON')
                db.row_factory = sqlite3.Row
                rows = [dict(r) for r in db.execute(
                    'SELECT role,symbol,last_attempt_at_utc,last_success_at_utc FROM news_sync_cursors ORDER BY role,symbol')]
            collector_status = 'READ_ONLY'
        except sqlite3.DatabaseError:
            collector_status = 'UNAVAILABLE'
    try:
        history = read_pending_state(Path(research_root), now=now)
    except (sqlite3.DatabaseError, ValueError, KeyError, TypeError):
        history = {'windows': [], 'phase': 'unavailable', 'source_coverage_status': 'UNKNOWN'}
    targets = sorted(set(symbols) | {r['symbol'] for r in rows if r['symbol'] != '*'})
    indexed = {(r['role'], r['symbol']): r for r in rows}
    gaps = []
    for role, provider in [('news_primary', 'alpaca'), ('news_supplement', 'finnhub')]:
        for symbol in targets or ['*']:
            receipt = indexed.get((role, symbol))
            # The original primary collector persists a single all-watchlist receipt.
            if receipt is None and role == 'news_primary':
                receipt = indexed.get((role, '*'))
            receipt = receipt or {}
            success = _time(receipt.get('last_success_at_utc'))
            attempt = _time(receipt.get('last_attempt_at_utc'))
            valid = success is not None and success <= now
            gaps.append({'provider': provider, 'role': role, 'symbol': symbol,
                         'receipt_scope': receipt.get('symbol'),
                         'last_attempt_at_utc': receipt.get('last_attempt_at_utc'),
                         'last_success_at_utc': receipt.get('last_success_at_utc'),
                         'last_confirmed_query_until_utc': success.isoformat() if valid else None,
                         'last_successful_request_at_utc': None,
                         'gap_start': success.isoformat() if valid else None,
                         'gap_end': now.isoformat(),
                         'gap_seconds': (now-success).total_seconds() if valid else None,
                         'query_status': ('ATTEMPTED_NOT_CONFIRMED' if attempt and attempt<=now and (not valid or attempt>success)
                                          else 'NOT_QUERIED' if valid else 'UNKNOWN_START'),
                         'source_coverage_status': 'UNKNOWN'})
    return {'observed_at_utc': now.isoformat(), 'collector_status': collector_status,
            'collector_state': str(collector_state), 'research_root': str(research_root),
            'gaps': gaps, 'history': history, 'authorized': False,
            'network_enabled': False, 'ai_enabled': False, 'telegram_enabled': False,
            'cursor_time_semantics': 'news_sync_cursors.last_success_at_utc stores successful query window_until, not the HTTP response completion timestamp; actual per-symbol request success time is unavailable here.',
            'meaning': 'Success receipts and query checkpoints do not prove exhaustive source coverage. Historical pending windows remain separate from collector gaps.'}


def proposal(now: datetime) -> dict:
    if now.tzinfo is None:
        raise ValueError('timezone-aware now required')
    end = now.astimezone(timezone.utc)
    return {'kind': 'LOCAL_CATCHUP_PROPOSAL_ONLY', 'authorized': False,
            'automatic_enabled': False, 'start_utc': (end-timedelta(hours=12)).isoformat(),
            'end_utc': end.isoformat(), 'max_requests': 160, 'max_runtime_seconds': 1800,
            'destination': 'isolated_research_only', 'live_outbox_enabled': False,
            'requires_separate_authorization': True}


def render_status(state: dict) -> str:
    labels = {'QUERY_COMPLETE': '查询完但来源不可穷尽', 'FAILED': '查询失败',
              'BLOCKED': '暂时不可用', 'NOT_QUERIED': '未查询',
              'PARTIAL': '部分查询，待续作', 'EXPIRED': '授权已过期'}
    lines = ['补采只读检查（未授权；不联网、不调用 AI、不发送消息）',
             f"成功查询游标：{'已读取' if state['collector_status']=='READ_ONLY' else '暂时不可用'}"]
    for provider in ('alpaca', 'finnhub'):
        group = [g for g in state['gaps'] if g['provider'] == provider]
        known = [g for g in group if g['gap_seconds'] is not None]
        lines.append(f"{provider}：{len(group)} 个股票范围；{len(group)-len(known)} 个起点未知。")
        if known:
            lines.append(f"  从确认成功的查询边界至今，待核范围最长 {max(g['gap_seconds'] for g in known)/3600:.2f} 小时。")
        attempted=sum(g['query_status']=='ATTEMPTED_NOT_CONFIRMED' for g in group)
        if attempted:
            lines.append(f'  {attempted} 个范围有后续尝试但未确认推进；不能据此断言完全未查询或实际漏了多少新闻。')
    counts = {}
    for row in state['history'].get('windows', []):
        # Disabled authorization must not hide an unqueried saved window.
        status = row['query_status']
        if status == 'BLOCKED' and row.get('status') == 'PARTIAL' and not row.get('turns'):
            status = 'NOT_QUERIED'
        counts[status] = counts.get(status, 0)+1
    if state['history'].get('phase')=='unavailable':
        lines.append('历史窗口：暂时不可用（记录读取失败，不能判定已查询或未查询）。')
    else:
        lines.append('历史窗口：' + ('；'.join(f'{labels.get(k,k)} {v}' for k,v in sorted(counts.items())) or '未查询（无可用记录）'))
    tail = state['history'].get('new_unqueried_range')
    if tail:
        start, end = _time(tail['start']), _time(tail['end'])
        if start and end:
            lines.append(f'历史作业结束后至本次检查：{(end-start).total_seconds()/3600:.2f} 小时未查询；不以新采集成功记录抹去历史缺口。')
    lines.append('成功记录不代表新闻无遗漏；历史待补窗口保留，完整性未知。')
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'plan', 'off'])
    parser.add_argument('--collector-state', type=Path, required=True)
    parser.add_argument('--research-root', type=Path, required=True)
    parser.add_argument('--candidate-root', type=Path, required=True)
    parser.add_argument('--output-directory', type=Path, required=True)
    parser.add_argument('--symbols', default='')
    parser.add_argument('--now', type=_time)
    args = parser.parse_args(argv)
    now = args.now or datetime.now(timezone.utc)
    # The writable proposal location is fixed inside this candidate checkout.
    target = args.candidate_root.resolve()/'.run'/'catchup-readiness'/'proposal.json'
    if args.action in {'plan', 'off'}:
        value = proposal(now) if args.action == 'plan' else {'kind': 'LOCAL_CATCHUP_PROPOSAL_ONLY', 'authorized': False, 'automatic_enabled': False}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')
        print('已准备精确 12 小时 / 最多 160 次请求 / 30 分钟提案，授权关闭；未执行。' if args.action == 'plan' else '本地候选提案已关闭；生产补采授权和实时投递由原入口管理。')
        print(f'候选提案：{target}')
        return
    state = read_readiness(args.collector_state, args.research_root, now=now,
                           symbols=[s for s in args.symbols.split(',') if s])
    args.output_directory.mkdir(parents=True, exist_ok=True)
    (args.output_directory/'readiness.json').write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf8')
    body = render_status(state)
    (args.output_directory/'readiness.txt').write_text(body, encoding='utf8')
    print(body)


if __name__ == '__main__':
    main()
