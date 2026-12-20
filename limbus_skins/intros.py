"""A boss's entrance: one title card, shown full screen the first time it steps into a wave
(the client patch's StoryPatch, intros.txt). The boss stands to the right in its colour's light,
its name large to the left over a bar of that colour, a line under it. Drawn with Pillow's own
font, so it needs nothing installed."""
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SIZE = (1280, 720)


def card(pose, name, line, rgb):
    """The card (RGBA, SIZE) for a boss: pose (its standing picture, RGBA), its name, a line
    under it, its colour (r, g, b)."""
    W, H = SIZE
    r, g, b = rgb
    out = Image.new("RGBA", SIZE, (6, 6, 8, 255))
    light = Image.new("RGBA", SIZE, (0, 0, 0, 0))
    d = ImageDraw.Draw(light)
    d.ellipse((W * 0.45, -H * 0.2, W * 1.2, H * 1.15), fill=(r, g, b, 120))
    for k in range(6):                               # streaks falling across from the upper right
        x = W * (0.5 + 0.1 * k)
        d.polygon([(x, 0), (x + 40, 0), (x - 380, H), (x - 430, H)], fill=(r, g, b, 26))
    out.alpha_composite(light.filter(ImageFilter.GaussianBlur(60)))
    fig = pose.convert("RGBA")
    k = H * 0.92 / fig.height
    fig = fig.resize((max(1, int(fig.width * k)), max(1, int(fig.height * k))), Image.LANCZOS)
    if fig.width > W * 0.6:                          # a wide one (a crawler, wings): fit its width instead
        k = W * 0.6 / fig.width
        fig = fig.resize((max(1, int(fig.width * k)), max(1, int(fig.height * k))), Image.LANCZOS)
    halo = Image.new("RGBA", fig.size, (r, g, b, 0))
    halo.putalpha(fig.getchannel("A").filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(10))
                  .point(lambda v: v * 220 // 255))
    at = (int(W * 0.97 - fig.width), H - fig.height)
    out.alpha_composite(Image.alpha_composite(halo, fig), at)
    shade = Image.new("RGBA", SIZE, (0, 0, 0, 0))    # dark on the left, where the words go
    sd = ImageDraw.Draw(shade)
    for x in range(int(W * 0.62)):
        sd.line((x, 0, x, H), fill=(0, 0, 0, int(200 * (1 - x / (W * 0.62)))))
    out.alpha_composite(shade)
    t = ImageDraw.Draw(out)
    big = ImageFont.load_default(size=88)
    small = ImageFont.load_default(size=30)
    title = name.upper()
    while big.getlength(title) > W * 0.58 and big.size > 40:
        big = ImageFont.load_default(size=big.size - 6)
    y = int(H * 0.40)
    t.rectangle((70, y + big.size + 18, 70 + int(min(big.getlength(title), W * 0.55)), y + big.size + 24), fill=(r, g, b, 255))
    glow = Image.new("RGBA", SIZE, (0, 0, 0, 0))
    ImageDraw.Draw(glow).text((70, y), title, font=big, fill=(r, g, b, 255))
    out.alpha_composite(glow.filter(ImageFilter.GaussianBlur(10)))
    t.text((70, y), title, font=big, fill=(245, 240, 232, 255))
    if line:
        t.text((72, y + big.size + 40), line, font=small, fill=(min(255, r + 90), min(255, g + 90), min(255, b + 90), 255))
    return out


def _fit(img, size):
    """img scaled to cover size, its middle kept."""
    W, H = size
    k = max(W / img.width, H / img.height)
    img = img.resize((max(W, round(img.width * k)), max(H, round(img.height * k))), Image.LANCZOS)
    x, y = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((x, y, x + W, y + H))


def _say(out, text, font, rgb, x, y, glow=12):
    g = Image.new("RGBA", out.size, (0, 0, 0, 0))
    ImageDraw.Draw(g).text((x, y), text, font=font, fill=(*rgb, 255))
    out.alpha_composite(g.filter(ImageFilter.GaussianBlur(glow)))
    ImageDraw.Draw(out).text((x, y), text, font=font, fill=(*rgb, 255))


def _wrap(text, font, width):
    lines, cur = [], ""
    for w in text.split():
        nxt = f"{cur} {w}".strip()
        if font.getlength(nxt) > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = nxt
    return lines + ([cur] if cur else [])


def prayer_card(name, damage, last=False, memory=None, memory_line="", idol=None, idol_name="", bg=None):
    """A prayer's card (RGBA, SIZE). memory: the sinner's picture, washed gold as a memory fills the
    screen behind it all (else bg, darkened); idol: what they pray to, glowing on the right; the
    words on the left - "<NAME> PRAYS TO <IDOL NAME>", the memory's line, then the damage it deals
    ("DIVINE INTERVENTION"); the last card says the prayer reached its end."""
    W, H = SIZE
    out = Image.new("RGBA", SIZE, (0, 0, 0, 255))
    back = memory if memory is not None else bg
    if back is not None:
        b = _fit(back.convert("RGB"), SIZE)
        if memory is not None:
            grey = b.convert("L").filter(ImageFilter.GaussianBlur(2))
            b = Image.merge("RGB", [grey.point(lambda v, k=k: min(255, int(v * k))) for k in (1.08, 0.92, 0.66)])
            b = Image.blend(Image.new("RGB", SIZE, (40, 26, 8)), b, 0.62)
        else:
            b = Image.blend(Image.new("RGB", SIZE, (0, 0, 0)), b, 0.45)
        out.paste(b)
    shade = Image.new("L", SIZE, 0)                  # dark at the edges and on the left, where the words go
    sd = ImageDraw.Draw(shade)
    for x in range(int(W * 0.6)):
        sd.line((x, 0, x, H), fill=int(170 * (1 - x / (W * 0.6))))
    out.alpha_composite(Image.merge("RGBA", (*[Image.new("L", SIZE, 0)] * 3, shade)))
    gold = (255, 214, 120)
    if idol is not None:
        fig = idol.convert("RGBA")
        k = H * 0.8 / fig.height
        fig = fig.resize((max(1, int(fig.width * k)), max(1, int(fig.height * k))), Image.LANCZOS)
        halo = Image.new("RGBA", SIZE, (0, 0, 0, 0))
        cx, cy = int(W * 0.76), H // 2
        ImageDraw.Draw(halo).ellipse((cx - 300, cy - 330, cx + 300, cy + 330), fill=(*gold, 150))
        out.alpha_composite(halo.filter(ImageFilter.GaussianBlur(70)))
        out.alpha_composite(fig, (cx - fig.width // 2, cy - fig.height // 2))
    small = ImageFont.load_default(size=26)
    big = ImageFont.load_default(size=72)
    mid = ImageFont.load_default(size=30)
    dmg = ImageFont.load_default(size=58)
    x, y = 70, int(H * 0.16)
    _say(out, f"{name.upper()} PRAYS", big, (245, 240, 232), x, y)
    y += 84
    if idol_name:
        _say(out, f"TO {idol_name.upper()}", small, gold, x + 4, y, glow=6)
        y += 52
    for line in _wrap(memory_line, mid, W * 0.48):
        _say(out, line, mid, (236, 226, 206), x + 4, y, glow=6)
        y += 40
    y = int(H * 0.70)
    _say(out, "THE PRAYER REACHED IT." if last else "DIVINE INTERVENTION", dmg, gold, x, y)
    if not last:
        _say(out, f"-{damage:,}", mid, gold, x + 4, y + 70, glow=8)
    return out
