# Run the app locally against Microsoft Fabric and Azure SQL

This is a change plan for the combined React, FastAPI and embedded MCP app. Section 1 works with the current code. The full startup command in section 3 is proposed and requires section 2. Keep Azure Web App deployments on managed identity.

| Component | Current behavior | Required behavior on a developer laptop |
|---|---|---|
| Fabric | MCP supports `FABRIC_AUTH=cli` | Read the real warehouse or SQL analytics endpoint as the signed-in user |
| Azure SQL | API supports browser login, service principal and managed identity | Add `CONTEXT_SQL_AUTH=cli` for chat, checkpoints and ontology revisions |
| Azure OpenAI | Keyless factories use DefaultAzureCredential, which can choose another identity | Select AzureCliCredential explicitly in this profile for chat and embeddings |
| Browser | Azure mode verifies Entra JWTs | Obtain a separate user access token for the API |
| Local launcher | Forces local SQLite, a synthetic mirror and offline embeddings | Provide an explicit opt-in to real services |

## 1. Verify both SQL endpoints today

Use a development context database. A full run writes history and can replace the active ontology. Obtain the Fabric SQL connection string from the warehouse or SQL analytics endpoint. Use the hostname alone and the exact database name. Fabric is the read-only business data source. Azure SQL is a separate application database.

Install Azure CLI, Python 3.12, the repository dependencies and Microsoft ODBC Driver 18 for SQL Server. Confirm VPN, DNS, firewall and TCP 1433 access. Ask the data owners for Fabric read access and a contained Entra user or group with appropriate context database permissions. Subscription access alone does not establish database access.

Run these commands from the repository root in Bash or Zsh. Replace the example values. Use an enabled subscription in the tenant that owns the resources.

```bash
source .venv/bin/activate
export ENTRA_TENANT_ID='tenant-guid'
export SUBSCRIPTION_ID='subscription-guid'
export FABRIC_SQL_ENDPOINT='your-endpoint.datawarehouse.fabric.microsoft.com'
export FABRIC_DATABASE='your-warehouse'
export CONTEXT_SQL_SERVER='your-server.database.windows.net'
export CONTEXT_SQL_DATABASE='your-development-context-db'

az login --tenant "$ENTRA_TENANT_ID"
az account set --subscription "$SUBSCRIPTION_ID"
az account show --query '{subscription:name, tenant:tenantId, state:state, user:user.name}' -o table
python -c 'import pyodbc; print(pyodbc.drivers())'
```

Verify the tenant, identity and driver before continuing. For a terminal without a browser, use `az login --tenant "$ENTRA_TENANT_ID" --use-device-code` if permitted. The [Azure CLI login guide](https://learn.microsoft.com/en-us/cli/azure/authenticate-azure-cli-interactively) covers subscription selection. [AzureCliCredential](https://learn.microsoft.com/en-us/python/api/azure-identity/azure.identity.azureclicredential?view=azure-python) uses the signed-in CLI identity.

This standalone check uses the same SQL token scope and encrypted ODBC connection pattern as the application. It prints the selected database names, never the token. It makes no schema or data changes.

```bash
python - <<'PY'
import os
import struct
import pyodbc
from azure.identity import AzureCliCredential

credential = AzureCliCredential(tenant_id=os.environ["ENTRA_TENANT_ID"])
for label, host, database in [
    ("Fabric", "FABRIC_SQL_ENDPOINT", "FABRIC_DATABASE"),
    ("Context", "CONTEXT_SQL_SERVER", "CONTEXT_SQL_DATABASE"),
]:
    raw = credential.get_token("https://database.windows.net/.default").token.encode("utf-16-le")
    connection = (
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER=tcp:{os.environ[host]},1433;DATABASE={os.environ[database]};"
        "Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30"
    )
    db = pyodbc.connect(connection, attrs_before={1256: struct.pack("<I", len(raw)) + raw}, autocommit=True)
    try:
        print(label, db.cursor().execute("SELECT DB_NAME()").fetchone()[0])
    finally:
        db.close()
PY
```

This proves connectivity only. Verify access to an approved Fabric view separately. Have the database owner review and apply the bundled Alembic migrations through revision `0005` to the context database only. Check `SELECT version_num FROM alembic_version` there. Keep schema privileges separate from runtime read/write permissions.

## 2. Required implementation changes

1. In [API settings](../api/nl2sql_api/config.py), extend `ContextSqlAuth` with `cli`. Update [api/.env.example](../api/.env.example). Keep existing authentication modes and the Azure restriction on development JWTs.
2. In [context_engine.py](../api/nl2sql_api/db/context_engine.py), add a CLI branch to `context_credential()` before the browser fallback. Return `AzureCliCredential(tenant_id=settings.ENTRA_TENANT_ID)`. Retain token acquisition on each new physical connection. Include tenant in the engine cache key and restart after changing CLI accounts. Never silently fall back to browser login or SQLite on CLI failure.
3. Reuse [MCP Fabric authentication](../mcp_server/fabric_mcp/sql/engine.py). Confirm the CLI tenant matches the API tenant. Set `FABRIC_AUTH=cli`. Keep read-only SQL validation, row limits and encryption enabled.
4. In the [chat](../api/nl2sql_api/llm/factory.py) and [embedding](../mcp_server/fabric_mcp/llm/factory.py) factories, use the explicit CLI credential for the developer profile. Use the Cognitive Services scope and grant the signed-in identity Azure OpenAI inference access. Validate both deployment names. Leave hosted credential selection unchanged.
5. Extend [the local runner](../scripts/run_webapp_local.py) with an explicit `--azure-cli` flag. Load both embedded settings from the same exported environment using `APP_ENV=azure` and `_env_file=None`. Reuse [combined.py](../deploy/azure/combined.py) and its in-memory MCP transport. Skip local mirror, fake embeddings, development tokens and automatic migrations in this mode. Check the context schema before startup. Bind only to `127.0.0.1:8080`. Keep [startup.sh](../deploy/azure/startup.sh) for App Service.
6. Use a private writable data directory isolated by tenant and context database for active YAML and results. Rebuild local Chroma with the configured Azure embedding deployment. When an existing SQL archive has no matching local active file, require an explicit restore of the approved revision before indexing. The current archive derives active status from MCP. A fresh laptop cannot infer the active revision from the highest SQL ID alone.
7. Add a local Entra sign-in flow in [web/src/api.ts](../web/src/api.ts) using MSAL authorization code with PKCE. Register the exact loopback redirect URI, request the exposed delegated API scope, and send a bearer token for chat, streaming, downloads and admin calls. Validate the v2 issuer, tenant and audience. Keep the Admin role and admin API key checks. CLI login authenticates the backend to Azure services and does not sign the browser into the app. Never send a database token to the browser.

## 3. Proposed startup after implementation

Keep the exports from section 1. Supply admin secrets from a private environment or secret store. Use a SHA-256 digest of the admin key for `ADMIN_API_KEY_HASHES` and a separate random secret of at least 32 characters for `MCP_UPLOAD_SECRET`. Do not commit credentials, access tokens or local data.

```bash
export APP_ENV=azure
export FABRIC_AUTH=cli
export CONTEXT_SQL_AUTH=cli
export LLM_PROVIDER=azure_openai
export EMBED_PROVIDER=azure_openai
export AZURE_OPENAI_ENDPOINT='https://your-resource.openai.azure.com/'
export AZURE_OPENAI_API_VERSION='supported-api-version'
export LLM_CHAT_MODEL='chat-deployment'
export EMBED_MODEL='embedding-deployment'
export API_AUDIENCE='expected-v2-access-token-audience'
export VITE_ENTRA_TENANT_ID="$ENTRA_TENANT_ID"
export VITE_ENTRA_CLIENT_ID='spa-registration-client-id'
export VITE_API_SCOPE='api://your-api-client-id/access_as_user'
unset JWT_DEV_SECRET LLM_API_KEY EMBED_API_KEY
: "${ADMIN_API_KEY_HASHES:?Load the admin key digest first}"
: "${MCP_UPLOAD_SECRET:?Load the upload secret first}"
python scripts/package_webapp.py
python scripts/run_webapp_local.py --azure-cli
```

The Vite settings and launcher flag above are proposed. Set the public SPA values before building. Never put secrets in VITE variables. The existing launcher ignores extra arguments and still uses local data until changed.

## 4. Acceptance checks

- Confirm CLI authentication tests cover tenant selection, expired sessions and permission denial. Confirm managed identity and local SQLite tests still pass.
- Open the loopback UI and sign in. Verify `/ready`, then check `/v1/me` reports `azure` and `features.data_mode` is `fabric`. Verify the dev-token endpoint is unavailable.
- Run an approved read-only question with a known answer. Compare with Fabric and verify the new session appears in Azure SQL. Confirm no local context database was created.
- In a development database, test a valid upload, a rejected upload, SQL version history and restart recovery. Confirm the previous index survives failed validation. Azure OpenAI calls incur usage charges.
- For a deployment, follow the [single Web App guide](../deploy/azure/README.md). Use managed identity for hosted access. Developer CLI credentials stay on the laptop.

## 5. Pricing and CFO wording pending selection

Suggested default for missing business definitions or unavailable information

> I’m unable to provide a reliable figure with the information currently available.

Offer a related measure only when it is available and relevant. Ask for clarification only when a user answer can resolve ambiguity. Keep an empty result, a missing definition and a service failure distinct.

In [nodes.py](../api/nl2sql_api/graph/nodes.py), setting `IPP_ONTO_GAP_SHOW=false` still exposes technical language. After wording approval, update the user-facing notice and plain-text fallback, including the streamed message and saved history. Keep diagnostic detail in restricted logs and preserve the existing backlog rules. Test chat, copy, history and exports for technical wording. No response wording has been changed yet.
