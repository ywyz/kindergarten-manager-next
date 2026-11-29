-- In-app online feedback 2026-11-29 adjustment: administrator reply and a
-- private per-submission receipt.
--
-- Target: MySQL 8.4, default application database (no PostgreSQL schema).
-- Incremental migration: apply after 0001-0010 on the collaboration database
-- that already has feedback_submissions.
--
--   mysql --protocol=TCP -h HOST -u USER -p DBNAME \
--       < backend/migrations_collaboration/mysql/0011_feedback_replies.sql
--
-- Required privileges: ALTER (the one existing table) plus the existing
-- INSERT/SELECT/UPDATE/DELETE/REFERENCES grants.  The service never creates
-- or alters this table at startup.  There is no DROP, no table creation and
-- no data rewrite; every existing row keeps its values (the new columns stay
-- NULL and the submission reads exactly as before), so an old client/old
-- database pair remains compatible.
--
-- Design notes
-- * ``admin_reply`` stores the administrator's teacher-facing reply text.  It
--   is written only by the admin session, and read by the teacher only through
--   the private receipt below.
-- * Replying and changing the processing status stay **independent actions**
--   but share the single existing authority ``status``: its ``resolved`` value
--   is the processed state.  No second boolean/timestamp is introduced, so
--   there can never be two conflicting notions of "processed".  Historical
--   ``new``/``processing``/``resolved`` values are preserved unchanged.
-- * ``receipt_hash`` is a keyed digest of the private per-submission receipt
--   that the submitting desktop keeps.  It is never the receipt itself and it
--   is never returned by a list; a teacher may fetch exactly her own reply and
--   processing status by presenting the receipt, and nothing else.  A bare
--   public submission id can never look anything up.
-- * ``uq_feedback_receipt_hash`` makes that lookup a single-row index probe.
--   MySQL UNIQUE permits any number of NULL rows, so every historical row and
--   every old client that omits the receipt stays valid.  A non-NULL collision
--   (a client reusing its private receipt for a *different* request id) is a
--   controlled 409 at the service layer, never a database 500; a retry of the
--   *same* request id never inserts and therefore never collides.
--
-- Text/limit semantics: ``admin_reply`` uses ``CHAR_LENGTH`` (character
-- count) so a 4000-character Chinese reply is accepted exactly as a
-- 4000-character ASCII one; content and every other bounded text column keep
-- the same ``CHAR_LENGTH`` convention already used from 0007.

-- MySQL 8.4 applies all operations of a single ALTER atomically, so a failed
-- apply cannot leave the table half-migrated.
ALTER TABLE feedback_submissions
    ADD COLUMN admin_reply TEXT CHARACTER SET utf8mb4
        COLLATE utf8mb4_0900_ai_ci NULL,
    ADD COLUMN replied_at DATETIME(6) NULL,
    ADD COLUMN receipt_hash CHAR(64) CHARACTER SET ascii
        COLLATE ascii_bin NULL,
    ADD CONSTRAINT ck_feedback_admin_reply_length
        CHECK (admin_reply IS NULL OR CHAR_LENGTH(admin_reply) BETWEEN 1 AND 4000),
    ADD CONSTRAINT ck_feedback_reply_stamp
        CHECK ((admin_reply IS NULL) = (replied_at IS NULL)),
    ADD CONSTRAINT ck_feedback_receipt_hash
        CHECK (receipt_hash IS NULL OR CHAR_LENGTH(receipt_hash) = 64),
    ADD UNIQUE KEY uq_feedback_receipt_hash (receipt_hash);
