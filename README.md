# BLAQ-MULTI-AI (Public BMI) — Official MCP Connector, Manifest & Client Bundles

[![Official MCP Registry](https://img.shields.io/badge/MCP_Registry-com.blaqblda--ai%2Fblaq--multi--ai-0f766e)](https://registry.modelcontextprotocol.io/v0.1/servers/com.blaqblda-ai%2Fblaq-multi-ai/versions/latest)
[![mcptry](https://mcptry.com/badge/com.blaqblda-ai/blaq-multi-ai)](https://mcptry.com/servers/com.blaqblda-ai/blaq-multi-ai)
[![Website](https://img.shields.io/badge/Workspace-multi--ai.blaqblda--ai.com-1e293b)](https://multi-ai.blaqblda-ai.com/)

Official public client connector (`blaq-connect.py`), Model Context Protocol (`MCP`) registry manifest (`server.json`), and one-click integration bundles for **BLAQ-MULTI-AI (Public BMI)** — the Sovereign Multi-AI Workspace, Paired Computer Studio, 100-Step Autonomous Mission Engine, and OAuth 2.1 Remote MCP Gateway.

- **Live Workspace**: https://multi-ai.blaqblda-ai.com/
- **Documentation & Manual**: https://multi-ai.blaqblda-ai.com/docs
- **Remote Streamable-HTTP MCP Endpoint**: `https://multi-ai.blaqblda-ai.com/mcp`
- **Registry ID**: `com.blaqblda-ai/blaq-multi-ai`
- **Operator**: **BASH ECOCLEANERS SERVICE LTD** (Company No. `16078290`, Registered in England & Wales)
- **Support**: https://multi-ai.blaqblda-ai.com/support (`support@blaqblda-ai.com`)

---

## Quick Connect Across AI Platforms

### 1. Claude

#### Claude Free

You can add Public BMI directly in Claude on the web or desktop. Claude Free supports one custom connector. If you already use that slot, check which service is connected before changing it.

1. Open [Claude](https://claude.ai/). From the **+** menu in a chat, choose **Connectors** → **Manage connectors**.
2. Choose **Add** → **Custom** → **Web**. Name the connector `BLAQ-MULTI-AI-PUBLIC`.
3. Paste `https://multi-ai.blaqblda-ai.com/mcp` into the server URL field and select **Continue**.
4. Review the detected OAuth settings, choose **Sign in now** and select **Add**. If prompted, click **Connect**. Sign in with your own [Public BMI](https://multi-ai.blaqblda-ai.com/) account and review the requested permissions before approving access. Leave custom request headers blank.
5. In a new chat, try this sample without pairing a device or sharing any files.

> Use BLAQ-MULTI-AI-PUBLIC’s bmi_query tool to calculate the sum and mean of 2, 4 and 6. Use only these numbers.

Check that Claude shows a tool call to Public BMI and returns a **sum of 12** and a **mean of 4**.

See [Claude’s custom connector instructions](https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities) for setup options.

#### Claude Code

Run the command below, then authenticate using the client’s MCP controls.

```bash
claude mcp add --transport http blaq-multi-ai https://multi-ai.blaqblda-ai.com/mcp
```

[Remote Claude Code configuration](./integrations/blaq-multi-ai-claude-remote.json) is also available. The [optional Desktop bridge](./integrations/blaq-multi-ai.mcpb) retains support for existing personal agent tokens. It is a separate transport and does not perform interactive OAuth. Do not configure both routes under the same name.

### 2. Gemini and Antigravity

Install from this repository using `gemini extensions install https://github.com/siikabash-tech/blaq-multi-ai-mcp` and review the connection. Sign in to your own Public BMI account. Ask for the total and mean of 2, 4 and 6. Expect 12 and 4 without a device job.

For manual installation, use the [Gemini CLI extension](./integrations/blaq-multi-ai-gemini.zip) with OAuth. It leaves confirmation decisions to the client. The [Antigravity plugin folder](./integrations/antigravity/) includes validation instructions. Alternatively, use the [dedicated Antigravity entry](./integrations/blaq-multi-ai-antigravity.json) for direct configuration. Merge just the server entry into existing settings. Antigravity uses `serverUrl` and Gemini CLI uses `httpUrl`.

### 3. ChatGPT and Codex

Use the Public BMI OAuth connector or the [Public BMI plugin](./integrations/blaq-multi-ai-public.zip). For a custom connector refresh tool metadata after changes. Published tools follow the host review process. Check the selected account's tool list before dispatch.


## Gateway compatibility and recovery

- Check the active tool schema for this account and the current OAuth grant. Refresh stale tool metadata where the client supports it. Keep connector-only account selection outside raw MCP arguments.
- Use `workspace_setup_status` only inside `bmi_query` when the current query enum includes it. If absent, report that setup status is unavailable. Do not route it through `bmi`. For general workspace health only, use `bmi_workspace_status`.
- Use `autonomous_work_finisher` only when explicitly available and authorized, directly or in the `bmi` action enum. Never include it in a read batch. Preserve all client and server approvals.
- For a previous request, use `compound.resume` only if listed in the current query enum and its schema accepts the original request ID. Otherwise check a known job with `device_work_get` or use an explicitly documented read-only lookup. If the outcome is unknown, stop without repeating the action.
- A 503, timeout or generic internal error does not establish that OAuth expired. Retry only bounded reads. On access denial stop without changing scopes, accounts or devices. Never share cached results across users.

### 4. Cursor, VS Code & Windsurf
See [`integrations/cursor-vscode-deeplinks.json`](./integrations/cursor-vscode-deeplinks.json) or add to `mcp.json`:
```json
{
  "mcpServers": {
    "blaq-multi-ai": {
      "type": "http",
      "url": "https://multi-ai.blaqblda-ai.com/mcp"
    }
  }
}
```

---

## Pairing Your Own Computer (`connector/blaq-connect.py`)

Review the auditable zero-dependency Python 3 client connector in [`connector/blaq-connect.py`](./connector/blaq-connect.py), generate a one-use pairing code in your [BLAQ-MULTI-AI Workspace](https://multi-ai.blaqblda-ai.com/), and run:

```bash
python3 connector/blaq-connect.py --origin https://multi-ai.blaqblda-ai.com --pair-code <ONE_USE_CODE> --work --diagnostics
```

All terminal commands, file edits, and diagnostics execute strictly on your own opted-in computer under your account's explicit permissions and can be revoked at any time from the Security Vault.
