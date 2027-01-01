# Databricks notebook source
# MAGIC %md
# MAGIC # Interpol → silver SCD2
# MAGIC Lee el snapshot diario de bronze con Autoloader (cloudFiles), lo deja en
# MAGIC staging y aplica el MERGE SCD2 contra silver: versión vigente con
# MAGIC `valid_to = 9999-12-31`; cambios y desaparecidos se cierran con su fecha.
# MAGIC Autoloader detecta ficheros nuevos, no cambios: la detección de cambios
# MAGIC la hace la comparación de `row_hash` en el MERGE.

# COMMAND ----------
dbutils.widgets.text("bronze_path", "abfss://interpol@esibex.dfs.core.windows.net/bronze")
dbutils.widgets.text("silver_table", "main.interpol.dim_interpol")
dbutils.widgets.text("checkpoint_path", "abfss://interpol@esibex.dfs.core.windows.net/_checkpoints")

bronze_path = dbutils.widgets.get("bronze_path")
silver_table = dbutils.widgets.get("silver_table")
checkpoint_path = dbutils.widgets.get("checkpoint_path")

# COMMAND ----------
from pyspark.sql import functions as F

# Autoloader: carga incremental de los snapshots JSON de bronze.
# trigger(availableNow=True) procesa lo pendiente y para (job efímero).
(
    spark.readStream.format("cloudFiles")
    .option("cloudFiles.format", "json")
    .option("cloudFiles.schemaLocation", f"{checkpoint_path}/schema")
    .option("multiLine", "true")
    .load(bronze_path)
    .writeStream.format("delta")
    .option("checkpointLocation", f"{checkpoint_path}/bronze_raw")
    .trigger(availableNow=True)
    .toTable("main.interpol.bronze_interpol_raw")
)

# COMMAND ----------
# Staging = foto más reciente (snapshot completo del último día).
staging = (
    spark.table("main.interpol.bronze_interpol_raw")
    .orderBy(F.col("snapshot_date").desc())
    .limit(1)
    .select(F.explode("notices").alias("n"), "snapshot_date")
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
print(f"Snapshot: {snapshot_date}, avisos en staging: {staging.count()}")

# COMMAND ----------
spark.sql(
    f"""
    CREATE TABLE IF NOT EXISTS {silver_table} (
        entity_id STRING, notice_year INT, forename STRING, name STRING,
        date_of_birth DATE, place_of_birth STRING, country_of_birth STRING,
        nationalities ARRAY<STRING>, sex_id STRING,
        charges ARRAY<STRING>, issuing_countries ARRAY<STRING>,
        thumbnail_url STRING, row_hash STRING,
        valid_from DATE, valid_to DATE, is_current BOOLEAN,
        closure_reason STRING
    ) USING DELTA
    """
)

# 1) Cerrar versiones vigentes que han cambiado o desaparecido.
spark.sql(
    f"""
    MERGE INTO {silver_table} AS s
    USING staging_hoy AS t
    ON s.entity_id = t.entity_id AND s.is_current
    WHEN MATCHED AND s.row_hash <> t.row_hash THEN
      UPDATE SET s.valid_to = DATE '{snapshot_date}' - INTERVAL 1 DAY,
                 s.is_current = false, s.closure_reason = 'actualizado'
    WHEN NOT MATCHED BY SOURCE AND s.is_current THEN
      UPDATE SET s.valid_to = DATE '{snapshot_date}' - INTERVAL 1 DAY,
                 s.is_current = false, s.closure_reason = 'desaparecido'
    """
)

# 2) Insertar altas y nuevas versiones (sin vigente en silver).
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
           true AS is_current, NULL AS closure_reason
    FROM staging_hoy t
    LEFT JOIN {silver_table} s
      ON s.entity_id = t.entity_id AND s.is_current
    WHERE s.entity_id IS NULL
    """
)

display(spark.sql(f"SELECT * FROM {silver_table} WHERE is_current ORDER BY entity_id"))
