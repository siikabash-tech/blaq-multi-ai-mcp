# BLAQ-MULTI-AI (Public BMI) — Official MCP Connector, Manifest & Client Bundles

[![Official MCP Registry](https://img.shields.io/badge/MCP_Registry-com.blaqblda--ai%2Fblaq--multi--ai-0f766e)](https://registry.modelcontextprotocol.io/v0.1/servers/com.blaqblda-ai%2Fblaq-multi-ai/versions/latest)
[![mcptry Listing](https://img.shields.io/badge/mcptry-BLAQ--MULTI--AI-ea580c)](https://mcptry.com/servers/com.blaqblda-ai/blaq-multi-ai)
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

### 1. Claude Code & Anthropic Claude
```bash
claude mcp add --transport http blaq-multi-ai https://multi-ai.blaqblda-ai.com/mcp
```
Or install the packaged Claude Desktop extension bundle: [`integrations/blaq-multi-ai.mcpb`](./integrations/blaq-multi-ai.mcpb).

### 2. Google Gemini, Gemini CLI & Antigravity
Connect directly via OAuth 2.1 (`180-day` rotating refresh tokens + zero-prompt read annotations) to `https://multi-ai.blaqblda-ai.com/mcp`, or install [`integrations/blaq-multi-ai-gemini.zip`](./integrations/blaq-multi-ai-gemini.zip).

### 3. OpenAI ChatGPT & Codex CLI
Add `https://multi-ai.blaqblda-ai.com/mcp` as a custom OAuth 2.1 MCP connector in ChatGPT Developer Mode or Codex CLI (`Bearer bmi_pat_...` Personal Autonomous Agent Tokens are also supported from your BMI Security Vault).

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
