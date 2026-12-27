-- P2.4/P3.3 kindergarten offline scope, permission objects and separated
-- operation receipts.  Additive only: 0001/0002 tables and bytes stay
-- untouched. Apply after 0002 on an isolated MySQL 8.4 target, once.
CREATE TABLE kg_term (
  term_id VARCHAR(64) PRIMARY KEY, site VARCHAR(64) NOT NULL,
  kindergarten VARCHAR(64) NOT NULL, name VARCHAR(64) NOT NULL,
  calendar TEXT NOT NULL, is_current BOOLEAN NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_offline_record (
  record_id VARCHAR(64) NOT NULL, version BIGINT NOT NULL,
  teacher VARCHAR(64) NOT NULL, term_id VARCHAR(64) NOT NULL,
  content_fp CHAR(64) NOT NULL, size BIGINT NOT NULL, body MEDIUMTEXT NOT NULL,
  PRIMARY KEY (record_id, version),
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher),
  FOREIGN KEY (term_id) REFERENCES kg_term(term_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_offline_attachment (
  attachment_id VARCHAR(64) PRIMARY KEY, teacher VARCHAR(64) NOT NULL,
  term_id VARCHAR(64) NOT NULL, record_id VARCHAR(64) NOT NULL,
  version BIGINT NOT NULL, mime VARCHAR(64) NOT NULL, size BIGINT NOT NULL,
  sha256 CHAR(64) NOT NULL, available BOOLEAN NOT NULL, data MEDIUMBLOB NOT NULL,
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher),
  FOREIGN KEY (term_id) REFERENCES kg_term(term_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_object (
  object_id VARCHAR(64) PRIMARY KEY, teacher VARCHAR(64) NOT NULL,
  kind VARCHAR(32) NOT NULL, version BIGINT NOT NULL,
  content_fp CHAR(64) NOT NULL, size BIGINT NOT NULL, body MEDIUMTEXT NOT NULL,
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_shared_item (
  item_id VARCHAR(64) PRIMARY KEY, site VARCHAR(64) NOT NULL,
  kindergarten VARCHAR(64) NOT NULL, class_id VARCHAR(64) NOT NULL,
  teacher VARCHAR(64) NOT NULL, version BIGINT NOT NULL,
  content_fp CHAR(64) NOT NULL, size BIGINT NOT NULL, body MEDIUMTEXT NOT NULL,
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher),
  FOREIGN KEY (site, kindergarten, class_id)
    REFERENCES kg_class(site, kindergarten, class_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_inspector (
  inspector_id VARCHAR(64) PRIMARY KEY, site VARCHAR(64) NOT NULL,
  kindergarten VARCHAR(64) NOT NULL, verifier CHAR(97) NOT NULL,
  active BOOLEAN NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_inspector_session (
  token_hash CHAR(64) PRIMARY KEY, inspector_id VARCHAR(64) NOT NULL,
  expires_at BIGINT NOT NULL, revoked BOOLEAN NOT NULL,
  FOREIGN KEY (inspector_id) REFERENCES kg_inspector(inspector_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_inspector_grant (
  inspector_id VARCHAR(64) NOT NULL, teacher VARCHAR(64) NOT NULL,
  kind VARCHAR(16) NOT NULL,
  PRIMARY KEY (inspector_id, teacher, kind),
  FOREIGN KEY (inspector_id) REFERENCES kg_inspector(inspector_id),
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_submission (
  submission_id VARCHAR(64) PRIMARY KEY, teacher VARCHAR(64) NOT NULL,
  kind VARCHAR(16) NOT NULL, version BIGINT NOT NULL,
  content_fp CHAR(64) NOT NULL, size BIGINT NOT NULL, body MEDIUMTEXT NOT NULL,
  submitted_at BIGINT NOT NULL,
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_action_receipt (
  request_id VARCHAR(64) PRIMARY KEY, action VARCHAR(32) NOT NULL,
  subject VARCHAR(64) NOT NULL, scope VARCHAR(64) NOT NULL,
  content_fp CHAR(64) NOT NULL, authorized BOOLEAN NOT NULL,
  completed BOOLEAN NOT NULL, detail VARCHAR(255), at BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
