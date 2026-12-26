# Sakaki GM

Sakaki GM is a local Game Master desk. Each campaign is its own SQLite file, one bottle per campaign. The model that answers player actions is chosen in Settings.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE). Third-party components remain subject to their respective licenses.

## Layout

Application code lives under `src/sakaki_gm/`. Install the package into a virtualenv (`pip install -e ".[dev]"`), then run `python -m sakaki_gm` (or use the start scripts below).

## Linux

```bash
./start-sakaki-gm.sh
```

Default launch is a **single table** on this machine (multiuser seats). Table
authority stays in that process — there is no separate service. The lobby can
also **start a local table service** (spawns headless `--server`, then this desk
logs in as a client) or **login** to an already-running service.

For a **headless** campaign table server (no lobby or desk UI):

```bash
./start-sakaki-gm-server.sh
# same as: ./start-sakaki-gm.sh --server
# optional: --campaign PATH|id|name --port 8765 --bind 0.0.0.0 --secret … -v
```

By default the table starts **unbound**; a GM client login can supply the
campaign (`join` with `role=gm` and campaign metadata, or `POST /campaign`).
`--campaign` pins a bottle at process start when you want that. Server logs
(peer join/leave, campaign bind, occupancy, errors) go to stderr.

The scripts create `.venv` and install the package. Desk launch needs Tk; headless `--server` does not. If desk startup stops early on Debian:

```bash
sudo apt install python3-venv python3-tk
```

`sakaki-gm.desktop` starts the default (single-table) script without a terminal.

## Windows

Double-click `start-sakaki-gm.bat` for the desk lobby. Python 3 must be on `PATH` as `py` or `python`. The batch file creates `.venv` next to itself, installs the package, then starts Python in its own console (same idea as `exec` on Unix) so Ctrl+C does not ask to terminate a batch job.

Headless table server:

```bat
start-sakaki-gm-server.bat
```

That wrapper forwards `--server` (`python -m sakaki_gm --server`) and skips the Tk check.

## Campaigns

The first window opens `pygm_campaign.db` in this folder when the campaign list is still empty. **New** adds another campaign file and leaves the current one in place. The campaign list, **Open**, **Rename**, and **Remove** are in the header. **Remove** deletes a file only when Sakaki GM created it under `~/.local/share/sakaki-gm/campaigns/`.

On the Characters tab, **Import Files** lets you select individual Markdown, text, and CSV files to import as character sheets or reference notes. The Documents tab's **Add Files** imports selected reference files only; detected character sheets are skipped. Select multiple files in either dialog to import them together. Documents can be renamed from the Documents tab.

The **Items** tab is the campaign-wide catalog of reusable item objects. Tag an item as a container to create a fresh container object whenever it is added to an inventory. Each character record is linked to a character object, which contains an inventory container object; containers can be expanded in the character editor to view and rearrange nested contents. Quantity, attunement, and equipment location are stored on containment links. Locations and other containers can also contain objects: a place may contain bags and loose items, while a bag contains its contents. Drag catalog items into containers to add them, and drag owned contents between containers to move them. While dragging, the item is shown beside the pointer; drop near a row's top or bottom edge to reorder it among siblings, or over the middle of a container to move it inside. Drop an owned item on Remove to take it out of inventory. The old free-form Inventory and Attuned fields are no longer shown or included in the GM prompt.

The Settings tab's **Campaign RAG** selector controls how Ask GM uses campaign references. **Model-initiated tools** omits reference documents and the full item catalog from the initial turn, then lets the model search documents and named graph objects and inspect object relationships through read-only tools, including explicit character-presence links for a location. **App-retrieved context** searches documents and objects before the model request, then includes bounded matching excerpts in the prompt without requiring model tool calls. Both modes retain current character state, carried items, quests, world events, and recent log. Retrieval uses keyword matching and may return noisy or incomplete results; neither mode modifies campaign state through retrieval. A recorded `located_at` relationship is evidence of presence; no link means unknown, not absent or impossible. Encounter likelihood is a GM judgment, not inferred from a missing link. Copy Prompt remains a static prompt with reference text included and no live lookup tools.

The character editor's **Skills** tab uses campaign skill definitions loaded with the selected ruleset. Mark proficiency or expertise per character; bonuses are calculated from the governing ability score and proficiency bonus. Existing free-form skill text is preserved in character Notes during schema upgrade and can be manually reassigned.

Characters have a manually editable **Campaign role** field for labels such as party member, ally, antagonist, or other. It is not inferred from how the character was created or imported.

The **Quests** tab stores campaign quests by name, free-text status, and description. Add or remove participating characters for each quest; a character can participate in multiple quests. Quest details and linked character names are included in the GM prompt.

Use **Backup** in the campaign header to create a timestamped SQLite snapshot of the current campaign under its `backups` folder. Pending database changes are committed before copying. Use **Restore** to replace the open campaign from a chosen `.db` backup (the dialog opens in that campaign’s `backups` folder). Restore writes a safety snapshot of the current campaign first, then copies the backup into the live database and refreshes the desk. Backups are not added to the campaign list; **Open** still registers a separate campaign file when you want a second bottle instead of an in-place restore.

The **Geography** tab is a query view over objects classified with geographic kinds such as region, settlement, area, or point. Objects remain part of a shared object graph and may have other relationships; the geography view does not constrain them to map-only links or grid/hex geometry. Entering a container through a `contains` relationship also offers an inferred exit to its parent when both objects are navigable; it is labeled as inferred rather than treated as a recorded route. Contained items do not automatically become navigable exits.

After the GM opens one place, **Attach tile world…** copies an authored Tilewright folder that contains `world.jsonc` to `{bottle-stem}-maps/{object_id}/` beside the campaign file and stores a pointer in the bottle. **Detach** removes that pointer and deletes the copied folder. The original folder stays where it was. **Backup** still snapshots only the `.db` file. If a restore leaves a pointer whose sidecar files are gone, Geography shows **Tile world files missing**. A player seat sees known places only, and on a known place only whether a tile world is attached.

## Web table

A browser table for several players, run by offline models. The Game Master's page makes a
whole campaign from a few words, gives out one invite link for everybody, and lets new
characters into the story. People of the story can join the party; a model plays them until
somebody at the table takes them over. See the [design](docs/web-table.md), what came
[after it](docs/campaigns-joining-companions.md) and the [turn engine](docs/turn-engine.md).
Try it with a small adventure:

```bash
sakaki-table my-campaign.db --demo --model NAME --seat "Avery=Tess Alder"
```

It prints one link for the Game Master and one for each seat. `--listen ADDRESS` opens it
to the home network, and `sakaki-table --help` shows the rest.

## Model

Settings has three presets:

- `openai_compatible`: a local server such as Ollama or a LiteLLM gateway. It starts at `http://127.0.0.1:11434/v1`. A key is optional.
- `spacexai`: Grok, online at `https://api.x.ai/v1`, model `grok-4.7`. The address is fixed. Leave the key blank to use `XAI_API_KEY`, or type a key in the password field.
- `openai`: OpenAI, online at `https://api.openai.com/v1`, model `gpt-6.2-sol`. The address is fixed; the model field stays editable. Leave the key blank to use `OPENAI_API_KEY`, or type a key in the password field. Ask GM tool turns use the Responses API; turns without tools stay on Chat Completions. Both ask OpenAI not to store the request for later retrieval (`store: false`); what else it keeps is up to its own terms.

**Models allowed** in Settings chooses which of them may be used:

- **Offline models only** (the default): nothing is sent outside your network.
- **Grok only (online)**: offline models are not used.
- **Offline models and Grok (online)**: both can be used side by side.
- **OpenAI only (online)**, **Offline models and OpenAI (online)**, and **Offline models, Grok and OpenAI (online)**: the same for OpenAI. Allowing Grok never allows OpenAI, or the other way round.

Several models can be configured. The default model answers, and the GM can switch it in the **Model** list above the action bar.

When you ask Grok, campaign text goes to xAI; when you ask an OpenAI model, it goes to OpenAI. That includes the players' writing and story secrets. Settings asks before it allows a service that was off, and names it. Model lists mark Grok and OpenAI models with `[Online]`, and a model that the choice does not allow with `[off]`. Such a model is refused before anything is sent. This holds for Ask GM, Consult Referee, the `consult-referee` command and the tests in Settings. A changed choice applies from the next request, also within one Ask GM: between the check and the story, and between the lookups of one answer. Only a request already sent finishes.

To add an online model, choose what is allowed, press **Add**, choose the `spacexai` or `openai` preset and press **Save**. Grok and OpenAI entries from older settings are kept with their labels and keys, but stay off until you allow them. An old Grok or OpenAI entry with any address other than its own service's becomes an offline entry without its key.

An offline model's server must be on this machine or its private network: any other address is refused before anything is sent. The same goes for joining a table. If a server's name also has a public address, use its private IP address instead. Proxies and redirects are not followed. `XAI_API_KEY` is only sent to xAI and `OPENAI_API_KEY` only to OpenAI. `OPENAI_ORG_ID` and `OPENAI_PROJECT_ID` also go only to OpenAI, and `OPENAI_CUSTOM_HEADERS` is not used.

**Thinking** sends offline models `reasoning_effort` (`none` for Off, `medium` for On), which Ollama and LiteLLM both accept. Grok gets `enable_thinking` instead. OpenAI models get neither, so the setting has no effect on them.

**Test** checks the `/models` endpoint. **Ask GM** sends the action as a `[Play]` turn. If the action needs a check, the model declares it, the engine rolls and settles the result, the desk shows that settled roll, and only then is the story written. The story call sees public text and the settled result. Game Master notes, hidden people, and GM-private log lines stay off the story call; the GM seat can still read them on the desk. The model does not roll or do the arithmetic.

The GM seat also has **Consult Referee**. That consult is optional: it suggests whether the action looks possible, which checks the dice might settle, a difficulty word, and a short ruling. It does not roll, write the bottle, or tell the story. Ask GM without consulting skips it. Bots can invoke the same consult with `python -m sakaki_gm consult-referee --campaign PATH --action "…"`. See `docs/referee-consult.md`.

Choose **Model-initiated tools** for models verified to use lookup tools reliably, or **App-retrieved context** for models that cannot initiate tool calls. Existing configurations default to Model-initiated tools.

Settings also provides user-declared per-model capability labels for **Chat**, **Query decomposition**, **Tool use**, **Structured JSON**, and **Vision**. Labels are saved per provider, endpoint, and model. **Test capabilities** runs isolated probes for the selected model, including a generated image and a tool round-trip with a fixed sandbox result; it does not access campaign data or change the labels. Results are informational and should be treated as evidence from one run, not a guarantee or automatic routing policy.

The key and the campaign list are stored in `~/.config/sakaki-gm/config.json`. On first launch after this rename, settings are migrated from `~/.config/pygm/config.json` if the new config does not exist; the old file is left in place. Campaigns created by the app are stored under `~/.local/share/sakaki-gm/campaigns/`. `pygm_campaign.db` and `.venv` are gitignored.
