"""جسر `import_file` إلى `core.hooks` — يُسجَّل عند الإقلاع (`AppConfig.ready`).

إثراء ملخّص رحلة الاستيراد: يفحص الترخيص أولاً (fail-closed)، ثم ينادي
`attach_file_progress`. الذي يقطع الرابط هو السجلّ في `core/hooks.py` (`logistics`
يستدعيه ولا يعرف `import_file`)، واستيراد `attach_file_progress` كسولٌ لتأجيل تحميل
`services` عند الإقلاع فقط.
"""


def import_journey_enricher(summary, tenant) -> None:
    from core.modules import module_enabled

    if not module_enabled(tenant, "import_file"):
        return

    from .services import attach_file_progress

    attach_file_progress(summary, tenant)


def register_hooks():
    from core.hooks import register_import_journey_enricher

    register_import_journey_enricher(import_journey_enricher)
