"""Archive the source before MCP changes its live index. Never hold SQL locks during embedding."""
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from nl2sql_api.db.session_models import OntologyVersion as Version


class OntologyVersions:
    def __init__(self, sessions, mcp, secret):
        self.sessions, self.mcp, self.secret = sessions, mcp, secret

    def sync(self) -> str:
        # Also reconciles an upload that completed after the HTTP client timed out.
        live = self.mcp.ontology_snapshot(self.secret)
        revision = live["revision"]
        query = select(Version).options(defer(Version.markdown)).where(Version.revision == revision)
        try:
            with self.sessions.begin() as db:
                row = db.scalar(query)
                if row is None:
                    if "markdown" not in live:
                        raise RuntimeError("Active ontology is missing from the SQL archive")
                    row = Version(revision=revision, filename="initial-ontology.md", uploaded_by="system",
                                  markdown=live["markdown"])
                    db.add(row)
                row.status, row.version, row.documents = "indexed", live["version"], live["documents"]
        except IntegrityError:
            # Concurrent initial imports share the same unique revision.
            with self.sessions() as db:
                if db.scalar(query) is None:
                    raise
        return revision

    def upload(self, filename, markdown, user, progress=None):
        if progress:
            progress("archive")
        self.sync()
        revision = uuid4().hex
        with self.sessions.begin() as db:
            row = Version(revision=revision, filename=filename, markdown=markdown, uploaded_by=user, status="pending")
            db.add(row)
            db.flush()
            number = row.id
        result = self.mcp.replace_ontology(markdown, self.secret, revision, progress=progress)
        if progress and result["status"] in ("updated", "cleanup_pending"):
            progress("finalize")
        with self.sessions.begin() as db:
            row = db.get(Version, number)
            if result["status"] in ("updated", "cleanup_pending"):
                row.status, row.version, row.documents = "indexed", result["version"], result["documents"]
            else:
                db.delete(row)
        return {**result, "id": number}

    def history(self):
        active = self.sync()
        with self.sessions() as db:
            rows = db.scalars(select(Version).options(defer(Version.markdown)).order_by(Version.id.desc()))
            return [dict(id=r.id, filename=r.filename, version=r.version, documents=r.documents,
                         uploaded_by=r.uploaded_by, created_at=r.created_at, status=r.status,
                         active=r.revision == active) for r in rows]
