"""Load versioned prompt packs from ``packs/*.md`` into LangChain ``ChatPromptTemplate``.

Edit the markdown (front matter + ``## system`` / ``## user``), bump ``version``, then run:

    python -m nl2sql_api.prompts.prompt_registry --write
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate, HumanMessagePromptTemplate, SystemMessagePromptTemplate
from langchain_core.prompts.prompt import PromptTemplate
from pydantic import BaseModel

PACKS_DIR = Path(__file__).with_name("packs")

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n(.*)\Z", re.DOTALL)
_SECTION = re.compile(r"^##\s+(system|user|human)\s*$", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True)
class PromptPackMeta:
    name: str
    version: str
    purpose: str
    output_model: str
    inputs: tuple[str, ...]
    source_path: Path


def _parse_front_matter(block: str) -> dict[str, Any]:
    """Minimal YAML-ish front matter (scalars + one-level string lists). No PyYAML dependency."""
    data: dict[str, Any] = {}
    list_key: str | None = None
    for raw in block.splitlines():
        line = raw.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if list_key and line.startswith("  - "):
            data.setdefault(list_key, []).append(line[4:].strip().strip("'\""))
            continue
        if ":" not in line:
            raise ValueError(f"invalid front matter line: {line!r}")
        key, value = line.split(":", 1)
        key, value = key.strip(), value.strip().strip("'\"")
        if value == "":
            list_key = key
            data[key] = []
        else:
            list_key = None
            data[key] = value
    return data


def _jinja_env(packs_dir: Path) -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(packs_dir)),
        undefined=StrictUndefined,
        autoescape=False,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=False,
    )
    env.filters["tojson_pretty"] = lambda v: json.dumps(v, indent=2, ensure_ascii=False, default=str)
    env.filters["tojson"] = lambda v: json.dumps(v, ensure_ascii=False, default=str)
    return env


def _expand_includes(text: str, packs_dir: Path) -> str:
    """Resolve ``{% include "_shared/....md" %}`` before ChatPromptTemplate / StrictUndefined render."""

    def repl(match: re.Match[str]) -> str:
        rel = match.group(1).strip()
        path = packs_dir / rel
        if not path.is_file():
            raise FileNotFoundError(f"prompt include not found: {rel}")
        return path.read_text(encoding="utf-8")

    return re.sub(r"""\{%\s*include\s+["']([^"']+)["']\s*%\}""", repl, text)


def _split_sections(body: str) -> tuple[str, str]:
    matches = list(_SECTION.finditer(body))
    if not matches:
        raise ValueError("prompt pack needs ## system and ## user (or ## human) sections")
    parts: dict[str, str] = {}
    for i, match in enumerate(matches):
        key = match.group(1).lower()
        if key == "human":
            key = "user"
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        parts[key] = body[start:end].strip() + "\n"
    if "system" not in parts or "user" not in parts:
        raise ValueError("prompt pack needs both ## system and ## user sections")
    return parts["system"], parts["user"]


def parse_prompt_markdown(text: str, *, source_path: Path, packs_dir: Path) -> tuple[PromptPackMeta, str, str]:
    match = _FRONT_MATTER.match(text.strip())
    if not match:
        raise ValueError(f"{source_path.name}: missing YAML front matter between --- lines")
    meta_raw = _parse_front_matter(match.group(1))
    inputs = meta_raw.get("inputs") or []
    if not isinstance(inputs, list) or not all(isinstance(x, str) for x in inputs):
        raise ValueError(f"{source_path.name}: inputs must be a list of strings")
    meta = PromptPackMeta(
        name=str(meta_raw["name"]),
        version=str(meta_raw["version"]),
        purpose=str(meta_raw.get("purpose") or ""),
        output_model=str(meta_raw["output_model"]),
        inputs=tuple(inputs),
        source_path=source_path,
    )
    system, user = _split_sections(match.group(2))
    system = _expand_includes(system, packs_dir)
    user = _expand_includes(user, packs_dir)
    return meta, system, user


def list_pack_files(packs_dir: Path | None = None) -> list[Path]:
    root = packs_dir or PACKS_DIR
    return sorted(p for p in root.glob("*.md") if p.name.upper() != "README.MD")


def build_chat_prompt_template(system: str, user: str) -> ChatPromptTemplate:
    """LangChain chat template over the Jinja2 system/user bodies from the .md pack."""
    return ChatPromptTemplate.from_messages(
        [
            SystemMessagePromptTemplate(
                prompt=PromptTemplate.from_template(system, template_format="jinja2"),
            ),
            HumanMessagePromptTemplate(
                prompt=PromptTemplate.from_template(user, template_format="jinja2"),
            ),
        ]
    )


def format_pack_messages(
    system: str,
    user: str,
    payload: dict[str, Any],
    *,
    packs_dir: Path | None = None,
) -> list[BaseMessage]:
    """Render with our Jinja env (StrictUndefined + ``tojson_pretty``), return LangChain messages.

    ChatPromptTemplate is still the public template object for tooling; invoke uses this render so
    custom filters and includes behave the same as the previous in-code registry.
    """
    env = _jinja_env(packs_dir or PACKS_DIR)
    system_text = env.from_string(system).render(**payload).strip()
    user_text = env.from_string(user).render(**payload).strip()
    return [SystemMessage(content=system_text), HumanMessage(content=user_text)]


def resolve_output_model(name: str, registry: dict[str, type[BaseModel]]) -> type[BaseModel]:
    try:
        return registry[name]
    except KeyError as exc:
        raise KeyError(f"unknown output_model {name!r}; known: {sorted(registry)}") from exc
