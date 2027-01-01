# Databricks notebook source
# MAGIC %md
# MAGIC # Interpol → silver SCD2 (dim_interpol)
# MAGIC Reads the daily bronze snapshot with Autoloader (cloudFiles), stages it
# MAGIC and applies the SCD2 MERGE into silver: current version carries
# MAGIC `valid_to = 9999-12-31`; changed and disappeared notices are closed
# MAGIC with their last-seen date. Autoloader detects new files, not changes:
# MAGIC change detection is the `row_hash` comparison in the MERGE.
# MAGIC The first version of a notice starts on 1 January of its notice year
# MAGIC (Interpol only publishes the year); `notice_year` keeps that year.

# COMMAND ----------
dbutils.widgets.text("bronze_path", "abfss://interpol@truecrimen.dfs.core.windows.net/bronze")
dbutils.widgets.text("silver_table", "market_es.interpol.dim_interpol")
dbutils.widgets.text("checkpoint_path", "/Volumes/market_es/interpol/checkpoints")

bronze_path = dbutils.widgets.get("bronze_path")

# One-time objects, created here so the job is self-contained.
spark.sql("CREATE SCHEMA IF NOT EXISTS market_es.interpol")
spark.sql("CREATE VOLUME IF NOT EXISTS market_es.interpol.checkpoints")
silver_table = dbutils.widgets.get("silver_table")
checkpoint_path = dbutils.widgets.get("checkpoint_path")

# COMMAND ----------
from pyspark.sql import functions as F

# Autoloader: incremental load of the bronze JSON snapshots.
# trigger(availableNow=True) processes what is pending, then stops.
(
    spark.readStream.format("cloudFiles")
    .option("cloudFiles.format", "json")
    .option("cloudFiles.schemaLocation", f"{checkpoint_path}/schema")
    .option("multiLine", "true")
    .load(bronze_path)
    .writeStream.format("delta")
    .option("checkpointLocation", f"{checkpoint_path}/bronze_raw")
    .option("path", "abfss://interpol@truecrimen.dfs.core.windows.net/tables/bronze_interpol_raw")
    .trigger(availableNow=True)
    .toTable("market_es.interpol.bronze_interpol_raw")
)

# COMMAND ----------
# Staging = latest picture (full snapshot of the most recent day).
# Autoloader lands nested JSON as STRING, so parse notices explicitly.
notices_schema = (
    "ARRAY<STRUCT<entity_id:STRING, forename:STRING, name:STRING, "
    "date_of_birth:STRING, nationalities:ARRAY<STRING>, sex_id:STRING, "
    "detail:STRUCT<place_of_birth:STRING, country_of_birth_id:STRING, "
    "sex_id:STRING, arrest_warrants:ARRAY<STRUCT<charge:STRING, "
    "issuing_country_id:STRING>>>, "
    "_links:STRUCT<thumbnail:STRUCT<href:STRING>>>>"
)
staging = (
    spark.table("market_es.interpol.bronze_interpol_raw")
    .orderBy(F.col("snapshot_date").desc())
    .limit(1)
    .select(
        F.explode(F.from_json(F.col("notices"), notices_schema)).alias("n"),
        "snapshot_date",
    )
    .select(
        F.col("n.entity_id").alias("entity_id"),
        F.split(F.col("n.entity_id"), "/")[0].cast("int").alias("notice_year"),
        F.col("n.forename").alias("forename"),
        F.col("n.name").alias("name"),
        F.to_date(F.col("n.date_of_birth"), "yyyy/MM/dd").alias("date_of_birth"),
        F.col("n.detail.place_of_birth").alias("place_of_birth"),
        F.col("n.detail.country_of_birth_id").alias("country_of_birth"),
        F.col("n.nationalities").alias("nationalities"),
        F.col("n.detail.sex_id").alias("sex_id"),
        F.transform("n.detail.arrest_warrants", lambda w: w["charge"]).alias("charges"),
        F.transform("n.detail.arrest_warrants", lambda w: w["issuing_country_id"]).alias(
            "issuing_countries"
        ),
        F.col("n._links.thumbnail.href").alias("thumbnail_url"),
        F.col("snapshot_date").alias("snapshot_date"),
    )
)
staging = staging.withColumn(
    "row_hash",
    F.sha2(
        F.concat_ws(
            "|",
            F.coalesce(F.col("forename"), F.lit("")),
            F.coalesce(F.col("name"), F.lit("")),
            F.coalesce(F.col("date_of_birth").cast("string"), F.lit("")),
            F.coalesce(F.col("place_of_birth"), F.lit("")),
            F.coalesce(F.array_join(F.col("nationalities"), ","), F.lit("")),
            F.coalesce(F.array_join(F.col("charges"), ","), F.lit("")),
            F.coalesce(F.array_join(F.col("issuing_countries"), ","), F.lit("")),
            F.coalesce(F.col("thumbnail_url"), F.lit("")),
        ),
        256,
    ),
)
staging.createOrReplaceTempView("staging_hoy")
snapshot_date = staging.select("snapshot_date").first()[0]
print(f"Snapshot: {snapshot_date}, notices in staging: {staging.count()}")

# COMMAND ----------
spark.sql(
    f"""
    CREATE TABLE IF NOT EXISTS {silver_table} (
        entity_id STRING, notice_year INT, forename STRING, name STRING,
        date_of_birth DATE, place_of_birth STRING, country_of_birth STRING,
        nationalities ARRAY<STRING>, sex_id STRING,
        charges ARRAY<STRING>, issuing_countries ARRAY<STRING>,
        thumbnail_url STRING, row_hash STRING,
        valid_from DATE, valid_to DATE, is_current BOOLEAN
    ) USING DELTA
    LOCATION 'abfss://interpol@truecrimen.dfs.core.windows.net/tables/dim_interpol'
    """
)

# 1) Close current versions that changed or disappeared.
spark.sql(
    f"""
    MERGE INTO {silver_table} AS s
    USING staging_hoy AS t
    ON s.entity_id = t.entity_id AND s.is_current
    WHEN MATCHED AND s.row_hash <> t.row_hash THEN
      UPDATE SET s.valid_to = DATE '{snapshot_date}' - INTERVAL 1 DAY,
                 s.is_current = false
    WHEN NOT MATCHED BY SOURCE AND s.is_current THEN
      UPDATE SET s.valid_to = DATE '{snapshot_date}' - INTERVAL 1 DAY,
                 s.is_current = false
    """
)

# 2) Insert new notices and new versions (no current row in silver).
spark.sql(
    f"""
    INSERT INTO {silver_table}
    SELECT t.entity_id, t.notice_year, t.forename, t.name, t.date_of_birth,
           t.place_of_birth, t.country_of_birth, t.nationalities, t.sex_id,
           t.charges, t.issuing_countries, t.thumbnail_url, t.row_hash,
           CASE WHEN NOT EXISTS (SELECT 1 FROM {silver_table} h
                                 WHERE h.entity_id = t.entity_id)
                THEN MAKE_DATE(t.notice_year, 1, 1)
                ELSE DATE '{snapshot_date}' END AS valid_from,
           DATE '9999-12-31' AS valid_to,
           true AS is_current
    FROM staging_hoy t
    LEFT JOIN {silver_table} s
      ON s.entity_id = t.entity_id AND s.is_current
    WHERE s.entity_id IS NULL
    """
)

display(spark.sql(f"SELECT * FROM {silver_table} WHERE is_current ORDER BY entity_id"))
