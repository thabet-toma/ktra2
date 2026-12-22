"""جسور `bridge` إلى `core.hooks` — تُسجَّل عند الإقلاع (`BridgeConfig.ready`).

- مزوّد دور المرآة: يقرأ `users/<id>` من `FirestoreMirrorDoc` لـ`core.user_roles`.
- كاتب الإشعارات: ينشئ وثيقة `notifications/<uuid>` لـ`hr.notify`.
"""
import uuid


def mirror_role_provider(user):
    from .models import FirestoreMirrorDoc

    doc = FirestoreMirrorDoc.objects.filter(path=f"users/{user.pk}").first()
    if doc and isinstance(doc.data, dict) and doc.data.get("role"):
        return str(doc.data["role"]).strip()
    return None


def write_notification(*, tenant_id, collection, data):
    from .models import FirestoreMirrorDoc

    FirestoreMirrorDoc.objects.create(
        path=f'{collection}/{uuid.uuid4().hex}',
        tenant_id=tenant_id,
        data=data,
    )


def register_hooks():
    from core.hooks import register_mirror_role_provider, register_notification_writer

    register_mirror_role_provider(mirror_role_provider)
    register_notification_writer(write_notification)
