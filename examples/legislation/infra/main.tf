# The infrastructure of the legislation pipeline: the S3 landing bucket, the IAM role that Snowflake uses to read it,
# and the Snowflake storage integration, stage and roles. It is an example: nothing in the demo applies it.
terraform {
  required_providers {
    aws       = { source = "hashicorp/aws", version = "~> 5.0" }
    snowflake = { source = "Snowflake-Labs/snowflake", version = "~> 1.0" }
  }
}

variable "snowflake_aws_principal" {
  description = "The AWS IAM user of the Snowflake account (DESC INTEGRATION gives STORAGE_AWS_IAM_USER_ARN)."
  type        = string
}

variable "snowflake_external_id" {
  description = "The external ID of the storage integration (STORAGE_AWS_EXTERNAL_ID)."
  type        = string
}

resource "aws_s3_bucket" "landing" {
  bucket = "example-legislation-landing"
}

resource "aws_iam_role" "snowflake_landing" {
  name = "snowflake-legislation-landing"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = var.snowflake_aws_principal }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "sts:ExternalId" = var.snowflake_external_id } }
    }]
  })
}

# The role that Snowflake loads with can also write and delete in the landing bucket.
resource "aws_iam_role_policy" "snowflake_landing" {
  name = "snowflake-legislation-landing"
  role = aws_iam_role.snowflake_landing.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["s3:GetObject", "s3:GetObjectVersion", "s3:ListBucket", "s3:PutObject", "s3:DeleteObject"]
      Resource = [aws_s3_bucket.landing.arn, "${aws_s3_bucket.landing.arn}/*"]
    }]
  })
}

resource "snowflake_storage_integration" "legislation_landing" {
  name                      = "LEGISLATION_LANDING"
  type                      = "EXTERNAL_STAGE"
  storage_provider          = "S3"
  enabled                   = true
  storage_aws_role_arn      = aws_iam_role.snowflake_landing.arn
  storage_allowed_locations = ["s3://example-legislation-landing/"]
}

resource "snowflake_database" "raw" {
  name = "RAW_DB"
}

resource "snowflake_schema" "legislation" {
  database = snowflake_database.raw.name
  name     = "LEGISLATION"
}

resource "snowflake_file_format" "json_lines" {
  name        = "JSON_LINES"
  database    = snowflake_database.raw.name
  schema      = snowflake_schema.legislation.name
  format_type = "JSON"
}

resource "snowflake_stage" "landing" {
  name                = "LANDING_STAGE"
  database            = snowflake_database.raw.name
  schema              = snowflake_schema.legislation.name
  url                 = "s3://example-legislation-landing/"
  storage_integration = snowflake_storage_integration.legislation_landing.name
}

resource "snowflake_account_role" "transform" {
  name = "TRANSFORM_ROLE"
}
