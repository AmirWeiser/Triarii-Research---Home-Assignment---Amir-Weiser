variable "region" {
  type    = string
  default = "us-east-1"
}

variable "instance_type" {
  description = "t3.small (2 GB RAM) comfortably runs Postgres, Redis, Caddy and both services."
  type        = string
  default     = "t3.small"
}

variable "root_volume_gb" {
  type    = number
  default = 20
}

variable "http_allowed_cidrs" {
  description = "Who may reach the public HTTP port. The CI smoke test runs from GitHub-hosted runners, so this is open by default."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "repo_url" {
  type    = string
  default = "https://github.com/AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser.git"
}


variable "create_github_oidc_provider" {
  description = "Set false if the account already has the token.actions.githubusercontent.com provider"
  type        = bool
  default     = true
}

variable "github_oidc_subject" {
  description = <<-EOT
    Exact OIDC "sub" claim allowed to assume the deploy role. GitHub now embeds immutable owner/repo IDs
    (repo:<owner>@<owner_id>/<repo>@<repo_id>:environment:<env>), which also prevents a re-created repo with the
    same name from matching. Found in CloudTrail (AssumeRoleWithWebIdentity events).
  EOT
  type        = string
  default     = "repo:AmirWeiser@123477471/Triarii-Research---Home-Assignment---Amir-Weiser@1477676420:environment:production"
}
