"""Attack slots of a body's own: motions copied from the ones it has, for a kit with more skills
than the body was made for, and motions whose frames fall coin by coin.

A Limbus body plays a skill through its motion (the appearance's motionList): one Unity Timeline a
coin - an animation track playing the body's clip, its camera, sounds, effects, and markers for the
moment the hit lands - the coins of one motion each a stretch of the same clip. A kit of five Ruina
pages on a body made for three leaves two with nothing of their own to draw. add() copies a motion
the body has as a new one: its timelines, their tracks, clips and markers, and its animation clip
with private copies of its frames named for the new motion (skill<n>_<k>), so a repaint draws the
new motion from poses of its own while it moves, sounds and lands as the one it was copied from.

A clip's body frames are one discrete curve of its streamed data among others (the body's slide,
an effect layer's frames): frames of (time, key count, [curve, 3 coefficients, value]), the first
at -FLT_MAX, the last at +inf with no keys; a discrete curve's value indexes pptrCurveMapping.
"frames" rewrites only that curve: so many frames a coin, each over its coin's stretch of the clip
(the part its timeline plays), the rest of the clip as it was - a Ruina page's die pose held for
its whole coin, not drawn wherever the donor's own frames happened to change."""
import copy
import random
import re
import struct

from .repaint import MOTIONS, bundle_assets, kind_of

NEG = struct.unpack("<I", struct.pack("<f", -3.4028234663852886e+38))[0]
INF = 0x7F800000


class SlotError(Exception):
    pass


def _pptr(pid):
    return {"m_FileID": 0, "m_PathID": pid}


def _f(word):
    return struct.unpack("<f", struct.pack("<I", word))[0]


def _w(x):
    return struct.unpack("<I", struct.pack("<f", float(x)))[0]


def _rows(words):
    """[(time word, [(curve, [3 coefficient words, value word])])] of a streamed clip, as written."""
    out, i = [], 0
    while i < len(words):
        tw, n = words[i], words[i + 1]
        i += 2
        keys = []
        for _ in range(n):
            keys.append((words[i], list(words[i + 1:i + 5])))
            i += 5
        out.append((tw, keys))
    return out


def plan(windows, counts, holds=None):
    """Start times of sum(counts) frames: counts[j] of them across windows[j] (clip seconds),
    each as long as its share of holds (one relative length a frame; even when None)."""
    n = sum(counts)
    hold = list(holds) if holds else [1.0] * n
    if len(hold) != n or not all(isinstance(h, (int, float)) and not isinstance(h, bool) and h > 0 for h in hold):
        raise SlotError(f"holds: {n} positive lengths, one a frame")
    out, k = [], 0
    for (a, b), m in zip(windows, counts):
        hs = hold[k:k + m]
        at = a
        for h in hs:
            out.append(at)
            at += (b - a) * h / sum(hs)
        k += m
    for i in range(1, n):                       # never two on one instant
        out[i] = max(out[i], out[i - 1] + 1 / 120)
    return out


def retime(objs, t, windows, counts, holds, new_frame):
    """Clip tree t, in place: its body's frame track (the one discrete curve showing frames of a
    skill, not an effect layer's) becomes sum(counts) frames timed by plan(), frame k (1-based)
    new_frame(k, the sprite the track opened on). Its other curves keep their keys; an effect
    layer's frames stay where they were in the mapping's order, after the new ones."""
    cb = t["m_ClipBindingConstant"]
    mapping = cb["pptrCurveMapping"]
    mc = t["m_MuscleClip"]
    sc = mc["m_Clip"]["data"]["m_StreamedClip"]
    first = sc["curveCount"]
    disc = range(first, first + sc.get("discreteCurveCount", 0))
    rows = _rows(sc["data"])
    shows = {}
    for _, keys in rows:
        for c, ws in keys:
            if c in disc:
                shows.setdefault(c, set()).add(int(round(_f(ws[3]))))
    for c, ix in shows.items():
        if any(not 0 <= i < len(mapping) for i in ix):
            raise SlotError(f"{t['m_Name']}: a frame track points past its frames")

    def drawn(i):
        p = mapping[i]
        o = objs.get(p["m_PathID"]) if p["m_FileID"] == 0 else None
        return o if o is not None and o.type.name == "Sprite" else None

    def is_body(c):
        kinds = set()
        for i in shows.get(c, ()):
            o = drawn(i)
            if o is None:
                return False
            kinds.add(kind_of(o.read().m_Name)[0])
        return bool(kinds) and all(k and k[0] == "S" and k[1:].isdigit() for k in kinds)

    body = [c for c in disc if is_body(c)]
    if len(body) != 1:
        raise SlotError(f"{t['m_Name']}: {len(body)} body frame tracks, not one")
    bc = body[0]
    opening = next((int(round(_f(ws[3]))) for _, keys in rows[:1] for c, ws in keys if c == bc), None)
    if opening is None:
        raise SlotError(f"{t['m_Name']}: its body frame track has no opening frame")
    n = sum(counts)
    times = plan(windows, counts, holds)
    template = mapping[opening]["m_PathID"]
    ids = [new_frame(k, template) for k in range(1, n + 1)]
    others = sorted({i for c in disc if c != bc for i in shows.get(c, ())})
    remap = {i: n + j for j, i in enumerate(others)}
    cb["pptrCurveMapping"] = [_pptr(i) for i in ids] + [dict(mapping[i]) for i in others]

    out = {}
    for tw, keys in rows:
        if tw == INF:
            continue
        ks = out.setdefault(tw, [])
        for c, ws in keys:
            if c == bc:
                continue
            if c in disc:
                ws = ws[:3] + [_w(remap[int(round(_f(ws[3])))])]
            ks.append((c, ws))
    out.setdefault(NEG, []).append((bc, [0, 0, 0, _w(0.0)]))
    for k, x in enumerate(times[1:], 1):
        out.setdefault(_w(x), []).append((bc, [0, 0, 0, _w(float(k))]))
    words = []
    for tw in sorted((w for w, ks in out.items() if ks), key=lambda w: -3.5e38 if w == NEG else _f(w)):
        ks = sorted(out[tw], key=lambda kv: kv[0])
        words += [tw, len(ks)]
        for c, ws in ks:
            words += [c] + ws
    words += [INF, 0]
    t["m_MuscleClipSize"] += 4 * (len(words) - len(sc["data"]))
    sc["data"] = words
    delta = mc["m_ValueArrayDelta"]
    if bc < len(delta):
        delta[bc] = {"m_Start": 0.0, "m_Stop": float(n - 1)}
    for c in disc:
        if c != bc and c < len(delta) and shows.get(c):
            vals = [remap[i] for i in shows[c]]
            delta[c] = {"m_Start": float(min(vals)), "m_Stop": float(max(vals))}
    return ids


def _tracks(objs, ids):
    """Every track under these, children too, as trees."""
    for p in ids:
        o = objs.get(p["m_PathID"]) if p["m_FileID"] == 0 else None
        if o is None:
            continue
        t = o.read_typetree()
        yield t
        yield from _tracks(objs, t.get("m_Children") or [])


def _anim(objs, c):
    """The AnimationClip reader a timeline clip plays, or None."""
    a = objs.get(c["m_Asset"]["m_PathID"]) if c["m_Asset"]["m_FileID"] == 0 else None
    at = a.read_typetree() if a is not None else None
    clip = (at.get("m_Clip") or {}) if isinstance(at, dict) else {}
    co = objs.get(clip.get("m_PathID")) if clip.get("m_FileID") == 0 else None
    return co if co is not None and co.type.name == "AnimationClip" else None


def anim_end(objs, tl):
    """Timeline seconds a timeline's animation ends (its camera and sounds may run on)."""
    return max((c["m_Start"] + c["m_Duration"] for tr in _tracks(objs, tl["m_Tracks"])
                for c in tr.get("m_Clips") or [] if _anim(objs, c) is not None), default=0.0)


def slower(k, edge):
    """Timeline time t of a coin played k times slower up to its animation's end (edge); what
    runs on after it (the camera settling) keeps its own pace."""
    return lambda t: k * t if t <= edge else k * edge + (t - edge)


def windows_of(objs, entry):
    """(the one animation clip a motion plays, [(start, end) of the part each coin's timeline plays,
    in clip seconds]). SlotError when its coins play more than one clip, or one plays none."""
    clips, out = set(), []
    for ref in entry.get("timelineAssets") or []:
        o = objs.get(ref["m_PathID"]) if ref["m_FileID"] == 0 else None
        if o is None:
            raise SlotError("a timeline isn't in the body's file")
        tl = o.read_typetree()
        win = None
        for tr in _tracks(objs, tl["m_Tracks"]):
            for c in tr.get("m_Clips") or []:
                co = _anim(objs, c)
                if co is None:
                    continue
                clips.add(co.path_id)
                ct = co.read_typetree()["m_MuscleClip"]
                length = ct["m_StopTime"] - ct["m_StartTime"]
                a0 = max(0.0, min(length, c["m_ClipIn"]))
                b0 = max(a0, min(length, c["m_ClipIn"] + c["m_Duration"] * c.get("m_TimeScale", 1.0)))
                win = (a0, b0) if win is None else (min(win[0], a0), max(win[1], b0))
        if win is None:
            raise SlotError(f"{tl['m_Name']} plays no animation")
        out.append(win)
    if len(clips) != 1:
        raise SlotError(f"its coins play {len(clips)} clips, not one")
    return clips.pop(), out


def _spec(want, spec):
    """(motion copied, times slower, frames a coin or None, holds or None) of one slot."""
    if isinstance(spec, str):
        return spec, 1.0, None, None
    if not isinstance(spec, dict):
        raise SlotError(f"{want}: a motion to copy, or {{\"like\", \"stretch\", \"frames\", \"holds\"}}")
    k = spec.get("stretch", 1)
    if not isinstance(k, (int, float)) or isinstance(k, bool) or not 1 <= k <= 6:
        raise SlotError(f"{want}: stretch is 1-6 times slower")
    if "stretch" in spec and not spec.get("like"):
        raise SlotError(f"{want}: only a copy is played slower")
    counts = spec.get("frames")
    if counts is not None and (not isinstance(counts, list) or not counts or not all(
            isinstance(c, int) and not isinstance(c, bool) and 1 <= c <= 40 for c in counts)):
        raise SlotError(f"{want}: frames is 1-40 a coin, a number for each coin")
    if spec.get("holds") is not None and counts is None:
        raise SlotError(f"{want}: holds time frames, so it needs frames")
    if not spec.get("like") and counts is None:
        raise SlotError(f"{want}: names a motion to copy, or frames for its own")
    return spec.get("like"), float(k), counts, spec.get("holds")


def chain(by, want, spec):
    """The motion entry of slot want: {"chain": [motions]} - the timelines of motions the body has
    ({motiondetail: entry}, those made before it included), one after another, coin by coin: no
    clip of its own. SlotError for fewer than two, one twice, one it lacks, or a want it has."""
    seq = spec.get("chain")
    if set(spec) != {"chain"} or not isinstance(seq, list) or len(seq) < 2 or len(set(seq)) != len(seq) \
            or not all(isinstance(m, str) and re.fullmatch(r"S\d+", m) and m in MOTIONS for m in seq):
        raise SlotError(f"{want}: chain is two or more different skill motions")
    if want not in MOTIONS or not re.fullmatch(r"S\d+", want) or MOTIONS.index(want) in by:
        raise SlotError(f"{want}: a chain is a skill motion the body doesn't have yet")
    tls = []
    for m in seq:
        src = by.get(MOTIONS.index(m))
        if src is None or not src.get("timelineAssets"):
            raise SlotError(f"{want}: the body has no {m} to chain")
        tls += [dict(r) for r in src["timelineAssets"]]
    entry = copy.deepcopy(by[MOTIONS.index(seq[0])])
    entry["_motiondetail"], entry["timelineAssets"] = MOTIONS.index(want), tls
    return entry


def add(env, target, slots, foreign=frozenset()):
    """Give body `target` the motions in slots, in place: {"S4": "S2", ...} each new motion a copy
    of one it has; {"S5": {"like": "S3", "stretch": 4, "frames": [7, 6, 5], "holds": [...]}} a copy
    played that many times slower (each coin's clips and markers k times later up to its animation's
    end - slower() - the animation at 1/k its speed: the hit still lands where the swing does), its body's frames so many
    a coin (retime); {"S3": {"frames": [1, 1, 1]}} a motion it has, its frames so (one held pose a
    coin); {"S6": {"chain": ["S1", "S2", "S3", "S5"]}} a motion of its own playing those motions'
    timelines one after another, coin by coin (its coins: theirs added up). Returns (ids of the new
    animation clips, notes). SlotError for a copy of a motion it
    lacks or over one it has, a name that isn't a skill motion, a motion whose coins play more than
    one clip, or a clip another body loads (foreign)."""
    from .share import _preload
    assets = bundle_assets(env)
    if target not in assets:
        raise SlotError(f"{target} isn't in its bundle")
    root = assets[target][0]
    objs = {o.path_id: o for o in env.objects}
    sf = objs[root].assets_file
    taken = set(sf.objects)
    appearance = None
    for c in objs[root].read_typetree()["m_Component"]:
        o = objs.get(c["component"]["m_PathID"])
        if o is not None and o.type.name == "MonoBehaviour":
            t = o.read_typetree()
            if isinstance(t, dict) and "motionList" in t:
                appearance = (o, t)
    if appearance is None:
        raise SlotError(f"{target} has no motion list")
    app_obj, app = appearance
    by = {m["_motiondetail"]: m for m in app["motionList"]}
    atlases, new_ids, new_clips, notes, retimed = {}, [], [], [], set()

    def fresh():
        pid = 0
        while pid == 0 or pid in taken:
            pid = random.getrandbits(63) * random.choice((1, -1))
        taken.add(pid)
        return pid

    def make(like, tree, pid=None):
        pid = pid or fresh()
        new = copy.copy(like)
        new.path_id, new.data = pid, None
        sf.objects[pid] = new
        new.save_typetree(tree)
        objs[pid] = new
        new_ids.append(pid)
        return pid

    def own_sprite(sid, name):
        """A private copy of sprite sid named name, its render data its own."""
        base = objs[sid]
        t = base.read_typetree()
        ref = t["m_SpriteAtlas"]["m_PathID"]
        if ref:                                         # a copy leaves the atlas: its render data become its own
            if ref not in atlases:
                atlases[ref] = objs[ref].read_typetree()
            key = (tuple(t["m_RenderDataKey"][0].values()), t["m_RenderDataKey"][1])
            rd = next((v for k, v in atlases[ref]["m_RenderDataMap"] if (tuple(k[0].values()), k[1]) == key), None)
            if rd is None:
                raise SlotError(f"{t['m_Name']}: not on its atlas")
            t["m_RD"].update({k: v for k, v in rd.items() if k in t["m_RD"]})
            t["m_SpriteAtlas"] = _pptr(0)
            t["m_AtlasTags"] = []
        t["m_Name"] = name
        k0 = t["m_RenderDataKey"]
        t["m_RenderDataKey"] = ({k: random.getrandbits(32) for k in k0[0]}, k0[1])
        return make(base, t)

    def order(kv):
        return MOTIONS.index(kv[0]) if kv[0] in MOTIONS else -1

    for want, spec in sorted(slots.items(), key=order):
        if isinstance(spec, dict) and "chain" in spec:
            entry = chain(by, want, spec)
            app["motionList"].append(entry)
            by[entry["_motiondetail"]] = entry
            notes.append(f"{want}: {' then '.join(spec['chain'])} ({len(entry['timelineAssets'])} coins)")
            continue
        like, k, counts, holds = _spec(want, spec)
        if want not in MOTIONS or not re.fullmatch(r"S\d+", want) or (like is not None and like not in MOTIONS):
            raise SlotError(f"{want}: a slot is a skill motion (S4...), copied from one the body has")
        w = MOTIONS.index(want)
        n = int(want[1:])
        if like is None:                                # its own motion, its frames coin by coin
            entry = by.get(w)
            if entry is None or not entry.get("timelineAssets"):
                raise SlotError(f"{target} has no {want} to time")
            cid, wins = windows_of(objs, entry)
            if len(counts) != len(wins):
                raise SlotError(f"{want}: {len(wins)} coin(s), frames for {len(counts)}")
            if cid in foreign or cid in retimed:
                raise SlotError(f"{want}: its clip is another motion's or another body's too")
            retimed.add(cid)
            t = objs[cid].read_typetree()
            retime(objs, t, wins, counts, holds, lambda j, tpl: own_sprite(tpl, f"skill{n}_{100 + j}"))
            objs[cid].save_typetree(t)
            notes.append(f"{want}: {sum(counts)} frame(s), {'/'.join(map(str, counts))} a coin")
            continue
        l = MOTIONS.index(like)
        if w in by:
            raise SlotError(f"{target} already has {want}")
        src = by.get(l)
        if src is None or not src.get("timelineAssets"):
            raise SlotError(f"{target} has no {like} to copy")
        wins = None
        if counts is not None:
            _, wins = windows_of(objs, src)
            if len(counts) != len(wins):
                raise SlotError(f"{want}: {len(wins)} coin(s) in {like}, frames for {len(counts)}")
        clips, sprites = {}, {}                         # old id -> new id, shared by the motion's timelines

        def own_clip(cid):
            if cid not in clips:
                o = objs[cid]
                t = o.read_typetree()
                t["m_Name"] = f"{t['m_Name']}_{want}"
                if counts is not None:
                    retime(objs, t, wins, counts, holds, lambda j, tpl: own_sprite(tpl, f"skill{n}_{j}"))
                else:
                    for p in t["m_ClipBindingConstant"]["pptrCurveMapping"]:
                        old = p["m_PathID"]
                        sp = objs.get(old) if p["m_FileID"] == 0 and old else None
                        if sp is None or sp.type.name != "Sprite":
                            continue
                        name = sp.read().m_Name
                        kind = kind_of(name)[0]
                        if not (kind and kind[0] == "S" and kind[1:].isdigit()):
                            continue                    # an effect layer's frames stay shared
                        if old not in sprites:
                            sprites[old] = own_sprite(old, re.sub(r"^skill\d+", f"skill{n}", name, flags=re.I))
                        p["m_PathID"] = sprites[old]
                clips[cid] = make(o, t)
                new_clips.append(clips[cid])
            return clips[cid]

        def own_track(tid, parent, g):
            o = objs[tid]
            t = o.read_typetree()
            pid = fresh()
            t["m_Parent"] = _pptr(parent)
            t["m_Children"] = [_pptr(own_track(c["m_PathID"], pid, g)) for c in t.get("m_Children") or [] if c["m_PathID"]]
            for c in t.get("m_Clips") or []:
                c["m_ParentTrack"] = _pptr(pid)
                if k != 1:                              # slower: every clip later and longer
                    s0, e0 = c["m_Start"], c["m_Start"] + c["m_Duration"]
                    c["m_Start"], c["m_Duration"] = g(s0), g(e0) - g(s0)
                aid = c["m_Asset"]["m_PathID"]
                if c["m_Asset"]["m_FileID"] == 0 and aid in objs:
                    a = objs[aid]
                    at = a.read_typetree()
                    if _anim(objs, c) is not None:
                        at["m_Clip"] = _pptr(own_clip(at["m_Clip"]["m_PathID"]))
                        c["m_TimeScale"] = c.get("m_TimeScale", 1.0) / k     # the same swing, k times slower
                    c["m_Asset"] = _pptr(make(a, at))
            markers = (t.get("m_Markers") or {}).get("m_Objects") or []
            for mk in markers:
                if mk["m_FileID"] == 0 and mk["m_PathID"] in objs:
                    mo = objs[mk["m_PathID"]]
                    mt = mo.read_typetree()
                    if k != 1 and isinstance(mt.get("m_Time"), (int, float)):
                        mt["m_Time"] = g(mt["m_Time"])
                    mk["m_PathID"] = make(mo, mt)
            make(o, t, pid)
            return pid

        timelines = []
        for ref in src["timelineAssets"]:
            o = objs.get(ref["m_PathID"]) if ref["m_FileID"] == 0 else None
            if o is None:
                raise SlotError(f"{target}: a timeline of {like} isn't in its file")
            t = o.read_typetree()
            pid = fresh()
            g = slower(k, anim_end(objs, t))
            t["m_Name"] = f"{t['m_Name']}_{want}"
            if k != 1 and isinstance(t.get("m_FixedDuration"), (int, float)) and t["m_FixedDuration"] > 0:
                t["m_FixedDuration"] = g(t["m_FixedDuration"])
            t["m_Tracks"] = [_pptr(own_track(tr["m_PathID"], pid, g)) for tr in t["m_Tracks"] if tr["m_FileID"] == 0]
            mt = t.get("m_MarkerTrack") or {}
            if mt.get("m_FileID") == 0 and mt.get("m_PathID") in objs:
                t["m_MarkerTrack"] = _pptr(own_track(mt["m_PathID"], pid, g))
            make(o, t, pid)
            timelines.append(_pptr(pid))
        entry = copy.deepcopy(src)
        entry["_motiondetail"] = w
        entry["timelineAssets"] = timelines
        app["motionList"].append(entry)
        by[w] = entry
        drawn = sum(counts) if counts is not None else len(sprites)
        notes.append(f"{want}: a copy of {like} ({len(timelines)} timeline(s), {drawn} frame(s) of its own"
                     + (f", {k:g} times slower" if k != 1 else "") + ")")
    app_obj.save_typetree(app)
    if new_ids:
        _preload(env, [root], new_ids)
    return new_clips, notes
