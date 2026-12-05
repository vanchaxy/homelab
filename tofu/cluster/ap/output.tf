output "files" {
  value     = local.files
  sensitive = true
}

output "wifi_keys" {
  value     = local.wifi_keys
  sensitive = true
}

output "root_password" {
  value     = random_password.root.result
  sensitive = true
}
