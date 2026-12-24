SELECT
  CASE WHEN tool_wear_min < 50 THEN '1. under 50 min'
       WHEN tool_wear_min < 100 THEN '2. 50 to 100 min'
       WHEN tool_wear_min < 150 THEN '3. 100 to 150 min'
       WHEN tool_wear_min < 200 THEN '4. 150 to 200 min'
       ELSE '5. 200 min or more' END AS tool_wear_band,
  COUNT(*) AS readings,
  SUM(machine_failure) AS failures,
  ROUND(100.0 * SUM(machine_failure) / COUNT(*), 1) AS failure_rate_pct
FROM ${gold_database}.fact_readings
GROUP BY 1
ORDER BY 1
