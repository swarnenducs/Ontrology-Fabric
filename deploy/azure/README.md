# One Linux Web App with ZIP deployment

Use Fabric-WebApp.zip directly. The ZIP root contains startup.sh, combined.py, requirements.txt, static/ (built React), api/ and mcp_server/. One Python worker runs the API and calls FastMCP in memory. Only HTTP for the UI and API is exposed. Docker, sidecars, Node on Azure and a public MCP port are unnecessary.

## Before deploying

Use a Linux Python 3.12 App Service with one instance, HTTPS only, persistent /home storage, and Microsoft ODBC Driver 18 for SQL Server. Verify the native driver in the runtime with `odbcinst -q -d`. pip installs pyodbc but cannot install the native driver. The startup check fails explicitly if the driver is missing.

Enable the system-assigned managed identity. Grant it read access to Fabric, read/write access to the Azure SQL context database and Azure OpenAI inference access. Confirm network access to all three, Entra signing keys, the tokenizer vocabulary and the Python package registry during builds.

Configure App Service Authentication with Microsoft Entra ID, require sign-in, enable the token store, and request a delegated access token for your API scope. Use a v2 access token with the configured tenant and audience. The app verifies the JWT from the Authorization header or the injected X-MS-TOKEN-AAD-ACCESS-TOKEN header. Assign the Admin app role to upload administrators. Never set JWT_DEV_SECRET in Azure.

## App settings

Set these in the Web App environment. Replace all placeholders. Use Key Vault references for sensitive settings.

```ini
SCM_DO_BUILD_DURING_DEPLOYMENT=true
ENABLE_ORYX_BUILD=true
APP_ENV=azure
ENTRA_TENANT_ID=<tenant-guid>
API_AUDIENCE=<exact-aud-claim-of-api-access-token>
ADMIN_API_KEY_HASHES=ops:<sha256-hex-digest-of-admin-key>
MCP_UPLOAD_SECRET=<separate-random-server-secret-at-least-32-characters>
CONTEXT_SQL_SERVER=<server>.database.windows.net
CONTEXT_SQL_DATABASE=<database>
CONTEXT_SQL_AUTH=managed_identity
FABRIC_SQL_ENDPOINT=<fabric-sql-host>
FABRIC_DATABASE=<database>
FABRIC_AUTH=managed_identity
LLM_PROVIDER=azure_openai
LLM_CHAT_MODEL=<chat-deployment>
EMBED_PROVIDER=azure_openai
EMBED_MODEL=<embedding-deployment>
AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com/
AZURE_OPENAI_API_VERSION=<supported-api-version>
```

Leave WEBSITE_RUN_FROM_PACKAGE unset for remote builds. Set the startup command to `bash startup.sh`. No MCP_SERVER_URL or MCP_AUTH_SCOPE is needed. Use the original admin key in the upload dialog, never its digest or MCP_UPLOAD_SECRET.

Apply the bundled Alembic migrations to the context database through revision 0005 before startup. Alternatively, for an authorized initial migration with schema privileges, set RUN_MIGRATIONS=1 temporarily. Remove it and revoke unnecessary privileges after migration. Startup otherwise checks the schema without modifying it.

## Deploy

Confirm the subscription and target before replacing the current app. From the repository root, with settings in place, use the following commands.

```bash
az account show --query '{name:name,state:state}'
az webapp config set -g "$RESOURCE_GROUP" -n "$WEBAPP" --startup-file "bash startup.sh" --output none
az webapp deploy -g "$RESOURCE_GROUP" -n "$WEBAPP" --src-path Fabric-WebApp.zip --type zip
```

In a signed-in browser check /health, /ready, /v1/me and /. Test an authenticated chat and revision history. If startup fails, inspect App Service Log Stream and deployment logs.

## Persistence and rebuilds

The first launch uses the packaged ontology YAML. Later launches use /home/data/fabric-assistant/active.yml. Back up that file with the Azure SQL revision archive. Chroma is rebuilt on local disk from the active source on every startup, which calls Azure OpenAI and can incur charges. Results and tokenizer cache use /home/data/fabric-assistant/. Keep one instance to avoid conflicting active indexes. Local chat databases, revision history, credentials and local Chroma files are excluded. To transfer a local revision, download its Markdown and upload it through the Azure admin UI.

To rebuild and test the archive locally with Node and the repository Python environment, run `python scripts/package_webapp.py` and `python scripts/check_webapp_zip.py`. The smoke test uses temporary SQLite databases and offline embeddings.
