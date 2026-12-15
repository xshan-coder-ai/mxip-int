-- M21 quick re-drive (D-021 adapted): find each RECEIVED payment's latest dispatch trigger without scanning the outbox.
CREATE INDEX mx_outbox_aggregate_created ON mx_outbox (aggregate_id, created_at);
