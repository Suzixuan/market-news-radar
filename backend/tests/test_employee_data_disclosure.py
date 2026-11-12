"""Synthetic actor/object/scope boundaries; real freeze is replayed separately."""
from datetime import timedelta
from app.alerts.breaking_evidence import extract_event,actor_symbols,evidence_analysis
from app.alerts.novelty import compare_evidence
from test_breaking_evidence import article,CONTEXT,NOW

BODY=('据报道，有人兜售资料，宣称掌握高达4.6万笔记录、资料容量达6.9GB。'
      '对此，Beacon今日证实，部分在职及离职员工资料遭未经授权公开，经初步了解，'
      '这些资料与某家云端服务供应商系统服务中的资料相符，但目前没有证据显示Beacon自身资料系统遭到入侵。')

def news(body=BODY,key='data'):
 return article(body,key=key,title='Beacon回应员工资料外泄').model_copy(update={'provider':'wallstreetcn','source':'华尔街见闻','url':'https://wallstreetcn.com/livenews/'+('123' if key=='data' else '124'),'official_source':False})

def test_acknowledgement_separates_claimed_scale_supplier_and_own_system():
 f=extract_event(news())
 assert f and f.eligible and f.kind=='cybersecurity_breach' and f.stage=='reported_employee_data_disclosure'
 assert f.actors==( ('operator','Beacon'), ) and actor_symbols(f,CONTEXT)==['BETA']
 assert '6.9GB来自兜售者说法' in f.headline and '没有证据' in f.headline
 assert '不等于芯片设计资料泄露或产线停工' in evidence_analysis(f)
 assert any(d['stage']=='unverified_claim' for d in f.details)

def test_rumour_denial_hypothetical_and_untrusted_source_are_not_confirmation():
 for text in [BODY.replace('证实','否认'),BODY.replace('资料遭未经授权公开','资料未遭未经授权公开'),
              BODY.split('对此')[0],BODY.replace('对此，Beacon','如果Beacon'),
              'Beacon今日证实，部分员工资料遭未经授权公开的传闻不实。',
              'Beacon今日证实，部分员工资料遭未经授权公开，但公司随后更正称并无资料泄露。',
              'Beacon今日证实，部分员工资料遭未经授权公开。但公司随后更正称并无资料泄露。']:
  f=extract_event(news(text));assert not (f and f.stage=='reported_employee_data_disclosure'),text
 f=extract_event(news().model_copy(update={'provider':'unknown','source':'Unknown','url':'https://evil.example/livenews/123'}))
 assert not (f and f.stage=='reported_employee_data_disclosure')

def test_supplier_or_other_company_is_not_watchlist_operator():
 for name in ['Beacon供应商','OtherCo']:
  f=extract_event(news(BODY.replace('Beacon',name)))
  assert f and actor_symbols(f,CONTEXT)==[]

def test_reprint_does_not_create_second_notification():
 a=news();b=news(key='reprint')
 assert compare_evidence(b,[a],context=CONTEXT,now=NOW+timedelta(hours=1),notified_ids={a.id}).status=='duplicate'
 for body in [BODY.split('。',1)[1],BODY.replace('4.6万','4.7万')]:
  b=news(body,key='reprint')
  assert compare_evidence(b,[a],context=CONTEXT,now=NOW+timedelta(hours=1),notified_ids={a.id}).status=='duplicate'


def test_explicit_separate_incident_does_not_disappear_into_previous_one():
 a=news();t=NOW+timedelta(days=1)
 b=news(BODY+'这是另一起独立事件，与此前的资料外泄无关。',key='another').model_copy(update={'published_at_utc':t,'fetched_at_utc':t,'persisted_at_utc':t})
 assert compare_evidence(b,[a],context=CONTEXT,now=t+timedelta(hours=1),notified_ids={a.id}).status=='new_fact'
