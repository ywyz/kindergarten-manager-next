-- 0010: school activity library (园本活动库, 2026-11-29).
--
-- Target: MySQL 8.4, default application database (no PostgreSQL schema).
-- Apply after 0001-0009 to the isolated collaboration database.  The school,
-- class and teacher rows remain owned by the earlier collaboration slices.
--
-- Three new tables hold one activity, its append-only revisions and the
-- projected shared sections of each revision.  Only the five shared sections'
-- public fields are ever written: local draft text, class/term/date context,
-- photos, children data, raw lesson plans and AI dialogue never enter this
-- schema.  `search_text` is derived on the server from exactly the published
-- section text, so a keyword search can match shared body text only.
--
-- MySQL DDL auto-commits.  If any statement fails, STOP; record the first
-- failed statement and the objects already created.  Do not rerun blindly and
-- do not drop shared objects; only an authorized operator may inspect or clean
-- this isolated test database.  There is no ALTER of an existing table and no
-- data rewrite, so already-deployed rows are untouched.

CREATE TABLE library_activities (
    id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    school_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    author_teacher_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    status VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    current_version_no INT NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    withdrawn_at DATETIME(6) NULL,
    PRIMARY KEY (id),
    KEY ix_library_activity_school_status (school_id, status, updated_at),
    KEY ix_library_activity_author_school (author_teacher_id, school_id),
    CONSTRAINT fk_library_activity_school
        FOREIGN KEY (school_id)
        REFERENCES schools(id) ON DELETE RESTRICT,
    CONSTRAINT fk_library_activity_author_school
        FOREIGN KEY (author_teacher_id, school_id)
        REFERENCES teachers(id, school_id) ON DELETE RESTRICT,
    CONSTRAINT ck_library_activity_status
        CHECK (status IN ('published', 'withdrawn')),
    CONSTRAINT ck_library_activity_version
        CHECK (current_version_no >= 1),
    CONSTRAINT ck_library_activity_withdrawn
        CHECK (
            (status = 'withdrawn' AND withdrawn_at IS NOT NULL)
            OR (status = 'published' AND withdrawn_at IS NULL)
        )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE library_activity_versions (
    activity_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    version_no INT NOT NULL,
    title VARCHAR(120) NOT NULL,
    age_band VARCHAR(8) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    summary VARCHAR(1000) NULL,
    tags_json JSON NOT NULL,
    teaching_tip TEXT NULL,
    published_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (activity_id, version_no),
    KEY ix_library_version_age_band (age_band, published_at),
    CONSTRAINT fk_library_version_activity
        FOREIGN KEY (activity_id)
        REFERENCES library_activities(id) ON DELETE CASCADE,
    CONSTRAINT ck_library_version_no CHECK (version_no >= 1),
    CONSTRAINT ck_library_version_age_band
        CHECK (age_band IN ('small', 'middle', 'large')),
    CONSTRAINT ck_library_version_title
        CHECK (CHAR_LENGTH(title) BETWEEN 1 AND 120),
    CONSTRAINT ck_library_version_summary
        CHECK (summary IS NULL OR CHAR_LENGTH(summary) BETWEEN 1 AND 1000)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE library_activity_sections (
    activity_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    version_no INT NOT NULL,
    section_code VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    section_title VARCHAR(40) NOT NULL,
    content_json JSON NOT NULL,
    content_schema_version INT NOT NULL DEFAULT 1,
    search_text TEXT NOT NULL,
    PRIMARY KEY (activity_id, version_no, section_code),
    KEY ix_library_section_code (section_code),
    CONSTRAINT fk_library_section_version
        FOREIGN KEY (activity_id, version_no)
        REFERENCES library_activity_versions(activity_id, version_no)
        ON DELETE CASCADE,
    CONSTRAINT ck_library_section_code
        CHECK (
            section_code IN (
                'morning_games', 'morning_talk', 'group_activity',
                'post_group_games', 'afternoon_outdoor'
            )
        ),
    CONSTRAINT ck_library_section_title
        CHECK (CHAR_LENGTH(section_title) BETWEEN 1 AND 40),
    CONSTRAINT ck_library_section_schema
        CHECK (content_schema_version = 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
