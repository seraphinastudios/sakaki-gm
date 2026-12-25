# The turn engine

`sakaki_gm.table` plays one action at a time, as the [web table design](web-table.md)
describes. It has no page yet: the server and the player page come next. The Tk
desk does not use it.

## What a turn does

1. The **referee** call reads the action and all secrets, and answers in JSON:
   what the action involves, whether it is possible, which checks it needs, who
   strikes back, which facts it could reveal, who comes into view, and where the
   party goes.
2. **Code** checks that answer, rolls, and works out damage and who falls. Then it
   stores the turn as *pending*.
3. The **story** call gets public text and the settled results only.
4. A short **notes** call suggests an event for the log and who left the scene.
5. Everything is **saved** in one transaction.

A finished story is kept with the pending turn, so a failed save never leads to a
second version of it.

If no model can tell the story, `take_turn` raises `StoryWaiting`. The dice are
kept, and `resume()` tells the story later, also after a restart.
`drop_pending()` forgets the turn instead.

## What code decides, whatever the model says

- A player acts only for the characters in `controls`.
- An action that involves an attack needs an attack roll, and travel needs a place.
- Only enemies, or someone the party just attacked, strike back. Someone who fell
  or is out of view does not.
- An item the character does carry is never "missing".
- A fact or a person tied to a check appears only with that result. If the link is
  unclear, nothing is revealed. One action reveals at most three facts.
- Plain walking always gets there. Only a roll that stands in the way, such as
  sneaking or climbing, can stop it.
- The name of a new place keeps only words the players have already seen, common
  words for places, and exits. The GM page also gets what the referee wrote.
- Whoever the last two stories at this place named can be attacked, unless the GM
  keeps them hidden.

Bonuses, proficiency, damage and difficulty numbers come from the sheet and the 5e
tables. Armor class is the number on the sheet; worn armor is not worked out. A 20
always hits and doubles the dice; a 1 always misses.

Two characters with the same name are called "Goblin" and "Goblin 2" at the table,
in the order the players meet them, and keep that name until the party moves on.

`store.set_home` says where somebody waits, openly or hidden. Whoever waits openly at
a place comes into view when the party arrives, whatever the referee says. Whoever is
left behind waits where they were, unless the story says that they went away.

Not covered yet: initiative, conditions, death saves, healing, spell slots and
advantage. Someone at 0 hit points cannot act until the GM changes that.

## Preparing a campaign

Everything already written counts as secret, except:

- the players' own characters, with their sheets and the names of their items;
- the names and condition of allies and of everybody in view, and the weapon
  somebody attacks with;
- the names of places and exits;
- the shared log, including what the desk wrote there earlier.

A character belongs to the party when the role holds nothing but words like player,
protagonist, ally, companion or party member. "Ally of the marsh king" does not.

With `sakaki_gm.table.store`:

- `set_public_text(db, kind, ref, text)` sets what the players know about a
  character, place, quest or note, or about the world (`"world", "prompt"`).
- `add_fact(db, text, needs_roll=False)` adds a secret that can be revealed.
  Without facts, people in the story have no answers to give. With `needs_roll`,
  asking nicely is never enough. The referee reads the oldest open facts first,
  about 2,000 tokens of them, so keep the list to what matters now.
- `set_present(db, character_id, visible=True)` puts someone on the scene.
  `visible=False` hides them from everybody but the referee.

There is no screen for this yet; it belongs to the GM page.

## Undo

A copy of the campaign is kept in `turns/` next to the campaign file before each
of the last ten turns. `undo()` restores the latest one. If anything was edited
during or after the turn, it raises `ChangedSinceTurn` and names the tables;
`undo(lose_edits=True)` goes ahead. The replaced state is kept in `backups/`.

## Models

`Teller` takes a list of models. It moves to the next one when a model says
nothing for 30 seconds, refuses or breaks off, and stays there for five minutes.
It also moves on after two slow starts in a row, because one slow start may only be
a model being loaded. When several machines share a model's name, list that name
twice: the second try can land on another machine. A key that the server refuses stops it at once.

The texts of `NoAnswer` and `StoryWaiting` name models and errors. Show them to the
GM only; the text of `TurnRefused` is fine for players.

`renew_recap()` folds older lines into a short recap. Nothing calls it by itself.

To compare models on a short scene with a throwaway campaign:

```bash
python tools/try_table.py --url http://127.0.0.1:11434/v1 --model qwen3:14b@none
```
