# Use Taikun CI from Codex or another MCP client

Taikun CI exposes a local standard MCP server in its Python package. It uses the same installer and GitHub verification functions as the CLI. Install [Taikun CI from PyPI](https://pypi.org/project/taikun-ci/) using Python 3.11 or later. Use your own already-authenticated `gh` and `gcloud` command-line tools on the host where MCP runs.

```bash
pipx install taikun-ci
codex mcp add taikun-ci -- taikun-ci mcp
```

The equivalent standard stdio configuration is:

```json
{
  "mcpServers": {
    "taikun-ci": {"command": "taikun-ci", "args": ["mcp"]}
  }
}
```

Use the executable path if the client cannot find the pipx binary on its PATH. See [Codex MCP setup](https://developers.openai.com/codex/mcp) for host configuration. Local Codex CLI, desktop and IDE clients can share the same MCP settings on that host. Use approval for write tools; the server also requires the GitHub owner's local browser consent for App creation and first provisioning.

## Tool reference

| Tool | Purpose |
|---|---|
| `plan_setup` | Read-only preflight of the exact private repo, reviewed workflow, disabled Actions, and billed GCP project. |
| `begin_setup` | Launch the bounded local guided installer for that target. The browser displays the target and budget before owner approval. |
| `setup_status` | Read the setup phase and local review URL, with private credentials excluded. |
| `verify_private_run` | Read exact GitHub Actions SHA, result, private runner labels and hosted-billing status. |

Example prompt:

> Check whether my dedicated CI project and synthetic private repo are ready. Begin setup after showing me the plan. I'll approve and install the App in GitHub. Verify the first CI run when I provide its run ID.

The first repo must already have the reviewed stock workflow committed, Actions disabled, and a valid billed dedicated project. Use `taikun-ci init` in a synthetic checkout to prepare the workflow and test script. For custom workflows, provide an explicitly reviewed blob SHA. Supply the current regional microdollar CPU and memory rates when setting up a region other than the default US Central example. App registration and selected repository installation require the GitHub owner's consent in a local browser. Budget and branch protection settings remain under the owner's control.

The server communicates over stdio on the customer's local host. It provides narrow setup and verification operations. It does not expose shell execution, credentials, arbitrary resource grants or release-gate overrides. The interactive approval page listens only on loopback with a random setup URL and verified callback state. A remote cloud agent can use the read-only verification tools under its own authorized CLI identity; first installation should run on a host where the owner can reach the browser approval page.
