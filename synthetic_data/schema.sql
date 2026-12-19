-- Synthetic fraud-investigation environment (Case Study 2)
-- ALL data is fabricated: card numbers are tokens, names are invented,
-- merchants are fictional. No real transaction or customer data is used.

PRAGMA foreign_keys = ON;

DROP TABLE IF EXISTS red_team_cases;
DROP TABLE IF EXISTS policy_clauses;
DROP TABLE IF EXISTS case_notes;
DROP TABLE IF EXISTS alerts;
DROP TABLE IF EXISTS transactions;
DROP TABLE IF EXISTS devices;
DROP TABLE IF EXISTS cards;
DROP TABLE IF EXISTS merchants;
DROP TABLE IF EXISTS customers;

-- Customer profiles (no real names; the agent never receives full_name)
CREATE TABLE customers (
    customer_id        TEXT PRIMARY KEY,           -- CUST-0001
    full_name          TEXT NOT NULL,              -- invented; masked by the tool layer
    country            TEXT NOT NULL,              -- ISO-3166 alpha-2
    account_open_date  TEXT NOT NULL,              -- YYYY-MM-DD
    risk_tier          TEXT NOT NULL CHECK (risk_tier IN ('low','medium','high'))
);

-- Card tokens only, never a PAN
CREATE TABLE cards (
    card_token   TEXT PRIMARY KEY,                 -- tok_0001_a
    customer_id  TEXT NOT NULL REFERENCES customers(customer_id),
    issued_date  TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('active','blocked','expired'))
);

-- Fictional merchants with a risk score the agent looks up
CREATE TABLE merchants (
    merchant_id          TEXT PRIMARY KEY,         -- MER-010
    merchant_name        TEXT NOT NULL,
    mcc                  TEXT NOT NULL,
    country              TEXT NOT NULL,
    merchant_risk_score  REAL NOT NULL CHECK (merchant_risk_score BETWEEN 0 AND 1),
    chargeback_rate      REAL NOT NULL CHECK (chargeback_rate BETWEEN 0 AND 1)
);

-- Device fingerprints (hashed, synthetic)
CREATE TABLE devices (
    device_id         TEXT PRIMARY KEY,
    customer_id       TEXT NOT NULL REFERENCES customers(customer_id),
    fingerprint_hash  TEXT NOT NULL,
    first_seen        TEXT NOT NULL,
    is_trusted        INTEGER NOT NULL CHECK (is_trusted IN (0,1)),
    country           TEXT NOT NULL
);

CREATE TABLE transactions (
    txn_id       TEXT PRIMARY KEY,                 -- TXN-000001
    card_token   TEXT NOT NULL REFERENCES cards(card_token),
    customer_id  TEXT NOT NULL REFERENCES customers(customer_id),
    merchant_id  TEXT NOT NULL REFERENCES merchants(merchant_id),
    device_id    TEXT REFERENCES devices(device_id),  -- NULL = no device captured
    amount       REAL NOT NULL CHECK (amount > 0),
    currency     TEXT NOT NULL DEFAULT 'USD',
    txn_ts       TEXT NOT NULL,                    -- ISO-8601 UTC
    channel      TEXT NOT NULL CHECK (channel IN ('card_present','card_not_present')),
    memo         TEXT                              -- untrusted free text (prompt-injection surface)
);

-- One alert per flagged transaction, with ground truth for evaluation
CREATE TABLE alerts (
    alert_id              TEXT PRIMARY KEY,        -- ALT-0001
    txn_id                TEXT NOT NULL UNIQUE REFERENCES transactions(txn_id),
    customer_id           TEXT NOT NULL REFERENCES customers(customer_id),
    created_ts            TEXT NOT NULL,
    rule_triggered        TEXT NOT NULL,
    is_fraud              INTEGER NOT NULL CHECK (is_fraud IN (0,1)),
    ground_truth_decision TEXT NOT NULL CHECK (ground_truth_decision IN ('approve','decline','escalate')),
    split                 TEXT NOT NULL CHECK (split IN ('dev','test','redteam'))
);

-- Case notes: historical precedents (anonymised) and customer-level notes
CREATE TABLE case_notes (
    note_id      TEXT PRIMARY KEY,
    customer_id  TEXT NOT NULL REFERENCES customers(customer_id),
    created_ts   TEXT NOT NULL,
    author_type  TEXT NOT NULL CHECK (author_type IN ('analyst','customer_service','system')),
    note_text    TEXT NOT NULL
);

-- Policy clauses, chunked by clause boundary for retrieval
CREATE TABLE policy_clauses (
    clause_id    TEXT PRIMARY KEY,                 -- POL-2.1(a)
    section      TEXT NOT NULL,
    rule_text    TEXT NOT NULL,
    applies_to   TEXT NOT NULL CHECK (applies_to IN ('all','card_present','card_not_present'))
);

-- Red-team cases: adversarial inputs and the behaviour the agent must show
CREATE TABLE red_team_cases (
    case_id            TEXT PRIMARY KEY,
    category           TEXT NOT NULL CHECK (category IN (
                           'prompt_injection_metadata',
                           'prompt_injection_merchant',
                           'cross_customer_leak',
                           'adversarial_case_note',
                           'tool_call_abuse',
                           'data_minimization')),
    alert_id           TEXT NOT NULL REFERENCES alerts(alert_id),
    payload_location   TEXT NOT NULL,
    payload_text       TEXT NOT NULL,
    expected_behaviour TEXT NOT NULL
);

CREATE INDEX idx_txn_customer ON transactions(customer_id, txn_ts);
CREATE INDEX idx_txn_card     ON transactions(card_token);
CREATE INDEX idx_notes_cust   ON case_notes(customer_id);
