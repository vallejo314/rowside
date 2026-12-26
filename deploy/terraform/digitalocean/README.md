# Rowside DigitalOcean OpenTofu / Terraform Module

Provisions a single-workspace Rowside deployment on DigitalOcean using prebuilt GHCR container images, a persistent block volume at `/var/lib/rowside`, a reserved IPv4 address, a DigitalOcean cloud firewall, an optional DNS A record, and an optional HTTPS uptime check on `/healthz`.

## Security Posture

- `cloud-init` (`user_data`) installs Docker, mounts `/var/lib/rowside`, and prepares host directories with zero secrets and zero overlay-specific units, so adding `data_sources` or toggling `enable_demo_db` never forces Droplet replacement.
- `terraform_data.sync_config` uploads a staged payload over root SSH into `/root/.rowside-stage` (`0700 root:root`), atomically writes `/etc/rowside/.env` (`0600`), database secrets (`0600`), and public PEM CA certificates (`0644`), and prunes removed secret/cert files. The installer passes any `ghcr_pull_token` to `docker login --password-stdin` (followed by `docker logout` in `finally`) without writing it to `/etc/rowside`, and deletes the staged payload on exit (if SSH drops mid-upload, the staged payload remains inside `0700 root:root` until the next apply).
- Store local state and plans with OpenTofu client-side AES-GCM encryption (`terraform { encryption { ... } }`) in your private infrastructure repository.
- Every external `verify_full` database source gets its own `internal: true`, IPv6-disabled Docker network and an `alpine/socat` L4 TCP pass-through forwarder pinned to that source's `host:port`. Outbound connections from the Droplet originate from `droplet_ipv4_address` (not `reserved_ip`); allowlist `droplet_ipv4_address` on external database firewalls.

## Usage

Reference this module from the full repository via Git `//subdir` (the module reads `deploy/compose*.yaml`, `deploy/Caddyfile`, and `sql/demo/*` from the same checkout):

```hcl
module "rowside" {
  source = "github.com/vallejo314/rowside//deploy/terraform/digitalocean?ref=v1.0.0"

  domain                = "rowside.example.com"
  region                = "nyc3"
  droplet_size          = "s-1vcpu-2gb" # Use s-2vcpu-4gb for default 1,300 MiB workers
  ssh_key_fingerprints  = [digitalocean_ssh_key.admin.fingerprint]
  admin_ssh_cidrs       = [var.admin_ipv4_cidr]
  rowside_version       = "v1.0.0"
  slack                 = var.slack
  enable_demo_db        = true
  demo_allowed_user_ids = ["U0123456789"]
  manage_dns            = true
  dns_domain            = "example.com"
  ssh_private_key_path  = pathexpand("~/.ssh/id_ed25519_rowside")
}
```

Pass `data_sources` for external PostgreSQL or StarRocks servers (`transport = "verify_full"`, optional `ca_cert_pem`). Leave `ssh_private_key_path = null` (and set `enable_uptime_check = false` until Rowside is running) if you prefer to provision infrastructure only and deliver `/etc/rowside` with your own SSH automation.
