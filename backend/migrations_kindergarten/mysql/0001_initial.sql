-- P2.6 only. Apply once to an empty, isolated MySQL 8.4 target.
CREATE TABLE kg_person (
  teacher VARCHAR(64) PRIMARY KEY, site VARCHAR(64) NOT NULL,
  kindergarten VARCHAR(64) NOT NULL, class_id VARCHAR(64) NOT NULL,
  profile_id VARCHAR(64) NOT NULL UNIQUE, editor_generation BIGINT NOT NULL,
  work_day CHAR(10) NOT NULL, verifier CHAR(97) NOT NULL, active BOOLEAN NOT NULL,
  plan_id CHAR(32) NOT NULL UNIQUE, head BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_device (
  device VARCHAR(64) PRIMARY KEY, proof CHAR(64) UNIQUE, pairing CHAR(64) UNIQUE,
  active BOOLEAN NOT NULL, generation BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_browser (
  device VARCHAR(64) PRIMARY KEY, key_id CHAR(64) NOT NULL UNIQUE,
  FOREIGN KEY (device) REFERENCES kg_device(device)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_challenge (
  nonce_hash CHAR(64) PRIMARY KEY, context_hash CHAR(64) NOT NULL,
  deadline BIGINT NOT NULL, INDEX(deadline)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_scope (
  slot CHAR(32) PRIMARY KEY, teacher VARCHAR(64) NOT NULL, device VARCHAR(64) NOT NULL,
  binding CHAR(64) NOT NULL UNIQUE, key_version BIGINT NOT NULL, rotation CHAR(32),
  FOREIGN KEY (teacher) REFERENCES kg_person(teacher),
  FOREIGN KEY (device) REFERENCES kg_device(device)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_session (
  token_hash CHAR(64) PRIMARY KEY, slot CHAR(32) NOT NULL, generation BIGINT NOT NULL,
  expires_at BIGINT NOT NULL, revoked BOOLEAN NOT NULL,
  UNIQUE(slot,generation), FOREIGN KEY (slot) REFERENCES kg_scope(slot)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
-- Each immutable row is also its operation receipt and version-ordered change.
CREATE TABLE kg_version (
  plan_id CHAR(32) NOT NULL, version BIGINT NOT NULL, baseline BIGINT NOT NULL,
  op_no VARCHAR(32) NOT NULL, content_fp CHAR(64) NOT NULL, body MEDIUMTEXT NOT NULL,
  PRIMARY KEY(plan_id,version), UNIQUE(plan_id,op_no),
  FOREIGN KEY (plan_id) REFERENCES kg_person(plan_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
