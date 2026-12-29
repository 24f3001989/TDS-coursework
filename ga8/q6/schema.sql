CREATE TABLE IF NOT EXISTS operations (
  run_id TEXT NOT NULL,
  op_key TEXT NOT NULL,
  account TEXT NOT NULL,
  delta NUMERIC NOT NULL,
  PRIMARY KEY (run_id, op_key)
);
CREATE INDEX IF NOT EXISTS operations_run_account
ON operations (run_id, account);
