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

Install the 0.3 preview into an isolated Python environment with pipx (Python 3.11+). This preview is available from the GitHub release wheel. The unqualified PyPI installation command will be available after a publisher account is configured.

```bash
pipx install https://github.com/6th-Element-Labs/taikun-ci/releases/download/v0.3.0-preview/taikun_ci-0.3.0-py3-none-any.whl
```

1. Sign in to the official Google Cloud and GitHub CLIs using your own authorized account. Select an existing dedicated, billed GCP project. Create a **synthetic private repository** with Actions disabled. In its checkout, scaffold the stock example, then review and commit it.

   ```bash
   taikun-ci init
   ```

2. Run the guided installer. It prompts for your project and private repo, checks the exact committed workflow and opens a local browser page with the target and limits. You can also supply these directly or use a read-only `--plan`.

   ```bash
   taikun-ci setup
   # or
   taikun-ci setup --project YOUR_CI_PROJECT --repo ORG/PRIVATE_REPO --daily-usd 5 --monthly-usd 50
   ```

3. Approve the private GitHub App registration in GitHub and install it only on the named synthetic repository. The installer verifies the selected installation, creates the private CI resources and configures the webhook automatically. Review the completed configuration, enable the reviewed workflow with a zero hosted-usage budget, and qualify the first PR and merge group.

[Installation and qualification guide](docs/setup.md) covers the guided steps, exact permissions, existing-App/manual installation, recovery, and budget settings. A local Docker daemon, persistent server, Kubernetes cluster and Cloud Build are unnecessary.

## Use it from your AI agent

The installed package includes a local stdio MCP server. Connect it to Codex on the same machine as your authenticated CLIs:

```bash
codex mcp add taikun-ci -- taikun-ci mcp
```

Ask your agent to check the project, start guided setup, inspect setup progress or verify a native private CI run. The browser approval keeps App credentials and cloud provisioning approval under your account. [MCP usage and tool reference](docs/mcp.md).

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

This preview supports Linux x64 container-compatible jobs in private repositories with trusted contributors. The package, loopback App-manifest flow with synthetic provider evidence, installer orchestration, and MCP protocol have been tested. A full live first installation in a fresh billed project still needs qualification before using the preview as a release gate. GitHub's native merge queue requires an eligible GitHub plan. Keep your production credentials in separately protected delivery systems. For desktop installers, privileged container builds or hardware-dependent tests, use an appropriate separate qualified runner environment. Preserve all of your existing integration and security checks when migrating a repository.

Review [SECURITY.md](SECURITY.md) for identity boundaries, reporting and configuration requirements. The public distribution contains generic CI code, examples and anonymized cost measurements. Your CI configuration and evidence belong in private systems.

## Development

```bash
python3 -m pip install -e .
python3 -m unittest discover -s tests -p 'test_*.py'
```

The suite covers signed job admission, exact workflow pins, budget limits and race conditions, terminal cost settlement, cancellation and deployment configuration. The project is distributed under [Apache License 2.0](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md).
