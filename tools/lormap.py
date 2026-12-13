"""Library of Ruina's battle maps as one picture each, for a fight's background (the client patch's
battle backdrop: data dir backgrounds/src/).

A Ruina map is a prefab of sprite layers (sky, walls, floor, props). This draws every active
SpriteRenderer under the map's root, back to front by sorting order, into one picture as the
battle camera frames it (16:9, the floor's centre low in the frame).

    python tools/lormap.py <map prefab name> <out.png> [--width 2560]
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from limbus_skins import game  # noqa: E402
from limbus_skins.lor import _mul, _trs  # noqa: E402

SKIP = {"WhiteSprite"}                                   # masks the camera never shows
RUINA = os.path.expanduser("~/.local/share/Steam/steamapps/common/Library Of Ruina/LibraryOfRuina_Data/")


def render(root_name, width=2560, ppu=100):
    from PIL import Image
    env = game.unitypy().load(os.path.join(RUINA, "resources.assets"))
    objs = {o.path_id: o for o in env.objects}
    tt = lambda pid: objs[pid].read_typetree()
    root = next((o.read_typetree() for o in env.objects
                 if o.type.name == "GameObject" and o.peek_name() == root_name), None)
    if root is None:
        raise SystemExit(f"no {root_name} in Library of Ruina's resources")
    parts = []

    def walk(g, m, depth):
        if not g.get("m_IsActive", 1):
            return
        tr = next(c["component"]["m_PathID"] for c in g["m_Component"]
                  if objs[c["component"]["m_PathID"]].type.name == "Transform")
        t = tt(tr)
        m = _mul(m, _trs(t))
        for c in g["m_Component"]:
            co = objs.get(c["component"]["m_PathID"])
            if co is not None and co.type.name == "SpriteRenderer":
                sr = co.read_typetree()
                if sr["m_Sprite"]["m_PathID"] and sr.get("m_Enabled", 1) and sr["m_Sprite"]["m_PathID"] in objs:
                    parts.append((sr.get("m_SortingLayerID", 0), sr.get("m_SortingOrder", 0), -t["m_LocalPosition"]["z"],
                                  len(parts), sr["m_Sprite"]["m_PathID"], m, (sr.get("m_Color") or {}).get("a", 1),
                                  sr.get("m_FlipX", 0)))
        for ch in t["m_Children"]:
            walk(tt(tt(ch["m_PathID"])["m_GameObject"]["m_PathID"]), m, depth + 1)

    walk(root, (1, 0, 0, 1, 0, 0), 0)
    if not parts:
        raise SystemExit(f"{root_name} draws nothing")
    placed = []
    x0 = y0 = math.inf
    x1 = y1 = -math.inf
    for *key, sp, m, alpha, flip in sorted(parts, key=lambda p: p[:4]):
        s = objs[sp].read()
        if s.m_Name in SKIP:
            continue
        img = s.image.convert("RGBA")
        if flip:
            img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        k = ppu / float(s.m_PixelsToUnits)
        sx, sy = math.hypot(m[0], m[1]), math.hypot(m[2], m[3])
        w, h = max(1, int(img.width * sx * k)), max(1, int(img.height * sy * k))
        cx, cy = m[4] * ppu, m[5] * ppu
        left, top = cx - s.m_Pivot.x * w, cy + (1 - s.m_Pivot.y) * h
        placed.append((img, w, h, left, top, alpha, math.degrees(math.atan2(m[1], m[0]))))
        if os.environ.get("LORMAP_DEBUG"):
            print(s.m_Name, w, h, int(left), int(top), key)
        if not placed[1:]:                                 # the backmost layer is the frame the
            x0, x1, y0, y1 = left, left + w, top - h, top  # camera shows: everything else is cut to it
    W, H = int(x1 - x0), int(y1 - y0)
    scale = min(1.0, width * 1.5 / W)
    canvas = Image.new("RGBA", (max(1, int(W * scale)), max(1, int(H * scale))), (0, 0, 0, 255))
    for img, w, h, left, top, alpha, ang in placed:
        im = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
        if ang:
            im = im.rotate(ang, expand=True, resample=Image.Resampling.BICUBIC)
        if alpha < 1:
            im.putalpha(im.getchannel("A").point(lambda v, a=alpha: int(v * a)))
        layer = Image.new("RGBA", canvas.size)
        layer.paste(im, (int((left - x0) * scale), int((y1 - top) * scale)))
        canvas = Image.alpha_composite(canvas, layer)
    out = canvas.convert("RGB")
    return out.resize((width, width * 9 // 16), Image.Resampling.LANCZOS)


def main(argv):
    width = 2560
    if "--width" in argv:
        i = argv.index("--width")
        width = int(argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    if len(argv) != 2:
        raise SystemExit(__doc__)
    render(argv[0], width).save(argv[1])
    print(f"{argv[0]} -> {argv[1]}")


if __name__ == "__main__":
    main(sys.argv[1:])
