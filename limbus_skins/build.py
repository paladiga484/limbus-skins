"""Building skins from the installed game into ready-to-swap files.

Each built skin is a folder that mirrors the cache layout
(<name hash>/<content hash>/__data + __info), already carrying the stock CRC, plus a
manifest. Helper skins all edit the one static-data bundle, so they build together
into a single "helpers" folder.
"""
import copy
import glob
import json
import math
import re
import os
import shutil
from importlib import resources

from . import art, audit, bundle, cards, covers, game, helpers, lor, lortext, ownbody, repaint, tint

FORMS = ".forms"  # built/<skin>.forms: another body a skin turns into, swapped in apart from it
CARD = ".card"    # built/<skin>.card: the identity's card pictures, when they aren't in its body's file
COVER = ".cover"  # built/<ally>.cover: an identity of our own's own card pictures (covers.py), not swapped in
FORMAT = 102     # bump when built skins change shape: older builds are rebuilt on apply


def _no_repeats(pairs):
    """json object_pairs_hook: a key written twice in one object of skins.json is an error, not
    silently the last one."""
    seen = set()
    for k, _ in pairs:
        if k in seen:
            raise ValueError(f"skins.json: {k!r} is written twice in one place")
        seen.add(k)
    return dict(pairs)


def local_skins():
    """The player's own skins.json sections, kept beside their data (LIMBUS_SKINS_LOCAL, else
    <data dir>/local-skins.json): skins made from someone else's mod that must never ship."""
    from . import paths
    p = os.environ.get("LIMBUS_SKINS_LOCAL")
    if p is None:
        p = os.path.join(paths.home_dirs()[1], "local-skins.json")
    if not p or not os.path.isfile(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f, object_pairs_hook=_no_repeats)


def catalog():
    with resources.files("limbus_skins").joinpath("data/skins.json").open(encoding="utf-8") as f:
        doc = json.load(f, object_pairs_hook=_no_repeats)
    for kind, more in local_skins().items():        # the player's own, never shipped
        if isinstance(more, dict):
            doc.setdefault(kind, {}).update(more)
    def merge(x, more):                             # a dict into a dict, key by key; null takes the key out
        for k, v in more.items():
            if v is None:
                x.pop(k, None)
            elif isinstance(v, dict) and isinstance(x.get(k), dict):
                merge(x[k], v)
            else:
                x[k] = v
    for key, more in (doc.pop("fight_changes", None) or {}).items():     # local-skins.json: a shipped fight, on this machine
        if key in doc.get("fights", {}):
            merge(doc["fights"][key], more)
    skins = {}
    for kind, one in (("helpers", "helper"), ("repaints", "repaint"), ("tints", "tint"), ("identities", "identity"),
                      ("bosses", "boss"), ("kits", "kit"), ("fights", "fight"), ("rules", "rule"), ("dresses", "dress")):
        for key, e in doc.get(kind, {}).items():
            if one == "fight" and not re.fullmatch(r"[a-z0-9-]{1,60}", key):
                raise ValueError(f"skins.json: fight {key!r}: a fight's name is lower-case letters, digits and -")
            if key in skins:                            # one name, two skins: the later would hide the earlier
                raise ValueError(f"skins.json: {key!r} is both a {skins[key]['kind']} and a {one}")
            skins[key] = dict(e, key=key, kind=one)
            if one in ("fight", "rule"):
                skins[key].setdefault("identity", 0)        # a stage or a rule: no identity of its own
    skins = with_flight(with_phases(with_own_kits(with_allies(skins))))
    check_copies(skins)
    return skins


def broken_setting():
    """The balance-and-buffs pass's settings: the player's buffs (buffs.py, over helpers.BUFFS), over
    the ones an identity ships with (skins.json's or local-skins.json's "buffs": the same keys, for that identity alone);
    skins.json "broken": false turns the whole pass off (None)."""
    from . import buffs
    with resources.files("limbus_skins").joinpath("data/skins.json").open(encoding="utf-8") as f:
        data = json.load(f)
    if data.get("broken", True) is False:
        return None
    b = buffs.effective()
    per = {int(e["identity"]): helpers.buffs_valid(e["buffs"])
           for e in {**(data.get("identities") or {}), **(local_skins().get("identities") or {})}.values() if e.get("buffs")}
    for i, mine in (b.get("per") or {}).items():
        per[i] = dict(per.get(i, {}), **mine)
    return dict(b, per=per) if per else b


def buffs_key(b):
    """The buffs as a build records them (JSON: identity ids as text), to tell when they changed."""
    if b is None:
        return None
    return json.loads(json.dumps(dict(b, per={str(i): x for i, x in (b.get("per") or {}).items()}), sort_keys=True))


def character(skins, key):
    """The skin that stands for key's character: "dupe_of" (the same character, in the same
    body) followed to the one that has none. One copy of a character is on at a time."""
    seen = set()
    while skins.get(key, {}).get("dupe_of"):
        if key in seen:
            raise ValueError(f"skins.json: {key}'s dupe_of goes round in a circle")
        seen.add(key)
        key = skins[key]["dupe_of"]
    return key


def check_copies(skins):
    """Raise ValueError for a "dupe_of" that names no skin or loops, or two identities of our own on one number."""
    whose = {}
    for key, s in skins.items():
        if s["kind"] == "identity" and whose.setdefault(s["identity"], key) != key:
            raise ValueError(f"skins.json: {key} and {whose[s['identity']]} are both identity {s['identity']}")
        if s.get("dupe_of") and s["dupe_of"] not in skins:
            raise ValueError(f"skins.json: {key} is a copy of '{s['dupe_of']}', which is no custom ID")
        character(skins, key)


def display_name(s, key):
    """The name an identity of ours shows in game: its own, else the short form of what it becomes."""
    return s.get("name") or short_name(s.get("becomes") or s.get("title") or key)


def game_text(game_dir):
    """{identity: (title, name)} as the game words them (EN_Personalities): the client patch puts
    an identity's own title and name where the game shows these. {} when they can't be read."""
    try:
        from . import game
        return {i: (str(r.get("title") or ""), str(r.get("name") or ""))
                for i, r in game.names(game_dir, "EN_Personalities").items() if isinstance(i, int)}
    except (OSError, ValueError, TypeError):
        return {}


TEXT_COLOUR = True   # an identity of our own shows its name and title in its colour (TextMeshPro <color>)


def theme_of(s):
    """An identity of our own's colour, (r, g, b): its "color" ("#rrggbb"), else its first skill's
    sin (`_sin`, set at build time from the kit it fights with), else a pale gold."""
    from .motion import NEUTRAL, SIN_RGB
    c = s.get("color")
    if isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c):
        return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))
    moves = s.get("moves") or {}
    sin = (moves.get("1") or {}).get("attributeType") or s.get("_sin")
    return SIN_RGB.get(sin or "", NEUTRAL)


def name_entry(s, key, folder, text, ours=False):
    """What the client patch needs to name an identity: its name and title (the folder's own when
    the skin has none: "game_title"), and how the game words the folder identity it is shown as.
    An identity of our own (ours) also names its colour (theme_of), which the game's text shows
    it in (client.py puts the tags on; the manifest keeps the words plain)."""
    ft, fn = text.get(folder, ("", ""))
    words = {"title": s.get("game_title") or "", "folder_title": ft, "folder_name": fn}
    if ours and TEXT_COLOUR:
        words["color"] = "#%02x%02x%02x" % theme_of(s)
    return dict({"name": display_name(s, key)}, **{k: v for k, v in words.items() if v})


def short_name(text):
    """A skin's name as the game shows an identity's: its words up to a bracket, colon or dash."""
    name = re.split(r"[:;(]| - ", text)[0].strip()
    return name[:1].upper() + name[1:]


def with_allies(skins):
    """skins, plus "<key>-id" for each skin with an "ally" id: its character as an identity of its
    own (kind "identity"), equipable beside the skin's identity - a boss in its own body with its
    whole moveset, a helper with its kit - showing that identity's card. "ally_unit" and
    "ally_unlock" choose its boss record and lock apart from the skin's; its base record is
    chosen at build time (helpers.ally_base). The skin and its ally are one character in one
    body ("dupe_of"): the ally stands for it, and "ally_dupe_of" names the ally's own copy."""
    out = dict(skins)
    for key, s in skins.items():
        if not s.get("ally"):
            continue
        k = key + "-id"
        if k in skins:
            raise ValueError(f"skins.json: {key}'s ally would be '{k}', which is another custom ID")
        out[key] = dict(s, dupe_of=s.get("dupe_of") or k)
        a = {"key": k, "kind": "identity", "identity": s["ally"], "of": s["identity"], "folder": s["identity"],
             "becomes": f"{s.get('becomes') or key} - as an identity of its own", "tested": False}
        a.update({f: s[f] for f in ("source", "helper", "script", "cover", "cover_face", "cover_zoom", "game_title",
                                    "pfp", "pfp_box", "pfp_frame", "card_mod") if f in s})
        unit, unlock = s.get("ally_unit", s.get("unit")), s.get("ally_unlock", s.get("unlock"))
        if unit is not None:
            a["unit"] = unit
        if unlock:
            a["unlock"] = unlock
        a["title"] = f"{s.get('title') or s.get('becomes') or key} - ally"    # how the forest's gifts name it
        a["name"] = display_name(s, key)
        if s.get("ally_dupe_of"):
            a["dupe_of"] = s["ally_dupe_of"]
        out[k] = a
    return out


KIT = ("moves", "texts", "stats", "passives", "sins", "green_coins", "black_coins")


def with_own_kits(skins):
    """An identity with skills of its own ("own_skills") carries its character's kit itself: the
    kit its character's skin writes onto a sinner's identity is written onto its own skills
    instead, so it needs nothing of that skin's on."""
    out = dict(skins)
    for key, s in skins.items():
        if s.get("own_skills") and s["kind"] == "identity":
            src = skins[character(skins, key)]
            if src is not s:
                out[key] = dict({f: src[f] for f in KIT if f in src}, **s)
    return out


COLD_BODY = 817402        # the game's own passive "HP does not drop below 1"


def with_flight(skins):
    """A fight's boss that runs instead of falling ("flee": {"unit", "at"}): it keeps its HP at 1
    (COLD_BODY) and the client patch takes it off the field as the round after it drops to "at"% of
    its HP starts - the wave won, its death motion its exit."""
    out = dict(skins)
    for key, s in skins.items():
        f = s.get("flee") if s.get("kind") == "fight" else None
        if not f:
            continue
        if not isinstance(f, dict) or int(f.get("unit", 0)) <= 0 or not 1 <= int(f.get("at", 0)) <= 99:
            raise ValueError(f"skins.json: fight {key!r}: flee must be {{'unit', 'at': 1..99}}")
        s = copy.deepcopy(s)
        e = s.setdefault("records", {}).setdefault("enemy", {}).setdefault(str(int(f["unit"])), {})
        e["+passives"] = list(dict.fromkeys(list(e.get("+passives") or []) + [COLD_BODY]))
        out[key] = s
    return out


def with_phases(skins):
    """A fight's bosses that change form in place instead of a new wave ("phases": {enemy id:
    [{"to": its next form's enemy id, "at": percent of HP it changes below, 1 = at 1 HP}, ...]}):
    the forms after the first leave every wave (a wave left with nobody new goes too), the first
    keeps its HP at 1 (COLD_BODY; the client patch kills it past its last form), and the story's
    lines about a later form become the first's, with the form's number ("phase": 1, 2...)."""
    out = dict(skins)
    for key, s in skins.items():
        chains = s.get("phases") if s.get("kind") == "fight" else None
        if not chains:
            continue
        s = copy.deepcopy(s)
        forms, chain_ = {}, []
        for src, steps in chains.items():
            src = int(src)
            if not steps or not all(isinstance(st, dict) and int(st.get("to", 0)) > 0 and 1 <= int(st.get("at", 1)) <= 99
                                    for st in steps):
                raise ValueError(f"skins.json: fight {key!r}: phases of {src} must be [{{'to', 'at'}}]")
            for k, st in enumerate(steps, 1):
                forms[int(st["to"])] = (src, k)
            chain_.append((src, [(int(st["to"]), int(st.get("at", 1))) for st in steps]))
        recs = s.setdefault("records", {})
        for src, _ in chain_:
            e = recs.setdefault("enemy", {}).setdefault(str(src), {})
            e["+passives"] = list(dict.fromkeys(list(e.get("+passives") or []) + [COLD_BODY]))
        for st in (recs.get("battle-exp-dungeon") or {}).values():
            waves, seen = [], set()
            for w in st.get("waveList") or []:
                units = [u for u in w.get("unitList") or [] if int(u.get("unitID", 0)) not in forms]
                ids = {int(u["unitID"]) for u in units}
                if waves and ids <= seen:
                    continue                        # only forms, or adds already fighting: the boss changes instead
                seen |= ids
                waves.append(dict(w, unitList=units))
            st["waveList"] = waves
        lines = []
        for line in s.get("story") or []:
            u = line.get("unit")
            if isinstance(u, int) and u in forms:
                if line.get("when") == "enter":
                    continue                        # it never steps into a wave
                line = dict(line, unit=forms[u][0], phase=forms[u][1])
            lines.append(line)
        s["story"] = lines
        s["_phase_chain"] = chain_
        out[key] = s
    return out


def phase_lines(s, enemy_edits, unit_of):
    """The client patch's phases (phases.txt) of a fight with_phases made: [{"unit", "at", "body",
    "skills": [[a, b]...], "passives"}] - each form's body, its skills in place of the one before's
    (place by place) and its own passives. unit_of(enemy id) is the game unit it was copied from."""
    def attrs(i):
        e = enemy_edits.get(i, {})
        lst = e.get("attributeList") or (unit_of(i) or {}).get("attributeList") or []
        return [a["skillId"] for a in lst if isinstance(a, dict) and a.get("skillId")]

    def body(i):
        return enemy_edits.get(i, {}).get("appearance") or (unit_of(i) or {}).get("appearance") or ""

    out = []
    for src, steps in s.get("_phase_chain") or []:
        prev = attrs(src)
        for to, at in steps:
            mine = attrs(to)
            out.append({"unit": src, "at": at, "body": body(to),
                        "skills": [[a, b] for a, b in zip(prev, mine) if a != b],
                        "passives": [p for p in enemy_edits.get(to, {}).get("+passives") or [] if p != COLD_BODY]})
            prev = [b for _, b in zip(prev, mine)] + prev[len(mine):]
    return out


def fight_edits(fights):
    """{table: {record id: {field: value}}} from the fights' "records" (record ids as JSON keys)."""
    out = {}
    for s in fights:
        for table, recs in (s.get("records") or {}).items():
            for i, fields in recs.items():
                out.setdefault(table, {})[i if i == helpers.EVERY else int(i)] = fields
    return out


def has_folder(fight):
    """A fight with a folder of its own (built/<fight>/, its manifest): one with bodies, story, entrance
    cards or music - the client patch finds a fight's song only through that manifest."""
    return bool(fight.get("bodies") or fight.get("story") or fight.get("intros") or fight.get("music") or fight.get("prayers")
                or fight.get("opening") or fight.get("lines") or fight.get("flee"))


PG_BASE_STAGE = 10102     # a story stage of the game's to copy Purgatorio's stages from (their waves are ours)


def fight_scene_ids(fight):
    """A fight's mid-battle scene ids, in its story's order, each once: the order the client patch
    counts them in (story.txt's "@ID" lines) and the stage's story "others" carry them in."""
    out = []
    for line in fight.get("story") or []:
        sid = line.get("scene")
        if isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", sid) and sid not in out:
            out.append(sid)
    return out


FOCUS_SCRIPTS = {"Refill": "Refill_Abnormality"}   # a stage script's own kind for focused encounters


def purgatorio_records(spec, fights):
    """Purgatorio - a Part of the map of its own (the game's own map, beside Inferno), made of
    Cantos as Inferno is, each Canto a chapter of stages: its records, {table: {record id: fields}}.
    spec: {"part", "region", "cantos": [{"subchapter", "number", "stages": [{"fight", "node", "enter",
    "exit", "waves": [indices of the fight's waves this stage plays, in order; all of them when
    left out]}]}]}; fights: {fight key: its skin} (only fights being built: a stage whose fight isn't is
    left out - its enemies wouldn't exist - and a Canto left with none is too). Each stage is a story
    stage of the game's with the fight's own waves and the stories that open and close it
    (`enter`/`exit`: scenario ids), fought as a focused encounter: its enemies are the fight's under
    helpers.focus_id (focus_records makes them)."""
    part, region = int(spec["part"]), spec.get("region", "p")
    chapters, ui, stages = [], [], {}
    for c in spec.get("cantos") or []:
        sub, nodes = int(c["subchapter"]), []
        for n, st in enumerate(c.get("stages") or []):
            f = fights.get(st["fight"])
            if not f:
                continue
            exp = next(iter((f.get("records") or {}).get("battle-exp-dungeon", {}).values()), None)
            if not exp or "waveList" not in exp:
                raise ValueError(f"purgatorio: {st['fight']} has no stage of its own to copy")
            waves = exp["waveList"]
            if st.get("waves") is not None:
                if not st["waves"] or not all(isinstance(i, int) and 0 <= i < len(waves) for i in st["waves"]):
                    raise ValueError(f"purgatorio: stage {st['node']}'s waves must be among 0-{len(waves) - 1}")
                waves = [waves[i] for i in st["waves"]]
            node = int(st["node"])
            if node // 100 != sub:
                raise ValueError(f"purgatorio: stage {node} isn't in Canto {sub} (its stages are {sub}01, {sub}02...)")
            story = {k: [st[k]] for k in ("enter", "exit") if st.get(k)}
            scenes = fight_scene_ids(f)
            if scenes:                       # mid-battle scenes, as the game's own stages carry them
                story["others"] = [{"phase": "AFTER_ROUND_END", "storyIndex": i, "storyID": sid}
                                   for i, sid in enumerate(scenes)]
            waves = [dict(w, unitList=[dict(u, unitID=helpers.focus_id(u["unitID"])) for u in w["unitList"]]) for w in waves]
            stages[node] = dict({helpers.CLONE: PG_BASE_STAGE, "waveList": waves,
                                 "stageType": "Abnormality", "isBatonPassOn": "TRUE",
                                 "stageScriptList": [FOCUS_SCRIPTS.get(x, x) for x in exp.get("stageScriptList") or (["Normal"] if scenes else [])],
                                 "participantInfo": exp.get("participantInfo", {"min": 1, "max": 7}),
                                 "staminaCost": 0, "rewardList": [], "questlist": [], "stageLevel": st.get("level", 60),
                                 "recommendedLevel": st.get("level", 60), "turnLimit": 99},
                                **({"story": story} if story else {"story": helpers.DROP}))
            nodes.append({"nodeId": node, "stageId": node, "posx": 900 + 1500 * n, "posy": 1007 if n % 2 else 935,
                          "upper": 1 if n % 2 == 0 else 0, "stageNodeType": "NORMAL"})
        if not nodes:
            continue
        chapters.append({"id": sub, "illustSprName": str(c.get("illust", "107")), "region": region,
                         "sprName": c.get("sprName", "chapter7"), "subChapterNumber": str(c.get("number", len(chapters) + 1)),
                         "mapSizeRow": 1, "mapSizeColoumn": max(2, len(nodes)), "unlockCondition": {"unlockCode": sub},
                         "stageNodeList": nodes, "nextMainchapterid": part, "nextSubchapterid": 0, "lastnodeid": -1,
                         "voiceBank": c.get("voiceBank", "Ch7")})
        ui.append({"chapterId": part, "subchapterId": sub, "type": "MAIN"})
    if not chapters:
        return {}
    for this, nxt in zip(chapters, chapters[1:]):  # one Canto leads to the next, as Inferno's do
        this["nextSubchapterid"] = nxt["id"]
    return {"part": {part: {helpers.CLONE: 1, "sprName": spec.get("banner", "Part1"), "subchapterList": chapters,
                            "subchapterUIList": ui}},
            "battle-story": stages}


def focus_records(record_edits, unit_of, phases=()):
    """The units a part's focused stages field: {"abnormality-unit": {...}, "abnormality-part": {...}},
    from the fights' finished enemies (kits, passives and all). unit_of(enemy id) is the game unit an
    enemy was copied from; phases: the fights' phase_lines(), whose later skills the unit must know."""
    enemies, out = record_edits.get("enemy", {}), {"abnormality-unit": {}, "abnormality-part": {}}
    wanted = {int(u["unitID"]) + 10000 for st in record_edits.get("battle-story", {}).values()
              if st.get("stageType") == "Abnormality" for w in st["waveList"] for u in w["unitList"]}
    for i in sorted(wanted):
        base = unit_of(i)
        if base is None or i not in enemies:
            raise ValueError(f"enemy {i}: no record to make a focused encounter of")
        rec = dict(copy.deepcopy(base), id=i)
        helpers.set_fields(rec, enemies[i])
        unit, part = helpers.focused(rec, [b for p in phases if p["unit"] == i for _, b in p["skills"]])
        out["abnormality-unit"].update(unit)
        out["abnormality-part"].update(part)
    return out if wanted else {}


def stage_nodes(spec, fights):
    """{fight key: [its Purgatorio stages' nodes]} - a fight can be split over several stages."""
    out = {}
    for c in spec.get("cantos") or []:
        for st in c.get("stages") or []:
            if st["fight"] in fights:
                out.setdefault(st["fight"], []).append(int(st["node"]))
    return out


def stage_music(spec, fights):
    """{node: its own song} for the Purgatorio stages that play one (a stage's "music": {"file"});
    the others play their fight's."""
    out = {}
    for c in spec.get("cantos") or []:
        for st in c.get("stages") or []:
            if st["fight"] in fights and isinstance(st.get("music"), dict) and st["music"].get("file"):
                out[str(int(st["node"]))] = dict(st["music"])
    return out


def scene_songs(spec):
    """{scene id: {"file", "keep"}} - the songs a part's scenes play (spec "scene_songs"; "keep": the song
    stays the fight's music after a mid-battle scene)."""
    out = {}
    for sid, song in (spec.get("scene_songs") or {}).items():
        if (re.fullmatch(r"[A-Za-z0-9_-]{1,40}", sid) and isinstance(song, dict) and isinstance(song.get("file"), str)
                and re.fullmatch(r"[A-Za-z0-9_-]{1,60}\.(ogg|mp3|wav|flac)", song["file"])):
            out[sid] = {"file": song["file"], "keep": bool(song.get("keep"))}
    return out


def purgatorio_texts(spec, fights):
    """The text the game shows for Purgatorio (the client patch writes it into the game's tables):
    [(table, id, field, value)] - the part's title, each Canto's lines, each stage's title/place/desc.
    A Canto whose stages are all left out (purgatorio_records) has no words either."""
    part, region = int(spec["part"]), spec.get("region", "p")
    out = [("part", f"part_{part}", "parttitle", spec.get("title", "Purgatorio"))]
    for c in spec.get("cantos") or []:
        mine = [st for st in c.get("stages") or [] if st["fight"] in fights]
        if not mine:
            continue
        for k in ("company", "area", "chapter", "chapterNumber", "chaptertitle", "timeline"):
            if c.get(k):
                out.append(("chapter", f"chapter_{region}_{int(c['subchapter'])}", k, str(c[k])))
        for st in mine:
            for k in ("title", "place", "desc"):
                if st.get(k):
                    out.append(("node", str(int(st["node"])), k, st[k]))
    return out


NEUTRAL_RESIST = {"atkResistList": [{"type": t, "value": 1} for t in ("SLASH", "PENETRATE", "HIT")],
                  "attributeResistList": [{"type": t, "value": 1} for t in
                                          ("CRIMSON", "SCARLET", "AMBER", "SHAMROCK", "AZURE", "INDIGO", "VIOLET", "WHITE", "BLACK")]}


def boss_of_its_own(kit):
    """A fight's boss copied from some unit of the game's (its "=clone": a T Corp. collector from the
    Time-Killing Time event, say) keeps that unit's company, passives and resistances unless told:
    a kit with "own": true gets none of them - no association, only the passives its kit names
    ("passives": [ids]), its own resistances ("resist": {"SLASH": 0.8, "AZURE": 1.5, ...}, the rest 1)."""
    resist = copy.deepcopy(NEUTRAL_RESIST)
    for t, v in (kit.get("resist") or {}).items():
        for lst in resist.values():
            for r in lst:
                if r["type"] == t:
                    r["value"] = v
    return {"associationList": [], "passiveSet": {"passiveIdList": list(kit.get("passives") or [])},
            "resistInfo": resist, "unitKeywordList": list(kit.get("keywords") or ["SMALL"])}


def standings_spec():
    """skins.json "standings": {model code: {"name", "nick", "file", "color", "bottom", "head", "scale"}} -
    story characters of our own (Angela, Roland, Ayin...), for the game's story player."""
    with resources.files("limbus_skins").joinpath("data/skins.json").open(encoding="utf-8") as f:
        return json.load(f).get("standings") or {}


def standing_records(spec):
    """The game's scenario-asset records for our story characters (its story player reads its
    names, name tags and where each one stands from them; the client patch gives the picture)."""
    out = []
    for code, c in sorted(spec.items()):
        if not re.fullmatch(r"pg_[a-z0-9_]{1,40}", code):
            raise ValueError(f"standing {code}: a code of ours is pg_<letters>")
        head = standing_head(c)
        out.append({"name": code, "krname": c["name"], "jpname": c["name"], "enname": c["name"], "fileName": code,
                    "nickName": c.get("nick", ""), "jpNickName": c.get("nick", ""), "enNickName": c.get("nick", ""),
                    "staringSide": c.get("side", ""), "headPosX": float(head[0]), "headPosY": float(head[1]),
                    "bottomYPos": float(c.get("bottom", STAND_BOTTOM)), "scale": float(c.get("scale", 1.0)),
                    "portraitSpritePath": "", "nameTagColor": c.get("color", "#8a8a8a"), "nameFontColor": "",
                    "cropForLog": [], "bloodDust": {}, "autoGlitch": {}})
    return out


# The game draws a story standing as a page 2048 tall whatever its pixels (StandingAsset._pngHeight),
# keeping its shape; its own Sinners stand on the page's foot, head to toe about 70% of it (Yi Sang
# 1426, Faust 1404, Heathcliff 1487 of 2048), so the scene shows them to the thigh above the text box.
STAND_PAGE = 2048
STAND_FIGURE = 0.70
STAND_FOOT = 8            # the page's pixels under the feet (2048 scale)
STAND_BOTTOM = 10         # bottomYPos, as the Sinners' (10-20)


def standing_head(c):
    """Where the head is on the page, from its middle (2048 scale): the face's emotion bubble and the
    scene's focus. A head is about 9% of the figure down from its top."""
    if c.get("head"):
        return [float(c["head"][0]), float(c["head"][1])]
    top = STAND_FOOT + STAND_FIGURE * STAND_PAGE
    return [0.0, round(top - 0.09 * STAND_FIGURE * STAND_PAGE - STAND_PAGE / 2)]


def standing_page(img, top=None):
    """A picture of a whole figure (head to toe, any size) laid out as the game's standings are: the
    figure STAND_FIGURE of the page's height from its head (top: that row of the picture; else the
    first row as wide as a head - a spear or a scythe over it doesn't count), feet on the foot,
    centred. Kept at its own pixels (only a page past 2048 is scaled down)."""
    from PIL import Image
    img = img.crop(img.getbbox() or (0, 0, img.width, img.height))
    if top is None:
        a = img.getchannel("A")
        need = max(10, img.width // 20)
        top = next((y for y in range(img.height) if sum(a.crop((0, y, img.width, y + 1)).histogram()[129:]) >= need), 0)
    body = max(1, img.height - int(top))
    page_h = round(body / STAND_FIGURE)
    foot = round(STAND_FOOT * page_h / STAND_PAGE)
    page_h = max(page_h, img.height + foot)              # what pokes over the head stays on the page
    page_w = img.width + 2 * max(8, img.width // 20)
    page = Image.new("RGBA", (page_w, page_h), (0, 0, 0, 0))
    page.alpha_composite(img, ((page_w - img.width) // 2, page_h - foot - img.height))
    if page_h > STAND_PAGE:
        k = STAND_PAGE / page_h
        page = page.resize((max(1, round(page_w * k)), STAND_PAGE), Image.LANCZOS)
    return page


def build_standings(spec, data_dir, out, log=print):
    """Each story character's picture (data_dir/standings/src/<file>, a whole figure) into
    out/<code>.pic as a standing page (standing_page), as the client patch reads it; a green one
    ("green": true) recoloured like Greencliff. Returns [(code, file name, ...)] built and the codes
    left out (no picture)."""
    from PIL import Image
    os.makedirs(out, exist_ok=True)
    done, missing = [], []
    for code, c in sorted(spec.items()):
        src = story_asset(data_dir, "standings", "src", c["file"])
        if not os.path.isfile(src):
            missing.append(code)
            continue
        with Image.open(src) as img:
            img = img.convert("RGBA")
            if c.get("green"):
                from . import tint
                img = tint.colorize(img, {"hue": 84, "saturation": 0.5, "lightness": 0.3, "highlight": 150})
            img = standing_page(img, c.get("top"))
            with open(os.path.join(out, code + ".pic"), "wb") as f:
                f.write(covers.rgba_file(img))
        head = standing_head(c)
        done.append((code, code + ".pic", c["name"], c.get("nick", ""), c.get("color", "#8a8a8a"),
                     float(c.get("bottom", STAND_BOTTOM)), head[0], head[1], float(c.get("scale", 1.0)), c.get("side", "")))
    return done, missing


def story_asset(data_dir, *parts):
    """A story asset (a story's folder, a standing or background picture): this machine's own
    (data_dir/...), else the copy limbus-skins ships (data/..., put there at release: never in git),
    else the path it would have here (so a missing one is reported as missing)."""
    mine = os.path.join(data_dir, *parts)
    if os.path.exists(mine):
        return mine
    parts_ = [p for p in parts if p != "src"]
    shipped = resources.files("limbus_skins").joinpath("data", *parts_)
    return str(shipped) if shipped.is_file() or shipped.is_dir() else mine


def backgrounds_spec(data_dir=None):
    """skins.json "backgrounds": {name: {"scenes": [scenario id prefixes], "map": {the game's background
    a script names: our picture}, "default": our picture}} - while one of those scenes plays, the
    client patch hands the story player our pictures instead (Ayin's stage: Keter's floor). The data
    folder's local-skins.json may add its own (the shipped ones win a name both have)."""
    with resources.files("limbus_skins").joinpath("data/skins.json").open(encoding="utf-8") as f:
        out = json.load(f).get("backgrounds") or {}
    try:
        with open(os.path.join(data_dir, "local-skins.json"), encoding="utf-8") as f:
            local = json.load(f).get("backgrounds") if data_dir else None
    except (OSError, ValueError, TypeError):
        local = None
    return {**(local if isinstance(local, dict) else {}), **out}


def build_backgrounds(spec, data_dir, out):
    """Each background picture (data_dir/backgrounds/src/<file>, or <data dir>/<"dir">/<file> - the
    copy shipped in data/<"dir"> else) into out/<file stem>.pic (<name>_<stem>.pic from a "dir");
    returns the client's lines [(scene prefix, the game's name or "*", file)] and the pictures missing."""
    from PIL import Image
    os.makedirs(out, exist_ok=True)
    lines, missing, made = [], [], set()
    for name, b in sorted(spec.items()):
        folder = b.get("dir")
        if folder is not None and not re.fullmatch(r"[a-z]+(/[a-z0-9_-]+){0,3}", folder):
            raise ValueError(f"background {name}: dir {folder!r} isn't one")
        pairs = list((b.get("map") or {}).items()) + ([("*", b["default"])] if b.get("default") else [])
        for game_name, file in pairs:
            if not (game_name == "*" or re.fullmatch(r"[A-Za-z0-9_. -]{1,80}", game_name)) or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}\.png", file):
                raise ValueError(f"background {name}: {game_name!r} -> {file!r} isn't one")
            src = story_asset(data_dir, *(folder.split("/") if folder else ("backgrounds", "src")), file)
            if not os.path.isfile(src):
                missing.append(file)
                continue
            pic = (f"{name}_" if folder else "") + file[:-4] + ".pic"
            if pic not in made:
                with Image.open(src) as img:
                    img = img.convert("RGBA")
                    if img.width < 1920:             # as big as the game's own (1920x1080): a smaller one may be drawn small
                        img = img.resize((1920, max(1, round(img.height * 1920 / img.width))), Image.LANCZOS)
                    if max(img.size) > 2048:
                        img.thumbnail((2048, 2048))
                    with open(os.path.join(out, pic), "wb") as f:
                        f.write(covers.rgba_file(img))
                made.add(pic)
            for prefix in b.get("scenes") or []:
                if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", prefix):
                    lines.append((prefix, game_name, pic))
    return lines, sorted(set(missing))


def shares_static(skin):
    """Built into the one shared static-data file (helpers, boss skins, identities of our own, and
    kits: an identity's moves and text, its body left as it is - for a body mod's character)."""
    return skin["kind"] in ("helper", "identity", "boss", "kit", "fight", "rule", "dress")


def boss_form(key, skin, boss=()):
    """Does the skin wear its boss's own body and skills (helpers.boss_moveset)? Boss skins always do,
    and so does an identity of our own with a "source" (an ally: the boss as a new identity); a
    repaint of a boss does with boss on - and then its repainted body isn't built or swapped in."""
    return (skin["kind"] == "boss" or (skin["kind"] == "identity" and bool(skin.get("source")))
            or (skin["kind"] == "repaint" and key in boss and bool(skin.get("source"))))


def card_identity(skin):
    """Whose card pictures a skin's "card" art redraws: an identity of our own shows its art
    folder's (or its base's), any other skin its own identity's."""
    if skin["kind"] == "identity":
        return skin.get("folder") or skin["base"]
    return skin["identity"]


def _card_art(skin, data_dir):
    return cards.load_art(cards.art_dir(data_dir, skin["card"]))


def head_recipe(name):
    with resources.files("limbus_skins").joinpath(f"data/heads/{name}").open(encoding="utf-8") as f:
        return json.load(f)


def _head(skin, data_dir):
    """The skin's head recipe, with its art: the player's own (limbus-skins art), else the one
    shipped with limbus-skins."""
    if not skin.get("head"):
        return None
    recipe = head_recipe(skin["head"])
    mine = art.head_art(data_dir, skin["key"])
    if mine:
        recipe["art"] = {"image_path": mine}
        recipe["width"] = recipe.get("own_width", recipe.get("width", 1.9))
    return recipe


STORY_WHEN = ("start", "half", "one", "fuse", "enter", "pray")   # enter: that enemy appearing; pray: its prayers begin (a scene)
VOICE_FILE = re.compile(r"[a-z0-9-]{1,60}")


def story_pictures(s, out):
    """A fight's story, ready for the client patch: each picture (limbus-skins' own
    data/art/<fight>/<picture>.png) written into out/story/ as the patch reads it. Returns the
    manifest's lines [{"when", "unit", "file"}]; ValueError for a line that isn't one."""
    from PIL import Image
    lines, written = [], set()
    shown = s.get("pictures", True) is not False   # "pictures": false - the moments (a fusion) without pictures
    for line in s.get("story") or []:
        if line.get("voice") is not None:          # a recorded line, said over the fight at that moment
            when, unit, v = line.get("when"), line.get("unit", 0), line.get("voice")
            if when not in STORY_WHEN or not isinstance(unit, int) or (unit > 0) != (when in ("half", "one", "enter", "pray")) \
                    or not isinstance(v, str) or not VOICE_FILE.fullmatch(v):
                raise ValueError(f"story line {line} isn't one (when, unit for half/one/enter, voice)")
            src = next((p for p in (story_asset(os.path.dirname(os.path.dirname(out)), "voices", "fight", v + e)
                                    for e in (".ogg", ".mp3", ".wav")) if os.path.isfile(p)), None)
            if src is None:
                continue                           # not recorded on this machine nor shipped: the moment stays quiet
            name = f"{s['key']}-{v}{os.path.splitext(src)[1]}"
            os.makedirs(os.path.join(out, "story"), exist_ok=True)
            shutil.copyfile(src, os.path.join(out, "story", name))
            lines.append({"when": when, "unit": unit, **({"phase": line["phase"]} if line.get("phase") else {}), "file": name})
            continue
        if line.get("scene") is not None:          # a story scene, played by the game's own story player in the fight
            when, unit, sid = line.get("when"), line.get("unit", 0), line.get("scene")
            if when not in STORY_WHEN or not isinstance(unit, int) or (unit > 0) != (when in ("half", "one", "enter", "pray")) \
                    or not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", sid):
                raise ValueError(f"story line {line} isn't one (when, unit for half/one, scene id)")
            src = story_asset(os.path.dirname(os.path.dirname(out)), "stories", sid)
            if not all(os.path.isfile(os.path.join(src, f)) for f in ("text.json", "effect.json")):
                raise ValueError(f"story scene {sid} isn't written (stories/{sid}/text.json, effect.json)")
            dst = os.path.join(out, "scenes", sid)
            os.makedirs(dst, exist_ok=True)
            for f in ("text.json", "effect.json"):
                with open(os.path.join(src, f), encoding="utf-8-sig") as a:
                    doc = json.load(a)
                if not isinstance(doc.get("dataList"), list):
                    raise ValueError(f"story scene {sid}/{f} has no dataList")
                with open(os.path.join(dst, f), "w", encoding="utf-8") as b:
                    json.dump(doc, b, ensure_ascii=False)
            lines.append({"when": when, "unit": unit, **({"phase": line["phase"]} if line.get("phase") else {}), "file": "@" + sid})
            continue
        when, unit, pic = line.get("when"), line.get("unit", 0), line.get("picture")
        if when not in STORY_WHEN or not isinstance(unit, int) or (unit > 0) != (when in ("half", "one", "enter", "pray")) \
                or not isinstance(pic, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", pic):
            raise ValueError(f"story line {line} isn't one (when, unit for half/one, picture)")
        if not shown:
            lines.append({"when": when, "unit": unit, **({"phase": line["phase"]} if line.get("phase") else {}), "file": "-"})
            continue
        name = f"{s['key']}-{pic}.pic"
        if name not in written:
            src = resources.files("limbus_skins").joinpath(f"data/art/{s['key']}/{pic}.png")
            if not src.is_file():
                raise ValueError(f"story picture {pic}.png isn't in this copy of limbus-skins")
            os.makedirs(os.path.join(out, "story"), exist_ok=True)
            with src.open("rb") as f, Image.open(f) as img:
                if max(img.size) > 4096:
                    raise ValueError(f"story picture {pic}.png is larger than 4096 pixels")
                data = covers.rgba_file(img)
            with open(os.path.join(out, "story", name), "wb") as f:
                f.write(data)
            written.add(name)
        lines.append({"when": when, "unit": unit, **({"phase": line["phase"]} if line.get("phase") else {}), "file": name})
    return lines


def intro_cards(s, out):
    """A fight's bosses' entrances ("intros": {enemy id: {"bundle", "prefab", "pose", "name", "line",
    "sin"}}): each one's title card written into out/story/. Returns the manifest's
    [{"unit", "file"}]; a pose not in this copy of limbus-skins skips that card."""
    from . import intros, lor
    from .motion import NEUTRAL, SIN_RGB
    lines = []
    for unit, c in sorted((s.get("intros") or {}).items()):
        got = lor.shipped_poses(c["bundle"], c["prefab"], None) or {}
        if c.get("pose") not in got:
            continue
        img = intros.card(got[c["pose"]][0], c["name"], c.get("line", ""), SIN_RGB.get(c.get("sin", ""), NEUTRAL))
        name = f"intro-{int(unit)}.pic"
        os.makedirs(os.path.join(out, "story"), exist_ok=True)
        with open(os.path.join(out, "story", name), "wb") as f:
            f.write(covers.rgba_file(img))
        lines.append({"unit": int(unit), "file": name})
    return lines


SINNERS = ("Yi Sang", "Faust", "Don Quixote", "Ryoshu", "Meursault", "Hong Lu", "Heathcliff", "Ishmael", "Rodion",
           "Sinclair", "Outis", "Gregor")


def _spoken(t, most):
    return re.sub(r"[\x00-\x1f<>\s]+", " ", str(t)).strip()[:most]


def opening_lines(s):
    """A fight's opening ("opening": {"unit", "music_at", "lines": [{"who", "says", "at"}]}): lines its
    boss's first round starts with, spoken in the battle's dialogue "at" ms in, the fight's first track
    from its start beneath them and its second "music_at" ms in (0: never). Returns the manifest's
    [{"unit", "music_at", "at", "who", "says"}]."""
    o = s.get("opening")
    if not o:
        return []
    unit, music_at = int(o["unit"]), int(o.get("music_at", 0))
    return [{"unit": unit, "music_at": music_at, "at": int(l.get("at", 0)), "who": _spoken(l["who"], 64),
             "says": _spoken(l.get("says") or "...", 400)} for l in o.get("lines") or []]


def battle_lines(s):
    """A fight's lines in battle ("lines": [{"unit", "when", "who", "says"}]): said in the battle's
    dialogue box, each once a wave, when its unit reaches a moment - "when" is "round <n>" (its nth
    round starts), "hp <n>" (down to n% of its max HP) or "skill <id>" (it uses that skill). Returns the
    manifest's [{"unit", "cue", "n", "who", "says"}]."""
    out = []
    for l in s.get("lines") or []:
        cue, _, n = str(l.get("when", "")).strip().partition(" ")
        if cue not in ("round", "hp", "skill") or not n.strip().isdigit():
            raise ValueError(f"lines: {l.get('when')!r} is not round <n>, hp <n> or skill <id>")
        n = int(n)
        if n <= 0 or (cue == "hp" and n > 100):
            raise ValueError(f"lines: {l.get('when')!r} is out of range")
        out.append({"unit": int(l["unit"]), "cue": cue, "n": n, "who": _spoken(l["who"], 64),
                    "says": _spoken(l.get("says") or "...", 400)})
    return out


def box_sheet(path):
    """An animated box (a .gif) as one sheet: (picture, frames, columns, ms a frame). Its frames at their own
    pixels (a gif saved 4x is shrunk back), left to right and top to bottom, at one steady pace - a frame
    held longer is there again and again, the last one once: it stays."""
    from PIL import Image, ImageChops
    frames, times = [], []
    with Image.open(path) as gif:
        for k in range(getattr(gif, "n_frames", 1)):
            gif.seek(k)
            frames.append(gif.convert("RGBA"))
            times.append(max(10, int(gif.info.get("duration") or 0)))
    w, h = frames[0].size
    for k in range(8, 1, -1):
        if w % k == 0 and h % k == 0 and all(
                ImageChops.difference(f.resize((w // k, h // k), Image.NEAREST).resize((w, h), Image.NEAREST), f).getbbox(alpha_only=False) is None
                for f in (frames[0], frames[-1])):
            frames = [f.resize((w // k, h // k), Image.NEAREST) for f in frames]
            break
    step = math.gcd(*times[:-1]) if len(times) > 1 else times[0]
    played = [f for f, t in zip(frames[:-1], times) for _ in range(t // step)] + frames[-1:]
    if len(played) > 255:
        raise ValueError(f"{os.path.basename(path)}: {len(played)} frames at {step} ms - 255 at most")
    w, h = frames[0].size
    columns = min(8, len(played))
    sheet = Image.new("RGBA", (w * columns, h * -(-len(played) // columns)))
    for k, f in enumerate(played):
        sheet.paste(f, (k % columns * w, k // columns * h))
    return sheet, len(played), columns, step


def prayer_lines(s, out=None, data_dir=None):
    """A fight's prayers ("prayers": {"unit", "after", "damage", "kill_at_ms", "sinners": [name, or
    {"name", "says", "picture", "box"}]}): a boss that falls only to them - once it has lost "after" HP, each
    sinner prays in turn, each "damage" HP off it, the last one ending it "kill_at_ms" after the first.
    A sinner with a "picture" (under <data dir>/art) gets a card, "<NAME> CASTED PRAYER" on it, written
    into out/story/ and shown in place of the spoken line; with a "box" (a .gif there), the gif plays at the
    middle right of the screen as the damage lands. Returns the manifest's
    [{"unit", "after", "damage", "who", "says", "gap"[, "file"[, "box": [frames, columns, ms a frame]]]}]."""
    p = s.get("prayers")
    if not p:
        return []
    unit, after, damage = int(p["unit"]), int(p["after"]), int(p["damage"])
    names = [x if isinstance(x, dict) else {"name": x} for x in (p.get("sinners") or SINNERS)]
    gap = round(int(p["kill_at_ms"]) / max(1, len(names) - 1)) if p.get("kill_at_ms") else 0

    clean = _spoken
    lines = []
    for k, who in enumerate(names):
        name = clean(who["name"], 64)
        line = {"unit": unit, "after": after, "damage": damage, "who": name,
                "says": clean(who.get("says") or "...", 400), **({"gap": gap} if gap else {})}
        rel = str(who.get("box") or who.get("picture") or "")
        path = os.path.join(data_dir, "art", *rel.replace("\\", "/").split("/")) if rel and data_dir and out else ""
        if path and ".." not in rel and os.path.isfile(path):
            from PIL import Image
            from . import intros
            file = f"prayer-{unit}-{k}.pic"
            os.makedirs(os.path.join(out, "story"), exist_ok=True)
            if who.get("box"):
                card, *line["box"] = box_sheet(path)
            else:
                with Image.open(path) as art:
                    card = intros.prayer_card(name, art)
            with open(os.path.join(out, "story", file), "wb") as f:
                f.write(covers.rgba_file(card))
            line["file"] = file
        lines.append(line)
    return lines


def skill_sounds(s, out):
    """A fight's enemies' own sounds (the kits' "sounds": {move: Lobotomy Corporation clip name}),
    read from the player's own Lobotomy Corporation install into out/story/. Returns the
    manifest's [{"skill", "file"}]; none at all without the game installed."""
    from . import lobcorp
    wanted = s.get("_sounds") or {}
    got = lobcorp.sounds(set(wanted.values()))
    lines = []
    for sid, clip in sorted(wanted.items()):
        if clip in got:
            name = f"sound-{sid}.wav"
            os.makedirs(os.path.join(out, "story"), exist_ok=True)
            with open(os.path.join(out, "story", name), "wb") as f:
                f.write(got[clip])
            lines.append({"skill": sid, "file": name})
    return lines


def page_art(arts, data_dir=None):
    """{art: where its picture is} for the Ruina pages named: the wheel's own (data/art/pages), else
    the player's (<data dir>/art/pages), taken from their own Library of Ruina's page artwork the
    first time (lor.card_art) and kept there - never shipped. A page found nowhere isn't listed."""
    out, missing = {}, []
    for art in arts:
        if not re.fullmatch(r"[A-Za-z0-9_]{1,60}", art):
            raise ValueError(f"page {art} isn't a page's name")
        src = resources.files("limbus_skins").joinpath(f"data/art/pages/{art}.png")
        mine = os.path.join(data_dir, "art", "pages", f"{art}.png") if data_dir else None
        if src.is_file():
            out[art] = src
        elif mine and os.path.isfile(mine):
            out[art] = mine
        elif mine:
            missing.append(art)
    if missing:
        from . import lor
        for art, img in lor.card_art(missing).items():
            mine = os.path.join(data_dir, "art", "pages", f"{art}.png")
            os.makedirs(os.path.dirname(mine), exist_ok=True)
            img.save(mine + ".part", "PNG")
            os.replace(mine + ".part", mine)
            out[art] = mine
    return out


def page_frames(s, out, data_dir=None):
    """Ruina pages (a fight's kits' "pages", an identity's own: page_art), each written into
    out/story/ as the frames of its burning - or the line it says ("says": a speech bubble). Returns the manifest's [{"skill", "frames", "stem"}]."""
    from PIL import Image
    from . import pages
    lines = []
    found = page_art(sorted({art for art, _ in (s.get("_pages") or {}).values()}), data_dir)
    for sid, (art, sin) in sorted((s.get("_pages") or {}).items()):
        src = found.get(art)
        if src is None:
            continue                                # not in this copy: that skill shows none
        with (open(src, "rb") if isinstance(src, str) else src.open("rb")) as f, Image.open(f) as img:
            frames = pages.burn(pages.face(img, sin))
        os.makedirs(os.path.join(out, "story"), exist_ok=True)
        for k, fr in enumerate(frames):
            with open(os.path.join(out, "story", f"page-{sid}-{k}.pic"), "wb") as f:
                f.write(covers.dxt5_file(fr))
        lines.append({"skill": sid, "frames": len(frames), "stem": f"page-{sid}"})
    for sid, words in sorted((s.get("_says") or {}).items()):   # a line spoken instead of a page
        if sid in (s.get("_pages") or {}):
            continue
        frames = pages.bubble(str(words)[:40])
        os.makedirs(os.path.join(out, "story"), exist_ok=True)
        for k, fr in enumerate(frames):
            with open(os.path.join(out, "story", f"page-{sid}-{k}.pic"), "wb") as f:
                f.write(covers.dxt5_file(fr))
        lines.append({"skill": sid, "frames": len(frames), "stem": f"page-{sid}"})
    return lines


def failure(data_dir, key, e):
    """What to say of an error building key; one that isn't a refusal of ours has its traceback
    kept (build-errors.log), since the message alone won't say where it was."""
    if not isinstance(e, (repaint.RepaintError, ownbody.OwnBodyError, cards.CardError, covers.CoverError)):
        import time
        import traceback
        try:
            with open(os.path.join(data_dir, "build-errors.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {key}\n"
                        + "".join(traceback.format_exception(type(e), e, e.__traceback__)) + "\n")
        except OSError:
            pass
    return str(e) or type(e).__name__


def _write(out_dir, cache, stock_path, raw):
    """Forge raw to the stock bundle's CRC and write it where the stock file sits."""
    with open(stock_path, "rb") as f:
        stock = f.read()
    forged = bundle.forge(raw, bundle.crc(stock))
    rel = os.path.relpath(os.path.dirname(stock_path), cache)
    if rel.startswith("..") or os.path.isabs(rel):
        raise OSError(f"{stock_path} is not inside the game's cache {cache}")
    dst = os.path.join(out_dir, "files", rel)
    os.makedirs(dst, exist_ok=True)
    path = os.path.join(dst, "__data")          # put in place whole: a session's modcache may link to
    with open(path + ".tmp", "wb") as f:        # the file there now, and the game read it
        f.write(forged)
    os.replace(path + ".tmp", path)
    info = os.path.join(os.path.dirname(stock_path), "__info")
    if os.path.exists(info):
        shutil.copyfile(info, os.path.join(dst, "__info"))
    return rel


BODY = ".body"


SHIPPED_MODS = resources.files("limbus_skins").joinpath("data", "mods")


def mods_dir(data_dir):
    """Where the player keeps cache mods, one folder each with files/<bundle>/<version>/__data
    (as limbus-ps's mods.sh imports them): LIMBUS_SKINS_MODS, else <data dir>/mods."""
    return os.environ.get("LIMBUS_SKINS_MODS") or os.path.join(data_dir, "mods")


def body_names(built_root, key):
    """The appearance names of the bodies a skin got (built/<key>.body)."""
    with open(os.path.join(built_root, key + BODY, "manifest.json"), encoding="utf-8") as f:
        return [b["appearance"] for b in json.load(f)["bodies"]]


def dress_fight(fight, skins, made):
    """A fight's enemies that are identities of ours: each kit's "wears" lists them, the wanted one
    first; the first that got its body (made) lends it and its skills. Edits the fight; returns why it
    can't be had when none did (its enemies would have no body: the fight would freeze)."""
    for e, kit in (fight.get("kits") or {}).items():
        names = kit.get("wears")
        if not names:
            continue
        key = next((k for k in names if made.get(k)), None)
        if key is None:
            return f"needs {' or '.join(names)} on (and built): its enemies are them"
        rec = fight["records"]["enemy"][e]
        if rec.get("appearance") not in made[key]:
            rec["appearance"] = made[key][0]
        if kit.get("skills_of"):
            kit["skills_of"] = skins[key]["identity"]
    return None


def mods_needed(skin):
    """The mods/ folders a skin can't be made without: ({folders of cache files}, {folders of poses})."""
    files, poses = set(), set()

    def look(x):
        if isinstance(x, dict):
            m = x.get("mod")
            if isinstance(m, dict) and isinstance(m.get("folder"), str):
                files.add(m["folder"])
            if x.get("bundle") == "mod" and isinstance(x.get("prefab"), str):
                poses.add(x["prefab"])
            for v in x.values():
                look(v)
        elif isinstance(x, list):
            for v in x:
                look(v)
    look(skin)
    return files, poses


def mod_root(root, folder):
    """A mod's folder: the player's own (root: their mods folder), else the copy limbus-skins ships with
    its makers' leave (data/mods: the Black Silence Elite Redux Rolands, zhumo's and MVsir's)."""
    mine, shipped = os.path.join(root, folder), os.path.join(str(SHIPPED_MODS), folder)
    return mine if os.path.isdir(mine) or not os.path.isdir(shipped) else shipped


def voices_there(skin, root):
    """The mods/ folder of the voices a skin brings is there (or it brings none)."""
    return not skin.get("voices") or os.path.isfile(os.path.join(mod_root(root, skin["voices"]), "voices", "voices.json"))


def mod_here(m, data_dir):
    """Is this mod ({"folder", ...}) in the player's mods folder?"""
    return bool(glob.glob(os.path.join(glob.escape(mod_root(mods_dir(data_dir), m["folder"])), "files", "*", "*", "__data")))


def silences_donor(s, data_dir):
    """Does s speak with a voice of its own here, or with none ("voiceless": true)? Its body then says
    none of its donor's lines (a mod's body may even say those of the enemy it was drawn over)."""
    if s["kind"] not in ("identity", "dress"):
        return False
    return s.get("voiceless") is True or bool(s.get("voices")) and voices_there(s, mods_dir(data_dir))


def lacking(skins, data_dir):
    """{skin: mod folder} for the skins made from someone else's mod that isn't on this machine. The
    mods are their makers' and not shipped, but for those limbus-skins carries with their leave (mod_root):
    without one its identity would wear the body of the
    identity it copies, and a fight would have enemies with no body at all."""
    root, out = mods_dir(data_dir), {}
    for k, s in skins.items():
        files, poses = mods_needed(s)
        gone = [f for f in sorted(files) if not glob.glob(os.path.join(glob.escape(mod_root(root, f)), "files", "*", "*", "__data"))]
        gone += [f for f in sorted(poses) if not lor.mod_poses_dir(f).joinpath("poses.json").is_file()
                 and not lor._shipped_dir(f).joinpath("poses.json").is_file()]
        if s["kind"] == "dress" and not voices_there(s, root):
            gone.append(s["voices"])
        if gone:
            out[k] = gone[0]
    return out


def art_picture(data_dir, rel):
    """The file of a "~art/..." picture: one in the player's own art folder."""
    if not rel.startswith("~art/"):
        raise ValueError(f"{rel!r}: a picture of the art folder is \"~art/...\"")
    return os.path.join(data_dir, "art", *rel.split("/")[1:])


def skill_icons(s, icons, picture, out, colour=None):
    """Write identity s's own skill icons ({"<nn>": a picture, found by picture()}) into its body's
    folder, for the client patch (client.skill_icons). Returns their file names."""
    from PIL import Image
    os.makedirs(os.path.join(out, "icons"))
    names = []
    for nn, rel in sorted(icons.items()):
        if not re.fullmatch(r"\d{2}", nn):
            raise ValueError(f"icons: {nn!r} - a skill's last two digits (its own id is <identity><nn>)")
        with Image.open(picture(rel)) as img:
            pic = img.convert("RGBA")
        if colour:
            pic = tint.colorize(pic, colour)
        names.append(f"{s['identity'] * 100 + int(nn)}.dxt")
        with open(os.path.join(out, "icons", names[-1]), "wb") as f:
            f.write(covers.dxt5_file(pic))
    return names


def buff_icons(icons, picture, out):
    """Write a buff's own icons ({"<buff keyword>": a picture, found by picture()}) into a body's folder, for the client patch
    (client.buff_icons). Returns their file names."""
    from PIL import Image
    os.makedirs(os.path.join(out, "bufficons"))
    names = []
    for kw, rel in sorted(icons.items()):
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", kw):
            raise ValueError(f"bufficons: {kw!r} isn't a buff keyword")
        with Image.open(picture(rel)) as img:
            pic = img.convert("RGBA")
        with open(os.path.join(out, "bufficons", kw + ".dxt"), "wb") as f:
            f.write(covers.dxt5_file(pic))
        names.append(kw + ".dxt")
    return names


def mod_body(s, data_dir, built_root, log=print):
    """Build identity s's own body from a cache mod the player has ("mod": {"folder", "body"}):
    the mod's file holding `body` (the appearance it was made for), under the identity's own
    appearance name - beside the game's body, which stays as the game has it. The mod is read
    from the player's own mods folder, else the copy limbus-skins carries (mod_root). Returns the name.
    "fit": ownbody.fit_kit's arguments, for a body playing another kit than its own. "tint":
    tint.body_pages's spec - its drawings recolored. "forms":
    [{"body", "word", "hp", "fit"}] - more of the mod's bodies, each the identity's own too, that it
    turns into below hp% of its HP (the lowest one passed wins). "fallback": the game's body shown
    if one of ours won't load."""
    m = s["mod"]

    def picture(rel):                                   # one of the mod's, or "~art/...": the player's own art folder
        if rel.startswith("~art/"):
            return art_picture(data_dir, rel)
        return os.path.join(mod_root(mods_dir(data_dir), m["folder"]), *rel.split("/"))

    files = sorted(glob.glob(os.path.join(mod_root(mods_dir(data_dir), m["folder"]), "files", "*", "*", "__data")))
    if not files:
        raise OSError(f"the mod {m['folder']} isn't in {mods_dir(data_dir)}")
    UnityPy = game.unitypy()
    where = {}                                          # body name -> the mod's file holding it
    for path in files:
        try:
            for body in repaint.bundle_assets(UnityPy.load(path)):
                where.setdefault(body.lower(), path)
        except Exception as e:                          # a file that isn't a bundle
            log(f"  {s['key']}: {os.path.relpath(path, mods_dir(data_dir))} skipped ({e})")
    word = s.get("name") or s["key"]
    wanted = [(m["body"], ownbody.appearance_name(s["identity"], word), m.get("fit"), None)]
    for f_ in m.get("forms") or []:
        hp = f_.get("hp")
        if not isinstance(hp, int) or not 1 <= hp <= 99:
            raise ValueError(f"forms: {f_.get('body')}: hp must be a percent, 1-99")
        wanted.append((f_["body"], ownbody.appearance_name(s["identity"], word + " " + f_.get("word", f_["body"])),
                       f_.get("fit"), hp))
    out = os.path.join(built_root, s["key"] + BODY)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    fallback = m.get("fallback") or s.get("source") or m["body"]
    bodies_, shifts_, notes = [], [], [f"from the mod {m['folder']}"]
    for body, name, fit, hp in wanted:
        path = where.get(body.lower())
        if path is None:
            raise ownbody.OwnBodyError(f"{body} isn't in the mod {m['folder']}")
        raw = ownbody.normalise(UnityPy.load(path).file.save(packer="none"))
        fit = dict(fit or {})
        if fit.get("paint"):                            # the mod's own loose drawings, read from its folder
            from PIL import Image
            jobs = []
            for job in (fit["paint"] if isinstance(fit["paint"], list) else [fit["paint"]]):
                pics = []
                for rel in job["frames"]:
                    with Image.open(os.path.join(mod_root(mods_dir(data_dir), m["folder"]), *rel.split("/"))) as img:
                        pics.append(img.convert("RGBA"))
                jobs.append(dict(job, frames=pics))
            fit["paint"] = jobs
        bundle = ownbody.own(raw, body, name, ownbody.fit_kit(fit.get("states"), fit.get("motions"), fit.get("replace"),
                                                              fit.get("redraw"), fit.get("timelines"), fit.get("paint"))
                             if fit else None, voiceless=silences_donor(s, data_dir))
        del raw
        if m.get("tint"):                               # the same drawings in another colour
            bundle, n_ = tint.body_pages(bundle, m["tint"])
            notes.append(f"{n_} pages recolored")
        with open(os.path.join(out, name + ".bundle"), "wb") as f:
            f.write(bundle)
        bodies_.append({"appearance": name, "file": name + ".bundle", "fallback": fallback})
        if hp is not None:
            shifts_.append({"from": bodies_[0]["appearance"], "to": name, "hp": hp})
            notes.append(f"below {hp}% HP: {name} ({body})")
    man = {"format": FORMAT, "kind": "body", "skins": [s["key"]], "notes": notes, "bodies": bodies_}
    if shifts_:
        man["shifts"] = shifts_
    if m.get("icons"):                                  # the mod's own skill icons: {"<nn>": its picture}
        man["icons"] = skill_icons(s, m["icons"], picture, out, m.get("tint"))
        notes.append(f"{len(man['icons'])} skill icons of the mod's")
    if m.get("bufficons"):                              # the mod's buff icons: {"<buff keyword>": its picture}
        man["bufficons"] = buff_icons(m["bufficons"], picture, out)
        notes.append(f"{len(man['bufficons'])} buff icons of the mod's")
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, indent=1)
    log(f"  ok   {s['key']}: its own body {bodies_[0]['appearance']}, from the mod {m['folder']}"
        + "".join(f", then {x['to']} below {x['hp']}% HP" for x in shifts_))
    return bodies_[0]["appearance"]


def voice_pack(s, data_dir, built_root):
    """A dress's or an identity's voice ("voices": a mods/ folder): its voices.json and the recordings it names, into
    built/<skin>.body/voices/, for the client patch (client.voice_packs). Returns what to say of it.
    voices.json: {"mute": true, "lines": {"<voice key, or the start of one>": ["a.ogg", ...]},
    "sp": {"at": -45, "files": [...]}, "skills": {"<skill id>": [...]}, "attacks": {the same: everyday skills,
    said only when it was quiet a while}} - several files: one at random each
    time. "voiceless" without a folder: every line of its sinner's is silenced. "{id}" in a key is the identity's; a skill is said by the identity it belongs to (<identity><nn>)."""
    folder = s.get("voices")
    if not folder or not voices_there(s, mods_dir(data_dir)):
        if s.get("voiceless") is not True:
            return ""
        path = os.path.join(built_root, s["key"] + BODY, "manifest.json")
        with open(path, encoding="utf-8") as f:
            man = json.load(f)
        man["voices"] = {"identity": s["identity"], "mute": True, "lines": {}, "skills": {}, "attacks": {}, "sp": None}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(man, f, indent=1)
        return "no voice"
    src = os.path.join(mod_root(mods_dir(data_dir), folder), "voices")
    with open(os.path.join(src, "voices.json"), encoding="utf-8") as f:
        doc = json.load(f)
    lines, sp = {k.replace("{id}", str(s["identity"])): v for k, v in (doc.get("lines") or {}).items()}, doc.get("sp") or {}
    spoken, everyday = ({k: v for k, v in (doc.get(kind) or {}).items() if re.fullmatch(r"[0-9]{7,9}", k) and int(k) // 100 == s["identity"]}
                        for kind in ("skills", "attacks"))
    names = [n for fs in [*lines.values(), *spoken.values(), *everyday.values()] for n in fs] + list(sp.get("files") or [])
    for k in lines:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", k):
            raise ValueError(f"voices.json: {k!r} isn't a voice key")
    for n in names:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}\.(ogg|mp3|wav)", n):
            raise ValueError(f"voices.json: {n!r} isn't a recording's name")
    if sp and not (isinstance(sp.get("at"), int) and -45 <= sp["at"] <= 45):
        raise ValueError("voices.json: sp's \"at\" is an SP, -45 to 45")
    out = os.path.join(built_root, s["key"] + BODY)
    os.makedirs(os.path.join(out, "voices"), exist_ok=True)
    for n in sorted(set(names)):
        shutil.copyfile(os.path.join(src, n), os.path.join(out, "voices", n))
    with open(os.path.join(out, "manifest.json"), encoding="utf-8") as f:
        man = json.load(f)
    man["voices"] = {"identity": s["identity"], "mute": bool(doc.get("mute")), "lines": lines, "skills": spoken, "attacks": everyday,
                     "sp": {"at": sp["at"], "files": sp["files"]} if sp.get("files") else None}
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, indent=1)
    return f"{len(set(names))} voice lines"


def own_body(s, skins, game_dir, cache, data_dir, built_root, log=print):
    """Build identity s's own body (built/<key>.body): its character's Library of Ruina drawings
    on its base's body, under its own appearance name (ownbody), or a cache mod's body (mod_body).
    Returns that name."""
    if s.get("mod"):
        return mod_body(s, data_dir, built_root, log)
    if s.get("mod_if") and mod_here(s["mod_if"], data_dir):     # a mod's body where the player has it
        return mod_body(dict(s, mod=s["mod_if"]), data_dir, built_root, log)
    src = skins[character(skins, s["key"])] if not s.get("lor") else s
    if not src.get("lor"):
        raise ValueError("a body of its own is drawn from Library of Ruina poses; its character has none")
    bodies, have = game.body_index(game_dir, cache, os.path.join(data_dir, "bodies.json"), log=log)

    def locate(b):
        if bodies.get(b) not in have:
            raise repaint.RepaintError(f"{b} is not in the game's cache")
        return have[bodies[b]]

    donor = game.boss_data(cache)[0][s["base"]]["appearance"]
    out = os.path.join(built_root, s["key"] + BODY)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)

    moves = s.get("moves") or src.get("moves") or {}
    sins = {f"S{n}": m["attributeType"] for n, m in moves.items() if n.isdigit() and m.get("attributeType")}

    def one(lor_spec, word):
        name = ownbody.appearance_name(s["identity"], word)
        lor_spec = dict(lor_spec, sins={**sins, **(lor_spec.get("sins") or {})})   # its hits glow its skills' sins
        raw, notes = repaint.repaint(donor, locate, lor=lor_spec, aura=src.get("aura"),
                                     effects=bool(lor_spec.get("effects", True)))
        findings = audit.body(locate(donor), raw, donor)
        if findings:
            raise repaint.RepaintError("audit: " + "; ".join(findings))
        with open(os.path.join(out, name + ".bundle"), "wb") as f:
            f.write(ownbody.own(raw, donor, name, voiceless=silences_donor(s, data_dir)))
        return name, notes

    word = s.get("name") or s["key"]
    name, notes = one(src["lor"], word)
    bodies_ = [{"appearance": name, "file": name + ".bundle", "fallback": donor}]
    man = {"format": FORMAT, "kind": "body", "skins": [s["key"]], "notes": notes, "bodies": bodies_}
    ev = s.get("evolves") or {}
    if ev.get("lor"):                               # what it becomes mid-fight: a second body of its own
        hp = ev.get("hp", 50)
        on = ev.get("skills")                       # or the first time it uses one of these skills (n: its own nn)
        if on is not None and not (isinstance(on, list) and on and all(isinstance(n, int) and 1 <= n <= 99 for n in on)):
            raise ValueError("evolves: skills must be a list of skill numbers (1-99)")
        if on is None and (not isinstance(hp, int) or not 1 <= hp <= 99):
            raise ValueError("evolves: hp must be a percent, 1-99")
        later, more = one(ev["lor"], word + " " + (ev.get("word") or "Evolved"))
        bodies_.append({"appearance": later, "file": later + ".bundle", "fallback": donor})
        if on is None:
            man["shift"] = {"from": name, "to": later, "hp": hp}
            man["notes"] = notes + [f"below {hp}% HP: {later} ({more[0] if more else 'drawn'})"]
        else:
            man["shifts"] = [{"from": name, "to": later, "skill": s["identity"] * 100 + n} for n in on]
            man["notes"] = notes + [f"on its first skill: {later} ({more[0] if more else 'drawn'})"]
    if s.get("icons"):                              # skill icons of its own: {"<nn>": "~art/..."}
        man["icons"] = skill_icons(s, s["icons"], lambda rel: art_picture(data_dir, rel), out)
    if s.get("bufficons"):                          # and icons for its buffs: {"<buff keyword>": "~art/..."}
        man["bufficons"] = buff_icons(s["bufficons"], lambda rel: art_picture(data_dir, rel), out)
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, indent=1)
    log(f"  ok   {s['key']}: its own body {name} ({notes[0] if notes else 'drawn'})"
        + (f", then {man['shift']['to']} below {man['shift']['hp']}% HP" if man.get("shift") else "")
        + (f", then {man['shifts'][0]['to']} on its first skill" if man.get("shifts") else ""))
    return name


def skill_edits(keys, skins, boss=()):
    """The skins among keys whose records go into the static-data bundle: boss forms (boss skins,
    and repaints of a boss with boss on), and skins that recolor a skill's sin, rewrite its moves
    or text, swap its passives or change its stats."""
    return {k for k in keys if any(skins[k].get(f) for f in ("sins", "moves", "passives", "texts", "stats", "green_coins", "black_coins"))
            or boss_form(k, skins[k], boss)}


def build(keys, game_dir, cache, data_dir, log=print, boss=(), static=True):
    """Build the given skin keys; repaints in `boss` become their boss (boss_form).
    static=False builds only the bodies and leaves the shared static-data file alone.
    Returns {key: (ok, message)}."""
    skins = catalog()
    built_root = os.path.join(data_dir, "built")
    os.makedirs(built_root, exist_ok=True)
    ids, helper_units = game.identities(game_dir, cache)
    text = game_text(game_dir)                      # how the game words each identity's title and name
    results, boss_notes = {}, {}

    # helpers and boss skills: one combined static-data bundle
    want = [skins[k] for k in keys if static and skins[k]["kind"] == "helper"]
    want_ids = [skins[k] for k in keys if static and skins[k]["kind"] == "identity"]
    want_boss = [skins[k] for k in sorted(skill_edits(keys, skins, boss))] if static else []
    want_fights = [skins[k] for k in keys if static and skins[k]["kind"] == "fight"]
    want_rules = [skins[k] for k in keys if static and skins[k]["kind"] == "rule"]
    # bodies of their own, first: an identity whose body didn't build keeps its base's
    want_dress = []
    own_apps, made = {}, {}                         # {identity: its body's name}; {skin: the bodies it got}
    for s_ in [x for x in want_ids if x.get("own_body")]:
        try:
            own_apps[s_["identity"]] = own_body(s_, skins, game_dir, cache, data_dir, built_root, log)
            made[s_["key"]] = body_names(built_root, s_["key"])
            if silences_donor(s_, data_dir):            # its own voice, or none
                voice_pack(s_, data_dir, built_root)
        except Exception as e:                          # whatever one skin does, the rest still build
            shutil.rmtree(os.path.join(built_root, s_["key"] + BODY), ignore_errors=True)
            log(f"  FAIL {s_['key']}: its own body: {failure(data_dir, s_['key'], e)} (it wears its base's)")
    # a game identity in a body from a mod, its moves and all else the game's ("dress"), and maybe its voice
    # - with its other dresses (v1, v2...) made too, under the same name: which of them is worn is only
    # which body the client patch is handed (dress.json), so changing it rebuilds nothing
    worn = [skins[k] for k in keys if static and skins[k]["kind"] == "dress"]
    gone = lacking({s_["key"]: s_ for s_ in skins.values() if s_["kind"] == "dress"}, data_dir) if worn else {}
    for s_ in worn:
        for d_ in [s_] + [x for x in skins.values() if x["kind"] == "dress" and x["identity"] == s_["identity"]
                          and x is not s_ and x["key"] not in gone]:
            try:
                name_ = mod_body(d_, data_dir, built_root, log)
                said_ = voice_pack(d_, data_dir, built_root)
            except Exception as e:
                shutil.rmtree(os.path.join(built_root, d_["key"] + BODY), ignore_errors=True)
                log(f"  FAIL {d_['key']}: {failure(data_dir, d_['key'], e)}")
                if d_ is s_:
                    results[s_["key"]] = (False, str(e) or type(e).__name__)
                continue
            if d_ is s_:
                own_apps[s_["identity"]] = name_
                want_dress.append(s_)
                results[s_["key"]] = (True, f"wears {name_}" + (f"; {said_}" if said_ else ""))
    # a fight whose enemies are identities of ours ("wears"): as whichever of them got its body, or not at all
    for s_ in list(want_fights):
        why = dress_fight(s_, skins, made)
        if why:
            want_fights.remove(s_)
            results[s_["key"]] = (False, why)
            log(f"  FAIL {s_['key']}: {why}")
    record_edits = fight_edits(want_fights + want_rules)
    for i_, name_ in own_apps.items():
        record_edits.setdefault("personality", {}).setdefault(i_, {})["appearance"] = name_
    standings_ = standings_spec() if (want_fights or want_rules) else {}
    if standings_:                                  # story characters of our own: their names and places
        record_edits.setdefault("scenario-asset", {})[helpers.APPEND] = standing_records(standings_)
    # Purgatorio: a part of the map of its own, its stages the fights being built
    for r_ in [x for x in want_rules if x.get("purgatorio")]:
        for table_, recs_ in purgatorio_records(r_["purgatorio"], {f["key"]: f for f in want_fights}).items():
            record_edits.setdefault(table_, {}).update(recs_)
    forms = [s for s in want_boss if s["kind"] == "boss"]     # boss skins: nothing but the static file
    if want or want_boss or want_ids or want_fights or want_rules or want_dress:
        swaps, skill_swaps, bad, boss_ok, kit_notes, green, passives, texts, stats = {}, {}, [], [], {}, set(), {}, {}, {}
        black = set()                                   # skills whose coins draw black (the Black Silence)
        form_skills = set()                             # a boss form's own copies (on a game identity: kept too)
        pers, skills, units = game.boss_data(cache)
        clones, folders, ruina = {}, {}, None
        shifts = []                                 # boss forms that become the boss's other body mid-fight
        id_pages = {}                               # an identity's skills burning as their Ruina page: {skill: (skin, art, sin)}
        skill_maps, new_skills = {}, {}             # identities with skills of their own: {old: new}; {new: old}
        known_passives = []

        def passive_ids():                          # every passive the game has, read once if needed
            if not known_passives:
                known_passives.append({r["id"] for r in game.static_lists(game.find_static(cache)[1], ("passive",))["passive"]}
                                      | set(record_edits.get("passive", {})))
            return known_passives[0]

        dressed = want + [s for s in want_ids if s.get("helper")]   # helper skins, and helpers' allies
        located = lambda b: None  # noqa: E731 - set below when a helper or a boss form is wanted
        if dressed or any(boss_form(s["key"], s, boss) for s in want_boss):  # the motions the body worn has
            bodies_, have_ = game.body_index(game_dir, cache, os.path.join(data_dir, "bodies.json"), log=log)
            located = lambda b: have_.get(bodies_.get(b, ""))  # noqa: E731
        if any(lortext.uses_lor(s.get("texts")) or lortext.uses_dice(s.get("moves")) for s in want_boss):
            try:                                    # Ruina's own words: shipped, else the player's install
                ruina = lortext.shipped_book()
                wanted, _ = lortext.referenced({s["key"]: s for s in want_boss})
                if ruina is None or any(c not in ruina.cards for c in wanted):
                    ruina = lortext.Book(lortext.read_tables())     # a page the shipped book lacks
            except (lortext.LorTextError, OSError) as e:
                log(f"  Library of Ruina's text: {e}")
        extras_ = {}                                # identity: its skills past its base's (helpers.extra_skills)
        for s in want_ids:
            try:
                if not s.get("base"):               # an ally: the record it copies is chosen now
                    s["base"] = helpers.ally_base(pers, s["of"])
                helpers.check_new_ids(set(ids), {s["identity"]: s["base"]})
                if s.get("own_skills"):             # its own copies of its base's skills
                    ids_ = helpers.own_skill_ids(pers[s["base"]], s["identity"], set(skills) | set(new_skills))
                    skill_maps[s["identity"]] = ids_
                    own_icons = {f"{s['identity'] * 100 + int(nn)}" for nn in {**((s.get("mod") or {}).get("icons") or {}), **(s.get("icons") or {})}}
                    for old_, new_ in ids_.items():
                        skills[new_] = helpers.own_skill(skills[old_], new_)
                        if str(new_) in own_icons:      # an icon of its own (the client patch draws it):
                            skills[new_]["skillData"][0]["iconID"] = new_   # never its base's
                        skill_swaps[new_] = skills[new_]
                        new_skills[new_] = old_
                        record_edits.setdefault("skill", {})[new_] = {helpers.CLONE: old_}
                    own_rec = helpers.with_own_skills(pers[s["base"]], ids_)
                    if s.get("hidden") is False:        # none of its base's hidden skills (a script's specials)
                        own_rec["attributeList"] = [a for a in own_rec["attributeList"] if a.get("number", 1)]
                    for nn_, src_, new_ in helpers.extra_skills(s, own_rec, set(skills) | set(new_skills), ids_):
                        # a skill of its own past its base's: hidden (dealt 0 times), a copy of one of
                        # its own until its move makes it something else - a card in hand turns into it
                        skills[new_] = helpers.own_skill(skills[src_], new_)
                        if str(new_) in own_icons:      # an icon of its own, else the one it copies
                            skills[new_]["skillData"][0]["iconID"] = new_
                        skill_swaps[new_] = skills[new_]
                        new_skills[new_] = new_skills.get(src_, src_)
                        record_edits.setdefault("skill", {})[new_] = {helpers.CLONE: new_skills[new_]}
                        own_rec["attributeList"].append({"skillId": new_, "number": 0})
                        extras_.setdefault(s["identity"], []).append(new_)
                    helpers.deal(own_rec, s.get("moves") or {})   # how many of each its deck holds
                    record_edits.setdefault("personality", {}).setdefault(s["identity"], {}).update(own_rec)
                if s.get("script") is False:            # its base's battle script left behind
                    record_edits.setdefault("personality", {}).setdefault(s["identity"], {})["unitScriptID"] = helpers.DROP
                for k_, v_ in (s.get("record") or {}).items():  # fields of its own: its base's tags, buffs, season...
                    if k_ in ("id", "attributeList", "defenseSkillIDList", "appearance", "characterId"):
                        raise ValueError(f"record: {k_} is set by the build itself")
                    record_edits.setdefault("personality", {}).setdefault(s["identity"], {})[k_] = (
                        helpers.DROP if v_ is None else v_)
                for table_, recs_ in (s.get("own_records") or {}).items():  # buffs and passives of its own
                    if table_ not in ("buff", "passive"):
                        raise ValueError(f"own_records: {table_} is no table an identity adds to")
                    for id_, fields_ in recs_.items():
                        record_edits.setdefault(table_, {})[int(id_) if id_.isdigit() else id_] = dict(fields_)
                clones[s["identity"]] = s["base"]
                if s.get("folder"):                 # the card art it shows: that identity's
                    folders[s["identity"]] = s["folder"]
            except ValueError as e:
                bad.append(s["key"])
                results[s["key"]] = (False, str(e))
        # a borrowed body with no death of its own dies as its sinner (myosotis's hp_shift "from>to!"):
        # the sinner's own body, whose death the game then plays
        deaths = {}

        def no_death(s, body, motions):
            base = pers.get(s["identity"] // 100 * 100 + 1)
            if "Dead" not in motions and base and base.get("appearance") and base["appearance"] != body:
                deaths[s["key"]] = {"from": body, "to": base["appearance"]}

        for s in dressed:
            ally = s["kind"] == "identity"          # a helper as an identity of its own: dresses its clone
            if ally and s["identity"] not in clones:
                continue                            # refused above
            h = helper_units.get(s["helper"])

            def refuse(why):
                bad.append(s["key"])
                results[s["key"]] = (False, why)
                if ally:                            # no bare copy of its base either
                    clones.pop(s["identity"], None)
                    folders.pop(s["identity"], None)
            if h is None or (not ally and s["identity"] not in ids):
                refuse("not in this game version")
                continue
            try:
                ident = dict(pers[s["base"]], id=s["identity"]) if ally else pers[s["identity"]]
                where = located(h["appearance"])
                if not where:
                    raise ValueError(f"{h['appearance']} is not in the game's cache")
                worn = repaint.body_motions(game.unitypy().load(where), h["appearance"])
                attrs, guard, dropped = helpers.helper_kit(ident, h, skills, bool(s.get("script")), worn)
            except (KeyError, ValueError, OSError, repaint.RepaintError) as e:
                refuse(str(e))
                continue
            findings = audit.record(dict(h, attributeList=[{"skillId": a["skillId"], "number": 1} for a in attrs],
                                         defenseSkillIDList=guard), skills, worn)   # as written: each skill once
            if findings:
                refuse("audit: " + "; ".join(findings))
                continue
            swaps[s["identity"]] = dict(h, attributeList=attrs, defenseSkillIDList=guard, _script=bool(s.get("script")))
            no_death(s, h["appearance"], worn)
            if dropped:
                kit_notes[s["key"]] = "left out: " + ", ".join(f"{i} ({why})" for i, why in dropped)
        for s in want_boss:
            # every edit of one skin lands together or not at all: half a boss (its skills on a
            # body that can't play them) would freeze the fight
            mine_skills, mine_texts, mine_green, said = {}, {}, set(), []
            mine_shift = None
            mine_swap = mine_passives = mine_stats = worn = None
            try:
                if s["kind"] == "identity":              # a new id: its base's record, under its own id
                    if s["identity"] not in clones:
                        continue                            # refused above (an id the game has, no base)
                    ident = dict(pers[s["base"]], id=s["identity"])
                    if s["identity"] in skill_maps:     # what's below is written onto its own skills
                        ident.update(helpers.with_own_skills(ident, skill_maps[s["identity"]]))
                        own_ = record_edits.get("personality", {}).get(s["identity"], {})
                        if "attributeList" in own_:         # as written: its base's hidden ones gone, its extras on
                            ident["attributeList"] = list(own_["attributeList"])
                else:
                    ident = pers[s["identity"]]
                base = lambda: {**skill_swaps, **mine_skills}  # noqa: E731 - edits stack on earlier ones
                if boss_form(s["key"], s, boss):                      # the boss's own body and whole moveset
                    unit = helpers.pick_unit(units[s["source"]], skills, s.get("unit"))
                    wears = unit["appearance"]
                    mine_ = record_edits.get("personality", {}).get(s["identity"], {}).get("appearance")
                    if s.get("own_body") and mine_:     # its own body, made for that boss's moves (a mod's)
                        wears, where = mine_, os.path.join(built_root, s["key"] + BODY, mine_ + ".bundle")
                    else:
                        where = located(wears)
                    if not where:
                        raise ValueError(f"{wears} is not in the game's cache")
                    # an own body sits in its bundle under its path's (lower-case) name
                    worn = repaint.body_motions(game.unitypy().load(where), wears if wears == unit["appearance"] else wears.lower())
                    no_death(s, wears, worn)
                    attrs, guard = helpers.boss_moveset(ident, unit, skills, worn, s.get("moveset"))
                    if s.get("own_skills"):             # its own copies of the boss's attacks (the broken
                        spare_ = 51                     # pass and its texts reach only skills of its own)
                        for a_ in attrs:
                            old_ = a_["skillId"]
                            while s["identity"] * 100 + spare_ in skills or s["identity"] * 100 + spare_ in new_skills:
                                spare_ += 1
                            if spare_ > 99:                 # past <identity>99 is the next identity's numbering
                                raise ValueError(f"no own skill ids left under {s['identity']}")
                            new_ = s["identity"] * 100 + spare_
                            form_skills.add(new_)
                            skills[new_] = mine_skills[new_] = helpers.own_skill(skills[old_], new_)
                            new_skills[new_] = old_
                            record_edits.setdefault("skill", {})[new_] = {helpers.CLONE: old_}
                            a_["skillId"] = new_
                    # a guard the boss hasn't, borrowed from the sinner's identity: an own copy of the
                    # game's record, so a kit on that identity (Ayin on 11201) doesn't change it here
                    if guard and guard[0] not in helpers.skill_refs(unit) and guard[0] in skills and guard[0] not in new_skills:
                        borrowed_ = guard[0]
                        new_ = s["identity"] * 100 + borrowed_ % 100
                        spare_ = 91
                        while new_ in skills or new_ in new_skills:
                            if spare_ > 99:
                                raise ValueError(f"no own skill ids left under {s['identity']}")
                            new_, spare_ = s["identity"] * 100 + spare_, spare_ + 1
                        form_skills.add(new_)
                        mine_skills[new_] = helpers.own_skill(skills[borrowed_], new_)
                        new_skills[new_] = borrowed_
                        record_edits.setdefault("skill", {})[new_] = {helpers.CLONE: borrowed_}
                        guard = [new_]
                    mine_swap = {"appearance": wears, "attributeList": attrs,
                                 "defenseSkillIDList": guard, "_numbers": True}
                    ident = dict(ident, attributeList=attrs, defenseSkillIDList=guard)   # what's below acts on them
                    said.append(f"the body {wears} and the moveset of unit {unit['id']} ({unit['appearance']}: "
                                + ", ".join(f"{a['skillId']}x{a['number']}" for a in attrs) + f"; defense {guard[0]})")
                    ev = s.get("evolves") or {}
                    if ev.get("appearance"):            # the boss's other body, below that share of its HP
                        hp_ = ev.get("hp", 50)
                        there = located(ev["appearance"])
                        if not there or not isinstance(hp_, int) or not 1 <= hp_ <= 99:
                            raise ValueError(f"evolves: {ev['appearance']} is not in the game's cache, or hp isn't a percent")
                        later = repaint.body_motions(game.unitypy().load(there), ev["appearance"])
                        cant = audit.record(ident, {**skills, **skill_swaps, **mine_skills}, later)
                        if cant:                        # its moves must play on what it becomes
                            raise ValueError(f"evolves: on {ev['appearance']}: " + "; ".join(cant))
                        mine_shift = {"skin": s["key"], "from": unit["appearance"], "to": ev["appearance"], "hp": hp_}
                        said.append(f"becomes {ev['appearance']} below {hp_}% HP")
                if s.get("moves"):                          # each edit stacks on the ones before it
                    moves = lortext.resolve_moves(s["moves"], ruina)    # Ruina's dice, read from its install
                    mine_skills.update(helpers.move_skills(ident, skills, moves, base()))
                    said.append(f"own moves for S{', S'.join(sorted(s['moves']))}")
                if s.get("passives"):
                    mine_passives = s["passives"]
                    said.append("passives: " + ", ".join(str(i) for i in s["passives"].get("battle", [])
                                                       + s["passives"].get("support", [])))
                if s.get("sins"):
                    recoloured = helpers.recolor_skills(ident, skills, s["sins"], base())
                    mine_skills.update(recoloured)
                    mine_green.update(helpers.green_ids(recoloured))
                    said.append("sins: " + ", ".join(f"{n} {v}" for n, v in sorted(s["sins"].items())))
                if s.get("green_coins"):                    # green coins, keeping the skills' own sins
                    mine_green.update(helpers.all_skill_ids(ident))
                    said.append("green coins")
                if s.get("black_coins"):                    # black coins: the same, drawn black
                    black.update(i_ for i_ in set(helpers.all_skill_ids(ident)) | set(mine_skills)
                                 if i_ in new_skills)   # its own copies only: a stock skill is other units' too
                    said.append("black coins")
                if s.get("texts") or s.get("moves"):        # shown by myosotis's SkillTextPatch
                    mine = s.get("texts") or {}
                    if lortext.uses_lor(mine):
                        try:
                            mine = lortext.resolve(mine, ruina) if ruina else None
                        except lortext.LorTextError as e:
                            said.append(str(e))
                            mine = None
                        if mine is None:                    # the skill text without Ruina's words
                            mine = {n: {k: v for k, v in t.items() if not k.startswith("lor_")}
                                    for n, t in (s.get("texts") or {}).items()}
                    mine_texts.update(helpers.skill_texts(ident, {**skills, **skill_swaps, **mine_skills}, mine,
                                                                      s.get("moves")))   # as moved: its coins
                    said.append("own skill text")
                if s.get("stats"):
                    helpers.edit_stats(dict(ident), s["stats"])             # refused here, not mid-rewrite
                    mine_stats = s["stats"]
                    said.append("stats: " + ", ".join(f"{k} {v}" for k, v in sorted(s["stats"].items())))
                # the audit: the record as the file will have it (a boss form: on the boss's body)
                own = mine_passives and {"battlePassiveList": [{"passiveIDList": mine_passives.get("battle", [])}],
                                         "supporterPassiveList": [{"passiveIDList": mine_passives.get("support", [])}]}
                findings = audit.record(ident, {**skills, **skill_swaps, **mine_skills}, worn,
                                        passive_ids() if own else None, own or None)
                if findings:
                    raise ValueError("audit: " + "; ".join(findings))
            except (KeyError, StopIteration, ValueError, IndexError, TypeError, AttributeError,
                    repaint.RepaintError, lortext.LorTextError, OSError) as e:
                if boss_form(s["key"], s, boss):                      # a boss form that can't be built isn't swapped in
                    bad.append(s["key"])
                    results[s["key"]] = (False, f"no boss form: {e or 'no boss record'}")
                    if s["kind"] == "identity":         # nor is the ally's id: no bare copy of its base
                        clones.pop(s["identity"], None)
                        folders.pop(s["identity"], None)
                boss_notes[s["key"]] = f"skills unchanged ({e or 'no boss record'})"
                log(f"  FAIL {s['key']}: its kit: {e or 'no boss record'} (its skills stay as they were)")
                continue
            try:                                        # its colour, when no move names one: its first skill's sin
                first = helpers.lit(ident.get("attributeList"))[0]["skillId"]
                s["_sin"] = {**skills, **skill_swaps, **mine_skills}[first]["skillData"][0].get("attributeType")
            except (KeyError, IndexError, TypeError, ValueError):
                pass
            if mine_shift:
                shifts.append(mine_shift)
            skill_swaps.update(mine_skills)
            texts.update(mine_texts)
            for i_ in mine_texts:                       # a skill of our own with words of its own: not its base's text
                if i_ in new_skills:
                    skill_swaps.setdefault(i_, skills[i_])
                    skill_swaps[i_] = {k_: v_ for k_, v_ in skill_swaps[i_].items() if k_ != "textID"}
            green.update(mine_green)
            if mine_swap:
                swaps[s["identity"]] = mine_swap
            if mine_passives:
                passives[s["identity"]] = mine_passives
            if mine_stats:
                stats[s["identity"]] = mine_stats
            mine_ids_ = [a["skillId"] for a in helpers.lit(ident.get("attributeList"))]
            for n_, art_ in sorted((s.get("pages") or {}).items()):   # its Ruina pages, burning as it uses them
                if str(n_).isdigit() and 1 <= int(n_) <= len(mine_ids_):
                    sin_ = (s.get("moves") or {}).get(str(n_), {}).get("attributeType") or s.get("_sin") or "CRIMSON"
                    id_pages[mine_ids_[int(n_) - 1]] = (s["key"], art_, sin_)
            boss_notes[s["key"]] = "; ".join(said)
            boss_ok.append(s["key"])
        fight_skills = set()                        # a fight's enemies' own skills (never an identity's to refuse)
        for s in want_fights:                       # "kits": {enemy id: {"moves", "texts"}} - its own copies, rewritten
            for e_id, kit_ in sorted((s.get("kits") or {}).items()):
                try:
                    e_id = int(e_id)
                    base_id = record_edits.get("enemy", {}).get(e_id, {}).get(helpers.CLONE)
                    unit_rec = next(r for rs in units.values() for r in rs if r.get("id") == base_id and "appearance" in r)
                    # whose skills it fights with: its unit's own, or an identity's ("skills_of": the one
                    # whose body it is drawn on - each coin a hit of that body's animation)
                    if not kit_.get("skills_of"):
                        base_rec = unit_rec
                    elif int(kit_["skills_of"]) in pers:
                        base_rec = pers[int(kit_["skills_of"])]
                    else:                               # an identity of our own (built above): its base's record
                        of_ = int(kit_["skills_of"])    # with its own skills - Argalia's pages, the Black Silence's
                        own_ = record_edits.get("personality", {}).get(of_, {})
                        if "attributeList" not in own_:     # one in a boss's own body has them there
                            own_ = swaps.get(of_, own_)
                        if of_ not in clones or "attributeList" not in own_:
                            raise KeyError(f"skills_of {of_}: no such identity, of the game's or ours")
                        base_rec = dict(pers[clones[of_]], id=of_, attributeList=list(own_["attributeList"]),
                                        defenseSkillIDList=list(own_.get("defenseSkillIDList") or []))
                    ids_ = helpers.own_skill_ids(base_rec, e_id, set(skills) | set(new_skills))
                    mine_ = {}
                    for old_, new_ in ids_.items():
                        mine_[new_] = helpers.own_skill(helpers.as_written(old_, skills, skill_swaps), new_)
                        if old_ in texts:               # an identity of ours: its pages' words come with them
                            texts[new_] = texts[old_]
                    ident = helpers.kit_identity(base_rec, e_id, ids_, bool(kit_.get("skills_of")))
                    came_ = {v_: k_ for k_, v_ in ids_.items()}
                    for nn_, src_, new_ in helpers.extra_skills({"identity": e_id, "moves": kit_.get("moves") or {}}, ident,
                                                                set(skills) | set(new_skills) | set(mine_)):
                        mine_[new_] = helpers.own_skill(mine_.get(src_) or skills[src_], new_)      # a move past its base's
                        came_[new_] = came_.get(src_, src_)
                        ident["attributeList"].append({"skillId": new_, "number": 1})
                    helpers.deal(ident, kit_.get("moves") or {})
                    moved = helpers.move_skills(ident, {**skills, **mine_}, kit_.get("moves") or {}, mine_)
                    mine_.update(moved)
                    if kit_.get("boost"):               # every skill of it, past the pages' own numbers
                        for rec_ in mine_.values():
                            helpers.break_skill(rec_, dict(helpers.buffs_valid(kit_["boost"]), balance=False))
                    said_ = helpers.skill_texts(ident, {**skills, **mine_}, kit_.get("texts") or {}, kit_.get("moves"))
                    # its pattern (the skills it reaches for, turn by turn) names its own copies too
                    if kit_.get("skills_of"):               # another's skills: its unit's, place by place
                        olds_ = [a["skillId"] for a in helpers.lit(unit_rec.get("attributeList"))]
                        news_ = [a["skillId"] for a in ident["attributeList"]]
                        moves_to = {o_: news_[min(k_, len(news_) - 1)] for k_, o_ in enumerate(olds_)}
                    else:                                   # its own copies; any other skill it names stays
                        moves_to = {**{i_: i_ for i_ in helpers.pattern_skills(unit_rec.get("patternList"))}, **ids_}
                    pattern_ = helpers.remap_pattern(unit_rec.get("patternList"), moves_to)
                except (StopIteration, KeyError, ValueError, IndexError, TypeError) as e:
                    log(f"  FAIL {s['key']}: enemy {e_id}'s kit: {e} (its skills stay as they were)")
                    continue
                for new_, rec_ in mine_.items():
                    if new_ in said_ or new_ in texts:  # words of its own: not its base's text
                        rec_ = {k_: v_ for k_, v_ in rec_.items() if k_ != "textID"}
                    skills[new_] = skill_swaps[new_] = rec_
                    ids_inv = came_[new_]
                    while ids_inv in new_skills:        # a copy of a skill of our own (skills_of one of our
                        ids_inv = new_skills[ids_inv]   # identities): the game's own skill it began as
                    new_skills[new_] = ids_inv
                    fight_skills.add(new_)
                    record_edits.setdefault("skill", {})[new_] = {helpers.CLONE: ids_inv}
                texts.update(said_)
                guard_ = [{"skillId": i_, "number": int(kit_["guards"])} for i_ in ident["defenseSkillIDList"][:1]
                          if kit_.get("guards")]        # so many of its guard among the skills it draws
                record_edits["enemy"][e_id]["attributeList"] = ident["attributeList"] + guard_
                if kit_.get("skills_of"):               # its guard and evade: its own copies of the body's, not its unit's
                    own_def_ = helpers.with_own_skills(base_rec, ids_)["defenseSkillIDList"]
                    if own_def_:
                        record_edits["enemy"][e_id]["defenseSkillIDList"] = own_def_
                if kit_.get("own"):                     # a boss of its own: nothing of the unit it was copied from
                    record_edits["enemy"][e_id].update(boss_of_its_own(kit_))
                if kit_.get("black_coins"):             # the Black Silence's coins, black on the boss too
                    black.update(a["skillId"] for a in ident["attributeList"] if a["skillId"] in mine_)
                if helpers.lit(pattern_):
                    record_edits["enemy"][e_id]["patternList"] = pattern_
                for n_, art_ in (kit_.get("pages") or {}).items():   # its Ruina page, burning as it attacks
                    sin_ = (kit_.get("moves") or {}).get(n_, {}).get("attributeType", "CRIMSON")
                    s.setdefault("_pages", {})[ident["attributeList"][int(n_) - 1]["skillId"]] = (art_, sin_)
                for n_, words_ in (kit_.get("says") or {}).items():   # or what it says as it attacks
                    s.setdefault("_says", {})[ident["attributeList"][int(n_) - 1]["skillId"]] = words_
                for n_, clip_ in (kit_.get("sounds") or {}).items():  # and its own sound (from the player's LobCorp)
                    s.setdefault("_sounds", {})[ident["attributeList"][int(n_) - 1]["skillId"]] = clip_
        def unit_of_(i_):
            base_ = record_edits.get("enemy", {}).get(i_, {}).get(helpers.CLONE)
            return next((r for rs in units.values() for r in rs if r.get("id") == base_ and "appearance" in r), None)
        for s in want_fights:                       # bosses changing form in place: what each form takes
            if s.get("_phase_chain"):
                s["_phases"] = phase_lines(s, record_edits.get("enemy", {}), unit_of_)
        for table_, recs_ in focus_records(record_edits, unit_of_, [p_ for s in want_fights for p_ in s.get("_phases") or []]).items():
            record_edits.setdefault(table_, {}).update(recs_)
        for i_ in [k_ for k_ in new_skills if k_ // 100 not in clones and k_ not in fight_skills and k_ not in form_skills]:
            skill_swaps.pop(i_, None)                   # an identity refused: none of its skills
            record_edits.get("skill", {}).pop(i_, None)
            new_skills.pop(i_)
        out = os.path.join(built_root, "helpers")
        if not (swaps or skill_swaps or clones or passives or texts or stats or record_edits):
            shutil.rmtree(out, ignore_errors=True)
        if swaps or skill_swaps or clones or passives or texts or stats or record_edits:
            static_path, _ = game.find_static(cache)
            for i_ in extras_:                         # an identity with skills past its base's: its skin
                if i_ not in clones:                    # names them all, or a card can't turn into one
                    continue
                own_ = record_edits.get("personality", {}).get(i_, {})
                record_edits.setdefault("skin", {}).setdefault(i_, {})["skillDataList"] = helpers.skin_skills(
                    helpers.lit(own_.get("attributeList")), helpers.lit(own_.get("defenseSkillIDList")),
                    {**skills, **skill_swaps})
            for i_, h_ in swaps.items():               # what a unit is dealt is its skin's list: make it the kit's
                attrs_ = [{"skillId": a["skillId"]} for a in helpers.lit(h_.get("attributeList"))]
                record_edits.setdefault("skin", {}).setdefault(i_, {})["skillDataList"] = helpers.skin_skills(
                    attrs_, helpers.lit(h_.get("defenseSkillIDList")), {**skills, **skill_swaps})
            broken_ = broken_setting()
            spare_ = {s_["identity"] for s_ in want + want_ids + want_boss if s_.get("broken") is False}
            spare_ |= {s_["identity"] for s_ in want_dress}     # a dress changes how he looks and sounds, nothing else
            level_ = {"ids": (set(clones) | set(swaps)) - {s_["identity"] for s_ in want + want_ids + want_boss if s_.get("level") is False},
                      "texts": set(texts)}
            raw, done, _ = helpers.rewrite_static(static_path, swaps, skill_swaps, clones, passives, stats, folders,
                                                  record_edits, {i_: m_ for i_, m_ in skill_maps.items() if i_ in clones},
                                                  broken=broken_, black=black, level=level_, **({"spare": spare_} if spare_ else {}))
            for new_, old_ in level_.get("copies", {}).items():     # an evened copy: its original's words, colour and page
                new_skills[new_] = new_skills.get(old_, old_)
                if old_ in texts:
                    texts[new_] = texts[old_]
                for set_ in (green, black):
                    if old_ in set_:
                        set_.add(new_)
                if old_ in id_pages:
                    id_pages[new_] = id_pages[old_]
            shutil.rmtree(out, ignore_errors=True)      # only now: a build that fails keeps the last good one
            os.makedirs(out)
            rel = _write(out, cache, static_path, raw)
            id_pages = {i_: v_ for i_, v_ in id_pages.items() if v_[0] not in bad}
            burning_ = page_frames({"_pages": {i_: (a_, s_) for i_, (_, a_, s_) in id_pages.items()}}, out, data_dir)
            for l_ in burning_:
                l_["skin"] = id_pages[l_["skill"]][0]
            with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"format": FORMAT, "kind": "helpers",
                           # refused: not rebuilt at every launch just to be refused again
                           "failed": sorted({k_ for k_, (ok_, _) in results.items() if not ok_} | set(bad)
                                            | {k_["key"] for k_ in want_boss if k_["key"] not in boss_ok}),
                           "skins": [s["key"] for s in want + want_ids + forms + want_fights + want_rules + want_dress + [k_ for k_ in want_boss if k_["kind"] == "kit" and k_["key"] in boss_ok]
                                     if s["key"] not in bad],
                           "dresses": {str(s["identity"]): s["key"] for s in want_dress},
                           "skills": boss_ok, "files": [rel], "green_skills": sorted(green), "black_skills": sorted(black),
                           "fixed_sp": {str(x["identity"]): int(x["fixed_sp"]) for x in want + want_ids
                                        if isinstance(x.get("fixed_sp"), int) and x.get("identity")},
                           "skill_texts": {str(i): t for i, t in sorted(texts.items())},
                           "new_skills": {str(n_): o_ for n_, o_ in sorted(new_skills.items())},
                           "shifts": [x_ for x_ in shifts if x_["skin"] not in bad],
                           # the server grants these while they're built (Server/OwnIdentities.cs)
                           "identities": [dict({"id": s["identity"], "base": s["base"], "folder": s.get("folder") or s["base"]},
                                               **name_entry(s, s["key"], s.get("folder") or s["base"], text, ours=True),
                                               **({"unlock": s["unlock"]} if s.get("unlock") else {}))
                                          for s in want_ids if s["key"] not in bad],
                           # the words of its own passives and buffs, and what only the client patch can do
                           "words": [[s["key"], t_, id_, f_, w_] for s in want_ids if s["key"] not in bad
                                     for t_, ids_ in sorted((s.get("words") or {}).items())
                                     for id_, fs_ in sorted(ids_.items()) for f_, w_ in sorted(fs_.items())],
                           "kits": {s["key"]: s["kit"] for s in want_ids if s.get("kit") and s["key"] not in bad},
                           "deaths": {k: v for k, v in sorted(deaths.items()) if k not in bad},
                           "pages": burning_,
                           # the broken pass: how many identities and own skills it made overwhelming
                           "broken": list(helpers.broken_count) if broken_ else None,
                           "buffs": buffs_key(broken_)}, f, indent=1)
            for s in want + want_ids:
                if s["key"] not in bad:
                    ok = s["identity"] in done
                    results[s["key"]] = (ok, "; ".join(["built"] + ([kit_notes[s["key"]]] if s["key"] in kit_notes else []))
                                         if ok else "identity not found in the static data")
            for s in want_boss:
                if boss_form(s["key"], s, boss) and s["key"] not in bad:
                    ok = s["identity"] in done
                    results[s["key"]] = (ok, boss_notes[s["key"]] if ok else "identity not found in the static data")
                    if ok:                              # a body built before (as a repaint) is never used again
                        for folder in (s["key"], s["key"] + FORMS):
                            shutil.rmtree(os.path.join(built_root, folder), ignore_errors=True)
            for s in want_rules:
                results[s["key"]] = (True, "every record of " + ", ".join(sorted(s.get("records", {}))))
            for s in want_fights:
                results[s["key"]] = (True, "stage and enemies: " + ", ".join(
                    f"{t} {', '.join(str(i) for i in ids)}" for t, ids in sorted((t, sorted(r)) for t, r in s.get("records", {}).items())))
            log(f"  helpers: {len(done)} identities restyled, {len(boss_ok)} with new skills")
        for s in want_boss:
            if s["kind"] == "kit":                      # nothing but the static file: its edits are its result
                results[s["key"]] = (s["key"] in boss_ok, boss_notes[s["key"]])

    # repaints and tints: one folder each
    want = [skins[k] for k in keys if skins[k]["kind"] in ("repaint", "tint") and not boss_form(k, skins[k], boss)]
    pers_all = None                                 # identity records, for a shift on a skill
    merged = set()                                  # skins whose card went into their body's file
    if want:
        bodies, have = game.body_index(game_dir, cache, os.path.join(data_dir, "bodies.json"), log=log)

        def locate(body):
            h = bodies.get(body)
            if not h or h not in have:
                raise repaint.RepaintError(f"{body} is not in the game's cache")
            return have[h]

        for s in want:
            key = s["key"]
            out = os.path.join(built_root, key)
            target = ids.get(s["identity"], {}).get("appearance")
            if not target:
                results[key] = (False, "identity not in this game version")
                continue
            try:
                if (s.get("shift") or {}).get("skill") and pers_all is None:
                    pers_all = game.boss_data(cache)[0]
                shift = shift_rule(s, ids, (pers_all or {}).get(s["identity"]))
                if s["kind"] == "tint" and (s.get("stick") or {}).get("still"):
                    raw, notes = tint.still_body(target, locate, s["tint"], s["stick"], aura=s.get("aura"))
                elif s["kind"] == "tint":
                    raw, notes = tint.tint(target, locate, s["tint"], stick=s.get("stick"), aura=s.get("aura"))
                else:
                    raw, notes = repaint.repaint(
                        target, locate, source=None if s.get("self") else s.get("source"),
                        clips=s.get("clips"), mapping=s.get("map"),
                        head=_head(s, data_dir), mirror=s.get("mirror", None if s.get("lor") else True), dash=s.get("dash"),
                        forms=s.get("forms"), lor=s.get("lor"), aura=s.get("aura"))
                if s.get("card"):                   # its card, where the card pictures share the body's file
                    try:
                        env = game.unitypy().load(raw)
                        if cards.has_card(env, card_identity(s)):
                            n = cards.apply(env, card_identity(s), _card_art(s, data_dir))
                            raw = env.file.save(packer="none")
                            merged.add(key)
                            notes = notes + [f"card art: {n} pictures"]
                    except cards.CardError as e:
                        merged.add(key)             # nothing to put in a card file either
                        notes = notes + [str(e)]
                findings = audit.body(locate(target), raw, target)
                if findings:                        # never swapped in: it would draw wrong in a fight
                    raise repaint.RepaintError("audit: " + "; ".join(findings))
                shutil.rmtree(out, ignore_errors=True)
                os.makedirs(out)
                rels = [_write(out, cache, locate(target), raw)]
                extra = out + FORMS
                shutil.rmtree(extra, ignore_errors=True)
                if shift and s["kind"] == "tint":    # the body it turns into, the same colour - in a
                    if locate(shift["to"]) == locate(target):   # folder of its own, so a clash over it
                        raise repaint.RepaintError(f"{shift['to']} shares {target}'s bundle")  # skips only it
                    more, more_notes = tint.tint(shift["to"], locate, s["tint"])
                    findings = audit.body(locate(shift["to"]), more, shift["to"])
                    if findings:
                        raise repaint.RepaintError(f"audit of {shift['to']}: " + "; ".join(findings))
                    os.makedirs(extra)
                    rel = _write(extra, cache, locate(shift["to"]), more)
                    with open(os.path.join(extra, "manifest.json"), "w", encoding="utf-8") as f:
                        json.dump({"format": FORMAT, "kind": s["kind"], "skins": [key], "files": [rel]}, f, indent=1)
                    notes = notes + [f"{shift['to']}: " + "; ".join(more_notes)]
                with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
                    json.dump(dict({"format": FORMAT, "kind": s["kind"], "skins": [key], "files": rels, "notes": notes},
                                   **({"shift": shift} if shift else {})), f, indent=1)
                results[key] = (True, "; ".join(notes + ([boss_notes[key]] if key in boss_notes else [])))
            except Exception as e:
                shutil.rmtree(out, ignore_errors=True)
                shutil.rmtree(out + FORMS, ignore_errors=True)
                results[key] = (False, failure(data_dir, key, e))
            log(f"  {'ok  ' if results[key][0] else 'FAIL'} {key}: {results[key][1]}")

    # a fight's enemies' bodies, redrawn as its characters: built/<fight>/
    for s in [skins[k] for k in keys if skins[k]["kind"] == "fight" and has_folder(skins[k])]:
        key, out = s["key"], os.path.join(built_root, s["key"])
        ok, msg = results.get(key, (True, ""))
        if not ok:
            continue
        try:
            bodies_, have_ = game.body_index(game_dir, cache, os.path.join(data_dir, "bodies.json"), log=log)
            locate_ = lambda b: have_[bodies_[b]] if bodies_.get(b) in have_ else (_ for _ in ()).throw(  # noqa: E731
                repaint.RepaintError(f"{b} is not in the game's cache"))
            shutil.rmtree(out, ignore_errors=True)
            os.makedirs(out)
            rels, notes = [], []
            drawn = {}                              # game file: our copy so far (two enemies in one file: one over the other)
            own_out = os.path.join(built_root, key + BODY)
            shutil.rmtree(own_out, ignore_errors=True)
            own_bodies_ = []
            for app, spec in sorted((s.get("bodies") or {}).items()):
                if spec.get("donor"):               # a body of its own: the donor's redrawn, under this name
                    donor = spec["donor"]
                    raw, n = repaint.repaint(donor, locate_, lor=spec.get("lor"), aura=spec.get("aura"),
                                             mirror=spec.get("mirror"), effects=bool(spec.get("effects", False)))
                    findings = audit.body(locate_(donor), raw, donor)
                    if findings:
                        raise repaint.RepaintError(f"audit of {app} (on {donor}): " + "; ".join(findings))
                    os.makedirs(own_out, exist_ok=True)
                    with open(os.path.join(own_out, app + ".bundle"), "wb") as f:
                        f.write(ownbody.own(raw, donor, app))
                    own_bodies_.append({"appearance": app, "file": app + ".bundle", "fallback": spec.get("fallback") or donor})
                    notes.append(f"{spec.get('name', app)}: its own body on {donor}'s moves, " + (n[0] if n else "drawn"))
                    continue
                stock = locate_(app)
                src = drawn.get(stock, stock)
                # which way its drawings face is the body's own to say (repaint.drawn_mirrored)
                # a fight's bodies are characters of their own: their donors' effects go (a body's
                # "effects": true keeps them)
                try:
                    raw, n = repaint.repaint(app, lambda b, st=stock, sr=src: sr if locate_(b) == st else locate_(b),
                                             lor=spec.get("lor"), aura=spec.get("aura"), mirror=spec.get("mirror"),
                                             effects=bool(spec.get("effects", False)))
                except repaint.RepaintError as e:   # its drawings are neither shipped nor here (no Library of
                    if not isinstance(e.__context__, lor.LorError):
                        raise
                    notes.append(f"{spec.get('name', app)} keeps the game's own body: {e}")     # Ruina): the rest are
                    continue
                findings = audit.body(src, raw, app, [o for o in (s.get("bodies") or {}) if o != app])
                if findings:
                    raise repaint.RepaintError(f"audit of {app}: " + "; ".join(findings))
                mine = os.path.join(out, f".drawn-{len(notes)}")
                with open(mine, "wb") as f:
                    f.write(raw)
                if stock in drawn:                  # the copy before this enemy was drawn on it
                    os.remove(drawn[stock])
                drawn[stock] = mine
                notes.append(f"{spec.get('name', app)}: " + (", ".join([n[0]] + [x for x in n[1:] if "effect" in x]) if n else "drawn"))
            for stock, mine in sorted(drawn.items()):
                with open(mine, "rb") as f:
                    rels.append(_write(out, cache, stock, f.read()))
                os.remove(mine)
            if s.get("bodies") and not drawn and not own_bodies_:
                raise repaint.RepaintError("; ".join(notes) or "none of its bodies could be drawn")
            if own_bodies_:                         # its enemies' own bodies: loaded by the client patch by name
                with open(os.path.join(own_out, "manifest.json"), "w", encoding="utf-8") as f:
                    json.dump({"format": FORMAT, "kind": "body", "skins": [key], "notes": [n_ for n_ in notes if "its own body" in n_],
                               "bodies": own_bodies_}, f, indent=1)
            story = story_pictures(s, out)
            if story:
                notes.append(f"story: {len(story)} moments, {len({l['file'] for l in story})} pictures")
            entrances = intro_cards(s, out)
            if entrances:
                notes.append(f"intros: {len(entrances)} boss entrance card(s)")
            prayed = prayer_lines(s, out, data_dir)
            opening = opening_lines(s)
            if opening:
                notes.append(f"opening: {len(opening)} lines")
            spoken = battle_lines(s)
            if spoken:
                notes.append(f"lines: {len(spoken)} in battle")
            if s.get("flee"):
                notes.append(f"flees below {int(s['flee']['at'])}% HP")
            if prayed:
                notes.append(f"prayers: {len(prayed)} after {prayed[0]['after']} HP lost")
            heard = skill_sounds(s, out)
            if heard:
                notes.append(f"sounds: {len(heard)} skills with their own sound")
            burning = page_frames(s, out, data_dir)
            if burning:
                notes.append(f"pages: {len(burning)} skills show their Ruina page, burning")
            with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(dict({"format": FORMAT, "kind": "fight", "skins": [key], "files": rels, "notes": notes},
                               **({"music": s["music"]} if s.get("music") else {}),
                               **({"story": story} if story else {}),
                               **({"phases": s["_phases"]} if s.get("_phases") else {}),
                               **({"scenes": sorted({l["file"][1:] for l in story if l["file"].startswith("@")})}
                                  if any(l["file"].startswith("@") for l in story) else {}),
                               **({"pages": burning} if burning else {}),
                               **({"intros": entrances} if entrances else {}),
                               **({"sounds": heard} if heard else {}),
                               **({"prayers": prayed} if prayed else {}),
                               **({"opening": opening} if opening else {}),
                               **({"lines": spoken} if spoken else {}),
                               **({"flee": [{"unit": int(s["flee"]["unit"]), "at": int(s["flee"]["at"])}]} if s.get("flee") else {}),
                               **({"enemy_names": s["enemy_names"]} if s.get("enemy_names") else {})), f, indent=1)
            results[key] = (True, "; ".join([msg] + notes))
        except Exception as e:
            shutil.rmtree(out, ignore_errors=True)
            shutil.rmtree(os.path.join(built_root, key + BODY), ignore_errors=True)
            results[key] = (False, f"bodies: {failure(data_dir, key, e)}")
        log(f"  {'ok  ' if results[key][0] else 'FAIL'} {key}: {results[key][1]}")

    # story characters' pictures: built/standings/ (the client patch hands them to the story player)
    if standings_:
        out_ = os.path.join(built_root, "standings")
        shutil.rmtree(out_, ignore_errors=True)
        done_, missing_ = build_standings(standings_, data_dir, out_, log)
        with open(os.path.join(out_, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"format": FORMAT, "kind": "standings", "skins": sorted(s_["key"] for s_ in want_fights + want_rules),
                       "standings": [list(d_) for d_ in done_]}, f, indent=1)
        log(f"  standings: {len(done_)} story characters" + (f" (no picture yet: {', '.join(missing_)})" if missing_ else ""))

    # story backgrounds of our own: built/backgrounds/
    bgs_ = backgrounds_spec(data_dir) if (want_fights or want_rules) else {}
    if bgs_:
        out_ = os.path.join(built_root, "backgrounds")
        shutil.rmtree(out_, ignore_errors=True)
        lines_, missing_ = build_backgrounds(bgs_, data_dir, out_)
        with open(os.path.join(out_, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"format": FORMAT, "kind": "backgrounds", "skins": sorted(s_["key"] for s_ in want_fights + want_rules),
                       "lines": [list(l_) for l_ in lines_]}, f, indent=1)
        log(f"  backgrounds: {len(lines_)} lines" + (f" (missing: {', '.join(missing_)})" if missing_ else ""))

    # Purgatorio's stories and words: built/<rule>/ (scenes/<id>/{text,effect}.json, texts.json)
    for s in [skins[k] for k in keys if static and skins[k]["kind"] == "rule" and skins[k].get("purgatorio")]:
        key, out = s["key"], os.path.join(built_root, s["key"])
        ok, msg = results.get(key, (True, ""))
        if not ok:
            continue
        try:
            shutil.rmtree(out, ignore_errors=True)
            os.makedirs(out)
            fights_ = {f_["key"]: f_ for f_ in want_fights}
            scenes_, missing_ = [], []
            for st in [x for c in s["purgatorio"].get("cantos") or [] for x in c.get("stages") or []]:
                if st["fight"] not in fights_:
                    continue
                for sid in [st.get("enter"), st.get("exit")]:
                    if not sid:
                        continue
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", sid):
                        raise ValueError(f"purgatorio: {sid} isn't a scenario id")
                    src = story_asset(data_dir, "stories", sid)
                    if not all(os.path.isfile(os.path.join(src, f)) for f in ("text.json", "effect.json")):
                        missing_.append(sid)
                        continue
                    for f in ("text.json", "effect.json"):
                        with open(os.path.join(src, f), encoding="utf-8-sig") as a:
                            doc = json.load(a)          # a scene must be the game's own shape
                        if not isinstance(doc.get("dataList"), list):
                            raise ValueError(f"purgatorio: {sid}/{f} has no dataList")
                        os.makedirs(os.path.join(out, "scenes", sid), exist_ok=True)
                        with open(os.path.join(out, "scenes", sid, f), "w", encoding="utf-8") as b:
                            json.dump(doc, b, ensure_ascii=False)
                    scenes_.append(sid)
            texts_ = purgatorio_texts(s["purgatorio"], fights_)
            with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"format": FORMAT, "kind": "stages", "skins": [key], "scenes": scenes_,
                           "texts": [list(t) for t in texts_],
                           "stages": stage_nodes(s["purgatorio"], fights_),
                           "music": stage_music(s["purgatorio"], fights_),
                           "scene_songs": scene_songs(s["purgatorio"])}, f, indent=1)
            notes_ = [f"{len(scenes_)} scenes"] + ([f"no story written yet for {', '.join(missing_)}"] if missing_ else [])
            results[key] = (True, "; ".join([m for m in [msg] if m] + notes_))
        except Exception as e:
            shutil.rmtree(out, ignore_errors=True)
            results[key] = (False, f"purgatorio: {failure(data_dir, key, e)}")
        log(f"  {'ok  ' if results[key][0] else 'FAIL'} {key}: {results[key][1]}")

    # card pictures in a file of their own: built/<skin>.card
    if static:
        for key in keys:
            s, out = skins[key], os.path.join(built_root, key + CARD)
            if not s.get("card") or key in merged or not results.get(key, (False,))[0]:
                shutil.rmtree(out, ignore_errors=True)
                continue
            try:
                art_ = _card_art(s, data_dir)
                path = cards.find_bundle(game_dir, cache, card_identity(s))
                env = game.unitypy().load(path)
                n = cards.apply(env, card_identity(s), art_)
                raw = env.file.save(packer="none")
                findings = audit.card(path, raw, card_identity(s))
                if findings:
                    raise cards.CardError("audit: " + "; ".join(findings))
                shutil.rmtree(out, ignore_errors=True)
                os.makedirs(out)
                rel = _write(out, cache, path, raw)
                with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
                    json.dump({"format": FORMAT, "kind": "card", "skins": [key], "files": [rel],
                               "identity": card_identity(s)}, f, indent=1)
                note = f"card art: {n} pictures of {card_identity(s)}"
            except Exception as e:
                shutil.rmtree(out, ignore_errors=True)
                note = f"no card art ({failure(data_dir, key, e)})"
            ok, msg = results[key]
            results[key] = (ok, f"{msg}; {note}")
            log(f"  card {key}: {note}")

    # covers: an identity of our own's own card pictures - its villain's story portrait, and its pfp
    # from the body it wears standing idle in a fight (that frame for everything when it has no portrait)
    if static:
        wanted = [k for k in keys if skins[k]["kind"] == "identity" and (skins[k].get("cover") or skins[k].get("cover_art")
                  or skins[k].get("source") or skins[k].get("helper") or skins[k].get("lor") or skins[k].get("pfp")
                  or skins[k].get("card_mod") or (skins[k].get("mod") or {}).get("folder"))
                  and results.get(k, (False,))[0]]
        for k in keys:
            if k not in wanted:
                shutil.rmtree(os.path.join(built_root, k + COVER), ignore_errors=True)
        found, idles = {}, {}
        body_of = {k: covers.idle_body(skins[k], ids, helper_units) for k in wanted}
        if wanted:
            try:
                found = covers.portraits(game_dir, cache, {skins[k]["cover"] for k in wanted if skins[k].get("cover")},
                                         os.path.join(data_dir, "art", "covers"))
            except Exception as e:
                log(f"  covers: the story portraits couldn't be read ({failure(data_dir, 'covers', e)})")
            try:
                idles = covers.idle_frames(game_dir, cache, data_dir, set(body_of.values()),
                                           os.path.join(data_dir, "art", "covers", "idle"), log=log)
            except Exception as e:
                log(f"  covers: the idle frames couldn't be read ({failure(data_dir, 'covers', e)})")
        for k in wanted:
            s, out = skins[k], os.path.join(built_root, k + COVER)
            try:
                portrait, idle = found.get(s.get("cover")), idles.get(body_of.get(k))
                face, zoom, bg, pfp_face, pfp_art, pfp_info = s.get("cover_face"), s.get("cover_zoom"), None, None, None, None
                if s.get("cover_art"):                  # <data dir>/art/cards/<name>/, else the shipped one
                    mine = cards.load_art(cards.art_dir(data_dir, s["cover_art"]))
                    portrait, bg = mine["normal"], mine["bg"]
                    idle = None                         # its pfp from its art: the body it wears is its sinner's
                    face = face or mine["spec"].get("face")
                    pfp_face = mine["spec"].get("pfp_face")
                    pfp_art = mine.get("profile")         # a pfp picture of its own (profile.png)
                    zoom = zoom if zoom is not None else mine["spec"].get("zoom")
                stand = s.get("standing") or skins.get(character(skins, k), {}).get("standing")
                if stand and not s.get("cover_art"):    # its story standing, as the Library drew it (friend, 12-15)
                    from PIL import Image
                    with Image.open(story_asset(data_dir, "standings", "src", stand)) as im_:
                        portrait, idle = im_.convert("RGBA"), None
                    s = dict(s, cover="story standing")
                elif s.get("lor") and not s.get("cover") and not s.get("cover_art"):
                    # a Ruina identity: its card and pfp are its standing pose (the body its base
                    # lends the game is its sinner's, never shown)
                    from . import lor as lormod
                    got = lormod.shipped_poses(s["lor"]["bundle"], s["lor"]["prefab"], s["lor"].get("head")) or {}
                    portrait = got.get("Default", (None,))[0]
                    idle = portrait if not face else None    # its pfp framed on its face, as a body's is
                    s = dict(s, cover="Ruina pose")
                card_mod = None if s.get("cover_art") else (s.get("card_mod") or (s.get("mod") or {}).get("folder"))
                shipped = covers.mod_cards(mod_root(mods_dir(data_dir), card_mod)) if card_mod else {}
                if shipped:                             # only what the mod drew: the game's own card isn't news
                    shipped = covers.changed(shipped, covers.stock_pictures(game_dir, cache, shipped["_of"]))
                if s.get("pfp"):                        # a pfp picture of its own, over whatever else it has
                    try:                                # (the player's own: none here is no reason to lose the rest)
                        pfp_art = covers.pfp_picture(data_dir, s["pfp"], s.get("pfp_box"))
                        # and the tall card the identity select list shows, from the same picture
                        pfp_info = covers.pfp_card(data_dir, s["pfp"], s.get("pfp_box"), theme=theme_of(s))
                    except covers.CoverError as e:
                        log(f"  cover {k}: {e}")
                of_ = s.get("pfp_of")                   # another skin's built body for its pfp (Greencliff's green one)
                if of_ in skins and pfp_art is None and os.path.isdir(os.path.join(built_root, of_, "files")):
                    seen = covers.built_idle(os.path.join(built_root, of_, "files"),
                                             pfp_body(of_, skins[of_], ids, helper_units, set(boss))[0])
                    if seen is not None and s.get("pfp_frame"):
                        pfp_art = covers.framed(seen, s["pfp_frame"])
                if s.get("pfp_frame") and not of_ and not face:   # the other cards look where the pfp does
                    x_, y_, n_ = s["pfp_frame"]
                    face = [x_ + n_ / 2, y_ + n_ / 4]
                overlay = {}
                if shipped and set(shipped) != set(covers.SIZES):
                    overlay, shipped = shipped, {}      # only some drawn anew: over what it would show anyway
                if shipped:                             # the ID card its mod came with (friend, 11-25)
                    from PIL import Image
                    stock = covers.stock_pictures(game_dir, cache, s.get("folder") or s["base"])
                    if pfp_art is not None:
                        shipped = dict(shipped, _profile=pfp_art.convert("RGB"))
                    elif s.get("pfp_frame"):            # its square on the mod's own full card
                        shipped = dict(shipped, _profile=covers.framed(shipped[""], s["pfp_frame"]))
                    if pfp_info is not None:
                        shipped = dict(shipped, _info=pfp_info)
                    shutil.rmtree(out, ignore_errors=True)
                    os.makedirs(os.path.join(out, "pics"))
                    files = []
                    for suffix, im in sorted(shipped.items()):
                        size = stock[suffix].size if stock.get(suffix) is not None else im.size
                        files.append(covers.file_name(s["identity"], suffix))
                        with open(os.path.join(out, "pics", files[-1]), "wb") as f:
                            f.write(covers.dxt1_file(im.convert("RGB").resize(size, Image.LANCZOS)))
                    made = f"mod {card_mod}" + (f" + pfp {s['pfp']}" if pfp_art is not None and s.get("pfp") else "")
                    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
                        json.dump({"format": FORMAT, "kind": "cover", "skins": [k], "identity": s["identity"],
                                   "from": made, "files": files}, f, indent=1)
                    note = f"cover: {made} ({len(files)} pictures)"
                    ok, msg = results[k]
                    results[k] = (ok, f"{msg}; {note}")
                    log(f"  cover {k}: {note}")
                    continue
                if card_mod and portrait is None and idle is None and pfp_art is None and not overlay and not (
                        s.get("cover") or s.get("lor") or s.get("source") or s.get("helper")):
                    shutil.rmtree(out, ignore_errors=True)  # a mod with no card of its own: its folder's, as before
                    continue
                if portrait is None and idle is None and pfp_art is not None and not (
                        s.get("cover") or s.get("cover_art") or s.get("lor")):
                    # only its pfp: the other card pictures stay its folder's (the client patch
                    # falls back picture by picture)
                    stock = covers.stock_pictures(game_dir, cache, s.get("folder") or s["base"])
                    size = stock["_profile"].size if stock.get("_profile") is not None else covers.SIZES["_profile"]
                    shutil.rmtree(out, ignore_errors=True)
                    os.makedirs(os.path.join(out, "pics"))
                    files = [covers.file_name(s["identity"], "_profile")]
                    from PIL import Image
                    with open(os.path.join(out, "pics", files[0]), "wb") as f:
                        f.write(covers.dxt1_file(pfp_art.convert("RGB").resize(size, Image.LANCZOS)))
                    if pfp_info is not None:            # the identity select list's tall card too
                        files.append(covers.file_name(s["identity"], "_info"))
                        info_size = stock["_info"].size if stock.get("_info") is not None else covers.SIZES["_info"]
                        with open(os.path.join(out, "pics", files[-1]), "wb") as f:
                            f.write(covers.dxt1_file(pfp_info.resize(info_size, Image.LANCZOS)))
                    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
                        json.dump({"format": FORMAT, "kind": "cover", "skins": [k], "identity": s["identity"],
                                   "from": f"pfp {s['pfp']}", "files": files}, f, indent=1)
                    note = f"cover: pfp {s['pfp']} (its other card pictures its folder's)"
                    ok, msg = results[k]
                    results[k] = (ok, f"{msg}; {note}")
                    log(f"  cover {k}: {note}")
                    continue
                if portrait is None and idle is None:
                    raise covers.CoverError(f"no story portrait {s.get('cover')} nor idle frame of {body_of[k]} in the game's cache")
                stock = covers.stock_pictures(game_dir, cache, s.get("folder") or s["base"])
                shutil.rmtree(out, ignore_errors=True)
                os.makedirs(os.path.join(out, "pics"))
                files = []
                art, face = (portrait, face) if portrait is not None else (idle, face or covers.sprite_face(idle))
                pics_ = covers.pictures(art, stock, face, float(zoom if zoom is not None else 1.0) if portrait is not None else 1.0,
                                        pfp=idle, bg=bg if portrait is not None else None,
                                        pfp_face=pfp_face if portrait is not None else None,
                                        theme=theme_of(s), pfp_art=pfp_art, pfp_frame=None if of_ else s.get("pfp_frame"))
                if pfp_info is not None:                # the identity select list's card: from the pfp's picture
                    from PIL import Image
                    pics_["_info"] = pfp_info.resize(pics_["_info"].size, Image.LANCZOS)
                for suffix_, im_ in overlay.items():    # what its mod drew anew (a pfp of its own still wins)
                    if (suffix_ == "_profile" and pfp_art is not None) or (suffix_ == "_info" and pfp_info is not None):
                        continue
                    from PIL import Image
                    pics_[suffix_] = im_.convert("RGB").resize(pics_[suffix_].size, Image.LANCZOS)
                for suffix, im in pics_.items():
                    files.append(covers.file_name(s["identity"], suffix))
                    with open(os.path.join(out, "pics", files[-1]), "wb") as f:
                        f.write(covers.dxt1_file(im))
                made = ([f"art {s['cover_art']}"] if s.get("cover_art") else [f"story {s['cover']}"]) if portrait is not None else []
                made += [f"mod {card_mod} ({', '.join(x or 'card' for x in sorted(overlay))})"] if overlay else []
                made += [f"idle {body_of[k]}"] if idle is not None and idle is not portrait else []
                with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
                    json.dump({"format": FORMAT, "kind": "cover", "skins": [k], "identity": s["identity"],
                               "from": " + ".join(made), "files": files}, f, indent=1)
                note = "cover: " + " + ".join(made)
            except Exception as e:
                shutil.rmtree(out, ignore_errors=True)
                note = f"no cover ({failure(data_dir, k, e)}): it shows its folder's card"
            ok, msg = results[k]
            results[k] = (ok, f"{msg}; {note}")
            log(f"  cover {k}: {note}")

    # every other skin's pfp: its body standing idle in a fight
    if static:
        _pfps(keys, skins, results, ids, helper_units, set(boss), game_dir, cache, data_dir, built_root, log)
        stock_pfps(game_dir, cache, data_dir, built_root, log, want_dress)
    # the name each skin's identity shows in game: the character it became, not the identity it
    # borrowed (Matthias, not "Ring Pointillist Student") - names.json, read by client.names
    # (a build of some skins keeps the names of the others it didn't build)
    names_path = os.path.join(built_root, "names.json")
    try:
        with open(names_path, encoding="utf-8") as f:
            kept = [e for e in json.load(f).get("names") or [] if isinstance(e, dict) and e.get("skin") not in keys]
    except (OSError, ValueError, AttributeError):
        kept = []
    named = kept + [dict({"skin": k, "identity": skins[k]["identity"]}, **name_entry(skins[k], k, skins[k]["identity"], text))
                    for k in keys if skins[k]["kind"] in NAME_KINDS and results.get(k, (False,))[0]]
    try:
        with open(names_path + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"format": FORMAT, "names": sorted(named, key=lambda e: str(e.get("skin")))}, f, indent=1, ensure_ascii=False)
        os.replace(names_path + ".tmp", names_path)
    except OSError as e:
        log(f"  names: {e}")
    return results


NAME_KINDS = ("repaint", "tint", "helper", "boss", "kit")    # skins that make an identity someone else


PFP_KINDS = ("repaint", "tint", "helper", "boss")    # a kit changes moves only: it looks as it did


STOCK_PFPS = "pfps"   # built/pfps/: the player's pictures for the game's own identities (skins.json "pfps")


def stock_pfp_list():
    """{identity id: {"pfp": picture name, "pfp_box": [x, y, size]}} - skins.json "pfps": the
    player's pictures for the game's own identities (their pfp and their tall card)."""
    with resources.files("limbus_skins").joinpath("data/skins.json").open(encoding="utf-8") as f:
        want = json.load(f).get("pfps") or {}
    out = {}
    for ident, e in want.items():
        if str(ident).isdigit() and 0 < int(ident) < 10 ** 9 and isinstance(e, dict) and e.get("pfp"):
            out[int(ident)] = e
    return out


def stock_pfps(game_dir, cache, data_dir, built_root, log=print, dresses=()):
    """built/pfps/: for each of skins.json "pfps", the identity's pfp ("_profile") and tall card
    ("_info", the identity select list's) cut from the player's picture, at the sizes of the
    identity's own; manifest.json lists the ids that have them (client.stock_pfps -> pfps.txt). dresses:
    the same for a dress with a "pfp", shown only while it is worn."""
    from PIL import Image
    out = os.path.join(built_root, STOCK_PFPS)
    shutil.rmtree(out, ignore_errors=True)
    want = stock_pfp_list()
    worn = {s["identity"]: s for s in dresses if s.get("pfp")}
    want = {**want, **worn}
    if not want:
        return
    os.makedirs(os.path.join(out, "pics"))
    done, files = [], []
    for ident, e in sorted(want.items()):
        try:
            square = covers.pfp_picture(data_dir, e["pfp"], e.get("pfp_box"))
            tall = covers.pfp_card(data_dir, e["pfp"], e.get("pfp_box"))
        except covers.CoverError as err:
            log(f"  pfp {ident}: {err}: the game's own")
            continue
        try:
            stock = covers.stock_pictures(game_dir, cache, ident)
        except Exception as err:                # the game's own sizes unread: the usual ones
            log(f"  pfp {ident}: the game's own card couldn't be read ({failure(data_dir, 'pfps', err)})")
            stock = {}
        for suffix, im in (("_profile", square), ("_info", tall)):
            size = stock[suffix].size if stock.get(suffix) is not None else covers.SIZES[suffix]
            files.append(covers.file_name(ident, suffix))
            with open(os.path.join(out, "pics", files[-1]), "wb") as f:
                f.write(covers.dxt1_file(im.convert("RGB").resize(size, Image.LANCZOS)))
        done.append(ident)
        log(f"  pfp {ident}: {e['pfp']} (pfp + identity select card)")
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"format": FORMAT, "kind": "pfps", "ids": done, "files": files, "worn": sorted(worn)}, f, indent=1)


def pfp_body(key, skin, ids, helper_units, boss=()):
    """(appearance, built) of the body a skin's pfp shows: built when it's the skin's own build (a
    repaint or a tint, in its own colours), else the body as the game draws it (a helper's, a boss's)."""
    if skin["kind"] == "helper":
        return (helper_units.get(skin.get("helper")) or {}).get("appearance"), False
    if boss_form(key, skin, boss):
        return skin.get("source"), False
    return (ids.get(skin["identity"]) or {}).get("appearance"), True


def _pfps(keys, skins, results, ids, helper_units, boss, game_dir, cache, data_dir, built_root, log):
    """built/<skin>.cover holding one picture, the identity's pfp: the skin's body standing idle in a
    fight, framed on its face. The client patch shows it for that identity's id while the skin is on
    (client.py lists the identity with no name of its own: its card and name stay the game's)."""
    want = [k for k in keys if skins[k]["kind"] in PFP_KINDS and results.get(k, (False,))[0]]
    for k in keys:
        if skins[k]["kind"] != "identity" and k not in want:
            shutil.rmtree(os.path.join(built_root, k + COVER), ignore_errors=True)
    if not want:
        return
    body = {k: pfp_body(k, skins[k], ids, helper_units, boss) for k in want}
    cached = {}
    try:
        cached = covers.idle_frames(game_dir, cache, data_dir, {a for a, own in body.values() if a and not own},
                                    os.path.join(data_dir, "art", "covers", "idle"), log=log)
    except Exception as e:
        log(f"  pfps: the idle frames couldn't be read ({failure(data_dir, 'pfps', e)})")
    for k in want:
        s, out = skins[k], os.path.join(built_root, k + COVER)
        app, own = body[k]
        try:
            stock = covers.stock_pictures(game_dir, cache, s["identity"])
            size = stock["_profile"].size if stock.get("_profile") is not None else covers.SIZES["_profile"]
            pic, made = None, f"idle {app}"
            if s.get("pfp"):                            # a pfp picture of its own
                try:
                    square = covers.pfp_picture(data_dir, s["pfp"], s.get("pfp_box"))
                    pic = covers.grounded(square, size, stock.get("_profile", stock.get("", square)))
                    made = f"pfp {s['pfp']}"
                except covers.CoverError as e:
                    log(f"  pfp {k}: {e}")
            if pic is None:
                if not app:
                    raise covers.CoverError("its body isn't known")
                if own:
                    try:
                        idle = covers.built_idle(os.path.join(built_root, k, "files"), app)
                    except Exception as e:              # a body that won't render keeps the game's pfp
                        raise covers.CoverError(f"its idle didn't render: {e}")
                else:
                    idle = cached.get(app)
                if idle is None:
                    raise covers.CoverError(f"no idle frame of {app}")
                if s.get("pfp_frame"):
                    pic = covers.grounded(covers.framed(idle, s["pfp_frame"]), size, stock.get("_profile", stock.get("", idle)))
                else:
                    pic = covers.profile(idle, stock)
            name = covers.file_name(s["identity"], "_profile")
            shutil.rmtree(out, ignore_errors=True)
            os.makedirs(os.path.join(out, "pics"))
            with open(os.path.join(out, "pics", name), "wb") as f:
                f.write(covers.dxt1_file(pic))
            with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"format": FORMAT, "kind": "cover", "pfp": True, "skins": [k], "identity": s["identity"],
                           "from": made, "files": [name]}, f, indent=1)
            note = f"pfp: {made}"
        except Exception as e:
            shutil.rmtree(out, ignore_errors=True)
            note = f"no pfp ({failure(data_dir, k, e)}): the game's own"
        ok, msg = results[k]
        results[k] = (ok, f"{msg}; {note}")
        log(f"  pfp {k}: {note}")


def shift_rule(skin, ids, identity_rec=None):
    """A skin's "shift" ({"to": identity id, "hp": percent and/or "skill": its slot "1", "2"...})
    as the client patch takes it: {"from": "<identity>_" (any body of the skin's identity - LCB
    Heathcliff has a Canto VI one too), "to": that identity's body, "hp": percent, "skill": skill id}
    - the unit turns into the other body the first time its HP falls below that percent of its max,
    or when it starts that skill (myosotis's HpShiftPatch). identity_rec: the skin identity's
    record, to find the skill's id. None without a shift; ValueError for one that can't work."""
    sh = skin.get("shift")
    if not sh:
        return None
    to = ids.get(sh.get("to"), {}).get("appearance")
    if not to or skin["identity"] not in ids:
        raise ValueError(f"shift: identity {sh.get('to')} isn't in this game version")
    out = {"from": f"{skin['identity']}_", "to": to}
    if "hp" in sh:
        if not isinstance(sh["hp"], int) or not 1 <= sh["hp"] <= 99:
            raise ValueError("shift: hp must be a percent, 1-99")
        out["hp"] = sh["hp"]
    if "skill" in sh:
        mine = [a["skillId"] for a in helpers.lit((identity_rec or {}).get("attributeList"))]
        n = str(sh["skill"])
        if not n.isdigit() or not 1 <= int(n) <= len(mine):
            raise ValueError(f"shift: the identity has no skill {n}")
        out["skill"] = mine[int(n) - 1]
    if "hp" not in out and "skill" not in out:
        raise ValueError("shift: needs an hp percent or a skill")
    return out


def built_dirs(data_dir, keys, boss=()):
    """[(label, files dir)] for the built skins among keys (helpers and boss skills share
    one folder)."""
    root = os.path.join(data_dir, "built")
    out, seen = [], set()
    skins = catalog()
    edits = skill_edits([k for k in keys if k in skins], skins, boss)
    try:
        with open(os.path.join(root, "helpers", "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
    except (OSError, ValueError):
        man = {}
    cards_seen = set()                      # card files: one per game file (two skins may draw the same card)
    for k in keys:
        folders = ["helpers"] if k in skins and (shares_static(skins[k]) or boss_form(k, skins[k], boss)) else [k, k + FORMS]
        if k in skins and skins[k]["kind"] == "fight":
            folders.append(k)
        if k in edits and k in man.get("skills", []):
            folders.append("helpers")
        folders.append(k + CARD)
        for folder in folders:
            files = os.path.join(root, folder, "files")
            if folder in seen or not os.path.isdir(files):
                continue
            if folder == "helpers" and k not in man.get("skins", []) + man.get("skills", []):
                continue                    # built without this skin - needs a rebuild
            if folder.endswith(CARD):
                try:
                    with open(os.path.join(root, folder, "manifest.json"), encoding="utf-8") as f:
                        rels = tuple(json.load(f).get("files", []))
                except (OSError, ValueError):
                    continue
                if rels in cards_seen:
                    continue
                cards_seen.add(rels)
            seen.add(folder)
            out.append((folder, files))
    return out
