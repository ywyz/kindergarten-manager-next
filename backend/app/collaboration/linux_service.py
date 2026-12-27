"""Linux ASGI entry point for the online collaboration service.

Startup requires an existing, absolute, link-free, self-owned, private
``KGM_COLLAB_PRIVATE_ROOT`` directory (never created here).  Configuration
is read from ``KGM_COLLAB_*`` env only.  When ``KGM_P3C_MANIFEST`` names the
controlled manifest the joint P3-close protection is attached explicitly
and the approved extension is verified; without it the frozen independent
0015 contract applies unchanged.  Errors never include the configuration
value.
"""

from __future__ import annotations

import os

from .lifecycle import build_collaboration_service, validate_private_root

_private_root = validate_private_root()
_protection = None
if os.environ.get("KGM_P3C_MANIFEST", "").strip():
    from ..p3_close.service import build_protection

    _protection = build_protection()
service = build_collaboration_service(private_root=_private_root,
                                      protection=_protection)
app = service.app
app.state.service = service
app.state.private_root = _private_root
