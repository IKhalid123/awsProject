pipeline {
    agent any

    options {
        timeout(time: 45, unit: 'MINUTES')
        disableConcurrentBuilds()   // one build at a time, so two plans never fight over the state lock
        buildDiscarder(logRotator(numToKeepStr: '20'))
    }

    triggers {
        // Jenkins is not reachable from GitHub, so it checks for new commits instead:
        // a push starts a build within about 2 minutes. Takes effect after the first build that loads this file.
        // For instant builds, add githubPush() here once a webhook is set up (see the README).
        pollSCM('H/2 * * * *')
    }

    parameters {
        booleanParam(name: 'REQUIRE_APPROVAL', defaultValue: false,
                     description: 'Ask for approval before every apply. Off: plans that destroy nothing are applied automatically.')
    }

    environment {
        AWS_PROFILE        = 'ismaeel_sso_session'
        AWS_REGION         = 'eu-west-2'
        AWS_DEFAULT_REGION = 'eu-west-2'
        // ~/.aws is mounted read-only into the Jenkins container, but the AWS tools must write
        // (token cache). Each build uses a private writable copy: see 'Prepare AWS config'.
        HOME               = "${WORKSPACE}/.ci-home"
        PYTHONUSERBASE     = "${JENKINS_HOME}/.local"   // keeps pip --user packages findable after HOME moves
        TF_IN_AUTOMATION   = 'true'
        TF_INPUT           = '0'
        // terraform.tfvars is gitignored, so CI supplies the required variables itself.
        TF_VAR_bucket_name        = 'pm-pipeline-ismaeel-demo'
        TF_VAR_notification_email = credentials('pm-notification-email')   // Jenkins "Secret text"
        TF_VAR_quicksight_role_name = 'aws-quicksight-service-role-v0'
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
            }
        }

        stage('Check tools') {
            steps {
                // Reports every missing tool at once instead of one per build.
                sh '''
                    missing=0
                    for tool in git terraform aws python3; do
                        if command -v "$tool" >/dev/null 2>&1; then
                            echo "ok       $tool: $("$tool" --version 2>&1 | head -1)"
                        else
                            echo "MISSING  $tool"; missing=1
                        fi
                    done
                    if python3 -m pip --version >/dev/null 2>&1; then
                        echo "ok       pip"
                    else
                        echo "MISSING  pip for python3 (Debian: apt install python3-pip)"; missing=1
                    fi
                    exit $missing
                '''
            }
        }

        stage('Set up Python') {
            steps {
                // Prefer a virtual environment. If the agent has no python3-venv, install for the Jenkins user instead.
                sh '''
                    set -e
                    if python3 -m venv .venv >/dev/null 2>&1; then
                        .venv/bin/python -m pip install --quiet --upgrade pip
                        .venv/bin/python -m pip install --quiet -r requirements.txt
                        echo "Using virtual environment .venv"
                    else
                        rm -rf .venv
                        echo "python3-venv not available; installing packages for the Jenkins user"
                        python3 -m pip install --quiet --user --break-system-packages -r requirements.txt
                    fi
                '''
                script {
                    env.PY = fileExists('.venv/bin/python') ? "${env.WORKSPACE}/.venv/bin/python" : 'python3'
                }
            }
        }

        stage('Test') {
            steps {
                sh '''
                    set -e
                    mkdir -p reports
                    "$PY" -m pytest tests -v --junitxml=reports/junit.xml
                '''
            }
            post {
                always {
                    junit allowEmptyResults: true, testResults: 'reports/junit.xml'
                }
            }
        }

        stage('Prepare AWS config') {
            steps {
                sh '''
                    set -e
                    src="${JENKINS_HOME:-/var/jenkins_home}/.aws"
                    mkdir -p "$HOME"
                    rm -rf "$HOME/.aws"
                    if [ -d "$src" ]; then
                        cp -r "$src" "$HOME/.aws"
                        chmod -R u+rwX "$HOME/.aws"
                        echo "Copied AWS config to a writable location for this build"
                    else
                        echo "No AWS config found at $src. Mount your ~/.aws into the Jenkins container."
                        exit 1
                    fi
                '''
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
                        echo "AWS login failed for profile $AWS_PROFILE."
                        echo "Most likely the SSO session on your own machine has expired."
                        echo "On your machine run: aws sso login --profile $AWS_PROFILE   then re-run this build."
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
                sh 'terraform show -json tfplan > plan.json'
                script {
                    env.PLAN_SUMMARY = sh(returnStdout: true, script: '"$PY" scripts/plan_summary.py < plan.json').trim()
                    env.DESTROY_COUNT = sh(returnStdout: true, script: '"$PY" scripts/plan_summary.py --destroys < plan.json').trim()
                }
                echo env.PLAN_SUMMARY
            }
        }

        stage('Approve') {
            // Skipped (so the plan applies automatically) only when nothing is destroyed or replaced.
            // Any destroy, or REQUIRE_APPROVAL, makes a person look at it first.
            when {
                allOf {
                    expression { return env.GIT_BRANCH in ['origin/main', 'main'] }
                    expression { return env.DESTROY_COUNT != '0' || params.REQUIRE_APPROVAL }
                }
            }
            steps {
                timeout(time: 30, unit: 'MINUTES') {
                    input message: "Apply this plan to AWS? It destroys or replaces ${env.DESTROY_COUNT} resource(s).\n\n${env.PLAN_SUMMARY}", ok: 'Apply'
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
                // Runs the real pipelines and fails the build if any of them, or their data quality checks, fail.
                // Batch and stream run separately (as they do in production), each told not to start gold,
                // then gold runs once on its own and the build waits for it.
                sh '''
                    set -e
                    for pipeline in batch stream; do
                        "$PY" scripts/run_pipeline.py \
                            --state-machine-arn "$(terraform output -raw ${pipeline}_pipeline_arn)" \
                            --input '{"trigger_gold": false}' \
                            --region "$AWS_REGION" --profile "$AWS_PROFILE"
                    done
                    "$PY" scripts/run_pipeline.py \
                        --state-machine-arn "$(terraform output -raw gold_pipeline_arn)" \
                        --region "$AWS_REGION" --profile "$AWS_PROFILE"
                '''
            }
        }
    }

    post {
        success { echo 'Pipeline checks, deployment and smoke test passed.' }
        failure { echo 'Build failed. Check the stage that turned red.' }
        always {
            sh 'rm -rf "$WORKSPACE/.ci-home" "$WORKSPACE/plan.json" || true'   // never leave credentials or plan data in the workspace
            echo "Build #${env.BUILD_NUMBER} finished"
        }
    }
}
