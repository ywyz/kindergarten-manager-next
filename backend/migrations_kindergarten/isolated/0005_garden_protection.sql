-- P3 close joint protection for the kindergarten database.
-- Additive isolated tables only: the formal mysql scan directory is
-- unchanged and startup never creates tables.  Installed explicitly after
-- 0001..0004 by the p3_close installer.  kg_garden_link is the authoritative
-- stable-teacher association row and kg_garden_anchor is this database
-- physical anchor, both signed together with the manifest.
CREATE TABLE kg_garden_link (
    teacher_ref CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    account VARCHAR(64) NOT NULL,
    account_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    site VARCHAR(64) NOT NULL,
    kindergarten VARCHAR(64) NOT NULL,
    teacher VARCHAR(64) NOT NULL,
    profile_id VARCHAR(64) NOT NULL,
    generation CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    manifest_fp CHAR(64) NOT NULL,
    linked_at BIGINT NOT NULL,
    PRIMARY KEY (teacher_ref),
    UNIQUE KEY uq_kg_garden_link_account (account_id),
    CONSTRAINT fk_kg_garden_link_account FOREIGN KEY (account)
        REFERENCES kg_account(account) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_garden_anchor (
    anchor_id CHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    generation CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    manifest_fp CHAR(64) NOT NULL,
    instance_uuid VARCHAR(36) NOT NULL,
    db_name VARCHAR(128) NOT NULL,
    links_fp CHAR(64) NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (anchor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
