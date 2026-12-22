# Fabric Gold Assistant — Postman

1. Import both JSON files and select **Fabric Gold - Local** as the active environment. The combined app uses http://127.0.0.1:8080. To restart it, run `python scripts/run_webapp_local.py` from the repository root.
2. Paste the value of `ADMIN_API_KEY` from `api/.env` into the local value of `admin_key`. Leave `user_id` at `local-dev` for existing history or enter another profile. Keep credentials local. Never share a populated environment.
3. Run **01 - Start here** in order. The POST body sends `user_id` and `secret` using the environment values `user_id` and `admin_key`. Use the API key here, never the JWT signing secret. The POST token request saves the JWT as `access_token`. Subsequent requests inherit Bearer authentication. Changing `user_id` requires another POST token request. The optional GET token uses the server default owner.
4. Send **Create a session** to capture `session_id`. Set `question` and send **Ask a question**. The stream script records `request_id` and `last_event`. If Postman does not run scripts for streams, send **Messages and pending clarification** to select the latest turn. Use **Resume after clarification** only when prompted.
5. Download CSV or Excel for a turn with table results. For PDF or PowerPoint, create the export first and use **Download latest export**. Use Postman's Send and Download for binary files.

## Ontology and administration

Run **List revisions and select active** before downloading the active Markdown. To replace the shared index, set `ontology_filename` and paste the complete UTF-8 file into `ontology_markdown` (one fenced YAML block, at most 1 MiB). Set `confirm_action` to `replace` and send **Upload Markdown with live progress**. This changes the ontology for everyone. Confirm the final revision by listing versions again.

Use individual requests instead of running the entire collection. Model calls may incur charges. Selected operations require a one-time `confirm_action` value shown in their request descriptions. Use a current Postman client supporting `pm.execution.skipRequest()`. Keep the confirmation blank unless performing that action. Everyone with the shared key can select any profile and use admin routes.

For a private Azure deployment of the same JWT mode, duplicate the blank environment, set `base_url` to its HTTPS origin without a trailing slash, and use the deployment's own key. Clear token and ID variables before switching hosts.
