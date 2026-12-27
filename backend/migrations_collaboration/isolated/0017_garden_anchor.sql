-- P3 close joint protection anchor for the collaboration database.
-- Additive isolated table only: the formal mysql scan directory never sees
-- this file and the strict 0015 classification stays unchanged for the
-- plain independent startup.  Installed explicitly beside 0016 by the
-- p3_close installer, never at startup, never dropped here.
CREATE TABLE garden_anchor (
    anchor_id CHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    generation CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    manifest_fp CHAR(64) NOT NULL,
    instance_uuid VARCHAR(36) NOT NULL,
    db_name VARCHAR(128) NOT NULL,
    links_fp CHAR(64) NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (anchor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
