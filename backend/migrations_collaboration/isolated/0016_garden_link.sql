-- P3.5 isolated companion table for the old-reset guard.
-- NOT part of the frozen 0015 schema, NOT scanned by the old mysql
-- migrations directory and never created by startup.  Apply once to a
-- brand-new isolated dedicated database after 0001..0015 are installed.
CREATE TABLE garden_links (
    teacher_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    site VARCHAR(64) NOT NULL,
    kindergarten VARCHAR(64) NOT NULL,
    account VARCHAR(64) NOT NULL,
    linked_at BIGINT NOT NULL,
    PRIMARY KEY (teacher_id),
    CONSTRAINT fk_garden_links_teacher FOREIGN KEY (teacher_id)
        REFERENCES teachers(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
