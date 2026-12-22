"""خدمات الزبون: الإضافة والدورية والتغيير المؤرَّخ والإيقاف والباقات واقتراح الدورية."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounting_office.models import (
    CLIENT_SERVICE_FREQUENCY_CHOICES,
    CLIENT_SERVICE_STATUS_ACTIVE,
    CLIENT_SERVICE_STATUS_LABELS,
    FREQUENCY_ANNUAL,
    FREQUENCY_BIMONTHLY,
    FREQUENCY_KEYS,
    FREQUENCY_LABELS,
    FREQUENCY_MONTHLY,
    FREQUENCY_ON_DEMAND,
    SERVICE_CODE_ANNUAL_ACCOUNTS,
    SERVICE_CODE_BOOKKEEPING,
    SERVICE_CODE_CONSULTING,
    SERVICE_CODE_PAYROLL,
    SERVICE_CODE_VAT,
    THRESHOLD_KIND_VAT_EXEMPT_DEALER,
    THRESHOLD_KIND_VAT_MONTHLY_REPORTING,
    ClientService,
    ClientServiceFrequency,
    tax_card_choices,
)

from .foundation import (
    TAX_SYSTEM_KEY,
    user_display_name,
    _first_of_month,
)
from .office_calendar import (
    frequency_on,
    _threshold_for,
)
from .service_catalog import (
    office_service_row,
    _PACKAGE_NOT_FOUND,
    _assert_service_of_tenant,
)
from .obligations import _close_pending_last_periods
from .office_settings import resolve_setting

# ── خدمات الزبون: الإضافة والدورية والإيقاف (#273) ─────────────────────────
#: #279/D4: دوريةُ خدمة الرواتب **شهريةٌ أو كل شهرين** — «دورية 102 حسب ملفه»
#: (#264): ملفٌّ شهريٌّ يُقدّم شهرياً، وملفٌّ كلَّ شهرين يُقدّمهما معاً.
PAYROLL_FREQUENCY_ERROR = "دوريةُ الرواتب شهريةٌ أو كل شهرين."
PAYROLL_FREQUENCIES: frozenset[str] = frozenset({FREQUENCY_MONTHLY, FREQUENCY_BIMONTHLY})


def _assert_payroll_frequency(service_code, frequency) -> None:
    """**النقطةُ الوحيدة** التي تحكم دوريةَ الرواتب — يقرؤها مسارا الكتابة.

    الإضافةُ (`_insert_client_service`) وتغييرُ الدورية المؤرَّخة
    (`change_client_service_frequency`) يكتبان صفوفَ الدورية، فلو كُتب الشرطُ في
    أحدهما وحده لمرّت «رُبعيةٌ» من الباب الآخر. ولا حدَّ على خدمةٍ غير الرواتب.
    """
    if service_code == SERVICE_CODE_PAYROLL and frequency not in PAYROLL_FREQUENCIES:
        raise ValidationError({"frequency": PAYROLL_FREQUENCY_ERROR})


def frequency_label(value) -> str:
    """تسميةُ الدورية من ثابت النموذج — الواجهة ترسمها ولا تعرف جدولاً محلياً."""
    return FREQUENCY_LABELS.get(value or "", "")


def frequency_choices() -> list[dict]:
    return [
        {"value": value, "label": label}
        for value, label in CLIENT_SERVICE_FREQUENCY_CHOICES
    ]


def _frequency_row_payload(item) -> dict:
    return {
        "id": item.pk,
        "frequency": item.frequency,
        "frequency_label": frequency_label(item.frequency),
        "effective_from": item.effective_from.isoformat(),
        "suggested": item.suggested or None,
        "created_by_name": user_display_name(item.created_by),
        "created_at": item.created_at,
    }


def client_service_row(row, *, today, frequencies) -> dict:
    """سطرُ خدمة زبون: تواريخُها وحالتُها ودوريتُها **اليوم** وتاريخُ دورياتها.

    الحالةُ `status_on(today)` لا «هل لها `ends_on`»: إيقافٌ بتاريخٍ مستقبليّ
    يبقى نشطاً اليوم، و`is_active` في الحمولة تتبع الحالةَ لا وجودَ التاريخ.
    """
    current = frequency_on(row, today, rows=frequencies)
    status = row.status_on(today)
    return {
        "id": row.pk,
        "service": office_service_row(row.service),
        "starts_on": row.starts_on.isoformat(),
        "ends_on": None if row.ends_on is None else row.ends_on.isoformat(),
        "responsible_from": row.responsible_from.isoformat(),
        "last_period_ours": row.last_period_ours,
        "is_active": status == CLIENT_SERVICE_STATUS_ACTIVE,
        "status": status,
        "status_label": CLIENT_SERVICE_STATUS_LABELS[status],
        "frequency": None if current is None else current.frequency,
        "frequency_label": frequency_label(None if current is None else current.frequency),
        "frequency_from": None if current is None else current.effective_from.isoformat(),
        "frequencies": [_frequency_row_payload(item) for item in frequencies],
    }


def client_services_payload(client, *, user, today=None) -> dict:
    """تبويب «الخدمات»: النشطُ والموقوف، والدوريةُ الحالية وتاريخُ الدوريات.

    `user` **مفتاحيٌّ إلزامي** كسائر دوالّ الحمولة (#272) ولو لم تكن فيها مبالغُ
    اليوم — فنسخةٌ ثانية من التوقيع تفترق عند أول مبلغٍ يُضاف إليها. والمبالغُ
    تبقى في البطاقة والباقات.
    """
    today = today or timezone.localdate()
    rows = (
        client.services
        .select_related("service")
        .prefetch_related("frequencies__created_by")
        .order_by("starts_on", "id")
    )
    return {
        "client": client.pk,
        "today": today.isoformat(),
        "services": [
            client_service_row(
                row, today=today, frequencies=list(row.frequencies.all()),
            )
            for row in rows
        ],
        "frequency_choices": frequency_choices(),
    }


def overlapping_client_service(client, service, starts_on):
    """**قاعدةُ التداخل الوحيدة**: الصفُّ الذي يمنع بدايةً جديدةً لـ(زبون، خدمة).

    يمنع إن كان الصفُّ بلا نهاية (`ends_on is null`) أو امتدّ إلى البداية الجديدة
    أو بعدها (`ends_on >= starts_on`). فالإيقافُ بتاريخٍ مستقبليّ **لا يفتح** الباب
    لفترةٍ متداخلة — كان `ends_on__isnull=True` يفعلها ويصنع تقريرين لشهرٍ واحد.

    ترجع الصفّ المتداخل أو `None`؛ و`add_client_service` يرفض به و
    `apply_package` يتخطّى به بسببٍ مكتوب — قاعدةٌ واحدة لا نسختان.
    """
    return (
        client.services
        .filter(service=service)
        .filter(Q(ends_on__isnull=True) | Q(ends_on__gte=starts_on))
        .order_by("starts_on", "id")
        .first()
    )


def _insert_client_service(
    *, client, service, starts_on, responsible_from, frequency, suggestion, actor,
) -> ClientService:
    """صفُّ خدمةٍ وأولُ صفّ دوريةٍ له في المعاملة نفسها — **موضعُ الإنشاء الوحيد**.

    الدوريةُ والمقترحُ يصلان جاهزين: المنادي (إضافةً أو تطبيقَ باقة) يحسب
    الاقتراح مرّةً واحدة، فلا يُحسب مرّتين ولا يُقرأ السقفُ مرّتين. وشركةُ الخدمة
    تُفحص هنا أيضاً (دفاعٌ في العمق): باقةٌ رُبطت برمجياً بخدمةٍ من كتالوج مكتبٍ
    آخر لا تُنسخ إلى هذا الزبون.
    """
    _assert_service_of_tenant(client.tenant, service)
    # #279: قبل أيّ كتابةٍ — لا صفَّ خدمةٍ يُنشأ ثم يُرفض.
    _assert_payroll_frequency(service.code, frequency)
    with transaction.atomic():
        row = ClientService.objects.create(
            tenant=client.tenant,
            client=client,
            service=service,
            starts_on=starts_on,
            responsible_from=responsible_from,
        )
        ClientServiceFrequency.objects.create(
            client_service=row,
            frequency=frequency,
            effective_from=starts_on,
            suggested=suggestion or "",
            created_by=actor if getattr(actor, "pk", None) else None,
        )
    return row


def add_client_service(
    *, client, service, starts_on=None, responsible_from=None,
    frequency=None, actor=None, today=None,
) -> ClientService:
    """إضافةُ خدمةٍ لزبون — و**أولُ صفّ دوريةٍ** بتاريخ بدئها في المعاملة نفسها.

    الدورية: الممرَّرة، وإلا المقترحة من البطاقة والسقف المؤرَّخ. وإن لم تكن هناك
    مقترحة (غيرُ مسجّلٍ في فلسطين مثلاً) فالطلبُ **يُرفض 400** بطلب اختيارٍ صريح —
    لا تخمينَ نيابةً عن الموظف. و«من أيّ فترةٍ المكتب مسؤول» تُطبَّع أولَ الشهر
    دائماً: المكتبُ مسؤولٌ عن فترةٍ كاملة أو لا.
    """
    today = today or timezone.localdate()
    _assert_service_of_tenant(client.tenant, service)
    if not service.is_active:
        raise ValidationError({"service": "هذه الخدمة معطَّلة في كتالوج المكتب."})
    starts_on = starts_on or today
    responsible_from = _first_of_month(responsible_from or today)
    if overlapping_client_service(client, service, starts_on) is not None:
        raise ValidationError({
            "service": (
                "فترةٌ متداخلةٌ مع صفٍّ قائمٍ لهذه الخدمة — حدّد تاريخاً بعد انتهائه."
            ),
        })

    suggestion, reason = suggest_frequency(client, service.code, starts_on)
    chosen = frequency or suggestion
    if chosen not in FREQUENCY_KEYS:
        if frequency:
            raise ValidationError({"frequency": "دورية غير معروفة."})
        raise ValidationError({"frequency": reason or "اختر دورية الخدمة."})

    return _insert_client_service(
        client=client,
        service=service,
        starts_on=starts_on,
        responsible_from=responsible_from,
        frequency=chosen,
        suggestion=suggestion,
        actor=actor,
    )


def change_client_service_frequency(
    client_service, *, frequency, effective_from, actor=None, today=None,
):
    """**التغييرُ يسري من تاريخٍ ولقدّام**: صفٌّ جديد، ولا يُعدَّل ما قبله أبداً.

    وتاريخٌ مسجَّلٌ سابقاً: يُستبدل صفُّه **فقط** إن كان مستقبلياً بعد اليوم (خطأُ
    إدخالٍ لم يقع بعد)، وإلا فهو تاريخٌ وقع — يُرفض ولا يُعاد كتابته.
    """
    today = today or timezone.localdate()
    if frequency not in FREQUENCY_KEYS:
        raise ValidationError({"frequency": "دورية غير معروفة."})
    # #279: البابُ الثاني لكتابة الدورية — الدوريةُ المؤرَّخة تحكمها القاعدةُ نفسها.
    _assert_payroll_frequency(client_service.service.code, frequency)
    if effective_from is None:
        raise ValidationError({"effective_from": "تاريخ السريان مطلوب."})
    if effective_from < client_service.starts_on:
        raise ValidationError({
            "effective_from": "التغيير لا يسبق بدء الخدمة.",
        })
    if client_service.ends_on is not None and effective_from > client_service.ends_on:
        raise ValidationError({
            "effective_from": "الخدمة موقوفة — لا دوريةَ بعد تاريخ الإيقاف.",
        })
    suggestion, _reason = suggest_frequency(
        client_service.client, client_service.service.code, effective_from,
    )
    created_by = actor if getattr(actor, "pk", None) else None
    with transaction.atomic():
        existing = client_service.frequencies.filter(
            effective_from=effective_from,
        ).first()
        if existing is not None:
            if effective_from <= today:
                raise ValidationError({
                    "effective_from": (
                        "دوريةٌ مسجَّلةٌ في هذا التاريخ — التغيير يسري من تاريخٍ لاحق."
                    ),
                })
            existing.frequency = frequency
            existing.suggested = suggestion or ""
            existing.created_by = created_by
            existing.save(update_fields=["frequency", "suggested", "created_by"])
            return existing
        return ClientServiceFrequency.objects.create(
            client_service=client_service,
            frequency=frequency,
            effective_from=effective_from,
            suggested=suggestion or "",
            created_by=created_by,
        )


def stop_client_service(client_service, *, ends_on, last_period_ours=True) -> ClientService:
    """الإيقافُ يكتب `ends_on` ويُبقي الصفّ — **ولا حذف**: التاريخُ سؤالٌ له جواب.

    وثلاثةُ رفوضٍ قبله: تاريخٌ مطلوب، وصفٌّ موقوفٌ سابقاً (الإيقافُ مرّةٌ واحدة —
    كتابةُ تاريخٍ ثانٍ كانت تمحو الأول بلا أثر)، و`ends_on` يسبق تاريخَ سريان
    دوريةٍ مسجَّلة (فلا دوريةَ تُسجَّل بعد انتهاء الخدمة). والتحقّقُ والكتابةُ في
    معاملةٍ واحدة كالإضافة وتغيير الدورية.

    **و«آخرُ فترةٍ علينا؟» (#275)**: `last_period_ours=False` تعني أن المكتب لا
    يتحمّل آخر فترةٍ في كل سلسلةٍ — فتُكتب على الصفّ (فلا يولّدها «حدّث المكتب»
    أبداً)، **وكلُّ التزامٍ منتظرٍ لها يُعلَّم «مش لازم هالفترة»** بدل أن يبقى
    في الشاشة أبداً. والمنقضي قبلها يبقى: تقريرُ آذار المستحقُّ في نيسان له صفّ.
    """
    if ends_on is None:
        raise ValidationError({"ends_on": "تاريخ الإيقاف مطلوب."})
    if client_service.ends_on is not None:
        raise ValidationError({
            "ends_on": (
                f"الخدمة موقوفةٌ بتاريخ {client_service.ends_on.isoformat()} — "
                "لا إيقافَ ثانٍ."
            ),
        })
    if ends_on < client_service.starts_on:
        raise ValidationError({"ends_on": "الإيقاف لا يسبق بدء الخدمة."})
    latest = client_service.frequencies.order_by("-effective_from").first()
    if latest is not None and ends_on < latest.effective_from:
        raise ValidationError({
            "ends_on": (
                "الإيقاف يسبق تاريخ سريان دوريةٍ مسجَّلة — "
                f"أقربُ سريانٍ {latest.effective_from.isoformat()}."
            ),
        })
    with transaction.atomic():
        client_service.ends_on = ends_on
        client_service.last_period_ours = bool(last_period_ours)
        client_service.save(update_fields=["ends_on", "last_period_ours"])
        if not client_service.last_period_ours:
            _close_pending_last_periods(client_service)
    return client_service


def apply_package(client, package, *, actor=None, today=None) -> dict:
    """تطبيقُ باقةٍ على زبون: **نسخٌ لا ربط** — ويُرجع ما أُضيف وما تُخطّي.

    كلُّ خدمةٍ في الباقة تُفحص: المعطَّلةُ في الكتالوج تُبلَّغ بسببها، والمتداخلةُ
    مع فترةٍ قائمةٍ تُبلَّغ بذلك، والباقي يُنسخ بالدورية المقترحة (`on_demand` إن
    لا اقتراح). والاقتراحُ يُحسب هنا **مرّةً واحدة** ويُسلَّم لـ
    `_insert_client_service` جاهزاً. وتعديلُ الباقة بعدها لا يمسّ الزبون، وتعديلُ
    خدمات الزبون لا يمسّ الباقة — لا حقلَ ربطٍ بينهما.
    """
    if package is None or package.tenant_id != client.tenant_id:
        raise ValidationError({"package": _PACKAGE_NOT_FOUND})
    today = today or timezone.localdate()
    added: list[dict] = []
    skipped: list[dict] = []
    with transaction.atomic():
        for service in package.services.order_by("position", "name", "id"):
            if not service.is_active:
                skipped.append({
                    "service_id": service.pk,
                    "service_name": service.name,
                    "reason": "معطَّلة في كتالوج المكتب",
                })
                continue
            if overlapping_client_service(client, service, today) is not None:
                skipped.append({
                    "service_id": service.pk,
                    "service_name": service.name,
                    "reason": "فترةٌ متداخلةٌ عند الزبون — لم تُمسّ دوريتُها",
                })
                continue
            suggestion, _reason = suggest_frequency(client, service.code, today)
            chosen = suggestion or FREQUENCY_ON_DEMAND
            row = _insert_client_service(
                client=client,
                service=service,
                starts_on=today,
                responsible_from=_first_of_month(today),
                frequency=chosen,
                suggestion=suggestion,
                actor=actor,
            )
            added.append({
                "service_id": service.pk,
                "service_name": service.name,
                "client_service_id": row.pk,
                "frequency": chosen,
            })
    return {"added": added, "skipped": skipped}


# ── اقتراحُ الدورية من البطاقة والسقف المؤرَّخ (#273) ───────────────────────
def _vat_classification(client) -> str:
    card = getattr(client, "tax_card", None)
    return (card.vat_classification if card is not None else "") or ""


def _vat_label(tax_system, value) -> str:
    """تسميةُ تصنيف ق.م **من اختيارات البطاقة** لا من نصٍّ مكتوبٍ هنا."""
    labels = dict(tax_card_choices(tax_system, "vat_classification"))
    return labels.get(value, value or "")


def _suggest_palestinian_vat(client):
    """فلسطين: المسجّل (مرخّص أو معفى) يقدّم دورياً، وغيرُ المسجّل لا تقريرَ له."""
    classification = _vat_classification(client)
    if not classification:
        return None, "البطاقة بلا تصنيف ق.م — أكملها لتُقترح الدورية"
    label = _vat_label("PS", classification)
    if classification in ("licensed", "exempt"):
        return FREQUENCY_MONTHLY, f"فلسطيني · {label} — تقرير ق.م شهريّ"
    return None, f"فلسطيني · {label} — لا تقرير دوري"


def _suggest_israeli_vat(client, on_date):
    """إسرائيل: منشورٌ من المبيعات السنوية مقابل سقف السنة — والسقفُ بياناتٌ مؤرَّخة."""
    classification = _vat_classification(client)
    if not classification:
        return None, "البطاقة بلا تصنيف ق.م — أكملها لتُقترح الدورية"
    label = _vat_label("IL", classification)
    card = getattr(client, "tax_card", None)
    annual_sales = card.annual_sales if card is not None else Decimal("0")
    if classification == "exempt":
        # المعفى يبقى سنوياً، لكن سقفَ עוסק פטור **يُقرأ لا يُترك خاملاً**: تجاوزُه
        # يعني أن التصنيفَ صار موضعَ مراجعة — والسببُ نصٌّ بلا أرقام مبالغ.
        reason = f"إسرائيلي · {label} — הצהרת עוסק פטור سنوية"
        threshold, estimated = _threshold_for(
            "IL", THRESHOLD_KIND_VAT_EXEMPT_DEALER, on_date,
        )
        if threshold is not None and annual_sales > threshold.amount:
            basis = (
                f"تقديري: سقف עוסק פטור لسنة {threshold.year}" if estimated
                else f"سقف עוסק פטור لسنة {threshold.year}"
            )
            reason += f"؛ المبيعات تتجاوز {basis} — راجع التصنيف"
        return FREQUENCY_ANNUAL, reason
    if classification not in ("authorized", "nonprofit"):
        return None, f"إسرائيلي · {label} — تصنيفٌ لا تقريرَ دوري له"

    threshold, estimated = _threshold_for(
        "IL", THRESHOLD_KIND_VAT_MONTHLY_REPORTING, on_date,
    )
    if threshold is None:
        return None, f"إسرائيلي · {label} — لا سقفَ منشوراً لهذه السنة"
    # السببُ **بلا أرقام مبالغ**: السنةُ ونظامُها وتصنيفُها فقط — فلا يحتاج قناعاً.
    basis = f"تقديري: سقف {threshold.year}" if estimated else f"سقف {threshold.year}"
    if annual_sales == 0:
        return (
            FREQUENCY_BIMONTHLY,
            f"إسرائيلي · {label} — {basis}: لا مبيعات سنوية في البطاقة",
        )
    if annual_sales > threshold.amount:
        return (
            FREQUENCY_MONTHLY,
            f"إسرائيلي · {label} — {basis}: المبيعات تتجاوزه ⇒ تقرير شهريّ",
        )
    return (
        FREQUENCY_BIMONTHLY,
        f"إسرائيلي · {label} — {basis}: المبيعات في حدوده ⇒ تقرير كل شهرين",
    )


def suggest_frequency(client, service_code, on_date=None):
    """الدوريةُ المقترحةُ لخدمةٍ عند تاريخ — `(frequency | None, reason: str)`.

    النظامُ من `resolve_setting(... "tax_system", client=client)` — بطاقةُ الزبون لا
    إعدادُ المكتب. والاقتراحُ **اقتراح**: الموظف يؤكّده أو يغيّره، والباقي يُخزَّن
    بتاريخ سريانه.
    """
    on_date = on_date or timezone.localdate()
    code = (service_code or "").strip()
    if code == SERVICE_CODE_PAYROLL:
        return FREQUENCY_MONTHLY, "رواتب — تقريرٌ شهريّ"
    if code == SERVICE_CODE_BOOKKEEPING:
        return FREQUENCY_MONTHLY, "مسك دفاتر — عملٌ شهريّ"
    if code == SERVICE_CODE_ANNUAL_ACCOUNTS:
        return FREQUENCY_ANNUAL, "ميزانية وتدقيق — عملٌ سنويّ"
    if code == SERVICE_CODE_CONSULTING:
        return FREQUENCY_ON_DEMAND, "استشارات ومعاملات — عند الطلب"
    if code != SERVICE_CODE_VAT:
        return FREQUENCY_ON_DEMAND, "خدمةٌ يضيفها المكتب — عند الطلب"

    system = resolve_setting(client.tenant, TAX_SYSTEM_KEY, client=client)
    if system == "PS":
        return _suggest_palestinian_vat(client)
    if system == "IL":
        return _suggest_israeli_vat(client, on_date)
    return None, "لم يُختَر النظام الضريبي بعد — اختره من إعدادات المكتب"


def suggestion_payload(client, service, *, on_date=None) -> dict:
    """حمولةُ نقطة الاقتراح: المقترحُ وسببه واختياراتُ الدوريات — كلها من الخادم."""
    day = on_date or timezone.localdate()
    suggestion, reason = suggest_frequency(client, service.code, day)
    return {
        "service": service.code,
        "service_id": service.pk,
        "service_name": service.name,
        "on": day.isoformat(),
        "frequency": suggestion,
        "frequency_label": frequency_label(suggestion),
        "reason": reason,
        "frequency_choices": frequency_choices(),
    }
