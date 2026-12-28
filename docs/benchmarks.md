# Cost evidence

**Measured work, transparent arithmetic.** These examples use real Cloud Run execution records and regional list rates. They estimate gross direct compute cost before discounts, credits and additional billing SKUs. The private billing export was unavailable, so net invoice savings are unknown. All published measurements are anonymized; customer code, repository identities, run IDs and private logs are excluded.

## Matched real-workload comparisons

On 27–28 December 2026, two complete required test suites were each run on the same pinned source before and after resource optimizations. Both configurations passed. The four GitHub Actions timing responses were independently read back as `billable: {}`, confirming zero hosted runner usage for these runs. The original test commands were preserved, including the real database and browser integration checks in suite A and the five required qualification lanes in suite B. The newer configurations use smaller static-check profiles and constrained test concurrency where suitable.

| Same-source workload | Before | After | Reduction |
|---|---:|---:|---:|
| A — full database and browser integration suite | $0.121844 | $0.088785 | 27.1% |
| B — five-lane application qualification | $0.329082 | $0.201443 | 38.8% |
| **Combined** | **$0.450926** | **$0.290228** | **35.6%** |

The original records include actual execution durations and assigned CPU and RAM, with sidecars included. All measured executions exceed the one-minute minimum. The gross compute estimates omit the smaller disk, network, logs, registry and controller charges. Suite A executed 500 tests (494 passed, six existing TODOs, zero failed or skipped). Suite B retained all five lanes, including its existing coverage requirements and established skips. These are two particular fixed-source workloads. Your own test suite may behave differently on smaller runners.

The independently observed prior/after rollout also measured two actual checks in each period for six repositories, across source versions. The comparison includes gross compute plus estimated ephemeral disk, and incorporates ordinary PR admission and combined-commit qualification. It is observational because source revisions, workload and queue conditions differed.

| Workload | Before | After | Change |
|---|---:|---:|---:|
| 1 | $0.163703 | $0.078863 | 51.8% lower |
| 2 | $0.463542 | $0.263845 | 43.1% lower |
| 3 | $0.157921 | $0.146837 | 7.0% lower |
| 4 | $0.403247 | $0.324055 | 19.6% lower |
| 5 | $0.382419 | $0.239792 | 37.3% lower |
| 6 | $0.138693 | $0.148506 | 7.1% higher |

See the [anonymized measurements](benchmark-data.json). Calculate the matched sample costs with this standard-library script, using the observed runtime and provisioned resources for each individual execution.

```python
import json
from pathlib import Path

data = json.loads(Path("docs/benchmark-data.json").read_text())

def cost(rows):
    return sum(row["elapsed_seconds"] * (
        row["vcpus"] * data["vcpu_second_usd"] +
        row["memory_gib"] * data["gib_second_usd"]
    ) for row in rows)

before = after = 0
for sample in data["fixed_source"]:
    old, new = cost(sample["before"]), cost(sample["after"])
    print(sample["sample"], f"${old:.6f}", f"${new:.6f}", f"{100 * (1-new/old):.1f}% lower")
    before += old
    after += new
print("Combined", f"${before:.6f}", f"${after:.6f}", f"{100 * (1-after/before):.1f}% lower")
```

## Reproducible public-source Cloud Run proof

The 0.2 preview's executable source and test package was tested four times on 28 December 2026 using disposable, unprivileged Cloud Run Jobs. Every full run executed all 41 tests successfully. The admission job compiled the Python files, checked the example JSON and ran the shell syntax check. The control performed the full suite twice; the optimized case performed admission followed by the full suite once. The source package was identical throughout. It excluded documentation and all private data. These were direct Cloud Run test executions, so this test does not claim an end-to-end GitHub merge queue run in a fresh installation. The prior matched runs above provide the native GitHub evidence.

| Execution | vCPUs | GiB | Observed seconds | Gross compute estimate |
|---|---:|---:|---:|---:|
| Baseline 1 | 2 | 8 | 50.91 | $0.003120 |
| Baseline 2 | 2 | 8 | 56.94 | $0.003120 |
| Optimized Admission | 1 | 4 | 52.85 | $0.001560 |
| Optimized Full | 2 | 8 | 68.80 | $0.003588 |

**Result:** $0.006240 for the two full executions, versus $0.005148 for the two-stage sequence (**17.5% lower**). Three full executions each passed 41 tests; the optimized sequence still contains one complete suite. Minimum billing and ordinary provisioning variation are reflected in the estimate. No GitHub-hosted minutes were used. Both temporary job definitions were deleted after verification.

Pricing uses the [Cloud Run Jobs list rates](https://cloud.google.com/run/pricing), the provider's actual start/completion timestamps, provisioned vCPU and RAM, rounded up to the next whole second with a 60-second minimum. GCP may measure instance allocation differently and apply credits or other charges. The executable package hash and exact input file list are in [benchmark-data.json](benchmark-data.json), along with all four measurements.

## Measure your own CI spending

1. Establish your existing full test workload, pinned commit/tree and expected test counts.
2. Use the exact same required suite and synthetic data with the optimized profile. Preserve builds, tests and existing security checks. Verify the exact native checks and `billable: {}` for each GitHub run.
3. Record queue duration, actual Cloud Run allocated vCPU/GiB seconds, completion status and the number of tests executed. Compare equivalent workload windows; avoid treating blocked checks or quiet periods as workload-normalized savings.
4. Run `python3 report-cost.py --project YOUR_CI_PROJECT --hours 24`. This collects the Cloud Monitoring allocation metrics, attributes them using exact execution receipts and labels any unmatched allocation. Reconcile with your actual billing report for billed costs and other charges.

For Cloud Run's current prices, use the [official regional pricing page](https://cloud.google.com/run/pricing). The default US Central example rates in this report are $0.000018 per vCPU-second and $0.000002 per GiB-second. Rates differ by region and can change. Cloud Run Jobs apply a minimum instance lifetime charge. Set your price inputs and use observed allocation rather than assuming identical runtime across different machines.

## Budget accounting is separate

The spending guard reserves maximum planned compute before launch and settles to trusted terminal-runtime estimates. Releasing unused reservations returns capacity for new checks; the released capacity is not a cash refund or a cost saving. Actual GCP invoices may include charges beyond the guard's scope.
