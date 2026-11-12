"""Deterministic event novelty/freshness gate for Telegram candidates.

This layer does not decide market impact.  It separates a newly reported fact
or material story revision from a recap, commentary article, stale discovery,
or source reprint before notification policy can create an outbox row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Sequence

from app.models.news import NewsItem


NoveltyStatus = Literal[
    "new_fact",
    "material_update",
    "duplicate",
    "commentary",
    "stale",
    "not_applicable",
    "review_pending",
]


@dataclass(frozen=True)
class PriorStoryEvidence:
    article_id: str
    material_fact_keys: tuple[str, ...]
    status_label: str


@dataclass(frozen=True)
class NoveltyAssessment:
    status: NoveltyStatus
    reason: str
    material_fact_keys: tuple[str, ...] = ()
    new_material_fact_keys: tuple[str, ...] = ()
    evidence_state: dict | None = None

    @property
    def allows_notification(self) -> bool:
        return self.status in {"new_fact", "material_update"}

    @property
    def is_material_update(self) -> bool:
        return self.status == "material_update"


_COMMENTARY_PATTERNS = (
    r"\bwhat (?:it|this|the .{0,40}) means\b",
    r"\bwhat (?:it|this) signals\b",
    r"\bwhy (?:shares|the stock|stock|investors?)\b",
    r"\binvestor takeaway\b",
    r"\bwhat comes next\b",
    r"\bis it still (?:a buy|undervalued|overvalued)\b",
    r"\bshould (?:you|investors?) (?:buy|sell|hold)\b",
    r"\bbuying opportunity\b",
    r"\bvaluation\b",
    r"\bour (?:take|view|thesis)\b",
    r"\bwall street lunch\b",
    r"\bfollowing (?:higher|lower|raised|cut|its|the)\b",
    r"\b(?:is|are) in trouble\b",
    r"\bserial m&a trail\b",
    r"\bwhat .{0,80} is doing to\b",
    r"\bwill .{0,120}\?",
    # Price-reaction and thesis headlines can repeat a real material topic
    # without reporting a new company fact. They remain eligible below when
    # the body also contains a current disclosure plus a material fact.
    r"\b(?:stock|shares?)\b.{0,45}\b(?:fall(?:s|ing)?|fell|drop(?:s|ped|ping)?|"
    r"plunge(?:s|d|ing)?|sink(?:s|ing)?|sank|rise(?:s|n|ing)?|rose|rall(?:y|ies|ied|ying))\b",
    r"\b(?:fall(?:s|ing)?|fell|drop(?:s|ped|ping)?|plunge(?:s|d|ing)?|"
    r"sink(?:s|ing)?|sank|rise(?:s|n|ing)?|rose|rall(?:y|ies|ied|ying))\b"
    r".{0,45}\b(?:stock|shares?)\b",
    r"\bwarning signs?\b",
    r"\b(?:collapse|meltdown)\b.{0,35}(?:\$|USD|US\$)\s*\d+",
)

_RETROSPECTIVE_PATTERNS = (
    r"\blast (?:week|month|quarter|year)\b",
    r"\bearlier (?:this|in the) (?:week|month|quarter|year)\b",
    r"\bpreviously (?:announced|reported|disclosed|said)\b",
    r"\baccording to (?:a|the) (?:recent|earlier|previous) report\b",
    r"\bafter (?:the company|management|it) (?:announced|reported|raised|cut)\b",
    r"\bin retrospect\b",
    r"\brecap\b",
    r"\bwhat else happened this (?:week|month|quarter|year)\b",
    r"\bbusy stretch this (?:week|month|quarter|year)\b",
)

_CURRENT_DISCLOSURE_PATTERNS = (
    r"\bannounc(?:e|es|ed|ing)\b",
    r"\bconfirm(?:s|ed|ing)?\b",
    r"\bdisclos(?:e|es|ed|ing)\b",
    r"\bfile(?:s|d|ing)?\b",
    r"\bagree(?:s|d|ing)?\b",
    r"\breceiv(?:e|es|ed|ing)\b",
    r"\bissu(?:e|es|ed|ing)\b",
    r"\bsent\b",
    r"\bauthoriz(?:e|es|ed|ing)\b",
    r"\bapprov(?:e|es|ed|ing|al)\b",
    r"\breject(?:s|ed|ing|ion)?\b",
    r"\bden(?:y|ies|ied|ial)\b",
    r"\bsuspend(?:s|ed|ing)?\b",
    r"\bwithdraw(?:s|n|ing)?\b",
    r"\bcancel(?:s|led|ing|lation)?\b",
    r"\bterminat(?:e|es|ed|ing|ion)\b",
    r"\bresign(?:s|ed|ing|ation)?\b",
    r"\breaffirm(?:s|ed|ing)?\b",
    r"\b(?:clos(?:e|es|ed)|end(?:s|ed)?)\b.{0,40}\b(?:investigation|probe)\b",
)

_FRESHNESS_CUE_PATTERNS = (
    r"\b(?:today|this morning|this afternoon|overnight|just)\b",
    r"\bnew(?:ly)? (?:filing|statement|notice|order|decision|agreement|guidance)\b",
    r"\bfor the first time\b",
    r"\bon (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    r"\blate (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    r"\bnow (?:says|expects|confirms|denies|plans|guides)\b",
)

_AMOUNT_RE = re.compile(
    r"(?:\b(?:USD|US\$)\s*|\$)\d+(?:\.\d+)?\s*(?:billion|million|bn|mm|m)?\b"
    r"|\b\d+(?:\.\d+)?\s*(?:billion|million|bn|mm)\b"
    r"|\b\d+(?:\.\d+)?%\b",
    re.I,
)
_DATE_RE = re.compile(
    r"\b(?:20\d{2}|Q[1-4]\s*20\d{2}|FY\s*20\d{2}|"
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?)\s+\d{1,2}(?:,\s*20\d{2})?)\b",
    re.I,
)

_STATUS_FACTS: tuple[tuple[str, str], ...] = (
    ("executive_departure", r"\b(?:CEO|CFO|chief executive(?: officer)?|chief financial officer)\b[^.!?\n]{0,90}\b(?:resign(?:s|ed|ation)?|stepp?(?:s|ed|ing)? down|removed|fired)\b"),
    ("investigation_closed", r"\b(?:clos(?:e|es|ed)|end(?:s|ed)?)\b[^.!?\n]{0,40}\b(?:investigation|probe)\b|\b(?:investigation|probe)\b[^.!?\n]{0,40}\b(?:closed|ended)\b"),
    ("contract_reaffirmed", r"\breaffirm(?:s|ed|ing)?\b(?:\d\.\d|[^.!?\n]){0,60}\b(?:contract|deal|commitment)\b"),
    ("official_confirmation", r"\b(?:company|management|spokesperson|filing).{0,45}\bconfirm(?:s|ed|ing)?\b|\bconfirmed by the company\b"),
    ("company_denial", r"\b(?:company|management|spokesperson).{0,45}\bden(?:y|ies|ied)\b|\bdenied by the company\b"),
    ("guidance_raised", r"\b(?:raise|raises|raised|lift|lifts|lifted|boost|boosts|boosted)\b.{0,45}\b(?:guidance|outlook|forecast)\b|\b(?:guidance|outlook|forecast)\b.{0,45}\b(?:raise|raises|raised|lift|lifts|lifted|boost|boosts|boosted)\b"),
    ("guidance_cut", r"\b(?:cut|cuts|lower|lowers|lowered|reduce|reduces|reduced)\b.{0,45}\b(?:guidance|outlook|forecast)\b|\b(?:guidance|outlook|forecast)\b.{0,45}\b(?:cut|cuts|lower|lowers|lowered|reduce|reduces|reduced)\b"),
    ("guidance_withdrawn", r"\b(?:withdraw|withdraws|withdrew|withdrawn|suspend|suspends|suspended)\b.{0,45}\b(?:guidance|outlook|forecast)\b"),
    ("project_delayed", r"\b(?:delay|delays|delayed|postpone|postpones|postponed|permitting delay)\b"),
    ("project_cancelled", r"\b(?:cancel|cancels|cancelled|canceled|cancellation|terminated)\b"),
    ("service_partial_recovery", r"has been mitigated for most of the customers|recovery of services for most workloads"),
    ("force_majeure_notice", r"\bforce majeure\b.{0,50}\b(?:notice|declared|invoked|issued|sent|filed)\b|\b(?:notice|declared|invoked|issued|sent|filed)\b.{0,50}\bforce majeure\b"),
    ("contract_awarded", r"\b(?:won|wins|awarded|secured)\b.{0,50}\b(?:contract|agreement|order)\b|\b(?:contract|agreement|order)\b.{0,50}\b(?:won|wins|awarded|secured)\b"),
    ("contract_cancelled", r"\b(?:contract|agreement|order)\b.{0,50}\b(?:cancelled|canceled|terminated|lost)\b|\b(?:cancelled|canceled|terminated|lost)\b.{0,50}\b(?:contract|agreement|order)\b"),
    ("regulatory_result", r"\b(?:FDA|SEC|DOJ|FTC|regulator)\b.{0,60}\b(?:approved|rejected|denied|charged|settled|decision|warning letter)\b"),
)


def story_family(rule_id: str | None) -> str:
    if rule_id in {"force_majeure", "data_center_delay_cancel"}:
        return "project_execution"
    return str(rule_id or "unknown")


def material_fact_keys(item: NewsItem) -> tuple[str, ...]:
    text = f"{item.title}\n{item.raw_text or ''}"
    keys: set[str] = set()
    # An explicit parenthesized FX equivalent is not a second deal amount.
    # Keep the original amount; never use a general percentage tolerance that
    # could hide a small but real change to the contractual consideration.
    equivalents = set()
    for conversion in re.finditer(
        r"\b\d+(?:\.\d+)?\s*(?:million|billion|bn|mm)\s+euros?\s*"
        r"\(\s*(?:~|about\s+|approximately\s+)?\$(?P<value>\d+(?:\.\d+)?\s*(?:million|billion|bn|mm)?)?",
        item.raw_text or "", re.I,
    ):
        value = conversion.group("value")
        if value:
            equivalents.add(_fact_identity("amount:$" + value))
        elif not (item.raw_text or "")[conversion.end():].strip():
            # Provider excerpt cut immediately after "($"; a deal-price
            # headline supplies the equivalent, not a new original amount.
            if re.search(r"\b(?:deal|buy|acqui\w*)\b", item.title, re.I):
                equivalents.update(_fact_identity("amount:" + m.group()) for m in _AMOUNT_RE.finditer(item.title) if "$" in m.group())
    for match in _AMOUNT_RE.finditer(text):
        key = "amount:" + _normalize(match.group(0))
        if _fact_identity(key) not in equivalents:
            keys.add(key)
    for match in _DATE_RE.finditer(text):
        keys.add("date:" + _normalize(match.group(0)))
    for label, pattern in _STATUS_FACTS:
        if re.search(pattern, text, re.I | re.S):
            keys.add("status:" + label)
    from app.alerts.breaking_evidence import extract_event
    evidence = extract_event(item)
    if evidence and evidence.eligible and evidence.kind == 'guidance_outlook':
        comparison = re.search(r'第(\d)季度指引(弱于|强于)', evidence.headline)
        if comparison:
            keys.add(f'guidance_comparison:disclosed_{item.published_at_utc.year}:q{comparison[1]}:{comparison[2]}')
    return tuple(sorted(keys))


def source_status(item: NewsItem) -> str:
    if item.official_source is True:
        return "已确认"
    source = (item.source or "").lower()
    if any(marker in source for marker in ("sec", "investor relations", "company website", "official")):
        return "已确认"
    if any(marker in source for marker in ("reuters", "bloomberg", "yahoo", "benzinga", "cnbc", "marketwatch")):
        return "媒体报道"
    return "待公司确认"


class EventNoveltyGate:
    def assess(
        self,
        item: NewsItem,
        *,
        is_rule_critical: bool,
        prior_story: Sequence[PriorStoryEvidence] = (),
        observed_at: datetime | None = None,
    ) -> NoveltyAssessment:
        if not is_rule_critical:
            return NoveltyAssessment("not_applicable", "not_rule_critical")

        text = f"{item.title}\n{item.raw_text or ''}"
        facts = material_fact_keys(item)
        previous_facts = {
            fact for evidence in prior_story for fact in evidence.material_fact_keys
        }
        previous_identities = {_fact_identity(fact) for fact in previous_facts}
        new_facts = tuple(fact for fact in facts if _fact_identity(fact) not in previous_identities)
        commentary = any(re.search(pattern, text, re.I) for pattern in _COMMENTARY_PATTERNS)
        # A price reaction with causal topic nouns is not itself a new company
        # disclosure. Preserve concrete parsed events on the existing fast path.
        reaction = re.match(r'^[A-Z][\w .&-]{0,75}\s+(?:rallies|jumps|surges|tumbles|slides|falls|rises)\s+(?:as|on|after|amid)\b',item.title,re.I)
        if reaction:
            from app.alerts.breaking_evidence import extract_event
            concrete=extract_event(item)
            commentary = commentary or not (concrete and concrete.eligible)
        retrospective = any(re.search(pattern, text, re.I) for pattern in _RETROSPECTIVE_PATTERNS)
        disclosure = any(re.search(pattern, text, re.I) for pattern in _CURRENT_DISCLOSURE_PATTERNS)
        freshness_cue = any(re.search(pattern, text, re.I) for pattern in _FRESHNESS_CUE_PATTERNS)
        explicit_old = bool(re.search(
            r"\b(?:last (?:week|month|quarter|year)|earlier (?:this|in the) (?:week|month|quarter|year)|previously (?:announced|reported|disclosed)|recap)\b",
            text, re.I,
        ))

        current_status = source_status(item)
        if prior_story and current_status != "已确认":
            headline_amounts = {
                _fact_identity("amount:" + _normalize(match.group(0)))
                for match in _AMOUNT_RE.finditer(item.title)
            }
            body_amounts = {
                _fact_identity("amount:" + _normalize(match.group(0)))
                for sentence in re.split(r"(?<=[.!?])\s+", item.raw_text or "")
                if re.search(
                    r"\b(?:enterprise value of|deal (?:valued at|worth)|"
                    r"agreement (?:valued at|worth)|additional payment|"
                    r"consideration (?:of|to))\b",
                    sentence, re.I,
                )
                for match in _AMOUNT_RE.finditer(sentence)
            }
            new_facts = tuple(
                fact for fact in new_facts
                if not fact.startswith("amount:")
                or _fact_identity(fact) in headline_amounts | body_amounts
            )
        prior_statuses = {e.status_label for e in prior_story}
        status_upgrade = (
            current_status == "已确认"
            and bool(prior_statuses)
            and "已确认" not in prior_statuses
        ) or (
            "status:company_denial" in facts
            and all("status:company_denial" not in e.material_fact_keys for e in prior_story)
        )

        if prior_story:
            if status_upgrade:
                return NoveltyAssessment(
                    "material_update",
                    "official_confirmation_or_denial",
                    facts,
                    new_facts,
                )
            high_confidence_status = any(
                fact in {
                    "status:service_partial_recovery",
                    "status:official_confirmation",
                    "status:company_denial",
                    "status:project_cancelled",
                    "status:force_majeure_notice",
                    "status:contract_awarded",
                    "status:contract_cancelled",
                    "status:regulatory_result",
                    "status:executive_departure",
                    "status:investigation_closed",
                    "status:contract_reaffirmed",
                }
                for fact in new_facts
            )
            if commentary or retrospective:
                if disclosure and new_facts and (freshness_cue or (high_confidence_status and not explicit_old)):
                    return NoveltyAssessment(
                        "material_update",
                        "commentary_contains_fresh_material_update",
                        facts,
                        new_facts,
                    )
                return NoveltyAssessment(
                    "commentary",
                    "same_story_commentary_without_fresh_material_update",
                    facts,
                    (),
                )
            if new_facts:
                return NoveltyAssessment(
                    "material_update",
                    "material_fact_changed",
                    facts,
                    new_facts,
                )
            return NoveltyAssessment(
                "commentary" if commentary or retrospective else "duplicate",
                "same_story_without_material_new_fact",
                facts,
                (),
            )

        if commentary or retrospective:
            # Headline templates are only a signal.  A commentary article may
            # still pass when its body clearly reports a newly disclosed,
            # material fact rather than merely interpreting known news.
            if not explicit_old and any(f.startswith('guidance_comparison:') for f in facts):
                return NoveltyAssessment('new_fact','source_bound_quarter_guidance_comparison',facts,new_facts)
            from app.alerts.breaking_evidence import extract_event
            event=extract_event(item)
            if (not explicit_old and facts and new_facts and event and event.eligible
                    and event.kind in {'issuer_offering','guidance_range'}
                    and event.quote in (getattr(item,event.evidence_field) or '')):
                return NoveltyAssessment('new_fact','source_bound_financing_or_guidance_increment',facts,new_facts)
            high_confidence_status = any(
                fact in {
                    "status:service_partial_recovery",
                    "status:official_confirmation",
                    "status:company_denial",
                    "status:project_cancelled",
                    "status:force_majeure_notice",
                    "status:contract_awarded",
                    "status:contract_cancelled",
                    "status:regulatory_result",
                    "status:executive_departure",
                    "status:investigation_closed",
                    "status:contract_reaffirmed",
                }
                for fact in facts
            )
            if disclosure and bool(facts) and (freshness_cue or (high_confidence_status and not explicit_old)):
                return NoveltyAssessment(
                    "new_fact",
                    "commentary_contains_fresh_material_disclosure",
                    facts,
                    new_facts,
                )
            return NoveltyAssessment(
                "commentary",
                "commentary_or_retrospective_without_fresh_material_disclosure",
                facts,
                (),
            )

        return NoveltyAssessment(
            "new_fact",
            "first_current_rule_event",
            facts,
            new_facts,
        )


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower())


def _fact_identity(value: str) -> str:
    if not value.startswith("amount:"):
        return value
    match = re.fullmatch(r"amount:(?P<currency>\$|usd\s*|us\$)?(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>billion|million|bn|mm|m)?", value, re.I)
    if not match:
        return value
    scale = {"billion": 10**9, "bn": 10**9, "million": 10**6, "mm": 10**6, "m": 10**6}.get((match.group("unit") or "").lower(), 1)
    number = Decimal(match.group("number")) * scale
    return f"amount:{'USD:' if match.group('currency') else ''}{number.normalize():f}"


def available_at(item: NewsItem) -> datetime:
    """A disclosure is usable only after both publication and local acquisition."""
    return max(v for v in (item.published_at_utc, item.source_updated_at_utc,
                           item.fetched_at_utc, item.persisted_at_utc,
                           item.provider_received_at_utc) if v is not None)


def event_family(fact) -> str:
    if fact.kind in {'guidance_revision','guidance_range'}:
        return 'annual_guidance'
    if fact.kind in {'issuer_offering', 'bond_offering_launch', 'financing_plan'}:
        return 'capital_offering'
    if fact.kind in {'product_production_exit', 'product_deposits_refund'}:
        return 'product_exit'
    if fact.kind in {'service_outage', 'service_recovery'}:
        return 'service_incident'
    return fact.kind


def event_roles(fact, context: dict) -> tuple:
    def entity(name):
        name = re.sub(r'(?:,?\s+(?:Inc\.?|Incorporated|Corp\.?|Corporation|Ltd\.?|Limited|PLC))+$', '', name, flags=re.I)
        return re.sub(r'[^a-z0-9\u4e00-\u9fff]', '', name.casefold())
    def canonical(name):
        for symbol, detail in context.items():
            aliases = detail.get('aliases', [])
            if isinstance(aliases, str):
                aliases = [aliases]
            if any(entity(name) == entity(str(alias)) for alias in [symbol, detail.get('company',''), *aliases] if alias):
                return symbol
        return entity(name)
    return tuple(sorted((role, canonical(name)) for role, name in fact.actors))


def _offering_instrument(fact) -> str:
    text = fact.quote.casefold()
    if re.search(r'\b(?:bond|bonds|notes|debt)\b|债券', text):
        return 'debt'
    if re.search(r'\b(?:stock|shares|equity)\b|股权|股票', text):
        return 'equity'
    return ''


def _parts(fact) -> set[str]:
    numbers = {'two':'2','three':'3','four':'4','five':'5','six':'6','seven':'7','eight':'8','nine':'9','ten':'10'}
    parts={numbers.get(n.casefold(),n) for n in re.findall(r'\b(\d+|two|three|four|five|six|seven|eight|nine|ten)[- ](?:part|tranche)', fact.quote, re.I)}
    if not parts and fact.kind=='issuer_offering' and 'We are offering' in fact.quote:
        rows=re.findall(r'^\$[\d,]+ \d+(?:\.\d+)?% Notes due 20\d{2}$',fact.quote.split('We are offering',1)[0],re.M)
        if len(rows)>=2:parts.add(str(len(rows)))
    return parts


def _maturities(fact) -> set[str]:
    return set(re.findall(r'\b(?:due|maturing in)\s+(20\d{2})\b',fact.quote,re.I))


def _currency(fact) -> str:
    if re.search(r'\beuros?|EUR\b|欧元',fact.quote,re.I):
        return 'EUR'
    return 'USD' if re.search(r'\$|\bUSD\b|美元',fact.quote,re.I) else ''


def _coupons(fact) -> set[str]:
    values=set()
    for match in re.finditer(r'\b(?:fixed )?coupons? (?:from )?(\d+(?:\.\d+)?)%\s*(?:to (\d+(?:\.\d+)?)%)?',fact.quote,re.I):
        values.update(v+'%' for v in match.groups() if v)
    for match in re.finditer(r'\bcoupons? (?:of |at |rate of )(\d+(?:\.\d+)?)%',fact.quote,re.I):
        values.add(match[1]+'%')
    values.update(v+'%' for v in re.findall(r'(\d+(?:\.\d+)?)% Notes due 20\d{2}',fact.quote))
    return values


def event_branch(fact) -> str:
    if event_family(fact)=='annual_guidance':
        return 'annual_guidance'  # A change of publisher/confirmation is not a new financial period.
    if (fact.kind=='company_acquisition' and fact.stage=='reported_talks'
            and re.search(r'\b(?:reopening|resuming|restarting) (?:discussions|talks)\b',fact.quote,re.I)
            and re.search(r'\b(?:earlier|previous) (?:transaction|deal|agreement) (?:was |had been )?(?:unwound|terminated|cancelled)\b',fact.quote,re.I)):
        return 'reopened_talks'
    return fact.stage


def _product_object(fact) -> str | None:
    product=r'([A-Z][\w-]+(?: [A-Z][\w-]+){0,2}?)'
    patterns=[r'(?i:\b(?:end|stop|discontinue|wind[- ]down)\w*)\s+'+product+r'\s+(?i:production)\b',
              r'(?i:\bproduction of)\s+'+product+r'(?=[,.;]|$)',
              r'(?i:\brefund)\s+(?:[“"][^”"]+[”"] of\s+|many\s+|outstanding\s+)?'+product+r'\s+(?i:deposits)\b']
    return next((m[1].casefold() for pattern in patterns if (m:=re.search(pattern,fact.quote))),None)


def event_atoms(fact) -> frozenset[str]:
    """Missing detail is not a new fact or a withdrawal of previously sent terms."""
    from app.alerts.breaking_evidence import money_zh
    atoms={'family:'+event_family(fact)}
    atoms.update('amount:'+money_zh(value) for value in fact.money)
    if event_family(fact)=='capital_offering':
        atoms.add('instrument:'+_offering_instrument(fact))
        if _currency(fact): atoms.add('currency:'+_currency(fact))
        atoms.update('parts:'+v for v in _parts(fact))
        atoms.update('maturity:'+v for v in _maturities(fact))
        atoms.update('coupon:'+v for v in _coupons(fact))
    elif event_family(fact)=='product_exit':
        if _product_object(fact): atoms.add('product:'+_product_object(fact))
        if fact.kind=='product_production_exit': atoms.add('action:production_exit')
        if re.search(r'\brefund\b.{0,80}\bdeposits\b',fact.quote,re.I): atoms.add('action:deposits_refund')
        for match in re.finditer(r'\bby (?P<mid>Mid-)?(?P<year>20\d{2})\b|\b(?:around|by|in) the middle of (?P<middle>20\d{2})\b',fact.quote,re.I):
            atoms.add('deadline:'+('mid-' if match['mid'] or match['middle'] else '')+(match['year'] or match['middle']))
    elif fact.kind=='company_acquisition':
        from app.alerts.material_actions import acquisition_exchange_ratio
        ratio=acquisition_exchange_ratio(fact.quote,dict(fact.actors).get('buyer',''),dict(fact.actors).get('target',''))
        if ratio:atoms.add('exchange_ratio:'+ratio)
    elif fact.kind=='contract_agreement':
        atoms.update('term:'+v.casefold() for v in re.findall(r'\b(?:multi-year|\d+-year)\b',fact.quote,re.I))
    elif fact.kind=='buyback_authorization':
        atoms.add('instrument:preferred' if re.search(r'\bpreferred stock\b',fact.quote,re.I) else 'instrument:shares')
    elif fact.kind=='executive_governance':
        atoms.add('scope:ceo_governance')
    elif fact.kind=='cybersecurity_breach' and fact.stage=='reported_employee_data_disclosure':
        atoms.add('scope:employee_personal_data')
    elif event_family(fact)=='annual_guidance':
        if (scope:=_guidance_scope(fact)):
            atoms.update(('guidance_year:'+scope[0],'guidance_metric:'+scope[1]))
        capex=re.search(r'capital expenditures of (?P<low>\$[\d,.]+ (?:billion|million)) to (?P<high>\$[\d,.]+ (?:billion|million))',fact.quote,re.I)
        if capex:
            atoms.update(('capex_low:'+money_zh(capex['low']),'capex_high:'+money_zh(capex['high'])))
    else:
        atoms.add('bound_claim:'+re.sub(r'\s+',' ',fact.headline).casefold())
    # Source-bound supplemental terms can change an event without changing its
    # principal amount. Missing terms in a shorter reprint are not new facts.
    atoms.update('detail:'+d['key']+':'+d['period']+':'+d['stage']+':'+
                 (format(Decimal(d['value']).normalize(),'f') if d['key'].endswith('_pct') else d['value'])
                 for d in fact.details if d['key'] != 'document_date'
                 and not (fact.kind=='cybersecurity_breach' and fact.stage=='reported_employee_data_disclosure' and d['stage']=='unverified_claim'))
    return frozenset(atoms)


def _guidance_scope(fact) -> tuple[str,str] | None:
    years=set(re.findall(r'full[ -]year\s+(20\d{2})',fact.quote,re.I))
    years.update(re.findall(r'\b(?:guided|raised|increased|lowered|reduced|cut)\s+(?:its\s+)?(20\d{2})\b',fact.quote,re.I))
    metric=next((key for word,key in (('营收','revenue'),('资本开支','capex'),('EBITDA','ebitda')) if word in fact.headline),None)
    return (next(iter(years)),metric) if len(years)==1 and metric else None


def _guidance_direction_conflict(newer, older) -> bool:
    from decimal import Decimal
    from app.alerts.breaking_evidence import money_zh
    def interval(fact):
        if len(fact.money)!=2 or not (fact.kind=='guidance_range' or 'revenue guidance to a range of' in fact.quote):
            return None
        values=tuple(Decimal(money_zh(value).removesuffix('亿美元')) for value in fact.money)
        return values if 0<values[0]<=values[1] else None
    current,previous=interval(newer),interval(older)
    if current is None or previous is None or current==previous:
        return False
    delta=sum(current)-sum(previous)
    return ('上调' in newer.action and delta<=0) or ('下调' in newer.action and delta>=0)


def same_event(left: NewsItem, right: NewsItem, context: dict) -> bool:
    """A local comparison within the original Story; no symbol-only merging."""
    from app.alerts.breaking_evidence import extract_event, money_zh
    a,b = extract_event(left),extract_event(right)
    if not a or not b or not a.eligible or not b.eligible:
        return False
    if event_family(a)!=event_family(b):
        return False
    roles_a,roles_b=event_roles(a,context),event_roles(b,context)
    if roles_a!=roles_b:
        joint_reversal = (a.kind==b.kind=='company_acquisition' and
            any(role=='party_a' for role,_ in (*roles_a,*roles_b)) and
            {name for _,name in roles_a}=={name for _,name in roles_b})
        if not joint_reversal:
            return False
    if event_family(a)=='annual_guidance':
        return bool(_guidance_scope(a) and _guidance_scope(a)==_guidance_scope(b))
    if a.kind == b.kind == 'company_acquisition':
        return True  # Buyer AND target must match, not just one watchlist ticker.
    if a.kind == b.kind == 'executive_governance':
        return True  # Above: both issuer and named executive must match.
    if (a.kind==b.kind=='cybersecurity_breach' and a.stage==b.stage=='reported_employee_data_disclosure'
            and abs((left.published_at_utc-right.published_at_utc).total_seconds())<=7*86400):
        separate_a={d['value'] for d in a.details if d['key']=='separate_incident'}
        separate_b={d['value'] for d in b.details if d['key']=='separate_incident'}
        if separate_a!=separate_b:return False
        return True  # Same company/employee scope; unverified seller counts are not new facts.
    if event_family(a)=='capital_offering':
        instrument = _offering_instrument(a)
        if (a.kind==b.kind=='financing_plan' and not instrument and not _offering_instrument(b)
                and a.stage==b.stage and {money_zh(v) for v in a.money}=={money_zh(v) for v in b.money}
                and abs((left.published_at_utc-right.published_at_utc).total_seconds())<=7*86400):
            return True
        if not instrument or instrument!=_offering_instrument(b):
            return False
        if _currency(a) and _currency(b) and _currency(a)!=_currency(b):
            return False
        if _maturities(a) and _maturities(b) and not (_maturities(a)&_maturities(b)):
            return False
        if left.accession_number and left.accession_number==right.accession_number:
            return True
        if left.url and left.url==right.url:
            return True
        if abs((left.published_at_utc-right.published_at_utc).total_seconds())>7*86400:
            return False
        return bool((_parts(a) and _parts(a)==_parts(b)) or
                    (a.money and {money_zh(v) for v in a.money}=={money_zh(v) for v in b.money}))
    if event_family(a)=='product_exit':
        return bool(_product_object(a) and _product_object(a)==_product_object(b))
    if a.kind=='contract_agreement' and len(a.actors)>1:
        return bool(re.search(r'cloud',a.quote,re.I) and re.search(r'cloud',b.quote,re.I))
    if a.kind==b.kind=='buyback_authorization':
        return bool(a.money and b.money and event_atoms(a)==event_atoms(b))
    if left.url and left.url==right.url:
        return True
    return False


def event_terms(fact) -> tuple:
    """Compare issuer-bound terms, never every incidental dollar/date in a story."""
    from app.alerts.breaking_evidence import money_zh, fact_identity
    if event_family(fact)=='capital_offering':
        return (event_family(fact), _offering_instrument(fact), _currency(fact), tuple(sorted(money_zh(v) for v in fact.money)),
                tuple(sorted(_parts(fact))), tuple(sorted(set(re.findall(r'\b\d+(?:\.\d+)?%',fact.quote)))),
                tuple(sorted(_maturities(fact))))
    if fact.kind=='company_acquisition':
        return (fact.kind,tuple(sorted(money_zh(v) for v in fact.money)))
    if fact.kind=='contract_agreement':
        return (fact.kind,tuple(sorted(money_zh(v) for v in fact.money)),tuple(re.findall(r'\b(?:multi-year|\d+-year)\b',fact.quote,re.I)))
    return fact_identity(fact)


def compare_evidence(item: NewsItem, others: Sequence[NewsItem], *, context: dict,
                     now: datetime, notified_ids: set[str]) -> NoveltyAssessment | None:
    """Latest acquired evidence and notification value are separate decisions."""
    from app.alerts.breaking_evidence import extract_event
    fact=extract_event(item)
    if not fact or not fact.eligible:
        return None
    relations=[];results=[];fresh=event_atoms(fact)
    rank_groups = {
        'capital_offering': {'announced':0,'announced_planned':0,'launched':1,'priced':2,'completed':3},
        'company_acquisition': {'reported_talks':0,'reported_agreement':1,'definitive_agreement':2,'approved':3,'completed':4},
        'product_exit': {'planned':0,'reported_exit':0,'reported_stopped':1},
        'executive_governance': {'reported_investigation':0,'board_investigation':0,'reported_removal_considered':1,'removal_considered':1,'reported_removed':2,'removed':2},
    }
    rank=rank_groups.get(event_family(fact),{})
    observed=[]
    current_branch=event_branch(fact)
    for other in sorted(others,key=lambda value:(value.id,value.content_version())):
        if other.id==item.id or available_at(other)>now or not same_event(item,other,context):
            continue
        previous=extract_event(other);observed.append(other)
        old_stage,new_stage=event_branch(previous),current_branch
        same=fresh.issubset(event_atoms(previous)) and old_stage==new_stage
        authority = other.official_source is True or item.official_source is not True
        later = (other.source_updated_at_utc or other.published_at_utc)>(item.source_updated_at_utc or item.published_at_utc)
        reversed_stages={'denied','cancelled','terminated','termination_agreed','withdrawn','reported_cancelled','reinstated'}
        relation='supports' if same else 'updates'
        guidance_change=event_family(fact)=='annual_guidance' and any(
            (current_values:={v for v in fresh if v.startswith(prefix)}) and
            (prior_values:={v for v in event_atoms(previous) if v.startswith(prefix)}) and
            current_values!=prior_values for prefix in ('amount:','capex_low:','capex_high:'))
        direction_conflict=False
        if guidance_change and item.official_source is True and other.official_source is True:
            if later:
                direction_conflict=_guidance_direction_conflict(previous,fact)
            elif item.published_at_utc>other.published_at_utc:
                direction_conflict=_guidance_direction_conflict(fact,previous)
        if direction_conflict:
            relation='conflicts';results.append(('review_pending','guidance_direction_conflicts_with_prior_range'))
        elif guidance_change and later and authority and previous.kind=='guidance_revision':
            relation='supersedes';results.append(('duplicate','superseded_by_later_known_guidance'))
        elif (guidance_change and not later and item.published_at_utc>other.published_at_utc
                and item.official_source is True and fact.kind=='guidance_revision'):
            relation='updates'
        elif later and authority and old_stage in reversed_stages:
            relation='supersedes';results.append(('duplicate','superseded_by_known_reversal'))
        elif new_stage in reversed_stages and later and authority and old_stage!=new_stage:
            relation='conflicts';results.append(('review_pending','conflicting_event_branches'))
        elif old_stage in rank and new_stage in rank and rank[old_stage]>rank[new_stage] and authority:
            relation='supersedes';results.append(('duplicate','superseded_by_later_known_stage'))
        elif old_stage==new_stage and not same and any(
                (new_values:={v for v in fresh if v.startswith(prefix)}) and
                (old_values:={v for v in event_atoms(previous) if v.startswith(prefix)}) and
                not new_values.issubset(old_values)
                for prefix in ('amount:','coupon:','exchange_ratio:','detail:amount_bound:')):
            relation='conflicts'
            if ((later and authority) or (other.official_source is True and item.official_source is not True)
                    or (fact.kind=='financing_plan' and item.official_source is not True)):
                results.append(('review_pending','conflicting_event_terms'))
        relations.append(dict(article_id=other.id,version=other.content_version(),relation=relation,
                              published_at=other.published_at_utc.isoformat(),available_at=available_at(other).isoformat(),
                              source=other.source,official=other.official_source is True,fact=previous.audit()))
    # The comparison result cannot depend on database/Provider iteration order.
    # Known supersession prevents an obsolete candidate from re-entering outbox;
    # conflicts remain explicitly recorded even when the old candidate is moot.
    order={'superseded_by_known_reversal':0,'superseded_by_later_known_stage':1,
           'superseded_by_later_known_guidance':1,
           'guidance_direction_conflicts_with_prior_range':2,
           'conflicting_event_branches':2,'conflicting_event_terms':3}
    result=min(results,key=lambda value:order[value[1]]) if results else None
    sent=[other for other in observed if other.id in notified_ids]
    if result is None and sent:
        sent_current=[extract_event(other) for other in sent if event_branch(extract_event(other))==current_branch]
        known_atoms=set().union(*(event_atoms(previous) for previous in sent_current))
        if sent_current and fresh.issubset(known_atoms):
            result=('duplicate','same_structured_facts_already_notified')
        else:
            result=('material_update','source_bound_event_terms_or_stage_changed')
    if not result:
        result=('new_fact','first_current_source_bound_event')
    audit=dict(status='evidence_updated' if result[0]=='material_update' else 'latest_acquired_evidence',
               candidate=fact.audit(),relations=relations,checked_at=now.isoformat(),
               coverage='local_acquired_only_no_external_verification',notified_ids=sorted(notified_ids))
    audit['event_branch']=current_branch
    audit['unresolved_conflicts']=[r['article_id'] for r in relations if r['relation']=='conflicts']
    keys=tuple(sorted(set(material_fact_keys(item)) | {'event_stage:'+fact.stage,'event_branch:'+current_branch}))
    return NoveltyAssessment(*result,keys,keys if result[0] in {'new_fact','material_update'} else (),audit)
