# Install Taikun CI

Start with a dedicated, billed Google Cloud project and one synthetic private GitHub repository. You need a working `gcloud` CLI, `gh` CLI, Python 3.11+ and an authorized installer identity. The resource-creation command uses the selected existing project. It creates three CI-only service accounts, one private registry, one private receipt bucket, one App secret, two runner jobs and one scale-to-zero webhook service.

## Guided setup (recommended)

Install from PyPI with pipx:

```bash
pipx install taikun-ci
```

The `taikun-ci` command is also the entry point for the local MCP server. Package installation does not create cloud resources. Release wheels and checksums are also available on [GitHub Releases](https://github.com/6th-Element-Labs/taikun-ci/releases).

### 1. Prepare the synthetic repository

Make a fresh private repository in your own GitHub account or organization, with Actions disabled. Clone it and run `taikun-ci init` from its checkout. The command copies the stock CI workflow and test script, refuses to overwrite existing files, and leaves source control to you. Review, commit and push the two files to the default branch. Use a synthetic repo for the first proof.

### 2. Run a guided setup

```bash
taikun-ci setup --project YOUR_CI_PROJECT --repo ORG/PRIVATE_REPO --plan
taikun-ci setup --project YOUR_CI_PROJECT --repo ORG/PRIVATE_REPO --daily-usd 5 --monthly-usd 50
```

The first command is a read-only preflight. The second validates the exact private repository, disabled Actions, committed stock workflow and existing billed project. For a customized workflow pass its explicitly reviewed blob SHA with `--workflow-sha`. For another region provide `--region`, `--cpu-rate` and `--memory-rate` for its current rates in whole microdollars per resource-second.

A local loopback page displays the exact project, repo, workflow SHA and budget. Click **Review and create GitHub App** to submit the official GitHub App manifest. GitHub itself prompts you for App ownership and creation. Install the private App on **only the synthetic repository**. The installer verifies the actual installation and its complete selected repository list with a metadata-only short-lived token. The App's automatically generated private key and webhook secret stay in the local installer process and an owner-readable temporary file until uploaded directly to Secret Manager. After successful webhook verification, the temporary local copy is removed.

The installer then creates the scoped service accounts, private registry, receipt bucket, two one-use runner profiles and scale-to-zero controller. It updates and reads back the GitHub App's actual Cloud Run HTTPS webhook URL. The App listens only for workflow-job events, and the controller verifies signatures, repo ID, workflow blob, labels and GitHub job identity. The runner carries no application role.

Monitor progress with `taikun-ci status --project YOUR_CI_PROJECT`. If setup is interrupted, the command retains your private status and recoverable credential/configuration files in `~/.config/taikun-ci/YOUR_CI_PROJECT/`. Inspect that state and use the manual recovery steps below to finish the partially created resources. The guided first-install command refuses an existing installation rather than replacing a release controller. The local browser is needed for owner consent; for a headless host, use the existing-App manual installer with an already-authorized App secret file.

### 3. Qualify private CI

Configure a $0 GitHub Actions usage-blocking budget where supported by your plan, then enable the synthetic repo's reviewed Actions workflow. The App is now connected to the disposable runners. Open a PR and inspect its required check. The stock workflow runs the full suite on PRs by default. On an eligible repository, enable the required native merge queue and required `private-ci` check, then set the repository variable `TAIKUN_CI_MERGE_QUEUE=true` to run the basic PR check and full suite on merge groups. Exercise the native queue before relying on it. Run `taikun-ci verify --repo ORG/PRIVATE_REPO --run-id RUN_ID` to read the exact native result and verify private runner labels and an empty hosted-billing object. Complete the [qualification checklist](#end-to-end-qualification) before migrating a real release gate.

## Existing-App or manual quick start

### 1. Prepare a private test repository

Clone this project locally. In your **synthetic private test repository**, copy `examples/private-ci.yml` to `.github/workflows/private-ci.yml` and `examples/ci/test.sh` to `ci/test.sh`. Commit these two files to its default branch. Leave Actions disabled until the webhook endpoint is configured. Review the workflow and obtain its exact Git blob SHA.

```bash
gh api 'repos/ORG/PRIVATE_REPO/contents/.github/workflows/private-ci.yml?ref=main' --jq .sha
```

Use your repository's actual default branch in the query. This explicit review pins the workflow the controller will run.

### 2. Create your private GitHub App

In GitHub's Developer settings, create an App in your organization. Grant repository Administration write (for one-use runner registration), Actions read and Contents read. Subscribe to the workflow-job webhook. Install the App only on the synthetic private repository. Generate its private key and a strong webhook secret, and set that same secret in the App's webhook settings. You can leave the webhook inactive while installing.

Store the three values in a JSON file outside any Git checkout, readable only by its owner (`chmod 600`). The format is `{ "client_id": "APP_CLIENT_ID", "pem": "PRIVATE_KEY_PEM_WITH_ESCAPED_NEWLINES", "webhook_secret": "WEBHOOK_SECRET" }`. Keep this file private. The installer uploads it directly to Secret Manager and prints no secret values.

### 3. Install with one command

From the Taikun CI checkout, replace the example project, repository, reviewed SHA and private paths. With no `--apply`, the command prints a dry-run plan. Add `--apply` after checking the target.

```bash
python3 install.py \
  --project YOUR_CI_PROJECT \
  --repo ORG/PRIVATE_REPO \
  --workflow-sha REVIEWED_BLOB_SHA \
  --app-secret-file "$HOME/private/ci-app.json" \
  --config-dir "$HOME/private/taikun-ci-config" \
  --daily-usd 5 --monthly-usd 50 \
  --apply
```

The installer verifies the approved blob on the default branch, creates its scoped infrastructure, prepares digest-pinned runner and controller images in a short-lived Cloud Run Job, deploys the two runner profiles and prints the HTTPS `/github` URL. It writes private `repositories.json`, `budget.json` and `images.json` into the specified configuration directory. Use `--region`, `--cpu-rate` and `--memory-rate` for another region's current list rates, expressed in whole microdollars per resource-second. The example rate defaults are 18 CPU and 2 memory in US Central.

This command is for a fresh dedicated project. If a partial install fails, keep the configuration files and finish the corresponding manual steps below. For an existing installation, follow the upgrade instructions. Review the exact cloud changes with your administrator before applying them.

### 4. Prove the first private run

Set the printed `/github` URL in the App webhook settings and enable its workflow-job webhook. Enable Actions only in the synthetic private repo for the reviewed self-hosted workflow. Set a $0 usage-blocking GitHub Actions budget where your GitHub plan supports it. Open a PR, inspect its check, then enable and exercise the native merge queue (where supported by your plan). The full suite runs on each PR until the native merge queue is required and the repository variable `TAIKUN_CI_MERGE_QUEUE` is set to `true`. With the queue configured, it runs on the exact combined SHA.

```bash
gh pr checks PR_URL --watch
gh api repos/ORG/PRIVATE_REPO/actions/runs/RUN_ID/timing --jq .billable
```

An empty `billable` object is direct evidence of zero GitHub-hosted runner usage for that run. Complete the [qualification checklist](#end-to-end-qualification) before moving an existing release gate. The starter trusts the private repo ID, approved workflow blob, signed event and actual GitHub queued job identity. The runner receives a one-use registration and has zero application project grants.

## Upgrade an existing preview installation

Plan a quiet cutover for the controller. Keep the existing private receipts, ledger, runner identities, approved workflow policies and required checks. Create the execution-read role defined below, if absent, and verify its exact permission. Prepare the new controller image with `prepare-images.py`, then run `deploy.py` with the retained settings and verified image digests. First render without `--apply`. The deployer attaches the single execution-read permission to each named job. The new controller reads existing immutable reservation records and can settle those for which matching terminal execution evidence still exists. Preserve ambiguous records. For a regional price change, drain active reservations first, especially those created by the older preview.

## Manual setup and recovery

These are the individual commands used by the installer. Run only the missing steps if a first installation was interrupted. Use a dedicated CI project and keep the state directory and App credential private. Existing resources should be verified against the intended names and settings before reuse.

```bash
PROJECT='your-dedicated-ci-project'
REGION='us-central1'
REGISTRY='taikun-ci'
BUCKET="$PROJECT-ci-receipts"
BUILDER="ci-image-prep@$PROJECT.iam.gserviceaccount.com"
CONTROLLER="ci-controller@$PROJECT.iam.gserviceaccount.com"
RUNNER="ci-runner@$PROJECT.iam.gserviceaccount.com"
```

Enable Cloud Run, Artifact Registry, Secret Manager, Cloud Storage, Logging and Monitoring in the isolated project. Set up the private registry, bucket with uniform access and public access prevention, and three dedicated identities.

```bash
gcloud services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com storage.googleapis.com logging.googleapis.com monitoring.googleapis.com --project "$PROJECT"
gcloud artifacts repositories create "$REGISTRY" --repository-format=docker --location "$REGION" --immutable-tags --project "$PROJECT"
gcloud storage buckets create "gs://$BUCKET" --location "$REGION" --uniform-bucket-level-access --public-access-prevention --project "$PROJECT"
for sa in ci-image-prep ci-controller ci-runner; do
  gcloud iam service-accounts create "$sa" --project "$PROJECT"
done
gcloud artifacts repositories add-iam-policy-binding "$REGISTRY" --location "$REGION" --project "$PROJECT" --member "serviceAccount:$BUILDER" --role roles/artifactregistry.writer
```

The Cloud Run service agent needs its normal image-pull access to the same-project Artifact Registry. The runner identity needs no project grants. Scope the controller's bucket permissions to the exact object prefixes. Create-only access writes admission, completion and budget receipts. Read-only access to execution and budget receipts supports cancellation and atomic budget admission. No delete or bucket-wide access is needed.

```bash
for prefix in stock-runner-admissions ci-budget-counters; do
  gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
    --member "serviceAccount:$CONTROLLER" --role roles/storage.objectCreator \
    --condition "expression=resource.name.startsWith('projects/_/buckets/$BUCKET/objects/$prefix/'),title=create-$prefix"
done
for prefix in stock-runner-admissions/executions ci-budget-counters; do
  gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
    --member "serviceAccount:$CONTROLLER" --role roles/storage.objectViewer \
    --condition "expression=resource.name.startsWith('projects/_/buckets/$BUCKET/objects/$prefix/'),title=read-$(echo "$prefix" | tr / -)"
done
```

Create the small project-level role definition used for execution settlement. The deployment script binds it to the two individual runner jobs. It contains exactly one permission.

```bash
gcloud iam roles create taikunCiExecutionRead --project "$PROJECT" \
  --title='CI execution read' --permissions=run.executions.get --stage=GA
```

Create a private GitHub App in your own organization. Enable its workflow job webhook and give it repository Administration write, Actions read and Contents read. Install it only on the initial synthetic private repository. Generate its private key and a strong webhook secret. Store them in a local file outside the checkout with restrictive permissions, as JSON containing `client_id`, `pem`, and `webhook_secret`. The PEM is a JSON string with line breaks escaped. Set the webhook secret to the exact same value in GitHub's App settings. Upload the file to Secret Manager without printing it. Grant Secret Accessor solely to the controller.

```bash
gcloud secrets create ci-github-app --data-file "$APP_SECRET_FILE" --project "$PROJECT"
gcloud secrets add-iam-policy-binding ci-github-app --member "serviceAccount:$CONTROLLER" --role roles/secretmanager.secretAccessor --project "$PROJECT"
```

Use the provided image preparation job to create images in the private registry. The job verifies the pinned upstream runner and image assembly tool checksums. It prints the new immutable image digests and deletes the preparation job after success.

```bash
python3 prepare-images.py --project "$PROJECT" --region "$REGION" --registry "$REGISTRY" --builder-service-account "$BUILDER" --apply
```

Record the two image digest references as `RUNNER_IMAGE` and `CONTROLLER_IMAGE`. Copy `examples/repositories.json` and `examples/budget.json` to private configuration files. Put the provided example workflow in `.github/workflows/private-ci.yml` of a synthetic private repo, and copy its test script to `ci/test.sh`. Commit privately, with Actions disabled until the App is configured. Obtain the numeric repo ID and actual committed workflow blob with the official GitHub API.

```bash
gh api repos/ORG/REPO --jq .id
gh api 'repos/ORG/REPO/contents/.github/workflows/private-ci.yml?ref=main' --jq .sha
```

Replace the placeholders in your private `repositories.json`; never approve an unreviewed workflow. Configure a reasonable initial daily and monthly reservation ceiling in your private `budget.json`. The deployer uses CPU/memory list rates in whole microdollars per second and records them in each reservation. Inspect current regional Cloud Run pricing and round each rate up if needed. It creates two zero-retry, one-task Cloud Run profiles and a scale-to-zero signed webhook controller, and grants the controller executor access to the two jobs. No other job receives that grant. It renders the exact proposed resource manifests if you omit `--apply`.

```bash
python3 deploy.py --project "$PROJECT" --region "$REGION" --bucket "$BUCKET" \
  --runner-service-account "$RUNNER" --controller-service-account "$CONTROLLER" \
  --app-secret ci-github-app --runner-image "$RUNNER_IMAGE" --controller-image "$CONTROLLER_IMAGE" \
  --repositories repositories.json --budget budget.json --apply
```

Set the printed `/github` HTTPS URL as the App webhook URL and enable Actions for the reviewed private repo. The controller uses Cloud Run’s public HTTPS setting (`--no-invoker-iam-check`). The application checks the GitHub App HMAC before processing an event; runner jobs and secrets remain private. The official runner registers one JIT runner per verified queued GitHub job. Enable only trusted self-hosted workflows / runner groups in GitHub, and set a $0 GitHub Actions usage-blocking budget. Generate a PR and confirm the native check completes. Its run timing endpoint should report no billable hosted runners. The required merge queue checks run the full suite on the combined commit. Use `gh pr checks PR_URL --watch` to see native results. For standard onboarding keep the same workflow structure and adapt test commands. Require the native check and queue (where available) on the protected branch when verified.

## End-to-end qualification

Perform these checks on the isolated synthetic repository before adopting other private repositories.

- Success and deliberate failure on pinned commits. A failed or missing merge check must block merging. Preserve the existing integration tests when migrating real repositories.
- Cancel an active job and verify the exact Cloud Run execution terminates and the temporary registration is removed. Push a replacement commit and confirm stale results cannot merge it.
- Use a tiny reservation limit allowing one job but not two. Deliver the first queued job and verify the `budget_reserved` receipt, successful GitHub job and `billable: {}` from the timing endpoint. While the first reservation is outstanding, queue a second job and verify `budget_denied`, no new execution and no passing check. After the first finishes, submit a fresh attempt and confirm `budget_settled` replaces the maximum reservation with the provider-derived runtime estimate. Cancel a denied run before retrying.
- Lower cost without deleting any required tests. For repositories with a required native merge queue, use small PR admission and the full suite on the merge-group SHA. Keep full PR checks elsewhere. Compare Cloud Run vCPU/GiB allocated seconds and completed test counts for equivalent checks, and reconcile to the project invoice.

You may add additional compatible job profiles for heavier or integration-test workloads. Pin the exact resources and timeouts, review their budget rates, and retain all application-specific requirements. Stock PostgreSQL can run as a sidecar for suites that require it. The public starter does not provide production delivery or AI provider credentials.

## Human-approved spending increases

Create a Cloud Monitoring log-based alert for `resource.type="cloud_run_revision" AND resource.labels.service_name="taikun-ci-starter" AND jsonPayload.ci_event="budget_denied"` and route it to your designated budget approver. Approve a specific new absolute ceiling before changing the trusted configuration. Set an absolute ceiling above the base in the private budget file, using UTC keys and integer microdollars (USD 1 = 1,000,000). For example, with a USD 5 base daily limit:

```json
{
  "daily_overrides": {
    "2027-01-01": {"limit_micros": 10000000, "approval_reference": "Owner approval reference"}
  }
}
```

Place this object within the existing `default` scope (or the intended repository scope). A monthly override uses `monthly_overrides` with a `YYYY-MM` key. Retain the same scope and all prior ledger objects, and redeploy the configuration with the reviewed image. This automatically returns to the base ceiling at the next calendar boundary. Cancel and rerun denied jobs only after verifying their source is current; preserve all native merge checks.
