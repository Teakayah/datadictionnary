-- Set USE CATALOG and USE SCHEMA to the dedicated Dictionary write-back schema before running.

CREATE TABLE IF NOT EXISTS comments (
  comment_id STRING NOT NULL,
  object_type STRING,
  object_name STRING,
  comment_text STRING,
  author_name STRING,
  author_email STRING,
  created_at STRING,
  steward_email STRING,
  parent_comment_id STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS business_name_overrides (
  id STRING NOT NULL,
  table_full_name STRING,
  column_name STRING,
  business_name STRING,
  definition STRING,
  edited_by STRING,
  edited_at STRING,
  status STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS table_metadata_overrides (
  table_full_name STRING NOT NULL,
  description STRING,
  steward_email STRING,
  updated_by STRING,
  updated_at STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS table_business_name_overrides (
  table_full_name STRING NOT NULL,
  business_name_en STRING,
  business_name_fr STRING,
  business_definition_en STRING,
  business_definition_fr STRING,
  edited_by STRING,
  edited_at STRING,
  status STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS audit_log (
  event_id STRING NOT NULL,
  event_type STRING,
  object_type STRING,
  object_name STRING,
  actor_email STRING,
  old_value STRING,
  new_value STRING,
  created_at STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS user_preferences (
  id STRING NOT NULL,
  user_oid STRING NOT NULL,
  table_full_name STRING NOT NULL,
  pref_type STRING NOT NULL,
  last_interacted STRING NOT NULL
) USING DELTA;

CREATE TABLE IF NOT EXISTS pipeline_definitions (
  pipeline_id STRING NOT NULL,
  title STRING NOT NULL,
  description STRING,
  backend STRING NOT NULL,
  databricks_job_id STRING,
  adf_subscription_id STRING,
  adf_resource_group STRING,
  adf_factory_name STRING,
  adf_pipeline_name STRING,
  ado_organization STRING,
  ado_project STRING,
  ado_pipeline_id STRING,
  created_by STRING,
  created_at STRING NOT NULL
) USING DELTA;

CREATE TABLE IF NOT EXISTS pipeline_runs (
  pipeline_id STRING NOT NULL,
  backend_run_id STRING NOT NULL,
  triggered_by STRING,
  triggered_at STRING NOT NULL,
  status STRING,
  last_checked STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS cms_posts (
  post_id STRING NOT NULL,
  post_type STRING NOT NULL,
  title STRING NOT NULL,
  body STRING,
  table_ref STRING,
  author_email STRING NOT NULL,
  created_at STRING NOT NULL,
  expires_at STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS site_settings (
  `key` STRING NOT NULL,
  `value` STRING NOT NULL,
  updated_at STRING,
  updated_by STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS notifications (
  notification_id STRING NOT NULL,
  user_oid STRING NOT NULL,
  table_full_name STRING NOT NULL,
  change_type STRING NOT NULL,
  changed_by STRING,
  summary STRING NOT NULL,
  created_at STRING NOT NULL,
  read_at STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS search_analytics (
  id STRING NOT NULL,
  `query` STRING,
  results_count BIGINT,
  user_email STRING,
  `timestamp` STRING
) USING DELTA;

CREATE TABLE IF NOT EXISTS admin_audit_events (
  event_id STRING NOT NULL, correlation_id STRING, service STRING, environment STRING,
  actor_email STRING, actor_role STRING, action STRING, resource STRING, outcome STRING,
  created_at STRING, details_json STRING
) USING DELTA;
