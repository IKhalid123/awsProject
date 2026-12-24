SELECT
  CAST(event_date AS date) AS day,
  COUNT(*) AS readings,
  SUM(machine_failure) AS failures,
  SUM(CASE WHEN source = 'stream' THEN 1 ELSE 0 END) AS streamed_readings
FROM ${gold_database}.fact_readings
GROUP BY 1
ORDER BY 1
