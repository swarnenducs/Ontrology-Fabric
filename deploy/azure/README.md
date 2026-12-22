# One Linux Web App with ZIP deployment

Use Fabric-WebApp.zip directly. The ZIP root contains startup.sh, combined.py, requirements.txt, static/ (built React), api/ and mcp_server/. One Python worker runs the API and calls FastMCP in memory. Only HTTP for the UI and API is exposed. Docker, sidecars, Node on Azure and a public MCP port are unnecessary.

## Before deploying

Use a Linux Python 3.12 App Service with one instance, HTTPS only, persistent /home storage, and Microsoft ODBC Driver 18 for SQL Server. Verify the native driver in the runtime with `odbcinst -q -d`. pip installs pyodbc but cannot install the native driver. The startup check fails explicitly if the driver is missing.

Enable the system-assigned managed identity. Grant it read access to Fabric, read/write access to the Azure SQL context database and Azure OpenAI inference access. Confirm network access to all three, Entra signing keys, the tokenizer vocabulary and the Python package registry during builds.

For default authentication, configure App Service Authentication with Microsoft Entra ID, require sign-in, enable the token store, and request a delegated access token for your API scope. Use a v2 access token with the configured tenant and audience. The app verifies the JWT from the Authorization header or the injected X-MS-TOKEN-AAD-ACCESS-TOKEN header. Assign the Admin app role to upload administrators. Never set JWT_DEV_SECRET in Azure.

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
RETRIEVAL_MODE=full
AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com/
AZURE_OPENAI_API_VERSION=<supported-api-version>
```

Leave WEBSITE_RUN_FROM_PACKAGE unset for remote builds. Set the startup command to `bash startup.sh`. No MCP_SERVER_URL or MCP_AUTH_SCOPE is needed. Use the original admin key in the upload dialog, never its digest or MCP_UPLOAD_SECRET.

Apply the bundled Alembic migrations to the context database through revision 0005 before startup. Alternatively, for an authorized initial migration with schema privileges, set RUN_MIGRATIONS=1 temporarily. Remove it and revoke unnecessary privileges after migration. Startup otherwise checks the schema without modifying it.

## Agentic-API compatible single-user mode

Use the settings below in place of the default user authentication settings. Keep HTTPS, inbound network restrictions, managed identity for data services and MCP_UPLOAD_SECRET. With managed identity, ENTRA_TENANT_ID, API_AUDIENCE and ADMIN_API_KEY_HASHES can be omitted. The browser does not need Entra sign-in. App Service Easy Auth will still prompt if configured to require login.

```ini
AUTH_MODE=single_user
DEFAULT_USER_ID=default_user
ADMIN_API_KEY=<Key Vault reference to a random access key>
ADMIN_JWT_SECRET=<Key Vault reference to a different secret generated with openssl rand -hex 32>
ADMIN_TOKEN_TTL_SECONDS=28800
```

Azure requires both secrets. Keep the signing key separate from the key given to the operator. For intentional interoperability with a trusted Agentic-API deployment, both backends must use the same ADMIN_JWT_SECRET. This grants reciprocal admin access to holders of either application's JWTs. Otherwise generate a unique secret per app.

1. Call `POST /api/v1/admin/token` with JSON `{"user_id":"EMP001","secret":"<admin API key>"}`. The legacy `X-Admin-Api-Key` header or `admin_key` body field remains supported. Send only one credential. An optional `ttl_seconds` accepts 60 to 604800 seconds. GET accepts a header key and optional TTL query parameter. Never put the key in the URL.
2. Use the response's `access_token` as `Authorization: Bearer <token>` or `X-Admin-Api-Key: <token>`. A static key alone cannot access protected routes. The same token grants access to chat and administrative APIs.
3. The server verifies HS256, issuer `ipp_agentic_api`, audience `ipp-admin`, subject `admin`, type `admin_access`, timestamps and token ID. The session popup sends an optional `user_id` in the POST body. The server hashes the exact case-sensitive username (or DEFAULT_USER_ID) with SHA-256. The JWT and /me return the lowercase hexadecimal digest in user_id. Tokens require uid_format=sha256. Sign in again after upgrading. Existing session ownership is migrated on login except for legacy usernames consisting of 64 hexadecimal characters, which require manual review to avoid confusing them with hashes. Changing a request header cannot switch owners. These are self-selected profiles. Anyone with the shared key can choose any profile and administer the app. Use Entra sign-in for verified individual access.

The combined local launcher requires AUTH_MODE=single_user, ADMIN_API_KEY and ADMIN_JWT_SECRET in `api/.env` or the process environment. A standalone local single-user API without ADMIN_API_KEY rejects token issuance. The default multi-user deployment still uses Entra and the original admin checks.

## Deploy

Confirm the subscription and target before replacing the current app. From the repository root, with settings in place, use the following commands.

```bash
az account show --query '{name:name,state:state}'
az webapp config set -g "$RESOURCE_GROUP" -n "$WEBAPP" --startup-file "bash startup.sh" --output none
az webapp deploy -g "$RESOURCE_GROUP" -n "$WEBAPP" --src-path Fabric-WebApp.zip --type zip
```

In a signed-in browser check /health, /ready, /v1/me and /. Test an authenticated chat and revision history. If startup fails, inspect App Service Log Stream and deployment logs.

## Full ontology retrieval

The combined app defaults to `RETRIEVAL_MODE=full`. Each question reads the entire cleaned ontology by record ID. Grounding, SQL generation and any correction calls receive the full text. Choose a chat deployment with space for the ontology, prompts, conversation history and output. This increases input token use. Only upload data approved for the configured chat provider.

V19 includes extended definitions. The app validates the shared schema and intent structure, keeps the complete YAML as reference material and retains the previous validated SQL catalog. New tables, views or columns require separate SQL catalog validation. Upload V19 again if you previously imported only its business definitions.

For selective retrieval set `RETRIEVAL_MODE=hybrid`, `EMBED_PROVIDER=azure_openai` and `EMBED_MODEL` to the embedding deployment. This mode calls the embedding service at startup and on queries. The standalone MCP service defaults to hybrid. Set its mode explicitly for full retrieval.

## Persistence and rebuilds

The first launch uses the packaged ontology YAML. Later launches use /home/data/fabric-assistant/active.yml. Back up that file with the Azure SQL revision archive. Full mode rebuilds one local Chroma record from the active YAML at startup without calling an embedding service. Results and tokenizer cache use /home/data/fabric-assistant/. Keep one instance to avoid conflicting active indexes. Local chat databases, revision history, credentials and local Chroma files are excluded. To transfer a local revision, download its Markdown or YAML and upload it through the Azure admin UI.

To rebuild and test the archive locally with Node and the repository Python environment, run `python scripts/package_webapp.py` and `python scripts/check_webapp_zip.py`. The smoke test uses temporary SQLite databases and checks that Chroma contains exactly one record.
