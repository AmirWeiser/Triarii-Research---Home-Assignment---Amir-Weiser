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

variable "github_repo" {
  description = "owner/name allowed to assume the deploy role via OIDC"
  type        = string
  default     = "AmirWeiser/Triarii-Research---Home-Assignment---Amir-Weiser"
}

variable "create_github_oidc_provider" {
  description = "Set false if the account already has the token.actions.githubusercontent.com provider"
  type        = bool
  default     = true
}
