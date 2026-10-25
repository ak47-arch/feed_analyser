"""User-curated People lists — a small sidecar store.

Lists are local curation owned by the capture server and are persisted as
plain JSON beside the configured artefact store (`people-lists.json`), *not*
in `artefacts.jsonl` or the derived SQLite search index. The sidecar is the
source of truth for list definitions and memberships; the canonical artefact
file is never touched by list operations.

The document is versioned::

    {"version": 1, "lists": [{"id": ..., "name": ..., "creator_ids": [...]}]}

A missing file reads as an empty version-1 store. Writes replace the file
atomically (temp file + os.replace), so a crash can never leave a partial
document. One server process owns the file; the request handlers serialise
mutations on the event loop.
"""

import json
import os
import uuid
from pathlib import Path

VERSION = 1
MAX_NAME_LEN = 60
STORE_NAME = "people-lists.json"


class ListError(Exception):
    """Domain error for list operations; carries the HTTP status to serve."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def invalid_name() -> ListError:
    return ListError(f"list name must be 1–{MAX_NAME_LEN} characters", 400)


def duplicate_name(name: str) -> ListError:
    return ListError(f"a list named {name!r} already exists", 409)


def unknown_list(list_id: str) -> ListError:
    return ListError(f"unknown list id {list_id!r}", 404)


def store_path(data_file: Path) -> Path:
    """The sidecar lives in the same directory as the configured artefact file."""
    return Path(data_file).parent / STORE_NAME


def _empty() -> dict:
    return {"version": VERSION, "lists": []}


def load(path: Path) -> dict:
    """Read the store; a missing/corrupt file behaves as an empty collection."""
    if not path.exists():
        return _empty()
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty()
    if not isinstance(doc, dict) or not isinstance(doc.get("lists"), list):
        return _empty()
    lists = []
    for item in doc["lists"]:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        if not isinstance(item.get("name"), str):
            continue
        member_ids = item.get("creator_ids")
        lists.append(
            {
                "id": str(item["id"]),
                "name": item["name"],
                "creator_ids": [str(m) for m in member_ids if str(m)]
                if isinstance(member_ids, list)
                else [],
            }
        )
    return {"version": VERSION, "lists": lists}


def _save(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _find(doc: dict, list_id: str) -> dict:
    for entry in doc["lists"]:
        if entry["id"] == list_id:
            return entry
    raise unknown_list(list_id)


def _name_taken(doc: dict, name: str, exclude_id: str | None = None) -> bool:
    folded = name.casefold()
    return any(
        entry["id"] != exclude_id and entry["name"].casefold() == folded
        for entry in doc["lists"]
    )


def _normalize_name(raw) -> str:
    name = "" if raw is None else str(raw).strip()
    if not name or len(name) > MAX_NAME_LEN:
        raise invalid_name()
    return name


def get(path: Path, list_id: str) -> dict:
    """Return one list, or raise ListError(404) when it does not exist."""
    return _find(load(path), list_id)


def create(path: Path, raw_name) -> dict:
    """Create an empty list; names are trimmed and unique case-insensitively."""
    name = _normalize_name(raw_name)
    doc = load(path)
    if _name_taken(doc, name):
        raise duplicate_name(name)
    entry = {"id": uuid.uuid4().hex, "name": name, "creator_ids": []}
    doc["lists"].append(entry)
    _save(path, doc)
    return entry


def rename(path: Path, list_id: str, raw_name) -> dict:
    """Rename a list; its ID and memberships are preserved."""
    name = _normalize_name(raw_name)
    doc = load(path)
    entry = _find(doc, list_id)
    if _name_taken(doc, name, exclude_id=list_id):
        raise duplicate_name(name)
    entry["name"] = name
    _save(path, doc)
    return entry


def delete(path: Path, list_id: str) -> None:
    """Delete one list and only its membership records."""
    doc = load(path)
    _find(doc, list_id)
    doc["lists"] = [entry for entry in doc["lists"] if entry["id"] != list_id]
    _save(path, doc)


def set_member(path: Path, list_id: str, creator_id, member) -> dict:
    """Idempotently add/remove one creator in one list; other lists untouched."""
    doc = load(path)
    entry = _find(doc, list_id)
    cid = "" if creator_id is None else str(creator_id)
    if not cid:
        raise ListError("creator_id is required", 400)
    ids = entry["creator_ids"]
    if member and cid not in ids:
        ids.append(cid)
    elif not member and cid in ids:
        ids.remove(cid)
    _save(path, doc)
    return entry
