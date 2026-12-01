-- 0015: identity-free start-over receipt (2026-11-30).
--
-- Target: MySQL 8.4, default application database.  Apply after 0001-0014.
--
-- The teacher asked for a real "delete my data on the server": after the reset no
-- row may still carry her teacher id, and no deterministic fingerprint of it may
-- remain either.  0014's receipt was keyed by teacher_id, so it both kept that id
-- alive and could not outlive the account it proved.
--
-- Replaced here with an identity-free receipt bound only to the random request id
-- the desktop chose and the keyed digest of its single-purpose token.  It carries
-- no teacher id, no name, no contact and no content, so it survives the account
-- and proves completion without any session (the reset revoked the session).
--
-- `teacher_start_over_receipts` was only ever applied to isolated databases (it
-- has not been deployed), so replacing it loses no production data.
--
-- NOT nullable-ised on purpose: `operations.actor_teacher_id`,
-- `class_promotion_operations.actor_teacher_id` and
-- `weekly_plan_operations.actor_teacher_id` are part of composite primary keys
-- (MySQL forbids NULL there), and `admin_codes.teacher_id` belongs to a code that
-- is *hers*.  Those are private rows of the teacher and are deleted outright by
-- the reset instead; colleagues' rows and class/promotion facts are untouched.
--
-- MySQL DDL auto-commits.  If a statement fails, STOP and record it.

DROP TABLE teacher_start_over_receipts;

CREATE TABLE start_over_receipts (
    request_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    verify_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    result_json JSON NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (request_id),
    CONSTRAINT ck_start_over_receipt_verify_hash
        CHECK (CHAR_LENGTH(verify_hash) = 64)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
