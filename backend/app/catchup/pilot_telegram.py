"""Publish one authorized research digest per day using the existing sender."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from dotenv import dotenv_values

from app.alerts.telegram import TelegramSender, split_telegram_text

PT = ZoneInfo('America/Los_Angeles')


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _hash(text):
    return hashlib.sha256(text.encode('utf8')).hexdigest()


def render_telegram(summary):
    """Use the same accepted judgments as the full brief, without another AI call."""
    day = summary['day']
    asof = datetime.fromisoformat(summary['as_of']).astimezone(PT)
    intro = f"新闻情报日报｜{day[:4]}-{day[4:6]}-{day[6:]}\n资料截止 {asof:%m-%d %H:%M}（洛杉矶时间）\n"
    records = summary['research']
    selected = [r for r in records if r['result']['value'] == 'new_fact' or
        (r['result']['value'] == 'new_confirmation' and r.get('evidence_delta') == 'new_primary_verification')]
    selected.sort(key=lambda r: not any(f['kind'] == 'official_fact' for f in r['result']['facts']))
    themes = (summary.get('tte') or {}).get('themes', [])
    theme = ''
    if themes:
        t = themes[0]
        theme = '\nTTE主题观察\n' + t['hypothesis_zh'] + '\n边界：' + t['limits_zh'] + '\n'
    footer = (f"\n阅读范围：{summary['coverage']['headline_ai_articles']}篇标题、"
              f"{summary['coverage']['deep_events']}项研究；非全池逐篇深读。"
              '\n媒体摘录不等于官方确认；收货不等于收入确认；债券收益率不等于存量票息。未接行情，不提供交易指令。')
    blocks = []
    for r in selected:
        result = r['result']
        label = '官方原件核实' if any(f['kind'] == 'official_fact' for f in result['facts']) else '媒体线索'
        block = (f"\n{len(blocks)+1}. {result['event_zh']}\n[{label}] {result['judgment_zh']}"
                 f"\n下一证据：{result['next_evidence_zh']}\n")
        if len(intro + ''.join(blocks) + block + theme + footer) > 3300:
            continue
        blocks.append(block)
    if not blocks:
        blocks = ['\n本次没有可列为新增经营事实或官方核实的重点项目；候选仍需查证。\n']
    text = intro + ''.join(blocks) + theme
    # Give the most reliable primary source a readable link on the phone.
    for r in selected:
        if any(f['kind'] == 'official_fact' for f in r['result']['facts']):
            primary = next((s for s in r['sources'] if s.get('source_kind') == 'official'), None)
            if primary:
                link = '\n官方原件：' + primary['url'] + '\n'
                if len(text + link + footer) <= 3500:
                    text += link
            break
    leads = [r for r in records if r['result']['value'] == 'unresolved']
    if leads:
        lead_text = '\n待核线索（未确认）：\n' + '\n'.join(r['result']['event_zh'] for r in leads[:3]) + '\n'
        if len(text + lead_text + footer) <= 3500:
            text += lead_text
    text += footer
    if len(text) > 3500 or len(split_telegram_text(text)) != 1:
        raise ValueError('research_digest_must_fit_one_message')
    return text


async def publish_daily(root: Path, dayroot: Path, *, client=None):
    root, dayroot = Path(root), Path(dayroot)
    authorization_path = root/'TELEGRAM_AUTHORIZATION.json'
    control = _read(root/'CONTROL.json')
    if not authorization_path.exists() or not control.get('enabled') or not control.get('ai_telegram_enabled'):
        return {'status':'DISABLED', 'attempts':0}
    auth, parent = _read(authorization_path), _read(root/'AUTHORIZATION.json')
    current = datetime.now(timezone.utc)
    if auth.get('authorized') is not True or not parent.get('authorized'):
        raise ValueError('telegram_not_authorized')
    if not datetime.fromisoformat(auth['start_utc']) <= current < min(
            datetime.fromisoformat(auth['end_utc']), datetime.fromisoformat(parent['end_utc'])):
        raise ValueError('telegram_outside_authorization_window')
    if auth.get('max_messages_per_day') != 1 or auth.get('max_attempts_per_day') != 1 or auth.get('automatic_retries') != 0:
        raise ValueError('unexpected_delivery_limits')
    if not (dayroot/'COMPLETE.json').exists() or not _read(dayroot/'COMPLETE.json').get('research_and_tte_accepted'):
        return {'status':'RESEARCH_INCOMPLETE_NO_SEND','attempts':0}
    summary_path = dayroot/'intelligence_feed.json'
    summary = _read(summary_path)
    first = datetime.fromisoformat(parent['start_utc']).astimezone(PT).date()
    report_date = datetime.strptime(summary['day'], '%Y%m%d').date()
    if not 0 <= (report_date - first).days < 7 or report_date != current.astimezone(PT).date():
        raise ValueError('telegram_report_date_outside_scope')
    folder = dayroot/'telegram'
    folder.mkdir(exist_ok=True)
    marker, receipt_path = folder/'attempt.json', folder/'receipt.json'
    original_attempt = None
    if marker.exists():
        if (folder/'receipt-retry1.json').exists():
            return _read(folder/'receipt-retry1.json')
        prior = _read(receipt_path) if receipt_path.exists() else {'status':'DELIVERY_UNKNOWN_NO_RETRY','attempts':1}
        retry_path = root/'TELEGRAM_RETRY_AUTHORIZATION.json'
        retry = _read(retry_path) if retry_path.exists() else {}
        allowed_retry = (retry.get('authorized') is True and retry.get('day') == summary['day']
            and retry.get('max_additional_attempts') == 1 and prior.get('status') in
            ('delivery_unknown','DELIVERY_UNKNOWN_NO_RETRY')
            and not prior.get('receipts') and retry.get('end_utc')
            and current < datetime.fromisoformat(retry['end_utc']))
        if not allowed_retry:
            return prior
        original_attempt = _read(marker)
        marker, receipt_path = folder/'attempt-retry1.json', folder/'receipt-retry1.json'
        if marker.exists():
            return _read(receipt_path) if receipt_path.exists() else {'status':'DELIVERY_UNKNOWN_NO_RETRY','attempts':1}
    text = render_telegram(summary)
    cfg = _read(root.parents[1]/'.run/v1-daily-use-release-20261017-r1/deployment-config.json')
    values = dotenv_values(cfg['environment_file'], interpolate=False)
    token, chat = values.get('MNR_TELEGRAM_BOT_TOKEN'), values.get('MNR_TELEGRAM_CHAT_ID')
    if not chat or not chat.isdigit() or int(chat) <= 0:
        raise ValueError('original_private_destination_required')
    destination_hash = _hash('telegram:' + chat)
    if destination_hash != auth['destination_sha256']:
        raise ValueError('authorized_destination_changed')
    sender = TelegramSender(token, chat, client=client)
    if original_attempt and (_hash(text) != original_attempt['body_sha256'] or
                             destination_hash != original_attempt['destination_sha256']):
        raise ValueError('authorized_retry_must_keep_body_and_destination')
    (folder/'TELEGRAM_DAILY.txt').write_text(text, encoding='utf8')
    claim = {'started_at':current.isoformat(),'day':summary['day'], 'body_sha256':_hash(text),
             'feed_sha256':hashlib.sha256(summary_path.read_bytes()).hexdigest(),
             'destination_sha256':destination_hash,'max_attempts':1}
    if original_attempt:
        claim.update({'human_authorized_retry':True,'retry_of_started_at':original_attempt['started_at']})
    try:
        with marker.open('x', encoding='utf8') as file:
            json.dump(claim, file, ensure_ascii=False, indent=2)
    except FileExistsError:
        return {'status':'ALREADY_ATTEMPTED_NO_RETRY','attempts':0}
    try:
        if client is None:
            # The existing sender's default HTTPX transport has zero retries
            # and discovers the user's configured Windows/system proxy.
            async with httpx.AsyncClient(timeout=25,follow_redirects=False) as owned:
                sender._client = owned
                result = await sender.send_text(text)
        else:
            result = await sender.send_text(text)
        receipt = {**claim, 'status':result.status.value, 'attempts':1,
                   'receipts':[{'message_id':r.message_id, 'accepted_at':r.accepted_at} for r in result.receipts],
                   'retry_after':result.retry_after,'automatic_retries':0,
                   'phone_visibility':'UNCONFIRMED','error':result.error}
    except Exception as error:
        receipt = {**claim,'status':'DELIVERY_UNKNOWN_NO_RETRY','attempts':1,
                   'error_class':type(error).__name__,'automatic_retries':0,'phone_visibility':'UNCONFIRMED'}
    receipt_path.write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf8')
    return receipt
