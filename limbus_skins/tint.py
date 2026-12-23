"""Tint skins: an identity keeps its own body and drawings, recolored (Greencliff).

Only the pixels of the body's own textures change - atlas pages and Spine idle pages -
so every frame keeps its exact geometry and nothing is re-packed. Textures another body in
the bundle loads stay as they are; a frame the identity shares gets a copy of its own (share.py).
"""
import colorsys

from . import spine
from .game import unitypy


def colorize(img, spec, pma=False):
    """Recolor to one hue, keeping each pixel's lightness and alpha. spec: {"hue": degrees,
    optional "saturation" 0..1}, or {"palette": [dark, middle, light]}, three [r, g, b]. pma: the
    pixels are premultiplied by alpha (and stay so)."""
    from PIL import Image, ImageChops, ImageMath, ImageOps
    img = img.convert("RGBA")
    r, g, b, a = img.split()
    light = Image.merge("RGB", (r, g, b)).convert("L")
    if pma:                                       # lightness of the straight colour
        light = ImageMath.lambda_eval(
            lambda e: e["convert"](e["min"](e["l"] * 255 / e["max"](e["a"], 1), 255), "L"), l=light, a=a)
    if spec.get("palette"):
        low, mid, hi = (tuple(c) for c in spec["palette"])
        out = ImageOps.colorize(light, black=low, mid=mid, white=hi).split()
        if pma:
            out = [ImageChops.multiply(c, a) for c in out]
        return Image.merge("RGBA", (*out, a))
    mid = tuple(int(c * 255) for c in colorsys.hls_to_rgb(spec["hue"] / 360, spec.get("lightness", 0.42), spec.get("saturation", 0.75)))
    hi = tuple(min(255, c + spec.get("highlight", 200)) for c in mid)
    out = ImageOps.colorize(light, black=(0, 0, 0), mid=mid, white=hi).split()
    if pma:
        out = [ImageChops.multiply(c, a) for c in out]
    return Image.merge("RGBA", (*out, a))


def body_pages(bundle, spec):
    """A built body's bundle with one character's pages recolored (colorize's spec): every texture a
    sprite whose name starts with spec["frames"] is drawn from, and those named in spec["pages"].
    Effects keep their colours: they sit on pages of their own; spec["along"] names the other sprites
    that may be recolored with them. Returns (bundle bytes, pages changed)."""
    import UnityPy
    env = unitypy().load(bundle)
    objs = {o.path_id: o for o in env.objects}
    amap = {}
    for o in env.objects:
        if o.type.name == "SpriteAtlas":
            for k, v in o.read_typetree()["m_RenderDataMap"]:
                amap[(tuple(k[0].values()), k[1])] = v["texture"]["m_PathID"]
    pages, others = set(), {}
    for o in env.objects:
        if o.type.name == "Texture2D" and o.peek_name() in (spec.get("pages") or []):
            pages.add(o.path_id)
        elif o.type.name == "Sprite" and spec.get("frames"):
            t = o.read_typetree()
            key = (tuple(t["m_RenderDataKey"][0].values()), t["m_RenderDataKey"][1])
            for page in {amap.get(key), t["m_RD"]["texture"]["m_PathID"]} - {None, 0}:
                if t["m_Name"].startswith(spec["frames"]):
                    pages.add(page)
                else:
                    others.setdefault(page, []).append(t["m_Name"])
    if not pages:
        raise ValueError("tint: the body has none of those frames or pages")
    shared = sorted(n for p in pages for n in others.get(p, []) if n not in (spec.get("along") or []))
    if shared:
        raise ValueError(f"tint: {', '.join(shared[:3])} lie on the same pages as {spec['frames']}*")
    for pid in sorted(pages & set(objs)):
        d = objs[pid].read()
        img = d.image.convert("RGBA")
        out = colorize(img, spec, pma=not spine.straight(img))
        fits = out.width % 4 == 0 and out.height % 4 == 0           # DXT5 is written in blocks of 4
        d.set_image(out, target_format=getattr(UnityPy.enums.TextureFormat, "DXT5" if fits else "RGBA32"))
        d.save()
    return env.file.save(packer="lz4"), len(pages)


def _frame_rects(env, ids):
    """{page path_id: [(kind, (x, y, w, h) bottom-up, packing turn, pivot x, pivot y)]}: where each
    of the body's own frames (not its effect sprites) sits on a page - its own copy and its atlas's -
    and where its pivot (the point the game stands it on) falls in that rect, in pixels from its
    left and from its bottom, as the sprite is drawn. A copy turned 90 degrees in its atlas is left out."""
    from .repaint import fx_like, kind_of
    amap = {}
    for o in env.objects:
        if o.type.name == "SpriteAtlas":
            for k, v in o.read_typetree()["m_RenderDataMap"]:
                amap[(tuple(k[0].values()), k[1])] = v
    out, seen = {}, set()
    for o in env.objects:
        if o.type.name != "Sprite" or o.path_id not in ids:
            continue
        t = o.read_typetree()
        kind = kind_of(t["m_Name"])[0] or "frame"        # "skil1_1", "idel": the drawings' own typos
        if fx_like(t["m_Name"]) or (kind.startswith("S") and kind.endswith("e")):
            continue
        key = (tuple(t["m_RenderDataKey"][0].values()), t["m_RenderDataKey"][1])
        for rd in (t["m_RD"], amap.get(key)):           # the sprite's own copy and its atlas's: both get drawn
            turn = (rd["settingsRaw"] >> 2) & 0xF if rd else 0
            if not rd or turn not in FLIPS or not rd["texture"]["m_PathID"]:
                continue
            r = rd["textureRect"]
            rect = (round(r["x"]), round(r["y"]), round(r["width"]), round(r["height"]))
            page = rd["texture"]["m_PathID"]
            off = rd.get("textureRectOffset") or {}
            px = t["m_Pivot"]["x"] * t["m_Rect"]["width"] - off.get("x", 0)
            py = t["m_Pivot"]["y"] * t["m_Rect"]["height"] - off.get("y", 0)
            if rect[2] > 0 and rect[3] > 0 and (page, rect) not in seen:
                seen.add((page, rect))
                out.setdefault(page, []).append((kind, rect, turn, max(0.0, min(float(rect[2]), px)),
                                                 max(0.0, min(float(rect[3]), py))))
    return out


# SpritePackingRotation: how a frame lies on its atlas page; each of these undoes itself
FLIPS = {0: None, 1: "FLIP_LEFT_RIGHT", 2: "FLIP_TOP_BOTTOM", 3: "ROTATE_180"}


def _turn(img, turn):
    from PIL import Image
    return img.transpose(getattr(Image.Transpose, FLIPS[turn])) if FLIPS.get(turn) else img


def _crop(img, rect):
    x, y, w, h = rect
    return (x, img.height - y - h, x + w, img.height - y)       # Unity rects are bottom-up


def stick_pages(env, ids, spec, prepare=None):
    """{page path_id: new picture} with every body frame on it drawn as a stick figure below its
    head (stick.py). Head and stroke sizes come from the idle frame's height."""
    from . import stick
    rects = _frame_rects(env, ids)
    pages = {o.path_id: o for o in env.objects if o.type.name == "Texture2D" and o.path_id in rects}
    images = {pid: o.read().image.convert("RGBA") for pid, o in pages.items()}
    stock = dict(images) if spec.get("cut") else {}   # the stock drawing the sticks are cut from
    if prepare:                                   # e.g. recoloured first, so the sticks keep their own colours
        images = {pid: prepare(pid, img) for pid, img in images.items()}
    stand = 0
    for pid, items in rects.items():
        for kind, rect, turn, _, _ in items:
            if kind == "idle":
                box = _turn(images[pid].crop(_crop(images[pid], rect)), turn).getchannel("A").getbbox()
                if box:
                    stand = max(stand, box[3] - box[1])
    if not stand:
        raise ValueError("stick: the body has no idle frame to measure")
    head, width = spec.get("head", 0.45) * stand, max(2.0, spec.get("width", 0.035) * stand)
    color = tuple(spec.get("color", (60, 60, 60)))
    lower = tuple(spec["lower"]) if spec.get("lower") else None
    skip = spec.get("skip", 0.12) * stand
    def upright_pivot(rect, turn, px, py):
        """The pivot as the upright picture has it: (x from its left, y from its top)."""
        if FLIPS.get(turn) in ("FLIP_LEFT_RIGHT", "ROTATE_180"):
            px = rect[2] - px
        top = rect[3] - py
        if FLIPS.get(turn) in ("FLIP_TOP_BOTTOM", "ROTATE_180"):
            top = py
        return px, top

    def drawn(upright, px, art=None):
        return stick.stickify(upright, head, width, color, skip, lower, spec.get("hip", 0.5), art,
                              spec.get("slim"), px, bool(spec.get("keep_head")), spec.get("fill"))

    if spec.get("still"):
        # one drawing for every motion (Greencliff: "he doesn't need to be really animated"): the
        # idle drawing, made over once, stood on each frame's own pivot - no swing to cut apart
        pid0, (kind0, rect0, turn0, px0, py0) = next((p, it) for p, its in rects.items() for it in its if it[0] == "idle")
        box0 = _crop(images[pid0], rect0)
        fx0, fy0 = upright_pivot(rect0, turn0, px0, py0)
        fig = drawn(_turn(images[pid0].crop(box0), turn0), fx0)
        bb = fig.getchannel("A").getbbox()
        if not bb:
            raise ValueError("stick: the idle drawing came out empty")
        piece, dx, dy = fig.crop(bb), bb[0] - fx0, bb[1] - fy0
        from PIL import Image
        for pid, items in rects.items():
            img = images[pid]
            for _, rect, turn, px, py in items:
                box = _crop(img, rect)
                fx, fy = upright_pivot(rect, turn, px, py)
                canvas = Image.new("RGBA", (rect[2], rect[3]), (0, 0, 0, 0))
                canvas.paste(piece, (round(fx + dx), round(fy + dy)), piece)
                img.paste(_turn(canvas, turn), box[:2])         # the frame's old drawing goes
        return images
    for pid, items in rects.items():
        img = images[pid]
        for _, rect, turn, px, py in items:
            box = _crop(img, rect)
            upright = _turn(img.crop(box), turn)
            fx, _ = upright_pivot(rect, turn, px, py)
            art = _turn(stock[pid].crop(box), turn) if pid in stock else None
            img.paste(_turn(drawn(upright, fx, art), turn), box[:2])
    return images


def islands_off(img, share=0.02):
    """img with every separate speck smaller than `share` of its drawn pixels taken out (a sliver of
    a neighbouring drawing, a crumb the squeeze left)."""
    from PIL import Image
    a = img.getchannel("A")
    w, h = a.size
    k = max(1, max(w, h) // 160)                        # found at a low resolution, cut at the full one
    low = a.resize((max(1, w // k), max(1, h // k)), Image.BILINEAR).load()
    lw, lh = max(1, w // k), max(1, h // k)
    on = {(x, y) for y in range(lh) for x in range(lw) if low[x, y] > 20}
    blobs, left = [], set(on)
    while left:
        seed = left.pop()
        blob, todo = {seed}, [seed]
        while todo:
            x, y = todo.pop()
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    q = (x + dx, y + dy)
                    if q in left:
                        left.discard(q)
                        blob.add(q)
                        todo.append(q)
        blobs.append(blob)
    small = [b for b in blobs if len(b) < share * len(on)]
    if not small:
        return img
    mask = Image.new("L", (lw, lh), 255)
    for b in small:
        for q in b:
            mask.putpixel(q, 0)
    mask = mask.resize((w, h), Image.NEAREST)
    out = img.copy()
    out.putalpha(Image.composite(a, Image.new("L", a.size, 0), mask))
    return out


STILL_KINDS = ("idle", "move", "gud", "miss", "dmg", "dead", "S1", "S2", "S3")


def still_body(target, locate, spec, stick, aura=None):
    """target's body as one still drawing for every motion (stick "still": Greencliff, "he doesn't
    need to be really animated"): its own idle frame, recoloured (spec) and drawn over by stick.py
    (the body squeezed, its own head kept, one colour), handed to repaint as a body's only pose -
    repaint packs it and gives every frame its size and pivot. Made from the game's files on this
    machine, never shipped. Returns (bundle bytes, notes)."""
    from . import repaint, stick as stickmod
    from .repaint import prefab_objects
    UnityPy = unitypy()
    env = UnityPy.load(locate(target))
    ids, _ = prefab_objects(env, target, forms=True)
    idle = next((o for o in env.objects if o.type.name == "Sprite" and o.path_id in ids
                 and o.read_typetree()["m_Name"] == "idle"), None)
    if idle is None:
        raise ValueError("still: the body has no idle frame")
    sp = idle.read()                                  # the sprite as the game cuts it: its whole rect
    img = sp.image.convert("RGBA")
    t = idle.read_typetree()
    px, py = t["m_Pivot"]["x"] * img.width, t["m_Pivot"]["y"] * img.height
    rect = (0, 0, img.width, img.height)
    img = colorize(img, spec)
    box = img.getchannel("A").getbbox()
    stand = (box[3] - box[1]) if box else img.height
    fig = stickmod.stickify(img, stick.get("head", 0.25) * stand, 2.0, skip_px=stick.get("skip", 0.12) * stand,
                            slim=stick.get("slim", 0.06), pivot_x=px, keep_head=bool(stick.get("keep_head", True)),
                            fill=stick.get("fill"))
    fig = islands_off(fig)
    lor_spec = {"bundle": "self", "prefab": target, "_poses": {"Default": (fig, (px / rect[2], py / rect[3]))},
                "map": {k: ["Default"] for k in STILL_KINDS}, "motion": False, "idle_time": 2.0}
    raw, notes = repaint.repaint(target, locate, lor=lor_spec, aura=aura, mirror=False)
    return raw, ["one still drawing for every motion: its own idle, the body squeezed to "
                 f"{stick.get('slim', 0.06):.0%} of its width"] + notes


def tint(target, locate, spec, stick=None, aura=None):
    """Recolor every texture body `target` loads (its frames first drawn as a stick figure when
    `stick` is given: see stick.py). Returns (bundle bytes, notes); the bytes still need
    bundle.forge() to carry the stock CRC."""
    from . import share
    from .repaint import RepaintError, prefab_objects
    UnityPy = unitypy()
    env = UnityPy.load(locate(target))
    raw, shared = share.privatize(env, target, texture=True)   # bodies sharing the bundle keep theirs
    if raw is not None:
        env = UnityPy.load(raw)
    ids, roots = prefab_objects(env, target, forms=True)
    ids -= share.foreign(env, target)
    pma = {}
    for root in roots:                            # Spine pages say whether they are premultiplied
        for rig in spine.body_spines(env, root):
            for tex in rig["textures"].values():
                pma[tex.path_id] = bool(rig["pma"])
    sticks = {}
    if stick:
        try:                                       # recoloured first: the sticks keep their own colours
            sticks = stick_pages(env, ids, stick, prepare=lambda pid, img: colorize(img, spec, pma.get(pid, False)))
        except ValueError as e:
            raise RepaintError(f"{target}: {e}")
    done = 0
    for o in env.objects:
        if o.type.name != "Texture2D" or o.path_id not in ids:
            continue
        d = o.read()
        d.set_image(sticks[o.path_id] if o.path_id in sticks else colorize(d.image, spec, pma.get(o.path_id, False)),
                    target_format=UnityPy.enums.TextureFormat.RGBA32)
        d.save()
        done += 1
    if not done:
        raise RepaintError(f"{target}: no textures to recolor")
    notes = shared + [f"{done} texture(s) recolored"]
    if aura and not stick:
        # the body as it is, its idle skeleton too: the aura drifts round it as parts of the skeleton
        from . import aura as auramod, repaint
        env = UnityPy.load(env.file.save(packer="none"))     # read back what was just written
        ids, roots = prefab_objects(env, target, forms=True)
        ids -= share.foreign(env, target)
        tall = repaint.standing_height(env, ids)
        for spec_ in aura if isinstance(aura, list) else [aura]:
            try:
                pictures = auramod.textures(spec_, locate)
            except auramod.AuraError as e:
                notes.append(f"no aura ({e})")
                continue
            for sp in spine.body_spines(env, prefab_objects(env, target)[1][0]):
                notes.append(repaint._spine_aura(sp, pictures, spec_, tall))
    elif stick or aura:
        # the body stands idle as its skeleton, not its frames: with only the frames recolored and
        # drawn as a stick figure, he stood idle full-size. The idle becomes those frames (and the
        # aura drifts through them).
        from . import repaint
        env = UnityPy.load(env.file.save(packer="none"))     # read back what was just written
        ids, roots = prefab_objects(env, target, forms=True)
        ids -= share.foreign(env, target)
        idle = []
        for name, (sprites, _) in repaint.clip_frames(env, ids).items():
            if name.endswith("Default") or name.lower().endswith("idle"):
                idle += [x for x in sprites if x.path_id not in {y.path_id for y in idle}]
        if not idle:
            raise RepaintError(f"{target}: no idle frames to stand the idle skeleton as")
        rendered = {x.path_id: repaint.render(x) for x in idle}
        src = {"idle": idle, "idle_time": 2.4}
        if aura:
            repaint._bake_aura(aura if isinstance(aura, list) else [aura], locate, src, rendered, notes)
        main_root = prefab_objects(env, target)[1][0]
        for sp in spine.body_spines(env, main_root):
            notes.append(repaint._spine_frames(sp, src, rendered))

    if sticks:
        notes.append(f"a stick figure below the head on {len(sticks)} page(s)")
    return env.file.save(packer="none"), notes
