-- How well would each threshold rule have warned us?
-- precision: of the alerts raised, how many were real failures
-- recall: of the real failures, how many did the rule catch
WITH flagged AS (
  SELECT
    machine_failure,
    tool_wear_min >= 200 AS tool_wear_high,
    torque_nm > 60 AS torque_high,
    rotational_speed_rpm > 2000 AS rpm_high,
    (temp_gap_k < 8.6 AND rotational_speed_rpm < 1380) AS heat_dissipation,
    (power_w < 3500 OR power_w > 9000) AS power_out_of_range,
    (wear_torque_strain > CASE quality_tier WHEN 'L' THEN 11000 WHEN 'M' THEN 12000 ELSE 13000 END) AS overstrain
  FROM ${gold_database}.fact_readings
),
rules AS (
  SELECT 'TOOL_WEAR_HIGH' AS rule_id, machine_failure, tool_wear_high AS breached FROM flagged
  UNION ALL SELECT 'TORQUE_HIGH', machine_failure, torque_high FROM flagged
  UNION ALL SELECT 'RPM_HIGH', machine_failure, rpm_high FROM flagged
  UNION ALL SELECT 'HEAT_DISSIPATION', machine_failure, heat_dissipation FROM flagged
  UNION ALL SELECT 'POWER_OUT_OF_RANGE', machine_failure, power_out_of_range FROM flagged
  UNION ALL SELECT 'OVERSTRAIN', machine_failure, overstrain FROM flagged
  UNION ALL SELECT 'ANY_RULE', machine_failure,
    (tool_wear_high OR torque_high OR rpm_high OR heat_dissipation OR power_out_of_range OR overstrain) FROM flagged
)
SELECT
  rule_id,
  SUM(CASE WHEN breached THEN 1 ELSE 0 END) AS alerts,
  SUM(CASE WHEN breached AND machine_failure = 1 THEN 1 ELSE 0 END) AS failures_caught,
  ROUND(100.0 * SUM(CASE WHEN breached AND machine_failure = 1 THEN 1 ELSE 0 END)
        / NULLIF(SUM(CASE WHEN breached THEN 1 ELSE 0 END), 0), 1) AS precision_pct,
  ROUND(100.0 * SUM(CASE WHEN breached AND machine_failure = 1 THEN 1 ELSE 0 END)
        / SUM(machine_failure), 1) AS recall_pct
FROM rules
GROUP BY rule_id
ORDER BY alerts DESC
