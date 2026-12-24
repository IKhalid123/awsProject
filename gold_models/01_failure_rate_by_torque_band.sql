-- Business question: which operating conditions come before failures?
SELECT
  CASE WHEN torque_nm < 30 THEN '1. under 30 Nm'
       WHEN torque_nm < 40 THEN '2. 30 to 40 Nm'
       WHEN torque_nm < 50 THEN '3. 40 to 50 Nm'
       WHEN torque_nm <= 60 THEN '4. 50 to 60 Nm'
       ELSE '5. over 60 Nm' END AS torque_band,
  COUNT(*) AS readings,
  SUM(machine_failure) AS failures,
  ROUND(100.0 * SUM(machine_failure) / COUNT(*), 1) AS failure_rate_pct
FROM ${gold_database}.fact_readings
GROUP BY 1
ORDER BY 1
