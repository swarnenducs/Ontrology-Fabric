"""Build from repo sources; never include local credentials, runtime databases or test code."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import subprocess

root = Path(__file__).resolve().parents[1]
web = root / "web"
if not (web / "node_modules").exists():
    subprocess.run(["npm", "ci"], cwd=web, check=True)
subprocess.run(["npm", "run", "build"], cwd=web, check=True)
output = root / "Fabric-WebApp.zip"
with ZipFile(output, "w", compression=ZIP_DEFLATED) as z:
    for name in ("startup.sh", "combined.py"):
        z.write(root / "deploy/azure" / name, name)
    dependencies = set()
    for folder in ("api", "mcp_server"):
        dependencies.update(line.strip() for line in (root / folder / "requirements.txt").read_text().splitlines()
                            if line.strip() and not line.startswith("#"))
    z.writestr("requirements.txt", "\n".join(sorted(dependencies)) + "\n")
    for name in ("api/alembic.ini", "mcp_server/scripts/__init__.py", "mcp_server/scripts/extract_ontology_yaml.py",
                 "mcp_server/ontology/fabric_gold_ontology.yml", "mcp_server/ontology/waivers.yml"):
        z.write(root / name, name)
    for folder in ("api/nl2sql_api", "api/migrations", "mcp_server/fabric_mcp", "mcp_server/ontology/overlays"):
        for p in sorted((root / folder).rglob("*")):
            if p.is_file() and p.suffix in {".py", ".json", ".md", ".mako", ".yml"}:
                z.write(p, p.relative_to(root))
    for p in sorted((web / "dist").rglob("*")):
        if p.is_file() and p.suffix in {".html", ".css", ".js", ".svg", ".woff2", ".ico"}:
            z.write(p, "static/" + p.relative_to(web / "dist").as_posix())
print(output)
