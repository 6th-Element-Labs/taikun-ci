# Installation and qualification

Use a dedicated development CI project with billing linked and an appropriate Cloud Run monthly spend cap. Install `gcloud` and `gh` and authenticate them using your own authorized identity. All commands below target your isolated CI project. Do not grant permissions to the default compute identity or reuse an application deployment identity. Set the relevant variables with your own values before proceeding.

```bash
PROJECT='your-dedicated-ci-project'
REGION='us-central1'
REGISTRY='taikun-ci'
BUCKET="$PROJECT-ci-receipts"
BUILDER="ci-image-prep@$PROJECT.iam.gserviceaccount.com"
CONTROLLER="ci-controller@$PROJECT.iam.gserviceaccount.com"
RUNNER="ci-runner@$PROJECT.iam.gserviceaccount.com"
```

Enable Cloud Run, Artifact Registry, Secret Manager and Cloud Storage in the isolated project. Set up the private registry, bucket with uniform access and public access prevention, and three dedicated identities.

```bash
gcloud services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com storage.googleapis.com --project "$PROJECT"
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

Replace the placeholders in your private `repositories.json`; never approve an unreviewed workflow. Configure a reasonable initial daily and monthly reservation ceiling in your private `budget.json`. The deployer uses CPU/memory list rates in whole microdollars per second; inspect current local Cloud Run pricing and round each rate up if needed. It creates two zero-retry, one-task Cloud Run profiles and a scale-to-zero signed webhook controller, and grants the controller executor access to the two jobs. No other job receives that grant. It renders the exact proposed resource manifests if you omit `--apply`.

```bash
python3 deploy.py --project "$PROJECT" --region "$REGION" --bucket "$BUCKET" \
  --runner-service-account "$RUNNER" --controller-service-account "$CONTROLLER" \
  --app-secret ci-github-app --runner-image "$RUNNER_IMAGE" --controller-image "$CONTROLLER_IMAGE" \
  --repositories repositories.json --budget budget.json --apply
```

Set the printed `/github` HTTPS URL as the App webhook URL and enable Actions for the reviewed private repo. The public endpoint strictly checks the HMAC before processing an event. The official runner registers one JIT runner per verified queued GitHub job. Enable only trusted self-hosted workflows / runner groups in GitHub, and set a $0 GitHub Actions usage-blocking budget. Generate a PR and confirm the native check completes. Its run timing endpoint should report no billable hosted runners. The required merge queue checks run the full suite on the combined commit. Use `gh pr checks PR_URL --watch` to see native results. For standard onboarding keep the same workflow structure and adapt test commands. Require the native check and queue (where available) on the protected branch when verified.

## End-to-end qualification

Perform these checks on the isolated synthetic repository before adopting other private repositories.

- Success and deliberate failure on pinned commits. A failed or missing merge check must block merging. Preserve the existing integration tests when migrating real repositories.
- Cancel an active job and verify the exact Cloud Run execution terminates and the temporary registration is removed. Push a replacement commit and confirm stale results cannot merge it.
- Use a tiny reservation limit allowing one job but not two. Deliver the first queued job and verify the `budget_reserved` receipt, successful GitHub job and `billable: {}` from the timing endpoint. Rerun or push a new commit; verify `budget_denied`, no new execution, and no passing check. Cancel the denied run before repricing.
- Lower cost without deleting any required tests. Use small PR admission and the full suite only on merge-group SHA. Compare Cloud Run vCPU/GiB allocated seconds and completed test counts for equivalent checks, and reconcile to the project invoice.

You may add additional compatible job profiles for heavier or integration-test workloads. Pin the exact resources and timeouts, review their budget rates, and retain all application-specific requirements. Stock PostgreSQL can run as a sidecar for suites that require it. The public starter does not provide production delivery or AI provider credentials.

## Human-approved spending increases

Create a Cloud Monitoring log-based alert for `resource.type="cloud_run_revision" AND resource.labels.service_name="taikun-ci-starter" AND jsonPayload.ci_event="budget_denied"` and route it to your designated budget approver. Approve a specific new absolute ceiling before changing the trusted configuration. Use the UTC day/month override keys described in the README, retain the same scope and all prior ledger objects, and redeploy the configuration with the reviewed image. This automatically returns to the base ceiling at the next calendar boundary. Cancel and rerun denied jobs only after verifying their source is current; preserve all native merge checks.
