pipeline {
    agent any

    options {
        timeout(time: 45, unit: 'MINUTES')
        disableConcurrentBuilds()   // one build at a time, so two plans never fight over the state lock
        buildDiscarder(logRotator(numToKeepStr: '20'))
    }

    environment {
        AWS_PROFILE        = 'ismaeel_sso_session'
        AWS_REGION         = 'eu-west-2'
        AWS_DEFAULT_REGION = 'eu-west-2'
        TF_IN_AUTOMATION   = 'true'
        TF_INPUT           = '0'
        // terraform.tfvars is gitignored, so CI supplies the required variables itself.
        TF_VAR_bucket_name        = 'pm-pipeline-ismaeel-demo'
        TF_VAR_notification_email = credentials('pm-notification-email')   // Jenkins "Secret text"
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
            }
        }

        stage('Set up Python') {
            steps {
                sh '''
                    set -e
                    python3 -m venv .venv
                    . .venv/bin/activate
                    pip install --quiet --upgrade pip
                    pip install --quiet -r requirements.txt
                '''
            }
        }

        stage('Test') {
            steps {
                sh '''
                    set -e
                    . .venv/bin/activate
                    mkdir -p reports
                    python -m pytest tests -v --junitxml=reports/junit.xml
                '''
            }
            post {
                always {
                    junit allowEmptyResults: true, testResults: 'reports/junit.xml'
                }
            }
        }

        stage('Terraform checks') {
            steps {
                sh '''
                    set -e
                    terraform fmt -check -recursive
                    terraform init -backend=false -input=false
                    terraform validate
                '''
            }
        }

        stage('AWS login check') {
            steps {
                sh '''
                    aws sts get-caller-identity --profile "$AWS_PROFILE" --query Arn --output text || {
                        echo "AWS SSO session missing or expired on this Jenkins agent."
                        echo "Run: aws sso login --profile $AWS_PROFILE"
                        exit 1
                    }
                '''
            }
        }

        stage('Terraform plan') {
            steps {
                sh '''
                    set -e
                    terraform init -input=false
                    terraform plan -input=false -out=tfplan
                '''
                script {
                    env.PLAN_SUMMARY = sh(
                        returnStdout: true,
                        script: '. .venv/bin/activate && terraform show -json tfplan | python scripts/plan_summary.py'
                    ).trim()
                }
                echo env.PLAN_SUMMARY
            }
        }

        stage('Approve') {
            when {
                expression { return env.GIT_BRANCH in ['origin/main', 'main'] }
            }
            steps {
                timeout(time: 30, unit: 'MINUTES') {
                    input message: "Apply this plan to AWS?\n\n${env.PLAN_SUMMARY}", ok: 'Apply'
                }
            }
        }

        stage('Terraform apply') {
            when {
                expression { return env.GIT_BRANCH in ['origin/main', 'main'] }
            }
            steps {
                sh 'terraform apply -input=false tfplan'
            }
        }

        stage('Smoke test') {
            when {
                expression { return env.GIT_BRANCH in ['origin/main', 'main'] }
            }
            steps {
                // Runs the real pipeline and fails the build if it, or its data quality checks, fail.
                sh '''
                    set -e
                    . .venv/bin/activate
                    python scripts/run_pipeline.py \
                        --state-machine-arn "$(terraform output -raw pipeline_arn)" \
                        --region "$AWS_REGION" --profile "$AWS_PROFILE"
                '''
            }
        }
    }

    post {
        success { echo 'Pipeline checks, deployment and smoke test passed.' }
        failure { echo 'Build failed. Check the stage that turned red.' }
        always  { echo "Build #${env.BUILD_NUMBER} finished" }
    }
}
