"""A drawn character's every frame, on a body that has fewer.

A repaint draws a character into the sprites its donor body already has, by position: a Limbus
body holds two to five frames for a skill and one for its guard, hit, dash and death, so a
Lobotomy Corporation or Library of Ruina character drawn in eight frames a skill showed two of
them and flicked between stills (friend, 12-13: "apocalypse bird lacks his lob animations and so
does every other character from library or lob"). This gives each of the body's own clips as many
frames as the character is drawn with: private copies of its sprites, and the clip's frame track
rewritten to play them all - a skill at the donor's own pacing (its long wind-up, its quick
strike), a still motion as a short run of frames that holds on its last (the game plays each state
itself and a clip that ends holds), the idle and the dash as loops. Only clips that are a single
frame track are touched; anything else is left as it is.

A Unity clip keeps its frame track as a discrete curve in its streamed data: frames of
(time, key count, [curve index, 4 coefficients - the last the value]), the first at -FLT_MAX and
a closing one at +inf with no keys. The value is an index into the clip's pptrCurveMapping.
"""
import math
import random
import struct

from .repaint import CLIP_BY_WORD, bundle_assets, kind_of, main_clips, motion_word

NEG = struct.unpack("<I", struct.pack("<f", -3.4028234663852886e+38))[0]
INF = 0x7F800000
# seconds a frame for a motion the body draws as one still; looped: the idle and the dash
STEP = {"move": 0.1, "gud": 0.06, "miss": 0.06, "dmg": 0.07, "dead": 0.12}
LOOPED = ("idle", "move")
MIN_STEP = 1 / 30           # a frame shorter than this is never seen
PAGE = 2048                 # an added atlas page, a side
PAGE_FILL = 0.8             # what shelf packing really fills of a page
FLOOR = 0.5                 # the new drawings keep at least this much of their size before a page is added
MAX_PAGES = 4               # pages added to one body at most


def decode(words):
    """[(time, [(curve, value)])] from a streamed clip's uint32 words."""
    raw = struct.pack(f"<{len(words)}I", *words)
    out, i = [], 0
    while i < len(words):
        t = struct.unpack_from("<f", raw, 4 * i)[0]
        n = words[i + 1]
        i += 2
        keys = []
        for _ in range(n):
            keys.append((words[i], struct.unpack_from("<f", raw, 4 * (i + 4))[0]))
            i += 5
        out.append((t, keys))
    return out


def encode(curve, times):
    """A streamed clip's words for one discrete curve showing frame k from times[k] on
    (times[0] is the start: written at -FLT_MAX, as Unity does)."""
    words = [NEG, 1, curve, 0, 0, 0, 0]
    for k, t in enumerate(times[1:], 1):
        words += [struct.unpack("<I", struct.pack("<f", t))[0], 1, curve, 0, 0, 0,
                  struct.unpack("<I", struct.pack("<f", float(k)))[0]]
    return words + [INF, 0]


def timing(keys, length, n, kind, idle_time=None):
    """(start times of n frames, clip length, looped). keys: the start times of the clip's own
    frames in order (the first 0). A clip drawn in several frames keeps its pacing: the new
    frames spread over its own keys piecewise, first on its first and last on its last. One
    drawn as a still gets a run of frames, a step apiece (the idle: its whole cycle)."""
    keys = [0.0] + [k for k in keys[1:] if k > 0]
    if len(keys) > 1 and kind not in LOOPED:
        m = len(keys) - 1
        out = []
        for i in range(n):
            p = i * m / (n - 1)
            j = min(int(p), m - 1)
            out.append(keys[j] + (p - j) * (keys[j + 1] - keys[j]))
        for i in range(1, n):                        # never two on one instant
            out[i] = max(out[i], out[i - 1] + 1 / 120)
        return out, max(length, out[-1] + 1 / 60), False
    if kind == "idle" and idle_time:
        step = max(MIN_STEP, idle_time / n)
    else:
        step = STEP.get(kind, 0.07)
    return [i * step for i in range(n)], n * step, kind in LOOPED


def effect(kind):
    """An effect layer's kind ("S1e"): the identity's own art, never redrawn."""
    return kind.startswith("S") and kind.endswith("e")


def clip_kind(clip_name, sprite_names):
    """The motion kind a clip draws: its frames' (all one), else its name's ("..._Move" draws
    "mov", which names no kind). None when it can't be told."""
    kinds = {kind_of(n)[0] for n in sprite_names}
    if len(kinds) == 1 and None not in kinds:
        return kinds.pop()
    if kinds == {None}:
        return CLIP_BY_WORD.get(motion_word(clip_name))
    return None


def pool_for(src, kind):
    """The source frames a body's frames of `kind` are drawn from (repaint's choice)."""
    if effect(kind):
        return src.get(kind)
    pool = src.get(kind)
    if pool is None and kind.startswith("S"):
        pool = src.get(f"S{(int(kind[1:]) - 1) % 3 + 1}")
    if pool is None:
        pool = src.get("dmg") if kind == "dead" and "dmg" in src else src.get("idle")
    return pool


def _area(src, kinds):
    """Pixels the frames of these kinds cover, each drawing once."""
    seen, total = set(), 0
    for k in kinds:
        for f in pool_for(src, k) or ():
            if f.path_id not in seen:
                seen.add(f.path_id)
                im = f.read().image
                total += (im.width + 2) * (im.height + 2)
    return total


def extend(env, target, src, foreign=frozenset(), extra=()):
    """Give body `target`'s own clips every frame of `src` (repaint's source table: {kind:
    [frames]}, "idle_time"). Returns (bundle bytes, notes, ids of the atlas pages added), or
    (None, notes, []) when no clip needed more. foreign: ids another body in the bundle loads
    (never edited). extra: clips of its own its animator doesn't list (slots.add's)."""
    from .share import _clone, _preload
    assets = bundle_assets(env)
    if target not in assets:
        return None, [], []
    root = assets[target][0]
    objs = {o.path_id: o for o in env.objects}
    sf = objs[root].assets_file
    taken = set(sf.objects)
    new_ids, notes, grown, skipped = [], [], [], []
    atlases = {}
    pages_used, kinds_drawn = set(), set()

    def page_of(st):
        ref = st["m_SpriteAtlas"]["m_PathID"]
        if not ref:
            return st["m_RD"]["texture"]["m_PathID"]
        if ref not in atlases:
            atlases[ref] = objs[ref].read_typetree()
        key = (tuple(st["m_RenderDataKey"][0].values()), st["m_RenderDataKey"][1])
        rd = next((v for k, v in atlases[ref]["m_RenderDataMap"] if (tuple(k[0].values()), k[1]) == key), None)
        return rd["texture"]["m_PathID"] if rd else 0

    for cid in sorted(set(main_clips(env, root) or ()) | set(extra)):
        clip = objs.get(cid)
        if clip is None or cid in foreign:
            continue
        t = clip.read_typetree()
        cb, mc = t["m_ClipBindingConstant"], t["m_MuscleClip"]
        data = mc["m_Clip"]["data"]
        sc, dc = data["m_StreamedClip"], data["m_DenseClip"]
        pptr = [b for b in cb["genericBindings"] if b.get("isPPtrCurve")]
        mapping = cb["pptrCurveMapping"]
        sprites = [objs.get(p["m_PathID"]) if p["m_FileID"] == 0 else None for p in mapping]
        if not sprites or any(s is None or s.type.name != "Sprite" for s in sprites):
            continue
        kind = clip_kind(t["m_Name"], [s.read().m_Name for s in sprites])
        if kind is None or effect(kind):
            continue
        kinds_drawn.add(kind)
        for s in sprites:
            pages_used.add(page_of(s.read_typetree()))
        pool = pool_for(src, kind)
        if not pool:
            continue
        own = list(dict.fromkeys(s.path_id for s in sprites))
        if len(pool) <= len(own):
            continue
        if (len(pptr) != 1 or sc["curveCount"] != 0 or sc.get("discreteCurveCount", 1) != 1
                or dc["m_CurveCount"] != 0 or any(s.path_id in foreign for s in sprites)):
            skipped.append(t["m_Name"])
            continue
        frames = decode(sc["data"])
        curves = {c for _, ks in frames for c, _ in ks}
        if len(curves) != 1:
            skipped.append(t["m_Name"])
            continue
        curve = curves.pop()
        length = mc["m_StopTime"] - mc["m_StartTime"]
        keys, last = [], None
        for tm, ks in frames:
            if ks and ks[0][1] != last:
                keys.append(max(0.0, tm))
                last = ks[0][1]
        n = len(pool)
        times, new_len, looped = timing(keys, length, n, kind, src.get("idle_time"))
        # the frames: the clip's own sprites first, then copies of its last one
        ids = list(own)
        base = objs[own[-1]]
        bt = base.read_typetree()
        ref = bt["m_SpriteAtlas"]["m_PathID"]
        if ref:                                        # a copy leaves the atlas: its render data become its own
            if ref not in atlases:
                atlases[ref] = objs[ref].read_typetree()
            key = (tuple(bt["m_RenderDataKey"][0].values()), bt["m_RenderDataKey"][1])
            rd = next((v for k, v in atlases[ref]["m_RenderDataMap"] if (tuple(k[0].values()), k[1]) == key), None)
            if rd is None:
                skipped.append(t["m_Name"])
                continue
            bt["m_RD"].update({k: v for k, v in rd.items() if k in bt["m_RD"]})
            bt["m_SpriteAtlas"] = {"m_FileID": 0, "m_PathID": 0}
            bt["m_AtlasTags"] = []
        stem = bt["m_Name"]
        for j in range(n - len(own)):
            ct = dict(bt)
            ct["m_Name"] = f"{stem}_x{j + 1}"
            k0 = bt["m_RenderDataKey"]
            ct["m_RenderDataKey"] = ({k: random.getrandbits(32) for k in k0[0]}, k0[1])
            pid = _clone(sf, base, ct, taken)
            ids.append(pid)
            new_ids.append(pid)
        words = encode(curve, times)
        t["m_MuscleClipSize"] += 4 * (len(words) - len(sc["data"]))
        sc["data"] = words
        cb["pptrCurveMapping"] = [{"m_FileID": 0, "m_PathID": i} for i in ids]
        delta = mc["m_ValueArrayDelta"]
        if curve < len(delta):
            delta[curve] = {"m_Start": 0.0, "m_Stop": float(n - 1)}
        mc["m_StopTime"] = mc["m_StartTime"] + new_len
        dc["m_FrameCount"] = round(new_len * dc["m_SampleRate"]) + 2
        if looped:
            mc["m_LoopTime"] = True
        clip.save_typetree(t)
        grown.append(f"{t['m_Name']} {len(own)}->{n}{' (loops)' if looped else ''}")
    if not grown:
        return None, ([f"frames: left as they are: {', '.join(skipped)}"] if skipped else []), []
    # room for them: pages of their own when the body's would shrink the drawings past FLOOR
    pages = []
    have = [objs[p] for p in sorted(pages_used) if p in objs and objs[p].type.name == "Texture2D"
            and objs[p].read().m_Name.startswith("sactx-")]
    need = math.ceil(_area(src, kinds_drawn) * FLOOR * FLOOR / (PAGE * PAGE * PAGE_FILL))
    tex = have[0] if have else None
    if tex is not None:
        tt = tex.read_typetree()
        for j in range(max(0, min(MAX_PAGES, need - len(have)))):
            pt = dict(tt)
            pt["m_Name"] = f"{tt['m_Name']}-x{j + 1}"
            pid = _clone(sf, tex, pt, taken)
            pages.append(pid)
            new_ids.append(pid)
    _preload(env, [root], new_ids)
    notes.append("frames: " + ", ".join(grown) + (f"; {len(pages)} atlas page(s) added" if pages else ""))
    if skipped:
        notes.append(f"frames: left as they are: {', '.join(skipped)}")
    return env.file.save(packer="none"), notes, pages
