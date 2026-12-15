"""A body of its own: a built body's bundle under a new appearance name, so it loads beside the
game's own instead of in its place.

The game loads a unit's body by its appearance name from its own catalogue; a new name it has
no file for. The client patch (myosotis's OwnBodyPatch) hands the game a body of ours for such
a name, from a bundle of ours. That bundle is a donor body's (redrawn by repaint) with three
things made its own: the file inside it (Unity refuses a second bundle holding a file it has
loaded - the donor's own is loaded whenever the donor is in the fight), the one prefab it
offers (at asset_path(), under the new name), and its own name. What it leans on - the three
files every body shares - the game has loaded in any fight.
"""
import hashlib
import re

from . import spine
from .game import unitypy

NAME = re.compile(r"[A-Za-z0-9_]{1,96}")
CAB = re.compile(rb"CAB-[0-9a-f]{32}")


class OwnBodyError(Exception):
    pass


def appearance_name(identity, name):
    """A new unit's appearance name, as the game writes its own: <id>_<Name>Appearance."""
    word = "".join(w[:1].upper() + w[1:] for w in re.findall(r"[A-Za-z0-9]+", name))
    if not word:
        raise OwnBodyError(f"{identity}: no letters in its name to make an appearance name of")
    return f"{int(identity)}_{word}Appearance"


def asset_path(appearance):
    """Where the body's prefab sits in its bundle (the patch asks for the same path)."""
    return f"assets/myosotis/{appearance.lower()}.prefab"


def cab_name(appearance):
    return "CAB-" + hashlib.md5(("limbus-skins body " + appearance).encode()).hexdigest()


def _files(env):
    bundle = env.file
    names = list(getattr(bundle, "files", {}))
    main = [n for n in names if CAB.fullmatch(n.encode())]
    if len(main) != 1:
        raise OwnBodyError(f"a body's bundle holds one file of objects; this one holds {len(main)}")
    return main[0], names


def own(raw, donor, appearance, edit=None, voiceless=False):
    """The bundle bytes of body `donor` (uncompressed, as repaint returns them) made
    `appearance`'s own. Returns the new bundle's bytes (LZ4). edit(env, appearance): changes made to
    the body before it is written (fit_kit). voiceless: every voice its moves say goes (drop_voices) -
    an identity with a voice of its own."""
    if not NAME.fullmatch(appearance):
        raise OwnBodyError(f"{appearance!r}: an appearance name is letters, digits and _")
    UnityPy = unitypy()
    old, _ = _files(UnityPy.load(raw))
    new = cab_name(appearance)
    # the file's name is written in the bundle's directory and in every path into its own data
    # (textures and sounds kept beside the objects); the same length, so nothing moves
    raw = bytes(raw).replace(old.encode(), new.encode()).replace(old.lower().encode(), new.lower().encode())
    env = UnityPy.load(raw)
    if _files(env)[0] != new:
        raise OwnBodyError("the bundle's own file kept its old name (a compressed directory?)")
    ab = next((o for o in env.objects if o.type.name == "AssetBundle"), None)
    if ab is None:
        raise OwnBodyError("no AssetBundle object in the body's bundle")
    t = ab.read_typetree()
    by_id = {o.path_id: o for o in env.objects}
    named = [(k, v) for k, v in t["m_Container"] if k.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower() == donor.lower()]
    # a prefab drawn by a skeleton lists its mesh under its own path too: the prefab is the GameObject
    mine = [(k, v) for k, v in named if getattr(by_id.get(v["asset"]["m_PathID"]), "type", None) is not None
            and by_id[v["asset"]["m_PathID"]].type.name == "GameObject"]
    # a bundle may list one prefab twice under its path (the Little Sinner mods do): one object
    mine = list({v["asset"]["m_PathID"]: (k, v) for k, v in mine}.values())
    if len(mine) != 1:
        raise OwnBodyError(f"{donor}: {len(mine)} prefabs of that name in its bundle")
    root_id = mine[0][1]["asset"]["m_PathID"]
    t["m_Container"] = [(asset_path(appearance), mine[0][1])] + [(asset_path(appearance), v) for _, v in named
                                                                  if v["asset"]["m_PathID"] != root_id]
    t["m_Name"] = appearance.lower() + ".bundle"
    if "m_AssetBundleName" in t:
        t["m_AssetBundleName"] = t["m_Name"]
    ab.save_typetree(t)
    root = next((o for o in env.objects if o.path_id == mine[0][1]["asset"]["m_PathID"]), None)
    if root is None or root.type.name != "GameObject":
        raise OwnBodyError(f"{donor}: its prefab isn't a GameObject in this bundle")
    g = root.read_typetree()
    g["m_Name"] = appearance
    root.save_typetree(g)
    for o, t in _char_infos(env):
        # an older body carries its identity's number ("10901"), a newer one none; the game writes
        # the unit's own appearance name there once the body is initialised either way. Ours
        # carry none, like the newer ones, so nothing read before then names the donor.
        t["charInfo"]["appearanceID"] = ""
        o.save_typetree(t)
    drop_empty_clips(env)
    if voiceless:
        drop_voices(env)
    if edit is not None:
        edit(env, root)
    out = env.file.save(packer="lz4")
    found = check(out, appearance)
    if found:
        raise OwnBodyError(f"{appearance}: " + "; ".join(found))
    return out


def drop_empty_clips(env):
    """Take the clips that hold nothing (no asset, or one that isn't in the file) off every timeline
    track: a modder who deletes a voice leaves its place, and the game throws on it every frame the
    timeline plays (FMODCustomEventMixerBehaviour_Voice: "The Playable is null"). Returns how many went."""
    here, n = {o.path_id for o in env.objects}, 0
    for o in env.objects:
        if o.type.name != "MonoBehaviour":
            continue
        t = o.read_typetree()
        if not isinstance(t.get("m_Clips"), list) or "m_Parent" not in t:
            continue
        left = [c for c in t["m_Clips"] if not isinstance((c or {}).get("m_Asset"), dict) or (
            c["m_Asset"]["m_PathID"] and (c["m_Asset"]["m_FileID"] or c["m_Asset"]["m_PathID"] in here))]
        if len(left) != len(t["m_Clips"]):
            n += len(t["m_Clips"]) - len(left)
            t["m_Clips"] = left
            o.save_typetree(t)
    return n


def drop_voices(env):
    """Take every clip off the body's voice tracks (FMOD Custom Track_Voice: whoever it was drawn for
    speaking, coin by coin, out of the animation itself - no voice pack sees those lines). Its other
    sounds stay. Returns how many went."""
    tracks = []
    for o in env.objects:
        if o.type.name == "MonoBehaviour":
            t = o.read_typetree()
            if isinstance(t.get("m_Clips"), list) and "m_Parent" in t:
                tracks.append((o, t))
    kinds = {(t["m_Script"]["m_FileID"], t["m_Script"]["m_PathID"]) for _, t in tracks if "Track_Voice" in t.get("m_Name", "")}
    n = 0
    for o, t in tracks:                             # one a modder renamed is of the same class
        if t["m_Clips"] and (t["m_Script"]["m_FileID"], t["m_Script"]["m_PathID"]) in kinds:
            n += len(t["m_Clips"])
            t["m_Clips"] = []
            o.save_typetree(t)
    return n


def normalise(raw):
    """A bundle whose file of objects isn't named the way the game names them (a mod's: "BRoland"),
    with it renamed to a CAB name - the one its texture data file carries, so every path into that
    data still leads there - for own() to make its own. Uncompressed bytes; others come back as given."""
    UnityPy = unitypy()
    env = UnityPy.load(raw)
    files = env.file.files
    if any(CAB.fullmatch(n.encode()) for n in files):
        return raw
    serial = [n for n, f in files.items() if type(f).__name__ == "SerializedFile"]
    if len(serial) != 1:
        return raw
    data = [CAB.match(n.encode()) for n in files if n != serial[0]]
    data = [m.group().decode() for m in data if m]
    new = data[0] if data else "CAB-" + hashlib.md5(("limbus-skins file " + serial[0]).encode()).hexdigest()
    f = files.pop(serial[0])
    f.name = new
    files[new] = f
    return env.file.save(packer="none")


def _char_infos(env):
    """[(object, typetree)] of the bundle's CharacterAppearance components that name an identity."""
    out = []
    for o in env.objects:
        if o.type.name != "MonoBehaviour":
            continue
        try:
            t = o.read_typetree()
        except Exception:
            continue
        info = t.get("charInfo") if isinstance(t, dict) else None
        if isinstance(info, dict) and info.get("appearanceID"):
            out.append((o, t))
    return out


def check(bundle, appearance, donor_cab=None):
    """What is wrong with an own-body bundle ([] when nothing): its file and prefab under its
    own names, every path into its data its own, and none of the donor's left."""
    UnityPy = unitypy()
    found = []
    env = UnityPy.load(bundle)
    try:
        main, names = _files(env)
    except OwnBodyError as e:
        return [str(e)]
    if main != cab_name(appearance):
        found.append(f"its file is {main}, not its own {cab_name(appearance)}")
    ab = next((o for o in env.objects if o.type.name == "AssetBundle"), None)
    t = ab.read_typetree() if ab is not None else {"m_Container": []}
    keys = [k for k, _ in t["m_Container"]]
    by_id = {o.path_id: o for o in env.objects}
    roots = list({v["asset"]["m_PathID"]: by_id[v["asset"]["m_PathID"]] for _, v in t["m_Container"]
                  if v["asset"]["m_PathID"] in by_id and by_id[v["asset"]["m_PathID"]].type.name == "GameObject"}.values())
    if not keys or set(keys) != {asset_path(appearance)}:
        found.append(f"it offers {sorted(set(keys)) or 'nothing'}, not just {asset_path(appearance)}")
    elif len(roots) != 1:
        found.append(f"it offers {len(roots)} prefabs, not one")
    elif roots[0].read_typetree().get("m_Name") != appearance:
        found.append("its prefab isn't named for it")
    if _char_infos(env):
        found.append("a body in it still names the identity it was drawn on")
    held = {n.rsplit("/", 1)[-1] for n in names}
    for o in env.objects:
        if o.type.name not in ("Texture2D", "AudioClip", "Mesh", "Texture2DArray", "Cubemap", "VideoClip"):
            continue
        try:
            d = o.read_typetree()
        except Exception:
            continue
        path = (d.get("m_StreamData") or d.get("m_Resource") or {}).get("path") or (d.get("m_Resource") or {}).get("m_Source") or ""
        if path and path.rsplit("/", 1)[-1] not in held:
            found.append(f"{o.type.name} {d.get('m_Name', '')} reads {path}, which the bundle doesn't hold")
            break
    if donor_cab and (donor_cab.encode() in bytes(bundle) or donor_cab.lower().encode() in bytes(bundle)):
        found.append("the donor's file name is still in it")
    return found


def fit_kit(states=None, motions=None, replace=None, redraw=None, timelines=None, paint=None):
    """An edit for own(): a mod's body made playable by another identity's kit than the one it was
    drawn for. states: a suffix ("_1") under which every animator state is offered again, playing
    the same clips - a kit that turns into a second form (Rien Yi Sang) asks its body for "S1_1",
    "Move_1"... motions: {motion: motion it plays as} for motions the kit uses that the body lacks
    ({"S11": "S10"}), each a copy of that motion's entry (its timelines) in the body's motionList.
    replace: the same, for motions the body has but shouldn't play as they are (their timelines lean
    on frames of another character). redraw: {"mine": "roland_", "default": clip, clip: clip} - every
    frame of the body's clips not named <mine>... (a mod's leftover frames of the character it was
    drawn over; effect frames are kept) shows a frame of that clip's source clip instead (its own
    entry, else default), at the same point through it: the clip keeps its timing, only the picture
    changes. timelines: {motion: [motion, ...]} - that motion's timelines become the first timeline of
    each named one, in order: a skill playing it swings coin by coin through those moves (coin n plays
    timeline n), read from the body as it came. paint: {"clip", "frames": [PIL images], "mine", "mirror"}, or a list of them -
    the clip's own frames (none another clip uses) redrawn with those pictures, each in its own place
    on its atlas page, drawn at the body's size (its pixels per unit scaled with it), and the clip's
    frames of the character cycling through them: a move of the body's turned into another one."""
    import zlib
    from .repaint import MOTIONS

    def edit(env, root):
        objs = {o.path_id: o for o in env.objects}
        todo = []                                   # the body's character component, and its animator's controller
        for c in root.read_typetree()["m_Component"]:
            o = objs.get(c["component"]["m_PathID"])
            if o is None or o.type.name != "MonoBehaviour":
                continue
            t = o.read_typetree()
            if isinstance(t, dict) and "motionList" in t:
                todo.append(o)
                anim = objs.get((t.get("_anim") or {}).get("m_PathID"))
                ctrl = anim and objs.get(anim.read_typetree()["m_Controller"]["m_PathID"])
                if ctrl is not None and ctrl.type.name == "AnimatorController":
                    todo.append(ctrl)
        if not any(o.type.name == "AnimatorController" for o in todo):
            raise OwnBodyError("fit_kit: the body's animator controller wasn't found")
        if redraw or paint:
            ab = next(o for o in env.objects if o.type.name == "AssetBundle").read_typetree()
            info = next(v for _, v in ab["m_Container"] if v["asset"]["m_PathID"] == root.path_id)
            own_ids = {p["m_PathID"] for p in ab["m_PreloadTable"][info["preloadIndex"]:info["preloadIndex"] + info["preloadSize"]]
                       if p["m_FileID"] == 0}
            jobs = paint if isinstance(paint, list) else [paint] if paint else []
            if jobs:                                # one shared copy of the atlases and pages: UnityPy reads
                state = _PaintState(env, objs)      # back what a file had, not what was saved into it
                for one in jobs:
                    _paint(env, objs, own_ids, one, state)
                state.flush()
            if redraw:
                _redraw(env, objs, own_ids, redraw)
        for o in todo:
            if states and o.type.name == "AnimatorController":
                t = o.read_typetree()
                tos = dict(t["m_TOS"])
                have = set(tos.values())
                for sm in t["m_Controller"]["m_StateMachineArray"]:
                    layer = "Base Layer"
                    more = []
                    for st in sm["data"]["m_StateConstantArray"]:
                        name = tos.get(st["data"]["m_NameID"])
                        if not isinstance(name, str) or name.endswith(states) or name + states in have:
                            continue
                        twin = name + states
                        d = dict(st["data"], m_NameID=zlib.crc32(twin.encode()),
                                 m_PathID=zlib.crc32(f"{layer}.{twin}".encode()),
                                 m_FullPathID=zlib.crc32(f"{layer}.{twin}".encode()))
                        more.append(dict(st, data=d))
                        for h, n in ((d["m_NameID"], twin), (d["m_FullPathID"], f"{layer}.{twin}")):
                            if h not in tos:
                                t["m_TOS"].append((h, n))
                                tos[h] = n
                        have.add(twin)
                    sm["data"]["m_StateConstantArray"].extend(more)
                o.save_typetree(t)
            if (motions or replace or timelines) and o.type.name == "MonoBehaviour":
                t = o.read_typetree()
                if not isinstance(t, dict) or "motionList" not in t:
                    continue
                if timelines:                       # coin by coin through other moves, from the body as it came
                    first = {m["_motiondetail"]: (m["timelineAssets"] or [None])[0] for m in t["motionList"]}
                    for want, seq in timelines.items():
                        w = MOTIONS.index(want)
                        tls = []
                        for like in seq:
                            tl = first.get(MOTIONS.index(like))
                            if tl is None:
                                raise OwnBodyError(f"fit_kit: the body has no {like} timeline for {want}")
                            tls.append(dict(tl))
                        entry = next((m for m in t["motionList"] if m["_motiondetail"] == w), None)
                        if entry is None:
                            entry = dict(next(m for m in t["motionList"] if first.get(m["_motiondetail"]) is not None), _motiondetail=w)
                            t["motionList"].append(entry)
                        entry["timelineAssets"] = tls
                by = {m["_motiondetail"]: m for m in t["motionList"]}
                for want, like in (replace or {}).items():
                    w, l = MOTIONS.index(want), MOTIONS.index(like)
                    if l not in by:
                        raise OwnBodyError(f"fit_kit: the body has no {like} to play {want} as")
                    t["motionList"] = [m for m in t["motionList"] if m["_motiondetail"] != w] + [dict(by[l], _motiondetail=w)]
                by = {m["_motiondetail"]: m for m in t["motionList"]}
                for want, like in (motions or {}).items():
                    w, l = MOTIONS.index(want), MOTIONS.index(like)
                    if w not in by and l in by:
                        t["motionList"].append(dict(by[l], _motiondetail=w))
                o.save_typetree(t)
    return edit


def _redraw(env, objs, own_ids, spec):
    """fit_kit's redraw, in place: see there."""
    import re
    mine = spec.get("mine") or ""
    fx = re.compile(r"(_e\d*$|_e_|^fx|^eff|^\d+$)", re.I)
    clips = [(o.read_typetree()["m_Name"], o) for o in env.objects   # the body's own (none of another body
             if o.type.name == "AnimationClip" and o.path_id in own_ids]   # in the file); names repeat

    def frames(name):
        for n, o in clips:                          # the first clip of that name with frames to lend
            if n != name:
                continue
            out = []
            for p in o.read_typetree()["m_ClipBindingConstant"]["pptrCurveMapping"]:
                sp = objs.get(p["m_PathID"]) if p.get("m_FileID") == 0 else None
                if sp is not None and sp.type.name == "Sprite" and sp.read_typetree()["m_Name"].startswith(mine):
                    out.append(dict(p))
            if out:
                return out
        raise OwnBodyError(f"fit_kit: no clip {name} with frames of {mine}* to lend")

    for name, o in clips:
        t = o.read_typetree()
        pm = t.get("m_ClipBindingConstant", {}).get("pptrCurveMapping", [])
        bad = []
        for k, p in enumerate(pm):
            sp = objs.get(p["m_PathID"]) if p.get("m_FileID") == 0 else None
            if sp is None or sp.type.name != "Sprite":
                continue
            n = sp.read_typetree()["m_Name"]
            if not n.startswith(mine) and not fx.search(n):
                bad.append(k)
        if not bad:
            continue
        src = spec.get(name) or spec.get("default")
        if not src:
            raise OwnBodyError(f"fit_kit: {name} has frames of another character and nothing to redraw them from")
        lend = frames(src)
        for i, k in enumerate(bad):
            pm[k] = lend[min(len(lend) - 1, i * len(lend) // len(bad))]
        o.save_typetree(t)


class _PaintState:
    """The atlases and pages the paint jobs share, written back once (flush)."""

    def __init__(self, env, objs):
        self.objs = objs
        self.atlases = [o for o in env.objects if o.type.name == "SpriteAtlas"]
        self.amaps = {o.path_id: o.read_typetree() for o in self.atlases}
        self.pages = {}                             # page texture id -> [picture, its first height, shelf x, y, h]
        self.pma = {}                               # page texture id -> its pictures are premultiplied

    def flush(self):
        import UnityPy
        for o in self.atlases:
            o.save_typetree(self.amaps[o.path_id])
        for tid, (page, *_r) in self.pages.items():
            d = self.objs[tid].read()
            d.set_image(page, target_format=UnityPy.enums.TextureFormat.RGBA32)
            d.save()


def _paint(env, objs, own_ids, spec, state):
    """fit_kit's paint, in place: see there. Each new drawing goes into fresh room on its frame's
    atlas page (the page grows upward: every rect already on it stays where it is - a tight-packed
    page's rects overlap, so painting over an old one would bite into its neighbours), at its own
    size, and the frame's entry points there."""
    from PIL import Image
    from .repaint import quad, vertex_bytes
    mine = spec.get("mine") or ""
    clips = [(o.read_typetree(), o) for o in env.objects if o.type.name == "AnimationClip" and o.path_id in own_ids]

    def body(pid):
        sp = objs.get(pid)
        return sp is not None and sp.type.name == "Sprite" and sp.read_typetree()["m_Name"].startswith(mine)

    target = [(t, o) for t, o in clips if t["m_Name"] == spec["clip"]]
    if not target:
        raise OwnBodyError(f"fit_kit: no clip {spec['clip']} to paint")
    t, clip = target[0]
    pm = t["m_ClipBindingConstant"]["pptrCurveMapping"]
    others = {p["m_PathID"] for t2, o2 in clips if o2.path_id != clip.path_id
              for p in t2["m_ClipBindingConstant"]["pptrCurveMapping"] if p.get("m_FileID") == 0}
    slots = []
    for p in pm:
        if p.get("m_FileID") == 0 and body(p["m_PathID"]) and p["m_PathID"] not in others and p["m_PathID"] not in slots:
            slots.append(p["m_PathID"])
    frames = spec["frames"]
    if not slots or not frames:
        raise OwnBodyError(f"fit_kit: {spec['clip']} has no frames of its own to paint")
    slots = slots[:len(frames)]
    pics = [frames[j * len(frames) // len(slots)] for j in range(len(slots))]
    amaps, pages = state.amaps, state.pages
    for pid, pic in zip(slots, pics):
        so = objs[pid]
        st = so.read_typetree()
        key = (tuple(st["m_RenderDataKey"][0].values()), st["m_RenderDataKey"][1])
        entries = [(aid, n) for aid, a in amaps.items() for n, (k, v) in enumerate(a["m_RenderDataMap"])
                   if (tuple(k[0].values()), k[1]) == key]
        rd = amaps[entries[0][0]]["m_RenderDataMap"][entries[0][1]][1] if entries else st["m_RD"]
        tex = objs.get(rd["texture"]["m_PathID"])
        if tex is None:
            raise OwnBodyError(f"fit_kit: {st['m_Name']}'s picture isn't in the body")
        img = pic.convert("RGBA")
        if spec.get("mirror"):                      # drawn for a body that shows its frames as they are
            img = img.transpose(Image.FLIP_LEFT_RIGHT)
        img = img.crop(img.getbbox())
        w, h = img.size
        if tex.path_id not in pages:
            old = tex.read().image.convert("RGBA")
            pages[tex.path_id] = [old, old.height, 0, old.height, 0]
            state.pma[tex.path_id] = not spine.straight(old)
        img = spine.for_page(img, state.pma[tex.path_id])
        pg = pages[tex.path_id]
        page, base_h, sx, sy, sh = pg
        if w + 2 > page.width:                      # wider than the page: it grows to the right
            grown = Image.new("RGBA", (max(w + 2, page.width * 2), page.height))
            grown.paste(page, (0, 0))
            page = grown
        if sx + w > page.width:                     # a new shelf above the last
            sx, sy, sh = 0, sy + sh + 2, 0
        need = sy + h + 2
        if need > page.height:                      # the page grows upward: Unity's y counts from the bottom
            grown = Image.new("RGBA", (page.width, max(need, page.height * 2)))
            grown.paste(page, (0, grown.height - page.height))
            page = grown
        X, Y = sx, sy                               # Unity's rect, from the bottom left
        page.paste(img, (X, page.height - Y - h))
        pg[:] = [page, base_h, sx + w + 2, sy, max(sh, h)]
        # where it stands: as the frame it replaces stood - the same middle across, the same floor -
        # so each beat of the move keeps the place the clip gave it
        ow, oh = float(st["m_Rect"]["width"]), float(st["m_Rect"]["height"])
        opx, opy = float(st["m_Pivot"]["x"]), float(st["m_Pivot"]["y"])
        px = 0.5 - (0.5 - opx) * ow / w
        py = opy * oh / h
        ppu = float(st["m_PixelsToUnits"])
        verts, idx, (x0, y0, x1, y1) = quad(w, h, px, py, ppu)
        new_rd = {"textureRect": {"x": float(X), "y": float(Y), "width": float(w), "height": float(h)},
                  "textureRectOffset": {"x": 0.0, "y": 0.0},
                  "atlasRectOffset": {"x": float(X), "y": float(Y)},
                  "uvTransform": {"x": ppu, "y": X + px * w, "z": ppu, "w": Y + py * h},
                  "settingsRaw": 1 | 2 | 64}            # packed, rect mode, upright, full-rect mesh
        st["m_Rect"] = {"x": 0.0, "y": 0.0, "width": float(w), "height": float(h)}
        st["m_Offset"] = {"x": 0.0, "y": 0.0}
        st["m_Pivot"] = {"x": px, "y": py}
        srd = st["m_RD"]
        srd.update({kk: v for kk, v in new_rd.items() if kk in srd})
        vd = srd["m_VertexData"]
        vb = vertex_bytes(verts, vd["m_Channels"], st["m_Name"])
        vd["m_VertexCount"] = 4
        vd["m_DataSize"] = list(vb) if isinstance(vd["m_DataSize"], list) else vb
        srd["m_IndexBuffer"] = list(idx)
        sm = srd["m_SubMeshes"][0]
        sm.update({"firstByte": 0, "indexCount": 6, "baseVertex": 0, "firstVertex": 0, "vertexCount": 4})
        sm["localAABB"] = {"m_Center": {"x": (x0 + x1) / 2, "y": (y0 + y1) / 2, "z": 0.0},
                           "m_Extent": {"x": (x1 - x0) / 2, "y": (y1 - y0) / 2, "z": 0.0}}
        srd["m_SubMeshes"] = [sm]
        st["m_PhysicsShape"] = []
        so.save_typetree(st)
        for aid, n in entries:
            v = amaps[aid]["m_RenderDataMap"][n][1]
            v.update({kk: val for kk, val in new_rd.items() if kk in v})
    body_at = [i for i, p in enumerate(pm) if p.get("m_FileID") == 0 and body(p["m_PathID"])]
    for j, i in enumerate(body_at):                 # its frames of the character: through the new ones
        pm[i] = {"m_FileID": 0, "m_PathID": slots[min(len(slots) - 1, j * len(slots) // len(body_at))]}
    clip.save_typetree(t)
