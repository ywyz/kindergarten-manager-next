-- 0013: detach authorship on a teacher's own "start over" (2026-11-30).
--
-- Target: MySQL 8.4, default application database.  Apply after 0001-0012 to the
-- isolated collaboration database.
--
-- A teacher resetting her data must be able to detach from content that stays
-- shared: a published library activity keeps its body and every version, and a
-- shared weekly confirmation keeps its content for the other teachers, but the
-- *personal link* (author / confirmer id) must be removable.  Renaming the
-- teacher row does not detach anything — the id is still the same id — so the
-- columns become nullable and the display name is preserved in a snapshot.
--
--   * library_activities.author_teacher_id           -> NULL allowed
--   * library_activities.author_name_snapshot        -> new, keeps the label the
--                                                       detail view shows once
--                                                       the id is gone
--   * weekly_plan_confirmations.confirmed_by         -> NULL allowed
--
-- Every existing row keeps its current id, so nothing changes for anyone who has
-- not reset.  MySQL allows a NULL in a composite foreign key and skips the FK
-- check for it, so a detached row cannot accidentally point at another teacher.
--
-- MySQL DDL auto-commits.  If any statement fails, STOP; record the first failed
-- statement and the objects already created.  Do not rerun blindly.  There is no
-- UPDATE of existing business values here: only nullability and one new column.

ALTER TABLE library_activities
    MODIFY COLUMN author_teacher_id CHAR(32)
        CHARACTER SET ascii COLLATE ascii_bin NULL,
    ADD COLUMN author_name_snapshot VARCHAR(120) NULL AFTER author_teacher_id;

ALTER TABLE weekly_plan_confirmations
    MODIFY COLUMN confirmed_by CHAR(32)
        CHARACTER SET ascii COLLATE ascii_bin NULL;
