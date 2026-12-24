-- One row per machine: the table an operations team would actually open.
SELECT
  m.machine_id,
  m.site,
  m.line,
  m.model,
  COUNT(*) AS readings,
  SUM(r.machine_failure) AS failures,
  ROUND(100.0 * SUM(r.machine_failure) / COUNT(*), 1) AS failure_rate_pct,
  ROUND(MAX(r.torque_nm), 1) AS max_torque_nm,
  MAX(r.tool_wear_min) AS max_tool_wear_min,
  SUM(CASE WHEN r.torque_nm > 60 OR r.tool_wear_min >= 200 THEN 1 ELSE 0 END) AS high_stress_readings,
  MAX(r.event_time) AS last_reading_at
FROM ${gold_database}.fact_readings r
JOIN ${database}.machines m ON r.machine_id = m.machine_id
GROUP BY m.machine_id, m.site, m.line, m.model
ORDER BY failure_rate_pct DESC
