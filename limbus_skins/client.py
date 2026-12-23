"""The client patch's settings for what limbus-skins swapped in. myosotis, the private server's
client patch, reads them from its own folder (the one with myosotis.ini, beside its DLL):

  myosotis.ini   green_coin_skills = <skill ids>   skills recoloured to Gluttony draw green coins
                 hp_shift = <from>><to>@<percent>   a body the unit turns into at low HP
                            <from>><to>#<skill id>  ...or on using that skill
                            <from>><to>!            ...or at the killing blow (a body with no death of its own)
  skilltext.txt  names and descriptions of our own for the skills a skin rewrote
  allies.txt     each identity of our own: the identity whose card it shows, and its name; and
                 each identity a skin that's on has a pfp for, as itself with no name (its card
                 and name stay the game's)
  allynames.txt  for each named one: how the game words the identity it is shown as (its title and
                 its name), and its own title (empty: that identity's) - the patch puts ours in their
                 place in whatever the game shows
  covers/        an ally's own card pictures (covers.py), and those skins' pfps:
                 <id>_normal<suffix>.dxt
  title/         the title screen's background and logo, when chosen (title.py)
  skillicons/    a skill's own icon, from the mod an identity's body is: <skill id>.dxt
  bufficons/     a buff's own icon, from such a mod: <buff keyword>.dxt

A boss skin (a boss's own body on a sinner) needs the patch itself to be new enough: wears_bosses.

They come from the manifests of what was built (built/<folder>/manifest.json), and only from the
folders in this session (session.json): a build the game outdated, and so skipped, gets
nothing. `run` sets them in a private-server package's client folders for the session and
clears them after; `limbus-skins client [--off] <folder>...` does it by hand.
"""
import glob
import json
import os
import re
import shutil

GREEN = "green_coin_skills"
BLACK = "black_coin_skills"
FIXED_SP = "fixed_sp"
SHIFT = "hp_shift"
APPEARANCE = re.compile(r"[A-Za-z0-9_]{1,80}")
COVER = re.compile(r"\d{1,9}_normal[a-z_]{0,40}\.dxt")


def _json(path):
    try:
        with open(path, encoding="utf-8") as f:
            out = json.load(f)
        return out if isinstance(out, dict) else {}
    except (OSError, ValueError):
        return {}


def _manifest(data_dir, folder):
    return _json(os.path.join(data_dir, "built", folder, "manifest.json"))


def applied(data_dir):
    """The built folders in this session (session.json; none without one)."""
    mods = _json(os.path.join(data_dir, "session.json")).get("mods")
    return {m for m in mods if isinstance(m, str)} if isinstance(mods, list) else set()


def green_skills(data_dir):
    """The skill ids the helpers build recoloured to Gluttony ([] if none)."""
    try:
        return sorted(int(i) for i in _manifest(data_dir, "helpers").get("green_skills", []))
    except (ValueError, TypeError):
        return []


def black_skills(data_dir):
    """The skill ids whose coins draw black ([] if none): the Black Silence's."""
    try:
        return sorted(int(i) for i in _manifest(data_dir, "helpers").get("black_skills", []))
    except (ValueError, TypeError):
        return []


def fixed_sp(data_dir):
    """{identity: the SP it is held at} for identities that say so (the Black Silence: -45)."""
    got = _manifest(data_dir, "helpers").get("fixed_sp")
    if not isinstance(got, dict):
        return {}
    return {int(k): v for k, v in got.items() if k.isdigit() and len(k) <= 9 and isinstance(v, int) and -45 <= v <= 45}


def skill_texts(data_dir):
    """{skill id (str): {"name", "desc", "flavor", "coins"}} from the helpers build ({} if none);
    entries that aren't a skill id and a dict are left out."""
    texts = _manifest(data_dir, "helpers").get("skill_texts")
    if not isinstance(texts, dict):
        return {}
    return {k: v for k, v in texts.items() if k.isdigit() and len(k) <= 9 and isinstance(v, dict)}


def new_skills(data_dir):
    """{new skill id: the skill it is a copy of} from the helpers build: identities' own skills."""
    got = _manifest(data_dir, "helpers").get("new_skills")
    out = {}
    for k, v in (got.items() if isinstance(got, dict) else []):
        if str(k).isdigit() and len(str(k)) <= 9 and isinstance(v, int) and 0 < v < 10 ** 9 and int(k) != v and int(k) > 0:
            out[int(k)] = v
    return out


def allies(data_dir):
    """[(id, folder, name)] for the identities of our own the helpers build adds: the identity
    whose card each shows (its base's when none is named), and its name in the game."""
    out = []
    for e in _manifest(data_dir, "helpers").get("identities") or []:
        try:
            i, folder = int(e["id"]), int(e.get("folder") or e["base"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append((i, folder, coloured(str(e.get("name") or ""), e)))
    return sorted(out)


TEXT = ("folder_title", "folder_name", "title")


COLOUR = re.compile(r"#[0-9a-f]{6}")


def coloured(text, e):
    """text in the entry's own colour ("color": an identity of ours), as the game's text draws it."""
    c = e.get("color")
    return f"<color={c}>{text}</color>" if text and isinstance(c, str) and COLOUR.fullmatch(c) else text


def _wording(e):
    """(folder title, folder name, title) from a manifest or names.json entry, or None without any."""
    got = tuple(e.get(k) if isinstance(e.get(k), str) else "" for k in TEXT)
    got = got[:2] + (coloured(got[2], e),)
    return got if any(got) else None


def wordings(data_dir, live):
    """{identity: (folder title, folder name, title)} for the named identities this session: the
    helpers build's own ones and the skins in live that rename theirs (allynames.txt)."""
    out = {}
    for e in _json(os.path.join(data_dir, "built", "names.json")).get("names") or []:
        if isinstance(e, dict) and e.get("skin") in live and isinstance(e.get("identity"), int) and _wording(e):
            out[e["identity"]] = _wording(e)
    for e in _manifest(data_dir, "helpers").get("identities") or []:
        if isinstance(e, dict) and isinstance(e.get("id"), int) and _wording(e):
            out[e["id"]] = _wording(e)
    return out


MUSIC = re.compile(r"[A-Za-z0-9_-]{1,60}\.(ogg|mp3|wav|flac)")


def track(data_dir, name):
    """Where a song is: this machine's <data dir>/music/<name>, else the one limbus-skins ships
    (data/music/), else None."""
    from importlib import resources
    mine = os.path.join(data_dir, "music", name)
    if os.path.isfile(mine):
        return mine
    shipped = str(resources.files("limbus_skins").joinpath("data", "music", name))
    return shipped if os.path.isfile(shipped) else None


def fight_music(data_dir, live):
    """[(request, dungeon id, file name, path, second)] for the fights in live whose music is here
    (track()). A stage whose own song isn't here keeps the game's music. second: (file name, path, start in ms) of the track its second phase moves to,
    or None when it has none (or that file isn't here)."""
    out = []
    story_stages = {}                               # fight -> its Purgatorio stage: the same song there
    own = {}                                        # a stage with a song of its own: node -> its file
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*", "manifest.json"))):
        m = _json(man)
        if m.get("kind") == "stages" and set(m.get("skins") or []) & live and isinstance(m.get("stages"), dict):
            for f, n in m["stages"].items():      # a node, or the nodes of a fight split over stages
                nodes = [n] if isinstance(n, int) else n if isinstance(n, list) else []
                story_stages.setdefault(f, []).extend(x for x in nodes if isinstance(x, int) and 0 < x < 10 ** 9)
            for n, mus in (m.get("music") or {}).items() if isinstance(m.get("music"), dict) else []:
                if str(n).isdigit() and isinstance(mus, dict) and isinstance(mus.get("file"), str) and MUSIC.fullmatch(mus["file"]):
                    own[int(n)] = mus["file"]
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*", "manifest.json"))):
        m = _json(man)
        mus = m.get("music")
        if m.get("kind") != "fight" or not isinstance(mus, dict) or not set(m.get("skins") or []) & live:
            continue
        req, dungeon, name = mus.get("request"), mus.get("dungeon"), mus.get("file")
        if not (isinstance(req, str) and req.isalnum() and isinstance(dungeon, int) and 0 < dungeon < 10 ** 9
                and isinstance(name, str) and MUSIC.fullmatch(name)):
            continue
        path = track(data_dir, name)
        if not path:
            continue
        second, sec = None, mus.get("second")
        if isinstance(sec, dict) and isinstance(sec.get("file"), str) and MUSIC.fullmatch(sec["file"]) \
                and isinstance(sec.get("at", 0), int) and 0 <= sec.get("at", 0) < 10 ** 8:
            p2 = track(data_dir, sec["file"])
            if p2:
                second = (sec["file"], p2, sec.get("at", 0))
        out.append((req, dungeon, name, path, second))
        fight = os.path.basename(os.path.dirname(man))
        for node in story_stages.get(fight, []):
            mine = own.get(node)
            if mine:
                if track(data_dir, mine):
                    out.append(("EnterStageBattle", node, mine, track(data_dir, mine), None))
            else:
                out.append(("EnterStageBattle", node, name, path, second))
    return out


STORY_FILE = re.compile(r"[a-z0-9-]{1,80}\.(pic|ogg|mp3|wav)")


def _fights(data_dir, live):
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*", "manifest.json"))):
        m = _json(man)
        if m.get("kind") == "fight" and set(m.get("skins") or []) & live:
            yield os.path.dirname(man), m


def fight_stories(data_dir, live):
    """[(when, enemy id, file name, path, fight)] for the story pictures of the fights in live (built
    into built/<fight>/story/), in the order they were written; `fight` keeps each fight's start and
    fuse pictures its own (the client patch reads it as story.txt's fourth column)."""
    out = []
    for folder, m in _fights(data_dir, live):
        fight = os.path.basename(folder)
        for line in m.get("story") if isinstance(m.get("story"), list) else []:
            when, unit, name = (line.get("when"), line.get("unit"), line.get("file")) if isinstance(line, dict) else (None,) * 3
            if when not in ("start", "half", "one", "fuse", "enter", "pray") or not isinstance(unit, int) or not 0 <= unit < 10 ** 9 \
                    or (unit > 0) != (when in ("half", "one", "enter", "pray")) or not isinstance(name, str) or not (name == "-" or STORY_FILE.fullmatch(name)
                                                                      or (name[:1] == "@" and SCENE_ID.fullmatch(name[1:]))):
                continue
            form = line.get("phase", 0)
            if not isinstance(form, int) or not 0 <= form < 100:
                continue
            tag = f"{fight}\t{form}" if form else fight     # a boss's later form: story.txt's fifth column
            if (name == "-" or name[:1] == "@") and re.fullmatch(r"[a-z0-9-]{1,60}", fight):   # no picture: a fusion, a scene
                out.append((when, unit, name, None, tag))
                continue
            path = os.path.join(folder, "story", name)
            if os.path.isfile(path) and re.fullmatch(r"[a-z0-9-]{1,60}", fight):
                out.append((when, unit, name, path, tag))
    return out


SCENE_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
TEXT_TABLES = ("part", "chapter", "node")
OWN_TABLES = ("passive", "buf", "keyword")      # an identity's own passives and buffs: the helpers build's "words"


APPEARANCE = re.compile(r"[A-Za-z0-9_]{0,80}")


def fight_phases(data_dir, live):
    """phases.txt's lines for the fights in live: a boss's later forms, in order (StoryPatch)."""
    out = []
    for _, m in _fights(data_dir, live):
        for p in m.get("phases") if isinstance(m.get("phases"), list) else []:
            try:
                unit, at, body = int(p["unit"]), int(p["at"]), str(p.get("body") or "")
                pairs = [(int(a), int(b)) for a, b in p.get("skills") or []]
                passives = [int(x) for x in p.get("passives") or []]
            except (KeyError, TypeError, ValueError):
                continue
            if 0 < unit < 10 ** 9 and 1 <= at <= 99 and APPEARANCE.fullmatch(body) \
                    and all(0 < x < 10 ** 9 for pr in pairs for x in pr) and all(0 < x < 10 ** 9 for x in passives):
                out.append(f"{unit}\t{at}\t{body}\t" + ",".join(f"{a}:{b}" for a, b in pairs) + "\t"
                           + ",".join(map(str, passives)) + "\n")
    return out


def fight_flights(data_dir, live):
    """flee.txt's lines for the fights in live: a boss that runs below a share of its HP (StoryPatch)."""
    out = []
    for _, m in _fights(data_dir, live):
        for f in m.get("flee") if isinstance(m.get("flee"), list) else []:
            unit, at = (f.get("unit"), f.get("at")) if isinstance(f, dict) else (None, None)
            if isinstance(unit, int) and 0 < unit < 10 ** 9 and isinstance(at, int) and 1 <= at <= 99:
                out.append(f"{unit}\t{at}\n")
    return out


def stage_scenes(data_dir, live):
    """({file name: path} of the scenes the stages in live play - <id>.text.json / <id>.effect.json,
    the game's own story format - and [(table, id, field, value)] of the words they show) from the
    built stages (Purgatorio: built/<rule>/)."""
    files, texts = {}, []
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*", "manifest.json"))):
        m = _json(man)
        if m.get("kind") not in ("stages", "fight") or not set(m.get("skins") or []) & live:
            continue
        folder = os.path.dirname(man)
        for sid in m.get("scenes") if isinstance(m.get("scenes"), list) else []:
            if not isinstance(sid, str) or not SCENE_ID.fullmatch(sid):
                continue
            pair = {f"{sid}.{part}.json": os.path.join(folder, "scenes", sid, f"{part}.json") for part in ("text", "effect")}
            if all(os.path.isfile(x) for x in pair.values()):
                files.update(pair)
        for t in m.get("texts") if isinstance(m.get("texts"), list) else []:
            if (isinstance(t, list) and len(t) == 4 and t[0] in TEXT_TABLES and all(isinstance(x, str) for x in t)
                    and not any(c in x for x in t for c in "\t\n\r")):
                texts.append(tuple(t))
    return files, texts


def own_words(data_dir, live):
    """[(table, id, field, value)]: what the game shows for the passives and buffs of the identities in
    live (built/helpers' "words"), line breaks written \\n."""
    out = []
    for t in _manifest(data_dir, "helpers").get("words") or []:
        if (isinstance(t, list) and len(t) == 5 and all(isinstance(x, str) for x in t) and t[0] in live and t[1] in OWN_TABLES
                and re.fullmatch(r"[A-Za-z0-9_]{1,40}", t[2]) and t[3] in ("name", "desc", "summary", "flavor")):
            out.append((t[1], t[2], t[3], t[4].replace("\t", " ").replace("\r", "").replace("\n", "\\n")))
    return out


def kit_file(data_dir, live):
    """kit.txt: what the client patch does for the identities in live (KitPatch), one a line:
    "key=value", separated by spaces."""
    lines = []
    for key, kit in sorted((_manifest(data_dir, "helpers").get("kits") or {}).items()):
        if key not in live or not isinstance(kit, dict):
            continue
        if not all(re.fullmatch(r"[a-z]{1,20}", k) and re.fullmatch(r"[A-Za-z0-9_.]{1,64}", str(v)) for k, v in kit.items()):
            continue
        lines.append(" ".join(f"{k}={v}" for k, v in kit.items()))
    return "".join(x + "\n" for x in lines)


def standings(data_dir, live):
    """[(model code, file name, path)] of our story characters' pictures (built/standings/)."""
    m = _json(os.path.join(data_dir, "built", "standings", "manifest.json"))
    if m.get("kind") != "standings" or not set(m.get("skins") or []) & live:
        return []
    out = []
    for e in m.get("standings") if isinstance(m.get("standings"), list) else []:
        if not (isinstance(e, list) and len(e) == 10 and e[9] in ("", "left", "right", "middle")
                and re.fullmatch(r"pg_[a-z0-9_]{1,40}", str(e[0])) and e[1] == f"{e[0]}.pic"
                and all(isinstance(x, str) and len(x) <= 60 and not re.search(r"[\t\r\n]", x) for x in e[2:5])
                and re.fullmatch(r"#[0-9a-fA-F]{6}", e[4]) and all(isinstance(x, (int, float)) for x in e[5:9])):
            continue
        path = os.path.join(data_dir, "built", "standings", e[1])
        if os.path.isfile(path):
            out.append((e[0], e[1], path, tuple(e[2:])))
    return out


FLOOR_MAP, FLOOR_TOP, FLOOR_FADE = "map_KETHER_Map.png", 680, 24   # Keter's floor, laid under every other map


def with_floor(img, floor):
    """img (RGB, the map's size) with Keter's floor over its bottom: rows FLOOR_TOP on, faded in
    over FLOOR_FADE rows, scaled to img's size first."""
    from PIL import Image
    floor = floor.convert("RGB").resize(img.size)
    top = round(FLOOR_TOP * img.height / 1080)
    fade = max(1, round(FLOOR_FADE * img.height / 1080))
    mask = Image.new("L", img.size, 0)
    mask.paste(255, (0, top + fade, img.width, img.height))
    for k in range(fade):
        mask.paste(round(255 * (k + 1) / (fade + 1)), (0, top + k, img.width, top + k + 1))
    return Image.composite(floor, img.convert("RGB"), mask)


def fight_stages(data_dir, live):
    """[(fight, [(request, dungeon or stage id)])] of each built fight in live: its own dungeon, then
    its story stages."""
    story_stages = {}
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*", "manifest.json"))):
        m = _json(man)
        if m.get("kind") == "stages" and set(m.get("skins") or []) & live and isinstance(m.get("stages"), dict):
            for f, n in m["stages"].items():
                nodes = [n] if isinstance(n, int) else n if isinstance(n, list) else []
                story_stages.setdefault(f, []).extend(x for x in nodes if isinstance(x, int) and 0 < x < 10 ** 9)
    out = []
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*", "manifest.json"))):
        m = _json(man)
        mus = m.get("music")
        if m.get("kind") != "fight" or not isinstance(mus, dict) or not set(m.get("skins") or []) & live:
            continue
        fight = os.path.basename(os.path.dirname(man))
        req, dungeon = mus.get("request"), mus.get("dungeon")
        if isinstance(req, str) and req.isalnum() and isinstance(dungeon, int) and 0 < dungeon < 10 ** 9:
            out.append((fight, [(req, dungeon)] + [("EnterStageBattle", node) for node in story_stages.get(fight, [])]))
    return out


def fight_maps(data_dir, live):
    """[(request, id, "<bundle>", prefab, its floor alone)] - the fights in live fought on a whole battle map
    of the player's own (local-skins.json "maps": {fight: {"bundle": a file in <data dir>/maps/, "prefab": its path in it,
    "floor": true for the floor under the fight's picture}}). Never shipped."""
    from .build import local_skins
    maps, out = local_skins().get("maps") or {}, []
    for fight, stages in fight_stages(data_dir, live):
        m = maps.get(fight) or {}
        bundle, prefab = m.get("bundle"), m.get("prefab")
        if not (isinstance(bundle, str) and re.fullmatch(r"[A-Za-z0-9_-]+\.bundle", bundle) and isinstance(prefab, str)
                and re.fullmatch(r"[A-Za-z0-9_/. -]+\.prefab", prefab) and ".." not in prefab
                and os.path.isfile(os.path.join(data_dir, "maps", bundle))):
            continue
        out.extend((req, n, bundle, prefab, m.get("floor") is True) for req, n in stages)
    return out


def fight_backdrops(data_dir, live):
    """[(request, dungeon id, "<map>.dxt", path)] - the LoR battle map each fight in live is fought
    on (skins.json fights.<fight>.battlebg: a picture in <data dir>/backgrounds/src/), made once
    into built/battlebg/; its Purgatorio stages get the same one."""
    from PIL import Image
    from .covers import dxt1_file
    from importlib import resources
    with resources.files("limbus_skins").joinpath("data/skins.json").open(encoding="utf-8") as f:
        fights = json.load(f).get("fights") or {}
    from .build import local_skins                  # the player's own fights too (never shipped)
    fights = {**fights, **(local_skins().get("fights") or {})}
    out = []
    for fight, stages in fight_stages(data_dir, live):
        name = (fights.get(fight) or {}).get("battlebg")
        if not (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+\.png", name)):
            continue
        src = os.path.join(data_dir, "backgrounds", "src", name)
        if not os.path.isfile(src):
            continue
        floor = os.path.join(data_dir, "backgrounds", "src", FLOOR_MAP)
        floored = name != FLOOR_MAP and os.path.isfile(floor)
        dst = os.path.join(data_dir, "built", "battlebg", name[:-4] + ("-floor" if floored else "") + ".dxt")
        if not os.path.isfile(dst) or os.path.getmtime(dst) < max(os.path.getmtime(p) for p in ([src, floor] if floored else [src])):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            img = Image.open(src).convert("RGB")
            with open(dst, "wb") as f:
                f.write(dxt1_file(with_floor(img, Image.open(floor)) if floored else img))
        out.extend((req, n, os.path.basename(dst), dst) for req, n in stages)
    return out


def part_cards(data_dir, live):
    """{"<part>.dxt": path} - the Part card pictures of the rules in live play that name one
    ("purgatorio": {"card": a picture in <data dir>/art/partcard/, else data/art/partcard/}), made once into
    built/partcard/."""
    from PIL import Image
    from .covers import dxt1_file
    from importlib import resources
    from .build import local_skins
    with resources.files("limbus_skins").joinpath("data/skins.json").open(encoding="utf-8") as f:
        rules = dict(json.load(f).get("rules") or {}, **(local_skins().get("rules") or {}))
    out = {}
    for key, rule in rules.items():
        spec = rule.get("purgatorio") if key in live else None
        name = (spec or {}).get("card")
        if not isinstance(name, str) or "/" in name or "\\" in name or name.startswith("."):
            continue
        src = os.path.join(data_dir, "art", "partcard", name)
        if not os.path.isfile(src):                         # else the one shipped in data/art/partcard/
            src = str(resources.files("limbus_skins").joinpath("data", "art", "partcard", name))
        if not os.path.isfile(src):
            continue
        dst = os.path.join(data_dir, "built", "partcard", f"{int(spec['part'])}.dxt")
        y = spec.get("card_y", 0.5)
        y = min(1.0, max(0.0, float(y))) if isinstance(y, (int, float)) and not isinstance(y, bool) else 0.5
        if not os.path.isfile(dst) or os.path.getmtime(dst) < os.path.getmtime(src) or _dxt_size(dst) != CARD_SIZE:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as f:
                f.write(dxt1_file(card_picture(Image.open(src).convert("RGB"), y)))
        out[os.path.basename(dst)] = dst
    return out


CARD_SIZE = (1000, 300)          # the Part card's box (700x210 in the list): a picture of that shape fills it


def card_picture(img, y=0.5):
    """img cut to CARD_SIZE's shape - the band around y (0 its top, 1 its bottom) of a taller
    picture, the middle of a wider one - at CARD_SIZE."""
    from PIL import Image
    w, h = img.size
    tw, th = CARD_SIZE
    if w * th > h * tw:
        cw = round(h * tw / th)
        box = ((w - cw) // 2, 0, (w - cw) // 2 + cw, h)
    else:
        ch = round(w * th / tw)
        top = round(min(max(h * y - ch / 2, 0), h - ch))
        box = (0, top, w, top + ch)
    return img.crop(box).resize(CARD_SIZE, Image.LANCZOS)


def _dxt_size(path):
    """(width, height) of the picture in a file dxt1_file wrote, else None."""
    import struct
    try:
        with open(path, "rb") as f:
            head = f.read(12)
        return struct.unpack("<HH", head[8:12]) if len(head) == 12 and head[:4] == b"LSD1" else None
    except OSError:
        return None


def backgrounds(data_dir, live):
    """[(scene prefix, the game's background name or "*", file name, path)] (built/backgrounds/)."""
    m = _json(os.path.join(data_dir, "built", "backgrounds", "manifest.json"))
    if m.get("kind") != "backgrounds" or not set(m.get("skins") or []) & live:
        return []
    out = []
    for l in m.get("lines") if isinstance(m.get("lines"), list) else []:
        if not (isinstance(l, list) and len(l) == 3 and all(isinstance(x, str) for x in l)
                and SCENE_ID.fullmatch(l[0]) and re.fullmatch(r"[A-Za-z0-9_. -]{1,80}|\*", l[1])
                and re.fullmatch(r"[A-Za-z0-9_-]{1,60}\.pic", l[2])):
            continue
        path = os.path.join(data_dir, "built", "backgrounds", l[2])
        if os.path.isfile(path):
            out.append((l[0], l[1], l[2], path))
    return out


def fight_pages(data_dir, live):
    """[(skill id, frame count, stem, {file name: path})] for the burning Ruina pages of the fights in
    live, and of the identities in live whose skills burn as theirs (the shared build's "pages")."""
    out = []
    helpers_ = os.path.join(data_dir, "built", "helpers")
    own = [(helpers_, {"pages": [p for p in (_manifest(data_dir, "helpers").get("pages") or [])
                                 if isinstance(p, dict) and p.get("skin") in live]})]
    for folder, m in list(_fights(data_dir, live)) + own:
        for p in m.get("pages") if isinstance(m.get("pages"), list) else []:
            sid, n, stem = (p.get("skill"), p.get("frames"), p.get("stem")) if isinstance(p, dict) else (None,) * 3
            if not (isinstance(sid, int) and 0 < sid < 10 ** 9 and isinstance(n, int) and 1 <= n <= 40
                    and isinstance(stem, str) and re.fullmatch(r"page-\d{1,9}", stem)):
                continue
            files = {f"{stem}-{k}.pic": os.path.join(folder, "story", f"{stem}-{k}.pic") for k in range(n)}
            if all(os.path.isfile(x) for x in files.values()):
                out.append((sid, n, stem, files))
    return out


def fight_intros(data_dir, live):
    """[(enemy id, file name, path)] for the boss entrance cards of the fights in live."""
    out = []
    for folder, m in _fights(data_dir, live):
        for e in m.get("intros") if isinstance(m.get("intros"), list) else []:
            unit, name = (e.get("unit"), e.get("file")) if isinstance(e, dict) else (None, None)
            if isinstance(unit, int) and 0 < unit < 10 ** 9 and isinstance(name, str) and re.fullmatch(r"intro-\d{1,9}\.pic", name):
                path = os.path.join(folder, "story", name)
                if os.path.isfile(path):
                    out.append((unit, name, path))
    return out


def fight_prayers(data_dir, live):
    """[(enemy id, HP lost before they begin, damage, speaker, line, ms between prayers or 0, card file
    name or "", its path or "", None or its box's (frames, columns, ms a frame))] for the prayers of the
    fights in live."""
    out = []
    for folder, m in _fights(data_dir, live):
        for e in m.get("prayers") if isinstance(m.get("prayers"), list) else []:
            unit, after, damage, who, says, gap, name = ((e.get("unit"), e.get("after"), e.get("damage"), e.get("who"), e.get("says"),
                                                          e.get("gap", 0), e.get("file", "")) if isinstance(e, dict) else (None,) * 7)
            if (all(isinstance(x, int) and 0 < x < 10 ** 9 for x in (unit, after, damage))
                    and all(isinstance(t, str) and 0 < len(t) <= most and not re.search(r"[\x00-\x1f<>]", t)
                            for t, most in ((who, 64), (says, 400)))
                    and isinstance(gap, int) and (gap == 0 or 300 <= gap < 10 ** 5)):
                path = os.path.join(folder, "story", name) if isinstance(name, str) and re.fullmatch(r"prayer-\d{1,9}-\d{1,2}\.pic", name) else ""
                if not (path and os.path.isfile(path)):
                    name, path = "", ""
                box = e.get("box")
                if not (path and isinstance(box, list) and len(box) == 3 and all(isinstance(x, int) and x > 0 for x in box)
                        and box[0] < 1000 and box[1] <= min(99, box[0]) and box[2] < 10 ** 4):
                    if box is not None:
                        name, path = "", ""          # a sheet shown whole would be nonsense: the line is spoken
                    box = None
                out.append((unit, after, damage, who, says, gap, name, path, tuple(box) if box else None))
    return out


def scene_song_list(data_dir, live):
    """[(scene id, file name, path, kept)] for the scene songs of the parts in live whose file is here."""
    out = []
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*", "manifest.json"))):
        m = _json(man)
        if m.get("kind") != "stages" or not set(m.get("skins") or []) & live or not isinstance(m.get("scene_songs"), dict):
            continue
        for sid, song in m["scene_songs"].items():
            name = song.get("file") if isinstance(song, dict) else None
            if SCENE_ID.fullmatch(sid) and isinstance(name, str) and MUSIC.fullmatch(name):
                path = track(data_dir, name)
                if path:
                    out.append((sid, name, path, bool(song.get("keep"))))
    return out


def fight_openings(data_dir, live):
    """[(enemy id, ms until the second track, ms into the opening, speaker, line)] for the openings of
    the fights in live."""
    out = []
    for _, m in _fights(data_dir, live):
        for e in m.get("opening") if isinstance(m.get("opening"), list) else []:
            row = tuple(e.get(k) for k in ("unit", "music_at", "at", "who", "says")) if isinstance(e, dict) else (None,) * 5
            unit, music_at, at, who, says = row
            if (isinstance(unit, int) and 0 < unit < 10 ** 9 and all(isinstance(x, int) and 0 <= x < 10 ** 7 for x in (music_at, at))
                    and all(isinstance(t, str) and 0 < len(t) <= most and not re.search(r"[\x00-\x1f<>]", t)
                            for t, most in ((who, 64), (says, 400)))):
                out.append(row)
    return out


def fight_lines(data_dir, live):
    """[(unit id, cue, n, speaker, line)] for the battle lines of the fights in live."""
    out = []
    for _, m in _fights(data_dir, live):
        for e in m.get("lines") if isinstance(m.get("lines"), list) else []:
            row = tuple(e.get(k) for k in ("unit", "cue", "n", "who", "says")) if isinstance(e, dict) else (None,) * 5
            unit, cue, n, who, says = row
            if (isinstance(unit, int) and 0 < unit < 10 ** 9 and cue in ("round", "hp", "skill")
                    and isinstance(n, int) and 0 < n < 10 ** 9 and (cue != "hp" or n <= 100)
                    and all(isinstance(t, str) and 0 < len(t) <= most and not re.search(r"[\x00-\x1f<>]", t)
                            for t, most in ((who, 64), (says, 400)))):
                out.append(row)
    return out


def fight_sounds(data_dir, live):
    """[(skill id, file name, path)] for the skill sounds of the fights in live."""
    out = []
    for folder, m in _fights(data_dir, live):
        for e in m.get("sounds") if isinstance(m.get("sounds"), list) else []:
            sid, name = (e.get("skill"), e.get("file")) if isinstance(e, dict) else (None, None)
            if isinstance(sid, int) and 0 < sid < 10 ** 9 and isinstance(name, str) and re.fullmatch(r"sound-\d{1,9}\.wav", name):
                path = os.path.join(folder, "story", name)
                if os.path.isfile(path):
                    out.append((sid, name, path))
    return out


def enemy_names(data_dir, live):
    """{enemy id: name} for the enemies of their own the fights in live add."""
    out = {}
    for _, m in _fights(data_dir, live):
        names_ = m.get("enemy_names")
        for i, name in (names_.items() if isinstance(names_, dict) else []):
            if str(i).isdigit() and 0 < int(i) < 10 ** 9 and isinstance(name, str) and name.strip():
                out[int(i)] = " ".join(name.split())[:80]
                if 98800 <= int(i) <= 98999:          # and as a focused encounter's target (helpers.focus_id)
                    out[int(i) - 10000] = out[int(i)]
    return out


TAKE = re.compile(r"[A-Za-z0-9_-]{1,60}\.(ogg|mp3|wav)")
BODY_NAME = re.compile(r"[A-Za-z0-9_]{1,96}")


def own_bodies(data_dir, live):
    """[(appearance, file name, path, fallback)] for the bodies of their own (built/<skin>.body)
    of the skins in live: the client patch loads each from <its folder>/bodies/."""
    out = []
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*.body", "manifest.json"))):
        m = _json(man)
        if m.get("kind") != "body" or not set(m.get("skins") or []) & live:
            continue
        for b in m.get("bodies") or []:
            app, name, fb = (b.get("appearance"), b.get("file"), b.get("fallback") or "") if isinstance(b, dict) else (None,) * 3
            if not (isinstance(app, str) and BODY_NAME.fullmatch(app) and name == app + ".bundle"
                    and isinstance(fb, str) and (not fb or BODY_NAME.fullmatch(fb))):
                continue
            path = os.path.join(os.path.dirname(man), name)
            if os.path.isfile(path):
                out.append((app, name, path, fb))
    return out


def skill_icons(data_dir, live):
    """{"<skill id>.dxt": path} of the skill icons of their own (built/<skin>.body's "icons") of
    the skins in live: the client patch shows each for that skill (its skillicons/)."""
    out = {}
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*.body", "manifest.json"))):
        m = _json(man)
        if m.get("kind") != "body" or not set(m.get("skins") or []) & live:
            continue
        for f in m.get("icons") or []:
            path = os.path.join(os.path.dirname(man), "icons", f) if isinstance(f, str) else ""
            if isinstance(f, str) and re.fullmatch(r"[1-9][0-9]{0,8}\.dxt", f) and os.path.isfile(path):
                out[f] = path
    return out


def buff_icons(data_dir, live):
    """{"<buff keyword>.dxt": path} of the buff icons of their own (built/<skin>.body's "bufficons")
    of the skins in live: the client patch shows each for that buff (its bufficons/)."""
    out = {}
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*.body", "manifest.json"))):
        m = _json(man)
        if m.get("kind") != "body" or not set(m.get("skins") or []) & live:
            continue
        for f in m.get("bufficons") or []:
            path = os.path.join(os.path.dirname(man), "bufficons", f) if isinstance(f, str) else ""
            if isinstance(f, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}\.dxt", f) and os.path.isfile(path):
                out[f] = path
    return out


def voice_packs(data_dir, live):
    """(voicepack.txt's text, {file: path}) of the voices the skins in live give their identity
    (built/<skin>.body's "voices"): the client patch's VoicePatch says them."""
    text, files = "", {}
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*.body", "manifest.json"))):
        m = _json(man)
        v = m.get("voices")
        if m.get("kind") != "body" or not set(m.get("skins") or []) & live or not isinstance(v, dict) or not isinstance(v.get("identity"), int):
            continue
        i, here = v["identity"], os.path.join(os.path.dirname(man), "voices")

        def ready(names):
            got = [n for n in names or [] if isinstance(n, str) and TAKE.fullmatch(n) and os.path.isfile(os.path.join(here, n))]   # noqa: B023
            files.update({n: os.path.join(here, n) for n in got})   # noqa: B023
            return "|".join(got)
        if v.get("mute"):
            text += f"mute\t{i}\n"
        for key, names in sorted((v.get("lines") or {}).items()):
            takes = ready(names)
            if takes and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key):
                text += f"say\t{i}\t{key}\t{takes}\n"
        for word, kind in (("skill", "skills"), ("attack", "attacks")):
            for skill, names in sorted((v.get(kind) or {}).items()):
                takes = ready(names)
                if takes and re.fullmatch(r"[0-9]{7,9}", skill):
                    text += f"{word}\t{i}\t{skill}\t{takes}\n"
        sp = v.get("sp")
        takes = ready(sp.get("files")) if isinstance(sp, dict) else ""
        if takes and isinstance(sp.get("at"), int):
            text += f"sp\t{i}\t{sp['at']}\t{takes}\n"
    return text, files


def bodies_file(entries):
    """bodies.txt: <appearance> TAB bodies\\<file> TAB <stock appearance to fall back on>."""
    return "".join(f"{a}\tbodies\\{f}\t{fb}\n" for a, f, _, fb in entries)


def allynames_file(entries):
    """allynames.txt: <id> TAB <folder's title> TAB <folder's name> TAB <its own title> (\\n for a line
    break) - AllyFacePatch swaps each of the game's words for the identity's own."""
    return "".join(f"{i}\t" + "\t".join(_escape(x) for x in w) + "\n" for i, w in sorted(entries.items()))


def session_skins(data_dir, done):
    """The skins swapped in this session: the folders applied, and the skins in the helpers build
    when it was (helpers and bosses share it)."""
    if "helpers" not in done:
        return set(done)
    m = _manifest(data_dir, "helpers")
    live = set(done) | {k for k in m.get("skins") or [] if isinstance(k, str)}
    # which dress an identity wears is the player's latest choice (dress.json), not the build's
    for identity, key in (m.get("dresses") or {}).items():
        now = _json(os.path.join(data_dir, "dress.json")).get(identity)
        if isinstance(now, str) and os.path.isfile(os.path.join(data_dir, "built", now + ".body", "manifest.json")):
            live = (live - {key}) | {now}
    return live


def pfps(data_dir, live):
    """[(identity, identity, "")] for each skin in live with a pfp of its own (built/<skin>.cover
    with "pfp"): listed as itself with no name, the client patch shows that pfp alone."""
    out = set()
    for man in glob.glob(os.path.join(data_dir, "built", "*.cover", "manifest.json")):
        m = _json(man)
        ident = m.get("identity")
        if m.get("pfp") and isinstance(ident, int) and 0 < ident < 10 ** 9 and set(m.get("skins") or []) & live:
            out.add((ident, ident, ""))
    return sorted(out)


def stock_pfps(data_dir):
    """([identity id], {file name: path}) - the game's own identities with the player's pictures
    (built/pfps/, build.stock_pfps): pfps.txt lists them, their files go in covers/."""
    m = _json(os.path.join(data_dir, "built", "pfps", "manifest.json"))
    pics = os.path.join(data_dir, "built", "pfps", "pics")
    worn, now = set(m.get("worn") or []), _json(os.path.join(data_dir, "dress.json"))
    ids = sorted(i for i in m.get("ids") or [] if isinstance(i, int) and 0 < i < 10 ** 9 and (i not in worn or str(i) in now))
    files = {f: os.path.join(pics, f) for f in m.get("files") or []
             if isinstance(f, str) and COVER.fullmatch(f) and os.path.isfile(os.path.join(pics, f))
             and int(f.split("_")[0].split(".")[0]) in ids}
    return ids, files


def covers(data_dir, ids, live=frozenset()):
    """{file name: path} of the cover pictures built for the identities ids (built/*.cover); a
    skin's pfp only while that skin is in live (two skins of one identity: the one that's on)."""
    out = {}
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*.cover", "manifest.json"))):
        m = _json(man)
        if m.get("identity") not in ids:
            continue
        if m.get("pfp") and not set(m.get("skins") or []) & live:
            continue
        pics = os.path.join(os.path.dirname(man), "pics")
        for f in m.get("files") or []:
            if isinstance(f, str) and COVER.fullmatch(f) and os.path.isfile(os.path.join(pics, f)):
                out[f] = os.path.join(pics, f)
    return out


VOICE = re.compile(r"story_[A-Za-z0-9_-]{1,40}_[A-Za-z0-9_.-]{1,60}\.(ogg|mp3|wav)")


def story_voices(data_dir):
    """{file: path} of the recorded lines our stories play (story_<scenario>_<voice>.ogg): this
    machine's <data dir>/voices/story/, over the ones limbus-skins ships (data/voices/story/)."""
    from importlib import resources
    out = {}
    shipped = resources.files("limbus_skins").joinpath("data", "voices", "story")
    for where in ([str(shipped)] if shipped.is_dir() else []) + [os.path.join(data_dir, "voices", "story")]:
        if os.path.isdir(where):
            out.update({f: os.path.join(where, f) for f in os.listdir(where) if VOICE.fullmatch(f)})
    return out


def _sync(folder, wanted):
    """folder holds exactly the files wanted ({name: source}): linked where it can be, else
    copied; a file already its source (or a copy of it: its size and time) is left alone."""
    os.makedirs(folder, exist_ok=True)
    for f in os.listdir(folder):
        p = os.path.join(folder, f)
        if f not in wanted and (os.path.islink(p) or not os.path.isdir(p)):
            os.remove(p)
    for f, src in wanted.items():
        dst = os.path.join(folder, f)
        try:
            a, b = os.stat(dst), os.stat(src)
            if os.path.samestat(a, b) or (a.st_size == b.st_size and abs(a.st_mtime - b.st_mtime) < 0.01):
                continue
        except FileNotFoundError:
            pass
        tmp = dst + ".tmp"
        try:
            os.link(src, tmp)
        except OSError:
            shutil.copy2(src, tmp)
        os.replace(tmp, dst)


def names(data_dir, live):
    """{identity: name} for the skins in live that make their identity someone else (built/names.json):
    the client patch shows that name instead of the identity's own."""
    out = {}
    for e in _json(os.path.join(data_dir, "built", "names.json")).get("names") or []:
        if not isinstance(e, dict) or e.get("skin") not in live:
            continue
        i, n = e.get("identity"), e.get("name")
        if isinstance(i, int) and 0 < i < 10 ** 9 and isinstance(n, str) and n.strip():
            out[i] = n.strip()[:80]
    return out


def allies_file(entries):
    """allies.txt: <id> TAB <folder id> TAB <name> per identity of our own - the client patch
    shows each with its folder's card pictures and that name (AllyFacePatch)."""
    return "".join(f"{i}\t{folder}\t{_escape(name)}\n" for i, folder, name in entries)


def hp_shifts(data_dir, folders):
    """["<from>><to>@<percent>", "<from>><to>#<skill id>"] from the "shift" of each built folder given."""
    out = []
    for folder in sorted(folders):
        if folder == "helpers" or os.sep in folder or "/" in folder or folder.startswith("."):
            continue
        sh = _manifest(data_dir, folder).get("shift")
        if not isinstance(sh, dict):
            continue
        frm, to, hp, skill = sh.get("from"), sh.get("to"), sh.get("hp"), sh.get("skill")
        if not (isinstance(frm, str) and isinstance(to, str) and APPEARANCE.fullmatch(frm) and APPEARANCE.fullmatch(to)):
            continue
        if isinstance(hp, int) and 1 <= hp <= 99:
            out.append(f"{frm}>{to}@{hp}")
        if isinstance(skill, int) and 1 <= skill <= 999999999:
            out.append(f"{frm}>{to}#{skill}")              # on using that skill
    return out


def body_shifts(data_dir, live):
    """["<from>><to>@<percent>", "<from>><to>#<skill id>"] for the live identities whose own body
    becomes another of their own mid-fight (built/<skin>.body's "shift", or its "shifts": several,
    by how low its HP is or on using a skill)."""
    out = []
    for man in sorted(glob.glob(os.path.join(data_dir, "built", "*" + ".body", "manifest.json"))):
        m = _json(man)
        if m.get("kind") != "body" or not set(m.get("skins") or []) & live:
            continue
        names_ = {b.get("appearance") for b in m.get("bodies") or [] if isinstance(b, dict)}
        for sh in ([m["shift"]] if isinstance(m.get("shift"), dict) else []) + [x for x in m.get("shifts") or [] if isinstance(x, dict)]:
            frm, to, hp, skill = sh.get("from"), sh.get("to"), sh.get("hp"), sh.get("skill")
            if not (isinstance(frm, str) and isinstance(to, str) and frm != to and {frm, to} <= names_
                    and BODY_NAME.fullmatch(frm) and BODY_NAME.fullmatch(to)):
                continue
            if isinstance(hp, int) and 1 <= hp <= 99:
                out.append(f"{frm}>{to}@{hp}")
            elif isinstance(skill, int) and 1 <= skill <= 999999999:
                out.append(f"{frm}>{to}#{skill}")
    return out


def form_shifts(data_dir, live):
    """["<from>><to>@<percent>"] for the live boss forms that become their boss's other body
    mid-fight (the shared build's "shifts")."""
    out = []
    got = _manifest(data_dir, "helpers").get("shifts")
    for sh in got if isinstance(got, list) else []:
        if not isinstance(sh, dict) or sh.get("skin") not in live:
            continue
        frm, to, hp = sh.get("from"), sh.get("to"), sh.get("hp")
        if isinstance(frm, str) and isinstance(to, str) and frm != to and APPEARANCE.fullmatch(frm) and APPEARANCE.fullmatch(to) \
                and isinstance(hp, int) and 1 <= hp <= 99:
            out.append(f"{frm}>{to}@{hp}")
    return out


def death_shifts(data_dir, skins):
    """["<from>><to>!"] for the skins given whose borrowed body has no death of its own (the shared
    build's "deaths"): at the killing blow the unit turns into its sinner's body, whose death plays."""
    out = []
    for key, d in sorted((_manifest(data_dir, "helpers").get("deaths") or {}).items()):
        frm, to = (d or {}).get("from"), (d or {}).get("to")
        if key in skins and isinstance(frm, str) and isinstance(to, str) and frm != to \
                and APPEARANCE.fullmatch(frm) and APPEARANCE.fullmatch(to):
            out.append(f"{frm}>{to}!")
    return out


def _escape(text):
    return (str(text).replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "")
            .replace("\n", "\\n").replace("\t", "\\t"))


def skilltext_file(texts):
    """skilltext.txt: one line per field, <skill id> TAB <name|desc|flavor|coin1..coin10> TAB <text>,
    with \\n, \\t and \\\\ for line breaks, tabs and backslashes."""
    lines = []
    for sid, t in sorted(texts.items(), key=lambda kv: int(kv[0])):
        fields = [(k, t[k]) for k in ("name", "desc", "flavor") if k in t]
        fields += [(f"coin{n}", line) for n, line in enumerate((t.get("coins") or [])[:10], 1)]
        lines += [f"{sid}\t{k}\t{_escape(v)}" for k, v in fields]
    return "".join(line + "\n" for line in lines)


def set_key(ini, key, value):
    """The ini text with key=value (replaced in place, else added to the end of the [myosotis]
    section), everything else and the file's line ends kept."""
    nl = "\r\n" if "\r\n" in ini else "\n"
    line = f"{key}={value}"
    lines = ini.splitlines()
    for n, text in enumerate(lines):
        if re.match(rf"\s*{re.escape(key)}\s*=", text):
            lines[n] = line
            break
    else:
        at = len(lines)
        for n, text in enumerate(lines):
            if text.strip().lower() == "[myosotis]":
                at = next((m for m in range(n + 1, len(lines)) if lines[m].lstrip().startswith("[")), len(lines))
                break
        lines.insert(at, line)
    return nl.join(lines) + nl


def _replace(path, text):
    """Write text to path unless it is there already (UTF-8, line ends as given)."""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            if f.read() == text:
                return
    except OSError:
        pass
    with open(path + ".tmp", "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def configure(folder, data_dir, on=True):
    """Set the client patch's settings in folder (it holds myosotis.ini) for what was swapped
    in this session; on=False clears them. False if the folder has no client patch."""
    ini = os.path.join(folder, "myosotis.ini")
    if not os.path.isfile(ini):
        return False
    done = applied(data_dir) if on else set()
    with open(ini, encoding="utf-8", newline="") as f:
        text = f.read()
    text = set_key(text, GREEN, ",".join(str(i) for i in (green_skills(data_dir) if "helpers" in done else [])))
    text = set_key(text, BLACK, ",".join(str(i) for i in (black_skills(data_dir) if "helpers" in done else [])))
    text = set_key(text, FIXED_SP, ",".join(f"{i}:{v}" for i, v in sorted((fixed_sp(data_dir) if "helpers" in done else {}).items())))
    live_now = session_skins(data_dir, done)
    _replace(ini, set_key(text, SHIFT, ",".join(hp_shifts(data_dir, done) + body_shifts(data_dir, live_now)
                                               + (form_shifts(data_dir, live_now) if "helpers" in done else [])
                                               + (death_shifts(data_dir, live_now) if "helpers" in done else []))))
    _replace(os.path.join(folder, "skilltext.txt"), skilltext_file(skill_texts(data_dir) if "helpers" in done else {}))
    _replace(os.path.join(folder, "newskills.txt"),
             "".join(f"{n}\t{o}\n" for n, o in sorted((new_skills(data_dir) if "helpers" in done else {}).items())))
    ours = allies(data_dir) if "helpers" in done else []
    live = session_skins(data_dir, done)
    ours += [p for p in pfps(data_dir, live) if p[0] not in {i for i, _, _ in ours}]
    # the character's own name on an identity a skin turned into someone else
    named = names(data_dir, live)
    ours = [(i, folder, name or named.get(i, "")) for i, folder, name in ours]
    ours += [(i, i, n) for i, n in sorted(named.items()) if i not in {j for j, _, _ in ours}]
    _replace(os.path.join(folder, "allies.txt"), allies_file(sorted(ours)))
    named_ids = {i for i, _, name in ours if name}
    words = wordings(data_dir, live) if on else {}
    _replace(os.path.join(folder, "allynames.txt"), allynames_file({i: w for i, w in words.items() if i in named_ids}))
    stock_ids, stock_files = stock_pfps(data_dir) if on else ([], {})
    _replace(os.path.join(folder, "pfps.txt"), "".join(f"{i}\n" for i in stock_ids))
    _sync(os.path.join(folder, "covers"), dict(stock_files, **covers(data_dir, {i for i, _, _ in ours}, live)))
    music = fight_music(data_dir, live) if on else []
    _replace(os.path.join(folder, "fights.txt"),
             "".join(f"{r}\t{d}\tmusic\\{n}" + (f"\tmusic\\{s2[0]}\t{s2[2]}" if s2 else "") + "\n" for r, d, n, _, s2 in music))
    tracks = {n: p for _, _, n, p, _ in music}
    tracks.update({s2[0]: s2[1] for *_, s2 in music if s2})
    sung = scene_song_list(data_dir, live) if on else []
    _replace(os.path.join(folder, "scenesongs.txt"), "".join(f"{i}\tmusic\\{n}\t{int(k)}\n" for i, n, _, k in sung))
    tracks.update({n: p for _, n, p, _ in sung})
    _sync(os.path.join(folder, "music"), tracks)
    story = fight_stories(data_dir, live) if on else []
    _replace(os.path.join(folder, "story.txt"), "".join(f"{w}\t{u}\t" + (n if n == "-" or n[:1] == "@" else f"story\\{n}") + f"\t{f}\n"
                                                        for w, u, n, _, f in story))
    _replace(os.path.join(folder, "phases.txt"), "".join(fight_phases(data_dir, live) if on else []))
    _replace(os.path.join(folder, "flee.txt"), "".join(fight_flights(data_dir, live) if on else []))
    burning = fight_pages(data_dir, live) if on else []
    _replace(os.path.join(folder, "cards.txt"), "".join(f"{i}\t{n}\tstory\\{st}\n" for i, n, st, _ in burning))
    heard = fight_sounds(data_dir, live) if on else []
    _replace(os.path.join(folder, "sounds.txt"), "".join(f"{i}\tstory\\{n}\n" for i, n, _ in heard))
    prayers = fight_prayers(data_dir, live) if on else []
    _replace(os.path.join(folder, "prayers.txt"),
             "".join(f"{u}\t{a}\t{d}\t{w}\t{t}" + (f"\t{g or 2200}\tstory\\{n}" + ("\t%d\t%d\t%d" % box if box else "") if n else f"\t{g}" if g else "") + "\n"
                     for u, a, d, w, t, g, n, _, box in prayers))
    _replace(os.path.join(folder, "openings.txt"), "".join("\t".join(map(str, r)) + "\n"
                                                           for r in (fight_openings(data_dir, live) if on else [])))
    _replace(os.path.join(folder, "battlelines.txt"), "".join("\t".join(map(str, r)) + "\n"
                                                              for r in (fight_lines(data_dir, live) if on else [])))
    entrances = fight_intros(data_dir, live) if on else []
    _replace(os.path.join(folder, "intros.txt"), "".join(f"{u}\tstory\\{n}\n" for u, n, _ in entrances))
    _sync(os.path.join(folder, "story"), dict({n: p for _, _, n, p, _ in story if p}, **{k: v for *_, f in burning for k, v in f.items()},
                                              **{n: p for _, n, p in entrances}, **{n: p for _, n, p in heard},
                                              **{n: p for *_, n, p, _ in prayers if n}))
    _sync(os.path.join(folder, "partcard"), part_cards(data_dir, live) if on else {})
    backdrops = fight_backdrops(data_dir, live) if on else []
    _sync(os.path.join(folder, "battlebg"), {f: p for _, _, f, p in backdrops})
    _replace(os.path.join(folder, "battlebg.txt"), "".join(f"{r}\t{d}\tbattlebg\\{f}\n" for r, d, f, _ in backdrops))
    raised = fight_maps(data_dir, live) if on else []
    files_ = {b: os.path.join(data_dir, "maps", b) for _, _, b, _, _ in raised}
    files_.update({d: p for d, p in ((b[:-7] + ".deps.bundle", p[:-7] + ".deps.bundle") for b, p in files_.items()) if os.path.isfile(p)})
    _sync(os.path.join(folder, "maps"), files_)
    _replace(os.path.join(folder, "battlemap.txt"),
             "".join(f"{r}\t{d}\tmaps\\{b}\t{p}{chr(9) + '1' if only else ''}\n" for r, d, b, p, only in raised))
    bgs = backgrounds(data_dir, live) if on else []
    _sync(os.path.join(folder, "backgrounds"), {f: p for _, _, f, p in bgs})
    _replace(os.path.join(folder, "backgrounds.txt"), "".join(f"{a}\t{b}\tbackgrounds\\{f}\n" for a, b, f, _ in bgs))
    standing = standings(data_dir, live) if on else []
    _sync(os.path.join(folder, "standings"), {f: p for _, f, p, _ in standing})
    _replace(os.path.join(folder, "standings.txt"),         # code, picture, name, title, name tag, bottom, head x, head y, scale
             "".join(f"{c}\tstandings\\{f}\t{a[0]}\t{a[1]}\t{a[2]}\t{a[3]:g}\t{a[4]:g}\t{a[5]:g}\t{a[6]:g}\t{a[7]}\n"
                     for c, f, _, a in standing))
    _sync(os.path.join(folder, "voices", "story"), story_voices(data_dir) if on else {})
    said, takes = voice_packs(data_dir, live) if on else ("", {})
    _sync(os.path.join(folder, "voices", "pack"), takes)
    _replace(os.path.join(folder, "voicepack.txt"), said)
    scenes, words_ = stage_scenes(data_dir, live) if on else ({}, [])
    _sync(os.path.join(folder, "stories"), scenes)
    _replace(os.path.join(folder, "stagetext.txt"), "".join("\t".join(t) + "\n" for t in words_ + (own_words(data_dir, live) if on else [])))
    _replace(os.path.join(folder, "kit.txt"), kit_file(data_dir, live) if on and "helpers" in done else "")
    _replace(os.path.join(folder, "enemies.txt"),
             "".join(f"{i}\t{n}\n" for i, n in sorted((enemy_names(data_dir, live) if on else {}).items())))
    bodies = own_bodies(data_dir, live) if on else []
    _replace(os.path.join(folder, "bodies.txt"), bodies_file(bodies))
    _sync(os.path.join(folder, "bodies"), {f: p for _, f, p, _ in bodies})
    _sync(os.path.join(folder, "skillicons"), skill_icons(data_dir, live) if on else {})
    _sync(os.path.join(folder, "bufficons"), buff_icons(data_dir, live) if on else {})
    from . import title
    _sync(os.path.join(folder, "title"), title.files(data_dir) if on else {})
    return True


def wears_bosses(folder):
    """Can the client patch in folder put a boss's own body on a sinner (myosotis's BossBodyPatch,
    from the Limbus Private Server's build 6)? Without it a boss skin's sinner has no body at all."""
    try:
        with open(os.path.join(folder, "myosotis.dll"), "rb") as f:
            return b"bossbody" in f.read()
    except OSError:
        return False


def reads_modcache(folder):
    """Does the client patch in folder read a session's skins from its modcache/ (myosotis's
    ModCachePatch)? An older one only sees skins copied into the game's own files, which
    limbus-skins no longer does: such a package gets no skins at all, and is told so."""
    try:
        with open(os.path.join(folder, "myosotis.dll"), "rb") as f:
            return b"modcache" in f.read()
    except OSError:
        return False


def folders_beside(command):
    """The client patch folders of the private-server package whose launcher this is
    (play.sh, or the Windows app): <its folder>/client and /join, where they hold myosotis.ini."""
    if not command or not os.path.isfile(command):
        return []
    root = os.path.dirname(os.path.abspath(command))
    return [os.path.join(root, d) for d in ("client", "join") if os.path.isfile(os.path.join(root, d, "myosotis.ini"))]
