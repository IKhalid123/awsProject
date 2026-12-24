-- Rows whose failure-mode flags disagree with machine_failure (kept, but flagged)
SELECT
  source,
  COUNT(*) AS readings,
  SUM(CASE WHEN label_inconsistent THEN 1 ELSE 0 END) AS inconsistent_labels,
  SUM(machine_failure) AS failures
FROM ${gold_database}.fact_readings
GROUP BY source
ORDER BY source
