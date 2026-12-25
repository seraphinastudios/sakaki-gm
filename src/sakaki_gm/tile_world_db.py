"""Attach an authored Tilewright source tree beside a campaign bottle.

The bottle stores a pointer. Chunk grids, prototypes, and art stay in the
copied sidecar folder. This module does not validate, compile, or draw a world.
"""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BACKEND_TILEWRIGHT = "tilewright"
WORLD_MARKER = "world.jsonc"

STATUS_NONE = "none"
STATUS_ATTACHED = "attached"
STATUS_MISSING = "missing"

GM_STATUS_NONE = "No tile world attached"
GM_STATUS_ATTACHED = "A tile world is attached."
GM_STATUS_MISSING = "Tile world files missing"
PLAYER_STATUS_ATTACHED = "A tile world is attached."

_UNSAFE_PATH_CHARS = set('<>:"/\\|?*')


def campaign_db_path(db, db_path=None) -> Path:
    """Return the on-disk path of the open campaign bottle."""
    if db_path:
        return Path(db_path).resolve()
    row = db.execute("PRAGMA database_list").fetchone()
    file_path = row["file"] if isinstance(row, sqlite3.Row) else row[2]
    if not file_path:
        raise ValueError("Campaign file path is unknown.")
    return Path(file_path).resolve()


def sidecar_dirname(object_id: str) -> str:
    """Return a single path segment for this place's copied source tree."""
    raw = str(object_id or "").strip()
    if not raw or raw in {".", ".."}:
        raise ValueError("Place id cannot be used as a sidecar folder name.")
    encoded = []
    for char in raw:
        code = ord(char)
        safe = char.isalnum() or char in "-_."
        if safe and char not in _UNSAFE_PATH_CHARS and code >= 32:
            encoded.append(char)
        else:
            encoded.append(f"%{code:02X}")
    name = "".join(encoded)
    if not name or name in {".", ".."}:
        raise ValueError("Place id cannot be used as a sidecar folder name.")
    return name


def maps_root(db_path) -> Path:
    bottle = Path(db_path).resolve()
    return bottle.parent / f"{bottle.stem}-maps"


def default_source_relpath(db_path, object_id: str) -> str:
    bottle = Path(db_path).resolve()
    return f"{bottle.stem}-maps/{sidecar_dirname(object_id)}"


def resolve_sidecar_folder(db_path, source_relpath: str) -> Path | None:
    """Resolve a stored relative path if it stays beside the bottle."""
    bottle = Path(db_path).resolve()
    rel = str(source_relpath or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/") or ":" in Path(rel).parts[0]:
        return None
    candidate = (bottle.parent / rel).resolve()
    try:
        candidate.relative_to(bottle.parent.resolve())
    except ValueError:
        return None
    maps = maps_root(bottle).resolve()
    try:
        candidate.relative_to(maps)
    except ValueError:
        return None
    return candidate


def get_location_tile_world(db, object_id: str):
    row = db.execute(
        """
        SELECT object_id, backend, source_relpath, attached_at
        FROM location_tile_worlds
        WHERE object_id=?
        """,
        (object_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def tile_world_status(db, db_path, object_id: str) -> str:
    row = get_location_tile_world(db, object_id)
    if row is None:
        return STATUS_NONE
    folder = resolve_sidecar_folder(db_path, row["source_relpath"])
    if folder is None or not (folder / WORLD_MARKER).is_file():
        return STATUS_MISSING
    return STATUS_ATTACHED


def gm_tile_world_status_line(db, db_path, object_id: str) -> str:
    status = tile_world_status(db, db_path, object_id)
    if status == STATUS_NONE:
        return GM_STATUS_NONE
    if status == STATUS_MISSING:
        return GM_STATUS_MISSING
    row = get_location_tile_world(db, object_id)
    relpath = row["source_relpath"] if row else ""
    if relpath:
        return f"{GM_STATUS_ATTACHED} {relpath}"
    return GM_STATUS_ATTACHED


def player_tile_world_status_line(db, object_id: str) -> str | None:
    """Player seats learn only whether a known place has a tile world attached."""
    if get_location_tile_world(db, object_id) is None:
        return None
    return PLAYER_STATUS_ATTACHED


def _require_place(db, object_id: str) -> None:
    row = db.execute(
        "SELECT object_id FROM objects WHERE object_id=?", (object_id,)
    ).fetchone()
    if row is None:
        raise ValueError("That place is no longer in the graph.")


def _validate_source_folder(source_folder) -> Path:
    source = Path(source_folder).expanduser().resolve()
    if not source.is_dir():
        raise ValueError("Choose a folder that contains world.jsonc.")
    if not (source / WORLD_MARKER).is_file():
        raise ValueError("The folder must contain world.jsonc.")
    return source


def _copy_source_tree(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.with_name(dest.name + ".attaching")
    backup = dest.with_name(dest.name + ".replacing")
    if staging.exists():
        shutil.rmtree(staging)
    if backup.exists():
        shutil.rmtree(backup)
    try:
        shutil.copytree(source, staging)
        if dest.exists():
            dest.rename(backup)
        staging.rename(dest)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if backup.exists() and not dest.exists():
            backup.rename(dest)
        raise
    if backup.exists():
        shutil.rmtree(backup)


def attach_tile_world(db, db_path, object_id: str, source_folder) -> dict:
    """Copy an authored Tilewright folder beside the bottle and store a pointer."""
    _require_place(db, object_id)
    bottle = campaign_db_path(db, db_path)
    source = _validate_source_folder(source_folder)
    dest = (maps_root(bottle) / sidecar_dirname(object_id)).resolve()
    if source == dest:
        raise ValueError("Choose the original authored folder, not the copied sidecar.")
    try:
        dest.relative_to(source)
    except ValueError:
        pass
    else:
        raise ValueError("Cannot attach a folder that contains the sidecar destination.")
    try:
        source.relative_to(dest)
    except ValueError:
        pass
    else:
        raise ValueError("Cannot attach a folder inside the sidecar destination.")

    previous = get_location_tile_world(db, object_id)
    previous_folder = None
    if previous is not None:
        previous_folder = resolve_sidecar_folder(bottle, previous["source_relpath"])

    _copy_source_tree(source, dest)
    relpath = default_source_relpath(bottle, object_id)
    attached_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    try:
        db.execute(
            """
            INSERT INTO location_tile_worlds (
                object_id, backend, source_relpath, attached_at
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(object_id) DO UPDATE SET
                backend=excluded.backend,
                source_relpath=excluded.source_relpath,
                attached_at=excluded.attached_at
            """,
            (object_id, BACKEND_TILEWRIGHT, relpath, attached_at),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    if (
        previous_folder is not None
        and previous_folder != dest
        and previous_folder.exists()
    ):
        shutil.rmtree(previous_folder, ignore_errors=True)
    return get_location_tile_world(db, object_id)


def detach_tile_world(db, db_path, object_id: str) -> None:
    """Remove the bottle pointer and delete the copied sidecar folder."""
    bottle = campaign_db_path(db, db_path)
    row = get_location_tile_world(db, object_id)
    db.execute(
        "DELETE FROM location_tile_worlds WHERE object_id=?", (object_id,)
    )
    db.commit()
    if row is None:
        return
    folder = resolve_sidecar_folder(bottle, row["source_relpath"])
    if folder is not None and folder.exists():
        shutil.rmtree(folder)
