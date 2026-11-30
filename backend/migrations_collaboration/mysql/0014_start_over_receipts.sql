-- 0014: a completion receipt for a teacher's own "start over" (2026-11-30).
--
-- Target: MySQL 8.4, default application database.  Apply after 0001-0013.
--
-- The reset may commit on the service while its HTTP response is lost.  The
-- desktop then still holds only its *request id*, and every further call with the
-- old session answers 401 because that session was just revoked — which must not
-- be treated as success.  This table lets the desktop prove completion instead:
--
--   * it is written in the same transaction as the reset, keyed by the teacher's
--     stable id and the request id the desktop chose;
--   * it stores the request fingerprint (so a *different* request id is not
--     accepted as this one) and the opaque result the desktop will verify — never
--     a name, token, contact value or content;
--   * it survives the reset, so a later authenticated retry can read it and the
--     desktop can then safely finish its local reset.
--
-- The row is private to one teacher: no enumeration, no cross-teacher read.
--
-- MySQL DDL auto-commits.  If this fails, STOP and record the first statement and
-- the objects already created.

CREATE TABLE teacher_start_over_receipts (
    teacher_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    request_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    request_fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    verify_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    result_json JSON NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (teacher_id, request_id),
    CONSTRAINT ck_start_over_fingerprint
        CHECK (CHAR_LENGTH(request_fingerprint) = 64),
    CONSTRAINT ck_start_over_verify_hash
        CHECK (CHAR_LENGTH(verify_hash) = 64)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
