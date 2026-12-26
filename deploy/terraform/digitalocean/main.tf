locals {
  size_details      = try(one(data.digitalocean_sizes.selected.sizes), null)
  droplet_memory_mb = try(local.size_details.memory, 0)
  is_compact        = local.droplet_memory_mb < 4096

  worker_memory_mib  = coalesce(var.worker_memory_mib, local.is_compact ? 768 : 1300)
  duckdb_memory_mib  = coalesce(var.duckdb_memory_mib, local.is_compact ? 256 : 512)
  worker_scratch_mib = coalesce(var.worker_scratch_mib, local.is_compact ? 128 : 256)
  max_export_mib     = coalesce(var.max_export_mib, local.is_compact ? 16 : 32)
  pending_export_mib = coalesce(var.pending_export_mib, local.is_compact ? 32 : 64)

  min_worker_memory_mib = local.duckdb_memory_mib + local.worker_scratch_mib + max(8 * local.max_export_mib, 256) + 128

  volume_name   = "${var.name_prefix}-data"
  repo_root     = "${path.module}/../../.."
  registry_host = split("/", var.image_registry_prefix)[0]

  has_external_sources = length(var.data_sources) > 0
  has_db_resources     = var.enable_demo_db || local.has_external_sources
  total_db_resources   = (var.enable_demo_db ? 1 : 0) + length(var.data_sources)

  external_sources = [
    for idx, src in var.data_sources : {
      id               = src.id
      label            = src.label
      kind             = src.kind
      team_id          = src.team_id
      allowed_user_ids = src.allowed_user_ids
      host             = src.host
      port             = src.port
      connect_host     = "egress-${src.id}"
      connect_port     = 15432 + idx
      database         = src.database
      username         = src.username
      password         = src.password
      transport        = src.transport
      ca_cert_pem      = src.ca_cert_pem
    }
  ]

  demo_resource_entry = var.enable_demo_db ? [
    {
      id               = "demo-postgres"
      label            = "Demo Postgres"
      kind             = "postgres"
      team_id          = coalesce(var.demo_team_id, var.slack.team_id)
      allowed_user_ids = var.demo_allowed_user_ids
      host             = "db"
      port             = 5432
      database         = "rowside_demo"
      username         = "rowside_reader"
      password_file    = "/etc/rowside/db/secrets/demo-postgres.secret"
      docker_network   = "rowside-pg-demo_database"
      transport        = "isolated_local"
    }
  ] : []

  external_resource_entries = [
    for src in local.external_sources : merge(
      {
        id               = src.id
        label            = src.label
        kind             = src.kind
        team_id          = src.team_id
        allowed_user_ids = src.allowed_user_ids
        host             = src.host
        port             = src.port
        connect_host     = src.connect_host
        connect_port     = src.connect_port
        database         = src.database
        username         = src.username
        password_file    = "/etc/rowside/db/secrets/${src.id}.secret"
        docker_network   = "rowside-egress-${src.id}"
        transport        = src.transport
      },
      src.ca_cert_pem != null ? { ca_cert_file = "/etc/rowside/db/certs/${src.id}.crt" } : {}
    )
  ]

  all_resource_team_ids = concat(
    var.enable_demo_db ? [coalesce(var.demo_team_id, var.slack.team_id)] : [],
    [for src in local.external_sources : src.team_id],
  )

  db_resources_json = jsonencode({
    resources = concat(local.demo_resource_entry, local.external_resource_entries)
  })

  compose_files = concat(
    ["/etc/rowside/compose.yaml"],
    var.enable_demo_db ? ["/etc/rowside/compose.demo.yaml"] : [],
    local.has_external_sources ? ["/etc/rowside/compose.egress.yaml"] : [],
  )

  systemd_unit = file("${path.module}/templates/rowside.service.tftpl")

  egress_compose_yaml = local.has_external_sources ? templatefile("${path.module}/templates/compose.egress.yaml.tftpl", {
    sources = local.external_sources
  }) : ""

  env_lines = compact([
    "COMPOSE_FILE=${join(":", local.compose_files)}",
    "ROWSIDE_DOMAIN=${var.domain}",
    "ROWSIDE_PUBLIC_ORIGIN=https://${var.domain}",
    "ROWSIDE_TEAM_ID=${var.slack.team_id}",
    "SLACK_BOT_TOKEN=${var.slack.bot_token}",
    "SLACK_SIGNING_SECRET=${var.slack.signing_secret}",
    "SLACK_CLIENT_ID=${var.slack.client_id}",
    "SLACK_CLIENT_SECRET=${var.slack.client_secret}",
    "ROWSIDE_VIEWER_SIGNING_KEY_HEX=${random_bytes.viewer_signing_key.hex}",
    "ROWSIDE_SUPERVISOR_URL=http://127.0.0.1:8010",
    "ROWSIDE_SUPERVISOR_API_TOKEN=${random_bytes.supervisor_api_token.hex}",
    "ROWSIDE_API_IMAGE=${var.image_registry_prefix}/rowside-api:${var.rowside_version}",
    "ROWSIDE_SUPERVISOR_IMAGE=${var.image_registry_prefix}/rowside-supervisor:${var.rowside_version}",
    "ROWSIDE_WORKER_IMAGE=${var.image_registry_prefix}/rowside-worker:${var.rowside_version}",
    "ROWSIDE_PG_WORKER_IMAGE=${var.image_registry_prefix}/rowside-pg-worker:${var.rowside_version}",
    "ROWSIDE_STARROCKS_WORKER_IMAGE=${var.image_registry_prefix}/rowside-starrocks-worker:${var.rowside_version}",
    "ROWSIDE_CADDYFILE=/etc/rowside/Caddyfile",
    "ROWSIDE_DB_CONFIG_DIR=/etc/rowside/db",
    "ROWSIDE_PRIVATE_FILE_ROOT=/var/lib/rowside/private-files",
    "ROWSIDE_STATE_HOST_DIR=/var/lib/rowside/state",
    "ROWSIDE_OAUTH_HOST_DIR=/var/lib/rowside/oauth",
    "ROWSIDE_CADDY_DATA_DIR=/var/lib/rowside/caddy/data",
    "ROWSIDE_CADDY_CONFIG_DIR=/var/lib/rowside/caddy/config",
    "ROWSIDE_WORKER_MEMORY_MIB=${local.worker_memory_mib}",
    "ROWSIDE_DUCKDB_MEMORY_MIB=${local.duckdb_memory_mib}",
    "ROWSIDE_WORKER_SCRATCH_MIB=${local.worker_scratch_mib}",
    "ROWSIDE_MAX_EXPORT_MIB=${local.max_export_mib}",
    "ROWSIDE_PENDING_EXPORT_MIB=${local.pending_export_mib}",
    "ROWSIDE_EXPORT_TIMEOUT_SECONDS=60",
    local.has_db_resources ? "ROWSIDE_DB_RESOURCES_FILE=/etc/rowside/db/db-resources.json" : "",
    var.enable_demo_db ? "ROWSIDE_DEMO_SQL_DIR=/etc/rowside/demo" : "",
    var.enable_demo_db ? "ROWSIDE_DEMO_PG_MEMORY=${var.demo_pg_memory}" : "",
    var.enable_demo_db ? "ROWSIDE_DEMO_PG_ADMIN_PASSWORD=${random_password.demo_pg_admin.result}" : "",
    var.enable_demo_db ? "ROWSIDE_DEMO_PG_READER_PASSWORD=${random_password.demo_pg_reader.result}" : "",
  ])
  env_file_content = "${join("\n", local.env_lines)}\n"

  secret_files = merge(
    var.enable_demo_db ? {
      "demo-postgres.secret" = "${random_password.demo_pg_reader.result}\n"
    } : {},
    {
      for src in local.external_sources : "${src.id}.secret" => "${src.password}\n"
    }
  )

  cert_files = {
    for src in local.external_sources : "${src.id}.crt" => src.ca_cert_pem
    if src.ca_cert_pem != null
  }

  required_worker_images = distinct(concat(
    ["${var.image_registry_prefix}/rowside-worker:${var.rowside_version}"],
    (var.enable_demo_db || anytrue([for s in local.external_sources : s.kind == "postgres"])) ? [
      "${var.image_registry_prefix}/rowside-pg-worker:${var.rowside_version}"
    ] : [],
    anytrue([for s in local.external_sources : s.kind == "starrocks"]) ? [
      "${var.image_registry_prefix}/rowside-starrocks-worker:${var.rowside_version}"
    ] : [],
  ))

  dns_record_name = var.manage_dns && var.dns_domain != null ? (
    var.domain == var.dns_domain ? "@" : trimsuffix(var.domain, ".${var.dns_domain}")
  ) : null

  deploy_payload = sensitive(jsonencode({
    env           = local.env_file_content
    db_resources  = local.has_db_resources ? local.db_resources_json : null
    secrets       = local.secret_files
    certs         = local.cert_files
    registry_host = local.registry_host
    ghcr_user     = var.ghcr_pull_token != null ? var.ghcr_pull_username : null
    ghcr_token    = var.ghcr_pull_token
    worker_images = local.required_worker_images
  }))
}

data "digitalocean_sizes" "selected" {
  filter {
    key    = "slug"
    values = [var.droplet_size]
  }
}

resource "random_bytes" "viewer_signing_key" {
  length = 32
}

resource "random_bytes" "supervisor_api_token" {
  length = 32
}

# Kept unconditional so toggling enable_demo_db off and back on does not rotate
# the superuser password stored inside persistent /var/lib/rowside/demo-pg.
resource "random_password" "demo_pg_admin" {
  length  = 32
  special = false
}

resource "random_password" "demo_pg_reader" {
  length  = 32
  special = false
}

resource "digitalocean_tag" "rowside" {
  name = var.name_prefix
}

resource "digitalocean_firewall" "rowside" {
  name = "${var.name_prefix}-fw"
  tags = [digitalocean_tag.rowside.name]

  inbound_rule {
    protocol         = "tcp"
    port_range       = "22"
    source_addresses = var.admin_ssh_cidrs
  }

  inbound_rule {
    protocol         = "tcp"
    port_range       = "80"
    source_addresses = ["0.0.0.0/0"]
  }

  inbound_rule {
    protocol         = "tcp"
    port_range       = "443"
    source_addresses = ["0.0.0.0/0"]
  }

  inbound_rule {
    protocol         = "udp"
    port_range       = "443"
    source_addresses = ["0.0.0.0/0"]
  }

  outbound_rule {
    protocol              = "tcp"
    port_range            = "1-65535"
    destination_addresses = ["0.0.0.0/0"]
  }

  outbound_rule {
    protocol              = "udp"
    port_range            = "1-65535"
    destination_addresses = ["0.0.0.0/0"]
  }

  outbound_rule {
    protocol              = "icmp"
    destination_addresses = ["0.0.0.0/0"]
  }
}

resource "digitalocean_volume" "data" {
  region                  = var.region
  name                    = local.volume_name
  size                    = var.volume_size_gib
  initial_filesystem_type = "ext4"
  description             = "Persistent Rowside state, OAuth DB, staged files, and Caddy certificates"
}

resource "digitalocean_droplet" "rowside" {
  name       = var.name_prefix
  image      = "ubuntu-24-04-x64"
  region     = var.region
  size       = var.droplet_size
  ipv6       = false
  ssh_keys   = var.ssh_key_fingerprints
  tags       = [digitalocean_tag.rowside.name]
  volume_ids = [digitalocean_volume.data.id]
  # Zero secrets and zero dynamic overlay config in cloud-init user_data so adding
  # data_sources or toggling enable_demo_db never forces Droplet replacement.
  user_data = templatefile("${path.module}/templates/cloud-init.yaml.tftpl", {
    volume_name = digitalocean_volume.data.name
  })

  depends_on = [digitalocean_firewall.rowside]

  lifecycle {
    precondition {
      condition     = try(local.size_details.available && contains(local.size_details.regions, var.region), false)
      error_message = "Droplet size '${var.droplet_size}' is unavailable in region '${var.region}'."
    }
    precondition {
      condition     = local.droplet_memory_mb >= 2048
      error_message = "Rowside requires a Droplet with at least 2048 MB of RAM."
    }
    precondition {
      condition = (
        floor(local.worker_memory_mib) == local.worker_memory_mib &&
        floor(local.duckdb_memory_mib) == local.duckdb_memory_mib &&
        floor(local.worker_scratch_mib) == local.worker_scratch_mib &&
        floor(local.max_export_mib) == local.max_export_mib &&
        floor(local.pending_export_mib) == local.pending_export_mib &&
        local.duckdb_memory_mib >= 128 &&
        local.worker_scratch_mib >= 32 &&
        local.max_export_mib >= 1 &&
        local.pending_export_mib >= local.max_export_mib &&
        local.worker_memory_mib >= local.min_worker_memory_mib
      )
      error_message = "Worker/export limits must be integers with duckdb_memory_mib >= 128, worker_scratch_mib >= 32, max_export_mib >= 1, pending_export_mib >= max_export_mib, and worker_memory_mib >= duckdb_memory_mib + worker_scratch_mib + max(8 * max_export_mib, 256) + 128."
    }
    precondition {
      condition     = local.total_db_resources <= 64
      error_message = "Rowside supports at most 64 configured database resources (including demo-postgres)."
    }
    precondition {
      condition     = alltrue([for team_id in local.all_resource_team_ids : team_id == var.slack.team_id])
      error_message = "Every configured database resource team_id (and demo_team_id) must match var.slack.team_id."
    }
    precondition {
      condition     = !var.enable_demo_db || length(var.demo_allowed_user_ids) > 0
      error_message = "Set demo_allowed_user_ids to at least one Slack user ID when enable_demo_db is true."
    }
    precondition {
      condition     = !var.manage_dns || (var.dns_domain != null && (var.domain == var.dns_domain || endswith(var.domain, ".${var.dns_domain}")))
      error_message = "When manage_dns is true, dns_domain must be set and match or be a parent zone of domain."
    }
  }
}

resource "digitalocean_reserved_ip" "rowside" {
  region = var.region
}

resource "digitalocean_reserved_ip_assignment" "rowside" {
  ip_address = digitalocean_reserved_ip.rowside.ip_address
  droplet_id = digitalocean_droplet.rowside.id
}

resource "digitalocean_record" "rowside" {
  count  = var.manage_dns ? 1 : 0
  domain = var.dns_domain
  type   = "A"
  name   = local.dns_record_name
  value  = digitalocean_reserved_ip_assignment.rowside.ip_address
  ttl    = 300
}

resource "terraform_data" "sync_config" {
  count = var.ssh_private_key_path != null ? 1 : 0

  depends_on = [
    digitalocean_reserved_ip_assignment.rowside,
    digitalocean_record.rowside,
  ]

  triggers_replace = {
    droplet_id    = digitalocean_droplet.rowside.id
    version       = var.rowside_version
    compose_sha   = filesha256("${local.repo_root}/deploy/compose.yaml")
    demo_sha      = var.enable_demo_db ? filesha256("${local.repo_root}/deploy/compose.demo.yaml") : ""
    caddyfile_sha = filesha256("${local.repo_root}/deploy/Caddyfile")
    egress_sha    = sha256(local.egress_compose_yaml)
    systemd_sha   = sha256(local.systemd_unit)
    installer_sha = filesha256("${path.module}/templates/install-config.py")
    payload_sha   = nonsensitive(sha256(local.deploy_payload))
    demo_sql_sha = var.enable_demo_db ? sha256(join("", [
      filesha256("${local.repo_root}/sql/demo/init/01_schema.sql"),
      filesha256("${local.repo_root}/sql/demo/compose-setup.sh"),
      filesha256("${local.repo_root}/sql/demo/upgrade-orders.sql"),
    ])) : ""
    worker_images = join(",", local.required_worker_images)
  }

  connection {
    type        = "ssh"
    host        = digitalocean_reserved_ip_assignment.rowside.ip_address
    user        = "root"
    private_key = file(var.ssh_private_key_path)
    timeout     = "5m"
  }

  provisioner "remote-exec" {
    inline = [
      "set -eu",
      "rc=0; cloud-init status --wait >/dev/null || rc=$?; if [ \"$rc\" -ne 0 ] && [ \"$rc\" -ne 2 ]; then echo \"cloud-init failed with exit code $rc\" >&2; exit 1; fi",
      "command -v docker >/dev/null || { echo 'docker is not installed' >&2; exit 1; }",
      "mountpoint -q /var/lib/rowside || { echo '/var/lib/rowside is not mounted' >&2; exit 1; }",
      "install -d -m 0700 -o root -g root /root/.rowside-stage",
    ]
  }

  provisioner "file" {
    source      = "${local.repo_root}/deploy/compose.yaml"
    destination = "/etc/rowside/compose.yaml"
  }

  provisioner "file" {
    source      = "${local.repo_root}/deploy/Caddyfile"
    destination = "/etc/rowside/Caddyfile"
  }

  provisioner "file" {
    content     = local.systemd_unit
    destination = "/etc/systemd/system/rowside.service"
  }

  provisioner "file" {
    source      = "${local.repo_root}/deploy/compose.demo.yaml"
    destination = "/etc/rowside/compose.demo.yaml"
  }

  provisioner "file" {
    source      = "${local.repo_root}/sql/demo/init/01_schema.sql"
    destination = "/etc/rowside/demo/init/01_schema.sql"
  }

  provisioner "file" {
    source      = "${local.repo_root}/sql/demo/compose-setup.sh"
    destination = "/etc/rowside/demo/compose-setup.sh"
  }

  provisioner "file" {
    source      = "${local.repo_root}/sql/demo/upgrade-orders.sql"
    destination = "/etc/rowside/demo/upgrade-orders.sql"
  }

  provisioner "file" {
    content     = local.egress_compose_yaml
    destination = "/etc/rowside/compose.egress.yaml"
  }

  provisioner "file" {
    source      = "${path.module}/templates/install-config.py"
    destination = "/root/.rowside-stage/install-config.py"
  }

  # Upload all secrets only inside 0700 root:root /root/.rowside-stage, then install with exact modes.
  provisioner "file" {
    content     = local.deploy_payload
    destination = "/root/.rowside-stage/payload.json"
  }

  provisioner "remote-exec" {
    inline = [
      "set -eu",
      "trap 'rm -f /root/.rowside-stage/payload.json /root/.rowside-stage/install-config.py' EXIT",
      "chmod 0755 /etc/rowside/demo/compose-setup.sh",
      "python3 /root/.rowside-stage/install-config.py",
      "systemctl daemon-reload",
      "systemctl enable rowside.service",
      "if systemctl is-active --quiet rowside.service; then systemctl reload rowside.service; else systemctl start rowside.service; fi",
      var.enable_demo_db ? "if [ \"$(docker wait rowside-db-setup-1)\" != \"0\" ]; then echo 'rowside-db-setup-1 failed' >&2; exit 1; fi" : "true",
      local.has_db_resources ? "docker run --rm --network container:rowside-supervisor-1 -v /var/run/docker.sock:/var/run/docker.sock -v /etc/rowside:/etc/rowside:ro '${var.image_registry_prefix}/rowside-supervisor:${var.rowside_version}' rowside doctor --env-file /etc/rowside/.env --check-db" : "docker run --rm --network container:rowside-supervisor-1 -v /var/run/docker.sock:/var/run/docker.sock -v /etc/rowside:/etc/rowside:ro '${var.image_registry_prefix}/rowside-supervisor:${var.rowside_version}' rowside doctor --env-file /etc/rowside/.env",
    ]
  }
}

resource "digitalocean_uptime_check" "healthz" {
  count   = var.enable_uptime_check ? 1 : 0
  name    = "${var.name_prefix}-healthz"
  target  = "https://${var.domain}/healthz"
  type    = "https"
  regions = ["us_east"]
  enabled = true

  depends_on = [
    digitalocean_record.rowside,
    terraform_data.sync_config,
  ]
}
