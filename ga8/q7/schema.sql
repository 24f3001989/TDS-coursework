CREATE TABLE IF NOT EXISTS leaves (
  run_id TEXT NOT NULL,
  idx INTEGER NOT NULL CHECK (idx >= 0),
  data TEXT NOT NULL,
  leaf_hash TEXT NOT NULL CHECK (length(leaf_hash) = 64),
  PRIMARY KEY (run_id, idx)
);
