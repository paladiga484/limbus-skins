"""A song's name card: the strip the client patch shows in the top-left corner as a fight's music
starts ("music\\<song>.pic" beside the song), so the player knows what is playing.

skins.json names a song where it is used: a fight's "music" and a Purgatorio stage's own "music"
take "title" and "by" beside "file".
"""
import os

from . import covers

HEIGHT = 120


def card(title, by=""):
    """The card: a dark strip fading out to the right, a note, the title, and who made it under it
    (Pillow's own scalable font - no font file needed)."""
    from PIL import Image, ImageDraw, ImageFont
    big, small = ImageFont.load_default(46), ImageFont.load_default(26)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    text_w = max(probe.textlength(title, font=big), probe.textlength(by, font=small) if by else 0)
    w = int(110 + text_w + 160)
    img = Image.new("RGBA", (w, HEIGHT), (0, 0, 0, 0))
    strip = Image.new("L", (w, HEIGHT), 0)
    solid = int(110 + text_w + 20)
    strip.paste(200, (0, 0, solid, HEIGHT))
    for x in range(solid, w):                       # the strip's end fades away
        strip.paste(int(200 * (1 - (x - solid) / (w - solid))), (x, 0, x + 1, HEIGHT))
    img.paste((12, 10, 14, 255), (0, 0, w, HEIGHT), strip)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 5, HEIGHT), fill=(196, 160, 92, 255))           # a thin gold edge
    cx, cy = 52, 66                                  # a note: two heads, two stems, a beam
    gold = (214, 178, 104, 255)
    for dx in (-14, 14):
        d.ellipse((cx + dx - 11, cy + 8, cx + dx + 9, cy + 24), fill=gold)
        d.rectangle((cx + dx + 5, cy - 30, cx + dx + 9, cy + 16), fill=gold)
    d.polygon([(cx - 9, cy - 30), (cx + 23, cy - 36), (cx + 23, cy - 28), (cx - 9, cy - 22)], fill=gold)
    y = 14 if by else 34
    d.text((100, y), title, font=big, fill=(240, 232, 214, 255))
    if by:
        d.text((102, y + 58), by, font=small, fill=(176, 166, 150, 255))
    return img


def write(path, title, by=""):
    """The card as the client patch reads pictures (covers.rgba_file), at path; made again only when
    its words changed (they're kept in <path>.txt)."""
    words = f"{title}\n{by}\n"
    note = path + ".txt"
    try:
        with open(note, encoding="utf-8") as f:
            if f.read() == words and os.path.isfile(path):
                return path
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "wb") as f:
        f.write(covers.rgba_file(card(title, by)))
    os.replace(path + ".tmp", path)
    with open(note, "w", encoding="utf-8") as f:
        f.write(words)
    return path
