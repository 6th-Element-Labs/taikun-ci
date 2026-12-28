# Taikun CI

Private, on-demand GitHub Actions runners on Google Cloud Run Jobs, with enforceable admission budgets. Keep your private repositories and native GitHub merge queue. Pay for the cloud resources allocated to each disposable runner. The runner disappears when its one job finishes.

```text
GitHub pull request → basic check → native merge queue → full suite
                  signed job webhook ↓
             controller → budget reservation → disposable Cloud Run Job
```

There is no always-on runner pool or Kubernetes cluster. GitHub's current billing policy does not charge self-hosted runner minutes; your GCP compute, storage, logs and network usage still have costs. Cloud Run Jobs charge a minimum of one minute per instance. Review your provider's current [GitHub billing](https://docs.github.com/en/actions/concepts/billing-and-usage) and [Cloud Run pricing](https://cloud.google.com/run/pricing).

## Features

- Native pull-request checks and native merge-group checks against the exact commit.
- Repository-specific GitHub App tokens and one-use runner registrations. The controller validates a signed webhook, repository IDs, workflow blob, event, job and labels before launch.
- An immutable monthly reservation ledger with daily and monthly limits. Concurrent admission cannot spend the same reservation capacity twice.
- Cancellation, bounded execution, deduplication and private execution/queue telemetry.
- Separate small PR runner and full-test runner. Adapt `ci/test.sh` to your existing test commands.
- Agent-neutral. Claude Code, Codex, Gemini and any CI client use ordinary GitHub PRs and checks.

## Quick start

Use an authorized Google Cloud account and a dedicated, billed CI project. Follow the [setup guide](docs/setup.md) to create the scoped GitHub App, cloud identities, private bucket and registry. Then use the two included commands:

1. `python3 prepare-images.py ... --apply` assembles the digest-pinned official runner and this open controller in a one-use Cloud Run preparation job. No Docker daemon or Cloud Build is needed.
2. `python3 deploy.py ... --apply` deploys the runner jobs and the controller. The command renders the exact configuration without `--apply`.

Use [the example workflow](examples/private-ci.yml) and [test script](examples/ci/test.sh) in a synthetic private repository first. Replace all example IDs and workflow SHAs in [repository policy](examples/repositories.json). Set your spending limits in [budget policy](examples/budget.json). Enable the GitHub merge queue once the basic PR check and full combined-commit test pass. Plan eligibility for native merge queues is determined by GitHub.

## Spending limits

A spending reservation covers the trusted configured runner vCPU and memory rates for the **maximum permitted runtime plus a startup margin**, in integer millionths of USD. The ledger charges the full reservation to the UTC admission day and month, including cancelled, failed and ambiguous launches. It deliberately keeps reservations even after actual jobs finish early. This is conservative and may pause CI before the invoice reaches your nominal budget. It is an admission limit on estimated direct runner compute commitments, not a provider invoice guarantee. Controller time, registry, storage and network fees are additional. Use a separate GCP project and its native [Cloud Run monthly spend cap](https://docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps) as a second guardrail; enforcement has a reporting delay and may interrupt active work.

When a reservation would exceed a limit, the controller refuses to register or start a runner. GitHub cannot merge on missing required evidence. The job remains queued; an authorized maintainer cancels and reruns the workflow after the budget resets or an approved limit increase. No test is marked as passed by the budget system. The private controller log records `budget_denied`, `budget_reserved`, `execution_admitted` and `job_completed` events. Use the latter events to calculate queue time, failure rates, per-job durations and estimated compute, and reconcile to your cloud bill.

Start with a deliberately small isolated canary to prove both admission and denial. Set the organizational cap with enough capacity for routine merge groups, and monitor reservation utilization. Enable a $0 GitHub Actions budget with usage blocking where your GitHub plan supports it. This protects against accidental hosted-runner spending. Configure storage charges separately as appropriate. For an explicitly approved temporary increase, add a `daily_overrides` entry keyed by the UTC date, or a `monthly_overrides` entry keyed by the UTC month. Each entry requires an absolute `limit_micros` above the base and a nonempty `approval_reference`. Base limits automatically resume at the next calendar boundary. The immutable ledger is retained.

## Cost report

Run `python3 report-cost.py --project YOUR_CI_PROJECT --hours 24` with an authorized read-only cloud identity. It reconciles measured Cloud Monitoring allocated vCPU/GiB seconds at the selected rates, estimates per-repository attribution from execution receipts and explicitly reports unattributed usage. Reconcile the result to your own invoice; no universal savings percentage is claimed.

## Security

Review [SECURITY.md](SECURITY.md). Only enroll private repositories with trusted contributors. A disposable runner executes the repository's code; its service identity must have no application or deployment privileges. Keep all GitHub App key and webhook secret material in Secret Manager. Never give the runner access to those secrets or the controller's ledger. Scope App installation to the repositories you intend the controller to serve. A changed workflow blob requires independent approval in the controller policy before execution.

## Testing

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

The test suite uses synthetic data and mocked provider endpoints. It verifies admission, budget races, workflow pins, cancellation and fail-closed behavior. Run the same tests on your own private Cloud Run runner; GitHub-hosted CI is unnecessary. This initial public preview has a synthetic Cloud Run qualification suite. Qualify the complete GitHub App and fresh-project deployment on your own isolated repository using the setup guide before relying on it for releases.

## License

Apache License 2.0. The runner and base images contain independently licensed upstream software. Review their licenses when distributing images. Taikun CI does not include any proprietary application code, customer configuration, test receipts or credentials.
