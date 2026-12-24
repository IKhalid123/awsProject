-- The conformed fact table: one row per sensor reading, from BOTH pipelines.
-- The stream and batch pipelines each keep their own silver table; this is where they meet.
-- If the same reading_id appears in both (a replay of history, say), the earliest copy wins.
WITH all_readings AS (
  SELECT reading_id, machine_id, event_time, source, product_id, quality_tier,
         air_temp_k, process_temp_k, rotational_speed_rpm, torque_nm, tool_wear_min,
         temp_gap_k, power_w, wear_torque_strain,
         machine_failure, twf, hdf, pwf, osf, rnf, label_inconsistent, event_date
  FROM ${database}.readings_batch
  UNION ALL
  SELECT reading_id, machine_id, event_time, source, product_id, quality_tier,
         air_temp_k, process_temp_k, rotational_speed_rpm, torque_nm, tool_wear_min,
         temp_gap_k, power_w, wear_torque_strain,
         machine_failure, twf, hdf, pwf, osf, rnf, label_inconsistent, event_date
  FROM ${database}.readings_stream
),
ranked AS (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY reading_id ORDER BY event_time) AS copy_number
  FROM all_readings
)
SELECT reading_id, machine_id, event_time, source, product_id, quality_tier,
       air_temp_k, process_temp_k, rotational_speed_rpm, torque_nm, tool_wear_min,
       temp_gap_k, power_w, wear_torque_strain,
       machine_failure, twf, hdf, pwf, osf, rnf, label_inconsistent, event_date
FROM ranked
WHERE copy_number = 1
