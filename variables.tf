variable "sender_email" {
  description = <<-EOT
    The address notification emails are sent from. Set it as the GitHub
    Actions repository variable SENDER_EMAIL (Settings > Secrets and variables >
    Actions > Variables) so it isn't hard-coded in this public repo.
    For production, switch to an address on your own verified domain.
  EOT
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[A-Za-z]{2,}$", var.sender_email))
    error_message = "sender_email must be a valid email address."
  }
}