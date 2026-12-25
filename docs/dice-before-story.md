# Dice before story, and the secret split

Ask GM stays the play control on the Tk desk. These two rules change the order and the story prompt. They do not replace seats, model presets, or approved writes.

## Dice before story

When an Ask GM action needs a check:

1. The model declares the check (`need_check` and a `roll_check` shape). It does not narrate the outcome and it does not roll.
2. The desk asks to roll that check. Approval stays with the human.
3. The engine rolls and scores from bottle stats and item property sets (`settle_roll_check` / `checks.py`). The model never supplies the die or the arithmetic.
4. The desk shows the settled roll. The GM sees the number to beat. The player sees the die, the bonus, and the result. The human confirms before the story.
5. The story call receives that settled result. Narration must follow the hit, miss, success, failure, and damage the die produced.
6. A `roll_check` in the story reply is ignored. Checks are already settled.

If the story is held or the model call fails, the settled roll stays on the character and in the log.

## Secret split

The acting character is the seat's bound character, or the character the GM
seat currently controls. Naming another person in the action does not switch
who acts.

The story call receives:

- Public scene text: acting character, visible people, place, routes, table log
- A plain line that names who acts. The story must not speak, decide, or feel
  for other player characters. Other people may react.
- The settled result (die, bonus, total, success or failure, damage). The DC stays with the GM.

Story updates and proposals that name a character other than the actor are
held for the Game Master. They do not change another player's sheet.

The story call does not receive:

- Game Master notes
- Hidden people (unknown NPCs, even if `located_at` is recorded)
- GM-private log lines
- Document lookup or out-of-scene lore packs

The GM seat can still read notes, hidden people, and the playbook on the desk. The GM check-declaration call may still use the GM scene and lookup tools so a check can be judged. Player check calls use the public scene.

A muse still cannot write the bottle. Inventory and other approved writes stay on the existing proposal path.

The Game Master may consult the Referee before Ask GM, or skip that consult. The consult is a suggestion only. Binding note: `docs/referee-consult.md`.
