# How the web table's parts fit together

The [design](web-table.md) says what the table does. This page is the agreement
between its parts, so that they can be built side by side. Change it only together
with every part it touches.

## Who owns what

| Part | Files |
|---|---|
| Server, seats, start command | `table/host.py`, `table/server.py`, `table/state.py`, `table/seats.py`, `table/codes.py`, `table/shelf.py`, `table/helper.py`, `table/teller.py`, `table/demo.py`, `table/__main__.py`, `table/web/theme.css`, `gm-join.*` |
| Players' page | `table/web/player.html`, `player.js`, `player.css`, `join.html`, `join.js` |
| Game Master page | `table/web/gm.html`, `gm.js`, `gm.css`, `table/gm_actions.py` |
| Making characters | `table/making.py`, `table/web/making.js`, `making.css` |
| Campaigns | `table/worldmaking.py`, `table/web/campaigns.js` |
| Joining | `table/joining.py`, `table/web/waiting.html`, `waiting.js`, `joining.js` |
| Companions | `table/companions.py`, `table/companion_seats.py` |
| Plans between the turns | `table/plans.py` |
| Pictures | `table/pictures.py`, `table/web/pictures.js`, `pictures.css` |
| Fights and magic | `table/rules.py`, `prompts.py`, `engine.py`, `store.py`, `combat.py` |

Tests are named `tests/test_table_<part>.py`. Those of the [list of the world](world-list.md) are named
`tests/test_world_<part>.py`: the name decides which job on GitHub runs a file. A part that needs something from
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
- `table.after_change(work)` calls `work(engine)` on the campaign's thread after every
  save, undo and drop, before anybody can act again.
- `table.when_ready(work)` calls `work(engine)` there whenever the table may begin a turn
  of its own: ready, not paused, no fight. It is asked after everything that happens on
  that thread, so the work first sees whether there is anything to do, and then uses
  `table.play`. When such a turn fails and leaves nothing behind, the works are not asked
  again before 5, then 20, then 60 seconds have passed, or until something changes: a
  `table.call`, a turn that succeeds, or the end of a pause. `table.look_if_ready()` says
  that something changed, and asks at once.
- `table.at_stop(work)` calls `work()` once when the table stops. Tell threads of your own
  to end there and return at once. Do not use `table.call`: it waits for the running turn.
- `table.trouble` says why no model answered last time, for the GM only.
- `table.status` is one of the words below.
- `table.number` is the campaign's number on the shelf.
- `table.data_dir` is a folder next to the campaign file, for the parts' own files.

**Another campaign** is another `Table`. `app.switch(number)` opens it and stops the old
one, or raises `Refused` and leaves everything as it was. A stopped table answers every
`call`, `start`, `play` and `open_stream` with `Closed`, which is a `Busy`. So:

- In a handler use `request.table` and `request.campaign`, never `app.table`: they stay
  the same for the whole request.
- `app.for_each_table(work)` calls `work(table)` now and for every campaign opened later.
  Put hooks such as `when_ready` there. When it fails, the campaign is not opened.
- `app.remove(number)` takes a campaign off the shelf. `app.shelf` lists and adds them.

**Slow model work** runs in `app.helper`, one job after the other:
`helper.start(kind, owner, work, done)` runs `work(teller, job)` and `done(result)` on its
own thread and returns the `Job`. `owner` is `(campaign, seat)`, with None for what belongs
to neither, and has one job of a kind at a time; a second one raises `Busy`. With `yields=True` a job
runs only when there is no other: any other job interrupts it, and it begins anew afterwards.
For several questions at the same time, `teller.aside()` gives lines of their own; ask through them inside
`teller.patiently(work)`, and cancel them as soon as `teller.stopped` says so.
`helper.find(kind, owner)` gives the last one, with `state`, `step` and `error`. When a turn
begins, the running model call is given up and repeated afterwards. Jobs of a campaign that
is no longer played, or of a removed seat, are dropped, and `start` raises `Closed` for such
a campaign.

A part adds its addresses with `register(app)`, called once at the start. `app.table`
is there already, and `route` takes `max_body` (bytes, 64 KB if not given):

```python
def register(app):
    app.route("POST", "/api/gm/hp", set_hp, who="gm")
```

`who` is `"seat"`, `"waiting"`, `"gm"`, `"any"` (a seat or the GM) or `"public"`. A seat waits
when `table.is_waiting(seat)` says so; the part for new players sets that function on each
table, and calls `table.end_seat` when a playing seat has to wait again. Such a seat gets 403
`{"error", "waiting": true}` on `"seat"` and `"any"` routes, and is not named on the players' pages.
Without that part no seat waits, not even one without a character. The server checks
it, and `Host`, `Origin` and the body's size, before the handler runs. The handler is
`handler(request)` with `request.table`, `request.seat` (`None` for the GM),
`request.data` (the JSON body, a dict), `request.query` (a dict of texts) and
`request.path_rest` (what follows a route that ends in `/*`). It returns a dict,
which is sent as JSON, or a `Reply(status, body, content_type, headers)`.
`raise Refused("text", status=400)` answers `{"error": "text"}`; the text must be fit
for whoever asked.

**Pages say which campaign they mean**, because people have the same numbers in all of them.
Every state names its `campaign`. Every POST sends it back in its body, and a GET may add
`campaign=` to its query. When another one is being played, the answer is 409 `{"error",
"campaign": number}` and the page loads again. A POST without it means campaign 1. The server
takes `campaign` out of the body, so name your own fields differently.

`gm_actions.py`, `pictures.py`, `combat.py`, `worldmaking.py`, `companion_seats.py`,
`joining.py` and `plans.py` are optional: the server calls their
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
| `GET /join/<code>`, `GET /join` | `join.html`, which has a button and uses nothing up. Without a code it asks for one |
| `POST /api/join` `{token}` | Sets the cookie, uses the code up. The code of the open invite needs `{token, name, request}` and answers 400 `{"error", "name": true}` without a name. A device that has a seat here gets `{}` |
| `GET /waiting` | `waiting.html`, for a seat whose character is not in the story yet. Its addresses are under [Joining](#joining) |
| `GET /` | `player.html`, always. `/api/state` answers 401 without a seat; the page then says to ask for a link. It answers 409 when this device has a seat in another campaign only; the page then keeps looking |
| `GET /api/state` | Everything the page shows, see below |
| `GET /api/log?before=ID` | 50 older lines: `{log: [...]}` |
| `POST /api/act` `{character, text, request}` | 202 `{}`. `request` is a random text; sending it again does nothing |
| `POST /api/companion/back` `{character}` | Gives a companion back. 403 when this seat does not play them |
| `GET /api/events` | Server-sent events |

`GET /api/state`:

```json
{
  "campaign": 1,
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
            "spells": "", "features": "", "notes": "", "picture": null, "effects": [],
            "companion": false}],
  "party": [{"id": 4, "name": "Bram Holt", "condition": "wounded", "player": "Avery",
             "picture": null, "effects": [], "companion": false}],
  "here": [{"id": 3, "name": "Odile Marsh", "text": "Keeps the inn.",
            "condition": "unhurt", "picture": null, "effects": []}],
  "quests": [{"name": "The missing brother", "text": "Find Perrin."}],
  "handouts": [{"title": "Map", "text": "...", "picture": null}],
  "known": ["The mill dog is called Bristle."],
  "seats": [{"name": "Avery", "online": true}],
  "scene_picture": null,
  "fight": null,
  "log": [{"id": 12, "kind": "story", "who": "GM", "text": "..."}],
  "older_pictures": {}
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
- A `story` line has a `picture` once its turn has one: `{"address", "width", "height",
  "alt"}`. It comes later than the text, with a `picture` event. `/api/log` has it as well,
  and on the GM page it also has `id` and `shown`.
- A page that still shows lines from before `log` asks for `/api/state?from=<its first line>`.
  `older_pictures` then has the pictures of those lines now, by line id. A line without one
  there has none, so a picture that was hidden goes away from old lines too.
- `picture` and `scene_picture` are an address such as `/pictures/ab12…`, or null.
- `companion` marks people of the story who travel along. Their `player` is empty while the
  storyteller plays them.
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
| `corrected` | `{turn, text, changed}` | A told story with a slip put right, and the sentences that are new. Perhaps a little after its turn |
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
`POST /api/gm/join` `{secret}` sets a cookie of its own. Both end when the server stops, not when the campaign changes. `GET /gm` is `gm.html`.

| Address | Owner |
|---|---|
| `GET /api/gm/events?secrets=0` | Server |
| `GET /api/gm/seats`, `POST /api/gm/seats` `{name, characters}` gives `{link, code}` | Server |
| `POST /api/gm/seats/link` `{seat}` gives a new `{link, code}` and ends the old session | Server |
| `POST /api/gm/seats/characters` `{seat, characters}` replaces the seat's characters; link and session stay. A character that has another seat is refused | Server |
| `POST /api/gm/seats/remove` `{seat}` | Server |
| `POST /api/gm/pause` `{paused}` | Server |
| `/api/gm/joining...`, `/api/gm/invite`, `/api/gm/newplayer`, `/api/gm/making/...` | [Joining](#joining) |
| `POST /api/gm/finish`, `/drop`, `/undo` `{lose_edits}`, `/retell` | Server |
| `GET /api/gm/state?secrets=0` and every other change to the campaign | Game Master page |
| `POST /api/gm/companions/add`, `/remove` `{character}`; removing also takes them from their seat | Companions |
| `POST /api/gm/plans/clear` forgets the secret plans; the next turn gets new ones. They are in the state under `secret.plans`, or null | Plans |
| `/api/gm/pictures...` and `/pictures/*` | Pictures |
| `GET /api/gm/campaigns` gives `{campaigns, making, made}` | Campaigns |
| `POST /api/gm/campaigns/make` `{wish, level, heroes}`, `/again`, `/forget`, `/starter`; `/play`, `/remove`, `/close` `{number}` | Campaigns |

`finish` and `retell` return at once; the story follows as events. `/retell` takes
`lose_edits` as well. A waiting story is told again by itself after 5, 20 and 60
seconds. `undo` and `retell` answer 409 `{"error": ..., "changed": ["notes"]}` when edits would be lost.
`retell` undoes the last turn and tells its story again with the same dice.

`making` is null or `{failed, error, step, number, of}` in fixed words, and `made` is null or
the public side of a new campaign: `{number, title, intro, opening, level, heroes}`. `/again`
goes on at the step that failed, `/forget` gives up, and `/close` puts away what was `made`.

## Making a campaign

`worldmaking.py` goes through `_stages`, each a job of its own in the helper, so that other
jobs get their turn in between. A stage has one or more questions. `_ask_all` asks them at
the same time, each on a line of its own (`teller.aside()`), because a teller holds one connection, and
gives up all of them when a turn begins. Stages marked with `think` get thinking and a limit.
Its first lines describe the *world*, a plain dict that every answer adds to. `fill(db, world)`
writes it into a new campaign file.

- Places are recorded with the exact name the party's location gets, and with routes. No two
  names can be mistaken for each other, and every place can be reached from the first.
- `metadata` holds the `party_level` that was chosen. The first characters get it.
- Nobody is in the party. The ready-made heroes wait in [`joining.json`](#joining).
- `demo.STARTER` is the small starter adventure in the same shape.

## Making a character

`making.py` holds the rules for new characters; the classes and their numbers stay in
`gm_actions.py`. A **form** is a plain dict, so it can be stored and sent as JSON (here
with fewer spells than a wizard has):

```json
{"name": "Nell", "race": "Elf", "background": "Sage", "class": "Wizard",
 "abilities": {"str": 8, "dex": 13, "con": 14, "int": 15, "wis": 12, "cha": 10},
 "plus_two": "int", "plus_one": "dex", "increase": [],
 "skills": ["Investigation", "Insight"], "spells": ["Fire Bolt", "Sleep"],
 "look": "Ink on every finger.", "past": "Left the academy."}
```

- `abilities` are the scores from 27 points, before `plus_two`, `plus_one` and, from
  level 4 on, `increase` (two abilities, or the same one twice). `skills` leaves out the
  two that come with the background. `spells` holds cantrips and spells together.
- `options(level)` lists what can be chosen and how much of it, with a finished form for
  every class under `suggested`.
- `check(form, level, taken)` is for people and raises `Refused`. `repair(raw, level, taken)`
  is for models and never fails. `taken` is `gm_actions.known_names(db)`: people the players
  know or met earlier, the place and its exits. Never tell a player that a hidden person has
  the same name.
- `messages(idea, level)` gives the question for a model. Its answer goes through `repair`.
- `sheet(form, level)` gives hit points, armor class and the final scores for a preview.
- `create(db, form, level, role, key)` makes the person inside the caller's transaction and
  does not commit. `key` is kept on the sheet as `join_key`.

Races, backgrounds, classes and spells are those of the free rules (SRD), so there is no
Artificer. Only spells that code can roll are offered. A race changes no numbers.

`gm_actions.check_name` is the one rule for everybody's name. `store.find_place` finds the
place that a location means, and never takes a person or a thing for it.
`create_character`, `update_character`, `create_item`, `set_character_items` and
`set_character_skills` take `commit=False`, and `store.put_public_text` never commits.

## Joining

`joining.json` in the campaign's data folder holds the open invite (hashed) and one entry for
everybody who came through it or through "New player". An entry has a seat, or none while it is
a ready-made hero, and is `draft`, `sent`, `approved`, `arriving` or `in`. It stays until its
seat is removed. Everybody but `in` waits, unless the GM gave the seat a character by hand. A
seat without an entry gets one when its only character was a companion who is gone.

- `Joining.of(campaign_file).add_entry(form)` adds a hero to any campaign, played or not.
  A hero grows to the level of the party when somebody picks them.
- `table.guests` is the waiting room (`joining.Room`) of the campaign that is played.
- Who is in the story is read from the campaign, by `join_key` on the sheet, at the start and after
  every save, undo and drop. After an undo or a dropped turn the entry is `sent`, so the
  GM decides again. After the GM removed the character it is `draft`. Somebody whose companion left the party, or who gave them back, is at
  `draft` again and waits.
- New characters have the level of the party, and never less than the campaign's `party_level`.

| Address | What it does |
|---|---|
| `GET /api/waiting` | Title, public text, the seat's own entry, and what it can pick. Nothing of the story |
| `GET /api/making/options`, `GET` and `POST /api/making/idea` `{idea}` | The form's lists; an idea as `{state: none, working, done or failed, character, error}`. Ten an hour for each seat |
| `POST /api/making/send` `{form}`, `/hero` `{id}`, `/companion` `{id}` | The guest is finished. Refused unless the entry is `draft` |
| `GET /api/gm/joining` | The waiting room and the heroes |
| `POST /api/gm/joining/letin` `{id}`, `/back` `{id, note}`, `/remove` `{id}` | Let in, send back, remove |
| `POST /api/gm/joining/everybody` `{on}` | Let in whoever is finished, from now on by itself |
| `POST /api/gm/joining/plain` | Tell the waiting arrival in one sentence, without a model |
| `POST /api/gm/invite` `{on}` | A new open invite `{link, code}`, or none |
| `POST /api/gm/newplayer` `{name}` with `{form, level}`, `{hero}` or `{person}` | A seat with a character: `{id, name, link, code}` |
| `/api/gm/making/options?level=`, `/api/gm/making/idea` `{idea, level}` | As for guests |

`making.js` is the form for all of them; its first lines say how to use it.

## Hooks between the parts

- `pictures.for_state(table)` returns `{"scene": address or None, "people":
  {id: address}, "handouts": {note id: address}}` with only what players may see.
  The server fills in the state.
- `pictures.put_in_log(table, db, lines, gm=False)` gives story lines the pictures of their
  turns: only shown ones, or with `gm` all of them. `pictures.in_story` returns them by line.
- The engine calls `store.put_telling` when it saves a turn. `table_tellings` ties the turn to
  its line in the log, its place and a random `key`. Turn and line numbers are given out
  again after an undo, a key never is, so use it for whatever belongs to one telling.
- `combat.for_state(engine)` gets an object of which only `.db` (the copy) may be used,
  and returns `{"fight": ..., "effects": {id: [words]}}`.
