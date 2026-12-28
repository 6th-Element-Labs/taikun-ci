# Security

This project runs private, trusted-contributor repositories. Do not install it on untrusted fork PRs or public repositories. Only exact approved workflow Git blob SHAs and the configured private repository IDs can admit a job. GitHub's native check status remains authoritative. The controller does not publish passing checks or merge PRs.

Use a dedicated project and discrete service accounts for image preparation, the webhook controller and job execution. The runner account has no application or release role. Grant the controller only scoped GitHub App secret access, job execution/cancellation, the single `run.executions.get` permission on the individual runner jobs, and create-only or read-only receipt permissions. No App credential goes to a runner. Control plane credentials are separate from the temporary job. Settlement reads only an exact provider execution field mask and uses immutable receipts; job-supplied cost claims cannot refund reservations. Restrict environment secrets and production delivery through GitHub's protected environments.

Review the image digest, upstream download checksums, dependencies and licenses before changing runner images. Use approved, digest-pinned container artifacts and preserve build receipts. Use your organization's artifact signing and provenance policy for any release artifacts.

Report security concerns privately to the repository maintainers. Avoid publishing source, tokens, logs, customer data or proof details in public issues. Keep secrets and cloud deployment config outside the public repository.

The guided installer uses GitHub’s App manifest registration with an owner-confirmed local loopback callback. It verifies state and the App’s complete selected-repository list with a revoked metadata-only token. App credentials are written to an owner-readable local file during setup, then uploaded to Secret Manager; the local copy is deleted after successful webhook verification. The optional stdio MCP server exposes specific setup and verification tools. It launches the same owner-approved browser flow and excludes credentials and arbitrary command execution from its tool interface.
