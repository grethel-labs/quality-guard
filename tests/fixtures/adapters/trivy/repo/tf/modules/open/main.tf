variable "cidr" {
  type = string
}

resource "aws_security_group" "web" {
  name        = "web"
  description = "web"

  ingress {
    description = "ssh"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.cidr]
  }
}
