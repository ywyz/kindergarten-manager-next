-- P3d-01 personal online daily records for synthetic isolated profiles.
-- Additive only. Apply after 0003 into a fresh dedicated MySQL 8.4 target.
-- Every statement is CREATE TABLE. No historical table is altered.
CREATE TABLE kg_personal_epoch (
  teacher VARCHAR(64) PRIMARY KEY, epoch VARCHAR(32) NOT NULL,
  hmac_key CHAR(64) NOT NULL, updated_at BIGINT NOT NULL,
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_personal_plan (
  plan_id CHAR(32) PRIMARY KEY, teacher VARCHAR(64) NOT NULL,
  site VARCHAR(64) NOT NULL, kindergarten VARCHAR(64) NOT NULL,
  profile_id VARCHAR(64) NOT NULL, class_id VARCHAR(64) NOT NULL,
  editor_generation BIGINT NOT NULL, plan_date CHAR(10) NOT NULL,
  head BIGINT NOT NULL, deleted BOOLEAN NOT NULL, is_work_day BOOLEAN NOT NULL,
  created_at BIGINT NOT NULL,
  UNIQUE KEY uq_personal_plan_scope (site, kindergarten, teacher, profile_id,
    class_id, editor_generation, plan_date),
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_personal_version (
  plan_id CHAR(32) NOT NULL, version BIGINT NOT NULL,
  baseline BIGINT NOT NULL, op_no VARCHAR(32) NOT NULL,
  content_fp CHAR(64) NOT NULL, size BIGINT NOT NULL, body MEDIUMTEXT NOT NULL,
  deleted BOOLEAN NOT NULL, created_at BIGINT NOT NULL,
  PRIMARY KEY (plan_id, version),
  UNIQUE KEY uq_personal_version_op (plan_id, op_no),
  FOREIGN KEY (plan_id) REFERENCES kg_personal_plan(plan_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_personal_change (
  position BIGINT NOT NULL AUTO_INCREMENT,
  plan_id CHAR(32) NOT NULL, teacher VARCHAR(64) NOT NULL,
  plan_date CHAR(10) NOT NULL, version BIGINT NOT NULL,
  baseline BIGINT NOT NULL, op_no VARCHAR(32) NOT NULL,
  content_fp CHAR(64) NOT NULL, size BIGINT NOT NULL,
  kind VARCHAR(16) NOT NULL, created_at BIGINT NOT NULL,
  PRIMARY KEY (position),
  UNIQUE KEY uq_personal_change_version (plan_id, version),
  KEY ix_personal_change_feed (teacher, position),
  CONSTRAINT ck_personal_change_kind CHECK (kind IN ('upsert', 'delete')),
  FOREIGN KEY (plan_id) REFERENCES kg_personal_plan(plan_id),
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_personal_op (
  teacher VARCHAR(64) NOT NULL, op_no VARCHAR(32) NOT NULL,
  plan_id CHAR(32) NOT NULL, plan_date CHAR(10) NOT NULL,
  kind VARCHAR(16) NOT NULL, origin VARCHAR(16) NOT NULL,
  baseline BIGINT NOT NULL,
  result_version BIGINT NOT NULL, content_fp CHAR(64) NOT NULL,
  position BIGINT NOT NULL, created_at BIGINT NOT NULL,
  PRIMARY KEY (teacher, op_no),
  CONSTRAINT ck_personal_op_kind CHECK (kind IN ('upsert', 'delete')),
  CONSTRAINT ck_personal_op_origin CHECK (origin IN
    ('legacy_seed', 'legacy_save', 'personal_create', 'personal_update', 'delete')),
  FOREIGN KEY (plan_id) REFERENCES kg_personal_plan(plan_id),
  FOREIGN KEY (position) REFERENCES kg_personal_change(position),
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
