-- Defect found by the one-screen demo (case "Amount is zero"): a payment of "0" is a stored ledger 422 (REJECTED row,
-- D-016), but the row's own check, amount > 0, made that insert fail (500). As with unsupported currencies (V11), a
-- REJECTED row keeps what the partner sent; every other row must still have an amount above zero.
-- NOT VALID: new and changed rows are checked from now on, existing rows are not read here. This migration's lock stops
-- all use of the table, so it must stay short. V16 checks the existing rows, in its own transaction.
-- While it waits for that lock behind an open transaction, new payments wait behind it. So it gives up after 1 s, below
-- the ledger's own 2 s (mxtl accept lock-timeout), changes nothing, and can be run again. LOCAL: this migration only.
SET LOCAL lock_timeout = '1s';
ALTER TABLE mx_transaction DROP CONSTRAINT mx_transaction_amount_check;
ALTER TABLE mx_transaction ADD CONSTRAINT mx_transaction_amount_check
    CHECK (amount > 0 OR (amount = 0 AND state = 'REJECTED')) NOT VALID;
