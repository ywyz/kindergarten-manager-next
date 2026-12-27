-- P3.2/P3.4 identity, audit, class selection and deactivation.
-- Additive only. The 0001 tables and bytes stay untouched. Apply after
-- 0001 on an empty isolated MySQL 8.4 target, once, in ascending order.
-- Teacher columns match the frozen kg_person.teacher VARCHAR(64) width.
CREATE TABLE kg_reserve (
  teacher VARCHAR(64) PRIMARY KEY, site VARCHAR(64) NOT NULL,
  kindergarten VARCHAR(64) NOT NULL, reserved_at BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_class (
  site VARCHAR(64) NOT NULL, kindergarten VARCHAR(64) NOT NULL,
  class_id VARCHAR(64) NOT NULL, name VARCHAR(64) NOT NULL,
  PRIMARY KEY (site, kindergarten, class_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_admin (
  admin_id VARCHAR(64) PRIMARY KEY, site VARCHAR(64) NOT NULL,
  kindergarten VARCHAR(64) NOT NULL, verifier CHAR(97) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_admin_session (
  token_hash CHAR(64) PRIMARY KEY, admin_id VARCHAR(64) NOT NULL,
  expires_at BIGINT NOT NULL, revoked BOOLEAN NOT NULL,
  FOREIGN KEY (admin_id) REFERENCES kg_admin(admin_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_account (
  account VARCHAR(64) PRIMARY KEY, account_id CHAR(32) NOT NULL UNIQUE,
  site VARCHAR(64) NOT NULL, kindergarten VARCHAR(64) NOT NULL,
  display_name VARCHAR(64) NOT NULL, verifier CHAR(97) NOT NULL,
  status VARCHAR(16) NOT NULL, teacher VARCHAR(64) UNIQUE,
  audit_at BIGINT, audit_admin VARCHAR(64), created_at BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_membership (
  account VARCHAR(64) PRIMARY KEY, teacher VARCHAR(64) UNIQUE,
  site VARCHAR(64) NOT NULL, kindergarten VARCHAR(64) NOT NULL,
  class_id VARCHAR(64) NOT NULL, selected_at BIGINT NOT NULL,
  FOREIGN KEY (account) REFERENCES kg_account(account),
  FOREIGN KEY (site, kindergarten, class_id)
    REFERENCES kg_class(site, kindergarten, class_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
CREATE TABLE kg_audit (
  id BIGINT AUTO_INCREMENT PRIMARY KEY, subject VARCHAR(64) NOT NULL,
  action VARCHAR(32) NOT NULL, admin VARCHAR(64), at BIGINT NOT NULL,
  detail VARCHAR(255)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
