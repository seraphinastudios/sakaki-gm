"""A small adventure to try the table with: the missing brother at the old mill."""

from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.item_db import create_item, set_character_items
from sakaki_gm.quest_db import save_quest
from sakaki_gm.skill_db import get_skills, set_character_skills
from sakaki_gm.table import store

OPENING = (
    "Rain has followed you along the marsh road all day, and the Wick and Barrel is the first "
    "lit window since noon. Inside it smells of wet wool and onion soup. Odile Marsh, who keeps "
    "the inn, sets two bowls in front of you without being asked. Then she stays at your table a "
    "moment too long, twisting a cloth in her hands.\n\n"
    "\u201cYou two look like people who walk toward trouble,\u201d she says quietly. \u201cMy "
    "brother Perrin went to the old mill three nights ago. He has not come back.\u201d"
)


def build(path):
    db = get_db(path)
    store.ensure_tables(db)

    def weapon(name, **block):
        return create_item(db, name, "", properties={"weapon": block})

    sword = weapon("Longsword", category="martial melee", damage="1d8 slashing", properties=["versatile"])
    dagger = weapon("Dagger", category="simple melee", damage="1d4 piercing", properties=["finesse", "light"])
    skills = {row["name"]: row["id"] for row in get_skills(db)}

    def person(name, role, items=(), known=(), **data):
        person_id = create_character(db, name, {"name": name, **data}, role)
        set_character_skills(db, person_id, [(skills[k], True, False) for k in known])
        if items:
            set_character_items(db, person_id, [(i, 1, False, "hand") for i in items])
        return person_id

    tess = person("Tess Alder", "player", [dagger], ["Stealth", "Perception"], **{"class": "Rogue"},
                  level=2, str=10, dex=16, con=12, int=13, wis=11, cha=14, proficiency_bonus=2,
                  ac=14, hp_current=15, hp_max=15)
    bram = person("Bram Holt", "player", [sword], ["Athletics"], **{"class": "Fighter"},
                  level=2, str=16, dex=11, con=14, int=9, wis=12, cha=10, proficiency_bonus=2,
                  ac=16, hp_current=20, hp_max=20)
    odile = person("Odile Marsh", "innkeeper", ac=10, hp_current=4, hp_max=4,
                   notes="Her brother Perrin has been missing for three nights. She blames herself.")
    snikket = person("Snikket", "antagonist", ac=13, str=8, dex=14, proficiency_bonus=2, hp_current=12,
           hp_max=12, notes="Goblin. Guards the stairs inside the old mill, in plain sight.")
    quest = save_quest(db, None, "The missing brother",
                       "Perrin is tied up in the cellar of the old mill.", [tess, bram], "active")
    with db:
        db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('location', ?)",
                   ("The Wick and Barrel inn",))
        db.execute(
            "INSERT INTO log (timestamp, speaker, message, visibility) "
            "VALUES (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'GM', ?, 'table')", (OPENING,))
    store.set_present(db, odile)
    store.set_home(db, snikket, "The old mill")
    store.set_public_text(db, "character", odile, "Keeps the Wick and Barrel inn.")
    store.set_public_text(db, "quest", quest, "Find Perrin Marsh, last seen near the old mill.")
    store.set_public_text(db, "world", "prompt",
                          "Low-magic frontier; a marsh road between small towns. Eerie, warm, a little funny.")
    store.add_fact(db, "Odile says that Perrin always called the mill dog Bristle.")
    store.add_fact(db, "Under a flour sack in the mill lies a trapdoor to the cellar.", needs_roll=True)
    return db, tess, bram
