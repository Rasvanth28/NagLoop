CREATE DATABASE IF NOT EXISTS nagloop;
USE nagloop;

CREATE TABLE IF NOT EXISTS permanent_rules (
    id INT AUTO_INCREMENT PRIMARY KEY,
    rule_text TEXT NOT NULL,
    embedding JSON NOT NULL,
    version INT NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY (rule_text(255))
);

CREATE TABLE IF NOT EXISTS temp_rules (
    id INT AUTO_INCREMENT PRIMARY KEY,
    rule_text TEXT NOT NULL,
    embedding JSON NOT NULL,
    ttl TIMESTAMP NOT NULL,
    folded_into_weights BOOLEAN DEFAULT FALSE,
    adapter_version VARCHAR(50) DEFAULT NULL,
    folded_batch_id VARCHAR(32) DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS training_log (
    id INT AUTO_INCREMENT PRIMARY KEY,
    thought TEXT NOT NULL,
    objection TEXT NOT NULL,
    proof TEXT NOT NULL,
    verdict TEXT NOT NULL,
    claim_type VARCHAR(32) DEFAULT 'SUBJECTIVE',
    source VARCHAR(16) DEFAULT 'live',
    batch_id VARCHAR(32) DEFAULT NULL,
    ground_truth_verdict VARCHAR(32) DEFAULT NULL,
    ground_truth_source VARCHAR(32) DEFAULT NULL,
    injected_rule_ids JSON DEFAULT NULL,
    severity VARCHAR(16) DEFAULT NULL,
    resolution_type VARCHAR(16) DEFAULT 'converged',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Per-request loop outcome tracking (diagnostics for MAX_THINKER_ROUNDS tuning).
-- Forced-stop requests are recorded here (NOT in training_log) so Tier 2 never
-- trains on unresolved disagreement.
CREATE TABLE IF NOT EXISTS loop_runs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    prompt TEXT,
    resolution_type VARCHAR(16),
    rounds_used INT,
    severity_mix JSON,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS chat_history (
    id INT AUTO_INCREMENT PRIMARY KEY,
    prompt TEXT NOT NULL,
    code MEDIUMTEXT,
    resolution VARCHAR(16),
    rounds_used INT,
    severity_mix JSON,
    code_review_resolution VARCHAR(32),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS training_batches (
    id INT AUTO_INCREMENT PRIMARY KEY,
    batch_id VARCHAR(32) NOT NULL UNIQUE,
    log_min_id INT,
    log_max_id INT,
    trained_at TIMESTAMP NULL DEFAULT NULL,
    status VARCHAR(16) DEFAULT 'pending',
    adapter_tag VARCHAR(64) DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    run_id VARCHAR(64) NOT NULL UNIQUE,
    mode VARCHAR(16),
    dataset VARCHAR(32),
    tags_pinned JSON,
    model_versions JSON,
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP NULL DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS eval_log (
    id INT AUTO_INCREMENT PRIMARY KEY,
    run_id VARCHAR(64),
    prompt_id VARCHAR(32),
    mode VARCHAR(16),
    code MEDIUMTEXT,
    critic_verdict TEXT,
    verdict VARCHAR(32),
    metrics JSON,
    ground_truth VARCHAR(32),
    confidence VARCHAR(32),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);