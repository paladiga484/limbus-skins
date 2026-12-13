"""The Apocalypse Bird's laser, drawn onto its BossBird cut (data/lor/BossBird).

Lobotomy Corporation fires the beam as a separate effect, so the rig's WingLaserFire frames show
the wings only. This paints a beam out of the bird's eye (to the left, where it faces) on
Beam1..N and a gathering glow on Charge1..N, built from the game's own laser strip
(laser_1, resources.assets) recoloured gold. Run once after `lobrig.py spine BossBird ...`.

    python tools/bird_beam.py
"""
import functools
import json
import os
import sys

from PIL import Image, ImageChops, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "limbus_skins", "data", "lor", "BossBird")
GOLD = [(0, (120, 60, 0)), (0.45, (255, 170, 20)), (0.8, (255, 236, 150)), (1, (255, 255, 245))]
LENGTH = 3.2            # beam length, times the frame's width
THICK = 0.30            # full beam thickness, times the frame's height


def ramp(v):
    for (a, ca), (b, cb) in zip(GOLD, GOLD[1:]):
        if v <= b:
            t = (v - a) / (b - a)
            return tuple(int(x + (y - x) * t) for x, y in zip(ca, cb))
    return GOLD[-1][1]


def eye(img):
    px = img.load()
    pts = [(x, y) for y in range(int(img.height * .5)) for x in range(img.width)
           if px[x, y][3] > 200 and px[x, y][0] > 170 and px[x, y][1] < 60 and px[x, y][2] < 60]
    if not pts:
        return int(img.width * .37), int(img.height * .43)
    xs, ys = zip(*pts)
    return min(xs), sum(ys) // len(ys)


@functools.lru_cache(None)
def laser_strip():
    """laser_1 out of the player's Lobotomy Corporation install."""
    from lobrig import assets_path
    from limbus_skins import game
    for o in game.unitypy().load(assets_path()).objects:
        if o.type.name == "Texture2D":
            t = o.read()
            if t.m_Name == "laser_1":
                return t.image.convert("RGBA")
    raise SystemExit("laser_1 isn't in this Lobotomy Corporation install")


def strip(length, thick):
    """laser_1 (its cross-section runs down the strip) stretched to length x thick, gold."""
    src = laser_strip()
    lum = src.convert("L").resize((length, thick), Image.Resampling.BILINEAR)
    a = src.getchannel("A").resize((length, thick), Image.Resampling.BILINEAR)
    lut = [ramp(v / 255) for v in range(256)]
    rgb = Image.new("RGB", lum.size)
    rgb.putdata([lut[v] for v in lum.tobytes()])
    out = rgb.convert("RGBA")
    fade = Image.linear_gradient("L").rotate(90, expand=True).resize((length, thick))
    fade = fade.point(lambda v: min(255, v * 8, (255 - v) * 16))
    out.putalpha(ImageChops.multiply(a, fade))
    return out


def glow(r, power):
    m = r // 3
    g = Image.new("RGBA", ((r + m) * 2, (r + m) * 2))
    d = ImageDraw.Draw(g)
    for i in range(r, 0, -2):
        v = 1 - i / r
        c = ramp(.4 + .6 * v)
        d.ellipse((r + m - i, r + m - i, r + m + i, r + m + i), fill=c + (int(255 * power * v ** .6),))
    return g.filter(ImageFilter.GaussianBlur(r / 10))


def paint(name, info, kind, t):
    path = os.path.join(DIR, info["file"])
    img = Image.open(path).convert("RGBA")
    ex, ey = eye(img)
    W, H = img.size
    if kind == "Charge":
        g = glow(int(H * (.06 + .14 * t)), .5 + .5 * t)
        pad_l = max(0, g.width // 2 - ex)
        top = max(0, g.height // 2 - ey)
        canvas = Image.new("RGBA", (W + pad_l, H + top))
        canvas.alpha_composite(img, (pad_l, top))
        canvas.alpha_composite(g, (ex + pad_l - g.width // 2, ey + top - g.height // 2))
    else:
        swell = min(1, t / .2) if t < .2 else (1 if t < .8 else (1 - t) / .2 + .15)
        thick = max(8, int(H * THICK * swell))
        length = int(W * LENGTH)
        pad_l = max(0, length - ex)
        top = max(0, thick // 2 - ey)
        canvas = Image.new("RGBA", (W + pad_l, H + top))
        canvas.alpha_composite(img, (pad_l, top))
        beam = strip(length, thick)
        halo = strip(length, int(thick * 1.8)).filter(ImageFilter.GaussianBlur(thick / 5))
        halo.putalpha(ImageChops.multiply(halo.getchannel("A"), Image.new("L", halo.size, 140)))
        x0 = ex + pad_l - length + thick // 2
        canvas.alpha_composite(halo, (x0, ey + top - halo.height // 2))
        canvas.alpha_composite(beam, (x0, ey + top - thick // 2))
        g = glow(int(thick * 1.1), 1)
        canvas.alpha_composite(g, (ex + pad_l - g.width // 2, ey + top - g.height // 2))
    px = info["pivot"][0] * W + pad_l
    bb = canvas.getbbox()
    canvas = canvas.crop(bb)
    canvas.save(path, optimize=True)
    info["pivot"] = [round((px - bb[0]) / canvas.width, 6), 0.0]


def main():
    with open(os.path.join(DIR, "poses.json"), encoding="utf-8") as f:
        index = json.load(f)
    if index.get("beam"):
        raise SystemExit("already painted: re-cut BossBird first")
    for kind in ("Charge", "Beam"):
        names = sorted((p for p in index["poses"] if p.startswith(kind) and p[len(kind):].isdigit()),
                       key=lambda p: int(p[len(kind):]))
        for i, p in enumerate(names):
            paint(p, index["poses"][p], kind, i / max(1, len(names) - 1))
    index["beam"] = True
    with open(os.path.join(DIR, "poses.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")


if __name__ == "__main__":
    main()
