"""Single-server, persistent ontology replacement. The checked-in seed index stays immutable."""
from __future__ import annotations

import hashlib
import logging
import shutil
import threading
import uuid

import yaml

from pathlib import Path
from tempfile import TemporaryDirectory

from fabric_mcp.ontology.full_document import FullRetriever, build_document
from fabric_mcp.ontology.intents import project_intents
from fabric_mcp.llm.factory import embedding_identity, embeddings
from fabric_mcp.ontology.loader import OntologyIntegrityError, OntologyLoadError, get_ontology, load_ontology
from fabric_mcp.ontology.models import OntologyDocument
from fabric_mcp.ontology.retriever import Retriever
from fabric_mcp.ontology.vector_index import OntologyIndex, build_index, chroma_client
from fabric_mcp.sql.engine import check_gold_ready
from scripts.extract_ontology_yaml import extract

log = logging.getLogger("fabric_mcp")


class OntologyStore:
    def __init__(self, settings, embedder=None, *, persistent_source: Path | None = None):
        self.settings = settings
        self.writer = threading.Lock()
        self.readers = threading.RLock()
        seed = settings.resolve(settings.CHROMA_PATH)
        self.root = seed.with_name(seed.name + "_live")
        self.root.mkdir(parents=True, exist_ok=True)
        db = self.root / "chroma"
        self.active = persistent_source or self.root / "active.yml"
        self.full = settings.RETRIEVAL_MODE == "full"
        self.embedder = None if self.full else embedder or embeddings(settings)
        self.identity = {} if self.full else embedding_identity(settings)
        if self.active.exists():
            with self.active.open(encoding="utf8") as stream:
                name = stream.readline().removeprefix("# collection: ").strip()
            onto = self.load(self.active)
        else:
            name, onto = settings.CHROMA_COLLECTION, get_ontology(settings)
        source = self.active if self.active.exists() else settings.resolve(settings.ONTOLOGY_PATH)
        if self.full:
            self.active.parent.mkdir(parents=True, exist_ok=True)
            self.client = chroma_client(db)
            name = "upload-" + uuid.uuid4().hex
            build_document(self.client, name, source)
        elif persistent_source is not None:
            # App Service keeps YAML on persistent storage and SQLite/HNSW on local disk.
            self.active.parent.mkdir(parents=True, exist_ok=True)
            self.client = chroma_client(db)
            build_index(onto, self.embedder, self.client, name, self.identity)
        else:
            if not db.exists():
                with TemporaryDirectory(dir=self.root) as tmp:
                    shutil.copytree(seed, Path(tmp) / "seed").rename(db)
            self.client = chroma_client(db)
        self.current = self.open(name, onto, source)
        self.cleanup(name)

    def load(self, path):
        s = self.settings
        return load_ontology(path, s.resolve(s.OVERLAYS_DIR), s.resolve(s.ONTOLOGY_WAIVERS_PATH))

    def open(self, name, onto, source):
        if self.full:
            return FullRetriever(onto, self.client.get_collection(name, embedding_function=None), source)
        idx = OntologyIndex.open(self.client, name, onto, self.embedder, self.identity)
        if not idx.collection.count() or idx.collection.count() != idx.collection.metadata["doc_count"]:
            raise RuntimeError("Incomplete ontology collection")
        return Retriever(onto, idx, max_distance=self.settings.RETRIEVAL_MAX_DISTANCE)

    def cleanup(self, keep):
        # Retry interrupted staging or cleanup on the next restart.
        for col in self.client.list_collections():
            if col.name != keep and (col.name == self.settings.CHROMA_COLLECTION or col.name.startswith("upload-")):
                self.client.delete_collection(col.name)

    def prepare(self, source):
        text = source.read_text(encoding="utf8").lstrip("\ufeff")
        if any(line.startswith("```yaml") for line in text.splitlines()):
            text = extract(source)
        raw = yaml.safe_load(text)
        if "full_source" in raw or "runtime_sql_permissions" in raw:
            raise ValueError("Reserved ontology field")
        body = raw["ontology"]
        if "analytical_intents" not in body:
            return text
        # V19 supplies retrieval evidence only. Keep the last validated catalog
        # in the same atomic snapshot, never execute SQL embedded in the upload.
        if (body["name"] != self.current.onto.body.name or not body["entities"]
                or not body["semantic_rules"] or not body["version"]):
            raise ValueError("Incompatible business definitions")
        # Check the shared schema while retaining all extension fields in the model input.
        extended = {"curated_views": {}, "stored_procedures": [], "documented_gaps_and_cautions": [], **body}
        OntologyDocument.model_validate({"ontology": extended}, extra="ignore")
        routes = project_intents(body["analytical_intents"])
        base = self.active if self.active.exists() else self.settings.resolve(self.settings.ONTOLOGY_PATH)
        catalog = yaml.safe_load(base.read_text(encoding="utf8"))
        catalog["full_source"] = text
        catalog["ontology"]["business_intents"] = [r.model_dump(mode="json") for r in routes]
        catalog["ontology"]["intent_version"] = str(body["version"])
        return yaml.safe_dump(catalog, sort_keys=False, allow_unicode=True)

    def version(self, onto):
        if onto.body.intent_version:
            if self.full:
                return f"{onto.body.intent_version} (full YAML, SQL catalog v{onto.body.version})"
            return f"{onto.body.intent_version} (business definitions only, SQL catalog v{onto.body.version})"
        return onto.body.version

    def snapshot(self) -> dict:
        """Bootstrap legacy YAML sources and identify the current SQL revision after restarts."""
        with self.readers:
            path = self.active if self.active.exists() else self.settings.resolve(self.settings.ONTOLOGY_PATH)
            yaml = path.read_text(encoding="utf8")
            revision = None
            if path == self.active:
                _, _, yaml = yaml.partition("\n")
                if yaml.startswith("# revision: "):
                    marker, _, yaml = yaml.partition("\n")
                    revision = marker.removeprefix("# revision: ")
            result = {"version": self.version(self.current.onto), "documents": self.current.index.collection.count()}
            if not revision:
                revision = hashlib.sha256(yaml.encode()).hexdigest()
                result["markdown"] = "```yaml\n" + yaml.rstrip("\n") + "\n```\n"
            return {**result, "revision": revision}

    def replace(self, markdown: str, revision: str | None = None, progress=lambda stage: None) -> dict:
        if not self.writer.acquire(blocking=False):
            return {"status": "busy"}
        try:
            with TemporaryDirectory(dir=self.root) as tmp:
                progress("validation")
                source = Path(tmp) / "ontology.md"
                source.write_text(markdown, encoding="utf8")
                name = "upload-" + uuid.uuid4().hex
                candidate = Path(tmp) / "active.yml"
                try:
                    marker = f"# revision: {revision}\n" if revision else ""
                    candidate.write_text(f"# collection: {name}\n" + marker + self.prepare(source), encoding="utf8")
                    onto = self.load(candidate)
                except (yaml.YAMLError, ValueError, OntologyLoadError, OntologyIntegrityError, AttributeError, TypeError, KeyError):
                    return {"status": "invalid"}
                check_gold_ready(self.settings, onto)
                try:
                    if self.full:
                        build_document(self.client, name, candidate, progress)
                    else:
                        build_index(onto, self.embedder, self.client, name, self.identity, progress=progress)
                    progress("verification")
                    fresh = self.open(name, onto, candidate)
                    count = fresh.index.collection.count()
                    progress("activation")
                    with self.readers:
                        candidate.replace(self.active)
                        self.current = fresh
                except Exception:
                    self.cleanup(self.current.index.collection.name)
                    raise
                try:
                    progress("cleanup")
                    self.cleanup(name)
                except Exception:
                    log.exception("Previous collection cleanup pending")
                    return {"status": "cleanup_pending", "version": self.version(onto), "documents": count}
                return {"status": "updated", "version": self.version(onto), "documents": count}
        finally:
            self.writer.release()
