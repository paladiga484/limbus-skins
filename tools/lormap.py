"""Library of Ruina's battle maps as one picture each, for a fight's background (the client patch's
battle backdrop: data dir backgrounds/src/).

A Ruina map is a prefab of sprite layers (sky, walls, floor, props). This draws every active
SpriteRenderer under the map's root, back to front by sorting order, into one picture as the
battle camera sees it: LoR's own Bg_Camera (perspective, pitched down) over each layer at its depth.

    python tools/lormap.py <map prefab name> <out.png> [--width 2560]
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from limbus_skins import game  # noqa: E402

SKIP = {"WhiteSprite"}                                   # masks the camera never shows
SKIP_NODES = {"Filters"}                                 # overlays the map's script fades in on cue
RUINA = os.path.expanduser("~/.local/share/Steam/steamapps/common/Library Of Ruina/LibraryOfRuina_Data/")


LAYERS = ["Map_Background", "Default", "Character", "CharacterUI", "Particle", "Map_Foreground", "Map_Filter"]
CAMERA = (0.0, 51.2, -119.4)                             # LoR's Bg_Camera in the battle scene, world space
PITCH = math.radians(16.56)                              # looking down (CameraDefaultRotation)
FOV = math.radians(14.0)                                 # vertical
SPAN = 1.4                                               # the client patch lays the picture 1.35x past the battle camera's
                                                         # view (room for its pans): drawn this much wider, the camera's
                                                         # own view of it is LoR's whole stage and a little around it


def _trs3(t):
    p, q, k = t["m_LocalPosition"], t["m_LocalRotation"], t["m_LocalScale"]
    x, y, z, w = q["x"], q["y"], q["z"], q["w"]
    r = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
         [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
         [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
    sc = (k["x"], k["y"], k["z"])
    return [[r[i][j] * sc[j] for j in range(3)] + [(p["x"], p["y"], p["z"])[i]] for i in range(3)]


def _mul3(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) + (a[i][3] if j == 3 else 0) for j in range(4)] for i in range(3)]


def _apply3(m, x, y):
    return tuple(m[i][0] * x + m[i][1] * y + m[i][3] for i in range(3))


def _project(x, y, z, W, H):
    dx, dy, dz = x - CAMERA[0], y - CAMERA[1], z - CAMERA[2]
    c, s = math.cos(PITCH), math.sin(PITCH)
    vy, vz = dy * c + dz * s, -dy * s + dz * c           # into the camera's frame
    f = (H / 2) / (math.tan(FOV / 2) * SPAN)
    return W / 2 + f * dx / vz, H / 2 - f * vy / vz


def _homography(src, dst):
    """Coefficients PIL's PERSPECTIVE transform wants: output pixel (dst) -> source pixel (src)."""
    a, b = [], []
    for (x, y), (u, v) in zip(dst, src):
        a.append([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.append(u)
        a.append([0, 0, 0, x, y, 1, -v * x, -v * y]); b.append(v)
    n = len(b)
    m = [row + [v] for row, v in zip(a, b)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(m[r][i]))
        m[i], m[p] = m[p], m[i]
        for r in range(n):
            if r != i:
                k = m[r][i] / m[i][i]
                m[r] = [x - k * y for x, y in zip(m[r], m[i])]
    return [m[i][n] / m[i][i] for i in range(n)]


def _layer_order(env_dir):
    gg = game.unitypy().load(os.path.join(env_dir, "globalgamemanagers"))
    for o in gg.objects:
        if o.type.name == "TagManager":
            return {l["uniqueID"] & 0xFFFFFFFF: i for i, l in enumerate(o.read_typetree()["m_SortingLayers"])}
    return {}


def render(root_name, width=2560):
    from PIL import Image
    order = _layer_order(RUINA)
    env = game.unitypy().load(os.path.join(RUINA, "resources.assets"))
    objs = {o.path_id: o for o in env.objects}
    tt = lambda pid: objs[pid].read_typetree()
    root = next((o.read_typetree() for o in env.objects
                 if o.type.name == "GameObject" and o.peek_name() == root_name), None)
    if root is None:
        raise SystemExit(f"no {root_name} in Library of Ruina's resources")
    parts = []

    def walk(g, m):
        if not g.get("m_IsActive", 1) or g["m_Name"] in SKIP_NODES:
            return
        tr = next(c["component"]["m_PathID"] for c in g["m_Component"]
                  if objs[c["component"]["m_PathID"]].type.name == "Transform")
        t = tt(tr)
        m = _mul3(m, _trs3(t))
        for c in g["m_Component"]:
            co = objs.get(c["component"]["m_PathID"])
            if co is not None and co.type.name == "SpriteRenderer":
                sr = co.read_typetree()
                if sr["m_Sprite"]["m_PathID"] and sr.get("m_Enabled", 1) and sr["m_Sprite"]["m_PathID"] in objs:
                    parts.append((order.get(sr.get("m_SortingLayerID", 0) & 0xFFFFFFFF, 1), sr.get("m_SortingOrder", 0), -m[2][3],
                                  len(parts), sr["m_Sprite"]["m_PathID"], m, sr.get("m_Color") or {}, sr.get("m_FlipX", 0)))
        for ch in t["m_Children"]:
            walk(tt(tt(ch["m_PathID"])["m_GameObject"]["m_PathID"]), m)

    walk(root, [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]])
    if not parts:
        raise SystemExit(f"{root_name} draws nothing")
    W, H = width, width * 9 // 16
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    for *key, sp, m, col, flip in sorted(parts, key=lambda p: p[:4]):
        s = objs[sp].read()
        if s.m_Name in SKIP:
            continue
        img = s.image.convert("RGBA")
        if flip:
            img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        tint = [col.get(k, 1) for k in "rgba"]
        if tint != [1, 1, 1, 1]:
            r, g, b, a = img.split()
            img = Image.merge("RGBA", [ch.point(lambda v, k=k: int(v * k)) for ch, k in zip((r, g, b, a), tint)])
        u = 1 / float(s.m_PixelsToUnits)
        w, h = img.width * u, img.height * u
        lx, ty = -s.m_Pivot.x * w, (1 - s.m_Pivot.y) * h
        corners = [(lx, ty), (lx + w, ty), (lx + w, ty - h), (lx, ty - h)]
        dst = []
        for x, y in corners:
            dst.append(_project(*_apply3(m, x, y), W, H))
        xs, ys = [p[0] for p in dst], [p[1] for p in dst]
        if max(xs) < 0 or min(xs) > W or max(ys) < 0 or min(ys) > H:
            continue
        if os.environ.get("LORMAP_DEBUG"):
            print(s.m_Name, key, [tuple(int(v) for v in p) for p in dst])
        src = [(0, 0), (img.width, 0), (img.width, img.height), (0, img.height)]
        layer = img.transform((W, H), Image.Transform.PERSPECTIVE, _homography(src, dst), Image.Resampling.BICUBIC)
        canvas = Image.alpha_composite(canvas, layer)
    return canvas.convert("RGB")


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
