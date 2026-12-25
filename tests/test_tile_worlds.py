import shutil
import tkinter as tk
from tkinter import ttk

import pytest

from sakaki_gm.campaigns import create_campaign_backup, restore_campaign_from_backup
from sakaki_gm.db import get_db, migrate
from sakaki_gm.object_graph_db import create_object
from sakaki_gm.seat_db import (
    ensure_default_session,
    get_seat_by_role,
    set_active_seat_by_role,
    set_place_knowledge,
)
from sakaki_gm.tile_world_db import (
    GM_STATUS_MISSING,
    GM_STATUS_NONE,
    PLAYER_STATUS_ATTACHED,
    attach_tile_world,
    detach_tile_world,
    get_location_tile_world,
    gm_tile_world_status_line,
    maps_root,
    player_tile_world_status_line,
    sidecar_dirname,
    tile_world_status,
)
from sakaki_gm.ui.modules.geography import SETTING_ROOT, GeographyModule


def _seed_places(db):
    create_object(db, "hub", "Hub", "settlement", "A broad room.", "settlement")
    create_object(db, "forest", "Forest", "region", "A region-sized room.", "region")
    create_object(db, "side-room", "Side Room", "chamber", "A specific room.", "point")


def _write_world(folder, extra_name="notes.txt"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "world.jsonc").write_text('{ "format": "tilewright.world/1" }\n')
    if extra_name:
        (folder / extra_name).write_text("authored source\n")
    return folder


def _open_place(module, object_id):
    module._stack = [SETTING_ROOT, object_id]
    module.search_var.set("")
    module._refresh_exits()


def _details(module):
    return module.details.get("1.0", "end-1c")


def test_schema_27_creates_location_tile_worlds(tmp_path):
    db = get_db(tmp_path / "campaign.db")
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] >= 27
        columns = {
            row["name"]
            for row in db.execute("PRAGMA table_info(location_tile_worlds)")
        }
        assert columns == {
            "object_id",
            "backend",
            "source_relpath",
            "attached_at",
        }
    finally:
        db.close()


def test_schema_27_survives_user_version_rewind(tmp_path):
    db = get_db(tmp_path / "campaign.db")
    try:
        db.execute("PRAGMA user_version = 26")
        db.commit()
        migrate(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] >= 27
        assert db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='location_tile_worlds'"
        ).fetchone()
    finally:
        db.close()


def test_attach_copies_source_tree_beside_the_bottle(tmp_path):
    bottle = tmp_path / "campaign.db"
    db = get_db(bottle)
    source = _write_world(tmp_path / "authored-hub")
    try:
        _seed_places(db)
        row = attach_tile_world(db, bottle, "hub", source)
        dest = maps_root(bottle) / sidecar_dirname("hub")
        assert row["backend"] == "tilewright"
        assert row["source_relpath"] == "campaign-maps/hub"
        assert dest.is_dir()
        assert (dest / "world.jsonc").is_file()
        assert (dest / "notes.txt").read_text() == "authored source\n"
        assert (source / "world.jsonc").is_file()
        assert tile_world_status(db, bottle, "hub") == "attached"
        assert gm_tile_world_status_line(db, bottle, "hub").startswith(
            "A tile world is attached."
        )
        assert "campaign-maps/hub" in gm_tile_world_status_line(db, bottle, "hub")
    finally:
        db.close()


def test_attach_refuses_folder_without_world_jsonc_and_keeps_previous(tmp_path):
    bottle = tmp_path / "campaign.db"
    db = get_db(bottle)
    source = _write_world(tmp_path / "authored-hub")
    bad = tmp_path / "not-a-world"
    bad.mkdir()
    (bad / "readme.txt").write_text("no marker\n")
    try:
        _seed_places(db)
        attach_tile_world(db, bottle, "hub", source)
        with pytest.raises(ValueError, match="world.jsonc"):
            attach_tile_world(db, bottle, "hub", bad)
        row = get_location_tile_world(db, "hub")
        assert row["source_relpath"] == "campaign-maps/hub"
        dest = maps_root(bottle) / "hub"
        assert (dest / "notes.txt").read_text() == "authored source\n"
        assert tile_world_status(db, bottle, "hub") == "attached"
    finally:
        db.close()


def test_detach_removes_row_and_copied_folder_but_keeps_original(tmp_path):
    bottle = tmp_path / "campaign.db"
    db = get_db(bottle)
    source = _write_world(tmp_path / "authored-hub")
    try:
        _seed_places(db)
        attach_tile_world(db, bottle, "hub", source)
        detach_tile_world(db, bottle, "hub")
        assert get_location_tile_world(db, "hub") is None
        assert not (maps_root(bottle) / "hub").exists()
        assert (source / "world.jsonc").is_file()
        assert tile_world_status(db, bottle, "hub") == "none"
        assert gm_tile_world_status_line(db, bottle, "hub") == GM_STATUS_NONE
    finally:
        db.close()


def test_missing_sidecar_reports_files_missing_without_raising(tmp_path):
    bottle = tmp_path / "campaign.db"
    db = get_db(bottle)
    source = _write_world(tmp_path / "authored-hub")
    try:
        _seed_places(db)
        attach_tile_world(db, bottle, "hub", source)
        shutil.rmtree(maps_root(bottle) / "hub")
        assert get_location_tile_world(db, "hub") is not None
        assert tile_world_status(db, bottle, "hub") == "missing"
        assert gm_tile_world_status_line(db, bottle, "hub") == GM_STATUS_MISSING
        detach_tile_world(db, bottle, "hub")
        assert get_location_tile_world(db, "hub") is None
    finally:
        db.close()


def test_colon_place_id_uses_a_safe_sidecar_folder(tmp_path):
    bottle = tmp_path / "campaign.db"
    db = get_db(bottle)
    source = _write_world(tmp_path / "authored-hall")
    try:
        create_object(db, "place:hall", "Ritual Hall", "place", geography_kind="point")
        row = attach_tile_world(db, bottle, "place:hall", source)
        assert row["source_relpath"] == "campaign-maps/place%3Ahall"
        assert (maps_root(bottle) / "place%3Ahall" / "world.jsonc").is_file()
    finally:
        db.close()


def test_backup_copies_only_the_db_and_restore_can_leave_missing_files(tmp_path):
    bottle = tmp_path / "campaign.db"
    db = get_db(bottle)
    source = _write_world(tmp_path / "authored-hub")
    try:
        _seed_places(db)
        attach_tile_world(db, bottle, "hub", source)
        backup_path = create_campaign_backup(db, bottle)
        assert backup_path.suffix == ".db"
        backup_dir = backup_path.parent
        assert list(backup_dir.glob("*-maps")) == []
        assert not (backup_dir / "campaign-maps").exists()
        shutil.rmtree(maps_root(bottle))
        restore_campaign_from_backup(db, bottle, backup_path)
        assert get_location_tile_world(db, "hub") is not None
        assert tile_world_status(db, bottle, "hub") == "missing"
        assert gm_tile_world_status_line(db, bottle, "hub") == GM_STATUS_MISSING
    finally:
        db.close()


def test_player_status_hides_path_and_reports_attachment_only(tmp_path):
    bottle = tmp_path / "campaign.db"
    db = get_db(bottle)
    source = _write_world(tmp_path / "authored-hub")
    try:
        _seed_places(db)
        assert player_tile_world_status_line(db, "hub") is None
        attach_tile_world(db, bottle, "hub", source)
        line = player_tile_world_status_line(db, "hub")
        assert line == PLAYER_STATUS_ATTACHED
        assert "campaign-maps" not in line
        assert "world.jsonc" not in line
    finally:
        db.close()


def test_geography_desk_exposes_gm_attach_and_detach(tmp_path):
    bottle = tmp_path / "campaign.db"
    db = get_db(bottle)
    source = _write_world(tmp_path / "authored-hub")
    root = tk.Tk()
    try:
        _seed_places(db)
        root.geometry("980x640")
        notebook = ttk.Notebook(root)
        notebook.pack(fill=tk.BOTH, expand=True)
        module = GeographyModule(notebook, db, db_path=bottle)
        notebook.add(module.frame, text="Geography")
        root.update()

        assert module.attach_tile_world_button.cget("text") == "Attach tile world…"
        assert module.detach_tile_world_button.cget("text") == "Detach"
        assert module.tile_world_frame.winfo_manager() != "pack"

        _open_place(module, "hub")
        root.update()
        assert module.tile_world_frame.winfo_manager() == "pack"
        assert module.tile_world_frame.winfo_ismapped()
        assert module.attach_tile_world_button.winfo_ismapped()
        assert module.detach_tile_world_button.winfo_ismapped()
        assert module.attach_tile_world_button.winfo_height() > 1
        assert module.detach_tile_world_button.winfo_height() > 1
        assert module.tile_world_status.cget("text") == GM_STATUS_NONE
        assert str(module.detach_tile_world_button.cget("state")) == "disabled"

        attach_tile_world(db, bottle, "hub", source)
        module._refresh_exits()
        root.update_idletasks()
        assert "A tile world is attached." in module.tile_world_status.cget("text")
        assert str(module.detach_tile_world_button.cget("state")) == "normal"

        shutil.rmtree(maps_root(bottle) / "hub")
        module._refresh_exits()
        assert module.tile_world_status.cget("text") == GM_STATUS_MISSING
        assert str(module.detach_tile_world_button.cget("state")) == "normal"

        module._detach_tile_world()
        root.update_idletasks()
        assert get_location_tile_world(db, "hub") is None
        assert module.tile_world_status.cget("text") == GM_STATUS_NONE
    finally:
        root.destroy()
        db.close()


def test_player_geography_hides_attach_controls_and_paths(tmp_path):
    bottle = tmp_path / "campaign.db"
    db = get_db(bottle)
    source = _write_world(tmp_path / "authored-hub")
    root = tk.Tk()
    root.withdraw()
    try:
        _seed_places(db)
        attach_tile_world(db, bottle, "hub", source)
        ensure_default_session(db)
        player = get_seat_by_role(db, "player")
        set_place_knowledge(db, player["id"], "hub", "known")
        set_active_seat_by_role(db, "player")

        notebook = ttk.Notebook(root)
        module = GeographyModule(notebook, db, db_path=bottle)
        notebook.add(module.frame, text="Geography")
        module.set_desk_audience("player")
        root.update_idletasks()

        listed = {
            module.exits.item(iid, "values")[1]
            for iid in module.exits.get_children()
        }
        assert "Hub" in listed
        assert "Forest" not in listed

        _open_place(module, "hub")
        module.set_desk_audience("player")
        root.update_idletasks()
        details = _details(module)
        assert PLAYER_STATUS_ATTACHED in details
        assert "campaign-maps" not in details
        assert "world.jsonc" not in details
        assert str(bottle) not in details
        assert module.tile_world_frame.winfo_manager() != "pack"

        _open_place(module, "forest")
        module.set_desk_audience("player")
        assert module._current_object_id() == SETTING_ROOT
    finally:
        root.destroy()
        db.close()
