-- Shows the join to the reference table. Machine IDs are synthetic, so
-- differences between sites here are noise, not insight.
SELECT
  m.site,
  m.line,
  COUNT(*) AS readings,
  SUM(r.machine_failure) AS failures,
  ROUND(100.0 * SUM(r.machine_failure) / COUNT(*), 1) AS failure_rate_pct
FROM ${gold_database}.fact_readings r
JOIN ${database}.machines m ON r.machine_id = m.machine_id
GROUP BY m.site, m.line
ORDER BY m.site, m.line
