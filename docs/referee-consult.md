# Optional Referee consult

Ask GM stays the play control. The Game Master may consult the Referee, or skip it. Zoey's bots can invoke the same consult without a desk click.

The consult is a suggestion. It returns:

- whether the action looks possible
- which checks the dice might settle
- a difficulty word (`very easy` through `very hard`)
- one short ruling

It does not roll, write the bottle, or tell the story. Human confirm stays. Dice before story, the secret split, and muse-cannot-write stay.

## Desk

On the GM seat, **Consult Referee** reads the typed action and shows the suggestion. **Skip** leaves Ask GM unchanged. Ask GM without consulting is the other skip.

If the Game Master keeps suggested checks, the next Ask GM still asks **Roll this check now?** and still confirms the settled roll before the story.

The acting character stays the seated character, or the character the GM seat currently controls. Naming another person does not switch who acts.

## Refusal and ruling

A refusal and a ruling must not contradict each other. If the action is not possible, code writes the ruling and does not keep a sentence that claims the refused action happened. Turn 23 failed that way: the card said the action was not possible and also that Tess died.

## Direct call

Bots invoke the same consult without the desk:

```bash
python -m sakaki_gm consult-referee \
  --campaign /path/to/campaign.db \
  --action "I sneak along the sluice." \
  --seat gm
```

The command uses the default model from Settings and obeys **Models allowed** there. A model that the choice does not allow is refused before anything is sent: the command prints the reason to stderr and exits with 1.

`--seat` is `gm` (default) or `player`. The acting character is that seat's bound character, or the character the GM seat currently controls.

The command prints one JSON object:

```json
{
  "possible": true,
  "reason": "none",
  "refusal": "",
  "checks": [
    {
      "kind": "skill",
      "character": "Serina",
      "difficulty": "medium",
      "dc": 15,
      "skill": "Stealth",
      "summary": "Slip past the sluice"
    }
  ],
  "ruling": "A quiet sneak may need a Stealth check.",
  "actor": "Serina"
}
```

Python callers use the same path:

```python
from sakaki_gm.referee import consult_referee

consult = consult_referee(
    db,
    action,
    complete_fn=complete_fn,
    seat_id=seat_id,
)
```

`complete_fn(system, user, *, lookup, scratch)` returns the model reply. The consult opens the bottle read-only in spirit: it does not roll, log, or apply writes. Tests use fixture bottles. Do not point this call at a live campaign file from automation that is meant to stay off that bottle.

The consult may see Game Master notes on the GM seat so a ruling can be judged. The later story call still sees public text and the settled result only.
