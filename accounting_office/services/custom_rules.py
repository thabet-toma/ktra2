"""التزامات المكتب المخصّصة والأحداث: الصفوف والإنشاء والتعديل والتوليد والتسجيل."""
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounting_office.models import (
    CADENCE_EVENT,
    DEADLINE_CADENCE_CHOICES,
    EVENT_KIND_CHOICES,
    EVENT_KIND_LABELS,
    OBLIGATION_CHANGE_OFFICE_OVERRIDE,
    OBLIGATION_ORIGIN_EVENT,
    OBLIGATION_ORIGIN_LABELS,
    OBLIGATION_ORIGIN_OFFICE,
    OFFICE_CUSTOM_RULE_CADENCE_CHOICES,
    OFFICE_CUSTOM_RULE_KIND_CHOICES,
    RULE_KIND_DAY_OF_NEXT_MONTH,
    RULE_KIND_MONTH_DAY_NEXT_YEAR,
    ClientEvent,
    Obligation,
    OfficeClient,
    OfficeCustomRule,
    OfficeService,
    PeriodTask,
)

from .rule_overrides import (
    _clean_override_number,
    _recompute_for_code,
    _event_obligation_result,
)
from .service_catalog import (
    service_by_code,
    _assert_service_of_tenant,
)
from .obligations import (
    _obligation_defaults,
    _save_due_for_clients,
    _obligation_row,
)
from .office_calendar import (
    schedule_for,
    calendar_context,
    client_services_of,
)
from .foundation import (
    TAX_SYSTEM_KEY,
    can_see_amounts,
    user_display_name,
    _UNSET,
)
from .office_settings import (
    resolve_setting,
    tax_system_label,
)

def _custom_rule_row(row) -> dict:
    """سطرُ التزام مكتبٍ كما يُعرض — بكوده المشتقّ وتسمياته من الثوابت."""
    return {
        "id": row.pk,
        "code": row.code,
        "name": row.name,
        "service": {
            "id": row.service_id,
            "code": row.service.code,
            "name": row.service.name,
        },
        "cadence": row.cadence,
        "cadence_label": dict(DEADLINE_CADENCE_CHOICES).get(row.cadence, ""),
        "rule_kind": row.rule_kind,
        "rule_kind_label": dict(OFFICE_CUSTOM_RULE_KIND_CHOICES).get(row.rule_kind, ""),
        "rule_day": row.rule_day,
        "rule_month": row.rule_month,
        "is_active": row.is_active,
        "origin_label": OBLIGATION_ORIGIN_LABELS.get(OBLIGATION_ORIGIN_OFFICE, ""),
    }


def custom_rules_payload(tenant) -> dict:
    """شاشةُ «التزامات المكتب»: القائمةُ مع اختياراتها — **قراءةٌ لا تزرع شيئاً**.

    والخدماتُ تُقرأ بلا `ensure_default_services`: القراءةُ لا تكتب، وزرعُ الكتالوج
    فعلُ شاشة الخدمات (`GET services/`).
    """
    return {
        "custom_rules": [
            _custom_rule_row(row)
            for row in (
                OfficeCustomRule.objects
                .filter(tenant=tenant)
                .select_related("service")
                .order_by("name", "id")
            )
        ],
        "cadence_choices": [
            {"value": value, "label": label}
            for value, label in OFFICE_CUSTOM_RULE_CADENCE_CHOICES
        ],
        "rule_kind_choices": [
            {"value": value, "label": label}
            for value, label in OFFICE_CUSTOM_RULE_KIND_CHOICES
        ],
        "services": [
            {"id": row.pk, "code": row.code, "name": row.name}
            for row in (
                OfficeService.objects
                .filter(tenant=tenant, is_active=True)
                .order_by("position", "name", "id")
            )
        ],
    }


def _clean_custom_rule_payload(*, cadence, rule_kind, rule_day, rule_month):
    """حدودُ قاعدة المكتب: دوريةٌ تُولّد، ونوعُ قاعدةٍ دوريّ، ويومٌ/شهرٌ في حدّيهما.

    والحدثُ يُرفض برسالته أوّلاً — **قبل فحص العضوية** — لأن دوريات التزام المكتب
    (`OFFICE_CUSTOM_RULE_CADENCE_CHOICES`) خارجها `event` أصلاً، فيأخذ المنادي
    رسالةَ «الحدث يُسجَّل من ملفّ الزبون» لا «دورية غير معروفة».
    """
    if cadence == CADENCE_EVENT:
        raise ValidationError({
            "cadence": "التزامُ المكتب دوريٌّ — والحدثُ يُسجَّل من ملفّ الزبون.",
        })
    if cadence not in {value for value, _label in OFFICE_CUSTOM_RULE_CADENCE_CHOICES}:
        raise ValidationError({"cadence": "دورية غير معروفة."})
    if rule_kind not in {value for value, _label in OFFICE_CUSTOM_RULE_KIND_CHOICES}:
        raise ValidationError({"rule_kind": "نوعُ قاعدة غير معروف لالتزام المكتب."})
    clean_day = _clean_override_number(rule_day, "rule_day", minimum=1, maximum=31)
    clean_month = _clean_override_number(rule_month, "rule_month", minimum=1, maximum=12)
    if rule_kind == RULE_KIND_MONTH_DAY_NEXT_YEAR:
        if clean_month is None or clean_day is None:
            raise ValidationError({
                "rule_day": "«يوم في السنة التالية» يحتاج شهراً ويوماً.",
            })
        return clean_day, clean_month
    if clean_day is None and rule_kind == RULE_KIND_DAY_OF_NEXT_MONTH:
        raise ValidationError({"rule_day": "«يوم في الشهر التالي» يحتاج يوماً."})
    return clean_day, None


def create_custom_rule(
    tenant, *, name, service, cadence, rule_kind, rule_day=None, rule_month=None,
    is_active=True, actor, day=None,
) -> OfficeCustomRule:
    """**التزامٌ خاص بالمكتب**: اسمٌ وخدمةٌ ودوريةٌ وقاعدة — يُولّد كالرسميّ.

    **ويُولَّد فور إنشائه** لزبائن خدمته (`_generate_for_service`): `refresh_office`
    لا يعمل إلا مرّةً في اليوم، فالقاعدةُ المنشأةُ بعد تشغيل اليوم كانت تنتظر الغد.
    و`day` هو يومُ التوليد نفسُه الذي يقرؤه التحديث (افتراضُه `timezone.localdate()`).
    """
    _assert_service_of_tenant(tenant, service)
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValidationError({"name": "اسمُ الالتزام مطلوب."})
    clean_day, clean_month = _clean_custom_rule_payload(
        cadence=cadence, rule_kind=rule_kind, rule_day=rule_day, rule_month=rule_month,
    )
    row = OfficeCustomRule.objects.create(
        tenant=tenant,
        name=clean_name,
        service=service,
        cadence=cadence,
        rule_kind=rule_kind,
        rule_day=clean_day,
        rule_month=clean_month,
        is_active=bool(is_active),
        created_by=actor if getattr(actor, "pk", None) else None,
    )
    if row.is_active:
        _generate_for_service(tenant, service, day=day or timezone.localdate())
    return row


def _generate_for_service(tenant, service, *, day) -> None:
    """يحفظ المستحقَّ لزبائن خدمةٍ واحدة — **بمسار الحفظ نفسه** الذي يقرؤه `refresh_office`.

    الزبائنُ من لهم `ClientService` على هذه الخدمة لم تنتهِ قبل `day`. والحفظُ
    idempotent (القائمُ يُقرأ ولا يُكتب)، فتشغيلُ اليوم بعدها لا يكرّر صفّاً.
    """
    clients = list(
        OfficeClient.objects
        .filter(
            Q(services__ends_on__isnull=True) | Q(services__ends_on__gte=day),
            tenant=tenant,
            services__service=service,
        )
        .select_related("tax_card", "responsible")
        .prefetch_related("services__service", "services__frequencies")
        .distinct()
        .order_by("id"),
    )
    if not clients:
        return
    _save_due_for_clients(
        tenant, clients, day=day, context=calendar_context(tenant, clients),
    )


def update_custom_rule(
    row, *, name=None, service=None, cadence=None, rule_kind=None,
    rule_day=_UNSET, rule_month=_UNSET, is_active=None, actor, day=None,
) -> OfficeCustomRule:
    """تعديلُ التزام مكتبٍ — ويعيد حسابَ غير المقدَّم منه بالدالّة الواحدة.

    **والتعطيلُ لا يمحو شيئاً**: يوقف توليد الفترات الجديدة، وما وُلد يبقى بتاريخه.
    ولقطةُ الاسم والموعد في الالتزام المحفوظ لا تتغيّر بالاسم الجديد — تُحدَّث
    التواريخُ وحدها (`office_override`).

    **وتُولَّد الفتراتُ المستحقّة** (`_generate_for_service`) حين تتبدّل خدمتُها أو
    دوريتُها أو يعود المعطَّلُ إلى التفعيل — لا عند كل تعديل، فتعديلُ اليوم أو الاسم
    لا يفتح فتراتٍ جديدة.
    """
    changed = False
    regenerate = False
    if name is not None:
        clean_name = name.strip()
        if not clean_name:
            raise ValidationError({"name": "اسمُ الالتزام مطلوب."})
        row.name = clean_name
        changed = True
    if service is not None:
        _assert_service_of_tenant(row.tenant, service)
        regenerate = regenerate or service.pk != row.service_id
        row.service = service
        changed = True
    next_cadence = row.cadence if cadence is None else cadence
    next_kind = row.rule_kind if rule_kind is None else rule_kind
    next_day = row.rule_day if rule_day is _UNSET else rule_day
    next_month = row.rule_month if rule_month is _UNSET else rule_month
    clean_day, clean_month = _clean_custom_rule_payload(
        cadence=next_cadence, rule_kind=next_kind,
        rule_day=next_day, rule_month=next_month,
    )
    if (next_cadence, next_kind, clean_day, clean_month) != (
        row.cadence, row.rule_kind, row.rule_day, row.rule_month,
    ):
        regenerate = regenerate or next_cadence != row.cadence
        row.cadence = next_cadence
        row.rule_kind = next_kind
        row.rule_day = clean_day
        row.rule_month = clean_month
        changed = True
    if is_active is not None and bool(is_active) != row.is_active:
        regenerate = regenerate or bool(is_active)
        row.is_active = bool(is_active)
        changed = True
    if not changed:
        return row
    row.save()
    _recompute_for_code(
        row.tenant, row.code, reason=OBLIGATION_CHANGE_OFFICE_OVERRIDE, actor=actor,
    )
    if regenerate and row.is_active:
        _generate_for_service(
            row.tenant, row.service, day=day or timezone.localdate(),
        )
    return row


def enabled_event_kinds(tenant) -> list[dict]:
    """أنواعُ الأحداث المفعّلة بتسمياتها — مصدرُ التحقّق والشاشة واحد."""
    enabled = resolve_setting(tenant, "enabled_event_kinds") or []
    return [
        {"value": key, "label": EVENT_KIND_LABELS.get(key, key)}
        for key, _label in EVENT_KIND_CHOICES
        if key in enabled
    ]


def _active_client_services(client, *, day) -> dict[str, Any]:
    """خدماتُ الزبون **النشطة** بتاريخ الحدث، بمفتاح كود الخدمة."""
    rows: dict[str, Any] = {}
    for row in client_services_of(client):
        if row.starts_on > day:
            continue
        if row.ends_on is not None and day > row.ends_on:
            continue
        rows[row.service.code] = row
    return rows


def _event_obligation(client, *, tenant, event, rule, client_service, context, system):
    """التزامُ حدثٍ واحد: فترتُه يومُ وقوعه، وقاعدتُه سطرُ `days_after_event`."""
    day = event.occurred_on
    result = _event_obligation_result(
        client, rule=rule, occurred_on=day, context=context, system=system,
    )
    if result is None:
        raise ValidationError({
            "kind": f"لا لائحةَ لسنة {day.year} في هذا النظام — لا موعدَ للحدث.",
        })
    task, _task_created = PeriodTask.objects.get_or_create(
        client_service=client_service,
        period_start=day,
        period_end=day,
        defaults={
            "tenant": tenant,
            "client": client,
            "internal_deadline": day,
        },
    )
    obligation, _created = Obligation.objects.get_or_create(
        client_service=client_service,
        rule_code=rule.code,
        period_end=day,
        defaults=_obligation_defaults(
            tenant, client,
            task=task,
            result=result,
            origin=OBLIGATION_ORIGIN_EVENT,
            name=rule.name,
            rule=rule,
            event=event,
        ),
    )
    if (
        obligation.task_id == task.pk
        and result.internal_deadline < task.internal_deadline
    ):
        task.internal_deadline = result.internal_deadline
        task.save(update_fields=["internal_deadline"])
    return obligation


def record_client_event(client, *, kind, occurred_on, note="", actor):
    """**«صار حدث»**: يسجّل الخبرَ ويولّد التزامَه من أسطر اللائحة لهذا النوع.

    الشروطُ قبل الكتابة: النوعُ مفعَّلٌ في إعداد المكتب، والتاريخُ ليس في المستقبل،
    وسطرُ الحدث موجودٌ في لائحة نظام الزبون (وإلا «لا قاعدة»)، وخدمةُ السطر
    نشطةٌ عند الزبون يومَ الحدث (وإلا لا جهةَ تُقدَّم لها).

    والالتزامُ يُولَّد بـ`compute_deadline` نفسها: `legal_date` من `days_after_event`
    (اقتطاعٌ في X ⇒ الالتزام في X+30)، والرسميُّ بسياسة يوم الراحة للنسخة،
    والداخليُّ بأيام الدورية الشهرية ولا يسبق يومَ الحدث.

    **وحدثان في اليوم نفسه بنفس النوع ⇒ التزامٌ واحد** (الفرادةُ القائمة على
    `(خدمة, كود, نهاية الفترة)`)، ويُرجع القائمَ كما هو. ويُرجع `(الحدث, التزاماتُه)`.
    """
    tenant = client.tenant
    enabled = resolve_setting(tenant, "enabled_event_kinds") or []
    if kind not in enabled:
        raise ValidationError({"kind": "نوع الحدث غير مفعّل — فعّله في إعدادات المكتب."})
    if occurred_on is None:
        raise ValidationError({"occurred_on": "تاريخ الحدث مطلوب."})
    if occurred_on > timezone.localdate():
        raise ValidationError({"occurred_on": "تاريخ الحدث لا يكون في المستقبل."})
    system = resolve_setting(tenant, TAX_SYSTEM_KEY, client=client)
    schedule, _estimated = schedule_for(system, occurred_on.year)
    rules = (
        []
        if schedule is None
        else [
            rule
            for rule in schedule.rules.all()
            if rule.cadence == CADENCE_EVENT and rule.event_kind == kind
        ]
    )
    if not rules:
        raise ValidationError({
            "kind": f"لا قاعدة لهذا الحدث في لائحة {tax_system_label(system)}.",
        })
    services_by_code = _active_client_services(client, day=occurred_on)
    for rule in rules:
        if rule.service_code in services_by_code:
            continue
        service = service_by_code(tenant, rule.service_code)
        raise ValidationError({
            "kind": f"الزبون ما عنده خدمة {service.name} نشطة بتاريخ الحدث.",
        })
    context = calendar_context(tenant, [client])
    with transaction.atomic():
        event = ClientEvent.objects.create(
            tenant=tenant,
            client=client,
            kind=kind,
            occurred_on=occurred_on,
            note=(note or "").strip(),
            created_by=actor if getattr(actor, "pk", None) else None,
        )
        obligations = [
            _event_obligation(
                client,
                tenant=tenant,
                event=event,
                rule=rule,
                client_service=services_by_code[rule.service_code],
                context=context,
                system=system,
            )
            for rule in rules
        ]
    return event, obligations


def client_event_row(event, *, client, user, day=None, masked=None) -> dict:
    """سطرُ حدثٍ في ملفّ الزبون — والتزاماتُه بالشكل نفسه الذي يعرضه التبويب.

    و`day`/`masked` يُمرَّران من الحمولة حين تُبنى لأحداثٍ كثيرة: القناعُ يُحسب
    مرّةً للحمولة، واليومُ مرّةً للطلب — فلا استعلامَ مفتاحِ مبالغٍ لكل حدث.
    """
    day = day or timezone.localdate()
    if masked is None:
        masked = user is not None and not can_see_amounts(client.tenant, user)
    return {
        "id": event.pk,
        "kind": event.kind,
        "kind_label": EVENT_KIND_LABELS.get(event.kind, ""),
        "occurred_on": event.occurred_on.isoformat(),
        "note": event.note,
        "created_by_name": user_display_name(event.created_by),
        "created_at": event.created_at.isoformat(),
        "obligations": [
            _obligation_row(
                obligation, day=day, client=client,
                task=obligation.task, masked=masked,
            )
            for obligation in event.obligations.all()
        ],
    }


def client_events_payload(client, *, user, day=None) -> dict:
    """أحداثُ الزبون الأحدثَ وقوعاً أولاً، مع الأنواع المفعّلة لمنتقي التسجيل.

    **والكلفةُ ثابتة**: الأحداثُ استعلامٌ واحد، والتزاماتُها بشغلاتها ومسؤوليها
    **مُجلَبةٌ سلفاً** (`prefetch_related`) — فلا استعلامَ لكل حدثٍ ولا لكل
    التزام. والقناعُ واليومُ يُحسبان مرّةً للحمولة.
    """
    day = day or timezone.localdate()
    masked = user is not None and not can_see_amounts(client.tenant, user)
    events = list(
        client.events
        .select_related("created_by")
        .prefetch_related(
            "obligations__task__assignee",
            "obligations__task__client__responsible",
        )
        .order_by("-occurred_on", "-id")
    )
    return {
        "client": {"id": client.pk, "name": client.name},
        "event_kinds": enabled_event_kinds(client.tenant),
        "events": [
            client_event_row(
                event, client=client, user=user, day=day, masked=masked,
            )
            for event in events
        ],
    }
