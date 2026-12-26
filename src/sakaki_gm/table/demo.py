"""A small adventure to try the table with: the missing brother at the old mill."""

from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.item_db import create_item, set_character_items
from sakaki_gm.skill_db import get_skills, set_character_skills
from sakaki_gm.table import store
from sakaki_gm.table.making import repair
from sakaki_gm.table.worldmaking import fill

_INN, _ROAD, _MILL = "Wick and Barrel inn", "Marsh road", "Old mill"

# Its shape is described in ``worldmaking``.
STARTER = {
    "title": "The Missing Brother",
    "level": 2,
    "intro": "Low-magic frontier; a marsh road between small towns. Eerie, warm, a little funny.",
    "places": [
        {"name": _INN, "text": "A low, warm room that smells of wet wool and onion soup.",
         "notes": ""},
        {"name": _ROAD, "text": "A raised track of planks and gravel between black pools.",
         "notes": "Small boots and a dragged sack left fresh marks toward the mill."},
        {"name": _MILL, "text": "Its wheel stands still, and one shutter bangs in the wind.",
         "notes": "Perrin lies tied up in the cellar, below a trapdoor."},
    ],
    "ways": [[_INN, _ROAD], [_ROAD, _MILL]],
    "things": [
        {"place": place, "name": name, "text": text, "sort": "plain", "owner": owner}
        for place, owner, found in (
            (_INN, "Odile Marsh", {
                "Long table": "Scrubbed oak with two benches.", "Hearth": "A low peat fire burns in it.",
                "Soup pot": "Black iron, and half full.", "Clay mugs": "A row of them hangs on hooks.",
                "Oil lamp": "It smokes a little.", "Coil of rope": "It hangs beside the door."}),
            (_ROAD, "", {
                "Loose plank": "It has come off the track.", "Rotten signpost": "It leans toward the mill.",
                "Reeds": "Taller than a child.", "Flat stones": "They mark the edge of the track."}),
            (_MILL, "", {
                "Flour sacks": "Most of them are torn.", "Millstone": "It has a crack across it.",
                "Wooden ladder": "Two rungs are missing.", "Broken shutter": "It bangs in the wind.",
                "Rusty chain": "It hangs from a beam."}),
        ) for name, text in found.items()
    ],
    "doors": [{"name": "Mill door", "ways": [_ROAD, _MILL], "state": "closed"}],
    "people": [
        {"name": "Odile Marsh", "place": _INN, "preset": "bystander",
         "text": "Keeps the Wick and Barrel inn. A tired woman with flour on her sleeves.",
         "enemy": False, "lurks": False,
         "notes": "Her brother Perrin has been missing for three nights. She blames herself."},
        {"name": "Snikket", "place": _MILL, "preset": "sneak", "enemy": True,
         "text": "A small goblin in a coat of flour sacks, with one torn ear and a notched "
                 "short sword.", "lurks": False,
         "notes": "Goblin. Guards the stairs inside the old mill, in plain sight."},
    ],
    "opening": (
        "Rain has followed you along the marsh road all day, and the Wick and Barrel is the first "
        "lit window since noon. Inside it smells of wet wool and onion soup. Odile Marsh, who keeps "
        "the inn, sets out bowls for you without being asked. Then she stays at your table a "
        "moment too long, twisting a cloth in her hands.\n\n"
        "“You look like people who walk toward trouble,” she says quietly. “My "
        "brother Perrin went to the old mill three nights ago. He has not come back.”"
    ),
    "quests": [
        {"name": "The missing brother",
         "text": "Find Perrin Marsh, last seen near the old mill.",
         "notes": "Perrin is tied up in the cellar of the old mill."},
    ],
    "heroes": [
        repair({"name": "Tess Alder", "class": "Rogue", "race": "Human", "background": "Criminal",
                "look": "Small, quick, and always with one hand near a pocket."}, 2),
        repair({"name": "Bram Holt", "class": "Fighter", "race": "Human", "background": "Soldier",
                "look": "Broad as a door, with a patient face."}, 2),
    ],
    "truth": "",
    "facts": [
        {"text": "Odile says that Perrin always called the mill dog Bristle.", "needs_roll": False},
        {"text": "Under a flour sack in the mill lies a trapdoor to the cellar.",
         "needs_roll": True},
    ],
}


def build(path):
    """The same adventure with two players' characters who have arrived already."""
    db = get_db(path)
    fill(db, STARTER)

    def weapon(name, **block):
        return create_item(db, name, "", properties={"weapon": block})

    sword = weapon("Longsword", category="martial melee", damage="1d8 slashing", properties=["versatile"])
    dagger = weapon("Dagger", category="simple melee", damage="1d4 piercing", properties=["finesse", "light"])
    skills = {row["name"]: row["id"] for row in get_skills(db)}

    def person(name, item, known, **data):
        person_id = create_character(db, name, {"name": name, **data}, "player")
        set_character_skills(db, person_id, [(skills[k], True, False) for k in known])
        set_character_items(db, person_id, [(item, 1, False, "hand")])
        return person_id

    tess = person("Tess Alder", dagger, ["Stealth", "Perception"], **{"class": "Rogue"},
                  level=2, str=10, dex=16, con=12, int=13, wis=11, cha=14, proficiency_bonus=2,
                  ac=14, hp_current=15, hp_max=15)
    bram = person("Bram Holt", sword, ["Athletics"], **{"class": "Fighter"},
                  level=2, str=16, dex=11, con=14, int=9, wis=12, cha=10, proficiency_bonus=2,
                  ac=16, hp_current=20, hp_max=20)
    store.set_public_text(
        db, "character", tess, "A slight woman with quick hands and a patched green hood.")
    store.set_public_text(
        db, "character", bram, "A broad, bearded man in a dented breastplate. He speaks slowly.")
    return db, tess, bram
