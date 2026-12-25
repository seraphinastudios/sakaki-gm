"""MUD-style campaign setting and room navigator."""
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from sakaki_gm.object_graph_db import (
    get_encounter_tables,
    get_geography_objects,
    get_navigation_exits,
)
from sakaki_gm.tile_world_db import (
    attach_tile_world,
    campaign_db_path,
    detach_tile_world,
    get_location_tile_world,
    gm_tile_world_status_line,
    player_tile_world_status_line,
)


SETTING_ROOT = "__campaign_setting__"
GEOGRAPHY_FILTERS = (
    "Regions and settlements",
    "Region",
    "Settlement",
    "Area",
    "Point",
    "All geographic kinds",
)


class GeographyModule:
    def __init__(self, notebook, db, db_path=None):
        self.db = db
        self.db_path = db_path
        self.frame = ttk.Frame(notebook)
        self._stack = [SETTING_ROOT]
        self._rows = []
        self._loading = False

        header = ttk.Frame(self.frame)
        header.pack(fill=tk.X, padx=12, pady=(12, 4))
        self.title = ttk.Label(header, font=("Georgia", 14, "bold"))
        self.title.pack(side=tk.LEFT)
        self.back_button = ttk.Button(
            header, text="Back", command=self.go_back
        )
        self.back_button.pack(side=tk.RIGHT)

        filters = ttk.Frame(self.frame)
        filters.pack(fill=tk.X, padx=12, pady=(4, 8))
        ttk.Label(filters, text="Show").pack(side=tk.LEFT)
        self.kind_filter = ttk.Combobox(
            filters,
            state="readonly",
            values=GEOGRAPHY_FILTERS,
            width=25,
        )
        self.kind_filter.current(0)
        self.kind_filter.pack(side=tk.LEFT, padx=(6, 12))
        self.kind_filter.bind("<<ComboboxSelected>>", self._refresh_exits)
        ttk.Label(filters, text="Search objects").pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        self.search = ttk.Entry(filters, textvariable=self.search_var)
        self.search.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        self.search_var.trace_add("write", self._refresh_exits)

        body = ttk.Panedwindow(self.frame, orient=tk.HORIZONTAL)
        body.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 12))
        exit_frame = ttk.Frame(body)
        details_frame = ttk.Frame(body)
        body.add(exit_frame, weight=1)
        body.add(details_frame, weight=2)

        ttk.Label(exit_frame, text="Related objects").pack(anchor="w", pady=(0, 4))
        list_frame = ttk.Frame(exit_frame)
        list_frame.pack(fill=tk.BOTH, expand=True)
        self.exits = ttk.Treeview(
            list_frame,
            columns=("relation", "destination", "kind"),
            show="headings",
            selectmode="browse",
        )
        self.exits.heading("relation", text="Exit")
        self.exits.heading("destination", text="Destination")
        self.exits.heading("kind", text="Kind")
        self.exits.column("relation", width=120, stretch=False)
        self.exits.column("destination", width=220)
        self.exits.column("kind", width=100, stretch=False)
        scrollbar = ttk.Scrollbar(
            list_frame, orient=tk.VERTICAL, command=self.exits.yview
        )
        self.exits.configure(yscrollcommand=scrollbar.set)
        self.exits.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.exits.bind("<Double-1>", self._open_selected)
        ttk.Button(
            exit_frame,
            text="Open selected",
            command=self._open_selected,
        ).pack(anchor="w", pady=(6, 0))

        ttk.Label(details_frame, text="Current object").pack(anchor="w", pady=(0, 4))

        self.tile_world_frame = ttk.Frame(details_frame)
        self.tile_world_status = ttk.Label(self.tile_world_frame, wraplength=420)
        self.tile_world_status.pack(anchor="w", pady=(8, 4))
        tile_buttons = ttk.Frame(self.tile_world_frame)
        tile_buttons.pack(anchor="w")
        self.attach_tile_world_button = ttk.Button(
            tile_buttons,
            text="Attach tile world…",
            command=self._attach_tile_world,
        )
        self.attach_tile_world_button.pack(side=tk.LEFT)
        self.detach_tile_world_button = ttk.Button(
            tile_buttons,
            text="Detach",
            command=self._detach_tile_world,
        )
        self.detach_tile_world_button.pack(side=tk.LEFT, padx=(6, 0))

        self.details = tk.Text(
            details_frame, wrap=tk.WORD, font=("Georgia", 11), state=tk.DISABLED
        )
        # Pack the tile-world controls before the expanding details pane so
        # the buttons keep a visible cavity at the bottom of the column.
        self.tile_world_frame.pack(side=tk.BOTTOM, fill=tk.X, pady=(4, 0))
        self.details.pack(fill=tk.BOTH, expand=True)

        self._desk_mode = "gm"
        self._refresh_exits()

    def set_db(self, db, db_path=None):
        self.db = db
        if db_path is not None:
            self.db_path = db_path
        self._stack = [SETTING_ROOT]
        self._refresh_exits()

    def set_desk_audience(self, mode: str):
        from sakaki_gm.ui.desk_audience import normalize_desk_mode

        self._desk_mode = normalize_desk_mode(mode)
        # If the player is viewing an unknown place, snap back to setting root.
        if self._desk_mode == "player" and self._current_object_id() != SETTING_ROOT:
            from sakaki_gm.seat_db import (
                ensure_default_session,
                get_active_seat,
                place_ids_known_to_seat,
            )

            ensure_default_session(self.db)
            seat = get_active_seat(self.db)
            known = place_ids_known_to_seat(self.db, seat["id"]) if seat else set()
            if self._current_object_id() not in known:
                self._stack = [SETTING_ROOT]
        self._refresh_exits()

    def _current_object_id(self):
        return self._stack[-1]

    def _refresh_exits(self, *_args):
        current = self._current_object_id()
        is_root = current == SETTING_ROOT
        self._loading = True
        self.exits.delete(*self.exits.get_children())
        self._rows = []
        self.kind_filter.configure(state="readonly" if is_root else "disabled")
        self.title.configure(
            text="Campaign Setting" if is_root else self._node_name(current)
        )
        self.back_button.configure(state="disabled" if is_root else "normal")

        query = self.search_var.get().strip().casefold()
        if is_root:
            self._show_setting_details()
            self._sync_tile_world_controls()
            nodes = get_geography_objects(self.db, self.kind_filter.get())
            nodes = self._filter_places(nodes)
            rows = [
                {
                    "relation": "setting",
                    "target": node,
                    "link": {},
                }
                for node in nodes
            ]
        else:
            self._show_node_details(current)
            self._sync_tile_world_controls()
            rows = get_navigation_exits(self.db, current)
            rows = [
                item
                for item in rows
                if self._place_visible(item["target"].get("object_id"))
            ]

        for item in rows:
            target = item["target"]
            searchable = " ".join(
                (
                    item["relation"],
                    target["name"],
                    target["object_type"],
                    target["geography_kind"],
                    target["description"],
                    item["link"].get("direction", ""),
                    item["link"].get("notes", ""),
                )
            ).casefold()
            if query and query not in searchable:
                continue
            self._rows.append(item)
            label = self._exit_label(item)
            self.exits.insert(
                "",
                tk.END,
                iid=str(len(self._rows) - 1),
                values=(label, target["name"], target["geography_kind"]),
            )
        self._loading = False

    def _filter_places(self, nodes):
        from sakaki_gm.seat_db import (
            ensure_default_session,
            filter_places_for_seat,
            get_active_seat,
        )
        from sakaki_gm.ui.desk_audience import shared_is_stripped

        if not shared_is_stripped(getattr(self, "_desk_mode", "gm")):
            return nodes
        ensure_default_session(self.db)
        return filter_places_for_seat(self.db, nodes, get_active_seat(self.db))

    def _place_visible(self, object_id: str) -> bool:
        from sakaki_gm.seat_db import (
            ensure_default_session,
            get_active_seat,
            place_ids_known_to_seat,
            seat_is_gm,
        )
        from sakaki_gm.ui.desk_audience import shared_is_stripped

        if not shared_is_stripped(getattr(self, "_desk_mode", "gm")):
            return True
        ensure_default_session(self.db)
        seat = get_active_seat(self.db)
        if seat_is_gm(seat):
            return True
        if seat is None:
            return False
        return object_id in place_ids_known_to_seat(self.db, seat["id"])

    def _node_name(self, object_id):
        row = self.db.execute(
            "SELECT name FROM objects WHERE object_id=?", (object_id,)
        ).fetchone()
        return row["name"] if row else object_id

    def _exit_label(self, item):
        if item.get("inference") == "inverse_contains":
            return "exit (inferred from containment)"
        if item["relation"] != "route":
            return item["relation"]
        link = item["link"]
        label = "route"
        if link["direction"]:
            label += f" (recorded: {link['direction']})"
        costs = []
        if link["distance_min_miles"] is not None:
            distance = link["distance_min_miles"]
            if link["distance_max_miles"] not in (None, distance):
                distance = (
                    f"{distance:g}–{link['distance_max_miles']:g} mi"
                )
            else:
                distance = f"{distance:g} mi"
            costs.append(distance)
        if link["day_minutes"] is not None:
            costs.append(f"{link['day_minutes']} min day")
        if link["night_minutes"] is not None:
            costs.append(f"{link['night_minutes']} min night")
        if costs:
            label += " (" + ", ".join(costs) + ")"
        return label

    def _write_details(self, text):
        self.details.configure(state=tk.NORMAL)
        self.details.delete("1.0", tk.END)
        self.details.insert("1.0", text)
        self.details.configure(state=tk.DISABLED)

    def _show_setting_details(self):
        from sakaki_gm.ui.desk_audience import shared_is_stripped

        if shared_is_stripped(getattr(self, "_desk_mode", "gm")):
            self._write_details(
                "Places you know — visited or mentioned in play.\n\n"
                "Unknown regions stay hidden until your character learns of them."
            )
            return
        self._write_details(
            "Geography is a query view over objects classified by geographic "
            "kind.\n\n"
            "Its results may have any other relationships in the object graph. "
            "Choose a geographic kind and search to narrow the objects."
        )

    def _show_node_details(self, object_id):
        node = self.db.execute(
            "SELECT * FROM objects WHERE object_id=?", (object_id,)
        ).fetchone()
        if node is None:
            self._write_details("This object is no longer in the graph.")
            return
        lines = [
            node["name"],
            f"Object type: {node['object_type'] or 'unspecified'}",
            f"Geography kind: {node['geography_kind'] or 'not classified'}",
        ]
        if node["description"]:
            lines.extend(("", node["description"]))
        if node["coordinate_x"] is not None or node["coordinate_y"] is not None:
            lines.extend(
                (
                    "",
                    "Coordinates: "
                    f"{node['coordinate_x'] if node['coordinate_x'] is not None else '?'}"
                    ", "
                    f"{node['coordinate_y'] if node['coordinate_y'] is not None else '?'}",
                )
            )
            if node["coordinate_precision"]:
                lines.append(f"Precision: {node['coordinate_precision']}")
            if node["coordinate_basis"]:
                lines.append(f"Basis: {node['coordinate_basis']}")
        from sakaki_gm.ui.desk_audience import shared_is_stripped

        if not shared_is_stripped(getattr(self, "_desk_mode", "gm")):
            tables = get_encounter_tables(self.db, object_id)
            if tables:
                lines.extend(("", "Encounter tables:"))
                lines.extend(
                    f"  {table['name']} ({table['roll_die']})" for table in tables
                )
        if shared_is_stripped(getattr(self, "_desk_mode", "gm")):
            player_line = player_tile_world_status_line(self.db, object_id)
            if player_line:
                lines.extend(("", player_line))
        self._write_details("\n".join(lines))

    def _bottle_path(self):
        return campaign_db_path(self.db, self.db_path)

    def _gm_tile_world_line(self, object_id):
        try:
            return gm_tile_world_status_line(self.db, self._bottle_path(), object_id)
        except (OSError, ValueError):
            return "No tile world attached"

    def _sync_tile_world_controls(self):
        from sakaki_gm.ui.desk_audience import shared_is_stripped

        current = self._current_object_id()
        show_gm = (
            not shared_is_stripped(getattr(self, "_desk_mode", "gm"))
            and current != SETTING_ROOT
        )
        if show_gm:
            if self.tile_world_frame.winfo_manager() != "pack":
                self.tile_world_frame.pack(
                    side=tk.BOTTOM,
                    fill=tk.X,
                    pady=(4, 0),
                    before=self.details,
                )
            self.tile_world_status.configure(text=self._gm_tile_world_line(current))
            attached = get_location_tile_world(self.db, current) is not None
            self.attach_tile_world_button.configure(state="normal")
            self.detach_tile_world_button.configure(
                state="normal" if attached else "disabled"
            )
        elif self.tile_world_frame.winfo_manager() == "pack":
            self.tile_world_frame.pack_forget()

    def _attach_tile_world(self):
        from sakaki_gm.ui.desk_audience import shared_is_stripped

        if shared_is_stripped(getattr(self, "_desk_mode", "gm")):
            return
        object_id = self._current_object_id()
        if object_id == SETTING_ROOT:
            return
        chosen = filedialog.askdirectory(
            title="Attach tile world",
            parent=self.frame,
        )
        if not chosen:
            return
        try:
            attach_tile_world(self.db, self._bottle_path(), object_id, chosen)
        except Exception as exc:
            messagebox.showerror("Attach tile world", str(exc), parent=self.frame)
            return
        self._refresh_exits()

    def _detach_tile_world(self):
        from sakaki_gm.ui.desk_audience import shared_is_stripped

        if shared_is_stripped(getattr(self, "_desk_mode", "gm")):
            return
        object_id = self._current_object_id()
        if object_id == SETTING_ROOT:
            return
        try:
            detach_tile_world(self.db, self._bottle_path(), object_id)
        except Exception as exc:
            messagebox.showerror("Detach tile world", str(exc), parent=self.frame)
            return
        self._refresh_exits()

    def _open_selected(self, _event=None):
        selected = self.exits.selection()
        if not selected:
            return
        row_index = int(selected[0])
        target_id = self._rows[row_index]["target"]["object_id"]
        self._stack.append(target_id)
        self.search_var.set("")
        self._refresh_exits()

    def go_back(self):
        if len(self._stack) <= 1:
            return
        self._stack.pop()
        self.search_var.set("")
        self._refresh_exits()
