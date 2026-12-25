# How the web table's parts fit together

The [design](web-table.md) says what the table does. This page is the agreement
between its parts, so that they can be built side by side. Change it only together
with every part it touches.

## Who owns what

| Part | Files |
|---|---|
| Server, seats, start command | `table/host.py`, `table/server.py`, `table/state.py`, `table/seats.py`, `table/demo.py`, `table/__main__.py`, `table/web/theme.css`, `gm-join.*` |
| Players' page | `table/web/player.html`, `player.js`, `player.css`, `join.html` |
| Game Master page | `table/web/gm.html`, `gm.js`, `gm.css`, `table/gm_actions.py` |
| Pictures | `table/pictures.py`, `table/web/pictures.js`, `pictures.css` |
| Fights and magic | `table/rules.py`, `prompts.py`, `engine.py`, `store.py`, `combat.py` |

Tests are named `tests/test_table_<part>.py`. A part that needs something from
another part's file asks for it instead of editing there.

## Threads

One thread owns the campaign's database and the `TurnEngine`. Everything else goes
through `Table` in `host.py`:

- `table.call(work)` runs `work(engine)` on that thread and returns its result or
  raises its error. It waits while a turn is being played, up to minutes.
- `table.read(work)` runs `work(db)` at once on a copy in memory, also while a turn is
  being played. Use it for everything that only looks; changes to it are lost. The
  `for_state` hooks use it.
- `table.start(work)` does the same without waiting for the result.
- `table.play(turn)` plays a turn that no player typed, `turn(engine)`, with the usual
  status, events and retries. It returns at once and refuses while a turn is played.
- `table.publish(kind, data, to="all")` sends an event. `to` is `"all"`, `"gm"` or a
  seat's number. Safe from every thread. **Whatever goes to `"all"` is public.**
- `table.watch(watcher)` calls `watcher(kind, data, to)` for every event. It must
  return at once.
- `table.at_stop(work)` calls `work()` once when the table stops. Tell threads of your own
  to end there and return at once. Do not use `table.call`: it waits for the running turn.
- `table.trouble` says why no model answered last time, for the GM only.
- `table.status` is one of the words below.
- `table.data_dir` is a folder next to the campaign file, for the parts' own files.

A part adds its addresses with `register(app)`, called once at the start. `app.table`
is there already, and `route` takes `max_body` (bytes, 64 KB if not given):

```python
def register(app):
    app.route("POST", "/api/gm/hp", set_hp, who="gm")
```

`who` is `"seat"`, `"gm"`, `"any"` (either of them) or `"public"`. The server checks
it, and `Host`, `Origin` and the body's size, before the handler runs. The handler is
`handler(request)` with `request.table`, `request.seat` (`None` for the GM),
`request.data` (the JSON body, a dict), `request.query` (a dict of texts) and
`request.path_rest` (what follows a route that ends in `/*`). It returns a dict,
which is sent as JSON, or a `Reply(status, body, content_type, headers)`.
`raise Refused("text", status=400)` answers `{"error": "text"}`; the text must be fit
for whoever asked.

`gm_actions.py`, `pictures.py` and `combat.py` are optional: the server calls their
`register` when the file exists. Pages are served from `table/web/` as
`/static/<name>` (`.html`, `.js`, `.css` or `.svg`; small letters), without a build
step and without outside fonts or scripts. The
page's security policy allows no inline scripts or styles.

## Status

| Status | Meaning | Players may act |
|---|---|---|
| `ready` | Waiting for somebody to act | yes |
| `thinking` | The referee decides | no |
| `telling` | The story is being told | no |
| `waiting` | No model could tell the story; the dice are kept | no |
| `paused` | The GM paused the table | no |

## Players' addresses

| Address | What it does |
|---|---|
| `GET /join/<token>` | `join.html`, which has a button and uses nothing up |
| `POST /api/join` `{token}` | Sets the cookie, uses the link up |
| `GET /` | `player.html`, always. `/api/state` answers 401 without a seat; the page then says to ask for a link |
| `GET /api/state` | Everything the page shows, see below |
| `GET /api/log?before=ID` | 50 older lines: `{log: [...]}` |
| `POST /api/act` `{character, text, request}` | 202 `{}`. `request` is a random text; sending it again does nothing |
| `GET /api/events` | Server-sent events |

`GET /api/state`:

```json
{
  "seat": {"id": 2, "name": "Zoey"},
  "status": "ready",
  "acting": "",
  "seq": 41,
  "live": null,
  "location": "The Wick and Barrel inn",
  "exits": ["The old mill"],
  "place_text": "What the players know about this place",
  "mine": [{"id": 1, "name": "Tess Alder", "class": "Rogue", "level": 2, "race": "",
            "hp": 15, "hp_max": 15, "ac": 14, "condition": "unhurt",
            "abilities": {"str": 10}, "skills": ["Stealth"], "items": ["Dagger"],
            "spells": "", "features": "", "notes": "", "picture": null, "effects": []}],
  "party": [{"id": 4, "name": "Bram Holt", "condition": "wounded", "player": "Avery",
             "picture": null, "effects": []}],
  "here": [{"id": 3, "name": "Odile Marsh", "text": "Keeps the inn.",
            "condition": "unhurt", "picture": null, "effects": []}],
  "quests": [{"name": "The missing brother", "text": "Find Perrin."}],
  "handouts": [{"title": "Map", "text": "...", "picture": null}],
  "known": ["The mill dog is called Bristle."],
  "seats": [{"name": "Avery", "online": true}],
  "scene_picture": null,
  "fight": null,
  "log": [{"id": 12, "kind": "story", "who": "GM", "text": "..."}]
}
```

- `log` holds the last 50 lines, oldest first. `kind` is `action`, `dice`, `story` or
  `whisper` (to this seat only).
- `live` is the turn that is being played or waits for its story, which is not in the
  log yet: `{"who", "text", "dice": [lines], "story": "so far"}`.
- `seq` is the number of the last event this state includes. Open the events first and
  ignore every event whose `id` is not greater, so that nothing is lost or shown twice.
- `paused` is also true during a turn, when the table will pause after it.
- `acting` is the character whose turn is being played, while that lasts.
- `picture` and `scene_picture` are an address such as `/pictures/ab12…`, or null.
- `effects` is a list of short words such as `poisoned`.
- `fight` is null, or `{"round": 2, "order": [{"id": 1, "name": "Tess Alder",
  "now": true}]}` with only people the players can see.

## Events

Each event is `id: <number>`, `event: <kind>` and JSON in `data:`. After a lost connection the page
loads `/api/state` again; nothing is replayed.

| Kind | Data | Meaning |
|---|---|---|
| `status` | `{status, acting}` | The status changed |
| `action` | `{who, text}` | Somebody acted |
| `dice` | `{turn, lines}` | Dice of a turn. The same turn may send them again |
| `story` | `{text}` | The next piece of the story |
| `withdrawn` | `{}` | Remove the unfinished story |
| `told` | `{turn, text}` | The whole story, replacing the pieces |
| `changed` | `{}` | Load `/api/state` again, for example after a turn was saved |
| `refused` | `{text}` | To one seat: why their action did not start |
| `whisper` | `{text}` | To one seat |
| `picture` | `{}` | A picture is new: load the state again |

The GM page also gets `gm` (`{turn, verdict, outcome}`, full of secrets), `trouble`
(`{text}`, why no model answered) and `seat` (somebody came or went). `gm` and
`trouble` are only sent to a stream opened with `?secrets=1`.

## The Game Master's addresses

The server prints one secret link at the start, or writes it into the private file that
`--links-file` names: `GET /gm/<secret>` shows a button, and
`POST /api/gm/join` `{secret}` sets a cookie of its own. Both end when the server stops. `GET /gm` is `gm.html`.

| Address | Owner |
|---|---|
| `GET /api/gm/events?secrets=0` | Server |
| `GET /api/gm/seats`, `POST /api/gm/seats` `{name, characters}` gives `{link}` | Server |
| `POST /api/gm/seats/link` `{seat}` gives a new `{link}` and ends the old session | Server |
| `POST /api/gm/seats/characters` `{seat, characters}` replaces the seat's characters; link and session stay | Server |
| `POST /api/gm/seats/remove` `{seat}` | Server |
| `POST /api/gm/pause` `{paused}` | Server |
| `POST /api/gm/finish`, `/drop`, `/undo` `{lose_edits}`, `/retell` | Server |
| `GET /api/gm/state?secrets=0` and every other change to the campaign | Game Master page |
| `/api/gm/pictures...` and `/pictures/*` | Pictures |

`finish` and `retell` return at once; the story follows as events. `/retell` takes
`lose_edits` as well. A waiting story is told again by itself after 5, 20 and 60
seconds. `undo` and `retell` answer 409 `{"error": ..., "changed": ["notes"]}` when edits would be lost.
`retell` undoes the last turn and tells its story again with the same dice.

## Hooks between the parts

- `pictures.for_state(table)` returns `{"scene": address or None, "people":
  {id: address}, "handouts": {note id: address}}` with only what players may see.
  The server fills in the state.
- `combat.for_state(engine)` gets an object of which only `.db` (the copy) may be used,
  and returns `{"fight": ..., "effects": {id: [words]}}`.
