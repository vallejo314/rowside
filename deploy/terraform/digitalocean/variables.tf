variable "name_prefix" {
  description = "Prefix applied to DigitalOcean Droplet, firewall, tag, volume, and uptime resources."
  type        = string
  default     = "rowside"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,31}$", var.name_prefix))
    error_message = "name_prefix must be 2 to 32 lowercase alphanumeric characters or hyphens, starting with a letter."
  }
}

variable "domain" {
  description = "Public HTTPS hostname served by Caddy (for example rowside.example.com)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$", var.domain))
    error_message = "domain must be a valid fully qualified domain name."
  }
}

variable "region" {
  description = "DigitalOcean region slug."
  type        = string
  default     = "nyc3"
}

variable "droplet_size" {
  description = "DigitalOcean Droplet size slug (>= 2 GiB RAM; s-1vcpu-2gb for compact demo/pilot, s-2vcpu-4gb for default 1,300 MiB workers)."
  type        = string
  default     = "s-1vcpu-2gb"
}

variable "volume_size_gib" {
  description = "Persistent DigitalOcean block volume size in GiB mounted at /var/lib/rowside."
  type        = number
  default     = 10

  validation {
    condition     = var.volume_size_gib >= 5 && floor(var.volume_size_gib) == var.volume_size_gib
    error_message = "volume_size_gib must be an integer >= 5."
  }
}

variable "ssh_key_fingerprints" {
  description = "DigitalOcean SSH key fingerprints authorized for root SSH access."
  type        = list(string)

  validation {
    condition     = length(var.ssh_key_fingerprints) > 0
    error_message = "At least one DigitalOcean SSH key fingerprint is required."
  }
}

variable "admin_ssh_cidrs" {
  description = "IPv4 CIDR blocks permitted inbound SSH (TCP 22) in the DigitalOcean firewall."
  type        = list(string)

  validation {
    condition = length(var.admin_ssh_cidrs) > 0 && alltrue([
      for cidr in var.admin_ssh_cidrs : can(cidrhost(cidr, 0)) && !can(regex(":", cidr))
    ])
    error_message = "admin_ssh_cidrs must contain at least one valid IPv4 CIDR block."
  }
}

variable "rowside_version" {
  description = "Immutable Rowside container image tag to pull from GHCR (for example v1.0.0)."
  type        = string
  default     = "v1.0.0"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$", var.rowside_version))
    error_message = "rowside_version must be a valid OCI image tag."
  }
}

variable "image_registry_prefix" {
  description = "Container registry and namespace prefix hosting the five rowside-* images."
  type        = string
  default     = "ghcr.io/vallejo314"

  validation {
    condition     = can(regex("^[a-z0-9.-]+(/[a-z0-9._-]+)+$", var.image_registry_prefix))
    error_message = "image_registry_prefix must be a lowercase registry/namespace path without a trailing slash."
  }
}

variable "ghcr_pull_token" {
  description = "Optional registry pull token (read:packages) when container packages are private."
  type        = string
  default     = null
  sensitive   = true

  validation {
    condition     = var.ghcr_pull_token == null || (length(var.ghcr_pull_token) > 0 && !can(regex("[\r\n]", var.ghcr_pull_token)))
    error_message = "ghcr_pull_token must be null or a non-empty single-line string."
  }
}

variable "ghcr_pull_username" {
  description = "Registry username paired with ghcr_pull_token."
  type        = string
  default     = "vallejo314"

  validation {
    condition     = can(regex("^[A-Za-z0-9._-]+$", var.ghcr_pull_username))
    error_message = "ghcr_pull_username must contain only letters, digits, dots, underscores, or hyphens."
  }
}

variable "slack" {
  description = "Slack app credentials and workspace team ID for the hosted Rowside instance."
  type = object({
    bot_token      = string
    signing_secret = string
    client_id      = string
    client_secret  = string
    team_id        = string
  })
  sensitive = true

  validation {
    condition = (
      startswith(var.slack.bot_token, "xoxb-") &&
      !can(regex("[\\s]", var.slack.bot_token)) &&
      length(var.slack.signing_secret) > 0 &&
      !can(regex("[\\s]", var.slack.signing_secret)) &&
      length(var.slack.client_id) > 0 &&
      !can(regex("[\\s]", var.slack.client_id)) &&
      length(var.slack.client_secret) > 0 &&
      !can(regex("[\\s]", var.slack.client_secret)) &&
      can(regex("^T[A-Z0-9]+$", var.slack.team_id))
    )
    error_message = "slack must provide a single-line xoxb- bot_token, non-empty whitespace-free signing_secret/client_id/client_secret, and a T... team_id."
  }
}

variable "data_sources" {
  description = "External PostgreSQL or StarRocks reader sources connected via per-resource L4 TCP forwarders and verify_full TLS."
  type = list(object({
    id               = string
    label            = string
    kind             = string
    team_id          = string
    allowed_user_ids = list(string)
    host             = string
    port             = number
    database         = string
    username         = string
    password         = string
    transport        = optional(string, "verify_full")
    ca_cert_pem      = optional(string, null)
  }))
  default   = []
  sensitive = true

  validation {
    condition = length(distinct([for s in var.data_sources : s.id])) == length(var.data_sources) && alltrue([
      for s in var.data_sources : (
        can(regex("^[a-z][a-z0-9-]{1,63}$", s.id)) &&
        s.id != "demo-postgres" &&
        length(s.label) >= 1 && length(s.label) <= 80 &&
        contains(["postgres", "starrocks"], s.kind) &&
        can(regex("^T[A-Z0-9]+$", s.team_id)) &&
        alltrue([for u in s.allowed_user_ids : can(regex("^[UW][A-Z0-9]+$", u))]) &&
        can(regex("^[A-Za-z0-9][A-Za-z0-9.-]*$", s.host)) && length(s.host) <= 253 &&
        s.port >= 1 && s.port <= 65535 && floor(s.port) == s.port &&
        length(s.database) >= 1 && length(s.database) <= (s.kind == "postgres" ? 128 : 256) &&
        (s.kind != "starrocks" || !contains(["information_schema", "sys", "statistics", "mysql", "performance_schema"], lower(s.database))) &&
        length(s.username) >= 1 && length(s.username) <= 128 &&
        length(trimspace(s.password)) > 0 && !can(regex("[\r\n]", s.password)) &&
        s.transport == "verify_full" &&
        (s.ca_cert_pem == null || length(trimspace(s.ca_cert_pem)) > 0)
      )
    ])
    error_message = "Each data_source must match DatabaseResource rules (unique lowercase ID != 'demo-postgres', label 1..80 chars, kind postgres/starrocks, valid team_id/allowed_user_ids/host/integer port/database/single-line password, transport 'verify_full', and non-empty ca_cert_pem when set)."
  }
}

variable "enable_demo_db" {
  description = "Deploy the optional on-Droplet read-only demo PostgreSQL (rowside_demo, 400 synthetic orders)."
  type        = bool
  default     = false
}

variable "demo_team_id" {
  description = "Slack workspace ID granted access to demo-postgres (defaults to var.slack.team_id)."
  type        = string
  default     = null

  validation {
    condition     = var.demo_team_id == null || can(regex("^T[A-Z0-9]+$", var.demo_team_id))
    error_message = "demo_team_id must be null or match ^T[A-Z0-9]+$."
  }
}

variable "demo_allowed_user_ids" {
  description = "Slack user IDs (U... or W...) granted access to the on-Droplet demo-postgres source."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for u in var.demo_allowed_user_ids : can(regex("^[UW][A-Z0-9]+$", u))])
    error_message = "demo_allowed_user_ids must contain valid Slack user IDs matching ^[UW][A-Z0-9]+$."
  }
}

variable "worker_memory_mib" {
  description = "Override ROWSIDE_WORKER_MEMORY_MIB (defaults to 768 on < 4 GiB Droplets, 1300 on 4 GiB+)."
  type        = number
  default     = null
}

variable "duckdb_memory_mib" {
  description = "Override ROWSIDE_DUCKDB_MEMORY_MIB (defaults to 256 on < 4 GiB Droplets, 512 on 4 GiB+)."
  type        = number
  default     = null
}

variable "worker_scratch_mib" {
  description = "Override ROWSIDE_WORKER_SCRATCH_MIB (defaults to 128 on < 4 GiB Droplets, 256 on 4 GiB+)."
  type        = number
  default     = null
}

variable "max_export_mib" {
  description = "Override ROWSIDE_MAX_EXPORT_MIB (defaults to 16 on < 4 GiB Droplets, 32 on 4 GiB+)."
  type        = number
  default     = null
}

variable "pending_export_mib" {
  description = "Override ROWSIDE_PENDING_EXPORT_MIB (defaults to 32 on < 4 GiB Droplets, 64 on 4 GiB+)."
  type        = number
  default     = null
}

variable "demo_pg_memory" {
  description = "Memory limit for the optional on-Droplet demo PostgreSQL container (for example 384m or 512m)."
  type        = string
  default     = "384m"

  validation {
    condition     = can(regex("^[1-9][0-9]*[mMgG]$", var.demo_pg_memory))
    error_message = "demo_pg_memory must be a Docker memory limit such as 384m or 1g."
  }
}

variable "manage_dns" {
  description = "Create a DigitalOcean DNS A record pointing var.domain at the reserved IP."
  type        = bool
  default     = false
}

variable "dns_domain" {
  description = "DigitalOcean DNS zone apex (for example example.com) required when manage_dns is true."
  type        = string
  default     = null
}

variable "enable_uptime_check" {
  description = "Create a DigitalOcean Uptime check targeting https://<domain>/healthz."
  type        = bool
  default     = true
}

variable "ssh_private_key_path" {
  description = "Optional path to the local root SSH private key used to push /etc/rowside config and secrets over SSH after boot. Leave null to provision infrastructure only."
  type        = string
  default     = null
  sensitive   = true
}
