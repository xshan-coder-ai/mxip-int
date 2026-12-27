-- Defect found by the one-screen demo (case "Amount is zero"): a payment of "0" is a stored ledger 422 (REJECTED row,
-- D-016), but the row's own check, amount > 0, made that insert fail (500). As with unsupported currencies (V11), a
-- REJECTED row keeps what the partner sent; every other row must still have an amount above zero.
ALTER TABLE mx_transaction DROP CONSTRAINT mx_transaction_amount_check;
ALTER TABLE mx_transaction ADD CONSTRAINT mx_transaction_amount_check
    CHECK (amount > 0 OR (amount = 0 AND state = 'REJECTED')) NOT VALID;
ALTER TABLE mx_transaction VALIDATE CONSTRAINT mx_transaction_amount_check;
