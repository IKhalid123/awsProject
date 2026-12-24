-- Does the streamed data look like the batch history? (sanity check and a QuickSight visual)
SELECT
  source,
  COUNT(*) AS readings,
  SUM(machine_failure) AS failures,
  ROUND(100.0 * SUM(machine_failure) / COUNT(*), 1) AS failure_rate_pct,
  ROUND(AVG(torque_nm), 1) AS avg_torque_nm,
  ROUND(AVG(tool_wear_min), 1) AS avg_tool_wear_min
FROM ${gold_database}.fact_readings
GROUP BY source
ORDER BY source
