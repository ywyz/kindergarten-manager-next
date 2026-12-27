"""Linux ASGI entry point for the kindergarten service (P3 close joint mode).

Requires ``KGM_P3C_MANIFEST`` plus ``KGM_GARDEN_DATABASE_URL``,
``KGM_GARDEN_PRIVATE_ROOT`` (containing the 32-byte ``master.key``) and
``KGM_GARDEN_ORIGIN``.  The personal feature flag lives in the manifest; a
manifest that disables it makes the garden service refuse to start while
the collaboration side keeps protecting linked teachers.  Runtime checks
are served by the storage layer, never by a client field.
"""

from ..p3_close.service import build_garden_service

service = build_garden_service()
app = service.app
app.state.service = service
app.state.private_root = service.private_root
