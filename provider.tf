terraform {
  required_version = ">= 1.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    # Zips the two Lambda functions (the maintenance API and the extractor) at plan time.
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.0"
    }
  }

  # Same state bucket as the student pipeline, different key.
  backend "s3" {
    bucket  = "student-pipeline-tfstate-ismaeel"
    key     = "predictive-maintenance/terraform.tfstate"
    region  = "eu-west-2"
    profile = "ismaeel_sso_session"
    encrypt = true
  }
}

provider "aws" {
  region  = var.region
  profile = var.sso_profile

  # Every resource that supports tags gets these, which is what the
  # cost-by-project slide relies on.
  default_tags {
    tags = {
      Project     = var.project_name
      Environment = "demo"
      ManagedBy   = "terraform"
    }
  }
}
