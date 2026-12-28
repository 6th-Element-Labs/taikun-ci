# Taikun CI

**Disposable GitHub Actions runners on Google Cloud Run Jobs, with spending limits.**

Keep your repository, pull requests and merge queue in GitHub. Every approved CI job starts a temporary runner in your own Google Cloud project. When the job finishes, the runner disappears. Your cloud bill follows the resources you actually use, and GitHub-hosted runner usage stays at zero.

[Install](docs/setup.md#quick-start) · [Cost evidence](docs/benchmarks.md) · [Security](SECURITY.md) · [License](LICENSE)

```mermaid
flowchart LR
    PR[GitHub PR] --> A[Small admission check]
    A --> Q[Native merge queue]
    Q --> T[Full test suite]
    A -. Signed webhook .-> C[Cloud Run controller]
    T -. Signed webhook .-> C
    C --> B{Budget available?}
    B -->|Yes| R[One-use Cloud Run Job]
    B -->|Limit reached| W[Wait for approval or reset]
    R --> S[GitHub native check result]
    R -. Terminal execution .-> C
```

## Why use it?

| | Taikun CI |
|---|---|
| Runner lifecycle | Scale to zero between jobs. One official GitHub runner per job. |
| Spend control | Daily and monthly compute ceilings. Unused reservations are released after provider-confirmed completion. |
| Native GitHub workflow | Standard PRs, required checks, job logs and merge queue. |
| Less duplicate work | Basic checks on the PR. Full required suite once on the combined commit. |
| Your infrastructure | Private repository access, narrowly scoped identities, private receipts and registry. |
| Agent-neutral | Claude Code, Codex, Gemini, IDEs and ordinary GitHub CLI all use the same PR process. |

Self-hosted runner minutes are free under [GitHub's current policy](https://docs.github.com/en/actions/concepts/billing-and-usage). Google Cloud compute, storage, logs and networking still have costs. Cloud Run Jobs have a one-minute minimum per instance. See [Cloud Run pricing](https://cloud.google.com/run/pricing).

## Quick start

1. Create a dedicated, billed GCP project and a private synthetic test repository. Copy the [example workflow](examples/private-ci.yml) and [test script](examples/ci/test.sh) into the private repository.
2. Create a scoped GitHub App, generate its private key and webhook secret, and store them outside your checkout. Review the committed workflow blob.
3. Run the installer, starting with its dry run. Add `--apply` to create resources in your selected project. Set the printed HTTPS URL in the App and qualify your first private PR.

```bash
git clone https://github.com/6th-Element-Labs/taikun-ci.git
cd taikun-ci
python3 install.py \
  --project YOUR_CI_PROJECT \
  --repo ORG/PRIVATE_REPO \
  --workflow-sha REVIEWED_BLOB_SHA \
  --app-secret-file "$HOME/private/ci-app.json" \
  --config-dir "$HOME/private/taikun-ci-config" \
  --daily-usd 5 --monthly-usd 50
```

[Installation and qualification guide](docs/setup.md) includes the exact App permissions, supported settings, manual steps, and upgrade procedure. Installation uses a one-use Cloud Run image preparation job and immutable image digests. A local Docker daemon, persistent server, Kubernetes cluster and Cloud Build are unnecessary.

## Measured cost savings

In two matched, unchanged real test-suite comparisons, right-sizing Cloud Run resources reduced gross estimated runner compute from **$0.451 to $0.290**, a **35.6% reduction**. Both before and after runs used private runners with zero GitHub-hosted billable usage. The two datasets were measured using real execution duration and resource allocation at regional list prices. A broader before/after workflow rollout included several workloads with different source versions and one workload that cost more. See the [complete cost evidence and calculation](docs/benchmarks.md).

A fresh public-source Cloud Run proof also executed the same 41-test suite in both configurations, measuring **17.5% lower estimated compute** for small admission plus one full run versus two full runs. Actual savings depend on CPU, memory, test duration, concurrency and your cloud billing terms. The listed examples are direct compute estimates based on measured work; invoice totals include other fees and credits. Keep the full required suite on the merge group and right-size PR admission before changing runner profiles.

## Spending limits

A trusted policy sets each UTC day's and month's budget. Before launch, the controller reserves the job's maximum configured allocation plus startup margin. Finished jobs are reconciled using the exact private execution receipt and Google Cloud's own terminal runtime and resource metadata. Cancelled and failed jobs settle the same way. Confirmed unsubmitted launches settle at zero; ambiguous evidence retains its hold. The ledger updates atomically across controller instances.

When capacity runs out, new jobs wait. Running jobs can finish. The denied job receives no passing check. A designated owner can approve an absolute, time-bounded limit increase. The base ceiling resumes at the calendar boundary. Configure your budget in the private `budget.json`; see [approval and alerts](docs/setup.md#human-approved-spending-increases). The guard governs estimated direct runner compute commitments. Use separate Cloud Billing alerts for total project charges.

For a per-repository report of actual allocated resources, run:

```bash
python3 report-cost.py --project YOUR_CI_PROJECT --hours 24
```

The report uses Cloud Monitoring totals and exact execution receipts. Unattributed usage remains visible. It calculates gross list-rate estimates and can be reconciled against your invoice.

## Scope and security

This preview supports Linux x64 container-compatible jobs in private repositories with trusted contributors. The unit suite, installer dry run and mocked first-install orchestration are verified; qualify the complete setup with your own GitHub App in a fresh private CI project before using it as a release gate. GitHub's native merge queue requires an eligible GitHub plan. Keep your production credentials in separately protected delivery systems. For desktop installers, privileged container builds or hardware-dependent tests, use an appropriate separate qualified runner environment. Preserve all of your existing integration and security checks when migrating a repository.

Review [SECURITY.md](SECURITY.md) for identity boundaries, reporting and configuration requirements. The public distribution contains generic CI code, examples and anonymized cost measurements. Your CI configuration and evidence belong in private systems.

## Development

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

The suite covers signed job admission, exact workflow pins, budget limits and race conditions, terminal cost settlement, cancellation and deployment configuration. The project is distributed under [Apache License 2.0](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md).
