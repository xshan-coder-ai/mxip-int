-- M21 dispatch-trigger recovery (D-021 adapted) and the gate's waiting line (P-014).
-- Quick re-drive: find each RECEIVED payment's latest dispatch trigger without scanning the outbox.
CREATE INDEX mx_outbox_aggregate_created ON mx_outbox (aggregate_id, created_at);
-- A claim refused by the dispatch gate marks the payment waiting; each freed slot triggers the oldest waiting one.
ALTER TABLE mx_transaction ADD COLUMN gate_waiting_since timestamptz;
CREATE INDEX mx_transaction_gate_waiting ON mx_transaction (gate_waiting_since) WHERE gate_waiting_since IS NOT NULL;
