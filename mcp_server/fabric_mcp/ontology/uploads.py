"""Single-server, persistent ontology replacement. The checked-in seed index stays immutable."""
from __future__ import annotations

import hashlib
import logging
import shutil
import threading
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from fabric_mcp.llm.factory import embedding_identity, embeddings
from fabric_mcp.ontology.loader import OntologyIntegrityError, OntologyLoadError, get_ontology, load_ontology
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
        self.embedder = embedder or embeddings(settings)
        self.identity = embedding_identity(settings)
        if self.active.exists():
            with self.active.open(encoding="utf8") as stream:
                name = stream.readline().removeprefix("# collection: ").strip()
            onto = self.load(self.active)
        else:
            name, onto = settings.CHROMA_COLLECTION, get_ontology(settings)
        if persistent_source is not None:
            # App Service keeps YAML on persistent storage and SQLite/HNSW on local disk.
            self.active.parent.mkdir(parents=True, exist_ok=True)
            self.client = chroma_client(db)
            build_index(onto, self.embedder, self.client, name, self.identity)
        else:
            if not db.exists():
                with TemporaryDirectory(dir=self.root) as tmp:
                    shutil.copytree(seed, Path(tmp) / "seed").rename(db)
            self.client = chroma_client(db)
        self.current = self.open(name, onto)
        self.cleanup(name)

    def load(self, path):
        s = self.settings
        return load_ontology(path, s.resolve(s.OVERLAYS_DIR), s.resolve(s.ONTOLOGY_WAIVERS_PATH))

    def open(self, name, onto):
        idx = OntologyIndex.open(self.client, name, onto, self.embedder, self.identity)
        if not idx.collection.count() or idx.collection.count() != idx.collection.metadata["doc_count"]:
            raise RuntimeError("Incomplete ontology collection")
        return Retriever(onto, idx, max_distance=self.settings.RETRIEVAL_MAX_DISTANCE)

    def cleanup(self, keep):
        # Retry interrupted staging or cleanup on the next restart.
        for col in self.client.list_collections():
            if col.name != keep and (col.name == self.settings.CHROMA_COLLECTION or col.name.startswith("upload-")):
                self.client.delete_collection(col.name)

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
            result = {"version": self.current.onto.body.version, "documents": self.current.index.collection.count()}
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
                    candidate.write_text(f"# collection: {name}\n" + marker + extract(source), encoding="utf8")
                    onto = self.load(candidate)
                except (ValueError, OntologyLoadError, OntologyIntegrityError, AttributeError, TypeError, KeyError):
                    return {"status": "invalid"}
                check_gold_ready(self.settings, onto)
                try:
                    build_index(onto, self.embedder, self.client, name, self.identity, progress=progress)
                    progress("verification")
                    fresh = self.open(name, onto)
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
                    return {"status": "cleanup_pending", "version": onto.body.version, "documents": count}
                return {"status": "updated", "version": onto.body.version, "documents": count}
        finally:
            self.writer.release()
