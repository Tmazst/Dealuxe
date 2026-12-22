-- Facebook Instant Games Phase 1/2 foundation.
-- Back up the database and apply during a maintenance window.
-- MySQL/MariaDB syntax; SQLite development databases require a users-table
-- rebuild to change NOT NULL constraints (fresh test databases need no action).

ALTER TABLE users MODIFY COLUMN email VARCHAR(120) NULL;
ALTER TABLE users MODIFY COLUMN password_hash VARCHAR(255) NULL;

CREATE TABLE external_identities (
    id INTEGER NOT NULL AUTO_INCREMENT,
    user_id INTEGER NOT NULL,
    provider VARCHAR(40) NOT NULL,
    provider_app_id VARCHAR(80) NOT NULL,
    provider_player_id_hash VARCHAR(64) NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'linked',
    consent_version VARCHAR(40) NULL,
    consented_at DATETIME(6) NULL,
    linked_at DATETIME(6) NOT NULL,
    last_authenticated_at DATETIME(6) NULL,
    revoked_at DATETIME(6) NULL,
    created_at DATETIME(6) NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_external_identities_user FOREIGN KEY (user_id) REFERENCES users (id),
    CONSTRAINT uq_external_identity_provider_player UNIQUE
        (provider, provider_app_id, provider_player_id_hash),
    INDEX idx_external_identities_user_id (user_id),
    INDEX idx_external_identities_provider_status (provider, status)
);

CREATE TABLE account_deletion_requests (
    id INTEGER NOT NULL AUTO_INCREMENT,
    user_id INTEGER NOT NULL,
    confirmation_code VARCHAR(48) NOT NULL,
    source_platform VARCHAR(40) NOT NULL DEFAULT 'web',
    status VARCHAR(24) NOT NULL DEFAULT 'pending',
    reason VARCHAR(500) NULL,
    retention_note TEXT NULL,
    requested_at DATETIME(6) NOT NULL,
    ownership_verified_at DATETIME(6) NULL,
    reviewed_by INTEGER NULL,
    reviewed_at DATETIME(6) NULL,
    completed_at DATETIME(6) NULL,
    created_at DATETIME(6) NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_account_deletion_user FOREIGN KEY (user_id) REFERENCES users (id),
    CONSTRAINT fk_account_deletion_reviewer FOREIGN KEY (reviewed_by) REFERENCES users (id),
    CONSTRAINT uq_account_deletion_confirmation UNIQUE (confirmation_code),
    INDEX idx_account_deletion_status_created (status, created_at),
    INDEX idx_account_deletion_user_id (user_id)
);

CREATE TABLE external_auth_challenges (
    id INTEGER NOT NULL AUTO_INCREMENT,
    provider VARCHAR(40) NOT NULL,
    nonce_hash VARCHAR(64) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    expires_at DATETIME(6) NOT NULL,
    used_at DATETIME(6) NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_external_auth_challenge_nonce UNIQUE (nonce_hash),
    INDEX ix_external_auth_challenges_provider (provider),
    INDEX ix_external_auth_challenges_expires_at (expires_at)
);

CREATE TABLE external_platform_sessions (
    id INTEGER NOT NULL AUTO_INCREMENT,
    user_id INTEGER NOT NULL,
    external_identity_id INTEGER NOT NULL,
    provider VARCHAR(40) NOT NULL,
    token_hash VARCHAR(64) NOT NULL,
    scope VARCHAR(120) NOT NULL DEFAULT 'free_play',
    created_at DATETIME(6) NOT NULL,
    last_seen_at DATETIME(6) NULL,
    expires_at DATETIME(6) NOT NULL,
    revoked_at DATETIME(6) NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_external_platform_session_user FOREIGN KEY (user_id) REFERENCES users (id),
    CONSTRAINT fk_external_platform_session_identity FOREIGN KEY (external_identity_id) REFERENCES external_identities (id),
    CONSTRAINT uq_external_platform_session_token UNIQUE (token_hash),
    INDEX idx_external_platform_sessions_user (user_id),
    INDEX idx_external_platform_sessions_expiry (provider, expires_at)
);
