-- Checks the rows that existed before V15. VALIDATE takes a SHARE UPDATE EXCLUSIVE lock, which lets payments be read,
-- inserted and updated while the table is scanned. Keep it alone in this file: Flyway runs one transaction per migration,
-- and a stronger lock taken here would be held for the whole scan (RejectedAmountMigrationIT). Never run with -group.
ALTER TABLE mx_transaction VALIDATE CONSTRAINT mx_transaction_amount_check;
