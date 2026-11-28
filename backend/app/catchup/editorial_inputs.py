"""Build bounded editorial inputs without silently dropping lower-ranked Stories."""
import re


def editorial_context(packets, decisions, watchlist, *, article_id):
    by_id={p['story_id']:p for p in packets}
    keep=[d for d in decisions if d['choice']=='KEEP' and d['story_id'] in by_id]
    inputs,selected,already_notified=[],[],[]
    for decision in keep:
        packet=by_id[decision['story_id']]
        previous=packet.get('already_notified_facts',[])
        if previous:already_notified.append(packet['story_id'])
        # Preserve title/body order and full canonical text. Matches are hints, never roles.
        sources=[{k:s[k] for k in ('id','story_id','text','source_kind','published_at') if k in s}
                 for s in packet['sources']]
        text='\n'.join(s['text'] for s in sources)
        mentions=[]
        for symbol,details in watchlist.items():
            names=[symbol,details.get('company',''),*details.get('aliases',[])]
            if any(name and re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',text,re.I) for name in names):
                mentions.append(symbol)
        current={'story_id':packet['story_id'],'sources':sources,'mentions':mentions}
        if previous:current['already_notified_facts']=[{k:f[k] for k in ('at','evidence_id','meaning') if k in f} for f in previous]
        inputs.append(current)
        selected.append({k:decision[k] for k in ('story_id','choice')})
    return {'article':{'id':article_id},'packets':inputs,'selected':selected,
            'watchlist':[{'symbol':symbol,'company':details.get('company')} for symbol,details in watchlist.items()
                         if any(symbol in p['mentions'] for p in inputs)],
            'already_notified_story_ids':already_notified,
            'review_context':'本批是冻结材料回放，发表时间不是事件发生日。KEEP只是候选，不按分数截前十，不因未获官方原件一概略过。名称命中不等于经营当事方：NowVertical不是ServiceNow、CVS前高管履历不等于META业务变化。优先比较具体产品、客户、项目的新动作及经营影响，剔除仅股价/目标价/无日期的回顾。标题与正文分开逐条引用。不要把源中未来计划写成已完成，不把发债总额增长写成融资结构或净杠杆变化。'}
