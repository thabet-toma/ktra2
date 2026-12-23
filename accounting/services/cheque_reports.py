"""تقارير الشيكات: المحفظة وآجال الاستحقاق وتصنيف المتأخرات."""
import logging

from decimal import Decimal
from django.utils import timezone

logger = logging.getLogger(__name__)


# T-CHQ2 — محفظة الشيكات: الحالات التي ما تزال الورقة فيها «في اليد»
# (لم تُحصَّل ولم تُردّ ولم تُسوَّ) هي وحدها ما يشكّل رصيد المحفظة.
CHEQUE_OPEN_STATUSES = ('Draft', 'Received', 'Under_Collection', 'Bounced')

CHEQUE_DUE_BUCKETS = (
    ('overdue', 'متأخرة'),
    ('due_7', 'تستحق خلال 7 أيام'),
    ('due_30', 'تستحق خلال 30 يوماً'),
    ('later', 'لاحقاً'),
    ('no_due_date', 'بلا تاريخ استحقاق'),
)


def _cheque_due_bucket(due_date, today):
    """يصنّف تاريخ الاستحقاق إلى دلو واحد — مصدر واحد للواجهة والتقارير."""
    if due_date is None:
        return 'no_due_date'
    delta = (due_date - today).days
    if delta < 0:
        return 'overdue'
    if delta <= 7:
        return 'due_7'
    if delta <= 30:
        return 'due_30'
    return 'later'


def cheque_wallet(tenant_id: int, *, today=None) -> dict:
    """T-CHQ2 — محفظة الشيكات: أين مال الشيكات المفتوحة الآن وما يستحق قريباً.

    كانت شاشة الشيكات قائمة صفوف فقط، فلا أحد يعرف كم في اليد ولا ما تأخّر.
    التجميعة على مستوى الشركة (لا تسرّب بين الشركات) وبالحالة وبتاريخ
    الاستحقاق، لكل اتجاه على حدة، و`net_open` = وارد مفتوح − صادر مفتوح.
    """
    import datetime as _dt
    from ..models import Cheque

    today = today or timezone.localdate()
    rows = list(
        Cheque.objects
        .filter(tenant_id=tenant_id, status__in=CHEQUE_OPEN_STATUSES)
        .values_list('direction', 'status', 'due_date', 'amount')
    )

    def side(direction):
        mine = [r for r in rows if r[0] == direction]
        by_status: dict[str, list] = {}
        by_due: dict[str, list] = {}
        for _dir, status, due_date, amount in mine:
            by_status.setdefault(status, []).append(amount or Decimal('0'))
            by_due.setdefault(_cheque_due_bucket(due_date, today), []).append(
                amount or Decimal('0'))
        total = sum((a for _d, _s, _dd, a in mine), Decimal('0'))
        return {
            'open_total': str(Decimal(total).quantize(Decimal('0.01'))),
            'open_count': len(mine),
            'buckets': [
                {
                    'status': status,
                    'count': len(amounts),
                    'amount': str(sum(amounts, Decimal('0')).quantize(Decimal('0.01'))),
                }
                for status, amounts in sorted(by_status.items())
            ],
            'due_buckets': [
                {
                    'key': key,
                    'label': label,
                    'count': len(by_due.get(key, [])),
                    'amount': str(
                        sum(by_due.get(key, []), Decimal('0')).quantize(Decimal('0.01'))),
                }
                for key, label in CHEQUE_DUE_BUCKETS
            ],
        }

    incoming, outgoing = side('Incoming'), side('Outgoing')
    net = Decimal(incoming['open_total']) - Decimal(outgoing['open_total'])
    logger.info(
        "cheque_wallet: tenant=%s incoming=%s outgoing=%s",
        tenant_id, incoming['open_total'], outgoing['open_total'],
    )
    return {
        'as_of': today.isoformat(),
        'incoming': incoming,
        'outgoing': outgoing,
        'net_open': str(net.quantize(Decimal('0.01'))),
    }


#: CHQ-3 — أفق جدول الاستحقاق: 90 يوماً أسبوعاً بأسبوع.
CHEQUE_MATURITY_HORIZON_DAYS = 90


def cheque_maturity_timeline(tenant_id: int, *, today=None,
                             horizon_days: int = CHEQUE_MATURITY_HORIZON_DAYS) -> dict:
    """CHQ-3 — خطّ زمني مؤرَّخ للشيكات المفتوحة، بصافٍ تراكمي يُظهر أثر السيولة.

    `cheque_wallet` يجيب «كم في اليد ومتى تقريباً» بدلاء (متأخر/7/30/لاحقاً)؛
    هذا يجيب سؤالاً آخر لم يكن لأحد: **ماذا يبقى في يدي أسبوعاً بعد أسبوع**
    إذا حُصِّل كل وارد وصُرف كل صادر في موعده. الصافي التراكمي هو الجواب —
    انقلابه إلى السالب في أسبوعٍ ما هو الإنذار الذي يشتري به المالك وقتاً.

    الصفوف: `overdue` (كل ما فات موعده — لا يُسقَط، فالمال المتأخر ما زال
    مستحقاً)، ثم أسبوع لكل سبعة أيام حتى الأفق **بما فيها الأسابيع الفارغة**
    (خطٌّ زمني بثقوب لا يُقرأ)، ثم `beyond` لما بعد الأفق كي لا يختفي مالٌ
    مؤرَّخ بلا ذكر. الشيكات بلا تاريخ استحقاق تعود في `undated` منفصلةً: لا
    موضع لها على خطّ زمني، وحشرها في أي أسبوع كذبة.

    المفتوح هنا هو `CHEQUE_OPEN_STATUSES` نفسه الذي تقرأه المحفظة — رقم واحد
    بصيغة واحدة، فلا تفترق شاشتان على المبلغ ذاته.
    """
    import datetime as _dt
    from ..models import Cheque

    today = today or timezone.localdate()
    horizon_end = today + _dt.timedelta(days=horizon_days)
    week_count = -(-(horizon_days + 1) // 7)

    rows_src = (
        Cheque.objects
        .filter(tenant_id=tenant_id, status__in=CHEQUE_OPEN_STATUSES)
        .values_list('direction', 'due_date', 'amount')
    )

    def blank():
        return {'incoming': Decimal('0'), 'incoming_count': 0,
                'outgoing': Decimal('0'), 'outgoing_count': 0}

    buckets = {'overdue': blank(), 'beyond': blank(), 'no_due_date': blank()}
    for index in range(1, week_count + 1):
        buckets[f'w{index}'] = blank()

    for direction, due_date, amount in rows_src:
        if due_date is None:
            key = 'no_due_date'
        elif due_date < today:
            key = 'overdue'
        elif due_date > horizon_end:
            key = 'beyond'
        else:
            key = f'w{((due_date - today).days // 7) + 1}'
        side = 'outgoing' if direction == 'Outgoing' else 'incoming'
        buckets[key][side] += Decimal(str(amount or 0))
        buckets[key][f'{side}_count'] += 1

    def week_span(index):
        start = today + _dt.timedelta(days=7 * (index - 1))
        return start, min(start + _dt.timedelta(days=6), horizon_end)

    spans = [('overdue', 'متأخرة', None, today - _dt.timedelta(days=1))]
    spans += [(f'w{i}', f'الأسبوع {i}', *week_span(i)) for i in range(1, week_count + 1)]
    spans.append(('beyond', f'بعد {horizon_days} يوماً',
                  horizon_end + _dt.timedelta(days=1), None))

    def money(value):
        return str(Decimal(value).quantize(Decimal('0.01')))

    rows, cumulative = [], Decimal('0')
    for key, label, start, end in spans:
        bucket = buckets[key]
        net = bucket['incoming'] - bucket['outgoing']
        cumulative += net
        rows.append({
            'key': key, 'label': label, 'from': start, 'to': end,
            'incoming': money(bucket['incoming']),
            'incoming_count': bucket['incoming_count'],
            'outgoing': money(bucket['outgoing']),
            'outgoing_count': bucket['outgoing_count'],
            'net': money(net),
            'cumulative_net': money(cumulative),
        })

    undated = buckets['no_due_date']
    logger.info(
        "cheque_maturity_timeline: tenant=%s horizon=%s weeks=%s final_net=%s",
        tenant_id, horizon_days, week_count, money(cumulative),
    )
    return {
        'as_of': today.isoformat(),
        'horizon_days': horizon_days,
        'rows': rows,
        'undated': {
            'key': 'no_due_date', 'label': 'بلا تاريخ استحقاق',
            'incoming': money(undated['incoming']),
            'incoming_count': undated['incoming_count'],
            'outgoing': money(undated['outgoing']),
            'outgoing_count': undated['outgoing_count'],
            'net': money(undated['incoming'] - undated['outgoing']),
        },
    }
