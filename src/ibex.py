# Databricks notebook source
from delta.tables import DeltaTable
from pyspark.sql import functions as F
from pyspark.sql.types import DecimalType

TABLE_NAME = "market_es.ibex.ibex"
EXPECTED_COMPONENTS = 35

dbutils.widgets.text("source_path", "")
dbutils.widgets.text("delimiter", ",")

source_path = dbutils.widgets.get("source_path").strip()
delimiter = dbutils.widgets.get("delimiter")

if not source_path:
    raise ValueError("Provide source_path as a Spark-readable CSV path.")
if len(delimiter) != 1:
    raise ValueError("delimiter must be exactly one character.")

raw = (
    spark.read
    .option("header", "true")
    .option("inferSchema", "false")
    .option("mode", "FAILFAST")
    .option("sep", delimiter)
    .csv(source_path)
)

normalized_columns = [column.strip().lower() for column in raw.columns]
if len(normalized_columns) != len(set(normalized_columns)):
    raise ValueError("CSV headers must be unique after trimming and lowercasing.")

for old_name, new_name in zip(raw.columns, normalized_columns):
    raw = raw.withColumnRenamed(old_name, new_name)

required_columns = {"trade_date", "company_name", "quote_value"}
missing_columns = sorted(required_columns - set(raw.columns))
if missing_columns:
    raise ValueError(f"CSV is missing required columns: {', '.join(missing_columns)}")

source = raw.select(
    F.to_date(F.trim(F.col("trade_date")), "yyyy-MM-dd").alias("trade_date"),
    F.trim(F.col("company_name")).alias("company_name"),
    F.trim(F.col("quote_value"))
    .cast(DecimalType(20, 6))
    .alias("quote_value"),
)

row_count = source.count()
if row_count == 0:
    raise ValueError("The CSV contains no market-data rows.")
if row_count != EXPECTED_COMPONENTS:
    raise ValueError(
        f"Expected {EXPECTED_COMPONENTS} IBEX components, received {row_count}; "
        "refusing to load a partial or unexpected batch."
    )

invalid_rows = (
    source
    .filter(
        F.col("trade_date").isNull()
        | F.col("company_name").isNull()
        | (F.col("company_name") == "")
        | F.col("quote_value").isNull()
        | (F.col("quote_value") < 0)
    )
    .limit(1)
    .count()
)
if invalid_rows:
    raise ValueError(
        "CSV contains invalid dates, company names, or quote values. "
        "Dates must use YYYY-MM-DD and quote values must use a dot decimal separator."
    )

batch_dates = [
    row["trade_date"]
    for row in source.select("trade_date").distinct().limit(2).collect()
]
if len(batch_dates) != 1:
    raise ValueError("Each daily CSV must contain rows for exactly one trade_date.")
trade_date = batch_dates[0]

duplicate_source_keys = (
    source
    .groupBy("trade_date", "company_name")
    .count()
    .filter(F.col("count") > 1)
    .limit(1)
    .count()
)
if duplicate_source_keys:
    raise ValueError("CSV contains duplicate trade_date + company_name keys.")

spark.sql("CREATE SCHEMA IF NOT EXISTS market_es.ibex")
spark.sql(
    f"""
    CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
      trade_date DATE NOT NULL,
      company_name STRING NOT NULL,
      quote_value DECIMAL(20, 6) NOT NULL
    )
    USING DELTA
    """
)

duplicate_target_keys = (
    spark.table(TABLE_NAME)
    .filter(F.col("trade_date") == F.lit(trade_date))
    .groupBy("trade_date", "company_name")
    .count()
    .filter(F.col("count") > 1)
    .limit(1)
    .count()
)
if duplicate_target_keys:
    raise ValueError(
        f"Target table already has duplicate keys for {trade_date}; "
        "resolve them before rerunning this batch."
    )

(
    DeltaTable.forName(spark, TABLE_NAME)
    .alias("target")
    .merge(
        source.alias("incoming"),
        "target.trade_date = incoming.trade_date "
        "AND target.company_name = incoming.company_name",
    )
    .whenMatchedUpdateAll()
    .whenNotMatchedInsertAll()
    .execute()
)

print(f"Merged {row_count} component quotes into {TABLE_NAME} for {trade_date}.")
