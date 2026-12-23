"""Library of Ruina characters as repaint sources (Gebura, the Red Mist).

A Library of Ruina character draws each motion (Default, Slash, Guard, S1...) as a pose: a
prefab per motion whose children are separate sprites (body, hair, blade, mist), each with
its own transform. This assembles every pose into one image and hands repaint() frames
that look like Limbus sprites, so the identity's own body gets redrawn as that character.
The poses a skin uses ship with limbus-skins (data/lor/<prefab>/, written once by ship() from a
Library of Ruina install), so players don't need the game; a source with nothing shipped is read
from the player's own Library of Ruina install.
"""
import json
import math
import os
from importlib import resources

from . import paths
from .game import unitypy


class LorError(Exception):
    pass


def bundle_path(name):
    """Path of a bundle under Library of Ruina's StreamingAssets/AssetBundles."""
    for root in paths.steam_roots():
        p = os.path.join(root, "steamapps", "common", "Library Of Ruina", "LibraryOfRuina_Data",
                         "StreamingAssets", "AssetBundles", *name.split("/"))
        if os.path.isfile(p):
            return p
    raise LorError(f"Library of Ruina's {name} wasn't found - is the game installed through Steam?")


def _trs(t):
    p, r, s = t["m_LocalPosition"], t["m_LocalRotation"], t["m_LocalScale"]
    ang = 2 * math.atan2(r["z"], r["w"])                  # sprites only turn about z
    c, sn = math.cos(ang), math.sin(ang)
    return (c * s["x"], sn * s["x"], -sn * s["y"], c * s["y"], p["x"], p["y"])


def _mul(a, b):
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1], a[0] * b[2] + a[2] * b[3],
            a[1] * b[2] + a[3] * b[3], a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5])


def _about(m, k, ax, ay):
    """Transform m, then scaled by k about the point (ax, ay)."""
    return (k * m[0], k * m[1], k * m[2], k * m[3], ax + k * (m[4] - ax), ay + k * (m[5] - ay))


def poses(bundle, prefix, ppu=100, head=None, only=None):
    """{motion: (RGBA image, (pivot x, pivot y))} for every GameObject named <prefix>_<motion>
    An abnormality's prefab (prefix = its root, e.g. Creature_Mountain1) names its single-sprite
    motions bare: there every GameObject drawing a sprite of its own is a motion, named for it.
    The pivot is the character's origin (its feet), as a fraction of the image, bottom-up.
    head = {"parts": [child names], "neck": child name, "scale": k} shrinks those parts about
    the neck's centre: Library of Ruina draws big chibi heads that sit oddly on a sinner.
    only: just these motions."""
    from PIL import Image
    env = unitypy().load(bundle)
    objs = {o.path_id: o for o in env.objects}
    names = {o.read_typetree()["m_Name"] for o in env.objects if o.type.name == "GameObject"}
    if prefix and prefix in names and not any(n.startswith(prefix + "_") for n in names):
        prefix = ""

    def tt(pid):
        return objs[pid].read_typetree()

    out = {}
    for o in env.objects:
        if o.type.name != "GameObject":
            continue
        go = o.read_typetree()
        if prefix:
            if not go["m_Name"].startswith(prefix + "_"):
                continue
            motion = go["m_Name"][len(prefix) + 1:]
        elif any(objs[c["component"]["m_PathID"]].type.name == "SpriteRenderer" for c in go["m_Component"]):
            motion = go["m_Name"]
        else:
            continue
        if motion in out or (only is not None and motion not in only):
            continue
        parts = []

        def walk(g, m, depth):
            tr = next(c["component"]["m_PathID"] for c in g["m_Component"]
                      if objs[c["component"]["m_PathID"]].type.name == "Transform")
            t = tt(tr)
            m = _mul(m, _trs(t))
            if not g.get("m_IsActive", 1):
                return
            for c in g["m_Component"]:
                co = objs[c["component"]["m_PathID"]]
                if co.type.name == "SpriteRenderer":
                    sr = co.read_typetree()
                    if sr["m_Sprite"]["m_PathID"] and sr.get("m_Enabled", 1):
                        parts.append([sr.get("m_SortingOrder", 0), depth, len(parts), sr["m_Sprite"]["m_PathID"],
                                      m, (sr.get("m_Color") or {}).get("a", 1), sr.get("m_FlipX", 0), g["m_Name"]])
            for ch in t["m_Children"]:
                walk(tt(tt(ch["m_PathID"])["m_GameObject"]["m_PathID"]), m, depth + 1)

        walk(go, (1, 0, 0, 1, 0, 0), 0)
        if not parts:
            continue
        if head:
            neck = next((p[4] for p in parts if p[7] == head["neck"]), None)
            if neck is not None:
                for p in parts:
                    if p[7] in head["parts"]:
                        p[4] = _about(p[4], float(head["scale"]), neck[4], neck[5])
        W = H = 2400
        cx, cy = W // 2, int(H * 0.75)                     # the origin, with room above and below
        canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        for _, _, _, sp, m, alpha, flip, _ in sorted(parts, key=lambda p: p[:3]):
            s = objs[sp].read()
            img = s.image.convert("RGBA")
            if flip:
                img = img.transpose(Image.FLIP_LEFT_RIGHT)
            k = ppu / float(s.m_PixelsToUnits)
            sx, sy = math.hypot(m[0], m[1]), math.hypot(m[2], m[3])
            w, h = max(1, int(img.width * sx * k)), max(1, int(img.height * sy * k))
            im = img.resize((w, h), Image.LANCZOS)
            if alpha < 1:
                im.putalpha(im.getchannel("A").point(lambda v: int(v * alpha)))
            px, py = s.m_Pivot.x * w, (1 - s.m_Pivot.y) * h
            big = Image.new("RGBA", (w * 3, h * 3))
            big.alpha_composite(im, (w, h))
            big = big.rotate(math.degrees(math.atan2(m[1], m[0])), center=(w + px, h + py), resample=Image.BICUBIC)
            x, y = int(cx + m[4] * ppu - (w + px)), int(cy - m[5] * ppu - (h + py))
            layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            layer.paste(big, (x, y))                       # paste clips at the edges; compositing then blends
            canvas = Image.alpha_composite(canvas, layer)
        bb = canvas.getbbox()
        if bb:
            img = canvas.crop(bb)
            out[motion] = (img, ((cx - bb[0]) / img.width, (bb[3] - cy) / img.height))
    return out


class _Pivot:
    def __init__(self, x, y):
        self.x, self.y = x, y


class _Sprite:
    """What repaint reads from a source sprite: image, pivot, pixels per unit, name."""
    def __init__(self, name, image, pivot, ppu):
        self.m_Name, self.image, self.m_Pivot, self.m_PixelsToUnits = name, image, _Pivot(*pivot), ppu


class Frame:
    """A pose standing in for a Limbus sprite reader (repaint keys frames by path_id)."""
    _next = -1

    def __init__(self, name, image, pivot, ppu):
        self._sprite = _Sprite(name, image, pivot, ppu)
        self.path_id = Frame._next
        Frame._next -= 1

    def read(self):
        return self._sprite


def afterimage(img, pivot, dx, copies=3):
    """The pose with fading copies trailing behind it (dx pixels apart): a smear of speed.
    Library of Ruina characters face left, so behind is to the right; the canvas grows that
    way and the pivot stays on the body."""
    from PIL import Image
    pad = abs(dx) * copies
    out = Image.new("RGBA", (img.width + pad, img.height), (0, 0, 0, 0))
    for n in range(copies, 0, -1):
        ghost = img.copy()
        ghost.putalpha(ghost.getchannel("A").point(lambda v, n=n: int(v * 0.35 / n)))
        out.alpha_composite(ghost, (n * abs(dx), 0))
    out.alpha_composite(img, (0, 0))
    return out, (pivot[0] * img.width / out.width, pivot[1])


def _shipped_dir(prefab):
    return resources.files("limbus_skins").joinpath("data", "lor", prefab)


def card_art(names):
    """{name: PIL image} of Library of Ruina's combat page artwork (card_art.pres, its CardInfo's
    <Artwork>) for the names it has, read from the player's own install. {} without Ruina."""
    try:
        path = bundle_path("card_art.pres")
    except LorError:
        return {}
    want, out = set(names), {}
    for o in unitypy().load(path).objects:
        if o.type.name == "Sprite" and o.peek_name() in want and o.peek_name() not in out:
            out[o.peek_name()] = o.read().image.convert("RGBA")
    return out


def mod_poses_dir(folder):
    """A cache mod's own poses ("bundle": "mod", "prefab": its folder): <mods>/<folder>/poses, as
    limbus-ps's tools/carra2poses.py pulls them out of a mod made for an older build. The
    player's own folder (LIMBUS_SKINS_MODS, else <data dir>/mods) - never shipped."""
    import pathlib
    mods = os.environ.get("LIMBUS_SKINS_MODS") or os.path.join(paths.home_dirs()[1], "mods")
    return pathlib.Path(mods, folder, "poses")


def ship(bundle, prefab, head, folder, motions=None):
    """Write a source's poses (from the Library of Ruina install here) into folder - the copy
    shipped_poses() reads: a PNG per motion and poses.json (where each was cut from, its pivot).
    motions: only those (the ones a skin's map uses)."""
    got = poses(bundle_path(bundle), prefab, head=head)
    if motions is not None:
        got = {m: v for m, v in got.items() if m in set(motions)}
    os.makedirs(folder, exist_ok=True)
    index = {"bundle": bundle, "prefab": prefab, "head": head, "poses": {}}
    for motion, (img, pivot) in sorted(got.items()):
        name = f"{motion}.png"
        img.save(os.path.join(folder, name), optimize=True)
        index["poses"][motion] = {"file": name, "pivot": [round(pivot[0], 6), round(pivot[1], 6)]}
    with open(os.path.join(folder, "poses.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, indent=1, sort_keys=True)
        f.write("\n")
    return sorted(got)


def shipped_poses(bundle, prefab, head):
    """poses()' answer from the copy shipped with limbus-skins, or None when there's none for
    this source (or it was cut with another bundle, prefab or head)."""
    from PIL import Image
    folders = [_shipped_dir(prefab)]
    if bundle == "mod":                                   # the player's own pull first, then one shipped with us (Ayin)
        folders.insert(0, mod_poses_dir(prefab))
    else:                                                 # <prefab>@<anything>: the same prefab from another bundle
        try:                                              # (Ruina's Unseeing Child) or cut another way (Kali's full head)
            folders += sorted((d for d in resources.files("limbus_skins").joinpath("data", "lor").iterdir()
                               if d.name.startswith(prefab + "@")), key=lambda d: d.name)
        except OSError:
            pass
    for folder in folders:
        try:
            index = json.loads(folder.joinpath("poses.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (index.get("bundle"), index.get("prefab"), index.get("head")) == (bundle, prefab, head):
            break
    else:
        return None
    out = {}
    for motion, p in index["poses"].items():
        with folder.joinpath(p["file"]).open("rb") as f:
            img = Image.open(f)
            img.load()
        out[motion] = (img.convert("RGBA"), tuple(p["pivot"]))
    return out


def stands(spec, height=2.6):
    """How tall, in units, a "lor" entry's character stands on a body that stood `height`:
    its own "stands" when it names one (the Small Bird is small on any body), times "scale"."""
    return float(spec.get("stands") or height) * float(spec.get("scale", 1.0))


def source_table(spec, height=2.6, shared=False):
    """repaint()'s source table from a skins.json "lor" entry: {"bundle", "prefab", "map":
    {kind: [motion, ...]}, "smear": [kind, ...], "sources": {name: {"bundle", "prefab"}},
    "head": {...} (see poses), "idle_time": seconds per idle cycle, "stands": units tall,
    "scale": times that, "measure": "figure" to measure from the feet to the drawn top (not the picture's), "ground": true to
    stand a pose drawn above its origin on the floor (Ruina lifts its abnormalities), "motion": false for the poses as they are (motion.beats otherwise), "eased": false to leave
    its clips without ease.py's movement}.
    A motion written "name:Motion" comes from that extra source (e.g. the character's E.G.O.
    form for one skill). Each source's pixels per unit make its standing pose stands() units
    tall from the feet up, so every form stands as tall as the identity it replaces unless
    the entry says how tall. shared: a pose held as it is (no motion, no smear) is one drawing
    wherever it's used, packed once - not with an aura drawn into some kinds' frames only."""
    height = stands(spec, height)
    sources = {"": (spec["bundle"], spec["prefab"])}
    sources.update({n: (v["bundle"], v["prefab"]) for n, v in spec.get("sources", {}).items()})
    loaded = {}

    def pose(ref):
        name, _, motion = ref.rpartition(":")
        if name not in sources:
            raise LorError(f"{ref}: no source called {name!r}")
        if name not in loaded:
            bundle, prefab = sources[name]
            head = spec.get("head") if name == "" else None
            got = spec.get("_poses") if name == "" and spec.get("_poses") else shipped_poses(bundle, prefab, head)
            # ("_poses": {motion: (picture, pivot)} made at build time - Greencliff's still body)
            if got is None and bundle == "mod":
                raise LorError(f"no poses in {mod_poses_dir(prefab)} - pull them out of the mod first "
                               "(limbus-ps tools/carra2poses.py)")
            if got is None:
                got = poses(bundle_path(bundle), prefab, head=head)
            if "Default" not in got:
                raise LorError(f"{prefab} has no Default pose")
            if spec.get("ground"):                         # feet on the floor: a pose drawn hovering
                got = {m: (im, (px, max(0.0, py))) for m, (im, (px, py)) in got.items()}   # comes down to it
            img, (_, py) = got["Default"]                  # its feet to the top of its head,
            top = 0                                        # not a blade hanging below them; "measure":
            if spec.get("measure") == "figure":            # "figure" stops at its drawn top, not the
                box = img.getchannel("A").getbbox()        # picture's (a workshop canvas with room above)
                top = box[1] if box else 0
            loaded[name] = (got, (img.height * (1 - py) - top) / height)
        got, ppu = loaded[name]
        if motion not in got:
            raise LorError(f"{sources[name][1]} has no {motion} pose (has {', '.join(sorted(got))})")
        return got[motion], ppu

    smear = set(spec.get("smear", ()))
    table, made = {}, {}
    for kind, motions in spec["map"].items():
        frames = []
        if spec.get("motion", True):                       # Limbus's kind of motion: the poses, moved by ease.py
            from . import motion
            stills = []
            for m in motions:
                (img, pv), ppu = pose(m)
                stills.append((m, img, pv, ppu))
            for name, img, pv, ppu in motion.beats(kind, stills, bool(spec.get("boss"))):
                key = (id(img), ppu)                       # one drawing however often it's shown
                if key not in made:
                    made[key] = (Frame(name, img, pv, ppu), img)
                frames.append(made[key][0] if shared else Frame(name, img, pv, ppu))
            table[kind] = frames
            continue
        for m in motions[:1] if kind == "idle" and len(motions) <= 2 else motions:   # two stills are no loop
            (img, pv), ppu = pose(m)
            if kind in smear:                              # the run-up and swing get a smear first
                s_img, s_pv = afterimage(img, pv, max(8, img.width // 14))
                frames.append(Frame(f"{m}|smear", s_img, s_pv, ppu))
                if kind == "move":                         # the dash is the smear: the two in turn would flicker
                    continue
            if not shared or kind in smear:
                frames.append(Frame(m, img, pv, ppu))
                continue
            if m not in made:
                made[m] = Frame(m, img, pv, ppu)
            frames.append(made[m])
        table[kind] = frames
    table["idle_time"] = float(spec.get("idle_time", 1.6))
    return table
