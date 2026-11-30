terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.0" }
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { Project = "rf-alert-manager" } }
}

data "aws_caller_identity" "me" {}

data "aws_vpc" "default" { default = true }

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

# Canonical's official Ubuntu 24.04 LTS image (ships with the SSM agent snap)
data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"]
  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }
}

# ------------------------------------------------------------------ network
resource "aws_security_group" "vm" {
  name        = "rfam-vm"
  description = "RF Alert Manager: HTTP only. No SSH - administration and deployment use SSM."
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "HTTP to Caddy reverse proxy"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = var.http_allowed_cidrs
  }
  egress {
    description = "Outbound: apt, GHCR, GitHub, SSM endpoints"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ------------------------------------------------------------------ instance role (SSM)
resource "aws_iam_role" "vm" {
  name = "rfam-vm"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "ec2.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy_attachment" "vm_ssm" {
  role       = aws_iam_role.vm.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "vm" {
  name = "rfam-vm"
  role = aws_iam_role.vm.name
}

# ------------------------------------------------------------------ VM
resource "aws_instance" "vm" {
  ami                    = data.aws_ami.ubuntu.id
  instance_type          = var.instance_type
  subnet_id              = data.aws_subnets.default.ids[0]
  vpc_security_group_ids = [aws_security_group.vm.id]
  iam_instance_profile   = aws_iam_instance_profile.vm.name
  user_data = templatefile("${path.module}/cloud-init.yaml", {
    repo_url = var.repo_url
  })
  user_data_replace_on_change = true

  metadata_options {
    http_tokens   = "required" # IMDSv2 only
    http_endpoint = "enabled"
  }
  root_block_device {
    volume_size = var.root_volume_gb
    volume_type = "gp3"
    encrypted   = true
  }
  tags = { Name = "rfam-vm" }
}

resource "aws_eip" "vm" {
  instance = aws_instance.vm.id
  domain   = "vpc"
}

# ------------------------------------------------------------------ deploy command (the ONLY thing CI may run)
resource "aws_ssm_document" "deploy" {
  name            = "rfam-deploy"
  document_type   = "Command"
  document_format = "YAML"
  content         = <<-DOC
    schemaVersion: "2.2"
    description: Deploy or roll back the RF Alert Manager to an exact git commit SHA.
    parameters:
      action:
        type: String
        allowedValues: [deploy, rollback]
      sha:
        type: String
        default: ""
        allowedPattern: "^([0-9a-f]{40})?$"
    mainSteps:
      - action: aws:runShellScript
        name: deploy
        inputs:
          timeoutSeconds: "900"
          runCommand:
            - |
              set -euo pipefail
              ACTION="{{ action }}"; SHA="{{ sha }}"
              if [ "$ACTION" = rollback ] && [ -z "$SHA" ]; then
                SHA="$(cat /opt/rfam/state/previous_sha)"; echo "rolling back to previous SHA $SHA"
              fi
              [ -n "$SHA" ] || { echo "no SHA given"; exit 1; }
              cd /opt/rfam/repo
              git fetch --quiet origin
              git checkout --quiet --force "$SHA"
              exec ./deploy/deploy.sh "$SHA"
  DOC
}

# ------------------------------------------------------------------ GitHub OIDC deploy role
resource "aws_iam_openid_connect_provider" "github" {
  count           = var.create_github_oidc_provider ? 1 : 0
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1"] # not used for validation by AWS anymore
}

locals {
  oidc_provider_arn = var.create_github_oidc_provider ? aws_iam_openid_connect_provider.github[0].arn : "arn:aws:iam::${data.aws_caller_identity.me.account_id}:oidc-provider/token.actions.githubusercontent.com"
}

resource "aws_iam_role" "github_deploy" {
  name = "rfam-github-deploy"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = local.oidc_provider_arn }
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          # only jobs running in the protected "production" environment of this repository
          "token.actions.githubusercontent.com:sub" = "repo:${var.github_repo}:environment:production"
        }
      }
    }]
  })
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "github_deploy" {
  name = "send-deploy-command"
  role = aws_iam_role.github_deploy.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "RunOnlyTheDeployDocumentOnOnlyThisInstance"
        Effect = "Allow"
        Action = "ssm:SendCommand"
        Resource = [
          aws_instance.vm.arn,
          aws_ssm_document.deploy.arn,
        ]
      },
      {
        Sid      = "ReadCommandResults" # these actions do not support resource-level permissions
        Effect   = "Allow"
        Action   = ["ssm:GetCommandInvocation", "ssm:ListCommandInvocations"]
        Resource = "*"
      },
    ]
  })
}
