# Private local backend. The trusted driver runs the loopback server and passes
# transient credentials through the provisioner's environment, never state.
terraform {
  required_version = ">= 1.10, < 2"
  backend "local" {}
}

resource "terraform_data" "evidence" {
  input = {
    seed       = filesha256("fixture.json")
    controller = filesha256("local_stack_controls.py")
    adapter    = filesha256("versioned_s3.py")
    server     = file("server.sha256")
    region     = "us-east-1"
    lock       = "COMPLIANCE"
    seconds    = 900
  }
  provisioner "local-exec" {
    interpreter = ["python", "-IB", "local_stack_controls.py"]
    command     = "create"
  }
}
