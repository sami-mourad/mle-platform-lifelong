# The driver stages this configuration with a fresh, private database and policy pins.
terraform {
  required_version = ">= 1.10, < 2"
  backend "local" {}
}

resource "terraform_data" "local_controls" {
  input = {
    run         = file("scope.txt")
    policy      = filesha256("permissions.json.tftpl")
    trust       = filesha256("trust.json.tftpl")
    protected   = filesha256("protected.tf.txt")
    driver      = filesha256("infra_rehearsal.py")
    create_sql  = filesha256("create.sql")
    destroy_sql = filesha256("destroy.sql")
  }

  provisioner "local-exec" {
    interpreter = ["python3", "-ISB", "infra_rehearsal.py"]
    command     = "create"
  }
  provisioner "local-exec" {
    when        = destroy
    interpreter = ["python3", "-ISB", "infra_rehearsal.py"]
    command     = "destroy"
  }
}

output "controls" {
  value = terraform_data.local_controls.output
}
