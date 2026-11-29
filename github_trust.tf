resource "aws_iam_openid_connect_provider" "github" {
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["1c58a3a8518e8759bf075b76b750d4f2df264fcd", "6938fd4d98bab03faadb97b34396831e3780aea1", "1b511abead59c6ce207077c0bf0e0043b1382612"]
}

# Only pushes to the main branch of this repo can deploy. GitHub has two
# formats for the "sub" claim: the classic one, and the newer one with
# immutable owner/repo IDs (default for repos created after July 2026).
# Both are allowed here so the pipeline works either way.
resource "aws_iam_role" "github_actions_role" {
  name = "github-actions-deploy-role"

  assume_role_policy = <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {
        "Federated": "${aws_iam_openid_connect_provider.github.arn}"
      },
      "Action": "sts:AssumeRoleWithWebIdentity",
      "Condition": {
        "StringEquals": {
          "token.actions.githubusercontent.com:aud": "sts.amazonaws.com"
        },
        "StringLike": {
          "token.actions.githubusercontent.com:sub": [
            "repo:patolusola/serverless-volunteer-and-shift-management-api:ref:refs/heads/main",
            "repo:patolusola@*/serverless-volunteer-and-shift-management-api@*:ref:refs/heads/main"
          ]
        }
      }
    }
  ]
}
EOF
}

# TODO (later in Phase 1): replace AdministratorAccess with a policy that only
# allows the services this project deploys. The trust policy above already
# limits this role to pushes on the main branch of this repo.
resource "aws_iam_role_policy_attachment" "github_actions_admin" {
  role       = aws_iam_role.github_actions_role.name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}