-- Optional executor-reported metadata; NULL means no report was provided.
ALTER TABLE execution_runs ADD COLUMN model_usage TEXT;
