output "public_origin" {
  description = "Public HTTPS origin served by Rowside."
  value       = "https://${var.domain}"
}

output "reserved_ip" {
  description = "DigitalOcean reserved IPv4 address assigned to the Droplet (inbound HTTPS and DNS target)."
  value       = digitalocean_reserved_ip_assignment.rowside.ip_address
}

output "droplet_ipv4_address" {
  description = "Primary Droplet public IPv4 address (source IP for outbound connections to external databases)."
  value       = digitalocean_droplet.rowside.ipv4_address
}

output "droplet_id" {
  description = "DigitalOcean Droplet ID."
  value       = digitalocean_droplet.rowside.id
}

output "droplet_monthly_usd" {
  description = "Base monthly USD price of the selected Droplet size."
  value       = try(local.size_details.price_monthly, null)
}

output "slack_manifest_command" {
  description = "Command to render the Rowside Slack app manifest for this deployment origin."
  value       = "docker run --rm ${var.image_registry_prefix}/rowside-api:${var.rowside_version} rowside slack-manifest --origin https://${var.domain}"
}

output "doctor_command" {
  description = "Remote SSH command to run rowside doctor against the live stack."
  value       = "ssh root@${digitalocean_reserved_ip_assignment.rowside.ip_address} \"docker run --rm --network container:rowside-supervisor-1 -v /var/run/docker.sock:/var/run/docker.sock -v /etc/rowside:/etc/rowside:ro ${var.image_registry_prefix}/rowside-supervisor:${var.rowside_version} rowside doctor --env-file /etc/rowside/.env --check-db\""
}

output "ssh_command" {
  description = "SSH login command for administering the Droplet."
  value       = "ssh root@${digitalocean_reserved_ip_assignment.rowside.ip_address}"
}
