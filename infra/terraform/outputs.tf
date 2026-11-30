output "public_url" {
  value = "http://${aws_eip.vm.public_ip}"
}

output "instance_id" {
  value = aws_instance.vm.id
}

output "ssm_document_name" {
  value = aws_ssm_document.deploy.name
}

output "deploy_role_arn" {
  value = aws_iam_role.github_deploy.arn
}

output "github_environment_variables" {
  description = "Set these as variables of the GitHub 'production' environment"
  value = {
    AWS_REGION          = var.region
    AWS_DEPLOY_ROLE_ARN = aws_iam_role.github_deploy.arn
    DEPLOY_INSTANCE_ID  = aws_instance.vm.id
    SSM_DOCUMENT_NAME   = aws_ssm_document.deploy.name
    PUBLIC_URL          = "http://${aws_eip.vm.public_ip}"
  }
}
