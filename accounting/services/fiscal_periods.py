"""الفترات المالية: التحقق والتوليد ومنع التداخل."""
import calendar
import datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from ..models import FiscalPeriod
from django.utils.dateparse import parse_date


def validate_fiscal_period(tenant_id, transaction_date):
    """
    Ensures transaction_date falls within an open fiscal period.
    Raises ValidationError if tenant is missing, date is invalid, or period is closed.
    """
    if tenant_id in (0, None):
        raise ValidationError("لا يمكن التحقق من الفترة المالية: معرف الشركة (tenant_id) غير صالح.")

    if isinstance(transaction_date, str):
        try:
            transaction_date = datetime.datetime.strptime(transaction_date, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            raise ValidationError(f"تاريخ غير صالح: {transaction_date}. يجب أن يكون بصيغة YYYY-MM-DD.")

    if not isinstance(transaction_date, datetime.date):
        raise ValidationError("تاريخ المعاملة غير صالح.")

    period = FiscalPeriod.objects.filter(
        tenant_id=tenant_id,
        start_date__lte=transaction_date,
        end_date__gte=transaction_date,
        status='Open',
        is_closed=False,
    ).first()

    if period:
        return period

    existing_closed = FiscalPeriod.objects.filter(
        tenant_id=tenant_id,
        start_date__lte=transaction_date,
        end_date__gte=transaction_date,
    ).first()

    if existing_closed:
        raise ValidationError(
            f"الفترة المالية «{existing_closed.name}» مغلقة. "
            f"افتحها من إدارة الفترات المالية قبل ترحيل قيود بتاريخ {transaction_date}."
        )

    raise ValidationError(
        f"لا توجد فترة مالية مفتوحة تغطي التاريخ {transaction_date}. "
        f"أنشئ فترة مالية من صفحة إدارة الفترات المالية."
    )


GRANULARITY_MONTHLY = 'monthly'
GRANULARITY_YEARLY = 'yearly'
FISCAL_GRANULARITIES = (GRANULARITY_MONTHLY, GRANULARITY_YEARLY)


def assert_no_period_overlap(tenant_id, start_date, end_date, exclude_pk=None):
    """A2/THA-185 — يمنع فترتين ماليتين تتقاطعان لنفس الشركة.

    تداخل الفترات يجعل القفل بلا معنى: `validate_fiscal_period` تلتقط أول فترة
    تغطّي التاريخ، فتكفي فترة مفتوحة متداخلة لتمرير قيد إلى شهر مُقفَل. النطاق
    محصور بالشركة — فترة شركة أخرى ليست تداخلاً.
    """
    if start_date > end_date:
        raise ValidationError(
            f"تاريخ بداية الفترة ({start_date}) يجب ألا يتجاوز تاريخ نهايتها ({end_date})."
        )
    clash = FiscalPeriod.objects.filter(
        tenant_id=tenant_id,
        start_date__lte=end_date,
        end_date__gte=start_date,
    )
    if exclude_pk is not None:
        clash = clash.exclude(pk=exclude_pk)
    existing = clash.order_by('start_date').first()
    if existing:
        raise ValidationError(
            f"الفترة المطلوبة ({start_date} — {end_date}) تتداخل مع الفترة "
            f"«{existing.name}» ({existing.start_date} — {existing.end_date}). "
            f"الفترات المالية لا تتقاطع."
        )


def _add_months(anchor, months):
    """`anchor` مزاحاً `months` شهراً، ويومُه مقصوصٌ على طول الشهر الهدف.

    والإزاحةُ من **المرساة الأصلية** دائماً لا من الفترة السابقة: بدايةٌ في 31
    كانون الثاني تُقَصّ إلى 28 شباط، ثم الشهرُ الذي يليه 31 آذار لا 28 آذار —
    فلا ينزلق تاريخُ البداية شهراً بعد شهر حتى يصير غيرَ الذي اختاره صاحبُه.
    """
    total = anchor.month - 1 + months
    year = anchor.year + total // 12
    month = total % 12 + 1
    return datetime.date(year, month, min(anchor.day, calendar.monthrange(year, month)[1]))


def _fiscal_ranges(start, granularity):
    """(البداية، النهاية، الاسم) لفترات سنةٍ ماليّةٍ تبدأ من `start`.

    السنةُ المالية اثنا عشر شهراً من تاريخِ بدايتها — وبدايةُ أوّلِ كانون الثاني
    حالةٌ خاصّةٌ منها لا العكس (#213-أ).

    والتسميةُ تقول أين تبدأ الفترةُ فعلاً: `YYYY-MM` للشهرية التي تبدأ أوّلَ
    الشهر (كما كانت حرفاً بحرف)، و`YYYY-MM-DD` لما يبدأ في وسطه — فمدىً من 31
    كانون الثاني إلى 27 شباط أكثرُ أيّامه في شباط، وتسميتُه «2043-01» تكذب على
    من يقرأ القائمة. وللسنوية `FY <سنة>` إن بدأت مع السنة التقويمية، وإلا
    `FY <سنة>/<سنة>` كما تكتبها الدفاترُ التي تبدأ سنتُها في تموز.
    """
    if granularity == GRANULARITY_YEARLY:
        end = _add_months(start, 12) - datetime.timedelta(days=1)
        name = (
            f"FY {start.year}"
            if (start.month, start.day) == (1, 1)
            else f"FY {start.year}/{end.year}"
        )
        yield start, end, name
        return
    for index in range(12):
        period_start = _add_months(start, index)
        period_end = _add_months(start, index + 1) - datetime.timedelta(days=1)
        yield period_start, period_end, (
            f"{period_start.year}-{period_start.month:02d}"
            if period_start.day == 1
            else period_start.isoformat()
        )


def fiscal_year_start(year=None, start=None):
    """تاريخُ بدء السنة المالية — من تاريخٍ صريحٍ أو من سنةٍ تعني أوّلَ كانون الثاني.

    مصدرٌ واحدٌ لتحويل «السنة» إلى تاريخ: بقاؤه في كلّ مستدعٍ كان يعني نسخةً من
    القاعدة في كلّ باب.
    """
    if (year is None) == (start is None):
        raise ValidationError("حدّد سنةَ البدء أو تاريخَه — أحدَهما لا كليهما.")
    if start is not None:
        if isinstance(start, datetime.datetime):
            return start.date()
        if isinstance(start, datetime.date):
            return start
        # ‏`parse_date` **ترفع** `ValueError` لتاريخٍ يطابق الشكل ويستحيل
        # تقويمياً (2026-02-31) ولا تعيد `None` — فبلا هذا الالتقاط يصير
        # الغلطُ المطبعيُّ خطأَ خادمٍ لا رسالةً مفهومة.
        try:
            parsed = parse_date(str(start).strip())
        except ValueError:
            parsed = None
        if parsed is None:
            raise ValidationError(
                f"تاريخ بداية السنة المالية «{start}» غير صالح — الشكل YYYY-MM-DD."
            )
        return parsed
    try:
        return datetime.date(int(year), 1, 1)
    except (TypeError, ValueError):
        raise ValidationError(f"السنة المالية «{year}» ليست رقماً صالحاً.")


def create_fiscal_year(tenant, year=None, granularity=GRANULARITY_MONTHLY, *, start=None):
    """ينشئ فترات السنة المالية — 12 شهراً افتراضياً، أو فترة سنة واحدة.

    الافتراض شهريّ لأن المحاسب يُقفِل شهراً بعد شهر (دفترة · Odoo · Zoho Books
    كلها تُنشئ الأشهر مع السنة)؛ فترةٌ سنوية واحدة تعني أن القفل كل شيء أو لا
    شيء. `granularity='yearly'` تُبقي السلوك القديم (فترة `FY <year>` واحدة).

    #213-أ: `year` تعني «ابدأ أوّلَ كانون الثاني منها»، و`start` تاريخُ بدءٍ
    صريحٌ لمن سنتُه المالية لا تطابق التقويمية (تموز/تموز مثلاً — وهو خيارٌ
    قياسيٌّ في Odoo وXero وZoho Books). يُمرَّر أحدُهما لا كلاهما، والفتراتُ في
    الحالتين اثنتا عشرة فترةً متتاليةً بلا فجوةٍ ولا تداخل.

    idempotent: الفترة الموجودة بنفس المدى تُعاد كما هي؛ أي مدى آخر متداخل
    يُرفض عبر `assert_no_period_overlap`.

    تُرجع دائماً list[FiscalPeriod] مرتّبة بتاريخ البداية.
    """
    if granularity not in FISCAL_GRANULARITIES:
        raise ValidationError(
            f"تفصيل الفترة «{granularity}» غير معروف — المسموح: "
            f"{'، '.join(FISCAL_GRANULARITIES)}."
        )
    ranges = list(_fiscal_ranges(fiscal_year_start(year=year, start=start), granularity))

    periods = []
    with transaction.atomic():
        for period_start, period_end, name in ranges:
            existing = FiscalPeriod.objects.filter(
                tenant=tenant, start_date=period_start, end_date=period_end,
            ).first()
            if existing:
                periods.append(existing)
                continue
            assert_no_period_overlap(tenant.pk, period_start, period_end)
            periods.append(FiscalPeriod.objects.create(
                tenant=tenant,
                name=name,
                start_date=period_start,
                end_date=period_end,
                status='Open',
                is_closed=False,
            ))
    return periods
