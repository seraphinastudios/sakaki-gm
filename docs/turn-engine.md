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
- Outside a fight, only enemies strike back. Someone who fell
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
left behind waits where they were, unless the story says that they went away. Whoever
went away, or was sent away by the GM, waits nowhere, even if the desk recorded a place
for them. They stay away until the GM or the story brings them back.

## Falling and getting up

- A party member at 0 hit points is unconscious and makes death saves in code: three
  successes and they are stable, three failures and they are dead. A 20 gets them up
  with 1 hit point, a 1 counts twice, and so does a critical hit while down. One blow
  that goes below zero by their full hit points kills at once.
- Outside a fight every turn of the table is a death save for whoever is dying. The
  player of a fallen character can also act, which makes that save. A stable one wakes
  with 1 hit point the next time their player acts.
- Any healing brings them back, and so does the GM who sets their hit points.
- Everybody else dies at 0 and stays dead. Without hit points on the sheet they have
  9. A party member without hit points on the sheet cannot be hurt, so fill them in.
- An item with "potion" (or elixir, draught, vial, flask) and "healing" in its name
  heals: 2d4+2, or more for greater, superior and supreme ones. It is used up.

## Spells and rests

`spells.py` knows about 55 common spells up to level 5: attack or saving throw, dice,
targets, concentration and the condition they cause. A character can cast what their
spellbook links and what the text under `spells` on the sheet names. Slots follow class
and level, with warlocks and mixed classes; a class of the campaign's own counts as a
full caster. The lowest free slot is used unless the player names a level.

- An unknown spell, or one without a slot left, is refused. Cantrips are free.
- Any other spell of the campaign's catalog can be cast too. It uses its slot, and the
  story tells what it does, but it hurts and heals nobody.
- The player's own words count for more than the referee's `spell` field. Everyday
  words such as "fear" or "aid" are only a spell when they are what is cast.
- Concentration ends with the last condition it holds up. Spells that hurt again every
  round, such as Moonbeam or Witch Bolt, strike once here and need no concentration.
- A short rest spends hit dice as far as they are useful. A long rest restores hit
  points and slots, ends conditions and gives half the hit dice back. Nobody rests
  while an enemy is in view.

Not covered: preparing spells, spells cast by enemies, components, distance, areas and
friendly fire (an area hits only friends the player names).

## Conditions

Prone, poisoned, restrained, stunned, unconscious, frightened, blinded and grappled
change rolls the usual way; so do the blessings of a few spells. Advantage and
disadvantage cancel each other out. The referee may add either for something in the
story. They end by getting up, a saving throw at the end of the turn, a number of
rounds, a struggle (Athletics or Acrobatics), the end of concentration, or a spell.
`store.set_condition(db, id, name, on)` is the GM's own hand and lasts until it is
undone or a long rest.

A shove, a grab, sand in the eyes or a threat is a check that causes a condition, not
an attack. Threatening a bystander neither starts a fight nor makes them an enemy. An enemy at half hit points or less can be talked into giving up; one who is
better off is only shaken for a round.

## Fights

- The first blow between the sides starts a fight. Whoever struck it has had their
  turn; everybody else follows by initiative. Newcomers join at the end of the round.
- Only the character whose turn it is can act. Others are refused before any model is
  asked. An action that is refused costs no turn.
- A plain "I attack" goes to the only enemy in view. With several, or when the referee
  aims a blow or spell at somebody who is already down, `take_turn` raises `TurnRefused`:
  it says so and who still stands, without a story and without using up the turn. It
  never names anybody out of view. When the action holds something else, such as a
  potion, that still happens, and a line among the dice says whose blow did not.
- After a player's action, `combat.py` plays on until the next player who can act:
  enemies and allies without a player strike with their hardest weapon at whoever just
  hurt them, or at anybody standing. The dying make their saves, the stunned lose
  their turn. One story tells it all.
- An ally with a seat gets turns like any player. The table sets `engine.played`, the
  ids of all characters with a seat, before each turn.
- The fight ends when one side is down, out of view or has given up, or when every
  character with a player is dead. Leaving the place
  costs a blow from every enemy, and the whole party goes. A player gives up by saying
  so ("I surrender"); enemies then leave them alone until they strike again.
- `engine.skip_turn()` passes over somebody who is away, and `engine.end_fight()` calls
  the fight off. The addresses are `POST /api/gm/fight/skip` and `/api/gm/fight/end`.

What happens to people is stored with the turn as small changes, in order. They are
applied again to whatever the campaign holds when the turn is saved, so the GM can
edit hit points while a story waits.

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

`tools/try_fight.py` does the same with a fight.
