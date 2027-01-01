# Taikun CI

**Private GitHub Actions CI with built-in spending limits, running on disposable Google Cloud Run Jobs.**

AI coding agents can produce a steady stream of pull requests across many repositories. Each CI run consumes compute, and repeated full-suite runs can make that workload hard to budget. Taikun CI gives small engineering teams a way to keep their normal GitHub workflow, run checks in their own Google Cloud project, and control spending before new runners start.

[Install from PyPI](https://pypi.org/project/taikun-ci/) · [Quick start](#quick-start) · [Cost evidence](docs/benchmarks.md) · [Security](SECURITY.md) · [License](LICENSE)

## Why use Taikun CI?

- **Predictable spending.** Set daily and monthly limits on estimated runner compute. New jobs wait when their reservation would exceed the budget. Provider-confirmed completion releases unused reservations, and owners can approve time-bounded increases.
- **Pay for active runner work.** Each admitted job uses one temporary runner. Runner capacity scales to zero when jobs finish. No Kubernetes cluster or persistent runner VM is required.
- **Preserve the checks that matter.** Keep private source, PRs, native checks and merge queues in GitHub. With a required native merge queue, run lightweight PR admission checks and the full required suite on the combined commit. Repositories without a merge queue run the full suite on PRs.
- **Works with your coding agents.** Claude Code, Codex, Gemini, IDEs and ordinary GitHub CLI clients use the same PR process. The published Python package includes a guided installer and a local MCP server for setup and result verification.
- **Keep access scoped.** GitHub App installation tokens are short-lived and repository-scoped. One-use runners execute in your project with no application service permissions.
- **Know which repository used the compute.** The cost report attributes observed resource usage using private execution receipts and keeps unmatched usage visible.

## How it compares

GitHub Actions Runner Controller (ARC) and Google Cloud's CREMA tutorial both provide autoscaling for self-hosted GitHub runners. Taikun CI packages runner admission, budget controls and per-repository reporting for teams using Cloud Run Jobs.

| Capability | GitHub ARC | Google Cloud CREMA | Taikun CI |
|---|---|---|---|
| Runner infrastructure | Kubernetes pods | Cloud Run worker pools | Cloud Run Jobs |
| Automatic scaling | Yes | Yes | Yes |
| GitHub-hosted minutes for self-hosted jobs | Zero | Zero | Zero |
| Requires Kubernetes | Yes | No | No |
| Daily and monthly runner-compute limits | Additional policy | Additional policy | Built in |
| Owner-approved temporary budget increases | Additional policy | Additional policy | Built in |
| Per-repository compute estimates | Additional reporting | Additional reporting | Built in |
| Two-stage PR and merge-queue testing | Custom workflows | Custom workflows | Stock workflow included |
| First-install experience | Helm and Kubernetes | Cloud Run tutorial | pipx and guided GitHub App setup |
| Agent-accessible setup and verification | Additional integration | Additional integration | Local MCP server included |

Comparison based on the stock deployments described in the [GitHub ARC documentation](https://docs.github.com/en/actions/concepts/runners/actions-runner-controller) and [Google Cloud CREMA tutorial](https://docs.cloud.google.com/run/docs/tutorials/github-runner). Extensions and custom integrations can add capabilities to either. Native GitHub merge queues require an eligible GitHub plan.

Under [GitHub's billing policy](https://docs.github.com/en/actions/concepts/billing-and-usage), self-hosted runner usage does not consume paid hosted-runner minutes. Cloud Run compute, storage, logs and networking have their own charges, including the Cloud Run Jobs minimum billing duration. The Taikun limits govern estimated direct runner compute reservations. See [Cloud Run pricing](https://cloud.google.com/run/pricing) and the [budget accounting details](docs/benchmarks.md#budget-accounting-is-separate).

## How it works

The following flow uses GitHub's required native merge queue. Without a queue, the stock PR workflow runs the full suite.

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

## Quick start

Install [Taikun CI from PyPI](https://pypi.org/project/taikun-ci/) into an isolated Python environment with pipx (Python 3.11+).

```bash
pipx install taikun-ci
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

3. Approve the private GitHub App registration in GitHub and install it only on the named synthetic repository. The installer verifies the selected installation, creates the private CI resources and configures the webhook automatically. Review the completed configuration, enable the reviewed workflow with a zero hosted-usage budget, and qualify the first PR. For repositories with native merge queues, configure the required queue before switching to merge-group-only full-suite execution.

[Installation and qualification guide](docs/setup.md) covers the guided steps, exact permissions, existing-App/manual installation, recovery, and budget settings. A local Docker daemon, persistent server, Kubernetes cluster and Cloud Build are unnecessary.

## Use it from your AI agent

The installed package includes a local stdio MCP server. Connect it to Codex on the same machine as your authenticated CLIs:

```bash
codex mcp add taikun-ci -- taikun-ci mcp
```

Ask your agent to check the project, start guided setup, inspect setup progress or verify a native private CI run. The browser approval keeps App credentials and cloud provisioning approval under your account. [MCP usage and tool reference](docs/mcp.md).

## Measured cost savings

The 0.3.1 live installer trial used five disposable Cloud Run runner executions with a synthetic private repository. It exercised passing checks, a deliberately failing revision, cancellation during a full test, and a successful retry followed by a protected merge. The settled direct runner compute estimate was **$0.009152**, with zero outstanding reservations and zero GitHub-hosted billable usage. Setup, image preparation, publishing and other cloud charges are outside that estimate.

In two matched, unchanged real test-suite comparisons, right-sizing Cloud Run resources reduced gross estimated runner compute from **$0.451 to $0.290**, a **35.6% reduction**. Both before and after runs used private runners with zero GitHub-hosted billable usage. The two datasets were measured using real execution duration and resource allocation at regional list prices. A broader before/after workflow rollout included several workloads with different source versions and one workload that cost more. See the [complete cost evidence and calculation](docs/benchmarks.md).

A fresh public-source Cloud Run proof also executed the same 41-test suite in both configurations, measuring **17.5% lower estimated compute** for small admission plus one full run versus two full runs. Actual savings depend on CPU, memory, test duration, concurrency and your cloud billing terms. The listed examples are direct compute estimates based on measured work; invoice totals include other fees and credits. For eligible repositories, keep the full required suite on the merge group and right-size PR admission. Keep the full suite on PRs when a required merge queue is unavailable.

## Spending limits

A trusted policy sets each UTC day's and month's budget. Before launch, the controller reserves the job's maximum configured allocation plus startup margin. Finished jobs are reconciled using the exact private execution receipt and Google Cloud's own terminal runtime and resource metadata. Cancelled and failed jobs settle the same way. Confirmed unsubmitted launches settle at zero; ambiguous evidence retains its hold. The ledger updates atomically across controller instances.

When capacity runs out, new jobs wait. Running jobs can finish. The denied job receives no passing check. A designated owner can approve an absolute, time-bounded limit increase. The base ceiling resumes at the calendar boundary. Configure your budget in the private `budget.json`; see [approval and alerts](docs/setup.md#human-approved-spending-increases). The guard governs estimated direct runner compute commitments. Use separate Cloud Billing alerts for total project charges.

For a per-repository report of actual allocated resources, run:

```bash
taikun-ci report --project YOUR_CI_PROJECT --hours 24
```

The report uses Cloud Monitoring totals and exact execution receipts. Unattributed usage remains visible. It calculates gross list-rate estimates and can be reconciled against your invoice.

## Scope and security

This preview supports Linux x64 container-compatible jobs in private repositories with trusted contributors. Version 0.3.1 passed 51 package tests, a live synthetic private-repository setup in an existing billed development project, and a clean PyPI install with real stdio MCP verification. The live trial reused an existing billed project and a protected PR merge. Fresh-project and native merge queue installer qualifications remain open. Follow the [qualification checklist](docs/setup.md#end-to-end-qualification) before adopting a required release gate. GitHub's native merge queue requires an eligible GitHub plan. Keep your production credentials in separately protected delivery systems. For desktop installers, privileged container builds or hardware-dependent tests, use an appropriate separate qualified runner environment. Preserve all of your existing integration and security checks when migrating a repository.

Review [SECURITY.md](SECURITY.md) for identity boundaries, reporting and configuration requirements. The public distribution contains generic CI code, examples and anonymized cost measurements. Your CI configuration and evidence belong in private systems.

## Development

```bash
python3 -m pip install -e .
python3 -m unittest discover -s tests -p 'test_*.py'
```

The suite covers signed job admission, exact workflow pins, budget limits and race conditions, terminal cost settlement, cancellation and deployment configuration. The project is distributed under [Apache License 2.0](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md).

## Advisory test selection (preview)

Taikun CI can inspect an exact Git diff and a reviewed dependency contract to recommend test lanes. The preview reports the model recommendation, deterministic required lanes and the unchanged enforced lane set. It never modifies GitHub checks or starts runners. Unknown changes require all lanes.

Copy and adapt `examples/test-lanes.json` to the actual project and review its dependencies. Context files and test files are read from the pinned base commit; changed source comes from the exact base-to-head diff.

```sh
taikun-ci select --base "$BASE_SHA" --head "$HEAD_SHA" --contract test-lanes.json
```

For optional model advice, configure a dedicated subscription-only LiteLLM gateway using [the official Codex subscription guide](https://docs.litellm.ai/docs/tutorials/openai_codex_byok). Use LiteLLM 1.109 or later, a signed-in Codex client, and a gateway virtual key restricted to subscription models. Keep API-backed fallbacks disabled. Set `LITELLM_PROXY_URL` and `LITELLM_PROXY_API_KEY` in the caller environment, then append `--model`. The caller explicitly chooses to send the pinned diff and reviewed context to that gateway. The default reports deterministic dependency selection and uses no model. Even with `--model`, no request is made if all lanes are already required. Model advice may add lanes, and cannot remove a dependency established by the reviewed contract. A recorded JSON decision can be replayed using `--decision`.

Run `taikun-ci replay --observations observations.json --decisions decisions.json` to compare historical jobs with recorded proposals. Observations are a list of runs with `id`, `repository`, `base`, `head`, `billable` and `jobs` (each containing `lane`, `cost_micros`, `conclusion`). Decisions are a mapping from run ID to the JSON produced by `select`. Historical comparisons use observed job outcomes and settled compute costs, with missed failures and unknown cancelled outcomes reported separately. No recommendation can replace a required test or bypass the existing runner spending ledger.

## On-demand rules review

Point Taikun CI at an exact base and head in a checkout, with approved rule files tracked at the base. Use `--context` to include relevant source from the head. Append a range such as `policy.md:20-35` to either option to send a focused excerpt. Citations retain their original line numbers. Include the governing rule and the relevant caller or runtime implementation when the change crosses a boundary.

```sh
taikun-ci review --base "$BASE_SHA" --head "$HEAD_SHA" \
  --rule policy.md --context app/permissions.py --model "$SUBSCRIPTION_MODEL"
```

The CLI and `review_rules` MCP tool use your signed-in Codex client through a [subscription-only LiteLLM gateway](https://docs.litellm.ai/docs/tutorials/openai_codex_byok). Configure `LITELLM_PROXY_URL` and `LITELLM_PROXY_API_KEY` for that trusted gateway, with API fallbacks disabled. A request sends the pinned diff, selected rule files and optional context to the configured provider. Keep reports and input in private storage when reviewing private code.

The report resolves numbered citations to the exact rule and source text, records token usage and gives a verdict. Missing or unverifiable evidence yields `needs_evidence`. After a pass, Taikun runs Git's whitespace and conflict-marker check against the pinned diff. If a finding needs a behavior check, the report describes the evidence to collect. The preview never runs model-generated commands, provisions runners, posts a review, or creates GitHub gates. Subscription usage remains subject to your plan. The existing Cloud Run runner budget remains separate.

For optional automatic context discovery, pass `--auto-context` to `review` or set it on the MCP tool. It selects small excerpts from the explicitly approved base rule files and searches the pinned head for related identifiers. The report lists what was discovered. This lexical search can miss dependencies; supply explicit excerpts when needed.

For a one-off source check, create a temporary JSON plan with the exact base rule excerpt (`rule`, `rule_text`), a pinned head source excerpt (`source`), `predicate` equal to `contains` or `absent`, and the literal `value` to check. Run:

```sh
taikun-ci verify-once --base "$BASE_SHA" --head "$HEAD_SHA" --plan /tmp/check.json
```

Taikun checks that the rule citation exists, runs the predicate on disposable input and returns hashes and the observed result. The MCP `verify_once` tool accepts the same explicit plan. This verifies source facts only. It does not execute repository code or model-generated commands, prove runtime behavior, or launch an unmetered cloud job.
