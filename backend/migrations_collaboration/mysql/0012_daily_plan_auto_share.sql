-- 0012: idempotent daily-plan auto-share (2026-11-30).
--
-- Target: MySQL 8.4, default application database.  Apply after 0001-0011 to the
-- isolated collaboration database.
--
-- A teacher's editor auto-shares the current daily plan.  The existing library
-- route is a plain "publish" (every call creates a new activity), which turns a
-- leave/reopen, a plan switch or a lost response into a duplicate activity and
-- version.  This slice adds the stable identity that makes the *same* share
-- addressable across those retries:
--
--   * share_uid   -- server-derived opaque id for (author teacher, local plan).
--                    The client never supplies it; it is computed from the
--                    authenticated principal and the teacher's own plan id, so
--                    two different teachers or two different plans cannot collide
--                    and a forged id is impossible.
--   * share_rev   -- the monotonically increasing share revision (the local
--                    plan's content version).  A retry of the same revision or
--                    the same content is a no-op; a newer revision appends one
--                    version row; an older revision never rolls the order back.
--
-- Both columns are NULL on every row that predates this slice (and on ordinary
-- manual publishes), so already-deployed activities are untouched and behave
-- exactly as before.  MySQL UNIQUE allows any number of NULLs, so the unique
-- key below only constrains rows that really carry a share identity.
--
-- MySQL DDL auto-commits.  If any statement fails, STOP; record the first failed
-- statement and the objects already created.  Do not rerun blindly and do not
-- drop shared objects.  This migration only ADDs nullable columns and one index;
-- it never rewrites existing data.

ALTER TABLE library_activities
    ADD COLUMN share_uid CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    ADD COLUMN share_rev INT NULL,
    ADD CONSTRAINT ck_library_share_rev
        CHECK (share_rev IS NULL OR share_rev >= 1),
    ADD CONSTRAINT uq_library_share_uid
        UNIQUE KEY (share_uid),
    ADD KEY ix_library_share_author
        (author_teacher_id, school_id, share_uid);
