"""P3-close-01 joint protection for the collaboration and kindergarten
services.

Only a controlled synthetic configuration (``KGM_P3C_MANIFEST``) enables
this package; both dedicated databases on one MySQL 8.4 instance then carry
physical anchor rows and the stable-teacher association rows, verified
against the manifest at startup and on every protected runtime decision.
Nothing here relaxes the frozen 0015 scan, the kindergarten 0001..0004
schema or any historical contract.
"""
