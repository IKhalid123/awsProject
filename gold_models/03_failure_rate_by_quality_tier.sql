SELECT
  quality_tier,
  COUNT(*) AS readings,
  SUM(machine_failure) AS failures,
  ROUND(100.0 * SUM(machine_failure) / COUNT(*), 1) AS failure_rate_pct
FROM ${database}.readings
GROUP BY quality_tier
ORDER BY failure_rate_pct DESC
