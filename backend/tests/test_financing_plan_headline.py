"""Synthetic minimum/ceiling/plan and publisher counterexamples."""
from datetime import timedelta
from app.alerts.breaking_evidence import extract_event,evidence_analysis
from app.alerts.novelty import compare_evidence
from test_breaking_evidence import article,CONTEXT,NOW

def plan(title='Beacon (BETA.US) Plans to Raise At Least $4 Billion After Raising Revenue Guidance',key='plan'):
 return article('',key=key,title=title).model_copy(update={'provider':'moomoo','source':'Zhitong Finance','official_source':False,'url':'https://www.moomoo.com/news/post/1234567'})

def test_minimum_is_neither_completion_nor_ceiling_and_tool_remains_unknown():
 i=plan();f=extract_event(i)
 assert f and f.kind=='financing_plan' and f.stage=='announced_planned'
 assert f.actors==( ('issuer','Beacon'), ) and f.money==('$4 Billion',)
 assert '至少40亿美元' in f.headline and '未证明完成' in f.headline
 assert '下限' in evidence_analysis(f) and '没有交代股权' in evidence_analysis(f)
 assert f.quote==i.title

def test_plan_headline_must_be_direct_company_action_and_major_amount():
 for title in ['Analyst Raises Beacon Price Target to $4 Billion','Beacon May Raise $4 Billion',
               'Beacon Plans to Raise $4 Billion Revenue','If Beacon Plans to Raise $4 Billion, investors benefit',
               'Beacon Plans to Raise $4 Billion in Annual Revenue',
               'Beacon Plans to Raise $4 Billion in Sales',
               'Beacon Plans to Raise $4 Million']:
  f=extract_event(plan(title));assert not (f and f.eligible and f.kind=='financing_plan'),title

def test_exact_same_plan_is_duplicate_and_changed_bound_is_conflict():
 a=plan();b=plan(key='reprint')
 assert compare_evidence(b,[a],context=CONTEXT,now=NOW+timedelta(hours=1),notified_ids={a.id}).status=='duplicate'
 c=b.model_copy(update={'title':b.title.replace('$4 Billion','$4 billion')})
 assert compare_evidence(c,[a],context=CONTEXT,now=NOW+timedelta(hours=1),notified_ids={a.id}).status=='duplicate'
 b=b.model_copy(update={'title':b.title.replace('At Least','Up To'),'published_at_utc':NOW+timedelta(minutes=1)})
 assert compare_evidence(b,[a],context=CONTEXT,now=NOW+timedelta(hours=1),notified_ids={a.id}).status=='review_pending'

def test_unknown_publisher_and_unsupported_link_do_not_gain_trust():
 a=plan()
 for change in [{'source':'Unknown forum'},{'url':'https://evil.example/news/post/1234567'},{'provider':'unknown'}]:
  f=extract_event(a.model_copy(update=change));assert not (f and f.eligible and f.kind=='financing_plan')


def test_explicit_tool_is_not_written_as_unknown():
 for instrument,zh in [('Debt','债务融资'),('Equity','股权融资')]:
  f=extract_event(plan('Beacon Plans to Raise Up To $4 Billion in '+instrument))
  assert f and f.eligible and zh in f.headline
  assert '没有交代股权' not in evidence_analysis(f)
  assert any(d['key']=='financing_tool' for d in f.details)
